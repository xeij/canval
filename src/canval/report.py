"""Standalone HTML regression report (plots inlined as PNG) + JSON for CI."""

from __future__ import annotations

import base64
import html
import io

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402

from canval.accuracy import is_new  # noqa: E402
from canval.spec import REF, Spec  # noqa: E402
from canval.validators import Finding, Log, Result  # noqa: E402

# reference palette (dataviz skill): categorical slots 1-3 validate all-pairs for CVD,
# critical red is reserved for violations and always labelled in the legend
SERIES = ["#2a78d6", "#eb6834", "#1baf7a"]
CRITICAL = "#d03b3b"
INK, INK2, GRID, SURFACE = "#0b0b0b", "#52514e", "#e4e3df", "#fcfcfb"

plt.rcParams.update(
    {
        "figure.facecolor": SURFACE,
        "axes.facecolor": SURFACE,
        "axes.edgecolor": GRID,
        "axes.labelcolor": INK2,
        "xtick.color": INK2,
        "ytick.color": INK2,
        "text.color": INK,
        "axes.grid": True,
        "grid.color": GRID,
        "grid.linewidth": 0.6,
        "axes.spines.top": False,
        "axes.spines.right": False,
        "font.size": 9,
        "lines.linewidth": 1.2,
        "legend.frameon": False,
    }
)

DATA_NOTE = (
    "v1.0 is a real CAN log (comma2k19, 2018 Toyota RAV4, MIT license). v1.1 and v1.2 are that "
    "same log with synthetic faults injected by <code>canval inject</code>; they are not real "
    "software releases."
)

CSS = """
body{font:14px/1.45 system-ui,-apple-system,sans-serif;color:#0b0b0b;background:#fcfcfb;
max-width:1150px;margin:0 auto;padding:16px}
h1{font-size:22px;margin:.2em 0}h2{font-size:17px;margin-top:2em;border-bottom:1px solid #e4e3df}
h3{font-size:14px;margin:1.2em 0 .3em}
.note{background:#fff6e0;border-left:4px solid #eda100;padding:8px 12px;margin:10px 0}
table{border-collapse:collapse;margin:8px 0;font-size:13px}
td,th{border:1px solid #e4e3df;padding:3px 8px;text-align:left;vertical-align:top}
th{background:#f1f0ec}td.num{text-align:right;font-variant-numeric:tabular-nums}
.PASS{color:#0a7a0a}.FAIL{color:#b22a2a;font-weight:600}.reg{background:#fde7e7}
img{max-width:100%}.muted{color:#52514e}code{font-size:12px}
.wrap{overflow-x:auto}
"""


def _png(fig) -> str:
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=110, bbox_inches="tight")
    plt.close(fig)
    return f'<img src="data:image/png;base64,{base64.b64encode(buf.getvalue()).decode()}">'


def _e(x) -> str:
    return html.escape(str(x))


def _table(head: list[str], rows: list[list], cls: list[list[str]] | None = None) -> str:
    out = ["<div class=wrap><table><tr>", *[f"<th>{h}</th>" for h in head], "</tr>"]
    for i, r in enumerate(rows):
        out.append("<tr>")
        for j, c in enumerate(r):
            k = cls[i][j] if cls else ""
            out.append(f'<td class="{k}">{c}</td>')
        out.append("</tr>")
    out.append("</table></div>")
    return "".join(out)


def _plot_series(req, log: Log):
    """What to draw for a requirement: (label, t, y) of the most relevant signal."""
    if req.signal:
        return f"{req.message}.{req.signal}", *log.series(req.bus, req.message, req.signal)
    if req.counter:
        return f"{req.message}.{req.counter}", *log.series(req.bus, req.message, req.counter)
    if req.rule:
        a, arrow, b = req.rule.partition("->")
        bus, msg, sig = REF.findall(b if arrow else a)[0]
        return f"{msg}.{sig}", *log.series(bus or req.bus, msg, sig)
    t = log.message_frames(req.bus, req.message)["timestamp"].to_numpy()
    return f"{req.message} inter-arrival (ms)", t[1:], np.diff(t) * 1000


