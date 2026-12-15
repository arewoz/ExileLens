"""``tests.fake_engine.FakeEngine`` has the public interface of the real ``Engine`` -- no more, no less, same signatures."""

from __future__ import annotations

import inspect
from pathlib import Path
from typing import Any

from exilelens.config import PobConfig
from exilelens.engine import Engine
from tests.fake_engine import FakeEngine


def _public(instance: Any) -> set[str]:
    """Methods, properties and instance attributes; ``__init__`` and the context manager are part of the contract too."""
    names = {name for name in {*dir(type(instance)), *vars(instance)} if not name.startswith("_")}
    return names | {"__init__", "__enter__", "__exit__"}


def _parameters(owner: type, name: str) -> list[tuple[str, Any, Any]] | None:
    member = inspect.getattr_static(owner, name, None)
    if not inspect.isfunction(member):
        return None
    return [(p.name, p.kind, p.default) for p in inspect.signature(member).parameters.values()]


def _changed_signatures(fake: type) -> set[str]:
    names = {name for name in dir(Engine) if not name.startswith("_")} | {"__init__"}
    return {name for name in names if _parameters(Engine, name) is not None and _parameters(Engine, name) != _parameters(fake, name)}


def test_the_fake_has_every_public_name_of_the_engine_and_nothing_undeclared() -> None:
    engine = _public(Engine(PobConfig(Path("."))))             # never started: no PoB is touched
    fake = _public(FakeEngine())
    assert engine - fake == set()
    assert fake - engine == FakeEngine.TEST_CONTROLS


def test_the_fake_has_the_signatures_of_the_engine() -> None:
    assert _changed_signatures(FakeEngine) == set()


def test_a_drifted_signature_is_found() -> None:
    class Drifted(FakeEngine):
        def get_metrics(self, *, context: str = "") -> dict:          # the old hand-written stubs looked like this
            return {}

        def list_loadouts(self, refresh: bool = False) -> dict:
            return {}

    assert _changed_signatures(Drifted) == {"get_metrics", "list_loadouts"}
