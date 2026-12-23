"""UF-01 Upgrades: service layer, PoB lane job, isolation from Item Check, and the page (offscreen)."""

from __future__ import annotations

import copy
import os
import re
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication

from exilelens.app.scheduler import KIND_PRIORITY, BoundedEvaluationScheduler
from exilelens.error_catalog.registry import engine_code_to_el, get_error_definition
from exilelens.errors import TradeWeightsUnavailable
from exilelens.upgrade.service import (
    UPGRADE_SLOTS,
    UpgradeSearchCache,
    compose_search,
    jewel_slot_rows,
    measure_slot,
    search_key,
    search_view,
    upgrade_slot_rows,
)
from exilelens.upgrade.trade_link import decode_search_query
from exilelens.upgrade.view import failure_state, minimum_text, state_text
from tests.test_uf01_search_intent import PAYLOAD, PRIORITIES

pytestmark = pytest.mark.itemcheck

_SRC = Path(__file__).resolve().parents[1] / "src" / "exilelens"

EQUIPMENT = {
    "equipment": [
        {"slot": "Ring 1", "physical_slot": "Ring 1", "equipped": True, "name": "Test Ring", "base_name": "Sapphire Ring",
         "rarity": "RARE", "raw": "Item Class: Rings\nRarity: Rare\nSECRET ITEM TEXT"},
        {"slot": "Helmet", "physical_slot": "Helmet", "equipped": False},
        {"slot": "Weapon 1", "physical_slot": "Weapon 1 Swap", "equipped": True, "name": "?", "base_name": "Ashen Staff",
         "rarity": "NORMAL"},
        {"slot": "Flask 1", "physical_slot": "Flask 1", "equipped": True, "name": "Life Flask"},
        {"slot": "Jewel 11184", "physical_slot": "Jewel 11184", "equipped": True, "name": "Gloom Eye", "base_name": "Ruby"},
        {"slot": "Jewel 2000", "physical_slot": "Jewel 2000", "equipped": False},
    ]
}
PRIMARY = {"pob_field": "TotalDPS", "damage_owner": "PLAYER", "confidence": "high"}
BUILD = {"build_name": "Test build", "fingerprint_hash": "fp1", "context": "MAP"}


class FakeEngine:
    def __init__(self) -> None:
        self.calls: list[tuple[str, list]] = []

    def trade_weights(self, slot, *, stat_weights=None, **_kw):
        self.calls.append((slot, list(stat_weights or [])))
        payload = copy.deepcopy(PAYLOAD)
        payload["stat_weights"] = list(stat_weights or [])
        return payload


# --------------------------------------------------------------------------- slot list


def test_slot_rows_follow_owner_order_and_never_carry_item_text() -> None:
    rows = upgrade_slot_rows(EQUIPMENT)
    assert [row["slot"] for row in rows] == list(UPGRADE_SLOTS)
    assert UPGRADE_SLOTS[:8] == ("Helmet", "Body Armour", "Gloves", "Boots", "Belt", "Amulet", "Ring 1", "Ring 2")
    ring = next(row for row in rows if row["slot"] == "Ring 1")
    assert ring["item_name"] == "Test Ring" and ring["group"] == "jewellery" and ring["equipped"]
    helmet = next(row for row in rows if row["slot"] == "Helmet")
    assert helmet["equipped"] is False and helmet["item_name"] == ""
    weapon = next(row for row in rows if row["slot"] == "Weapon 1")
    assert weapon["weapon_set"] == 2 and weapon["item_name"] == "Ashen Staff" and weapon["label"] == "Main hand"
    assert "SECRET" not in repr(rows) and all("raw" not in row for row in rows)
    assert "Flask 1" not in {row["slot"] for row in rows}


def test_jewel_rows_list_only_socketed_jewels() -> None:
    rows = jewel_slot_rows(EQUIPMENT)
    assert [row["slot"] for row in rows] == ["Jewel 11184"]
    assert rows[0]["group"] == "jewel" and rows[0]["item_name"] == "Gloom Eye"


