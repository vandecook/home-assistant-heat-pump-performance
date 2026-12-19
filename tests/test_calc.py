"""Tests for the pure calculation helpers (no Home Assistant needed)."""

import importlib.util
import pathlib
import sys

import pytest

_path = pathlib.Path(__file__).parent.parent / "custom_components" / "heat_pump_performance" / "calc.py"
_spec = importlib.util.spec_from_file_location("hpp_calc", _path)
calc = importlib.util.module_from_spec(_spec)
# dataclasses look the module up by name, so it must be registered first.
sys.modules["hpp_calc"] = calc
_spec.loader.exec_module(calc)


def test_power_heating():
    # 0.685 m3/h, 30 -> 25 degC => 0.685 * 1.163 * 5
    assert calc.thermal_power_kw(0.685, 30, 25) == pytest.approx(3.983, abs=1e-3)


def test_power_negative_during_defrost():
    assert calc.thermal_power_kw(0.685, 14, 22) < 0


def test_power_idle_flow_is_zero():
    assert calc.thermal_power_kw(0.0, 56, 23) == 0.0


def test_power_rejects_glitches():
    assert calc.thermal_power_kw(0.7, 150, 25) is None
    assert calc.thermal_power_kw(0.7, 60, 10, max_abs_delta_t=25) is None
    assert calc.thermal_power_kw(None, 30, 25) is None


def test_flow_units():
    assert calc.flow_to_m3h(10, "l/min") == pytest.approx(0.6)
    assert calc.flow_to_m3h(685, "l/h") == pytest.approx(0.685)


def test_split_trapezoid_positive_only():
    heat, loss = calc.split_trapezoid(2.0, 4.0, 1.0)
    assert heat == pytest.approx(3.0) and loss == 0.0


def test_split_trapezoid_negative_only():
    heat, loss = calc.split_trapezoid(-2.0, -4.0, 1.0)
    assert heat == 0.0 and loss == pytest.approx(3.0)


def test_split_trapezoid_zero_crossing_symmetric():
    heat, loss = calc.split_trapezoid(2.0, -2.0, 1.0)
    assert heat == pytest.approx(0.5) and loss == pytest.approx(0.5)
    heat, loss = calc.split_trapezoid(-2.0, 2.0, 1.0)
    assert heat == pytest.approx(0.5) and loss == pytest.approx(0.5)


def test_integrator_books_and_skips_gaps():
    integ = calc.ThermalIntegrator(max_gap_s=300, max_bridge_s=0)
    assert integ.step(0, 3.6) == (0.0, 0.0)  # first sample books nothing
    heat, loss = integ.step(3600 / 10, 3.6)  # 6 min > max gap -> skipped
    assert (heat, loss) == (0.0, 0.0)
    assert integ.gap_seconds_total == pytest.approx(360)
    heat, loss = integ.step(360 + 100, 3.6)  # 100 s at 3.6 kW = 0.1 kWh
    assert heat == pytest.approx(0.1) and loss == 0.0


def test_integrator_invalid_sample_breaks_chain_without_bridge():
    integ = calc.ThermalIntegrator(max_bridge_s=0)
    integ.step(0, 2.0)
    assert integ.step(10, None) == (0.0, 0.0)
    assert integ.step(20, 2.0) == (0.0, 0.0)  # bridging off
    assert integ.gap_seconds_total == pytest.approx(20)


def test_integrator_bridges_rejected_samples_linearly():
    integ = calc.ThermalIntegrator(max_gap_s=300, max_bridge_s=900)
    integ.step(0, 2.0)
    assert integ.step(30, None) == (0.0, 0.0)
    assert integ.step(60, None) == (0.0, 0.0)
    heat, loss = integ.step(360, 4.0)  # 6 min ramp 2 -> 4 kW = 0.3 kWh
    assert heat == pytest.approx(0.3) and loss == 0.0
    assert integ.bridge_count == 1
    assert integ.bridged_seconds_total == pytest.approx(360)
    assert integ.bridged_kwh_total == pytest.approx(0.3)
    assert integ.gap_seconds_total == 0.0
    # The chain continues normally from the new anchor.
    heat, _ = integ.step(390, 4.0)
    assert heat == pytest.approx(4.0 * 30 / 3600)
    assert integ.bridge_count == 1


