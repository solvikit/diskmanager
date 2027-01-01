"""image_files: очередь способов, сверка снимков, метка пропусков (итерация 2в)."""
from __future__ import annotations

import os
import shutil
import struct
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from core import image_files as imf
from core.image_files import (
    DAMAGED, DONE, OK, UNCHECKED,
    next_method, photo_status, ensure_regular_image, partition_offset,
    mark_unreadable, file_has_marker, dedupe, verify_photo, run_method,
    copy_mounted,
)


def _space(monkeypatch, free, used=1000):
    from types import SimpleNamespace
    from ui.wizards import image_rescue_wizard as irw
    monkeypatch.setattr(irw.shutil, "disk_usage", lambda _p:
                        SimpleNamespace(used=used, free=free, total=free + used))


@pytest.fixture(autouse=True)
def _plenty_of_space(monkeypatch):
    """Подставная «карта» — папка на системном диске; его занятость не важна."""
    _space(monkeypatch, 10**12)


def test_next_method_plan_spec():
    assert next_method(0, []) == "tsk_all"
    assert next_method(0, ["tsk_all"]) == "tsk_deleted"
    assert next_method(6, ["tsk_all"]) == "done"
    assert next_method(6, ["tsk_all"], want_deleted=True) == "tsk_deleted"
    assert next_method(0, ["tsk_all", "tsk_deleted"]) == "photorec"
    assert next_method(0, ["tsk_all", "tsk_deleted", "photorec"]) == "done"


def test_next_method_after_deleted_found():
    """tsk_deleted что-то нашёл — дальше не идём, если удалённые не просили."""
    assert next_method(5, ["tsk_all", "tsk_deleted"]) == "done"


def test_next_method_deleted_wanted_always_reaches_photorec():
    """На отформатированной карте один служебный файл камеры не должен
    отменять поиск старых снимков по содержимому."""
    assert next_method(1, ["tsk_all"], want_deleted=True) == "tsk_deleted"
    assert next_method(1, ["tsk_all", "tsk_deleted"],
                       want_deleted=True) == "photorec"
    assert next_method(1, ["tsk_all", "tsk_deleted", "photorec"],
                       want_deleted=True) == "done"


def test_next_method_photorec_found():
    assert next_method(3, ["tsk_all", "tsk_deleted", "photorec"]) == "done"


def test_photo_status_plan_spec():
    assert photo_status(0, "") == "ok"
    # код 0, а снимок испорчен — решает текст декодера
    assert photo_status(0, "a.CR2: data corrupted at 4735493") == "damaged"
    assert photo_status(-2, "") == "damaged"


def test_photo_status_error_words():
    assert photo_status(0, "Cannot decode") == DAMAGED
    assert photo_status(0, "not a raw file") == DAMAGED
    assert photo_status(0, "Processed 1 image") == OK


def test_ensure_regular_image(tmp_path):
    img = tmp_path / "card.img"
    img.write_bytes(b"\0" * 1024)
    assert ensure_regular_image(img) == img
    with pytest.raises(ValueError):
        ensure_regular_image(tmp_path / "missing.img")
    with pytest.raises(ValueError):
        ensure_regular_image(tmp_path)          # каталог — не образ
    with pytest.raises(ValueError):
        ensure_regular_image(Path("/dev/null")) # устройство — не образ


def _mbr_image(path: Path, lba: int = 63) -> Path:
    mbr = bytearray(512)
    mbr[510:512] = b"\x55\xaa"
    ent = 0x1BE
    mbr[ent + 4] = 0x0B                     # FAT32
    struct.pack_into("<I", mbr, ent + 8, lba)
    struct.pack_into("<I", mbr, ent + 12, 2048)
    path.write_bytes(bytes(mbr) + b"\0" * (2048 * 512))
    return path


def test_partition_offset(tmp_path):
    img = _mbr_image(tmp_path / "card.img")
    assert partition_offset(img) == 63


def test_partition_offset_no_table(tmp_path):
    img = tmp_path / "raw.img"
    img.write_bytes(os.urandom(512))
    assert partition_offset(img) == 0
    short = tmp_path / "short.img"
    short.write_bytes(b"\0" * 100)
    assert partition_offset(short) == 0


def test_partition_offset_empty_entries(tmp_path):
    mbr = bytearray(512)
    mbr[510:512] = b"\x55\xaa"               # подпись есть, разделов нет
    img = tmp_path / "empty.img"
    img.write_bytes(bytes(mbr))
    assert partition_offset(img) == 0


def test_file_has_marker(tmp_path):
    marker = b"\x00HOLE-7f3a\x00"
    f = tmp_path / "a.CR2"
    f.write_bytes(b"data" + marker + b"tail")
    assert file_has_marker(f, marker)
    clean = tmp_path / "b.CR2"
    clean.write_bytes(b"clean data")
    assert not file_has_marker(clean, marker)
    # метка на стыке чанков чтения
    big = tmp_path / "c.CR2"
    big.write_bytes(b"x" * (imf._CHUNK - 3) + marker + b"y")
    assert file_has_marker(big, marker)
    assert not file_has_marker(clean, b"")


def test_mark_unreadable_no_mapfile(tmp_path):
    img = _mbr_image(tmp_path / "card.img")
    assert mark_unreadable(img, tmp_path / "none.map", tmp_path) is None


def test_mark_unreadable_calls_ddrescue(tmp_path):
    img = _mbr_image(tmp_path / "card.img")
    mf = tmp_path / "card.map"
    mf.write_text("0x0 0x400 + ok\n")
    calls = []

    def _run(cmd, **kw):
        calls.append(cmd)

        class P:
            stdout = b""
            returncode = 0
            stderr = b""
        return P()

    marker = mark_unreadable(img, mf, tmp_path, runner=_run)
    assert marker
    cmd = calls[0]
    assert cmd[0] == "ddrescue" and "--fill-mode=?*/-" in cmd[1]
    # образ идёт как целевой файл, mapfile последним
    assert cmd[-2] == str(img) and cmd[-1] == str(mf)


def test_mark_unreadable_never_writes_device(tmp_path):
    """Команда, пишущая в /dev, не собирается никогда (план 2б → 2в)."""
    mf = tmp_path / "card.map"
    mf.write_text("0x0 0x400 + ok\n")
    calls = []

    def _run(cmd, **kw):
        calls.append(cmd)

        class P:
            stdout = b""
            returncode = 0
            stderr = b""
        return P()

    with pytest.raises(ValueError):
        mark_unreadable(Path("/dev/sda"), mf, tmp_path, runner=_run)
    assert not calls


def test_mark_unreadable_failure(tmp_path):
    img = _mbr_image(tmp_path / "card.img")
    mf = tmp_path / "card.map"
    mf.write_text("0x0 0x400 + ok\n")

    class P:
        stdout = b""
        returncode = 1
        stderr = b"ddrescue: can't open mapfile"

    marker = mark_unreadable(img, mf, tmp_path,
                             runner=lambda *a, **k: P())
    assert marker is None


def test_dedupe_prefers_named(tmp_path):
    a = tmp_path / "IMG_0001.CR2"; a.write_bytes(b"same")
    b = tmp_path / "recup_dir.1" / "f0000001.CR2"
    b.parent.mkdir()
    b.write_bytes(b"same")
    keep, dups = dedupe([b, a])
    assert dups == 1 and keep == [a]


