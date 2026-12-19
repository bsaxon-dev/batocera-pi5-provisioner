#!/usr/bin/env python3
"""Batocera Raspberry Pi 5 provisioner. Run: python provision_batocera.py --help"""
import sys

if sys.version_info < (3, 10):
    sys.exit("Python 3.10 or newer is required (3.12 recommended).")

from provisioner.cli import main  # noqa: E402

sys.exit(main())
