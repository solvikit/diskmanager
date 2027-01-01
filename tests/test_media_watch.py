"""tests/test_media_watch.py — итерация 2г: память о карте по media_mark.

Проверяет (по docs/FLASH_PLAN.md, итерация 2г):
- итог проверки хранится ещё и по media_mark; пустая метка — не запоминаем;
- метка снимается до проверки и сверяется после: сменилась — не записывать;
- карта с прошлыми ошибками узнаётся по метке (и в другом гнезде/после ребута);
- две карты в одном ридере не путаются: история разделена по меткам;
- чистая новая проверка снимает предупреждение, история ошибку хранит;
- сбросы USB/I-O ошибки в журнале относятся к карте по порту, только
  строки после подключения; чужие диски (sda) карту не обвиняют;
- предупреждение при любой ошибке чтения или >=3 сбросах за минуту.
"""
from __future__ import annotations

import datetime
import time
from types import SimpleNamespace

import pytest

from core import check_recorder as cr
from core.history_store import HistoryStore


def _seed(serial="READER-SN", device="/dev/sdb", store=None):
    (store or cr._store).append_snapshot(SimpleNamespace(
        path=device, serial=serial, power_on_hours=5, health_status="Good",
        temperature_c=30.0, smart_attributes=[], error_log=None, selftest_log=None))


def _mk_store(tmp_path):
    s = HistoryStore(db_path=tmp_path / "mw.db")
    s.open()
    return s


# ---------------------------------------------------------------------------
# device_checks.media_mark
# ---------------------------------------------------------------------------

def test_append_check_stores_media_mark(tmp_path):
    s = _mk_store(tmp_path)
    assert s.append_check("SN", "/dev/sdb", "surface_scan", "failed",
                          {"bad": 3}, media_mark="UUID-AAA,PART-BBB")
    rows = s.checks_by_mark("UUID-AAA,PART-BBB")
    assert len(rows) == 1 and rows[0]["result"] == "failed"


def test_empty_mark_not_remembered(tmp_path):
    """Метки нет — карту не запоминаем: поиск по пустой метке ничего не даёт."""
    s = _mk_store(tmp_path)
    assert s.append_check("SN", "/dev/sdb", "surface_scan", "failed", {})
    assert s.checks_by_mark("") == []
    row = s.all_checks(serial="SN", kind="surface_scan")[0]
    assert not row.get("media_mark")


def test_two_cards_same_reader_not_confused(tmp_path):
    """Один ридер, две карты: истории разделены по меткам."""
    s = _mk_store(tmp_path)
    s.append_check("READER", "/dev/sdb", "surface_scan", "failed",
                   {}, media_mark="CARD-A")
    s.append_check("READER", "/dev/sdb", "surface_scan", "passed",
                   {}, media_mark="CARD-B")
    assert [r["media_mark"] for r in s.checks_by_mark("CARD-A")] == ["CARD-A"]
    assert s.checks_by_mark("CARD-B")[0]["result"] == "passed"
    assert s.last_check_by_mark("CARD-A")["result"] == "failed"
    assert s.last_check_by_mark("CARD-B")["result"] == "passed"
    assert s.last_check_by_mark("CARD-ZZZ") is None


def test_clean_check_clears_warning_but_history_keeps_error(tmp_path):
    s = _mk_store(tmp_path)
    s.append_check("READER", "/dev/sdb", "flash_f3", "failed",
                   {}, media_mark="M1")
    s.append_check("READER", "/dev/sdb", "flash_f3", "passed",
                   {}, media_mark="M1")
    assert s.last_check_by_mark("M1")["result"] == "passed"
    assert any(r["result"] == "failed" for r in s.checks_by_mark("M1"))


# ---------------------------------------------------------------------------
# record_check: сверка метки после проверки
# ---------------------------------------------------------------------------

def test_record_check_skipped_when_media_changed(monkeypatch):
    """Карту сменили между началом и концом проверки — итог не пишем."""
    _seed()
    monkeypatch.setattr(cr, "_media_state_reader", lambda dev: "99-999")
    assert cr.record_check("/dev/sdb", "badblocks", "failed", {},
                           media_mark="M1", media_state="12-100") is False
    assert cr._store.checks("/dev/sdb", kind="badblocks") == []


