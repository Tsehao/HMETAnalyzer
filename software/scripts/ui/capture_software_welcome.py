"""Capture screenshot of the actual PySide6 application Welcome page."""

import os
import sys
from pathlib import Path

# Keep temporary, bytecode, and Qt cache writes inside this project before Qt
# or HMET imports occur.
sys.dont_write_bytecode = True
SCRIPT_PATH = Path(__file__).resolve()
SCRIPTS_ROOT = SCRIPT_PATH.parents[1]
SOFTWARE_ROOT = SCRIPT_PATH.parents[2]
sys.path.insert(0, str(SCRIPTS_ROOT))
import dev_env

dev_env.configure_environment()
os.environ["QT_QPA_PLATFORM"] = "offscreen"

from PySide6.QtWidgets import QApplication
from PySide6.QtCore import QTimer

# Add src to sys.path
sys.path.insert(0, str(SOFTWARE_ROOT / "src"))

from hmet_analyzer.app.bootstrap import create_app

def capture_app_welcome():
    app, window = create_app(sys.argv)
    window.resize(1440, 900)
    window.show()
    app.processEvents()

    out_path = dev_env.managed_output_file(
        "software_welcome_page_actual.png", category="screenshots"
    )
    pixmap = window.grab()
    pixmap.save(out_path)
    print(f"Captured software welcome page to: {out_path}")
    return True

if __name__ == "__main__":
    capture_app_welcome()
