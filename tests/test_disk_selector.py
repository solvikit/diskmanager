import os, sys
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt6.QtWidgets import QApplication
_app = QApplication.instance() or QApplication(sys.argv)
from ui.widgets.disk_selector import DiskSelector


def test_selection_survives_refresh():
    w = DiskSelector()
    seen = []
    w.device_changed.connect(seen.append)
    w.set_devices([("/dev/sda", "A"), ("/dev/sdb", "B")])
    w._combo.setCurrentIndex(1)
    w.set_devices([("/dev/sdc", "C"), ("/dev/sdb", "B")])
    assert w.current_device() == "/dev/sdb"
    assert seen[-1] == "/dev/sdb"


def test_items_with_health_get_dot_icons():
    w = DiskSelector()
    w.set_devices([("/dev/sda", "A", "Good"),
                   ("/dev/sdb", "B", "Bad"),
                   ("/dev/sdc", "C")])
    assert not w._combo.itemIcon(0).isNull()
    assert not w._combo.itemIcon(1).isNull()
    assert w._combo.itemIcon(2).isNull()  # без статуса — без иконки


def test_unknown_health_falls_back_to_muted():
    w = DiskSelector()
    w.set_devices([("/dev/sda", "A", "Weird")])
    assert not w._combo.itemIcon(0).isNull()