def _timing_hist(req, logs: dict[str, Log]) -> str:
    fig, ax = plt.subplots(figsize=(5.2, 2.4))
    hi = req.max_gap_ms * 1.2
    bins = np.linspace(0, hi, 60)
    over = []
    for i, (rel, log) in enumerate(logs.items()):
        t = log.message_frames(req.bus, req.message)["timestamp"].to_numpy()
        dt = np.diff(t) * 1000
        ax.hist(
            np.clip(dt, 0, hi),
            bins=bins,
            histtype="step",
            color=SERIES[i],
            label=rel,
            # earlier releases drawn thicker underneath, so identical histograms stay visible
            linewidth=1.2 + 1.6 * (len(logs) - 1 - i),
        )
        over.append(f"{rel}: {(dt > req.max_gap_ms).sum()}")
    ax.axvline(req.cycle_ms, color=INK2, linewidth=1, label=f"cycle {req.cycle_ms:g} ms")
    ax.axvspan(
        max(0, req.cycle_ms - req.tolerance_ms),
        req.cycle_ms + req.tolerance_ms,
        color=INK2,
        alpha=0.08,
        label=f"± tolerance {req.tolerance_ms:g} ms",
    )
    ax.axvline(
        req.max_gap_ms,
        color=CRITICAL,
        linestyle="--",
        linewidth=1,
        label=f"max gap {req.max_gap_ms:g} ms",
    )
    ax.set_yscale("log")
    ax.set_xlabel("inter-arrival time (ms), clipped at 1.2 x max gap")
    ax.set_ylabel("frames")
    ax.set_title(f"{req.id}  {req.message}   gaps > max: {', '.join(over)}", fontsize=9, loc="left")
    ax.legend(fontsize=7, loc="upper left", bbox_to_anchor=(1.01, 1))
    return _png(fig)


def _violation_plot(req, logs, results, t0) -> str:
    first = next(iter(logs))
    base = [f for x in results[first] for f in x.findings]
    mine = {r: [f for x in results[r] if x.req_id == req.id for f in x.findings] for r in logs}
    # baseline row if it fails, then only releases that add something new
    rels = [r for r in logs if mine[r] and (r == first or any(is_new(f, base) for f in mine[r]))]
    fig, axes = plt.subplots(
        len(rels),
        2,
        figsize=(10, 1.9 * len(rels)),
        squeeze=False,
        gridspec_kw={"width_ratios": [3, 1.2]},
    )
    for row, rel in enumerate(rels):
        log = logs[rel]
        label, t, y = _plot_series(req, log)
        color = SERIES[list(logs).index(rel)]
        fs = mine[rel]
        focus = next((f for f in fs if is_new(f, base)), fs[0])
        for ax, zoom in ((axes[row][0], False), (axes[row][1], True)):
            if zoom:
                c = (focus.t_start + focus.t_end) / 2 - t0
                half = max(0.5, (focus.t_end - focus.t_start) / 2 + 0.3)
                m = (t - t0 > c - half) & (t - t0 < c + half)
            else:
                m = slice(None)
            ax.plot(
                t[m] - t0,
                y[m],
                color=color,
                linewidth=1,
                label=f"{rel} {label}",
                marker="." if zoom else None,
                markersize=3,
            )
            for k, f in enumerate(fs):
                # at full-log scale a 10 ms finding would be invisible, so give it a minimum width
                w = 0.0 if zoom else 0.25
                ax.axvspan(
                    f.t_start - t0 - w / 2,
                    max(f.t_end, f.t_start + 1e-3) - t0 + w / 2,
                    color=CRITICAL,
                    alpha=0.25,
                    linewidth=0,
                    label="violation" if k == 0 else None,
                )
            if req.range:
                for v in req.range:
                    ax.axhline(v, color=INK2, linestyle="--", linewidth=0.8)
            if zoom:
                ax.set_xlim(c - half, c + half)
                ax.set_title(
                    f"zoom on {focus.check} @ {focus.t_start - t0:.2f} s", fontsize=8, loc="left"
                )
            else:
                ax.legend(fontsize=7, loc="lower right", bbox_to_anchor=(1, 1), ncol=2)
                ax.set_title(f"{rel}: {len(fs)} finding(s)", fontsize=8, loc="left")
        axes[row][0].set_xlabel("time since log start (s)")
    fig.suptitle(f"{req.id}  {req.title}", x=0.01, ha="left", fontsize=10)
    fig.tight_layout()
    return _png(fig)


def _fmt_finding(f: Finding, t0: float) -> list:
    return [
        _e(f.req_id),
        _e(f.check),
        f"{f.t_start - t0:.3f}",
        f"{f.t_end - t0:.3f}",
        _e(f.observed),
        _e(f.expected),
    ]


