"""The interface spec: a YAML requirements document, loaded and checked against the DBCs."""

from __future__ import annotations

import re
from dataclasses import dataclass, fields
from pathlib import Path

import yaml
from cantools.database.can import Database

# Signal reference inside rule/when expressions: [bus:]MESSAGE.SIGNAL
REF = re.compile(r"\b(?:(\w+):)?([A-Za-z_]\w*)\.([A-Za-z_]\w*)\b")


@dataclass(frozen=True)
class Requirement:
    id: str
    title: str
    bus: str
    message: str | None = None
    signal: str | None = None
    unit: str | None = None
    range: tuple[float, float] | None = None
    cycle_ms: float | None = None
    tolerance_ms: float | None = None
    max_gap_ms: float | None = None
    counter: str | None = None
    checksum: dict | None = None
    frozen_max_s: float | None = None
    when: str | None = None
    rule: str | None = None
    min_duration_s: float = 0.0  # rule debounce: ignore shorter violations
    rationale: str = ""

    def checks(self) -> list[str]:
        """Which validators this requirement asks for."""
        out = []
        if self.cycle_ms is not None:
            out.append("timing")
        if self.max_gap_ms is not None:
            out.append("dropout")
        if self.range is not None:
            out.append("range")
        if self.unit is not None:
            out.append("unit")
        if self.counter:
            out.append("counter")
        if self.checksum:
            out.append("checksum")
        if self.frozen_max_s is not None:
            out.append("frozen")
        if self.rule:
            out.append("rule")
        return out

    def refs(self) -> list[tuple[str, str, str]]:
        """Every (bus, message, signal) this requirement reads."""
        out = []
        if self.message and self.signal:
            out.append((self.bus, self.message, self.signal))
        for expr in (self.when, self.rule):
            for bus, msg, sig in REF.findall(expr or ""):
                out.append((bus or self.bus, msg, sig))
        return out


@dataclass
class Spec:
    source: str
    buses: dict[str, Path]
    requirements: list[Requirement]


_FIELDS = {f.name for f in fields(Requirement)}


def load_spec(path: str | Path) -> Spec:
    """Parse the YAML. DBC paths are relative to the spec file."""
    path = Path(path)
    raw = yaml.safe_load(path.read_text())
    buses = {b: (path.parent / v["dbc"]).resolve() for b, v in raw["buses"].items()}
    reqs, seen = [], set()
    for r in raw["requirements"]:
        unknown = set(r) - _FIELDS
        if unknown:
            raise ValueError(f"{r.get('id')}: unknown keys {sorted(unknown)}")
        if r["id"] in seen:
            raise ValueError(f"duplicate requirement id {r['id']}")
        seen.add(r["id"])
        if r.get("bus") not in buses:
            raise ValueError(f"{r['id']}: bus {r.get('bus')!r} not in buses")
        rng = r.get("range")
        if rng is not None and rng != "dbc":
            r["range"] = (float(rng[0]), float(rng[1]))
        if r.get("checksum") and r["checksum"].get("algorithm") != "toyota":
            raise ValueError(f"{r['id']}: only the 'toyota' checksum algorithm is implemented")
        req = Requirement(**r)
        if not req.checks():
            raise ValueError(f"{req.id}: requirement has nothing to check")
        reqs.append(req)
    return Spec(source=raw.get("source", ""), buses=buses, requirements=reqs)


def resolve(spec: Spec, dbcs: dict[str, Database]) -> Spec:
    """Check every message/signal exists in its bus's DBC and fill `range: dbc` from the DBC."""
    out = []
    for req in spec.requirements:
        for bus, msg, sig in req.refs():
            try:
                dbcs[bus].get_message_by_name(msg).get_signal_by_name(sig)
            except KeyError as e:
                raise ValueError(f"{req.id}: {bus}:{msg}.{sig} not in DBC") from e
        if req.message:
            dbcs[req.bus].get_message_by_name(req.message)
        if req.range == "dbc":
            s = dbcs[req.bus].get_message_by_name(req.message).get_signal_by_name(req.signal)
            req = Requirement(**{**req.__dict__, "range": (s.minimum, s.maximum)})
        out.append(req)
    return Spec(spec.source, spec.buses, out)
