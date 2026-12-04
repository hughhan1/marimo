# Copyright 2026 Marimo. All rights reserved.
"""Shared state for host API routes."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from marimo._core import protocol
from marimo._core.operations import Mutations
from marimo._server.host.notebook_api import ServerContext, served

if TYPE_CHECKING:
    from starlette.requests import HTTPConnection

    from marimo._server.host.bridge import SessionBridge


@dataclass
class HostContext:
    """Host API token, address, session bridge, retry receipts and handlers."""

    bridge: SessionBridge
    token: str
    port: int
    mutations: Mutations = field(init=False)
    api: protocol.api.Api[ServerContext] = field(init=False)

    def __post_init__(self) -> None:
        self.mutations = Mutations(self.bridge.host)
        self.api = served(self)


def host_context(request: HTTPConnection) -> HostContext:
    """The host the editor serves while it runs."""
    context: HostContext | None = getattr(
        request.app.state, "host_context", None
    )
    assert context is not None, "The editor serves the host while it runs"
    return context
