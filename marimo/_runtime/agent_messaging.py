# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass, field
from http.client import HTTPConnection
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

import msgspec

from marimo._messaging.messages import AGENT_MESSAGE_V1, AgentMessage
from marimo._types.ids import StableSessionId
from marimo._utils.requests import RequestError

_TIMEOUT_SECONDS = 30.0
_MCP_PROTOCOL_VERSION = "2026-07-28"
_MCP_META = {
    "io.modelcontextprotocol/protocolVersion": _MCP_PROTOCOL_VERSION,
    "io.modelcontextprotocol/clientInfo": {
        "name": "marimo-runtime",
        "version": "0.0.0",
    },
    "io.modelcontextprotocol/clientCapabilities": {},
}


class _SessionInfo(msgspec.Struct):
    session_id: StableSessionId
    notebook_id: str | None


@dataclass(frozen=True)
class AgentConnection:
    url: str
    session_id: StableSessionId
    auth_token: str = field(repr=False)
    server_token: str = field(repr=False)

    def publish(self, message: AgentMessage) -> str:
        url = urlsplit(self.url)
        if url.scheme != "http" or url.hostname is None:
            raise ValueError("Invalid editor URL for agent messaging.")
        headers: dict[str, str] = {}
        if self.auth_token:
            headers["Authorization"] = f"Bearer {self.auth_token}"
        # Editor credentials must go directly to the configured server.
        with closing(
            HTTPConnection(url.hostname, url.port, timeout=_TIMEOUT_SECONDS)
        ) as connection:
            notebook_id = self._notebook_id(connection, url.path, headers)
            message_id = str(uuid4())
            self._call_tool(
                connection,
                url.path,
                {**headers, "Marimo-Server-Token": self.server_token},
                "notebook.emit",
                {
                    "notebook_id": notebook_id,
                    "idempotency_key": message_id,
                    "type": AGENT_MESSAGE_V1,
                    "data": msgspec.to_builtins(message),
                },
                "Emit failed",
            )
        return message_id

    def _call_tool(
        self,
        connection: HTTPConnection,
        base_path: str,
        headers: dict[str, str],
        name: str,
        arguments: dict[str, Any],
        error_prefix: str,
    ) -> dict[str, Any]:
        mcp_path = f"{base_path.rstrip('/')}/mcp"
        connection.request(
            "POST",
            mcp_path,
            body=msgspec.json.encode(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {
                        "name": name,
                        "arguments": arguments,
                        "_meta": _MCP_META,
                    },
                }
            ),
            headers={
                **headers,
                "Content-Type": "application/json",
                "Accept": "application/json, text/event-stream",
                "MCP-Protocol-Version": _MCP_PROTOCOL_VERSION,
                "Mcp-Method": "tools/call",
                "Mcp-Name": name,
            },
        )
        with connection.getresponse() as response:
            raw = response.read()
            if response.status != 200:
                raise RequestError(
                    f"{error_prefix}: HTTP {response.status} {response.reason}"
                )
        payload = msgspec.json.decode(raw)
        result = payload.get("result")
        if not isinstance(result, dict) or result.get("isError"):
            raise RequestError(f"{error_prefix}: {result}")
        structured = result.get("structuredContent")
        return structured if isinstance(structured, dict) else {}

    def _notebook_id(
        self,
        connection: HTTPConnection,
        base_path: str,
        headers: dict[str, str],
    ) -> str:
        raw_sessions = self._call_tool(
            connection,
            base_path,
            headers,
            "sessions",
            {},
            "Session lookup failed",
        )
        sessions = msgspec.convert(raw_sessions, type=dict[str, _SessionInfo])
        for session in sessions.values():
            if session.session_id == self.session_id and session.notebook_id:
                return session.notebook_id
        raise RuntimeError("This session has no host notebook.")
