# canval

canval checks automotive CAN logs against a written interface specification. It decodes a log with DBC files, evaluates every requirement in a YAML spec, and produces an HTML and JSON report that compares software releases requirement by requirement. The checks cover signal ranges, cycle times, dropouts, rolling counters, checksums, frozen signals and cross-signal rules.

The data is a real 60-second CAN capture from a 2018 Toyota RAV4. The "releases" compared in the report are that same log with synthetic faults injected. The project labels them as synthetic wherever they appear.

![Regression report: summary and requirement-by-release matrix](docs/report_summary.png)

Stack: Python 3.11+, python-can, cantools, pandas, NumPy, matplotlib, PyYAML, pytest, ruff, uv.

## Quickstart

Prerequisites: Python 3.11 or 3.12 and [uv](https://docs.astral.sh/uv/). The tests pass on both Python versions.

```sh
uv sync --locked
uv run pytest                       # 33 tests, including one end-to-end run on the real log

# validate one log
uv run canval validate --log data/raw/rav4_2018_seg40.log.gz \
  --spec data/spec/rav4_adas_spec.yaml --out out/v1_0.html --json out/v1_0.json

# make releases v1.0 (real) / v1.1 / v1.2 (synthetic faults) with ground truth
uv run canval inject --log data/raw/rav4_2018_seg40.log.gz \
  --spec data/spec/rav4_adas_spec.yaml --out-dir out/releases

# detection accuracy over 30 random fault seeds
uv run canval accuracy --log data/raw/rav4_2018_seg40.log.gz \
  --spec data/spec/rav4_adas_spec.yaml --seeds 30 --out out/accuracy.json

# regression report across releases
uv run canval regress --releases-dir out/releases --spec data/spec/rav4_adas_spec.yaml \
  --accuracy out/accuracy.json --out out/report.html --json out/results.json
```

`validate` exits 1 if any requirement fails. On the unmodified log it does, because of the two real issues described below. `regress` exits 1 if the newest release fails a requirement that the baseline passed, so it can gate CI.

The workflow in `.github/workflows/ci.yml` does three things:

- runs ruff and pytest on Python 3.11 and 3.12
- runs inject, accuracy and regress
- uploads the report and JSON as build artifacts

## Data

| | Source | License |
|---|---|---|
| CAN log | [comma2k19](https://github.com/commaai/comma2k19) `Example_1`, segment 40: 2018 Toyota RAV4, 60.0 s, 135,468 frames | MIT |
| DBC | [opendbc](https://github.com/commaai/opendbc): `toyota_nodsu_pt` (vehicle bus), `toyota_adas` (radar bus) | MIT |

The log contains four sources. The importer gives each one a channel name:

| channel | contents |
|---|---|
| `can0` | vehicle powertrain bus: speed, wheel speeds, steering angle, cruise state |
| `can1` | radar bus: 32 track messages at 20 Hz |
| `can0_tx` | frames that openpilot transmitted onto bus 0 (STEERING_LKA at 100 Hz, ACC_CONTROL) |
| `can1_tx` | frames that openpilot transmitted onto bus 1 |

comma2k19 stores the log as NumPy arrays. `canval import-comma2k19` converts them to a candump `.log` file. Two properties of the source matter for interpreting the results:

- **Payload length is reconstructed.** Payloads are stored as fixed-width NumPy bytes, which drops trailing `0x00` bytes. 46,529 of 135,468 payloads came back shorter than 8 bytes. The importer zero-pads payloads to the length the DBC declares. After padding, the Toyota checksum verifies on every frame of every checksummed message.
- **Timestamps come from the host.** The phone that received the panda's USB packets assigned them, not the CAN controller, and frames arrive in batches that share a timestamp. Measured jitter therefore includes logger effects.

Full provenance is in [data/raw/PROVENANCE.md](data/raw/PROVENANCE.md) and [data/dbc/SOURCE.md](data/dbc/SOURCE.md).

## How it works

```mermaid
flowchart LR
  LOG["CAN log<br/>.log .asc .blf .csv"] --> P["parse.py<br/>python-can + cantools"]
  DBC["DBC per bus"] --> P
  P --> F["frames<br/>(time, channel, id, bytes)"]
  P --> S["signals<br/>(time, message, signal, value, unit)"]
  SPEC["spec YAML<br/>REQ-xxx-nnn"] --> V["validators.py"]
  F --> V
  S --> V
  V --> FIND["findings<br/>each tagged with a requirement ID"]
  INJ["inject.py"] --> REL["v1.1 / v1.2 logs<br/>+ ground_truth.json"]
  REL --> V
  FIND --> ACC["accuracy.py<br/>precision / recall"]
  FIND --> R["report.py<br/>HTML + JSON"]
  ACC --> R
```

The parser produces two tables.

- **`frames`** keeps the raw bytes. Timing, dropout, counter and checksum checks need them.
- **`signals`** is the tidy decoded table: one row per signal per frame, with physical value and unit. Range, frozen and rule checks run on it.

### The spec is the requirements document

[data/spec/rav4_adas_spec.yaml](data/spec/rav4_adas_spec.yaml) holds 26 requirements. Which checks run depends on which fields a requirement sets:

```yaml
- id: REQ-LKA-001
  title: STEERING_LKA (0x2E4) is sent every 10 ms
  bus: can0_tx
  message: STEERING_LKA
  cycle_ms: 10          # -> timing check
  tolerance_ms: 15
  max_gap_ms: 50        # -> dropout check
  rationale: "[measured] mean 10.00 ms, worst window 12.08 ms, max gap 29.1 ms"

- id: REQ-RADAR-004
  title: Valid radar track longitudinal distance is within 0..300 m
  bus: can1
  message: TRACK_A_0
  signal: LONG_DIST
  unit: m               # -> unit check against the DBC
  range: dbc            # -> range check, limits taken from the DBC
  when: "TRACK_A_0.VALID == 1"

- id: REQ-LKA-005
  title: No steering torque is commanded without a steer request
  bus: can0_tx
  rule: "STEERING_LKA.STEER_REQUEST == 0 -> STEERING_LKA.STEER_TORQUE_CMD == 0"
```

Every limit names its source in its `rationale` field:

- **`[DBC]`** means the signal's range or unit as defined in the DBC.
- **`[openpilot]`** means openpilot's Toyota actuator limits: steer torque ±1500, acceleration −3.5 to 2.0 m/s².
- **`[measured]`** means the limit was calibrated on the baseline log.

Toyota's real interface specs are not public, so this is a reconstructed spec, not an OEM one.

At load time the spec is cross-checked against the DBCs. A requirement that names a message or signal missing from the DBC, or that uses an unknown key, fails immediately rather than silently passing.

**Traceability** works in both directions. Every finding carries the ID of the requirement it violates. The report links each requirement to its plots, and its last table maps every requirement to the source of its limit.

### Checks

| check | flags | how |
|---|---|---|
| timing | jitter or wrong cycle time | p95 of \|dt − cycle\| computed per 1 s window, so a finding says *when*; mean dt checked against the cycle |
| dropout | a gap above `max_gap_ms`, or a missing message | includes a message that stops before the end of the log |
| range / unit | values outside `[lo, hi]`; spec unit ≠ DBC unit | optional `when` condition, e.g. only for valid radar tracks |
| counter | a rolling-counter step ≠ +1 mod 2^bits | bit width read from the DBC; step 0 = stuck, step > 1 = frames lost |
| checksum | Toyota checksum mismatch | `(sum of ID bytes + length + sum of payload bytes except the last) & 0xFF` must equal the last byte |
| frozen | a signal unchanged for longer than `frozen_max_s` | only counted while the `when` condition holds (e.g. vehicle moving) |
| rule | `A -> B` violated | each referenced signal takes its most recent value at every timestamp (an as-of join, since messages arrive at different rates); optional `min_duration_s` debounce |

### Design decisions

- **Timing limits are calibrated to the logger.** On a 10 ms message the baseline's p95 inter-arrival time is 21.6 ms, and many frames share a USB-batch timestamp. Tolerances are set at about 1.25× the worst 1-second window in the baseline. The cost is that jitter below about 4 ms σ is mostly undetectable with this log (see the results below).
- **Rules are debounced.** At t = 38.2 s in the baseline, a road bump spiked the front wheel speeds. For a single 25 ms sample, vehicle speed and mean wheel speed differed by 5.3 km/h, above the 5 km/h limit. Real plausibility checks are debounced, so REQ-VEH-007 requires the violation to persist for 0.1 s. Widening the threshold would have hidden the transient instead of explaining it.
- **Injected faults preserve the bits the DBC doesn't describe.** A signal is changed by XOR-ing `encode(old) ^ encode(new)` onto the original payload, so every other bit stays exactly as the car sent it.
- **Senders recompute their own checksums.** A software bug that produces a bad value still produces a valid checksum, because the sending ECU computes it last. Value faults therefore recompute the checksum. Only the dedicated `bad_checksum` fault leaves it wrong.
- **Faults never target a requirement that already fails.** A requirement that fails on the baseline everywhere would mask the injected violation.
- **Scoring is relative to the baseline.** The baseline is real data with real findings. A finding in a faulted release counts as new only if no baseline finding with the same requirement and check overlaps it in time.

## What the real log shows

On the unmodified log, 24 of 26 requirements pass. The two failures are real properties of the capture:

- **REQ-ACC-006.** openpilot sends `ACC_CONTROL.ALLOW_LONG_PRESS = 3` for the whole minute, but the opendbc DBC declares the signal's range as `[0|2]`. Either the DBC range is wrong or the sender is. Either way, it is the kind of mismatch an interface spec exists to catch.
- **REQ-LKA-002.** The 6-bit STEERING_LKA counter shows four events with the step pattern `+2, −1, +2`. In each, two adjacent frames appear in swapped order. The pattern shows the frames were reordered, not lost. The source arrays are already in timestamp order and canval's sort is stable, so the swap is present in the original capture.

## Detection results

`canval inject` builds the three releases with seed 7:

- **v1.0** is the real log, unmodified.
- **v1.1** has one fault of each of the 7 fault types.
- **v1.2** has two faults of each type.

| release | requirements PASS / FAIL | new findings vs baseline | injected faults detected |
|---|---|---|---|
| v1.0 | 24 / 2 | (baseline) | — |
| v1.1 | 16 / 10 | 8 | 7 / 7 |
| v1.2 | 12 / 14 | 17 | 14 / 14 |

Twenty-one faults is a small sample, so `canval accuracy` also runs 30 seeds of 14 faults each, 420 faults in total:

| fault type | detected / injected | recall |
|---|---|---|
| implausible value (cross-signal rule) | 60 / 60 | 1.00 |
| out of range | 60 / 60 | 1.00 |
| stuck counter | 60 / 60 | 1.00 |
| bad checksum | 59 / 60 | 0.98 |
| dropped frames | 59 / 60 | 0.98 |
| frozen signal | 52 / 60 | 0.87 |
| timing jitter | 30 / 60 | 0.50 |
| **all** | **380 / 420** | **0.905** |

The sweep produced 532 findings that were not in the baseline:

- **Precision 1.000.** All 532 overlap an injected fault on a requirement that reads the faulted message.
- **Strict precision 0.814.** 433 of the 532 are on the exact requirement the fault targets. The rest are genuine side effects, such as a dropped frame also showing up as a counter jump.

Precision is high partly by construction: outside the fault windows, each faulted log is byte-identical to the baseline. It measures whether findings point at the right requirement. It is not a false-alarm rate on new real-world data, which this project has not measured.

Every miss has a measured cause:

- **Jitter (30 misses).** Detection rises with the injected σ: 4 of 23 caught at 2–4 ms, 12 of 21 at 4–6 ms, 14 of 16 at 6–8 ms. This is the cost of tolerances that sit above the logger's own timestamp noise.
- **Frozen (8 misses).** Every missed freeze lasted under the 0.5 s limit. The longest affected-frame span among the misses was 0.478 s.
- **Dropped frames (1 miss).** Two PCM_CRUISE frames were dropped over 0.068 s. The resulting gap stayed under the 100 ms `max_gap_ms`.
- **Bad checksum (1 miss).** The two flipped bits were bit 7 of payload byte 6 and bit 7 of the checksum byte itself. Both the payload sum and the stored checksum dropped by 128, so the frame still verifies. An additive checksum cannot catch this, and a CRC would.

## Adding requirements and checks

**A new requirement needs no code.** Add an entry to the spec YAML. The fields it sets decide which checks run, as the Checks table above shows: `cycle_ms` adds the timing check, `range` adds the range check, `rule` adds the rule check, and so on. At load time, `load_spec` rejects unknown keys, and `resolve` rejects any message or signal that the DBC for that bus doesn't define. A typo therefore fails loudly instead of silently passing.

**A new check type takes four small changes:**

1. `src/canval/spec.py`: add the field that turns it on to the `Requirement` dataclass, and add the check's name in `Requirement.checks()`.
2. `src/canval/validators.py`: write `check_<name>(req, log) -> list[Finding]`, tagging each finding with `req.id`, and register it in `CHECKS`.
3. `tests/test_validators.py`: add a test with a hand-made log that passes, and one that fails in a known window.
4. Optional, so `canval accuracy` measures the new check's recall: in `src/canval/inject.py`, add a fault type to `TYPES` and `EXPECTED_CHECK`, pick its targets in `_targets`, and write the mutation in `inject()`.

## Status

The full pipeline works end to end on the reference log: decode, validate, inject faults, score accuracy, and the regression report. All 33 tests pass. CI runs ruff, pytest on Python 3.11 and 3.12, and the regression report on every push.

Not done yet:

- More than one log.
- A false-alarm rate measured on new real drives.
- The items under Limitations.

## Limitations

- **CAN only.** There is no Automotive Ethernet, radar point cloud, camera or lidar support. Only classic CAN frames have been exercised. python-can reads CAN-FD frames, but no CAN-FD data has been tested.
- **One log.** All results come from one 60-second highway segment from one car. Thresholds calibrated on it may not transfer to other drives.
- **Reconstructed spec.** The spec is not an OEM document.
- **One checksum algorithm.** Only the Toyota additive checksum is implemented. AUTOSAR E2E CRC profiles are not.
- **No multiplexing exercised.** None of the messages in the spec are multiplexed. Decoding delegates multiplexing to cantools, but canval does not test it.
- **Channel names in ASC/BLF.** ASC and BLF files store channels as numbers, so the spec's bus names must be remapped, for example with `--dbc 0=path.dbc`.

## Layout

```
src/canval/   parse.py  spec.py  validators.py  inject.py  accuracy.py  report.py  cli.py
data/         dbc/ (opendbc + provenance)   raw/ (converted RAV4 log)   spec/ (requirements YAML)
tests/        hand-made test DBC and logs; unit tests for parse, spec, validators, inject; test_e2e.py
docs/         integration_procedure.md, report screenshots
```

Release validation procedure: [docs/integration_procedure.md](docs/integration_procedure.md).

![Violation plot: implausible vehicle speed caught by REQ-VEH-007](docs/report_violation.png)

## License

MIT, matching `pyproject.toml`. The DBC files and the RAV4 log come from commaai projects, which are also MIT; see `data/dbc/LICENSE` and `data/raw/PROVENANCE.md`.
