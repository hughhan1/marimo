# Copyright 2026 Marimo. All rights reserved.
"""Resolve the notebook selected by a Pair command."""

from __future__ import annotations

from dataclasses import dataclass, field
from ipaddress import IPv6Address, ip_address
from urllib.parse import urlsplit

from marimo._cli.pair.client import (
    AmbiguousNotebookError,
    NoNotebookError,
    PairError,
    display_url,
    find_host,
    list_sessions,
    resolve_host,
)
from marimo._cli.pair.discovery import list_running_notebooks


def _is_loopback(host: str) -> bool:
    if host.lower() == "localhost":
        return True
    try:
        address = ip_address(host)
    except ValueError:
        return False
    if isinstance(address, IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    return address.is_loopback


@dataclass(frozen=True)
class ExecutionTarget:
    url: str
    notebook_id: str
    token: str | None = field(repr=False)


def resolve_inbox_target(selected: ExecutionTarget) -> ExecutionTarget:
    """Use the matching local host credential after session selection."""
    url: str | None = selected.url
    host = find_host(selected.url)
    if host is None:
        if selected.token is not None or not _is_loopback(
            urlsplit(selected.url).hostname or ""
        ):
            return selected
        # A local frontend proxy can expose sessions at a different port.
        # Match its verified notebook ID before using a discovered credential.
        url = None
    elif selected.token is not None and selected.token != host.token:
        # The host credential must not hide an invalid explicit credential.
        list_sessions(url=selected.url, token=selected.token)
    return resolve_target(
        url=url,
        session_id=selected.notebook_id,
        token=None,
    )


def resolve_target(
    *,
    url: str | None,
    session_id: str | None,
    token: str | None,
    notebook_id: str | None = None,
) -> ExecutionTarget:
    selected_id = notebook_id if notebook_id is not None else session_id
    host = find_host(url) if url is not None and token is None else None
    if host is not None:
        url = host.url

    if url is None or host is not None:
        listing = list_running_notebooks([host] if host is not None else None)
        if listing.warnings and selected_id is None:
            raise PairError(" ".join(listing.warnings))
        found = [
            notebook
            for notebook in listing.notebooks
            if selected_id is None or notebook.id == selected_id
        ]
        if not found and listing.warnings:
            raise PairError(" ".join(listing.warnings))
        # The catalog has no session IDs. An explicit --session and URL
        # find the notebook in the selected server's sessions instead.
        if found or host is None or session_id is None:
            _require_one([n.id for n in found], url, selected_id)
            notebook = found[0]
            selected_host = (
                host if host is not None else resolve_host(notebook.url)
            )
            return ExecutionTarget(
                notebook.url,
                notebook.id,
                token if token is not None else selected_host.token,
            )
        token = host.token

    assert url is not None
    sessions = list_sessions(url=url, token=token)
    candidates = [
        notebook_id
        for s in sessions.values()
        if (notebook_id := s.get("notebook_id")) is not None
        and selected_id in (None, notebook_id, s["session_id"])
    ]
    _require_one(candidates, url, selected_id)
    return ExecutionTarget(url, candidates[0], token)


def _require_one(
    ids: list[str], url: str | None, selected: str | None
) -> None:
    scope = f"on {display_url(url)}" if url is not None else "on this machine"
    if not ids:
        detail = f" matches {selected!r}" if selected is not None else ""
        raise NoNotebookError(
            f"No running notebook{detail} {scope}.",
            url=display_url(url) if url else "",
        )
    if len(ids) > 1:
        raise AmbiguousNotebookError(
            f"Found {len(ids)} running notebooks {scope}; pass --url and an ID.",
            url=display_url(url) if url else "",
            candidates=tuple(sorted(ids)),
        )
