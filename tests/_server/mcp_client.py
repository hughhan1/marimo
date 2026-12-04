# Copyright 2026 Marimo. All rights reserved.
"""Let tests call the API by its operation path, through the MCP endpoint.

`client.post("/api/kernel/rename", json=body)` becomes a `tools/call` request to
`/mcp` whose arguments are the body's fields, and the result becomes an
ordinary response. A tool that acts on a notebook gets the `notebook_id` of
the session the request's tab header names, as the page passes its own: a success is a 200 whose JSON is the structured result, a
file is a response with the file's type and bytes, and a failure has its
problem's status and `{"detail": ...}` as its body. `call_tool` calls a tool
by its name, such as the host protocol's notebook tools the editor serves.
"""

from __future__ import annotations

import base64
import json
import re
from typing import Any
from urllib.parse import quote, unquote, urlencode, urlsplit

import httpx
import msgspec
from starlette.testclient import TestClient

from marimo._server.api.deps import TAB_HEADER, AppStateBase
from marimo._server.api.router import build_routes  # noqa: F401
from marimo._server.api.tools import TOOLS
from marimo._types.ids import SessionId
from tests.mcp_request import Called, called, request_headers, tool_payload

_PAIR = re.compile(r"/api/pair/notebooks/([^/]+)/(attachments/detach)")
_AI_MODELS = re.compile(r"/api/ai/models/([^/]+)")
_FILE_URI = "file:///"
# A file without a filename is sent under this name.
_NO_FILENAME = "file"


def _tool_call(url: str) -> tuple[str, dict[str, str]] | None:
    path = urlsplit(url).path
    start = path.find("/api/")
    if start == -1:
        start = path.find("/auth/token")
    if start == -1:
        return None
    path = path[start:]
    pair = _PAIR.fullmatch(path)
    if pair:
        name = "pair_notebooks_" + pair.group(2).replace("/", "_")
        return name, {"notebook_id": pair.group(1)}
    ai_models = _AI_MODELS.fullmatch(path)
    if ai_models:
        return "ai_models", {"providerName": unquote(ai_models.group(1))}
    name = re.sub(r"\W+", "_", path.removeprefix("/api/")).strip("_")
    return (name, {}) if name in TOOLS else None


def _response(
    outer: httpx.Response,
    name: str,
    request: httpx.Request,
    download: bool = False,
) -> httpx.Response:
    if outer.status_code != 200 or "result" not in outer.json():
        return outer
    result = outer.json()["result"]
    status = 200
    headers: dict[str, str] = {"content-type": "application/json"}
    content = result.get("content") or []
    resource = next(
        (
            item["resource"]
            for item in content
            if item.get("type") == "resource"
        ),
        None,
    )
    if result.get("isError"):
        text = content[0]["text"]
        try:
            problem = json.loads(text)
        except ValueError:
            problem = None
        if isinstance(problem, dict) and "status" in problem:
            status = problem["status"]
            detail = problem.get("detail", problem.get("title"))
            body = json.dumps({"detail": detail}).encode()
        else:
            status, body = 500, json.dumps({"detail": text}).encode()
    elif resource is not None:
        media_type = resource.get("mimeType", "application/octet-stream")
        body = base64.b64decode(resource["blob"])
        text = media_type.startswith("text/") or media_type.endswith(
            ("json", "xml", "javascript")
        )
        headers["content-type"] = (
            f"{media_type}; charset=utf-8" if text else media_type
        )
        filename = unquote(str(resource["uri"]).removeprefix(_FILE_URI))
        if filename and filename != _NO_FILENAME:
            kind = "attachment" if download or not text else "inline"
            headers["content-disposition"] = (
                f"{kind}; filename*=UTF-8''{quote(filename)}"
            )
    else:
        structured = result.get("structuredContent") or {}
        # The reply must be what the tool declares, as a generated client
        # checks before handing it to the caller.
        if (output := TOOLS[name].output) is not None:
            msgspec.convert(structured, output)
        body = json.dumps(structured).encode()
    # The call's own response may set the login cookie.
    cookies = [
        ("set-cookie", value) for value in outer.headers.get_list("set-cookie")
    ]
    return httpx.Response(
        status,
        headers=[*headers.items(), *cookies],
        content=body,
        request=request,
    )


_original_request = TestClient.request


def _request(self: TestClient, method: str, url: Any, **kwargs: Any) -> Any:
    full = self._merge_url(url)
    call = _tool_call(str(full))
    if call is None:
        return _original_request(self, method, url, **kwargs)
    name, params = call
    # The URL's query is the request's, not the tool's: a credential, or the
    # file that names the session. It stays on the URL of the call.
    query = dict(kwargs.pop("params", None) or {})
    query.update(
        pair.split("=", 1)
        for pair in urlsplit(str(url)).query.split("&")
        if "=" in pair
    )
    body = kwargs.pop("json", None)
    raw = kwargs.pop("content", None)
    if raw is not None:
        try:
            body = json.loads(raw)
        except ValueError:
            body = raw.decode() if isinstance(raw, bytes) else raw
    form = kwargs.pop("data", None)
    if form is not None:
        body = dict(form)
    headers = dict(kwargs.pop("headers", None) or {})
    arguments: Any
    if name == "pair_notebooks_messages":
        # The message is any JSON, carried whole.
        arguments = {**params, "message": body}
    elif body is None or isinstance(body, dict):
        arguments = {**params, **(body or {})}
    else:
        # Not an object: sent as it is, for the transport to refuse.
        arguments = body
    notebook_id = _tab_notebook(self, headers)
    if TOOLS[name].notebook and isinstance(arguments, dict) and notebook_id:
        arguments = {"notebook_id": notebook_id, **arguments}
    prefix = full.path.split("/api/")[0].split("/auth/")[0]
    outer = _original_request(
        self,
        "POST",
        f"{full.scheme}://{full.netloc.decode()}{prefix}/mcp"
        + (f"?{urlencode(query)}" if query else ""),
        json=tool_payload(name, arguments),
        headers={**request_headers("tools/call", name), **headers},
        **kwargs,
    )
    download = isinstance(body, dict) and bool(body.get("download"))
    return _response(outer, name, outer.request, download)


def _tab_notebook(client: TestClient, headers: dict[str, str]) -> str | None:
    """The notebook of the session the tab header names, if it has one."""
    if TAB_HEADER not in headers:
        return None
    state = AppStateBase.from_app(client.app)  # type: ignore[arg-type]
    session = state.session_manager.get_session(SessionId(headers[TAB_HEADER]))
    notebook = None if session is None else state.notebook_for_session(session)
    return None if notebook is None else notebook.id


def call_tool(
    client: TestClient,
    name: str,
    /,
    *,
    url: str = "/mcp",
    headers: dict[str, str] | None = None,
    **arguments: Any,
) -> Called:
    """Call a tool of the editor's MCP server at `url`, by its name."""
    response = _original_request(
        client,
        "POST",
        url,
        json=tool_payload(name, arguments),
        headers={**request_headers("tools/call", name), **(headers or {})},
    )
    return called(response.content)


def install() -> None:
    TestClient.request = _request  # type: ignore[method-assign]
