from __future__ import annotations


def test_identify_controller_fallback_prefers_smartctl(monkeypatch):
    from core import controller_identity as ci

    monkeypatch.setattr(ci, "_resolve_host_for_ata_port", lambda _p: "host7")
    monkeypatch.setattr(
        ci,
        "_list_block_devices_by_host",
        lambda _n: [{"device_path": "/dev/sdb", "model": "", "serial": ""}],
    )
    monkeypatch.setattr(
        ci,
        "read_smart_via_helper",
        lambda *_a, **_kw: {"model_name": "ST5000DM", "serial_number": "SN5000"},
    )
    monkeypatch.setattr(ci, "_sg_inq_identity", lambda _d: ("", ""))

    out = ci.identify_controller_fallback("controller:ata8")
    assert out["ok"] is True
    assert out["device_path"] == "/dev/sdb"
    assert out["model"] == "ST5000DM"
    assert out["serial"] == "SN5000"
    assert out["source"] == "smartctl_sat"


def test_identify_controller_fallback_uses_sg_inq_when_smart_missing(monkeypatch):
    from core import controller_identity as ci

    monkeypatch.setattr(ci, "_resolve_host_for_ata_port", lambda _p: "host4")
    monkeypatch.setattr(
        ci,
        "_list_block_devices_by_host",
        lambda _n: [{"device_path": "/dev/sdc", "model": "", "serial": ""}],
    )
    monkeypatch.setattr(ci, "read_smart_via_helper", lambda *_a, **_kw: {"error": "helper_nonzero"})
    monkeypatch.setattr(ci, "_sg_inq_identity", lambda _d: ("WDC MODEL", "WDC-SN"))

    out = ci.identify_controller_fallback("controller:ata5")
    assert out["ok"] is True
    assert out["model"] == "WDC MODEL"
    assert out["serial"] == "WDC-SN"
    assert out["source"] == "sg_inq"
