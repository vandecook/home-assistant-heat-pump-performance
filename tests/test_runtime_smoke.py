"""Smoke tests for the runtime with minimal Home Assistant stand-ins.

Home Assistant itself is not required: the few HA symbols the runtime imports are
replaced by tiny fakes. This exercises the real runtime code paths (self-
calculation, plausibility, buckets, persistence and migration).
"""

import asyncio
import importlib
import pathlib
import sys
import types
from datetime import datetime, timedelta, timezone

import pytest

PKG_DIR = pathlib.Path(__file__).parent.parent / "custom_components" / "heat_pump_performance"
TZ = timezone(timedelta(hours=1))


class FakeClock:
    def __init__(self):
        self.current = datetime(2026, 11, 15, 12, 0, 0, tzinfo=TZ)

    def now(self):
        return self.current

    def utcnow(self):
        return self.current.astimezone(timezone.utc)

    def as_utc(self, value):
        return value.astimezone(timezone.utc)

    def as_local(self, value):
        return value.astimezone(TZ)

    def advance(self, seconds):
        self.current += timedelta(seconds=seconds)


class FakeState:
    def __init__(self, state, reported):
        self.state = state
        self.last_reported = reported
        self.last_updated = reported
        self.attributes = {}


class FakeStates:
    def __init__(self, clock):
        self.clock = clock
        self.items = {}

    def set(self, entity_id, value):
        self.items[entity_id] = FakeState(str(value), self.clock.now())

    def get(self, entity_id):
        return self.items.get(entity_id)


class FakeStore:
    saved = None

    def __init__(self, *args, **kwargs):
        pass

    async def async_load(self):
        return FakeStore.saved

    async def async_save(self, data):
        FakeStore.saved = data

    def async_delay_save(self, data_func, delay=0):
        # Deterministic in tests: write immediately.
        FakeStore.saved = data_func()


@pytest.fixture()
def rt_module(monkeypatch):
    clock = FakeClock()
    ha = types.ModuleType("homeassistant")
    mods = {
        "homeassistant": ha,
        "homeassistant.config_entries": types.ModuleType("homeassistant.config_entries"),
        "homeassistant.const": types.ModuleType("homeassistant.const"),
        "homeassistant.core": types.ModuleType("homeassistant.core"),
        "homeassistant.helpers": types.ModuleType("homeassistant.helpers"),
        "homeassistant.helpers.event": types.ModuleType("homeassistant.helpers.event"),
        "homeassistant.helpers.storage": types.ModuleType("homeassistant.helpers.storage"),
        "homeassistant.helpers.issue_registry": types.ModuleType("homeassistant.helpers.issue_registry"),
        "homeassistant.util": types.ModuleType("homeassistant.util"),
    }
    mods["homeassistant.config_entries"].ConfigEntry = object
    mods["homeassistant.const"].__version__ = "2026.11.0"
    core = mods["homeassistant.core"]
    core.Event = core.HomeAssistant = core.State = object
    ev = mods["homeassistant.helpers.event"]
    ev.async_track_state_change_event = lambda hass, ents, cb: (lambda: None)
    ev.async_track_time_interval = lambda hass, cb, interval: (lambda: None)
    ev.async_track_time_change = lambda hass, cb, **kw: (lambda: None)
    issues: dict = {}
    ir = mods["homeassistant.helpers.issue_registry"]
    ir.IssueSeverity = types.SimpleNamespace(WARNING="warning", ERROR="error")
    ir.async_create_issue = lambda hass, domain, issue_id, **kw: issues.__setitem__(issue_id, kw)
    ir.async_delete_issue = lambda hass, domain, issue_id: issues.pop(issue_id, None)
    mods["homeassistant.helpers"].issue_registry = ir
    pending: list = []

    def _call_later(hass, delay, cb):
        pending.append(cb)
        return lambda: None

    ev.async_call_later = _call_later
    clock.pending = pending
    clock.issues = issues

    class _Store:
        def __class_getitem__(cls, item):
            return FakeStore

    mods["homeassistant.helpers.storage"].Store = _Store
    mods["homeassistant.util"].dt = clock
    ha.util = mods["homeassistant.util"]
    ha.util.dt = clock
    for name, mod in mods.items():
        monkeypatch.setitem(sys.modules, name, mod)
    # "homeassistant.util.dt" is imported with "from homeassistant.util import dt".
    monkeypatch.setitem(sys.modules, "homeassistant.util.dt", clock)

    pkg = types.ModuleType("hpp_pkg")
    pkg.__path__ = [str(PKG_DIR)]
    monkeypatch.setitem(sys.modules, "hpp_pkg", pkg)
    for name in list(sys.modules):
        if name.startswith("hpp_pkg."):
            monkeypatch.delitem(sys.modules, name)
    runtime = importlib.import_module("hpp_pkg.runtime")
    const = importlib.import_module("hpp_pkg.const")
    FakeStore.saved = None
    return runtime, const, clock


def make_runtime(rt_module, mode="calculated", extra=None):
    runtime, const, clock = rt_module
    states = FakeStates(clock)

    class Hass:
        pass

    hass = Hass()
    hass.states = states
    data = {
        const.CONF_NAME: "WP",
        const.CONF_THERMAL_ENERGY: "sensor.thermal",
        const.CONF_THERMAL_ENERGY_UNIT: "kWh",
        const.CONF_ELECTRICAL_ENERGY: "sensor.elec",
        const.CONF_ELECTRICAL_ENERGY_UNIT: "kWh",
        const.CONF_FLOW: "sensor.flow",
        const.CONF_FLOW_UNIT: "m³/h",
        const.CONF_SUPPLY_TEMP: "sensor.supply",
        const.CONF_RETURN_TEMP: "sensor.return",
        const.CONF_THERMAL_MODE: mode,
        const.CONF_INITIAL_YEAR_MODE: "from_now",
    }
    data.update(extra or {})
    entry = types.SimpleNamespace(data=data, entry_id="abc")
    FakeStore.saved = None  # every runtime starts from empty storage
    states.set("sensor.thermal", 100)
    states.set("sensor.elec", 50)
    states.set("sensor.flow", 0.7)
    states.set("sensor.supply", 30)
    states.set("sensor.return", 25)
    rt = runtime.HeatPumpPerformanceRuntime(hass, entry)
    asyncio.run(rt.async_setup())
    return rt, states, clock


