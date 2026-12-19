"""Config flow for Heat Pump Performance."""

from __future__ import annotations

import re
from typing import Any

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.helpers import selector

from .const import (
    CONF_AUX_ENERGY,
    CONF_AUX_ENERGY_UNIT,
    CONF_AUX_POWER,
    CONF_AUX_POWER_UNIT,
    CONF_DEFROST_ACTIVE,
    CONF_DEFROST_DELTA_T,
    CONF_DEFROST_MIN_DURATION,
    CONF_DEFROST_SOURCE,
    DEFROST_SOURCE_CALCULATED,
    DEFROST_SOURCE_HEAT_PUMP,
    DEFROST_SOURCES,
    CONF_COMPRESSOR_ACTIVE,
    CONF_DHW_ACTIVE,
    CONF_ELECTRICAL_ENERGY,
    CONF_ELECTRICAL_ENERGY_UNIT,
    CONF_ELECTRICAL_POWER,
    CONF_ELECTRICAL_POWER_UNIT,
    CONF_FLOW,
    CONF_FLOW_UNIT,
    CONF_HEATING_ACTIVE,
    CONF_HEATING_SEASON_ENABLED,
    CONF_HEATING_SEASON_END,
    CONF_HEATING_SEASON_START,
    CONF_INITIAL_YEAR_DATE,
    CONF_INITIAL_YEAR_MODE,
    CONF_MAX_DELTA_T,
    CONF_MAX_ELECTRICAL_POWER,
    CONF_MAX_FLOW,
    CONF_MAX_BRIDGE,
    CONF_MAX_INPUT_AGE,
    DEFAULT_MAX_BRIDGE_S,
    CONF_MIN_FLOW,
    CONF_NAME,
    CONF_OUTDOOR_TEMP,
    CONF_REF_COP_COLD,
    CONF_REF_COP_WARM,
    CONF_RETURN_TEMP,
    CONF_SUPPLY_TEMP,
    CONF_SYSTEM_TYPE,
    CONF_THERMAL_MODE,
    CONF_THERMAL_ENERGY,
    CONF_THERMAL_ENERGY_UNIT,
    CONF_MAX_THERMAL_POWER,
    CONF_THERMAL_SAFETY_FACTOR,
    CONF_THERMAL_RESOLUTION,
    DOMAIN,
    ENERGY_UNITS,
    FLOW_UNITS,
    MODE_METER,
    CONF_RUN_HISTORY_SIZE,
    CONF_RUN_MIN_DURATION,
    CONF_RUN_SOURCE,
    DEFAULT_RUN_HISTORY_SIZE,
    DEFAULT_RUN_MIN_DURATION_S,
    DEFAULT_RUN_SOURCE,
    POWER_UNITS,
    RUN_SOURCE_HEATING,
    RUN_SOURCES,
    SYSTEM_HP,
    SYSTEM_TYPES,
    THERMAL_MODES,
    YEAR_MODES,
    YEAR_PARTIAL,
)

_MM_DD = re.compile(r"^(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])$")
_OPTIONAL_INPUT_KEYS = (
    CONF_ELECTRICAL_POWER,
    CONF_AUX_ENERGY,
    CONF_AUX_POWER,
    CONF_HEATING_ACTIVE,
    CONF_DHW_ACTIVE,
    CONF_DEFROST_ACTIVE,
    CONF_FLOW,
    CONF_SUPPLY_TEMP,
    CONF_RETURN_TEMP,
    CONF_OUTDOOR_TEMP,
    CONF_COMPRESSOR_ACTIVE,
)
_OPTIONAL_UNIT_KEYS = (
    CONF_FLOW_UNIT,
    CONF_ELECTRICAL_POWER_UNIT,
    CONF_AUX_ENERGY_UNIT,
    CONF_AUX_POWER_UNIT,
)
_OPTIONAL_PERIOD_KEYS = (
    CONF_HEATING_SEASON_START,
    CONF_HEATING_SEASON_END,
    CONF_REF_COP_COLD,
    CONF_REF_COP_WARM,
)
_CALC_INPUT_KEYS = (CONF_FLOW, CONF_SUPPLY_TEMP, CONF_RETURN_TEMP)


