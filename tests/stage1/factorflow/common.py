"""Helpers for the tests of the FactorFlow features stage 1 relies on."""
import os
import sys

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
FF_DIR = os.path.join(REPO, "FactorFlow")
if FF_DIR not in sys.path:
    sys.path.insert(0, FF_DIR)
