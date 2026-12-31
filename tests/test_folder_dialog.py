"""Окно выбора папки показывает подключённые диски."""
from PyQt6.QtWidgets import QApplication, QDialog, QFileDialog

from ui.widgets import folder_dialog
from ui.widgets.folder_dialog import pick_folder, writable_mounts

_TABLE = "\n".join([
    "/dev/nvme0n1p4 / ext4 rw 0 0",
    "/dev/sdf1 /media/u/DATA4 fuseblk rw,nosuid 0 0",
    "/dev/loop0 /media/u/DATA4/inner ext4 rw 0 0",
    r"/dev/sdg1 /media/u/My\040Disk ext4 rw 0 0",
    "/dev/sdh1 /media/u/READONLY vfat ro,nosuid 0 0",
    "/dev/sdc1 /media/u/CARD vfat rw 0 0",
    "tmpfs /mnt/tmp tmpfs rw 0 0",
])


def _table(tmp_path):
    f = tmp_path / "mounts"
    f.write_text(_TABLE)
    return str(f)


def test_writable_mounts(tmp_path):
    got = writable_mounts(lambda d: d == "/dev/sdc1", _table(tmp_path))
    assert got == ["/media/u/DATA4", "/media/u/My Disk"]
    assert writable_mounts(table=str(tmp_path / "нет")) == []


def test_sidebar_lists_disks(monkeypatch, tmp_path):
    app = QApplication.instance() or QApplication([])
    assert app
    monkeypatch.setattr(folder_dialog, "writable_mounts",
                        lambda skip=None: ["/media/u/DATA4"])
    seen = []

    def _exec(dlg):
        seen.extend(u.toLocalFile() for u in dlg.sidebarUrls())
        dlg.selectFile(str(tmp_path))
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(QFileDialog, "exec", _exec)
    assert pick_folder(None, "t", str(tmp_path.parent)) == str(tmp_path)
    assert "/media/u/DATA4" in seen
    monkeypatch.setattr(QFileDialog, "exec",
                        lambda d: QDialog.DialogCode.Rejected)
    assert pick_folder(None, "t") == ""
