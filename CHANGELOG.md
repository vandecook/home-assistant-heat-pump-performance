# Changelog

## 0.5.1

**Changed**

- Self-calculation: rejected samples no longer throw away the whole interval around
  them. The heat is integrated from the last valid sample to the next valid one, with
  a linear ramp across the rejected ones. New setting *Lücken über verworfene Werte
  überbrücken bis* (`max_bridge_s`, default 900 s = 15 min, `0` = off as before). No
  bridge is formed across an on/off change of the compressor, heating, hot water or
  defrost signal, and bridged windows are not used for the comparison with the heat
  meter. Diagnostics gain `gaps.bridged_seconds_total`, `gaps.bridged_kwh_total`,
  `gaps.bridge_count` and `impact_kwh.bridged_gaps`.
- A gap between valid samples of 5 to 15 minutes (e.g. a slow device) is now bridged
  as well instead of being skipped.

## 0.5.0

**Changed**

- `…_plausibility` (*Plausibilität Berechnung*) also warns when more than 10 % of the
  self-calculation's evaluations in the last 24 h were rejected (flow, supply or return
  out of range, missing or stale inputs). It needs at least 100 evaluations in 24 h.
  Before, only 20 rejects in a row raised a finding, so an input that was
  often but not always wrong went unnoticed. Its attributes gain `reject_pct_24h`.
- `…_heat_last_run` follows the setting *Wärmemengen-Modus* (`thermal_mode`): heat meter,
  heat meter minus defrost loss, or self-calculation. Before, it always used the heat
  meter difference, which is resolved in whole kWh, so short runs showed 0 kWh. Each run
  keeps its source (`heat_source`) and the meter difference (`meter_heat_kwh`). Runs
  without a usable value for the chosen source are discarded and counted.

## 0.4.2

**New**

- Diagnostics: new entity `…_meter_plausibility` (*Plausibilität Wärmemengenzähler*)
  rates the heat meter readings on their own: `ok`, `warning` (3 or more rejected
  readings in 24 h, pending meter replacement), `error` (meter unavailable for more
  than 5 minutes, wrong unit, 20 rejected readings in a row) or `inactive`. Before, a
  meter that kept sending spikes showed up in no state at all. The same block is in
  the diagnostics download (`meter_plausibility`).

**Changed**

- `…_plausibility` is now named *Plausibilität Berechnung*: it rates the
  self-calculation. The entity ID stays the same.
- Heat meter: an increment above the maximum thermal power over 15 minutes (with the
  defaults 4.6 kWh) is booked only once the next reading confirms it. A reading that
  falls back marks it as a spike (`jump_not_confirmed`). The spike filter's allowance
  grows with the time since the last accepted reading, so after a long idle phase a
  spike could pass it; the cross-check against the calculation is off exactly when the
  heat meter's device also breaks flow and temperatures. A real large step (e.g. after
  a dropout) is booked one reading later.

**Fixed**

- Counter guard: a backward step of less than 0.1 % of the last reading (a heat
  meter flickering between two readings) is rejected but no longer treated as a
  meter replacement candidate.
- Quality: a pending meter replacement candidate makes the quality *invalid* only
  after the grace time (300 s), not on the first lower reading.
- Counter guard: a reading back in the flicker band just below the baseline cancels a
  pending replacement candidate, and the hourly check confirms a replacement only for
  a clear step back. Before, a single low glitch followed by flicker was confirmed as a
  meter replacement after one hour.

## 0.4.1

**New**

- Heat per run: option *Run source* (`compressor`, default, as before; `heating`).
  With `heating` a run is the time in which *Heating active* is on (e.g. the floor
  heating sensor of the add-on); the compressor and hot water do not start or end a
  run. Only the run list and the last run depend on it.

**Changed**

- Heat per run: a run without a valid meter reading at both ends, with a counter
  known at only one end, or with a meter that went backwards is discarded and
  counted, instead of being stored with an empty or zero value.
- Heat per run: a run that is still open at a restart is discarded (counted),
  instead of being continued across the restart.

## 0.4.0

**New**

- Heat per compressor run: a run is the time in which heating or hot water is
  active (existing inputs). The optional input *Compressor running* overrides
  this for systems whose flags do not follow the compressor. On every start the
  heat meter reading is stored, on every stop the difference is booked; a stop
  counts after 15 s, so a switch heating → hot water stays one run.
  Runs shorter than the minimum run duration (option, default 120 s) are
  discarded.
- New sensor `…_heat_last_run` (kWh) with the recent runs in the attribute `runs`
  (start, end, duration, meter heat, calculated net heat, defrost count and
  duration). The list is persisted and survives restarts; the number of runs kept
  is an option (default 20).
- A run starts and stops at the time the status changed, not when it arrived.
  The heat meter reading at that time is interpolated between the two surrounding
  meter reports. A stop waits up to 5 minutes for the next meter report; without
  one it is booked with the last known reading.

**Diagnostics**

- The defrost flag mismatch is an **info** note (`info`), no longer a warning. The
  health state only changes for findings that affect the numbers. The energy was
  never changed by the flag: it follows the sign of the power.
