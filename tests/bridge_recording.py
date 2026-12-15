"""Answers of the real PoB bridge, recorded once and replayed by tests that need no PoB.

The recording holds exactly what ``Engine`` received over the worker protocol, before any ``worker.decorate_*``. The build is a
public-corpus fixture and the item is invented, so nothing in it belongs to a player; the local build path is replaced.

Record again (needs the installed PoB; a new PoB version or a changed bridge answer is the reason to)::

    python -m tests.bridge_recording
"""

from __future__ import annotations

import copy
import json
from functools import lru_cache
from pathlib import Path
from typing import Any

from exilelens.errors import raise_from_payload

ROOT = Path(__file__).resolve().parents[1]
PATH = ROOT / "tests" / "fixtures" / "bridge_recordings" / "bow_build_ring_check.json"
BUILD = ROOT / "fixtures" / "builds" / "public_corpus" / "core04_bow_quiver.xml"
#: What the recording says instead of the recording machine's build path.
BUILD_LABEL = "recorded-build.xml"

#: An invented ring, as the game copies it.
RING_TEXT = """Item Class: Rings
Rarity: Rare
Example Loop
Sapphire Ring
--------
Requirements:
Level: 60
--------
Item Level: 80
--------
+24% to Cold Resistance (implicit)
--------
+95 to maximum Life
+30% to Fire Resistance
Adds 10 to 20 Cold Damage to Attacks
"""


@lru_cache(maxsize=1)
def _load() -> dict[str, Any]:
    return json.loads(PATH.read_text(encoding="utf-8"))


def _expand(value: Any, blocks: dict[str, Any]) -> Any:
    if isinstance(value, dict):
        if set(value) == {"$block"}:
            return _expand(blocks[value["$block"]], blocks)
        return {key: _expand(item, blocks) for key, item in value.items()}
    if isinstance(value, list):
        return [_expand(item, blocks) for item in value]
    return value


def names() -> list[str]:
    return sorted(_load()["calls"])


def recorded_answer(name: str) -> dict[str, Any]:
    """``{"result": ...}`` or ``{"error": ...}``; a fresh copy, because ``decorate_*`` changes it in place."""
    call = _load()["calls"][name]
    return _expand({key: call[key] for key in ("result", "error") if key in call}, _load()["blocks"])


def replay(name: str) -> Any:
    """The recorded result as the protocol client returns it, or the recorded error raised."""
    answer = recorded_answer(name)
    if "error" in answer:
        raise_from_payload(answer["error"])
    return answer["result"]


# --- recording ---------------------------------------------------------------------------------------------------------


def _share_blocks(value: Any, blocks: dict[str, Any], seen: dict[str, int], *, write: bool) -> Any:
    """Store a large dict that occurs more than once (a fingerprint, a metrics table) only once."""
    if isinstance(value, dict):
        key = json.dumps(value, sort_keys=True)
        if len(key) > 400:
            if not write:
                seen[key] = seen.get(key, 0) + 1
                if seen[key] > 1:
                    return value
            elif seen[key] > 1:
                import hashlib

                name = hashlib.sha256(key.encode()).hexdigest()[:10]
                if name not in blocks:
                    blocks[name] = None          # reserve: the content may hold shared blocks itself
                    blocks[name] = {k: _share_blocks(v, blocks, seen, write=True) for k, v in value.items()}
                return {"$block": name}
        return {k: _share_blocks(v, blocks, seen, write=write) for k, v in value.items()}
    if isinstance(value, list):
        return [_share_blocks(item, blocks, seen, write=write) for item in value]
    return value


