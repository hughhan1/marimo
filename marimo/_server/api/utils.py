# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import subprocess
import sys
import webbrowser
from shutil import which
from typing import (
    TYPE_CHECKING,
    Protocol,
    TypeVar,
    runtime_checkable,
)

from marimo._messaging.notification import ConsumerCapabilities
from marimo._runtime.commands import CommandMessage
from marimo._server.models.models import SuccessResponse
from marimo._types.ids import ConsumerId
from marimo._utils.parse_dataclass import parse_raw

if TYPE_CHECKING:
    from starlette.requests import Request

    from marimo._server.api.deps import AppState, AppStateBase
    from marimo._session.session import Session


async def parse_request(
    request: Request, cls: type[T], allow_unknown_keys: bool = False
) -> T:
    """Parse the request body as a dataclass of type `cls`"""
    return parse_raw(
        await request.body(), cls=cls, allow_unknown_keys=allow_unknown_keys
    )


@runtime_checkable
class RequestAsCommand(Protocol):
    """Protocol for requests that can be converted to commands."""

    def as_command(self) -> CommandMessage: ...


def enforce_consumer_capability(
    app_state: AppState, command: CommandMessage | type[CommandMessage]
) -> None:
    """Raise 403 if the calling tab lacks the command's capability.

    Advisory mirror of the control-request chokepoint: gives HTTP clients an
    honest refusal. The chokepoint remains the authority. A caller that
    names no tab acts on its token's scope alone.

    Raises marimo's `HTTPException` rather than Starlette's so the status
    survives the global error handler, which rewrites Starlette 403s to 401s
    to prompt for authentication. A capability refusal is not an auth failure.
    """
    from marimo._session.capabilities import consumer_can
    from marimo._utils.http import HTTPException

    tab = app_state.tab
    if tab is None:
        return
    capabilities = tab_capabilities(app_state.require_current_session(), tab)
    if not consumer_can(
        capabilities, command if isinstance(command, type) else type(command)
    ):
        raise HTTPException(
            status_code=403,
            detail="This connection is read-only for this action.",
        )


def tab_capabilities(
    session: Session | None, tab: ConsumerId
) -> ConsumerCapabilities:
    """What a page tab may do in `session`, as a viewer unless it joined it."""
    if session is None or (consumer := session.room.get_consumer(tab)) is None:
        return ConsumerCapabilities.VIEWER
    return session.room.get_capabilities(consumer)


async def dispatch_control_request(
    request: Request,
    cls: type[CommandMessage] | CommandMessage,
) -> SuccessResponse:
    """
    Parse a request and dispatch it to the current session.
    """
    from marimo._server.api.deps import AppState

    app_state = AppState(request)
    if isinstance(cls, type):
        body = await parse_request(request, cls)
    else:
        body = cls
    if isinstance(body, RequestAsCommand):
        body = body.as_command()
    enforce_consumer_capability(app_state, body)
    app_state.require_current_session().put_control_request(
        body, from_consumer_id=app_state.tab
    )
    return SuccessResponse()


def pretty_host(host: str, port: int) -> str:
    """Replace loopback addresses with 'localhost' for display.

    Uses ipaddress for a reliable cross-platform loopback check (covers
    127.0.0.1, ::1, and the full 127.0.0.0/8 range).  Falls back to
    socket.getnameinfo only for non-IP hosts.  getnameinfo is skipped
    for raw IP addresses because it can hang on Windows/CI for
    link-local IPv6.
    """
    import ipaddress
    import socket

    try:
        if ipaddress.ip_address(host).is_loopback:
            return "localhost"
    except ValueError:
        # Not a valid IP literal — might be a hostname; try getnameinfo
        try:
            if (
                socket.getnameinfo((host, port), socket.NI_NOFQDN)[0]
                == "localhost"
            ):
                return "localhost"
        except Exception:
            pass
    return host