def test_integrator_bridges_long_gap_without_rejects():
    integ = calc.ThermalIntegrator(max_gap_s=300, max_bridge_s=900)
    integ.step(0, 3.6)
    heat, _ = integ.step(600, 3.6)  # 10 min > max gap, <= bridge
    assert heat == pytest.approx(0.6)
    assert integ.bridge_count == 1 and integ.last_gap_ts == 600


def test_integrator_does_not_bridge_beyond_limit():
    integ = calc.ThermalIntegrator(max_gap_s=300, max_bridge_s=900)
    integ.step(0, 2.0)
    integ.step(30, None)
    assert integ.step(901, 2.0) == (0.0, 0.0)
    assert integ.gap_seconds_total == pytest.approx(901)
    assert integ.bridge_count == 0


def test_integrator_does_not_bridge_across_state_change():
    integ = calc.ThermalIntegrator(max_gap_s=300, max_bridge_s=900)
    integ.step(0, 5.0)
    integ.step(30, None)
    integ.state_changed()  # e.g. compressor stopped during the dropout
    assert integ.step(120, 0.5) == (0.0, 0.0)
    assert integ.bridge_count == 0
    # A state change without rejected samples does not break the chain.
    integ.state_changed()
    heat, _ = integ.step(150, 0.5)
    assert heat == pytest.approx(0.5 * 30 / 3600)


def test_integrator_bridge_splits_defrost_zero_crossing():
    integ = calc.ThermalIntegrator(max_gap_s=300, max_bridge_s=900)
    integ.step(0, 2.0)
    integ.step(60, None)
    heat, loss = integ.step(3600 / 10, -2.0)  # 6 min ramp +2 -> -2 kW
    assert heat == pytest.approx(0.05) and loss == pytest.approx(0.05)
    assert integ.bridged_kwh_total == pytest.approx(0.1)


def test_integrator_rejected_sample_before_first_anchor():
    integ = calc.ThermalIntegrator()
    assert integ.step(0, None) == (0.0, 0.0)
    assert integ.step(30, 2.0) == (0.0, 0.0)  # first valid sample: anchor only
    assert integ.bridge_count == 0


def test_defrost_detector_counts_sustained_negative_only():
    det = calc.DefrostDetector(threshold_k=0.5, min_duration_s=20)
    assert not det.update(0, -1.0)
    assert not det.update(10, -1.0)
    assert det.update(25, -1.0)  # confirmed after 20+ s
    assert det.active and det.count == 1
    det.update(40, 1.0)  # back to heating
    assert not det.active and det.duration_s_total == pytest.approx(40 - 0)
    # short dip: no cycle
    det.update(100, -1.0)
    det.update(105, 1.0)
    assert det.count == 1


def test_sample_status_codes():
    ev = calc.evaluate_thermal_sample
    lim = calc.SampleLimits(max_flow_m3h=3.0, max_power_kw=14.4)
    assert ev(0.7, 30, 25, lim) == (pytest.approx(4.07, abs=0.01), calc.STATUS_OK)
    assert ev(0.0, 56, 23, lim) == (0.0, calc.STATUS_IDLE)
    assert ev(None, 30, 25, lim) == (None, calc.STATUS_MISSING)
    assert ev(-0.1, 30, 25, lim) == (None, calc.STATUS_FLOW_NEGATIVE)
    assert ev(0.7, 150, 25, lim) == (None, calc.STATUS_TEMP_RANGE)
    assert ev(9.0, 30, 25, lim) == (None, calc.STATUS_FLOW_HIGH)
    assert ev(0.7, 60, 20, lim) == (None, calc.STATUS_DELTA_T)
    # 2.9 m3/h * 1.163 * 5 K = 16.9 kW > 14.4 kW limit
    assert ev(2.9, 30, 25, lim) == (None, calc.STATUS_POWER_HIGH)


