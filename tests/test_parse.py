import pandas as pd
import pytest
from helpers import DB, cmd, status

from canval.parse import FRAME_COLS, decode, read_frames, write_frames


def frames(rows):
    return pd.DataFrame([(t, ch, fid, len(d), d) for t, ch, fid, d in rows], columns=FRAME_COLS)


def values(sig):
    return dict(zip(sig["signal"].astype(str), sig["value"], strict=True))


def test_big_endian_scaling_by_hand():
    # STATUS (0x64): SPEED = 7|16@0+ (0.01,0) -> bytes 0-1 big-endian, raw 0x1F40 = 8000 -> 80.00
    # byte 2 = 0x85: ACTIVE (bit 23) = 1, COUNTER (bits 19..16) = 5
    sig = decode(
        frames([(1.0, "can0", 0x64, bytes([0x1F, 0x40, 0x85, 0, 0, 0, 0, 0x2A]))]), {"can0": DB}
    )
    assert values(sig) == {"SPEED": 80.0, "ACTIVE": 1, "COUNTER": 5, "CHECKSUM": 0x2A}
    assert list(sig.columns) == [
        "timestamp",
        "channel",
        "arbitration_id",
        "message",
        "signal",
        "value",
        "unit",
    ]
    assert sig.loc[sig.signal == "SPEED", "unit"].item() == "km/h"


def test_little_endian_signed_by_hand():
    # CMD (0x200): TORQUE = 0|16@1- -> bytes 0-1 little-endian two's complement, 0xFC18 = -1000
    sig = decode(frames([(1.0, "can0", 0x200, bytes([0x18, 0xFC, 0x01, 0x00]))]), {"can0": DB})
    assert values(sig) == {"TORQUE": -1000, "REQUEST": 1}


def test_unknown_ids_and_channels_are_skipped():
    rows = [status(1.0), (1.0, "can0", 0x7FF, b"\x00"), (1.0, "can9", 0x64, b"\x00" * 8)]
    sig = decode(frames(rows), {"can0": DB})
    assert set(sig["message"]) == {"STATUS"}
    assert set(sig["channel"]) == {"can0"}


@pytest.mark.parametrize("suffix", [".log", ".asc", ".blf", ".csv", ".log.gz"])
def test_formats_roundtrip(tmp_path, suffix):
    df = frames([status(1.0, speed=12.5), cmd(1.01, torque=-3), status(1.02, speed=13.0)])
    write_frames(df, tmp_path / f"x{suffix}")
    back = read_frames(tmp_path / f"x{suffix}")
    assert back["arbitration_id"].tolist() == df["arbitration_id"].tolist()
    assert back["data"].tolist() == df["data"].tolist()
    # ASC and BLF store time relative to the start of the log
    rel = (back["timestamp"] - back["timestamp"].iloc[0]).tolist()
    assert rel == pytest.approx((df["timestamp"] - 1.0).tolist(), abs=1e-5)
