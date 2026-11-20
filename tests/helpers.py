"""Build tiny hand-made CAN logs against tests/data/test.dbc."""

from pathlib import Path

import cantools
import numpy as np
import pandas as pd

from canval.parse import FRAME_COLS, read_frames, write_frames
from canval.spec import Requirement
from canval.validators import Log, toyota_checksum

DBC_PATH = Path(__file__).parent / "data" / "test.dbc"
DB = cantools.database.load_file(DBC_PATH)


def status(t, speed=50.0, active=1, counter=0, bad_checksum=False):
    msg = DB.get_message_by_name("STATUS")
    data = bytearray(
        msg.encode(
            {"SPEED": speed, "ACTIVE": active, "COUNTER": counter, "CHECKSUM": 0}, strict=False
        )
    )
    data[-1] = toyota_checksum(msg.frame_id, bytes(data)) ^ (0xFF if bad_checksum else 0)
    return (t, "can0", msg.frame_id, bytes(data))


def cmd(t, torque=0, request=0):
    msg = DB.get_message_by_name("CMD")
    return (t, "can0", msg.frame_id, msg.encode({"TORQUE": torque, "REQUEST": request}))


def stream(t0=0.0, t1=3.0, period=0.01, **kw):
    """Periodic STATUS frames with a correctly rolling 4-bit counter."""
    times = np.arange(t0, t1 - 1e-9, period)
    return [status(round(t, 6), counter=i % 16, **kw) for i, t in enumerate(times)]


def make_log(tmp_path, rows) -> Log:
    """Write rows to a real candump .log file and read it back, so tests go through the parser."""
    df = pd.DataFrame([(t, ch, fid, len(d), d) for t, ch, fid, d in rows], columns=FRAME_COLS)
    path = tmp_path / "test.log"
    write_frames(df.sort_values("timestamp", kind="stable"), path)
    return Log(read_frames(path), {"can0": DB})


def req(**kw) -> Requirement:
    return Requirement(id="REQ-T-001", title="test", bus="can0", **kw)