def flush(rt, clock):
    """Run the debounced evaluation callbacks that are due."""
    while clock.pending:
        cb = clock.pending.pop(0)
        asyncio.run(cb(clock.now()))


def feed(rt, states, clock, seconds, step, flow=None, supply=None, ret=None):
    """Advance the clock in ``step`` seconds; every given input fires its own event.

    Like a real device payload, all events of one step arrive together and are
    evaluated once, one debounce interval later.
    """
    for _ in range(int(seconds / step)):
        clock.advance(step)
        for entity, value in (("sensor.flow", flow), ("sensor.supply", supply), ("sensor.return", ret)):
            if value is not None:
                states.set(entity, value)
                rt._on_calc_input(entity, states.get(entity), clock.now())
        clock.advance(1.0)  # debounce interval
        flush(rt, clock)


def test_heating_defrost_and_calculated_mode(rt_module):
    rt, states, clock = make_runtime(rt_module, "calculated")
    feed(rt, states, clock, 600, 10, flow=0.7, supply=30, ret=25)
    life = rt.state.lifetime
    # 60 steps of 11 s (10 s + 1 s debounce); the first sample books nothing.
    expected = 0.7 * 1.163 * 5 * (59 * 11) / 3600
    assert life.calc_heat == pytest.approx(expected, rel=0.02)
    assert life.calc_loss == 0.0
    assert life.eff == pytest.approx(life.calc_heat)

    feed(rt, states, clock, 120, 10, flow=0.7, supply=14, ret=22)  # defrost
    assert life.calc_loss > 0
    assert rt._defrost.count == 1
    assert life.eff == pytest.approx(life.calc_heat - life.calc_loss)
    # Daily bucket got the same booking.
    assert rt.state.daily.calc_loss == pytest.approx(life.calc_loss)


def test_rejected_samples_are_counted_and_not_booked(rt_module):
    rt, states, clock = make_runtime(rt_module, "calculated")
    feed(rt, states, clock, 60, 10, flow=0.7, supply=30, ret=25)
    before = rt.state.lifetime.calc_heat
    feed(rt, states, clock, 30, 10, supply=150)  # sensor glitch
    assert rt.state.calc_status == "temp_out_of_range"
    assert rt.state.sample_stats.rejected.get("temp_out_of_range") == 3
    assert rt.state.lifetime.calc_heat == before
    feed(rt, states, clock, 30, 10, supply=75, ret=25)  # delta T 50 K
    assert rt.state.sample_stats.rejected.get("delta_t_too_large") == 3
    diag = rt.calc_diagnostics()
    assert diag["samples"]["rejected"]["delta_t_too_large"] == 3
    assert diag["samples"]["rejected"]["temp_out_of_range"] == 3
    assert diag["last_sample_status"] == "delta_t_too_large"


def test_rejected_samples_are_bridged_to_the_next_valid_sample(rt_module):
    rt, states, clock = make_runtime(rt_module, "calculated")
    feed(rt, states, clock, 60, 10, flow=0.7, supply=30, ret=25)
    before = rt.state.lifetime.calc_heat
    feed(rt, states, clock, 30, 10, supply=150)  # sensor glitch: nothing yet
    assert rt.state.lifetime.calc_heat == before
    feed(rt, states, clock, 11, 10, supply=30)  # valid again: bridge books the gap
    gained = rt.state.lifetime.calc_heat - before
    # 4 intervals of 11 s at constant 5 K, the glitch included.
    assert gained == pytest.approx(0.7 * 1.163 * 5 * 44 / 3600, rel=0.01)
    gaps = rt.calc_diagnostics()["gaps"]
    assert gaps["bridge_count"] == 1
    assert gaps["max_bridge_s"] == 900
    assert gaps["bridged_kwh_total"] == pytest.approx(gained, abs=1e-4)
    # The bridged window is not used for the comparison with the heat meter.
    assert not rt._calc_window_valid(clock.now())


def test_bridge_refused_across_defrost_flag_change(rt_module):
    rt, states, clock = make_runtime(
        rt_module, "calculated", {rt_module[1].CONF_DEFROST_ACTIVE: "binary_sensor.defrost"}
    )
    states.set("binary_sensor.defrost", "off")
    rt._seed_state_flags()
    feed(rt, states, clock, 60, 10, flow=0.7, supply=30, ret=25)
    before = rt.state.lifetime.calc_heat
    feed(rt, states, clock, 30, 10, supply=150)
    states.set("binary_sensor.defrost", "on")
    event = types.SimpleNamespace(
        data={"entity_id": "binary_sensor.defrost", "new_state": states.get("binary_sensor.defrost")}
    )
    asyncio.run(rt._handle_state_changed(event))
    feed(rt, states, clock, 11, 10, supply=30)
    assert rt.state.lifetime.calc_heat == before
    assert rt.calc_diagnostics()["gaps"]["bridge_count"] == 0


def test_bridge_off_keeps_old_behaviour(rt_module):
    rt, states, clock = make_runtime(rt_module, "calculated", {rt_module[1].CONF_MAX_BRIDGE: 0})
    feed(rt, states, clock, 60, 10, flow=0.7, supply=30, ret=25)
    before = rt.state.lifetime.calc_heat
    feed(rt, states, clock, 30, 10, supply=150)
    feed(rt, states, clock, 11, 10, supply=30)
    assert rt.state.lifetime.calc_heat == before


def test_unavailable_input_breaks_chain(rt_module):
    rt, states, clock = make_runtime(rt_module, "calculated")
    feed(rt, states, clock, 30, 10, flow=0.7, supply=30, ret=25)
    states.set("sensor.supply", "unavailable")
    clock.advance(10)
    rt._on_calc_input("sensor.supply", states.get("sensor.supply"), clock.now())
    assert rt.state.sample_stats.rejected.get("missing_input") == 1
    assert rt.state.calc_power_kw is None
    diag = rt.calc_diagnostics()
    assert diag["input_issues"]["supply"] == "missing"
    assert diag["health"] == "error"


