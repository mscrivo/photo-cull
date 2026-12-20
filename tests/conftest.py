"""What the tests share."""

import sys

import pytest
from playwright.sync_api import sync_playwright


@pytest.fixture
def browser():
    """Edge, which every Windows PC has. Elsewhere the Chromium that `mise run test` downloads."""
    with sync_playwright() as p, p.chromium.launch(channel="msedge" if sys.platform == "win32" else None) as b:
        yield b
