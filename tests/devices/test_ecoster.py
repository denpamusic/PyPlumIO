"""Contains tests for the ecoSTER device."""

import asyncio

from pyplumio.devices.ecoster import EcoSTER


def test_init() -> None:
    """Test ecoSTER instance."""
    ecoster = EcoSTER(asyncio.Queue())
    assert isinstance(ecoster, EcoSTER)
