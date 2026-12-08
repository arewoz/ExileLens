"""Send to developer: the reviewed support package goes out only on request, as one multipart upload."""

from __future__ import annotations

import json
import re

from exilelens.cloud import support_report
from exilelens.cloud.transport import PostResult

ZIP = b"PK\x03\x04fake-zip-bytes"


class FakeHttp:
    def __init__(self, result: PostResult) -> None:
        self.result = result
        self.calls: list[tuple[str, bytes, str]] = []

    def post_bytes(self, path, data, content_type, *, headers=None):
        self.calls.append((path, data, content_type))
        return self.result


def _send(result: PostResult, note: str = ""):
    http = FakeHttp(result)
    outcome = support_report.send_support_report(
        ZIP, note, base_url=lambda: "https://api.example.test", http_factory=lambda _url: http
    )
    return outcome, http


def _parts(data: bytes, content_type: str) -> dict[str, bytes]:
    boundary = re.search(r"boundary=(\S+)", content_type).group(1).encode()
    parts: dict[str, bytes] = {}
    for chunk in data.split(b"--" + boundary)[1:-1]:
        header, _, body = chunk.strip(b"\r\n").partition(b"\r\n\r\n")
        name = re.search(rb'name="([^"]+)"', header).group(1).decode()
        parts[name] = body
    return parts


def test_the_package_and_a_small_meta_are_sent_as_one_multipart_upload() -> None:
    outcome, http = _send(PostResult(status=202, body={"ok": True, "reference": "6f1c2d3e"}), "Item Check froze on a ring")
    assert outcome.ok and outcome.reference == "6f1c2d3e"
    path, data, content_type = http.calls[0]
    assert path == "/v1/support/report" and content_type.startswith("multipart/form-data; boundary=")
    parts = _parts(data, content_type)
    assert parts["bundle"] == ZIP
    meta = json.loads(parts["meta"])
    assert set(meta) == {"schema", "report_id", "app_version", "note"}
    assert meta["schema"] == 1 and re.fullmatch(r"[0-9a-f-]{36}", meta["report_id"])
    assert meta["note"] == "Item Check froze on a ring"


def test_the_note_is_sanitized_and_bounded_and_each_report_gets_a_new_id() -> None:
    _outcome, http = _send(PostResult(status=202), "crash in C:\\Users\\someone\\Documents\\build.xml " + "x" * 900)
    _outcome2, http2 = _send(PostResult(status=202))
    first = json.loads(_parts(http.calls[0][1], http.calls[0][2])["meta"])
    second = json.loads(_parts(http2.calls[0][1], http2.calls[0][2])["meta"])
    assert "someone" not in first["note"] and len(first["note"]) <= support_report.NOTE_MAX
    assert "note" not in second
    assert first["report_id"] != second["report_id"]


def test_failures_become_plain_messages_and_never_raise() -> None:
    assert not _send(PostResult(status=0, code="network"))[0].ok
    capped = _send(PostResult(status=429, code="daily_cap"))[0]
    assert not capped.ok and "tomorrow" in capped.message
    mine = _send(PostResult(status=429, code="source_daily_cap"))[0]
    assert not mine.ok and "tomorrow" in mine.message
    off = _send(PostResult(status=503, code="not_configured"))[0]
    assert "GitHub issue" in off.message


def test_without_an_endpoint_nothing_is_sent() -> None:
    called = []
    outcome = support_report.send_support_report(ZIP, base_url=lambda: None, http_factory=lambda url: called.append(url))
    assert not outcome.ok and called == []
    assert support_report.available(lambda: None) is False
    assert support_report.available(lambda: "https://api.example.test") is True
