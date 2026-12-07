# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 VENETA Inc.
"""Tests.  They use synthetic values only and need no network.

When the package is not installed, the source tree next to this folder is
put on the import path, so that both ``python -m pytest`` and
``python -m unittest discover -s tests -t .`` work from a checkout.
"""
import os
import sys

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir, "src"))
if os.path.isdir(_SRC) and _SRC not in sys.path:
    sys.path.insert(0, _SRC)
