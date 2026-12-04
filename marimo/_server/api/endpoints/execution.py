# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

from typing import TYPE_CHECKING
from uuid import uuid4

from starlette.authentication import requires

from marimo import _loggers
from marimo._ai._tools.types import CodeExecutionResult
from marimo._messaging.input import InputReply
from marimo._runtime.commands import (
    DebugCellCommand,
    ExecuteScratchpadCommand,
    HTTPRequest,
    SetBreakpointsCommand,
    UpdateUIElementCommand,
)
from marimo._server.api.deps import AppState
from marimo._server.api.tools import tool
from marimo._server.api.utils import (
    dispatch_control_request,
    enforce_consumer_capability,
    get_code_mode_credentials,
)
from marimo._server.models.models import (
    DebugCellRequest,
    ExecuteScratchpadRequest,
    InvokeFunctionRequest,
    KernelStatusResponse,
    ModelRequest,
    PdbInputReplyRequest,
    SetBreakpointsRequest,
    SuccessResponse,
)
from marimo._server.uvicorn_utils import close_uvicorn
from marimo._session.consumer_policy import (
    TakeoverDecision,
    can_take_over_editing,
)
from marimo._session.requests import (
    InstantiateNotebookRequest,
    UpdateUIElementValuesRequest,
)
from marimo._session.types import KernelState
from marimo._utils.http import HTTPException

if TYPE_CHECKING:
    from starlette.requests import Request

LOGGER = _loggers.marimo_logger()


@tool("kernel_set_ui_element_value", notebook="required")
@requires("read")
async def set_ui_element_values(
    *,
    request: Request,
    body: UpdateUIElementValuesRequest,
) -> SuccessResponse:
    """Set UI elements' values, which runs the cells that read them."""
    app_state = AppState(request)
    command = UpdateUIElementCommand(
        object_ids=body.object_ids,
        values=body.values,
        token=str(uuid4()),
        request=HTTPRequest.from_request(request),
    )
    enforce_consumer_capability(app_state, command)
    app_state.require_current_session().put_control_request(
        command, from_consumer_id=app_state.tab
    )

    return SuccessResponse()


@tool("kernel_set_model_value", notebook="required")
@requires("read")
async def set_model_values(
    *,
    request: Request,
    body: ModelRequest,
) -> SuccessResponse:
    """Send a model message to the kernel's widget."""
    return await dispatch_control_request(request, body)


@tool("kernel_instantiate", notebook="required")
@requires("edit")
async def instantiate(
    *,
    request: Request,
    body: InstantiateNotebookRequest,
) -> SuccessResponse:
    """Start the notebook with its UI elements' initial values."""
    app_state = AppState(request)
    app_state.require_current_session().instantiate(
        body,
        http_request=HTTPRequest.from_request(request),
    )

    return SuccessResponse()


@tool("kernel_function_call", notebook="required")
@requires("read")
async def function_call(
    *,
    request: Request,
    body: InvokeFunctionRequest,
) -> SuccessResponse:
    """Call a function a UI element registered with the kernel."""
    return await dispatch_control_request(request, body)


@tool("kernel_status", notebook="required")
@requires("edit")
async def kernel_status(
    *,
    request: Request,
) -> KernelStatusResponse:
    """Report whether the kernel is stopped, idle or running cells."""
    app_state = AppState(request)
    session = app_state.require_current_session()

    if session.kernel_state() in (
        KernelState.STOPPED,
        KernelState.NOT_STARTED,
    ):
        return KernelStatusResponse(state="stopped")

    is_running = any(
        notification.status in ("queued", "running")
        for notification in session.session_view.cell_notifications.values()
    )
    return KernelStatusResponse(state="running" if is_running else "idle")


@tool("kernel_execute", notebook="optional", model_visible=True)
@requires("edit")
async def execute_code(
    *,
    request: Request,
    body: ExecuteScratchpadRequest,
) -> CodeExecutionResult:
    """Run Python synchronously in the live notebook kernel's scratchpad (supports `marimo._code_mode`). Omit `notebook_id` when a single notebook is open."""
    from marimo._server.scratchpad import run_scratchpad_code

    app_state = AppState(request)
    session = app_state.get_current_session()
    if session is None:
        sessions = list(app_state.session_manager.sessions.values())
        if len(sessions) == 1:
            session = sessions[0]
        elif not sessions:
            raise HTTPException(
                status_code=409,
                detail="No running notebook session. Open a notebook in the browser first.",
            )
        else:
            raise HTTPException(
                status_code=400,
                detail="Multiple notebooks are open; pass notebook_id (from catalog.read or get_active_notebooks).",
            )
    server_url, auth_token = get_code_mode_credentials(app_state, request)
    return await run_scratchpad_code(
        session,
        request,
        code=body.code,
        server_url=server_url,
        auth_token=auth_token,
        timeout=None,
    )


