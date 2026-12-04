# Copyright 2026 Marimo. All rights reserved.
"""The host's two streams, `catalog` and `notebook`, served as MCP events.

A subscription names what it follows in its arguments, and the host sends
it a snapshot or replay that ends in `ready`, then each change, as targeted
occurrences whose data is the protocol's event. A subscription the client
resumes from an MCP cursor starts over with `reset` and a snapshot, since
its `cursor` argument is the one it first subscribed with. A subscription
the host refuses ends with the problem as its error's data.
"""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
from functools import partial
from typing import TYPE_CHECKING, Any, get_args

import msgspec
from holon.ext.events import FORBIDDEN, NOT_FOUND
from mcp.types import INVALID_PARAMS, ErrorData
from starlette.requests import Request

from marimo import _loggers
from marimo._core import protocol
from marimo._core.errors import HostError
from marimo._core.operations import problem
from marimo._core.stream import RoutedEvent
from marimo._server.api.tools import dedented
from marimo._server.host.context import host_context
from marimo._server.host.events import serialize_event
from marimo._utils.asyncio_utils import cancel_and_wait

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Iterator

    from holon.ext.events import Events, EventType
    from mcp.server.context import ServerRequestContext

    from marimo._server.host.bridge import SessionBridge

LOGGER = _loggers.marimo_logger()

# The draft leaves -32000 to -32019 to implementations (-32001 is timeout in MCP SDKs).
_REFUSED = -32002
_ERROR_CODES: dict[int, int] = {
    400: INVALID_PARAMS,
    403: FORBIDDEN,
    404: NOT_FOUND,
}

KINDS = frozenset(get_args(get_args(protocol.ObjectKind)[0])) | {"marimo"}
"""The kinds `kinds` may name."""


class CatalogEventsRequest(
    msgspec.Struct, frozen=True, forbid_unknown_fields=True
):
    """Arguments to subscribe to the host's `catalog` event stream."""

    cursor: str | msgspec.UnsetType = msgspec.UNSET
    kinds: tuple[str, ...] | msgspec.UnsetType = msgspec.UNSET


class NotebookEventsRequest(
    msgspec.Struct, frozen=True, forbid_unknown_fields=True
):
    """Arguments to subscribe to a notebook's `notebook` event stream."""

    notebook_id: protocol.NotebookId
    cursor: str | msgspec.UnsetType = msgspec.UNSET
    kinds: tuple[str, ...] | msgspec.UnsetType = msgspec.UNSET
    run_id: str | msgspec.UnsetType = msgspec.UNSET
    attachment_identity: str | msgspec.UnsetType = msgspec.UNSET
    attachment_kind: str | msgspec.UnsetType = msgspec.UNSET
    attachment_name: str | msgspec.UnsetType = msgspec.UNSET


class _EventSubscription:
    def __init__(
        self, initial: list[RoutedEvent], queue: asyncio.Queue[RoutedEvent]
    ) -> None:
        self.initial = initial
        self._queue = queue
        self._ready_id = initial[-1].position or 0

    async def next(self) -> RoutedEvent:
        """Wait for a live event not already covered by the initial state."""
        while True:
            event = await self._queue.get()
            if event.position is None or event.position > self._ready_id:
                return event


@contextmanager
def subscribe_events(
    bridge: SessionBridge,
    cursor: str | None,
    kinds: set[str] | None,
    *,
    notebook_id: protocol.NotebookId | None,
    run_id: str | None = None,
) -> Iterator[_EventSubscription]:
    """The snapshot or replay from `cursor`, then the live events after it."""
    queue: asyncio.Queue[RoutedEvent] = asyncio.Queue()
    # Subscribe and capture state in one event-loop turn to avoid lost updates.
    unsubscribe = bridge.host.subscribe(
        queue.put_nowait,
        notebook_id=notebook_id,
        kinds=kinds,
        run_id=run_id,
    )
    try:
        initial = bridge.host.events(
            cursor, notebook_id=notebook_id, kinds=kinds, run_id=run_id
        )
        yield _EventSubscription(initial, queue)
    finally:
        unsubscribe()


def _kinds(asked: tuple[str, ...] | msgspec.UnsetType) -> set[str] | None:
    if asked is msgspec.UNSET or not asked:
        return None
    unknown = set(asked) - KINDS
    if unknown:
        raise _Refused(
            problem(
                "invalid-request",
                f"kinds has no kind named {', '.join(sorted(unknown))}",
            )
        )
    return set(asked)


def _cursor(cursor: str | msgspec.UnsetType) -> str | None:
    if cursor is msgspec.UNSET:
        return None
    if cursor == "":
        raise _Refused(problem("invalid-request", "cursor is empty"))
    return cursor


class _Refused(Exception):
    def __init__(self, refusal: protocol.Problem) -> None:
        super().__init__(refusal.title)
        self.problem = refusal