# --------------------------------------------------------------------------- cache and worker half


def test_measure_slot_uses_the_mode_weights_and_caches_per_key() -> None:
    engine, cache = FakeEngine(), UpgradeSearchCache()
    kwargs = dict(primary=PRIMARY, cache=cache, fingerprint="fp1", pob_version="abc", weapon_set=1)
    first, cached = measure_slot(engine, slot="Ring 1", mode="BETTER_FOR_BUILD", **kwargs)
    assert cached is False and engine.calls[0][1] == [{"stat": "TotalDPS", "weight": 1.0}, {"stat": "TotalEHP", "weight": 0.5}]
    again, cached = measure_slot(engine, slot="Ring 1", mode="BETTER_FOR_BUILD", **kwargs)
    assert cached is True and again is first and len(engine.calls) == 1
    measure_slot(engine, slot="Ring 1", mode="FIX_MY_BUILD", **kwargs)
    assert engine.calls[-1][1] == [{"stat": "TotalDPS", "weight": 0.25}, {"stat": "TotalEHP", "weight": 1.0}]
    measure_slot(engine, slot="Ring 1", mode="BETTER_FOR_BUILD", **{**kwargs, "fingerprint": "fp2"})
    assert len(engine.calls) == 3 and len(cache) == 1  # the other build state was dropped


def test_measure_slot_limits_the_search_to_the_character_level() -> None:
    """A level-16 character must not be offered items it cannot equip: PoB Trader's Max Level = character level."""
    seen: list[dict] = []

    class LevelEngine(FakeEngine):
        def trade_weights(self, slot, *, stat_weights=None, **kw):
            seen.append(kw)
            return super().trade_weights(slot, stat_weights=stat_weights)

    engine, cache = LevelEngine(), UpgradeSearchCache()
    kwargs = dict(cache=cache, fingerprint="fp1", pob_version="abc", weapon_set=1)
    measure_slot(engine, slot="Ring 1", mode="BETTER_FOR_BUILD", primary={**PRIMARY, "character_level": 16}, **kwargs)
    assert seen[-1] == {"max_level": 16}
    measure_slot(engine, slot="Ring 1", mode="BETTER_FOR_BUILD", primary={**PRIMARY, "character_level": 17}, **kwargs)
    assert seen[-1] == {"max_level": 17} and len(seen) == 2  # a new level is a new search, not a cache hit
    measure_slot(engine, slot="Ring 1", mode="BETTER_FOR_BUILD", primary=PRIMARY, **kwargs)
    assert seen[-1] == {}  # level unknown: no level filter


def test_measure_context_reads_the_character_level() -> None:
    from exilelens.upgrade.service import measure_context

    class InfoEngine:
        def __init__(self, raw):
            self.raw = raw

        def get_metrics(self):
            return {"raw": self.raw, "fingerprint_hash": "fp"}

        def get_build_info(self):
            return {"build": {}}

    assert measure_context(InfoEngine({"CharacterLevel": 16}))[0]["character_level"] == 16
    assert measure_context(InfoEngine({}))[0]["character_level"] is None


def test_minion_build_searches_the_minion_damage_stat() -> None:
    engine = FakeEngine()
    generator, _ = measure_slot(engine, slot="Helmet", mode="BETTER_FOR_BUILD",
                                primary={"pob_field": "CombinedDPS", "damage_owner": "MINION"})
    assert engine.calls[0][1][0]["stat"] == "MinionCombinedDPS"
    assert generator["damage_stat"]["stat"] == "MinionCombinedDPS"


