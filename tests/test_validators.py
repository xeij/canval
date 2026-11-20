"""One known-answer test (or a few) per validator, on hand-made logs."""

import pytest
from helpers import cmd, make_log, req, status, stream

from canval import validators as V


def checks(findings):
    return [f.check for f in findings]


# ----------------------------------------------------------------------------- checksum


def test_toyota_checksum_real_frame():
    # A real STEERING_LKA (0x2E4) frame from the RAV4 log: 0x02+0xE4 + len 5 + 0x86 = 369 -> 0x71
    assert V.toyota_checksum(0x2E4, bytes.fromhex("8600000071")) == 0x71


def test_checksum_flags_only_the_corrupted_frame(tmp_path):
    rows = stream(t1=1.0)
    rows[42] = status(rows[42][0], counter=42 % 16, bad_checksum=True)
    log = make_log(tmp_path, rows)
    f = V.check_checksum(req(message="STATUS", checksum={"signal": "CHECKSUM"}), log)
    assert len(f) == 1 and f[0].t_start == pytest.approx(0.42)
    assert f[0].observed == "1 bad frame(s)"


# ----------------------------------------------------------------------------- timing


TIMING = dict(message="STATUS", cycle_ms=10, tolerance_ms=3, max_gap_ms=50)


def test_timing_clean_passes(tmp_path):
    f, stats = V.check_timing(req(**TIMING), make_log(tmp_path, stream()))
    assert f == []
    assert stats["mean_ms"] == pytest.approx(10, abs=0.01)
    assert stats["max_ms"] == pytest.approx(10, abs=0.01)


def test_jitter_is_localised_to_its_window(tmp_path):
    rows = stream()
    # between 1.0 s and 2.0 s, every other frame is 6 ms late -> gaps alternate 16 ms / 4 ms
    rows = [(t + 0.006 if 1.0 <= t < 2.0 and i % 2 else t, *r) for i, (t, *r) in enumerate(rows)]
    f, stats = V.check_timing(req(**TIMING), make_log(tmp_path, rows))
    assert checks(f) == ["jitter"]
    assert (f[0].t_start, f[0].t_end) == pytest.approx((1.0, 2.0))
    assert stats["mean_ms"] == pytest.approx(10, abs=0.1)  # the mean alone would not notice


def test_wrong_cycle_time(tmp_path):
    f, _ = V.check_timing(req(**TIMING), make_log(tmp_path, stream(period=0.02)))
    assert "cycle" in checks(f)


# ----------------------------------------------------------------------------- dropout


def test_dropout_gap(tmp_path):
    rows = [r for r in stream() if not 1.0 <= r[0] < 1.1]
    f = V.check_dropout(req(**TIMING), make_log(tmp_path, rows))
    assert len(f) == 1
    assert (f[0].t_start, f[0].t_end) == pytest.approx((0.99, 1.1))


def test_message_that_stops_early_is_a_dropout(tmp_path):
    rows = stream(t1=2.0) + [cmd(3.0)]  # log continues to 3.0 s, STATUS stops at 1.99 s
    f = V.check_dropout(req(**TIMING), make_log(tmp_path, rows))
    assert len(f) == 1 and f[0].t_end == pytest.approx(3.0)


def test_missing_message(tmp_path):
    f = V.check_dropout(req(message="CMD", max_gap_ms=50), make_log(tmp_path, stream()))
    assert checks(f) == ["missing"]


# ----------------------------------------------------------------------------- range / unit


def test_range_groups_consecutive_violations(tmp_path):
    rows = stream(t1=1.0)
    for i in (50, 51, 52):
        rows[i] = status(rows[i][0], speed=260, counter=i % 16)
    f = V.check_range(
        req(message="STATUS", signal="SPEED", range=(0, 250)), make_log(tmp_path, rows)
    )
    assert len(f) == 1
    assert (f[0].t_start, f[0].t_end) == pytest.approx((0.50, 0.52))
    assert f[0].observed == "260..260"


