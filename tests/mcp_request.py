# Copyright 2026 Marimo. All rights reserved.
"""Call a running marimo server's tools, and follow its sessions, from a test."""

from __future__ import annotations

import json
import urllib.request
from typing import TYPE_CHECKING, Any, NamedTuple

from holon.ext.events import FORBIDDEN

from marimo._server.codes import WebSocketCloseReason, WebSocketCodes

if TYPE_CHECKING:
    from typing import Self

PROTOCOL_VERSION = "2026-07-28"


def request_meta() -> dict[str, Any]:
    """The metadata every request must carry."""
    return {
        "io.modelcontextprotocol/protocolVersion": PROTOCOL_VERSION,
        "io.modelcontextprotocol/clientInfo": {
            "name": "tests",
            "version": "0",
        },
        "io.modelcontextprotocol/clientCapabilities": {},
    }


def request_headers(method: str, name: str | None = None) -> dict[str, str]:
    """The headers that mirror a request's method and, for a call, its tool."""
    headers = {
        "Accept": "application/json, text/event-stream",
        "MCP-Protocol-Version": PROTOCOL_VERSION,
        "Mcp-Method": method,
    }
    if name is not None:
        headers["Mcp-Name"] = name
    return headers


def tool_payload(
    name: str, arguments: dict[str, Any] | None = None
) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {
            "name": name,
            "arguments": arguments or {},
            "_meta": request_meta(),
        },
    }


def tool_request(
    url: str,
    name: str,
    arguments: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
) -> urllib.request.Request:
    """A call to a tool at the MCP endpoint below the server's `url`."""
    return urllib.request.Request(
        f"{url}/mcp",
        method="POST",
        data=json.dumps(tool_payload(name, arguments)).encode(),
        headers={
            "Content-Type": "application/json",
            **request_headers("tools/call", name),
            **(headers or {}),
        },
    )


def tool_result(response: Any) -> dict[str, Any]:
    result: dict[str, Any] = json.load(response)["result"]
    return result


def tool_problem(result: dict[str, Any]) -> dict[str, Any] | None:
    """The problem a failed call's result carries, None for a success."""
    if not result.get("isError"):
        return None
    problem: dict[str, Any] = json.loads(result["content"][0]["text"])
    return problem


class Called(NamedTuple):
    """A tool call's outcome: its result's data, or the problem that failed it."""

    ok: bool
    data: Any = None
    problem: Any = None


def called(body: bytes) -> Called:
    """The outcome of a `tools/call` the server answered with `body`.

    A call refused before it reaches the transport, such as one without the
    server's credentials, fails with the response's own body, and one the
    transport refuses with its JSON-RPC error.
    """
    message = json.loads(body)
    if "jsonrpc" not in message:
        return Called(False, problem=message)
    if "error" in message:
        return Called(False, problem=message["error"])
    result = message["result"]
    problem = tool_problem(result)
    if problem is not None:
        return Called(False, problem=problem)
    return Called(True, data=result["structuredContent"])


def tool_status(result: dict[str, Any]) -> int:
    """The status a result stands for: its problem's, or 200 for a success."""
    problem = tool_problem(result)
    return 200 if problem is None else int(problem["status"])


class SessionClosed(Exception):
    """A session's event stream ended, with the code and reason it gave.

    `error` is the JSON-RPC error it ended with, if it ended with one.
    """

    def __init__(
        self,
        code: int,
        reason: str = "",
        error: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(code, reason)
        self.code = code
        self.reason = reason
        self.error = error


def _closed(error: dict[str, Any]) -> SessionClosed:
    data = error.get("data") or {}
    if error.get("code") == FORBIDDEN and "reason" not in data:
        return SessionClosed(
            WebSocketCodes.UNAUTHORIZED,
            WebSocketCloseReason.UNAUTHORIZED,
            error,
        )
    return SessionClosed(
        WebSocketCodes.UNEXPECTED_ERROR,
        str(data.get("reason", error.get("message", error.get("detail", "")))),
        error,
    )


def stream_headers(name: str) -> dict[str, str]:
    """The headers of a subscription to the event `name`, which streams."""
    return request_headers("events/stream", name)


def stream_payload(
    name: str, arguments: dict[str, Any], cursor: str | None = None
) -> dict[str, Any]:
    """A subscription to the event `name`, pushed on the request's stream."""
    return {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "events/stream",
        "params": {
            "name": name,
            "arguments": arguments,
            "cursor": cursor,
            "_meta": request_meta(),
        },
    }


def session_state(body: bytes) -> tuple[list[str], str | SessionClosed]:
    """A session's state, as `session_state` answered with `body`.

    The frames that build the page, then the cursor to follow it from, or
    how the session refused the page.
    """
    outcome = called(body)
    if not outcome.ok:
        problem = outcome.problem or {}
        if problem.get("status") in (401, 403):
            return [], SessionClosed(
                WebSocketCodes.UNAUTHORIZED, WebSocketCloseReason.UNAUTHORIZED
            )
        return [], _closed(problem)
    frames = [json.dumps(event) for event in outcome.data["events"]]
    if outcome.data.get("closed") is not None:
        return frames, SessionClosed(
            WebSocketCodes.UNEXPECTED_ERROR, outcome.data["closed"]
        )
    return frames, str(outcome.data["cursor"])


def stream_frame(method: str, params: dict[str, Any]) -> bytes:
    """One frame of an `events/stream` response: an events notification."""
    message = {
        "jsonrpc": "2.0",
        "method": f"notifications/events/{method}",
        "params": params,
    }
    return f"event: message\ndata: {json.dumps(message)}\n\n".encode()


def session_message(message: dict[str, Any]) -> str | SessionClosed | None:
    """One message of a `session` stream: a frame's text, or how it ended."""
    params = message.get("params", {})
    if message.get("method") == "notifications/events/event":
        return json.dumps(params["data"])
    if message.get("method") == "notifications/events/terminated":
        return _closed(params.get("error") or {})
    if "error" in message:
        return _closed(message["error"])
    if "result" in message:
        return SessionClosed(WebSocketCodes.NORMAL_CLOSE)
    return None


class SessionEvents:
    """A session on a running server, followed through its `/ws` socket."""

    def __init__(
        self,
        url: str,
        arguments: dict[str, Any],
        headers: dict[str, str] | None = None,
        timeout: float = 5.0,
    ) -> None:
        from urllib.parse import urlencode

        import websockets.sync.client

        ws_url = url.replace("http://", "ws://", 1).replace(
            "https://", "wss://", 1
        )
        self._ws = websockets.sync.client.connect(
            f"{ws_url}/ws?{urlencode(arguments)}",
            additional_headers=headers or {},
            open_timeout=timeout,
        )

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def recv(self, timeout: float | None = None) -> str:
        from websockets.exceptions import ConnectionClosed

        try:
            data = self._ws.recv(timeout=timeout)
        except ConnectionClosed as exc:
            code = exc.rcvd.code if exc.rcvd else WebSocketCodes.NORMAL_CLOSE
            reason = exc.rcvd.reason if exc.rcvd else ""
            raise SessionClosed(code, reason) from None
        return data if isinstance(data, str) else data.decode()

    def close(self) -> None:
        """Close the session socket."""
        self._ws.close()


def connect_session(
    url: str,
    session_id: str,
    *,
    file: str | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = 5.0,
) -> SessionEvents:
    """Follow a session on the server at `url`, as its page does."""
    arguments: dict[str, Any] = {"session_id": session_id}
    if file is not None:
        arguments["file"] = file
    return SessionEvents(url, arguments, headers, timeout)
