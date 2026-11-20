# DBC provenance

From [commaai/opendbc](https://github.com/commaai/opendbc), MIT license (see `LICENSE`), commit `79ddcc7bb72d557fc5b20d038c0fad9c9d423446`.

- `toyota_adas.dbc`: copied verbatim from `opendbc/dbc/toyota_adas.dbc` (radar tracks, bus 1).
- `toyota_nodsu_pt_generated.dbc`: `opendbc/dbc/generator/toyota/toyota_nodsu_pt.dbc` with its
  `CM_ "IMPORT ..."` includes (`_toyota_2017.dbc`, `_toyota_adas_standard.dbc`) inlined, which is what
  opendbc's own `generator.py` does at build time.
