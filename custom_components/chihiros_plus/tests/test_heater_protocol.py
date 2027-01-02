"""Heater reports, decoded from frames captured on a real Heater Pro."""
import pytest

from custom_components.chihiros_plus.devices import KIND_HEATER, KIND_LIGHT, model_for_name
from custom_components.chihiros_plus.heater_limits import Limits
from custom_components.chihiros_plus.protocol import MessageIdCounter
from custom_components.chihiros_plus.protocol.checksum import xor_checksum
from custom_components.chihiros_plus.protocol.heater import (
    HeaterMeasurement,
    HeaterPower,
    HeaterStatus,
    parse_heater_frame,
    set_state_frames,
    steps,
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


def test_set_frames():
    manual, state = set_state_frames(257, 200, MessageIdCounter())
    assert (manual[0], manual[5], list(manual[6:-1])) == (0x5A, 5, [11, 255, 255])
    assert (state[0], state[5], list(state[6:-1])) == (0x5A, 43, [0, 25, 70, 20])
    for frame in (manual, state):
        assert frame[-1] == xor_checksum(frame[:-1])


def test_the_apps_100_watt_goes_both_ways():
    assert set_state_frames(250, 100, MessageIdCounter())[1][9] == 9
    frame = bytearray.fromhex(POWER)
    frame[12] = 9
    assert parse_heater_frame(bytes(frame)).configured_power == 100


@pytest.mark.parametrize(("tenths", "watts"), [(0, 200), (601, 200), (250, 0), (250, 205), (250, 2010)])
def test_impossible_settings_are_never_encoded(tenths, watts):
    with pytest.raises(ValueError):
        set_state_frames(tenths, watts, MessageIdCounter())


def test_steps():
    assert steps(250, 253) == [251, 252, 253]
    assert steps(250, 248) == [249, 248]
    assert steps(250, 250) == [250]


def test_limits():
    limits = Limits(23.0, 28.0)
    none = frozenset()
    assert limits.check(23.0, 0, none) == none
    assert limits.check(22.9, 0, none) == {"cold"}
    assert limits.check(23.1, 0, frozenset({"cold"})) == {"cold"}     # no flapping
    assert limits.check(23.2, 0, frozenset({"cold"})) == none
    assert limits.check(28.1, 0, none) == {"warm"}
    assert limits.check(None, 1800, frozenset({"warm"})) == {"warm", "silent"}
    assert Limits(23.0, 28.0, silent=False).check(None, 9999, none) == none


@pytest.mark.parametrize("stored", [None, {}, {"low": 28, "high": 23, "silent": True}, {"low": "x", "high": 3, "silent": 1}])
def test_unusable_limits_are_off(stored):
    assert Limits.load(stored) is None
    assert Limits.load(Limits(23.0, 28.0).as_dict()) == Limits(23.0, 28.0)