def _record() -> None:
    from exilelens.config import PobConfig, detect_common_pob_installation, detect_pob_identity
    from exilelens.engine import Engine
    from exilelens.errors import EngineError
    from exilelens.items.evaluation import evaluate_item

    pob = detect_common_pob_installation()
    assert pob is not None, "no installed Path of Building (PoE2)"
    log: list[dict[str, Any]] = []
    calls: dict[str, dict[str, Any]] = {}

    with Engine(PobConfig(pob), use_subprocess=True) as engine:
        client = engine._session
        send = client.request

        def request(method: str, params: dict[str, Any] | None = None, **kwargs: Any) -> Any:
            entry: dict[str, Any] = {"method": method, "params": copy.deepcopy(params or {})}
            log.append(entry)
            try:
                result = send(method, params, **kwargs)
            except EngineError as exc:
                entry["error"] = exc.to_dict()
                raise
            entry["result"] = copy.deepcopy(result)
            return result

        client.request = request

        def keep(name: str, method: str) -> None:
            calls[name] = next(entry for entry in reversed(log) if entry["method"] == method)

        # One Item Check exactly as the app runs it: deferred restore, then finalize.
        evaluate_item(RING_TEXT, engine, build_path=str(BUILD), defer_restore=True)
        keep("load_build", "load_build")
        keep("parse_item", "parse_item")
        keep("evaluate_item_slots_deferred", "evaluate_item_slots")
        keep("get_skill_report", "get_skill_report")
        engine.finalize_transaction()
        keep("finalize_transaction", "finalize_transaction")
        engine.finalize_transaction()
        keep("finalize_transaction_idle", "finalize_transaction")

        sent = calls["evaluate_item_slots_deferred"]["params"]
        slots, keys = sent["slots"], sent.get("component_keys")
        engine.evaluate_item_slots(slots, RING_TEXT, context="MAP", component_keys=keys)
        keep("evaluate_item_slots", "evaluate_item_slots")
        for name in ("get_build_info", "get_metrics", "get_equipment", "list_loadouts", "list_item_sets"):
            getattr(engine, name)()
            keep(name, name)

        worn = {entry["slot"]: entry for entry in calls["get_equipment"]["result"]["equipment"]}
        weaker = "\n".join(worn["Ring 1"]["raw"].rstrip("\n").split("\n")[:-1])
        engine.evaluate_item_slots(slots, RING_TEXT, context="MAP", baseline_overrides={"Ring 1": weaker})
        keep("evaluate_item_slots_override", "evaluate_item_slots")
        engine.evaluate_item_variants(slots, [RING_TEXT, RING_TEXT.replace("+95", "+20")], context="MAP")
        keep("evaluate_item_variants", "evaluate_item_variants")
        engine.evaluate_candidate("Ring 1", RING_TEXT, context="MAP")
        keep("evaluate_candidate", "evaluate_candidate")
        engine.evaluate_slot_cleared("Ring 1", context="MAP")
        keep("evaluate_slot_cleared", "evaluate_slot_cleared")
        engine.evaluate_gear_plan([{"slot": "Ring 1", "item_raw": RING_TEXT}], context="MAP")
        keep("evaluate_gear_plan", "evaluate_gear_plan")
        effects = calls["load_build"]["result"]["build"]["effect_catalog"]["effects"]
        engine.read_effect_metrics(effects[0]["reference"])
        keep("read_effect_metrics", "read_effect_metrics")

        for name, method, call in (
            ("parse_item_failed", "parse_item", lambda: engine.parse_item("not an item")),
            ("evaluate_item_slots_bad_slot", "evaluate_item_slots",
             lambda: engine.evaluate_item_slots(["No Such Slot"], RING_TEXT, context="MAP")),
            # Last: it leaves the worker unhealthy.
            ("evaluate_item_slots_restore_failed", "evaluate_item_slots",
             lambda: engine.evaluate_item_slots(slots, RING_TEXT, context="MAP", test_fault="corrupt_restore")),
        ):
            try:
                call()
            except EngineError:
                pass
            keep(name, method)

    local = {str(BUILD), str(BUILD).replace("\\", "/")}

    def clean(value: Any) -> Any:
        if isinstance(value, dict):
            return {key: clean(item) for key, item in value.items() if key not in ("xml_path", "cache_identity")}
        if isinstance(value, list):
            return [clean(item) for item in value]
        if isinstance(value, str):
            for path in local:
                value = value.replace(path, BUILD_LABEL)
        return value

    calls = clean(calls)
    seen: dict[str, int] = {}
    blocks: dict[str, Any] = {}
    _share_blocks(calls, blocks, seen, write=False)
    calls = _share_blocks(calls, blocks, seen, write=True)
    identity = detect_pob_identity(pob)
    payload = {
        "source": {"build": BUILD.relative_to(ROOT).as_posix(), "item": "invented", "pob_version": identity.version},
        "calls": calls,
        "blocks": blocks,
    }
    PATH.parent.mkdir(parents=True, exist_ok=True)
    PATH.write_text(json.dumps(payload, indent=1, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    print(f"wrote {PATH} ({PATH.stat().st_size} bytes), PoB {identity.version}, calls: {', '.join(sorted(calls))}")


if __name__ == "__main__":
    _record()
