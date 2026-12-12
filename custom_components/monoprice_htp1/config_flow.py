"""Config flow for Monoprice HTP-1 integration."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import (
    SOURCE_IGNORE,
    ConfigEntry,
    ConfigFlow as _ConfigFlow,
    ConfigFlowResult,
)
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo

from .aiohtp1 import AioHtp1Exception, ConnectionException, Htp1
from .const import DOMAIN, LOGGER
from .helpers import async_get_clientsession


def _host_title(host: str) -> str:
    """The title earlier versions gave every entry."""
    return f"HTP-1 ({host})"


def _title_after_host_change(entry: ConfigEntry, new_host: str) -> str:
    """Keep the entry's title, unless it is the automatic one that names the old address."""
    old_host = entry.data.get(CONF_HOST)
    if old_host and entry.title == _host_title(old_host):
        return _host_title(new_host)
    return entry.title


async def validate_input(hass: HomeAssistant, data: dict[str, Any]) -> tuple[str, str | None]:
    """Connect to the unit; return its serial number (the unique id) and its own name."""
    session = async_get_clientsession(hass)
    htp1 = Htp1(host=data[CONF_HOST], session=session)

    try:
        # Ensure validation cannot hang indefinitely.
        await asyncio.wait_for(htp1.connect(), timeout=10)
        return htp1.serial_number, htp1.unit_name
    finally:
        # Always stop/cleanup even if connect or reading serial fails.
        await htp1.stop()


class ConfigFlow(_ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Monoprice HTP-1."""

    VERSION = 1

    _host: str | None = None
    _name: str | None = None

    async def _async_connect(
        self, host: str, errors: dict[str, str]
    ) -> tuple[str, str | None] | None:
        """Connect to the unit and return its serial number and name; set errors on failure."""
        try:
            return await validate_input(self.hass, {CONF_HOST: host})
        except (asyncio.TimeoutError, ConnectionException):
            errors["base"] = "cannot_connect"
        except AioHtp1Exception:
            LOGGER.debug("Validation failed with AioHtp1Exception", exc_info=True)
            errors["base"] = "unknown"
        return None

    async def async_step_user(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}

        if user_input is not None:
            host = user_input[CONF_HOST]
            unit = await self._async_connect(host, errors)
            if not errors:
                serial_number, name = unit
                await self.async_set_unique_id(serial_number)
                self._abort_if_unique_id_configured()

                return self.async_create_entry(title=name or _host_title(host), data=user_input)

        schema = vol.Schema({vol.Required(CONF_HOST): str})
        return self.async_show_form(step_id="user", data_schema=schema, errors=errors)

    async def async_step_reconfigure(
        self,
        user_input: Mapping[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Change the host of an existing entry; it must be the same unit."""
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}

        if user_input is not None:
            host = user_input[CONF_HOST]
            unit = await self._async_connect(host, errors)
            if not errors:
                await self.async_set_unique_id(unit[0])
                self._abort_if_unique_id_mismatch(reason="wrong_device")

                return self.async_update_reload_and_abort(
                    entry,
                    title=_title_after_host_change(entry, host),
                    data_updates={CONF_HOST: host},
                )

        current_host = (user_input or entry.data).get(CONF_HOST)
        schema = vol.Schema({vol.Required(CONF_HOST, default=current_host): str})
        return self.async_show_form(
            step_id="reconfigure", data_schema=schema, errors=errors
        )

    async def async_step_zeroconf(
        self, discovery_info: ZeroconfServiceInfo
    ) -> ConfigFlowResult:
        """A unit announced itself as _htp1._tcp (mdns-svc on the unit)."""
        if discovery_info.ip_address.version != 4:
            return self.async_abort(reason="not_ipv4_address")
        host = str(discovery_info.ip_address)

        # A unit already set up at this address needs no connection.
        self._async_abort_entries_match({CONF_HOST: host})

        errors: dict[str, str] = {}
        unit = await self._async_connect(host, errors)
        if errors or not unit[0]:
            return self.async_abort(reason=errors.get("base", "cannot_connect"))
        serial_number, name = unit

        await self.async_set_unique_id(serial_number)
        # A unit that was set up earlier and has a new address: follow it,
        # keeping the title unless it is the automatic one with the old address.
        entry = self.hass.config_entries.async_entry_for_domain_unique_id(DOMAIN, serial_number)
        if entry is not None and entry.source != SOURCE_IGNORE:
            title = _title_after_host_change(entry, host)
            if title != entry.title:
                self.hass.config_entries.async_update_entry(entry, title=title)
        self._abort_if_unique_id_configured(updates={CONF_HOST: host})

        self._host = host
        self._name = name or discovery_info.properties.get("name") or "HTP-1"
        self.context["title_placeholders"] = {"name": self._name}
        return await self.async_step_zeroconf_confirm()

    async def async_step_zeroconf_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask before adding a discovered unit."""
        if user_input is not None:
            return self.async_create_entry(title=self._name, data={CONF_HOST: self._host})

        self._set_confirm_only()
        return self.async_show_form(
            step_id="zeroconf_confirm",
            description_placeholders={"name": self._name, "host": self._host},
        )
