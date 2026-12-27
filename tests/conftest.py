"""Fixtures: a real Home Assistant with the lamp's Bluetooth link faked.

Everything above the transport is the real thing: config entries, options
storage, entities, services, websocket API and the frontend panel registry.
Run from the repository root:  python -m pytest tests
"""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from unittest.mock import MagicMock, patch

import pytest
from homeassistant.core import HomeAssistant
from pytest_homeassistant.common import MockConfigEntry

from custom_components.chihiros_plus.const import DOMAIN
from custom_components.chihiros_plus.transport import FakeTransport

ADDRESS = "AA:BB:CC:DD:EE:01"
PROXY = "AA:BB:CC:DD:EE:99"
TITLE = "DYSL-TEST-0001"


class LinkedFakeTransport(FakeTransport):
    """FakeTransport with the extras the real transport offers."""

    def __init__(self, *_args, **_kwargs) -> None:
        super().__init__()
        self.on_link_lost: Callable[[], None] | None = None
        self.source: str | None = PROXY
        self.before_send: Callable[[], Awaitable[None]] | None = None
        self.concurrent = 0
        self.max_concurrent = 0

    def update_ble_device(self, *_args) -> None:
        """Advertisements don't matter here."""

    async def send(self, frame: bytes) -> None:
        self.concurrent += 1
        self.max_concurrent = max(self.max_concurrent, self.concurrent)
        try:
            if self.before_send is not None:
                await self.before_send()
            await super().send(frame)
        finally:
            self.concurrent -= 1

    @property
    def output(self) -> tuple[int, int, int, int]:
        """What the lamp actually shows, replayed from the frames it got."""
        out = [0, 0, 0, 0]
        for frame in self.sent_frames:
            if frame[5] == 0x07:
                out[frame[6]] = frame[7]
        return tuple(out)


@pytest.fixture(autouse=True)
def _enable_custom(enable_custom_integrations):
    return


@pytest.fixture(autouse=True)
def _bluetooth(mock_bluetooth_adapters):
    """No real adapters, but a lamp that Home Assistant can 'see'."""
    base = "homeassistant.components.bluetooth"
    with (
        patch(f"{base}.async_ble_device_from_address", return_value=MagicMock()) as device,
        patch(f"{base}.async_register_callback", return_value=lambda: None),
    ):
        yield device


@pytest.fixture
def transports():
    """Every transport the integration creates, oldest first."""
    made: list[LinkedFakeTransport] = []

    def _make(*args, **kwargs):
        made.append(LinkedFakeTransport())
        return made[-1]

    with patch(
        "custom_components.chihiros_plus.bluetooth.HAChihirosTransport", side_effect=_make
    ):
        yield made


@pytest.fixture
def make_entry(hass: HomeAssistant):
    def _make(options: dict | None = None, address: str = ADDRESS, title: str = TITLE):
        entry = MockConfigEntry(
            domain=DOMAIN,
            title=title,
            unique_id=address,
            data={"address": address, "model": "wrgb_ii_slim"},
            options={"onboarded": True, **(options or {})},
        )
        entry.add_to_hass(hass)
        return entry

    return _make


@pytest.fixture
async def setup(hass: HomeAssistant, transports, make_entry):
    """Set up one lamp and return (entry, coordinator, transport)."""

    async def _setup(options: dict | None = None, **kwargs):
        entry = make_entry(options, **kwargs)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
        return entry, entry.runtime_data, transports[-1]

    return _setup
