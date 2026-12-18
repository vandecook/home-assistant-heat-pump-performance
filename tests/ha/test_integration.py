"""Config flow, setup, entities, services and diagnostics in a real HA core."""

from datetime import timedelta

import pytest
from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.heat_pump_performance.const import DOMAIN
from custom_components.heat_pump_performance.diagnostics import (
    async_get_config_entry_diagnostics,
)

BASE_DATA = {
    "name": "WP",
    "system_type": "hp",
    "thermal_energy": "sensor.heat_meter",
    "thermal_energy_unit": "kWh",
    "electrical_energy": "sensor.power_meter",
    "electrical_energy_unit": "kWh",
    "initial_year_mode": "from_now",
    "max_thermal_power_kw": 12.0,
    "max_electrical_power_kw": 6.0,
    "thermal_safety_factor": 1.2,
    "thermal_resolution_kwh": 1.0,
    "heating_season_enabled": False,
    "thermal_mode": "meter",
}

# Entity ids that existed before v0.3.0 and must never change.
EXISTING_ENTITY_IDS = (
    "sensor.wp_hp_cop",
    "sensor.wp_hp_cop_daily",
    "sensor.wp_hp_cop_monthly",
    "sensor.wp_hp_spf_yearly",
    "sensor.wp_hp_spf_lifetime",
    "sensor.wp_hp_cop_previous_day",
    "sensor.wp_hp_cop_previous_month",
    "sensor.wp_hp_thermal_energy_daily",
    "sensor.wp_hp_electrical_energy_daily",
    "sensor.wp_hp_spike_count",
    "sensor.wp_hp_thermal_energy",
    "sensor.wp_hp_electrical_energy",
    "sensor.wp_hp_input_diagnostics",
    "sensor.wp_hp_cop_gross",
    "sensor.wp_hp_cop_gross_daily",
    "sensor.wp_hp_cop_gross_monthly",
    "sensor.wp_hp_cop_gross_yearly",
)


def _set_meters(hass: HomeAssistant, heat: float, power: float, unit: str = "kWh") -> None:
    hass.states.async_set("sensor.heat_meter", str(heat), {"unit_of_measurement": "kWh"})
    hass.states.async_set("sensor.power_meter", str(power), {"unit_of_measurement": unit})


async def _setup(hass: HomeAssistant, data: dict | None = None) -> MockConfigEntry:
    _set_meters(hass, 1000, 300)
    entry = MockConfigEntry(domain=DOMAIN, title="WP", data={**BASE_DATA, **(data or {})})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def test_config_flow_creates_entry(hass: HomeAssistant) -> None:
    _set_meters(hass, 1000, 300)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    assert result["type"] is FlowResultType.FORM and result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"name": "WP", "system_type": "hp", "thermal_energy": "sensor.heat_meter", "electrical_energy": "sensor.power_meter"},
    )
    assert result["step_id"] == "units"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"thermal_energy_unit": "kWh", "electrical_energy_unit": "kWh"}
    )
    assert result["step_id"] == "periods"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"initial_year_mode": "from_now", "max_electrical_power_kw": 5.0},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"]["max_electrical_power_kw"] == 5.0
    assert result["data"]["thermal_energy"] == "sensor.heat_meter"


async def test_config_flow_rejects_incomplete_calc_inputs(hass: HomeAssistant) -> None:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    hass.states.async_set("sensor.flow", "0.7")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "name": "WP", "system_type": "hp",
            "thermal_energy": "sensor.heat_meter", "electrical_energy": "sensor.power_meter",
            "flow_rate": "sensor.flow",
        },
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "calc_inputs_incomplete"}


