"""App side of the cloud limits: the link code, the support queue, the forget request at startup, and updater resilience."""

from __future__ import annotations

import hashlib
import http.client
import json
import threading
import time
import uuid
from pathlib import Path

import pytest

from exilelens.app.settings import AppSettings
from exilelens.app.updates.download import DownloadError, DownloadManager
from exilelens.cloud import consent, support_report
from exilelens.cloud.patreon import PatreonState, PatreonView
from exilelens.cloud.service import CloudServices
from exilelens.cloud.store import CategoryStore
from exilelens.cloud.transport import PostResult
from tests.test_r2_b_patreon_client import AUTHORIZE, NOW, START_OK, ScriptedHttp, linked_result, make_link, run_link
from tests.test_r2_p0_update_state import (  # noqa: F401 - two of them are fixtures (isolated app data, test keys)
    INSTALLED,
    _Client,
    _envelope,
    _ready_on_disk,
    _release,
    isolated_app_data,
    service,
)
from tests.test_support_report_send import ZIP

URL = "https://api.example.test"


# ----------------------------------------------------------------------------- Patreon: the code to compare


def _start(**extra) -> PostResult:
    return PostResult(status=201, body={**START_OK.body, **extra})


def _linking_view(tmp_path: Path, start: PostResult) -> tuple[PatreonView, ScriptedHttp]:
    """The state the panel shows while the browser is open."""
    http_ = ScriptedHttp()
    http_.script("POST", "/v1/patreon/link/start", start)
    http_.script("GET", "/v1/patreon/link/status", linked_result())
    link = make_link(tmp_path, http_)
    seen: list[PatreonView] = []
    link._open_url = lambda _url: seen.append(link.view()) or True
    run_link(link)
    assert link.view().state is PatreonState.ACTIVE
    return seen[0], http_


def test_the_link_code_is_asked_for_and_shown_before_the_browser_opens(tmp_path: Path) -> None:
    from exilelens.ui.patreon_panel import describe_view

    view, http_ = _linking_view(tmp_path, _start(user_code="K7M-2QX"))
    assert view.state is PatreonState.LINKING and view.link_code == "K7M-2QX"
    assert "K7M-2QX" in describe_view(view, available=True)
    method, path, body, headers = http_.calls[0]
    assert (method, path, body) == ("POST", "/v1/patreon/link/start", {"schema": 1})  # today's service refuses other fields
    assert headers == {"X-ExileLens-Link-Code": "1"}


def test_a_service_without_codes_still_links_and_shows_the_old_sentence(tmp_path: Path) -> None:
    from exilelens.ui.patreon_panel import describe_view

    view, _http = _linking_view(tmp_path, START_OK)
    assert view.link_code == ""
    assert "code" not in describe_view(view, available=True)


@pytest.mark.parametrize("value", ["<b>x</b>", "K7M2QX", "k7m-2qx", "K7M-2QX-9", 7, None])
def test_a_malformed_code_is_never_shown(tmp_path: Path, value: object) -> None:
    view, _http = _linking_view(tmp_path, _start(user_code=value))
    assert view.link_code == ""


def test_the_code_is_gone_after_linking_ends(tmp_path: Path) -> None:
    http_ = ScriptedHttp()
    http_.script("POST", "/v1/patreon/link/start", _start(user_code="K7M-2QX"))
    http_.script("GET", "/v1/patreon/link/status", PostResult(200, body={"ok": True, "status": "denied"}))
    link = make_link(tmp_path, http_)
    run_link(link)
    assert link.view().link_code == "" and link.view().detail == "denied"
    assert AUTHORIZE and NOW


# ----------------------------------------------------------------------------- support report: the queue


class _SupportHttp:
    def __init__(self, result: PostResult) -> None:
        self.result = result
        self.headers: dict[str, str] | None = None

    def post_bytes(self, _path, _data, _content_type, *, headers=None):
        self.headers = headers
        return self.result


def _send(body: dict) -> tuple[support_report.SupportSendResult, _SupportHttp]:
    http_ = _SupportHttp(PostResult(status=202, body=body))
    return support_report.send_support_report(ZIP, base_url=lambda: URL, http_factory=lambda _u: http_), http_