def test_record_check_writes_mark_when_state_matches(monkeypatch):
    _seed()
    monkeypatch.setattr(cr, "_media_state_reader", lambda dev: "12-100")
    assert cr.record_check("/dev/sdb", "badblocks", "failed", {},
                           media_mark="M1", media_state="12-100") is True
    row = cr._store.checks_by_mark("M1")[0]
    assert row["result"] == "failed"


def test_record_check_no_mark_args_unchanged():
    """Без параметров метки — прежнее поведение (обычные диски)."""
    _seed(serial="Z0DEMO01", device="/dev/sda")
    assert cr.record_check("/dev/sda", "benchmark", "info", {}) is True


# ---------------------------------------------------------------------------
# usb_port_of
# ---------------------------------------------------------------------------

def test_usb_port_of(tmp_path):
    from core.media_identity import usb_port_of
    # /sys/block/sdb/device -> .../usb1/1-3/1-3:1.0/host0/.../block/sdb
    target = (tmp_path / "devices" / "pci" / "usb1" / "1-3" / "1-3:1.0"
              / "host0" / "target0:0:0" / "0:0:0:0" / "block" / "sdb")
    target.mkdir(parents=True)
    blk = tmp_path / "sys_block"
    blk.mkdir()
    (blk / "sdb").symlink_to(target)
    assert usb_port_of("/dev/sdb", blk) == "1-3"


def test_usb_port_of_non_usb(tmp_path):
    from core.media_identity import usb_port_of
    target = tmp_path / "devices" / "mmc_host" / "mmc0" / "mmc0:aaaa" / "block" / "mmcblk0"
    target.mkdir(parents=True)
    blk = tmp_path / "sys_block"
    blk.mkdir()
    (blk / "mmcblk0").symlink_to(target)
    assert usb_port_of("/dev/mmcblk0", blk) == ""


# ---------------------------------------------------------------------------
# collect_media_faults — журнал ядра для карты
# ---------------------------------------------------------------------------

_JL = ("2025-06-01T10:{m:02d}:00+00:00 host kernel: {msg}")

def _journal(*lines):
    return "\n".join(lines)


def test_kernel_fault_re_matches_usb_reset():
    from core.device_listener import _KERNEL_FAULT_RE
    assert _KERNEL_FAULT_RE.search(
        "usb 1-3: reset high-speed USB device number 5 using xhci_hcd")
    assert _KERNEL_FAULT_RE.search(
        "usb 2-1.4: reset SuperSpeed USB device number 9 using xhci_hcd")


def test_media_faults_attributed_by_port_not_other_disk(monkeypatch):
    """Ошибка чужого диска sda не обвиняет карту на usb-порту 1-3."""
    from core import device_listener as dl
    journal = _journal(
        _JL.format(m=1, msg="sda: critical medium error, dev sda, sector 10"),
        _JL.format(m=2, msg="blk_update_request: I/O error, dev sda, sector 10"),
    )
    monkeypatch.setattr(dl, "_run", lambda cmd, timeout=5:
                        journal if "journalctl" in cmd else "")
    monkeypatch.setattr(dl, "_media_port_reader", lambda dev: "1-3")
    res = dl.collect_media_faults("/dev/sdb", since_ts=0.0)
    assert res["errors"] == [] and res["reset_ts"] == []


def test_media_faults_no_nameless_fallback(monkeypatch):
    """Строки без имени диска/порта карте не приписываются."""
    from core import device_listener as dl
    journal = _journal(_JL.format(m=1, msg="blk_update_request: I/O error, dev ???"))
    monkeypatch.setattr(dl, "_run", lambda cmd, timeout=5:
                        journal if "journalctl" in cmd else "")
    monkeypatch.setattr(dl, "_media_port_reader", lambda dev: "1-3")
    res = dl.collect_media_faults("/dev/sdb", since_ts=0.0)
    assert res["errors"] == []