def test_energy_increment_check():
    chk = calc.check_energy_increment
    assert chk(1.0, 0.01, 12.0, 1.2, 1.0)[0] == calc.STATUS_OK
    assert chk(-1.0, 0.1, 12.0, 1.2, 1.0)[0] == calc.STATUS_COUNTER_DECREASE
    status, allowed = chk(755_673_093.0, 0.5, 12.0, 1.2, 1.0)
    assert status == calc.STATUS_EXCESSIVE and allowed == pytest.approx(8.2)


def test_meter_against_calc():
    chk = calc.check_meter_against_calc
    # calc saw 0.2 kWh, meter jumps by 5 kWh -> mismatch
    assert chk(5.0, 0.2, 1.0, True)[0] == calc.STATUS_CALC_MISMATCH
    # normal 1 kWh quantisation step while calc saw 0.9 kWh
    assert chk(1.0, 0.9, 1.0, True)[0] == calc.STATUS_OK
    # no check when the calc window had gaps
    assert chk(5.0, 0.2, 1.0, False) == (calc.STATUS_OK, None)
    # allowance grows with the window, so the meter is accepted eventually
    assert chk(5.0, 4.0, 1.0, True)[0] == calc.STATUS_OK


def test_cross_checks():
    assert calc.meter_deviation_pct(100.0, 5.0) is None  # too little energy
    assert calc.meter_deviation_pct(110.0, 100.0) == pytest.approx(10.0)
    assert calc.defrost_share_pct(100.0, 6.0) == pytest.approx(6.0)
    assert calc.cop_status(10.0, 1.0) == "insufficient_data"
    assert calc.cop_status(50.0, 10.0) == calc.STATUS_OK
    assert calc.cop_status(100.0, 10.0) == "too_high"
    assert calc.cop_status(5.0, 10.0) == "too_low"


def test_stats_roundtrip_and_counting():
    stats = calc.PlausibilityStats()
    stats.record_ok(1.0)
    stats.record_reject(2.0, calc.STATUS_DELTA_T, {"delta_t": 33.0})
    stats.record_reject(3.0, calc.STATUS_DELTA_T)
    assert stats.rejected == {calc.STATUS_DELTA_T: 2}
    assert stats.consecutive_rejects == 2 and stats.rejected_total == 2
    stats.record_ok(4.0)
    assert stats.consecutive_rejects == 0
    again = calc.PlausibilityStats.from_dict(stats.to_dict())
    assert again.rejected == stats.rejected and again.accepted == 2
    assert calc.PlausibilityStats.from_dict(None).accepted == 0


def test_health_assessment():
    base = dict(
        consecutive_rejects=0,
        input_issues={},
        meter_deviation=None,
        defrost_share=None,
        cop_gross_status=None,
    )
    assert calc.assess_health(configured=False, **base) == ("inactive", [])
    assert calc.assess_health(configured=True, **base) == ("ok", [])
    state, warns = calc.assess_health(
        configured=True, **{**base, "input_issues": {"flow": "stale"}}
    )
    assert state == "warning" and warns == ["stale_input:flow"]
    state, _ = calc.assess_health(
        configured=True, **{**base, "input_issues": {"flow": "missing"}}
    )
    assert state == "error"
    state, _ = calc.assess_health(configured=True, **{**base, "consecutive_rejects": 25})
    assert state == "error"
    state, warns = calc.assess_health(
        configured=True, **{**base, "meter_deviation": 14.0, "defrost_share": 30.0, "cop_gross_status": "too_high"}
    )
    assert state == "warning" and len(warns) == 3