def test_the_app_says_that_its_user_knows_the_package_may_wait() -> None:
    from exilelens.ui.support_bundle_dialog import SEND_TEXT

    queued, http_ = _send({"ok": True, "reference": "6f1c2d3e", "queued": True})
    assert http_.headers == {"X-ExileLens-Support-Queue": "1"}
    assert queued.ok and queued.queued and queued.reference == "6f1c2d3e"
    direct, _ = _send({"ok": True, "reference": "6f1c2d3e"})
    assert direct.ok and not direct.queued
    assert "7 days" in SEND_TEXT  # the header promises exactly this sentence


# ----------------------------------------------------------------------------- startup clean-up asks the service to forget


class _ForgetHttp:
    def __init__(self, error: Exception | None = None) -> None:
        self.calls: list[tuple[str, dict]] = []
        self.done = threading.Event()
        self.error = error

    def post_json(self, path, body, headers=None):
        self.calls.append((path, body))
        self.done.set()
        if self.error is not None:
            raise self.error
        return PostResult(status=204)


def _services(root: Path, http_: _ForgetHttp, *, url: str | None = URL, consent_version: int | None = None, on: bool = False) -> CloudServices:
    settings = AppSettings(
        send_usage_stats=on,
        send_error_reports=on,
        privacy_consent_version=consent.current_consent_version() if consent_version is None else consent_version,
    )
    return CloudServices(settings, base_url=lambda: url, http_factory=lambda _u: http_, root=root, first_flush_delay=10_000)


def _leftover(root: Path, category: str) -> str:
    return CategoryStore(root / category).get_or_create_id()


@pytest.mark.parametrize(
    "category, path, field",
    [("telemetry", "/v1/telemetry/forget", "analytics_id"), ("errors", "/v1/errors/forget", "diagnostic_id")],
)
def test_startup_clean_up_sends_one_forget_request_for_a_leftover_id(tmp_path: Path, category: str, path: str, field: str) -> None:
    known_id = _leftover(tmp_path, category)
    http_ = _ForgetHttp()
    cloud = _services(tmp_path, http_)
    cloud.start()
    assert http_.done.wait(5)
    assert not (tmp_path / category).exists()
    cloud.apply_consent()  # nothing is left to forget
    time.sleep(0.1)
    cloud.stop()
    assert http_.calls == [(path, {"schema": 1, field: known_id})]


def test_startup_clean_up_after_a_new_consent_version_forgets_both_ids(tmp_path: Path) -> None:
    ids = {_leftover(tmp_path, "telemetry"), _leftover(tmp_path, "errors")}
    http_ = _ForgetHttp()
    cloud = _services(tmp_path, http_, consent_version=0, on=True)
    cloud.start()
    deadline = time.time() + 5
    while time.time() < deadline and len(http_.calls) < 2:
        time.sleep(0.01)
    cloud.stop()
    assert {next(v for k, v in body.items() if k != "schema") for _path, body in http_.calls} == ids


def test_startup_clean_up_stays_silent_without_an_id_or_an_endpoint_and_survives_a_failure(tmp_path: Path) -> None:
    http_ = _ForgetHttp()
    cloud = _services(tmp_path / "none", http_)
    cloud.start()
    (tmp_path / "queue-only" / "telemetry").mkdir(parents=True)
    queue_only = _services(tmp_path / "queue-only", http_)
    queue_only.start()
    _leftover(tmp_path / "offline", "telemetry")
    offline = _services(tmp_path / "offline", http_, url=None)
    offline.start()
    time.sleep(0.1)
    assert http_.calls == []
    assert not (tmp_path / "offline" / "telemetry").exists()

    failing = _ForgetHttp(OSError("down"))
    _leftover(tmp_path / "failing", "errors")
    broken = _services(tmp_path / "failing", failing)
    broken.start()
    assert failing.done.wait(5)
    assert not (tmp_path / "failing" / "errors").exists()
    for one in (cloud, queue_only, offline, broken):
        one.stop()


# ----------------------------------------------------------------------------- updater: a failed check or a broken connection


class _Failing:
    def best_newest_release(self):
        from exilelens.app.updates.github import UpdateRequestError

        raise UpdateRequestError("request_failed", "dns", OSError("no network"))


class _NoRelease:
    def best_newest_release(self):
        return None