def test_media_faults_port_lines_and_since_filter(monkeypatch):
    """Сбросы порта — наши; строки до подключения — игнорируются."""
    from core import device_listener as dl
    old = "2025-05-01T10:00:00+00:00 host kernel: " \
          "usb 1-3: reset high-speed USB device number 5 using xhci_hcd"
    new = "2025-06-01T10:05:00+00:00 host kernel: " \
          "usb 1-3: reset high-speed USB device number 6 using xhci_hcd"
    monkeypatch.setattr(dl, "_run", lambda cmd, timeout=5:
                        _journal(old, new) if "journalctl" in cmd else "")
    monkeypatch.setattr(dl, "_media_port_reader", lambda dev: "1-3")
    since = datetime.datetime(2025, 6, 1, 0, 0,
                              tzinfo=datetime.timezone.utc).timestamp()
    res = dl.collect_media_faults("/dev/sdb", since_ts=since)
    assert len(res["reset_ts"]) == 1


def test_media_faults_warning_thresholds(monkeypatch):
    """Любая ошибка чтения или 3 сброса за минуту — предупреждение."""
    from core import device_listener as dl
    err = _journal(_JL.format(m=1, msg=
        "blk_update_request: I/O error, dev sdb, sector 55"))
    monkeypatch.setattr(dl, "_media_port_reader", lambda dev: "1-3")
    monkeypatch.setattr(dl, "_run", lambda cmd, timeout=5:
                        err if "journalctl" in cmd else "")
    assert dl.collect_media_faults("/dev/sdb", since_ts=0.0)["warning"] is True

    resets = _journal(*[_JL.format(m=m, msg=
        "usb 1-3: reset high-speed USB device number 5 using xhci_hcd")
        for m in (1, 1, 1)])
    monkeypatch.setattr(dl, "_run", lambda cmd, timeout=5:
                        resets if "journalctl" in cmd else "")
    assert dl.collect_media_faults("/dev/sdb", since_ts=0.0)["warning"] is True

    two = _journal(*[_JL.format(m=m, msg=
        "usb 1-3: reset high-speed USB device number 5 using xhci_hcd")
        for m in (1, 2)])
    monkeypatch.setattr(dl, "_run", lambda cmd, timeout=5:
                        two if "journalctl" in cmd else "")
    assert dl.collect_media_faults("/dev/sdb", since_ts=0.0)["warning"] is False


# ---------------------------------------------------------------------------
# media_note в DeviceStateStore
# ---------------------------------------------------------------------------

def test_store_media_note_survives_snapshot_publish(tmp_path):
    from core.device_state_store import DeviceSnapshot, DeviceStateStore
    store = DeviceStateStore()
    snap = DeviceSnapshot(path="/dev/sdb", model="Reader")
    store.publish_snapshot(snap)
    store.set_media_note("/dev/sdb", {"kind": "warn", "text": "ошибки"})
    assert store.device("/dev/sdb").media_note["text"] == "ошибки"
    # Следующий цикл монитора публикует новый снапшот — пометка не теряется.
    store.publish_snapshot(DeviceSnapshot(path="/dev/sdb", model="Reader"))
    assert store.device("/dev/sdb").media_note["kind"] == "warn"
    store.remove_device("/dev/sdb")
    store.publish_snapshot(DeviceSnapshot(path="/dev/sdb", model="Reader"))
    assert store.device("/dev/sdb").media_note is None


# ---------------------------------------------------------------------------
# evaluate: метка + история + журнал -> заметка/уведомление
# ---------------------------------------------------------------------------

def test_evaluate_card_warns_on_past_errors(tmp_path, monkeypatch):
    from core import media_watch as mw
    s = _mk_store(tmp_path)
    s.append_check("READER-SN", "/dev/sdb", "flash_f3", "failed",
                   {"lost_sectors": 7}, media_mark="M-BAD")
    monkeypatch.setattr(mw, "_mark_reader", lambda dev: "M-BAD")
    res = mw.evaluate_card("/dev/sdb", history=s)
    assert res is not None and res["kind"] == "warn"
    assert "ошиб" in res["text"].lower() and "Не снимайте" in res["text"]


def test_evaluate_card_unchecked_hint(tmp_path, monkeypatch):
    from core import media_watch as mw
    s = _mk_store(tmp_path)
    monkeypatch.setattr(mw, "_mark_reader", lambda dev: "M-NEW")
    res = mw.evaluate_card("/dev/sdb", history=s)
    assert res is not None and res["kind"] == "unchecked"


