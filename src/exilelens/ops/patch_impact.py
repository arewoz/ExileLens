"""Classify PoE2 patch notes into subsystem impact. Never rewrites product code."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Iterable

from exilelens.ops.models import ImpactLevel
from exilelens.ops.paths import regression_registry_path, repo_root
from exilelens.ops.regression import load_registry

# Registry evidence under this prefix needs a real PoB2 runtime (integration/real_pob markers).
# game-update stays offline: such tests are reported, never run.
REAL_POB_TEST_PREFIX = "tests/integration/"

CATEGORIES = (
    "items_modifiers",
    "skills_gems",
    "passive_tree",
    "defensive_mechanics",
    "currency_economy",
    "trade_api",
    "item_slots_classes",
    "game_client_input_ui",
    "pob_import",
    "irrelevant",
)

_CATEGORY_KEYWORDS: dict[str, tuple[str, ...]] = {
    "items_modifiers": (
        "affix",
        "modifier",
        "implicit",
        "explicit",
        "item class",
        "base type",
        "unique",
        "rare item",
        "magic item",
        "socket",
        "rune",
        "desecrat",
    ),
    "skills_gems": (
        "skill gem",
        "support gem",
        "spirit gem",
        "damage conversion",
        "ailment",
        "combo",
        "totem",
        "minion",
        "cast on",
        "skill",
        "gem",
    ),
    "passive_tree": (
        "passive tree",
        "passive skill",
        "notable",
        "keystone",
        "atlas tree",
        "weapon set",
        "node id",
    ),
    "defensive_mechanics": (
        "energy shield",
        "armour",
        "evasion",
        "resistance",
        "life",
        "ward",
        "block",
        "deflect",
        "stun",
        "overcapped",
    ),
    "currency_economy": (
        "divine",
        "exalted",
        "chaos orb",
        "currency",
        "exchange",
        "gold",
        "trade currency",
    ),
    "trade_api": (
        "trade site",
        "trade api",
        "pathofexile.com/api",
        "listing",
        "whisper",
        "market",
        "stash tab",
    ),
    "item_slots_classes": (
        "helmet",
        "body armour",
        "gloves",
        "boots",
        "belt",
        "amulet",
        "ring",
        "weapon",
        "offhand",
        "focus",
        "shield",
        "quiver",
        "jewel",
    ),
    "game_client_input_ui": (
        "clipboard",
        "shift+c",
        "hotkey",
        "alt-tab",
        "overlay",
        "client",
        "ui scale",
        "fullscreen",
    ),
    "pob_import": (
        "path of building",
        "pob",
        "import code",
        "passive tree code",
        "character import",
    ),
}

_HIGH = ("removed", "rework", "rewritten", "breaking", "disabled", "no longer", "replaced by")
_MEDIUM = ("changed", "adjusted", "added", "now", "instead", "increased", "reduced", "new gem", "new item")
_LOW = ("tooltip", "visual", "audio", "description", "wording", "art")


@dataclass
class ClassifiedEntry:
    text: str
    categories: list[str]
    impact: str
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class PatchImpactReport:
    game_version: str | None
    previous_verified_version: str | None
    patch_source: str
    entries: list[ClassifiedEntry] = field(default_factory=list)
    selected_tests: list[str] = field(default_factory=list)
    real_pob_tests: list[str] = field(default_factory=list)
    test_results: dict[str, Any] | None = None
    manual_verification_required: list[str] = field(default_factory=list)
    compatibility_decision: str = "UNVERIFIED"
    notes: list[str] = field(default_factory=list)

    @property
    def relevant_entries(self) -> list[ClassifiedEntry]:
        return [entry for entry in self.entries if "irrelevant" not in entry.categories]

    def counts(self) -> dict[str, int]:
        relevant = self.relevant_entries
        return {
            "total_relevant": len(relevant),
            "NO_IMPACT": sum(1 for entry in self.entries if entry.impact == ImpactLevel.NONE.value),
            "LOW": sum(1 for entry in relevant if entry.impact == ImpactLevel.LOW.value),
            "MEDIUM": sum(1 for entry in relevant if entry.impact == ImpactLevel.MEDIUM.value),
            "HIGH": sum(1 for entry in relevant if entry.impact == ImpactLevel.HIGH.value),
        }

    def affected_systems(self) -> list[str]:
        names: list[str] = []
        for entry in self.relevant_entries:
            for category in entry.categories:
                if category != "irrelevant" and category not in names:
                    names.append(category)
        return names

    def to_dict(self) -> dict[str, Any]:
        counts = self.counts()
        return {
            "game_version": self.game_version,
            "previous_verified_version": self.previous_verified_version,
            "patch_source": self.patch_source,
            "total_relevant_entries": counts["total_relevant"],
            "NO_IMPACT": counts["NO_IMPACT"],
            "LOW": counts["LOW"],
            "MEDIUM": counts["MEDIUM"],
            "HIGH": counts["HIGH"],
            "affected_systems": self.affected_systems(),
            "selected_tests": self.selected_tests,
            "real_pob_tests_not_run": self.real_pob_tests,
            "test_results": self.test_results,
            "manual_verification_required": self.manual_verification_required,
            "compatibility_decision": self.compatibility_decision,
            "notes": self.notes
            + [
                "Patch-note wording MUST NOT be used to rewrite product behavior. "
                "Detection → analysis → tests first. Code changes require identified impact or failure."
            ],
            "entries": [entry.to_dict() for entry in self.entries],
        }


def parse_notes_text(text: str) -> list[str]:
    entries: list[str] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        line = re.sub(r"^[-*•]\s+", "", line)
        if len(line) >= 8:
            entries.append(line)
    return entries


def classify_entry(text: str) -> ClassifiedEntry:
    lowered = text.lower()
    matched: list[str] = []
    for category, keywords in _CATEGORY_KEYWORDS.items():
        if any(keyword in lowered for keyword in keywords):
            matched.append(category)
    if not matched:
        return ClassifiedEntry(text=text, categories=["irrelevant"], impact=ImpactLevel.NONE.value, reason="no subsystem keywords")
    if any(token in lowered for token in _HIGH):
        impact = ImpactLevel.HIGH.value
        reason = "removal/rework language"
    elif any(token in lowered for token in _MEDIUM):
        impact = ImpactLevel.MEDIUM.value
        reason = "mechanical change language"
    elif any(token in lowered for token in _LOW):
        impact = ImpactLevel.LOW.value
        reason = "presentation/tooltip language"
    else:
        impact = ImpactLevel.LOW.value
        reason = "keyword match without strong change verbs"
    return ClassifiedEntry(text=text, categories=matched, impact=impact, reason=reason)


def load_test_map(root: Path | None = None) -> dict[str, list[str]]:
    """Category -> regression test node ids, derived from ``ops/regression_registry.json``.

    Registry ``subsystem`` values use the CATEGORIES names, so the registry is the single source of
    truth (there is no separate patch-test map). Raises RegressionRegistryError if it is invalid.
    """
    base = root or repo_root()
    mapping: dict[str, list[str]] = {}
    for entry in load_registry(regression_registry_path(base), root=base):
        bucket = mapping.setdefault(entry.subsystem, [])
        for test in entry.tests:
            if test.nodeid not in bucket:
                bucket.append(test.nodeid)
    return mapping


def select_tests(categories: Iterable[str], root: Path | None = None) -> list[str]:
    mapping = load_test_map(root)
    selected: list[str] = []
    for category in categories:
        for test in mapping.get(category, []):
            if test not in selected:
                selected.append(test)
    return selected


def classify_notes(
    entries: Iterable[str],
    *,
    game_version: str | None,
    previous_verified_version: str | None,
    patch_source: str,
    root: Path | None = None,
) -> PatchImpactReport:
    classified = [classify_entry(entry) for entry in entries]
    report = PatchImpactReport(
        game_version=game_version,
        previous_verified_version=previous_verified_version,
        patch_source=patch_source,
        entries=classified,
    )
    mapping = load_test_map(root)
    for category in report.affected_systems():
        tests = mapping.get(category, [])
        if not tests:
            report.notes.append(f"No regression-registry tests for '{category}'; it needs manual verification.")
        for test in tests:
            bucket = report.real_pob_tests if test.startswith(REAL_POB_TEST_PREFIX) else report.selected_tests
            if test not in bucket:
                bucket.append(test)
    if report.real_pob_tests:
        report.manual_verification_required.append(
            "Real-PoB regression tests listed in real_pob_tests_not_run need a separate real-PoB run"
        )
    if report.counts()["HIGH"]:
        report.manual_verification_required.append("HIGH-impact entries present; in-game capture/eval required")
    if "game_client_input_ui" in report.affected_systems():
        report.manual_verification_required.append("Client/input changes cannot be fully proven offline")
    if not report.relevant_entries:
        report.compatibility_decision = "SUPPORTED"
        report.notes.append("No relevant patch entries classified. Still do not rewrite product code.")
    else:
        report.compatibility_decision = "UNVERIFIED"
        report.notes.append("Compatibility stays UNVERIFIED until selected tests and any manual checks pass.")
    return report