async def test_options_flow_updates_and_clears_optional_inputs(hass: HomeAssistant) -> None:
    hass.states.async_set("sensor.aux", "5", {"unit_of_measurement": "kWh"})
    entry = await _setup(hass, {"aux_energy": "sensor.aux", "aux_energy_unit": "kWh"})
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["step_id"] == "init"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {"name": "WP", "system_type": "hp", "thermal_energy": "sensor.heat_meter", "electrical_energy": "sensor.power_meter"},
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"thermal_energy_unit": "kWh", "electrical_energy_unit": "kWh"}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"heating_season_enabled": False, "max_electrical_power_kw": 4.0}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert "aux_energy" not in entry.data
    assert entry.data["max_electrical_power_kw"] == 4.0


async def test_entities_keep_their_ids_and_yearly_counters_exist(hass: HomeAssistant) -> None:
    await _setup(hass)
    registry = er.async_get(hass)
    for entity_id in EXISTING_ENTITY_IDS:
        assert registry.async_get(entity_id) is not None, entity_id
    for entity_id in ("sensor.wp_hp_thermal_energy_yearly", "sensor.wp_hp_electrical_energy_yearly"):
        state = hass.states.get(entity_id)
        assert state is not None, entity_id
        assert state.attributes["state_class"] == "total"
        assert state.attributes["unit_of_measurement"] == "kWh"
        assert "last_reset" in state.attributes
    # Existing friendly names stay as they were.
    assert hass.states.get("sensor.wp_hp_thermal_energy_daily").name == "WP Wärmeenergie heute"
    assert "last_reset" in hass.states.get("sensor.wp_hp_thermal_energy_daily").attributes


async def test_meter_plausibility_entity(hass: HomeAssistant) -> None:
    await _setup(hass)
    state = hass.states.get("sensor.wp_hp_meter_plausibility")
    assert state is not None
    assert state.state == "ok"
    assert state.attributes["rejects_24h"] == 0


async def test_meter_updates_are_booked_into_day_and_year(hass: HomeAssistant) -> None:
    await _setup(hass)
    _set_meters(hass, 1001, 300.5)
    await hass.async_block_till_done()
    assert float(hass.states.get("sensor.wp_hp_thermal_energy_yearly").state) == pytest.approx(1.0)
    assert float(hass.states.get("sensor.wp_hp_electrical_energy_yearly").state) == pytest.approx(0.5)
    assert float(hass.states.get("sensor.wp_hp_thermal_energy_daily").state) == pytest.approx(1.0)
    # A device restart reporting 0 must not book the whole counter afterwards.
    _set_meters(hass, 1001, 0)
    await hass.async_block_till_done()
    _set_meters(hass, 1001, 300.7)
    await hass.async_block_till_done()
    assert float(hass.states.get("sensor.wp_hp_electrical_energy_yearly").state) == pytest.approx(0.7)


async def test_unit_mismatch_creates_issue(hass: HomeAssistant) -> None:
    entry = await _setup(hass)
    _set_meters(hass, 1000, 300_500, unit="Wh")
    await hass.async_block_till_done()
    issues = ir.async_get(hass)
    assert issues.async_get_issue(DOMAIN, f"{entry.entry_id}_unit_mismatch_electrical_energy") is not None
    assert float(hass.states.get("sensor.wp_hp_electrical_energy_daily").state) == 0.0


async def test_services_are_registered_once_and_validate(hass: HomeAssistant) -> None:
    entry = await _setup(hass)
    assert hass.services.has_service(DOMAIN, "repair_thermal_balance")
    assert hass.services.has_service(DOMAIN, "reset_history")
    preview = await hass.services.async_call(
        DOMAIN, "reset_history", {"entry_id": entry.entry_id}, blocking=True, return_response=True
    )
    assert preview["applied"] is False
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            DOMAIN, "reset_history", {"entry_id": "missing"}, blocking=True, return_response=True
        )
    # Unloading the entry keeps the services (registered in async_setup).
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert hass.services.has_service(DOMAIN, "reset_history")


async def test_diagnostics(hass: HomeAssistant) -> None:
    entry = await _setup(hass)
    diag = await async_get_config_entry_diagnostics(hass, entry)
    assert diag["loaded"] is True
    assert diag["entry"]["data"]["thermal_energy"] == "sensor.heat_meter"
    assert "lifetime" in diag["state"]