def test_cache_drops_everything_when_pob_affix_quality_changes() -> None:
    cache = UpgradeSearchCache()
    key = lambda slot: search_key(fingerprint="fp", pob_version="v", slot=slot, weapon_set=1, mode="BETTER_FOR_BUILD",  # noqa: E731
                                  stat_weights=[{"stat": "TotalDPS", "weight": 1.0}])
    cache.put(key("Ring 1"), {"diagnostics": {"affix_quality": 0.5}})
    cache.put(key("Ring 2"), {"diagnostics": {"affix_quality": 0.5}})
    assert len(cache) == 2
    cache.put(key("Amulet"), {"diagnostics": {"affix_quality": 1.0}})
    assert len(cache) == 1 and cache.get(key("Ring 1")) is None


def test_worker_job_measures_on_the_pob_lane_and_reports_the_fingerprint(monkeypatch) -> None:
    from exilelens.app import controller as controller_module
    from exilelens.app import controller_worker

    worker = controller_module._EvaluationWorker()
    engine = FakeEngine()
    worker._engine = engine
    worker._build_path = ""
    monkeypatch.setattr(controller_worker, "measure_context",
                        lambda _engine: ({**PRIMARY, "fingerprint_hash": "fp9"}, {}))
    seen: list = []
    worker.finished_upgrade_search.connect(lambda rid, payload, err: seen.append((rid, payload, err)))
    request = controller_module.UpgradeSearchRequest(request_id=7, slot="Ring 1", mode="BETTER_FOR_BUILD", baseline_generation=3)
    worker.run_upgrade_search(request)
    worker.run_upgrade_search(request)
    (rid, payload, err), (_, second, _) = seen
    assert rid == 7 and err is None and payload["fingerprint_hash"] == "fp9" and payload["from_cache"] is False
    assert second["from_cache"] is True and len(engine.calls) == 1
    assert payload["request_meta"] == {"request_id": 7, "baseline_generation": 3, "kind": "upgrade_search", "purpose": "page"}
    assert set(payload["slot_facts"]) == {"base_field", "blank_field"}
    assert "fingerprint_hash" not in payload["primary"]


def test_worker_job_reports_engine_errors_unchanged(monkeypatch) -> None:
    from exilelens.app import controller as controller_module
    from exilelens.app import controller_worker

    class Refusing(FakeEngine):
        def trade_weights(self, slot, **_kw):
            raise TradeWeightsUnavailable("missing", {"reason": "QUERYMODS_MISSING"})

    worker = controller_module._EvaluationWorker()
    worker._engine = Refusing()
    monkeypatch.setattr(controller_worker, "measure_context", lambda _engine: (dict(PRIMARY), {}))
    seen: list = []
    worker.finished_upgrade_search.connect(lambda rid, payload, err: seen.append((rid, payload, err)))
    worker.run_upgrade_search(controller_module.UpgradeSearchRequest(request_id=2, slot="Ring 1", mode="BETTER_FOR_BUILD"))
    rid, payload, err = seen[0]
    assert isinstance(err, TradeWeightsUnavailable) and err.reason == "QUERYMODS_MISSING" and payload["slot"] == "Ring 1"


def test_upgrade_search_waits_behind_item_check_and_analyze_build() -> None:
    started: list = []
    scheduler = BoundedEvaluationScheduler(started.append)
    busy = SimpleNamespace(request_id=1, kind="prewarm")
    scheduler.submit(busy)
    scheduler.submit(SimpleNamespace(request_id=2, kind="upgrade_search", priority=35))
    scheduler.submit(SimpleNamespace(request_id=3, kind="analysis"))
    scheduler.submit(SimpleNamespace(request_id=4, kind="gameplay"))
    assert KIND_PRIORITY["gameplay"] > KIND_PRIORITY["analysis"] > KIND_PRIORITY["upgrade_search"] > KIND_PRIORITY["prewarm"]
    scheduler.complete(busy)
    order = [started[-1].request_id]
    while scheduler.active is not None:
        scheduler.complete(scheduler.active)
        if scheduler.active is not None:
            order.append(scheduler.active.request_id)
    assert order == [4, 3, 2]