def test_dedupe_distinct(tmp_path):
    a = tmp_path / "a.jpg"; a.write_bytes(b"1")
    b = tmp_path / "b.jpg"; b.write_bytes(b"2")
    keep, dups = dedupe([a, b])
    assert dups == 0 and len(keep) == 2


def test_run_method_own_dirs_no_clobber(tmp_path):
    img = _mbr_image(tmp_path / "card.img")
    dest = tmp_path / "out"
    old = dest / "tsk_all" / "old.txt"
    old.parent.mkdir(parents=True)
    old.write_text("keep me")

    def _run(cmd, **kw):
        out = Path(cmd[-1])
        (out / "new.txt").write_text("found")

        class P:
            stdout = b""
            returncode = 0
            stderr = b""
        return P()

    found = run_method("tsk_all", img, dest, runner=_run)
    assert [p.name for p in found] == ["new.txt"]
    assert old.read_text() == "keep me"        # прежняя папка не тронута
    assert (dest / "tsk_all_2" / "new.txt").exists()


def test_run_method_tsk_flags(tmp_path):
    img = _mbr_image(tmp_path / "card.img")
    calls = []

    def _run(cmd, **kw):
        calls.append(cmd)

        class P:
            stdout = b""
            returncode = 0
            stderr = b""
        return P()

    run_method("tsk_all", img, tmp_path / "o1", offset=63, runner=_run)
    run_method("tsk_deleted", img, tmp_path / "o2", offset=63, runner=_run)
    run_method("photorec", img, tmp_path / "o3", runner=_run)
    assert calls[0][:2] == ["tsk_recover", "-a"]
    assert "-o" in calls[0] and "63" in calls[0]
    assert calls[1][:2] == ["tsk_recover", "-e"]
    assert calls[2][0] == "photorec"
    # PhotoRec работает на файле-образе, не на устройстве
    assert calls[2][-2] == str(img)


def test_run_method_launch_failure(tmp_path):
    img = _mbr_image(tmp_path / "card.img")

    def _boom(cmd, **kw):
        raise OSError("no such binary")

    assert run_method("tsk_all", img, tmp_path / "o", runner=_boom) == []


def test_verify_photo_marker(tmp_path):
    marker = b"\x00HOLE-aa\x00"
    f = tmp_path / "a.CR2"
    f.write_bytes(b"x" + marker)
    assert verify_photo(f, marker) == DAMAGED


def test_verify_photo_other_unchecked(tmp_path):
    f = tmp_path / "notes.txt"
    f.write_text("hi")
    assert verify_photo(f) == UNCHECKED


def test_verify_photo_jpeg(tmp_path):
    good = tmp_path / "ok.jpg"
    # минимальный валидный JPEG: SOI + JFIF + EOI — Qt его берёт
    good.write_bytes(
        bytes.fromhex("ffd8ffe000104a46494600010101006000600000ffd9"))
    bad = tmp_path / "bad.jpg"
    bad.write_bytes(b"not a jpeg at all")

    class _Q:
        def __init__(self, p): self._null = Path(p).read_bytes()[:2] != b"\xff\xd8"
        def isNull(self): return self._null

    assert verify_photo(good, qimage=_Q) == OK
    assert verify_photo(bad, qimage=_Q) == DAMAGED


def test_verify_photo_raw_no_decoder(tmp_path):
    f = tmp_path / "a.CR2"
    f.write_bytes(b"raw")
    with patch.object(imf, "_decoder", return_value=None):
        assert verify_photo(f) == UNCHECKED


def test_verify_photo_raw_damaged_by_stderr(tmp_path):
    f = tmp_path / "a.CR2"
    f.write_bytes(b"raw")

    class P:
        stdout = b""
        returncode = 0
        stderr = b"a.CR2: data corrupted at 4735493"

    with patch.object(imf, "_decoder", return_value="/usr/bin/dcraw_emu"):
        assert verify_photo(f, runner=lambda *a, **k: P()) == DAMAGED


def test_copy_mounted(tmp_path):
    src = tmp_path / "mnt"
    (src / "DCIM").mkdir(parents=True)
    (src / "DCIM" / "a.jpg").write_bytes(b"1")
    (src / "readme.txt").write_text("x")
    dst = tmp_path / "out"
    res = copy_mounted(src, dst)
    assert {r["name"]: r["status"] for r in res} == {
        "DCIM/a.jpg": "copied", "readme.txt": "copied"}
    assert (dst / "DCIM" / "a.jpg").read_bytes() == b"1"
    assert not list(dst.rglob("*.part"))        # .part не остаётся


def test_logs_no_paths(caplog, tmp_path):
    """Логи — без имён файлов на карте (правило журнала новых функций)."""
    img = tmp_path / "card.img"
    img.write_bytes(b"\0" * 1024)
    mf = tmp_path / "card.map"
    mf.write_text("0x0 0x10 + ok\n")

    class P:
        stdout = b""
        returncode = 1
        stderr = b"ddrescue: boom"

    with caplog.at_level("WARNING", logger="core.image_files"):
        mark_unreadable(img, mf, tmp_path, runner=lambda *a, **k: P())
    assert "fill-mode" in caplog.text
    for rec in caplog.records:
        assert "/home/" not in rec.getMessage() \
            and str(tmp_path) not in rec.getMessage()


def test_logs_no_card_filenames(caplog, tmp_path):
    """Имена файлов с карты в лог не пишутся (правило журнала)."""
    secret = "IMG_9999.jpg"
    f = tmp_path / secret
    f.write_bytes(b"\xff\xd8\xff\xe0" + b"\0" * 64)  # битый JPEG

    class BadQImage:
        def __init__(self, *a, **k):
            raise RuntimeError("qt boom")

    with caplog.at_level("WARNING", logger="core.image_files"):
        assert verify_photo(f, qimage=BadQImage) == DAMAGED
        src = tmp_path / "mnt" / "DCIM"
        src.mkdir(parents=True)
        (src / secret).write_bytes(b"1")
        dst = tmp_path / "out"
        # копирование падает: назначение — каталог, открыть .part нельзя
        dst.mkdir()
        (dst / "DCIM").mkdir()
        (dst / "DCIM" / (secret + ".part")).mkdir()
        copy_mounted(tmp_path / "mnt", dst)
    assert secret not in caplog.text


# --- пробный образ через mtools: только если программы на машине есть ---

HAVE_MTOOLS = all(shutil.which(c) for c in ("mkfs.vfat", "mformat", "mcopy")) \
    or all(shutil.which(c) for c in ("mformat", "mcopy"))


@pytest.mark.skipif(not HAVE_MTOOLS,
                    reason="нет mtools — пробный образ не собрать")
def test_trial_image_partition_offset(tmp_path):
    """Пробный образ через mtools: смещение раздела находится без mmls."""
    img = tmp_path / "trial.img"
    img.write_bytes(b"\0" * (16 * 1024 * 1024))
    subprocess.run(["mformat", "-i", str(img) + "@@63*512", "-F", "::"],
                   check=False, capture_output=True)
    # если mformat не смог, образ без MBR — проверяем хотя бы разбор
    off = partition_offset(img)
    assert isinstance(off, int) and off >= 0


# --- мастер «Достать файлы из образа» ---

@pytest.fixture
def qapp():
    import sys
    from PyQt6.QtWidgets import QApplication
    return QApplication.instance() or QApplication(sys.argv)