def _set_optional_values(
    target: dict[str, Any],
    submitted: dict[str, Any],
    keys: tuple[str, ...],
) -> None:
    """Replace optional values, removing keys that were cleared in the form.

    Home Assistant selectors may represent a cleared optional field by omitting
    it completely, or by returning None/an empty string.  Rebuilding these
    fields rather than merging dictionaries ensures stale values never survive.
    """
    for key in keys:
        target.pop(key, None)
        value = submitted.pop(key, None)
        if value not in (None, ""):
            target[key] = value


def _entity_selector() -> selector.EntitySelector:
    # Do not filter by device_class/state_class. In addition to regular sensor
    # entities, Home Assistant numeric helpers (input_number) and number
    # entities can be used as sources. Runtime parsing remains authoritative.
    return selector.EntitySelector(
        selector.EntitySelectorConfig(
            domain=["sensor", "input_number", "number"],
            multiple=False,
        )
    )


def _operation_flag_selector() -> selector.EntitySelector:
    # Flags may be binary_sensors, switches or vendor-specific entities.
    return selector.EntitySelector(selector.EntitySelectorConfig(multiple=False))


def _calc_input_errors(data: dict[str, Any]) -> dict[str, str]:
    """Flow, supply and return are only useful together."""
    configured = [bool(data.get(key)) for key in _CALC_INPUT_KEYS]
    if any(configured) and not all(configured):
        return {"base": "calc_inputs_incomplete"}
    return {}


def _calc_settings_schema(data: dict[str, Any]) -> dict[Any, Any]:
    """Settings of the self-calculation and its plausibility limits."""
    def value(key: str, default: Any) -> Any:
        return data.get(key, default)

    schema: dict[Any, Any] = {
        vol.Required(CONF_THERMAL_MODE, default=value(CONF_THERMAL_MODE, MODE_METER)): selector.SelectSelector(
            selector.SelectSelectorConfig(
                options=THERMAL_MODES,
                mode=selector.SelectSelectorMode.DROPDOWN,
                translation_key="thermal_mode",
            )
        ),
        vol.Required(CONF_MIN_FLOW, default=value(CONF_MIN_FLOW, 0.1)): vol.All(vol.Coerce(float), vol.Range(min=0, max=100)),
        vol.Required(CONF_MAX_FLOW, default=value(CONF_MAX_FLOW, 3.0)): vol.All(vol.Coerce(float), vol.Range(min=0.1, max=1000)),
        vol.Required(CONF_MAX_DELTA_T, default=value(CONF_MAX_DELTA_T, 25.0)): vol.All(vol.Coerce(float), vol.Range(min=1, max=100)),
        vol.Required(CONF_MAX_INPUT_AGE, default=value(CONF_MAX_INPUT_AGE, 600)): vol.All(vol.Coerce(float), vol.Range(min=0, max=86400)),
        vol.Required(CONF_MAX_BRIDGE, default=value(CONF_MAX_BRIDGE, DEFAULT_MAX_BRIDGE_S)): vol.All(vol.Coerce(float), vol.Range(min=0, max=3600)),
        vol.Required(CONF_DEFROST_SOURCE, default=value(CONF_DEFROST_SOURCE, DEFROST_SOURCE_CALCULATED)): selector.SelectSelector(
            selector.SelectSelectorConfig(
                options=DEFROST_SOURCES,
                mode=selector.SelectSelectorMode.DROPDOWN,
                translation_key="defrost_source",
            )
        ),
        vol.Required(CONF_DEFROST_DELTA_T, default=value(CONF_DEFROST_DELTA_T, 0.5)): vol.All(vol.Coerce(float), vol.Range(min=0.1, max=10)),
        vol.Required(CONF_DEFROST_MIN_DURATION, default=value(CONF_DEFROST_MIN_DURATION, 60)): vol.All(vol.Coerce(float), vol.Range(min=5, max=600)),
        vol.Required(CONF_RUN_SOURCE, default=value(CONF_RUN_SOURCE, DEFAULT_RUN_SOURCE)): selector.SelectSelector(
            selector.SelectSelectorConfig(
                options=RUN_SOURCES,
                mode=selector.SelectSelectorMode.DROPDOWN,
                translation_key="run_source",
            )
        ),
        vol.Required(CONF_RUN_MIN_DURATION, default=value(CONF_RUN_MIN_DURATION, DEFAULT_RUN_MIN_DURATION_S)): vol.All(vol.Coerce(float), vol.Range(min=0, max=7200)),
        vol.Required(CONF_RUN_HISTORY_SIZE, default=value(CONF_RUN_HISTORY_SIZE, DEFAULT_RUN_HISTORY_SIZE)): vol.All(vol.Coerce(int), vol.Range(min=1, max=100)),
    }
    for key in (CONF_REF_COP_COLD, CONF_REF_COP_WARM):
        current = data.get(key)
        # Suggested value instead of a default, so the field can be cleared.
        marker = (
            vol.Optional(key, description={"suggested_value": current})
            if current not in (None, "")
            else vol.Optional(key)
        )
        schema[marker] = vol.All(vol.Coerce(float), vol.Range(min=0.5, max=10))
    return schema


