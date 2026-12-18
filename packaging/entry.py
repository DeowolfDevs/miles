"""PyInstaller entry point: the packaged app starts here."""
import sys

from miles.__main__ import main

if __name__ == "__main__":
    sys.exit(main())
