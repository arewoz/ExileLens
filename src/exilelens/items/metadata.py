from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Any

from exilelens.items.raw_input import RawItemInput


logger = logging.getLogger(__name__)

_SECTION_BREAK = re.compile(r"^-{4,}$")
_RARITY_RE = re.compile(r"^Rarity:\s*(\w+)", re.I)
# "Quality: +20% (augmented)" in the game, "Quality: 20" in Path of Building.
_QUALITY_RE = re.compile(r"^Quality:\s*\+?(\d+)", re.I)
_ILVL_RE = re.compile(r"^Item Level:\s*(\d+)", re.I)
_LEVEL_REQ_RE = re.compile(r"^LevelReq:\s*(\d+)", re.I)
_IMPLICITS_RE = re.compile(r"^Implicits:\s*(\d+)", re.I)
_REQ_RE = re.compile(r"^(?:Requires|Requirements):\s*(.+)$", re.I)
# A property line ends the name block of text without section breaks (Path of Building); no item name has a colon.
_PROPERTY_RE = re.compile(r"^[^:]+:(?:\s|$)")
_SUPERIOR = "Superior "
_STATE_LINES = frozenset({"unidentified", "corrupted"})


@dataclass
class LightweightItemMetadata:
    rarity: str | None = None
    name: str | None = None
    base_type: str | None = None
    category: str | None = None
    quality: int | None = None
    requirements: dict[str, Any] = field(default_factory=dict)
    ilvl: int | None = None
    identified: bool = True
    corrupted: bool = False
    raw_sections: list[list[str]] = field(default_factory=list)


def _known_base_in(name: str) -> str | None:
    """The base inside a magic item's name ("Vile Sapphire Ring of the Fox"): the longest known base that ends at the end
    of the name or before an "of ..." suffix. None when no base is known, so a reader falls back to what PoB resolved."""
    from exilelens.filters.verified_bases import load_pob_bases

    try:
        bases = load_pob_bases()
    except (OSError, ValueError, KeyError, TypeError):
        logger.warning("item_base_list_unreadable")
        return None
    ends = [len(name), *(match.start() for match in reversed(list(re.finditer(r" of ", name))))]
    for end in ends:
        words = name[:end].split()
        for start in range(len(words)):
            candidate = " ".join(words[start:])
            if candidate in bases:
                return candidate
    return None


def _base_of_single_line_name(name: str, meta: LightweightItemMetadata) -> str | None:
    """The base of an item whose name block is one line. Only a named (rare or unique) item has the base on its own line."""
    if meta.rarity == "MAGIC" and meta.identified:
        return _known_base_in(name)
    if meta.rarity in {"NORMAL", "MAGIC"} or not meta.identified:
        return name.removeprefix(_SUPERIOR)
    return None


def parse_lightweight_metadata(raw: RawItemInput) -> LightweightItemMetadata:
    text = raw.raw_text.replace("\r\n", "\n").replace("\r", "\n")
    lines = text.split("\n")
    meta = LightweightItemMetadata()
    current_section: list[str] = []
    header: list[str] = []
    in_header = False

    for line in lines:
        stripped = line.strip()
        if not stripped:
            continue
        rarity_match = _RARITY_RE.match(stripped)
        if rarity_match:
            meta.rarity = rarity_match.group(1).upper()
            in_header = True
            continue
        in_header = (
            in_header
            and len(header) < 2
            and stripped.lower() not in _STATE_LINES
            and not _SECTION_BREAK.match(stripped)
            and not _PROPERTY_RE.match(stripped)
        )
        if in_header:
            header.append(stripped)
            continue
        quality_match = _QUALITY_RE.match(stripped)
        if quality_match:
            meta.quality = int(quality_match.group(1))
            continue
        ilvl_match = _ILVL_RE.match(stripped)
        if ilvl_match:
            meta.ilvl = int(ilvl_match.group(1))
            continue
        level_req_match = _LEVEL_REQ_RE.match(stripped)
        if level_req_match:
            meta.requirements["level"] = int(level_req_match.group(1))
            continue
        req_match = _REQ_RE.match(stripped)
        if req_match:
            meta.requirements["text"] = req_match.group(1)
            continue
        implicits_match = _IMPLICITS_RE.match(stripped)
        if implicits_match:
            meta.requirements["implicits"] = int(implicits_match.group(1))
            continue
        if stripped.lower() == "unidentified":
            meta.identified = False
            continue
        if stripped.lower() == "corrupted":
            meta.corrupted = True
            continue
        if _SECTION_BREAK.match(stripped):
            if current_section:
                meta.raw_sections.append(current_section)
                current_section = []
            continue

        current_section.append(stripped)

    if current_section:
        meta.raw_sections.append(current_section)
    if header:
        meta.name = header[0]
        meta.base_type = header[1] if len(header) > 1 else _base_of_single_line_name(header[0], meta)
        meta.category = meta.base_type
    return meta