def test_stale_input_detected_from_last_reported(rt_module):
    rt, states, clock = make_runtime(rt_module, "calculated")
    feed(rt, states, clock, 30, 10, flow=0.7, supply=30, ret=25)
    clock.advance(1200)  # nothing reported for 20 min
    asyncio.run(rt._async_calc_tick(clock.now()))
    assert rt.state.calc_status == "stale_input"
    assert rt.calc_diagnostics()["input_issues"]


def test_constant_inputs_keep_integrating_via_tick(rt_module):
    rt, states, clock = make_runtime(rt_module, "calculated")
    feed(rt, states, clock, 30, 10, flow=0.7, supply=30, ret=25)
    start = rt.state.lifetime.calc_heat
    for _ in range(10):  # 5 minutes with unchanged values, but re-reported
        clock.advance(30)
        states.set("sensor.flow", 0.7)
        states.set("sensor.supply", 30)
        states.set("sensor.return", 25)
        asyncio.run(rt._async_calc_tick(clock.now()))
    gained = rt.state.lifetime.calc_heat - start
    assert gained == pytest.approx(0.7 * 1.163 * 5 * 300 / 3600, rel=0.05)


def test_meter_mode_unchanged_and_meter_minus_defrost(rt_module):
    runtime, const, clock0 = rt_module
    rt, states, clock = make_runtime(rt_module, "meter")
    event = types.SimpleNamespace(data={"entity_id": "sensor.thermal", "new_state": None})

    async def meter_step(value):
        states.set("sensor.thermal", value)
        event.data["new_state"] = states.get("sensor.thermal")
        await rt._async_state_changed(event)

    clock.advance(3600)
    asyncio.run(meter_step(101))
    assert rt.state.lifetime.thermal == pytest.approx(1.0)
    assert rt.state.lifetime.eff == pytest.approx(1.0)

    rt2, states2, clock2 = make_runtime(rt_module, "meter_minus_defrost")
    feed(rt2, states2, clock2, 120, 10, flow=0.7, supply=14, ret=22)
    loss = rt2.state.lifetime.calc_loss
    assert loss > 0 and rt2.state.lifetime.eff == pytest.approx(-loss)


def test_implausible_meter_jump_is_rejected(rt_module):
    rt, states, clock = make_runtime(rt_module, "meter")
    event = types.SimpleNamespace(data={"entity_id": "sensor.thermal", "new_state": None})
    clock.advance(60)
    states.set("sensor.thermal", 755_697_303)
    event.data["new_state"] = states.get("sensor.thermal")
    asyncio.run(rt._async_state_changed(event))
    assert rt.state.rejected_thermal_count == 1
    assert rt.state.rejected_thermal_last["reason"] == "excessive_energy_delta"
    assert rt.state.increment_stats.rejected == {"excessive_energy_delta": 1}
    assert rt.state.lifetime.thermal == 0.0


def test_snapshot_roundtrip_keeps_new_fields(rt_module):
    rt, states, clock = make_runtime(rt_module, "calculated")
    feed(rt, states, clock, 300, 10, flow=0.7, supply=30, ret=25)
    feed(rt, states, clock, 120, 10, supply=14, ret=22)
    feed(rt, states, clock, 30, 10, supply=150)
    snap = rt.snapshot()

    rt2, _, _ = make_runtime(rt_module, "calculated")
    rt2._restore(snap)
    a, b = rt.state.lifetime, rt2.state.lifetime
    for field in ("calc_heat", "calc_loss", "eff", "eff_dhw", "net_dhw"):
        assert getattr(b, field) == pytest.approx(getattr(a, field))
    assert rt2._defrost.count == rt._defrost.count == 1
    assert rt2.state.sample_stats.rejected == rt.state.sample_stats.rejected
    assert rt2.state.sample_stats.accepted == rt.state.sample_stats.accepted


def test_old_storage_is_migrated_with_eff_equal_to_thermal(rt_module):
    rt, states, clock = make_runtime(rt_module, "meter")
    old = {
        "lifetime": {"thermal": 1180.0, "electrical": 337.92, "aux": 88.63,
                     "net_electrical_accum": 249.29, "start": "2026-08-13T13:34:32+02:00"},
        "daily": {"thermal": 33.0, "electrical": 8.66, "aux": 1.32, "net_electrical_accum": 7.34},
        "previous_day": {"thermal": 40.0, "electrical": 10.0, "aux": 2.0, "net_electrical_accum": 8.0},
    }
    rt._restore(old)
    assert rt.state.lifetime.eff == 1180.0
    assert rt.state.lifetime.az == pytest.approx(1180.0 / 249.29)
    assert rt.state.lifetime.cop_gross == pytest.approx(1180.0 / 337.92)
    prev = rt.previous_bucket("daily")
    assert prev.eff == 40.0 and prev.az == pytest.approx(5.0)
    assert rt.state.sample_stats.accepted == 0  # no calc block in old storage


def test_dhw_split(rt_module):
    rt, states, clock = make_runtime(
        rt_module, "calculated", {"dhw_active": "binary_sensor.dhw"}
    )
    states.set("binary_sensor.dhw", "on")
    feed(rt, states, clock, 300, 10, flow=0.7, supply=45, ret=40)
    life = rt.state.lifetime
    assert life.eff_dhw == pytest.approx(life.eff) and life.eff > 0
    states.set("binary_sensor.dhw", "off")
    before = life.eff_dhw
    feed(rt, states, clock, 300, 10, supply=30, ret=25)
    assert life.eff_dhw == pytest.approx(before)
    assert life.eff > before