def test_evaluate_card_no_mark_no_note(tmp_path, monkeypatch):
    """Карта без метки — без строки и без подсказки."""
    from core import media_watch as mw
    s = _mk_store(tmp_path)
    monkeypatch.setattr(mw, "_mark_reader", lambda dev: "")
    assert mw.evaluate_card("/dev/sdb", history=s) is None


def test_evaluate_card_clean_after_error_clears(tmp_path, monkeypatch):
    from core import media_watch as mw
    s = _mk_store(tmp_path)
    s.append_check("READER-SN", "/dev/sdb", "flash_f3", "failed", {}, media_mark="M2")
    s.append_check("READER-SN", "/dev/sdb", "flash_f3", "passed", {}, media_mark="M2")
    monkeypatch.setattr(mw, "_mark_reader", lambda dev: "M2")
    res = mw.evaluate_card("/dev/sdb", history=s)
    assert res is None or res["kind"] != "warn"


# ---------------------------------------------------------------------------
# DiskCard: пометка о носителе
# ---------------------------------------------------------------------------

def test_disk_card_media_note_rendered(qapp):
    from core.device_state_store import DeviceSnapshot
    from ui.widgets.disk_card import DiskCard

    snap = DeviceSnapshot(
        path="/dev/sdb", model="CardReader", device_type="Flash",
        health_status="Good",
        media_note={"kind": "warn", "text": "31.12 на этой карте найдены ошибки"})
    card = DiskCard(snap)
    lbl = card.findChild(type(card._media_lbl), "cardMediaNote")
    assert lbl is not None and not lbl.isHidden() and "ошибки" in lbl.text()


def test_disk_card_unchecked_has_single_check_button(qapp):
    """Подсказка есть, а кнопка проверки одна — без дубля «Проверить карту»."""
    from PyQt6.QtWidgets import QPushButton
    from core.device_state_store import DeviceSnapshot
    from ui.widgets.disk_card import DiskCard

    for health in ("Unknown", "NoSmart", "Good", "Caution"):
        card = DiskCard(DeviceSnapshot(
            path="/dev/sdb", model="CardReader", device_type="Flash",
            health_status=health, last_updated_ts=time.time(),
            media_note={"kind": "unchecked", "text": "Карта ещё не проверялась"}))
        assert not card._media_lbl.isHidden()
        checks = [b for b in card.findChildren(QPushButton)
                  if not b.isHidden() and "роверка" in b.text()]
        assert len(checks) == 1, health
        # и она открывает проверку, а не «Перезапуск подключения»
        got = []
        card.action_requested.connect(lambda p, act: got.append(act))
        checks[0].click()
        assert got and got[0] in ("check_now", "monitor", "monitor_closely"), (health, got)


@pytest.fixture
def qapp():
    import sys
    from PyQt6.QtWidgets import QApplication
    return QApplication.instance() or QApplication(sys.argv)


# ---------------------------------------------------------------------------
# Ревью 2г.1: серийника ридера нет — карту всё равно запоминаем по метке
# ---------------------------------------------------------------------------

def test_record_check_card_without_reader_serial(monkeypatch):
    """У ридера нет серийника (serial_for -> "") — итог карты с меткой
    всё равно пишется и находится по media_mark."""
    store = cr._get_store()
    store.append_snapshot(SimpleNamespace(
        path="/dev/sdb", serial="", power_on_hours=None,
        health_status="Unknown", temperature_c=None, smart_attributes=[],
        error_log=None, selftest_log=None))
    monkeypatch.setattr(cr, "_media_state_reader", lambda dev: "12-100")
    assert cr.record_check("/dev/sdb", "surface_scan", "failed", {},
                           media_mark="UUID-X,PART-Y",
                           media_state="12-100") is True
    rows = store.checks_by_mark("UUID-X,PART-Y")
    assert len(rows) == 1 and rows[0]["result"] == "failed"


def test_dedupe_distinguishes_cards_by_mark(tmp_path):
    """Две карты в одном ридере с одинаковым итогом — обе записи живут:
    дедупликация учитывает media_mark, а не только серийник+kind."""
    s = _mk_store(tmp_path)
    args = ("READER", "/dev/sdb", "surface_scan", "failed", {"bad": 3})
    assert s.append_check(*args, media_mark="M-ONE")
    assert s.append_check(*args, media_mark="M-TWO")
    assert len(s.checks_by_mark("M-ONE")) == 1
    assert len(s.checks_by_mark("M-TWO")) == 1


