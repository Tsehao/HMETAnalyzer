#!/usr/bin/env python3
"""Download the third-party source trees HMET Analyzer needs, at pinned revisions.

These trees are NOT stored in this repository (see each folder's README.md).
Run from anywhere (no ``git`` CLI required — fetches pinned GitHub archive ZIPs
via pure Python HTTPS):

    python software/scripts/fetch_third_party.py            # fetch everything
    python software/scripts/fetch_third_party.py sam2 cutie # fetch selected
    python software/scripts/fetch_third_party.py --force    # re-download
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

SOFTWARE = Path(__file__).resolve().parents[1]
SRC_ROOT = SOFTWARE / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from headgaze_v01.application.third_party_source_service import (  # noqa: E402
    check_third_party_status,
    download_third_party_source,
    get_third_party_source,
    list_third_party_sources,
)

# Backwards-compatible mapping for any caller inspecting COMPONENTS keys.
COMPONENTS = {entry.component_id: entry for entry in list_third_party_sources()}


def fetch(name: str, force: bool) -> bool:
    entry = get_third_party_source(name)
    status = check_third_party_status(entry, base_root=SOFTWARE)
    if not force and status.present:
        print(f"[{name}] already present, skipping (use --force to re-download)")
        return True
    print(f"[{name}] fetching pinned upstream snapshot -> {entry.relative_root}")
    result = download_third_party_source(name, SOFTWARE)
    if not result.ok:
        print(f"  ERROR: {result.message}")
        return False
    print(f"  OK -> {result.dest_path}")
    return True


def main() -> int:
    ap = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument(
        "names",
        nargs="*",
        metavar="NAME",
        help="components to fetch: " + ", ".join(COMPONENTS) + " (default: all except pytorch)",
    )
    ap.add_argument("--force", action="store_true", help="re-download even if present")
    args = ap.parse_args()
    # pytorch is multi-GB; it is fetched only when named explicitly.
    names = args.names or [n for n in COMPONENTS if n != "pytorch"]
    bad = [n for n in names if n not in COMPONENTS]
    if bad:
        print("unknown component(s):", *bad)
        return 2
    ok = all([fetch(n, args.force) for n in names])
    print("\nDone." if ok else "\nFinished with errors.")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