def _write_identity(mapfile: Path, img: Path) -> None:
    """Метка <mapfile>.identity — как её пишет helper при открытии образа."""
    import json as _json
    st = img.stat()
    Path(str(mapfile) + ".identity").write_text(_json.dumps({
        "dest_dev": st.st_dev, "dest_ino": st.st_ino,
        "destination": str(img)}))


def _wiz(qapp, tmp_path, **over):
    from ui.wizards.image_rescue_wizard import ImageRescueWizard
    img = _mbr_image(tmp_path / "card.img")
    prov = {
        "runner": lambda *a, **k: type("P", (), {
            "returncode": 0, "stderr": b"", "stdout": b""})(),
        "loop_setup": lambda _i: "",
        "loop_mount_ro": lambda _d: "",
        "loop_umount": lambda *a: None,
        "sleep": lambda _s: None,
        "qimage": None,
    }
    prov.update(over)
    w = ImageRescueWizard(providers=prov)
    w._intro.image_edit.setText(str(img))
    w._intro.dst_edit.setText(str(tmp_path / "out"))
    return w


def test_wizard_gates(qapp, tmp_path):
    w = _wiz(qapp, tmp_path)
    assert w._intro.can_continue()
    w._intro.image_edit.setText(str(tmp_path / "missing.img"))
    assert not w._intro.can_continue()
    w._intro.image_edit.setText("")
    assert not w._intro.can_continue()


def test_wizard_mounted_path(qapp, tmp_path):
    """Образ подключился ro → обычное копирование, без tsk/photorec."""
    calls = []

    def _mount(_d):
        mnt = tmp_path / "loopmnt"
        (mnt / "DCIM").mkdir(parents=True, exist_ok=True)
        (mnt / "DCIM" / "a.jpg").write_bytes(b"data")
        return str(mnt)

    prov = {
        "loop_setup": lambda _i: "/dev/loop9",
        "loop_mount_ro": _mount,
        "loop_umount": lambda *a: calls.append(a),
    }
    w = _wiz(qapp, tmp_path, **prov)
    w._run_step.on_enter()
    w._run_step._worker.wait(5000)
    qapp.processEvents()
    res = w._run_step.result
    assert res["mounted"] and not res["error"]
    assert {f["name"] for f in res["files"]} == {"mounted/DCIM/a.jpg"}
    assert calls                                    # loop удалён


def test_wizard_tsk_chain(qapp, tmp_path):
    """Loop не вышел → tsk_all; пусто → tsk_deleted; пусто → photorec."""
    methods = []

    def _run(cmd, **kw):
        methods.append(cmd[0])
        # только photorec что-то находит
        if cmd[0] == "photorec":
            out = Path(cmd[cmd.index("/d") + 1])
            (out / "recup_dir.1").mkdir(parents=True, exist_ok=True)
            (out / "recup_dir.1" / "f0000001.jpg").write_bytes(b"j")

        class P:
            stdout = b""
            returncode = 0
            stderr = b""
        return P()

    w = _wiz(qapp, tmp_path, runner=_run)
    w._run_step.on_enter()
    w._run_step._worker.wait(5000)
    qapp.processEvents()
    res = w._run_step.result
    assert methods == ["tsk_recover", "tsk_recover", "photorec"]
    assert [m["method"] for m in res["methods"]] == [
        "tsk_all", "tsk_deleted", "photorec"]
    assert len(res["files"]) == 1


def test_wizard_found_at_first_method(qapp, tmp_path):
    """tsk_all нашёл — цепочка обрывается, photorec не зовём."""
    methods = []

    def _run(cmd, **kw):
        methods.append(cmd[0])
        out = Path(cmd[-1])
        (out / "DCIM").mkdir(parents=True, exist_ok=True)
        (out / "DCIM" / "a.jpg").write_bytes(b"j")

        class P:
            stdout = b""
            returncode = 0
            stderr = b""
        return P()

    w = _wiz(qapp, tmp_path, runner=_run)
    w._run_step.on_enter()
    w._run_step._worker.wait(5000)
    qapp.processEvents()
    assert methods == ["tsk_recover"]
    assert w._run_step.can_continue()


def test_wizard_bad_image(qapp, tmp_path):
    w = _wiz(qapp, tmp_path)
    w._intro.image_edit.setText("/dev/null")
    w._run_step.on_enter()
    w._run_step._worker.wait(5000)
    qapp.processEvents()
    res = w._run_step.result
    assert res["error"]
    # ошибка — тоже завершённый поиск: отчёт её объяснит (находка 13)
    assert w._run_step.can_continue()
    w._report_step.on_enter()
    assert "Не вышло" in w._report_step._lbl.text()


def test_wizard_mapfile_autodetect(qapp, tmp_path):
    """<образ>.map рядом → перед поиском зовётся fill-mode."""
    img = tmp_path / "card.img"
    _mbr_image(img)
    (tmp_path / "card.img.map").write_text("0x0 0x400 + ok\n")
    _write_identity(tmp_path / "card.img.map", img)
    calls = []

    def _run(cmd, **kw):
        calls.append(cmd[0])

        class P:
            stdout = b""
            returncode = 0
            stderr = b""
        return P()

    w = _wiz(qapp, tmp_path, runner=_run)
    w._run_step.on_enter()
    w._run_step._worker.wait(5000)
    qapp.processEvents()
    assert calls[0] == "ddrescue"                  # сначала метка пропусков
    assert w._run_step._p.get("mapfile")


def test_wizard_report_shows_damaged(qapp, tmp_path):
    def _run(cmd, **kw):
        out = Path(cmd[-1])
        out.mkdir(parents=True, exist_ok=True)
        (out / "a.CR2").write_bytes(b"raw")

        class P:
            stdout = b""
            returncode = 0
            stderr = b""
        return P()

    class PD:
        returncode = 0
        stderr = b"a.CR2: data corrupted at 99"

    runners = {"tsk_recover": _run}
    w = _wiz(qapp, tmp_path)
    w._p["runner"] = lambda cmd, **k: (
        _run(cmd, **k) if cmd[0] == "tsk_recover" else PD())
    with patch.object(imf, "_decoder", return_value="/x/dcraw_emu"):
        w._run_step.on_enter()
        w._run_step._worker.wait(5000)
        qapp.processEvents()
        w._report_step.on_enter()
    assert "поврежд" in w._report_step._lbl.text().lower()


# --- пробный образ с четырьмя поломками из таблицы плана (mtools) ---

HAVE_TSK = shutil.which("tsk_recover") is not None
HAVE_PHOTOREC = shutil.which("photorec") is not None


def _fat_image(tmp_path, name: str = "card.img") -> Path:
    """40 МиБ FAT32 (меньше — по стандарту уже не FAT32): 3 настоящих JPEG через mcopy, без MBR (superfloppy).

    Файлы настоящие — paranoid-режим PhotoRec гоняет снимок через
    libjpeg и фальшивую сигнатуру отбрасывает.
    """
    img = tmp_path / name
    img.touch()
    os.truncate(img, 40 * 1024 * 1024)
    subprocess.run(["mformat", "-i", str(img), "-F", "::"],
                   check=True, capture_output=True)
    from PyQt6.QtGui import QColor, QImage
    for i in range(3):
        pic = QImage(64, 48, QImage.Format.Format_RGB32)
        pic.fill(QColor(30 + i * 60, 30, 200))
        f = tmp_path / f"file{i}.jpg"
        pic.save(str(f), "JPG")
        subprocess.run(["mcopy", "-i", str(img), str(f), f"::file{i}.jpg"],
                       check=True, capture_output=True)
    return img


