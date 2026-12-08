"""Build ``software/assets/knowledge/knowledge.hmetkb`` from the local Markdown sources.

The assistant's Markdown sources (software, faq, eye_tracking, device_notes under
``software/assets/knowledge``) are kept locally and are not tracked by git. The pack
built from them is tracked and shipped. Run after editing the sources::

    scripts\\dev_env.bat run python scripts\\maintenance\\build_knowledge_pack.py
    scripts\\dev_env.bat run python scripts\\maintenance\\build_knowledge_pack.py --check

``--check`` writes nothing and exits 1 when the pack is missing or out of date.
The Windows build runs this step itself when the sources are present.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

SOFTWARE_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(SOFTWARE_ROOT / "src"))

from headgaze_v01.api.knowledge import (  # noqa: E402
    PACK_FILENAME,
    KnowledgePackError,
    collect_knowledge_sources,
    read_pack,
    write_pack,
)

DEFAULT_KNOWLEDGE_DIR = SOFTWARE_ROOT / "assets" / "knowledge"


def build(knowledge_dir: Path, *, check: bool = False) -> int:
    files = collect_knowledge_sources(knowledge_dir)
    pack = knowledge_dir / PACK_FILENAME
    if not files:
        print(f"No Markdown sources under {knowledge_dir}; pack left as it is.")
        return 1 if check and not pack.is_file() else 0
    if check:
        try:
            current = read_pack(pack) if pack.is_file() else None
        except KnowledgePackError as exc:
            print(f"{pack} is damaged: {exc}")
            return 1
        if current != files:
            print(f"{pack} is out of date ({len(files)} source files).")
            return 1
        print(f"{pack} is up to date ({len(files)} files).")
        return 0
    changed = write_pack(pack, files)
    state = "written" if changed else "unchanged"
    print(f"{pack} {state}: {len(files)} files, {pack.stat().st_size / 1024:.0f} KiB.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--knowledge-dir", type=Path, default=DEFAULT_KNOWLEDGE_DIR)
    parser.add_argument("--check", action="store_true", help="only report whether the pack is current")
    args = parser.parse_args(argv)
    return build(args.knowledge_dir.resolve(), check=args.check)


if __name__ == "__main__":
    sys.exit(main())
