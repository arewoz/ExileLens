"""Upgrades "Find and check listings": gate, listing text, bounded search and fetch.

The shipped policy is OFF (``market_policy.UPGRADE_LISTINGS_AUTHORIZED`` is False since the 2026-12-09 GGG compliance
audit). Tests of the dormant path turn it on with the ``listings_policy_on`` fixture. Every test runs against an
injected fake transport; conftest refuses real connections from this module.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from PySide6.QtCore import Signal
from PySide6.QtWidgets import QApplication

from exilelens.app.controller import UpgradeRecheckRequest
from exilelens.app.controller_upgrades import UpgradesFeature
from exilelens import runtime_mode
from exilelens.price_check import market_policy
from exilelens.price_check.transport import TransportRequest, TransportResponse
from exilelens.upgrade import listings as L
from exilelens.upgrade.session import UpgradeSessionManager
from exilelens.upgrade.view import listings_status_text
from tests.market_support import make_client
from tests.test_uf01_upgrades_page import FakeController, _open_ring
from tests.test_uf02_uf05_upgrade_session import _result

pytestmark = pytest.mark.itemcheck

LEAGUE = "Standard"
TOO_COMPLEX = b'{"error":{"code":2,"message":"Query is too complex. Please reduce the amount of filters used."}}'


def _entry(listing_id: str, weight: float, *, amount: float = 5, identified: bool = True) -> dict:
    return {
        "id": listing_id,
        "listing": {"price": {"type": "~price", "amount": amount, "currency": "exalted"},
                    "account": {"name": "SYNTH_ACCOUNT"}, "whisper": "@SYNTH_ACCOUNT hi"},
        "item": {
            "identified": identified,
            "rarity": "Rare",
            "name": "Grim Grip",
            "typeLine": "Gold Gloves",
            "baseType": "Gold Gloves",
            "ilvl": 80,
            "properties": [{"name": "[Quality]", "values": [["+20%", 1]]},
                           {"name": "[Armour|Armour]", "values": [["212", 1]]}],
            "sockets": [{"type": "rune"}],
            "runeMods": ["+12% to [Resistances|Cold Resistance]"],
            "explicitMods": [{"description": "+26% to [Resistances|Cold Resistance]"},
                             "+[MaximumLife|78] to maximum Life"],
            "fracturedMods": ["24% increased [Critical|Critical Hit] Chance"],
            "pseudoMods": [f"Sum: {weight}"],
        },
    }


class FakeTrade:
    """Answers search and fetch like trade2; records every request."""

    def __init__(self, entries: list[dict], *, total: int | None = None, totals: list[int] | None = None,
                 status: int = 200, headers: dict | None = None, complex_above: int | None = None,
                 error_body: bytes = b"{}") -> None:
        self.entries = {row["id"]: row for row in entries}
        self.order = [row["id"] for row in entries]
        self.totals = list(totals or [total if total is not None else len(entries)])
        self.status = status
        self.headers = headers or {}
        self.complex_above = complex_above
        self.error_body = error_body
        self.requests: list[TransportRequest] = []

    def __call__(self, request: TransportRequest) -> TransportResponse:
        self.requests.append(request)
        if self.status != 200:
            return TransportResponse(self.status, self.headers, self.error_body)
        if request.method == "POST" and self.complex_above is not None:
            stats = json.loads(request.body)["query"]["stats"]
            if sum(len(group["filters"]) for group in stats) > self.complex_above:
                return TransportResponse(400, {}, TOO_COMPLEX)
        if request.method == "POST":
            total = self.totals.pop(0) if len(self.totals) > 1 else self.totals[0]
            body = {"id": f"q{len(self.requests)}", "total": total, "result": self.order[:100]}
        else:
            ids = request.url.split("/fetch/", 1)[1].split("?", 1)[0].split(",")
            body = {"result": [self.entries[i] for i in ids if i in self.entries]}
        return TransportResponse(200, {}, json.dumps(body).encode())

    def bodies(self) -> list[dict]:
        return [json.loads(request.body) for request in self.requests if request.method == "POST"]


def _body(minimum: float = 100.0) -> dict:
    return {
        "query": {
            "status": {"option": "online"},
            "filters": {"type_filters": {"filters": {"category": {"option": "armour.gloves"}}}},
            "stats": [
                {"type": "weight", "value": {"min": minimum}, "filters": [
                    {"id": "explicit.stat_3372524247", "value": {"weight": 1.0}}]},
                {"type": "and", "filters": [{"id": "pseudo.pseudo_total_cold_resistance", "value": {"min": 17}}]},
            ],
        },
        "sort": {"statgroup.0": "desc"},
    }


def _client(transport):
    client = make_client(transport)
    client.user_agent = L.USER_AGENT
    return client


# --------------------------------------------------------------------------- gate


@pytest.fixture
def listings_policy_on(monkeypatch) -> None:
    """The dormant path: what the listings do once GGG authorizes the access and the constant is flipped."""
    monkeypatch.setattr(market_policy, "UPGRADE_LISTINGS_AUTHORIZED", True)


def test_no_trade_request_is_authorized_in_the_shipped_build(monkeypatch) -> None:
    """GGG supports only its API Reference and Data Exports; the trade API is in neither. Both constants stay False
    until GGG documents or authorizes the access, and nothing in the environment can turn either on."""
    assert market_policy.UPGRADE_LISTINGS_AUTHORIZED is False and L.UPGRADE_LISTINGS_AUTHORIZED is False
    assert market_policy.LIVE_TRADE2_AUTHORIZED is False
    assert market_policy.upgrade_listings_offered() is False
    monkeypatch.setattr(runtime_mode, "_active", False)
    for name in (market_policy.TRADE2_KILL_SWITCH_ENV, *market_policy.LEGACY_TRADE2_KILL_SWITCH_ENVS):
        monkeypatch.setenv(name, "1")
    access = L.upgrade_listings_access()
    assert access.state == L.NOT_AUTHORIZED and access.network_permitted is False


def test_the_user_agent_names_the_app_and_no_person() -> None:
    assert "ExileLens/" in L.USER_AGENT and "upgrade-finder" in L.USER_AGENT and "@" not in L.USER_AGENT


def test_one_kill_switch_turns_off_listings_and_price_check_together(monkeypatch, listings_policy_on) -> None:
    monkeypatch.setattr(runtime_mode, "_active", False)
    for name in (market_policy.TRADE2_KILL_SWITCH_ENV, *market_policy.LEGACY_TRADE2_KILL_SWITCH_ENVS):
        monkeypatch.delenv(name, raising=False)
    assert L.DISABLE_ENV == market_policy.TRADE2_KILL_SWITCH_ENV == "EXILELENS_TRADE2"
    for name in (market_policy.TRADE2_KILL_SWITCH_ENV, *market_policy.LEGACY_TRADE2_KILL_SWITCH_ENVS):
        monkeypatch.setenv(name, "off")
        assert L.upgrade_listings_access().state == L.DISABLED_BY_ENV, name
        price = market_policy.resolve_market_access(enabled=True, consent_version=market_policy.MARKET_CONSENT_VERSION,
                                                    provider_authorized=True)
        assert not price.network_permitted and price.reason == market_policy.TRADE2_KILLED_REASON, name
        assert market_policy.resolve_live_market_mode("auto") == "disabled"
        monkeypatch.delenv(name)
    assert L.upgrade_listings_access().network_permitted is True


def test_the_upgrades_policy_constant_lives_in_market_policy(monkeypatch) -> None:
    monkeypatch.setattr(runtime_mode, "_active", False)
    monkeypatch.setattr(market_policy, "UPGRADE_LISTINGS_AUTHORIZED", False)
    assert L.upgrade_listings_access().state == L.NOT_AUTHORIZED
    # Opening the Upgrades listings never opens price check, and the other way round.
    monkeypatch.setattr(market_policy, "UPGRADE_LISTINGS_AUTHORIZED", True)
    monkeypatch.setattr(market_policy, "LIVE_TRADE2_AUTHORIZED", False)
    assert L.upgrade_listings_access().network_permitted is True
    assert not market_policy.trade2_feature_authorized(market_policy.Trade2Feature.PRICE_CHECK)


def test_the_gate_refuses_in_tests_in_no_network_builds_and_when_turned_off(monkeypatch, listings_policy_on) -> None:
    assert L.upgrade_listings_access().state == L.TEST_RUNTIME
    monkeypatch.setattr(runtime_mode, "_active", False)
    assert L.upgrade_listings_access().network_permitted is True
    monkeypatch.setenv(L.DISABLE_ENV, "0")
    assert L.upgrade_listings_access().state == L.DISABLED_BY_ENV
    monkeypatch.delenv(L.DISABLE_ENV)
    monkeypatch.setattr("exilelens.security_audit.network_disabled", lambda: True)
    assert L.upgrade_listings_access().state == L.NETWORK_DISABLED


def test_the_default_client_sends_nothing_while_the_gate_is_closed() -> None:
    client = L.upgrade_listings_client()
    with pytest.raises(L.ListingsError) as caught:
        L.find_listings(client, LEAGUE, _body())
    assert caught.value.code == "NOT_PERMITTED" and client.total_http_requests == 0


# --------------------------------------------------------------------------- listing text


def test_a_listing_becomes_a_copy_item_text_without_account_data() -> None:
    text = L.listing_text(_entry("a", 120.0), item_class="Gloves")
    assert text.splitlines()[:4] == ["Item Class: Gloves", "Rarity: Rare", "Grim Grip", "Gold Gloves"]
    assert "Quality: +20%\nArmour: 212" in text
    assert "Sockets: S" in text and "Item Level: 80" in text
    assert "+12% to Cold Resistance (rune)" in text
    assert "24% increased Critical Hit Chance (fractured)\n+26% to Cold Resistance\n+78 to maximum Life" in text
    assert text.rstrip().endswith("Note: ~price 5 exalted")
    assert "SYNTH_ACCOUNT" not in text and "[" not in text
    assert L.weighted_sum(_entry("a", 120.5)) == 120.5


def test_unidentified_listings_are_skipped() -> None:
    assert L.listing_text(_entry("u", 1.0, identified=False)) == ""


def test_item_class_comes_from_the_search_category() -> None:
    assert L.item_class_for(_body()) == "Gloves"
    assert L.item_class_for({"query": {}}) == ""


# --------------------------------------------------------------------------- search and fetch


def test_one_click_is_one_search_and_two_fetches_of_the_best_twenty() -> None:
    fake = FakeTrade([_entry(f"id{i}", 200.0 - i) for i in range(25)])
    outcome = L.find_listings(_client(fake), LEAGUE, _body(), item_class="Gloves")
    assert [request.method for request in fake.requests] == ["POST", "GET", "GET"]
    assert len(outcome.listings) == 20 and outcome.searches == 1 and outcome.total == 25
    assert [row.listing_id for row in outcome.listings[:3]] == ["id0", "id1", "id2"]
    assert fake.bodies()[0] == _body()  # the composed search, unchanged: floors, minimum and sort
    for request in fake.requests:
        assert request.headers["User-Agent"] == L.USER_AGENT
        assert {key.lower() for key in request.headers} <= {"user-agent", "accept", "content-type"}
        assert request.url.startswith("https://www.pathofexile.com/api/trade2/")


def test_a_clipped_search_raises_the_minimum_halfway_to_the_best_listing() -> None:
    fake = FakeTrade([_entry(f"id{i}", 300.0 - i) for i in range(25)], totals=[10_000, 40])
    outcome = L.find_listings(_client(fake), LEAGUE, _body(100.0))
    minimums = [body["query"]["stats"][0]["value"]["min"] for body in fake.bodies()]
    assert minimums == [100.0, 200.0]  # (300 + 100) / 2
    assert outcome.searches == 2 and outcome.clipped is False and outcome.minimum == 200.0
    assert len(fake.requests) <= L.MAX_SEARCHES + 4


def test_the_minimum_is_never_lowered_when_few_listings_match() -> None:
    fake = FakeTrade([_entry("only", 150.0)])
    outcome = L.find_listings(_client(fake), LEAGUE, _body(100.0))
    assert len(fake.bodies()) == 1 and len(outcome.listings) == 1


def test_no_matches_is_an_empty_run_without_a_fetch() -> None:
    fake = FakeTrade([])
    outcome = L.find_listings(_client(fake), LEAGUE, _body())
    assert outcome.listings == [] and [request.method for request in fake.requests] == ["POST"]


@pytest.mark.parametrize(("status", "code"), [(429, "RATE_LIMITED"), (400, "REJECTED"), (403, "REFUSED")])
def test_trade_site_refusals_end_the_run_with_a_player_message(status, code) -> None:
    fake = FakeTrade([_entry("a", 1.0)], status=status, headers={"Retry-After": "120"})
    with pytest.raises(L.ListingsError) as caught:
        L.find_listings(_client(fake), LEAGUE, _body(), wait=lambda _s: None)
    assert caught.value.code == code and caught.value.message
    assert len(fake.requests) == 1  # a long wait is never retried


def _wide_body(count: int = 26, minimum: float = 109.7) -> dict:
    body = _body(minimum)
    body["query"]["stats"][0]["filters"] = [
        {"id": f"explicit.stat_{1000 + i}", "value": {"weight": float(count - i)}} for i in range(count)]
    return body


@pytest.fixture(autouse=True)
def _fresh_search_size():
    L.SEARCH_SIZE.__init__()
    yield
    L.SEARCH_SIZE.__init__()


def _sizes(fake: FakeTrade) -> list[tuple[int, int]]:
    """(weighted stats, floor groups) of every search sent."""
    return [(len(body["query"]["stats"][0]["filters"]), len(body["query"]["stats"]) - 1) for body in fake.bodies()]


def test_a_too_complex_search_drops_its_lightest_stats_and_goes_again() -> None:
    """2026-12-06 live run: the 27-filter Gloves search came back HTTP 400 without an account."""
    fake = FakeTrade([_entry(f"id{i}", 90.0 - i) for i in range(5)], complex_above=6)
    outcome = L.find_listings(_client(fake), LEAGUE, _wide_body(26))
    assert _sizes(fake) == [(26, 1), (10, 1), (5, 1)]
    last = fake.bodies()[-1]["query"]["stats"]
    assert [row["value"]["weight"] for row in last[0]["filters"]] == [26.0, 25.0, 24.0, 23.0, 22.0]
    assert "value" not in last[0]  # the full-search minimum can't be compared on fewer stats
    assert last[1] == _body()["query"]["stats"][1]  # the resistance floor stays while it can
    assert outcome.stats_kept == 5 and not outcome.floors_dropped and len(outcome.listings) == 5


def test_the_floors_go_last_when_even_small_searches_are_refused() -> None:
    """Same day: 4 weighted stats plus the pseudo cold-resistance floor were still too complex."""
    fake = FakeTrade([_entry("a", 50.0)], complex_above=5)
    outcome = L.find_listings(_client(fake), LEAGUE, _wide_body(26))
    assert _sizes(fake) == [(26, 1), (10, 1), (5, 1), (5, 0)]
    assert outcome.stats_kept == 5 and outcome.floors_dropped
    text, _tone = listings_status_text({"state": "DONE", "found": 1, "stats_kept": 5, "floors_dropped": True})
    assert "without the resistance and attribute minimums" in text


def test_the_next_click_starts_at_the_size_the_site_took() -> None:
    fake = FakeTrade([_entry("a", 50.0)], complex_above=6)
    L.find_listings(_client(fake), LEAGUE, _wide_body(26))
    again = FakeTrade([_entry("a", 50.0)], complex_above=6)
    L.find_listings(_client(again), LEAGUE, _wide_body(26))
    assert _sizes(again) == [(5, 1)]  # no refused searches the second time


def test_a_search_still_too_complex_after_every_step_ends_with_the_site_message() -> None:
    fake = FakeTrade([_entry("a", 1.0)], complex_above=0)
    with pytest.raises(L.ListingsError) as caught:
        L.find_listings(_client(fake), LEAGUE, _wide_body(26))
    assert caught.value.code == "TOO_COMPLEX" and "too complex" in caught.value.message
    assert len(fake.requests) == 1 + L.MAX_SHRINKS
    assert L.SEARCH_SIZE.step is None  # nothing worked, nothing remembered
    assert L.SEARCH_SIZE.refused == 1 + L.MAX_SHRINKS and L.SEARCH_SIZE.sent_at == {}


def test_the_step_down_is_counted_and_logged(caplog) -> None:
    """Owner request 2026-12-07: count how often the site needs a smaller form; counts and step numbers only."""
    with caplog.at_level("INFO", logger="exilelens.upgrade.listings"):
        L.find_listings(_client(FakeTrade([_entry("a", 50.0)], complex_above=6)), LEAGUE, _wide_body(26))
    assert L.SEARCH_SIZE.refused == 2 and L.SEARCH_SIZE.sent_at == {1: 1}
    assert L.SEARCH_SIZE.summary() == "refused=2 full=0 step0=0 step1=1 step2=0 step3=0"
    lines = [record.getMessage() for record in caplog.records]
    assert "Upgrades search: too complex, stepping down to step 0 (10 weighted stats, floors kept)" in lines
    assert "Upgrades search: sent at step 1 (refused=2 full=0 step0=0 step1=1 step2=0 step3=0)" in lines
    caplog.clear()
    with caplog.at_level("INFO", logger="exilelens.upgrade.listings"):
        L.find_listings(_client(FakeTrade([_entry("a", 50.0)])), LEAGUE, _body())
    assert L.SEARCH_SIZE.sent_at == {1: 1, None: 1} and L.SEARCH_SIZE.refused == 2
    assert not [r for r in caplog.records if "stepping down" in r.getMessage()]


def test_another_rejection_shows_what_the_site_said() -> None:
    fake = FakeTrade([], status=400, error_body=b'{"error":{"code":2,"message":"Unknown stat provided"}}')
    with pytest.raises(L.ListingsError) as caught:
        L.find_listings(_client(fake), LEAGUE, _body())
    assert caught.value.code == "REJECTED" and "Unknown stat provided" in caught.value.message
    assert len(fake.requests) == 1


def test_a_clipped_search_without_a_minimum_narrows_from_zero() -> None:
    body = _body()
    del body["query"]["stats"][0]["value"]
    fake = FakeTrade([_entry(f"id{i}", 300.0 - i) for i in range(25)], totals=[10_000, 40])
    outcome = L.find_listings(_client(fake), LEAGUE, body)
    assert "value" not in fake.bodies()[0]["query"]["stats"][0]
    assert fake.bodies()[1]["query"]["stats"][0]["value"] == {"min": 150.0}
    assert outcome.minimum == 150.0


def test_the_status_line_says_when_the_search_was_made_smaller() -> None:
    text, tone = listings_status_text({"state": "DONE", "found": 20, "upgrades": 2, "stats_kept": 13})
    assert tone == "ok" and "13 strongest stats" in text and "without an account" in text
    assert "strongest" not in listings_status_text({"state": "DONE", "found": 20, "upgrades": 2})[0]


# --------------------------------------------------------------------------- controller flow


class _Signal:
    def __init__(self) -> None:
        self.emitted: list = []

    def emit(self, *args) -> None:
        self.emitted.append(args)


class _Scheduler:
    def __init__(self) -> None:
        self.submitted: list = []
        self.active = None

    def submit(self, request) -> None:
        self.submitted.append(request)

    def complete_by_id(self, _request_id) -> None:
        pass


class _Lane:
    """Stand-in for the shared PoB lane: records submissions, never runs PoB."""

    def __init__(self) -> None:
        self.scheduler = _Scheduler()
        self.engine = object()
        self._request_id = 0

    def next_request_id(self) -> int:
        self._request_id += 1
        return self._request_id

    def complete_request(self, request_id) -> None:
        self.scheduler.complete_by_id(request_id)


class _Controller:
    """Borrows the real controller methods on a minimal object (no PoB, no Qt worker)."""

    _set_listing_run = UpgradesFeature._set_listing_run
    _on_upgrade_listings_fetched = UpgradesFeature._on_upgrade_listings_fetched
    _on_upgrade_listing_checked = UpgradesFeature._on_upgrade_listing_checked
    on_upgrade_recheck_finished = UpgradesFeature.on_upgrade_recheck_finished
    upgrade_listings_state = UpgradesFeature.upgrade_listings_state

    def __init__(self) -> None:
        self.upgrade_listings_changed = _Signal()
        self.upgrade_session_changed = _Signal()
        self.lane = _Lane()
        self._build = SimpleNamespace(baseline_generation=3)
        self._state = {"sessions": UpgradeSessionManager(), "listings": {}, "rechecks": {}, "listing_run": {}}
        self._state["sessions"].start(slot="Ring 1", slot_label="Ring 1", mode="BETTER_FOR_BUILD",
                                      mode_label="Stronger build", current_item="Old Band", fingerprint="fp",
                                      baseline_generation=3)

    def _upgrade_state(self):
        return self._state

    def upgrade_session(self):
        return self._state["sessions"].session.to_dict()


def test_fetched_listings_go_through_item_check_and_join_the_active_search() -> None:
    controller = _Controller()
    controller._set_listing_run({"run_id": 1, "slot": "Ring 1", "state": "SEARCHING"})
    outcome = L.ListingsOutcome([L.Listing("a", "Rarity: Rare\nA\nSapphire Ring\n", 120.0),
                                 L.Listing("b", "Rarity: Rare\nB\nSapphire Ring\n", 110.0)], 2, 1, 1, 100.0)
    controller._on_upgrade_listings_fetched(1, outcome)
    requests = controller.lane.scheduler.submitted
    assert [type(request) for request in requests] == [UpgradeRecheckRequest, UpgradeRecheckRequest]
    assert controller.upgrade_listings_state()["state"] == "CHECKING"
    controller.on_upgrade_recheck_finished(requests[0].request_id, {"result": _result("a", "MINOR_UPGRADE", 2.0, 1.0),
                                                                    "baseline_generation": 3}, None)
    assert controller.upgrade_listings_state()["checked"] == 1
    controller.on_upgrade_recheck_finished(requests[1].request_id, {"result": _result("b", "SIDEGRADE", 0.0, 0.0),
                                                                    "baseline_generation": 3}, None)
    state = controller.upgrade_listings_state()
    assert state["state"] == "DONE" and state["upgrades"] == 1 and state["found"] == 2
    session = controller.upgrade_session()
    assert session["checked"] == 2 and session["groups"][0]["rows"][0]["verdict"] == "MINOR_UPGRADE"
    assert listings_status_text(state) == ("Checked 2 listings: 1 upgrade for your build.", "ok")


def test_a_failed_fetch_reports_the_message_and_checks_nothing() -> None:
    controller = _Controller()
    controller._set_listing_run({"run_id": 4, "slot": "Ring 1", "state": "SEARCHING"})
    controller._on_upgrade_listings_fetched(3, L.ListingsError("RATE_LIMITED", "old run"))  # stale run: ignored
    assert controller.upgrade_listings_state()["state"] == "SEARCHING"
    controller._on_upgrade_listings_fetched(4, L.ListingsError("RATE_LIMITED", "The trade site asks to wait 60 s."))
    assert controller.upgrade_listings_state()["state"] == "FAILED" and not controller.lane.scheduler.submitted
    assert listings_status_text(controller.upgrade_listings_state()) == ("The trade site asks to wait 60 s.", "warn")


# --------------------------------------------------------------------------- the page


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


class ListingsController(FakeController):
    upgrade_listings_changed = Signal(object)

    def __init__(self) -> None:
        super().__init__()
        self.fetches: list[dict] = []

    def fetch_upgrade_listings(self, **kwargs) -> bool:
        self.fetches.append(kwargs)
        self.upgrade_listings_changed.emit({"run_id": 1, "slot": kwargs["slot"], "state": "SEARCHING"})
        return True


def test_the_slot_page_sends_the_composed_search_and_shows_the_run(qapp, listings_policy_on) -> None:
    from exilelens.ui.upgrades_page import UpgradesPage

    controller = ListingsController()
    page = UpgradesPage(controller)
    _open_ring(page)
    controller.finish()
    assert page._fetch_btn.isEnabled() and page._fetch_btn.text() == "Find and check 20 listings"
    page._fetch_btn.click()
    sent = controller.fetches[0]
    assert sent["slot"] == "Ring 1" and sent["league"] == "Standard" and sent["body"] == page.composed()["body"]
    assert not page._fetch_btn.isEnabled() and page._fetch_status.isVisibleTo(page)
    controller.upgrade_listings_changed.emit({"run_id": 1, "slot": "Ring 1", "state": "DONE", "found": 0})
    assert page._fetch_btn.isEnabled()


def test_the_button_is_hidden_without_controller_support(qapp, listings_policy_on) -> None:
    from exilelens.ui.upgrades_page import UpgradesPage

    page = UpgradesPage(FakeController())
    assert page._fetch_btn.isHidden()


class _BothController(ListingsController):
    """A controller that could do both trade requests, as the real one can."""

    upgrade_search_opened = Signal(object)

    def __init__(self) -> None:
        super().__init__()
        self.opens: list[dict] = []

    def open_upgrade_search(self, **kwargs) -> bool:
        self.opens.append(kwargs)
        return True


def test_the_shipped_page_offers_no_trade_request_and_opens_the_plain_link(qapp, monkeypatch) -> None:
    """Policy off (the shipped state): no listings button, the "click Sum" hint is back, and "Open on trade site"
    opens the ?q= link in the browser without asking the controller to send anything."""
    from exilelens.ui import upgrades_page
    from exilelens.ui.upgrades_page import UpgradesPage

    opened: list[str] = []
    monkeypatch.setattr(upgrades_page.QDesktopServices, "openUrl", lambda url: opened.append(url.toString()))
    controller = _BothController()
    page = UpgradesPage(controller)
    assert page._fetch_btn.isHidden() and page._fetch_helper.isHidden()
    assert "never contacts the trade site" in page._intro.text() and "find and check" not in page._intro.text()
    _open_ring(page)
    controller.finish()
    assert not page._sort_hint.isHidden()
    page._open_btn.click()
    assert opened == [page.trade_url()] and controller.opens == [] and controller.fetches == []


def test_the_real_controller_starts_no_listing_run_while_the_policy_is_off(monkeypatch) -> None:
    monkeypatch.setattr(runtime_mode, "_active", False)  # the policy refuses, not the test guard
    controller = _Controller()
    assert UpgradesFeature.fetch_upgrade_listings(controller, slot="Gloves", slot_label="Gloves", mode="STRONGER",
                                                  mode_label="", current_item="", url="x", league=LEAGUE,
                                                  body=_body()) is False
    run = controller.upgrade_listings_state()
    assert run["state"] == "FAILED" and run["message"] == "Fetching listings is not available in this version."
    assert UpgradesFeature.open_upgrade_search(controller, slot="Gloves", league=LEAGUE, body=_body(),
                                               fallback_url="x") is False


# --------------------------------------------------------------------------- "Open on trade site", sorted by Sum


def test_open_search_sends_one_search_and_opens_its_stored_page() -> None:
    """A ?q= link loses the Sum sort; a stored search (its id in the address) keeps it, as PoB opens results."""
    fake = FakeTrade([_entry("a", 50.0)])
    opened = L.open_search(_client(fake), "Forbidden Rites", _body())
    assert [request.method for request in fake.requests] == ["POST"]
    assert fake.bodies()[0]["sort"] == {"statgroup.0": "desc"}
    assert opened.url == "https://www.pathofexile.com/trade2/search/poe2/Forbidden%20Rites/q1"
    assert opened.stats_kept is None and not opened.floors_dropped


def test_open_search_steps_down_like_find_and_check() -> None:
    fake = FakeTrade([_entry("a", 50.0)], complex_above=5)
    opened = L.open_search(_client(fake), LEAGUE, _wide_body(26))
    assert _sizes(fake) == [(26, 1), (10, 1), (5, 1), (5, 0)]
    assert opened.stats_kept == 5 and opened.floors_dropped
    assert opened.url.endswith(f"/q{len(fake.requests)}")


class OpeningController(FakeController):
    upgrade_search_opened = Signal(object)

    def __init__(self, accept: bool = True) -> None:
        super().__init__()
        self.accept = accept
        self.opens: list[dict] = []

    def open_upgrade_search(self, **kwargs) -> bool:
        self.opens.append(kwargs)
        return self.accept


def _opened(monkeypatch) -> list[str]:
    from exilelens.ui import upgrades_page

    opened: list[str] = []
    monkeypatch.setattr(upgrades_page.QDesktopServices, "openUrl", lambda url: opened.append(url.toString()))
    return opened


def test_open_on_trade_site_waits_for_the_sorted_search_then_opens_it(qapp, monkeypatch, listings_policy_on) -> None:
    from exilelens.ui.upgrades_page import UpgradesPage

    opened = _opened(monkeypatch)
    controller = OpeningController()
    page = UpgradesPage(controller)
    _open_ring(page)
    controller.finish()
    assert page._sort_hint.isHidden()  # the page opens sorted: no "click Sum" hint
    page._open_btn.click()
    sent = controller.opens[0]
    assert sent["slot"] == "Ring 1" and sent["body"] == page.composed()["body"] and sent["fallback_url"] == page.trade_url()
    assert opened == [] and not page._open_btn.isEnabled() and "best matches" in page._copied.text()
    sorted_url = "https://www.pathofexile.com/trade2/search/poe2/Standard/abc"
    controller.upgrade_search_opened.emit({"slot": "Ring 1", "url": sorted_url, "fallback": page.trade_url(),
                                           "stats_kept": 10, "floors_dropped": False})
    assert opened == [sorted_url] and page._open_btn.isEnabled()
    assert "10 strongest stats" in page._copied.text()


def test_open_on_trade_site_falls_back_to_the_plain_link(qapp, monkeypatch, listings_policy_on) -> None:
    from exilelens.ui.upgrades_page import UpgradesPage

    opened = _opened(monkeypatch)
    controller = OpeningController()
    page = UpgradesPage(controller)
    _open_ring(page)
    controller.finish()
    page._open_btn.click()
    controller.upgrade_search_opened.emit({"slot": "Ring 1", "url": "", "fallback": page.trade_url(),
                                           "message": "The trade site asks to wait 30 s. Try again then."})
    assert opened == [page.trade_url()]
    assert "wait 30 s" in page._copied.text() and "Sum" in page._copied.text()


def test_open_on_trade_site_opens_the_plain_link_when_nothing_was_sent(qapp, monkeypatch, listings_policy_on) -> None:
    from exilelens.ui.upgrades_page import UpgradesPage

    opened = _opened(monkeypatch)
    controller = OpeningController(accept=False)  # e.g. the no-network build
    page = UpgradesPage(controller)
    _open_ring(page)
    controller.finish()
    page._open_btn.click()
    assert opened == [page.trade_url()] and page._open_btn.isEnabled()


def test_the_real_controller_sends_nothing_from_tests() -> None:
    controller = _Controller.__new__(_Controller)
    assert UpgradesFeature.open_upgrade_search(controller, slot="Ring 1", league=LEAGUE, body=_body(),
                                               fallback_url="x") is False


def test_the_local_body_check_keeps_the_weighted_sum_minimum() -> None:
    from exilelens.price_check.trade2_query_validation import ensure_valid_trade2_search_body

    stats = ensure_valid_trade2_search_body(_body(123.4))["query"]["stats"]
    assert stats[0] == {"type": "weight", "value": {"min": 123.4},
                        "filters": [{"id": "explicit.stat_3372524247", "value": {"weight": 1.0}}]}
