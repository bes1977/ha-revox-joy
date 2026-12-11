"""Revox Joy S119/S120 Integration."""
from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, Platform
from homeassistant.core import HomeAssistant

from .revox import RevoxJoy

PLATFORMS = [Platform.MEDIA_PLAYER]

type RevoxJoyConfigEntry = ConfigEntry[RevoxJoy]


async def async_setup_entry(hass: HomeAssistant, entry: RevoxJoyConfigEntry) -> bool:
    """Gerät verbinden und Media Player anlegen."""
    client = RevoxJoy(entry.data[CONF_HOST])
    await client.update()
    entry.runtime_data = client
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: RevoxJoyConfigEntry) -> bool:
    """Integration entladen."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
