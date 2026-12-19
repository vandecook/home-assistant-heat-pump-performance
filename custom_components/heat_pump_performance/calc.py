"""Pure calculation and plausibility helpers for Heat Pump Performance.

This module intentionally has no Home Assistant imports so it can be unit tested
without a running instance.

Physics: thermal power of a water circuit is

    P [kW] = flow [m3/h] * 1.163 [kWh/(m3*K)] * (supply - return) [K]

The result is *signed*. During a defrost cycle a reversible heat pump takes heat
out of the heating water, so supply drops below return and the power becomes
negative. That energy is real and must be booked as loss instead of being
clipped to zero, otherwise the heat delivered (and therefore the COP) is
overstated.

Plausibility: every sample and every energy increment gets a status code. Only
``ok`` (and ``idle_flow``, a legitimate zero) is booked; everything else is
counted per reason so the diagnostic entity can show what was discarded and why.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

# 4.186 kJ/(kg*K) * 1000 kg/m3 / 3600 s/h
WATER_KWH_PER_M3_K = 1.163

FLOW_TO_M3H = {
    "m³/h": 1.0,
    "l/min": 0.06,
    "l/h": 0.001,
}

MIN_VALID_TEMP_C = -30.0
MAX_VALID_TEMP_C = 100.0

# --- Status codes -----------------------------------------------------------
STATUS_OK = "ok"
STATUS_IDLE = "idle_flow"  # legitimate: pump standing still, power is 0
STATUS_MISSING = "missing_input"
STATUS_STALE = "stale_input"
STATUS_TEMP_RANGE = "temp_out_of_range"
STATUS_FLOW_NEGATIVE = "flow_negative"
STATUS_FLOW_HIGH = "flow_too_high"
STATUS_DELTA_T = "delta_t_too_large"
STATUS_POWER_HIGH = "power_too_high"

STATUS_COUNTER_DECREASE = "counter_decrease"
STATUS_EXCESSIVE = "excessive_energy_delta"
STATUS_CALC_MISMATCH = "calc_mismatch"
STATUS_JUMP_UNCONFIRMED = "jump_not_confirmed"

# --- Thresholds for the health assessment -----------------------------------
MAX_INPUT_AGE_S = 600.0
CONSECUTIVE_REJECT_ERROR = 20
# Heat meter: rejected readings within 24 h from which the meter is a warning.
METER_REJECTS_WARN_24H = 3
# Self-calculation: share of rejected evaluations within 24 h, from which it warns,
# and the number of evaluations needed before the share counts at all.
SAMPLE_REJECT_WARN_PCT = 10.0
SAMPLE_REJECT_MIN_SAMPLES = 100
METER_DEVIATION_WARN_PCT = 10.0
METER_DEVIATION_MIN_KWH = 10.0
DEFROST_SHARE_WARN_PCT = 25.0
COP_MIN_PLAUSIBLE = 0.8
COP_MAX_PLAUSIBLE = 8.0
COP_MIN_ENERGY_KWH = 2.0
DEFROST_FLAG_GRACE_S = 120.0
DEFROST_FLAG_MIN_CYCLES = 5
# The flag cross-check is informational (it never changes the booked energy), so
# its threshold only decides whether an info note is shown. Counted over a rolling
# window so that an old mismatch stops counting once the cause is fixed.
DEFROST_FLAG_MISMATCH_INFO_PCT = 50.0
DEFROST_FLAG_WINDOW_DAYS = 30
MISSING_WINDOW_HOURS = 24


def flow_to_m3h(value: float, unit: str) -> float:
    """Convert a flow reading to m3/h."""
    return value * FLOW_TO_M3H.get(unit, 1.0)


# --- Sample plausibility ----------------------------------------------------
@dataclass(frozen=True)
class SampleLimits:
    """Limits for a single flow/supply/return sample."""

    min_flow_m3h: float = 0.1
    max_flow_m3h: float = 3.0
    max_abs_delta_t: float = 25.0
    # Absolute thermal power limit in kW (already including any safety factor).
    max_power_kw: float | None = None


def evaluate_thermal_sample(
    flow_m3h: float | None,
    supply_c: float | None,
    return_c: float | None,
    limits: SampleLimits = SampleLimits(),
) -> tuple[float | None, str]:
    """Return ``(power_kw, status)`` for one sample.

    ``power_kw`` is None for every rejected sample (nothing is booked) and 0.0
    for ``idle_flow``. Order matters: the idle-flow check comes before the
    delta-T limit, because with a standing pump the sensors show stagnant,
    very different temperatures that are not a glitch.
    """
    if flow_m3h is None or supply_c is None or return_c is None:
        return None, STATUS_MISSING
    if flow_m3h < 0:
        return None, STATUS_FLOW_NEGATIVE
    for temp in (supply_c, return_c):
        if not MIN_VALID_TEMP_C <= temp <= MAX_VALID_TEMP_C:
            return None, STATUS_TEMP_RANGE
    if flow_m3h > limits.max_flow_m3h:
        return None, STATUS_FLOW_HIGH
    if flow_m3h < limits.min_flow_m3h:
        return 0.0, STATUS_IDLE
    delta_t = supply_c - return_c
    if abs(delta_t) > limits.max_abs_delta_t:
        return None, STATUS_DELTA_T
    power = flow_m3h * WATER_KWH_PER_M3_K * delta_t
    if limits.max_power_kw is not None and abs(power) > limits.max_power_kw:
        return None, STATUS_POWER_HIGH
    return power, STATUS_OK


def thermal_power_kw(
    flow_m3h: float | None,
    supply_c: float | None,
    return_c: float | None,
    *,
    min_flow_m3h: float = 0.1,
    max_abs_delta_t: float = 25.0,
) -> float | None:
    """Convenience wrapper returning only the power (None if rejected)."""
    power, _ = evaluate_thermal_sample(
        flow_m3h,
        supply_c,
        return_c,
        SampleLimits(min_flow_m3h=min_flow_m3h, max_abs_delta_t=max_abs_delta_t),
    )
    return power


# --- Energy-increment plausibility ------------------------------------------
def check_energy_increment(
    delta_kwh: float,
    elapsed_h: float,
    max_power_kw: float,
    safety_factor: float,
    tolerance_kwh: float,
) -> tuple[str, float]:
    """Check a counter increment against what the hardware can deliver.

    Returns ``(status, allowed_delta_kwh)``.
    """
    allowed = max_power_kw * safety_factor * max(elapsed_h, 0.0) + tolerance_kwh
    if delta_kwh < -1e-7:
        return STATUS_COUNTER_DECREASE, allowed
    if delta_kwh > allowed + 1e-7:
        return STATUS_EXCESSIVE, allowed
    return STATUS_OK, allowed


def check_meter_against_calc(
    delta_kwh: float,
    calc_heat_since_kwh: float,
    tolerance_kwh: float,
    window_valid: bool,
) -> tuple[str, float | None]:
    """Cross-check a heat-meter increment against the self-calculated heat.

    ``calc_heat_since_kwh`` is the calculated heat accumulated since the last
    accepted meter reading. The check only applies when that window had no data
    gaps (``window_valid``). If the calculation under-measures, the allowance
    keeps growing with the window, so a legitimate meter value is eventually
    accepted again.
    """
    if not window_valid:
        return STATUS_OK, None
    allowed = calc_heat_since_kwh * 1.5 + tolerance_kwh + 0.5
    if delta_kwh > allowed:
        return STATUS_CALC_MISMATCH, allowed
    return STATUS_OK, allowed


# --- Cross checks -----------------------------------------------------------
def meter_deviation_pct(meter_kwh: float, calc_heat_kwh: float) -> float | None:
    """Deviation of the meter from the calculated heat in percent.

    None while there is too little energy to say anything meaningful.
    """
    if calc_heat_kwh < METER_DEVIATION_MIN_KWH:
        return None
    return (meter_kwh - calc_heat_kwh) / calc_heat_kwh * 100.0


def defrost_share_pct(heat_kwh: float, loss_kwh: float) -> float | None:
    """Share of defrost loss relative to delivered heat, in percent."""
    if heat_kwh < METER_DEVIATION_MIN_KWH:
        return None
    return loss_kwh / heat_kwh * 100.0


def cop_status(thermal_kwh: float, electrical_kwh: float) -> str:
    """Classify a period COP as ok / too_low / too_high / insufficient_data."""
    if electrical_kwh < COP_MIN_ENERGY_KWH:
        return "insufficient_data"
    cop = thermal_kwh / electrical_kwh
    if cop > COP_MAX_PLAUSIBLE:
        return "too_high"
    if cop < COP_MIN_PLAUSIBLE:
        return "too_low"
    return STATUS_OK


# --- Statistics and health --------------------------------------------------
class PlausibilityStats:
    """Count accepted and rejected samples/increments per reason.

    Missing-input rejects are also counted per hour (a small bounded dict), so the
    rate of the last 24 hours is known without storing every event.
    """

    def __init__(self) -> None:
        self.accepted = 0
        self.rejected: dict[str, int] = {}
        self.consecutive_rejects = 0
        self.last_rejected: dict[str, Any] = {}
        self.last_accepted_ts: float | None = None
        self.missing_by_hour: dict[int, int] = {}
        # All rejects per calendar hour (bounded like missing_by_hour).
        self.rejects_by_hour: dict[int, int] = {}
        # Accepted samples per calendar hour, for the reject share of 24 h.
        self.accepted_by_hour: dict[int, int] = {}

    def record_ok(self, ts: float) -> None:
        self.accepted += 1
        self.consecutive_rejects = 0
        self.last_accepted_ts = ts
        hour = int(ts // 3600)
        self.accepted_by_hour[hour] = self.accepted_by_hour.get(hour, 0) + 1
        for old in [h for h in self.accepted_by_hour if h < hour - 2 * MISSING_WINDOW_HOURS]:
            del self.accepted_by_hour[old]

    def record_reject(self, ts: float, reason: str, details: dict[str, Any] | None = None) -> None:
        self.rejected[reason] = self.rejected.get(reason, 0) + 1
        self.consecutive_rejects += 1
        self.last_rejected = {"reason": reason, "ts": ts, **(details or {})}
        hour = int(ts // 3600)
        self.rejects_by_hour[hour] = self.rejects_by_hour.get(hour, 0) + 1
        for old in [h for h in self.rejects_by_hour if h < hour - 2 * MISSING_WINDOW_HOURS]:
            del self.rejects_by_hour[old]
        if reason == STATUS_MISSING:
            hour = int(ts // 3600)
            self.missing_by_hour[hour] = self.missing_by_hour.get(hour, 0) + 1
            keep_from = hour - 2 * MISSING_WINDOW_HOURS
            for old in [h for h in self.missing_by_hour if h < keep_from]:
                del self.missing_by_hour[old]

    def missing_in_window(self, ts: float, hours: int = MISSING_WINDOW_HOURS) -> int:
        """Missing-input rejects in the last ``hours`` hours (calendar hours)."""
        first = int(ts // 3600) - hours + 1
        return sum(count for hour, count in self.missing_by_hour.items() if hour >= first)

    def rejects_in_window(self, ts: float, hours: int = MISSING_WINDOW_HOURS) -> int:
        """Rejects of any reason in the last ``hours`` hours (calendar hours)."""
        first = int(ts // 3600) - hours + 1
        return sum(count for hour, count in self.rejects_by_hour.items() if hour >= first)

    def accepted_in_window(self, ts: float, hours: int = MISSING_WINDOW_HOURS) -> int:
        """Accepted samples in the last ``hours`` hours (calendar hours)."""
        first = int(ts // 3600) - hours + 1
        return sum(count for hour, count in self.accepted_by_hour.items() if hour >= first)

    @property
    def rejected_total(self) -> int:
        return sum(self.rejected.values())

    def to_dict(self) -> dict[str, Any]:
        return {
            "accepted": self.accepted,
            "rejected": dict(self.rejected),
            "consecutive_rejects": self.consecutive_rejects,
            "last_rejected": dict(self.last_rejected),
            "last_accepted_ts": self.last_accepted_ts,
            "missing_by_hour": {str(h): c for h, c in self.missing_by_hour.items()},
            "rejects_by_hour": {str(h): c for h, c in self.rejects_by_hour.items()},
            "accepted_by_hour": {str(h): c for h, c in self.accepted_by_hour.items()},
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "PlausibilityStats":
        stats = cls()
        if not data:
            return stats
        stats.accepted = int(data.get("accepted", 0))
        stats.rejected = {str(k): int(v) for k, v in (data.get("rejected") or {}).items()}
        stats.consecutive_rejects = int(data.get("consecutive_rejects", 0))
        stats.last_rejected = dict(data.get("last_rejected") or {})
        stats.last_accepted_ts = data.get("last_accepted_ts")
        stats.missing_by_hour = {
            int(h): int(c) for h, c in (data.get("missing_by_hour") or {}).items()
        }
        stats.rejects_by_hour = {
            int(h): int(c) for h, c in (data.get("rejects_by_hour") or {}).items()
        }
        stats.accepted_by_hour = {
            int(h): int(c) for h, c in (data.get("accepted_by_hour") or {}).items()
        }
        return stats


def assess_health(
    *,
    configured: bool,
    consecutive_rejects: int,
    input_issues: dict[str, str],
    meter_deviation: float | None,
    defrost_share: float | None,
    cop_gross_status: str | None,
    sample_reject_pct: float | None = None,
) -> tuple[str, list[str]]:
    """Derive ``(state, warnings)`` with state in inactive/ok/warning/error.

    Only findings that change the booked energy or its reliability are warnings.
    The defrost flag cross-check is informational and reported separately.
    ``sample_reject_pct`` is the share of rejected evaluations in the last 24 h.
    """
    if not configured:
        return "inactive", []
    warnings: list[str] = []
    error = consecutive_rejects >= CONSECUTIVE_REJECT_ERROR
    if error:
        warnings.append(f"consecutive_rejects:{consecutive_rejects}")
    for role, issue in sorted(input_issues.items()):
        warnings.append(f"{issue}_input:{role}")
        if issue == "missing":
            error = True
    # Whole percent: the defrost share moves with every sample, and a changing
    # string would be a new state for the recorder and InfluxDB.
    if meter_deviation is not None and abs(meter_deviation) > METER_DEVIATION_WARN_PCT:
        warnings.append(f"meter_deviation:{meter_deviation:.0f}%")
    if defrost_share is not None and defrost_share > DEFROST_SHARE_WARN_PCT:
        warnings.append(f"defrost_share_high:{defrost_share:.0f}%")
    if cop_gross_status in ("too_high", "too_low"):
        warnings.append(f"cop_{cop_gross_status}")
    if sample_reject_pct is not None and sample_reject_pct > SAMPLE_REJECT_WARN_PCT:
        warnings.append(f"sample_rejects_24h:{sample_reject_pct:.0f}%")
    if error:
        return "error", warnings
    return ("warning" if warnings else "ok"), warnings


def assess_meter_health(
    *,
    configured: bool,
    unavailable: bool,
    unit_mismatch: bool,
    replacement_pending: bool,
    consecutive_rejects: int,
    rejects_24h: int,
) -> tuple[str, list[str]]:
    """Plausibility of the heat meter readings: inactive/ok/warning/error.

    Judges only the meter itself (its readings as they arrive), independent of
    the self-calculation. ``unavailable`` and ``replacement_pending`` are meant
    to be passed once they outlast the grace time.
    """
    if not configured:
        return "inactive", []
    warnings: list[str] = []
    error = False
    if unavailable:
        warnings.append("unavailable")
        error = True
    if unit_mismatch:
        warnings.append("unit_mismatch")
        error = True
    if replacement_pending:
        warnings.append("counter_replacement_pending")
    if consecutive_rejects >= CONSECUTIVE_REJECT_ERROR:
        warnings.append(f"consecutive_rejects:{consecutive_rejects}")
        error = True
    if rejects_24h >= METER_REJECTS_WARN_24H:
        warnings.append(f"rejects_24h:{rejects_24h}")
    if error:
        return "error", warnings
    return ("warning" if warnings else "ok"), warnings


# --- Integration ------------------------------------------------------------
def split_trapezoid(p0_kw: float, p1_kw: float, dt_h: float) -> tuple[float, float]:
    """Integrate a linear power ramp, returning ``(heat_kwh, loss_kwh)``.

    ``heat_kwh`` is the positive part, ``loss_kwh`` the magnitude of the negative
    part. A zero crossing inside the interval is split exactly, so a sample pair
    like +2 kW / -2 kW books equal heat and loss.
    """
    if dt_h <= 0:
        return 0.0, 0.0
    if p0_kw >= 0 and p1_kw >= 0:
        return (p0_kw + p1_kw) / 2.0 * dt_h, 0.0
    if p0_kw <= 0 and p1_kw <= 0:
        return 0.0, -(p0_kw + p1_kw) / 2.0 * dt_h
    # Sign change: the ramp crosses zero after fraction f of the interval.
    f = abs(p0_kw) / (abs(p0_kw) + abs(p1_kw))
    if p0_kw > 0:
        heat = p0_kw * f * dt_h / 2.0
        loss = -p1_kw * (1.0 - f) * dt_h / 2.0
    else:
        loss = -p0_kw * f * dt_h / 2.0
        heat = p1_kw * (1.0 - f) * dt_h / 2.0
    return heat, loss


DEFAULT_MAX_BRIDGE_S = 900.0


class ThermalIntegrator:
    """Integrate signed thermal power samples into heat and loss energy.

    The integration runs from the last *valid* sample (the anchor) to the next
    valid one. Rejected samples do not move the anchor: the interval across them
    is bridged by a linear ramp between the two valid ends, as long as it is not
    longer than ``max_bridge_s`` and no heat pump state changed in between. A
    zero crossing inside the bridge is split into heat and loss as usual.
    """

    def __init__(self, max_gap_s: float = 300.0, max_bridge_s: float = DEFAULT_MAX_BRIDGE_S) -> None:
        self.max_gap_s = max_gap_s
        self.max_bridge_s = max(0.0, max_bridge_s)
        self.last_ts: float | None = None
        self.last_power_kw: float | None = None
        self.gap_seconds_total: float = 0.0
        self.last_gap_ts: float | None = None
        self.bridged_seconds_total: float = 0.0
        self.bridged_kwh_total: float = 0.0
        self.bridge_count: int = 0
        # A rejected sample came after the anchor (a bridge is pending).
        self._rejected_since_anchor = False
        # A heat pump state (compressor, heating, hot water, defrost) changed
        # after the anchor: the power is not linear across it.
        self._state_changed_since_anchor = False

    def reset(self) -> None:
        self.last_ts = None
        self.last_power_kw = None
        self._rejected_since_anchor = False
        self._state_changed_since_anchor = False

    def state_changed(self) -> None:
        """Note a heat pump state change; no bridge is formed across it."""
        self._state_changed_since_anchor = True

    def step(self, ts: float, power_kw: float | None) -> tuple[float, float]:
        """Add a sample at unix time ``ts``; return ``(heat_kwh, loss_kwh)``.

        ``None`` is a rejected sample: nothing is booked and the anchor stays.
        A valid sample books the interval since the anchor:

        - directly, when no sample was rejected in between and the gap is not
          longer than ``max_gap_s``;
        - as a bridge, when samples were rejected or the gap is longer, the gap
          is not longer than ``max_bridge_s`` and no heat pump state changed;
        - not at all otherwise (counted in ``gap_seconds_total``).

        Bridged and skipped intervals are remembered in ``last_gap_ts``, so the
        cross-checks against the heat meter leave such windows out.
        """
        if power_kw is None:
            if self.last_ts is not None:
                self._rejected_since_anchor = True
            self.last_gap_ts = ts
            return 0.0, 0.0
        heat = loss = 0.0
        prev_ts, prev_p = self.last_ts, self.last_power_kw
        if prev_ts is not None and prev_p is not None and ts > prev_ts:
            gap = ts - prev_ts
            direct = not self._rejected_since_anchor and gap <= self.max_gap_s
            if direct:
                heat, loss = split_trapezoid(prev_p, power_kw, gap / 3600.0)
            elif gap <= self.max_bridge_s and not self._state_changed_since_anchor:
                heat, loss = split_trapezoid(prev_p, power_kw, gap / 3600.0)
                self.bridged_seconds_total += gap
                self.bridged_kwh_total += heat + loss
                self.bridge_count += 1
                self.last_gap_ts = ts
            else:
                self.gap_seconds_total += gap
                self.last_gap_ts = ts
        self.last_ts = ts
        self.last_power_kw = power_kw
        self._rejected_since_anchor = False
        self._state_changed_since_anchor = False
        return heat, loss


class DefrostDetector:
    """Detect defrost cycles from sustained negative thermal power.

    The criterion is the temperature difference ``supply - return`` in kelvin: a
    cycle starts when it stays below ``-threshold_k`` for at least
    ``min_duration_s`` and ends once it is back at zero or above. Short dips caused
    by sensor noise do not count. The caller passes ``None`` for invalid samples
    and ``0.0`` for an idle flow (which therefore ends a cycle).
    """

    def __init__(self, threshold_k: float = 0.5, min_duration_s: float = 60.0) -> None:
        self.threshold_k = threshold_k
        self.min_duration_s = min_duration_s
        self.active = False
        self.count = 0
        self.duration_s_total = 0.0
        self._below_since: float | None = None
        self._cycle_started: float | None = None

    def update(self, ts: float, delta_t_k: float | None) -> bool:
        """Feed a sample; return True when a new cycle was just confirmed."""
        if delta_t_k is None:
            return False
        started = False
        if delta_t_k <= -self.threshold_k:
            if self._below_since is None:
                self._below_since = ts
            if not self.active and ts - self._below_since >= self.min_duration_s:
                self.active = True
                self._cycle_started = self._below_since
                self.count += 1
                started = True
        elif delta_t_k >= 0:
            if self.active and self._cycle_started is not None:
                self.duration_s_total += max(0.0, ts - self._cycle_started)
            self.active = False
            self._below_since = None
            self._cycle_started = None
        return started


class LossGate:
    """Book defrost loss only while the heat pump reports a defrost.

    Negative energy that appears while the signal is still off is held back. If the
    signal turns on within ``grace_s`` the held energy is booked from the start of
    the negative period; otherwise it is dropped and counted as ignored.
    """

    def __init__(self, grace_s: float = DEFROST_FLAG_GRACE_S) -> None:
        self.grace_s = grace_s
        self.ignored_kwh = 0.0
        self._pending: list[tuple[float, float]] = []

    @property
    def pending_kwh(self) -> float:
        return sum(v for _, v in self._pending)

    def expire(self, ts: float) -> None:
        keep = []
        for t, v in self._pending:
            if ts - t > self.grace_s:
                self.ignored_kwh += v
            else:
                keep.append((t, v))
        self._pending = keep

    def add(self, ts: float, loss_kwh: float, is_open: bool) -> float:
        """Return the loss to book now (including a released backlog)."""
        self.expire(ts)
        if is_open:
            return loss_kwh + self.flush()
        if loss_kwh > 0:
            self._pending.append((ts, loss_kwh))
        return 0.0

    def flush(self) -> float:
        total = self.pending_kwh
        self._pending = []
        return total

    def reset(self) -> None:
        self.ignored_kwh = 0.0
        self._pending = []


class DefrostFlagTracker:
    """Compare an optional "defrost active" signal of the heat pump with the
    defrost detected from negative thermal power.

    The flag never changes how energy is booked (that always follows the sign of
    the power); it is a cross check. Per flagged cycle it is noted whether the
    water temperatures showed the defrost (power below the threshold while the
    flag was on, or shortly after it went off). Detected cycles that start without
    the flag are counted as well.
    """

    def __init__(self, threshold_k: float = 0.5, grace_s: float = DEFROST_FLAG_GRACE_S) -> None:
        self.threshold_k = threshold_k
        self.grace_s = grace_s
        self.flag_on = False
        self.flag_cycles = 0
        self.flag_duration_s = 0.0
        self.confirmed = 0
        self.unconfirmed = 0
        self.detected_without_flag = 0
        self._cycle_start: float | None = None
        self._seen_negative = False
        self._last_off_ts: float | None = None
        self._last_unconfirmed = False
        self._pending_detected: float | None = None
        # Per UTC day: [flag cycles, not seen in temperatures, detected without flag].
        # Only the last DEFROST_FLAG_WINDOW_DAYS days are kept (bounded storage).
        self.days: dict[int, list[int]] = {}
        self._last_not_seen_day: int | None = None

    @staticmethod
    def _day_key(ts: float) -> int:
        return int(ts // 86400)

    def _bucket(self, ts: float) -> list[int]:
        key = self._day_key(ts)
        bucket = self.days.get(key)
        if bucket is None:
            bucket = self.days[key] = [0, 0, 0]
            cutoff = key - DEFROST_FLAG_WINDOW_DAYS
            for old in [k for k in self.days if k <= cutoff]:
                del self.days[old]
        return bucket

    def window(self, ts: float) -> tuple[int, int, int]:
        """(cycles, not seen, detected without flag) over the rolling window."""
        first = self._day_key(ts) - DEFROST_FLAG_WINDOW_DAYS + 1
        cycles = not_seen = detected = 0
        for key, (c, u, d) in self.days.items():
            if key >= first:
                cycles += c
                not_seen += u
                detected += d
        return cycles, not_seen, detected

    def window_stats(self, ts: float) -> dict[str, Any]:
        cycles, not_seen, detected = self.window(ts)
        total = cycles + detected
        mismatch = detected / total * 100.0 if total >= DEFROST_FLAG_MIN_CYCLES else None
        return {
            "window_days": DEFROST_FLAG_WINDOW_DAYS,
            "flag_cycles": cycles,
            "not_seen_in_temperatures": not_seen,
            "detected_without_flag": detected,
            "mismatch_pct": None if mismatch is None else round(mismatch, 1),
        }

    def seed(self, ts: float, on: bool) -> None:
        """Take over the current flag state at startup without counting a cycle."""
        self.flag_on = on
        self._cycle_start = ts if on else None
        self._seen_negative = False

    def flag_changed(self, ts: float, on: bool) -> None:
        if on and not self.flag_on:
            if self._pending_detected is not None and ts - self._pending_detected <= self.grace_s:
                # The flag arrived a little after the temperatures showed the defrost.
                self._pending_detected = None
                late = True
            else:
                late = False
            self.flag_on = True
            self.flag_cycles += 1
            self._bucket(ts)[0] += 1
            self._cycle_start = ts
            self._seen_negative = late
        elif not on and self.flag_on:
            self.flag_on = False
            if self._cycle_start is not None:
                self.flag_duration_s += max(0.0, ts - self._cycle_start)
            if self._seen_negative:
                self.confirmed += 1
                self._last_unconfirmed = False
            else:
                self.unconfirmed += 1
                self._last_unconfirmed = True
                self._bucket(ts)[1] += 1
                self._last_not_seen_day = self._day_key(ts)
            self._cycle_start = None
            self._last_off_ts = ts

    def booking_open(self, ts: float) -> bool:
        """True while the signal is on or went off less than the grace period ago."""
        if self.flag_on:
            return True
        return self._last_off_ts is not None and ts - self._last_off_ts <= self.grace_s

    def duration_running_s(self, ts: float) -> float:
        """Total flagged time including a cycle that is still running."""
        running = max(0.0, ts - self._cycle_start) if self.flag_on and self._cycle_start is not None else 0.0
        return self.flag_duration_s + running

    def delta_sample(self, ts: float, delta_t_k: float | None, cycle_started: bool) -> None:
        negative = delta_t_k is not None and delta_t_k <= -self.threshold_k
        if (
            self._pending_detected is not None
            and not self.flag_on
            and ts - self._pending_detected > self.grace_s
        ):
            # No flag followed within the tolerance: now it counts as without flag.
            self.detected_without_flag += 1
            self._bucket(ts)[2] += 1
            self._pending_detected = None
        if self.flag_on:
            if negative:
                self._seen_negative = True
            return
        in_grace = self._last_off_ts is not None and ts - self._last_off_ts <= self.grace_s
        if negative and in_grace and self._last_unconfirmed:
            # The temperatures reacted a little after the flag went off.
            self.unconfirmed = max(0, self.unconfirmed - 1)
            bucket = self.days.get(self._last_not_seen_day) if self._last_not_seen_day is not None else None
            if bucket is not None and bucket[1] > 0:
                bucket[1] -= 1
            self.confirmed += 1
            self._last_unconfirmed = False
        if cycle_started and not in_grace and self._pending_detected is None:
            self._pending_detected = ts

    def info_notes(self, ts: float) -> list[str]:
        """Informational notes on the mismatch over the rolling window.

        Not warnings: the booked energy follows the sign of the power, the flag
        only cross-checks it.
        """
        cycles, not_seen, detected = self.window(ts)
        out: list[str] = []
        if cycles >= DEFROST_FLAG_MIN_CYCLES:
            share = not_seen / cycles * 100.0
            if share > DEFROST_FLAG_MISMATCH_INFO_PCT:
                out.append(f"defrost_flag_without_negative_power:{share:.0f}%")
        total = cycles + detected
        if total >= DEFROST_FLAG_MIN_CYCLES:
            share = detected / total * 100.0
            if share > DEFROST_FLAG_MISMATCH_INFO_PCT:
                out.append(f"negative_power_without_defrost_flag:{share:.0f}%")
        return out

    def to_dict(self) -> dict[str, Any]:
        return {
            "active": self.flag_on,
            "cycles": self.flag_cycles,
            "duration_s_total": round(self.flag_duration_s, 1),
            "confirmed_by_temperatures": self.confirmed,
            "not_seen_in_temperatures": self.unconfirmed,
            "detected_without_flag": self.detected_without_flag,
            "days": {str(k): list(v) for k, v in self.days.items()},
        }

    def restore(self, raw: dict[str, Any] | None) -> None:
        raw = raw or {}
        self.flag_cycles = int(raw.get("cycles", 0) or 0)
        self.flag_duration_s = float(raw.get("duration_s_total", 0.0) or 0.0)
        self.confirmed = int(raw.get("confirmed_by_temperatures", 0) or 0)
        self.unconfirmed = int(raw.get("not_seen_in_temperatures", 0) or 0)
        self.detected_without_flag = int(raw.get("detected_without_flag", 0) or 0)
        # Storage written before the rolling window existed has no "days": the
        # window starts empty and fills up from the next cycles on.
        self.days = {
            int(k): [int(x) for x in v][:3] + [0] * (3 - len(v))
            for k, v in (raw.get("days") or {}).items()
        }

    def reset(self) -> None:
        self.flag_cycles = 0
        self.flag_duration_s = 0.0
        self.confirmed = 0
        self.unconfirmed = 0
        self.detected_without_flag = 0
        self.days = {}
        self._last_not_seen_day = None
        self._pending_detected = None


def reference_cop(outdoor_c: float, points: tuple[tuple[float, float], ...]) -> float | None:
    """Linearly interpolate (and clamp) a manufacturer COP curve.

    ``points`` are ``(outdoor_temp_c, cop)`` pairs sorted by temperature.
    """
    if not points:
        return None
    if outdoor_c <= points[0][0]:
        return points[0][1]
    if outdoor_c >= points[-1][0]:
        return points[-1][1]
    for (t0, c0), (t1, c1) in zip(points, points[1:]):
        if t0 <= outdoor_c <= t1:
            return c0 + (c1 - c0) * (outdoor_c - t0) / (t1 - t0)
    return None


# Stiebel Eltron LWZ 303 Integral, EN 14511, flow temperature 35 degC.
LWZ303_REFERENCE_COP = ((-7.0, 2.7), (2.0, 3.3))


# --- Cumulative counter guard ------------------------------------------------
# A reading below the accepted baseline is either a glitch (e.g. a device that
# reports 0 for a moment after a restart) or a real counter replacement/reset.
# A glitch must never become the new baseline, because the next real reading
# would then be booked as one huge increment. A replacement must eventually be
# accepted, otherwise nothing is booked ever again.
COUNTER_DECREASE_TOLERANCE_KWH = 1e-7
COUNTER_RESET_CONFIRM_S = 3600.0
# A backward step smaller than this share of the baseline is meter flicker (a
# heat meter alternating between two readings), not a replacement candidate.
COUNTER_JITTER_REL = 0.001
# An increment larger than the maximum power over this many hours is booked only
# once the next reading confirms it (does not fall back). The allowance of the
# spike filter grows with the time since the last accepted reading, so after a
# long idle phase a spike would otherwise pass.
METER_JUMP_CONFIRM_H = 0.25
ELECTRICAL_TOLERANCE_KWH = 1.0


@dataclass
class CounterGuard:
    """Decide between glitch and replacement for one cumulative counter.

    ``pending``: lower readings seen since ``since`` (first and latest value).
    ``replaced``: the baseline that was given up by the last confirmed
    replacement. If the counter later jumps back to it in one implausible step,
    the "replacement" was a long glitch after all and is reverted.
    """

    confirm_s: float = COUNTER_RESET_CONFIRM_S
    pending: dict[str, float] | None = None
    replaced: dict[str, float] | None = None
    # A large increment waiting for the next reading: {"value", "since"}.
    jump: dict[str, float] | None = None

    def on_lower(self, value: float, now_ts: float) -> bool:
        """Record a reading below the baseline; True once it is confirmed."""
        if self.pending is None or value < self.pending["last"] - COUNTER_DECREASE_TOLERANCE_KWH:
            self.pending = {"first": value, "last": value, "since": now_ts}
        else:
            self.pending["last"] = value
        return self.is_confirmed(now_ts)

    def is_confirmed(self, now_ts: float) -> bool:
        return self.pending is not None and now_ts - self.pending["since"] >= self.confirm_s

    def clear_pending(self) -> None:
        self.pending = None

    def confirm(self, old_baseline: float, now_ts: float) -> dict[str, float]:
        """Accept the replacement; returns the pending window that led to it."""
        window = dict(self.pending or {})
        self.pending = None
        self.replaced = {"old_baseline": old_baseline, "at": now_ts}
        return window

    def revert_baseline(self, value: float) -> float | None:
        """Old baseline if ``value`` is back at it after a confirmed replacement."""
        if self.replaced is None:
            return None
        old = self.replaced["old_baseline"]
        if value >= old - COUNTER_DECREASE_TOLERANCE_KWH:
            self.replaced = None
            return old
        return None

    def to_dict(self) -> dict[str, Any]:
        return {"pending": self.pending, "replaced": self.replaced, "jump": self.jump}

    @classmethod
    def from_dict(cls, raw: Any) -> "CounterGuard":
        guard = cls()
        if isinstance(raw, dict):
            pending = raw.get("pending")
            replaced = raw.get("replaced")
            guard.pending = dict(pending) if isinstance(pending, dict) else None
            guard.replaced = dict(replaced) if isinstance(replaced, dict) else None
            jump = raw.get("jump")
            guard.jump = dict(jump) if isinstance(jump, dict) else None
        return guard


# --- Heat per compressor run ------------------------------------------------
# Readings taken at the start and end of a run. ``meter`` is the accepted heat
# meter reading (kWh), ``calc`` the cumulative self-calculated net heat (heat
# minus defrost loss, kWh), ``calc_loss`` the cumulative self-calculated defrost
# loss (kWh), ``defrost_count``/``defrost_s`` the cumulative defrost counters.
# Any of them may be None when not available.
RUN_READINGS = ("meter", "calc", "calc_loss", "defrost_count", "defrost_s")
# Counters that grow steadily: between two samples they are interpolated to the
# event time. The defrost counters only change in steps and keep the last value.
RUN_INTERPOLATED = ("meter", "calc", "calc_loss")
# Heat source of a run, the same values as the thermal mode (const.THERMAL_MODES):
#   "meter"               - heat meter difference
#   "meter_minus_defrost" - heat meter difference minus the defrost loss difference
#   "calculated"          - self-calculated net heat difference
RUN_HEAT_METER = "meter"
RUN_HEAT_METER_MINUS_DEFROST = "meter_minus_defrost"
RUN_HEAT_CALCULATED = "calculated"
# Samples kept in memory to place late status changes in time. Not persisted.
RUN_SAMPLE_WINDOW_S = 1200.0
RUN_SAMPLE_MAX = 2000


class RunTracker:
    """Heat delivered per compressor run, from counter differences.

    ``start`` stores the time and the counter readings when the compressor
    starts; ``stop`` forms the differences. Runs shorter than
    ``min_duration_s`` are discarded. The newest ``max_runs`` runs are kept,
    newest first. Defrosts during a run stay included in the heat (the meter
    counts net heat anyway); their number and duration are listed per run.
    """

    def __init__(self, min_duration_s: float = 120.0, max_runs: int = 20) -> None:
        self.min_duration_s = max(0.0, float(min_duration_s))
        self.max_runs = max(1, int(max_runs))
        self.active: dict[str, Any] | None = None
        self.runs: list[dict[str, Any]] = []
        self.discarded = 0
        self._samples: list[tuple[float, dict[str, float | None], bool]] = []

    @property
    def last(self) -> dict[str, Any] | None:
        return self.runs[0] if self.runs else None

    def record_sample(
        self, ts: float, readings: dict[str, float | None], counter_update: bool = False
    ) -> None:
        """Remember the readings at ``ts``.

        ``counter_update`` marks a report of the heat meter or of a calculation
        input: only such a sample shows the counter after a point in time.
        """
        self._samples.append((ts, {key: readings.get(key) for key in RUN_READINGS}, counter_update))
        cutoff = ts - RUN_SAMPLE_WINDOW_S
        first_in = next(
            (i for i, sample in enumerate(self._samples) if sample[0] >= cutoff), len(self._samples)
        )
        # Keep the last counter report before the window (the anchor for
        # interpolating a status that is still inside it) and the last sample before it.
        keep_from = max(first_in - 1, 0)
        for i in range(first_in - 1, -1, -1):
            if self._samples[i][2]:
                keep_from = i
                break
        keep_from = max(keep_from, len(self._samples) - RUN_SAMPLE_MAX)
        if keep_from > 0:
            del self._samples[:keep_from]

    def reading_at(self, ts: float) -> tuple[dict[str, float | None] | None, bool]:
        """Counter readings at the time ``ts`` (a status change, not its arrival).

        Returns ``(readings, bracketed)``. ``readings`` is None when no sample is
        older than ``ts``. ``bracketed`` is True when a counter report (meter or
        calculation input) arrived at or after ``ts`` as well; then meter and calc
        are interpolated between the last counter report before ``ts`` and that
        one. Without it they are the last known values.
        """
        before: tuple[float, dict[str, float | None], bool] | None = None
        before_counter: tuple[float, dict[str, float | None], bool] | None = None
        after: tuple[float, dict[str, float | None], bool] | None = None
        for sample in self._samples:
            if sample[0] <= ts:
                before = sample
                if sample[2]:
                    before_counter = sample
            elif sample[2]:
                after = sample
                break
        if before is None:
            return None, False
        readings: dict[str, float | None] = dict(before[1])
        if after is None or before_counter is None:
            return readings, False
        t0, values0, _ = before_counter
        t1, values1, _ = after
        frac = (ts - t0) / (t1 - t0) if t1 > t0 else 0.0
        for key in RUN_INTERPOLATED:
            a, b = values0.get(key), values1.get(key)
            if a is not None and b is not None:
                readings[key] = a + (b - a) * frac
        return readings, True

    def start(self, ts: float, iso: str, readings: dict[str, float | None]) -> None:
        self.active = {
            "start_ts": ts,
            "start": iso,
            **{key: readings.get(key) for key in RUN_READINGS},
        }

    def cancel(self) -> None:
        """Drop the running run (e.g. the stop was missed during a restart)."""
        if self.active is not None:
            self.active = None
            self.discarded += 1

    def stop(
        self,
        ts: float,
        iso: str,
        readings: dict[str, float | None],
        heat_source: str = RUN_HEAT_METER,
    ) -> dict[str, Any] | None:
        """End the active run; return the stored run, or None if discarded.

        ``heat_source`` selects the heat of the run (the thermal mode): the meter
        difference, the meter difference minus the defrost loss, or the
        self-calculated net heat. The meter difference is always stored as
        ``meter_heat_kwh`` when it is known, for comparison.

        A run is discarded (never booked with a zero or missing value) when it is
        shorter than the minimum, when a counter of the chosen source is missing
        at either end, when a counter is known at only one end, or when the heat
        is negative (e.g. the meter was replaced or reset during the run).
        """
        active, self.active = self.active, None
        if active is None:
            return None
        duration_s = ts - float(active["start_ts"])
        if duration_s < self.min_duration_s:
            self.discarded += 1
            return None

        def diff(key: str) -> float | None:
            begin, end = active.get(key), readings.get(key)
            if begin is None or end is None:
                return None
            return float(end) - float(begin)

        # The meter does not matter for a calculated run: its absence must not
        # discard a run whose heat comes from the calculation.
        skip = {"meter"} if heat_source == RUN_HEAT_CALCULATED else set()
        one_sided = any(
            (active.get(key) is None) != (readings.get(key) is None)
            for key in RUN_READINGS if key not in skip
        )
        meter = diff("meter")
        calc = diff("calc")
        if heat_source == RUN_HEAT_CALCULATED:
            heat = calc
        elif heat_source == RUN_HEAT_METER_MINUS_DEFROST:
            loss = diff("calc_loss")
            heat = None if meter is None or loss is None else meter - loss
        else:
            heat = meter
        if one_sided or heat is None or heat < 0:
            self.discarded += 1
            return None
        defrost_count = diff("defrost_count")
        defrost_s = diff("defrost_s")
        run: dict[str, Any] = {
            "start": active["start"],
            "end": iso,
            "duration_min": round(duration_s / 60.0, 1),
            "heat_source": heat_source,
            "heat_kwh": round(heat, 3),
            "meter_heat_kwh": None if meter is None else round(meter, 3),
            "calc_heat_kwh": None if calc is None else round(calc, 3),
        }
        if defrost_count is not None:
            run["defrost_count"] = max(0, int(round(defrost_count)))
        if defrost_s is not None:
            run["defrost_min"] = round(max(0.0, defrost_s) / 60.0, 1)
        self.runs.insert(0, run)
        del self.runs[self.max_runs:]
        return run

    def to_dict(self) -> dict[str, Any]:
        return {"active": self.active, "runs": self.runs, "discarded": self.discarded}

    def restore(self, raw: dict[str, Any] | None) -> None:
        raw = raw or {}
        active = raw.get("active")
        self.active = dict(active) if isinstance(active, dict) and "start_ts" in active else None
        self.runs = [dict(run) for run in (raw.get("runs") or []) if isinstance(run, dict)][: self.max_runs]
        self.discarded = int(raw.get("discarded", 0) or 0)
