#!/usr/bin/env python3
"""Convenience launcher for the Pure UI Sandbox (no HeadGazeEngine / no disk project)."""

from __future__ import annotations

import sys
from pathlib import Path

if not getattr(sys, "frozen", False):
    sys.dont_write_bytecode = True
    script_path = Path(__file__).resolve()
    scripts_dir = script_path.parents[1]
    sys.path.insert(0, str(scripts_dir))
    import dev_env

    dev_env.configure_environment()
    dev_env.configure_source_app_environment(current_process=True)

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

if __name__ == "__main__":
    from hmet_analyzer.app.ui_sandbox import run

    sys.exit(run())