def test_calc_disabled_without_inputs(rt_module):
    runtime, const, clock = rt_module
    rt, states, clock = make_runtime(rt_module, "calculated", {const.CONF_FLOW: None})
    rt.data = {k: v for k, v in rt.data.items() if v is not None}
    rt._calc_roles = rt._build_calc_roles()
    assert not rt.calc_enabled
    assert rt.thermal_mode == "meter"  # falls back safely
    assert rt.calc_diagnostics()["health"] == "inactive"


def test_diagnostics_contain_versions_and_config(rt_module):
    rt, _states, _clock = make_runtime(rt_module)
    diag = rt.calc_diagnostics()
    assert diag["integration_version"] not in ("", "unknown")
    assert diag["ha_version"] == "2026.11.0"
    assert diag["config"]["defrost"]["delta_t_k"] == 0.5
    assert "entities" in diag["config"] and "limits" in diag["config"]


def test_entity_summary_is_small_and_rounded(rt_module):
    import json

    rt, _states, _clock = make_runtime(rt_module)
    summary = rt.calc_summary()
    assert set(summary) == {
        "integration_version",
        "warnings",
        "info",
        "impact_kwh",
        "mismatch_pct_30d",
        "missing_inputs_24h",
        "reject_pct_24h",
    }
    # Recorder / InfluxDB: the attribute payload stays small.
    assert len(json.dumps(summary)) < 1000
    assert "config" not in summary and "samples" not in summary


# --- Counter glitches, replacements, periods (v0.3.0) -----------------------

def make_meter_runtime(rt_module, extra=None):
    """Runtime without the self-calculation (pure meter mode)."""
    _runtime, const, _clock = rt_module
    data = {const.CONF_FLOW: None, const.CONF_SUPPLY_TEMP: None, const.CONF_RETURN_TEMP: None}
    data.update(extra or {})
    rt, states, clock = make_runtime(rt_module, "meter", data)
    assert not rt.calc_enabled
    return rt, states, clock


def send(rt, states, clock, entity_id, value, seconds=60, unit=None):
    clock.advance(seconds)
    states.set(entity_id, value)
    if unit is not None:
        states.get(entity_id).attributes["unit_of_measurement"] = unit
    event = types.SimpleNamespace(data={"entity_id": entity_id, "new_state": states.get(entity_id)})
    asyncio.run(rt._async_state_changed(event))


def test_electrical_glitch_to_zero_is_not_booked(rt_module):
    rt, states, clock = make_meter_runtime(rt_module)
    send(rt, states, clock, "sensor.elec", 50.2)
    assert rt.state.lifetime.electrical == pytest.approx(0.2)
    send(rt, states, clock, "sensor.elec", 0)  # device restart reports 0
    send(rt, states, clock, "sensor.elec", 50.3)
    # Before v0.3.0 the second step booked the whole 50.3 kWh.
    assert rt.state.lifetime.electrical == pytest.approx(0.3)
    assert rt.state.rejected_electrical_count == 1
    assert rt.state.rejected_electrical_last["reason"] == "counter_decrease"
    assert rt._guards["electrical_energy"].pending is None


def test_electrical_spike_is_rejected(rt_module):
    rt, states, clock = make_meter_runtime(rt_module)
    send(rt, states, clock, "sensor.elec", 5000)
    assert rt.state.lifetime.electrical == 0.0
    assert rt.state.rejected_electrical_last["reason"] == "excessive_energy_delta"
    send(rt, states, clock, "sensor.elec", 50.4)
    assert rt.state.lifetime.electrical == pytest.approx(0.4)


def test_thermal_meter_replacement_is_confirmed_by_timer(rt_module):
    rt, states, clock = make_meter_runtime(rt_module)
    send(rt, states, clock, "sensor.thermal", 101)
    assert rt.state.lifetime.thermal == pytest.approx(1)
    send(rt, states, clock, "sensor.thermal", 2)  # new meter
    assert rt.state.lifetime.thermal == pytest.approx(1)
    assert rt.state.quality != "invalid"  # within the grace time
    clock.advance(400)  # beyond QUALITY_GRACE_S (300 s)
    asyncio.run(rt._async_periodic(clock.now()))
    assert rt.state.quality == "invalid"
    send(rt, states, clock, "sensor.thermal", 3, seconds=1800)
    # The meter then stands still (no events); the periodic timer confirms.
    clock.advance(1900)
    asyncio.run(rt._async_periodic(clock.now()))
    assert rt.state.last_values["sensor.thermal"] == 3
    # Energy counted by the new meter while pending (2 -> 3) is booked.
    assert rt.state.lifetime.thermal == pytest.approx(2)
    assert "abc_counter_replaced_thermal_energy" in clock.issues
    assert rt.state.counter_replacements[-1]["old_kwh"] == 101
    send(rt, states, clock, "sensor.thermal", 4)
    assert rt.state.lifetime.thermal == pytest.approx(3)


def test_small_backward_step_is_flicker_not_candidate(rt_module):
    rt, states, clock = make_meter_runtime(rt_module)
    send(rt, states, clock, "sensor.thermal", 101)
    send(rt, states, clock, "sensor.thermal", 100.95)  # 0.05 back, 0.05 %: flicker
    assert rt.state.rejected_thermal_last["reason"] == "counter_decrease"
    assert rt._guards["thermal_energy"].pending is None
    assert rt.state.quality != "invalid"
    send(rt, states, clock, "sensor.thermal", 101)  # the meter reads the baseline again
    assert rt._guards["thermal_energy"].pending is None
    assert rt.state.quality != "invalid"


def test_spike_after_idle_waits_for_confirmation(rt_module):
    """After a long idle phase a +35 kWh spike passes the time-based filter."""
    rt, states, clock = make_meter_runtime(rt_module)
    send(rt, states, clock, "sensor.thermal", 101)
    booked = rt.state.lifetime.thermal
    send(rt, states, clock, "sensor.thermal", 136, seconds=3 * 3600)  # spike after idle
    assert rt.state.lifetime.thermal == pytest.approx(booked)  # held, not booked
    assert rt._guards["thermal_energy"].jump["value"] == 136
    send(rt, states, clock, "sensor.thermal", 101.1, seconds=600)  # falls back
    assert rt.state.lifetime.thermal == pytest.approx(booked + 0.1)
    assert rt.state.rejected_thermal_last["reason"] == "jump_not_confirmed"
    assert rt._guards["thermal_energy"].jump is None
    assert rt._guards["thermal_energy"].pending is None
    clock.advance(3700)
    asyncio.run(rt._async_periodic(clock.now()))
    assert "abc_counter_replaced_thermal_energy" not in clock.issues


