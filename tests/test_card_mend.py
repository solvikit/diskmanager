"""Щадящий режим спасения: дочитывание по кускам, повтор плохих файлов."""
import errno
import json
import os

import pytest

import core.card_mend as cm
import core.card_rescue as cr

B = cm.BLOCK


@pytest.fixture
def card(tmp_path):
    src, dst = tmp_path / "card", tmp_path / "dst"
    src.mkdir()
    dst.mkdir()
    good = os.urandom(5 * B + 1000)
    (src / "a.CR2").write_bytes(good)
    return src, dst, good


def _flaky(monkeypatch, bad=None, corrupt=None):
    """Чтение кусков: ``bad(i, n)`` — ошибка, ``corrupt(i, n)`` — порча."""
    seen = {}

    def _preadv(fd, bufs, off):
        i = off // B
        n = seen[i] = seen.get(i, 0) + 1
        if bad and bad(i, n):
            raise OSError(errno.EIO, "io")
        got = os.preadv(fd, bufs, off)
        if corrupt and corrupt(i, n):
            bufs[0][0:4] = os.urandom(4)
        return got
    real = cm.mend_file
    monkeypatch.setattr(cr, "mend_file",
                        lambda *a: real(*a, _preadv=_preadv))
    return seen


def _journal(dst, entry):
    j = dst / "rescue-journal.json"
    cr.save_journal(j, {"a.CR2": entry}, {"mark": "M"})
    return j


def _run(src, dst, **kw):
    kw = {"gentle": True, "again": True, **kw}
    return cr.run_rescue(src, dst, dst / "rescue-journal.json",
                         mark="M", **kw)


def test_blocks_agree_where_whole_file_never_does(card, monkeypatch):
    """Каждый проход портит новый кусок: сумма файла не сходится, куски — да."""
    src, dst, good = card
    _journal(dst, {"status": "failed"})
    _flaky(monkeypatch, corrupt=lambda i, n: n == i % 3 + 1)
    r = _run(src, dst, reads=6)
    assert r["verdict"] == "complete"
    e = r["journal"]["a.CR2"]
    assert (dst / e["dst"]).read_bytes() == good


def test_normal_mode_leaves_failed_files(card):
    src, dst, _ = card
    _journal(dst, {"status": "failed"})
    r = _run(src, dst, gentle=False)
    assert r["journal"]["a.CR2"]["status"] == "failed"
    assert not (dst / "a.CR2").exists()


def test_unreadable_block(card, monkeypatch):
    """Нечитаемое место: без галочки файла нет, с ней — нули и «повреждён»."""
    src, dst, good = card
    _journal(dst, {"status": "failed"})
    _flaky(monkeypatch, bad=lambda i, n: i == 2)
    r = _run(src, dst)
    assert r["journal"]["a.CR2"]["status"] == "failed"
    assert not list(dst.glob("a.CR2*"))
    r = _run(src, dst, keep_partial=True)
    e = r["journal"]["a.CR2"]
    assert (e["status"], e["holes"]) == ("damaged", B)
    assert r["verdict"] == "use_image"
    data = (dst / "a.CR2").read_bytes()
    assert data == good[:2 * B] + bytes(B) + good[3 * B:]
    # следующий повтор прочитал всё — наша неполная копия заменена
    monkeypatch.undo()
    r = _run(src, dst)
    assert r["verdict"] == "complete"
    assert (dst / "a.CR2").read_bytes() == good
    assert "holes" not in r["journal"]["a.CR2"]


def test_partial_copies_are_merged(card, monkeypatch):
    """Второй запуск не читает другое место — спасённое раньше остаётся."""
    src, dst, good = card
    _journal(dst, {"status": "failed"})
    with monkeypatch.context() as m:
        _flaky(m, bad=lambda i, n: i in (0, 1))
        _run(src, dst, keep_partial=True)
    with monkeypatch.context() as m:
        _flaky(m, bad=lambda i, n: i == 2)
        r = _run(src, dst, keep_partial=True)
    e = r["journal"]["a.CR2"]
    assert (dst / e["dst"]).read_bytes() == good
    # место 2 подтвердить не удалось — файл честно «повреждён», без дыр
    assert (e["status"], e["bad"], e.get("holes")) == ("damaged", B, None)


def test_copy_edited_during_mend_is_kept(card, monkeypatch):
    """Копию изменили, пока читали карту: её не трогаем, кладём рядом."""
    src, dst, good = card
    _journal(dst, {"status": "failed"})
    with monkeypatch.context() as m:
        _flaky(m, bad=lambda i, n: i == 2)
        _run(src, dst, keep_partial=True)
    real = cm.mend_file

    def _edit(*a):
        (dst / "a.CR2").write_bytes(b"EDIT")
        return real(*a)
    monkeypatch.setattr(cr, "mend_file", _edit)
    r = _run(src, dst)
    e = r["journal"]["a.CR2"]
    assert (dst / "a.CR2").read_bytes() == b"EDIT"
    assert e["status"] == "copied" and e["dst"] != "a.CR2"
    assert (dst / e["dst"]).read_bytes() == good