def host_events(served: Events) -> None:
    """Declare the host's MCP events, `catalog` and `notebook`, on `served`."""

    def follow(
        event_type: EventType[Any, Any],
        subscription_id: str,
        bridge: SessionBridge,
        cursor: str | None,
        kinds: set[str] | None,
        *,
        notebook_id: protocol.NotebookId | None,
        run_id: str | None = None,
        reset: bool = False,
        on_close: Callable[[], None] | None = None,
    ) -> Callable[[], Awaitable[None]]:
        def send(event: RoutedEvent) -> None:
            event_type.emit(
                msgspec.json.decode(serialize_event(event)),
                subscription_id=subscription_id,
            )

        async def deliver() -> None:
            try:
                with subscribe_events(
                    bridge,
                    cursor,
                    kinds,
                    notebook_id=notebook_id,
                    run_id=run_id,
                ) as subscription:
                    if reset:
                        send(RoutedEvent(protocol.ResetEvent(data={})))
                    for event in subscription.initial:
                        send(event)
                    while True:
                        send(await subscription.next())
            except Exception:
                # A subscription that stopped delivering must not stay open.
                LOGGER.exception("The host failed a %s event", event_type.name)
                refuse(
                    event_type,
                    subscription_id,
                    problem("internal", "The host failed"),
                )
            finally:
                if on_close is not None:
                    on_close()

        delivering = asyncio.create_task(deliver())
        return partial(cancel_and_wait, delivering)

    def refuse(
        event_type: EventType[Any, Any],
        subscription_id: str,
        refusal: protocol.Problem,
    ) -> None:
        event_type.terminate(
            subscription_id,
            ErrorData(
                code=_ERROR_CODES.get(refusal.status, _REFUSED),
                message=refusal.title,
                data={
                    "status": refusal.status,
                    "problem": msgspec.to_builtins(refusal),
                },
            ),
        )

    async def on_catalog(
        context: ServerRequestContext[Any, Any],
        arguments: dict[str, Any],
        subscription_id: str,
    ) -> Callable[[], Awaitable[None]] | None:
        assert isinstance(context.request, Request)
        host = host_context(context.request)
        try:
            asked = msgspec.convert(arguments, CatalogEventsRequest)
            cursor, kinds = _cursor(asked.cursor), _kinds(asked.kinds)
            resumed = _resumed(context)
        except _Refused as refused:
            refuse(catalog, subscription_id, refused.problem)
            return None
        # Refresh on subscribing because the catalog has no directory watcher.
        await host.bridge.refresh()
        return follow(
            catalog,
            subscription_id,
            host.bridge,
            None if resumed else cursor,
            kinds,
            notebook_id=None,
            reset=resumed,
        )

    async def on_notebook(
        context: ServerRequestContext[Any, Any],
        arguments: dict[str, Any],
        subscription_id: str,
    ) -> Callable[[], Awaitable[None]] | None:
        assert isinstance(context.request, Request)
        host = host_context(context.request)
        try:
            asked = msgspec.convert(arguments, NotebookEventsRequest)
            cursor, kinds = _cursor(asked.cursor), _kinds(asked.kinds)
            resumed = _resumed(context)
            notebook = await host.bridge.host.notebook(asked.notebook_id)
            attachment = notebook.attach(
                identity=_given(asked.attachment_identity),
                kind=_given(asked.attachment_kind),
                name=_given(asked.attachment_name),
            )
        except _Refused as refused:
            refuse(notebook_events, subscription_id, refused.problem)
            return None
        except HostError as error:
            refuse(notebook_events, subscription_id, error.problem())
            return None
        return follow(
            notebook_events,
            subscription_id,
            host.bridge,
            None if resumed else cursor,
            kinds,
            notebook_id=notebook.id,
            run_id=_given(asked.run_id),
            reset=resumed,
            on_close=lambda: notebook.detach(attachment.id),
        )

    def declare(
        name: str,
        description: str,
        arguments_type: type[msgspec.Struct],
        payload_type: Any,
        on_subscribe: Any,
    ) -> EventType[Any, dict[str, Any]]:
        _, definitions = msgspec.json.schema_components([arguments_type])
        (arguments,) = definitions.values()
        return served.event(
            name,
            description=description,
            input_schema=dedented(arguments),
            payload_schema=dedented(msgspec.json.schema(payload_type)),
            delivery=("push",),
            authorize=_edits,
            on_subscribe=on_subscribe,
        )

    catalog = declare(
        "catalog",
        "Catalog snapshot or replay ending in `ready`, then live updates.",
        CatalogEventsRequest,
        protocol.CatalogStreamEvent,
        on_catalog,
    )
    notebook_events = declare(
        "notebook",
        "Notebook snapshot or replay ending in `ready`, then live updates.",
        NotebookEventsRequest,
        protocol.NotebookStreamEvent,
        on_notebook,
    )


def _edits(
    context: ServerRequestContext[Any, Any], arguments: dict[str, Any]
) -> bool:
    del arguments
    assert isinstance(context.request, Request)
    return "edit" in context.request.auth.scopes


def _resumed(context: ServerRequestContext[Any, Any]) -> bool:
    return (
        context.params is not None and context.params.get("cursor") is not None
    )


def _given(value: str | msgspec.UnsetType) -> str | None:
    return None if value is msgspec.UNSET else value
