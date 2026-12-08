"""Generate the Windows version resources (GUI and updater) from the canonical ``exilelens._version``."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from exilelens._version import __version__  # noqa: E402
from exilelens.ops.packaging_version import EXECUTABLES, render_version_info  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="exit 1 when any resource would change")
    args = parser.parse_args(argv)
    stale = False
    for identity in EXECUTABLES:
        target = (ROOT / identity.version_file).resolve()
        rendered = render_version_info(identity=identity)
        if args.check:
            # Bytes, not text: reading as text hides CRLF, and a CRLF resource leaves the release build's tree dirty.
            current = target.read_bytes() if target.is_file() else b""
            if current != rendered.encode("utf-8"):
                print(f"version resource stale: {identity.version_file}", file=sys.stderr)
                stale = True
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        # LF like the checkout (.gitattributes eol=lf): a CRLF write on Windows leaves the release tree dirty.
        target.write_text(rendered, encoding="utf-8", newline="\n")
        print(f"wrote {identity.version_file} ({__version__})")
    return 1 if stale else 0


if __name__ == "__main__":
    raise SystemExit(main())
