"""Config flow: discover a Chihiros lamp or heater over Bluetooth and add it.

Discovery matches on the Nordic UART service (robust) and the DY* name family.
The model is guessed from the advertised name prefix; the user confirms.
"""
from __future__ import annotations

from typing import Any

import voluptuous as vol
from homeassistant.components.bluetooth import (
    BluetoothServiceInfoBleak,
    async_discovered_service_info,
)
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.const import CONF_ADDRESS
from homeassistant.core import callback

from . import CONF_MODEL
from .const import (
    DOMAIN,
    FAMILY_NAME_PREFIX,
    UART_SERVICE_UUID,
    is_unsupported,
)
from .devices import KIND_LIGHT, ChihirosModel, model_for_name


def _looks_like_chihiros(info: BluetoothServiceInfoBleak) -> bool:
    if is_unsupported(info.name):
        return False
    name = (info.name or "").upper()
    has_uart = UART_SERVICE_UUID.lower() in [u.lower() for u in info.service_uuids]
    return has_uart or name.startswith(FAMILY_NAME_PREFIX)


def _model_name(info: BluetoothServiceInfoBleak) -> str:
    """Human model name guessed from the advertised name (or a fallback)."""
    model = model_for_name(info.name or "")
    return model.name if model else "Chihiros light"


def _discovery_label(info: BluetoothServiceInfoBleak) -> str:
    """A label that leads with the lamp type so identical-looking names
    (e.g. three DYWPRO…) can still be told apart while adding."""
    return f"{_model_name(info)} · {info.name or info.address}"


class ChihirosConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Chihiros aquarium lights."""

    VERSION = 1

    def __init__(self) -> None:
        self._discovered: BluetoothServiceInfoBleak | None = None
        self._discovered_map: dict[str, BluetoothServiceInfoBleak] = {}

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return ChihirosOptionsFlow()

    async def async_step_bluetooth(
        self, discovery_info: BluetoothServiceInfoBleak
    ) -> ConfigFlowResult:
        """Handle a lamp discovered automatically over Bluetooth."""
        if is_unsupported(discovery_info.name):
            return self.async_abort(reason="not_supported")
        await self.async_set_unique_id(discovery_info.address)
        self._abort_if_unique_id_configured()
        self._discovered = discovery_info
        self.context["title_placeholders"] = {"name": _discovery_label(discovery_info)}
        return await self.async_step_bluetooth_confirm()

    async def async_step_bluetooth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        assert self._discovered is not None
        info = self._discovered
        if user_input is not None:
            return self._create_entry(info)
        self._set_confirm_only()
        return self.async_show_form(
            step_id="bluetooth_confirm",
            description_placeholders={"name": _discovery_label(info)},
        )

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Manual add: pick from currently-discovered, unconfigured lamps."""
        if user_input is not None:
            info = self._discovered_map[user_input[CONF_ADDRESS]]
            await self.async_set_unique_id(info.address, raise_on_progress=False)
            self._abort_if_unique_id_configured()
            return self._create_entry(info)

        current = self._async_current_ids()
        self._discovered_map = {
            info.address: info
            for info in async_discovered_service_info(self.hass)
            if _looks_like_chihiros(info) and info.address not in current
        }
        if not self._discovered_map:
            return self.async_abort(reason="no_devices_found")

        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_ADDRESS): vol.In(
                        {
                            addr: _discovery_label(info)
                            for addr, info in self._discovered_map.items()
                        }
                    )
                }
            ),
        )

    def _initial_options(self, model: ChihirosModel | None) -> dict[str, Any]:
        if model is None or model.kind == KIND_LIGHT:
            # New lamps start un-onboarded so the panel offers a first-time
            # setup. Existing entries have no such key -> treated as onboarded.
            return {"onboarded": False}
        # The panel is shared: a heater follows the choice already made for it.
        others = self._async_current_entries(include_ignore=False)
        return {
            key: any(entry.options.get(key, True) for entry in others) or not others
            for key in ("sidebar", "gear_panel")
        }

    def _create_entry(self, info: BluetoothServiceInfoBleak) -> ConfigFlowResult:
        model = model_for_name(info.name or "")
        return self.async_create_entry(
            title=info.name or "Chihiros Light",
            data={
                CONF_ADDRESS: info.address,
                CONF_MODEL: model.key if model else "wrgb_ii_slim",
            },
            options=self._initial_options(model),
        )


class ChihirosOptionsFlow(OptionsFlow):
    """Options: where the panel shows up.

    Only reachable when the gear does not open the panel (``gear_panel`` off);
    every other setting lives in the panel itself.
    """

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        opts = self.config_entry.options
        if user_input is not None:
            show = bool(user_input.get("sidebar", True))
            gear = bool(user_input.get("gear_panel", True))
            # Apply to every entry (one shared panel), then sync the panel.
            from . import panel

            for entry in self.hass.config_entries.async_entries(DOMAIN):
                self.hass.config_entries.async_update_entry(
                    entry, options={**entry.options, "sidebar": show, "gear_panel": gear}
                )
            await panel.async_sync_panel(self.hass)
            # Preserve every other option key on this entry.
            return self.async_create_entry(
                title="", data={**opts, "sidebar": show, "gear_panel": gear}
            )

        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        "sidebar", default=bool(opts.get("sidebar", True))
                    ): bool,
                    vol.Required(
                        "gear_panel", default=bool(opts.get("gear_panel", True))
                    ): bool,
                }
            ),
        )