def test_missing_input_rate_counts_last_24_hours_only_and_stays_bounded():
    stats = calc.PlausibilityStats()
    stats.record_reject(3600 * 10, calc.STATUS_MISSING)
    stats.record_reject(3600 * 10 + 5, calc.STATUS_MISSING)
    stats.record_reject(3600 * 10 + 9, calc.STATUS_DELTA_T)  # not a missing input
    assert stats.missing_in_window(3600 * 20) == 2
    assert stats.missing_in_window(3600 * 40) == 0  # older than 24 hours
    # Old hours are pruned, so the dict does not grow with the runtime.
    stats.record_reject(3600 * 500, calc.STATUS_MISSING)
    assert set(stats.missing_by_hour) == {500}
    again = calc.PlausibilityStats.from_dict(stats.to_dict())
    assert again.missing_by_hour == {500: 1}


def test_integrator_remembers_gaps_for_cross_checks():
    integ = calc.ThermalIntegrator(max_gap_s=300)
    integ.step(0, 1.0)
    integ.step(10, 1.0)
    assert integ.last_gap_ts is None
    integ.step(20, None)  # rejected sample
    assert integ.last_gap_ts == 20
    integ2 = calc.ThermalIntegrator(max_gap_s=300)
    integ2.step(0, 1.0)
    integ2.step(1000, 1.0)  # long gap
    assert integ2.last_gap_ts == 1000


def test_reference_cop_interpolation_and_clamp():
    pts = calc.LWZ303_REFERENCE_COP
    assert calc.reference_cop(-7, pts) == pytest.approx(2.7)
    assert calc.reference_cop(2, pts) == pytest.approx(3.3)
    assert calc.reference_cop(-2.5, pts) == pytest.approx(3.0)
    assert calc.reference_cop(-20, pts) == pytest.approx(2.7)
    assert calc.reference_cop(10, pts) == pytest.approx(3.3)


# --- Defrost flag cross check -----------------------------------------------
def _tracker():
    return calc.DefrostFlagTracker()


def test_defrost_flag_confirmed_by_negative_power():
    t = _tracker()
    t.flag_changed(0, True)
    t.delta_sample(30, -1.5, False)
    t.flag_changed(200, False)
    assert (t.flag_cycles, t.confirmed, t.unconfirmed) == (1, 1, 0)
    assert t.flag_duration_s == 200


def test_defrost_flag_without_negative_power_is_unconfirmed():
    t = _tracker()
    t.flag_changed(0, True)
    t.delta_sample(30, 2.0, False)
    t.flag_changed(200, False)
    assert (t.confirmed, t.unconfirmed) == (0, 1)


def test_defrost_flag_late_reaction_within_grace_confirms():
    t = _tracker()
    t.flag_changed(0, True)
    t.flag_changed(100, False)
    assert t.unconfirmed == 1
    t.delta_sample(150, -2.0, False)
    assert (t.confirmed, t.unconfirmed) == (1, 0)


def test_detected_cycle_without_flag_is_counted_outside_grace_only():
    t = _tracker()
    t.delta_sample(1000, -2.0, True)
    assert t.detected_without_flag == 0  # waits for a late flag
    t.delta_sample(1200, -2.0, False)  # tolerance passed, no flag
    assert t.detected_without_flag == 1
    t.flag_changed(2000, True)
    t.flag_changed(2100, False)
    t.delta_sample(2150, -2.0, True)  # inside the grace period after the flag
    assert t.detected_without_flag == 1


def test_defrost_flag_seed_does_not_count_a_cycle_and_info_notes():
    t = _tracker()
    t.seed(0, True)
    assert t.flag_cycles == 0 and t.flag_on
    t = _tracker()
    t.days = {0: [6, 5, 0]}
    assert t.info_notes(0)[0].startswith("defrost_flag_without_negative_power")
    t = _tracker()
    t.days = {0: [1, 0, 5]}
    assert t.info_notes(0)[0].startswith("negative_power_without_defrost_flag")


