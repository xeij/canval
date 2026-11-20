"""Score validator findings against the injected-fault ground truth.

The baseline (v1.0) is a real log and already has findings of its own. A finding in a faulted
release is "new" unless a baseline finding with the same requirement and check overlaps it.

  precision         = new findings explained by an injected fault / all new findings
                      (a finding on a related requirement, e.g. a counter jump caused by a
                      dropped frame, counts as explained)
  strict precision  = new findings on the fault's *expected* requirement / all new findings
  recall    = injected faults with >= 1 finding on an expected requirement / all injected faults

A finding is explained by a fault when it is on one of the fault's expected or related
requirements and overlaps the fault's time span within MARGIN_S.
"""

from __future__ import annotations

from canval.validators import WINDOW_S, Finding

MARGIN_S = WINDOW_S  # jitter findings are reported per 1 s window


def _overlap(a0, a1, b0, b1, margin) -> bool:
    return a0 <= b1 + margin and b0 <= a1 + margin


def is_new(f: Finding, baseline: list[Finding]) -> bool:
    """True unless a baseline finding on the same requirement and check overlaps this one."""
    return not any(
        b.req_id == f.req_id
        and b.check == f.check
        and _overlap(f.t_start, f.t_end, b.t_start, b.t_end, 0.05)
        for b in baseline
    )


def score(findings: dict[str, list[Finding]], faults: list[dict], baseline: str = "v1.0") -> dict:
    base = findings[baseline]
    per_fault, per_release = [], {}
    for rel, fs in findings.items():
        if rel == baseline:
            continue
        rel_faults = [f for f in faults if f["release"] == rel]
        new = [f for f in fs if is_new(f, base)]
        tp = [
            f
            for f in new
            if any(
                f.req_id in flt["expected_reqs"] + flt["related_reqs"]
                and _overlap(f.t_start, f.t_end, flt["t_start"], flt["t_end"], MARGIN_S)
                for flt in rel_faults
            )
        ]
        strict = [
            f
            for f in new
            if any(
                f.req_id in flt["expected_reqs"]
                and _overlap(f.t_start, f.t_end, flt["t_start"], flt["t_end"], MARGIN_S)
                for flt in rel_faults
            )
        ]
        for flt in rel_faults:
            hits = [
                f
                for f in new
                if f.req_id in flt["expected_reqs"]
                and _overlap(f.t_start, f.t_end, flt["t_start"], flt["t_end"], MARGIN_S)
            ]
            per_fault.append(
                {
                    **flt,
                    "detected": bool(hits),
                    "detected_by": sorted({f"{h.req_id}:{h.check}" for h in hits}),
                }
            )
        per_release[rel] = {
            "findings": len(fs),
            "new_findings": len(new),
            "true_positive": len(tp),
            "strict_true_positive": len(strict),
            "false_positive": len(new) - len(tp),
            "faults": len(rel_faults),
            "detected": sum(p["detected"] for p in per_fault if p["release"] == rel),
            "false_positives": [f.__dict__ for f in new if f not in tp],
        }
    by_type: dict[str, dict] = {}
    for p in per_fault:
        d = by_type.setdefault(p["type"], {"injected": 0, "detected": 0})
        d["injected"] += 1
        d["detected"] += p["detected"]
    tp = sum(r["true_positive"] for r in per_release.values())
    new = sum(r["new_findings"] for r in per_release.values())
    det = sum(p["detected"] for p in per_fault)
    strict = sum(r["strict_true_positive"] for r in per_release.values())
    return {
        "precision": tp / new if new else None,
        "strict_precision": strict / new if new else None,
        "strict_true_positive": strict,
        "recall": det / len(per_fault) if per_fault else None,
        "true_positive": tp,
        "new_findings": new,
        "faults": len(per_fault),
        "detected": det,
        "by_type": by_type,
        "by_release": per_release,
        "faults_detail": per_fault,
    }


def sweep(log, spec, seeds) -> dict:
    """Score many randomly faulted copies of the clean log (two faults of each type per seed)."""
    from canval.inject import TYPES, inject
    from canval.validators import Log, validate

    base = validate(spec, log)
    failing = {r.req_id for r in base if r.status == "FAIL"}
    findings = {"v1.0": [f for r in base for f in r.findings]}
    faults = []
    for s in seeds:
        rel = f"seed{s}"
        frames, fl = inject(log, spec, rel, TYPES * 2, s, failing)
        findings[rel] = [f for r in validate(spec, Log(frames, log.dbcs)) for f in r.findings]
        faults += [f.to_dict() for f in fl]
    return score(findings, faults)
