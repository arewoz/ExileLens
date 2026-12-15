"""PB-11: a percentage is the change relative to the size of the current value, so its sign is the sign of the change."""

from __future__ import annotations

import pytest

from exilelens.metrics import metric_delta

pytestmark = pytest.mark.itemcheck


@pytest.mark.parametrize(
    ("current", "candidate", "percent"),
    [(200.0, 250.0, 25.0), (200.0, 150.0, -25.0), (-20.0, -10.0, 50.0), (-20.0, -30.0, -50.0), (-30.0, 10.0, 400.0 / 3.0)],
)
def test_the_percentage_has_the_sign_of_the_change(current: float, candidate: float, percent: float) -> None:
    for before, after, read in (
        ({"resources": {"spirit_unreserved": current}}, {"resources": {"spirit_unreserved": candidate}},
         lambda delta: delta["resources"]["spirit_unreserved"]),
        ({"defense": {"resists": {"fire": current}}}, {"defense": {"resists": {"fire": candidate}}},
         lambda delta: delta["defense"]["resists"]["fire"]),
    ):
        pair = read(metric_delta(before, after))
        assert pair["percent_delta"] == pair["percent"] == pytest.approx(percent)
        assert pair["absolute_delta"] == candidate - current


def test_nothing_has_no_percentage() -> None:
    delta = metric_delta({"resources": {"mana_regen": 0.0}}, {"resources": {"mana_regen": 5.0}})
    assert delta["resources"]["mana_regen"]["percent_delta"] is None