def _validate_calc_settings(data: dict[str, Any], errors: dict[str, str]) -> None:
    """A self-calculated thermal mode needs all three hydraulic inputs."""
    if data.get(CONF_THERMAL_MODE, MODE_METER) != MODE_METER and not all(data.get(key) for key in _CALC_INPUT_KEYS):
        errors[CONF_THERMAL_MODE] = "calc_inputs_required"
    if data.get(CONF_DEFROST_SOURCE) == DEFROST_SOURCE_HEAT_PUMP and not data.get(CONF_DEFROST_ACTIVE):
        errors[CONF_DEFROST_SOURCE] = "defrost_flag_required"
    if data.get(CONF_RUN_SOURCE) == RUN_SOURCE_HEATING and not data.get(CONF_HEATING_ACTIVE):
        errors[CONF_RUN_SOURCE] = "heating_active_required"


class HeatPumpPerformanceConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a config flow."""

    VERSION = 1

    def __init__(self) -> None:
        self._data: dict[str, Any] = {}

    async def async_step_user(self, user_input: dict[str, Any] | None = None):
        """Collect system identity and input entities."""
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = _calc_input_errors(user_input)
            if not errors:
                submitted = dict(user_input)
                _set_optional_values(self._data, submitted, _OPTIONAL_INPUT_KEYS)
                self._data.update(submitted)
                return await self.async_step_units()

        schema = vol.Schema(
            {
                vol.Required(CONF_NAME, default="WP"): selector.TextSelector(),
                vol.Required(CONF_SYSTEM_TYPE, default=SYSTEM_HP): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=SYSTEM_TYPES,
                        mode=selector.SelectSelectorMode.DROPDOWN,
                        translation_key="system_type",
                    )
                ),
                vol.Required(CONF_THERMAL_ENERGY): _entity_selector(),
                vol.Required(CONF_ELECTRICAL_ENERGY): _entity_selector(),
                vol.Optional(CONF_ELECTRICAL_POWER): _entity_selector(),
                vol.Optional(CONF_AUX_ENERGY): _entity_selector(),
                vol.Optional(CONF_AUX_POWER): _entity_selector(),
                vol.Optional(CONF_HEATING_ACTIVE): _operation_flag_selector(),
                vol.Optional(CONF_DHW_ACTIVE): _operation_flag_selector(),
                vol.Optional(CONF_DEFROST_ACTIVE): _operation_flag_selector(),
                vol.Optional(CONF_FLOW): _entity_selector(),
                vol.Optional(CONF_SUPPLY_TEMP): _entity_selector(),
                vol.Optional(CONF_RETURN_TEMP): _entity_selector(),
                vol.Optional(CONF_OUTDOOR_TEMP): _entity_selector(),
                vol.Optional(CONF_COMPRESSOR_ACTIVE): _operation_flag_selector(),
            }
        )
        if user_input:
            schema = self.add_suggested_values_to_schema(schema, user_input)
        return self.async_show_form(step_id="user", data_schema=schema, errors=errors)

    async def async_step_units(self, user_input: dict[str, Any] | None = None):
        """Collect explicit units, independent of HA metadata."""
        if user_input is not None:
            self._data.update(user_input)
            return await self.async_step_periods()

        schema_dict = self._unit_schema(self._data)
        return self.async_show_form(step_id="units", data_schema=vol.Schema(schema_dict))

    async def async_step_periods(self, user_input: dict[str, Any] | None = None):
        """Collect initial yearly period and optional heating season."""
        errors: dict[str, str] = {}
        if user_input is not None:
            if user_input[CONF_INITIAL_YEAR_MODE] == YEAR_PARTIAL and not user_input.get(CONF_INITIAL_YEAR_DATE):
                errors[CONF_INITIAL_YEAR_DATE] = "date_required"
            _validate_heating_season(user_input, errors)
            _validate_calc_settings({**self._data, **user_input}, errors)
            if not errors:
                submitted = dict(user_input)
                _set_optional_values(self._data, submitted, (CONF_REF_COP_COLD, CONF_REF_COP_WARM))
                self._data.update(submitted)
                return self.async_create_entry(title=self._data[CONF_NAME], data=self._data)

        schema = vol.Schema(
            {
                vol.Required(CONF_INITIAL_YEAR_MODE, default="from_now"): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=YEAR_MODES,
                        mode=selector.SelectSelectorMode.DROPDOWN,
                        translation_key="year_mode",
                    )
                ),
                vol.Optional(CONF_INITIAL_YEAR_DATE): selector.DateSelector(),
                vol.Required(CONF_MAX_THERMAL_POWER, default=12.0): vol.All(vol.Coerce(float), vol.Range(min=0.1, max=1000)),
                vol.Required(CONF_MAX_ELECTRICAL_POWER, default=12.0): vol.All(vol.Coerce(float), vol.Range(min=0.1, max=1000)),
                vol.Required(CONF_THERMAL_SAFETY_FACTOR, default=1.2): vol.All(vol.Coerce(float), vol.Range(min=1, max=10)),
                vol.Required(CONF_THERMAL_RESOLUTION, default=1.0): vol.All(vol.Coerce(float), vol.Range(min=0, max=100)),
                vol.Required(CONF_HEATING_SEASON_ENABLED, default=False): selector.BooleanSelector(),
                vol.Optional(CONF_HEATING_SEASON_START, default="10-01"): selector.TextSelector(),
                vol.Optional(CONF_HEATING_SEASON_END, default="04-30"): selector.TextSelector(),
                **_calc_settings_schema({}),
            }
        )
        return self.async_show_form(step_id="periods", data_schema=schema, errors=errors)

    def _unit_schema(self, data: dict[str, Any]) -> dict[Any, Any]:
        return _build_unit_schema(self.hass, data)

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: config_entries.ConfigEntry):
        return HeatPumpPerformanceOptionsFlow(config_entry)


class HeatPumpPerformanceOptionsFlow(config_entries.OptionsFlow):
    """Edit source entities and settings without changing the initial yearly start."""

    def __init__(self, config_entry: config_entries.ConfigEntry) -> None:
        self._entry = config_entry
        self._data: dict[str, Any] = dict(config_entry.data)
        # Older config entries may contain explicit None/empty values for optional
        # selectors. EntitySelector validates a provided default as an entity id,
        # so such values must be treated as truly unset.
        for key in (*_OPTIONAL_INPUT_KEYS, *_OPTIONAL_UNIT_KEYS):
            if self._data.get(key) in (None, ""):
                self._data.pop(key, None)

    async def async_step_init(self, user_input: dict[str, Any] | None = None):
        """Edit system identity and source entities."""
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = _calc_input_errors(user_input)
        if user_input is not None and not errors:
            # Rebuild optional entity settings from the submitted form.  Home
            # Assistant may represent a cleared EntitySelector either by omitting
            # the key or by submitting None/"".  In both cases the previous
            # entity and its associated unit must be removed from the config.
            submitted = dict(user_input)
            _set_optional_values(self._data, submitted, _OPTIONAL_INPUT_KEYS)

            # Remove units belonging to optional inputs that are no longer set.
            optional_units = {
                CONF_ELECTRICAL_POWER: CONF_ELECTRICAL_POWER_UNIT,
                CONF_AUX_ENERGY: CONF_AUX_ENERGY_UNIT,
                CONF_AUX_POWER: CONF_AUX_POWER_UNIT,
                CONF_FLOW: CONF_FLOW_UNIT,
            }
            for entity_key, unit_key in optional_units.items():
                if not self._data.get(entity_key):
                    self._data.pop(unit_key, None)

            self._data.update(submitted)
            return await self.async_step_units()

        data = self._data
        schema_dict: dict[Any, Any] = {
            vol.Required(CONF_NAME, default=data[CONF_NAME]): selector.TextSelector(),
            vol.Required(CONF_SYSTEM_TYPE, default=data.get(CONF_SYSTEM_TYPE, SYSTEM_HP)): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=SYSTEM_TYPES,
                    mode=selector.SelectSelectorMode.DROPDOWN,
                    translation_key="system_type",
                )
            ),
            vol.Required(CONF_THERMAL_ENERGY, default=data[CONF_THERMAL_ENERGY]): _entity_selector(),
            vol.Required(CONF_ELECTRICAL_ENERGY, default=data[CONF_ELECTRICAL_ENERGY]): _entity_selector(),
        }

        # IMPORTANT: Optional EntitySelectors must not receive default=None.
        # Home Assistant interprets that as a supplied entity value and rejects it
        # with "Entity None is neither a valid entity ID nor a valid UUID".
        optional_selectors = (
            (CONF_ELECTRICAL_POWER, _entity_selector()),
            (CONF_AUX_ENERGY, _entity_selector()),
            (CONF_AUX_POWER, _entity_selector()),
            (CONF_HEATING_ACTIVE, _operation_flag_selector()),
            (CONF_DHW_ACTIVE, _operation_flag_selector()),
            (CONF_DEFROST_ACTIVE, _operation_flag_selector()),
            (CONF_FLOW, _entity_selector()),
            (CONF_SUPPLY_TEMP, _entity_selector()),
            (CONF_RETURN_TEMP, _entity_selector()),
            (CONF_OUTDOOR_TEMP, _entity_selector()),
            (CONF_COMPRESSOR_ACTIVE, _operation_flag_selector()),
        )
        for key, entity_selector in optional_selectors:
            # A default would be re-inserted by voluptuous when the user clears
            # the field (the frontend then omits the key), so a configured
            # optional input could never be removed. A suggested value only
            # pre-fills the form.
            current = data.get(key)
            marker = (
                vol.Optional(key, description={"suggested_value": current})
                if current not in (None, "")
                else vol.Optional(key)
            )
            schema_dict[marker] = entity_selector

        return self.async_show_form(step_id="init", data_schema=vol.Schema(schema_dict), errors=errors)

    async def async_step_units(self, user_input: dict[str, Any] | None = None):
        """Edit units for the currently selected source entities."""
        if user_input is not None:
            for key in _OPTIONAL_UNIT_KEYS:
                self._data.pop(key, None)
            self._data.update(user_input)
            return await self.async_step_periods()

        return self.async_show_form(
            step_id="units",
            data_schema=vol.Schema(_build_unit_schema(self.hass, self._data, preserve_existing=True)),
        )

    async def async_step_periods(self, user_input: dict[str, Any] | None = None):
        """Edit the heating-season settings; initial yearly start stays immutable."""
        errors: dict[str, str] = {}
        if user_input is not None:
            _validate_heating_season(user_input, errors)
            _validate_calc_settings({**self._data, **user_input}, errors)
            if not errors:
                submitted = dict(user_input)
                enabled = bool(submitted.get(CONF_HEATING_SEASON_ENABLED, False))

                # Heating-season dates are optional configuration.  Disabling
                # the season must actually remove the old dates instead of
                # leaving stale values in the config entry.  If enabled, both
                # dates are conditionally required by validation above.
                _set_optional_values(self._data, submitted, _OPTIONAL_PERIOD_KEYS)
                if not enabled:
                    for key in (CONF_HEATING_SEASON_START, CONF_HEATING_SEASON_END):
                        self._data.pop(key, None)

                self._data.update(submitted)
                # The initial yearly start/date are intentionally preserved from
                # the original config entry and are never re-asked here.
                self.hass.config_entries.async_update_entry(
                    self._entry,
                    title=self._data[CONF_NAME],
                    data=self._data,
                )
                return self.async_create_entry(title="", data={})

        schema = vol.Schema(
            {
                vol.Required(
                    CONF_HEATING_SEASON_ENABLED,
                    default=self._data.get(CONF_HEATING_SEASON_ENABLED, False),
                ): selector.BooleanSelector(),
                vol.Optional(
                    CONF_HEATING_SEASON_START,
                    default=self._data.get(CONF_HEATING_SEASON_START, "10-01"),
                ): selector.TextSelector(),
                vol.Optional(
                    CONF_HEATING_SEASON_END,
                    default=self._data.get(CONF_HEATING_SEASON_END, "04-30"),
                ): selector.TextSelector(),
                vol.Required(CONF_MAX_THERMAL_POWER, default=self._data.get(CONF_MAX_THERMAL_POWER, 12.0)): vol.All(vol.Coerce(float), vol.Range(min=0.1, max=1000)),
                vol.Required(
                    CONF_MAX_ELECTRICAL_POWER,
                    default=self._data.get(CONF_MAX_ELECTRICAL_POWER, self._data.get(CONF_MAX_THERMAL_POWER, 12.0)),
                ): vol.All(vol.Coerce(float), vol.Range(min=0.1, max=1000)),
                vol.Required(CONF_THERMAL_SAFETY_FACTOR, default=self._data.get(CONF_THERMAL_SAFETY_FACTOR, 1.2)): vol.All(vol.Coerce(float), vol.Range(min=1, max=10)),
                vol.Required(CONF_THERMAL_RESOLUTION, default=self._data.get(CONF_THERMAL_RESOLUTION, 1.0)): vol.All(vol.Coerce(float), vol.Range(min=0, max=100)),
                **_calc_settings_schema(self._data),
            }
        )
        return self.async_show_form(step_id="periods", data_schema=schema, errors=errors)


def _build_unit_schema(
    hass,
    data: dict[str, Any],
    *,
    preserve_existing: bool = False,
) -> dict[Any, Any]:
    """Build unit selectors for the currently configured input entities."""

    def preferred(entity_key: str, unit_key: str, allowed: list[str], fallback: str) -> str:
        if preserve_existing and data.get(unit_key) in allowed:
            return data[unit_key]
        entity_id = data.get(entity_key)
        state = hass.states.get(entity_id) if entity_id else None
        if state:
            unit = state.attributes.get("unit_of_measurement")
            if unit in allowed:
                return unit
        if data.get(unit_key) in allowed:
            return data[unit_key]
        return fallback

    schema_dict: dict[Any, Any] = {
        vol.Required(
            CONF_THERMAL_ENERGY_UNIT,
            default=preferred(CONF_THERMAL_ENERGY, CONF_THERMAL_ENERGY_UNIT, ENERGY_UNITS, "kWh"),
        ): selector.SelectSelector(selector.SelectSelectorConfig(options=ENERGY_UNITS)),
        vol.Required(
            CONF_ELECTRICAL_ENERGY_UNIT,
            default=preferred(CONF_ELECTRICAL_ENERGY, CONF_ELECTRICAL_ENERGY_UNIT, ENERGY_UNITS, "kWh"),
        ): selector.SelectSelector(selector.SelectSelectorConfig(options=ENERGY_UNITS)),
    }
    if data.get(CONF_FLOW):
        schema_dict[
            vol.Required(
                CONF_FLOW_UNIT,
                default=preferred(CONF_FLOW, CONF_FLOW_UNIT, FLOW_UNITS, "m³/h"),
            )
        ] = selector.SelectSelector(selector.SelectSelectorConfig(options=FLOW_UNITS))
    if data.get(CONF_ELECTRICAL_POWER):
        schema_dict[
            vol.Required(
                CONF_ELECTRICAL_POWER_UNIT,
                default=preferred(CONF_ELECTRICAL_POWER, CONF_ELECTRICAL_POWER_UNIT, POWER_UNITS, "W"),
            )
        ] = selector.SelectSelector(selector.SelectSelectorConfig(options=POWER_UNITS))
    if data.get(CONF_AUX_ENERGY):
        schema_dict[
            vol.Required(
                CONF_AUX_ENERGY_UNIT,
                default=preferred(CONF_AUX_ENERGY, CONF_AUX_ENERGY_UNIT, ENERGY_UNITS, "kWh"),
            )
        ] = selector.SelectSelector(selector.SelectSelectorConfig(options=ENERGY_UNITS))
    if data.get(CONF_AUX_POWER):
        schema_dict[
            vol.Required(
                CONF_AUX_POWER_UNIT,
                default=preferred(CONF_AUX_POWER, CONF_AUX_POWER_UNIT, POWER_UNITS, "W"),
            )
        ] = selector.SelectSelector(selector.SelectSelectorConfig(options=POWER_UNITS))
    return schema_dict


def _validate_heating_season(data: dict[str, Any], errors: dict[str, str]) -> None:
    if not data.get(CONF_HEATING_SEASON_ENABLED):
        return
    for key in (CONF_HEATING_SEASON_START, CONF_HEATING_SEASON_END):
        value = data.get(key)
        if not value or not _MM_DD.match(value):
            errors[key] = "invalid_mm_dd"
