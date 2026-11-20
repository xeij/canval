"""canval command line."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from canval import accuracy, inject, parse, spec, validators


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


def _load(log_path: str, spec_path: str, dbc: list[str] | None):
    sp = spec.load_spec(spec_path)
    if dbc:
        sp.buses.update(_dbc_map(dbc, list(sp.buses)))
    log = validators.Log.load(log_path, sp)
    return spec.resolve(sp, log.dbcs), log


def cmd_inject(a: argparse.Namespace) -> None:
    sp, log = _load(a.log, a.spec, a.dbc)
    out = Path(a.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    truth, files = [], {}
    for rel, (frames, faults) in inject.make_releases(log, sp, a.seed).items():
        # python-can reads every suffix, so "v1.0.log.gz" would look like format ".0.log.gz"
        files[rel] = f"{rel.replace('.', '_')}.log.gz"
        parse.write_frames(frames, out / files[rel])
        truth += [f.to_dict() for f in faults]
        print(f"{rel}: {len(faults)} faults, {len(frames)} frames -> {out / files[rel]}")
    meta = {
        "source_log": a.log,
        "t0": log.t0,
        "seed": a.seed,
        "files": files,
        "note": "v1.0 is the unmodified real log; v1.1/v1.2 are synthetic faults injected "
        "into it. They are not real software releases.",
        "faults": truth,
    }
    (out / "ground_truth.json").write_text(json.dumps(meta, indent=1))
    print(f"ground truth -> {out / 'ground_truth.json'}")


def cmd_accuracy(a: argparse.Namespace) -> None:
    sp, log = _load(a.log, a.spec, a.dbc)
    sc = accuracy.sweep(log, sp, range(a.seeds))
    print(
        f"{sc['faults']} faults over {a.seeds} seeds: detected {sc['detected']} "
        f"(recall {sc['recall']:.3f}); {sc['new_findings']} new findings, "
        f"{sc['true_positive']} explained (precision {sc['precision']:.3f}), "
        f"{sc['strict_true_positive']} on the expected requirement "
        f"(strict precision {sc['strict_precision']:.3f})"
    )
    for t, d in sorted(sc["by_type"].items()):
        print(f"  {t:14s} {d['detected']:3d} / {d['injected']:3d}")
    if a.out:
        Path(a.out).write_text(json.dumps(sc, indent=1, default=float))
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

    s = sub.add_parser("inject", help="make fault-injected releases v1.0/v1.1/v1.2 + ground truth")
    s.add_argument("--log", required=True, help="clean log")
    s.add_argument("--spec", required=True)
    s.add_argument("--dbc", action="append", help="override spec DBCs: CHANNEL=PATH or PATH")
    s.add_argument("--out-dir", required=True)
    s.add_argument("--seed", type=int, default=7)
    s.set_defaults(fn=cmd_inject)

    s = sub.add_parser("accuracy", help="detection precision/recall over many fault seeds")
    s.add_argument("--log", required=True, help="clean log")
    s.add_argument("--spec", required=True)
    s.add_argument("--dbc", action="append", help="override spec DBCs: CHANNEL=PATH or PATH")
    s.add_argument("--seeds", type=int, default=30)
    s.add_argument("--out", help="JSON output")
    s.set_defaults(fn=cmd_accuracy)

    a = p.parse_args(argv)
    a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
