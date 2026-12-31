from pathlib import Path

from core.device_capabilities import detect


def _fake_block(root: Path, name: str, *, usb: bool, rotational: str, removable: str = "0",
                discard: str = "0") -> None:
    bus = "pci0000:00/0000:00:14.0/usb2/2-1/2-1:1.0/host6/target6:0:0/6:0:0:0" if usb \
        else "pci0000:00/0000:00:17.0/ata1/host0/target0:0:0/0:0:0:0"
    real = root / "devices" / bus / "block" / name
    (real / "queue").mkdir(parents=True)
    (real / "queue" / "rotational").write_text(rotational)
    (real / "queue" / "discard_max_bytes").write_text(discard)
    (real / "removable").write_text(removable)
    (root / "block").mkdir(exist_ok=True)
    (root / "block" / name).symlink_to(real)


def test_sata_hdd_gets_power_surface_remap(tmp_path):
    _fake_block(tmp_path, "sda", usb=False, rotational="1")
    caps = detect("/dev/sda", "HDD", sysfs=tmp_path)
    assert caps.kind == "hdd" and not caps.via_usb
    assert caps.power_management.available and caps.surface_scan.available
    assert caps.remap.available and not caps.trim.available


def test_usb_hdd_blocks_remap_and_power(tmp_path):
    _fake_block(tmp_path, "sdb", usb=True, rotational="1")
    caps = detect("/dev/sdb", "HDD", sysfs=tmp_path)
    assert caps.via_usb and caps.surface_scan.available
    assert not caps.remap.available and caps.remap.reason == "usb_bridge"
    assert not caps.power_management.available


def test_usb_flash_without_discard_has_no_trim(tmp_path):
    _fake_block(tmp_path, "sdc", usb=True, rotational="0", removable="1", discard="0")
    caps = detect("/dev/sdc", "Unknown", sysfs=tmp_path)
    assert caps.kind == "usb_flash"
    assert caps.surface_scan.available and not caps.remap.available
    assert not caps.trim.available and caps.trim.reason == "no_discard"


def test_ssd_with_discard_has_trim_no_surface(tmp_path):
    _fake_block(tmp_path, "sdd", usb=False, rotational="0", discard="2147450880")
    caps = detect("/dev/sdd", "SSD", sysfs=tmp_path)
    assert caps.trim.available
    assert not caps.surface_scan.available and caps.surface_scan.reason == "not_needed_ssd"


def test_missing_sysfs_entry_disables_dangerous_ops(tmp_path):
    # hot-unplug / sysfs недоступен: транспорт неизвестен —
    # ремап, управление питанием и сброс должны быть выключены
    caps = detect("/dev/sdz", "HDD", sysfs=tmp_path)
    assert not caps.via_usb
    assert not caps.remap.available and caps.remap.reason == "unknown_transport"
    assert not caps.power_management.available
    assert not caps.controller_reset.available
    # скан поверхности — только чтение, остаётся доступным
    assert caps.surface_scan.available
