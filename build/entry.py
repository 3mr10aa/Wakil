"""Frozen entry point: the same code path as `python -m agent`.

PyInstaller runs this file as __main__, so the package's relative imports are
imported normally instead of being executed as a script.
"""
import multiprocessing
import sys

from agent.__main__ import main

if __name__ == "__main__":
    multiprocessing.freeze_support()
    sys.exit(main())