def test_item_check_never_runs_the_trade_generator() -> None:
    """Only the engine wrapper and the Upgrades service may call the verb; Item Check code never does."""
    callers = sorted(
        str(path.relative_to(_SRC)).replace("\\", "/")
        for path in _SRC.rglob("*.py")
        if re.search(r"\btrade_weights\(", path.read_text(encoding="utf-8"))
    )
    assert callers == ["engine.py", "upgrade/service.py"]
    pipeline = (_SRC / "items" / "pipeline.py")
    if pipeline.exists():
        assert "upgrade" not in re.findall(r"from exilelens\.(\w+)", pipeline.read_text(encoding="utf-8"))


def test_trade_weights_errors_have_catalog_entries() -> None:
    assert engine_code_to_el("TRADE_WEIGHTS_UNAVAILABLE") == "EL-POB-005"
    assert engine_code_to_el("TRADE_WEIGHTS_FAILED") == "EL-POB-006"
    for code in ("EL-POB-005", "EL-POB-006"):
        definition = get_error_definition(code)
        assert definition is not None and "reason" in definition.diagnostic_fields and definition.recovery_action


# --------------------------------------------------------------------------- UI half (pure)


def _generator():
    return {**copy.deepcopy(PAYLOAD), **measure_slot(FakeEngine(), slot="Ring 1", mode="BETTER_FOR_BUILD", primary=PRIMARY)[0]}


def test_compose_search_builds_a_sorted_link_and_flips_the_minimum_without_pob() -> None:
    generator = _generator()
    on = compose_search(generator, mode="BETTER_FOR_BUILD", build=BUILD, primary=PRIMARY, league="Dawn of the Hunt")
    off = compose_search(generator, mode="BETTER_FOR_BUILD", build=BUILD, primary=PRIMARY, league="Dawn of the Hunt",
                         beat_current=False)
    assert on["url"].startswith("https://www.pathofexile.com/trade2/search/poe2/Dawn%20of%20the%20Hunt?q=")
    assert decode_search_query(on["url"])["stats"][0]["value"]["min"] == 50.0
    assert "min" not in decode_search_query(off["url"])["stats"][0]["value"]
    assert on["sort_hint"] is True and on["body"]["sort"] == {"statgroup.0": "desc"}
    view = on["view"]
    assert view["status"] == "READY" and view["current_item"] == "Test Ring" and view["beat_current"] is True
    assert max(row["share"] for row in view["weights"]) == 1.0
    assert {floor["text"] for floor in view["floors"]} >= {"Fire resistance at least 15%", "Strength at least 20"}
    floors = {floor["text"]: floor for floor in view["floors"]}
    assert floors["Fire resistance at least 15%"]["in_search"] is True
    assert floors["Strength at least 20"]["in_search"] is True and floors["Strength at least 20"]["helper"] == ""
    assert "current item's own modifiers" in minimum_text(view)


def test_fix_gaps_view_lists_the_measured_gaps() -> None:
    composed = compose_search(_generator(), mode="FIX_MY_BUILD", build=BUILD, primary=PRIMARY, priorities=PRIORITIES)
    assert composed["view"]["fix_targets"] and composed["view"]["fix_targets"][0]["text"].startswith("Lightning resistance")
    assert composed["view"]["minimum_source"] == "HEURISTIC_DEFICIT_FRACTION"


@pytest.mark.parametrize(
    "failure, state",
    [
        ({"code": "TRADE_WEIGHTS_UNAVAILABLE", "reason": "QUERYMODS_MISSING"}, "QUERYMODS_MISSING"),
        ({"code": "TRADE_WEIGHTS_UNAVAILABLE", "reason": "GENERATOR_INCOMPATIBLE"}, "POB_INCOMPATIBLE"),
        ({"code": "TRADE_WEIGHTS_FAILED", "reason": "UNSUPPORTED_SLOT"}, "UNSUPPORTED_SLOT"),
        ({"code": "TRADE_WEIGHTS_FAILED", "reason": "GENERATOR_FAILED"}, "FAILED"),
        ({"code": "WORKER_UNHEALTHY"}, "POB_NOT_CONNECTED"),
        ({"code": "NO_BUILD_LOADED"}, "NO_BUILD"),
        ({"code": "RESTORE_FAILED", "reason": "TRADE_WEIGHTS_STATE_CHANGED"}, "FAILED"),
    ],
)
def test_failures_map_to_board_f_states(failure, state) -> None:
    assert failure_state(failure) == state
    tone, title, detail = state_text(state)
    assert title and detail and tone in {"plain", "warn", "error"}


