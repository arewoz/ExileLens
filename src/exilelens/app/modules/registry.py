"""Static product capability gate."""

from __future__ import annotations

import os
import sys
from enum import Enum


class FeatureModule(str, Enum):
    ITEM_CHECK = "ITEM_CHECK"
    BUILD_ANALYSIS = "BUILD_ANALYSIS"
    FILTERS = "FILTERS"
    TREE_TOOLS = "TREE_TOOLS"
    MARKET = "MARKET"
    MARKET_ASSISTANT = "MARKET_ASSISTANT"
    GEAR_OPTIMIZER = "GEAR_OPTIMIZER"
    LIVE_TREE_OVERLAY = "LIVE_TREE_OVERLAY"


# R1: Build Analysis (Analyze Build: strongest measured responses, FIX FIRST, Build Priorities) is a supported module.
# It only ever runs on the explicit Analyze Build action; Item Check reads its cached result and never starts it.
SUPPORTED_MODULES = frozenset({FeatureModule.ITEM_CHECK, FeatureModule.BUILD_ANALYSIS, FeatureModule.FILTERS})
PARKED_MODULES = frozenset(set(FeatureModule) - set(SUPPORTED_MODULES))


def parking_enforced() -> bool:
    """Parked modules stay parked in every packaged build, whatever the environment says.

    ``POE2VALUE_UNPARK_MODULES`` is a development switch for source runs only. The parked modules (market assistant,
    live tree overlay, gear optimizer) are not part of the product and were not reviewed against GGG's third-party
    policy, so a released ExileLens.exe must not be able to switch them on.
    """
    if getattr(sys, "frozen", False):
        return True
    return os.environ.get("POE2VALUE_UNPARK_MODULES", "").strip().lower() not in {
        "1",
        "true",
        "yes",
    }


def is_module_parked(module: FeatureModule) -> bool:
    return parking_enforced() and module in PARKED_MODULES


def is_enabled(module: FeatureModule) -> bool:
    return module in SUPPORTED_MODULES or not parking_enforced()
