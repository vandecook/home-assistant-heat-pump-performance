"""Config entry diagnostics (Settings > Devices & services > ... > Download diagnostics)."""

from __future__ import annotations

from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant


async def async_get_config_entry_diagnostics(hass: HomeAssistant, entry: ConfigEntry) -> dict[str, Any]:
    """Return configuration, persisted state and plausibility data of one entry.

    The inputs are entity ids and numbers only; nothing needs redaction.
    """
    data = getattr(entry, "runtime_data", None)
    result: dict[str, Any] = {
        "entry": {"title": entry.title, "version": entry.version, "data": dict(entry.data)},
    }
    if data is None:
        result["loaded"] = False
        return result
    runtime = data.runtime
    result["loaded"] = True
    result["inputs"] = runtime.input_diagnostics()
    result["meter_plausibility"] = runtime.meter_diagnostics()
    result["plausibility"] = runtime.calc_diagnostics() if runtime.calc_enabled else None
    result["state"] = runtime.snapshot()
    return result