# --------------------------------------------------------------------------- the page


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


class FakeController(QObject):
    upgrade_search_finished = Signal(object)
    upgrade_search_failed = Signal(object)
    baseline_state_changed = Signal(object)
    analysis_finished = Signal(object)

    def __init__(self, *, analysis_current: bool = True) -> None:
        super().__init__()
        self.build_info = SimpleNamespace(is_ready=True)
        self.baseline_state = SimpleNamespace(state="READY")
        self.generation = 1
        self.analysis_current = analysis_current
        self.submitted: list[tuple[str, str, int]] = []

    def upgrade_equipment(self):
        return EQUIPMENT

    def upgrade_context(self):
        return {"build": BUILD, "priorities": PRIORITIES if self.analysis_current else None,
                "analysis_current": self.analysis_current, "league": "Standard", "baseline_generation": self.generation}

    def submit_upgrade_search(self, slot, mode, *, weapon_set=1):
        self.submitted.append((slot, mode, weapon_set))
        return len(self.submitted)

    def finish(self, *, stale: bool = False) -> None:
        slot, mode, _ = self.submitted[-1]
        generator = _generator()
        self.upgrade_search_finished.emit({
            "slot": slot, "mode": mode, "generator": generator, "primary": dict(PRIMARY), "stale": stale,
            "request_meta": {"request_id": len(self.submitted), "baseline_generation": self.generation},
        })


def _page(qapp, **kwargs):
    from exilelens.ui.upgrades_page import UpgradesPage

    controller = FakeController(**kwargs)
    navigated: list[str] = []
    page = UpgradesPage(controller, navigate=navigated.append)
    page.resize(900, 800)
    return page, controller, navigated


def _open_ring(page):
    ring = next(row for row in page.slot_rows() if row.slot_data["slot"] == "Ring 1")
    ring.search_button.click()


def test_page_lists_slots_and_runs_one_search_per_click(qapp) -> None:
    page, controller, _ = _page(qapp)
    assert [row.slot_data["slot"] for row in page.slot_rows()] == list(UPGRADE_SLOTS)
    assert [row.label.text() for row in page.slot_rows()][:2] == ["Helmet", "Body armour"]
    _open_ring(page)
    assert controller.submitted == [("Ring 1", "BETTER_FOR_BUILD", 1)]
    assert page.view() == "SLOT" and page.state() == "RUNNING"
    controller.finish()
    assert page.state() == "READY" and page.trade_url().startswith("https://www.pathofexile.com/trade2/search/poe2/Standard?q=")
    assert not page._sort_hint.isHidden()
    assert page._beat_row.label.text() == "Only items that beat my current Ring 1"
    assert page._beat_switch.isChecked()


def test_switch_recomposes_locally_without_another_pob_run(qapp) -> None:
    page, controller, _ = _page(qapp)
    _open_ring(page)
    controller.finish()
    first = page.trade_url()
    page._beat_switch.setChecked(False)
    assert len(controller.submitted) == 1
    assert page.trade_url() != first
    assert "min" not in decode_search_query(page.trade_url())["stats"][0]["value"]