def test_defrost_flag_window_ignores_days_outside_the_window():
    t = _tracker()
    t.days = {0: [10, 10, 0]}
    assert t.window(5 * 86400)[0] == 10
    assert t.window(40 * 86400)[0] == 0  # 30-day window has moved on
    assert t.info_notes(40 * 86400) == []


def test_defrost_flag_counts_per_day_and_reclassification_keeps_buckets_consistent():
    t = _tracker()
    day = 3 * 86400
    t.flag_changed(day, True)
    t.flag_changed(day + 100, False)  # not seen in temperatures
    assert t.window(day + 100) == (1, 1, 0)
    t.delta_sample(day + 150, -2.0, False)  # late reaction confirms it
    assert t.window(day + 150) == (1, 0, 0)
    assert t.window_stats(day + 150)["mismatch_pct"] is None  # too few cycles


def test_defrost_flag_persistence_keeps_the_window():
    t = _tracker()
    t.days = {5: [2, 1, 3]}
    u = _tracker()
    u.restore(t.to_dict())
    assert u.days == {5: [2, 1, 3]}
    u.restore({"cycles": 1})  # storage without window data
    assert u.days == {}


def test_defrost_flag_persistence_roundtrip():
    t = _tracker()
    t.flag_cycles, t.confirmed, t.unconfirmed, t.detected_without_flag = 4, 3, 1, 2
    t.flag_duration_s = 640.0
    u = _tracker()
    u.restore(t.to_dict())
    assert u.to_dict()["cycles"] == 4 and u.confirmed == 3 and u.detected_without_flag == 2
    u.reset()
    assert u.flag_cycles == 0 and u.unconfirmed == 0


def test_late_flag_after_detection_is_not_counted_and_confirms():
    t = _tracker()
    t.delta_sample(1000, -2.0, True)
    t.flag_changed(1060, True)  # status arrives a bit later
    t.flag_changed(1200, False)
    t.delta_sample(1300, 2.0, False)
    assert t.detected_without_flag == 0
    assert (t.flag_cycles, t.confirmed, t.unconfirmed) == (1, 1, 0)


def test_flag_duration_includes_running_cycle():
    t = _tracker()
    t.flag_changed(0, True)
    assert t.duration_running_s(90) == 90
    t.flag_changed(100, False)
    assert t.duration_running_s(500) == 100


def test_loss_gate_books_backlog_when_signal_arrives_late():
    g = calc.LossGate(grace_s=120)
    assert g.add(0, 0.01, False) == 0.0
    assert g.add(30, 0.01, False) == 0.0
    assert g.pending_kwh == 0.02
    assert abs(g.flush() - 0.02) < 1e-9  # signal turned on: booked from the start
    assert g.add(60, 0.01, True) == 0.01


def test_loss_gate_drops_loss_without_signal_after_grace():
    g = calc.LossGate(grace_s=120)
    g.add(0, 0.05, False)
    assert g.add(200, 0.0, False) == 0.0
    assert g.pending_kwh == 0.0
    assert abs(g.ignored_kwh - 0.05) < 1e-9


def test_booking_open_during_flag_and_grace_after():
    t = _tracker()
    assert not t.booking_open(0)
    t.flag_changed(10, True)
    assert t.booking_open(50)
    t.flag_changed(100, False)
    assert t.booking_open(200) and not t.booking_open(300)


def test_counter_guard_confirms_only_after_hold_time():
    guard = calc.CounterGuard(confirm_s=100)
    assert guard.on_lower(5.0, 0) is False
    assert guard.on_lower(6.0, 50) is False
    assert guard.pending == {"first": 5.0, "last": 6.0, "since": 0}
    # Dropping further restarts the window.
    assert guard.on_lower(1.0, 120) is False
    assert guard.pending["since"] == 120
    assert guard.is_confirmed(220)
    window = guard.confirm(100.0, 220)
    assert window["first"] == 1.0 and guard.pending is None
    assert guard.revert_baseline(50.0) is None
    assert guard.revert_baseline(100.0) == 100.0
    assert guard.replaced is None


