#!/usr/bin/env python3
"""Refresh the UI translation catalogue (lupdate -> optional seed -> lrelease).

    python software/scripts/i18n_update.py               # extract + compile
    python software/scripts/i18n_update.py --check       # report only; exit 1 if unfinished

Sources are every QML file under ``app/qml`` (the developer gallery excluded)
and the Python packages that will call ``tr()`` / ``QCoreApplication.translate``.
English is the source language; ``hmet_zh_CN.ts`` is the translated catalogue.
Edit it with ``pyside6-linguist`` or a text editor, then re-run this script to
rebuild ``hmet_zh_CN.qm``.  ``hmet_en.ts`` is generated (plural forms only, from
the ``(s)`` markers in the source text).  All four files are committed.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

SOFTWARE_ROOT = Path(__file__).resolve().parents[1]
APP_ROOT = SOFTWARE_ROOT / "src" / "hmet_analyzer"
QML_ROOT = APP_ROOT / "app" / "qml"
TRANSLATIONS_DIR = APP_ROOT / "app" / "i18n" / "translations"
TS_FILE = TRANSLATIONS_DIR / "hmet_zh_CN.ts"
QM_FILE = TRANSLATIONS_DIR / "hmet_zh_CN.qm"
EN_TS_FILE = TRANSLATIONS_DIR / "hmet_en.ts"
EN_QM_FILE = TRANSLATIONS_DIR / "hmet_en.qm"

PYTHON_SOURCE_DIRS = (
    APP_ROOT / "app",
    APP_ROOT / "application",
    APP_ROOT / "infrastructure",
    # Core text marked with headgaze_v01.domain.text.QT_TRANSLATE_NOOP (context HeadGazeCore).
    SOFTWARE_ROOT / "src" / "headgaze_v01",
)
EXCLUDED_PARTS = {"__pycache__", "gallery"}


def _tool(name: str) -> str:
    """Locate ``pyside6-<name>`` (Scripts dir) or the bare Qt tool in PySide6."""
    found = shutil.which(f"pyside6-{name}")
    if found:
        return found
    scripts = Path(sys.executable).parent / "Scripts" / f"pyside6-{name}.exe"
    if scripts.is_file():
        return str(scripts)
    import PySide6

    bundled = Path(PySide6.__file__).parent / f"{name}.exe"
    if bundled.is_file():
        return str(bundled)
    raise SystemExit(f"Cannot find pyside6-{name}; run inside the aoi_env environment.")


def _source_files() -> list[Path]:
    files = [p for p in QML_ROOT.rglob("*.qml") if not EXCLUDED_PARTS & set(p.parts)]
    for root in PYTHON_SOURCE_DIRS:
        files += [
            p
            for p in root.rglob("*.py")
            if not EXCLUDED_PARTS & set(p.parts)
        ]
    return sorted(files)


def run_lupdate(ts_file: Path = TS_FILE, target: str = "zh_CN", plural_only: bool = False) -> None:
    TRANSLATIONS_DIR.mkdir(parents=True, exist_ok=True)
    files = _source_files()
    with tempfile.NamedTemporaryFile(
        "w", suffix=".lst", delete=False, encoding="utf-8"
    ) as handle:
        handle.write("\n".join(str(p) for p in files))
        list_file = handle.name
    try:
        subprocess.run(
            [
                _tool("lupdate"),
                "-locations", "relative",
                "-no-obsolete",  # drop entries whose source text no longer exists
                "-source-language", "en",
                "-target-language", target,
                *(["-pluralonly"] if plural_only else []),
                f"@{list_file}",
                "-ts", str(ts_file),
            ],
            check=True,
        )
    finally:
        os.unlink(list_file)


def run_lrelease(ts_file: Path = TS_FILE, qm_file: Path = QM_FILE) -> None:
    subprocess.run([_tool("lrelease"), str(ts_file), "-qm", str(qm_file)], check=True)


def _write_ts(tree: ET.ElementTree, ts_file: Path) -> None:
    ts_file.write_text(
        '<?xml version="1.0" encoding="utf-8"?>\n<!DOCTYPE TS>\n'
        + ET.tostring(tree.getroot(), encoding="unicode")
        + "\n",
        encoding="utf-8",
    )


def fill_english_plurals() -> int:
    """English numerus forms from the ``(s)`` convention: ``%n task(s)``."""
    tree = ET.parse(EN_TS_FILE)
    filled = 0
    for message in tree.getroot().iter("message"):
        if message.get("numerus") != "yes":
            continue
        source = message.findtext("source") or ""
        translation = message.find("translation")
        forms = translation.findall("numerusform")
        while len(forms) < 2:
            forms.append(ET.SubElement(translation, "numerusform"))
        forms[0].text = source.replace("(s)", "")
        forms[1].text = source.replace("(s)", "s")
        translation.attrib.pop("type", None)
        filled += 1
    _write_ts(tree, EN_TS_FILE)
    return filled


def report() -> tuple[int, int]:
    """Return ``(active, unfinished)`` message counts (vanished/obsolete excluded)."""
    active = unfinished = 0
    for message in ET.parse(TS_FILE).getroot().iter("message"):
        translation = message.find("translation")
        kind = translation.get("type") if translation is not None else None
        if kind in {"vanished", "obsolete"}:
            continue
        active += 1
        if kind == "unfinished":
            unfinished += 1
    return active, unfinished


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true",
                        help="only report; exit 1 when unfinished messages remain")
    args = parser.parse_args()

    if not args.check:
        run_lupdate()
        run_lrelease()
        run_lupdate(EN_TS_FILE, "en", plural_only=True)
        print(f"english plural forms: {fill_english_plurals()}")
        run_lrelease(EN_TS_FILE, EN_QM_FILE)
    active, unfinished = report()
    print(f"{TS_FILE.name}: {active} messages, {active - unfinished} translated, "
          f"{unfinished} unfinished")
    return 1 if args.check and unfinished else 0


if __name__ == "__main__":
    raise SystemExit(main())