@pytest.mark.parametrize("lo,hi", [(0, 64), (100, 300), (100, 1000),
                                   (1, 5000)])
def test_long_dead_area_is_jumped_over(lo, hi):
    """За длинным мёртвым местом читается всё; внутри — мало попыток."""
    count, got, errs = 5010, set(), []

    def _read(i):
        if lo <= i < hi:
            errs.append(i)
            return False
        got.add(i)
        return True
    cm._sweep(count, _read)
    assert got == set(range(count)) - set(range(lo, hi))
    assert len(errs) < 90


def test_dead_prefix_keeps_the_rest(card, monkeypatch):
    src, dst, _ = card
    good = os.urandom(70 * B)
    (src / "a.CR2").write_bytes(good)
    _journal(dst, {"status": "failed"})
    _flaky(monkeypatch, bad=lambda i, n: i < 64)
    r = _run(src, dst, keep_partial=True)
    e = r["journal"]["a.CR2"]
    assert (e["holes"], e["bad"]) == (64 * B, 64 * B)
    assert (dst / "a.CR2").read_bytes() == bytes(64 * B) + good[64 * B:]


def test_never_agreeing_block_is_damaged(card, monkeypatch):
    src, dst, _ = card
    _journal(dst, {"status": "failed"})
    seen = _flaky(monkeypatch, corrupt=lambda i, n: i == 1)
    r = _run(src, dst, reads=6)
    assert r["journal"]["a.CR2"]["status"] == "damaged"
    assert seen[1] == 6 and seen[0] == 2      # повтор только спорного
    assert r["verdict"] == "partial"


def test_foreign_file_is_not_replaced(card):
    """Под именем лежит не наша копия — исправленная ляжет рядом."""
    src, dst, good = card
    (dst / "a.CR2").write_bytes(b"z" * len(good))
    _journal(dst, {"status": "damaged", "dst": "a.CR2", "size": len(good)})
    r = _run(src, dst)
    e = r["journal"]["a.CR2"]
    assert e["status"] == "copied" and e["dst"] != "a.CR2"
    assert (dst / "a.CR2").read_bytes() == b"z" * len(good)
    assert (dst / e["dst"]).read_bytes() == good


def test_card_gone_is_pause_not_zeros(card, monkeypatch):
    """Ридер вынули: пауза, прежний статус, никаких файлов с нулями."""
    src, dst, _ = card
    _journal(dst, {"status": "failed"})
    gone = []
    _flaky(monkeypatch, bad=lambda i, n: gone.append(1) or True)
    r = _run(src, dst, keep_partial=True, is_gone=lambda: bool(gone))
    assert r["paused"]
    e = r["journal"]["a.CR2"]
    assert e["status"] == "failed" and not e.get("mended")
    assert not list(dst.glob("a.CR2*"))
    # продолжение той же попытки доводит дело до конца
    monkeypatch.undo()
    assert _run(src, dst, again=False)["verdict"] == "complete"


def test_stalled_mend_is_retried_once(card):
    """Сторож записал «завис» во время дочитывания: одна новая попытка."""
    src, dst, _ = card
    _journal(dst, {"status": "hung", "mended": True, "hangs": 2})
    r = _run(src, dst, again=False)
    assert r["journal"]["a.CR2"]["status"] == "failed"
    _journal(dst, {"status": "hung", "mended": True, "hangs": 1})
    assert _run(src, dst, again=False)["verdict"] == "complete"


def test_small_reads_do_not_fall_back(card, monkeypatch):
    """Мелкие порции: после ошибки карты большой кусок не просим."""
    src, _dst, good = card
    monkeypatch.setattr(cr, "_CHUNK", cr._CHUNK)
    monkeypatch.setattr(cr, "_SMALL", False)
    cr.use_small_reads()
    sizes = []

    def _readv(fd, bufs):
        sizes.append(len(bufs[0]))
        raise OSError(errno.EIO, "io")
    assert cr.hash_file(src / "a.CR2")
    monkeypatch.setattr(os, "readv", _readv)
    with pytest.raises(OSError):
        cr.hash_file(src / "a.CR2")
    assert sizes == [32 * 1024]


