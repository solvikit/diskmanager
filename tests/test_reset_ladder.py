"""Reset ladder planning tests (W3.3): SATA soft→strong, NVMe, USB = no ladder."""

from __future__ import annotations

from core.reset_ladder import ResetStep, plan_ladder


def test_sata_ladder_soft_to_strong():
    assert [s.key for s in plan_ladder("hdd", via_usb=False)] == [
        "sg_reset",
        "ata_host_reset",
        "sata_soft_plug",
    ]


def test_nvme_ladder():
    assert [s.key for s in plan_ladder("nvme", via_usb=False)] == [
        "nvme_reset",
        "pcie_flr",
    ]


def test_usb_has_no_ladder():
    assert plan_ladder("hdd", via_usb=True) == []


def test_sata_ssd_uses_sata_ladder():
    # SATA SSD — та же лестница, что и у HDD (sg/ata через SCSI-слой).
    assert [s.key for s in plan_ladder("ssd", via_usb=False)] == [
        "sg_reset",
        "ata_host_reset",
        "sata_soft_plug",
    ]


def test_nvme_over_usb_has_no_ladder():
    assert plan_ladder("nvme", via_usb=True) == []


def test_steps_have_title_and_risk():
    for kind in ("hdd", "nvme"):
        for step in plan_ladder(kind, via_usb=False):
            assert isinstance(step, ResetStep)
            assert step.title.strip()
            assert step.risk.strip().startswith("Риск")
