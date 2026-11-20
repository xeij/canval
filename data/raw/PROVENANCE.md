# rav4_2018_seg40.log.gz — provenance

**Real vehicle data**, not simulated.

- Source: [commaai/comma2k19](https://github.com/commaai/comma2k19), MIT license, commit
  `4c7f1a6e1957745beadc1def0e7225f559b09a2a`.
- Segment: `Example_1/b0c9d2329ad1606b|2018-08-02--08-34-47/40/processed_log/CAN/raw_can`
  (dongle `b0c9d2329ad1606b` = 2018 Toyota RAV4 per the comma2k19 README). 60.0 s, 135,468 frames.
- Captured by a comma grey panda on California highway 280.

## Conversion

```
canval import-comma2k19 <raw_can dir> \
  --dbc data/dbc/toyota_nodsu_pt_generated.dbc --dbc can1=data/dbc/toyota_adas.dbc \
  --out data/raw/rav4_2018_seg40.log.gz
```

Channel mapping (comma2k19 `src` -> candump channel):

| src | channel | meaning |
|---|---|---|
| 0 | can0 | vehicle powertrain bus (received) |
| 1 | can1 | radar bus (received) |
| 128 | can0_tx | frames openpilot transmitted on bus 0 (e.g. STEERING_LKA, ACC_CONTROL) |
| 129 | can1_tx | frames openpilot transmitted on bus 1 (radar keep-alive messages) |

## Known reconstruction

comma2k19 stores payloads as numpy `|S8`, which drops trailing `0x00` bytes, so the true DLC is
lost (46,529 of 135,468 stored payloads were shorter than 8 bytes). The importer zero-pads payloads
of DBC-known messages back to the DBC length. Unknown messages keep their stored length. Toyota
checksums verify on every frame of every checksummed message after padding.

## Timestamps

Timestamps are host-side (the phone receiving panda USB packets), seconds since boot. Several frames
often share one timestamp, so measured inter-arrival jitter includes logger effects, not just bus
timing.