def test_real_large_step_is_booked_once_confirmed(rt_module):
    rt, states, clock = make_meter_runtime(rt_module)
    send(rt, states, clock, "sensor.thermal", 101)
    booked = rt.state.lifetime.thermal
    send(rt, states, clock, "sensor.thermal", 121, seconds=2 * 3600)  # after a dropout
    assert rt.state.lifetime.thermal == pytest.approx(booked)
    send(rt, states, clock, "sensor.thermal", 122)  # stays up: real
    assert rt.state.lifetime.thermal == pytest.approx(booked + 21)
    assert rt._guards["thermal_energy"].jump is None


def test_low_glitch_then_flicker_is_no_replacement(rt_module):
    rt, states, clock = make_meter_runtime(rt_module)
    send(rt, states, clock, "sensor.thermal", 101)
    send(rt, states, clock, "sensor.thermal", 50)  # garbage low: candidate
    assert rt._guards["thermal_energy"].pending is not None
    send(rt, states, clock, "sensor.thermal", 100.95)  # back in the flicker band
    assert rt._guards["thermal_energy"].pending is None
    clock.advance(3700)
    asyncio.run(rt._async_periodic(clock.now()))
    assert rt.state.last_values["sensor.thermal"] == 101
    assert "abc_counter_replaced_thermal_energy" not in clock.issues


def test_periodic_does_not_confirm_flicker(rt_module):
    rt, states, clock = make_meter_runtime(rt_module)
    send(rt, states, clock, "sensor.thermal", 101)
    send(rt, states, clock, "sensor.thermal", 50)  # candidate
    states.set("sensor.thermal", 100.95)  # current state flickers, no event handled
    clock.advance(3700)
    asyncio.run(rt._async_periodic(clock.now()))
    assert rt.state.last_values["sensor.thermal"] == 101
    assert rt._guards["thermal_energy"].pending is None


def test_meter_plausibility(rt_module):
    rt, states, clock = make_meter_runtime(rt_module)
    send(rt, states, clock, "sensor.thermal", 101)
    assert rt.meter_diagnostics()["health"] == "ok"
    for value in (5000, 6000, 7000):  # three rejected spikes
        send(rt, states, clock, "sensor.thermal", value)
    diag = rt.meter_diagnostics()
    assert diag["health"] == "warning"
    assert diag["rejects_24h"] == 3
    assert "rejects_24h:3" in diag["warnings"]
    send(rt, states, clock, "sensor.thermal", "unavailable")
    clock.advance(400)
    asyncio.run(rt._async_periodic(clock.now()))
    assert rt.meter_diagnostics()["health"] == "error"
    assert "unavailable" in rt.meter_diagnostics()["warnings"]


def test_long_dropout_replacement_is_reverted(rt_module):
    rt, states, clock = make_meter_runtime(rt_module)
    send(rt, states, clock, "sensor.elec", 0)
    clock.advance(3700)
    asyncio.run(rt._async_periodic(clock.now()))
    assert rt.state.last_values["sensor.elec"] == 0  # accepted as replacement
    send(rt, states, clock, "sensor.elec", 50.5)  # the old counter is back
    assert rt.state.lifetime.electrical == 0.0  # nothing booked for the jump
    assert rt.state.last_values["sensor.elec"] == 50.5
    assert "abc_counter_replaced_electrical_energy" not in clock.issues
    send(rt, states, clock, "sensor.elec", 50.7)
    assert rt.state.lifetime.electrical == pytest.approx(0.2)


def test_guards_survive_restart(rt_module):
    rt, states, clock = make_meter_runtime(rt_module)
    send(rt, states, clock, "sensor.thermal", 5)
    snap = rt.snapshot()
    rt2, _, _ = make_meter_runtime(rt_module)
    rt2._restore(snap)
    assert rt2._guards["thermal_energy"].pending["first"] == 5


def test_unit_mismatch_is_not_booked(rt_module):
    rt, states, clock = make_meter_runtime(rt_module)
    send(rt, states, clock, "sensor.elec", 50_400, unit="Wh")
    assert rt.state.lifetime.electrical == 0.0
    assert "abc_unit_mismatch_electrical_energy" in clock.issues
    assert rt.state.quality == "invalid"
    send(rt, states, clock, "sensor.elec", 50.4, unit="kWh")
    assert rt.state.lifetime.electrical == pytest.approx(0.4)
    assert "abc_unit_mismatch_electrical_energy" not in clock.issues


def test_midnight_rolls_periods_without_input(rt_module):
    rt, states, clock = make_meter_runtime(rt_module)
    send(rt, states, clock, "sensor.thermal", 102, seconds=600)
    assert rt.state.daily.thermal == pytest.approx(2)
    clock.current = clock.current.replace(hour=0, minute=0, second=0) + timedelta(days=1)
    asyncio.run(rt._async_midnight(clock.now()))
    assert rt.state.daily.thermal == 0.0
    assert rt.state.daily.start.startswith(clock.now().date().isoformat())
    assert rt.state.previous_day["thermal"] == pytest.approx(2)


def test_yearly_bucket_keeps_running_and_rolls(rt_module):
    rt, states, clock = make_meter_runtime(rt_module)
    send(rt, states, clock, "sensor.thermal", 110, seconds=3600)
    send(rt, states, clock, "sensor.thermal", 110.5)  # confirms the large step
    send(rt, states, clock, "sensor.elec", 52)
    assert rt.state.yearly.thermal == pytest.approx(10.5)
    assert rt.state.yearly.net_electrical == pytest.approx(2)
    clock.current = clock.current.replace(year=clock.current.year + 1, month=1, day=1, hour=0, minute=0)
    asyncio.run(rt._async_midnight(clock.now()))
    assert rt.state.yearly.thermal == 0.0
    # Re-arming the backfill on a year change made the next restart back-fill
    # the new year from last year's start date.
    assert rt.state.history_backfill_attempted is True