@tool("kernel_scratchpad_run", notebook="required")
@requires("edit")
async def run_scratchpad(
    *,
    request: Request,
    body: ExecuteScratchpadRequest,
) -> SuccessResponse:
    """Run code in the scratchpad, outside the notebook's cells."""
    return await dispatch_control_request(
        request,
        ExecuteScratchpadCommand(
            code=body.code, request=HTTPRequest.from_request(request)
        ),
    )


@tool("kernel_pdb_pm", notebook="required")
@requires("edit")
async def run_post_mortem(
    *,
    request: Request,
    body: DebugCellRequest,
) -> SuccessResponse:
    """Start a post-mortem debugger on a cell's last error."""
    return await dispatch_control_request(
        request,
        DebugCellCommand(
            cell_id=body.cell_id, request=HTTPRequest.from_request(request)
        ),
    )


@tool("kernel_pdb_reply", notebook="required")
@requires("edit")
async def reply_pdb(
    *,
    request: Request,
    body: PdbInputReplyRequest,
) -> SuccessResponse:
    """Deliver a command to the pending post-mortem debugger prompt."""
    state = AppState(request)
    enforce_consumer_capability(state, DebugCellCommand)
    session = state.require_current_session()
    prompt = session.session_view.pending_pdb_input
    if (
        prompt is None
        or prompt.cell_id != body.cell_id
        or prompt.input_id != body.input_id
        or session.kernel_state() != KernelState.RUNNING
    ):
        raise HTTPException(409, "This debugger prompt is no longer pending.")
    session.reply_input(InputReply(body.input_id, body.value))
    session.session_view.pending_pdb_input = None
    return SuccessResponse()


@tool("kernel_pdb_breakpoints", notebook="required")
@requires("edit")
async def set_breakpoints(
    *,
    request: Request,
    body: SetBreakpointsRequest,
) -> SuccessResponse:
    """Set the debugger's breakpoints in a cell."""
    return await dispatch_control_request(
        request,
        SetBreakpointsCommand(
            breakpoints=body.breakpoints,
            request=HTTPRequest.from_request(request),
        ),
    )


@tool("kernel_restart_session", notebook="required")
@requires("edit")
async def restart_session(
    *,
    request: Request,
) -> SuccessResponse:
    """Close the session so the client's reload starts a fresh kernel."""
    app_state = AppState(request)
    session_manager = app_state.session_manager

    # This just closes the session, and the frontend will
    # do a full reload, which will restart the session.
    session_manager.close_session(app_state.require_current_session_id())
    return SuccessResponse()


@tool("kernel_shutdown", notebook="optional")
@requires("edit")
async def shutdown(
    *,
    request: Request,
) -> SuccessResponse:
    """Shut down the session, and the server when it was the last one."""
    LOGGER.debug("Received shutdown request")
    app_state = AppState(request)
    session_manager = app_state.session_manager
    workspace = session_manager.workspace

    async def shutdown_server() -> None:
        await app_state.session_manager.shutdown()
        close_uvicorn(app_state.server)

    # If we are only operating on a single file (new or explicit file),
    # and there are no other sessions (user may have opened another notebook
    # from the file explorer) then we should shutdown the whole server
    key = workspace.get_unique_file_key()
    if key and len(session_manager.sessions) <= 1:
        await shutdown_server()
        return SuccessResponse()

    # Otherwise, get the session
    session_id = app_state.get_current_session_id()
    if not session_id:
        await shutdown_server()
        return SuccessResponse()

    was_shutdown = session_manager.close_session(session_id)
    if not was_shutdown:
        await shutdown_server()

    return SuccessResponse()


@tool("kernel_takeover", notebook="required")
@requires("edit")
async def takeover_endpoint(
    *,
    request: Request,
) -> SuccessResponse:
    """Make the calling client the notebook's editor."""
    app_state = AppState(request)
    tab = app_state.tab
    session = app_state.require_current_session()
    caller = None if tab is None else session.room.get_consumer(tab)
    if caller is None:
        raise HTTPException(
            status_code=400, detail="Cannot take over session."
        )

    takeover_decision = can_take_over_editing(session, caller.consumer_id)
    if takeover_decision != TakeoverDecision.ALLOW:
        LOGGER.debug("Takeover denied by policy for consumer %s", tab)
        raise HTTPException(
            status_code=403, detail="Not allowed to take over session."
        )

    session.room.promote_consumer_to_main(caller)

    return SuccessResponse()
