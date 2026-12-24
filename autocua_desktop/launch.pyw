"""Starts the app from anywhere: a shortcut and Windows' autostart name this file. The app is the one beside it."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from autocua_desktop.app import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
