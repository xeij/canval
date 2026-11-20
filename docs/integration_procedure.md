# Integration procedure: validating a new release

This procedure checks a new software release's CAN output against the interface spec and compares it with the previous release. It assumes the repository is set up as described in the README (`uv sync --locked`).

## 1. Collect the log

- Record a drive or bench run with the release under test. Any python-can format works: `.log` (candump), `.asc`, `.blf`, `.csv`, `.trc`, or any of these gzipped.
- Use the same route, or the same bench scenario, as the baseline whenever possible. Timing and plausibility limits were calibrated on highway driving.
- Name the file after the release, using underscores rather than dots: `v1_3.log.gz`. python-can reads every suffix of a filename, so a name like `v1.3.log.gz` is taken as an unknown `.3.log.gz` format.
- **comma2k19 segments:** convert them first:
  ```sh
  uv run canval import-comma2k19 <segment>/processed_log/CAN/raw_can \
    --dbc data/dbc/toyota_nodsu_pt_generated.dbc --dbc can1=data/dbc/toyota_adas.dbc \
    --out v1_3.log.gz
  ```

## 2. Sanity-check decoding

```sh
uv run canval decode --log v1_3.log.gz \
  --dbc data/dbc/toyota_nodsu_pt_generated.dbc --dbc can1=data/dbc/toyota_adas.dbc
```

Expect `0 decode errors`. The reference RAV4 log gives 135,468 frames, 82 decoded (channel, ID) pairs and 545,000 signal rows.

Decode errors usually mean one of three things:

- the wrong DBC for this vehicle or bus
- payloads with the wrong length
- channel names that don't match the spec's `buses`. ASC and BLF files store channels as numbers, so map them with `--dbc 0=...`.

## 3. Validate the release on its own

```sh
uv run canval validate --log v1_3.log.gz --spec data/spec/rav4_adas_spec.yaml \
  --out out/v1_3.html --json out/v1_3.json
```

Each requirement prints PASS or FAIL. Exit code 1 means at least one requirement failed. That doesn't block the release by itself; step 5 decides.

## 4. Compare against the previous release

```sh
uv run canval regress --release v1.2=v1_2.log.gz --release v1.3=v1_3.log.gz \
  --spec data/spec/rav4_adas_spec.yaml --out out/regress_v1_3.html --json out/regress_v1_3.json
```

The first `--release` is the baseline. In the report:

- **Summary:** the "requirements regressed vs baseline" column lists requirements that passed on the baseline and fail now. Exit code 1 means this list is non-empty.
- **Requirements by release:** shaded cells are those regressions.
- **Findings:** for every release after the first, only findings that are *not* in the baseline are listed.

## 5. Triage each new finding

Open the requirement's violation plot (click its ID in the matrix). The right-hand panel zooms in on the first new finding.

| check | first questions |
|---|---|
| dropout | Is the gap in every message on the bus, which points to the logger or the bus? Or in one message only, which points to the sender task? |
| jitter / cycle | Does the jitter histogram widen around the cycle time, which suggests scheduler load? Or does the mean shift, which suggests the wrong task period was configured? |
| counter | Step 0 means the sender is re-sending a stale buffer. Step > 1 means frames were lost; check for a dropout at the same time. A `+2, −1, +2` pattern is two frames swapped. |
| checksum | Are the bad frames isolated (bus corruption) or present in every frame (wrong algorithm or wrong byte layout in the sender)? |
| range | A one-frame glitch, or a sustained value? Compare with the DBC scaling: a constant offset often means wrong scale or offset in the sender. |
| frozen | Does the rest of the frame keep updating? If so, the signal's source stalled. If the whole message stopped, it is a dropout instead. |
| rule | Plot both sides of the rule. A single-sample violation during a transient may need a `min_duration_s` debounce rather than a code fix. |

## 6. Known baseline findings

These two findings are present in the reference RAV4 log and are not regressions:

| requirement | finding | disposition |
|---|---|---|
| REQ-ACC-006 | `ALLOW_LONG_PRESS = 3` for the whole log; the DBC range is `[0|2]` | Open: needs a decision on whether the DBC range or the sender is wrong |
| REQ-LKA-002 | 4 counter events, each two adjacent frames in swapped capture order | Accepted: an ordering artifact in the capture, no frames lost |

## 7. Record the result

Attach `out/regress_v1_3.html` and `out/regress_v1_3.json` to the release ticket. The JSON lists each release's PASS/FAIL counts, regressed requirement IDs, new-finding count, and every finding with its requirement ID, time span, observed value and expected value.

## 8. Changing the spec

Change a limit only with a stated reason. Put the source in the requirement's `rationale` as `[DBC]`, `[openpilot]`, `[measured] <numbers>`, or a document reference.

After editing the spec:

```sh
uv run pytest                                    # the spec must still resolve against the DBC
uv run canval validate --log data/raw/rav4_2018_seg40.log.gz \
  --spec data/spec/rav4_adas_spec.yaml --out out/baseline.html
uv run canval accuracy --log data/raw/rav4_2018_seg40.log.gz \
  --spec data/spec/rav4_adas_spec.yaml --seeds 30
```

Check that the baseline still has only the known findings from section 6. Then compare the accuracy sweep with the previous numbers: recall 0.905 (380 of 420 faults) for the current spec. Loosening a tolerance trades fewer false alarms for more missed faults, and the sweep shows how many.