def _record(service) -> tuple[list[tuple[str, str]], list[str]]:  # noqa: F811
    states: list[tuple[str, str]] = []
    downloads: list[str] = []
    service.state_changed.connect(lambda s, v: states.append((s, v)))
    service.download_state_changed.connect(downloads.append)
    return states, downloads


@pytest.mark.parametrize("client", [_Failing, _NoRelease])
def test_a_failed_check_keeps_the_verified_update_and_the_downloaded_package(service, client) -> None:  # noqa: F811
    service.client = _Client(_release("0.7.0"), _envelope("0.7.0"))
    service.check_now()
    service.download_state_changed.emit("ready")
    states, downloads = _record(service)
    service.client = client()
    service.check_now()
    assert service._verified_manifest is not None and service._verified_manifest.version == "0.7.0"
    assert ("failed", "") in states and service.last_failure_reason  # still reported
    assert states[-1] == ("available", "0.7.0") and downloads[-1] == "ready"  # and still offered


def test_a_download_that_ends_after_a_failed_check_is_recorded_as_ready(service, monkeypatch) -> None:  # noqa: F811
    from exilelens.app.updates.download import DownloadResult
    from exilelens.app.updates.paths import ready_record_path

    service.client = _Client(_release("0.7.0"), _envelope("0.7.0"))
    service.check_now()
    monkeypatch.setattr(service.downloader, "start_background", lambda **_kw: True)
    assert service.start_download()
    service.client = _Failing()
    service.check_now()
    service._finish_download(DownloadResult(Path("x"), "0" * 64, 1))
    assert json.loads(ready_record_path().read_text(encoding="utf-8"))["version"] == "0.7.0"


def test_a_package_restored_during_a_failing_check_is_still_offered(service) -> None:  # noqa: F811
    from exilelens.app.updates.ready import load_ready_update

    _ready_on_disk("0.7.0")
    ready = load_ready_update(INSTALLED)
    assert ready is not None
    service._check_in_flight = True
    service._on_ready_restored(ready)
    states, downloads = _record(service)
    from exilelens.app.updates.github import UpdateRequestError

    service._finish_check(UpdateRequestError("request_failed", "dns", OSError("no network")), False)
    assert service._verified_manifest == ready.manifest
    assert states[-1] == ("available", "0.7.0") and downloads[-1] == "ready"


def test_a_failed_verification_still_discards_the_older_update(service) -> None:  # noqa: F811
    service.client = _Client(_release("0.7.0"), _envelope("0.7.0"))
    service.check_now()
    states, _downloads = _record(service)
    service.client = _Client(_release("9.0.0"), _envelope("0.7.0"))
    service.check_now()
    assert service._verified_manifest is None and states[-1] == ("verification_failed", "9.0.0")


BODY = bytes(range(256)) * 8


class _Breaking:
    """A response that delivers some bytes and then fails the way ``http.client`` does."""

    status = 200
    headers: dict = {}

    def __init__(self, error: Exception) -> None:
        self._error = error
        self._sent = False

    def read(self, _size: int) -> bytes:
        if self._sent:
            raise self._error
        self._sent = True
        return BODY[:1000]

    def __enter__(self):
        return self

    def __exit__(self, *_args) -> None:
        return None


def _bad_status(_request, timeout):
    raise http.client.BadStatusLine("garbage")


@pytest.mark.parametrize(
    "opener, kept",
    [
        (lambda _request, timeout: _Breaking(http.client.IncompleteRead(b"", 10)), 1000),
        (_bad_status, 0),
    ],
)
def test_a_broken_http_response_ends_the_download_instead_of_its_thread(tmp_path: Path, opener, kept: int) -> None:
    finished: list[object] = []
    manager = DownloadManager(opener)
    destination = tmp_path / f"{uuid.uuid4().hex}.zip"
    assert manager.start_background(
        url="https://example.test/pkg.zip",
        destination=destination,
        expected_size=len(BODY),
        expected_sha256=hashlib.sha256(BODY).hexdigest(),
        on_progress=lambda _done, _total: None,
        on_finished=finished.append,
    )
    manager._thread.join(5)
    assert len(finished) == 1 and isinstance(finished[0], DownloadError) and str(finished[0]) == "request_failed"
    part = destination.with_suffix(".zip.part")
    assert (part.stat().st_size if part.exists() else 0) == kept  # what arrived can be resumed
