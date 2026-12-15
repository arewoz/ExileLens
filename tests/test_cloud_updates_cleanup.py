"""Consent renewal per category, broken HTTP answers in the cloud client, and which update a download belongs to."""

from __future__ import annotations

import http.client
import json
from pathlib import Path

import pytest

from exilelens.app.settings import AppSettings
from exilelens.app.updates.download import DownloadManager, DownloadResult
from exilelens.cloud import consent, contract
from exilelens.cloud.service import effective_consent
from exilelens.cloud.transport import Action, CloudHttp
from tests.test_r2_p0_update_state import (  # noqa: F401 - two of them are fixtures (isolated app data, test keys)
    _Client,
    _envelope,
    _release,
    isolated_app_data,
    service,
)

pytestmark = pytest.mark.smoke


# ----------------------------------------------------------------------------- a newer consent version


@pytest.fixture
def newer_consent(monkeypatch) -> int:
    """The published list of collected data changed since the user answered."""
    bumped = {**contract.schema(), "consent_version": contract.schema()["consent_version"] + 1}
    monkeypatch.setattr(contract, "schema", lambda: bumped)
    return int(bumped["consent_version"])


def _answered_before(version: int) -> AppSettings:
    return AppSettings(
        send_usage_stats=True, send_error_reports=True, privacy_consent_version=version - 1, privacy_card_resolved=True
    )


@pytest.mark.parametrize("value", [True, False])
@pytest.mark.parametrize("changed, other", [("usage", "errors"), ("errors", "usage")])
def test_answering_for_one_category_does_not_renew_the_other(newer_consent: int, changed: str, other: str, value: bool) -> None:
    settings = _answered_before(newer_consent)
    consent.set_consent(settings, **{changed: value}, save=lambda _s: None)
    assert effective_consent(settings, changed) is value
    assert effective_consent(settings, other) is False
    assert not (settings.send_usage_stats if other == "usage" else settings.send_error_reports)


def test_answering_for_both_categories_renews_both(newer_consent: int) -> None:
    settings = _answered_before(newer_consent)
    consent.set_consent(settings, usage=True, errors=True, save=lambda _s: None)
    assert effective_consent(settings, "usage") and effective_consent(settings, "errors")


def test_a_current_choice_for_the_other_category_is_kept() -> None:
    settings = AppSettings(send_error_reports=True, privacy_consent_version=consent.current_consent_version())
    consent.set_consent(settings, usage=True, save=lambda _s: None)
    assert effective_consent(settings, "usage") and effective_consent(settings, "errors")


def test_the_settings_switch_renews_only_itself(newer_consent: int, monkeypatch) -> None:
    from PySide6.QtWidgets import QApplication

    from exilelens.app import settings as settings_module
    from exilelens.ui.privacy_panel import PrivacyPanel

    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(settings_module, "save_settings", lambda _s: None)

    class _Cloud:
        def configured(self):
            return True

        def apply_consent(self):
            return None

        def status(self):
            return {key: {"active": False, "queued": 0} for key in ("usage", "errors")}

    settings = _answered_before(newer_consent)
    panel = PrivacyPanel(settings, _Cloud())
    assert not panel.errors_box.isChecked() and not panel.usage_box.isChecked()
    panel.errors_box.setChecked(True)
    assert effective_consent(settings, "errors") and not effective_consent(settings, "usage")
    panel.refresh()
    assert panel.errors_box.isChecked() and not panel.usage_box.isChecked()
    panel.deleteLater()
    assert app is not None


# ----------------------------------------------------------------------------- broken HTTP answers


class _CutBody:
    status = 202
    headers: dict = {}

    def read(self, _size: int) -> bytes:
        raise http.client.IncompleteRead(b"{", 10)

    def __enter__(self):
        return self

    def __exit__(self, *_args) -> None:
        return None


def _calls(client: CloudHttp):
    return (
        lambda: client.post_json("/v1/x", {}),
        lambda: client.get_json("/v1/x"),
        lambda: client.delete_json("/v1/x"),
    )


@pytest.mark.parametrize("error", [http.client.BadStatusLine("garbage"), http.client.IncompleteRead(b"")])
def test_a_garbled_answer_is_a_network_failure_and_is_retried_later(error: Exception) -> None:
    def opener(_request, timeout):
        raise error

    for call in _calls(CloudHttp("https://api.example.test", opener=opener)):
        result = call()
        assert (result.status, result.code, result.action) == (0, "network", Action.RETRY)


def test_a_cut_body_keeps_the_status_that_was_already_received() -> None:
    for call in _calls(CloudHttp("https://api.example.test", opener=lambda _request, timeout: _CutBody())):
        result = call()
        assert (result.status, result.body) == (202, {})


# ----------------------------------------------------------------------------- a newer release during a download


@pytest.fixture
def downloads(service, monkeypatch) -> list[dict]:  # noqa: F811
    """``start_background`` calls; the test finishes a download itself with ``_finish``."""
    calls: list[dict] = []
    monkeypatch.setattr(service.downloader, "start_background", lambda **kw: calls.append(kw) or True)
    return calls