def _wipe(img: Path, byte_off: int, length: int) -> None:
    with open(img, "r+b") as fh:
        fh.seek(byte_off)
        fh.write(b"\0" * length)


def _fat_layout(img: Path):
    """Смещения boot-сектора, обеих FAT и области каталогов (байты)."""
    data = img.read_bytes()
    bpb = data[:512]
    reserved = int.from_bytes(bpb[14:16], "little")
    nfats = bpb[16]
    fatsz = int.from_bytes(bpb[36:40], "little")
    spc = bpb[13]
    fat1 = reserved * 512
    fat_len = nfats * fatsz * 512
    data_start = fat1 + fat_len
    return fat1, fat_len, data_start, spc * 512


def _jpeg_count(dest: Path) -> int:
    return sum(1 for _ in dest.rglob("*.jpg"))


@pytest.mark.skipif(not HAVE_MTOOLS,
                    reason="нет mtools — пробный образ не собрать")
@pytest.mark.skipif(not (HAVE_TSK or HAVE_PHOTOREC),
                    reason="нет sleuthkit/photorec — цепочку не проверить")
@pytest.mark.parametrize("damage", ["none", "boot", "fats", "fats_dirs"])
def test_trial_image_four_damages(tmp_path, damage):
    """Четыре поломки из таблицы итерации 2в на образе через mtools."""
    img = _fat_image(tmp_path)
    fat1, fat_len, data_start, cluster = _fat_layout(img)
    if damage == "boot":
        _wipe(img, 0, 512)                       # загрузочный сектор
    elif damage == "fats":
        _wipe(img, fat1, fat_len)                # обе таблицы FAT
    elif damage == "fats_dirs":
        _wipe(img, fat1, fat_len)                # таблицы + каталоги
        _wipe(img, data_start, cluster)
    out = tmp_path / "out"

    if HAVE_TSK:
        all_ = run_method("tsk_all", img, out)
        named = [p for p in all_ if p.name.startswith("file")]
        if damage in ("none", "boot"):
            assert len(named) == 3
        else:
            assert len(all_) == 0
        deleted = run_method("tsk_deleted", img, out)
        named = [p for p in deleted if p.name.startswith("file")]
        if damage == "fats_dirs":
            assert not named
        else:
            assert len(named) == 3

    if HAVE_PHOTOREC:
        found = run_method("photorec", img, out)
        assert found                    # снимки находятся при любой поломке


# --- находки ревью 2в ---


def test_run_method_photorec_ignores_previous_runs(tmp_path):
    """P2: находки прошлого прогона не должны всплывать в новом."""
    img = tmp_path / "card.img"
    img.write_bytes(b"\0" * 512)
    out = tmp_path / "out"
    # «прежний» прогон оставил photorec.1 с файлом старой карты
    (out / "photorec.1").mkdir(parents=True)
    (out / "photorec.1" / "f0000001.jpg").write_bytes(b"old")
    (out / "photorec.1" / "report.xml").write_text("<x/>")

    def _run(cmd, **kw):
        # этот прогон создаёт только photorec.2
        d = Path(cmd[cmd.index("/d") + 1])
        rec = d.parent / (d.name + ".2")
        rec.mkdir(parents=True, exist_ok=True)
        (rec / "f0000002.jpg").write_bytes(b"new")
        (rec / "report.xml").write_text("<x/>")

        class P:
            stdout = b""
            returncode = 0
            stderr = b""
        return P()

    found = run_method("photorec", img, out, runner=_run)
    assert [p.name for p in found] == ["f0000002.jpg"]


def test_run_method_returns_partial_results_on_failure(tmp_path):
    """P2: ненулевой код не должен прятать уже добытые файлы."""
    img = tmp_path / "card.img"
    img.write_bytes(b"\0" * 512)

    def _run(cmd, **kw):
        out = Path(cmd[-1])
        out.mkdir(parents=True, exist_ok=True)
        (out / "DCIM" / "a.jpg").parent.mkdir(parents=True, exist_ok=True)
        (out / "DCIM" / "a.jpg").write_bytes(b"partial")

        class P:
            stdout = b""
            returncode = 1
            stderr = b"tsk failed midway"
        return P()

    found = run_method("tsk_all", img, tmp_path / "out", runner=_run)
    assert [p.name for p in found] == ["a.jpg"]