async def test_midnight_resets_daily_without_input(hass: HomeAssistant, freezer) -> None:
    freezer.move_to("2026-11-15 22:00:00+00:00")
    await _setup(hass)
    _set_meters(hass, 1001, 300.5)
    await hass.async_block_till_done()
    assert float(hass.states.get("sensor.wp_hp_thermal_energy_daily").state) == pytest.approx(1.0)
    local_midnight = dt_util.start_of_local_day(dt_util.now() + timedelta(days=1))
    freezer.move_to(local_midnight + timedelta(seconds=1))
    async_fire_time_changed(hass, local_midnight + timedelta(seconds=1))
    await hass.async_block_till_done()
    assert float(hass.states.get("sensor.wp_hp_thermal_energy_daily").state) == 0.0
    assert float(hass.states.get("sensor.wp_hp_thermal_energy_yearly").state) == pytest.approx(1.0)


async def test_heat_per_run_sensor(hass: HomeAssistant, freezer) -> None:
    hass.states.async_set("binary_sensor.compressor", "off")
    await _setup(hass, {"compressor_active": "binary_sensor.compressor", "run_min_duration_s": 120})
    state = hass.states.get("sensor.wp_hp_heat_last_run")
    assert state is not None and state.state == "unknown"
    assert state.attributes["runs"] == []

    hass.states.async_set("binary_sensor.compressor", "on")
    await hass.async_block_till_done()
    freezer.tick(timedelta(minutes=10))
    _set_meters(hass, 1002, 300.5)
    await hass.async_block_till_done()
    hass.states.async_set("binary_sensor.compressor", "off")
    await hass.async_block_till_done()
    freezer.tick(timedelta(seconds=20))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    # No meter report after the stop: the run is booked when the wait ends.
    freezer.tick(timedelta(minutes=5, seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get("sensor.wp_hp_heat_last_run")
    assert float(state.state) == pytest.approx(2.0)
    assert state.attributes["unit_of_measurement"] == "kWh"
    assert state.attributes["duration_min"] == 10.0
    assert len(state.attributes["runs"]) == 1


async def test_no_run_sensor_without_flags(hass: HomeAssistant) -> None:
    await _setup(hass)
    assert hass.states.get("sensor.wp_hp_heat_last_run") is None


async def test_run_sensor_from_heating_flag(hass: HomeAssistant) -> None:
    hass.states.async_set("binary_sensor.heating", "off")
    await _setup(hass, {"heating_active": "binary_sensor.heating"})
    state = hass.states.get("sensor.wp_hp_heat_last_run")
    assert state is not None
    assert state.attributes["run_source"] == "heating_or_dhw"


async def test_heat_per_run_from_heating_source(hass: HomeAssistant, freezer) -> None:
    """Run source heating: the compressor flag does not start or end a run."""
    hass.states.async_set("binary_sensor.heating", "off")
    hass.states.async_set("binary_sensor.compressor", "off")
    await _setup(
        hass,
        {
            "heating_active": "binary_sensor.heating",
            "compressor_active": "binary_sensor.compressor",
            "run_source": "heating",
            "run_min_duration_s": 120,
        },
    )
    hass.states.async_set("binary_sensor.heating", "on")
    await hass.async_block_till_done()
    hass.states.async_set("binary_sensor.compressor", "on")
    await hass.async_block_till_done()
    freezer.tick(timedelta(minutes=10))
    _set_meters(hass, 1002, 300.5)
    await hass.async_block_till_done()
    hass.states.async_set("binary_sensor.compressor", "off")
    await hass.async_block_till_done()
    hass.states.async_set("binary_sensor.heating", "off")
    await hass.async_block_till_done()
    freezer.tick(timedelta(seconds=20))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    freezer.tick(timedelta(minutes=5, seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get("sensor.wp_hp_heat_last_run")
    assert state.attributes["run_source"] == "heating"
    assert float(state.state) == pytest.approx(2.0)
    assert state.attributes["duration_min"] == 10.0
