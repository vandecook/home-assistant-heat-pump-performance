"""Fixtures for the tests against a real Home Assistant core.

These tests need ``pytest-homeassistant-custom-component`` (see
requirements_test.txt) and run separately from the stand-alone tests:

    pytest tests/ha
"""

import pathlib
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Load the integration from custom_components/."""
    yield
