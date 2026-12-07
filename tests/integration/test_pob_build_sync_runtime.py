"""R3.0 smoke: the real PoB worker observes a saved equipped item and stays hot."""

from pathlib import Path
from xml.etree import ElementTree as ET

import pytest
from PySide6.QtWidgets import QApplication

from exilelens.app.build_cache import BuildCache
from exilelens.app.controller import EvaluationController
from exilelens.app.settings import AppSettings
from exilelens.items.evaluation import evaluate_item
from tests.test_perf01_async_build_load import _pump

pytestmark = [pytest.mark.integration, pytest.mark.real_pob, pytest.mark.itemcheck]
ROOT = Path(__file__).resolve().parents[2]


def test_saved_equipment_updates_real_baseline_without_reparsing_unchanged_save(tmp_path, monkeypatch, pob_config):
    app = QApplication.instance() or QApplication([])
    assert app is not None
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "app-data"))
    path = tmp_path / "linked.xml"
    original = ROOT / "fixtures/builds/core04_player_ring.xml"
    path.write_bytes(original.read_bytes())
    c = EvaluationController(
        AppSettings(pob_path=str(pob_config.pob_path), build_path=str(path)),
        build_cache=BuildCache(tmp_path / "cache"),
    )
    try:
        c.start_engine()
        c.load_build_async(str(path))
        assert _pump(lambda: c.build_info.is_ready and c.lane.scheduler.active is None, timeout=90)
        sync = c.build_sync
        sync._timer.setInterval(25)
        sync._debounce = 0.08
        sync.set_gate(lambda: True)  # injected test gate; production uses the signed lease accessor
        assert sync.set_enabled(True)
        assert _pump(lambda: sync.status()["message"] == "Build up to date", timeout=30)
        before_life = float(c.baseline_state.metrics["Life"])
        before_generation = c.baseline_generation
        tree = ET.parse(path)
        items = tree.getroot().find("Items")
        active = next(s for s in items.findall("ItemSet") if s.get("id") == items.get("activeItemSet"))
        ring_id = next(s.get("itemId") for s in active.findall("Slot") if s.get("name") == "Ring 1")
        ring = next(i for i in items.findall("Item") if i.get("id") == ring_id)
        ring.text = (ring.text or "").rstrip() + "\n+100 to maximum Life\n"
        tree.write(path, encoding="utf-8")
        assert _pump(lambda: c.baseline_generation > before_generation and c.build_info.is_ready
                     and c.lane.scheduler.active is None, timeout=90)
        assert float(c.baseline_state.metrics["Life"]) > before_life
        generation = c.baseline_generation
        reloads = c.lane.engine.reload_count
        stamp = sync.status()["last_synced"]
        path.write_bytes(path.read_bytes())
        assert _pump(lambda: sync.status()["last_synced"] > stamp, timeout=30)
        assert c.baseline_generation == generation and c.lane.engine.reload_count == reloads
        # The next real Item Check also reuses the acknowledged file metadata.
        result = evaluate_item(
            (ROOT / "fixtures/items/core04_offense_ring.txt").read_text(encoding="utf-8"),
            c.lane.engine, build_path=str(path), context="MAP",
        )
        assert c.lane.engine.reload_count == reloads
        assert any(row.get("restore", {}).get("pass") is True for row in result["slot_comparisons"])
        fingerprint = c.baseline_state.fingerprint
        path.write_text("<PathOfBuilding2><Build")
        assert _pump(lambda: "Sync failed" in sync.status()["message"], timeout=30)
        assert c.build_info.is_ready and c.baseline_state.fingerprint == fingerprint
    finally:
        c.shutdown()
