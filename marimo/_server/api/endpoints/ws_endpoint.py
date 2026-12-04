# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

from typing import TYPE_CHECKING

from marimo import _loggers
from marimo._server.api.deps import AppState
from marimo._server.api.endpoints.ws.ws_connection_validator import (
    WebSocketConnectionValidator,
)
from marimo._server.host import stream_options
from marimo._server.host.lifespan import ensure_host
from marimo._server.host.session import SessionEventStream
from marimo._server.router import APIRouter

if TYPE_CHECKING:
    from starlette.requests import Request
    from starlette.websockets import WebSocket

    from marimo._server.api.endpoints.ws.ws_connection_validator import (
        ConnectionParams,
    )

LOGGER = _loggers.marimo_logger()

router = APIRouter()


@router.websocket("/ws")
async def websocket_endpoint(
    websocket: WebSocket,
) -> None:
    """Main WebSocket endpoint for marimo sessions.

    responses:
        200:
            description: Websocket endpoint
    """
    app_state = AppState(websocket)
    validator = WebSocketConnectionValidator(websocket, app_state)

    # Validate authentication before proceeding
    if not await validator.validate_auth():
        return

    # Extract and validate connection parameters
    params = await validator.extract_connection_params()
    if params is None:
        return

    try:
        handler = await _session_events(websocket, params)
    except ValueError as exc:
        await websocket.close(code=1008, reason=str(exc))
        return
    await handler.start()


async def _session_events(
    connection: WebSocket | Request, params: ConnectionParams
) -> SessionEventStream:
    cursor = stream_options.cursor(connection)
    kinds = stream_options.kinds(connection)
    if "run_id" in connection.query_params:
        raise ValueError("Session streams do not support run_id filtering")
    context = await ensure_host(connection.app)
    return SessionEventStream(
        connection,
        notebook=None,
        bridge=context.bridge,
        manager=AppState(connection).session_manager,
        params=params,
        kinds=kinds,
        cursor=cursor,
    )
