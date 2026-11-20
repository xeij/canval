"""canval command line."""

from __future__ import annotations

import argparse
import sys

from canval import parse


def _dbc_map(items: list[str], channels: list[str]) -> dict[str, str]:
    """--dbc CHANNEL=PATH (repeatable) or a bare PATH used for every channel."""
    out: dict[str, str] = {}
    for item in items:
        if "=" in item:
            ch, path = item.split("=", 1)
            out[ch] = path
        else:
            out.update({ch: item for ch in channels})
    return out


def cmd_import(a: argparse.Namespace) -> None:
    dbcs = parse.load_dbcs(_dbc_map(a.dbc, list(parse.COMMA_CHANNELS.values())))
    frames = parse.import_comma2k19(a.segment, dbcs)
    parse.write_frames(frames, a.out)
    print(f"wrote {len(frames)} frames to {a.out}")


def cmd_decode(a: argparse.Namespace) -> None:
    frames = parse.read_frames(a.log)
    sig = parse.decode(
        frames, parse.load_dbcs(_dbc_map(a.dbc, frames["channel"].unique().tolist()))
    )
    known = sig.groupby(["channel", "arbitration_id"], observed=True).ngroups
    print(
        f"{len(frames)} frames, {frames.groupby(['channel', 'arbitration_id']).ngroups} "
        f"(channel, id) pairs, {known} decoded, {sig.attrs['decode_errors']} decode errors, "
        f"{len(sig)} signal rows"
    )
    if a.out:
        sig.to_csv(a.out, index=False)
        print(f"wrote {a.out}")


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="canval")
    sub = p.add_subparsers(required=True)

    s = sub.add_parser("import-comma2k19", help="convert a comma2k19 raw_can folder to a log file")
    s.add_argument("segment", help="path to processed_log/CAN/raw_can")
    s.add_argument("--dbc", action="append", required=True, help="CHANNEL=PATH or PATH")
    s.add_argument("--out", required=True, help="output log, e.g. x.log.gz")
    s.set_defaults(fn=cmd_import)

    s = sub.add_parser("decode", help="decode a log into the tidy signal table")
    s.add_argument("--log", required=True)
    s.add_argument("--dbc", action="append", required=True, help="CHANNEL=PATH or PATH")
    s.add_argument("--out", help="optional CSV output")
    s.set_defaults(fn=cmd_decode)

    a = p.parse_args(argv)
    a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
