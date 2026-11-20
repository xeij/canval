"""canval command line."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from canval import accuracy, inject, parse, report, spec, validators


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


def _write_outputs(a, sp, logs, results, acc=None, sweep=None, **kw) -> None:
    Path(a.out).write_text(report.render(sp, logs, results, acc, sweep, **kw))
    print(f"report -> {a.out}")
    if a.json:
        payload = report.to_json(sp, results, acc, sweep)
        Path(a.json).write_text(json.dumps(payload, indent=1, default=float))
        print(f"json -> {a.json}")


def cmd_validate(a: argparse.Namespace) -> int:
    sp, log = _load(a.log, a.spec, a.dbc)
    results = {Path(a.log).name: validators.validate(sp, log)}
    for r in next(iter(results.values())):
        print(f"{r.req_id:14s} {r.status}  {len(r.findings)} finding(s)  {r.title}")
    _write_outputs(
        a,
        sp,
        {Path(a.log).name: log},
        results,
        title="canval validation report",
        data_note=f"Log: <code>{a.log}</code>",
    )
    return int(any(r.status == "FAIL" for r in next(iter(results.values()))))


def cmd_regress(a: argparse.Namespace) -> int:
    paths: dict[str, str] = {}
    truth = None
    if a.releases_dir:
        d = Path(a.releases_dir)
        truth = json.loads((d / "ground_truth.json").read_text())
        paths = {rel: str(d / f) for rel, f in truth["files"].items()}
    for item in a.release or []:
        rel, path = item.split("=", 1)
        paths[rel] = path
    sp = spec.load_spec(a.spec)
    if a.dbc:
        sp.buses.update(_dbc_map(a.dbc, list(sp.buses)))
    dbcs = parse.load_dbcs(sp.buses)
    sp = spec.resolve(sp, dbcs)
    logs, results = {}, {}
    for rel, path in paths.items():
        logs[rel] = validators.Log(parse.read_frames(path), dbcs)
        results[rel] = validators.validate(sp, logs[rel])
        fails = sum(r.status == "FAIL" for r in results[rel])
        print(f"{rel}: {len(results[rel]) - fails} PASS, {fails} FAIL")
    acc = None
    if truth and truth["faults"]:
        findings = {rel: [f for r in res for f in r.findings] for rel, res in results.items()}
        acc = accuracy.score(findings, truth["faults"], baseline=next(iter(paths)))
        print(
            f"detected {acc['detected']}/{acc['faults']} injected faults, "
            f"precision {acc['precision']:.3f}, strict {acc['strict_precision']:.3f}"
        )
    sweep = json.loads(Path(a.accuracy).read_text()) if a.accuracy else None
    _write_outputs(a, sp, logs, results, acc, sweep)
    first, last = results[next(iter(paths))], results[list(paths)[-1]]
    regressed = [
        r.req_id
        for r, b in zip(last, first, strict=True)
        if r.status == "FAIL" and b.status == "PASS"
    ]
    print(f"regressed in {list(paths)[-1]} vs {next(iter(paths))}: {regressed or 'none'}")
    return int(bool(regressed))


def main(argv: list[str] | None = None) -> int:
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

    s = sub.add_parser("validate", help="validate one log against the spec")
    s.add_argument("--log", required=True)
    s.add_argument("--spec", required=True)
    s.add_argument("--dbc", action="append", help="override spec DBCs: CHANNEL=PATH or PATH")
    s.add_argument("--out", required=True, help="HTML report")
    s.add_argument("--json", help="JSON results for CI")
    s.set_defaults(fn=cmd_validate)

    s = sub.add_parser("regress", help="validate several releases and compare them")
    s.add_argument("--releases-dir", help="output of `canval inject` (uses its ground truth)")
    s.add_argument("--release", action="append", help="NAME=PATH, first one is the baseline")
    s.add_argument("--spec", required=True)
    s.add_argument("--dbc", action="append", help="override spec DBCs: CHANNEL=PATH or PATH")
    s.add_argument("--accuracy", help="JSON from `canval accuracy` to include in the report")
    s.add_argument("--out", required=True, help="HTML report")
    s.add_argument("--json", help="JSON results for CI")
    s.set_defaults(fn=cmd_regress)

    a = p.parse_args(argv)
    return a.fn(a) or 0


if __name__ == "__main__":
    sys.exit(main())