def test_short_dropout_keeps_quality(rt_module):
    rt, states, clock = make_meter_runtime(rt_module)
    send(rt, states, clock, "sensor.thermal", 101)
    send(rt, states, clock, "sensor.elec", 51)
    assert rt.state.quality == "ok"
    send(rt, states, clock, "sensor.elec", "unavailable", seconds=10)
    assert rt.state.quality == "ok"
    clock.advance(400)
    asyncio.run(rt._async_periodic(clock.now()))
    assert rt.state.quality == "invalid"


def test_calc_start_is_recorded_per_bucket(rt_module):
    rt, states, clock = make_runtime(rt_module, "meter")
    setup_time = clock.now()
    assert rt.state.lifetime.calc_start is None
    feed(rt, states, clock, 120, 10, flow=0.7, supply=30, ret=25)
    life, daily = rt.state.lifetime, rt.state.daily
    assert life.calc_start is not None and not life.calc_start_estimated
    assert datetime.fromisoformat(life.calc_start) > setup_time
    # The calculation started part-way through the day, together with the lifetime bucket.
    assert daily.calc_start == life.calc_start
    assert life.thermal_since_calc_start == pytest.approx(0.0)
    rt._apply_delta("thermal", 2.0, clock.now())
    assert life.thermal_since_calc_start == pytest.approx(2.0)

    # A day that begins while the calculation runs starts together with it.
    clock.current = clock.current.replace(hour=0, minute=0, second=0) + timedelta(days=1)
    asyncio.run(rt._async_midnight(clock.now()))
    feed(rt, states, clock, 60, 10, flow=0.7, supply=30, ret=25)
    assert rt.state.daily.calc_start == rt.state.daily.start
    assert rt.state.daily.thermal_at_calc_start == 0.0
    assert rt.state.lifetime.calc_start == life.calc_start


def test_calc_start_survives_snapshot(rt_module):
    rt, states, clock = make_runtime(rt_module, "meter")
    feed(rt, states, clock, 120, 10, flow=0.7, supply=30, ret=25)
    snap = rt.snapshot()
    rt2, _, _ = make_runtime(rt_module, "meter")
    rt2._restore(snap)
    rt2._estimate_legacy_calc_start()
    a, b = rt.state.lifetime, rt2.state.lifetime
    assert b.calc_start == a.calc_start
    assert b.thermal_at_calc_start == a.thermal_at_calc_start
    assert b.calc_start_estimated is False


def _legacy_storage():
    return {
        "lifetime": {"thermal": 2405.0, "electrical": 520.0, "calc_heat": 1223.0,
                     "start": "2026-08-13T13:34:32+02:00"},
        "yearly": {"thermal": 2466.0, "electrical": 532.0, "calc_heat": 1223.0,
                   "start": "2026-08-01T00:00:00+02:00"},
        "daily": {"thermal": 18.0, "electrical": 3.8, "calc_heat": 17.9,
                  "start": "2026-11-20T00:00:00+01:00"},
        "monthly": {"thermal": 300.0, "electrical": 70.0, "start": "2026-11-01T00:00:00+01:00"},
    }


def test_legacy_calc_start_estimated_from_entity_registry(rt_module, monkeypatch):
    created = datetime(2026, 11, 15, 19, 52, 24, tzinfo=timezone.utc)
    registry = types.SimpleNamespace(
        async_get_entity_id=lambda domain, platform, unique_id: (
            "sensor.wp_hp_calc_thermal_energy" if unique_id == "abc_calc_thermal_energy" else None
        ),
        async_get=lambda entity_id: types.SimpleNamespace(created_at=created),
    )
    er = types.ModuleType("homeassistant.helpers.entity_registry")
    er.async_get = lambda hass: registry
    monkeypatch.setitem(sys.modules, "homeassistant.helpers.entity_registry", er)
    monkeypatch.setattr(sys.modules["homeassistant.helpers"], "entity_registry", er, raising=False)

    rt, _, _ = make_runtime(rt_module, "meter")
    rt._restore(_legacy_storage())
    rt._estimate_legacy_calc_start()
    life, yearly, daily, monthly = (rt.state.lifetime, rt.state.yearly, rt.state.daily, rt.state.monthly)
    # Created after the bucket began: the calculation started part-way, meter share unknown.
    for bucket in (life, yearly):
        assert datetime.fromisoformat(bucket.calc_start) == created
        assert bucket.calc_start_estimated is True
        assert bucket.thermal_since_calc_start is None
    # Created before the bucket began: the calculation covers the whole bucket.
    assert daily.calc_start == daily.start
    assert daily.thermal_since_calc_start == pytest.approx(18.0)
    # No calculated energy yet: the start is set by the first booking instead.
    assert monthly.calc_start is None and monthly.calc_start_estimated is False


def test_legacy_calc_start_without_registry_falls_back_to_bucket_start(rt_module):
    rt, _, _ = make_runtime(rt_module, "meter")
    rt._restore(_legacy_storage())
    rt._estimate_legacy_calc_start()
    yearly = rt.state.yearly
    assert yearly.calc_start == yearly.start
    assert yearly.calc_start_estimated is True
    assert yearly.thermal_since_calc_start is None


def _fire(rt, states, clock, entity_id, value):
    states.set(entity_id, value)
    event = types.SimpleNamespace(data={"entity_id": entity_id, "new_state": states.get(entity_id)})
    asyncio.run(rt._async_state_changed(event))


