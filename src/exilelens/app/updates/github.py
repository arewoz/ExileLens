from __future__ import annotations

import json
import socket
import ssl
import urllib.error
import urllib.request
from typing import Callable

from exilelens.app.updates.channels import UpdateChannel, release_matches_channel, select_newest_official_release
from exilelens.app.updates.constants import GITHUB_RELEASES_API, NETWORK_TIMEOUT_SECONDS
from exilelens.app.updates.version import ExileLensVersion, Release, parse_release_payload
from exilelens.tls import open_for_update


class UpdateRequestError(RuntimeError):
    """A failed release-listing or manifest request.

    ``str()`` stays "request_failed" / "invalid_response" as before. ``reason`` says why in a short fixed vocabulary
    (see :func:`request_failure_reason`), safe for logs and error reports: never a URL, a message or a response body.
    ``cause`` keeps the original exception so an error report can carry its *type* and frames (never its message).
    """

    def __init__(self, message: str, reason: str, cause: BaseException | None = None) -> None:
        super().__init__(message)
        self.reason = reason
        self.cause = cause


def request_failure_reason(exc: BaseException) -> str:
    """Why a request to GitHub failed: "http_<status>", "timeout", "tls", "dns", "connection" or "network"."""
    if isinstance(exc, urllib.error.HTTPError):
        return f"http_{int(exc.code)}"
    cause = exc.reason if isinstance(exc, urllib.error.URLError) else exc
    if isinstance(cause, (TimeoutError, socket.timeout)):
        return "timeout"
    if isinstance(cause, ssl.SSLError):
        return "tls"
    if isinstance(cause, socket.gaierror):
        return "dns"
    if isinstance(cause, ConnectionError):
        return "connection"
    return "network"


class GitHubReleaseClient:
    def __init__(self, opener: Callable = open_for_update) -> None:
        self._opener = opener

    def list_releases(self, *, per_page: int = 30) -> list[Release]:
        url = f"{GITHUB_RELEASES_API}?per_page={int(per_page)}"
        request = urllib.request.Request(
            url,
            headers={"Accept": "application/vnd.github+json", "User-Agent": "ExileLens-update-check"},
            method="GET",
        )
        try:
            with self._opener(request, timeout=NETWORK_TIMEOUT_SECONDS) as response:
                raw = response.read(2 * 1024 * 1024)
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError) as exc:
            raise UpdateRequestError("request_failed", request_failure_reason(exc), exc) from None
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise UpdateRequestError("invalid_response", "invalid_response", exc) from None
        if not isinstance(payload, list):
            return []
        releases: list[Release] = []
        for row in payload:
            parsed = parse_release_payload(row)
            if parsed is not None:
                releases.append(parsed)
        return releases

    def latest_release(self) -> Release | None:
        releases = self.list_releases(per_page=1)
        return releases[0] if releases else None

    def best_newest_release(self) -> Release | None:
        return select_newest_official_release(self.list_releases())

    def best_newest_release_for_channel(self, channel: UpdateChannel) -> Release | None:
        """The newest release a user on ``channel`` may be offered.

        * ``STABLE``: only final, non-prerelease versions.
        * ``BETA``: every release, newest first. A final release sorts above every beta of
          the same version (``0.7.0 > 0.7.0b3``), so a beta user is offered later betas and
          then moves on to the final release naturally.
        """
        candidates = [row for row in self.list_releases() if release_matches_channel(row, channel)]
        return select_newest_official_release(candidates)

    def best_release_for_channel(self, channel: UpdateChannel) -> Release | None:
        """Legacy channel filter; unified updates use :meth:`best_newest_release`."""
        candidates = [row for row in self.list_releases() if release_matches_channel(row, channel)]
        return select_newest_official_release(candidates)

    def fetch_json(self, url: str, *, max_bytes: int = 512 * 1024) -> object:
        request = urllib.request.Request(
            url,
            headers={"Accept": "application/json", "User-Agent": "ExileLens-update-check"},
            method="GET",
        )
        try:
            with self._opener(request, timeout=NETWORK_TIMEOUT_SECONDS) as response:
                raw = response.read(max_bytes)
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError) as exc:
            raise UpdateRequestError("request_failed", request_failure_reason(exc), exc) from None
        try:
            return json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise UpdateRequestError("invalid_response", "invalid_response", exc) from None


def installed_version() -> ExileLensVersion | None:
    from exilelens._version import __version__

    return ExileLensVersion.parse(__version__)
