"""Validators. Each takes one requirement and the decoded log and returns findings.

Every Finding carries the requirement ID it violates, which is the traceability link from a
detected problem back to the line in the spec that defines "correct".
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd
from cantools.database.can import Database

from canval.parse import decode, load_dbcs, read_frames
from canval.spec import REF, Requirement, Spec

WINDOW_S = 1.0  # jitter is judged per 1 s window so a finding says *when*, not just "somewhere"


@dataclass
class Finding:
    req_id: str
    check: str
    t_start: float
    t_end: float
    observed: str
    expected: str


@dataclass
class Result:
    req_id: str
    title: str
    status: str  # PASS / FAIL
    findings: list[Finding]
    stats: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return asdict(self)


class Log:
    """Frames + decoded signals with fast per-message / per-signal lookup."""

    def __init__(self, frames: pd.DataFrame, dbcs: dict[str, Database]):
        self.frames = frames
        self.dbcs = dbcs
        self.signals = decode(frames, dbcs)
        self.t0 = float(frames["timestamp"].min())
        self.t1 = float(frames["timestamp"].max())
        self._sig = {
            k: (g["timestamp"].to_numpy(), g["value"].to_numpy())
            for k, g in self.signals.groupby(["channel", "message", "signal"], observed=True)
        }
        self._frm = dict(list(frames.groupby(["channel", "arbitration_id"])))

    @classmethod
    def load(cls, log_path: str | Path, spec: Spec) -> Log:
        return cls(read_frames(log_path), load_dbcs(spec.buses))

    def series(self, bus: str, msg: str, sig: str) -> tuple[np.ndarray, np.ndarray]:
        empty = np.array([], dtype=float)
        return self._sig.get((bus, msg, sig), (empty, empty))

    def message_frames(self, bus: str, msg: str) -> pd.DataFrame:
        fid = self.dbcs[bus].get_message_by_name(msg).frame_id
        return self._frm.get((bus, fid), self.frames.iloc[:0])


# ----------------------------------------------------------------------------- helpers


def _runs(mask: np.ndarray) -> list[tuple[int, int]]:
    """Index ranges [i, j] (inclusive) of consecutive True values."""
    m = np.concatenate([[False], mask.astype(bool), [False]])
    d = np.diff(m.astype(int))
    return list(zip(np.flatnonzero(d == 1), np.flatnonzero(d == -1) - 1, strict=True))


def eval_expr(log: Log, expr: str, bus: str, on: np.ndarray | None = None):
    """Evaluate an expression over signals, e.g. "SPEED.SPEED > 10".

    Different messages arrive at different times, so each referenced signal is sampled at the
    evaluation timestamps with its most recent value (an as-of join). Returns (timestamps, mask);
    timestamps before every referenced signal has been seen once are dropped.
    """
    refs = {}

    def sub(m):
        key = (m.group(1) or bus, m.group(2), m.group(3))
        refs.setdefault(key, f"c{len(refs)}")
        return refs[key]

    py = REF.sub(sub, expr)
    if on is None:
        on = np.unique(np.concatenate([log.series(*k)[0] for k in refs]))
    df = pd.DataFrame({"timestamp": np.asarray(on, dtype=float)})
    for key, col in refs.items():
        t, v = log.series(*key)
        df = pd.merge_asof(df, pd.DataFrame({"timestamp": t, col: v}), on="timestamp")
    df = df.dropna()
    if df.empty:
        return df["timestamp"].to_numpy(), np.zeros(0, dtype=bool)
    return df["timestamp"].to_numpy(), df.eval(py).to_numpy(dtype=bool)


def _when_mask(req: Requirement, log: Log, t: np.ndarray) -> np.ndarray:
    if not req.when:
        return np.ones(len(t), dtype=bool)
    tw, mw = eval_expr(log, req.when, req.bus, on=t)
    return np.isin(t, tw[mw])


# ----------------------------------------------------------------------------- validators


def check_timing(req: Requirement, log: Log) -> tuple[list[Finding], dict]:
    t = log.message_frames(req.bus, req.message)["timestamp"].to_numpy()
    if len(t) < 2:
        return [Finding(req.id, "missing", log.t0, log.t1, f"{len(t)} frames", "periodic")], {}
    dt = np.diff(t) * 1000
    dev = np.abs(dt - req.cycle_ms)
    stats = {
        "n": int(len(t)),
        "mean_ms": float(dt.mean()),
        "p95_ms": float(np.percentile(dt, 95)),
        "max_ms": float(dt.max()),
        "jitter_p95_ms": float(np.percentile(dev, 95)),
        "dt_ms": dt.round(3).tolist(),
    }
    out = []
    if abs(stats["mean_ms"] - req.cycle_ms) > req.tolerance_ms:
        out.append(
            Finding(
                req.id,
                "cycle",
                t[0],
                t[-1],
                f"mean {stats['mean_ms']:.2f} ms",
                f"{req.cycle_ms} +- {req.tolerance_ms} ms",
            )
        )
    win = ((t[1:] - log.t0) // WINDOW_S).astype(int)
    p95 = pd.Series(dev).groupby(win).quantile(0.95)
    bad = p95[p95 > req.tolerance_ms]
    # merge adjacent bad windows into one finding
    for i, j in _runs(np.isin(np.arange(win.max() + 1), bad.index)):
        out.append(
            Finding(
                req.id,
                "jitter",
                log.t0 + i * WINDOW_S,
                log.t0 + (j + 1) * WINDOW_S,
                f"window p95 |dt-cycle| up to {bad.loc[i:j].max():.1f} ms",
                f"<= {req.tolerance_ms} ms",
            )
        )
    return out, stats


def check_dropout(req: Requirement, log: Log) -> list[Finding]:
    t = log.message_frames(req.bus, req.message)["timestamp"].to_numpy()
    if len(t) == 0:
        return [Finding(req.id, "missing", log.t0, log.t1, "0 frames", "message present")]
    edges = np.concatenate([[log.t0], t, [log.t1]])  # a message that stops early is a dropout too
    gaps = np.diff(edges) * 1000
    return [
        Finding(
            req.id,
            "dropout",
            edges[i],
            edges[i + 1],
            f"gap {gaps[i]:.1f} ms",
            f"<= {req.max_gap_ms} ms",
        )
        for i in np.flatnonzero(gaps > req.max_gap_ms)
    ]


def check_range(req: Requirement, log: Log) -> list[Finding]:
    t, v = log.series(req.bus, req.message, req.signal)
    lo, hi = req.range
    bad = ((v < lo) | (v > hi)) & _when_mask(req, log, t)
    return [
        Finding(
            req.id,
            "range",
            t[i],
            t[j],
            f"{v[i : j + 1].min():g}..{v[i : j + 1].max():g}",
            f"[{lo:g}, {hi:g}]",
        )
        for i, j in _runs(bad)
    ]


def check_unit(req: Requirement, log: Log) -> list[Finding]:
    sig = log.dbcs[req.bus].get_message_by_name(req.message).get_signal_by_name(req.signal)
    if (sig.unit or "") == req.unit:
        return []
    return [Finding(req.id, "unit", log.t0, log.t1, f"DBC unit {sig.unit!r}", repr(req.unit))]


def check_counter(req: Requirement, log: Log) -> list[Finding]:
    """A rolling counter must step by exactly +1 modulo 2^bits. 0 = repeated/stuck, >1 = lost."""
    bits = log.dbcs[req.bus].get_message_by_name(req.message).get_signal_by_name(req.counter).length
    t, c = log.series(req.bus, req.message, req.counter)
    step = np.diff(c.astype(int)) % (1 << bits)
    out = []
    for i, j in _runs(step != 1):
        steps = pd.Series(step[i : j + 1]).value_counts().sort_index()
        desc = ", ".join(f"step {k} x{n}" for k, n in steps.items())
        out.append(Finding(req.id, "counter", t[i], t[j + 1], desc, "step +1"))
    return out


def toyota_checksum(frame_id: int, data: bytes) -> int:
    """Toyota: (sum of ID bytes + payload length + sum of payload bytes except the last) & 0xFF."""
    return (sum(frame_id.to_bytes(4, "big")) + len(data) + sum(data[:-1])) & 0xFF


def check_checksum(req: Requirement, log: Log) -> list[Finding]:
    msg = log.dbcs[req.bus].get_message_by_name(req.message)
    sig = msg.get_signal_by_name(req.checksum["signal"])
    if (sig.start, sig.length, sig.byte_order) != (8 * msg.length - 1, 8, "big_endian"):
        raise ValueError(f"{req.id}: toyota checksum must be the last byte")
    f = log.message_frames(req.bus, req.message)
    t = f["timestamp"].to_numpy()
    bad = np.array([toyota_checksum(msg.frame_id, d) != d[-1] for d in f["data"]], dtype=bool)
    return [
        Finding(req.id, "checksum", t[i], t[j], f"{j - i + 1} bad frame(s)", "toyota checksum")
        for i, j in _runs(bad)
    ]


def check_frozen(req: Requirement, log: Log) -> list[Finding]:
    t, v = log.series(req.bus, req.message, req.signal)
    if len(t) == 0:
        return []
    cond = _when_mask(req, log, t)
    # a new run starts whenever the value changes or the condition is off
    run = np.cumsum(np.concatenate([[True], (np.diff(v) != 0) | ~cond[1:]]))
    out = []
    for _, idx in pd.Series(np.arange(len(t))).groupby(run):
        i, j = idx.iloc[0], idx.iloc[-1]
        if cond[i] and t[j] - t[i] > req.frozen_max_s:
            out.append(
                Finding(
                    req.id,
                    "frozen",
                    t[i],
                    t[j],
                    f"{v[i]:g} for {t[j] - t[i]:.2f} s",
                    f"<= {req.frozen_max_s} s",
                )
            )
    return out


def check_rule(req: Requirement, log: Log) -> list[Finding]:
    a, arrow, b = req.rule.partition("->")
    violation = f"({a}) & ~({b})" if arrow else f"~({a})"
    t, bad = eval_expr(log, violation, req.bus)
    out = []
    for i, j in _runs(bad):
        end = t[min(j + 1, len(t) - 1)]  # violation lasts until the next good sample
        if end - t[i] >= req.min_duration_s:
            out.append(
                Finding(
                    req.id,
                    "rule",
                    t[i],
                    end,
                    f"violated {j - i + 1} sample(s), {end - t[i]:.3f} s",
                    req.rule,
                )
            )
    return out


CHECKS = {
    "dropout": check_dropout,
    "range": check_range,
    "unit": check_unit,
    "counter": check_counter,
    "checksum": check_checksum,
    "frozen": check_frozen,
    "rule": check_rule,
}


def validate(spec: Spec, log: Log) -> list[Result]:
    results = []
    for req in spec.requirements:
        findings, stats = [], {}
        for check in req.checks():
            if check == "timing":
                f, stats = check_timing(req, log)
            else:
                f = CHECKS[check](req, log)
            findings += f
        status = "FAIL" if findings else "PASS"
        results.append(Result(req.id, req.title, status, findings, stats))
    return results
