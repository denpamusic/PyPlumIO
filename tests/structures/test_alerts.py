"""Contains tests for alerts structure decoder."""

import datetime as dt
from typing import Any

import pytest

from pyplumio.const import AlertType
from pyplumio.frames.responses import AlertsResponse
from pyplumio.structures.alerts import (
    ATTR_ALERTS,
    ATTR_TOTAL_ALERTS,
    DEFAULT_DATETIME,
    Alert,
    AlertsStructure,
    seconds_to_datetime,
)


@pytest.mark.parametrize(
    ("timestamp", "expected_datetime"),
    [
        (946684800, dt.datetime(2029, 6, 15, 0, 0, 0)),
        (1609459200, dt.datetime(2050, 1, 29, 0, 0)),
        (1704067200, dt.datetime(2053, 1, 8, 0, 0)),
        (1735689600, dt.datetime(2054, 1, 2, 0, 0)),
        (2147483647, dt.datetime(2066, 10, 25, 3, 14, 7)),
        (5184000, DEFAULT_DATETIME),  # 2000-02-30
        (37238400, DEFAULT_DATETIME),  # 2001-02-29 (non-leap year)
        (10627200, DEFAULT_DATETIME),  # 2000-04-31
        (8000 * 32140800, DEFAULT_DATETIME),  # year 10000 (out of range)
    ],
)
def test_seconds_to_datetime(timestamp: int, expected_datetime: dt.datetime) -> None:
    """Test conversion of seconds to datetime."""
    dt = seconds_to_datetime(timestamp)
    assert dt == expected_datetime


@pytest.fixture(name="alerts_structure")
def fixture_alerts_structure() -> AlertsStructure:
    """Fixture for AlertsStructure."""
    return AlertsStructure(frame=AlertsResponse())


class TestAlertStructure:
    """Test the Alert structure decoder."""

    def test_decode(self, alerts_structure: AlertsStructure) -> None:
        """Test decoding of alerts structure."""
        message = bytes.fromhex("01000100FF01010101010101")
        data: dict[str, Any] = {}
        alerts_structure.decode(message, data)
        assert data == {
            ATTR_ALERTS: [
                Alert(
                    code=AlertType.POWER_LOSS,
                    from_dt=dt.datetime(2000, 7, 9, 22, 41, 3),
                    to_dt=dt.datetime(2000, 7, 9, 22, 36, 49),
                )
            ],
            ATTR_TOTAL_ALERTS: 1,
        }
        assert alerts_structure.offset == 12

    def test_decode_without_alerts(self, alerts_structure: AlertsStructure) -> None:
        """Test decoding of alerts structure without any alerts."""
        message = bytes.fromhex("000000")
        data: dict[str, Any] = {}
        alerts_structure.decode(message, data)
        assert data == {ATTR_TOTAL_ALERTS: 0}
        assert alerts_structure.offset == 3

    def test_decode_invalid_timestamp(self, alerts_structure: AlertsStructure) -> None:
        """Test that an invalid calendar date falls back to epoch sentinel."""
        # Two alerts: first has Feb 30 (5184000 = 0x004F1A00) and active to_dt
        # (0xFFFFFFFF); second is a valid alert to verify decoding continues.
        message = bytes.fromhex("02000200001a4f00ffffffff00ff01010101010101")
        data: dict[str, Any] = {}
        alerts_structure.decode(message, data)
        assert data == {
            ATTR_ALERTS: [
                Alert(
                    code=AlertType.POWER_LOSS,
                    from_dt=DEFAULT_DATETIME,
                    to_dt=None,
                ),
                Alert(
                    code=AlertType.POWER_LOSS,
                    from_dt=dt.datetime(2000, 7, 9, 22, 41, 3),
                    to_dt=dt.datetime(2000, 7, 9, 22, 36, 49),
                ),
            ],
            ATTR_TOTAL_ALERTS: 2,
        }
        assert alerts_structure.offset == 21
