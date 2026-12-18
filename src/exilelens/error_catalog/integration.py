from __future__ import annotations

import logging
from typing import Any

from exilelens.diagnostics.events import record_event
from exilelens.diagnostics.sanitize import sanitize_text, sanitize_value
from exilelens.error_catalog.evaluation_limitations import describe_evaluation_limitation
from exilelens.error_catalog.refusals import is_expected_refusal
from exilelens.error_catalog.registry import get_error_definition
from exilelens.error_catalog.resolve import resolve_exception, resolve_from_engine_code
from exilelens.error_catalog.session import ErrorContextStore, EvaluationLimitationReport, StructuredErrorReport
from exilelens.errors import EngineError

logger = logging.getLogger(__name__)


def _emit_diagnostic_event(report: StructuredErrorReport) -> None:
    record_event(
        "error",
        report.code,
        detail=sanitize_value(
            {
                "subsystem": report.subsystem,
                "severity": report.severity,
                "engine_code": report.engine_code or None,
                "stage": report.context.get("stage"),
            }
        ),
    )


def record_structured_error(
    store: ErrorContextStore,
    report: StructuredErrorReport,
    exc: BaseException | None = None,
    *,
    expected_refusal: bool = False,
) -> StructuredErrorReport:
    store.record_error(report)
    _emit_diagnostic_event(report)
    # An expected refusal (see error_catalog.refusals) stays local: the player was told why, it is not a bug.
    if expected_refusal or is_expected_refusal(exc):
        return report
    # Optional, opt-in structured error reporting (a no-op unless the user enabled it). Only the registered
    # code and the exception object's type/frames are forwarded; the message is never read.
    from exilelens.cloud import hooks

    hooks.error_recorded(report.code, exc)
    return report


def record_engine_error(
    store: ErrorContextStore,
    exc: EngineError,
    *,
    subsystem: str,
    stage: str = "",
) -> StructuredErrorReport:
    details = dict(exc.details or {})
    if stage:
        details["stage"] = stage
    report = resolve_from_engine_code(exc.code, exc.message, subsystem=subsystem, details=details)
    return record_structured_error(store, report, exc)


def record_generic_failure(
    store: ErrorContextStore,
    message: str,
    *,
    el_code: str,
    subsystem: str,
    stage: str = "",
    context: dict[str, Any] | None = None,
    expected_refusal: bool = False,
) -> StructuredErrorReport:
    definition = get_error_definition(el_code) or get_error_definition("EL-APP-099")
    assert definition is not None
    payload = dict(context or {})
    if stage:
        payload["stage"] = stage
    report = StructuredErrorReport.from_definition(
        definition,
        message=message,
        subsystem=subsystem,
        context=payload,
    )
    return record_structured_error(store, report, expected_refusal=expected_refusal)


def record_exception(
    store: ErrorContextStore,
    exc: BaseException,
    *,
    subsystem: str,
    stage: str = "",
) -> StructuredErrorReport:
    report = resolve_exception(exc, subsystem=subsystem, stage=stage)
    return record_structured_error(store, report, exc)


def record_update_state(
    store: ErrorContextStore, state: str, version: str = "", *, reason: str = "", error: BaseException | None = None
) -> None:
    """EL-UPD-001 / EL-UPD-003 for a finished update check. For "failed", ``reason`` is the service's short word
    ("http_403", "dns", "timeout", ...) and ``error`` the original exception: the opt-in report takes its type and
    frames, never its message."""
    if state == "verification_failed":
        definition = get_error_definition("EL-UPD-001")
        assert definition is not None
        report = StructuredErrorReport.from_definition(
            definition,
            message=definition.explanation,
            subsystem="update",
            context={"remote_version": sanitize_text(version)},
        )
        record_structured_error(store, report)
    elif state == "failed":
        definition = get_error_definition("EL-UPD-003")
        assert definition is not None
        report = StructuredErrorReport.from_definition(
            definition,
            message=definition.explanation,
            subsystem="update",
            context={"reason": sanitize_text(reason)} if reason else {},
        )
        record_structured_error(store, report, error, expected_refusal=update_check_failure_is_network(reason))


# GitHub could not be reached or refused for a while: the player's network, a proxy, GitHub's rate limit or an
# outage. The check is retried later and fixes itself, so these stay local and never become cloud error reports.
_NETWORK_UPDATE_CHECK_FAILURES = frozenset({"timeout", "tls", "dns", "connection", "network", "http_403", "http_429"})


def update_check_failure_is_network(reason: str) -> bool:
    """True when a failed update check (EL-UPD-003) is the network's or GitHub's, not a fault of ExileLens.

    Only an answer ExileLens could not use (``invalid_response``, ``unexpected``, ``http_404``, an empty release
    list, ...) stays a cloud error report."""
    word = str(reason or "")
    if word in _NETWORK_UPDATE_CHECK_FAILURES:
        return True
    status = word.removeprefix("http_")
    return word.startswith("http_") and status.isdigit() and 500 <= int(status) <= 599


def record_evaluation_outcome(store: ErrorContextStore, result: dict[str, Any]) -> None:
    recommendation = result.get("recommendation") if isinstance(result, dict) else {}
    if not isinstance(recommendation, dict):
        return
    outcome = recommendation.get("evaluation_outcome") or {}
    if not isinstance(outcome, dict):
        return
    verdict = str(outcome.get("verdict") or "")
    coverage = str(outcome.get("coverage_class") or "")
    if verdict not in ("UNCERTAIN", "UNSUPPORTED"):
        return
    reasons = outcome.get("reason_codes") or outcome.get("reasons") or []
    primary_code = ""
    if isinstance(reasons, list) and reasons:
        first = reasons[0]
        if isinstance(first, dict):
            primary_code = str(first.get("code") or "")
        else:
            primary_code = str(first)
    if not primary_code:
        primary_code = str(outcome.get("reason_code") or outcome.get("reason") or "")
    definition = describe_evaluation_limitation(primary_code)
    if definition is None:
        definition = describe_evaluation_limitation("OFFENSE_MECHANICS_PARTIAL")
    if definition is None:
        return
    report = EvaluationLimitationReport.from_definition(
        definition,
        verdict=verdict,
        coverage_class=coverage,
    )
    store.record_limitation(report)
    record_event(
        "item_check",
        "evaluation_limitation",
        detail=sanitize_value(
            {
                "code": report.code,
                "verdict": verdict,
                "coverage_class": coverage,
            }
        ),
    )