def test_counter_guard_roundtrip():
    guard = calc.CounterGuard()
    guard.on_lower(3.0, 10)
    copy = calc.CounterGuard.from_dict(guard.to_dict())
    assert copy.pending == guard.pending
    assert calc.CounterGuard.from_dict(None).pending is None


# --- Heat per compressor run -------------------------------------------------
def _readings(meter, calc=None, count=None, secs=None):
    return {"meter": meter, "calc": calc, "defrost_count": count, "defrost_s": secs}


def test_run_tracker_books_difference_and_keeps_newest_first():
    t = calc.RunTracker(min_duration_s=120, max_runs=2)
    for i, (start, end) in enumerate(((0, 600), (1000, 1900), (2000, 2300))):
        t.start(start, f"s{i}", _readings(100 + i * 10, 50.0, 3, 100.0))
        run = t.stop(end, f"e{i}", _readings(102 + i * 10, 52.6, 4, 220.0))
        assert run["heat_kwh"] == 2.0
        assert run["calc_heat_kwh"] == pytest.approx(2.6)
        assert run["defrost_count"] == 1
        assert run["defrost_min"] == 2.0
    assert [r["start"] for r in t.runs] == ["s2", "s1"]
    assert t.last["duration_min"] == 5.0


def test_run_tracker_discards_short_runs():
    t = calc.RunTracker(min_duration_s=120, max_runs=5)
    t.start(0, "s", _readings(100))
    assert t.stop(119, "e", _readings(101)) is None
    assert t.runs == [] and t.discarded == 1 and t.active is None


def test_run_tracker_discards_missing_meter_and_counter_reset():
    """Invalid runs are dropped and counted, never booked with a zero or None."""
    t = calc.RunTracker(min_duration_s=0)
    t.start(0, "s", _readings(None))
    assert t.stop(600, "e", _readings(5)) is None
    t.start(700, "s", _readings(500))
    assert t.stop(1300, "e", _readings(3)) is None
    t.start(1400, "s", _readings(10))
    assert t.stop(2000, "e", _readings(None)) is None
    assert t.runs == [] and t.discarded == 3


def test_run_tracker_discards_counter_known_at_one_end_only():
    t = calc.RunTracker(min_duration_s=0)
    t.start(0, "s", _readings(1.0, calc=None))
    assert t.stop(600, "e", _readings(2.0, calc=3.0)) is None
    assert t.runs == [] and t.discarded == 1


def test_run_tracker_keeps_run_without_calculation_or_defrost_counters():
    """Counters that are not configured are None at both ends: the run is valid."""
    t = calc.RunTracker(min_duration_s=0)
    t.start(0, "s", _readings(1.0))
    run = t.stop(600, "e", _readings(2.5))
    assert run["heat_kwh"] == 1.5 and run["calc_heat_kwh"] is None
    assert "defrost_count" not in run and "defrost_min" not in run


def test_run_tracker_run_across_midnight():
    """Only timestamps matter: a run from 23:50 to 00:20 is one run of 30 minutes."""
    midnight = 1_800_000_000.0  # any epoch value; the day boundary is inside the run
    t = calc.RunTracker(min_duration_s=120)
    t.start(midnight - 600, "2026-12-15T23:50:00", _readings(10.0))
    run = t.stop(midnight + 1200, "2026-12-16T00:20:00", _readings(11.5))
    assert run["start"] == "2026-12-15T23:50:00"
    assert run["end"] == "2026-12-16T00:20:00"
    assert run["duration_min"] == 30.0
    assert run["heat_kwh"] == 1.5
    assert len(t.runs) == 1


