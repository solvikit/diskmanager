"""Новые сигналы детектирования: NVMe media errors/spare, самотесты,
журнал ошибок ATA, расшифровка Seagate, динамика по истории."""
from core.device_state_store import DeviceSnapshot, SmartAttributeSnapshot
from core.prognosis_engine import _effective_raw, _growth, compute_prognosis
from core.smart_parser import normalize_smart
from core.smart_thresholds import SmartThresholds


def _status(norm):
    t = SmartThresholds()
    return t.get_overall_status({"normalized": norm}), t.get_worst_metric({"normalized": norm})


def test_nvme_media_errors_yellow():
    assert _status({"device_type": "NVMe", "temperature_c": 40, "nvme_media_errors": 3}) == (
        "yellow", ("yellow", "nvme_media_errors"))


def test_nvme_spare_levels():
    base = {"device_type": "NVMe", "temperature_c": 40, "nvme_spare_threshold": 10}
    assert _status({**base, "nvme_available_spare": 9})[0] == "red"
    assert _status({**base, "nvme_available_spare": 18})[0] == "yellow"
    assert _status({**base, "nvme_available_spare": 100, "nvme_media_errors": 0})[0] == "green"


def test_selftest_failed_red_and_ata_error_yellow():
    assert _status({"device_type": "SATA", "temperature_c": 30, "selftest_failed": True})[1] == (
        "red", "selftest_failed")
    assert _status({"device_type": "SATA", "temperature_c": 30, "ata_error_recent": True})[1] == (
        "yellow", "ata_error_recent")


def _selftest(value, hours):
    return {"status": {"value": value, "string": "x"}, "lifetime_hours": hours}


def test_selftest_parse_uses_latest_and_ignores_aborted():
    def failed(table):
        raw = {"ata_smart_self_test_log": {"standard": {"table": table}}}
        return normalize_smart(raw)["normalized"]["selftest_failed"]
    assert failed([_selftest(0x79, 100), _selftest(0, 50)]) is True       # свежий — read failure
    assert failed([_selftest(0, 100), _selftest(0x79, 50)]) is False      # старый сбой исправлен
    assert failed([_selftest(0x19, 100)]) is False                        # прерван хостом
    assert normalize_smart({})["normalized"]["selftest_failed"] is None


def test_ata_error_recent_window():
    def recent(err_h, poh):
        raw = {"ata_smart_attributes": {"table": [{"id": 9, "raw": {"value": poh}}]},
               "ata_smart_error_log": {"summary": {"table": [{"lifetime_hours": err_h}]}}}
        return normalize_smart(raw)["normalized"]["ata_error_recent"]
    assert recent(990, 1000) is True
    assert recent(100, 1000) is False


def test_effective_raw_seagate_and_others():
    assert _effective_raw(188, 85900656745) == 145            # 0x14,0x14,0x69
    assert _effective_raw(7, 13569296595, "ST500DM002") == 3
    assert _effective_raw(1, 4460264, "ST500DM002") == 0      # только операции, ошибок нет
    assert _effective_raw(1, 5, "WDC WD10EALX") == 5          # не Seagate — как есть


def _snap(raw187, model="WDC X"):
    return DeviceSnapshot(
        path="/dev/sdx", model=model, device_type="HDD", health_status="Good",
        smart_attributes=[SmartAttributeSnapshot(187, "Reported_Uncorrect", 100, 100, 0, raw187)],
    )


def test_growth_and_prognosis_escalation():
    hist = [{"attributes": [{"id": 187, "raw": 2}]}]  # самое старое
    assert _growth(_snap(7), hist) == {187: 5}
    assert _growth(_snap(2), hist) == {}
    assert _growth(_snap(7), None) == {}
    with_trend = compute_prognosis(_snap(7), history=hist)
    without = compute_prognosis(_snap(7))
    assert any("растёт" in f for f in with_trend["factors"])
    assert with_trend["confidence"] >= without["confidence"]


def test_seagate_packed_values_not_alarming():
    snap = DeviceSnapshot(
        path="/dev/sda", model="ST500DM002-1BD142", device_type="HDD", health_status="Good",
        smart_attributes=[SmartAttributeSnapshot(1, "Raw_Read_Error_Rate", 100, 100, 6, 4460264)],
    )
    res = compute_prognosis(snap)
    assert res["risk"] == "Low" and not res["factors"]


def test_crc_alarm_only_while_growing():
    from core.crc_trend import GROWTH_WINDOW_S, is_crc_growing
    t0 = 1_000_000.0
    assert is_crc_growing("SN1", 166, now=t0) is None             # первое наблюдение — база
    assert is_crc_growing("SN1", 166, now=t0 + 60) is False       # не растёт
    assert is_crc_growing("SN1", 170, now=t0 + 120) is True       # вырос
    assert is_crc_growing("SN1", 170, now=t0 + 3600) is True      # ещё в окне 7 суток
    assert is_crc_growing("SN1", 170, now=t0 + 120 + GROWTH_WINDOW_S + 1) is False
    assert is_crc_growing("SN2", 0, now=t0) is None               # другой диск независим


def test_crc_status_follows_growth_flag():
    base = {"device_type": "SATA", "temperature_c": 30, "udma_crc_errors": 166}
    assert _status({**base, "udma_crc_growing": False})[0] == "green"
    assert _status({**base, "udma_crc_growing": True})[1] == ("yellow", "udma_crc_errors")
    assert _status(base)[0] == "yellow"                            # нет данных о динамике — осторожно


def test_normalize_sets_crc_growing_from_serial():
    def raw(crc):
        return {"serial_number": "SN-CRC", "device": {"protocol": "ATA"},
                "ata_smart_attributes": {"table": [
                    {"id": 199, "name": "UDMA_CRC_Error_Count", "raw": {"value": crc, "string": str(crc)}}]}}
    assert normalize_smart(raw(166))["normalized"]["udma_crc_growing"] is None
    assert normalize_smart(raw(167))["normalized"]["udma_crc_growing"] is True


def test_normalize_temperature_zero_is_absent():
    # Картридер отдаёт temperature.current=0 — это «датчика нет», а не 0 °C.
    raw = {"device": {"type": "sat"}, "temperature": {"current": 0}}
    assert normalize_smart(raw)["normalized"]["temperature_c"] is None
    raw_neg = {"device": {"type": "sat"}, "temperature": {"current": -273}}
    assert normalize_smart(raw_neg)["normalized"]["temperature_c"] is None