# ---------------------------------------------------------------------------
# Ревью 2г.1: порт — сам ридер, не хаб над ним
# ---------------------------------------------------------------------------

def test_usb_port_of_reader_behind_hub(tmp_path):
    """Ридер за хабом: .../usb1/1-3/1-3.4/1-3.4:1.0/host0/... — порт ридера
    1-3.4, не хаба 1-3. Иначе сброс соседнего 1-3.2 обвинил бы карту."""
    from core.media_identity import usb_port_of
    target = (tmp_path / "devices" / "pci" / "usb1" / "1-3" / "1-3.4"
              / "1-3.4:1.0" / "host0" / "target0:0:0" / "0:0:0:0"
              / "block" / "sdb")
    target.mkdir(parents=True)
    blk = tmp_path / "sys_block"
    blk.mkdir()
    (blk / "sdb").symlink_to(target)
    assert usb_port_of("/dev/sdb", blk) == "1-3.4"


def test_media_faults_hub_siblings_not_confused(monkeypatch):
    """Карта на 1-3.4: сброс соседа 1-3.2 ей не приписывается."""
    from core import device_listener as dl
    monkeypatch.setattr(dl, "_media_port_reader", lambda d: "1-3.4")
    lines = _journal(
        _JL.format(m=1, msg="usb 1-3.2: reset high-speed USB device number 5"),
        _JL.format(m=2, msg="usb 1-3.2: reset high-speed USB device number 5"),
        _JL.format(m=3, msg="usb 1-3.2: reset high-speed USB device number 5"))
    monkeypatch.setattr(dl, "_run", lambda cmd: lines if "journalctl" in cmd[0] else "")
    res = dl.collect_media_faults("/dev/sdb", since_ts=0)
    assert res["warning"] is False and res["reset_ts"] == []


def test_media_faults_hub_parent_reset_attributed(tmp_path, monkeypatch):
    """Сброс родительского хаба (usb 1-3: reset) роняет и нашу карту на
    1-3.4 — такую строку относить к карте корректно."""
    from core import device_listener as dl
    monkeypatch.setattr(dl, "_media_port_reader", lambda d: "1-3.4")
    lines = _journal(
        *[_JL.format(m=1,
                     msg="usb 1-3: reset high-speed USB device number 4")
          for _ in range(3)])
    monkeypatch.setattr(dl, "_run", lambda cmd: lines if "journalctl" in cmd[0] else "")
    res = dl.collect_media_faults("/dev/sdb", since_ts=0)
    assert res["warning"] is True


# ---------------------------------------------------------------------------
# Ревью 2г.1: журнальные сбои видны и без метки карты
# ---------------------------------------------------------------------------

def test_evaluate_card_journal_warning_without_mark(tmp_path, monkeypatch):
    """Карта без метки (не форматирована): истории нет, но сбои журнала —
    факт этого подключения, предупреждение показываем."""
    from core import media_watch
    monkeypatch.setattr(media_watch, "_mark_reader", lambda d: "")
    monkeypatch.setattr(media_watch, "_faults_reader",
                        lambda d, ts: {"warning": True, "errors": ["x"],
                                       "reset_ts": []})
    note = media_watch.evaluate_card("/dev/sdb", history=_mk_store(tmp_path))
    assert note is not None and note["kind"] == "warn"
    assert note.get("source") == "journal"


def test_evaluate_card_no_mark_no_faults_no_hint(tmp_path, monkeypatch):
    """Без метки и без сбоев — ничего: «не проверялась» по пустой метке
    не показываем (угадать карту нельзя)."""
    from core import media_watch
    monkeypatch.setattr(media_watch, "_mark_reader", lambda d: "")
    monkeypatch.setattr(media_watch, "_faults_reader",
                        lambda d, ts: {"warning": False})
    assert media_watch.evaluate_card("/dev/sdb",
                                     history=_mk_store(tmp_path)) is None


# ---------------------------------------------------------------------------
# Ревью 2г.2
# ---------------------------------------------------------------------------