def render(
    spec: Spec,
    logs: dict[str, Log],
    results: dict[str, list[Result]],
    accuracy: dict | None = None,
    sweep: dict | None = None,
    title: str = "canval regression report",
    data_note: str = DATA_NOTE,
) -> str:
    rels = list(logs)
    t0 = logs[rels[0]].t0
    base = [f for r in results[rels[0]] for f in r.findings]
    reqs = {r.id: r for r in spec.requirements}
    status = {rel: {r.req_id: r for r in results[rel]} for rel in rels}
    h = [
        f"<!doctype html><html lang=en><head><meta charset=utf-8>"
        f"<meta name=viewport content='width=device-width,initial-scale=1'>"
        f"<title>{_e(title)}</title><style>{CSS}</style></head><body>",
        f"<h1>{_e(title)}</h1>",
        f"<div class=note><b>Data source.</b> {data_note}</div>",
        f"<p class=muted>Spec: {_e(spec.source)}</p>",
    ]

    # ---- summary
    rows = []
    for rel in rels:
        res = results[rel]
        fs = [f for r in res for f in r.findings]
        new = [f for f in fs if is_new(f, base)] if rel != rels[0] else []
        regressed = [
            r.req_id
            for r in res
            if r.status == "FAIL" and status[rels[0]][r.req_id].status == "PASS"
        ]
        acc = (accuracy or {}).get("by_release", {}).get(rel)
        rows.append(
            [
                f"<b>{_e(rel)}</b>",
                f"{sum(r.status == 'PASS' for r in res)}",
                f"{sum(r.status == 'FAIL' for r in res)}",
                f"{len(fs)}",
                "baseline" if rel == rels[0] else f"{len(new)}",
                ", ".join(regressed) or "&mdash;",
                f"{acc['detected']} / {acc['faults']}" if acc else "&mdash;",
            ]
        )
    h += [
        "<h2>Summary</h2>",
        _table(
            [
                "release",
                "requirements PASS",
                "FAIL",
                "findings",
                "new vs baseline",
                "requirements regressed vs baseline",
                "injected faults detected",
            ],
            rows,
        ),
    ]

    # ---- requirement matrix
    rows, cls = [], []
    for rid, req in reqs.items():
        row, c = (
            [f"<a href='#{rid}'>{rid}</a>", _e(req.title), ", ".join(req.checks())],
            ["", "", ""],
        )
        for rel in rels:
            r = status[rel][rid]
            row.append(f"{r.status}" + (f" ({len(r.findings)})" if r.findings else ""))
            reg = rel != rels[0] and r.status == "FAIL" and status[rels[0]][rid].status == "PASS"
            c.append(r.status + (" reg" if reg else ""))
        rows.append(row)
        cls.append(c)
    h += [
        "<h2>Requirements by release</h2>",
        "<p class=muted>Cell = status (number of findings). Shaded = passed on the baseline, "
        "fails in this release.</p>",
        _table(["requirement", "title", "checks", *rels], rows, cls),
    ]

    # ---- detection accuracy
    if accuracy:
        a = accuracy
        h += [
            "<h2>Detection accuracy against injected faults</h2>",
            f"<p>These releases: <b>{a['detected']} / {a['faults']}</b> injected faults detected "
            f"(recall {a['recall']:.3f}). {a['new_findings']} new findings, "
            f"{a['true_positive']} explained by a fault (precision {a['precision']:.3f}), "
            f"{a['strict_true_positive']} on the fault's expected requirement "
            f"(strict precision {a['strict_precision']:.3f}).</p>",
        ]
        rows = []
        for p in sorted(a["faults_detail"], key=lambda p: (p["release"], p["t_start"])):
            params = ", ".join(f"{k}={v}" for k, v in p["params"].items())
            target = p["message"] + (f".{p['signal']}" if p["signal"] else "")
            rows.append(
                [
                    _e(p["id"]),
                    _e(p["type"]),
                    _e(target),
                    f"{p['t_start'] - t0:.2f}",
                    _e(params),
                    ", ".join(p["expected_reqs"]),
                    "detected: " + ", ".join(p["detected_by"]) if p["detected"] else "MISSED",
                ]
            )
        h.append(
            _table(
                [
                    "fault",
                    "type",
                    "target",
                    "t (s)",
                    "parameters",
                    "expected requirement",
                    "result",
                ],
                rows,
                [
                    ["", "", "", "", "", "", "PASS" if p["detected"] else "FAIL"]
                    for p in sorted(a["faults_detail"], key=lambda p: (p["release"], p["t_start"]))
                ],
            )
        )
    if sweep:
        rows = [
            [_e(t), f"{d['detected']}", f"{d['injected']}", f"{d['detected'] / d['injected']:.2f}"]
            for t, d in sorted(sweep["by_type"].items())
        ]
        h += [
            f"<h3>Multi-seed sweep ({sweep['faults']} faults)</h3>",
            f"<p>Recall {sweep['recall']:.3f}, precision {sweep['precision']:.3f}, "
            f"strict precision {sweep['strict_precision']:.3f}.</p>",
            _table(["fault type", "detected", "injected", "recall"], rows),
        ]

    # ---- findings
    h.append("<h2>Findings</h2>")
    for rel in rels:
        fs = [f for r in results[rel] for f in r.findings]
        shown = fs if rel == rels[0] else [f for f in fs if is_new(f, base)]
        label = "all findings (baseline)" if rel == rels[0] else "findings not in the baseline"
        h.append(f"<h3>{_e(rel)}: {label} ({len(shown)})</h3>")
        if shown:
            h.append(
                _table(
                    ["requirement", "check", "start (s)", "end (s)", "observed", "expected"],
                    [_fmt_finding(f, t0) for f in shown],
                )
            )

    # ---- timing
    h.append("<h2>Timing</h2>")
    rows = []
    for rid, req in reqs.items():
        if req.cycle_ms is None:
            continue
        for rel in rels:
            s = status[rel][rid].stats
            if s:
                rows.append(
                    [
                        rid,
                        _e(rel),
                        f"{req.cycle_ms:g} ± {req.tolerance_ms:g}",
                        f"{s['mean_ms']:.2f}",
                        f"{s['p95_ms']:.2f}",
                        f"{s['max_ms']:.2f}",
                        f"{s['jitter_p95_ms']:.2f}",
                        f"{s['n']}",
                    ]
                )
    h.append(
        _table(
            [
                "requirement",
                "release",
                "spec cycle (ms)",
                "mean dt",
                "p95 dt",
                "max dt",
                "p95 |dt-cycle|",
                "frames",
            ],
            rows,
        )
    )
    for req in reqs.values():
        if req.cycle_ms is not None:
            h.append(_timing_hist(req, logs))

    # ---- violation plots
    h.append(
        "<h2>Violations</h2><p class=muted>Red bands = findings (widened to stay visible at "
        "full-log scale). Dashed lines = spec range. Right: zoom on the first new finding."
        "</p>"
    )
    for rid, req in reqs.items():
        if any(status[rel][rid].findings for rel in rels):
            h += [f"<h3 id='{rid}'>{rid}</h3>", _violation_plot(req, logs, results, t0)]

    # ---- traceability
    h += [
        "<h2>Spec traceability</h2>",
        _table(
            ["requirement", "title", "bus", "checks", "source of the limit"],
            [
                [r.id, _e(r.title), r.bus, ", ".join(r.checks()), _e(r.rationale)]
                for r in reqs.values()
            ],
        ),
    ]
    h.append("</body></html>")
    return "".join(h)


def to_json(spec: Spec, results: dict[str, list[Result]], accuracy=None, sweep=None) -> dict:
    rels = list(results)
    base = [f for r in results[rels[0]] for f in r.findings]
    return {
        "spec_source": spec.source,
        "data_note": "v1.0 is real (comma2k19 RAV4); later releases contain synthetic faults",
        "releases": {
            rel: {
                "pass": sum(r.status == "PASS" for r in res),
                "fail": sum(r.status == "FAIL" for r in res),
                "regressed": [
                    r.req_id
                    for r in res
                    if r.status == "FAIL"
                    and next(b for b in results[rels[0]] if b.req_id == r.req_id).status == "PASS"
                ],
                "new_findings": sum(is_new(f, base) for r in res for f in r.findings)
                if rel != rels[0]
                else 0,
                "results": [r.to_dict() for r in res],
            }
            for rel, res in results.items()
        },
        "accuracy": accuracy,
        "sweep": sweep and {k: v for k, v in sweep.items() if k != "faults_detail"},
    }