def test_heat_per_run(rt_module):
    _, const, _ = rt_module
    rt, states, clock = make_runtime(
        rt_module, "meter", {const.CONF_COMPRESSOR_ACTIVE: "binary_sensor.compressor"}
    )
    comp = "binary_sensor.compressor"
    _fire(rt, states, clock, comp, "off")
    _fire(rt, states, clock, comp, "on")
    assert rt.runs.active is not None and rt.runs.active["meter"] == 100.0
    clock.advance(600)
    _fire(rt, states, clock, "sensor.thermal", 101)
    clock.advance(600)
    _fire(rt, states, clock, "sensor.thermal", 102)
    _fire(rt, states, clock, comp, "unavailable")  # dropout: run continues
    assert rt.runs.active is not None
    _fire(rt, states, clock, comp, "off")
    flush(rt, clock)
    assert rt.runs.last["heat_kwh"] == 2.0
    assert rt.runs.last["duration_min"] == 20.0
    # Too short: discarded.
    _fire(rt, states, clock, comp, "on")
    clock.advance(60)
    _fire(rt, states, clock, comp, "off")
    flush(rt, clock)
    assert len(rt.runs.runs) == 1 and rt.runs.discarded == 1
    # The list survives a restart.
    saved = rt.snapshot()
    rt2, _, _ = make_runtime(rt_module, "meter", {const.CONF_COMPRESSOR_ACTIVE: comp})
    rt2._restore(saved)
    assert rt2.runs.runs == rt.runs.runs


def test_run_open_at_restart_continues_or_is_dropped(rt_module):
    _, const, _ = rt_module
    comp = "binary_sensor.compressor"
    rt, states, clock = make_runtime(rt_module, "calculated", {const.CONF_COMPRESSOR_ACTIVE: comp})
    _fire(rt, states, clock, comp, "off")
    _fire(rt, states, clock, comp, "on")
    feed(rt, states, clock, 600, 10, flow=0.7, supply=30, ret=25)
    saved = rt.snapshot()
    assert saved["runs"]["active"]["calc"] is not None

    # Restart while still running: the run is not valid across a restart, so it
    # is dropped and counted; a later start opens a new run.
    rt2, states2, clock2 = make_runtime(rt_module, "calculated", {const.CONF_COMPRESSOR_ACTIVE: comp})
    rt2.runs.restore(saved["runs"])
    states2.set(comp, "on")
    rt2._seed_compressor()
    assert rt2.runs.active is None and rt2.runs.discarded == 1
    clock2.advance(600)
    _fire(rt2, states2, clock2, comp, "off")
    _fire(rt2, states2, clock2, comp, "on")
    clock2.advance(600)
    _fire(rt2, states2, clock2, comp, "off")
    flush(rt2, clock2)
    assert rt2.runs.last is not None and rt2.runs.last["duration_min"] == 10.0

    # Restart after the compressor stopped: the end time is unknown, drop it.
    rt3, states3, _ = make_runtime(rt_module, "calculated", {const.CONF_COMPRESSOR_ACTIVE: comp})
    rt3.runs.restore(saved["runs"])
    states3.set(comp, "off")
    rt3._seed_compressor()
    assert rt3.runs.active is None and rt3.runs.discarded == 1


def test_heat_per_run_from_heating_source(rt_module):
    """Run source heating: only the floor heating flag starts and ends a run."""
    _, const, _ = rt_module
    heat, comp = "binary_sensor.heating", "binary_sensor.compressor"
    rt, states, clock = make_runtime(
        rt_module, "meter",
        {const.CONF_RUN_SOURCE: "heating", const.CONF_HEATING_ACTIVE: heat, const.CONF_COMPRESSOR_ACTIVE: comp},
    )
    assert rt.run_source == "heating" and rt.run_tracking_enabled
    _fire(rt, states, clock, heat, "off")
    _fire(rt, states, clock, comp, "off")
    _fire(rt, states, clock, heat, "on")
    assert rt.runs.active is not None and rt.runs.active["meter"] == 100.0
    clock.advance(300)
    # The compressor starts in the middle of a heating run: the run goes on.
    _fire(rt, states, clock, comp, "on")
    clock.advance(300)
    _fire(rt, states, clock, "sensor.thermal", 101.5)
    _fire(rt, states, clock, comp, "off")
    assert rt.runs.active is not None
    clock.advance(300)
    _fire(rt, states, clock, heat, "off")
    flush(rt, clock)
    assert rt.runs.last["duration_min"] == 15.0
    assert rt.runs.last["heat_kwh"] == 1.5
    # Hot water alone does not count as a heating run.
    dhw = "binary_sensor.dhw"
    rt.data[const.CONF_DHW_ACTIVE] = dhw
    _fire(rt, states, clock, dhw, "on")
    assert rt.runs.active is None and len(rt.runs.runs) == 1


def test_run_source_does_not_change_cop_or_daily_values(rt_module):
    """Only the run list depends on the run source; all other values stay equal."""
    _, const, clock = rt_module
    heat, comp = "binary_sensor.heating", "binary_sensor.compressor"
    start_time = clock.current

    def run_sequence(extra):
        clock.current = start_time  # identical clock for both runs
        rt, states, clock_rt = make_runtime(
            rt_module, "calculated",
            {const.CONF_HEATING_ACTIVE: heat, const.CONF_COMPRESSOR_ACTIVE: comp, **extra},
        )
        _fire(rt, states, clock_rt, heat, "off")
        _fire(rt, states, clock_rt, comp, "off")
        _fire(rt, states, clock_rt, heat, "on")
        feed(rt, states, clock_rt, 600, 10, flow=0.7, supply=30, ret=25)
        _fire(rt, states, clock_rt, comp, "on")
        feed(rt, states, clock_rt, 600, 10, flow=0.7, supply=30, ret=25)
        _fire(rt, states, clock_rt, comp, "off")
        feed(rt, states, clock_rt, 600, 10, flow=0.7, supply=30, ret=25)
        _fire(rt, states, clock_rt, heat, "off")
        flush(rt, clock_rt)
        snap = rt.snapshot()
        snap.pop("runs")
        return rt, snap

    rt_comp, snap_comp = run_sequence({})
    rt_heat, snap_heat = run_sequence({const.CONF_RUN_SOURCE: "heating"})
    assert snap_heat == snap_comp
    assert rt_comp.run_source == "compressor" and rt_heat.run_source == "heating"
    # The lists differ: the compressor run ends with the compressor, the heating run with the heating flag.
    # feed(600 s) advances 11 s per step: 660 s per call.
    assert rt_comp.runs.last["duration_min"] == 11.0
    assert rt_heat.runs.last["duration_min"] == 33.0


