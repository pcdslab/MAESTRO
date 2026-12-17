"""Entry point for development (`python3 run.py`) and for the PyInstaller build.

Puts src/ on the import path, so the app runs without `pip install -e .`. Packaged, PyInstaller
already bundles the package and the path line is a no-op.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

# Importing app_launcher handles --run-sandbox-script itself, before any Qt/Ollama import.
from proteomics_assistant.app_launcher import main  # noqa: E402

if __name__ == "__main__":
    main()
