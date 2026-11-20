from helpers import DB, make_log, status, stream

from canval import inject as I
from canval import validators as V
from canval.spec import Requirement, Spec

STATUS = DB.get_message_by_name("STATUS")


def test_set_signal_keeps_bits_the_dbc_does_not_describe():
    data = bytearray(status(0.0, speed=50.0, counter=3)[3])
    data[4] = 0xAA  # byte 4 is not covered by any STATUS signal
    new = I.set_signal(STATUS, bytes(data), "SPEED", 123.45)
    assert new[4] == 0xAA
    d = STATUS.decode(new)
    assert d["SPEED"] == 123.45 and d["COUNTER"] == 3


def test_fix_checksum_makes_frame_valid_again():
    data = I.set_signal(STATUS, status(0.0)[3], "SPEED", 99.0)
    assert V.toyota_checksum(0x64, data) != data[-1]
    fixed = I.fix_checksum(STATUS, data)
    assert V.toyota_checksum(0x64, fixed) == fixed[-1]


def test_injected_faults_are_recorded_and_detected(tmp_path):
    log = make_log(tmp_path, stream(t1=20.0))
    spec = Spec(
        "t",
        {},
        [
            Requirement("REQ-T-001", "counter", "can0", message="STATUS", counter="COUNTER"),
            Requirement(
                "REQ-T-002",
                "checksum",
                "can0",
                message="STATUS",
                checksum={"signal": "CHECKSUM", "algorithm": "toyota"},
            ),
        ],
    )
    frames, faults = I.inject(log, spec, "vX", ["stuck_counter", "bad_checksum"], seed=1)
    assert [f.expected_reqs for f in sorted(faults, key=lambda f: f.type)] == [
        ["REQ-T-002"],
        ["REQ-T-001"],
    ]
    found = {f.req_id for r in V.validate(spec, V.Log(frames, log.dbcs)) for f in r.findings}
    assert found == {"REQ-T-001", "REQ-T-002"}
