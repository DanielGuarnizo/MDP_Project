"""Fixtures for the stage-1 design-flow tests; helpers live in common.py."""
import pytest

from .common import TEMPLATES, get_board


@pytest.fixture(scope="session")
def board():
    return get_board("alveo-u55c")


@pytest.fixture(scope="session")
def template():
    return TEMPLATES["dataflow-bambu"]


@pytest.fixture(scope="session")
def rowsplit():
    return TEMPLATES["row-split-pipe"]
