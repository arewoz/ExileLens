"""Central market-access policy (R5-A), and the one trade2 gate.

ONE authoritative answer to "may ExileLens make a market network request right now?". Nothing else decides this: the startup
league fetch, the provider chain, the trade2 transport and the diagnostics all ask `resolve_market_access`. The Upgrades tab
listings (`exilelens.upgrade.listings.upgrade_listings_access`) take the same no-network check, the same kill switch
(`trade2_kill_switch_engaged`, env `EXILELENS_TRADE2`) and their policy constant from here (`trade2_feature_authorized`).

Order of precedence (first match wins):
  1. NETWORK_DISABLED         audit/no_network build, or the trade2 kill switch: no market traffic regardless of any setting.
  2. DISABLED_BY_USER         market prices are OFF by default and need an explicit opt-in WITH recorded consent.
  3. PROVIDER_NOT_AUTHORIZED  the only live provider is the undocumented trade2 website API. GGG's developer documentation supports
                              only the resources in its API Reference / Data Exports, so live trade2 stays production-disabled
                              until GGG explicitly documents or authorizes the access (`LIVE_TRADE2_AUTHORIZED`).
  4. AVAILABLE
So with the current constants, `network_permitted` is False for every setting combination and no market request is ever initiated,
and the Upgrades tab listings (`UPGRADE_LISTINGS_AUTHORIZED`) are off as well: ExileLens makes no request to the trade site.
The environment variables can only DISABLE; nothing in the environment can enable market networking.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from enum import Enum
from typing import Any, Callable, Literal

LiveMarketMode = Literal["auto", "disabled"]

_LIVE_CHAIN_PROVIDER_IDS = frozenset({"live_trade2", "cached_live_trade2"})

# Policy state of the live trade2 provider. Flip only when GGG explicitly documents/authorizes this access; see
# docs/R5-MARKET-INTELLIGENCE-PLAN.md. The required User-Agent/identification format is likewise unresolved.
LIVE_TRADE2_AUTHORIZATION = "BLOCKED_PENDING_PROVIDER_AUTHORIZATION"
LIVE_TRADE2_AUTHORIZED = False
# The Upgrades tab listings ("Find and check listings", and "Open on trade site" sorted by Sum) call the same undocumented
# trade2 website API as the price check provider. They were on in 1.1.0 and 1.1.1 (owner decision 2026-12-06) and are OFF
# since the GGG compliance audit of 2026-12-09: GGG supports only the resources in its API Reference and Data Exports, and
# the trade API is in neither. Flip only when GGG documents or authorizes this access. While it is False the Upgrades tab
# hides the listings button and opens the plain search link in the player's browser; ExileLens sends nothing.
UPGRADE_LISTINGS_AUTHORIZED = False

# ONE kill switch for every trade2 request ExileLens can make: price check, the startup league list and the Upgrades
# listings. Any of these set to 0/false/no/off/disabled turns all of them off. The two older names stay honoured.
TRADE2_KILL_SWITCH_ENV = "EXILELENS_TRADE2"
LEGACY_TRADE2_KILL_SWITCH_ENVS = ("POE2VALUE_LIVE_TRADE2", "EXILELENS_UPGRADE_LISTINGS")
_OFF_VALUES = frozenset({"0", "false", "no", "off", "disabled"})
TRADE2_KILLED_REASON = "Trade requests are turned off on this computer."


class Trade2Feature(str, Enum):
    PRICE_CHECK = "price_check"
    UPGRADE_LISTINGS = "upgrade_listings"


def trade2_kill_switch_engaged() -> bool:
    """True when the user turned trade requests off. The environment can only disable, never enable."""
    return any(_env_flag(name) in _OFF_VALUES for name in (TRADE2_KILL_SWITCH_ENV, *LEGACY_TRADE2_KILL_SWITCH_ENVS))


def trade2_feature_authorized(feature: Trade2Feature) -> bool:
    """The policy constant of one feature. Read at call time, so a test double that flips a constant still works."""
    if feature is Trade2Feature.UPGRADE_LISTINGS:
        return bool(UPGRADE_LISTINGS_AUTHORIZED)
    return bool(LIVE_TRADE2_AUTHORIZED)


def upgrade_listings_offered() -> bool:
    """Whether the Upgrades tab may show its trade-request controls at all (the policy constant only; the kill switch and
    the no-network build keep answering at click time)."""
    return trade2_feature_authorized(Trade2Feature.UPGRADE_LISTINGS)

# Bumped when the data statement the user consents to changes.
MARKET_CONSENT_VERSION = 1


class MarketAccessState(str, Enum):
    DISABLED_BY_USER = "DISABLED_BY_USER"
    NETWORK_DISABLED = "NETWORK_DISABLED"
    PROVIDER_NOT_AUTHORIZED = "PROVIDER_NOT_AUTHORIZED"
    AVAILABLE = "AVAILABLE"


class MarketLookupStatus(str, Enum):
    """What the product can say about a market lookup. Access states plus the two runtime outcomes; never carries an estimate."""

    DISABLED_BY_USER = "DISABLED_BY_USER"
    NETWORK_DISABLED = "NETWORK_DISABLED"
    PROVIDER_NOT_AUTHORIZED = "PROVIDER_NOT_AUTHORIZED"
    RATE_LIMITED = "RATE_LIMITED"
    UNAVAILABLE = "UNAVAILABLE"
    AVAILABLE = "AVAILABLE"


@dataclass(frozen=True)
class MarketAccessDecision:
    state: MarketAccessState
    network_permitted: bool
    reason: str

    @property
    def status(self) -> MarketLookupStatus:
        return MarketLookupStatus(self.state.value)


_REASONS = {
    MarketAccessState.NETWORK_DISABLED: "Network access is disabled in this build.",
    MarketAccessState.DISABLED_BY_USER: "Market prices are off.",
    MarketAccessState.PROVIDER_NOT_AUTHORIZED: "The market provider is not available: it has not been authorized.",
    MarketAccessState.AVAILABLE: "Market access is available.",
}


def resolve_market_access(
    *,
    enabled: bool = False,
    consent_version: int = 0,
    provider_authorized: bool | None = None,
) -> MarketAccessDecision:
    """The single decision. Pure apart from the audit-variant read."""
    from exilelens.security_audit import network_disabled

    authorized = trade2_feature_authorized(Trade2Feature.PRICE_CHECK) if provider_authorized is None else bool(provider_authorized)
    if network_disabled():
        state = MarketAccessState.NETWORK_DISABLED
    elif trade2_kill_switch_engaged():
        return MarketAccessDecision(MarketAccessState.NETWORK_DISABLED, False, TRADE2_KILLED_REASON)
    elif not enabled or int(consent_version or 0) != MARKET_CONSENT_VERSION:
        state = MarketAccessState.DISABLED_BY_USER
    elif not authorized:
        state = MarketAccessState.PROVIDER_NOT_AUTHORIZED
    else:
        state = MarketAccessState.AVAILABLE
    return MarketAccessDecision(state, state is MarketAccessState.AVAILABLE, _REASONS[state])


def market_access_for_settings(settings: Any) -> MarketAccessDecision:
    return resolve_market_access(
        enabled=bool(getattr(settings, "market_prices_enabled", False)),
        consent_version=int(getattr(settings, "market_consent_version", 0) or 0),
    )


def live_market_mode_for_settings(settings: Any) -> LiveMarketMode:
    """The legacy `live_market_mode` string the provider chain still takes, derived from central access (never from the old setting)."""
    return "auto" if market_access_for_settings(settings).network_permitted else "disabled"


_settings_reader: Callable[[], Any] | None = None


def register_settings_reader(reader: Callable[[], Any] | None) -> None:
    """The app registers how to read current settings so the production transport can re-check access on every request."""
    global _settings_reader
    _settings_reader = reader


def current_market_access() -> MarketAccessDecision:
    reader = _settings_reader
    return market_access_for_settings(reader() if reader is not None else None)


def _env_flag(name: str) -> str:
    return os.environ.get(name, "").strip().lower()


def _is_test_runtime() -> bool:
    from exilelens.runtime_mode import is_test_runtime

    return is_test_runtime()


def resolve_live_market_mode(settings_mode: str | None = None) -> LiveMarketMode:
    """Legacy mode resolver. FAIL-CLOSED: only an explicit "auto" (derived from central access by `live_market_mode_for_settings`)
    enables it, and the environment can only disable."""
    from exilelens.security_audit import network_disabled

    if network_disabled() or trade2_kill_switch_engaged():
        return "disabled"
    env_mode = _env_flag("POE2VALUE_LIVE_MARKET_MODE")
    if env_mode in {"disabled", "off", "0"}:
        return "disabled"
    mode = str(settings_mode or "disabled").strip().lower()
    return "auto" if mode == "auto" else "disabled"


def is_live_market_enabled(settings_mode: str | None = None) -> bool:
    return resolve_live_market_mode(settings_mode) == "auto"


def resolve_strict_live(settings_strict: bool | None = None) -> bool:
    """Strict live is ON by default for owner/dev/frozen builds; the test suite opts out (exilelens.runtime_mode) or the env does."""
    env = _env_flag("POE2VALUE_LIVE_TRADE2_STRICT")
    if env in {"0", "false", "no", "off"}:
        return False
    if env in {"1", "true", "yes"}:
        return True
    if settings_strict is not None:
        return bool(settings_strict)
    if _is_test_runtime():
        return False
    return True


def is_live_chain_provider(provider_id: str) -> bool:
    return provider_id in _LIVE_CHAIN_PROVIDER_IDS


def market_lookup_status(state: Any, access: MarketAccessDecision | None = None) -> MarketLookupStatus:
    """Map a lookup outcome (`LiveSearchState`, or None for "nothing attempted") to the status the product may state.

    Never produces or implies an estimate: it only says why there is none (or that the lookup itself worked)."""
    from exilelens.price_check.models import LiveSearchState

    decision = access if access is not None else current_market_access()
    if state is None:
        return decision.status
    if state is LiveSearchState.LIVE_PROVIDER_DISABLED:
        return decision.status if decision.state is not MarketAccessState.AVAILABLE else MarketLookupStatus.UNAVAILABLE
    if state is LiveSearchState.LIVE_SEARCH_RATE_LIMITED:
        return MarketLookupStatus.RATE_LIMITED
    if state in {LiveSearchState.LIVE_SEARCH_OK_RESULTS, LiveSearchState.LIVE_SEARCH_OK_ZERO_RESULTS, LiveSearchState.LIVE_COMPARABLES_TOO_WEAK,
                 LiveSearchState.LIVE_ITEM_CLASS_UNSUPPORTED}:
        return MarketLookupStatus.AVAILABLE
    return MarketLookupStatus.UNAVAILABLE


@dataclass(frozen=True)
class MarketCapability:
    """What the UI may offer, derived ONLY from `resolve_market_access` (no second policy, no copy of the authorization constant).

    `provider_available` is "if the user opted in with current consent, would access be AVAILABLE": False while the live provider is
    unauthorized or in a no_network build. The Settings control exists only when it is True."""

    provider_available: bool
    user_enabled: bool
    consent_current: bool
    access_state: MarketAccessState

    @property
    def can_enable(self) -> bool:
        return self.provider_available

    @property
    def active(self) -> bool:
        return self.access_state is MarketAccessState.AVAILABLE


def market_capability(settings: Any = None) -> MarketCapability:
    decision = market_access_for_settings(settings)
    probe = resolve_market_access(enabled=True, consent_version=MARKET_CONSENT_VERSION)
    return MarketCapability(
        provider_available=probe.state is MarketAccessState.AVAILABLE,
        user_enabled=bool(getattr(settings, "market_prices_enabled", False)),
        consent_current=int(getattr(settings, "market_consent_version", 0) or 0) == MARKET_CONSENT_VERSION,
        access_state=decision.state,
    )


def set_market_prices_enabled(settings: Any, enabled: bool) -> bool:
    """The only writer of the opt-in. Enabling needs a provider that can actually serve prices, and records exactly the current consent
    version (the caller must have obtained the user's explicit confirmation first). Disabling forgets the consent record, so turning it on
    again is a fresh, explicit act. Returns whether the setting now equals `enabled`."""
    if enabled:
        if not market_capability(settings).can_enable:
            return False
        settings.market_prices_enabled = True
        settings.market_consent_version = MARKET_CONSENT_VERSION
        return True
    settings.market_prices_enabled = False
    settings.market_consent_version = 0
    return True
