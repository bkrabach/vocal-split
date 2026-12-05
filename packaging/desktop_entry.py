"""PyInstaller entry point; all application code lives in the installed package."""
from vocal_split.desktop import main

if __name__ == "__main__":
    raise SystemExit(main())