def test_cli_flags(card, monkeypatch, capsys):
    src, dst, _ = card
    got = {}
    monkeypatch.setattr(cr, "_CHUNK", cr._CHUNK)
    monkeypatch.setattr(cr, "_SMALL", False)
    monkeypatch.setattr(cr, "run_rescue", lambda *a, **k: got.update(k) or
                        {"verdict": "complete"})
    cr.main([str(src), str(dst), "--small", "--more-reads",
             "--keep-partial", "--again"])
    assert cr._CHUNK == 32 * 1024
    assert (got["gentle"], got["reads"], got["keep_partial"],
            got["again"]) == (True, 6, True, True)
    cr.main([str(src), str(dst)])
    assert not got["gentle"] and got["reads"] == 3
    assert json.loads(capsys.readouterr().out.splitlines()[-1])["result"]


# --- окно ------------------------------------------------------------------
from tests.test_card_rescue import (  # noqa: E402
    _fake_popen, _prep_wizard, _pump, qapp)  # noqa: F401


def test_gentle_flags(qapp, tmp_path):  # noqa: F811
    w, _c, _m = _prep_wizard(qapp, tmp_path)
    prep = w._prep_step
    assert prep.read_flags() == []            # обычный режим по умолчанию
    prep.gentle.setChecked(True)
    assert prep.read_flags() == ["--small", "--more-reads", "--keep-partial"]
    prep._modes[1][1].setChecked(False)
    assert prep.read_flags() == ["--small", "--keep-partial"]
    w.reject()


def test_report_offers_gentle_retry(qapp, tmp_path):  # noqa: F811
    """Отчёт с потерями → повтор: тот же раздел, ключи режима, --again."""
    w, _c, _m = _prep_wizard(qapp, tmp_path, mounts=True)
    prep, run, rep = w._prep_step, w._run_step, w._report_step
    prep._prepare()
    assert _pump(lambda: prep._prepared and not prep._worker.isRunning())
    dst = tmp_path / "dst"
    dst.mkdir()
    prep.dst_root = dst
    cr.save_journal(dst / "rescue-journal.json", {
        "a": {"status": "copied", "dst": "a.rescue1"},
        "b": {"status": "damaged"}, "c": {"status": "damaged", "holes": 9},
    }, {"mark": "MARK"})
    calls = []
    fake = _fake_popen({"result": "partial", "journal_ok": True})

    def _popen(args, **kw):
        calls.append(args)
        return fake(args, **kw)
    w._p["popen"] = run._p["popen"] = _popen
    w.go_to(2)
    assert _pump(lambda: w.step_index == 3)
    assert "--again" not in calls[0]
    assert not rep.retry.isHidden()
    text = rep._lbl.text()
    assert "a.rescue1" in text and "(b)" in text and "(c)" in text
    rep.retry.click()
    assert w.step_index == 1 and prep.gentle.isChecked()
    assert _pump(lambda: w.next_button.isEnabled())
    w.next_button.click()
    assert _pump(lambda: w.step_index == 3 and len(calls) == 2)
    assert calls[1][-4:] == ["--small", "--more-reads", "--keep-partial",
                             "--again"]
    w.reject()


def test_counts_by_phase(card, monkeypatch):
    """Счётчик: всего, скопировано, не скопировано — и отдельно сверка."""
    src, dst, _ = card
    for n in ("b", "c"):
        (src / n).write_bytes(b"1")
    real = cr.copy_one

    def _copy(s, *a, **k):
        if s.name == "b":
            raise OSError(errno.EIO, "io")
        return real(s, *a, **k)
    monkeypatch.setattr(cr, "copy_one", _copy)
    got = []
    _run(src, dst, gentle=False, on_count=lambda *a: got.append(a))
    assert got == [("copy", 0, 3, 0), ("copy", 1, 3, 0), ("copy", 2, 3, 1),
                   ("copy", 3, 3, 1), ("verify", 0, 2, 0),
                   ("verify", 1, 2, 0), ("verify", 2, 2, 0)]
    got.clear()                              # повтор: только дочитывание
    _run(src, dst, on_count=lambda *a: got.append(a))
    assert got == [("mend", 0, 1, 0), ("mend", 1, 1, 0)]


def test_progress_bar_and_counter(qapp, tmp_path):  # noqa: F811
    w, _c, _m = _prep_wizard(qapp, tmp_path)
    run = w._run_step
    assert run._bar.maximum() == 0            # до подсчёта доля неизвестна
    run._on_count({"count": "copy", "done": 50, "total": 200, "lost": 3})
    assert (run._bar.value(), run._bar.maximum()) == (125, 1000)
    assert "47" in run._count_lbl.text() and "200" in run._count_lbl.text()
    run._on_count({"count": "verify", "done": 100, "total": 200, "lost": 0})
    assert run._bar.value() == 750
    run._on_file("a", "working")
    assert "сверяется" in run._lbl.text()
    run._on_count({"count": "mend", "done": 1, "total": 2, "lost": 0})
    assert run._bar.value() == 500
    w.reject()