def _verify(service, version: str) -> None:  # noqa: F811
    service.client = _Client(_release(version), _envelope(version))
    service.check_now()


def _finish(service, call: dict) -> None:  # noqa: F811
    service._finish_download(DownloadResult(call["destination"], call["expected_sha256"], call["expected_size"]))


def _record() -> dict | None:
    from exilelens.app.updates.paths import ready_record_path

    path = ready_record_path()
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def _signals(service) -> tuple[list[tuple[str, str]], list[str]]:  # noqa: F811
    states: list[tuple[str, str]] = []
    phases: list[str] = []
    service.state_changed.connect(lambda s, v: states.append((s, v)))
    service.download_state_changed.connect(phases.append)
    return states, phases


def test_a_finished_download_is_recorded_as_the_release_it_was_started_for(service, downloads) -> None:  # noqa: F811
    _verify(service, "0.7.0")
    assert service.start_download()
    _verify(service, "0.8.0")
    states, phases = _signals(service)
    _finish(service, downloads[0])

    record = _record()
    assert record is not None
    assert (record["version"], record["filename"]) == ("0.7.0", "ExileLens-v0.7.0-win64.zip")
    assert record["envelope"]["manifest"]["version"] == "0.7.0"
    # The newer one is what the window offers: to download, never "restart to update" for a file that is not there.
    assert "ready" not in phases and phases[-1] == "" and states[-1] == ("available", "0.8.0")

    assert service.start_download()
    assert downloads[1]["destination"].name == "ExileLens-v0.8.0-win64.zip"
    _finish(service, downloads[1])
    assert phases[-1] == "ready" and (_record() or {})["version"] == "0.8.0"


def test_a_second_click_during_the_download_does_not_change_what_it_is(service, downloads, monkeypatch) -> None:  # noqa: F811
    _verify(service, "0.7.0")
    service.start_download()
    _verify(service, "0.8.0")
    monkeypatch.setattr(service.downloader, "start_background", lambda **_kw: False)  # one is already running
    assert not service.start_download()
    _finish(service, downloads[0])
    assert (_record() or {})["version"] == "0.7.0"


def test_the_same_release_verified_again_during_the_download_is_ready(service, downloads) -> None:  # noqa: F811
    _verify(service, "0.7.0")
    service.start_download()
    _verify(service, "0.7.0")
    _states, phases = _signals(service)
    _finish(service, downloads[0])
    assert phases == ["ready"] and (_record() or {})["version"] == "0.7.0"


def test_a_download_whose_release_is_no_longer_trusted_is_not_offered(service, downloads, monkeypatch) -> None:  # noqa: F811
    _verify(service, "0.7.0")
    service.start_download()
    service.client = _Client(_release("9.0.0"), _envelope("0.7.0"))  # the newest release fails verification
    service.check_now()
    _states, phases = _signals(service)
    _finish(service, downloads[0])  # it had finished before the cancel reached it
    assert _record() is None and "ready" not in phases


def test_a_supporter_gets_the_newer_release_right_after_the_older_download(service, downloads, monkeypatch) -> None:  # noqa: F811
    service.set_automation_gate(lambda: True)
    monkeypatch.setattr(service, "_enough_disk", lambda _manifest: True)
    active = [False]
    monkeypatch.setattr(service.downloader, "is_active", lambda: active[0])
    ready: list[str] = []
    service.auto_update_ready.connect(ready.append)
    _verify(service, "0.7.0")
    active[0] = True
    _verify(service, "0.8.0")
    assert len(downloads) == 1
    active[0] = False
    _finish(service, downloads[0])
    assert ready == [] and [c["destination"].name for c in downloads][1:] == ["ExileLens-v0.8.0-win64.zip"]


def test_the_downloader_is_free_again_when_it_reports(tmp_path: Path) -> None:
    def opener(_request, timeout):
        raise OSError("down")

    manager = DownloadManager(opener)
    seen: list[bool] = []
    manager.start_background(
        url="https://example.test/pkg.zip",
        destination=tmp_path / "pkg.zip",
        expected_size=10,
        expected_sha256="0" * 64,
        on_progress=lambda _done, _total: None,
        on_finished=lambda _result: seen.append(manager.is_active()),
    )
    manager._thread.join(5)
    assert seen == [False]


def test_the_updates_panel_offers_the_newer_release_after_the_older_download(service, downloads) -> None:  # noqa: F811
    from exilelens.ui.updates_panel import UpdatesPanel

    panel = UpdatesPanel(service.settings, service)
    _verify(service, "0.7.0")
    panel._start_download()
    service.download_progress.emit(50, 100)
    _verify(service, "0.8.0")
    _finish(service, downloads[0])
    assert not panel._download_btn.isHidden()
    assert panel._restart_btn.isHidden() and panel._cancel_btn.isHidden() and panel._progress.isHidden()
    panel.deleteLater()
