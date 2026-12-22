import pytest

from bambu_mcp.parsing import deep_merge, parse_ams, parse_status, valid_tray_indexes

REPORT = {
    "print": {
        "gcode_state": "RUNNING",
        "subtask_name": "okaeri_cap",
        "mc_percent": 42,
        "mc_remaining_time": 37,
        "nozzle_temper": 219.8,
        "bed_temper": "55",
        "print_error": 0,
        "ams": {
            "tray_now": "1",
            "ams": [
                {
                    "id": "0",
                    "humidity": "4",
                    "humidity_raw": "38",
                    "temp": "27.5",
                    "tray": [
                        {"id": "0", "tray_type": "PLA", "tray_sub_brands": "PLA Basic",
                         "tray_color": "FF6A13FF", "remain": 80,
                         "tray_uuid": "A1B2C3", "nozzle_temp_min": "190", "nozzle_temp_max": "230"},
                        {"id": "1", "tray_type": "PETG", "tray_color": "000000FF", "remain": -1,
                         "tray_uuid": "00000000000000000000000000000000"},
                        {"id": "2"},
                    ],
                }
            ],
        },
        "vt_tray": {"id": "254", "tray_type": "", "remain": 0},
    }
}


def test_status():
    s = parse_status(REPORT)
    assert s["state"] == "RUNNING"
    assert s["progress_percent"] == 42
    assert s["bed_temp"] == 55
    assert s["error_code"] is None


def test_ams_slots():
    ams = parse_ams(REPORT)
    unit = ams["units"][0]
    assert unit["humidity_percent"] == 38
    pla, petg, empty = unit["slots"]
    assert pla == {
        "slot": "AMS1-1",
        "tray_index": 0,
        "status": "loaded",
        "empty": False,
        "material": "PLA",
        "name": "PLA Basic",
        "color": "#FF6A13",
        "remaining_percent": 80,
        "rfid": "A1B2C3",
        "nozzle_temp_range": [190, 230],
    }
    assert petg["remaining_percent"] is None  # -1 means unknown
    assert petg["rfid"] is None  # all-zero tag means no RFID
    assert empty["empty"] is True and empty["slot"] == "AMS1-3"
    assert ams["external_spool"]["empty"] is True
    assert ams["active_tray"] == "1"
    assert petg["tray_index"] == 1
    assert valid_tray_indexes(ams) == {0, 1}


def _report_with_bits(bits, trays):
    return {"print": {"ams": {"tray_exist_bits": bits, "ams": [{"id": "0", "tray": trays}]}}}


def test_non_rfid_spool_is_loaded_not_empty():
    # Slot 4 holds a spool with no RFID and no type set: the printer sends an
    # empty tray_type but the AMS sensor bit is on.
    trays = [
        {"id": "0", "tray_type": "PLA", "tray_color": "FF6A13FF"},
        {"id": "1", "tray_type": ""},
        {"id": "2", "tray_type": ""},
        {"id": "3", "tray_type": "", "tray_color": "00000000"},
    ]
    ams = parse_ams(_report_with_bits("9", trays))  # 0b1001: slots 1 and 4
    s1, s2, s3, s4 = ams["units"][0]["slots"]
    assert s1["status"] == "loaded"
    assert s2["status"] == "empty" and s2["empty"] is True
    assert s3["status"] == "empty"
    assert s4["status"] == "loaded_unknown"
    assert s4["empty"] is False and s4["material"] is None
    # Unknown material can't be used for ams_mapping.
    assert valid_tray_indexes(ams) == {0}


def test_sensor_says_empty_wins_over_stale_type():
    ams = parse_ams(_report_with_bits("0", [{"id": "0", "tray_type": "PLA"}]))
    assert ams["units"][0]["slots"][0]["status"] == "empty"


def test_second_unit_uses_its_own_bits():
    report = {"print": {"ams": {"tray_exist_bits": "10", "ams": [
        {"id": "0", "tray": [{"id": "0"}]},
        {"id": "1", "tray": [{"id": "0", "tray_type": ""}]},
    ]}}}
    units = parse_ams(report)["units"]
    assert units[0]["slots"][0]["status"] == "empty"
    assert units[1]["slots"][0]["status"] == "loaded_unknown"


def test_bad_exist_bits_fall_back_to_type():
    ams = parse_ams(_report_with_bits("zz", [{"id": "0", "tray_type": "PETG"}, {"id": "1"}]))
    a, b = ams["units"][0]["slots"]
    assert a["status"] == "loaded" and b["status"] == "empty"


def _statuses(report):
    return [s["status"] for u in parse_ams(report)["units"] for s in u["slots"]]


def test_int_and_0x_bits():
    trays = [{"id": "0", "tray_type": ""}, {"id": "1"}, {"id": "2", "tray_type": ""}]
    assert _statuses(_report_with_bits(5, trays)) == ["loaded_unknown", "empty", "loaded_unknown"]
    assert _statuses(_report_with_bits("0x1", trays)) == ["loaded_unknown", "empty", "empty"]


@pytest.mark.parametrize("bits", ["f", "0f", "000f", 15])
def test_missing_high_digits_mean_empty(bits):
    # The printer drops leading zeros: an empty AMS2 with a stale type stays empty.
    full = [{"id": str(i), "tray_type": "PLA"} for i in range(4)]
    report = {"print": {"ams": {"tray_exist_bits": bits, "ams": [
        {"id": "0", "tray": full},
        {"id": "1", "tray": [{"id": "0", "tray_type": "PLA"}]},
    ]}}}
    assert _statuses(report) == ["loaded"] * 4 + ["empty"]
    assert valid_tray_indexes(parse_ams(report)) == {0, 1, 2, 3}


def test_zero_bits_mark_stale_types_empty():
    report = _report_with_bits("0", [{"id": "0", "tray_type": "PLA"}])
    assert _statuses(report) == ["empty"]


@pytest.mark.parametrize("bits", ["-1", " 1", "+f", "f_f", "0x", ""])
def test_malformed_bits_fall_back_to_type(bits):
    trays = [{"id": "0", "tray_type": "PETG"}, {"id": "1", "tray_type": ""}]
    assert _statuses(_report_with_bits(bits, trays)) == ["loaded", "empty"]


def test_ams_ht_uses_type_check():
    report = {"print": {"ams": {"tray_exist_bits": "ffff", "ams": [
        {"id": "128", "tray": [{"id": "0", "tray_type": "PETG"}, {"id": "1"}]},
    ]}}}
    assert _statuses(report) == ["loaded", "empty"]


def test_deep_merge_keeps_old_fields():
    state = {"print": {"gcode_state": "IDLE", "mc_percent": 0}}
    deep_merge(state, {"print": {"mc_percent": 5}})
    assert state == {"print": {"gcode_state": "IDLE", "mc_percent": 5}}


def test_missing_everything():
    assert parse_ams({})["units"] == []
    assert parse_status({})["state"] is None
