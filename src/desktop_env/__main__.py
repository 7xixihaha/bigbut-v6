# -*- coding: utf-8 -*-
"""``python -m desktop_env`` entry point (D0 POC CLI)."""

import sys

from .cli import main

if __name__ == "__main__":
    sys.exit(main())
