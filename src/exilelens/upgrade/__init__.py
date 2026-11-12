"""Upgrade Finder: build-aware trade searches for one equipped slot.

* :mod:`exilelens.upgrade.trade_weights` -- the contract of the engine's ``trade_weights`` verb
  (PoB's own TradeQueryGenerator, run headless and read-only).
* :mod:`exilelens.upgrade.search_intent` -- Upgrade Search Intent v2 and its trade query compiler.
* :mod:`exilelens.upgrade.trade_link` -- the official trade site link the player opens in their own
  browser. ExileLens never contacts the trade site.

Nothing here decides whether an item is an upgrade: that verdict always comes from Item Check.
See ``docs/UPGRADE_SEARCH_INTENT_V2_CONTRACT.md``.
"""