def test_info_result_does_not_clear_known_failure(tmp_path, monkeypatch):
    """Информационная проверка (benchmark/info) не снимает предупреждение
    о найденных ранее ошибках."""
    from core import media_watch
    s = _mk_store(tmp_path)
    s.append_check("READER", "/dev/sdb", "flash_f3", "failed", {},
                   media_mark="CARD")
    s.append_check("READER", "/dev/sdb", "benchmark", "info",
                   {"read_mbps": 50}, media_mark="CARD")
    monkeypatch.setattr(media_watch, "_mark_reader", lambda d: "CARD")
    monkeypatch.setattr(media_watch, "_faults_reader",
                        lambda d, ts: {"warning": False})
    note = media_watch.evaluate_card("/dev/sdb", history=s,
                                     check_journal=False)
    assert note is not None and note["kind"] == "warn"


def test_aborted_check_does_not_mark_card_as_damaged(tmp_path, monkeypatch):
    """Отмена проверки — не «найдены ошибки»: карта здоровая, просто
    прогон прерван."""
    from core import media_watch
    s = _mk_store(tmp_path)
    s.append_check("READER", "/dev/sdb", "surface_scan", "aborted", {},
                   media_mark="CARD")
    monkeypatch.setattr(media_watch, "_mark_reader", lambda d: "CARD")
    monkeypatch.setattr(media_watch, "_faults_reader",
                        lambda d, ts: {"warning": False})
    note = media_watch.evaluate_card("/dev/sdb", history=s,
                                     check_journal=False)
    assert note is None or note["kind"] != "warn"


def test_aborted_after_failure_keeps_warning(tmp_path, monkeypatch):
    """Прерванный прогон после найденных ошибок не «чистит» карту."""
    from core import media_watch
    s = _mk_store(tmp_path)
    s.append_check("READER", "/dev/sdb", "surface_scan", "failed", {},
                   media_mark="CARD")
    s.append_check("READER", "/dev/sdb", "surface_scan", "aborted", {},
                   media_mark="CARD")
    monkeypatch.setattr(media_watch, "_mark_reader", lambda d: "CARD")
    monkeypatch.setattr(media_watch, "_faults_reader",
                        lambda d, ts: {"warning": False})
    note = media_watch.evaluate_card("/dev/sdb", history=s,
                                     check_journal=False)
    assert note is not None and note["kind"] == "warn"


def test_media_faults_fractional_since_precise(monkeypatch):
    """Срез дробный: ошибка в той же секунде, но ПОЗЖЕ подключения,
    берётся; до подключения — отсекается (short-iso-precise)."""
    from core import device_listener as dl
    monkeypatch.setattr(dl, "_media_port_reader", lambda d: "1-3")
    lines = _journal(
        "2025-06-01T10:00:00.100000+00:00 host kernel: "
        "I/O error, dev sdb, sector 10 op 0x0",
        "2025-06-01T10:00:00.950000+00:00 host kernel: "
        "I/O error, dev sdb, sector 11 op 0x0")
    monkeypatch.setattr(dl, "_run",
                        lambda cmd: lines if "journalctl" in cmd[0] else "")
    ts = datetime.datetime(2025, 6, 1, 10, 0, 0,
                           tzinfo=datetime.timezone.utc).timestamp() + 0.9
    res = dl.collect_media_faults("/dev/sdb", since_ts=ts)
    assert res["warning"] is True
    assert len(res["errors"]) == 1
    assert "sector 11" in res["errors"][0]


def test_media_faults_dev_name_substring_not_confused(monkeypatch):
    """Имя sda подстрокой не ловит ошибки sdaa."""
    from core import device_listener as dl
    monkeypatch.setattr(dl, "_media_port_reader", lambda d: "")
    lines = _journal(
        _JL.format(m=1, msg="I/O error, dev sdaa, sector 10 op 0x0"))
    monkeypatch.setattr(dl, "_run", lambda cmd: lines if "journalctl" in cmd[0] else "")
    res = dl.collect_media_faults("/dev/sda", since_ts=0)
    assert res["warning"] is False and res["errors"] == []


# ---------------- круг 3: integrity-гейтинг и SQL-фильтр ------------------

def _append(history, serial, mark, kind, result, metrics=None):
    history.append_check(serial, "/dev/sdx", kind, result, metrics,
                         media_mark=mark)


