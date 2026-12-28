"""Heater reports, decoded from frames captured on a real Heater Pro."""
import pytest

from custom_components.chihiros_plus.devices import KIND_HEATER, KIND_LIGHT, model_for_name
from custom_components.chihiros_plus.protocol.heater import (
    HeaterMeasurement,
    HeaterPower,
    HeaterStatus,
    parse_heater_frame,
)

MEASUREMENT = "5b060e017b25001e0bff00fa00"
STATUS = "5b060e00010a0000cbffffff22050022"
POWER = "5b011000010b00000000000014000b335022"


@pytest.mark.parametrize(
    ("frame", "expected"),
    [
        (MEASUREMENT, HeaterMeasurement(25.0, 30)),
        (STATUS, HeaterStatus(203, ())),
        (POWER, HeaterPower(200, 734032)),
    ],
)
def test_captured_frames(frame, expected):
    assert parse_heater_frame(bytes.fromhex(frame)) == expected


@pytest.mark.parametrize(
    ("bits", "names"),
    [
        (0x01, ("insufficient_water",)),
        (0x44, ("water_overheat", "sensor_failure")),
        (0x80, ("unknown",)),
    ],
)
def test_alarms(bits, names):
    frame = bytearray.fromhex(STATUS)
    frame[14] = bits
    assert parse_heater_frame(bytes(frame)).alarms == names


@pytest.mark.parametrize(
    "frame",
    [
        b"",
        b"\x5b",
        bytes.fromhex(MEASUREMENT)[:-1],              # cut off
        bytes.fromhex("5b060a000136006aeebfd3ff"),    # real, but not understood
        bytes.fromhex("5b060e017b25001e0bff000000"),  # 0.0 degrees: no reading
        bytes.fromhex("5b060e017b25001e0bffffff00"),  # 6553.5 degrees
        bytes.fromhex("5b060e017b25ffff0bff00fa00"),  # 65535 W
    ],
)
def test_nonsense_is_ignored(frame):
    assert parse_heater_frame(frame) is None


def test_models():
    assert model_for_name("DYHET0001").kind == KIND_HEATER
    assert model_for_name("dyh1t0001").kind == KIND_HEATER
    assert model_for_name("DYSL90TEST").kind == KIND_LIGHT