def test_run_tracker_restart_mid_run_is_dropped():
    """A run open across a restart has no valid stop: cancel counts it as discarded."""
    t = calc.RunTracker(min_duration_s=0)
    t.start(0, "s", _readings(1.0))
    t2 = calc.RunTracker(min_duration_s=0)
    t2.restore(t.to_dict())
    t2.cancel()
    assert t2.active is None and t2.runs == [] and t2.discarded == 1


def test_run_tracker_roundtrip():
    t = calc.RunTracker(min_duration_s=0, max_runs=3)
    t.start(0, "s", _readings(1))
    t.stop(300, "e", _readings(2))
    t.start(400, "s2", _readings(2))
    t2 = calc.RunTracker(min_duration_s=0, max_runs=3)
    t2.restore(t.to_dict())
    assert t2.runs == t.runs and t2.active == t.active
    t2.restore(None)
    assert t2.runs == [] and t2.active is None


def test_run_heat_source_calculated_uses_net_calculation():
    """Calculated mode books the net calculation; the meter may be missing."""
    t = calc.RunTracker(min_duration_s=0)
    t.start(0, "s", {"meter": None, "calc": 1.0, "calc_loss": 0.2})
    run = t.stop(600, "e", {"meter": None, "calc": 2.5, "calc_loss": 0.5},
                 calc.RUN_HEAT_CALCULATED)
    assert run["heat_kwh"] == 1.5 and run["heat_source"] == "calculated"
    assert run["meter_heat_kwh"] is None and run["calc_heat_kwh"] == 1.5


def test_run_heat_source_meter_minus_defrost_subtracts_loss():
    t = calc.RunTracker(min_duration_s=0)
    t.start(0, "s", {"meter": 10.0, "calc": 4.0, "calc_loss": 1.0})
    run = t.stop(600, "e", {"meter": 13.0, "calc": 7.0, "calc_loss": 1.5},
                 calc.RUN_HEAT_METER_MINUS_DEFROST)
    assert run["heat_kwh"] == 2.5 and run["meter_heat_kwh"] == 3.0


def test_run_heat_source_calculated_discards_without_calculation():
    t = calc.RunTracker(min_duration_s=0)
    t.start(0, "s", {"meter": 1.0, "calc": None})
    assert t.stop(600, "e", {"meter": 2.0, "calc": None},
                  calc.RUN_HEAT_CALCULATED) is None
    assert t.runs == [] and t.discarded == 1


def test_run_reading_at_interpolates_between_samples():
    t = calc.RunTracker(min_duration_s=0)
    t.record_sample(100, {"meter": 10.0, "calc": 1.0}, counter_update=True)
    t.record_sample(200, {"meter": 12.0, "calc": 2.0}, counter_update=True)
    readings, bracketed = t.reading_at(150)
    assert bracketed is True
    assert readings["meter"] == pytest.approx(11.0)
    assert readings["calc"] == pytest.approx(1.5)


def test_run_reading_at_without_later_sample_is_not_bracketed():
    t = calc.RunTracker(min_duration_s=0)
    t.record_sample(100, {"meter": 10.0})
    readings, bracketed = t.reading_at(150)
    assert bracketed is False
    assert readings["meter"] == 10.0
    assert t.reading_at(50) == (None, False)


def test_run_late_start_and_late_stop_book_at_event_time():
    """A status that arrives late books at its event time, not at arrival."""
    t = calc.RunTracker(min_duration_s=120)
    for ts, meter in ((100, 10.0), (200, 12.0), (400, 15.0), (500, 16.0)):
        t.record_sample(ts, {"meter": meter}, counter_update=True)
    # Start happened at 150 (the flag arrived at 210): meter at 150 is 11.0.
    readings, _ = t.reading_at(150)
    t.start(150, "start-iso", readings)
    # Stop at 350; the next meter reading (at 400) brackets it: 14.25.
    readings, bracketed = t.reading_at(350)
    assert bracketed is True
    run = t.stop(350, "stop-iso", readings)
    assert run is not None
    assert run["duration_min"] == pytest.approx(200 / 60.0, abs=0.1)
    assert run["heat_kwh"] == pytest.approx(3.25)