def format_url_host(
    host: str,
    port: int,
    *,
    route_bind_all_to_loopback: bool = False,
) -> str:
    """Normalize `host` for use in a URL authority.

    Transforms (in order):

    1. Strip user-supplied brackets (`[::1]` -> `::1`).
    2. Drop IPv6 zone IDs (`fe80::1%eth0` -> `fe80::1`); zone IDs
       are interface-specific and not valid in URLs. (Must happen
       before :func:`pretty_host` — zone IDs can cause getnameinfo
       to hang on Windows/CI.)
    3. Replace loopback addresses with `"localhost"`.
    4. If `route_bind_all_to_loopback`, replace the bind-all
       sentinels `0.0.0.0` / `::` with `"localhost"` so internal
       callback URLs reach a routable target (the bind-all addresses
       are not valid destinations for an HTTP client / Playwright).
       Display URLs leave them alone — the user knows what they
       configured.
    5. Wrap bare IPv6 literals in brackets per RFC 3986.
    """
    host = host.strip("[]").split("%")[0]
    host = pretty_host(host, port)
    if route_bind_all_to_loopback and host in {"0.0.0.0", "::"}:
        host = "localhost"
    return f"[{host}]" if ":" in host else host


def get_code_mode_credentials(
    app_state: AppStateBase, request: Request
) -> tuple[str, str]:
    """Return `(server_url, auth_token)` for code-mode tools that
    call back into this marimo server (e.g. `ctx.screenshot()`
    driving Playwright against the running notebook UI).

    The URL is built from the server's configured `host`/`port`
    rather than the request's `Host` header so a spoofed header
    can't redirect the auth token to an attacker-controlled URL.
    `host` is also normalized for URL safety (IPv6 bracketing, zone-ID
    stripping) and for routability (bind-all addresses mapped to
    `localhost`) so the callback actually reaches the server.
    """
    auth_token = str(app_state.session_manager.auth_token)
    base_url = app_state.base_url.rstrip("/")
    scheme = request.url.scheme or "http"
    url_host = format_url_host(
        app_state.host, app_state.port, route_bind_all_to_loopback=True
    )
    server_url = f"{scheme}://{url_host}:{app_state.port}{base_url}"
    return server_url, auth_token


def open_url_in_browser(browser: str, url: str) -> None:
    """
    Open a browser to the given URL.
    """
    if which("xdg-open") is not None and browser == "default":
        subprocess.Popen(
            ["xdg-open", url],
            # Keep Ctrl-C from reaching the browser.
            start_new_session=(
                sys.platform not in {"win32", "cygwin"}
                and sys.implementation.name != "graalpy"
            ),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.STDOUT,
        )
    else:
        if browser == "default":
            webbrowser.open(url)
        else:
            webbrowser.get(browser).open(url)


T = TypeVar("T")


async def install_packages_on_server(
    versions: dict[str, str],
) -> None:
    """Install packages into the server's own Python environment.

    Used when the server itself needs a package (e.g. nbformat for
    IPYNB auto-export when running with --sandbox).
    """
    import asyncio
    import sys

    from marimo._runtime.packages.package_manager import PackageManager
    from marimo._runtime.packages.pypi_package_manager import (
        PipPackageManager,
        UvPackageManager,
    )

    pip = PipPackageManager(python_exe=sys.executable)
    uv = UvPackageManager.for_pip_install(sys.executable)
    pkg_manager: PackageManager
    if await asyncio.to_thread(uv.is_manager_installed):
        pkg_manager = uv
    elif await asyncio.to_thread(pip.is_manager_installed):
        pkg_manager = pip
    else:
        raise RuntimeError(
            "No package installer is available for the server Python."
        )

    for pkg, version in versions.items():
        installed = await pkg_manager.install(pkg, version=version or None)
        if not installed:
            raise RuntimeError(
                f"Failed to install {pkg} into the server Python. "
                "Check the server logs."
            )


def notify_server_missing_packages(
    app_state: AppState, packages: list[str]
) -> None:
    """Send a missing-package alert for a server-side package.

    Uses isolated=True so the install button always appears regardless of
    whether the server is in a virtual environment.
    """
    from marimo._messaging.notification import MissingPackageAlertNotification
    from marimo._session.utils import send_message_to_consumer

    send_message_to_consumer(
        session=app_state.require_current_session(),
        operation=MissingPackageAlertNotification(
            packages=packages,
            isolated=True,
            source="server",
        ),
        consumer_id=app_state.tab,
    )
