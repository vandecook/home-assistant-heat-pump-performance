# Heat Pump Performance

**English** | [Deutsch](README.de.md)

**Current version: 0.5.1**

Repository: https://github.com/vandecook/home-assistant-heat-pump-performance

Issues: https://github.com/vandecook/home-assistant-heat-pump-performance/issues

Custom Home Assistant integration that calculates heat-pump working ratios
(COP / SPF) from cumulative energy counters. The thermal energy can come from a
**heat meter** (the default) or be **calculated inside the integration** from
flow rate and supply/return temperature. Both paths run side by side and are
checked against each other.

No template sensors, helpers or utility meters are needed.

## Contents

- [Inputs](#inputs)
- [Thermal energy: heat meter or calculation](#thermal-energy-heat-meter-or-calculation)
- [Working ratios](#working-ratios)
- [Defrost](#defrost)
- [Heat per compressor run](#heat-per-compressor-run)
- [Plausibility checks and diagnostics](#plausibility-checks-and-diagnostics)
- [Entities](#entities)
- [Setup, periods and persistence](#setup-periods-and-persistence)
- [Installation](#installation)
- [Maintenance actions](#maintenance-actions)
- [Changelog](#changelog)

## Inputs

Numeric inputs can be `sensor`, `input_number` or `number` entities. They do
**not** need a Home Assistant energy `device_class`, `state_class` or even a
`unit_of_measurement`; the unit is chosen explicitly in the config flow. Operation
flags are unrestricted (`binary_sensor`, `input_boolean`, `switch`, vendor entities).
All input entities and units can be changed later in the options flow.

| Input | Required | Purpose |
| --- | --- | --- |
| Thermal energy (cumulative) | yes | heat meter counter; also used as cross-check |
| Electrical energy, complete system (cumulative) | yes | gross COP |
| Electrical energy, controls and ventilation (cumulative) | no | net COP (subtracted from the total) |
| Electrical power, complete system / controls | no | stored for later; the working ratio uses the energy counters |
| Heating active / domestic hot water active | no | split into heating and DHW |
| Defrost active | no | optional cross check of the detected defrost, see [docs/defrost.md](docs/defrost.md) |
| Flow rate (m³/h, l/min, l/h) | no* | calculated heat |
| Supply (flow) temperature | no* | calculated heat |
| Return temperature | no* | calculated heat |
| Outdoor temperature | no | only for the manufacturer reference COP |
| Compressor running | no | only needed if heating/hot water active does not follow the compressor, see [below](#heat-per-compressor-run) |

\* Flow rate, supply and return temperature must be configured **together**.
Without them the integration behaves exactly like 0.1.14.

All energy values are normalized to kWh internally, power to kW.

## Thermal energy: heat meter or calculation

The heat meter counter is always kept and always filtered (spike protection, see
below). Once flow, supply and return are configured, the delivered heat is also
calculated:

`P [kW] = flow [m³/h] × 1.163 × (supply − return) [K]`

The power is signed and integrated over time (trapezoid rule, exact split at zero
crossings). Choose which energy feeds the working ratio:

| Mode | Thermal energy used |
| --- | --- |
| `meter` (default) | heat meter counter, as in 0.1.14 |
| `meter_minus_defrost` | heat meter minus the calculated defrost loss |
| `calculated` | fully calculated, delivered heat minus defrost loss |

Without the three hydraulic inputs the mode falls back to `meter`.

Why calculate at all? Many heat meters count only in whole kWh, ignore the
negative flow during defrost and occasionally report spikes. The calculation has a
much finer resolution and includes the defrost loss, so over longer periods it is
usually the more accurate figure. The comparison between both is shown in the
diagnostics, so you can decide on your own data. Recommended: start with `meter`,
watch the plausibility entity for a few days, then switch.

### Comparing heat meter and calculation

Three sensors show how far the heat meter and the calculation are apart
(positive = the meter shows more heat than the calculation):

| Sensor | Compares |
| --- | --- |
| `…_meter_deviation_daily` | today's meter energy with today's calculated heat |
| `…_meter_deviation` | meter and calculation over the windows in which both were booked for the *same* time span (lifetime); this is the figure behind the plausibility warning |
| `…_calc_thermal_energy_daily` | the calculated heat of today, for a side-by-side tile next to `…_thermal_energy_daily` |

Things to keep in mind:

- `…_calc_thermal_energy` is a **lifetime total** and never resets. Do not compare
  it with the daily meter value; use the `_daily` sensors.
- The calculation can start later than the period: it was configured afterwards,
  or the year was back-filled from the meter history (only meter counters can be
  back-filled). The calculated sensors (`…_calc_thermal_energy`, `…_yearly`,
  `…_daily`, `…_defrost_energy`) therefore show since when they count in
  `calculated_since`. For the heat sensors, `meter_energy_since_calculated_kwh` is
  the meter energy over that same span, the figure to compare with. For data saved
  before 0.3.1 the start is taken from the date the calculated entities were
  created (`calculated_since_estimated: true`), and the meter energy since then is
  unknown.
- Both deviation sensors stay *unknown* below 10 kWh of calculated heat, because
  a meter that counts in whole kWh says little over smaller amounts.
- A deviation above 10 % raises a warning in `…_plausibility`.
- Over a few days differences of 1 to 2 % are normal for a 1 kWh meter. Judge the
  trend over several days, not a single value.

## Working ratios

- **Net** working ratio: effective thermal energy divided by the electrical
  energy *without* controls and ventilation (needs the auxiliary energy input).
  Without it, net equals gross.
- **Gross** COP (`cop_gross…`): the same thermal energy divided by the *complete*
  electrical energy. This is the value to compare with manufacturer figures
  (EN 14511).
- **Heating / DHW split** (`cop_heating`, `cop_dhw`, `spf_heating_yearly`,
  `spf_dhw_yearly`): each energy step is booked to the state of the *domestic hot
  water active* flag at that moment. Only with that flag configured.

Periods: current, day, month, year (optionally heating season) and lifetime.
Previous day and previous month are captured at rollover. Negative source-counter
deltas are treated as counter resets and rebased.

### Outdoor temperature and reference COP

The outdoor temperature is used only for `cop_reference`; it has no effect on
any calculated value. Prefer the heat pump's own outdoor sensor, because the
manufacturer figures refer to the air temperature at the unit. Use a weather
station only if the unit's sensor is slow, in the sun or affected by exhaust air,
and place it close to the unit in the shade.

The pre-filled reference values (COP 2.7 at -7 °C and 3.3 at 2 °C, both at 35 °C
flow) are taken from the LWZ 303 Integral data. Check them against the data sheet
of your own unit and change them in the options if they differ. They are a
comparison value only: measured values also contain defrost, part load and
domestic hot water, so they are not directly comparable to a test-bench figure.

## Defrost

See [docs/defrost.md](docs/defrost.md) for the full explanation.

During a defrost the heat pump takes heat out of the heating water, so supply
drops below return and the power becomes **negative**. This is real energy, not a
sensor error. It is booked separately as *defrost loss* instead of being clipped
to zero. A cycle is detected after supply stayed below return by more than
0.5 K (setting *Defrost: supply below return by more than*) for at least
60 s.

### Optional "Defrost active" input

If your heat pump reports when it defrosts, select that entity (`binary_sensor`,
`switch`, `input_boolean`, …) as **Defrost active**. It is a cross check only: the
energy is still booked from the sign of the calculated power, so the signal never
changes the working ratio. With the setting **Defrost: source for count and duration**
set to *Signal of the heat pump*, the signal also provides the defrost count, the
duration and the "active" state (`…_defrost_count`); the temperature detection then
only serves as the cross check, and the defrost loss is booked only while the signal is
on (negative energy before the signal is booked afterwards). Default is *calculated*.

- Each flagged cycle is checked against the water temperatures (supply below return
  by more than the defrost threshold while the flag is on or within 2 minutes after
  it went off).
- Cycles seen in the temperatures without the flag are counted too.
- The counters are in the attribute `defrost.flag` of `…_plausibility`, with the last
  30 days in `defrost.flag.window` and the share as `mismatch_pct_30d`.
- A mismatch is an **info** note (`info` of `…_plausibility`), not a warning: the energy
  is booked by the sign of the power either way, so the flag cannot change the numbers.
  The health state stays `ok`.
- A flag that is on all the time (for example an "ice monitoring" state) shows up as an
  info note, so check what your entity really means.

Details: [docs/defrost.md](docs/defrost.md).

## Heat per compressor run

Since 0.4.0. The heat of every single compressor run is recorded. A run is the
time in which **heating active or hot water active** is on; the existing inputs
are enough. Only if these flags do not follow the compressor, choose a dedicated
signal in the optional input **Compressor running**; it then takes precedence. A
short switch heating → hot water (both flags off for a moment) does not end the
run: a stop only counts once it lasts 15 s.

**Run source** (option, default `compressor` = behaviour above): with `heating`
a run is the time in which the input **Heating active** is on, e.g. the
"floor heating running" sensor of the add-on. The compressor and hot water then
neither start nor end a run. The run source changes only the run list and the
last run; COP, totals and daily values do not depend on it.

- When the flag turns on, the start time and the heat meter reading are stored;
  when it turns off, the difference is formed. The accepted (plausibility-checked)
  meter reading is used.
- Runs shorter than the **minimum run duration** (default 120 s) are discarded
  and only counted (`discarded_runs`).
- Defrosts during a run stay included in the heat (net meter difference). With a
  defrost signal or the calculation, the number and duration of defrosts are
  listed per run.
- With flow/supply/return configured, each run also carries the **calculated**
  net heat (`calc_heat_kwh`, heat minus defrost loss). It resolves much finer than
  a meter with 1 kWh steps, which shows only whole kWh for short runs.
- A run without a valid meter reading at both ends, with a counter known at only
  one end, or with a meter that went backwards is discarded (counted), never booked
  as zero.
- `unavailable`/`unknown` do not end a run. The list is kept in the integration's
  storage and survives a restart. A run still open at a restart is discarded,
  because its start and end cannot be checked together.

Sensor `…_heat_last_run` ("Wärme letzter Lauf", kWh) with the attributes `start`,
`end`, `duration_min`, `calc_heat_kwh`, `defrost_count`, `defrost_min`,
`compressor_running`, `run_source`, `current_run_start`, `discarded_runs` and `runs`: the recent
runs (newest first), each with `start`, `end`, `duration_min`, `heat_kwh`,
`calc_heat_kwh` and, where available, `defrost_count`/`defrost_min`. Minimum run
duration and number of runs kept (default 20) are in the last options step.
`runs` is not written to the recorder database.

## Plausibility checks and diagnostics

Every check is counted per reason and shown in the diagnostics.

| Check | Rejects / warns when |
| --- | --- |
| Missing input | flow, supply or return unavailable |
| Stale input | not reported for longer than the configured age (default 600 s, `0` disables) |
| Temperature range | outside −30 … 100 °C |
| Flow | negative, or above the maximum plausible flow (default 3 m³/h) |
| Spread | \|supply − return\| above the limit (default 25 K) |
| Power | \|power\| above maximum thermal power × safety factor |
| Idle flow | flow below the minimum (default 0.1 m³/h): booked as 0 kW, not as an error |
| Meter counter (heat and electricity) | decrease, or increase above what the hardware can deliver (spike filter) |
| Counter replacement | a lower reading is accepted as a new counter only after it stayed lower for 1 hour |
| Unit | the source reports another energy/power unit than configured: not booked, repair issue |
| Meter vs. calculation | a meter step far ahead of the calculated heat is rejected (only judged over windows without data gaps) |
| Meter deviation | warning above 10 % between meter and calculation (needs ≥ 10 kWh) |
| Defrost share | warning above 25 % of the delivered heat |
| COP range | warning when the lifetime gross COP is below 0.8 or above 8 (needs ≥ 2 kWh of electrical energy) |
| Consecutive rejects | error after 20 rejected samples in a row |

Rejected samples are never booked themselves. The integration runs from the last
valid sample to the next valid one: an interval across rejected samples (or a gap
longer than 5 minutes) is **bridged** by a linear ramp between the two valid values,
as long as it is not longer than the setting *Bridge gaps across rejected values up
to* (`max_bridge_s`, default 900 s = 15 min, `0` turns bridging off). A gap is not
bridged when the compressor, heating, hot water or defrost signal changed on/off
inside it, because the power then does not change linearly; such a gap, and any
longer one, is skipped, not extrapolated. A defrost that starts inside a bridge is
split into heat and loss like any other sign change. Bridged windows are left out of
the comparison with the heat meter. The diagnostics show the bridged time and energy
(`gaps.bridged_seconds_total`, `gaps.bridged_kwh_total`, `gaps.bridge_count`,
`impact_kwh.bridged_gaps`).
Flow, supply and return normally arrive as separate state changes, so they are
collected and evaluated once per second. The calculation is also evaluated every
30 s with the last known values, so a constant reading keeps integrating.

The spike filter for the heat meter uses a configurable maximum thermal output
(default 12 kW), a safety factor (1.2) and a meter resolution allowance (1 kWh).
Set the maximum to the real rated output of your heat pump. The electrical meter
and the auxiliary energy have the same spike filter with their own maximum
electrical power (default 12 kW, 1 kWh allowance).

**Counter drops and replacements.** A reading below the last accepted value is
never taken as the new baseline right away: devices often report `0` for a moment
after a restart, and the next real value would otherwise be booked as one huge
step. Only if the counter stays lower for 1 hour is it treated as a replaced or
reset meter: the baseline moves to the new value, the energy counted by the new
meter in that hour is booked, a warning is logged and a repair issue is shown
under **Settings > Repairs**. If the old counter level comes back in one step
afterwards, the replacement is reverted. A step back of less than 0.1 % of the last
reading (a meter flickering between two readings) is rejected but is no replacement
candidate. Short dropouts (`unavailable`) only turn `data_quality` to `invalid` after
5 minutes.

**Large steps of the heat meter.** The spike filter's allowance grows with the time
since the last accepted reading. After a long idle phase a spike could therefore pass
it. An increment above the maximum thermal power over 15 minutes (4.6 kWh with the
defaults) is booked only when the next reading confirms it; if the next reading falls
back, the step counts as a rejected spike (`jump_not_confirmed`). A real large step,
e.g. after a dropout, is booked one reading later.

**Diagnostic entities**

Meter and calculation are rated separately, so a broken heat meter is visible even
while the calculation is fine, and the other way round.

- `…_meter_plausibility` (*Plausibilität Wärmemengenzähler*): the heat meter readings
  on their own. `error`: unavailable for more than 5 minutes, wrong unit or 20 rejected
  readings in a row. `warning`: 3 or more rejected readings in 24 hours, or a meter
  replacement pending for more than 5 minutes. Attributes: `warnings`, `rejects_24h`,
  `consecutive_rejects`, `last_rejected_reason`, `jump_pending` (a large step waits
  for confirmation).
- `…_plausibility` (*Plausibilität Berechnung*): the self-calculation. Warns when more
  than 10 % of its evaluations in the last 24 h were rejected (at least 100 needed);
  the attribute `reject_pct_24h` shows the share. State `inactive`, `ok`, `warning` or `error`. The attributes are a
  short summary: `warnings` (affect the numbers), `info` (notes), `impact_kwh` (energy
  effect per finding), `mismatch_pct_30d` and `missing_inputs_24h`. Kept small on purpose,
  so the recorder and InfluxDB do not grow. The full details (counters per reason,
  meter vs. calculation, defrost share, `config` block) are in the **diagnostics
  download**, which is self-contained when you ask for help or report an issue.
- `…_input_diagnostics`: every configured input with raw state, unit, normalized
  value, previous value and delta, bucket totals per period, backfill status and a
  `calculation` block with effective thermal energy, calculated heat and defrost
  loss per period.

The attributes of these entities change with every sample and are therefore
not written to the Recorder database (they are still visible in the UI). For a
complete dump use **Settings > Devices & services > Heat Pump Performance > ⋮ >
Download diagnostics**: configuration, inputs, plausibility and the stored state
in one file.

## Entities

For a system name `LWZ303` and system type `hp` (Home Assistant may keep an
existing entity ID after a rename; the `unique_id` is based on the config entry):

| Entity | Content |
| --- | --- |
| `sensor.lwz303_hp_cop`, `_daily`, `_monthly` | working ratio (net) |
| `sensor.lwz303_hp_spf_yearly`, `_heating_season`, `_lifetime` | seasonal / lifetime working ratio |
| `…_cop_previous_day`, `…_cop_previous_month` | values of the previous period |
| `…_cop_gross`, `_daily`, `_monthly`, `_yearly` | COP on the complete electrical energy |
| `…_cop_heating`, `…_cop_dhw`, `…_spf_heating_yearly`, `…_spf_dhw_yearly` | heating / DHW split |
| `…_thermal_energy`, `…_electrical_energy` and `_daily` variants | accumulated energy |
| `…_thermal_energy_yearly`, `…_electrical_energy_yearly` | energy of the current year (since 0.3.0; resets on January 1, or starts at the back-filled initial year start) |
| `…_calc_thermal_energy_yearly` | calculated delivered heat of the current year (since 0.3.0) |
| `…_calc_thermal_power` | signed thermal power in kW |
| `…_calc_thermal_energy` | calculated delivered heat (lifetime total, never resets) |
| `…_calc_thermal_energy_daily` | calculated delivered heat of today |
| `…_meter_deviation` | heat meter vs. calculation in %, over the windows in which both were booked for the same time span (needs ≥ 10 kWh) |
| `…_meter_deviation_daily` | today's heat meter energy vs. today's calculated heat in % (needs ≥ 10 kWh) |
| `…_defrost_energy`, `…_defrost_count` | calculated defrost loss and detected cycles |
| `…_heat_last_run` | heat of the last compressor run, source as set by the thermal mode (meter, meter minus defrost, or calculated), recent runs in the attribute `runs` (since 0.4.0, with heating/hot water active or "Compressor running") |
| `…_cop_reference` | manufacturer COP at the current outdoor temperature (valid for 35 °C flow) |
| `…_spike_count` | rejected heat meter spikes; attributes also show rejected electrical readings and confirmed counter replacements |
| `…_meter_plausibility`, `…_plausibility`, `…_input_diagnostics` | diagnostics (see above) |

The `_daily` and `_yearly` energy sensors use `state_class: total` with
`last_reset` at the start of the period, so the long-term statistics and the
energy dashboard handle the reset correctly. The day, month and year also change
at midnight when no input reports a new value.

Ratio sensors also expose attributes such as `effective_thermal_energy_kwh`,
`thermal_mode` and `gross_ratio`. `cop` in an entity ID is a compact technical
identifier; the sensors show energy-based working ratios, not an instantaneous COP.

## Setup, periods and persistence

The initial yearly start is asked only when a config entry is created:

- Start from now
- Full year (January 1)
- Partial year from a selected date

For the last two the integration reads the source-counter states from Recorder
history and initializes the yearly bucket immediately as *current counter −
historical start counter*. If the history is not available nothing is invented:
the year starts at installation and reports `history_unavailable`. A back-filled
initial year always uses the meter counter, because history contains only meter
values. From the next calendar year on, the year starts on January 1.

State is stored per config entry in Home Assistant storage, so restarts and updates
do not reset the periods. Older stored data is migrated automatically. Several
config entries are supported. If an energy source or its unit is changed in the
options, the counter baseline is rebased at the current reading; accumulated
totals are kept.

## Installation

### Quick install (Marketplace / HACS)

1. Open the repository in your Marketplace or HACS:
   [![Open your Home Assistant instance and open this repository in HACS.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=vandecook&repository=home-assistant-heat-pump-performance&category=integration)
2. Click **Download** and select the latest version.
3. **Restart Home Assistant.**
4. Go to *Settings > Devices & services > Add integration*, search for
   **Heat Pump Performance** and follow the dialog.
5. Pick your energy counters (thermal and electrical energy are required). Flow
   rate, supply and return temperature are optional and enable the calculated heat.

### Step by step without the button

- **Home Assistant 2026.11 or newer:** open *Settings > Marketplace* (HACS is built
  in). Add this repository as a custom repository (category *Integration*) if it is
  not listed yet: `https://github.com/vandecook/home-assistant-heat-pump-performance`.
- **Older versions with HACS:** *HACS > ⋮ > Custom repositories*, enter the URL
  above, category *Integration*, then download.
- **Manual:** copy the folder `custom_components/heat_pump_performance` from this
  repository into the `custom_components` folder of your Home Assistant
  configuration and restart.

After an update, restart Home Assistant once; your stored balances are kept.

### Installing a beta

HACS offers only releases (and the default branch), not feature branches. To test
a beta, publish a GitHub release marked as *pre-release*, switch on *Show beta
versions* for the integration in HACS and redownload that version. Back up Home
Assistant first and restart it afterwards.

## Maintenance actions

Both actions work in two steps: preview first, apply with `confirm: true`. A
timestamped backup of the integration state is saved under `.storage` before
anything is changed. Recorder history and long-term statistics are never rewritten.
Back up Home Assistant before applying.

In the action UI, pick the instance from the list. For YAML, find the config
entry ID in **Developer Tools > Template**:

```jinja2
{{ config_entry_id('sensor.lwz303_hp_spf_lifetime') }}
```

Use the returned ID, **not** a device ID or an entity ID.

**Correct a known false thermal increment** (verified value only, never estimated
from a graph; do not apply the same correction twice):

```yaml
action: heat_pump_performance.repair_thermal_balance
data:
  entry_id: YOUR_CONFIG_ENTRY_ID
  affected_at: "2026-10-12T03:52:10+02:00"
  correction_kwh: 1000  # example only
  confirm: false
```

The preview lists all affected periods with before/after thermal energy and working
ratio. The effective thermal energy is corrected too, except in the fully
calculated mode, where the false meter increment was never part of it.

**Reset the calculated history of one instance** (internal periods, previous
day/month, initial-year backfill; counters are rebased at the current readings):

```yaml
action: heat_pump_performance.reset_history
data:
  entry_id: YOUR_CONFIG_ENTRY_ID
  reset_spikes: false
  confirm: false
```

`reset_spikes: true` also clears the spike count, the plausibility statistics and
the defrost counter. After a reset the year is a partial year beginning at the
reset time.

## Changelog

See [CHANGELOG.md](CHANGELOG.md).