def test_lightweight_full_check_does_not_clear_failure(tmp_path, monkeypatch):
    """full_check «passed» из одних бенчмарков не снимает предупреждение
    об упавшей раньше f3-проверке — целостность он не проверял."""
    from core.media_watch import evaluate_card
    hist = _mk_store(tmp_path)
    _append(hist, "media:M", "M", "flash_f3", "failed")
    _append(hist, "media:M", "M", "full_check", "passed",
            {"steps": {"latency": {"status": "ok"},
                       "benchmark": {"status": "ok"}}})
    monkeypatch.setattr("core.media_watch._mark_reader", lambda d: "M")
    monkeypatch.setattr("core.media_watch._faults_reader",
                        lambda d, s: {"warning": False})
    note = evaluate_card("/dev/sdx", history=hist, check_journal=False)
    assert note and note["kind"] == "warn"


def test_full_check_with_integrity_step_clears_failure(tmp_path, monkeypatch):
    """full_check, где f3-проверка карты прошла, — чистая проверка:
    старое предупреждение снимается."""
    from core.media_watch import evaluate_card
    hist = _mk_store(tmp_path)
    _append(hist, "media:M", "M", "flash_f3", "failed")
    _append(hist, "media:M", "M", "full_check", "passed",
            {"steps": {"flash_f3": {"status": "ok"},
                       "benchmark": {"status": "ok"}}})
    monkeypatch.setattr("core.media_watch._mark_reader", lambda d: "M")
    monkeypatch.setattr("core.media_watch._faults_reader",
                        lambda d, s: {"warning": False})
    assert evaluate_card("/dev/sdx", history=hist,
                         check_journal=False) is None


def test_health_rows_buried_under_50_info_rows(tmp_path, monkeypatch):
    """50+ «лёгких» записей поверх не прячут настоящий провал — фильтрация
    видов/итогов на уровне SQL, а не по первой странице из 50 строк."""
    from core.media_watch import evaluate_card
    hist = _mk_store(tmp_path)
    _append(hist, "media:M", "M", "flash_f3", "failed")
    for i in range(60):   # уникальные метрики — иначе дедупликация сольёт
        _append(hist, "media:M", "M", "benchmark", "passed", {"i": i})
        _append(hist, "media:M", "M", "full_check", "aborted", {"i": i})
    monkeypatch.setattr("core.media_watch._mark_reader", lambda d: "M")
    monkeypatch.setattr("core.media_watch._faults_reader",
                        lambda d, s: {"warning": False})
    note = evaluate_card("/dev/sdx", history=hist, check_journal=False)
    assert note and note["kind"] == "warn"


def test_failed_run_with_clean_integrity_clears(tmp_path, monkeypatch):
    """Прогон провалил бенчмарк, но f3 прошла — для карты это чистая
    проверка (провал не про носитель)."""
    from core.media_watch import evaluate_card
    hist = _mk_store(tmp_path)
    _append(hist, "media:M", "M", "flash_f3", "failed")
    _append(hist, "media:M", "M", "full_check", "failed",
            {"steps": {"flash_f3": {"status": "ok"},
                       "benchmark": {"status": "fail"}}})
    monkeypatch.setattr("core.media_watch._mark_reader", lambda d: "M")
    monkeypatch.setattr("core.media_watch._faults_reader",
                        lambda d, s: {"warning": False})
    assert evaluate_card("/dev/sdx", history=hist,
                         check_journal=False) is None


def test_health_outcome_helper():
    """health_outcome — единое место «что итог говорит о карте» (нужен и
    слушателю записей в main.py)."""
    from core.media_watch import health_outcome
    assert health_outcome("benchmark", "passed") is None
    assert health_outcome("flash_f3", "aborted") is None
    assert health_outcome("surface_scan", "failed") == "failed"
    assert health_outcome("flash_f3", "passed") == "passed"
    assert health_outcome("full_check", "passed",
                          {"steps": {"benchmark": {"status": "ok"}}}) is None
    assert health_outcome("full_check", "passed",
                          {"steps": {"flash_f3": {"status": "ok"}}}) == "passed"
    assert health_outcome("full_check", "failed",
                          {"steps": {"surface": {"status": "fail"}}}) == "failed"