def test_run_source_defaults_to_compressor(rt_module):
    _, const, _ = rt_module
    rt, _, _ = make_runtime(
        rt_module, "meter",
        {const.CONF_HEATING_ACTIVE: "binary_sensor.heating", const.CONF_COMPRESSOR_ACTIVE: "binary_sensor.compressor"},
    )
    assert rt.run_source == "compressor"
    assert rt._run_sources() == ["binary_sensor.compressor"]


def test_compressor_flag_shared_with_heating_flag(rt_module):
    _, const, _ = rt_module
    flag = "binary_sensor.heating"
    rt, states, clock = make_runtime(
        rt_module, "meter", {const.CONF_COMPRESSOR_ACTIVE: flag, const.CONF_HEATING_ACTIVE: flag}
    )
    _fire(rt, states, clock, flag, "off")
    _fire(rt, states, clock, flag, "on")
    clock.advance(300)
    _fire(rt, states, clock, flag, "off")
    flush(rt, clock)
    assert rt.runs.last["duration_min"] == 5.0
    assert rt.run_source == "compressor"


def test_runs_from_heating_and_dhw_flags_without_compressor_input(rt_module):
    _, const, _ = rt_module
    heat, dhw = "binary_sensor.heating", "binary_sensor.dhw"
    rt, states, clock = make_runtime(
        rt_module, "meter", {const.CONF_HEATING_ACTIVE: heat, const.CONF_DHW_ACTIVE: dhw}
    )
    assert rt.run_tracking_enabled and rt.run_source == "heating_or_dhw"
    _fire(rt, states, clock, dhw, "off")
    _fire(rt, states, clock, heat, "off")
    _fire(rt, states, clock, heat, "on")
    assert rt.runs.active is not None
    clock.advance(600)
    # Heating -> hot water within one compressor run: both flags off for a moment.
    _fire(rt, states, clock, heat, "off")
    _fire(rt, states, clock, dhw, "on")
    flush(rt, clock)
    assert rt.runs.active is not None and rt.runs.runs == []
    clock.advance(600)
    _fire(rt, states, clock, "sensor.thermal", 103)
    _fire(rt, states, clock, dhw, "off")
    flush(rt, clock)
    assert rt.runs.last["heat_kwh"] == 3.0
    assert rt.runs.last["duration_min"] == 20.0


def test_no_run_tracking_without_flags(rt_module):
    rt, _, _ = make_runtime(rt_module, "meter")
    assert not rt.run_tracking_enabled


def _fire_at(rt, states, clock, entity_id, value, changed_at):
    """Like _fire, but the state changed at ``changed_at`` and arrives now."""
    states.set(entity_id, value)
    states.get(entity_id).last_changed = changed_at
    event = types.SimpleNamespace(data={"entity_id": entity_id, "new_state": states.get(entity_id)})
    asyncio.run(rt._async_state_changed(event))


def test_late_status_books_run_at_event_time(rt_module):
    """Late status changes book at their event time, not at arrival.

    Counter steps stay under the 12 kW limit (1 kWh per 10 minutes at most).
    """
    _, const, _ = rt_module
    comp = "binary_sensor.compressor"
    rt, states, clock = make_runtime(rt_module, "meter", {const.CONF_COMPRESSOR_ACTIVE: comp})
    _fire(rt, states, clock, comp, "off")
    _fire(rt, states, clock, "sensor.thermal", 100)  # 12:00
    clock.advance(600)
    _fire(rt, states, clock, "sensor.thermal", 101)  # 12:10

    # Run 1: started 12:08, the status arrives 12:10:40. Counter at 12:08 is 100.8.
    clock.advance(40)
    _fire_at(rt, states, clock, comp, "on", clock.now().replace(minute=8, second=0))
    assert rt.runs.active["start_ts"] == clock.now().replace(minute=8, second=0).timestamp()
    assert rt.runs.active["meter"] == pytest.approx(100.8)
    # Meter at 12:20 (102.5). Stop at 12:18, status arrives 12:20:30: the counter
    # at 12:18 is known from the 12:10 and 12:20 readings (102.2).
    clock.advance(560)
    _fire(rt, states, clock, "sensor.thermal", 102.5)  # 12:20:00
    clock.advance(30)
    _fire_at(rt, states, clock, comp, "off", clock.now().replace(minute=18, second=0))
    asyncio.run(clock.pending.pop(0)(clock.now()))  # confirmation timer
    assert len(rt.runs.runs) == 1
    assert rt.runs.last["duration_min"] == pytest.approx(10.0, abs=0.01)
    assert rt.runs.last["heat_kwh"] == pytest.approx(102.2 - 100.8, abs=0.01)

    # Run 2: stop at 12:40, status arrives 12:41; no meter report until 12:45,
    # so the stop waits. The last report before 12:40 is 102.5 (12:20), the next
    # is 103 (12:45): linear to 12:40 gives 102.9.
    clock.advance(570)  # 12:30
    _fire(rt, states, clock, comp, "on")
    clock.advance(600)  # 12:40
    clock.pending.clear()  # run 1 is booked: its leftover timers do nothing
    clock.advance(60)   # 12:41, status arrives
    _fire_at(rt, states, clock, comp, "off", clock.now().replace(minute=40, second=0))
    asyncio.run(clock.pending.pop(0)(clock.now()))  # confirmation timer
    assert len(rt.runs.runs) == 1 and rt._run_stop_pending is not None
    clock.advance(240)  # 12:45
    _fire(rt, states, clock, "sensor.thermal", 103)
    assert len(rt.runs.runs) == 2 and rt._run_stop_pending is None
    assert rt.runs.last["duration_min"] == pytest.approx(10.0, abs=0.01)
    assert rt.runs.last["heat_kwh"] == pytest.approx(102.9 - 102.5, abs=0.01)
