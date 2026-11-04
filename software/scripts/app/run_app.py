#!/usr/bin/env python3
import sys
from pathlib import Path

# Direct ``python scripts/app/run_app.py`` users still get project-scoped app
# caches/logs before importing HMET. The supported wrapper sets the bytecode
# prefix before interpreter startup; this early bootstrap covers app imports.
if not getattr(sys, "frozen", False):
    sys.dont_write_bytecode = True
    script_path = Path(__file__).resolve()
    scripts_dir = script_path.parents[1]
    sys.path.insert(0, str(scripts_dir))
    import dev_env

    dev_env.configure_environment()
    dev_env.configure_source_app_environment(current_process=True)

# Add the src-layout package directory to sys.path when running from source.
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

if __name__ == "__main__":
    from hmet_analyzer.app.main import run
    run()
