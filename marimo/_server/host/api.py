# Copyright 2026 Marimo. All rights reserved.
"""Handlers for the host's operations served over MCP."""

from __future__ import annotations

import threading
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import quote

import msgspec

from marimo import _loggers
from marimo._core import protocol
from marimo._core.errors import Conflict, Invalid, NotFound
from marimo._core.handlers import Context, HostHandlers, NotebookHandlers
from marimo._core.result import Ok
from marimo._server.api.auth import TOKEN_QUERY_PARAM
from marimo._server.api.deps import AppStateBase
from marimo._server.api.utils import format_url_host, open_url_in_browser
from marimo._server.tokens import AuthToken

if TYPE_CHECKING:
    from starlette.applications import Starlette

    from marimo._server.host.context import HostContext

LOGGER = _loggers.marimo_logger()
api = protocol.api


def _inside_project(path: str) -> Path:
    if "\x00" in path:
        raise Invalid("path must not contain NUL")
    relative = Path(path)
    if relative.is_absolute() or ".." in relative.parts:
        raise Invalid("path must stay in the project")
    return relative


@dataclass(frozen=True)
class ServerContext(Context):
    """A call to the server, with the app that received it."""

    app: Starlette | None = None


class _HostHandlers(HostHandlers[ServerContext]):
    """Catalog operations for notebooks kept as files."""

    def __init__(self, context: HostContext) -> None:
        self._context = context

    async def create(
        self, call: api.Host.Create.Call, _context: ServerContext
    ) -> api.Host.Create.Result:
        index = self._context.bridge.index
        if index.root is None or call.body.project_id != index.project_id:
            raise NotFound(f"No project {call.body.project_id}")
        if call.body.path is msgspec.UNSET:
            raise Invalid("path is required")
        name = call.body.name
        return Ok(
            await self._context.bridge.create(
                index.root / _inside_project(call.body.path),
                name=None if name is msgspec.UNSET else name,
                request_id=call.headers.idempotency_key,
            )
        )


class _NotebookHandlers(NotebookHandlers[ServerContext]):
    """Notebook operations, including those on the notebook's file."""

    def __init__(self, context: HostContext) -> None:
        super().__init__(context.bridge)
        self._context = context

    def _record(self, notebook_id: str) -> protocol.Notebook:
        record = self._context.bridge.host.notebooks.get(notebook_id)
        if record is None:
            raise NotFound(f"no notebook {notebook_id}")
        return record

    async def update(
        self, call: api.Notebook.Update.Call, _context: ServerContext
    ) -> api.Notebook.Update.Result:
        """Change a notebook's path or display name, preserving its runtime."""
        record = self._record(call.params.notebook_id)
        path, name = call.body.path, call.body.name
        if path is msgspec.UNSET and name is msgspec.UNSET:
            raise Invalid("path or name is required")
        index = self._context.bridge.index
        target = None
        if path is not msgspec.UNSET:
            if index.root is None:
                raise Conflict("The notebook has no file to move")
            target = index.root / _inside_project(path)
        return Ok(
            await self._context.bridge.update(
                record.id,
                target=target,
                name=None if name is msgspec.UNSET else name,
                request_id=call.headers.idempotency_key,
            )
        )

    async def delete(
        self, call: api.Notebook.Delete.Call, _context: ServerContext
    ) -> api.Notebook.Delete.Result:
        """Delete the notebook and its file if it has no runtime."""
        await self._context.bridge.delete(
            self._record(call.params.notebook_id).id,
            request_id=call.headers.idempotency_key,
        )
        return Ok(None)

    async def open(
        self, call: api.Notebook.Open.Call, context: ServerContext
    ) -> api.Notebook.Open.Result:
        """Open the notebook in the configured browser."""
        record = self._record(call.params.notebook_id)
        file = self._context.bridge.index.file_of(record.id)
        if file is None:
            raise Conflict("The notebook has no file to open")

        assert context.app is not None, "the server passes its app"
        state = AppStateBase.from_app(context.app)
        authority = f"{format_url_host(state.host, state.port)}:{state.port}"
        url = f"http://{authority}{state.base_url}/?file={quote(str(file))}"
        auth_token = state.session_manager.auth_token
        if not AuthToken.is_empty(auth_token):
            url += f"&{TOKEN_QUERY_PARAM}={quote(str(auth_token))}"
        browser = state.config_manager.get_config().server.browser
        # Keep blocking browser discovery off the event loop.
        threading.Thread(
            target=_open_quietly, args=(browser, url), daemon=True
        ).start()
        return Ok(protocol.OpenNotebookResponse(url=url))


def _open_quietly(browser: str, url: str) -> None:
    try:
        open_url_in_browser(browser, url)
    except Exception as e:
        LOGGER.warning("Could not open the notebook in a browser: %s", e)


def served(host: HostContext) -> api.Api[ServerContext]:
    """The host's operations, served by its handlers."""
    return api.Api(host=_HostHandlers(host), notebook=_NotebookHandlers(host))
