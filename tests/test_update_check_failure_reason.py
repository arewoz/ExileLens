"""EL-UPD-003: a failed update check keeps why it failed, in a fixed word, for the log and the error report."""

from __future__ import annotations

import io
import os
import socket
import ssl
import sys
import time
import urllib.error
from types import SimpleNamespace

if sys.platform != "win32":
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QCoreApplication
from PySide6.QtWidgets import QApplication

from exilelens.app.settings import AppSettings
from exilelens.app.updates import service as svc
from exilelens.app.updates.github import GitHubReleaseClient, UpdateRequestError, request_failure_reason
from exilelens.app.updates.version import ExileLensVersion, Release
from exilelens.error_catalog.session import ErrorContextStore

pytestmark = [pytest.mark.smoke, pytest.mark.itemcheck]

INSTALLED = "0.4.0"


def _http_error(code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError("https://example.invalid/releases", code, "nope", {}, io.BytesIO(b""))


@pytest.mark.parametrize(
    ("exc", "word"),
    [
        (_http_error(403), "http_403"),
        (_http_error(503), "http_503"),
        (urllib.error.URLError(socket.gaierror(11001, "getaddrinfo failed")), "dns"),
        (urllib.error.URLError(ssl.SSLCertVerificationError(1, "certificate verify failed")), "tls"),
        (urllib.error.URLError(ConnectionRefusedError(10061, "refused")), "connection"),
        (urllib.error.URLError(TimeoutError("timed out")), "timeout"),
        (TimeoutError("timed out"), "timeout"),
        (ConnectionResetError(10054, "reset"), "connection"),
        (urllib.error.URLError("something else"), "network"),
    ],
)
def test_failure_reason_is_a_fixed_word(exc, word) -> None:
    assert request_failure_reason(exc) == word


def test_client_keeps_the_old_message_and_adds_reason_and_cause() -> None:
    error = urllib.error.URLError(socket.gaierror(11001, "getaddrinfo failed"))

    def opener(_request, timeout):
        raise error

    with pytest.raises(UpdateRequestError) as caught:
        GitHubReleaseClient(opener=opener).list_releases()
    assert str(caught.value) == "request_failed" and isinstance(caught.value, RuntimeError)
    assert caught.value.reason == "dns" and caught.value.cause is error

    class _Body:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self, _limit):
            return b"<html>not json"

    with pytest.raises(UpdateRequestError) as caught:
        GitHubReleaseClient(opener=lambda _r, timeout: _Body()).fetch_json("https://example.invalid/manifest.json")
    assert str(caught.value) == "invalid_response" and caught.value.reason == "invalid_response"


class _Client:
    def __init__(self, error: BaseException | None = None) -> None:
        self.error = error

    def best_newest_release(self):
        if self.error is not None:
            raise self.error
        return Release(ExileLensVersion.parse(INSTALLED), "https://github.com/x/y/releases/tag/v", "v", False)


@pytest.fixture
def make_service(monkeypatch):
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(svc, "save_settings", lambda _s: None)
    monkeypatch.setattr(svc, "ensure_updater_bootstrapped", lambda: None)
    monkeypatch.setattr(svc, "is_packaged", lambda: True)
    monkeypatch.setattr(svc, "installed_version", lambda: ExileLensVersion.parse(INSTALLED))
    created = []

    def make(client):
        service = svc.UpdateService(AppSettings(), client=client, clock=lambda: 1_800_000_000.0)
        created.append(service)
        return service

    yield make
    for service in created:
        service.stop_scheduler()
    assert app is not None


def _check(service) -> list[str]:
    states: list[str] = []
    service.state_changed.connect(lambda state, _v: states.append(state))
    assert service.check_now() is True
    deadline = time.time() + 5
    while service._check_in_flight and time.time() < deadline:
        QCoreApplication.processEvents()
        time.sleep(0.005)
    QCoreApplication.processEvents()
    return states


def test_service_remembers_why_the_check_failed_and_clears_it_after(make_service, caplog) -> None:
    cause = _http_error(403)
    client = _Client(UpdateRequestError("request_failed", "http_403", cause))
    service = make_service(client)
    with caplog.at_level("WARNING", logger=svc.__name__):
        assert _check(service)[-1] == "failed"
    assert service.last_failure_reason == "http_403" and service.last_failure_error is cause
    assert "update_check_failed reason=http_403" in caplog.text
    assert "example.invalid" not in caplog.text  # never the URL or the message
    client.error = None
    assert _check(service)[-1] == "current"
    assert service.last_failure_reason == "" and service.last_failure_error is None


def test_an_unexpected_error_is_logged_with_its_type(make_service, caplog) -> None:
    service = make_service(_Client(KeyError("tag_name")))
    with caplog.at_level("WARNING", logger=svc.__name__):
        assert _check(service)[-1] == "failed"
    assert service.last_failure_reason == "unexpected"
    assert isinstance(service.last_failure_error, KeyError)
    assert "update_check_unexpected_error type=KeyError" in caplog.text


def _attach(monkeypatch, reason: str, cause: BaseException | None):
    from exilelens.cloud import hooks
    from exilelens.diagnostics.wiring import attach_update_diagnostics

    forwarded: list[tuple[str, BaseException | None]] = []
    monkeypatch.setattr(hooks, "error_recorded", lambda code, exc=None: forwarded.append((code, exc)))
    slots: list = []
    service = SimpleNamespace(
        state_changed=SimpleNamespace(connect=slots.append),
        download_state_changed=SimpleNamespace(connect=lambda _f: None),
        install_outcome=SimpleNamespace(connect=lambda _f: None),
        last_failure_reason=reason,
        last_failure_error=cause,
    )
    store = ErrorContextStore()
    attach_update_diagnostics(service, store)
    slots[0]("failed", "")
    return store, forwarded


def test_error_report_carries_the_reason_and_the_cause_type(monkeypatch) -> None:
    cause = ValueError("Expecting value: line 1 column 1 (char 0)")
    store, forwarded = _attach(monkeypatch, "invalid_response", cause)
    report = store.last_error
    assert report is not None and report.code == "EL-UPD-003"
    assert report.context == {"reason": "invalid_response"}
    assert forwarded == [("EL-UPD-003", cause)]


@pytest.mark.parametrize(
    "reason", ["timeout", "tls", "dns", "connection", "network", "http_403", "http_429", "http_500", "http_503"]
)
def test_a_network_or_github_side_failure_stays_local(monkeypatch, reason) -> None:
    """No internet, a proxy, GitHub's rate limit or an outage: the player's situation, retried later by itself."""
    cause = urllib.error.URLError(socket.gaierror(11001, "getaddrinfo failed"))
    store, forwarded = _attach(monkeypatch, reason, cause)
    report = store.last_error
    assert report is not None and report.code == "EL-UPD-003"
    assert report.context == {"reason": reason}  # still kept for the local log and support package
    assert forwarded == []


@pytest.mark.parametrize(
    "reason", ["invalid_response", "unexpected", "http_404", "no_release_listed", "installed_version_unknown", ""]
)
def test_a_failure_exilelens_could_cause_is_still_reported(monkeypatch, reason) -> None:
    store, forwarded = _attach(monkeypatch, reason, None)
    assert store.last_error is not None and store.last_error.code == "EL-UPD-003"
    assert forwarded == [("EL-UPD-003", None)]


@pytest.mark.parametrize("reason", ["http_", "http_5xx", "http_600", "http_499", "HTTP_503", "dns "])
def test_only_exact_network_words_count_as_network(reason) -> None:
    from exilelens.error_catalog.integration import update_check_failure_is_network

    assert update_check_failure_is_network(reason) is False
