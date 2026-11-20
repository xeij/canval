from pathlib import Path

import pytest

from canval.parse import load_dbcs
from canval.spec import load_spec, resolve

ROOT = Path(__file__).parents[1]
DBC = ROOT / "data/dbc/toyota_nodsu_pt_generated.dbc"


def test_real_spec_resolves_against_dbc():
    spec = load_spec(ROOT / "data/spec/rav4_adas_spec.yaml")
    spec = resolve(spec, load_dbcs(spec.buses))
    reqs = {r.id: r for r in spec.requirements}
    assert reqs["REQ-RADAR-004"].range == (0, 300)  # `range: dbc` filled from the DBC
    assert all(r.checks() for r in spec.requirements)


def write(tmp_path, requirement):
    p = tmp_path / "spec.yaml"
    p.write_text(f"buses:\n  can0: {{dbc: {DBC}}}\nrequirements:\n  - {requirement}\n")
    return p


def test_unknown_key_rejected(tmp_path):
    with pytest.raises(ValueError, match="unknown keys"):
        load_spec(write(tmp_path, "{id: R1, title: t, bus: can0, message: SPEED, cycle: 10}"))


def test_unknown_signal_rejected(tmp_path):
    spec = load_spec(write(tmp_path, "{id: R1, title: t, bus: can0, rule: 'SPEED.NOPE > 1'}"))
    with pytest.raises(ValueError, match="not in DBC"):
        resolve(spec, load_dbcs(spec.buses))
