#!/usr/bin/env python
"""Entry point: python uetl.py <command> ..."""
import sys

from uetl.cli import main

if __name__ == "__main__":
    sys.exit(main())
