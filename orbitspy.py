#!/usr/bin/env python3
"""Launcher: run OrbitSpy straight from a checkout, no install or PYTHONPATH needed.

    python3 orbitspy.py          (Linux/macOS: ./orbitspy.py)
    py orbitspy.py               (Windows: or just double-click it)

Any command-line options are passed through, e.g. ``python3 orbitspy.py passes 25544``.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "src"))

from orbitspy.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