def test_range_respects_when_condition(tmp_path):
    rows = stream(t1=1.0)
    rows[50] = status(rows[50][0], speed=260, active=0, counter=50 % 16)
    r = req(message="STATUS", signal="SPEED", range=(0, 250), when="STATUS.ACTIVE == 1")
    assert V.check_range(r, make_log(tmp_path, rows)) == []


def test_unit_mismatch(tmp_path):
    log = make_log(tmp_path, stream(t1=0.1))
    assert V.check_unit(req(message="STATUS", signal="SPEED", unit="km/h"), log) == []
    assert checks(V.check_unit(req(message="STATUS", signal="SPEED", unit="mph"), log)) == ["unit"]


# ----------------------------------------------------------------------------- counter


def test_counter_wraps_cleanly(tmp_path):
    log = make_log(tmp_path, stream(t1=1.0))  # 100 frames, 4-bit counter wraps 6 times
    assert V.check_counter(req(message="STATUS", counter="COUNTER"), log) == []


def test_counter_skip_and_stuck(tmp_path):
    rows = stream(t1=1.0)
    del rows[20]  # counter 3 -> 5: a lost frame
    for i in range(60, 70):  # counter repeats 12 for ten frames: stuck
        rows[i] = status(rows[i][0], counter=12)
    f = V.check_counter(req(message="STATUS", counter="COUNTER"), make_log(tmp_path, rows))
    assert [x.observed for x in f][0] == "step 2 x1"
    # ten repeats of 12, then the counter resumes at 7: (7 - 12) mod 16 = 11
    assert f[1].observed == "step 0 x10, step 11 x1"


# ----------------------------------------------------------------------------- frozen


def test_frozen_signal(tmp_path):
    rows = [
        status(t, speed=50 + (i % 7) * 0.01 if not 1.0 <= t < 2.0 else 50.0, counter=i % 16)
        for i, (t, *_) in enumerate(stream())
    ]
    f = V.check_frozen(
        req(message="STATUS", signal="SPEED", frozen_max_s=0.5), make_log(tmp_path, rows)
    )
    assert len(f) == 1 and f[0].t_end - f[0].t_start == pytest.approx(1.0, abs=0.02)


def test_frozen_ignored_when_condition_false(tmp_path):
    rows = stream(speed=5.0)  # constant, but below the 10 km/h condition
    r = req(message="STATUS", signal="SPEED", frozen_max_s=0.5, when="STATUS.SPEED > 10")
    assert V.check_frozen(r, make_log(tmp_path, rows)) == []


# ----------------------------------------------------------------------------- cross-signal rule


def test_rule_implication(tmp_path):
    rows = [
        status(t, speed=20.0 if 1.0 <= t < 1.2 else 50.0, counter=i % 16)
        for i, (t, *_) in enumerate(stream())
    ]
    f = V.check_rule(req(rule="STATUS.ACTIVE == 1 -> STATUS.SPEED > 25"), make_log(tmp_path, rows))
    assert len(f) == 1
    assert (f[0].t_start, f[0].t_end) == pytest.approx((1.0, 1.2))


def test_rule_across_messages_uses_latest_values(tmp_path):
    # ACTIVE goes to 0 at 1.0 s; a torque command at 1.5 s while inactive violates the rule
    rows = [status(t, active=int(t < 1.0), counter=i % 16) for i, (t, *_) in enumerate(stream())]
    rows += [cmd(0.5, torque=0), cmd(1.5, torque=100), cmd(1.6, torque=0)]
    f = V.check_rule(req(rule="STATUS.ACTIVE == 0 -> CMD.TORQUE == 0"), make_log(tmp_path, rows))
    assert len(f) == 1
    assert (f[0].t_start, f[0].t_end) == pytest.approx((1.5, 1.6))


def test_rule_debounce(tmp_path):
    rows = stream(t1=1.0)
    rows[50] = status(rows[50][0], speed=20.0, counter=50 % 16)  # one 10 ms sample
    rule = "STATUS.ACTIVE == 1 -> STATUS.SPEED > 25"
    log = make_log(tmp_path, rows)
    assert len(V.check_rule(req(rule=rule), log)) == 1
    assert V.check_rule(req(rule=rule, min_duration_s=0.05), log) == []