- The flag mismatch is counted over the last 30 days (`defrost.flag.window`,
  `mismatch_pct_30d`) instead of over the lifetime, so a fixed cause clears itself.
- `impact_kwh` shows the energy effect per finding (meter vs. calculation, lifetime
  defrost loss, flag mismatch = 0).
- `missing_inputs_24h`: missing-input rejects in the last 24 hours.
- The `…_plausibility` attributes are a small, rounded summary, so the recorder and
  InfluxDB only get a new state when something changes. Full details are in the
  diagnostics download.

Limitation: if the meter reports the last kWh only after the stop, that kWh is
credited to the next run.

## 0.3.1

**New**

- Calculated energy sensors (`…_calc_thermal_energy`, `…_calc_thermal_energy_yearly`,
  `…_calc_thermal_energy_daily`, `…_defrost_energy`) show since when the
  calculation counts in the attribute `calculated_since`. The calculation can start
  later than the period (configured afterwards, or a back-filled year), which made
  the yearly calculated heat look far too low next to `…_thermal_energy_yearly`.
- The heat sensors also show `meter_energy_since_calculated_kwh`: the meter energy
  over the same span, so the two values can be compared directly.
- For data saved by older versions the start is estimated from the date the
  calculated entities were created in the entity registry
  (`calculated_since_estimated: true`); the meter energy since then is unknown.
- Diagnostics list `calc_start` per period.

## 0.3.0

**Fixes that affect the numbers**

- Electrical and auxiliary energy: a counter that reports `0` for a moment (e.g.
  after a device restart) no longer causes the whole counter value to be booked on
  the next reading. Electrical/auxiliary increments now have the same spike filter
  as the heat meter, with a new option *Maximum electrical power* (default 12 kW).
- Heat meter (and electrical meters): a real counter replacement or reset no
  longer blocks booking forever. A lower reading is accepted as a new counter after
  it stayed lower for 1 hour; a repair issue is shown, and a later jump back to the
  old level reverts it.
- `…_thermal_energy_daily`, `…_electrical_energy_daily` and
  `…_calc_thermal_energy_daily` now report `last_reset` (period start), so the
  long-term statistics no longer count the midnight reset as negative energy.
- Day, month and year now change at midnight even if no input reports a value.
- After a year change, a restart no longer back-fills the new year from the
  original partial-year start date of the previous year.
- Options flow: optional inputs (and the reference COPs) can be cleared again;
  previously the old value came back when the field was emptied. The options flow
  now shows labels for all fields.

**New**

- Yearly counters: `…_thermal_energy_yearly`, `…_electrical_energy_yearly` and,
  with the self-calculation, `…_calc_thermal_energy_yearly` (energy of the current
  year, `state_class: total` with `last_reset`).
- Repair issues for counter replacements and for a source whose unit differs from
  the configured unit (such values are not booked).
- Download diagnostics for each config entry.
- `…_spike_count` attributes show rejected electrical readings and confirmed
  counter replacements.

**Robustness and maintenance**

- State is written to storage at most every 30 s instead of on every meter update.
- The large attribute sets of `…_plausibility` and `…_input_diagnostics` are no
  longer written to the Recorder database.
- Short `unavailable` dropouts of a required source only set `data_quality` to
  `invalid` after 5 minutes.
- Actions are registered once at startup; the instance is chosen from a list;
  errors are translated messages.
- Recorder history query uses keyword arguments.
- CI runs the test suite, ruff and new tests against a real Home Assistant core
  (config flow, options flow, entities, actions, diagnostics, midnight rollover).

Entity IDs, unique IDs and the names of existing entities are unchanged.

## 0.2.3

- The diagnostic attributes of `…_plausibility` now contain
  `integration_version`, `ha_version` and a `config` block (configured entities,
  limits, defrost settings), so a copied dump is self-contained.

## 0.2.2

- Defrost minimum duration default 60 s; tolerance for a late heat pump
  signal; new setting to take the defrost count, duration and loss booking from the heat pump signal.

## 0.2.0

- Self-calculated heat from flow and temperatures, signed power and
  defrost detection, thermal modes, plausibility checks with diagnostic entity,
  gross COP, heating/DHW split, manufacturer reference COP, outdoor temperature,
  extended config and options flow, stored state migration.

## 0.1.14

- Hassfest and HACS validation fixes (`services.yaml`,
  `after_dependencies`, brand icon, manifest key order). No calculation changes.

## 0.1.13

- Previous day/month, daily energy sensors, spike counter,
  `reset_history` action.

## 0.1.12

- Guarded `repair_thermal_balance` action (preview before apply).

## 0.1.11

- Heat meter spike protection.

## 0.1.9

- Net electrical energy accumulated per period; migration of older state.

## 0.1.8

- All optional inputs can be removed again in the options flow.

## 0.1.6

- Fixed optional selectors in the options flow.

## 0.1.5

- `input_number` and `number` entities accepted as numeric inputs.

## 0.1.4

- Input diagnostics show previous values and deltas; they persist
  across restarts.

## 0.1.3

- Input diagnostics entity.

## 0.1.2

- Source entities and units editable in the options flow.
