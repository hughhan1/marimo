# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import pytest
from starlette.exceptions import HTTPException
from starlette.testclient import TestClient

from marimo._config.manager import get_default_config_manager
from marimo._server.api.tools import TOOLS, after_reply, contract, tool
from marimo._server.main import create_starlette_app
from marimo._session.model import SessionMode
from tests._server.conftest import StarletteServerStateInit
from tests._server.mocks import get_mock_session_manager

if TYPE_CHECKING:
    from starlette.requests import Request

PROTOCOL_VERSION = "2026-07-28"
META = {
    "io.modelcontextprotocol/protocolVersion": PROTOCOL_VERSION,
    "io.modelcontextprotocol/clientInfo": {"name": "tests", "version": "0"},
    "io.modelcontextprotocol/clientCapabilities": {},
}


def _headers(
    method: str,
    name: str | None = None,
    extra: dict[str, str] | None = None,
) -> dict[str, str]:
    headers = {
        "Accept": "application/json, text/event-stream",
        "MCP-Protocol-Version": PROTOCOL_VERSION,
        "Mcp-Method": method,
        **(extra or {}),
    }
    if name is not None:
        headers["Mcp-Name"] = name
    return headers


def _make_app(
    *,
    mode: SessionMode = SessionMode.EDIT,
    enable_auth: bool = True,
    skew_protection: bool = True,
    allow_origins: tuple[str, ...] | None = None,
) -> tuple[Any, Any]:
    mgr = get_mock_session_manager(mode=mode)
    app = create_starlette_app(
        base_url="",
        host="127.0.0.1",
        enable_auth=enable_auth,
        skew_protection=skew_protection,
        allow_origins=allow_origins,
    )
    StarletteServerStateInit(
        port=1234,
        host="127.0.0.1",
        base_url="",
        asset_url=None,
        headless=True,
        quiet=True,
        session_manager=mgr,
        config_manager=get_default_config_manager(current_path=None),
        remote_url=None,
        mcp_server_enabled=False,
        skew_protection=skew_protection,
        enable_auth=enable_auth,
    ).apply(app.state)
    return app, mgr


@dataclass
class _EchoRequest:
    message: str


@dataclass
class _EchoResponse:
    echoed: str


@pytest.fixture
def sample_tools():
    ran_after: list[str] = []

    @tool("_test_echo", requires="read")
    async def _echo(*, request: Request, body: _EchoRequest) -> _EchoResponse:
        """Echo a message."""

        async def _after() -> None:
            ran_after.append(body.message)

        after_reply(request, _after)
        return _EchoResponse(echoed=body.message)

    @tool("_test_admin", requires="edit")
    def _admin(*, request: Request) -> None:
        """Edit-only tool."""
        del request
        raise HTTPException(status_code=409, detail="conflict")

    try:
        yield ran_after
    finally:
        TOOLS.pop("_test_echo", None)
        TOOLS.pop("_test_admin", None)
        contract.cache_clear()


def test_unauthenticated_requests_are_rejected(
    sample_tools: list[str],
) -> None:
    del sample_tools
    app, _ = _make_app(enable_auth=True, skew_protection=False)
    with TestClient(app) as client:
        for method in ("server/discover", "tools/list"):
            resp = client.post(
                "/api/mcp",
                headers=_headers(method),
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": method,
                    "params": {"_meta": META},
                },
            )
            assert resp.status_code == 401
        unk = client.post(
            "/api/mcp",
            headers=_headers("tools/call", "no_such_tool"),
            json={
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {
                    "name": "no_such_tool",
                    "arguments": {},
                    "_meta": META,
                },
            },
        )
        assert unk.status_code == 401


def test_tools_list_filters_by_caller_scope(sample_tools: list[str]) -> None:
    del sample_tools
    app, mgr = _make_app(mode=SessionMode.RUN, enable_auth=True)
    with TestClient(app) as client:
        resp = client.post(
            f"/api/mcp?access_token={mgr.auth_token}",
            headers=_headers("tools/list"),
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/list",
                "params": {"_meta": META},
            },
        )
        assert resp.status_code == 200, resp.text
        assert resp.headers["content-type"].startswith("application/json")
        names = {t["name"] for t in resp.json()["result"]["tools"]}
        assert "_test_echo" in names
        assert "_test_admin" not in names


def test_call_after_reply_and_error_mapping(sample_tools: list[str]) -> None:
    app, mgr = _make_app(mode=SessionMode.EDIT, enable_auth=True)
    with TestClient(app) as client:
        ok = client.post(
            f"/api/mcp?access_token={mgr.auth_token}",
            headers=_headers("tools/call", "_test_echo"),
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {
                    "name": "_test_echo",
                    "arguments": {"message": "hi"},
                    "_meta": META,
                },
            },
        )
        assert ok.status_code == 200, ok.text
        assert ok.json()["result"]["structuredContent"] == {"echoed": "hi"}
        assert sample_tools == ["hi"]

        err = client.post(
            f"/api/mcp?access_token={mgr.auth_token}",
            headers=_headers("tools/call", "_test_admin"),
            json={
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {
                    "name": "_test_admin",
                    "arguments": {},
                    "_meta": META,
                },
            },
        )
        assert err.status_code == 200, err.text
        res = err.json()["result"]
        assert res["isError"] is True
        assert json.loads(res["content"][0]["text"]) == {
            "status": 409,
            "detail": "conflict",
        }


def test_skew_protection_allows_non_browser_and_blocks_stale_browser(
    sample_tools: list[str],
) -> None:
    del sample_tools
    app, _ = _make_app(enable_auth=False, skew_protection=True)
    with TestClient(app) as client:
        no_tok = client.post(
            "/api/mcp",
            headers=_headers("tools/list"),
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/list",
                "params": {"_meta": META},
            },
        )
        assert no_tok.status_code == 200, no_tok.text

        stale = client.post(
            "/api/mcp",
            headers=_headers(
                "tools/list", extra={"Marimo-Server-Token": "stale"}
            ),
            json={
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/list",
                "params": {"_meta": META},
            },
        )
        assert stale.status_code == 401
        assert stale.json() == {"error": "Invalid server token"}


def test_origin_policy_respects_forwarded_proto_and_allow_origins(
    sample_tools: list[str],
) -> None:
    del sample_tools
    app, _ = _make_app(
        enable_auth=False,
        skew_protection=False,
        allow_origins=("https://proxy.example.com",),
    )
    with TestClient(app) as client:
        denied = client.post(
            "/api/mcp",
            headers=_headers(
                "tools/list",
                extra={
                    "Host": "127.0.0.1:1234",
                    "Origin": "https://evil.example.com",
                },
            ),
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/list",
                "params": {"_meta": META},
            },
        )
        assert denied.status_code == 403

        via_proxy = client.post(
            "/api/mcp",
            headers=_headers(
                "tools/list",
                extra={
                    "Host": "proxy.example.com",
                    "Origin": "https://proxy.example.com",
                },
            ),
            json={
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/list",
                "params": {"_meta": META},
            },
        )
        assert via_proxy.status_code == 200, via_proxy.text