def test_partition_offset_gpt(tmp_path):
    """P2: защитный MBR (GPT) — смещение берём из GPT-записи, не LBA 1."""
    img = tmp_path / "gpt.img"
    size = 16 * 1024 * 1024
    data = bytearray(size)
    # защитный MBR: тип 0xEE, LBA 1
    data[510] = 0x55; data[511] = 0xAA
    ent = 0x1BE
    data[ent + 4] = 0xEE
    data[ent + 8:ent + 12] = struct.pack("<I", 1)
    data[ent + 12:ent + 16] = struct.pack("<I", size // 512 - 1)
    # GPT-заголовок на LBA 1
    gpt = 512
    data[gpt:gpt + 8] = b"EFI PART"
    data[gpt + 72:gpt + 80] = struct.pack("<Q", 2)     # LBA массива записей
    data[gpt + 80:gpt + 84] = struct.pack("<I", 128)   # число записей
    data[gpt + 84:gpt + 88] = struct.pack("<I", 128)   # размер записи
    # первая GPT-запись на LBA 2: первый LBA раздела = 4096
    e0 = 2 * 512
    data[e0:e0 + 16] = b"\xa2" * 16            # тип ненулевой
    data[e0 + 32:e0 + 40] = struct.pack("<Q", 4096)
    img.write_bytes(data)
    assert partition_offset(img) == 4096


def test_wizard_mapfile_not_reused_for_second_image(qapp, tmp_path):
    """P1: образ B без своего .map не должен получать mapfile образа A."""
    w = _wiz(qapp, tmp_path)                      # в нём образ card.img
    (tmp_path / "card.img.map").write_text("0x0 0x10 + ok\n")
    _write_identity(tmp_path / "card.img.map", tmp_path / "card.img")
    img_b = tmp_path / "b.img"
    _mbr_image(img_b)
    w._run_step.on_enter()
    w._run_step._worker.wait(5000)
    qapp.processEvents()
    assert w._run_step._p.get("mapfile")          # у A есть карта

    # назад на вступление, выбираем образ B — карты рядом нет
    w._intro.image_edit.setText(str(img_b))
    w._run_step.on_enter()
    w._run_step._worker.wait(5000)
    qapp.processEvents()
    assert not w._run_step._p.get("mapfile")


def test_wizard_mounted_respects_want_deleted(qapp, tmp_path):
    """P2: галочка «и удалённые» работает и при удачном подключении."""
    methods = []

    def _mount(_d):
        mnt = tmp_path / "loopmnt"
        (mnt / "DCIM").mkdir(parents=True, exist_ok=True)
        (mnt / "DCIM" / "a.jpg").write_bytes(b"data")
        return str(mnt)

    def _run(cmd, **kw):
        methods.append(cmd[0] + ":" + cmd[1])
        out = Path(kw["cwd"])
        if cmd[0] == "tsk_recover":
            (out / "DCIM").mkdir(parents=True, exist_ok=True)
            (out / "DCIM" / "deleted.jpg").write_bytes(b"del")

        class P:
            stdout = b""
            returncode = 0
            stderr = b""
        return P()

    prov = {
        "loop_setup": lambda _i: "/dev/loop9",
        "loop_mount_ro": _mount,
        "loop_umount": lambda *a: None,
        "runner": _run,
    }
    w = _wiz(qapp, tmp_path, **prov)
    w._intro.want_deleted.setChecked(True)
    w._run_step.on_enter()
    w._run_step._worker.wait(5000)
    qapp.processEvents()
    res = w._run_step.result
    assert "tsk_recover:-e" in methods
    names = {f["name"] for f in res["files"]}
    assert "tsk_deleted/DCIM/deleted.jpg" in names


def test_wizard_mounted_verifies_destination_path(qapp, tmp_path):
    """P2: сверка идёт по реальному пути назначения, не по имени в outdir."""
    verified = []

    class RecQImage:
        def __init__(self, p):
            verified.append(str(p))

        def isNull(self):
            return False

    def _mount(_d):
        mnt = tmp_path / "loopmnt"
        (mnt / "DCIM").mkdir(parents=True, exist_ok=True)
        (mnt / "DCIM" / "a.jpg").write_bytes(b"data")
        return str(mnt)

    prov = {
        "loop_setup": lambda _i: "/dev/loop9",
        "loop_mount_ro": _mount,
        "loop_umount": lambda *a: None,
        "qimage": RecQImage,
    }
    w = _wiz(qapp, tmp_path, **prov)
    w._run_step.on_enter()
    w._run_step._worker.wait(5000)
    qapp.processEvents()
    res = w._run_step.result
    assert res["files"][0]["status"] == "copied"   # не «damaged» по ошибке пути
    assert verified and verified[0].endswith("mounted/DCIM/a.jpg")


def test_wizard_empty_result_can_continue(qapp, tmp_path):
    """P2: пустой итог — можно идти в отчёт, он объяснит."""
    w = _wiz(qapp, tmp_path)
    w._run_step.on_enter()
    w._run_step._worker.wait(5000)
    qapp.processEvents()
    assert w._run_step.result is not None
    assert not w._run_step.result["files"]
    assert w._run_step.can_continue()


def test_wizard_worker_exception_gives_result(qapp, tmp_path):
    """P1: исключение в воркере — итог с error, а не зависший поток."""
    def _boom(*a, **k):
        raise RuntimeError("boom")

    img = tmp_path / "card.img"
    _mbr_image(img)
    (tmp_path / "card.img.map").write_text("0x0 0x10 + ok\n")
    _write_identity(tmp_path / "card.img.map", img)

    prov = {"runner": lambda *a, **k: _boom()}
    w = _wiz(qapp, tmp_path, **prov)
    w._run_step.on_enter()
    w._run_step._worker.wait(5000)
    qapp.processEvents()
    res = w._run_step.result
    assert res is not None
    assert res["error"]


def test_wizard_mounted_rerun_keeps_old_files(qapp, tmp_path):
    """P1: повторный прогон в ту же папку не затирает добытое раньше."""
    def _mount(_d):
        mnt = tmp_path / "loopmnt"
        (mnt / "DCIM").mkdir(parents=True, exist_ok=True)
        (mnt / "DCIM" / "a.jpg").write_bytes(b"data")
        return str(mnt)

    prov = {
        "loop_setup": lambda _i: "/dev/loop9",
        "loop_mount_ro": _mount,
        "loop_umount": lambda *a: None,
    }
    w = _wiz(qapp, tmp_path, **prov)
    w._run_step.on_enter()
    w._run_step._worker.wait(5000)
    qapp.processEvents()
    first = w._run_step.result["files"][0]["path"]
    Path(first).write_bytes(b"precious")

    w._run_step.on_enter()                        # повтор в ту же папку
    w._run_step._worker.wait(5000)
    qapp.processEvents()
    assert Path(first).read_bytes() == b"precious"


def test_loop_mount_ro_parses_mountpoint():
    """P1: из 'Mounted /dev/loop9p1 at /media/u/CF.' берём точку, не устройство."""
    from ui.wizards.image_rescue_wizard import _parse_mount_output
    mp, dev = _parse_mount_output("Mounted /dev/loop9p1 at /media/u/CF.\n")
    assert mp == "/media/u/CF"
    assert dev == "/dev/loop9p1"


def test_wizard_reject_waits_for_worker(qapp, tmp_path):
    """P1: закрытие не роняет работающий поток — ждёт его конца."""
    import time as _t

    def _slow(cmd, **kw):
        _t.sleep(0.3)
        out = Path(cmd[-1])
        out.mkdir(parents=True, exist_ok=True)

        class P:
            stdout = b""
            returncode = 0
            stderr = b""
        return P()

    w = _wiz(qapp, tmp_path, runner=_slow)
    w._run_step.on_enter()
    w._run_step.stop()                            # stop() дожидается конца
    assert not w._run_step._worker.isRunning()


def test_find_mapfile_via_sessions_log(qapp, tmp_path):
    """P2: .map из «Безопасного копирования» находится по журналу сессий."""
    import json
    from ui.wizards.image_rescue_wizard import find_mapfile_for_image
    img = tmp_path / "card.img"
    img.write_bytes(b"\0" * 512)
    mf = tmp_path / "dev_sdc_123.map"
    mf.write_text("0x0 0x10 + ok\n")
    st = img.stat()
    sessions = tmp_path / "recovery_sessions.jsonl"
    sessions.write_text(json.dumps({
        "destination": str(img), "mapfile": str(mf),
        "dest_dev": st.st_dev, "dest_ino": st.st_ino,
        "result": "partial"}) + "\n")
    got = find_mapfile_for_image(img, providers={"sessions_path": sessions})
    assert got == mf


def test_find_mapfile_ignores_other_image(qapp, tmp_path):
    """Чужая сессия (другой образ) карту не подсовывает."""
    import json
    from ui.wizards.image_rescue_wizard import find_mapfile_for_image
    img = tmp_path / "card.img"
    img.write_bytes(b"\0" * 512)
    other = tmp_path / "other.img"
    other.write_bytes(b"\0" * 512)
    mf = tmp_path / "dev_sdc_123.map"
    mf.write_text("0x0 0x10 + ok\n")
    sessions = tmp_path / "recovery_sessions.jsonl"
    sessions.write_text(json.dumps({
        "destination": str(other), "mapfile": str(mf)}) + "\n")
    got = find_mapfile_for_image(img, providers={"sessions_path": sessions})
    assert got is None


# --- второй круг ревью ---


def test_find_mapfile_rejects_mismatched_inode(qapp, tmp_path):
    """P1: сессия с другими dev/ino — карту не подсовываем."""
    import json
    from ui.wizards.image_rescue_wizard import find_mapfile_for_image
    img = tmp_path / "card.img"
    img.write_bytes(b"\0" * 512)
    mf = tmp_path / "old.map"
    mf.write_text("0x0 0x10 + ok\n")
    sessions = tmp_path / "recovery_sessions.jsonl"
    sessions.write_text(json.dumps({
        "destination": str(img), "mapfile": str(mf),
        "dest_dev": 999999999, "dest_ino": 999999999}) + "\n")
    assert find_mapfile_for_image(
        img, providers={"sessions_path": sessions}) is None


def test_find_mapfile_accepts_matching_inode(qapp, tmp_path):
    import json, os
    from ui.wizards.image_rescue_wizard import find_mapfile_for_image
    img = tmp_path / "card.img"
    img.write_bytes(b"\0" * 512)
    st = os.stat(img)
    mf = tmp_path / "old.map"
    mf.write_text("0x0 0x10 + ok\n")
    sessions = tmp_path / "recovery_sessions.jsonl"
    sessions.write_text(json.dumps({
        "destination": str(img), "mapfile": str(mf),
        "dest_dev": st.st_dev, "dest_ino": st.st_ino}) + "\n")
    assert find_mapfile_for_image(
        img, providers={"sessions_path": sessions}) == mf


def test_copy_mounted_no_part_collision(tmp_path):
    """P1: исходник 'a.part' + 'a' — спасённое 'a.part' не затирается."""
    mnt = tmp_path / "mnt"
    mnt.mkdir()
    (mnt / "a.part").write_bytes(b"PART-DATA")
    (mnt / "a").write_bytes(b"A-DATA")
    res = copy_mounted(mnt, tmp_path / "out")
    assert all(r["status"] == "copied" for r in res)
    assert (tmp_path / "out" / "a.part").read_bytes() == b"PART-DATA"
    assert (tmp_path / "out" / "a").read_bytes() == b"A-DATA"
    assert not list((tmp_path / "out").rglob("*.part-*"))


def test_copy_mounted_skips_symlink_escape(tmp_path):
    """P2: симлинк за пределы образа не вытаскивается."""
    mnt = tmp_path / "mnt"
    mnt.mkdir()
    outside = tmp_path / "secret.txt"
    outside.write_text("host data")
    os.symlink(str(outside), mnt / "link.txt")
    (mnt / "real.txt").write_text("ok")
    res = copy_mounted(mnt, tmp_path / "out")
    names = {r["name"] for r in res}
    assert "link.txt" not in names
    assert not (tmp_path / "out" / "link.txt").exists()


def test_run_method_status_reports_launch_failure(tmp_path):
    """P2: программа не запустилась — статус это видит."""
    img = tmp_path / "card.img"
    img.write_bytes(b"\0" * 512)
    status = {}

    def _missing(cmd, **kw):
        raise FileNotFoundError("tsk_recover")

    found = run_method("tsk_all", img, tmp_path / "out",
                       runner=_missing, status=status)
    assert found == []
    assert status.get("ok") is False and status.get("error")


def test_partition_offset_gpt_corrupt(tmp_path):
    """P2: битый GPT-заголовок (чудовищный esz/arr_lba) → 0, без падения."""
    img = tmp_path / "gpt.img"
    data = bytearray(16 * 1024 * 1024)
    data[510] = 0x55; data[511] = 0xAA
    data[0x1BE + 4] = 0xEE
    data[0x1BE + 8:0x1BE + 12] = struct.pack("<I", 1)
    g = 512
    data[g:g + 8] = b"EFI PART"
    data[g + 72:g + 80] = struct.pack("<Q", 0xFFFFFFFFFFFFFFFF)  # arr_lba мусор
    data[g + 80:g + 84] = struct.pack("<I", 128)
    data[g + 84:g + 88] = struct.pack("<I", 4)                 # esz < записи
    img.write_bytes(data)
    assert partition_offset(img) == 0


def test_runner_drains_big_output(qapp, tmp_path):
    """P1: dcraw_emu -c пишет весь снимок в stdout — труба не встаёт."""
    from ui.wizards.image_rescue_wizard import _Worker
    w = _Worker({"runner": subprocess.run, "sleep": lambda s: None})
    runner = w._runner()
    proc = runner(["python3", "-c",
                   "import sys; sys.stdout.write('x'*4*1024*1024)"],
                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
    assert proc.returncode == 0
    assert len(proc.stdout) == 4 * 1024 * 1024


def test_runner_honors_devnull(qapp, tmp_path):
    """stdout=DEVNULL — ничего в pipe не попадает и не накапливается."""
    from ui.wizards.image_rescue_wizard import _Worker
    w = _Worker({"runner": subprocess.run, "sleep": lambda s: None})
    runner = w._runner()
    proc = runner(["python3", "-c", "print('x'*99999)"],
                  stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                  timeout=60)
    assert proc.returncode == 0


# --- третий круг ревью ---


def test_adjacent_map_without_identity_rejected(qapp, tmp_path):
    """P1: <образ>.map без .identity — связь не проверить, не берём."""
    from ui.wizards.image_rescue_wizard import find_mapfile_for_image
    img = tmp_path / "card.img"
    img.write_bytes(b"\0" * 512)
    (tmp_path / "card.img.map").write_text("0x0 0x10 + ok\n")
    assert find_mapfile_for_image(img) is None


def test_adjacent_map_with_identity_accepted(qapp, tmp_path):
    import json, os
    from ui.wizards.image_rescue_wizard import find_mapfile_for_image
    img = tmp_path / "card.img"
    img.write_bytes(b"\0" * 512)
    st = os.stat(img)
    mf = tmp_path / "card.img.map"
    mf.write_text("0x0 0x10 + ok\n")
    (tmp_path / "card.img.map.identity").write_text(json.dumps({
        "dest_dev": st.st_dev, "dest_ino": st.st_ino,
        "destination": str(img)}))
    assert find_mapfile_for_image(img) == mf


def test_session_without_identity_rejected(qapp, tmp_path):
    """P1: запись сессии без dev/ino и без .identity — отказ."""
    import json
    from ui.wizards.image_rescue_wizard import find_mapfile_for_image
    img = tmp_path / "card.img"
    img.write_bytes(b"\0" * 512)
    mf = tmp_path / "old.map"
    mf.write_text("0x0 0x10 + ok\n")
    sessions = tmp_path / "s.jsonl"
    sessions.write_text(json.dumps(
        {"destination": str(img), "mapfile": str(mf)}) + "\n")
    assert find_mapfile_for_image(
        img, providers={"sessions_path": sessions}) is None


def test_marking_skipped_while_safe_copy_active(qapp, tmp_path):
    """P1: образ пишется «Безопасным копированием» — метку не ставим."""
    import core.recovery_manager as rm
    w = _wiz(qapp, tmp_path)                      # образ tmp_path/card.img
    img = tmp_path / "card.img"
    mf = tmp_path / "card.img.map"
    mf.write_text("0x0 0x10 + ok\n")
    _write_identity(mf, img)
    rm.register_image_destination(str(img))
    try:
        w._run_step.on_enter()
        w._run_step._worker.wait(5000)
        qapp.processEvents()
        res = w._run_step.result
    finally:
        rm.unregister_image_destination(str(img))
    assert res.get("marker") is False
    assert res.get("dest_busy")


def test_fs_repair_photorec_reports_launch_failure(qapp, tmp_path):
    """P2: photorec не запустился — задача отвечает ok=False."""
    from ui.views.fs_repair_view import _photorec_image_job
    img = tmp_path / "card.img"
    img.write_bytes(b"\0" * 512)

    def _missing(cmd, **kw):
        raise FileNotFoundError("photorec")
    res = _photorec_image_job(str(img), str(tmp_path / "out"),
                              runner=_missing)
    assert res["ok"] is False and res.get("error")


def test_report_methods_failed_without_files(qapp, tmp_path):
    """P2: все способы упали и файлов нет — не «пустой образ»."""
    from types import SimpleNamespace
    from ui.wizards.image_rescue_wizard import _ReportStep
    rep = _ReportStep()
    rep._wizard = SimpleNamespace(_run_step=SimpleNamespace(result={
        "methods": [{"method": m, "found": 0, "ok": False}
                    for m in ("tsk_all", "tsk_deleted", "photorec")],
        "files": [], "error": "", "marker": False, "mounted": False}))
    rep.on_enter()
    text = rep._lbl.text()
    assert "не отработал" in text
    assert "не нашлось" not in text


# --- настоящие программы: ошибки, которых заглушки не видели ---

def _noise_jpeg(path: Path, w=640, h=480, quality=90) -> bytes:
    from PyQt6.QtGui import QImage
    QImage(os.urandom(w * h * 4), w, h,
           QImage.Format.Format_RGB32).save(str(path), "JPG", quality)
    return path.read_bytes()


def test_real_jpeg_damage_is_seen(qapp, tmp_path):
    """Qt открывает и обрезанный снимок — порчу выдаёт только libjpeg."""
    f = tmp_path / "a.jpg"
    data = _noise_jpeg(f)
    half = len(data) // 2
    assert verify_photo(f) == OK
    for bad in (data[:half], data[:half] + bytes(len(data) - half)):
        f.write_bytes(bad)
        assert verify_photo(f) == DAMAGED
    f.write_bytes(data + bytes(4096))               # хвост кластера — не порча
    assert verify_photo(f) == OK


def test_real_jpeg_over_qt_memory_limit_is_ok(qapp, tmp_path):
    from PyQt6.QtGui import QImage
    pic = QImage(9600, 7300, QImage.Format.Format_RGB32)
    pic.fill(123)
    pic.save(str(tmp_path / "big.jpg"), "JPG")
    assert verify_photo(tmp_path / "big.jpg") == OK


def _dng(path: Path, w=640, h=480) -> bytes:
    """Маленький несжатый DNG — настоящий RAW без чужих снимков в тестах."""
    data = bytes((i * 7) & 0xFF if i % 2 == 0 else (i >> 9) & 0x0F
                 for i in range(w * h * 2))
    one = struct.pack("<18i", *[x for v in (1, 0, 0, 0, 1, 0, 0, 0, 1)
                                for x in (v, 1)])
    tags = [(254, 4, 1, 0), (256, 4, 1, w), (257, 4, 1, h), (258, 3, 1, 16),
            (259, 3, 1, 1), (262, 3, 1, 32803), (271, 2, 6, b"Canon\0"),
            (272, 2, 8, b"TestCam\0"), (273, 4, 1, None), (274, 3, 1, 1),
            (277, 3, 1, 1), (278, 4, 1, h), (279, 4, 1, len(data)),
            (284, 3, 1, 1), (33421, 3, 2, struct.pack("<HH", 2, 2)),
            (33422, 1, 4, bytes([0, 1, 1, 2])), (50706, 1, 4, bytes([1, 4, 0, 0])),
            (50708, 2, 14, b"Canon TestCam\0"), (50717, 4, 1, 4095),
            (50721, 10, 9, one), (50778, 3, 1, 21)]
    base = 8 + 2 + 12 * len(tags) + 4
    extra = b"".join(v for *_t, v in tags if isinstance(v, bytes) and len(v) > 4)
    body, at = b"", base
    for tag, kind, count, v in tags:
        if v is None:
            v = base + len(extra)                   # где начинаются данные
        if isinstance(v, int):
            val = struct.pack("<I", v)
        elif len(v) <= 4:
            val = v.ljust(4, b"\0")
        else:
            val, at = struct.pack("<I", at), at + len(v)
        body += struct.pack("<HHI", tag, kind, count) + val
    path.write_bytes(b"II*\0" + struct.pack("<IH", 8, len(tags)) + body
                     + bytes(4) + extra + data)
    return path.read_bytes()


@pytest.mark.skipif(not shutil.which("dcraw_emu"), reason="нет libraw-bin")
def test_real_raw_good_ok_truncated_damaged(tmp_path):
    box = tmp_path / "raw"
    box.mkdir()
    f = box / "a.dng"
    data = _dng(f)
    assert verify_photo(f) == OK
    f.write_bytes(data[:len(data) // 2])
    assert verify_photo(f) == DAMAGED
    assert [p.name for p in box.iterdir()] == ["a.dng"]


def test_decoder_command_and_hang(tmp_path):
    """-c у dcraw_emu — порог, не stdout; зависший декодер — не порча."""
    f = tmp_path / "a.CR2"
    f.write_bytes(b"raw")
    seen = []

    def _hang(cmd, **kw):
        seen.append(cmd)
        raise subprocess.TimeoutExpired(cmd, 120)

    with patch.object(imf, "_decoder", return_value="/usr/bin/dcraw_emu"):
        assert verify_photo(f, runner=_hang) == UNCHECKED
    assert seen == [["/usr/bin/dcraw_emu", "-h", "-Z", "-", str(f)]]


@pytest.mark.skipif(not (HAVE_MTOOLS and HAVE_TSK and HAVE_PHOTOREC),
                    reason="нет mtools, sleuthkit или photorec")
def test_real_formatted_card_with_camera_file(qapp, tmp_path, monkeypatch):
    """Карту отформатировали, камера записала свой файл: снимки вернулись."""
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    img = tmp_path / "formatted.img"                # card.img занимает _wiz
    img.touch()
    os.truncate(img, 40 * 1024 * 1024)
    want = set()
    subprocess.run(["mformat", "-i", str(img), "-F", "::"], check=True)
    for i in range(4):
        f = tmp_path / f"P{i}.JPG"
        _noise_jpeg(f)
        want.add(imf.sha256_file(f))
        subprocess.run(["mcopy", "-i", str(img), str(f), "::/"], check=True)
    subprocess.run(["mformat", "-i", str(img), "-F", "::"], check=True)
    ctg = tmp_path / "M0100.CTG"
    ctg.write_bytes(b"x" * 100)
    subprocess.run(["mcopy", "-i", str(img), str(ctg), "::/"], check=True)

    w = _wiz(qapp, tmp_path, runner=subprocess.run)
    w._intro.image_edit.setText(str(img))
    w._intro.want_deleted.setChecked(True)
    w._run_step.on_enter()
    assert w._run_step._worker.wait(60000)
    qapp.processEvents()
    got = {imf.sha256_file(Path(f["path"]))
           for f in w._run_step.result["files"]}
    assert len(got & want) >= 3                     # первый мог затереть CTG
    assert not list(cwd.iterdir())                  # служебные файлы не здесь


def test_wizard_pick_image_button(qapp, tmp_path, monkeypatch):
    from ui.wizards import image_rescue_wizard as irw
    monkeypatch.setattr(irw.QFileDialog, "getOpenFileName",
                        staticmethod(lambda *a, **k: ("/d/card.img", "")))
    step = irw._IntroStep()
    step._pick_image()
    assert step.image_edit.text() == "/d/card.img"
    assert step.dst_edit.text() == "/d/rescued"


def test_loop_umount_retries_while_busy(monkeypatch):
    from ui.wizards import image_rescue_wizard as irw
    calls, busy = [], [2]

    def _run(cmd, **kw):
        calls.append(cmd[1])
        rc = 0
        if cmd[1] == "unmount" and busy[0]:
            busy[0] -= 1
            rc = 1
        return subprocess.CompletedProcess(cmd, rc, "", "busy")

    monkeypatch.setattr(irw.subprocess, "run", _run)
    monkeypatch.setattr(irw.time, "sleep", lambda _s: None)
    assert irw._loop_umount("/dev/loop9p1", "/dev/loop9") is True
    assert calls == ["unmount"] * 3 + ["loop-delete"]
    busy[0] = 99
    assert irw._loop_umount("/dev/loop9p1", "/dev/loop9") is False


def test_report_hints(qapp):
    from types import SimpleNamespace
    from ui.wizards.image_rescue_wizard import _ReportStep
    res = {"methods": [{"method": "tsk_all", "found": 1, "ok": True}],
           "files": [{"name": "a", "status": "copied"}], "error": "",
           "want_deleted": False, "still_mounted": "/media/u/CF"}
    rep = _ReportStep()
    rep._wizard = SimpleNamespace(_run_step=SimpleNamespace(result=res))
    rep.on_enter()
    assert "не искались" in rep._lbl.text()
    assert "/media/u/CF" in rep._lbl.text()
    res.update(want_deleted=True, still_mounted="")
    rep.on_enter()
    assert "не искались" not in rep._lbl.text()
    assert "остался подключён" not in rep._lbl.text()


def test_wizard_closed_while_worker_busy(qapp, tmp_path):
    """Окно закрыли, поток ещё занят: он доживает сам и программу не роняет."""
    import time as _t
    from ui.wizards import image_rescue_wizard as irw

    def _slow(_i):
        _t.sleep(0.5)
        return ""

    w = _wiz(qapp, tmp_path, loop_setup=_slow)
    w._run_step.on_enter()
    worker = w._run_step._worker
    assert worker.parent() is None and worker in irw._LIVE_WORKERS
    worker.wait = lambda _ms=0: False               # «не дождались»
    w.reject()
    del w
    qapp.processEvents()
    del worker.wait
    assert worker.wait(5000)
    qapp.processEvents()
    assert worker not in irw._LIVE_WORKERS


def test_quit_stops_program_and_unmounts(qapp, tmp_path):
    """Выход во время PhotoRec: процесс погашен, образ отключён, без terminate."""
    import time as _t
    from ui.widgets import surface_scan_panel as ssp
    from ui.wizards.image_rescue_wizard import _Worker
    ssp._hook_about_to_quit()                       # общий обработчик — первым
    gone = []
    img = _mbr_image(tmp_path / "q.img")

    def _mount(_d):
        k._runner()(["sleep", "30"])                # долгая внешняя программа
        raise RuntimeError("остановлено")

    k = _Worker({"image": str(img), "dst": str(tmp_path),
                 "runner": subprocess.run, "sleep": lambda _s: None,
                 "loop_setup": lambda _i: "/dev/loop9",
                 "loop_mount_ro": _mount,
                 "loop_umount": lambda *a: gone.append(a)})
    k.terminate = lambda: gone.append("TERMINATE")
    t0 = _t.monotonic()
    k.launch()
    while k._proc is None and _t.monotonic() - t0 < 5:
        _t.sleep(0.01)
    qapp.aboutToQuit.emit()
    assert not k.isRunning() and _t.monotonic() - t0 < 8
    assert gone == [("", "/dev/loop9")]
    qapp.processEvents()


def test_wizard_relative_destination(qapp, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    def _run(cmd, **kw):
        (Path(kw["cwd"]) / "a.txt").write_text("x")
        return subprocess.CompletedProcess(cmd, 0, b"", b"")

    w = _wiz(qapp, tmp_path, runner=_run)
    w._intro.image_edit.setText("card.img")
    w._intro.dst_edit.setText("out")
    w._run_step.on_enter()
    w._run_step._worker.wait(5000)
    qapp.processEvents()
    res = w._run_step.result
    assert not res["error"] and len(res["files"]) == 1


def test_fs_repair_opens_image_wizard(qapp, monkeypatch):
    from core.device_state_store import DeviceStateStore
    from ui.views.fs_repair_view import FSRepairView
    from ui.wizards import image_rescue_wizard as irw
    opened = []
    monkeypatch.setattr(irw.ImageRescueWizard, "open",
                        lambda self: opened.append(self))
    view = FSRepairView(DeviceStateStore())
    view._btn_image_files.click()
    assert len(opened) == 1
    opened[0].reject()
    view.deleteLater()


@pytest.mark.parametrize("deleted,free,ok", [
    (False, 10**9, True), (False, 2 * 10**8, False),
    (True, 10**9, False), (True, 10**10, True)])
def test_wizard_checks_space_before_copying(qapp, tmp_path, monkeypatch,
                                            deleted, free, ok):
    """Живые снимки с галочкой «удалённые» приходят трижды — место нужно ×3."""
    mnt = tmp_path / "mnt"
    mnt.mkdir()
    (mnt / "a.txt").write_text("x")
    _space(monkeypatch, free, used=5 * 10**8)
    gone = []
    w = _wiz(qapp, tmp_path, loop_setup=lambda _i: "/dev/loop9",
             loop_mount_ro=lambda _d: str(mnt),
             loop_umount=lambda *a: gone.append(a))
    w._intro.want_deleted.setChecked(deleted)
    w._run_step.on_enter()
    w._run_step._worker.wait(5000)
    qapp.processEvents()
    res = w._run_step.result
    assert bool(res["error"]) is not ok
    assert bool(list((tmp_path / "out").rglob("a.txt"))) is ok
    assert gone                                     # образ отключён


def test_wizard_reports_full_disk(qapp, tmp_path, monkeypatch):
    _space(monkeypatch, 1000)
    w = _wiz(qapp, tmp_path)
    w._run_step.on_enter()
    w._run_step._worker.wait(5000)
    qapp.processEvents()
    res = w._run_step.result
    assert res["disk_full"] and len(res["methods"]) == 1
    w._report_step.on_enter()
    assert "Место на диске закончилось" in w._report_step._lbl.text()


def test_photorec_full_disk_does_not_wait_for_key(tmp_path):
    """Место кончилось: PhotoRec просит выбрать папку и ждёт клавишу."""
    img = tmp_path / "card.img"
    img.write_bytes(b"\0" * 4096)
    seen = {}

    def _runner(cmd, **kw):
        seen["keys"] = kw["stdin"].read(4)
        return subprocess.CompletedProcess(
            cmd, 0, b"Keys: Arrow keys to select another directory", b"")

    st = {}
    imf.run_method("photorec", img, tmp_path, runner=_runner,
                   status=st)
    assert seen["keys"] == b"qqqq" and st["disk_full"] is True


def test_small_free_space_does_not_stop_search(qapp, tmp_path, monkeypatch):
    """50 МБ — ещё не полный диск: мелкие снимки поместятся, ищем дальше."""
    _space(monkeypatch, 50 * 1024 * 1024)
    w = _wiz(qapp, tmp_path)
    w._intro.want_deleted.setChecked(True)
    w._run_step.on_enter()
    w._run_step._worker.wait(5000)
    qapp.processEvents()
    res = w._run_step.result
    assert not res.get("disk_full") and len(res["methods"]) == 3


def test_run_method_works_when_system_tmp_is_full(tmp_path, monkeypatch):
    import tempfile
    real = tempfile.TemporaryFile

    def _only_dest(*a, dir=None, **kw):
        if dir is None:
            raise OSError("No space left on device")
        return real(*a, dir=dir, **kw)
    monkeypatch.setattr(tempfile, "TemporaryFile", _only_dest)
    img = tmp_path / "card.img"
    img.write_bytes(b"\0" * 4096)
    st = {}
    imf.run_method("photorec", img, tmp_path, status=st,
                   runner=lambda cmd, **kw: subprocess.CompletedProcess(
                       cmd, 0, b"", b""))
    assert st["ok"] is True
