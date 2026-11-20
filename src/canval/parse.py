"""Load CAN logs and decode them against DBC files.

Two DataFrames come out of this module:

* frames  - one row per CAN frame: timestamp, channel, arbitration_id, dlc, data (raw bytes).
            Timing, counter and checksum checks work on these.
* signals - the tidy table: timestamp, channel, arbitration_id, message, signal, value, unit.
            Range, frozen and cross-signal checks work on these.
"""

from __future__ import annotations

from pathlib import Path

import can
import cantools
import numpy as np
import pandas as pd
from cantools.database.can import Database

FRAME_COLS = ["timestamp", "channel", "arbitration_id", "dlc", "data"]
SIGNAL_COLS = ["timestamp", "channel", "arbitration_id", "message", "signal", "value", "unit"]

# comma2k19 'src' values -> channel names. 128+n is a frame the panda itself transmitted on bus n.
COMMA_CHANNELS = {0: "can0", 1: "can1", 2: "can2", 128: "can0_tx", 129: "can1_tx", 130: "can2_tx"}


def read_frames(path: str | Path) -> pd.DataFrame:
    """Read any log format python-can knows (.log, .asc, .blf, .csv, .trc, ... and .gz of those)."""
    rows = [
        (m.timestamp, str(m.channel), m.arbitration_id, m.dlc, bytes(m.data))
        for m in can.LogReader(str(path))
        if not m.is_error_frame and not m.is_remote_frame
    ]
    df = pd.DataFrame(rows, columns=FRAME_COLS)
    return df.sort_values("timestamp", kind="stable").reset_index(drop=True)


def write_frames(frames: pd.DataFrame, path: str | Path) -> None:
    """Write frames to any python-can log format (chosen by file suffix)."""
    with can.Logger(str(path)) as log:
        for ts, ch, fid, data in frames[
            ["timestamp", "channel", "arbitration_id", "data"]
        ].itertuples(index=False):
            log.on_message_received(
                can.Message(
                    timestamp=ts,
                    channel=ch,
                    arbitration_id=fid,
                    data=data,
                    is_extended_id=fid > 0x7FF,
                )
            )


def load_dbcs(bus_to_dbc: dict[str, str | Path]) -> dict[str, Database]:
    """Load one DBC per channel (strict=False: opendbc files have overlapping signals)."""
    cache: dict[str, Database] = {}
    out = {}
    for bus, path in bus_to_dbc.items():
        key = str(path)
        if key not in cache:
            cache[key] = cantools.database.load_file(key, strict=False)
        out[bus] = cache[key]
    return out


def decode(frames: pd.DataFrame, dbcs: dict[str, Database]) -> pd.DataFrame:
    """Decode frames into the tidy signal table. Frames whose ID is not in the DBC are skipped."""
    parts = []
    errors = 0
    for (ch, fid), grp in frames.groupby(["channel", "arbitration_id"], sort=False):
        db = dbcs.get(ch)
        if db is None:
            continue
        try:
            msg = db.get_message_by_frame_id(fid)
        except KeyError:
            continue
        decoded, ts = [], []
        for t, data in zip(grp["timestamp"].to_numpy(), grp["data"], strict=True):
            try:
                decoded.append(msg.decode(data, decode_choices=False))
                ts.append(t)
            except Exception:  # wrong length / bad mux value: counted, not fatal
                errors += 1
        if not decoded:
            continue
        wide = pd.DataFrame(decoded)
        wide.insert(0, "timestamp", ts)
        long = wide.melt(id_vars="timestamp", var_name="signal", value_name="value").dropna()
        long["channel"] = ch
        long["arbitration_id"] = fid
        long["message"] = msg.name
        units = {s.name: s.unit or "" for s in msg.signals}
        long["unit"] = long["signal"].map(units)
        parts.append(long)
    df = pd.concat(parts, ignore_index=True) if parts else pd.DataFrame(columns=SIGNAL_COLS)
    df = df[SIGNAL_COLS].sort_values("timestamp", kind="stable").reset_index(drop=True)
    df["value"] = df["value"].astype(float)
    for col in ("channel", "message", "signal", "unit"):
        df[col] = df[col].astype("category")
    df.attrs["decode_errors"] = errors
    return df


def import_comma2k19(segment_dir: str | Path, dbcs: dict[str, Database]) -> pd.DataFrame:
    """Convert a comma2k19 processed_log/CAN/raw_can folder (four .npy arrays) into frames.

    The 'data' array is stored with numpy's fixed-width bytes dtype (|S8), which strips trailing
    0x00 bytes, so the original DLC is lost. Payloads of messages the DBC knows are zero-padded
    back to the DBC length; unknown messages keep their (possibly short) stored length.
    """
    d = Path(segment_dir)
    t = np.load(d / "t")
    src = np.load(d / "src")
    addr = np.load(d / "address")
    data = np.load(d / "data")
    lengths: dict[tuple[str, int], int] = {}
    for ch, db in dbcs.items():
        for m in db.messages:
            lengths[(ch, m.frame_id)] = m.length
    rows = []
    for ts, s, a, raw in zip(t.tolist(), src.tolist(), addr.tolist(), data, strict=True):
        ch = COMMA_CHANNELS.get(s, f"src{s}")
        b = bytes(raw)
        b = b.ljust(lengths.get((ch, a), len(b)), b"\x00")
        rows.append((ts, ch, a, len(b), b))
    return pd.DataFrame(rows, columns=FRAME_COLS)
