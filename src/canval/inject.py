"""Fault injection: make synthetic "software releases" from a clean log, with ground truth.

Each fault is a realistic integration bug applied to the real frames:

  drop          frames of one message missing for a while (sender task starved, bus-off)
  jitter        a message's timestamps scattered around their schedule (scheduler load)
  out_of_range  a signal glitches outside its allowed range for a few frames
  stuck_counter the rolling counter stops incrementing (sender stuck re-sending a buffer)
  frozen        a signal keeps its last value while the rest of the frame updates
  bad_checksum  1-2 payload bits flipped without updating the checksum (corruption)
  implausible   an in-range but wrong value that only a cross-signal rule can catch

Magnitudes are drawn at random from realistic ranges, so some faults land below the spec's
thresholds. Those are counted as misses: that is the point of measuring detection.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass

import numpy as np
import pandas as pd
from cantools.database.can import Message

from canval.spec import Spec
from canval.validators import Log, eval_expr, toyota_checksum, validate

TYPES = ["drop", "jitter", "out_of_range", "stuck_counter", "frozen", "bad_checksum", "implausible"]

# implausible-value scenarios: (bus, message, signal, wrong value, only where this holds)
IMPLAUSIBLE = [
    ("can0", "SPEED", "SPEED", 15.0, None),
    ("can0_tx", "STEERING_LKA", "STEER_TORQUE_CMD", 300, "STEERING_LKA.STEER_REQUEST == 0"),
    ("can0_tx", "ACC_CONTROL", "ACCEL_CMD", 0.5, "can0:PCM_CRUISE.CRUISE_ACTIVE == 0"),
]

# which spec check is expected to catch each fault type
EXPECTED_CHECK = {
    "drop": "dropout",
    "jitter": "timing",
    "out_of_range": "range",
    "stuck_counter": "counter",
    "frozen": "frozen",
    "bad_checksum": "checksum",
    "implausible": "rule",
}


@dataclass
class Fault:
    id: str
    release: str
    type: str
    bus: str
    message: str
    signal: str | None
    t_start: float
    t_end: float
    params: dict
    expected_reqs: list[str]  # detected = a finding on one of these overlaps the fault
    related_reqs: list[str]  # side effects on these count as true positives, not false alarms
    frames_affected: int

    def to_dict(self) -> dict:
        return asdict(self)


def set_signal(msg: Message, data: bytes, signal: str, value: float) -> bytes:
    """Change one signal, keeping every other bit (including bits the DBC doesn't describe)."""
    old = msg.decode(data, decode_choices=False)
    a = msg.encode(old, strict=False)
    b = msg.encode({**old, signal: value}, strict=False)
    return bytes(x ^ y ^ z for x, y, z in zip(data, a, b, strict=True))


def fix_checksum(msg: Message, data: bytes) -> bytes:
    """Recompute a Toyota checksum the way the sending ECU would, if the message has one."""
    try:
        sig = msg.get_signal_by_name("CHECKSUM")
    except KeyError:
        return data
    if (sig.start, sig.length) != (8 * msg.length - 1, 8):
        return data
    return data[:-1] + bytes([toyota_checksum(msg.frame_id, data)])


def _phys_limits(msg: Message, signal: str) -> tuple[float, float]:
    s = msg.get_signal_by_name(signal)
    lo_raw, hi_raw = (
        (-(1 << (s.length - 1)), (1 << (s.length - 1)) - 1)
        if s.is_signed
        else (0, (1 << s.length) - 1)
    )
    return lo_raw * s.scale + s.offset, hi_raw * s.scale + s.offset


def _targets(spec: Spec, log: Log, ftype: str, skip: set[str]) -> list[dict]:
    """Everything in the spec a fault of this type could be aimed at.

    Requirements in `skip` (already failing on the clean log) are not targeted: a violation that
    is present everywhere already would mask the injected one.
    """
    if ftype == "implausible":
        out = []
        for bus, msg, sig, value, where in IMPLAUSIBLE:
            rules = [
                r.id
                for r in spec.requirements
                if r.rule and any(ref[1:] == (msg, sig) for ref in r.refs())
            ]
            out.append(
                dict(bus=bus, message=msg, signal=sig, value=value, where=where, expected=rules)
            )
        return out
    check = EXPECTED_CHECK[ftype]
    out = []
    for r in spec.requirements:
        if check not in r.checks() or r.id in skip:
            continue
        t = dict(bus=r.bus, message=r.message, signal=r.signal, where=r.when, expected=[r.id])
        if ftype == "out_of_range":
            lo, hi = r.range
            plo, phi = _phys_limits(log.dbcs[r.bus].get_message_by_name(r.message), r.signal)
            if plo >= lo and phi <= hi:
                continue  # the raw bits cannot represent an out-of-range value
            t.update(range=(lo, hi), phys=(plo, phi))
        if ftype == "stuck_counter":
            t["signal"] = r.counter
        out.append(t)
    return out


def _related(spec: Spec, bus: str, message: str) -> list[str]:
    return [
        r.id
        for r in spec.requirements
        if (r.bus == bus and r.message == message)
        or any(ref[0] == bus and ref[1] == message for ref in r.refs())
    ]


def inject(
    log: Log, spec: Spec, release: str, types: list[str], seed: int, skip: set[str] = frozenset()
):
    """Return (faulted frames, list of Fault)."""
    rng = np.random.default_rng(seed)
    frames = log.frames.copy()
    data = frames["data"].tolist()
    ts = frames["timestamp"].to_numpy().copy()
    drop = np.zeros(len(frames), dtype=bool)
    # one fault per time slot so faults in a release don't overlap
    n_slots = len(types)
    slot_len = (log.t1 - log.t0 - 2.0) / n_slots
    free = list(rng.permutation(n_slots))
    faults = []

    for k, ftype in enumerate(rng.permutation(types)):
        cands = _targets(spec, log, ftype, skip)
        for attempt in range(100):
            tgt = cands[rng.integers(len(cands))]
            slot = free[attempt % len(free)]
            dur = {
                "drop": rng.uniform(0.05, 0.5),
                "jitter": rng.uniform(1.0, 3.0),
                "out_of_range": rng.uniform(0.01, 0.2),
                "stuck_counter": rng.uniform(0.1, 1.0),
                "frozen": rng.uniform(0.3, 2.0),
                "bad_checksum": rng.uniform(0.0, 0.1),
                "implausible": rng.uniform(0.1, 1.0),
            }[ftype]
            t_s = log.t0 + 1.0 + slot * slot_len + rng.uniform(0, slot_len - dur)
            t_e = t_s + dur
            msg = log.dbcs[tgt["bus"]].get_message_by_name(tgt["message"])
            sel = (
                (
                    (frames["channel"] == tgt["bus"])
                    & (frames["arbitration_id"] == msg.frame_id)
                    & (ts >= t_s)
                    & (ts <= t_e)
                    & ~drop
                )
                .to_numpy()
                .copy()
            )
            if tgt.get("where"):
                tw, mw = eval_expr(log, tgt["where"], tgt["bus"], on=ts[sel])
                sel[np.flatnonzero(sel)] = np.isin(ts[sel], tw[mw])
            idx = np.flatnonzero(sel)
            if len(idx):
                break
        else:
            raise RuntimeError(f"could not place a {ftype} fault")
        free.remove(slot)
        params: dict = {"duration_s": round(dur, 3)}

        if ftype == "drop":
            drop[idx] = True
        elif ftype == "jitter":
            sigma = rng.uniform(2.0, 8.0)
            params["sigma_ms"] = round(sigma, 2)
            new = ts[idx] + rng.normal(0, sigma / 1000, len(idx))
            ts[idx] = np.maximum.accumulate(new)  # one sender's frames stay in FIFO order
        elif ftype == "bad_checksum":
            flips = int(rng.integers(1, 3))
            params["bit_flips"] = flips
            for i in idx:
                b = bytearray(data[i])
                for bit in rng.choice(8 * len(b), flips, replace=False):
                    b[bit // 8] ^= 1 << (bit % 8)
                data[i] = bytes(b)
        else:
            if ftype == "out_of_range":
                lo, hi = tgt["range"]
                plo, phi = tgt["phys"]
                sig = msg.get_signal_by_name(tgt["signal"])
                above = phi > hi and (plo >= lo or rng.random() < 0.5)
                excess = rng.uniform(0.01, 0.2) * (hi - lo)
                # work in raw integer counts so the encoded value really is out of range
                off, step = sig.offset, sig.scale
                rlo, rhi = (plo - off) / step, (phi - off) / step
                if above:
                    raw = min(
                        max(np.ceil((hi + excess - off) / step), np.floor((hi - off) / step) + 1),
                        rhi,
                    )
                else:
                    raw = max(
                        min(np.floor((lo - excess - off) / step), np.ceil((lo - off) / step) - 1),
                        rlo,
                    )
                value = round(raw) * sig.scale + sig.offset
                params["value"] = round(float(value), 3)
            elif ftype == "implausible":
                value = tgt["value"]
                params["value"] = value
            else:  # stuck_counter, frozen: hold the value of the first affected frame
                value = msg.decode(data[idx[0]], decode_choices=False)[tgt["signal"]]
                params["held_value"] = float(value)
            for i in idx:
                data[i] = fix_checksum(msg, set_signal(msg, data[i], tgt["signal"], value))

        faults.append(
            Fault(
                id=f"{release}-F{k + 1:02d}",
                release=release,
                type=ftype,
                bus=tgt["bus"],
                message=tgt["message"],
                signal=tgt.get("signal")
                if ftype not in ("drop", "jitter", "bad_checksum")
                else None,
                t_start=float(ts[idx].min()),
                t_end=float(ts[idx].max()),
                params=params,
                expected_reqs=tgt["expected"],
                related_reqs=_related(spec, tgt["bus"], tgt["message"]),
                frames_affected=int(len(idx)),
            )
        )

    out = frames.assign(timestamp=ts, data=data)[~drop]
    out = out.sort_values("timestamp", kind="stable").reset_index(drop=True)
    return out, sorted(faults, key=lambda f: f.t_start)


RELEASES = {"v1.0": [], "v1.1": TYPES, "v1.2": TYPES * 2}


def make_releases(log: Log, spec: Spec, seed: int = 7) -> dict[str, tuple[pd.DataFrame, list]]:
    """v1.0 = the unmodified real log; v1.1 one fault of each type; v1.2 two of each."""
    failing = {r.req_id for r in validate(spec, log) if r.status == "FAIL"}
    out = {}
    for i, (rel, types) in enumerate(RELEASES.items()):
        out[rel] = inject(log, spec, rel, types, seed + i, failing) if types else (log.frames, [])
    return out
