"""core/history_store.py — Persistent History Store (TODO 13.1).

Append-only SQLite store for SMART snapshots, prognosis audit records,
and hardware fault reports.  Designed for:
  - SMART Diff View (TODO 13.2)
  - Confidence Degradation Timeline (TODO 13.5)
  - Diagnostic Bundle Export (TODO 13.3)

Safety invariant: read-only queries only from UI.  No privileged I/O.
Thread safety: all public methods acquire _lock before touching the DB.

DB path: ~/.local/share/diskmanager/history.db
Schema version хранится в таблице schema_meta — миграции только
вперёд и не разрушают данные.
"""

from __future__ import annotations

import datetime
import json
import logging
import sqlite3
import threading
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

_DB_DIR = Path.home() / ".local" / "share" / "diskmanager"
_DB_PATH = _DB_DIR / "history.db"

# Maximum stored snapshots per device (ring-buffer behaviour)
_DEFAULT_MAX_SNAPSHOTS = 200
_MAX_DAILY_ROWS = 3650  # суточные точки старой истории: ~10 лет на диск
# Maximum stored prognosis audit records per device
_DEFAULT_MAX_PROGNOSIS = 100
# Maximum stored recovery sessions per device
_DEFAULT_MAX_RECOVERY = 50
# Maximum stored telemetry samples per device
_DEFAULT_MAX_TELEMETRY = 100000  # ~23 days at 2s interval
# Schema version — increment when adding new tables/columns
_SCHEMA_VERSION = 4


# ---------------------------------------------------------------------------
# DDL
# ---------------------------------------------------------------------------

_DDL = """
PRAGMA journal_mode = WAL;

CREATE TABLE IF NOT EXISTS schema_meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS smart_snapshots (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    device          TEXT    NOT NULL,
    timestamp       TEXT    NOT NULL,           -- ISO-8601 UTC
    health_status   TEXT    NOT NULL,
    temperature_c   REAL,
    power_on_hours  INTEGER,
    attributes_json TEXT    NOT NULL DEFAULT '[]'  -- JSON array of {id, name, raw, failed}
);
CREATE INDEX IF NOT EXISTS idx_snap_device_ts
    ON smart_snapshots(device, timestamp DESC);

-- События из журнала ошибок самого диска. Ключ — серийный номер, а не /dev/sdX:
-- так история переживает смену букв и перенос диска на другой компьютер.
CREATE TABLE IF NOT EXISTS device_error_events (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    serial          TEXT    NOT NULL,
    device          TEXT    NOT NULL,
    error_number    INTEGER,
    lifetime_hours  INTEGER NOT NULL,           -- час наработки диска, когда была ошибка
    description     TEXT    NOT NULL DEFAULT '',
    first_seen      TEXT    NOT NULL,           -- ISO-8601 UTC, когда программа увидела запись
    poh_at_seen     INTEGER,                    -- наработка диска в этот момент
    host_id         TEXT    NOT NULL DEFAULT '',
    UNIQUE(serial, error_number, lifetime_hours)
);

-- Единый журнал проверок: самотесты, скан поверхности, badblocks, скорость,
-- копирование. Ключ — серийный номер: история переживает смену букв и ПК.
CREATE TABLE IF NOT EXISTS device_checks (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    serial        TEXT    NOT NULL,
    device        TEXT    NOT NULL,
    kind          TEXT    NOT NULL,   -- selftest_short|selftest_long|surface_scan|badblocks|benchmark|recovery
    started_at    TEXT    NOT NULL,   -- ISO-8601 UTC (для записей диска — оценка по часам наработки)
    result        TEXT    NOT NULL,   -- passed|failed|aborted|partial|info
    poh           INTEGER,            -- наработка диска в момент проверки
    host_id       TEXT    NOT NULL DEFAULT '',
    source        TEXT    NOT NULL DEFAULT 'app',   -- app | disk (из журнала самого диска)
    dedupe        TEXT,
    metrics_json  TEXT    NOT NULL DEFAULT '{}',
    media_mark    TEXT,             -- метка носителя (карты в ридере), NULL если нет
    UNIQUE(serial, kind, dedupe)
);
CREATE INDEX IF NOT EXISTS idx_checks_serial_kind
    ON device_checks(serial, kind, started_at DESC);

-- Модель и размер диска по серийному номеру: в device_checks их нет,
-- а для старых записей диск может быть уже отключён. Обновляется из
-- снимков SMART; на старой базе таблица создаётся при open().
CREATE TABLE IF NOT EXISTS disk_info (
    serial      TEXT PRIMARY KEY,
    model       TEXT,
    size_bytes  INTEGER,
    updated_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS telemetry_samples (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    device          TEXT    NOT NULL,
    timestamp       TEXT    NOT NULL,           -- ISO-8601 UTC
    read_mbps       REAL    NOT NULL DEFAULT 0.0,
    write_mbps      REAL    NOT NULL DEFAULT 0.0,
    read_iops       REAL    NOT NULL DEFAULT 0.0,
    write_iops      REAL    NOT NULL DEFAULT 0.0,
    util_pct        REAL    NOT NULL DEFAULT 0.0,
    temperature_c   REAL,
    error_marker    BOOLEAN NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_telemetry_device_ts
    ON telemetry_samples(device, timestamp DESC);

CREATE TABLE IF NOT EXISTS prognosis_audit (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    device          TEXT    NOT NULL,
    serial          TEXT,                       -- серийник диска в момент записи
    timestamp       TEXT    NOT NULL,
    risk            TEXT    NOT NULL,
    confidence      INTEGER NOT NULL,
    lifetime_bucket TEXT    NOT NULL,
    factors_json    TEXT    NOT NULL DEFAULT '[]',  -- JSON array of PrognosisFactor dicts
    audit_json      TEXT    NOT NULL DEFAULT '{}'   -- full audit dict from compute_prognosis
);
CREATE INDEX IF NOT EXISTS idx_prog_device_ts
    ON prognosis_audit(device, timestamp DESC);

CREATE TABLE IF NOT EXISTS recovery_sessions (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    device          TEXT    NOT NULL,
    started_at      TEXT    NOT NULL,   -- ISO-8601 UTC
    finished_at     TEXT,               -- NULL while running
    operation       TEXT    NOT NULL,   -- e.g. 'short', 'long', 'conveyance', 'abort'
    outcome         TEXT    NOT NULL DEFAULT 'pending',  -- 'passed'|'failed'|'aborted'|'pending'
    details_json    TEXT    NOT NULL DEFAULT '{}'        -- raw result dict from helper
);
CREATE INDEX IF NOT EXISTS idx_rec_device_ts
    ON recovery_sessions(device, started_at DESC);
"""


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def _usable_serial(serial: Any) -> str:
    """Серийник-ключ истории. Пустой или заведомо шаблонный (все символы
    одинаковые — частые «серийники» поддельных USB) не годится ключом:
    у разных дисков он совпадает и склеивает их историю."""
    s = serial.strip() if isinstance(serial, str) else ""
    if not s or len(set(s)) == 1:
        return ""
    return s