def test_run_sample_buffer_is_pruned_but_keeps_the_counter_anchor():
    t = calc.RunTracker(min_duration_s=0)
    t.record_sample(0, {"meter": 1.0}, counter_update=True)
    t.record_sample(500, {"meter": 2.0}, counter_update=True)
    t.record_sample(calc.RUN_SAMPLE_WINDOW_S + 1000, {"meter": 2.0})
    # The sample at 0 is outside the window; 500 stays as the counter anchor.
    assert [sample[0] for sample in t._samples] == [500, calc.RUN_SAMPLE_WINDOW_S + 1000]


def test_run_status_sample_does_not_close_the_interpolation():
    """A status change reports no new counter value: it must not bracket."""
    t = calc.RunTracker(min_duration_s=0)
    t.record_sample(100, {"meter": 10.0}, counter_update=True)
    t.record_sample(300, {"meter": 10.0})  # status change, counter unchanged
    readings, bracketed = t.reading_at(200)
    assert bracketed is False
    assert readings["meter"] == 10.0


def test_assess_meter_health():
    kw = dict(configured=True, unavailable=False, unit_mismatch=False,
              replacement_pending=False, consecutive_rejects=0, rejects_24h=0)
    assert calc.assess_meter_health(**kw) == ("ok", [])
    assert calc.assess_meter_health(**{**kw, "configured": False}) == ("inactive", [])
    assert calc.assess_meter_health(**{**kw, "rejects_24h": 2})[0] == "ok"
    assert calc.assess_meter_health(**{**kw, "rejects_24h": 3}) == ("warning", ["rejects_24h:3"])
    assert calc.assess_meter_health(**{**kw, "replacement_pending": True})[0] == "warning"
    assert calc.assess_meter_health(**{**kw, "unavailable": True})[0] == "error"
    assert calc.assess_meter_health(**{**kw, "unit_mismatch": True})[0] == "error"
    assert calc.assess_meter_health(**{**kw, "consecutive_rejects": 20})[0] == "error"


def test_rejects_in_window_counts_all_reasons():
    stats = calc.PlausibilityStats()
    stats.record_reject(100 * 3600, "excessive_energy_delta")
    stats.record_reject(100 * 3600 + 60, "counter_decrease")
    stats.record_reject(70 * 3600, "counter_decrease")  # older than 24 h
    assert stats.rejects_in_window(100 * 3600 + 120) == 2
    copy = calc.PlausibilityStats.from_dict(stats.to_dict())
    assert copy.rejects_in_window(100 * 3600 + 120) == 2


def test_counter_guard_jump_survives_restart():
    guard = calc.CounterGuard()
    guard.jump = {"value": 136.0, "since": 5.0}
    assert calc.CounterGuard.from_dict(guard.to_dict()).jump == guard.jump


def test_assess_health_warns_on_sample_reject_share():
    kw = dict(configured=True, consecutive_rejects=0, input_issues={},
              meter_deviation=None, defrost_share=None, cop_gross_status=None)
    assert calc.assess_health(**kw) == ("ok", [])
    assert calc.assess_health(**kw, sample_reject_pct=5.0) == ("ok", [])
    assert calc.assess_health(**kw, sample_reject_pct=15.0) == (
        "warning", ["sample_rejects_24h:15%"])


def test_accepted_and_rejected_windows_roundtrip():
    stats = calc.PlausibilityStats()
    for _ in range(3):
        stats.record_ok(100 * 3600 + 10)
    stats.record_reject(100 * 3600 + 20, "temp_out_of_range")
    stats.record_ok(70 * 3600)  # older than 24 h
    assert stats.accepted_in_window(100 * 3600 + 30) == 3
    assert stats.rejects_in_window(100 * 3600 + 30) == 1
    copy = calc.PlausibilityStats.from_dict(stats.to_dict())
    assert copy.accepted_in_window(100 * 3600 + 30) == 3
