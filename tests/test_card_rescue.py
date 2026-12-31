"""card_rescue: порядок файлов, вердикты, двойное чтение, журнал (итерация 2б)."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from core.card_rescue import (
    agreed_hash, copy_order, rescue_verdict,
    load_journal, save_journal, hash_file, copy_one, verify_copy,
)


def test_copy_order():
    files = ["a.CR2", "b.CR2", "c.CR2", "d.CR2"]
    journal = {"a.CR2": {"status": "copied", "size": 1, "hangs": 0},
               "b.CR2": {"status": "hung", "size": 1, "hangs": 1}}
    assert copy_order(files, journal) == ["c.CR2", "d.CR2", "b.CR2"]
    journal["b.CR2"]["hangs"] = 2
    assert copy_order(files, journal) == ["c.CR2", "d.CR2"]
    journal["c.CR2"] = {"status": "failed", "size": 1, "hangs": 0}
    assert copy_order(files, journal) == ["d.CR2"]


def test_copy_order_skips_unverified():
    """unverified — не первый проход: их читает второй проход."""
    files = ["a", "b"]
    journal = {"a": {"status": "unverified", "size": 1, "hangs": 0}}
    assert copy_order(files, journal) == ["b"]


def test_rescue_verdict():
    assert rescue_verdict(["copied", "copied"]) == "complete"
    assert rescue_verdict(["copied", "hung"]) == "use_image"
    assert rescue_verdict(["copied", "failed"]) == "use_image"
    assert rescue_verdict(["copied", "damaged"]) == "partial"
    assert rescue_verdict(["copied", "unverified"]) == "partial"
    assert rescue_verdict(["unverified", "hung"]) == "use_image"
    assert rescue_verdict([], listing_ok=False) == "use_image"
    assert rescue_verdict([]) == "complete"


def test_agreed_hash():
    assert agreed_hash(["a"]) is None
    assert agreed_hash(["a", "a"]) == "a"
    assert agreed_hash(["a", "b"]) is None
    assert agreed_hash(["a", "b", "a"]) == "a"
    assert agreed_hash(["a", "b", "c"]) is None


# ---------------------------------------------------------------------------
# Журнал
# ---------------------------------------------------------------------------

def test_journal_roundtrip(tmp_path):
    jpath = tmp_path / "rescue.json"
    save_journal(jpath, {"a": {"status": "copied", "size": 3, "hangs": 0}},
                 meta={"mark": "M1"})
    files, meta = load_journal(jpath)
    assert files == {"a": {"status": "copied", "size": 3, "hangs": 0}}
    assert meta["mark"] == "M1"


def test_journal_v1_backward_compat(tmp_path):
    """Старый журнал (весь словарь — файлы) читается без метки."""
    jpath = tmp_path / "old.json"
    jpath.write_text(json.dumps({"a": {"status": "copied"}}),
                     encoding="utf-8")
    files, meta = load_journal(jpath)
    assert files == {"a": {"status": "copied"}}
    assert meta == {}


def test_journal_missing_and_broken(tmp_path):
    assert load_journal(tmp_path / "none.json") == ({}, {})
    bad = tmp_path / "bad.json"
    bad.write_text("{")
    assert load_journal(bad) == ({}, {})


# ---------------------------------------------------------------------------
# Двойное чтение и копирование
# ---------------------------------------------------------------------------

def test_hash_file(tmp_path):
    f = tmp_path / "a.bin"
    f.write_bytes(b"hello")
    import hashlib
    assert hash_file(f) == hashlib.sha256(b"hello").hexdigest()


def test_copy_one_keeps_part_on_failure(tmp_path):
    """Обрыв не оставляет обрезок под обычным именем — только .part."""
    src = tmp_path / "src" / "a.CR2"
    src.parent.mkdir()
    src.write_bytes(b"x" * 64)
    dst_dir = tmp_path / "dst"
    dst_dir.mkdir()

    calls = {"n": 0}

    def _boom(fobj, chunk=1024 * 1024):
        calls["n"] += 1
        raise OSError("reader gone")

    import core.card_rescue as cr
    orig = cr._read_chunk
    cr._read_chunk = _boom
    try:
        with pytest.raises(OSError):
            copy_one(src, dst_dir / "a.CR2")
    finally:
        cr._read_chunk = orig
    assert not (dst_dir / "a.CR2").exists()
    assert (dst_dir / "a.CR2.part").exists()


def test_copy_one_full(tmp_path):
    src = tmp_path / "a.CR2"
    src.write_bytes(b"data" * 100)
    dst = tmp_path / "out" / "a.CR2"
    dst.parent.mkdir()
    size = copy_one(src, dst)
    assert size == 400
    assert dst.read_bytes() == b"data" * 100
    assert not dst.with_suffix(".CR2.part").exists()
    # дата файла сохранена
    os.utime(src, (1000000, 1000000))
    copy_one(src, dst, owned=True)       # своя прошлая копия — заменяем
    assert int(dst.stat().st_mtime) == 1000000


def test_verify_copy_detects_divergence(tmp_path, monkeypatch):
    """Второе чтение с карты отличается — копия не «copied»."""
    src = tmp_path / "card" / "a.CR2"
    src.parent.mkdir()
    src.write_bytes(b"original")
    dst = tmp_path / "rescue" / "a.CR2"
    dst.parent.mkdir()
    copy_one(src, dst)

    import core.card_rescue as cr
    real = cr.hash_file
    monkeypatch.setattr(cr, "hash_file",
                        lambda p, **kw: "bad" if Path(p) == src
                        else real(p, **kw))
    ok, src_h, dst_h = verify_copy(src, dst)
    assert not ok
    assert src_h == "bad"


# ---------------------------------------------------------------------------
# Оркестрация run_rescue
# ---------------------------------------------------------------------------

from core.card_rescue import run_rescue, list_files


def _tree(root: Path, n: int, payload=b"x" * 16) -> list[str]:
    names = []
    for i in range(n):
        p = root / f"f{i:02d}.CR2"
        p.write_bytes(payload)
        names.append(p.name)
    return names


def test_run_rescue_all_copied(tmp_path):
    src, dst = tmp_path / "card", tmp_path / "out"
    src.mkdir(); dst.mkdir()
    names = _tree(src, 3)
    res = run_rescue(src, dst, dst / "j.json")
    assert res["verdict"] == "complete"
    for n in names:
        assert res["journal"][n]["status"] == "copied"
        assert (dst / n).read_bytes() == b"x" * 16


def test_run_rescue_reader_gone_marks_only_current(tmp_path):
    """Ридер пропал на 13-м файле из 20 — остальные ошибками не помечаем."""
    src, dst = tmp_path / "card", tmp_path / "out"
    src.mkdir(); dst.mkdir()
    names = _tree(src, 20)
    seen = []

    def _gone():
        return len(seen) > 12   # ридер умер после 12-го

    import core.card_rescue as cr
    orig = cr.copy_one
    def _copy(s, d, **kw):
        seen.append(s.name)
        if _gone():
            raise OSError("reader vanished")
        return orig(s, d, **kw)
    cr.copy_one = _copy
    try:
        res = run_rescue(src, dst, dst / "j.json",
                         is_gone=lambda: len(seen) > 12)
    finally:
        cr.copy_one = orig
    assert res["paused"] and res["verdict"] == "hung"
    j = res["journal"]
    assert j[names[12]]["status"] == "hung"
    done = [n for n in names if j.get(n, {}).get("status") == "unverified"]
    assert len(done) == 12
    # остальные — ни ошибок, ни hung
    for n in names[13:]:
        assert n not in j or j[n]["status"] in ("pending",)


def test_run_rescue_silent_corruption_damaged(tmp_path, monkeypatch):
    """Чтения разошлись при том же размере — файл damaged, не «всё спасено»."""
    src, dst = tmp_path / "card", tmp_path / "out"
    src.mkdir(); dst.mkdir()
    (src / "a.CR2").write_bytes(b"good")

    import core.card_rescue as cr
    reads = iter(["h1", "h2", "h3"])   # все три чтения разные
    monkeypatch.setattr(cr, "hash_file", _mark_fresh(lambda p, **kw: next(reads, "hN")))
    res = run_rescue(src, dst, dst / "j.json")
    assert res["journal"]["a.CR2"]["status"] == "damaged"
    assert res["verdict"] == "partial"


def test_run_rescue_never_complete_on_divergence(tmp_path, monkeypatch):
    """«Всё спасено» только при двух совпавших чтениях."""
    src, dst = tmp_path / "card", tmp_path / "out"
    src.mkdir(); dst.mkdir()
    (src / "a.CR2").write_bytes(b"good")
    import core.card_rescue as cr
    monkeypatch.setattr(cr, "hash_file", _mark_fresh(lambda p, **kw: "const"))
    # const совпадает везде — copied честно
    res = run_rescue(src, dst, dst / "j.json")
    assert res["verdict"] == "complete"


def test_list_files_skips_dirs(tmp_path):
    root = tmp_path / "m"
    (root / "DCIM" / "sub").mkdir(parents=True)
    (root / "DCIM" / "a.jpg").write_bytes(b"1")
    (root / "DCIM" / "sub" / "b.jpg").write_bytes(b"2")
    files, ok = list_files(root)
    assert files == ["DCIM/a.jpg", "DCIM/sub/b.jpg"]
    assert ok


def test_list_files_unreadable_dir_flagged(tmp_path, monkeypatch):
    """Нечитаемый каталог → listing_ok=False, а не «всё спасено»."""
    root = tmp_path / "m"
    (root / "sub").mkdir(parents=True)
    (root / "top.jpg").write_bytes(b"1")

    import core.card_rescue as cr
    real_walk = cr.os.walk

    def _walk(*a, **kw):
        onerr = kw.get("onerror")
        if onerr:
            onerr(OSError("denied"))
        return iter([])

    monkeypatch.setattr(cr.os, "walk", _walk)
    files, ok = list_files(root)
    assert not ok
    monkeypatch.setattr(cr.os, "walk", real_walk)


def test_run_rescue_unreadable_listing_use_image(tmp_path, monkeypatch):
    """Листинг не удался → use_image, а не «Всё спасено»."""
    src, dst = tmp_path / "card", tmp_path / "out"
    src.mkdir(); dst.mkdir()
    (src / "a.CR2").write_bytes(b"x")

    import core.card_rescue as cr

    def _walk(*a, **kw):
        kw.get("onerror", lambda e: None)(OSError("denied"))
        return iter([])

    monkeypatch.setattr(cr.os, "walk", _walk)
    res = run_rescue(src, dst, dst / "j.json")
    assert res["verdict"] == "use_image"
    assert res["listing_ok"] is False


def test_run_rescue_nested_dirs(tmp_path):
    """Файлы во вложенных папках (DCIM/100CANON/…) копируются."""
    src, dst = tmp_path / "card", tmp_path / "out"
    (src / "DCIM" / "100CANON").mkdir(parents=True)
    (src / "DCIM" / "100CANON" / "IMG_1.CR2").write_bytes(b"raw")
    (src / "top.jpg").write_bytes(b"j")
    dst.mkdir()
    res = run_rescue(src, dst, dst / "j.json")
    assert res["verdict"] == "complete"
    assert (dst / "DCIM" / "100CANON" / "IMG_1.CR2").read_bytes() == b"raw"
    assert (dst / "top.jpg").exists()
    assert res["journal"]["DCIM/100CANON/IMG_1.CR2"]["status"] == "copied"


def test_run_rescue_wrong_card_refused(tmp_path):
    """Журнал от другой карты — продолжать на ней нельзя."""
    src, dst = tmp_path / "card", tmp_path / "out"
    src.mkdir(); dst.mkdir()
    (src / "a").write_bytes(b"x")
    save_journal(dst / "j.json", {}, meta={"mark": "CARD_A"})
    res = run_rescue(src, dst, dst / "j.json", mark="CARD_B")
    assert res["verdict"] == "wrong_card"
    res = run_rescue(src, dst, dst / "j.json", mark="CARD_A")
    assert res["verdict"] == "complete"


def test_run_rescue_binds_mark(tmp_path):
    """Метка карты записывается в журнал на старте."""
    src, dst = tmp_path / "card", tmp_path / "out"
    src.mkdir(); dst.mkdir()
    (src / "a").write_bytes(b"x")
    run_rescue(src, dst, dst / "j.json", mark="CARD_A")
    _f, meta = load_journal(dst / "j.json")
    assert meta["mark"] == "CARD_A"


def test_run_rescue_no_overwrite_foreign_file(tmp_path):
    """Файл с тем же именем без записи журнала — не перезаписываем."""
    src, dst = tmp_path / "card", tmp_path / "out"
    src.mkdir(); dst.mkdir()
    (src / "a.jpg").write_bytes(b"carddata")
    (dst / "a.jpg").write_bytes(b"foreign")
    res = run_rescue(src, dst, dst / "j.json")
    assert res["verdict"] == "complete"
    assert (dst / "a.jpg").read_bytes() == b"foreign"
    assert (dst / "a.rescue1.jpg").read_bytes() == b"carddata"
    assert res["journal"]["a.jpg"]["dst"] == "a.rescue1.jpg"


def test_run_rescue_no_space_verdict(tmp_path, monkeypatch):
    """ENOSPC на диске назначения — отдельный вердикт, не «образ»."""
    src, dst = tmp_path / "card", tmp_path / "out"
    src.mkdir(); dst.mkdir()
    (src / "a").write_bytes(b"x")
    import core.card_rescue as cr

    def _boom(*a, **kw):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(cr, "copy_one", _boom)
    res = run_rescue(src, dst, dst / "j.json")
    assert res["verdict"] == "no_space"
    assert res["paused"] is False


def test_run_rescue_emits_ticks(tmp_path):
    """Heartbeat на чанках — сторож отличает «долго» от «завис»."""
    src, dst = tmp_path / "card", tmp_path / "out"
    src.mkdir(); dst.mkdir()
    (src / "a").write_bytes(b"x" * 100)
    ticks = []
    res = run_rescue(src, dst, dst / "j.json",
                     on_tick=lambda n: ticks.append(n))
    assert res["verdict"] == "complete"
    assert "a" in ticks


def test_resume_after_hang_keeps_same_name(tmp_path):
    """Продолжение после обрыва: сирота с нашим содержимым сверяется
    и остаётся под своим именем, не .rescueN."""
    src, dst = tmp_path / "card", tmp_path / "out"
    src.mkdir(); dst.mkdir()
    (src / "a.jpg").write_bytes(b"carddata")
    (dst / "a.jpg").write_bytes(b"carddata")  # наша старая копия (сирота)
    save_journal(dst / "j.json",
                 {"a.jpg": {"status": "hung", "hangs": 1}},
                 meta={"mark": "M"})
    res = run_rescue(src, dst, dst / "j.json", mark="M")
    assert res["journal"]["a.jpg"]["status"] == "copied"
    assert (dst / "a.jpg").read_bytes() == b"carddata"
    assert not (dst / "a.rescue1.jpg").exists()


def test_hung_entry_partial_leftover_goes_alt(tmp_path):
    """hung без записанного dst + файл другого содержимого — его не
    трогаем, спасённое идёт под «.rescueN»."""
    src, dst = tmp_path / "card", tmp_path / "out"
    src.mkdir(); dst.mkdir()
    (src / "a.jpg").write_bytes(b"carddata")
    (dst / "a.jpg").write_bytes(b"partial")   # наша недописанная копия
    save_journal(dst / "j.json",
                 {"a.jpg": {"status": "hung", "hangs": 1}},
                 meta={"mark": "M"})
    res = run_rescue(src, dst, dst / "j.json", mark="M")
    assert res["journal"]["a.jpg"]["status"] == "copied"
    assert res["journal"]["a.jpg"]["dst"] == "a.rescue1.jpg"
    assert (dst / "a.jpg").read_bytes() == b"partial"
    assert (dst / "a.rescue1.jpg").read_bytes() == b"carddata"


def test_verify_uses_journal_dst(tmp_path):
    """Сверка читает копию по имени из журнала (запасное имя)."""
    src, dst = tmp_path / "card", tmp_path / "out"
    src.mkdir(); dst.mkdir()
    (src / "a").write_bytes(b"new")
    (dst / "a.rescue1.jpg").write_bytes(b"new")   # наша копия под alt-именем
    save_journal(dst / "j.json",
                 {"a": {"status": "unverified", "size": 3,
                        "dst": "a.rescue1.jpg"}},
                 meta={})
    res = run_rescue(src, dst, dst / "j.json")
    assert res["journal"]["a"]["status"] == "copied"


def test_list_files_skips_nonregular(tmp_path):
    """Симлинки и FIFO не копируются: ссылка увела бы чтение за карту,
    а FIFO повесил бы open()."""
    root = tmp_path / "m"
    root.mkdir()
    (root / "real.jpg").write_bytes(b"1")
    outside = tmp_path / "outside.bin"
    outside.write_bytes(b"secret")
    (root / "link.jpg").symlink_to(outside)
    os.mkfifo(root / "pipe.fifo")
    files, ok = list_files(root)
    assert files == ["real.jpg"]
    assert ok


def test_sigterm_means_pause(tmp_path, monkeypatch):
    """SIGTERM (мастер убил процесс) → пауза, hangs не крутится:
    два закрытия мастера не должны отправлять файл «в образ»."""
    src, dst = tmp_path / "card", tmp_path / "out"
    src.mkdir(); dst.mkdir()
    names = _tree(src, 3)
    import core.card_rescue as cr
    monkeypatch.setattr(cr, "_TERM_REQUESTED", True)
    res = run_rescue(src, dst, dst / "j.json")
    assert res["paused"] is True
    assert res["verdict"] == "hung"
    files, _m = load_journal(dst / "j.json")
    e = files.get(names[0], {})
    assert e.get("status") != "hung"
    assert e.get("hangs", 0) == 0           # не настоящее зависание


def test_real_gone_counts_hang(tmp_path, monkeypatch):
    """А реальный обрыв ридера (is_gone) — это hung с hangs+1."""
    src, dst = tmp_path / "card", tmp_path / "out"
    src.mkdir(); dst.mkdir()
    names = _tree(src, 3)
    res = run_rescue(src, dst, dst / "j.json",
                     is_gone=lambda: True)
    assert res["paused"] is True
    files, _m = load_journal(dst / "j.json")
    assert files[names[0]]["status"] == "hung"
    assert files[names[0]]["hangs"] == 1


# ---------------------------------------------------------------------------
# Мастер: на карту ничего не пишется
# ---------------------------------------------------------------------------

import ast
import sys
import os as _os

_os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def test_wizard_never_writes_to_card():
    """Все вызовы mount в мастере — только -o ro; unmount без опций."""
    import ui.wizards.card_rescue_wizard as w
    tree = ast.parse(Path(w.__file__).read_text(encoding="utf-8"))
    bad = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        fname = ""
        if isinstance(node.func, ast.Attribute):
            fname = node.func.attr
        elif isinstance(node.func, ast.Name):
            fname = node.func.id
        if fname in ("udisksctl", "udisksctl_error"):
            action = (node.args[0].value if node.args and
                      isinstance(node.args[0], ast.Constant) else "")
            if action == "mount":
                opts = [k for k in node.keywords if k.arg == "options"]
                if not opts:
                    bad.append(f"{fname} mount без options (строка "
                               f"{node.lineno})")
    assert not bad


@pytest.fixture(scope="module")
def qapp():
    from PyQt6.QtWidgets import QApplication
    return QApplication.instance() or QApplication(sys.argv)


def _pump(predicate, timeout=5.0) -> bool:
    """Ждём условие, крутя цикл событий (CallWorker отдаёт в GUI-поток)."""
    import time
    from PyQt6.QtWidgets import QApplication
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        QApplication.processEvents()
        if predicate():
            return True
        time.sleep(0.02)
    QApplication.processEvents()
    return predicate()


def _prep_wizard(qapp, tmp_path, *, mounts=None, parts=("/dev/sdc1",),
                 ro_ok=True, fstype="vfat", device="/dev/sdc",
                 mount_err=""):
    from ui.wizards.card_rescue_wizard import CardRescueWizard
    calls = []
    mps = mounts if mounts is not None else []

    class _E:
        def __init__(self, d, m, o="", f="vfat"):
            self.device, self.mountpoint, self.options, self.fstype = \
                d, m, o, f

    mounts_state = {"v": [_E("/dev/sdc1", "/media/card",
                           "rw,nosuid", "vfat") if mps else None]}

    def _mount_ro(p):
        calls.append(("mount_ro", p))
        if mount_err:
            return mount_err
        mounts_state["v"] = [_E(p, "/media/card", "ro", fstype)]
        return ""

    providers = {
        "list_parts": lambda d: list(parts),
        "mounts": lambda p: [e for e in mounts_state["v"] if e],
        "mounts_detail": lambda p: [
            e for e in mounts_state["v"] if e],
        "unmount": lambda p: (calls.append(("unmount", p)),
                              mounts_state.__setitem__("v", []),
                              True)[2],
        "mount_ro": _mount_ro,
        "is_ro": lambda p: ro_ok and any(
            "ro" in e.options.split(",")
            for e in mounts_state["v"] if e),
        "fstype": lambda p: fstype,
        "fstype_raw": lambda p: fstype,
        "pick_dir": lambda w: str(tmp_path / "dst"),
        "media_mark": lambda d: "MARK",
        "find_device": lambda m: "",
        "popen": None,
        "cwd": None,
    }
    w = CardRescueWizard(device, providers=providers)
    return w, calls, mounts_state


def test_prep_mounts_ro(qapp, tmp_path):
    w, calls, mstate = _prep_wizard(qapp, tmp_path, mounts=True)
    prep = w._prep_step
    prep._prepare()
    assert _pump(lambda: prep._prepared)
    # раздел был подключён rw — мастер отключает его и вешает ro
    assert ("unmount", "/dev/sdc1") in calls
    assert ("mount_ro", "/dev/sdc1") in calls
    # подключение ro вернуло точку — src_root найден
    assert prep.src_root == "/media/card"
    w.deleteLater()


def test_prep_rw_mount_blocks(qapp, tmp_path):
    """Подключилось с записью — копирование не начинается, но
    глухого тупика нет: «Далее» ведёт к снятию образа, повтор
    подключения остаётся доступен."""
    w, calls, mstate = _prep_wizard(qapp, tmp_path, ro_ok=False)
    prep = w._prep_step
    prep._prepare()
    assert _pump(lambda: not prep._btn_prepare.isEnabled()
                 or prep.needs_image
                 or "запис" in prep._status.text())
    _pump(lambda: prep._worker is not None and prep._worker.isFinished())
    assert not prep._prepared
    assert prep.needs_image
    assert prep.can_continue()          # не тупик: путь к образу
    assert prep._btn_prepare.isEnabled()  # и повтор подключения
    w.deleteLater()


def test_prep_mount_error_offers_image_and_retry(qapp, tmp_path):
    """Карта не подключается (mount_ro упал) — ошибка + «Далее» к
    образу + кнопка повтора."""
    w, calls, mstate = _prep_wizard(qapp, tmp_path, mount_err="disk is busy")
    prep = w._prep_step
    prep._prepare()
    assert _pump(lambda: prep.needs_image
                 or "прочтения" in prep._status.text()
                 or "только для чтения" in prep._status.text())
    _pump(lambda: prep._worker is not None and prep._worker.isFinished())
    assert not prep._prepared
    assert prep.needs_image
    assert prep.can_continue()
    assert prep._btn_prepare.isEnabled()
    assert "образ" in prep._status.text()
    w.deleteLater()


def test_prep_retry_success_clears_image_path(qapp, tmp_path):
    """Первая попытка упала, повтор подключил карту — мастер идёт
    к копированию, а не к отчёту «через образ»: needs_image сброшен."""
    import types
    w, calls, mstate = _prep_wizard(qapp, tmp_path,
                                  mount_err="disk is busy")
    prep = w._prep_step
    prep._prepare()
    assert _pump(lambda: prep.needs_image)
    assert prep.on_next() is False          # пока — прыжок к образу
    # повтор: подключение удалось
    def _ok_mount(p):
        calls.append(("mount_ro", p))
        mstate["v"] = [types.SimpleNamespace(
            device=p, mountpoint="/media/card",
            options="ro", fstype="vfat")]
        return ""
    prep._p["mount_ro"] = _ok_mount
    prep._prepare()
    assert _pump(lambda: prep._prepared)
    assert not prep.needs_image
    prep.dst_root = tmp_path / "dst"
    assert prep.on_next() is True           # дальше — копирование
    # По finished навигация пересчитывается: кнопка «Далее» открыта.
    prep.changed.emit()
    assert _pump(lambda: w.next_button.isEnabled())
    w.deleteLater()


def test_prep_retry_nav_blocked_and_finish_waits(qapp, tmp_path):
    """Во время повторной подготовки «Далее» закрыта, а закрытие
    мастера ждёт конца потока — WA_DeleteOnClose не губит живой
    QThread под собой."""
    import threading
    import types
    w, calls, mstate = _prep_wizard(qapp, tmp_path, mount_err="busy")
    prep = w._prep_step
    prep._prepare()
    assert _pump(lambda: prep.needs_image)
    gate = threading.Event()
    def _slow_mount(p):
        gate.wait(10)
        mstate["v"] = [types.SimpleNamespace(
            device=p, mountpoint="/media/card",
            options="ro", fstype="vfat")]
        return ""
    prep._p["mount_ro"] = _slow_mount
    prep._prepare()
    assert _pump(lambda: prep._worker is not None
                 and prep._worker.isRunning())
    assert not prep.can_continue()          # «Далее» закрыта на повторе
    w.accept()                              # закрытие не рушит поток
    assert prep._worker.isRunning()         # мастер дожидается потока
    gate.set()
    assert _pump(lambda: prep._worker.isFinished(), timeout=10)
    w.deleteLater()


def test_logs_do_not_leak_dst_path(qapp, tmp_path, caplog):
    """В общий лог — устройство и счётчики, но не пути папок
    пользователя (имена папок назначения приватны)."""
    import logging
    w, calls, mstate = _prep_wizard(qapp, tmp_path)
    run = w._run_step
    run._roots = [("/dev/sdc1", "/m1")]
    secret = tmp_path / "Private_Photos_XYZ"
    secret.mkdir()
    run._dst = str(secret)
    run._journal = str(secret / "rescue-journal.json")
    run._p["popen"] = _fake_popen([
        {"working": "a.CR2"},
        {"result": "complete", "journal_ok": True},
    ])
    _ro_for(run)
    with caplog.at_level(logging.INFO,
                         logger="ui.wizards.card_rescue_wizard"):
        run._start_worker()
        _wait_start(run)
        assert _pump(lambda: bool(run.results), timeout=8)
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "Private_Photos_XYZ" not in text
    assert "card-rescue copy start" in text
    w.deleteLater()


def test_prep_unsupported_fs_goes_image(qapp, tmp_path):
    w, calls, mstate = _prep_wizard(qapp, tmp_path, fstype="ext4")
    prep = w._prep_step
    prep._prepare()
    assert _pump(lambda: prep.needs_image)
    assert prep.can_continue()           # дальше — к отчёту об образе
    assert prep.on_next() is False       # прыжок на отчёт
    w.deleteLater()


def test_prep_twice_no_duplicate_roots(qapp, tmp_path):
    """Повторная подготовка не дублирует список разделов."""
    w, calls, mstate = _prep_wizard(qapp, tmp_path)
    prep = w._prep_step
    prep._prepare()
    assert _pump(lambda: prep._prepared)
    prep._prepared = False               # имитируем повтор
    prep._prepare()
    assert _pump(lambda: prep._prepared)
    assert len(prep.src_roots) == 1
    w.deleteLater()


def test_prep_no_partitions_whole_disk_fs(qapp, tmp_path):
    """Карта без таблицы разделов: ФС прямо на диске — спасаем её."""
    w, calls, mstate = _prep_wizard(qapp, tmp_path, parts=())
    prep = w._prep_step
    prep._p["fstype"] = lambda p: "vfat" if p == "/dev/sdc" else ""
    prep._p["mounts"] = lambda p: (
        [type("E", (), {"device": p, "mountpoint": "/media/card",
                        "options": "ro", "fstype": "vfat"})()]
        if p == "/dev/sdc" else [])
    prep._p["mounts_detail"] = prep._p["mounts"]
    prep._p["is_ro"] = lambda p: True
    prep._prepare()
    assert _pump(lambda: prep._prepared)
    assert prep.src_roots == [("/dev/sdc", "/media/card")]
    w.deleteLater()


def test_prep_unsupported_partition_skipped(qapp, tmp_path):
    """Один раздел с чужой ФС не отправляет всю карту «через образ»."""
    w, calls, mstate = _prep_wizard(
        qapp, tmp_path, parts=("/dev/sdc1", "/dev/sdc2"), mounts=True)
    prep = w._prep_step

    class _E:
        def __init__(self, d, m, o="", f="vfat"):
            self.device, self.mountpoint, self.options, self.fstype = \
                d, m, o, f

    prep._p["fstype_raw"] = \
        lambda p: "ext4" if p == "/dev/sdc2" else "vfat"
    prep._p["mounts"] = lambda p: [_E(p, f"/media/{p.rsplit('/', 1)[-1]}",
                                      "ro", "vfat")]
    prep._p["mounts_detail"] = prep._p["mounts"]
    prep._prepare()
    assert _pump(lambda: prep._prepared)
    assert not prep.needs_image
    assert len(prep.src_roots) == 1
    assert prep.src_roots[0][0] == "/dev/sdc1"
    w.deleteLater()


def test_dst_on_same_card_rejected(qapp, tmp_path):
    w, calls, mstate = _prep_wizard(qapp, tmp_path)
    prep = w._prep_step
    prep.src_root = str(tmp_path)           # карта смонтирована тут
    prep._prepared = True
    prep._p["pick_dir"] = lambda _w: str(tmp_path / "dcim")
    (tmp_path / "dcim").mkdir()
    prep._pick_dst()
    assert prep.dst_root is None            # папка на карте отклонена
    prep._p["pick_dir"] = lambda _w: str(tmp_path.parent / "other")
    (tmp_path.parent / "other").mkdir(exist_ok=True)
    prep._pick_dst()
    assert prep.dst_root is not None
    w.deleteLater()


def test_dst_not_writable_rejected(qapp, tmp_path, monkeypatch):
    """Папка без права записи не принимается."""
    w, calls, mstate = _prep_wizard(qapp, tmp_path)
    prep = w._prep_step
    prep.src_root = str(tmp_path)
    prep._prepared = True
    prep._p["pick_dir"] = lambda _w: "/root/closed"
    monkeypatch.setattr(os, "access", lambda p, m: False)
    prep._pick_dst()
    assert prep.dst_root is None
    w.deleteLater()


def _fake_popen(result_msg):
    """Popen с заранее записанной итоговой строкой в pipe (select-able).
    Список сообщений — несколько строк подряд."""
    msgs = result_msg if isinstance(result_msg, list) else [result_msg]

    def _popen(args, stdout=None, stderr=None, text=None, cwd=None):
        r, wfd = os.pipe()
        os.write(wfd, "".join(
            json.dumps(m) + "\n" for m in msgs).encode())
        os.close(wfd)
        from types import SimpleNamespace
        p = SimpleNamespace()
        p.stdout = os.fdopen(r)
        p._dead = False

        def _poll():
            return 0 if getattr(p, "_dead", False) else 0
        p.poll = _poll
        p.terminate = lambda: setattr(p, "_dead", True)
        p.kill = lambda: setattr(p, "_dead", True)
        p.wait = lambda timeout=None: 0
        return p
    return _popen


def test_wizard_busy_gate(qapp, tmp_path):
    """Второй мастер для той же карты не открывается."""
    from ui.wizards.card_rescue_wizard import CardRescueWizard
    w, _c, _m = _prep_wizard(qapp, tmp_path)
    assert CardRescueWizard.is_busy("/dev/sdc")
    w.reject()
    assert not CardRescueWizard.is_busy("/dev/sdc")
    w.deleteLater()


def test_prep_multiple_partitions(qapp, tmp_path):
    """Все разделы карты подключаются ro — каждый спасается."""
    w, calls, mstate = _prep_wizard(
        qapp, tmp_path, parts=("/dev/sdc1", "/dev/sdc2"), mounts=True)
    prep = w._prep_step
    prep._prepare()
    assert _pump(lambda: prep._prepared)
    assert len(prep.src_roots) == 2
    assert calls.count(("mount_ro", "/dev/sdc1")) == 1
    assert calls.count(("mount_ro", "/dev/sdc2")) == 1
    w.deleteLater()


def test_resume_finds_renamed_device(qapp, tmp_path):
    """После переподключения карта — /dev/sdd: находим её по метке."""
    from ui.wizards.card_rescue_wizard import CardRescueWizard
    calls = []

    class _E:
        def __init__(self, d, m, o="", f="vfat"):
            self.device, self.mountpoint, self.options, self.fstype = \
                d, m, o, f

    state = {"dev": "/dev/sdd",
             "mounts": [_E("/dev/sdd1", "/media/card2", "rw", "vfat"),
                        _E("/dev/sdc1", "/media/card", "ro", "vfat")]}

    providers = {
        "list_parts": lambda d: ["/dev/sdd1"] if d == "/dev/sdd" else [],
        "mounts": lambda p: [e for e in state["mounts"]
                             if e.device == p],
        "mounts_detail": lambda p: [e for e in state["mounts"]
                                    if e.device == p],
        "unmount": lambda p: (calls.append(("unmount", p)),
                              state.__setitem__("mounts", []),
                              True)[2],
        "mount_ro": lambda p: (calls.append(("mount_ro", p)),
                               state["mounts"].append(
                                   _E(p, "/media/card2", "ro", "vfat")),
                               "")[2],
        "is_ro": lambda p: any("ro" in e.options.split(",")
                               for e in state["mounts"]
                               if e.device == p),
        "fstype": lambda p: "vfat",
        "fstype_raw": lambda p: "vfat",
        "pick_dir": lambda w: str(tmp_path / "dst"),
        "media_mark": lambda d: "MARK" if d in ("/dev/sdc", "/dev/sdd")
        else "",
        "find_device": lambda m: "/dev/sdd" if m == "MARK" else "",
        "popen": _fake_popen({"result": "complete", "paused": False}),
        "cwd": None,
    }
    w = CardRescueWizard("/dev/sdc", providers=providers)
    run = w._run_step
    prep = w._prep_step
    prep.src_roots = [("/dev/sdc1", "/media/card")]
    prep.dst_root = tmp_path / "dst"
    prep.dst_root.mkdir()
    run.on_enter()
    # метка читается в фоне, затем стартует копирование
    assert _pump(lambda: run._worker is not None)
    assert _pump(lambda: bool(run.results))
    assert run.results                   # первый прогон завершился
    run._done_nums.clear()               # сценарий: пауза посреди раздела
    run._paused = True
    run._resume()                        # карта вернулась как /dev/sdd
    assert _pump(lambda: run._device == "/dev/sdd")
    assert prep._device == "/dev/sdd"
    assert ("mount_ro", "/dev/sdd1") in calls
    assert run._roots[0][1] == "/media/card2"
    w.reject()
    w.deleteLater()


def test_run_step_report_separates_counts(qapp, tmp_path):
    """Отчёт разделяет спасённые / повреждённые / без сверки / потерянные."""
    from ui.wizards.card_rescue_wizard import CardRescueWizard
    from core.card_rescue import save_journal
    w, _c, _m = _prep_wizard(qapp, tmp_path)
    jpath = tmp_path / "dst" / "rescue-journal.json"
    jpath.parent.mkdir(parents=True, exist_ok=True)
    save_journal(jpath, {
        "a": {"status": "copied"},
        "b": {"status": "damaged"},
        "c": {"status": "unverified"},
        "d": {"status": "failed"},
    }, meta={})
    run = w._run_step
    run.results.append((str(jpath), {"result": "partial",
                                     "journal_ok": True}))
    rep = w._report_step
    rep._wizard = w
    rep.on_enter()
    text = rep._lbl.text()
    assert "Спасено файлов: 1" in text
    assert "Повреждено" in text and "1" in text
    assert "без сверки: 1" in text
    assert "Не удалось спасти: 1" in text
    w.deleteLater()


# ---------------------------------------------------------------------------
# Ревью, круг 3
# ---------------------------------------------------------------------------

def test_stalled_marks_file_hung(qapp, tmp_path):
    """Сторож убил процесс — файл пишется в журнал как hung, иначе
    продолжение снова возьмёт его и снова зависнет."""
    w, calls, mstate = _prep_wizard(qapp, tmp_path)
    run = w._run_step
    run._journal = str(tmp_path / "j.json")
    save_journal(Path(run._journal), {}, meta={"mark": "M"})
    run._hangs_before = {}                  # процесс записать не успел
    run._on_stalled("a.jpg")
    files, _m = load_journal(Path(run._journal))
    assert files["a.jpg"]["status"] == "hung"
    assert files["a.jpg"]["hangs"] == 1
    w.deleteLater()


def test_stalled_no_double_count(qapp, tmp_path):
    """Умирающий процесс успел сбросить hung=1 — мастер не докручивает до 2."""
    w, calls, mstate = _prep_wizard(qapp, tmp_path)
    run = w._run_step
    run._journal = str(tmp_path / "j.json")
    save_journal(Path(run._journal),
                 {"a.jpg": {"status": "hung", "hangs": 1}}, meta={})
    run._hangs_before = {"a.jpg": 0}        # снимок до старта воркера
    run._on_stalled("a.jpg")
    files, _m = load_journal(Path(run._journal))
    assert files["a.jpg"]["hangs"] == 1
    w.deleteLater()


def test_rw_branch_unmounts_partition(qapp, tmp_path):
    """Раздел смонтировался rw — его отключают, карта не остаётся rw."""
    w, calls, mstate = _prep_wizard(qapp, tmp_path, ro_ok=False)
    prep = w._prep_step
    prep._prepare()
    assert _pump(lambda: prep._worker is not None
                 and prep._worker.isFinished())
    assert calls.count(("unmount", "/dev/sdc1")) >= 1
    w.deleteLater()


def test_resume_roots_skips_rw(qapp, tmp_path):
    """При продолжении rw-точка не попадает в список корней."""
    w, calls, mstate = _prep_wizard(qapp, tmp_path)
    run = w._run_step
    run._p["is_ro"] = lambda p: False
    run._p["mount_ro"] = lambda p: None     # «успех», но rw не снялся
    assert run._do_resume_roots("/dev/sdc") == []
    w.deleteLater()


def test_dst_on_any_partition_rejected(qapp, tmp_path):
    """Проверка «папка на карте» работает для всех разделов, не только 1-го."""
    w, calls, mstate = _prep_wizard(qapp, tmp_path)
    prep = w._prep_step
    prep.src_roots = [("/dev/sdc1", "/media/a"),
                      ("/dev/sdc2", "/media/b")]
    prep.src_root = "/media/a"
    prep._p["pick_dir"] = lambda _w: "/media/b/rescued"
    prep._pick_dst()
    assert prep.dst_root is None
    w.deleteLater()


def test_dst_cleared_if_on_prepared_card(qapp, tmp_path):
    """Папку выбрали до подключения — после prepare она оказалась на карте."""
    w, calls, mstate = _prep_wizard(qapp, tmp_path)
    prep = w._prep_step
    prep.dst_root = Path("/media/card/rescued")
    prep._prepare_done({"kind": "ok",
                        "roots": [("/dev/sdc1", "/media/card")],
                        "skipped": []})
    assert prep.dst_root is None
    w.deleteLater()


def test_pause_during_third_read_not_damaged(tmp_path, monkeypatch):
    """SIGTERM на третьем чтении — пауза (hung), а не вечный «damaged»."""
    import core.card_rescue as cr
    src, dst = tmp_path / "card", tmp_path / "out"
    src.mkdir(); dst.mkdir()
    (src / "a").write_bytes(b"new")
    (dst / "a").write_bytes(b"old")         # суммы не сойдутся → 3-е чтение
    save_journal(dst / "j.json",
                 {"a": {"status": "unverified", "size": 3}}, meta={})
    real_hash = cr.hash_file
    calls = {"n": 0}

    def fake_hash(path, direct=False, on_chunk=None, _uncached=None,
                  fresh_out=None):
        if fresh_out is not None:
            fresh_out.append(True)
        calls["n"] += 1
        if calls["n"] == 3:                 # третье чтение карты
            raise cr._PauseRequested()
        return real_hash(path, direct, on_chunk)

    monkeypatch.setattr(cr, "hash_file", fake_hash)
    res = run_rescue(src, dst, dst / "j.json")
    # пауза: файл остаётся unverified и досверится при продолжении,
    # а не превращается в hung/damaged
    assert res["journal"]["a"]["status"] == "unverified"
    assert res["paused"] is True


def test_dst_for_dotted_dir(tmp_path):
    """Точка в имени каталога не ломает запасное имя .rescueN."""
    src, dst = tmp_path / "card", tmp_path / "out"
    (src / "dcim.dir").mkdir(parents=True)
    (src / "dcim.dir" / "a.jpg").write_bytes(b"mine")
    (dst / "dcim.dir").mkdir(parents=True)
    (dst / "dcim.dir" / "a.jpg").write_bytes(b"foreign")  # чужой файл
    res = run_rescue(src, dst, dst / "j.json")
    assert (dst / "dcim.dir" / "a.rescue1.jpg").read_bytes() == b"mine"
    assert (dst / "dcim.dir" / "a.jpg").read_bytes() == b"foreign"
    assert not (dst / "dcim.rescue1.dir").exists()


def test_orphan_copy_resumed_without_duplicate(tmp_path):
    """Процесс убит до сброса журнала: копия без записи сверяется,
    а не дублируется под .rescueN."""
    src, dst = tmp_path / "card", tmp_path / "out"
    src.mkdir(); dst.mkdir()
    (src / "a.jpg").write_bytes(b"carddata")
    (dst / "a.jpg").write_bytes(b"carddata")  # наша осиротевшая копия
    save_journal(dst / "j.json", {}, meta={"mark": "M"})
    res = run_rescue(src, dst, dst / "j.json", mark="M")
    assert res["journal"]["a.jpg"]["status"] == "copied"
    assert not (dst / "a.rescue1.jpg").exists()


def test_orphan_with_foreign_content_kept(tmp_path):
    """«Сирота» с тем же размером, но чужим содержимым — не трогаем."""
    src, dst = tmp_path / "card", tmp_path / "out"
    src.mkdir(); dst.mkdir()
    (src / "a.jpg").write_bytes(b"carddata")
    (dst / "a.jpg").write_bytes(b"foreignd")  # чужой файл, тот же размер
    res = run_rescue(src, dst, dst / "j.json", mark="M")
    assert (dst / "a.jpg").read_bytes() == b"foreignd"
    assert (dst / "a.rescue1.jpg").read_bytes() == b"carddata"


def test_empty_mark_reverifies_copied(tmp_path):
    """Без метки журналу не верим: «copied» сверяется заново."""
    src, dst = tmp_path / "card", tmp_path / "out"
    src.mkdir(); dst.mkdir()
    (src / "a").write_bytes(b"X")
    (dst / "a").write_bytes(b"X")
    save_journal(dst / "j.json", {"a": {"status": "copied", "size": 1}},
                 meta={})
    res = run_rescue(src, dst, dst / "j.json", mark="")
    assert res["journal"]["a"]["status"] == "copied"   # сверка прошла


def test_resume_other_card_rejected(qapp, tmp_path):
    """Продолжение на другой карте запрещено — журнал не трогаем."""
    w, calls, mstate = _prep_wizard(qapp, tmp_path)
    run = w._run_step
    run._expected_mark = "MARK"
    run._device = "/dev/sdc"
    run._p["find_device"] = lambda m: "/dev/sdz"
    run._p["media_mark"] = lambda d: "OTHER" if d == "/dev/sdz" else ""
    run._resume_done({"kind": "other_card"})
    assert run._paused
    assert not run._btn_resume.isHidden()
    assert run._device == "/dev/sdc"      # устройство не подменили
    w.deleteLater()


def test_resume_unknown_declined(qapp, tmp_path, monkeypatch):
    """«Карта не опознана» + отказ — остаёмся на паузе."""
    import ui.wizards.card_rescue_wizard as cw
    w, calls, mstate = _prep_wizard(qapp, tmp_path)
    run = w._run_step
    monkeypatch.setattr(cw, "_confirm_q", lambda *a, **k: False)
    run._resume_done({"kind": "unknown"})
    assert run._paused
    assert not run._btn_resume.isHidden()
    w.deleteLater()


def test_resume_unknown_confirmed_collects_roots(qapp, tmp_path,
                                                 monkeypatch):
    """«Карта не опознана» + согласие — корни собираются в фоне."""
    import ui.wizards.card_rescue_wizard as cw
    w, calls, mstate = _prep_wizard(qapp, tmp_path, mounts=True)
    run = w._run_step
    run._dst = str(tmp_path / "dst")
    (tmp_path / "dst").mkdir()
    monkeypatch.setattr(cw, "_confirm_q", lambda *a, **k: True)
    run._p["popen"] = _fake_popen({"result": "complete", "paused": False})
    run._expected_mark = "OLDMARK"
    run._resume_done({"kind": "unknown"})
    assert _pump(lambda: run._roots)
    assert run._roots[0][1] == "/media/card"
    # Неопознанная карта — старой метке не доверяем: процесс журналу
    # верит только по содержимому.
    assert run._expected_mark == ""
    _wait_start(run)
    assert run._worker._args[
        run._worker._args.index("--mark") + 1] == ""
    w.reject()
    w.deleteLater()


def test_dst_unreadable_recopies(tmp_path, monkeypatch):
    """Копия на диске стала нечитаемой — файл переписывается, не падает."""
    import core.card_rescue as cr
    src, dst = tmp_path / "card", tmp_path / "out"
    src.mkdir(); dst.mkdir()
    (src / "a").write_bytes(b"data")
    (dst / "a").write_bytes(b"data")
    save_journal(dst / "j.json",
                 {"a": {"status": "unverified", "size": 4}}, meta={})
    real = cr.hash_file
    failed = {"done": False}

    def fake(path, direct=False, on_chunk=None, _uncached=None,
             fresh_out=None):
        if fresh_out is not None:
            fresh_out.append(True)
        if not direct and not failed["done"]:
            failed["done"] = True
            raise OSError(5, "I/O error")        # копия не читается
        return real(path, direct, on_chunk)

    monkeypatch.setattr(cr, "hash_file", fake)
    res = run_rescue(src, dst, dst / "j.json")
    assert res["journal"]["a"]["status"] == "copied"
    assert res["verdict"] == "complete"


def test_dst_dead_marks_pending_for_retry(tmp_path, monkeypatch):
    """Диск назначения мёртв — файл остаётся pending, вердикт не complete."""
    import core.card_rescue as cr
    src, dst = tmp_path / "card", tmp_path / "out"
    src.mkdir(); dst.mkdir()
    (src / "a").write_bytes(b"data")
    (dst / "a").write_bytes(b"data")
    save_journal(dst / "j.json",
                 {"a": {"status": "unverified", "size": 4}}, meta={})
    real = cr.hash_file

    def fake(path, direct=False, on_chunk=None, _uncached=None,
             fresh_out=None):
        if fresh_out is not None:
            fresh_out.append(True)
        if not direct:
            raise OSError(5, "I/O error")        # dst не читается вообще
        return real(path, direct, on_chunk)

    monkeypatch.setattr(cr, "hash_file", fake)
    monkeypatch.setattr(cr, "copy_one",
                        lambda *a, **k: (_ for _ in ()).throw(
                            OSError(30, "Read-only file system")))
    res = run_rescue(src, dst, dst / "j.json")
    assert res["journal"]["a"]["status"] == "pending"
    assert res["verdict"] == "partial"           # не «всё спасено»


def test_enospc_after_orphan_alt_no_crash(tmp_path, monkeypatch):
    """«Сирота»-чужак + перезапись + ENOSPC → «нет места», без KeyError."""
    import core.card_rescue as cr
    src, dst = tmp_path / "card", tmp_path / "out"
    src.mkdir(); dst.mkdir()
    (src / "a").write_bytes(b"mine-mine")
    (dst / "a").write_bytes(b"foreign00")    # тот же размер, чужое тело
    save_journal(dst / "j.json",
                 {"a": {"status": "unverified", "size": 9,
                        "orphan": True}}, meta={})
    # dst_hash != src_hash → 3-е чтение совпадёт с src → перезапись
    monkeypatch.setattr(
        cr, "copy_one",
        lambda *a, **k: (_ for _ in ()).throw(OSError(28, "No space")))
    res = run_rescue(src, dst, dst / "j.json")
    assert res["verdict"] == "no_space"
    assert res["journal"]["a"]["status"] == "unverified"  # не потерян


def test_sigterm_mid_verify_is_pause(tmp_path, monkeypatch):
    """SIGTERM посреди verify_copy — пауза, статус не портится."""
    import core.card_rescue as cr
    src, dst = tmp_path / "card", tmp_path / "out"
    src.mkdir(); dst.mkdir()
    (src / "a").write_bytes(b"same")
    (dst / "a").write_bytes(b"same")
    save_journal(dst / "j.json",
                 {"a": {"status": "unverified", "size": 4}}, meta={})
    real = cr.hash_file
    calls = {"n": 0}

    def fake(path, direct=False, on_chunk=None, _uncached=None,
             fresh_out=None):
        if fresh_out is not None:
            fresh_out.append(True)
        calls["n"] += 1
        if calls["n"] == 1:                   # первое чтение копии
            raise cr._PauseRequested()
        return real(path, direct, on_chunk)

    monkeypatch.setattr(cr, "hash_file", fake)
    res = run_rescue(src, dst, dst / "j.json")
    assert res["paused"] is True
    assert res["journal"]["a"]["status"] == "unverified"


# ---------------------------------------------------------------------------
# Ревью, круг 8
# ---------------------------------------------------------------------------

def test_foreign_part_file_not_clobbered(tmp_path):
    """Чужой «имя.part» не затираем — копия идёт в «.partN»."""
    src, dst = tmp_path / "card", tmp_path / "out"
    src.mkdir(); dst.mkdir()
    (src / "a").write_bytes(b"mine")
    foreign = dst / "a.part"
    foreign.write_bytes(b"foreign")
    copy_one(src / "a", dst / "a")
    assert foreign.read_bytes() == b"foreign"
    assert (dst / "a").read_bytes() == b"mine"


def test_part_symlink_not_followed(tmp_path):
    """Симлинк «имя.part» на чужой файл — жертву не трогаем."""
    src, dst = tmp_path / "card", tmp_path / "out"
    src.mkdir(); dst.mkdir()
    victim = dst / "victim.bin"
    victim.write_bytes(b"keep")
    (src / "a").write_bytes(b"mine")
    (dst / "a.part").symlink_to(victim)
    copy_one(src / "a", dst / "a")
    assert victim.read_bytes() == b"keep"
    assert (dst / "a").read_bytes() == b"mine"


def test_ro_probe_default_reads_real_options(monkeypatch):
    """_ro_mounted/_fs_type берут источник, где есть options/fstype."""
    import ui.wizards.card_rescue_wizard as cw
    from core.mount_guard import MountEntry
    monkeypatch.setattr(
        cw.mount_guard, "get_mount_details",
        lambda d: [MountEntry(device=d, mountpoint="/m",
                              fstype="vfat", options="ro,noexec")])
    assert cw._ro_mounted("/dev/sdz1")
    assert cw._fs_type("/dev/sdz1") == "vfat"


def test_resume_same_path_other_card_rejected(qapp, tmp_path):
    """find_device не нашёл, на старом /dev — чужая карта: отказ."""
    w, calls, mstate = _prep_wizard(qapp, tmp_path)
    run = w._run_step
    run._expected_mark = "MARK"
    run._p["find_device"] = lambda m: ""
    run._p["media_mark"] = lambda d: "OTHER"
    res = run._do_resume()
    assert res["kind"] == "other_card"
    w.deleteLater()


def test_reject_ignores_late_mark_done(qapp, tmp_path):
    """Поздний _mark_done после reject не запускает копирование."""
    w, calls, mstate = _prep_wizard(qapp, tmp_path)
    run = w._run_step
    run._roots = [("/dev/sdc1", "/media/card")]
    run._dst = str(tmp_path / "dst")
    (tmp_path / "dst").mkdir()
    w.reject()
    run._mark_done("MARK")
    qapp.processEvents()
    assert run._worker is None
    w.deleteLater()


def test_report_skipped_partition_suggests_image(qapp, tmp_path):
    """Пропущенный раздел → рекомендация образа, а не «Всё спасено»."""
    w, _c, _m = _prep_wizard(qapp, tmp_path)
    w._prep_step.skipped_fs = ["ntfs"]
    jpath = tmp_path / "dst" / "rescue-journal.json"
    jpath.parent.mkdir(parents=True, exist_ok=True)
    save_journal(jpath, {"a": {"status": "copied", "size": 1}},
                 meta={})
    run = w._run_step
    run.results.append((str(jpath), {"result": "complete",
                                     "journal_ok": True}))
    rep = w._report_step
    rep._wizard = w
    rep.on_enter()
    assert "Всё спасено" not in rep._lbl.text()
    assert not rep.open_image.isHidden()
    w.deleteLater()


# ---------------------------------------------------------------------------
# Ревью, круг 9
# ---------------------------------------------------------------------------

def test_list_files_lstat_error_marks_bad(tmp_path, monkeypatch):
    """lstat упал (EIO на метаданных) — листинг неполный, «всё спасено»
    быть не может."""
    import core.card_rescue as cr
    root = tmp_path / "card"
    root.mkdir()
    victim = root / "photo.jpg"
    victim.write_bytes(b"x")
    real_lstat = Path.lstat

    def fake(self):
        if self == victim:
            raise OSError(5, "Input/output error")
        return real_lstat(self)

    monkeypatch.setattr(Path, "lstat", fake)
    files, ok = list_files(root)
    assert ok is False


def test_journal_tmp_never_clobbers(tmp_path):
    """Файл «rescue-journal.json.tmp» пользователя не затираем."""
    victim = tmp_path / "rescue-journal.json.tmp"
    victim.write_bytes(b"keep me")
    save_journal(tmp_path / "rescue-journal.json",
                 {"a": {"status": "copied"}}, meta={})
    assert victim.read_bytes() == b"keep me"


def test_rescued_journal_name_goes_alt(tmp_path):
    """Файл карты с именем журнала спасается под «.rescueN» —
    сам журнал не затирается."""
    src, dst = tmp_path / "card", tmp_path / "out"
    src.mkdir(); dst.mkdir()
    (src / "rescue-journal.json").write_bytes(b"my real data")
    res = run_rescue(src, dst, dst / "rescue-journal.json")
    entry = res["journal"]["rescue-journal.json"]
    assert entry["status"] == "copied"
    assert entry["dst"] != "rescue-journal.json"
    assert (dst / entry["dst"]).read_bytes() == b"my real data"
    files, _m = load_journal(dst / "rescue-journal.json")
    assert "rescue-journal.json" in files        # журнал жив


def test_resume_mounts_unmounted_partition(qapp, tmp_path):
    """Перетык без автомонтирования: раздел не смонтирован — unmount
    не нужен, сразу mount_ro."""
    from ui.wizards.card_rescue_wizard import CardRescueWizard
    calls = []

    class _E:
        def __init__(self, d, m, o="", f="vfat"):
            self.device, self.mountpoint, self.options, self.fstype = \
                d, m, o, f

    state = {"mounts": []}
    providers = {
        "list_parts": lambda d: ["/dev/sdc1"],
        "mounts": lambda p: [e for e in state["mounts"]
                             if e.device == p],
        "mounts_detail": lambda p: [e for e in state["mounts"]
                                    if e.device == p],
        "unmount": lambda p: (calls.append(("unmount", p)), False)[1],
        "mount_ro": lambda p: (calls.append(("mount_ro", p)),
                               state["mounts"].append(
                                   _E(p, "/media/card", "ro", "vfat")),
                               "")[2],
        "is_ro": lambda p: any("ro" in e.options.split(",")
                               for e in state["mounts"]
                               if e.device == p),
        "fstype": lambda p: "vfat",
        "fstype_raw": lambda p: "vfat",
        "pick_dir": lambda w: str(tmp_path / "dst"),
        "media_mark": lambda d: "MARK",
        "find_device": lambda m: "",
        "popen": None,
        "cwd": None,
    }
    w = CardRescueWizard("/dev/sdc", providers=providers)
    run = w._run_step
    run._expected_mark = "MARK"
    res = run._do_resume()
    assert res["kind"] == "ok"
    assert ("mount_ro", "/dev/sdc1") in calls
    assert not any(c[0] == "unmount" for c in calls)
    w.deleteLater()


def test_part_dirs_stable_across_rename(qapp, tmp_path):
    """sdc1 → sdd1 после перетыка: подпапка назначения та же —
    журнал и прогресс не теряются."""
    import ui.wizards.card_rescue_wizard as cw
    assert cw._part_dirname("/dev/sdc1") == cw._part_dirname("/dev/sdd1")
    assert cw._part_dirname("/dev/mmcblk0p2") == \
        cw._part_dirname("/dev/nvme0n1p2")
    w, calls, mstate = _prep_wizard(
        qapp, tmp_path, parts=("/dev/sdc1", "/dev/sdc2"))
    run = w._run_step
    run._roots = [("/dev/sdc1", "/media/a"), ("/dev/sdc2", "/media/b")]
    run._dst = str(tmp_path / "dst")
    (tmp_path / "dst").mkdir()
    run._p["popen"] = _fake_popen({"result": "complete",
                                  "paused": False})
    _ro_for(run)
    run._start_worker()
    _wait_start(run)
    assert "sdc" not in run._journal
    w.reject()
    w.deleteLater()


# ---------------------------------------------------------------------------
# Ревью, круг 10
# ---------------------------------------------------------------------------

def test_prepare_never_mounts_unsupported(qapp, tmp_path):
    """ext4: ro-монтирование пишет в журнал ФС — не монтируем вовсе."""
    w, calls, mstate = _prep_wizard(qapp, tmp_path, fstype="ext4")
    prep = w._prep_step
    prep._prepare()
    assert _pump(lambda: prep.needs_image or prep._prepared)
    assert prep.needs_image
    assert not any(c[0] == "mount_ro" for c in calls)
    w.deleteLater()


def test_prepare_skips_only_unsupported(qapp, tmp_path):
    """ext4 + vfat: монтируем только vfat, ext4 — пропуск."""
    from ui.wizards.card_rescue_wizard import CardRescueWizard
    calls = []

    class _E:
        def __init__(self, d, m, o="", f="vfat"):
            self.device, self.mountpoint, self.options, self.fstype = \
                d, m, o, f

    state = {"mounts": []}
    providers = {
        "list_parts": lambda d: ["/dev/sdc1", "/dev/sdc2"],
        "mounts": lambda p: [e for e in state["mounts"]
                             if e.device == p],
        "mounts_detail": lambda p: [e for e in state["mounts"]
                                    if e.device == p],
        "unmount": lambda p: (calls.append(("unmount", p)), True)[1],
        "mount_ro": lambda p: (calls.append(("mount_ro", p)),
                               state["mounts"].append(
                                   _E(p, "/media/" + Path(p).name,
                                      "ro", "vfat")), "")[2],
        "is_ro": lambda p: any("ro" in e.options.split(",")
                               for e in state["mounts"]
                               if e.device == p),
        "fstype": lambda p: "vfat",
        "fstype_raw": lambda p: "ext4" if p.endswith("1") else "vfat",
        "pick_dir": lambda w: str(tmp_path / "dst"),
        "media_mark": lambda d: "MARK",
        "find_device": lambda m: "",
        "popen": None,
        "cwd": None,
    }
    w = CardRescueWizard("/dev/sdc", providers=providers)
    prep = w._prep_step
    prep._prepare()
    assert _pump(lambda: prep._prepared)
    assert [c for c in calls if c[0] == "mount_ro"] == \
        [("mount_ro", "/dev/sdc2")]
    assert prep.skipped_fs == ["ext4"]
    w.deleteLater()


def test_hung_entry_without_dst_keeps_foreign(tmp_path):
    """hung-запись без dst не даёт права перезаписать чужой файл."""
    src, dst = tmp_path / "card", tmp_path / "out"
    src.mkdir(); dst.mkdir()
    (src / "a").write_bytes(b"mine")
    (dst / "a").write_bytes(b"foreign")
    save_journal(dst / "j.json",
                 {"a": {"status": "hung", "hangs": 1, "size": 4}},
                 meta={})
    res = run_rescue(src, dst, dst / "j.json")
    assert (dst / "a").read_bytes() == b"foreign"
    assert res["journal"]["a"]["dst"] == "a.rescue1"


def test_copied_deleted_is_recopied(tmp_path):
    """Журнал «спасён», а файл стёрли между прогонами — копируем снова."""
    src, dst = tmp_path / "card", tmp_path / "out"
    src.mkdir(); dst.mkdir()
    (src / "a").write_bytes(b"mine")
    save_journal(dst / "j.json",
                 {"a": {"status": "copied", "size": 4}}, meta={})
    res = run_rescue(src, dst, dst / "j.json")
    assert res["journal"]["a"]["status"] == "copied"
    assert (dst / "a").read_bytes() == b"mine"


def test_copied_truncated_is_reverified(tmp_path):
    """Журнал «спасён», а файл обрезали — сверка и перезапись. Размер
    не сошёлся с журнальным: под именем может лежать и чужой файл —
    его не затираем, копия уходит под запасное имя."""
    src, dst = tmp_path / "card", tmp_path / "out"
    src.mkdir(); dst.mkdir()
    (src / "a").write_bytes(b"mine")
    (dst / "a").write_bytes(b"XX")
    save_journal(dst / "j.json",
                 {"a": {"status": "copied", "size": 4}},
                 meta={"mark": "M"})
    res = run_rescue(src, dst, dst / "j.json", mark="M")
    assert res["journal"]["a"]["status"] == "copied"
    assert (dst / "a").read_bytes() == b"XX"      # чужой файл цел
    assert (dst / "a.rescue1").read_bytes() == b"mine"


def test_untrusted_journal_keeps_foreign(tmp_path):
    """Метка пуста — журналу не доверяем: файл под именем сверяем
    содержимым, а не записью; расхождение → «.rescueN»."""
    src, dst = tmp_path / "card", tmp_path / "out"
    src.mkdir(); dst.mkdir()
    (src / "a").write_bytes(b"mine")
    (dst / "a").write_bytes(b"XX")
    save_journal(dst / "j.json",
                 {"a": {"status": "copied", "size": 4}}, meta={})
    res = run_rescue(src, dst, dst / "j.json")
    assert res["journal"]["a"]["status"] == "copied"
    assert (dst / "a").read_bytes() == b"XX"     # чужое не тронули
    assert (dst / res["journal"]["a"]["dst"]).read_bytes() == b"mine"


def test_resume_skips_unsupported_partition(qapp, tmp_path):
    """ntfs + vfat: продолжение собирает корни только с vfat —
    иначе позиция _src_idx указывала бы на чужой журнал."""
    from ui.wizards.card_rescue_wizard import CardRescueWizard
    calls = []

    class _E:
        def __init__(self, d, m, o="", f="vfat"):
            self.device, self.mountpoint, self.options, self.fstype = \
                d, m, o, f

    state = {"mounts": [_E("/dev/sdc2", "/media/b", "ro", "vfat")]}
    providers = {
        "list_parts": lambda d: ["/dev/sdc1", "/dev/sdc2"],
        "mounts": lambda p: [e for e in state["mounts"]
                             if e.device == p],
        "mounts_detail": lambda p: [e for e in state["mounts"]
                                    if e.device == p],
        "unmount": lambda p: (calls.append(("unmount", p)), True)[1],
        "mount_ro": lambda p: (calls.append(("mount_ro", p)),
                               state["mounts"].append(
                                   _E(p, "/media/" + Path(p).name,
                                      "ro", "vfat")), "")[2],
        "is_ro": lambda p: any("ro" in e.options.split(",")
                               for e in state["mounts"]
                               if e.device == p),
        "fstype": lambda p: "vfat",
        "fstype_raw": lambda p: "ntfs" if p.endswith("1") else "vfat",
        "pick_dir": lambda w: str(tmp_path / "dst"),
        "media_mark": lambda d: "MARK",
        "find_device": lambda m: "",
        "popen": None,
        "cwd": None,
    }
    w = CardRescueWizard("/dev/sdc", providers=providers)
    run = w._run_step
    run._expected_mark = "MARK"
    res = run._do_resume()
    assert res["kind"] == "ok"
    assert res["roots"] == [("/dev/sdc2", "/media/b")]
    assert not any(c[0] == "mount_ro" and c[1] == "/dev/sdc1"
                   for c in calls)
    w.deleteLater()


def test_resume_whole_disk_fs(qapp, tmp_path):
    """Карта без таблицы разделов: ФС на самом устройстве — резюм тоже."""
    from ui.wizards.card_rescue_wizard import CardRescueWizard
    calls = []

    class _E:
        def __init__(self, d, m, o="", f="vfat"):
            self.device, self.mountpoint, self.options, self.fstype = \
                d, m, o, f

    state = {"mounts": []}
    providers = {
        "list_parts": lambda d: [],
        "mounts": lambda p: [e for e in state["mounts"]
                             if e.device == p],
        "mounts_detail": lambda p: [e for e in state["mounts"]
                                    if e.device == p],
        "unmount": lambda p: (calls.append(("unmount", p)), True)[1],
        "mount_ro": lambda p: (calls.append(("mount_ro", p)),
                               state["mounts"].append(
                                   _E(p, "/media/card", "ro", "vfat")),
                               "")[2],
        "is_ro": lambda p: any("ro" in e.options.split(",")
                               for e in state["mounts"]
                               if e.device == p),
        "fstype": lambda p: "vfat",
        "fstype_raw": lambda p: "vfat",
        "pick_dir": lambda w: str(tmp_path / "dst"),
        "media_mark": lambda d: "MARK",
        "find_device": lambda m: "",
        "popen": None,
        "cwd": None,
    }
    w = CardRescueWizard("/dev/sdc", providers=providers)
    run = w._run_step
    run._expected_mark = "MARK"
    res = run._do_resume()
    assert res["kind"] == "ok"
    assert res["roots"] == [("/dev/sdc", "/media/card")]
    w.deleteLater()


def test_image_request_uses_current_device(qapp, tmp_path):
    """После перетыка sdc→sdd кнопка «образ» зовётся на новом пути."""
    w, calls, mstate = _prep_wizard(qapp, tmp_path)
    got = []
    w.image_requested.connect(lambda d: got.append(d))
    w._run_step._device = "/dev/sdd"
    w._report_step.open_image.click()
    assert got == ["/dev/sdd"]
    w.deleteLater()


# ---------------------------------------------------------------------------
# Ревью, круг 11
# ---------------------------------------------------------------------------

def test_prepare_unknown_fs_never_mounted(qapp, tmp_path):
    """Тип ФС не опознан → не монтируем вообще (может быть журналируемой)."""
    w, calls, mstate = _prep_wizard(qapp, tmp_path, fstype="")
    prep = w._prep_step
    prep._prepare()
    assert _pump(lambda: prep.needs_image or prep._prepared)
    assert prep.needs_image
    assert not any(c[0] == "mount_ro" for c in calls)
    w.deleteLater()


def test_tick_announces_name_before_read(tmp_path, monkeypatch):
    """Сторож знает имя файла ДО первого чанка — вис при open не
    припишется другому файлу."""
    import core.card_rescue as cr
    src, dst = tmp_path / "card", tmp_path / "out"
    src.mkdir(); dst.mkdir()
    (src / "a").write_bytes(b"x")
    (src / "b").write_bytes(b"y")
    ticks = []
    monkeypatch.setattr(
        cr, "copy_one",
        lambda *a, **k: (_ for _ in ()).throw(cr._PauseRequested()))
    res = cr.run_rescue(src, dst, dst / "j.json",
                        on_tick=lambda n: ticks.append(n))
    assert res["paused"] is True
    assert ticks[0] == "a"


def test_orphan_divergent_saves_copy(tmp_path, monkeypatch):
    """«Сирота»-чужак + нестабильные чтения: чужой файл цел, а байты
    с карты сохранены под «.rescueN» со статусом damaged."""
    import core.card_rescue as cr
    src, dst = tmp_path / "card", tmp_path / "out"
    src.mkdir(); dst.mkdir()
    (src / "a").write_bytes(b"mine")
    (dst / "a").write_bytes(b"fore")           # тот же размер, чужое тело
    monkeypatch.setattr(cr, "verify_copy",
                        lambda *a, **k: (False, "s1", "d1"))
    monkeypatch.setattr(cr, "hash_file",
                        lambda *a, **k: "s2")  # третье чтение — тоже иное
    res = run_rescue(src, dst, dst / "j.json")
    entry = res["journal"]["a"]
    assert entry["status"] == "damaged"
    assert entry["dst"] != "a"
    assert (dst / "a").read_bytes() == b"fore"
    assert (dst / entry["dst"]).read_bytes() == b"mine"


# ---------------------------------------------------------------------------
# Ревью, круг 12
# ---------------------------------------------------------------------------

def test_dst_parent_traversal_rejected(tmp_path):
    """dst «../victim» в журнале — за пределы папки не пишем."""
    src, dst = tmp_path / "card", tmp_path / "out"
    src.mkdir(); dst.mkdir()
    (src / "a").write_bytes(b"mine")
    victim = tmp_path / "victim"
    victim.write_bytes(b"keep")
    save_journal(dst / "j.json",
                 {"a": {"status": "hung", "hangs": 1,
                        "dst": "../victim"}}, meta={})
    res = run_rescue(src, dst, dst / "j.json")
    assert victim.read_bytes() == b"keep"
    assert (dst / "a").read_bytes() == b"mine"


def test_dst_absolute_path_rejected(tmp_path):
    """Абсолютный dst в журнале — игнорируем."""
    src, dst = tmp_path / "card", tmp_path / "out"
    src.mkdir(); dst.mkdir()
    (src / "a").write_bytes(b"mine")
    victim = tmp_path / "victim"
    victim.write_bytes(b"keep")
    save_journal(dst / "j.json",
                 {"a": {"status": "hung", "hangs": 1,
                        "dst": str(victim)}}, meta={})
    run_rescue(src, dst, dst / "j.json")
    assert victim.read_bytes() == b"keep"


def test_dst_symlink_escape_rejected(tmp_path):
    """dst через симлинк наружу — resolve проверяем."""
    src, dst = tmp_path / "card", tmp_path / "out"
    src.mkdir(); dst.mkdir()
    (src / "a").write_bytes(b"mine")
    outside = tmp_path / "outside"
    outside.mkdir()
    victim = outside / "victim"
    victim.write_bytes(b"keep")
    (dst / "linkdir").symlink_to(outside, target_is_directory=True)
    save_journal(dst / "j.json",
                 {"a": {"status": "hung", "hangs": 1,
                        "dst": "linkdir/victim"}}, meta={})
    run_rescue(src, dst, dst / "j.json")
    assert victim.read_bytes() == b"keep"


def test_worker_stop_before_spawn_kills_child(qapp):
    """stop() до порождения процесса: ребёнок всё равно убивается."""
    from ui.wizards.card_rescue_wizard import _CopyWorker

    class _P:
        def __init__(self):
            self.terminated = False
        def poll(self):
            return None
        def terminate(self):
            self.terminated = True
        def wait(self, timeout=None):
            return 0

    p = _P()
    w = _CopyWorker("/s", "/d", "/j", popen=lambda *a, **k: p)
    w._stop = True
    w.run()
    assert p.terminated


def test_main_gone_probe_uses_mountpoint(tmp_path, monkeypatch):
    """CLI: is_gone — по точке подключения, а не по каталогу."""
    import core.card_rescue as cr
    src, dst = tmp_path / "card", tmp_path / "out"
    src.mkdir(); dst.mkdir()
    seen = {}

    def fake(src_root, dst_root, journal_path, **kw):
        seen.update(kw)
        return {"verdict": "complete", "paused": False, "journal": {},
                "listing_ok": True, "journal_ok": True}

    monkeypatch.setattr(cr, "_mount_src", lambda root: "/dev/sdd1")
    monkeypatch.setattr(cr, "_diskseq", lambda dev: "7")
    monkeypatch.setattr(cr, "run_rescue", fake)
    cr.main([str(src), str(dst), "--journal", str(dst / "j.json")])
    assert callable(seen.get("is_gone"))
    # Та же идентичность — не «ушло»; пропажа устройства или смена
    # diskseq (перетык/подмена карты на той же точке) — «ушло».
    assert seen["is_gone"]() is False
    monkeypatch.setattr(cr, "_mount_src", lambda root: "")
    assert seen["is_gone"]() is True
    monkeypatch.setattr(cr, "_mount_src", lambda root: "/dev/sdd1")
    monkeypatch.setattr(cr, "_diskseq", lambda dev: "8")
    assert seen["is_gone"]() is True


def test_resume_missing_partition_not_complete(qapp, tmp_path):
    """Раздел не вернулся при перетыке — «Всё спасено» не объявляем."""
    from ui.wizards.card_rescue_wizard import CardRescueWizard
    w, calls, mstate = _prep_wizard(
        qapp, tmp_path, parts=("/dev/sdc1", "/dev/sdc2"))
    run = w._run_step
    run._roots = [("/dev/sdc1", "/m1"), ("/dev/sdc2", "/m2")]
    run._multipart = True
    run._src_idx = 1                      # первый раздел прошли
    run._dst = str(tmp_path / "dst")
    (tmp_path / "dst").mkdir()
    run._p["popen"] = _fake_popen({"result": "complete",
                                  "paused": False})
    run._resume_done({"kind": "ok", "dev": "/dev/sdd",
                      "roots": [("/dev/sdd1", "/media/a")]})
    assert run._missing == {"2"}
    # отчёт: пропавший раздел не может дать «Всё спасено»
    run.results.append((str(tmp_path / "j.json"),
                        {"result": "complete", "journal_ok": True}))
    save_journal(tmp_path / "j.json",
                 {"a": {"status": "copied", "size": 1}}, meta={})
    rep = w._report_step
    rep._wizard = w
    rep.on_enter()
    assert "Всё спасено" not in rep._lbl.text()
    w.deleteLater()


# ---------------------------------------------------------------------------
# Ревью, круг 13
# ---------------------------------------------------------------------------

def test_untrusted_resume_preserves_old_rescue(tmp_path):
    """Журнал без метки: «copied»+dst не даёт права перезаписать файл."""
    src, dst = tmp_path / "card", tmp_path / "out"
    src.mkdir(); dst.mkdir()
    (src / "a").write_bytes(b"newcard")
    (dst / "a").write_bytes(b"oldrescue")
    save_journal(dst / "j.json",
                 {"a": {"status": "copied", "size": 9, "dst": "a"}},
                 meta={})
    res = run_rescue(src, dst, dst / "j.json", mark="")
    assert (dst / "a").read_bytes() == b"oldrescue"
    assert (dst / "a.rescue1").read_bytes() == b"newcard"
    assert res["verdict"] == "complete"


def test_foreign_journal_file_not_clobbered(tmp_path):
    """Чужой файл с именем журнала не затираем — журнал уходит рядом."""
    src, dst = tmp_path / "card", tmp_path / "out"
    src.mkdir(); dst.mkdir()
    (src / "a").write_bytes(b"x")
    foreign = dst / "rescue-journal.json"
    foreign.write_bytes(b"not json {{{")
    res = run_rescue(src, dst, foreign, mark="")
    assert foreign.read_bytes() == b"not json {{{"
    assert res["journal_path"] != str(foreign)
    j = load_journal(Path(res["journal_path"]))[0]
    assert j["a"]["status"] == "copied"


def test_symlinked_dir_component_contained(tmp_path):
    """Каталог в имени файла — симлинк наружу: копия пишется внутрь out."""
    src, dst = tmp_path / "card", tmp_path / "out"
    (src / "DCIM").mkdir(parents=True)
    (src / "DCIM" / "x.jpg").write_bytes(b"img")
    dst.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (dst / "DCIM").symlink_to(outside, target_is_directory=True)
    res = run_rescue(src, dst, dst / "j.json")
    assert not (outside / "x.jpg").exists()
    assert (dst / "DCIM__x.jpg").read_bytes() == b"img"
    assert res["verdict"] == "complete"



def _mark_fresh(fn):
    """Фейк hash_file: имитирует обход кэша (заполняет fresh_out)."""
    def fake(path, **kw):
        fo = kw.pop("fresh_out", None)
        if fo is not None:
            fo.append(True)
        return fn(path, **kw)
    return fake

# ---------------------------------------------------------------------------
# Ревью, круг 14
# ---------------------------------------------------------------------------

def test_untrusted_unverified_dst_is_foreign(tmp_path):
    """unverified+dst в журнале без метки — цель чужая, её не затираем."""
    src, dst = tmp_path / "card", tmp_path / "out"
    src.mkdir(); dst.mkdir()
    (src / "a").write_bytes(b"newcard")
    (dst / "a").write_bytes(b"oldcopy")
    save_journal(dst / "j.json",
                 {"a": {"status": "unverified", "size": 7, "dst": "a"}},
                 meta={})
    res = run_rescue(src, dst, dst / "j.json", mark="")
    assert (dst / "a").read_bytes() == b"oldcopy"
    assert (dst / "a.rescue1").read_bytes() == b"newcard"
    assert res["verdict"] == "complete"


def test_unbound_journal_does_not_trust_copied(tmp_path):
    """Журнал без метки + новая метка: «copied» перепроверяем, чужой
    файл на месте цели не затираем."""
    src, dst = tmp_path / "card", tmp_path / "out"
    src.mkdir(); dst.mkdir()
    (src / "a").write_bytes(b"cardB!")
    (dst / "a").write_bytes(b"cardA!")
    save_journal(dst / "j.json",
                 {"a": {"status": "copied", "size": 6, "dst": "a"}},
                 meta={})
    res = run_rescue(src, dst, dst / "j.json", mark="mark-b")
    assert (dst / "a").read_bytes() == b"cardA!"
    assert (dst / "a.rescue1").read_bytes() == b"cardB!"


def test_foreign_json_dict_not_clobbered(tmp_path):
    """JSON-объект без нашей схемы журнала — не затираем."""
    src, dst = tmp_path / "card", tmp_path / "out"
    src.mkdir(); dst.mkdir()
    (src / "a").write_bytes(b"x")
    foreign = dst / "rescue-journal.json"
    foreign.write_text('{"files": {}, "user_note": "keep me"}',
                       encoding="utf-8")
    res = run_rescue(src, dst, foreign, mark="")
    assert "keep me" in foreign.read_text(encoding="utf-8")
    assert res["journal_path"] != str(foreign)


def test_verify_without_uncached_stays_unverified(tmp_path, monkeypatch):
    """Ни O_DIRECT, ни fadvise — независимое чтение не гарантировано:
    «copied» по кэшу не объявляем."""
    import core.card_rescue as cr
    src, dst = tmp_path / "card", tmp_path / "out"
    src.mkdir(); dst.mkdir()
    (src / "a").write_bytes(b"payload")
    monkeypatch.delattr(os, "O_DIRECT", raising=False)
    monkeypatch.setattr(os, "posix_fadvise", None)
    res = run_rescue(src, dst, dst / "j.json", mark="")
    assert res["journal"]["a"]["status"] == "unverified"
    assert res["verdict"] == "partial"


def test_resume_skips_done_partitions(qapp, tmp_path):
    """Перетык: завершённые разделы не копируем заново, очередь —
    по номерам разделов, а не по индексу."""
    from ui.wizards.card_rescue_wizard import CardRescueWizard
    w, calls, mstate = _prep_wizard(
        qapp, tmp_path, parts=("/dev/sdc1", "/dev/sdc2", "/dev/sdc3"))
    run = w._run_step
    run._roots = [("/dev/sdc1", "/m1"), ("/dev/sdc2", "/m2"),
                  ("/dev/sdc3", "/m3")]
    run._multipart = True
    run._all_nums = {"1", "2", "3"}
    run._done_nums = {"1"}                    # раздел 1 уже спасён
    run._src_idx = 1
    run._dst = str(tmp_path / "dst")
    (tmp_path / "dst").mkdir()
    run._p["popen"] = _fake_popen({"result": "complete",
                                  "paused": False})
    _ro_for(run)
    run._resume_done({"kind": "ok", "dev": "/dev/sdd",
                      "roots": [("/dev/sdd2", "/m2"),
                                ("/dev/sdd3", "/m3")]})
    assert [p for p, _ in run._roots] == ["/dev/sdd2", "/dev/sdd3"]
    assert run._src_idx == 0
    _wait_start(run)
    assert run._worker._args[3] == "/m2"      # прерванный — первым
    w.deleteLater()


def test_busy_tracks_renamed_device(qapp, tmp_path):
    """После перетыка sdc→sdd гейт держит и новое имя устройства."""
    from ui.wizards.card_rescue_wizard import CardRescueWizard
    from ui.wizards import card_rescue_wizard as crw
    crw._busy_devices.clear()              # утечки из прошлых тестов
    w, calls, mstate = _prep_wizard(qapp, tmp_path)
    run = w._run_step
    run._roots = [("/dev/sdc1", "/m1")]
    run._dst = str(tmp_path / "dst")
    (tmp_path / "dst").mkdir()
    run._p["popen"] = _fake_popen({"result": "complete",
                                  "paused": False})
    assert CardRescueWizard.is_busy("/dev/sdc")
    assert not CardRescueWizard.is_busy("/dev/sdd")
    run._resume_done({"kind": "ok", "dev": "/dev/sdd",
                      "roots": [("/dev/sdd1", "/m1")]})
    assert CardRescueWizard.is_busy("/dev/sdd")
    w.finished.emit(0)
    assert not CardRescueWizard.is_busy("/dev/sdd")
    assert not CardRescueWizard.is_busy("/dev/sdc")
    w.deleteLater()


# ---------------------------------------------------------------------------
# Ревью, круг 15
# ---------------------------------------------------------------------------

def test_stalled_foreign_journal_untouched(qapp, tmp_path):
    """Сторож помечает hung в журнале — но не в чужом файле с тем же
    именем: его содержимое не затираем."""
    w, calls, mstate = _prep_wizard(qapp, tmp_path)
    run = w._run_step
    foreign = tmp_path / "dst" / "rescue-journal.json"
    foreign.parent.mkdir(parents=True)
    foreign.write_bytes(b"user data")
    run._journal = str(foreign)
    run._hangs_before = {}
    run._on_stalled("a")
    assert foreign.read_bytes() == b"user data"
    w.deleteLater()


def test_journal_named_signal_updates_path(qapp, tmp_path):
    """Процесс объявляет реальный путь журнала — мастер берёт его,
    а не имя по умолчанию."""
    w, calls, mstate = _prep_wizard(qapp, tmp_path)
    run = w._run_step
    run._roots = [("/dev/sdc1", "/m1")]
    run._dst = str(tmp_path / "dst")
    (tmp_path / "dst").mkdir()
    alt = str(tmp_path / "dst" / "rescue-journal-1.json")
    run._p["popen"] = _fake_popen([
        {"journal": alt},
        {"result": "complete", "paused": False, "journal": alt}])
    _ro_for(run)
    run._start_worker()
    _wait_start(run)
    assert _pump(lambda: run._journal == alt)
    assert _pump(lambda: bool(run.results))
    w.deleteLater()


# ---------------------------------------------------------------------------
# Ревью, круг 16
# ---------------------------------------------------------------------------

def test_empty_gone_src_is_pause_not_complete(tmp_path):
    """Пустая точка подключения при пропавшем ридере — пауза,
    а не «всё спасено»."""
    src, dst = tmp_path / "empty", tmp_path / "out"
    src.mkdir(); dst.mkdir()
    res = run_rescue(src, dst, dst / "j.json",
                     is_gone=lambda: True)
    assert res["paused"] is True
    assert res["verdict"] == "hung"


def test_gone_before_final_verdict_is_pause(tmp_path):
    """Ридер пропал после копии — итог не «complete»."""
    src, dst = tmp_path / "card", tmp_path / "out"
    src.mkdir(); dst.mkdir()
    (src / "a").write_bytes(b"x")
    gone = {"v": False}

    def fake_verify(*a, **k):
        gone["v"] = True
        return (True, "h", "h")

    import core.card_rescue as cr
    monkey = cr.verify_copy
    cr.verify_copy = fake_verify
    try:
        res = run_rescue(src, dst, dst / "j.json",
                         is_gone=lambda: gone["v"])
    finally:
        cr.verify_copy = monkey
    assert res["paused"] is True
    assert res["verdict"] == "hung"


def test_untrusted_terminal_statuses_recopy(tmp_path):
    """damaged/failed/дважды hung в недоверенном журнале — файл новой
    карты спасаем (под запасным именем, чужую цель не трогаем)."""
    src, dst = tmp_path / "card", tmp_path / "out"
    src.mkdir(); dst.mkdir()
    (src / "a").write_bytes(b"new")
    (dst / "a").write_bytes(b"old")
    for st, extra in (("damaged", {}), ("failed", {}),
                      ("hung", {"hangs": 2})):
        save_journal(dst / "j.json",
                     {"a": {"status": st, "size": 3, "dst": "a",
                            **extra}}, meta={})
        res = run_rescue(src, dst, dst / "j.json", mark="")
        assert (dst / "a").read_bytes() == b"old", st
        assert (dst / "a.rescue1").read_bytes() == b"new", st
        (dst / "a.rescue1").unlink()


def test_odirect_readv_fails_fadvise_gone_unverified(tmp_path, monkeypatch):
    """O_DIRECT-чтение (readv) упало, fadvise недоступен — файл
    остаётся «не досверенным», а не «copied по кэшу»."""
    src, dst = tmp_path / "card", tmp_path / "out"
    src.mkdir(); dst.mkdir()
    (src / "a").write_bytes(b"data")
    monkeypatch.setattr(
        os, "readv",
        lambda *a, **k: (_ for _ in ()).throw(OSError(22, "EINVAL")))
    monkeypatch.setattr(os, "posix_fadvise", None)
    res = run_rescue(src, dst, dst / "j.json")
    assert res["journal"]["a"]["status"] == "unverified"
    assert res["verdict"] == "partial"


def test_pick_dst_rejects_other_partition_of_card(qapp, tmp_path):
    """Назначение на ДРУГОМ разделе той же карты — отклоняем, иначе
    спасение пишет на саму карту."""
    w, calls, mstate = _prep_wizard(
        qapp, tmp_path, parts=("/dev/sdc1", "/dev/sdc2"))
    prep = w._prep_step
    prep.src_roots = [("/dev/sdc1", "/m1")]
    prep._p["block_of"] = lambda p: "/dev/sdc2"  # не наш src-раздел
    prep._p["pick_dir"] = lambda w: str(tmp_path / "dst")
    (tmp_path / "dst").mkdir()
    prep._pick_dst()
    assert prep.dst_root is None
    assert "на той же карте" in prep._dst_lbl.text()
    w.deleteLater()


def test_resume_lost_mark_goes_unknown(qapp, tmp_path):
    """Устройство найдено по метке, но метка перестала читаться —
    идём веткой «карта не опознана», а не доверенным ok."""
    w, calls, mstate = _prep_wizard(qapp, tmp_path)
    run = w._run_step
    run._expected_mark = "MARK1"
    run._device = "/dev/sdc"
    run._p["find_device"] = lambda m: "/dev/sdd"
    run._p["media_mark"] = lambda d: ""        # метка пропала
    res = run._do_resume()
    assert res["kind"] == "unknown"
    w.deleteLater()


# ---------------------------------------------------------------------------
# Ревью, круг 17
# ---------------------------------------------------------------------------

def test_concurrent_rescue_same_dst_is_busy(tmp_path):
    """Папка назначения держится под flock весь прогон: параллельное
    спасение с другой карты в ту же папку не перезапишет её файлы."""
    import fcntl
    src, dst = tmp_path / "card", tmp_path / "out"
    src.mkdir(); dst.mkdir()
    names = _tree(src, 2)
    lock = os.open(dst / ".diskmanager-rescue.lock",
                   os.O_CREAT | os.O_RDWR, 0o600)
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        res = run_rescue(src, dst, dst / "j.json")
        assert res["verdict"] == "busy"
        for n in names:
            assert not (dst / n).exists()        # чужие файлы не тронуты
    finally:
        fcntl.flock(lock, fcntl.LOCK_UN)
        os.close(lock)
    res2 = run_rescue(src, dst, dst / "j.json")  # после снятия — работает
    assert res2["verdict"] == "complete"


def test_scan_progress_feeds_watchdog(tmp_path):
    """Перечисление дерева отчитывается наружу — медленный листинг
    сторож не прибьёт."""
    src, dst = tmp_path / "card", tmp_path / "out"
    src.mkdir(); dst.mkdir()
    for d in range(3):
        (src / f"d{d}").mkdir()
    _tree(src, 3)
    seen = []
    res = run_rescue(src, dst, dst / "j.json", on_scan=seen.append)
    assert res["verdict"] == "complete"
    assert seen


def test_term_during_scan_is_pause(tmp_path, monkeypatch):
    """SIGTERM посреди перечисления — пауза с журналом, не падение."""
    import core.card_rescue as cr
    src, dst = tmp_path / "card", tmp_path / "out"
    src.mkdir(); dst.mkdir()
    _tree(src, 3)
    monkeypatch.setattr(cr, "_TERM_REQUESTED", True)
    res = run_rescue(src, dst, dst / "j.json")
    assert res["paused"] is True
    assert res["verdict"] == "hung"
    assert {p.name for p in dst.iterdir()} <= \
        {"j.json", ".diskmanager-rescue.lock"}


def test_pick_dst_rejects_mmc_other_partition(qapp, tmp_path):
    """mmcblk-нумерация: у носителя тоже есть цифры в имени —
    «mmcblk0» (карта) и «mmcblk0p2» (другой раздел) — один носитель."""
    w, calls, mstate = _prep_wizard(
        qapp, tmp_path, device="/dev/mmcblk0",
        parts=("/dev/mmcblk0p1", "/dev/mmcblk0p2"))
    prep = w._prep_step
    prep.src_roots = [("/dev/mmcblk0p1", "/m1")]
    prep._p["block_of"] = lambda p: "/dev/mmcblk0p2"  # пропущенный раздел
    prep._p["pick_dir"] = lambda w: str(tmp_path / "dst")
    (tmp_path / "dst").mkdir()
    prep._pick_dst()
    assert prep.dst_root is None
    assert "на той же карте" in prep._dst_lbl.text()
    w.deleteLater()


def test_worker_scan_event_updates_label(qapp, tmp_path):
    """Строка {"scan": n} из процесса — «ищу файлы» в метке, и любая
    строка сбрасывает сторож (медленный обход не прибьёт процесс)."""
    w, calls, mstate = _prep_wizard(qapp, tmp_path)
    run = w._run_step
    run._roots = [("/dev/sdc1", "/m1")]
    run._dst = str(tmp_path / "dst")
    (tmp_path / "dst").mkdir()
    run._p["popen"] = _fake_popen([
        {"scan": 42},
        {"result": "complete", "paused": False}])
    _ro_for(run)
    # scan-событие может прийти раньше, чем появится _worker: ловим
    # его обёрткой обработчика, а не поздним connect.
    seen = []
    orig_scan = run._on_scan
    run._on_scan = lambda n: (seen.append(n), orig_scan(n))
    run._start_worker()
    _wait_start(run)
    assert _pump(lambda: seen == [42])
    run._on_scan(7)
    assert "Ищу файлы" in run._lbl.text()
    assert _pump(lambda: bool(run.results))
    w.deleteLater()


def test_copied_revalidated_by_hash_on_resume(tmp_path):
    """copied по размеру ≠ доверие: подмена тем же размером раскатывает
    запись на досверку и перекопирование — «всё спасено» по битой
    копии перед форматом карты показывать нельзя."""
    src, dst = tmp_path / "card", tmp_path / "out"
    src.mkdir(); dst.mkdir()
    (src / "a").write_bytes(b"good")
    res = run_rescue(src, dst, dst / "j.json", mark="M")
    assert res["verdict"] == "complete"
    (dst / "a").write_bytes(b"BAD!")             # та же длина, мусор
    res = run_rescue(src, dst, dst / "j.json", mark="M")
    assert res["verdict"] == "complete"
    # Одноразмерная подмена — чужой файл: его не затираем, годная
    # копия уходит под запасным именем (спасённое не теряем).
    assert (dst / "a").read_bytes() == b"BAD!"
    assert (dst / "a.rescue1").read_bytes() == b"good"


def test_scan_ticks_inside_large_dir(tmp_path):
    """on_scan зовётся и внутри lstat-петли: один большой каталог
    на медленной карте не должен сжечь сторож (наружу — с троттлингом,
    но пауза/heartbeat проверяются на каждый файл)."""
    src = tmp_path / "card"
    src.mkdir()
    _tree(src, 20)
    calls = []
    files, ok = list_files(src, on_scan=calls.append)
    assert ok and len(files) == 20
    assert len(calls) >= 20            # по файлу, а не раз на каталог


def test_interrupted_part_is_reclaimed(tmp_path):
    """Оборванная копия оставляет `.part`; записанный в журнале temp
    переиспользуем (по dev+ino с записанными), а не плодим `.part1`
    гигабайтами мусора."""
    src, dst = tmp_path / "card", tmp_path / "out"
    src.mkdir(); dst.mkdir()
    (src / "v.CR2").write_bytes(b"x" * 16)
    j = dst / "j.json"
    (dst / "v.CR2.part").write_bytes(b"leftover-temp-aaa")
    st = (dst / "v.CR2.part").stat()
    save_journal(j, {"v.CR2": {"status": "hung", "hangs": 1, "size": 0,
                               "part": "v.CR2.part",
                               "part_ino": st.st_ino,
                               "part_dev": st.st_dev}},
                 meta={"mark": "M"})
    res = run_rescue(src, dst, j, mark="M")
    assert res["verdict"] == "complete"
    assert (dst / "v.CR2").read_bytes() == b"x" * 16
    assert not list(dst.glob("*.part*"))


def test_foreign_part_not_reclaimed(tmp_path):
    """Чужой `.part` без записи в журнале — не трогаем: копия пишется
    под `.part1`, файл пользователя остаётся."""
    src, dst = tmp_path / "card", tmp_path / "out"
    src.mkdir(); dst.mkdir()
    (src / "v.CR2").write_bytes(b"x" * 16)
    j = dst / "j.json"
    save_journal(j, {"v.CR2": {"status": "hung", "hangs": 1, "size": 0}},
                 meta={"mark": "M"})
    (dst / "v.CR2.part").write_bytes(b"leftover-temp-aaa")
    res = run_rescue(src, dst, j, mark="M")
    assert res["verdict"] == "complete"
    assert (dst / "v.CR2").read_bytes() == b"x" * 16
    assert (dst / "v.CR2.part").read_bytes() == b"leftover-temp-aaa"
    assert not (dst / "v.CR2.part1").exists()   # temp убран за собой


def test_recorded_part_is_actual_temp(tmp_path, monkeypatch):
    """«Владение» записывается именем РЕАЛЬНО созданного temp: чужой
    `v.part` занял имя → наш temp это `.part1`, и журнал должен
    говорить «v.CR2.part1», иначе продолжение удалит чужой файл."""
    import core.card_rescue as cr
    src, dst = tmp_path / "card", tmp_path / "out"
    src.mkdir(); dst.mkdir()
    (src / "v.CR2").write_bytes(b"x" * 16)
    (dst / "v.CR2.part").write_bytes(b"user file")      # чужой
    j = dst / "j.json"
    save_journal(j, {"v.CR2": {"status": "hung", "hangs": 1,
                               "size": 0}}, meta={"mark": "M"})

    def _boom(s, d, **kw):
        (d.parent / (d.name + ".part1")).write_bytes(b"half")
        raise cr._PauseRequested()

    monkeypatch.setattr(cr, "copy_one", _boom)
    res = run_rescue(src, dst, j, mark="M")
    assert res["journal"]["v.CR2"].get("part") == "v.CR2.part1"
    assert (dst / "v.CR2.part").read_bytes() == b"user file"


def test_resume_reclaims_only_recorded_part(tmp_path):
    """Продолжение забирает записанный `.part1` (свой temp) и не
    трогает чужой `v.part` рядом."""
    src, dst = tmp_path / "card", tmp_path / "out"
    src.mkdir(); dst.mkdir()
    (src / "v.CR2").write_bytes(b"x" * 16)
    j = dst / "j.json"
    (dst / "v.CR2.part").write_bytes(b"user file")
    (dst / "v.CR2.part1").write_bytes(b"our-leftover")
    st = (dst / "v.CR2.part1").stat()
    save_journal(j, {"v.CR2": {"status": "hung", "hangs": 1, "size": 0,
                               "part": "v.CR2.part1",
                               "part_ino": st.st_ino,
                               "part_dev": st.st_dev}},
                 meta={"mark": "M"})
    res = run_rescue(src, dst, j, mark="M")
    assert res["verdict"] == "complete"
    assert (dst / "v.CR2").read_bytes() == b"x" * 16
    assert (dst / "v.CR2.part").read_bytes() == b"user file"
    assert not (dst / "v.CR2.part1").exists()     # свой temp переиспользован


def test_revalidation_emits_ticks(tmp_path):
    """Ревалидация «copied» при резюме хэширует копии — heartbeat
    обязан идти, иначе длинная проверка здоровых файлов сожжёт
    сторож."""
    src, dst = tmp_path / "card", tmp_path / "out"
    src.mkdir(); dst.mkdir()
    _tree(src, 3)
    res = run_rescue(src, dst, dst / "j.json", mark="M")
    assert res["verdict"] == "complete"
    ticks = []
    res = run_rescue(src, dst, dst / "j.json", mark="M",
                     on_tick=ticks.append)
    assert res["verdict"] == "complete"
    assert ticks                       # тики были и на ревалидации


def test_part_ownership_persisted_before_copy(tmp_path, monkeypatch):
    """Запись «наш temp» должна лежать в журнале НА ДИСКЕ до начала
    записи данных — SIGKILL посреди копии иначе оставит `.part`
    сиротой, и продолжение наплодит `.partN` мусора."""
    import core.card_rescue as cr
    src, dst = tmp_path / "card", tmp_path / "out"
    src.mkdir(); dst.mkdir()
    (src / "v.CR2").write_bytes(b"x" * 16)
    j = dst / "j.json"
    seen = {}

    def _boom(s, d, **kw):
        files, _m = cr.load_journal(cr.resolve_journal_path(j))
        seen["entry"] = files.get("v.CR2", {}).copy()
        raise cr._PauseRequested()

    monkeypatch.setattr(cr, "copy_one", _boom)
    res = run_rescue(src, dst, j, mark="M")
    assert res["paused"] is True
    # На момент входа в копию журнал УЖЕ знает и dst, и имя temp.
    assert seen["entry"].get("dst") == "v.CR2"
    assert seen["entry"].get("part") == "v.CR2.part"


def _burst_then_stall_popen(msgs):
    """Живой pipe: пачка сообщений разом, затем тишина (зависание)."""
    def _popen(args, stdout=None, stderr=None, text=None, cwd=None):
        r, w = os.pipe()
        os.write(w, "".join(
            json.dumps(m) + "\n" for m in msgs).encode())
        from types import SimpleNamespace
        p = SimpleNamespace()
        p.stdout = os.fdopen(r)
        p._w = w                              # писатель жив — «висим»
        p._dead = False
        p.poll = lambda: 0 if p._dead else None
        p.terminate = lambda: setattr(p, "_dead", True)
        p.kill = lambda: setattr(p, "_dead", True)
        p.wait = lambda timeout=None: 0
        return p
    return _popen


def test_stall_reports_real_file_not_buffered_prev(qapp, tmp_path,
                                                   monkeypatch):
    """Пачка строк в pipe → readahead прячет «working b» от сторожа:
    зависать должен b, а не a (иначе счётчик зависаний и защита
    чужих файлов идут по неверному имени)."""
    import ui.wizards.card_rescue_wizard as cw
    monkeypatch.setattr(cw, "_STALL_S", 0.8)
    w, calls, mstate = _prep_wizard(qapp, tmp_path)
    run = w._run_step
    run._roots = [("/dev/sdc1", "/m1")]
    run._dst = str(tmp_path / "dst")
    (tmp_path / "dst").mkdir()
    run._p["popen"] = _burst_then_stall_popen([
        {"working": "a.CR2"},
        {"file": "a.CR2", "status": "unverified"},
        {"working": "b.CR2"},
    ])
    stalled = []
    _ro_for(run)
    run._start_worker()
    _wait_start(run)
    run._worker.stalled.connect(stalled.append)
    assert _pump(lambda: stalled, timeout=10)
    assert stalled == ["b.CR2"]               # завис b, не a
    w.deleteLater()


def test_dead_process_without_result_emits_done(qapp, tmp_path):
    """Процесс умер с усечённым выводом (строка без «result»): воркер
    обязан завершиться done-паузой, а не крутить poll() по POLLHUP."""
    w, calls, mstate = _prep_wizard(qapp, tmp_path)
    run = w._run_step
    run._roots = [("/dev/sdc1", "/m1")]
    run._dst = str(tmp_path / "dst")
    (tmp_path / "dst").mkdir()
    run._p["popen"] = _fake_popen([{"working": "a.CR2"}])
    _ro_for(run)
    run._start_worker()
    _wait_start(run)
    assert _pump(lambda: bool(run.results) or run._paused, timeout=8)
    w.deleteLater()


def test_swap_mount_mid_run_pauses(tmp_path, monkeypatch, capsys):
    """Карту подменили на той же точке: идентичность точки (устройство
    + diskseq) сменилась → пауза, файлы разных карт не мешаем."""
    import core.card_rescue as cr
    src, dst = tmp_path / "card", tmp_path / "out"
    src.mkdir(); dst.mkdir()
    _tree(src, 5)
    seq = iter(["/dev/sdd1"] * 3 + ["/dev/sde1"])
    monkeypatch.setattr(cr, "_mount_src",
                        lambda root: next(seq, "/dev/sde1"))
    monkeypatch.setattr(cr, "_diskseq", lambda dev: "7")
    assert cr.main([str(src), str(dst)]) == 0
    out = capsys.readouterr().out.strip().splitlines()
    res = json.loads(out[-1])
    assert res["result"] == "hung" and res["paused"] is True


def test_result_arriving_after_exit_not_lost(qapp, tmp_path):
    """Итог лёг в трубу после гибели процесса: дочитываем до EOF,
    а не отдаём ложное «hung»."""
    def _popen(args, stdout=None, stderr=None, text=None, cwd=None):
        r, wfd = os.pipe()
        os.write(wfd, json.dumps({"working": "a.CR2"}).encode() + b"\n")
        from types import SimpleNamespace
        import threading, time as _t
        p = SimpleNamespace()
        p.stdout = os.fdopen(r)
        p.poll = lambda: 0                        # процесс уже мёртв
        p.terminate = p.kill = lambda: None
        p.wait = lambda timeout=None: 0

        def _late():
            _t.sleep(0.2)
            try:
                os.write(wfd, json.dumps(
                    {"result": "complete", "paused": False}).encode()
                    + b"\n")
            finally:
                os.close(wfd)
        threading.Thread(target=_late, daemon=True).start()
        return p

    w, calls, mstate = _prep_wizard(qapp, tmp_path)
    run = w._run_step
    run._roots = [("/dev/sdc1", "/m1")]
    run._dst = str(tmp_path / "dst")
    (tmp_path / "dst").mkdir()
    run._p["popen"] = _popen
    _ro_for(run)
    run._start_worker()
    _wait_start(run)
    assert _pump(lambda: bool(run.results), timeout=8)
    assert run.results[0][1]["result"] == "complete"
    w.deleteLater()


def test_main_unmounted_src_is_gone(tmp_path, monkeypatch):
    """Источник не смонтирован уже на старте (карта отвалилась до
    захвата идентичности): пустая идентичность — не «та же», а «ушло»,
    иначе каждая проверка видела бы '' == '' и не ловила пропажу."""
    import core.card_rescue as cr
    src, dst = tmp_path / "s", tmp_path / "d"
    src.mkdir()
    monkeypatch.setattr(cr, "_mount_src", lambda root: "")
    monkeypatch.setattr(cr, "_diskseq", lambda dev: "")
    seen = {}

    def fake(src_root, dst_root, journal_path, mark="",
             is_gone=None, **kw):
        seen["is_gone"] = is_gone
        return {"verdict": "complete", "paused": False}

    monkeypatch.setattr(cr, "run_rescue", fake)
    cr.main([str(src), str(dst), "--journal", str(dst / "j.json")])
    assert seen["is_gone"]() is True


def test_mount_src_decodes_escaped_path(tmp_path, monkeypatch):
    """Пробел в точке подключения в /proc/mounts кодируется \\040 —
    без раскодировки идентичность всегда «пустая» и подмена карты
    не ловится."""
    import core.card_rescue as cr
    mounts = tmp_path / "mounts"
    mounts.write_text(
        "/dev/sdd1 /media/u/SD\\040CARD exfat rw 0 0\n"
        "/dev/sde1 /media/u/tab\\011x vfat rw 0 0\n",
        encoding="utf-8")
    real_open = open

    def fake_open(p, *a, **k):
        if p == "/proc/mounts":
            return real_open(str(mounts), *a, **k)
        return real_open(p, *a, **k)

    monkeypatch.setattr("builtins.open", fake_open)
    assert cr._mount_src("/media/u/SD CARD") == "/dev/sdd1"
    assert cr._mount_src("/media/u/tab\tx") == "/dev/sde1"
    assert cr._mount_src("/media/u/other") == ""


def test_orphan_unverifiable_saved_under_alt(tmp_path, monkeypatch):
    """«Сирота» совпала по размеру, но сверить нечем (нет O_DIRECT):
    чужой файл не усыновляем — байты карты пишем под «.rescueN»,
    чужой остаётся на месте."""
    import core.card_rescue as cr
    src, dst = tmp_path / "card", tmp_path / "out"
    src.mkdir(); dst.mkdir()
    (src / "f.CR2").write_bytes(b"CARD")
    (dst / "f.CR2").write_bytes(b"KEEP")          # чужой, тот же размер
    j = dst / "j.json"
    monkeypatch.setattr(
        cr, "verify_copy",
        lambda *a, **k: (None, None, None))       # сверить нечем
    res = cr.run_rescue(str(src), dst, j)
    assert (dst / "f.CR2").read_bytes() == b"KEEP"
    assert (dst / "f.rescue1.CR2").read_bytes() == b"CARD"
    journal = json.loads(j.read_text())
    ent = journal["files"]["f.CR2"]
    assert ent["status"] == "unverified"
    assert ent["dst"] == "f.rescue1.CR2"
    assert res["verdict"] != "complete"


def test_foreign_unverifiable_saved_under_alt(tmp_path, monkeypatch):
    """Недоверенный журнал (без метки) + сверить нечем: записанная
    цель — чужой файл, его не усыновляем; байты карты пишем под
    запасным именем."""
    import core.card_rescue as cr
    src, dst = tmp_path / "card", tmp_path / "out"
    src.mkdir(); dst.mkdir()
    (src / "f.CR2").write_bytes(b"CARD")
    (dst / "f.CR2").write_bytes(b"KEEP")            # чужая цель журнала
    j = dst / "j.json"
    cr.save_journal(j, {"f.CR2": {"status": "unverified",
                                 "size": 4, "dst": "f.CR2"}})
    monkeypatch.setattr(
        cr, "verify_copy",
        lambda *a, **k: (None, None, None))          # сверить нечем
    res = cr.run_rescue(str(src), dst, j)            # mark="" → чужой
    assert (dst / "f.CR2").read_bytes() == b"KEEP"
    assert (dst / "f.rescue1.CR2").read_bytes() == b"CARD"
    ent = json.loads(j.read_text())["files"]["f.CR2"]
    assert ent["status"] == "unverified"
    assert ent["dst"] == "f.rescue1.CR2"
    assert res["verdict"] != "complete"


def test_journal_announced_recaptures_hangs(qapp, tmp_path):
    """Имя журнала по умолчанию занято чужим файлом — процесс пишет
    в альтернативный; база hangs переснимается с РЕАЛЬНОГО пути,
    иначе каждый запуск считал бы зависы с нуля и лимит «два зависа
    → образ» никогда не наступал."""
    w, calls, mstate = _prep_wizard(qapp, tmp_path)
    run = w._run_step
    dst = tmp_path / "dst"
    dst.mkdir()
    run._journal = str(dst / "rescue-journal.json")
    (dst / "rescue-journal.json").write_text("{}")   # чужой файл
    alt = dst / "rescue-journal-1.json"
    save_journal(alt, {"a.jpg": {"status": "hung", "hangs": 1}},
                 meta={"mark": "M"})
    run._capture_hangs_base()                        # как _start_worker
    assert run._hangs_before == {}                   # чужое — не журнал
    run._journal_announced(str(alt))
    assert run._hangs_before == {"a.jpg": 1}
    run._on_stalled("a.jpg")
    files, _m = load_journal(alt)
    assert files["a.jpg"]["hangs"] == 2
    w.deleteLater()


def test_orphan_unreadable_dst_saved_under_alt(tmp_path, monkeypatch):
    """«Сирота» совпала по размеру, но при сверке не читается: до
    подтверждения содержимого она не наша — на месте не затираем,
    копию пишем под запасным именем."""
    import core.card_rescue as cr
    src, dst = tmp_path / "card", tmp_path / "out"
    src.mkdir(); dst.mkdir()
    (src / "f.CR2").write_bytes(b"CARD")
    (dst / "f.CR2").write_bytes(b"KEEP")          # сирота/чужой
    j = dst / "j.json"
    monkeypatch.setattr(
        cr, "verify_copy",
        lambda *a, **k: (False, "src", None))      # dst не читается
    res = cr.run_rescue(str(src), dst, j)
    assert (dst / "f.CR2").read_bytes() == b"KEEP"
    assert (dst / "f.rescue1.CR2").read_bytes() == b"CARD"


def test_enospc_report_counts_unsaved(tmp_path, monkeypatch):
    """ENOSPC на первом файле: отчёт считает несохранёнными и его,
    и все необработанные — журнал знает весь список с карты."""
    import core.card_rescue as cr
    import errno
    src, dst = tmp_path / "card", tmp_path / "out"
    src.mkdir(); dst.mkdir()
    _tree(src, 3)

    def boom(*a, **k):
        raise OSError(errno.ENOSPC, "no space")
    monkeypatch.setattr(cr, "copy_one", boom)
    res = cr.run_rescue(str(src), dst, dst / "j.json")
    assert res["verdict"] == "no_space"
    pend = [n for n, e in res["journal"].items()
            if e.get("status") == "pending"]
    assert len(pend) == 3


def test_load_journal_merges_claims(tmp_path):
    """Append-only claims (владение .part до записи данных) сливаются
    в журнал при чтении и очищаются при полном сбросе."""
    import core.card_rescue as cr
    j = tmp_path / "j.json"
    cr.save_journal(j, {"f": {"status": "unverified", "size": 4,
                              "dst": "f.CR2"}})
    claims = tmp_path / "j.json.claims"
    claims.write_text(json.dumps(
        {"n": "g", "d": "g.CR2", "p": "g.CR2.part1"}) + "\n",
        encoding="utf-8")
    files, _meta = cr.load_journal(j)
    assert files["g"]["dst"] == "g.CR2"
    assert files["g"]["part"] == "g.CR2.part1"
    files["g"]["status"] = "copied"
    cr.save_journal(j, files)
    assert not claims.exists()


def test_copy_no_full_flush_per_file(tmp_path, monkeypatch):
    """Владение temp уходит в append-only claims, а не в полный сброс
    журнала на каждый файл — иначе карта с тысячами файлов давала бы
    O(N²) записей."""
    import core.card_rescue as cr
    src, dst = tmp_path / "card", tmp_path / "out"
    src.mkdir(); dst.mkdir()
    _tree(src, 30)
    calls = []
    real = cr.save_journal

    def spy(p, files, meta=None):
        calls.append(1)
        return real(p, files, meta)
    monkeypatch.setattr(cr, "save_journal", spy)
    cr.run_rescue(str(src), dst, dst / "j.json")
    assert len(calls) < 20          # троттлинг + финальный сброс


def test_reject_keeps_busy_until_worker_done(qapp, tmp_path):
    """Отмена во время блокирующей подготовки: мастер прячется, но имя
    устройства остаётся занятым до конца потока — иначе второе
    спасение стартовало бы на ещё монтируемой карте."""
    import threading
    from ui.wizards.card_rescue_wizard import CardRescueWizard, CallWorker
    w, calls, mstate = _prep_wizard(qapp, tmp_path)
    started = threading.Event()
    release = threading.Event()

    def _work():
        started.set()
        release.wait(15)
        return None

    prep_w = CallWorker(_work, parent=w)
    w._prep_step._worker = prep_w
    prep_w.start()
    assert started.wait(5)
    w.reject()
    assert CardRescueWizard.is_busy("/dev/sdc")
    release.set()
    assert _pump(lambda: not CardRescueWizard.is_busy("/dev/sdc"),
                 timeout=10)
    w.deleteLater()


def test_hash_fallback_after_partial_direct(tmp_path, monkeypatch):
    """O_DIRECT прочёл кусок и сломался: буферный фолбэк считает хэш
    всего файла, а не «кусок + файл»."""
    import core.card_rescue as cr
    import hashlib
    f = tmp_path / "f"
    data = b"abc" * 100
    f.write_bytes(data)

    def partial(path, h, on_chunk):
        h.update(b"partial-prefix")
        return False
    monkeypatch.setattr(cr, "_hash_direct", partial)
    assert cr.hash_file(f, direct=True) == \
        hashlib.sha256(data).hexdigest()


def test_dirname_conflict_is_retryable(tmp_path):
    """Файл «DCIM» в назначении на месте каталога «DCIM/» с карты:
    файлы — pending (повторим после устранения конфликта), а не
    навсегда failed; чужой файл не трогаем."""
    import core.card_rescue as cr
    src, dst = tmp_path / "s", tmp_path / "d"
    (src / "DCIM").mkdir(parents=True)
    dst.mkdir()
    (src / "DCIM" / "a.jpg").write_bytes(b"1")
    (dst / "DCIM").write_bytes(b"foreign")      # файл на месте каталога
    res = cr.run_rescue(str(src), dst, dst / "j.json")
    ent = res["journal"]["DCIM/a.jpg"]
    assert ent["status"] == "pending"
    assert res["verdict"] == "partial"
    assert (dst / "DCIM").read_bytes() == b"foreign"


def test_claims_foreign_sidecar_preserved(tmp_path):
    """Чужой файл «<журнал>.claims» в папке назначения не удаляется и
    не используется как сайдкар — резолвим другое имя журнала."""
    import core.card_rescue as cr
    (tmp_path / "rescue-journal.json.claims").write_text("NOT JSON\n")
    p = cr.resolve_journal_path(tmp_path / "rescue-journal.json")
    assert p.name != "rescue-journal.json"
    # Даже если журнал всё же пишут под базовым именем — чужой
    # сайдкар не трогаем.
    cr.save_journal(tmp_path / "rescue-journal.json",
                    {"a": {"status": "pending"}})
    assert (tmp_path /
            "rescue-journal.json.claims").read_text() == "NOT JSON\n"


def test_card_file_named_claims_goes_alt(tmp_path):
    """Файл карты, совпадающий по имени с claims-сайдкаром журнала,
    уходит под «.rescueN» — наш append не испортит спасённую копию."""
    import core.card_rescue as cr
    src, dst = tmp_path / "s", tmp_path / "d"
    src.mkdir(); dst.mkdir()
    (src / "j.json.claims").write_bytes(b"DATA")
    j = dst / "j.json"
    cr.run_rescue(str(src), dst, j)
    rescued = dst / "j.json.rescue1.claims"
    assert rescued.exists() and rescued.read_bytes() == b"DATA"
    side = dst / "j.json.claims"
    if side.exists():                       # сайдкар — только наши строки
        for line in side.read_text().splitlines():
            c = json.loads(line)
            assert isinstance(c.get("n"), str)


def test_unmarked_run_keeps_journal_untrusted(tmp_path):
    """Прогон с неопознанной картой (mark="") снимает привязку журнала
    к прошлой карте: иначе вернувшаяся A доверила бы записям B —
    файл B затёрся бы копией A."""
    import core.card_rescue as cr
    srcA, srcB, dst = tmp_path / "a", tmp_path / "b", tmp_path / "d"
    for p in (srcA, srcB, dst):
        p.mkdir()
    (srcA / "f").write_bytes(b"AAAA")
    (srcB / "f").write_bytes(b"BBBB")
    j = dst / "j.json"
    # Прогон A оборвался до первой копии — журнал привязан к A.
    cr.save_journal(j, {}, meta={"mark": "A"})
    # Продолжение с неопознанной картой B (метка не читается).
    cr.run_rescue(str(srcB), dst, j, mark="")
    assert (dst / "f").read_bytes() == b"BBBB"
    # Возврат карты A: записи B доверию не подлежат — байты A ложатся
    # под запасным именем, файл B остаётся на месте.
    cr.run_rescue(str(srcA), dst, j, mark="A")
    assert (dst / "f").read_bytes() == b"BBBB"
    saved = {p.read_bytes() for p in dst.iterdir() if p.is_file()}
    assert b"AAAA" in saved


def test_dst_io_error_is_retryable(tmp_path, monkeypatch):
    """Сбой записи назначения (fsync EIO) — временный: файл pending,
    следующий прогон докопирует, а не «failed → снимай образ»."""
    import core.card_rescue as cr
    import errno
    src, dst = tmp_path / "s", tmp_path / "d"
    src.mkdir(); dst.mkdir()
    (src / "f").write_bytes(b"DATA")
    j = dst / "j.json"
    real_fsync = os.fsync
    state = {"fail": True}

    def flaky(fd):
        if state["fail"]:
            raise OSError(errno.EIO, "io error")
        return real_fsync(fd)
    monkeypatch.setattr(os, "fsync", flaky)
    res = cr.run_rescue(str(src), dst, j)
    assert res["journal"]["f"]["status"] == "pending"
    state["fail"] = False
    res2 = cr.run_rescue(str(src), dst, j)
    assert (dst / "f").read_bytes() == b"DATA"
    assert res2["journal"]["f"]["status"] == "copied"


def test_resume_part_not_over_rescued_file(tmp_path):
    """На карте файлы «a» и «a.part»: обрыв оставляет claim
    «a → a.part», но «a.part» — финальная цель другого файла.
    Продолжение не должно удалить спасённую копию как «свой temp»."""
    import core.card_rescue as cr
    src, dst = tmp_path / "s", tmp_path / "d"
    src.mkdir(); dst.mkdir()
    (src / "a").write_bytes(b"AAAAAAAA")
    (src / "a.part").write_bytes(b"PART")
    j = dst / "j.json"
    cr.save_journal(j, {
        "a": {"status": "pending", "dst": "a", "part": "a.part"},
        "a.part": {"status": "copied", "size": 4, "dst": "a.part"}},
        meta={"mark": "M"})
    (dst / "a").write_bytes(b"AAAAAAAA")
    (dst / "a.part").write_bytes(b"PART")        # уже спасён
    cr.run_rescue(str(src), dst, j, mark="M")
    assert (dst / "a.part").read_bytes() == b"PART"
    assert (dst / "a").read_bytes() == b"AAAAAAAA"


def test_recovery_hash_feeds_watchdog(tmp_path, monkeypatch):
    """Повторное хэширование копии при восстановлении — с heartbeat:
    большой файл не должен выглядеть зависшим для сторожа."""
    import core.card_rescue as cr
    import hashlib
    src, dst = tmp_path / "s", tmp_path / "d"
    src.mkdir(); dst.mkdir()
    (src / "f").write_bytes(b"DATA")
    j = dst / "j.json"
    seen = []
    real_hf = cr.hash_file

    def spy(p, *a, **k):
        seen.append(k.get("on_chunk"))
        return real_hf(p, *a, **k)
    monkeypatch.setattr(cr, "hash_file", spy)
    # Ветка «копия не читается»: verify даёт dst_hash None.
    monkeypatch.setattr(cr, "verify_copy",
                        lambda *a, **k: (False, "s", None))
    cr.save_journal(j, {"f": {"status": "unverified", "size": 4}},
                    meta={"mark": "M"})
    cr.run_rescue(str(src), dst, j, mark="M")
    assert seen and all(seen)

    # Ветка «переписать порченую копию»: третье чтение совпадает
    # с суммой источника, но не с записанной копией.
    seen.clear()
    h_src = hashlib.sha256(b"DATA").hexdigest()
    monkeypatch.setattr(cr, "verify_copy",
                        lambda *a, **k: (False, h_src, "WRONG"))
    cr.save_journal(j, {"f": {"status": "unverified", "size": 4}},
                    meta={"mark": "M"})
    cr.run_rescue(str(src), dst, j, mark="M")
    assert seen and all(seen)


def test_whole_device_card_keeps_identity(tmp_path):
    """Карта без таблицы разделов (ФС на /dev/sdc) после перетыка как
    /dev/sdd — та же идентичность, не «пропавший раздел»."""
    from ui.wizards.card_rescue_wizard import _part_num
    assert _part_num("/dev/sdc") == _part_num("/dev/sdd")
    assert _part_num("/dev/sdc1") == _part_num("/dev/sdd1") == "1"


def test_multipart_symlinked_dir_rejected(qapp, tmp_path):
    """«partN» в назначении — симлинк наружу: воркер не стартует,
    за пределы папки ничего не пишем, назначение перевыбирается."""
    w, calls, mstate = _prep_wizard(
        qapp, tmp_path, parts=("/dev/sdc1", "/dev/sdc2"))
    run = w._run_step
    run._roots = [("/dev/sdc1", "/m1"), ("/dev/sdc2", "/m2")]
    run._multipart = True
    outside = tmp_path / "outside"
    outside.mkdir()
    dst = tmp_path / "dst"
    dst.mkdir()
    (dst / "part1").symlink_to(outside)
    run._dst = str(dst)
    _ro_for(run)
    run._start_worker()
    _wait_start(run)
    assert run._worker is None
    assert not list(outside.iterdir())
    assert run._paused
    assert w._index == 1                # назад к выбору назначения
    w.deleteLater()


def test_multipart_existing_file_dir_rejected(qapp, tmp_path):
    """Обычный файл «part1» в назначении: mkdir падает — показываем
    сообщение и отдаём на перевыбор, а не роняем Qt-колбэк."""
    w, calls, mstate = _prep_wizard(
        qapp, tmp_path, parts=("/dev/sdc1", "/dev/sdc2"))
    run = w._run_step
    run._roots = [("/dev/sdc1", "/m1"), ("/dev/sdc2", "/m2")]
    run._multipart = True
    dst = tmp_path / "dst"
    dst.mkdir()
    (dst / "part1").write_text("foreign")
    run._dst = str(dst)
    _ro_for(run)
    run._start_worker()                 # не должно кинуть наружу
    _wait_start(run)
    assert run._worker is None
    assert run._paused
    assert w._index == 1
    w.deleteLater()


def test_unknown_resume_finds_renamed_device(qapp, tmp_path):
    """Неопознанная карта после перетыка на другое имя: сканируем
    съёмные устройства, а не только старый путь."""
    from types import SimpleNamespace
    w, calls, mstate = _prep_wizard(qapp, tmp_path)
    run = w._run_step
    run._p["removables"] = lambda: ["/dev/sdc", "/dev/sdd"]
    run._p["list_parts"] = \
        lambda d: ["/dev/sdd1"] if d == "/dev/sdd" else []
    run._p["fstype_raw"] = lambda p: "vfat"
    run._p["is_ro"] = lambda p: True
    mp = SimpleNamespace(mountpoint="/media/new", device="/dev/sdd1",
                         options="ro")
    run._p["mounts"] = lambda p: [mp] if p == "/dev/sdd1" else []
    run._p["mounts_detail"] = run._p["mounts"]
    res = run._resume_unknown_roots()
    assert res["kind"] == "ok"
    assert res["dev"] == "/dev/sdd"
    assert res["roots"] == [("/dev/sdd1", "/media/new")]
    w.deleteLater()


def test_publish_collision_keeps_foreign(tmp_path, monkeypatch):
    """Чужой файл появился под именем цели между выбором имени и
    переименованием `.part`: публикация его не затирает — копия уходит
    под запасное имя, чужой файл остаётся целым."""
    import core.card_rescue as cr
    src = tmp_path / "card"
    dst = tmp_path / "out"
    src.mkdir()
    dst.mkdir()
    (src / "a.jpg").write_bytes(b"photo-bytes")
    state = {"done": False}

    def _race(b):
        if not state["done"] and Path(b) == dst / "a.jpg":
            (dst / "a.jpg").write_bytes(b"foreign")
            state["done"] = True

    real_link, real_replace = os.link, os.replace

    def racing_link(a, b):
        _race(b)
        return real_link(a, b)

    def racing_replace(a, b):
        _race(b)
        return real_replace(a, b)

    monkeypatch.setattr(cr.os, "link", racing_link)
    monkeypatch.setattr(cr.os, "replace", racing_replace)
    res = run_rescue(src, dst, dst / "j.json")
    assert res["verdict"] == "complete"
    assert (dst / "a.jpg").read_bytes() == b"foreign"
    alts = [p for p in dst.iterdir() if p.name.startswith("a.rescue")]
    assert alts and alts[0].read_bytes() == b"photo-bytes"


def test_changed_source_rescued_again(tmp_path):
    """Источник заменили после спасения (размер другой): старая копия
    не трогается, новая версия спасается рядом — не «complete» на
    устаревшем файле."""
    src = tmp_path / "card"
    dst = tmp_path / "out"
    src.mkdir()
    dst.mkdir()
    f = src / "IMG.JPG"
    f.write_bytes(b"first photo")
    j = dst / "j.json"
    first = run_rescue(src, dst, j, mark="SAME-CARD")
    assert first["verdict"] == "complete"
    f.write_bytes(b"a replacement photo with more bytes")
    second = run_rescue(src, dst, j, mark="SAME-CARD")
    assert (dst / "IMG.JPG").read_bytes() == b"first photo"
    bodies = [p.read_bytes() for p in dst.iterdir()
              if p.name != "j.json" and not p.name.endswith(".claims")]
    assert b"a replacement photo with more bytes" in bodies
    assert second["verdict"] == "complete"


def test_same_size_changed_source_rescued(tmp_path):
    """Источник заменили файлом ТОГО ЖЕ размера: по отпечатку mtime
    видно, что копия устарела — спасаем заново, старую не трогаем."""
    src = tmp_path / "card"
    dst = tmp_path / "out"
    src.mkdir()
    dst.mkdir()
    f = src / "IMG.JPG"
    f.write_bytes(b"first-photo!!")
    j = dst / "j.json"
    first = run_rescue(src, dst, j, mark="SAME-CARD")
    assert first["verdict"] == "complete"
    f.write_bytes(b"REPLACED-phot")
    st = f.stat()
    os.utime(f, (st.st_atime, st.st_mtime + 10))
    second = run_rescue(src, dst, j, mark="SAME-CARD")
    assert (dst / "IMG.JPG").read_bytes() == b"first-photo!!"
    bodies = [p.read_bytes() for p in dst.iterdir()
              if p.name != "j.json" and not p.name.endswith(".claims")]
    assert b"REPLACED-phot" in bodies


def test_pick_dst_usage_off_gui_thread(qapp, tmp_path, monkeypatch):
    """Свободное место спрашиваем не на GUI-потоке: statfs на зависшей
    карте иначе вешал бы окно без сторожа."""
    import shutil
    import threading
    w, calls, mstate = _prep_wizard(qapp, tmp_path)
    prep = w._prep_step
    prep.src_root = tmp_path / "card"
    prep.src_root.mkdir()
    dst = tmp_path / "dst"
    dst.mkdir()
    prep._p["pick_dir"] = lambda *a: str(dst)
    seen = {}
    nt = shutil.disk_usage("/")

    def fake_du(p):
        seen["t"] = threading.current_thread()
        return nt._make((300, 200, 100))

    monkeypatch.setattr(shutil, "disk_usage", fake_du)
    prep._pick_dst()
    assert prep.dst_root == dst
    prep._usage_worker.wait(5000)
    qapp.processEvents()
    assert seen["t"] is not threading.main_thread()
    assert "свободно" in prep._dst_lbl.text()
    w.deleteLater()


def test_multipart_conflict_reentry_starts(qapp, tmp_path):
    """Конфликт каталога на part2 после завершённого part1: воркер
    завершённого раздела не должен блокировать повторный вход —
    после перевыбора папки копирование продолжается."""
    w, calls, mstate = _prep_wizard(
        qapp, tmp_path, parts=("/dev/sdc1", "/dev/sdc2"))
    prep = w._prep_step
    run = w._run_step
    roots = [("/dev/sdc1", "/m1"), ("/dev/sdc2", "/m2")]
    prep.src_roots = roots
    run._roots = roots
    run._multipart = True
    run._src_idx = 1                     # part1 завершён
    run._expected_mark = "MARK"
    outside = tmp_path / "outside"
    outside.mkdir()
    dst = tmp_path / "dst"
    dst.mkdir()
    prep.dst_root = dst
    (dst / "part2").symlink_to(outside)
    run._dst = str(dst)
    run._worker = object()               # «завершённый» воркер part1
    _ro_for(run)
    run._start_worker()
    _wait_start(run)
    assert run._worker is None and w._index == 1
    # Перевыбрали папку и вернулись на шаг — копирование продолжает part2.
    dst2 = tmp_path / "dst2"
    dst2.mkdir()
    prep.dst_root = dst2
    run._p["popen"] = _fake_popen(
        {"result": "complete", "paused": False})
    _ro_for(run)
    run.on_enter()
    _wait_start(run)
    assert run._worker is not None
    w.deleteLater()


def _ro_for(run):
    """Провайдеры «всё подключено ro» для прямых вызовов _start_worker:
    перепроверка точки и флага ro перед стартом копии. Корни читаем
    при вызове провайдера — on_enter их ещё не выставил."""
    from types import SimpleNamespace
    run._p["mounts"] = lambda p: [
        SimpleNamespace(mountpoint=dict(run._roots).get(p, ""),
                        device=p)]
    run._p["mounts_detail"] = lambda p: [
        SimpleNamespace(mountpoint=dict(run._roots).get(p, ""),
                        device=p, options="ro")]
    run._p["is_ro"] = lambda p: True


def _wait_start(run):
    """Дождаться фоновой mount-проверки перед стартом воркера."""
    assert _pump(lambda: not getattr(run, "_starting", False))


def test_recheck_ro_before_copy(qapp, tmp_path):
    """Между подготовкой и копией карту перемонтировали на запись (или
    точку заняла другая карта): копию не начинаем — просим подготовить
    заново только для чтения."""
    w, calls, mstate = _prep_wizard(qapp, tmp_path)
    run = w._run_step
    run._roots = [("/dev/sdc1", "/m1")]
    run._multipart = False
    run._expected_mark = "M"
    dst = tmp_path / "dst"
    dst.mkdir()
    run._dst = str(dst)
    _ro_for(run)
    # desktop перемонтировал выбранную точку на запись
    from types import SimpleNamespace
    run._p["mounts_detail"] = lambda p: [
        SimpleNamespace(mountpoint=dict(run._roots).get(p, ""),
                        device=p, options="rw")]
    run._p["popen"] = _fake_popen(
        {"result": "complete", "paused": False})
    run._start_worker()
    _wait_start(run)
    assert run._worker is None and w._index == 1
    # Точка подменена другой картой — тоже не копируем.
    run._p["is_ro"] = lambda p: True
    run._p["mounts_detail"] = lambda p: []
    run._start_worker()
    _wait_start(run)
    assert run._worker is None
    w.deleteLater()


def test_agreed_recopy_uses_direct(tmp_path, monkeypatch):
    """Два прямых чтения согласны, копия на диске — нет: переписываем
    файл ПРЯМЫМ чтением источника — буферное отдало бы кэш первого
    прохода с испорченными байтами."""
    import core.card_rescue as cr
    src, dst = tmp_path / "card", tmp_path / "out"
    src.mkdir()
    dst.mkdir()
    (src / "a").write_bytes(b"GOOD")
    (dst / "a").write_bytes(b"BAD!")       # копия из протухшего кэша
    real_hf = cr.hash_file

    def hf(path, direct=True, on_chunk=None, fresh_out=None, **kw):
        if fresh_out is not None:
            fresh_out.append(True)
        return real_hf(path, direct=False)

    monkeypatch.setattr(cr, "hash_file", hf)
    seen = []
    real_c1 = cr.copy_one

    def spy(s, d, **kw):
        seen.append(kw.get("direct"))
        return real_c1(s, d, **kw)

    monkeypatch.setattr(cr, "copy_one", spy)
    res = run_rescue(src, dst, dst / "j.json")
    assert res["journal"]["a"]["status"] == "copied"
    assert seen and seen[-1] is True       # переписали прямым чтением
    # «Сирота» с чужим содержимым не затирается — свежая копия рядом.
    assert (dst / "a.rescue1").read_bytes() == b"GOOD"


def test_copy_one_direct_fallback(tmp_path):
    """direct=True там, где O_DIRECT недоступен: читаем обычно —
    копия всё равно полная."""
    src = tmp_path / "a"
    src.write_bytes(b"data" * 100)
    dst = tmp_path / "out" / "a"
    dst.parent.mkdir()
    size = copy_one(src, dst, direct=True)
    assert size == 400
    assert dst.read_bytes() == b"data" * 100


def test_quit_triggers_reject(qapp, tmp_path):
    """Выход приложения без закрытия мастера: aboutToQuit останавливает
    спасение — иначе воркер и процесс копии переживают выход."""
    w, calls, mstate = _prep_wizard(qapp, tmp_path)
    called = {"n": 0}
    orig = w.reject

    def spy():
        called["n"] += 1
        return orig()

    w.reject = spy
    from PyQt6.QtWidgets import QApplication
    QApplication.instance().aboutToQuit.emit()
    qapp.processEvents()
    assert w._cancelled                       # reject() отработал
    w.deleteLater()


def test_same_size_foreign_dst_preserved(tmp_path):
    """Чужой файл того же размера под журнальным именем — не наш:
    содержимое не совпало — не затираем, спасаем под запасным."""
    src, dst = tmp_path / "card", tmp_path / "out"
    src.mkdir()
    dst.mkdir()
    (src / "a").write_bytes(b"mine")
    j = dst / "j.json"
    first = run_rescue(src, dst, j, mark="M")
    assert first["verdict"] == "complete"
    (dst / "a").write_bytes(b"evIl")       # подмена содержимого, размер тот же
    second = run_rescue(src, dst, j, mark="M")
    assert (dst / "a").read_bytes() == b"evIl"
    assert (dst / "a.rescue1").read_bytes() == b"mine"
    assert second["verdict"] == "complete"


def test_main_wrong_card_before_copy(tmp_path, monkeypatch, capsys):
    """Карту подменили до старта: метка живого устройства ≠ ожидаемой —
    ребёнок отвечает wrong_card, не начав копию."""
    import core.card_rescue as cr
    src, dst = tmp_path / "card", tmp_path / "out"
    src.mkdir()
    dst.mkdir()
    (src / "a").write_bytes(b"x")
    monkeypatch.setattr(cr, "_mount_src", lambda r: "/dev/sdc1")
    monkeypatch.setattr(cr, "_disk_of_dev", lambda p: "/dev/sdc")
    import core.media_identity as mi
    monkeypatch.setattr(mi, "media_mark", lambda d: "OTHER-MARK")
    rc = cr.main([str(src), str(dst), "--journal", str(dst / "j.json"),
                  "--mark", "EXPECTED"])
    out = capsys.readouterr().out
    assert '"wrong_card"' in out and rc == 0
    assert not (dst / "a").exists()


def test_rename_noreplace_atomic(tmp_path):
    """renameat2(RENAME_NOREPLACE): занятая цель — отказ без затирания,
    свободная — переименование."""
    import core.card_rescue as cr
    a, b = tmp_path / "a", tmp_path / "b"
    a.write_bytes(b"new")
    b.write_bytes(b"old")
    rc = cr._rename_noreplace(a, b)
    if rc is None:
        pytest.skip("renameat2 недоступен на этой системе")
    assert rc is False
    assert b.read_bytes() == b"old" and a.exists()
    rc = cr._rename_noreplace(a, tmp_path / "c")
    assert rc is True and not a.exists()
    assert (tmp_path / "c").read_bytes() == b"new"


def test_publish_fallback_no_hardlinks(tmp_path, monkeypatch):
    """Назначение без хардлинков (FAT/exFAT): публикация через
    renameat2 — посторонний файл под именем цели не затирается даже
    при гонке."""
    import core.card_rescue as cr
    src = tmp_path / "card"
    dst = tmp_path / "out"
    src.mkdir()
    dst.mkdir()
    (src / "a.jpg").write_bytes(b"photo-bytes")
    state = {"done": False}

    def racing_link(a, b):
        if not state["done"] and Path(b) == dst / "a.jpg":
            (dst / "a.jpg").write_bytes(b"foreign")
            state["done"] = True
        raise OSError(1, "EPERM")          # хардлинки «не поддерживаются»

    monkeypatch.setattr(cr.os, "link", racing_link)
    res = run_rescue(src, dst, dst / "j.json")
    assert (dst / "a.jpg").read_bytes() == b"foreign"
    alts = [p for p in dst.iterdir() if p.name.startswith("a.rescue")]
    assert (alts and alts[0].read_bytes() == b"photo-bytes") \
        or res["verdict"] != "complete"    # или честный сбой без затирания


def test_reprepare_after_mount_change(qapp, tmp_path):
    """Смена монтирования перед копией: подготовка сбрасывается, кнопка
    возвращается — пользователь перемонтирует карту сам, а не крутит
    «Далее» по той же неудачной проверке."""
    w, calls, mstate = _prep_wizard(qapp, tmp_path)
    prep = w._prep_step
    run = w._run_step
    prep._prepared = True
    run._roots = [("/dev/sdc1", "/m1")]
    run._multipart = False
    run._expected_mark = "M"
    dst = tmp_path / "dst"
    dst.mkdir()
    run._dst = str(dst)
    orig_mounts = run._p["mounts"]
    _ro_for(run)
    # Выбранная точка rw — подготовка протухла.
    from types import SimpleNamespace
    run._p["mounts_detail"] = lambda p: [
        SimpleNamespace(mountpoint=dict(run._roots).get(p, ""),
                        device=p, options="rw")]
    run._start_worker()
    _wait_start(run)
    assert run._worker is None
    assert not prep._prepared
    assert prep._btn_prepare.isEnabled()
    # Перемонтировали ro — подготовка проходит, копия стартует.
    run._p["is_ro"] = lambda p: True
    run._p["mounts"] = orig_mounts           # _E-записи с опциями
    run._p["mounts_detail"] = orig_mounts
    prep._prepare()
    assert _pump(lambda: prep._prepared)
    prep.src_roots = [("/dev/sdc1", "/media/card")]
    prep.dst_root = dst
    run._p["popen"] = _fake_popen(
        {"result": "complete", "paused": False})
    run.on_enter()
    _wait_start(run)
    assert run._worker is not None
    w.deleteLater()


def test_mixed_mount_rw_point_rejected(qapp, tmp_path):
    """Карта подключена дважды: rw на выбранной точке и ro на другой.
    «Где-то есть ro» не должно пропускать копирование по точке с
    записью — проверяются опции именно выбранной."""
    w, calls, mstate = _prep_wizard(qapp, tmp_path)
    run = w._run_step
    run._roots = [("/dev/sdc1", "/mnt/rw")]
    run._multipart = False
    run._expected_mark = "M"
    dst = tmp_path / "dst"
    dst.mkdir()
    run._dst = str(dst)
    _ro_for(run)
    from types import SimpleNamespace
    run._p["mounts_detail"] = lambda p: [
        SimpleNamespace(mountpoint="/mnt/rw", device=p, options="rw"),
        SimpleNamespace(mountpoint="/mnt/ro", device=p, options="ro")]
    run._start_worker()
    _wait_start(run)
    assert run._worker is None and w._index == 1
    w.deleteLater()


def test_replaced_recorded_part_not_deleted(tmp_path):
    """Файл под записанным именем `.part` подменили между прогонами
    (иный inode): резюм его не удаляет — temp берётся под новым
    именем, чужие данные целы."""
    src, dst = tmp_path / "card", tmp_path / "out"
    src.mkdir(); dst.mkdir()
    (src / "v.CR2").write_bytes(b"x" * 16)
    j = dst / "j.json"
    (dst / "v.CR2.part").write_bytes(b"old-our-temp")
    st = (dst / "v.CR2.part").stat()
    save_journal(j, {"v.CR2": {"status": "hung", "hangs": 1, "size": 0,
                               "part": "v.CR2.part",
                               "part_ino": st.st_ino,
                               "part_dev": st.st_dev}},
                 meta={"mark": "M"})
    # Через rename: после unlink ext4 может выдать тот же inode.
    (dst / "other").write_bytes(b"foreign-replacement")
    (dst / "other").replace(dst / "v.CR2.part")
    res = run_rescue(src, dst, j, mark="M")
    assert res["verdict"] == "complete"
    assert (dst / "v.CR2.part").read_bytes() == b"foreign-replacement"
    assert (dst / "v.CR2").read_bytes() == b"x" * 16


def test_dst_replaced_mid_run_pauses(tmp_path, monkeypatch):
    """Папку назначения подменили в ходе прогона — пауза, а не
    «всё спасено» по файлам, ушедшим в нижележащую ФС."""
    import core.card_rescue as cr
    src, dst = tmp_path / "card", tmp_path / "out"
    src.mkdir(); dst.mkdir()
    (src / "a").write_bytes(b"aa")
    (src / "b").write_bytes(b"bb")
    orig_lf = cr.list_files

    def lf(root, on_scan=None):
        res = orig_lf(root, on_scan=on_scan)
        # Подмена назначения после листинга, до копии первого файла.
        moved = tmp_path / "dst_moved"
        if not moved.exists():
            dst.rename(moved)
            dst.mkdir()
        return res

    monkeypatch.setattr(cr, "list_files", lf)
    res = run_rescue(src, dst, dst / "j.json")
    assert res["verdict"] != "complete"
    assert res["paused"]


def test_reprepare_after_partition_vanishes(qapp, tmp_path):
    """part1 завершён → проверка монтирования вернула на подготовку →
    раздел больше не подключается: повторный вход не падает на
    устаревшем индексе, пропавший незавершённый — в отчёт."""
    from ui.wizards.card_rescue_wizard import _part_num
    w, calls, mstate = _prep_wizard(
        qapp, tmp_path, parts=("/dev/sdc1", "/dev/sdc2"))
    prep = w._prep_step
    run = w._run_step
    prep.src_roots = [("/dev/sdc1", "/m1"), ("/dev/sdc2", "/m2")]
    run._roots = list(prep.src_roots)
    run._multipart = True
    run._done_nums = {_part_num("/dev/sdc1")}
    run._all_nums = {_part_num("/dev/sdc1"), _part_num("/dev/sdc2")}
    run._src_idx = 1                     # part1 завершён
    run._expected_mark = "M"
    dst = tmp_path / "dst"
    dst.mkdir()
    run._dst = str(dst)
    prep.dst_root = dst
    # Переподготовка: подключился только sdc2 (sdc1 пропал, но он
    # завершён — «пропавшим» не считается; незавершённый пропавший
    # считался бы — см. второй сценарий ниже).
    prep.src_roots = [("/dev/sdc2", "/m2")]
    _ro_for(run)
    run._p["popen"] = _fake_popen({"result": "complete",
                                  "paused": False})
    run.on_enter()
    _wait_start(run)
    assert run._worker is not None               # без IndexError
    assert run._src_idx == 0
    assert [p for p, _ in run._roots] == ["/dev/sdc2"]
    assert not run._missing                      # ушёл только завершённый
    w.deleteLater()


def test_reprepare_marks_missing_unfinished(qapp, tmp_path):
    """Пропал НЕзавершённый раздел — он попадает в _missing: отчёт не
    скажет «всё спасено»."""
    from ui.wizards.card_rescue_wizard import _part_num
    w, calls, mstate = _prep_wizard(
        qapp, tmp_path, parts=("/dev/sdc1", "/dev/sdc2"))
    prep = w._prep_step
    run = w._run_step
    run._all_nums = {_part_num("/dev/sdc1"), _part_num("/dev/sdc2")}
    run._done_nums = {_part_num("/dev/sdc1")}
    run._expected_mark = "M"
    prep.src_roots = [("/dev/sdc1", "/m1")]      # вернулся только 1-й
    run.on_enter()
    assert run._missing == {_part_num("/dev/sdc2")}
    assert run._roots == []                      # и копировать нечего
    w.deleteLater()