def test_journal_fp_differs_for_new_episodes(tmp_path, monkeypatch):
    """Отпечаток сбоев привязан к содержимому/времени, не к счётчикам:
    ошибка → чистая проверка → ещё одна ошибка — два РАЗНЫХ fp, второе
    уведомление не подавлено (круг 6)."""
    from core.media_watch import evaluate_card
    hist = _mk_store(tmp_path)
    monkeypatch.setattr("core.media_watch._mark_reader", lambda d: "")
    state = {"line": "ts1 kernel: Buffer I/O error on dev sdb1, blk 10"}
    monkeypatch.setattr("core.media_watch._faults_reader",
                        lambda d, s: {"warning": True,
                                      "errors": [state["line"]],
                                      "reset_ts": []})
    n1 = evaluate_card("/dev/sdx", history=hist)
    state["line"] = "ts2 kernel: Buffer I/O error on dev sdb1, blk 20"
    n2 = evaluate_card("/dev/sdx", history=hist)
    assert n1["fp"] != n2["fp"]


def test_issue_date_shown_in_local_tz(monkeypatch):
    """started_at хранится в UTC — дата в предупреждении локальная."""
    import time
    from core.media_watch import _issue_date
    monkeypatch.setenv("TZ", "Asia/Almaty")   # UTC+5, без переходов
    time.tzset()
    try:
        # Проверка 31.12 в 03:30 +05 записана как 22:30 UTC 30.12.
        assert _issue_date("2026-12-30T22:30:00+00:00") == "31.12"
        # Наивная метка — считается локальной, не сдвигается.
        assert _issue_date("2026-12-30T22:30:00") == "30.12"
        assert _issue_date("мусор") == "?"
    finally:
        monkeypatch.undo()
        time.tzset()


def test_inconclusive_f3_not_a_damage_warning():
    """f3 «не удалось определить» (fake=None, warn) — не доказательство
    болезни карты: в суммарке прогона не считается (круг 10)."""
    from core import media_watch
    metrics = {"steps": {"flash_f3": {"status": "warn"},
                         "surface": {"status": "ok"}}}
    assert media_watch._full_check_media_result(metrics) == "passed"
    metrics = {"steps": {"flash_f3": {"status": "warn"}}}
    assert media_watch._full_check_media_result(metrics) is None


def test_disk_card_rescue_btn_flash_only(qapp):
    """«Спасти файлы» — только на карточке Flash и эмитит rescue_files."""
    from PyQt6.QtWidgets import QPushButton
    from core.device_state_store import DeviceSnapshot
    from ui.widgets.disk_card import DiskCard

    flash = DiskCard(DeviceSnapshot(
        path="/dev/sdb", model="CardReader", device_type="Flash",
        health_status="Good"))
    btn = flash.findChild(QPushButton, "cardRescueBtn")
    assert btn is not None and not btn.isHidden()
    got = []
    flash.action_requested.connect(lambda p, a: got.append((p, a)))
    btn.click()
    assert got == [("/dev/sdb", "rescue_files")]
    image = flash.findChild(QPushButton, "cardImageBtn")
    assert not image.isHidden()
    image.click()
    assert got[-1] == ("/dev/sdb", "backup_now")
    flash.deleteLater()

    hdd = DiskCard(DeviceSnapshot(
        path="/dev/sda", model="ST1000", device_type="HDD",
        health_status="Good"))
    btn2 = hdd.findChild(QPushButton, "cardRescueBtn")
    assert btn2 is not None and btn2.isHidden()
    assert hdd.findChild(QPushButton, "cardImageBtn").isHidden()
    hdd.deleteLater()


def test_details_button_is_lowest_on_every_card(qapp):
    """«Подробности» — последняя слева и у карты, и у диска с советом копировать."""
    from core.device_state_store import DeviceSnapshot
    from ui.widgets.disk_card import DiskCard
    for kind, health in (("Flash", "NoSmart"), ("Flash", "Bad"), ("HDD", "Bad"), ("HDD", "Good")):
        card = DiskCard(DeviceSnapshot(path="/dev/sdx", device_type=kind, health_status="Good"))
        for status in (health, "Good", health):     # кнопки переставляются при смене статуса
            card.update_snapshot(DeviceSnapshot(path="/dev/sdx", device_type=kind,
                                                health_status=status))
            col = card._left_col
            assert col.itemAt(col.count() - 1).widget() is card._details_btn
        card.deleteLater()
