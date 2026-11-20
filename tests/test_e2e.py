"""End to end on the real RAV4 log: inject releases, run the regression, check the outputs."""

import json
from pathlib import Path

from canval.cli import main

ROOT = Path(__file__).parents[1]
LOG = str(ROOT / "data/raw/rav4_2018_seg40.log.gz")
SPEC = str(ROOT / "data/spec/rav4_adas_spec.yaml")


def test_inject_then_regress(tmp_path):
    rel = tmp_path / "releases"
    assert main(["inject", "--log", LOG, "--spec", SPEC, "--out-dir", str(rel)]) == 0
    truth = json.loads((rel / "ground_truth.json").read_text())
    assert set(truth["files"]) == {"v1.0", "v1.1", "v1.2"}
    assert len(truth["faults"]) == 21

    out, js = tmp_path / "report.html", tmp_path / "results.json"
    code = main(
        [
            "regress",
            "--releases-dir",
            str(rel),
            "--spec",
            SPEC,
            "--out",
            str(out),
            "--json",
            str(js),
        ]
    )
    assert code == 1  # v1.2 regresses against the baseline, so CI should fail

    data = json.loads(js.read_text())
    base = data["releases"]["v1.0"]
    failing = {r["req_id"] for r in base["results"] if r["status"] == "FAIL"}
    # the two real issues in the unmodified log: DBC range mismatch and 4 counter reorders
    assert failing == {"REQ-ACC-006", "REQ-LKA-002"}
    assert data["releases"]["v1.2"]["regressed"]
    assert data["accuracy"]["recall"] >= 0.8

    html = out.read_text()
    assert "not real software releases" in html
    assert "REQ-RADAR-004" in html and "data:image/png;base64," in html