def test_better_by_at_least_defaults_to_five_percent_and_recomposes_locally(qapp) -> None:
    page, controller, _ = _page(qapp)
    _open_ring(page)
    controller.finish()
    assert page.margin() == 5
    assert decode_search_query(page.trade_url())["stats"][0]["value"]["min"] == 52.5  # the ring's own Sum, 50, + 5%
    page.set_margin(0)
    assert decode_search_query(page.trade_url())["stats"][0]["value"]["min"] == 50.0
    page.set_margin(20)
    assert decode_search_query(page.trade_url())["stats"][0]["value"]["min"] == 60.0
    assert len(controller.submitted) == 1  # no new PoB run
    page._beat_switch.setChecked(False)
    assert not page._margin_switch.isEnabled()


def test_open_and_copy_use_the_composed_link(qapp, monkeypatch) -> None:
    from exilelens.ui import upgrades_page

    page, controller, _ = _page(qapp)
    _open_ring(page)
    controller.finish()
    opened: list = []
    monkeypatch.setattr(upgrades_page.QDesktopServices, "openUrl", lambda url: opened.append(url.toString()))
    page._open_btn.click()
    assert opened and opened[0].startswith("https://www.pathofexile.com/trade2/search/poe2/")
    page._copy_btn.click()
    assert QApplication.clipboard().text() == page.trade_url()


def test_copy_in_game_search_puts_the_text_on_the_clipboard_only(qapp, monkeypatch) -> None:
    from exilelens.ui import upgrades_page

    page, controller, _ = _page(qapp)
    _open_ring(page)
    controller.finish()
    opened: list = []
    monkeypatch.setattr(upgrades_page.QDesktopServices, "openUrl", opened.append)
    watched: list = []
    controller.start_upgrade_watch = lambda **kw: watched.append(kw)
    assert page._ingame_btn.text() == "Copy in-game search" and page._ingame_btn.isEnabled()
    page._ingame_btn.click()
    assert QApplication.clipboard().text() == '"class: rings" "increased damage|to maximum"'
    assert "only highlights items; Item Check gives the verdict" in page._copied.text() and not page._copied.isHidden()
    assert not opened and not watched and len(controller.submitted) == 1
    page._beat_switch.setChecked(False)
    assert page._copied.isHidden() and page._ingame_btn.isEnabled()


def test_in_game_search_works_without_a_trade_league(qapp) -> None:
    page, controller, _ = _page(qapp)
    context = controller.upgrade_context()
    controller.upgrade_context = lambda: {**context, "league": ""}
    _open_ring(page)
    controller.finish()
    assert not page._copy_btn.isEnabled() and page._ingame_btn.isEnabled()


def test_querymods_missing_shows_the_pob_trader_hint(qapp) -> None:
    page, controller, _ = _page(qapp)
    _open_ring(page)
    controller.upgrade_search_failed.emit({"request_id": 1, "slot": "Ring 1", "code": "TRADE_WEIGHTS_UNAVAILABLE",
                                           "reason": "QUERYMODS_MISSING"})
    assert page.state() == "FAILED" and not page._slot_notice.isHidden()
    assert page._slot_notice.property("tone") == "warn"
    assert "Trader" in page._slot_notice._text.text() and page._results.isHidden()


def test_build_change_greys_the_result_and_offers_check_again(qapp) -> None:
    page, controller, _ = _page(qapp)
    _open_ring(page)
    controller.finish()
    controller.generation = 2
    controller.baseline_state_changed.emit(None)
    assert page.state() == "STALE" and not page._results.isHidden() and not page._results.isEnabled()
    assert page._notice_button.text() == "Check again"
    page._notice_button.click()
    assert len(controller.submitted) == 2 and page.state() == "RUNNING"


def test_fix_gaps_without_analysis_asks_for_analyze_build_and_runs_nothing(qapp) -> None:
    page, controller, navigated = _page(qapp, analysis_current=False)
    page.set_mode("FIX_MY_BUILD")
    _open_ring(page)
    assert controller.submitted == [] and page.state() == "FAILED"
    page._notice_button.click()
    assert navigated == ["build_analysis"]


