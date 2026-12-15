"""Send a reviewed support package to the ExileLens developer, on the user's explicit request.

This is not telemetry: nothing is sent unless the user clicks "Send to developer" on the Diagnostics page and confirms
the review dialog. The payload is the same sanitized ZIP the page can export locally
(``exilelens.diagnostics.bundle``) plus a small ``meta`` part: a fresh random report id (never reused, never linked to
the usage or diagnostic ids), the app version and the first part of the user's own note. The ExileLens cloud service
forwards it to the developer's private Discord channel and keeps only the report id and the day, for 7 days. When it
has forwarded its daily number of reports it keeps the package itself until it can forward it, at most 7 days. The
review dialog says so, and ``_QUEUE_HEADER`` tells the service that this app's user was told.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from typing import Callable

from exilelens._version import __version__
from exilelens.cloud.endpoint import cloud_base_url
from exilelens.cloud.transport import CloudHttp

PATH = "/v1/support/report"
NOTE_MAX = 500
SEND_TIMEOUT_SECONDS = 60
#: Only send this while ``exilelens.ui.support_bundle_dialog.SEND_TEXT`` says the package may wait at the service.
_QUEUE_HEADER = {"X-ExileLens-Support-Queue": "1"}


@dataclass(frozen=True)
class SupportSendResult:
    ok: bool
    reference: str = ""
    message: str = ""
    queued: bool = False  # accepted, and waiting at the service until it can be forwarded


def available(base_url: Callable[[], str | None] = cloud_base_url) -> bool:
    """True when this build has a cloud endpoint and networking is not switched off."""
    return bool(base_url())


def _multipart(meta: dict, bundle: bytes, boundary: str) -> bytes:
    head = (
        f"--{boundary}\r\n"
        'Content-Disposition: form-data; name="meta"\r\n'
        "Content-Type: application/json\r\n\r\n"
        f"{json.dumps(meta, separators=(',', ':'))}\r\n"
        f"--{boundary}\r\n"
        'Content-Disposition: form-data; name="bundle"; filename="exilelens-support.zip"\r\n'
        "Content-Type: application/zip\r\n\r\n"
    ).encode("utf-8")
    return head + bundle + f"\r\n--{boundary}--\r\n".encode("ascii")


_MESSAGES = {
    "not_configured": "Sending reports is not available right now. Export the support package and attach it to a GitHub issue instead.",
    "support_disabled": "Sending reports is switched off right now. Export the support package and attach it to a GitHub issue instead.",
    "daily_cap": "Too many reports were sent today. Please try again tomorrow, or export the package instead.",
    "source_daily_cap": "You have already sent several reports today. Please try again tomorrow, or export the package instead.",
    "rate_limited": "Please wait a minute before sending another report.",
    "payload_too_large": "The support package is too large to send. Export it instead.",
}


def send_support_report(
    bundle: bytes,
    note: str = "",
    *,
    base_url: Callable[[], str | None] = cloud_base_url,
    http_factory: Callable[[str], CloudHttp] | None = None,
) -> SupportSendResult:
    """Upload one support package. Blocking (call it off the UI thread); never raises."""
    url = base_url()
    if not url:
        return SupportSendResult(False, message=_MESSAGES["not_configured"])
    from exilelens.diagnostics.sanitize import sanitize_text

    meta: dict = {"schema": 1, "report_id": str(uuid.uuid4()), "app_version": __version__}
    clean_note = sanitize_text(note, max_len=NOTE_MAX).strip()
    if clean_note:
        meta["note"] = clean_note[:NOTE_MAX]
    boundary = f"exilelens-{uuid.uuid4().hex}"
    try:
        http = http_factory(url) if http_factory else CloudHttp(url, timeout=SEND_TIMEOUT_SECONDS)
        result = http.post_bytes(
            PATH,
            _multipart(meta, bundle, boundary),
            f"multipart/form-data; boundary={boundary}",
            headers=_QUEUE_HEADER,
        )
    except Exception:  # noqa: BLE001 - a failed upload must never raise into the UI
        return SupportSendResult(False, message="Could not send the report. Check your connection and try again.")
    if 200 <= result.status < 300:
        reference = str(result.body.get("reference") or meta["report_id"][:8])[:16]
        return SupportSendResult(True, reference=reference, queued=result.body.get("queued") is True)
    if result.status == 0:
        return SupportSendResult(False, message="Could not reach the ExileLens service. Check your connection and try again.")
    return SupportSendResult(False, message=_MESSAGES.get(result.code, "The report could not be delivered. Please try again later."))
