# Copyright 2026 Marimo. All rights reserved.
"""The Host Protocol's tools, served at the server's MCP endpoint.

Each operation in `marimo._core.protocol.api.OPERATIONS` is projected to a flat
MCP tool whose arguments combine its `params`, `headers`, and `body` fields,
plus stateless `catalog.read` and `notebook.read` snapshots.
"""

from __future__ import annotations

from typing import (
    TYPE_CHECKING,
    Any,
    Final,
    NamedTuple,
    TypeGuard,
    cast,
    get_args,
    get_origin,
)

import msgspec

from marimo import _loggers
from marimo._core import protocol
from marimo._core.errors import HostError
from marimo._core.handlers import dispatch
from marimo._core.operations import problem
from marimo._runtime.commands import HTTPRequest
from marimo._server.api.auth import bearer_matches
from marimo._server.api.deps import AppState
from marimo._server.api.utils import tab_capabilities
from marimo._server.host.context import host_context
from marimo._server.host.notebook_api import ServerContext

if TYPE_CHECKING:
    from starlette.requests import Request


LOGGER = _loggers.marimo_logger()
api = protocol.api


class HostTool(NamedTuple):
    title: str
    description: str
    arguments: type[msgspec.Struct]
    result: type[Any] | None


class ReadCatalogRequest(
    msgspec.Struct, frozen=True, forbid_unknown_fields=True
):
    """Read the catalog up to `ready` without holding an event stream."""

    cursor: str | msgspec.UnsetType = msgspec.UNSET
    kinds: tuple[protocol.ObjectKind, ...] | msgspec.UnsetType = msgspec.UNSET


class CatalogRead(msgspec.Struct, frozen=True):
    """Catalog events up to and including `ready`."""

    events: tuple[protocol.CatalogStreamEvent, ...]


class ReadNotebookRequest(
    msgspec.Struct, frozen=True, forbid_unknown_fields=True
):
    """Read a notebook up to `ready` without holding an event stream."""

    notebook_id: protocol.NotebookId
    cursor: str | msgspec.UnsetType = msgspec.UNSET
    kinds: tuple[protocol.ObjectKind, ...] | msgspec.UnsetType = msgspec.UNSET
    run_id: str | msgspec.UnsetType = msgspec.UNSET


class NotebookRead(msgspec.Struct, frozen=True):
    """Notebook events up to and including `ready`."""

    events: tuple[protocol.NotebookStreamEvent, ...]


def _flat_struct(operation: api.Operation) -> type[msgspec.Struct]:
    """Flatten an operation's `params`, `headers`, and `body` into one struct."""
    call_fields = {
        f.name: f.type for f in msgspec.structs.fields(operation.Call)
    }
    required: list[tuple[str, Any]] = []
    optional: list[tuple[str, Any, Any]] = []
    for section in ("params", "headers", "body"):
        section_type = call_fields.get(section)
        if section_type is None:
            continue
        for member in msgspec.structs.fields(section_type):
            if member.default is msgspec.NODEFAULT:
                required.append((member.name, member.type))
            else:
                optional.append((member.name, member.type, member.default))
    struct_name = (
        "".join(part.capitalize() for part in operation.ID.split("."))
        + "Arguments"
    )
    return msgspec.defstruct(
        struct_name,
        [*required, *optional],
        frozen=True,
        forbid_unknown_fields=True,
    )


def _ok_type(operation: api.Operation) -> type[Any] | None:
    """Extract the `Ok[T]` payload type from an operation's `Result` alias."""
    for branch in get_args(operation.Result):
        args = get_args(branch)
        origin = getattr(branch, "__origin__", None)
        if args and getattr(origin, "__name__", None) == "Ok":
            inner = args[0]
            if get_origin(inner) is tuple:
                tuple_args = get_args(inner)
                if len(tuple_args) == 2:
                    inner = tuple_args[1]
            return None if inner is type(None) else cast(type[Any], inner)
    return None


def _to_call(operation: api.Operation, flat: msgspec.Struct) -> api.Call:
    """Reassemble a protocol `Call` from a validated flat arguments struct."""
    call_fields = {
        f.name: f.type for f in msgspec.structs.fields(operation.Call)
    }
    parts: dict[str, Any] = {"operation": operation.ID}
    for section in ("params", "headers", "body"):
        section_type = call_fields.get(section)
        if section_type is None:
            continue
        section_values: dict[str, Any] = {}
        for member in msgspec.structs.fields(section_type):
            value = getattr(flat, member.name)
            if value is not msgspec.UNSET:
                section_values[member.encode_name] = value
        parts[section] = section_values
    return cast(api.Call, msgspec.convert(parts, type=operation.Call))


_OPERATIONS: Final[dict[str, api.Operation]] = {
    op.ID: op for op in api.OPERATIONS
}

