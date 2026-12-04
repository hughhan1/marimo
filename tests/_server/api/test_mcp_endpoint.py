# Copyright 2026 Marimo. All rights reserved.
"""The unified `/mcp` endpoint: Host tools, inspection tools, `kernel_execute`, events, and skills."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from marimo._server.api.tools import TOOLS as EDITOR_TOOLS
from marimo._server.host.tools import HOST_TOOLS
from tests._server.api.endpoints.ws_helpers import receive_until
from tests._server.mocks import (
    await_host_startup,
    get_single_notebook_id,
    token_header,
)
from tests.mcp_request import (
    called,
    request_headers,
    request_meta,
    tool_payload,
)

if TYPE_CHECKING:
    from starlette.testclient import TestClient

HEADERS = {"Marimo-Session-Id": "123", **token_header("fake-token")}
ASSISTANT_TOOLS = {
    "get_active_notebooks",
    "get_cell_dependency_graph",
    "get_cell_outputs",
    "get_cell_runtime_data",
    "get_database_tables",
    "get_lightweight_cell_map",
    "get_marimo_rules",
    "get_notebook_errors",
    "get_tables_and_variables",
    "lint_notebook",
}


def _rpc(
    client: TestClient,
    payload: dict[str, Any],
    *,
    status: int = 200,
    headers: dict[str, str] | None = None,
) -> dict[str, Any]:
    params = payload.setdefault("params", {})
    params.setdefault("_meta", request_meta())
    sent = {
        **(HEADERS if headers is None else headers),
        **request_headers(payload["method"], params.get("name")),
    }
    response = client.post("/mcp", json=payload, headers=sent)
    assert response.status_code == status, response.text
    return response.json()  # type: ignore[no-any-return]


def test_discover_and_list_agent_tools(client: TestClient) -> None:
    discover = _rpc(
        client, {"jsonrpc": "2.0", "id": 1, "method": "server/discover"}
    )["result"]
    assert discover["supportedVersions"] == ["2026-07-28"]

    tools = _rpc(
        client,
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        headers={"Authorization": "Bearer fake-token"},
    )["result"]["tools"]
    names = {tool["name"] for tool in tools}
    expected = ASSISTANT_TOOLS | HOST_TOOLS.keys() | {"kernel_execute"}
    assert names == expected
    assert all("_meta" not in tool for tool in tools)
    assert all(tool["description"] for tool in tools)
    assert EDITOR_TOOLS["kernel_execute"].model_visible is True


def test_kernel_execute_runs_in_live_notebook(client: TestClient) -> None:
    token = token_header("fake-token")
    with client.websocket_connect(
        "/ws?session_id=page", headers=token
    ) as page:
        receive_until("kernel-ready", page)
        await_host_startup(client, page)
        notebook_id = get_single_notebook_id(client)

        response = client.post(
            "/mcp",
            json={
                **tool_payload(
                    "kernel_execute",
                    {"notebook_id": notebook_id, "code": "print(1 + 2)"},
                ),
            },
            headers={
                **token,
                **request_headers("tools/call", "kernel_execute"),
            },
        )
        assert response.status_code == 200, (response.headers, response.text)
        body = response.content
        if response.headers.get("content-type", "").startswith(
            "text/event-stream"
        ):
            for line in response.text.splitlines():
                if line.startswith("data: "):
                    body = line.removeprefix("data: ").encode()
                    break
        result = called(body)
        assert result.ok, result.problem
        assert result.data["success"] is True
        assert "3" in "".join(result.data["stdout"])


def test_skills_over_mcp_serves_marimo_pair_skill(client: TestClient) -> None:
    listed = _rpc(
        client, {"jsonrpc": "2.0", "id": 1, "method": "skills/list"}
    )["result"]["skills"]
    assert any(skill["name"] == "marimo-pair" for skill in listed)

    fetched = _rpc(
        client,
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "skills/get",
            "params": {"name": "marimo-pair"},
        },
    )["result"]["skill"]
    assert fetched["uri"] == "skill://marimo-pair/SKILL.md"
    assert "skill://marimo-pair/references/gotchas.md" in fetched["resources"]

    resources = _rpc(
        client, {"jsonrpc": "2.0", "id": 3, "method": "resources/list"}
    )["result"]["resources"]
    assert any(r["uri"] == "skill://marimo-pair/SKILL.md" for r in resources)

    read = _rpc(
        client,
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "resources/read",
            "params": {"uri": "skill://marimo-pair/SKILL.md"},
        },
        headers={"Mcp-Name": "skill://marimo-pair/SKILL.md"},
    )["result"]["contents"]
    assert "marimo._code_mode" in read[0]["text"]


def test_mcp_2025_11_25_client_handshake_and_tools(
    client: TestClient,
) -> None:
    def post_legacy(payload: dict[str, Any]) -> dict[str, Any]:
        response = client.post(
            "/mcp",
            json=payload,
            headers={
                "Authorization": HEADERS["Authorization"],
                "Accept": "application/json, text/event-stream",
                "MCP-Protocol-Version": "2025-11-25",
            },
        )
        assert response.status_code == 200, response.text
        for line in response.text.splitlines():
            if line.startswith("data: "):
                return json.loads(line[6:])
        return response.json()

    init = post_legacy(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-11-25",
                "capabilities": {},
                "clientInfo": {"name": "claude-code", "version": "1.0"},
            },
        }
    )["result"]
    assert "kernel_execute" in init["instructions"]

    listed = post_legacy(
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}
    )["result"]["tools"]
    names = {tool["name"] for tool in listed}
    assert "kernel_execute" in names
    assert "runtime.start" in names
    for tool in listed:
        if "outputSchema" in tool:
            assert tool["outputSchema"]["type"] == "object", tool["name"]

    rules = post_legacy(
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "get_marimo_rules", "arguments": {}},
        }
    )["result"]
    assert rules["isError"] is False
    assert (
        json.loads(rules["content"][0]["text"]) == rules["structuredContent"]
    )

    skills = post_legacy(
        {"jsonrpc": "2.0", "id": 4, "method": "skills/list", "params": {}}
    )["result"]["skills"]
    assert any(skill["name"] == "marimo-pair" for skill in skills)