def _host_id() -> str:
    """Короткий отпечаток этого компьютера (хэш machine-id): видно, где диск наблюдался."""
    try:
        import hashlib
        mid = Path("/etc/machine-id").read_text().strip()
        return hashlib.sha256(mid.encode()).hexdigest()[:12]
    except Exception:
        return ""


def _connect(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path), check_same_thread=False)
    # GUI/CLI/MCP параллельно ходят в одну базу — без busy_timeout ловим
    # "database is locked"; synchronous=NORMAL безопасен под WAL.
    conn.execute("PRAGMA busy_timeout = 5000")
    conn.execute("PRAGMA synchronous = NORMAL")
    conn.row_factory = sqlite3.Row
    return conn


# ---------------------------------------------------------------------------
# HistoryStore
# ---------------------------------------------------------------------------

class HistoryStore:
    """Persistent append-only store for SMART history and prognosis audit.

    Usage (singleton pattern — instantiate once in main.py):

        store = HistoryStore()
        store.open()
        ...
        store.append_snapshot(snap)
        store.append_prognosis(snap.path, result)

    All methods are safe to call from any thread.
    """

    def __init__(
        self,
        db_path: Optional[Path] = None,
        max_snapshots: int = _DEFAULT_MAX_SNAPSHOTS,
        max_prognosis: int = _DEFAULT_MAX_PROGNOSIS,
        max_recovery: int = _DEFAULT_MAX_RECOVERY,
        max_telemetry: int = _DEFAULT_MAX_TELEMETRY,
    ) -> None:
        self._db_path = db_path or _DB_PATH
        self._max_snapshots = max_snapshots
        self._max_prognosis = max_prognosis
        self._max_recovery = max_recovery
        self._max_telemetry = max_telemetry
        self._conn: Optional[sqlite3.Connection] = None
        self._lock = threading.Lock()
        self._open_called = False

    # ------------------------------------------------------------------
    # Public properties for configuration (TODO 13.1)
    # ------------------------------------------------------------------
    
    @property
    def max_snapshots(self) -> int:
        """Maximum snapshots per device."""
        return self._max_snapshots
    
    @max_snapshots.setter
    def max_snapshots(self, value: int) -> None:
        self._max_snapshots = value
    
    @property
    def max_prognosis_records(self) -> int:
        """Maximum prognosis records per device."""
        return self._max_prognosis
    
    @max_prognosis_records.setter
    def max_prognosis_records(self, value: int) -> None:
        self._max_prognosis = value
    
    @property
    def max_recovery_sessions(self) -> int:
        """Maximum recovery sessions per device."""
        return self._max_recovery
    
    @max_recovery_sessions.setter
    def max_recovery_sessions(self, value: int) -> None:
        self._max_recovery = value
    
    @property
    def max_telemetry_samples(self) -> int:
        """Maximum telemetry samples per device."""
        return self._max_telemetry
    
    @max_telemetry_samples.setter
    def max_telemetry_samples(self, value: int) -> None:
        self._max_telemetry = value

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def open(self) -> None:
        """Open (or create) the database and apply schema migrations."""
        if self._open_called:
            return
        self._open_called = True
        try:
            self._db_path.parent.mkdir(parents=True, exist_ok=True)
            conn = _connect(self._db_path)
            with conn:
                conn.executescript(_DDL)
                have = {r[1] for r in conn.execute("PRAGMA table_info(smart_snapshots)")}
                for col, ddl in (("serial", "TEXT"), ("ata_error_count", "INTEGER")):
                    if col not in have:
                        try:
                            conn.execute(f"ALTER TABLE smart_snapshots ADD COLUMN {col} {ddl}")
                        except sqlite3.OperationalError:
                            pass  # колонку уже добавил параллельный процесс
                have_prog = {r[1] for r in conn.execute(
                    "PRAGMA table_info(prognosis_audit)")}
                if "serial" not in have_prog:
                    try:
                        conn.execute(
                            "ALTER TABLE prognosis_audit ADD COLUMN serial TEXT")
                    except sqlite3.OperationalError:
                        pass  # колонку уже добавил параллельный процесс
                have_checks = {r[1] for r in conn.execute(
                    "PRAGMA table_info(device_checks)")}
                if "media_mark" not in have_checks:
                    try:
                        conn.execute(
                            "ALTER TABLE device_checks ADD COLUMN media_mark TEXT")
                    except sqlite3.OperationalError:
                        pass  # колонку уже добавил параллельный процесс
                # Record schema version (продвигаем при каждом open —
                # INSERT OR IGNORE оставил бы версию навсегда первой записанной)
                conn.execute(
                    "INSERT OR REPLACE INTO schema_meta(key, value) VALUES (?, ?)",
                    ("schema_version", str(_SCHEMA_VERSION)),
                )
            self._conn = conn
            logger.info("HistoryStore opened: %s", self._db_path)
        except Exception:
            logger.exception("HistoryStore.open failed — history disabled")
            self._conn = None

    def close(self) -> None:
        with self._lock:
            if self._conn:
                try:
                    self._conn.close()
                except Exception as _exc:
                    logger.debug("close: %s", _exc)
                self._conn = None

    @property
    def is_open(self) -> bool:
        return self._conn is not None

    # ------------------------------------------------------------------
    # Write: SMART snapshot
    # ------------------------------------------------------------------

    def append_snapshot(self, snap: Any) -> None:
        """Persist a DeviceSnapshot.  No-op if store is not open.

        Args:
            snap: DeviceSnapshot from core.device_state_store.
        """
        if not self._conn:
            return
        try:
            device = getattr(snap, "path", "") or ""
            if not device:
                return

            attributes_json = json.dumps([
                {
                    "id":     getattr(a, "attr_id", 0),
                    "name":   getattr(a, "name", ""),
                    "raw":    int(getattr(a, "raw", 0)),
                    "failed": bool(getattr(a, "failed", False)),
                }
                for a in getattr(snap, "smart_attributes", [])
            ])

            serial = getattr(snap, "serial", "")
            serial = serial.strip() if isinstance(serial, str) else ""
            error_log = getattr(snap, "error_log", None)
            if not isinstance(error_log, dict):
                error_log = None
            count = error_log.get("count") if error_log else None
            count = count if isinstance(count, int) else None

            with self._lock:
                with self._conn:
                    self._conn.execute(
                        """INSERT INTO smart_snapshots
                           (device, timestamp, health_status, temperature_c,
                            power_on_hours, attributes_json, serial, ata_error_count)
                           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                        (
                            device,
                            _now_iso(),
                            getattr(snap, "health_status", "Unknown"),
                            getattr(snap, "temperature_c", None),
                            getattr(snap, "power_on_hours", None),
                            attributes_json,
                            serial or None,
                            count,
                        ),
                    )
                    usable_serial = _usable_serial(serial)
                    if usable_serial:
                        model = getattr(snap, "model", "")
                        model = model.strip() if isinstance(model, str) else ""
                        size = getattr(snap, "capacity_bytes", None)
                        size = int(size) if isinstance(size, (int, float)) \
                            and not isinstance(size, bool) and size > 0 else None
                        # Пустые поля снимка не затирают известные данные.
                        self._conn.execute(
                            """INSERT INTO disk_info
                               (serial, model, size_bytes, updated_at)
                               VALUES (?, ?, ?, ?)
                               ON CONFLICT(serial) DO UPDATE SET
                                   model      = COALESCE(excluded.model, disk_info.model),
                                   size_bytes = COALESCE(excluded.size_bytes, disk_info.size_bytes),
                                   updated_at = excluded.updated_at""",
                            (usable_serial, model or None, size, _now_iso()))
                        self._import_selftests(usable_serial, device, snap)
                        for e in (error_log or {}).get("entries", []):
                            num = e.get("error_number")
                            # NULL в UNIQUE не дедупит: None -> -1
                            if not isinstance(num, int):
                                num = -1
                            self._conn.execute(
                                """INSERT OR IGNORE INTO device_error_events
                                   (serial, device, error_number, lifetime_hours,
                                    description, first_seen, poh_at_seen, host_id)
                                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                                (usable_serial, device, num,
                                 e["lifetime_hours"], e.get("description", ""),
                                 _now_iso(), getattr(snap, "power_on_hours", None),
                                 _host_id()),
                            )
                self._rotate_snapshots(device)
        except Exception:
            logger.exception("HistoryStore.append_snapshot failed")

    # ------------------------------------------------------------------
    # Write: prognosis audit
    # ------------------------------------------------------------------

    def append_prognosis(self, device: str, result: dict) -> None:
        """Persist a prognosis result dict from compute_prognosis().

        Args:
            device: device path, e.g. '/dev/sda'.
            result: dict returned by compute_prognosis().
        """
        if not self._conn or not device:
            return
        try:
            structured = result.get("structured_factors", [])
            factors_json = json.dumps([
                {
                    "attribute": f.attribute,
                    "label":     f.label,
                    "value":     f.value,
                    "threshold": f.threshold,
                    "weight":    f.weight,
                    "category":  f.category,
                }
                for f in structured
            ])
            audit_json = json.dumps(result.get("audit", {}), default=str)
            serial = self.serial_for(device)

            with self._lock:
                with self._conn:
                    self._conn.execute(
                        """INSERT INTO prognosis_audit
                           (device, serial, timestamp, risk, confidence,
                            lifetime_bucket, factors_json, audit_json)
                           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                        (
                            device,
                            serial or None,
                            _now_iso(),
                            result.get("risk", "Unknown"),
                            int(result.get("confidence", 0)),
                            result.get("lifetime", "Unknown"),
                            factors_json,
                            audit_json,
                        ),
                    )
                self._rotate_prognosis(device)
        except Exception:
            logger.exception("HistoryStore.append_prognosis failed")

    # ------------------------------------------------------------------
    # Read: snapshots
    # ------------------------------------------------------------------

    def snapshots(self, device: str, limit: int = 50) -> list[dict]:
        """Return up to *limit* latest snapshots for *device* (newest first).

        Each row is a plain dict with keys:
          id, device, timestamp, health_status, temperature_c,
          power_on_hours, attributes (parsed list).
        """
        if not self._conn or not device:
            return []
        try:
            with self._lock:
                rows = self._conn.execute(
                    """SELECT id, device, timestamp, health_status,
                              temperature_c, power_on_hours, attributes_json
                       FROM smart_snapshots
                       WHERE device = ?
                       ORDER BY timestamp DESC
                       LIMIT ?""",
                    (device, limit),
                ).fetchall()
            result = []
            for row in rows:
                d = dict(row)
                d["attributes"] = json.loads(d.pop("attributes_json", "[]"))
                result.append(d)
            return result
        except Exception:
            logger.exception("HistoryStore.snapshots query failed")
            return []

    def snapshots_by_serial(self, serial: str, limit: int = 50) -> list[dict]:
        """Snapshots физического диска по серийнику — переживает смену буквы."""
        if not self._conn or not serial:
            return []
        try:
            with self._lock:
                rows = self._conn.execute(
                    """SELECT id, device, timestamp, health_status,
                              temperature_c, power_on_hours, attributes_json
                       FROM smart_snapshots
                       WHERE serial = ?
                       ORDER BY timestamp DESC
                       LIMIT ?""",
                    (serial, limit),
                ).fetchall()
            result = []
            for row in rows:
                d = dict(row)
                d["attributes"] = json.loads(d.pop("attributes_json", "[]"))
                result.append(d)
            return result
        except Exception:
            logger.exception("HistoryStore.snapshots_by_serial query failed")
            return []

    def _import_selftests(self, serial: str, device: str, snap: Any) -> None:
        """Самотесты из журнала диска -> device_checks (дубли отсекает UNIQUE)."""
        log = getattr(snap, "selftest_log", None)
        poh = getattr(snap, "power_on_hours", None)
        if not isinstance(log, list) or not isinstance(poh, int):
            return
        now = datetime.datetime.now(datetime.timezone.utc)
        for e in log:
            kind = e.get("kind", "other")
            if kind not in ("short", "long", "conveyance", "selective"):
                continue
            started = now - datetime.timedelta(hours=max(0, poh - e["lifetime_hours"]))
            passed = e.get("passed")
            self._conn.execute(
                """INSERT OR IGNORE INTO device_checks
                   (serial, device, kind, started_at, result, poh, host_id,
                    source, dedupe, metrics_json)
                   VALUES (?, ?, ?, ?, ?, ?, ?, 'disk', ?, ?)""",
                (serial, device, f"selftest_{kind}", started.isoformat(),
                 "passed" if passed is True else "failed" if passed is False else "info",
                 e["lifetime_hours"], _host_id(),
                 f"{e['lifetime_hours']}:{e.get('num')}:{(e.get('text') or '')[:40]}",
                 json.dumps({"text": e.get("text", ""), "date_estimated": True})))

    def serial_for(self, device: str) -> str:
        """Серийный номер по последнему снимку (для чтения проверок по /dev/sdX)."""
        if not self._conn:
            return ""
        with self._lock:
            row = self._conn.execute(
                "SELECT serial FROM smart_snapshots WHERE device=? AND serial IS NOT NULL "
                "ORDER BY id DESC LIMIT 1", (device,)).fetchone()
        return _usable_serial(row["serial"]) if row else ""

    def first_poh(self, device: str) -> Optional[int]:
        """Минимальная наработка по снимкам — «с какого часа наблюдаем диск»."""
        if not self._conn or not device:
            return None
        try:
            with self._lock:
                row = self._conn.execute(
                    "SELECT MIN(power_on_hours) FROM smart_snapshots "
                    "WHERE device=? AND power_on_hours IS NOT NULL",
                    (device,)).fetchone()
            return row[0] if row else None
        except Exception:
            logger.exception("HistoryStore.first_poh failed")
            return None

    def append_check(self, serial: str, device: str, kind: str, result: str,
                     metrics: Optional[dict] = None, poh: Optional[int] = None,
                     dedupe_window_s: int = 600,
                     dedupe_key: Optional[str] = None,
                     media_mark: Optional[str] = None) -> bool:
        """Записать итог проверки приложения. Повтор того же итога в течение
        dedupe_window_s пропускается (экраны перерисовывают результат).
        dedupe_key (например pid сессии) отсекает дубль навсегда —
        перечитывание файла сессии после перезапуска не создаёт строку."""
        serial = _usable_serial(serial)
        if not self._conn or not serial:
            return False
        mj = json.dumps(metrics or {}, sort_keys=True, ensure_ascii=False)
        mark = media_mark or None
        # dedupe_key — защита сессии: две карты в одном ридере под одним
        # серийником не должны гасить итоги друг друга — метка входит в
        # область уникальности ключа.
        if dedupe_key is not None and mark:
            dedupe_key = f"{dedupe_key}@m:{mark}"
        try:
            with self._lock:
                last = self._conn.execute(
                    "SELECT id, started_at, result, metrics_json, dedupe "
                    "FROM device_checks "
                    "WHERE serial=? AND kind=? AND source='app' "
                    "AND (media_mark IS ? OR media_mark = ?) "
                    "ORDER BY id DESC LIMIT 1",
                    (serial, kind, mark, mark)).fetchone()
                # Итог другого вида ПОСЛЕ last значит: этот вызов —
                # новый прогон, а не перерисовка, окно его не гасит.
                newest = None
                if last:
                    # У карты история идёт по метке через все ридеры —
                    # итог, писавший другой серийник той же карты, тоже
                    # делает этот вызов новым прогоном, а не перерисовкой.
                    if mark:
                        newest = self._conn.execute(
                            "SELECT id FROM device_checks "
                            "WHERE source='app' AND media_mark=? "
                            "ORDER BY id DESC LIMIT 1",
                            (mark,)).fetchone()
                    else:
                        newest = self._conn.execute(
                            "SELECT id FROM device_checks "
                            "WHERE serial=? AND source='app' "
                            "AND media_mark IS NULL "
                            "ORDER BY id DESC LIMIT 1",
                            (serial,)).fetchone()
                intervened = newest is not None \
                    and last is not None and newest["id"] != last["id"]
                # Окно гасит только перерисовки той же сессии: иной
                # dedupe_key — новый прогон, его итог важен (чистая
                # проверка снимает предупреждение о карте). Без ключа
                # окно тоже не трогает проблемные итоги: повторный провал
                # после «passed» — новый факт, а не перерисовка.
                same_session = (dedupe_key is None
                                or last is not None
                                and last["dedupe"] == dedupe_key)
                issue = result in ("failed", "warning", "partial")
                if last and last["result"] == result \
                        and last["metrics_json"] == mj and same_session \
                        and not issue and not intervened:
                    age = (datetime.datetime.now(datetime.timezone.utc) -
                           datetime.datetime.fromisoformat(last["started_at"])).total_seconds()
                    if age < dedupe_window_s:
                        return False
                with self._conn:
                    if dedupe_key is None:
                        self._conn.execute(
                            """INSERT INTO device_checks
                               (serial, device, kind, started_at, result, poh,
                                host_id, source, metrics_json, media_mark)
                               VALUES (?, ?, ?, ?, ?, ?, ?, 'app', ?, ?)""",
                            (serial, device, kind, _now_iso(), result, poh,
                             _host_id(), mj, mark))
                    else:
                        cur = self._conn.execute(
                            """INSERT OR IGNORE INTO device_checks
                               (serial, device, kind, started_at, result, poh,
                                host_id, source, dedupe, metrics_json, media_mark)
                               VALUES (?, ?, ?, ?, ?, ?, ?, 'app', ?, ?, ?)""",
                            (serial, device, kind, _now_iso(), result, poh,
                             _host_id(), dedupe_key, mj, mark))
                        return cur.rowcount > 0
            return True
        except Exception:
            logger.exception("HistoryStore.append_check failed")
            return False

    def checks(self, device: str, kind: Optional[str] = None,
               limit: int = 100,
               media_mark: Optional[str] = None) -> list[dict]:
        """Проверки диска (по серийному номеру), новые первыми.

        У безсерийного ридера итоги пишутся под ``media:<метка>`` — для
        карточки их тоже поднимаем, если передана метка носителя."""
        serial = self.serial_for(device)
        serials = [serial] if serial else []
        if media_mark:
            serials.append(f"media:{media_mark}")
        if not self._conn or not serials:
            return []
        q = ("SELECT * FROM device_checks WHERE serial IN ({})"
             .format(",".join("?" * len(serials))))
        args: list = serials
        if kind:
            q += " AND kind=?"; args.append(kind)
        with self._lock:
            rows = self._conn.execute(q + " ORDER BY started_at DESC LIMIT ?",
                                      (*args, limit)).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            try:
                d["metrics"] = json.loads(d.pop("metrics_json") or "{}")
            except Exception:
                d["metrics"] = {}
            out.append(d)
        return out

    def checks_by_mark(self, media_mark: str, limit: int = 100,
                       kinds=None, exclude_results=None,
                       offset: int = 0) -> list[dict]:
        """Проверки носителя по метке карты (media_mark), новые первыми.

        Пустая метка — не ключ: возвращаем []. Карту «не угадываем"
        по объёму — только точная метка (итерация 2г).
        ``kinds``/``exclude_results`` фильтруют в SQL — лимит страницы
        не может похоронить старый значимый итог под информационными."""
        if not self._conn or not media_mark:
            return []
        sql = ("SELECT * FROM device_checks WHERE media_mark=?")
        params: list = [media_mark]
        if kinds:
            sql += " AND kind IN ({})".format(",".join("?" * len(kinds)))
            params += list(kinds)
        if exclude_results:
            sql += " AND result NOT IN ({})".format(
                ",".join("?" * len(exclude_results)))
            params += list(exclude_results)
        sql += " ORDER BY started_at DESC, id DESC LIMIT ? OFFSET ?"
        params += [limit, offset]
        try:
            with self._lock:
                rows = self._conn.execute(sql, params).fetchall()
            return [self._check_row(r) for r in rows]
        except Exception:
            logger.exception("HistoryStore.checks_by_mark failed")
            return []

    def last_check_by_mark(self, media_mark: str) -> Optional[dict]:
        """Последняя проверка носителя по метке карты или None."""
        rows = self.checks_by_mark(media_mark, limit=1)
        return rows[0] if rows else None

    # ------------------------------------------------------------------
    # Read: all checks (экран истории проверок, R1)
    # ------------------------------------------------------------------

    _ISSUE_RESULTS = ("failed", "warning", "partial", "aborted")

    @staticmethod
    def _check_row(r: sqlite3.Row) -> dict:
        d = dict(r)
        try:
            d["metrics"] = json.loads(d.pop("metrics_json") or "{}")
        except Exception:
            d["metrics"] = {}
        return d

    def all_checks(self, *, serial: Optional[str] = None,
                   kind: Optional[str] = None,
                   since_iso: Optional[str] = None,
                   only_issues: bool = False,
                   limit: int = 500, offset: int = 0) -> list[dict]:
        """Проверки всех дисков, новые первыми. model/size_bytes — из disk_info."""
        if not self._conn:
            return []
        q = """SELECT c.*, di.model AS model, di.size_bytes AS size_bytes
               FROM device_checks c
               LEFT JOIN disk_info di ON di.serial = c.serial
               WHERE 1=1"""
        args: list = []
        if serial:
            q += " AND c.serial=?"; args.append(serial)
        if kind:
            q += " AND c.kind=?"; args.append(kind)
        if since_iso:
            q += " AND c.started_at>=?"; args.append(since_iso)
        if only_issues:
            q += " AND c.result IN ({})".format(
                ",".join("?" * len(self._ISSUE_RESULTS)))
            args.extend(self._ISSUE_RESULTS)
        q += " ORDER BY c.started_at DESC, c.id DESC LIMIT ? OFFSET ?"
        args.extend((limit, offset))
        try:
            with self._lock:
                rows = self._conn.execute(q, args).fetchall()
            return [self._check_row(r) for r in rows]
        except Exception:
            logger.exception("HistoryStore.all_checks failed")
            return []

    def check_by_id(self, check_id: int) -> Optional[dict]:
        """Одна проверка по id (с model/size_bytes из disk_info)."""
        if not self._conn:
            return None
        try:
            with self._lock:
                r = self._conn.execute(
                    """SELECT c.*, di.model AS model, di.size_bytes AS size_bytes
                       FROM device_checks c
                       LEFT JOIN disk_info di ON di.serial = c.serial
                       WHERE c.id=?""",
                    (check_id,)).fetchone()
            return self._check_row(r) if r else None
        except Exception:
            logger.exception("HistoryStore.check_by_id failed")
            return None

    def previous_check(self, row: dict) -> Optional[dict]:
        """Прошлая проверка того же serial и kind, раньше row['started_at']."""
        if not self._conn or not isinstance(row, dict):
            return None
        serial = row.get("serial")
        kind = row.get("kind")
        started = row.get("started_at")
        if not serial or not kind or not started:
            return None
        q = """SELECT c.*, di.model AS model, di.size_bytes AS size_bytes
               FROM device_checks c
               LEFT JOIN disk_info di ON di.serial = c.serial
               WHERE c.serial=? AND c.kind=? AND c.started_at<?"""
        args: list = [serial, kind, started]
        rid = row.get("id")
        if isinstance(rid, int):
            q += " AND c.id!=?"
            args.append(rid)
        q += " ORDER BY c.started_at DESC, c.id DESC LIMIT 1"
        try:
            with self._lock:
                r = self._conn.execute(q, args).fetchone()
            return self._check_row(r) if r else None
        except Exception:
            logger.exception("HistoryStore.previous_check failed")
            return None

    def check_kinds(self) -> list[str]:
        """Все встречающиеся виды проверок — для фильтра «Все проверки»."""
        if not self._conn:
            return []
        try:
            with self._lock:
                rows = self._conn.execute(
                    "SELECT DISTINCT kind FROM device_checks ORDER BY kind"
                ).fetchall()
            return [r["kind"] for r in rows]
        except Exception:
            logger.exception("HistoryStore.check_kinds failed")
            return []

    def checked_disks(self) -> list[dict]:
        """Диски, у которых есть проверки: {serial, model} — для фильтра «Все диски»."""
        if not self._conn:
            return []
        try:
            with self._lock:
                rows = self._conn.execute(
                    """SELECT DISTINCT c.serial AS serial, di.model AS model
                       FROM device_checks c
                       LEFT JOIN disk_info di ON di.serial = c.serial
                       ORDER BY c.serial"""
                ).fetchall()
            return [dict(r) for r in rows]
        except Exception:
            logger.exception("HistoryStore.checked_disks failed")
            return []

    def error_events(self, device: str) -> list[dict]:
        """Записи журнала ошибок диска (по серийному номеру), от старых к новым."""
        if not self._conn:
            return []
        with self._lock:
            row = self._conn.execute(
                "SELECT serial FROM smart_snapshots WHERE device=? AND serial IS NOT NULL "
                "ORDER BY id DESC LIMIT 1", (device,)).fetchone()
            if not row:
                return []
            rows = self._conn.execute(
                "SELECT * FROM device_error_events WHERE serial=? "
                "ORDER BY lifetime_hours, error_number", (row["serial"],)).fetchall()
        return [dict(r) for r in rows]

    def error_count_series(self, device: str, limit: int = 2000) -> list[tuple]:
        """[(timestamp, ata_error_count)] — только моменты, когда счётчик менялся."""
        if not self._conn:
            return []
        with self._lock:
            rows = self._conn.execute(
                "SELECT timestamp, ata_error_count FROM smart_snapshots "
                "WHERE device=? AND ata_error_count IS NOT NULL "
                "ORDER BY id DESC LIMIT ?", (device, limit)).fetchall()
        out: list[tuple] = []
        for r in reversed(rows):
            if not out or out[-1][1] != r["ata_error_count"]:
                out.append((r["timestamp"], r["ata_error_count"]))
        return out

    def latest_two_snapshots(self, device: str) -> tuple[dict | None, dict | None]:
        """Return (latest, previous) snapshots for *device*, or (None, None)."""
        rows = self.snapshots(device, limit=2)
        latest   = rows[0] if len(rows) > 0 else None
        previous = rows[1] if len(rows) > 1 else None
        return latest, previous

    # ------------------------------------------------------------------
    # Read: prognosis
    # ------------------------------------------------------------------

    def prognosis_history(self, device: str, limit: int = 50) -> list[dict]:
        """Return up to *limit* latest prognosis records for *device* (newest first).

        Each row is a plain dict with keys:
          id, device, timestamp, risk, confidence, lifetime_bucket,
          factors (parsed list), audit (parsed dict).
        """
        if not self._conn or not device:
            return []
        try:
            with self._lock:
                rows = self._conn.execute(
                    """SELECT id, device, timestamp, risk, confidence,
                              lifetime_bucket, factors_json, audit_json
                       FROM prognosis_audit
                       WHERE device = ?
                       ORDER BY timestamp DESC
                       LIMIT ?""",
                    (device, limit),
                ).fetchall()
            result = []
            for row in rows:
                d = dict(row)
                d["factors"] = json.loads(d.pop("factors_json", "[]"))
                d["audit"]   = json.loads(d.pop("audit_json",   "{}"))
                result.append(d)
            return result
        except Exception:
            logger.exception("HistoryStore.prognosis_history query failed")
            return []

    def prognosis_history_by_serial(self, serial: str,
                                    limit: int = 50) -> list[dict]:
        """Прогнозы физического диска по серийнику — переживает смену буквы."""
        if not self._conn or not serial:
            return []
        try:
            with self._lock:
                rows = self._conn.execute(
                    """SELECT id, device, timestamp, risk, confidence,
                              lifetime_bucket, factors_json, audit_json
                       FROM prognosis_audit
                       WHERE serial = ?
                       ORDER BY timestamp DESC
                       LIMIT ?""",
                    (serial, limit),
                ).fetchall()
            result = []
            for row in rows:
                d = dict(row)
                d["factors"] = json.loads(d.pop("factors_json", "[]"))
                d["audit"]   = json.loads(d.pop("audit_json",   "{}"))
                result.append(d)
            return result
        except Exception:
            logger.exception(
                "HistoryStore.prognosis_history_by_serial query failed")
            return []

    # ------------------------------------------------------------------
    # Write: recovery session
    # ------------------------------------------------------------------

    def append_recovery_session(
        self,
        device: str,
        operation: str,
        outcome: str,
        details: dict | None = None,
        started_at: str | None = None,
        finished_at: str | None = None,
    ) -> None:
        """Persist a completed (or aborted) recovery/selftest session.

        Args:
            device:      device path, e.g. '/dev/sda'.
            operation:   'short' | 'long' | 'conveyance' | 'abort' | free text.
            outcome:     'passed' | 'failed' | 'aborted' | 'pending'.
            details:     raw result dict from the helper (optional).
            started_at:  ISO-8601 UTC string; defaults to now().
            finished_at: ISO-8601 UTC string; defaults to now().
        """
        if not self._conn or not device:
            return
        try:
            now = _now_iso()
            with self._lock:
                with self._conn:
                    self._conn.execute(
                        """INSERT INTO recovery_sessions
                           (device, started_at, finished_at, operation, outcome, details_json)
                           VALUES (?, ?, ?, ?, ?, ?)""",
                        (
                            device,
                            started_at or now,
                            finished_at or now,
                            operation,
                            outcome,
                            json.dumps(details or {}, default=str),
                        ),
                    )
                self._rotate_recovery(device)
        except Exception:
            logger.exception("HistoryStore.append_recovery_session failed")

    # ------------------------------------------------------------------
    # Read: recovery sessions
    # ------------------------------------------------------------------

    def recovery_sessions(
        self, device: str, limit: int = 20
    ) -> list[dict]:
        """Return up to *limit* latest recovery sessions for *device* (newest first).

        Each row is a plain dict:
          id, device, started_at, finished_at, operation, outcome, details.
        """
        if not self._conn or not device:
            return []
        try:
            with self._lock:
                rows = self._conn.execute(
                    """SELECT id, device, started_at, finished_at,
                              operation, outcome, details_json
                       FROM recovery_sessions
                       WHERE device = ?
                       ORDER BY started_at DESC
                       LIMIT ?""",
                    (device, limit),
                ).fetchall()
            result = []
            for row in rows:
                d = dict(row)
                d["details"] = json.loads(d.pop("details_json", "{}"))
                result.append(d)
            return result
        except Exception:
            logger.exception("HistoryStore.recovery_sessions query failed")
            return []

    def snapshot_history(self, device: str, limit: int = 50) -> list[dict]:
        """Alias for snapshots() — used by DiagnosticBundle."""
        return self.snapshots(device, limit=limit)

    # ------------------------------------------------------------------
    # Read: device list
    # ------------------------------------------------------------------

    def known_devices(self) -> list[str]:
        """Return sorted list of device paths that have history records."""
        if not self._conn:
            return []
        try:
            with self._lock:
                rows = self._conn.execute(
                    "SELECT DISTINCT device FROM smart_snapshots ORDER BY device"
                ).fetchall()
            return [r["device"] for r in rows]
        except Exception:
            logger.exception("HistoryStore.known_devices failed")
            return []

    # ------------------------------------------------------------------
    # Internal: rotation (ring-buffer)
    # ------------------------------------------------------------------

    def _rotate_snapshots(self, device: str) -> None:
        """Свежие max_snapshots снимков хранятся все, более старые прореживаются
        до одного в сутки — так многомесячный тренд не стирается подробной
        свежей историей. Жёсткий потолок — _MAX_DAILY_ROWS суточных точек."""
        try:
            with self._conn:
                self._conn.execute(
                    """DELETE FROM smart_snapshots
                       WHERE device = ?
                         AND id NOT IN (
                             SELECT id FROM smart_snapshots
                             WHERE device = ?
                             ORDER BY timestamp DESC
                             LIMIT ?
                         )
                         AND id NOT IN (
                             SELECT MIN(id) FROM smart_snapshots
                             WHERE device = ?
                             GROUP BY substr(timestamp, 1, 10)
                         )""",
                    (device, device, self._max_snapshots, device),
                )
                self._conn.execute(
                    """DELETE FROM smart_snapshots
                       WHERE device = ?
                         AND id NOT IN (
                             SELECT id FROM smart_snapshots
                             WHERE device = ?
                             ORDER BY timestamp DESC
                             LIMIT ?
                         )""",
                    (device, device, self._max_snapshots + _MAX_DAILY_ROWS),
                )
        except Exception:
            logger.exception("HistoryStore._rotate_snapshots failed")

    def _rotate_prognosis(self, device: str) -> None:
        """Свежие max_prognosis записей — все, старше — одна в сутки (как у
        снимков): почасовая запись не должна стирать историю за ~4 дня."""
        try:
            with self._conn:
                self._conn.execute(
                    """DELETE FROM prognosis_audit
                       WHERE device = ?
                         AND id NOT IN (
                             SELECT id FROM prognosis_audit
                             WHERE device = ?
                             ORDER BY timestamp DESC
                             LIMIT ?
                         )
                         AND id NOT IN (
                             SELECT MIN(id) FROM prognosis_audit
                             WHERE device = ?
                             GROUP BY substr(timestamp, 1, 10)
                         )""",
                    (device, device, self._max_prognosis, device),
                )
                self._conn.execute(
                    """DELETE FROM prognosis_audit
                       WHERE device = ?
                         AND id NOT IN (
                             SELECT id FROM prognosis_audit
                             WHERE device = ?
                             ORDER BY timestamp DESC
                             LIMIT ?
                         )""",
                    (device, device, self._max_prognosis + _MAX_DAILY_ROWS),
                )
        except Exception:
            logger.exception("HistoryStore._rotate_prognosis failed")

    def _rotate_recovery(self, device: str) -> None:
        """Keep at most _max_recovery rows per device."""
        try:
            with self._conn:
                self._conn.execute(
                    """DELETE FROM recovery_sessions
                       WHERE device = ?
                         AND id NOT IN (
                             SELECT id FROM recovery_sessions
                             WHERE device = ?
                             ORDER BY started_at DESC
                             LIMIT ?
                         )""",
                    (device, device, self._max_recovery),
                )
        except Exception:
            logger.exception("HistoryStore._rotate_recovery failed")

    # ------------------------------------------------------------------
    # Write: Telemetry samples
    # ------------------------------------------------------------------

    def append_telemetry_sample(self, device: str, sample: Any) -> None:
        """Persist a telemetry sample.  No-op if store is not open.

        Args:
            device: device path, e.g. '/dev/sda'.
            sample: TelemetrySample from core.telemetry_buffer.
        """
        if not self._conn or not device:
            return
        try:
            with self._lock:
                with self._conn:
                    self._conn.execute(
                        """INSERT INTO telemetry_samples
                           (device, timestamp, read_mbps, write_mbps,
                            read_iops, write_iops, util_pct, temperature_c, error_marker)
                           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        (
                            device,
                            _now_iso(),
                            getattr(sample, "read_mbps", 0.0),
                            getattr(sample, "write_mbps", 0.0),
                            getattr(sample, "read_iops", 0.0),
                            getattr(sample, "write_iops", 0.0),
                            getattr(sample, "util_pct", 0.0),
                            getattr(sample, "temperature_c", None),
                            bool(getattr(sample, "error_marker", False)),
                        ),
                    )
                self._rotate_telemetry(device)
        except Exception:
            logger.exception("HistoryStore.append_telemetry_sample failed")

    # ------------------------------------------------------------------
    # Read: Telemetry samples
    # ------------------------------------------------------------------

    def telemetry_samples(self, device: str, 
                          start_time: str | None = None,
                          end_time: str | None = None,
                          limit: int = 1000) -> list[dict]:
        """Return up to *limit* latest telemetry samples for *device* (newest first).

        Args:
            device: device path, e.g. '/dev/sda'.
            start_time: ISO-8601 UTC start time (optional).
            end_time: ISO-8601 UTC end time (optional).
            limit: maximum number of samples to return.

        Each row is a plain dict with keys:
            id, device, timestamp, read_mbps, write_mbps, read_iops,
            write_iops, util_pct, temperature_c, error_marker.
        """
        if not self._conn or not device:
            return []
        try:
            with self._lock:
                query = """SELECT id, device, timestamp, read_mbps, write_mbps,
                              read_iops, write_iops, util_pct, temperature_c, error_marker
                       FROM telemetry_samples
                       WHERE device = ?"""
                params = [device]
                
                if start_time:
                    query += " AND timestamp >= ?"
                    params.append(start_time)
                if end_time:
                    query += " AND timestamp <= ?"
                    params.append(end_time)
                
                query += " ORDER BY timestamp DESC LIMIT ?"
                params.append(limit)
                
                rows = self._conn.execute(query, params).fetchall()
            
            return [dict(row) for row in rows]
        except Exception:
            logger.exception("HistoryStore.telemetry_samples query failed")
            return []

    def telemetry_aggregates(self, device: str,
                           start_time: str, end_time: str,
                           interval_minutes: int = 5) -> list[dict]:
        """Return aggregated telemetry data for *device* in *interval_minutes* buckets.

        Args:
            device: device path, e.g. '/dev/sda'.
            start_time: ISO-8601 UTC start time.
            end_time: ISO-8601 UTC end time.
            interval_minutes: bucket size in minutes.

        Returns list of dicts with aggregated metrics per interval.
        """
        if not self._conn or not device:
            return []
        try:
            with self._lock:
                # Timestamps are ISO-8601 strings; group by integer bucket
                # number derived from epoch seconds (strftime('%s', ...) parses
                # ISO text).  The previous GROUP BY treated ISO text as unix
                # epoch and collapsed everything into a single NULL bucket.
                query = """
                    SELECT
                        MIN(timestamp) AS bucket_time,
                        AVG(read_mbps) as avg_read_mbps,
                        AVG(write_mbps) as avg_write_mbps,
                        AVG(read_iops) as avg_read_iops,
                        AVG(write_iops) as avg_write_iops,
                        AVG(util_pct) as avg_util_pct,
                        AVG(temperature_c) as avg_temperature_c,
                        COUNT(*) as sample_count,
                        MAX(error_marker) as has_error
                    FROM telemetry_samples
                    WHERE device = ? AND timestamp >= ? AND timestamp <= ?
                    GROUP BY CAST(strftime('%s', timestamp) AS INTEGER) / (? * 60)
                    ORDER BY bucket_time
                """

                rows = self._conn.execute(query,
                    (device, start_time, end_time, interval_minutes)).fetchall()
                
                result = []
                for row in rows:
                    result.append({
                        'bucket_time': row['bucket_time'],
                        'avg_read_mbps': row['avg_read_mbps'] or 0.0,
                        'avg_write_mbps': row['avg_write_mbps'] or 0.0,
                        'avg_read_iops': row['avg_read_iops'] or 0.0,
                        'avg_write_iops': row['avg_write_iops'] or 0.0,
                        'avg_util_pct': row['avg_util_pct'] or 0.0,
                        'avg_temperature_c': row['avg_temperature_c'],
                        'sample_count': row['sample_count'],
                        'has_error': bool(row['has_error'])
                    })
                
                return result
        except Exception:
            logger.exception("HistoryStore.telemetry_aggregates failed")
            return []

    def export_telemetry_csv(self, device: str, 
                           start_time: str, end_time: str,
                           path: Path) -> None:
        """Export telemetry samples to CSV file.

        Args:
            device: device path, e.g. '/dev/sda'.
            start_time: ISO-8601 UTC start time.
            end_time: ISO-8601 UTC end time.
            path: output CSV file path.
        """
        if not self._conn or not device:
            return
        try:
            samples = self.telemetry_samples(device, start_time, end_time, limit=50000)
            if not samples:
                logger.warning("No telemetry samples to export for device %s", device)
                return
            
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, 'w', encoding='utf-8', newline='') as f:
                import csv
                writer = csv.writer(f)
                
                # Header
                writer.writerow([
                    'timestamp', 'device', 'read_mbps', 'write_mbps',
                    'read_iops', 'write_iops', 'util_pct', 'temperature_c', 'error_marker'
                ])
                
                # Data
                for sample in samples:
                    writer.writerow([
                        sample['timestamp'],
                        sample['device'],
                        sample['read_mbps'],
                        sample['write_mbps'],
                        sample['read_iops'],
                        sample['write_iops'],
                        sample['util_pct'],
                        sample['temperature_c'],
                        sample['error_marker']
                    ])
                
            logger.info("Exported %d telemetry samples to %s", len(samples), path)
        except Exception:
            logger.exception("HistoryStore.export_telemetry_csv failed")

    def cleanup_old_telemetry(self, days_to_keep: int = 30) -> int:
        """Delete telemetry samples older than *days_to_keep* days.

        Args:
            days_to_keep: number of days to keep samples for.

        Returns:
            Number of deleted rows.
        """
        if not self._conn:
            return 0
        try:
            cutoff = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=days_to_keep)
            cutoff_iso = cutoff.isoformat()
            
            with self._lock:
                cursor = self._conn.execute(
                    "DELETE FROM telemetry_samples WHERE timestamp < ?",
                    (cutoff_iso,)
                )
                deleted = cursor.rowcount
                logger.info("Cleaned up %d old telemetry samples (older than %d days)", deleted, days_to_keep)
                return deleted
        except Exception:
            logger.exception("HistoryStore.cleanup_old_telemetry failed")
            return 0

    # ------------------------------------------------------------------
    # Internal: rotation (ring-buffer)
    # ------------------------------------------------------------------

    def _rotate_telemetry(self, device: str) -> None:
        """Keep at most _max_telemetry rows per device — delete oldest excess."""
        try:
            with self._conn:
                self._conn.execute(
                    """DELETE FROM telemetry_samples
                       WHERE device = ?
                         AND id NOT IN (
                             SELECT id FROM telemetry_samples
                             WHERE device = ?
                             ORDER BY timestamp DESC
                             LIMIT ?
                         )""",
                    (device, device, self._max_telemetry),
                )
        except Exception:
            logger.exception("HistoryStore._rotate_telemetry failed")