HOST_TOOLS: Final[dict[str, HostTool]] = {
    "catalog.read": HostTool(
        "Read the catalog",
        "Returns what the `catalog` event sends up to and including `ready`, "
        "without holding a stream open.",
        ReadCatalogRequest,
        CatalogRead,
    ),
    "notebook.read": HostTool(
        "Read a notebook",
        "Returns what the `notebook` event sends up to and including `ready`, "
        "without holding a stream open or attaching a client.",
        ReadNotebookRequest,
        NotebookRead,
    ),
    **{
        op.ID: HostTool(
            op.ID,
            (op.__doc__ or op.ID).strip(),
            _flat_struct(op),
            _ok_type(op),
        )
        for op in api.OPERATIONS
    },
}

_CATALOG_STREAM: Final = get_args(get_args(protocol.CatalogStreamEvent)[0])
_NOTEBOOK_STREAM: Final = get_args(get_args(protocol.NotebookStreamEvent)[0])


def _on_catalog_stream(
    event: object,
) -> TypeGuard[protocol.CatalogStreamEvent]:
    return isinstance(event, _CATALOG_STREAM)


def _on_notebook_stream(
    event: object,
) -> TypeGuard[protocol.NotebookStreamEvent]:
    return isinstance(event, _NOTEBOOK_STREAM)


async def _read_catalog(
    request: Request, args: ReadCatalogRequest
) -> CatalogRead:
    bridge = host_context(request).bridge
    await bridge.refresh()
    events = bridge.host.events(
        None if args.cursor is msgspec.UNSET else args.cursor,
        kinds=None if args.kinds is msgspec.UNSET else set(args.kinds),
    )
    return CatalogRead(
        events=tuple(
            event.event for event in events if _on_catalog_stream(event.event)
        )
    )


async def _read_notebook(
    request: Request, args: ReadNotebookRequest
) -> NotebookRead:
    bridge = host_context(request).bridge
    notebook = await bridge.host.notebook(args.notebook_id)
    events = bridge.host.events(
        None if args.cursor is msgspec.UNSET else args.cursor,
        notebook_id=notebook.id,
        kinds=None if args.kinds is msgspec.UNSET else set(args.kinds),
        run_id=None if args.run_id is msgspec.UNSET else args.run_id,
    )
    return NotebookRead(
        events=tuple(
            event.event for event in events if _on_notebook_stream(event.event)
        )
    )


async def call(
    request: Request, name: str, arguments: object
) -> msgspec.Struct | None:
    """Serve one of the host's tools for `request`.

    A failure the host did not expect is an internal problem, which names
    nothing of its cause.
    """
    if "edit" not in request.auth.scopes:
        return problem("forbidden", "This editor cannot edit notebooks")
    try:
        return await _serve(request, name, arguments)
    except HostError as error:
        return error.problem()
    except Exception:
        LOGGER.exception("The host failed on %s", name)
        return problem("internal", "The host failed")


async def _serve(
    request: Request, name: str, arguments: object
) -> msgspec.Struct | None:
    spec = HOST_TOOLS[name]
    try:
        flat = msgspec.convert(arguments, spec.arguments)
    except msgspec.ValidationError as e:
        return problem("invalid-request", str(e))

    if name == "catalog.read":
        assert isinstance(flat, ReadCatalogRequest)
        return await _read_catalog(request, flat)
    if name == "notebook.read":
        assert isinstance(flat, ReadNotebookRequest)
        return await _read_notebook(request, flat)

    context = host_context(request)
    operation = _OPERATIONS[name]
    notebook_id: protocol.NotebookId | None = getattr(
        flat, "notebook_id", None
    )
    tab = AppState(request).tab
    if tab is not None and notebook_id is not None:
        capabilities = tab_capabilities(
            context.bridge.session_for_notebook(notebook_id), tab
        )
        if not (
            capabilities.interact
            if name == "input.reply"
            else capabilities.edit
        ):
            return problem(
                "forbidden", "This connection is read-only for this action."
            )

    try:
        typed_call = _to_call(operation, flat)
    except msgspec.ValidationError as e:
        return problem("invalid-request", str(e))

    _, reply = await dispatch(
        context.mutations,
        context.api,
        typed_call,
        ServerContext(
            request=_submitting_request(request),
            allow_input=tab is not None,
            app=request.app,
        ),
    )
    return reply


def _submitting_request(request: Request) -> HTTPRequest:
    """Describe the request to notebook code without the token that admitted it."""
    submitted = HTTPRequest.from_request(request)
    if bearer_matches(
        request.headers.get("authorization", ""),
        str(AppState(request).session_manager.auth_token),
    ):
        submitted.headers.pop("authorization", None)
    return submitted