def test_fix_gaps_shows_gaps_and_locks_the_switch(qapp) -> None:
    page, controller, _ = _page(qapp)
    page.set_mode("FIX_MY_BUILD")
    _open_ring(page)
    assert controller.submitted[-1][1] == "FIX_MY_BUILD"
    controller.finish()
    assert page.state() == "READY" and not page._targets_host.isHidden()
    assert not page._beat_switch.isEnabled()


def test_jewels_are_listed_only_on_demand(qapp) -> None:
    page, _, _ = _page(qapp)
    assert page.jewel_rows() == []
    page._jewel_toggle.click()
    assert [row.slot_data["slot"] for row in page.jewel_rows()] == ["Jewel 11184"]


def test_no_build_shows_board_f_state_instead_of_slots(qapp) -> None:
    page, controller, _ = _page(qapp)
    controller.build_info = SimpleNamespace(is_ready=False)
    page.refresh()
    assert not page._page_notice.isHidden() and page._list_host.isHidden()
    assert "No build loaded" in page._page_notice._text.text()


def test_an_empty_off_hand_next_to_a_two_handed_weapon_is_not_listed() -> None:
    staff = {"equipment": [
        {"slot": "Weapon 1", "equipped": True, "name": "Victory Pillar", "base_name": "Ashen Staff", "type": "Staff"},
        {"slot": "Weapon 2", "equipped": False},
    ]}
    assert "Weapon 2" not in [row["slot"] for row in upgrade_slot_rows(staff)]
    bow = {"equipment": [
        {"slot": "Weapon 1", "equipped": True, "name": "b", "base_name": "Short Bow", "type": "Bow"},
        {"slot": "Weapon 2", "equipped": False},
    ]}
    assert "Weapon 2" in [row["slot"] for row in upgrade_slot_rows(bow)]  # a quiver goes there


def test_search_stats_are_ordered_by_what_pob_measured_they_add() -> None:
    generator = {
        "axes": {
            "base": {"CombinedDPS": 1_000.0, "TotalEHP": 10_000.0},
            "blank_item": {"CombinedDPS": 1_000.0, "TotalEHP": 10_000.0},
            "per_mod": [
                {"trade_id": "explicit.small", "line": "+10 to Strength",
                 "axes": {"CombinedDPS": 1_010.0, "TotalEHP": 10_000.0}},
                {"trade_id": "explicit.big", "line": "+2 to Level of all Spell Skills",
                 "axes": {"CombinedDPS": 1_240.0, "TotalEHP": 10_000.0}},
                {"trade_id": "explicit.life", "line": "+80 to maximum Life",
                 "axes": {"CombinedDPS": 1_000.0, "TotalEHP": 10_600.0}},
            ],
        },
        "damage_stat": {"stat": "CombinedDPS"},
    }
    intent = {"mode": "BETTER_FOR_BUILD", "retrieval": {"weights": [
        {"trade_id": "explicit.small", "weight": 5.0, "text": "# to Strength"},
        {"trade_id": "explicit.life", "weight": 1.0, "text": "# to maximum Life"},
        {"trade_id": "explicit.big", "weight": 2.0, "text": "# to Level of all Spell Skills"},
        {"trade_id": "pseudo.pseudo_total_life", "weight": 3.0, "text": "+# total maximum Life"},
    ]}}
    rows = search_view(intent, generator)["weights"]
    assert [row["trade_id"] for row in rows] == [
        "explicit.big", "explicit.life", "explicit.small", "pseudo.pseudo_total_life"]
    assert [row["gain_text"] for row in rows] == ["+24% damage", "+6% EHP", "+1% damage", ""]
    assert rows[0]["share"] == 1.0 and rows[-1]["share"] == 0.0
    assert rows[0]["example"] == "+2 to Level of all Spell Skills"
    assert [row["weight"] for row in rows] == [2.0, 1.0, 5.0, 3.0]  # the search keeps PoB's own weights
