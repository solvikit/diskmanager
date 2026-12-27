#!/usr/bin/env python3
"""cli/diskmanager_cli.py — Read-only CLI Companion (TODO 10.8).

Provides a non-interactive, read-only command-line interface to the
DiskManager data stores.  All output is read from:
  - HistoryStore (SQLite): SMART snapshots, prognosis audit, recovery sessions.
  - AppConfig (INI): current settings.

No privileged I/O.  No write operations.  No Qt dependency.
Designed for scripting, cron jobs, SSH sessions, and CI health checks.

Usage:
    python3 -m cli.diskmanager_cli --help
    python3 -m cli.diskmanager_cli status
    python3 -m cli.diskmanager_cli status --device /dev/sda
    python3 -m cli.diskmanager_cli history --device /dev/sda [--limit 10]
    python3 -m cli.diskmanager_cli prognosis --device /dev/sda [--limit 5]
    python3 -m cli.diskmanager_cli recovery --device /dev/sda [--limit 10]
    python3 -m cli.diskmanager_cli devices
    python3 -m cli.diskmanager_cli export --device /dev/sda --output bundle.zip
    python3 -m cli.diskmanager_cli config

Output formats: human-readable (default) or --json for machine-readable.
Exit codes: 0=OK, 1=error/failure detected, 2=no data/store unavailable.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Optional

# Add project root to path when run directly
_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

# ---------------------------------------------------------------------------
# Lazy imports (avoid Qt and heavy modules at startup)
# ---------------------------------------------------------------------------

def _get_history_store():
    from core.history_store import HistoryStore
    hs = HistoryStore()
    hs.open()
    return hs


def _get_app_config():
    from core.app_config import AppConfig
    return AppConfig()


# ---------------------------------------------------------------------------
# Formatters
# ---------------------------------------------------------------------------

_HEALTH_ICONS = {
    "Good":    "✅",
    "Caution": "⚠️ ",
    "Failed":  "❌",
    "Unknown": "❓",
}

_OUTCOME_ICONS = {
    "passed":  "✅",
    "failed":  "❌",
    "aborted": "⚠️ ",
    "pending": "⏳",
}

_RISK_ICONS = {
    "Low":      "🟢",
    "Moderate": "🟡",
    "High":     "🟠",
    "Critical": "🔴",
    "Unknown":  "❓",
}


def _fmt_ts(ts: str) -> str:
    from core.freshness import local_time
    return local_time(ts, seconds=True) if ts else "—"


_STALE_FACTOR = 3  # last_seen older than 3× polling interval ⇒ stale


def _monitoring_interval_s() -> int:
    """Polling interval from config (falls back to the 300s default)."""
    try:
        return max(1, int(_get_app_config().interval_seconds))
    except Exception:
        return 300


def _is_stale(ts: str, interval_s: int) -> bool:
    """True when the snapshot timestamp is older than 3×interval (or invalid)."""
    if not ts:
        return True
    try:
        from datetime import datetime, timezone
        t = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
        if t.tzinfo is None:
            t = t.replace(tzinfo=timezone.utc)
        age = (datetime.now(timezone.utc) - t).total_seconds()
        return age > _STALE_FACTOR * interval_s
    except Exception:
        return True


def _icon(table: dict, key: str) -> str:
    """Icon prefix for a live terminal; empty in files, pipes and cron."""
    return f"{table.get(key, '?')} " if sys.stdout.isatty() else ""


def _fmt_health(h: str) -> str:
    return f"{_icon(_HEALTH_ICONS, h)}{h}"


def _fmt_risk(r: str) -> str:
    return f"{_icon(_RISK_ICONS, r)}{r}"


def _print_json(obj: Any) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=2, default=str))


def _print_table(headers: list[str], rows: list[list[str]], col_widths: list[int]) -> None:
    fmt = "  ".join(f"{{:<{w}}}" for w in col_widths)
    sep = "  ".join("-" * w for w in col_widths)
    print(fmt.format(*headers))
    print(sep)
    for row in rows:
        print(fmt.format(*[str(c)[:w] for c, w in zip(row, col_widths)]))


# ---------------------------------------------------------------------------
# Command: devices
# ---------------------------------------------------------------------------

def cmd_devices(args: argparse.Namespace) -> int:
    try:
        hs = _get_history_store()
    except Exception as exc:
        print(f"ERROR: Cannot open HistoryStore: {exc}", file=sys.stderr)
        return 2

    devices = hs.known_devices()
    if not devices:
        print("No devices found in history store.")
        return 2

    interval = _monitoring_interval_s()
    details = []
    for d in devices:
        snaps = hs.snapshots(d, limit=1)
        snap = snaps[0] if snaps else None
        ts = snap.get("timestamp", "") if snap else ""
        details.append({
            "device": d,
            "health": snap["health_status"] if snap else "Unknown",
            "last_seen": ts,
            "stale": _is_stale(ts, interval),
        })

    if args.json:
        _print_json({"devices": devices, "details": details})
    else:
        print(f"Known devices ({len(devices)}):")
        for r in details:
            stale_mark = "  [STALE]" if r["stale"] else ""
            print(f"  {r['device']:<20}  {_fmt_health(r['health'])}{stale_mark}")

    return 0


# ---------------------------------------------------------------------------
# Command: status
# ---------------------------------------------------------------------------

def cmd_status(args: argparse.Namespace) -> int:
    try:
        hs = _get_history_store()
    except Exception as exc:
        print(f"ERROR: Cannot open HistoryStore: {exc}", file=sys.stderr)
        return 2

    devices = [args.device] if args.device else hs.known_devices()
    if not devices:
        print("No devices found.")
        return 2

    interval = _monitoring_interval_s()
    exit_code = 0
    results = []
    for dev in devices:
        snaps = hs.snapshots(dev, limit=1)
        prog = hs.prognosis_history(dev, limit=1)
        snap = snaps[0] if snaps else None
        prog_row = prog[0] if prog else None

        health = snap["health_status"] if snap else "Unknown"
        temp = f"{snap['temperature_c']:.0f}°C" if snap and snap.get("temperature_c") else "—"
        poh = f"{snap['power_on_hours']}h" if snap and snap.get("power_on_hours") else "—"
        risk = prog_row["risk"] if prog_row else "Unknown"
        conf = f"{prog_row['confidence']}%" if prog_row else "—"
        raw_ts = snap["timestamp"] if snap else ""
        ts = _fmt_ts(raw_ts)
        stale = _is_stale(raw_ts, interval)

        if health in ("Failed", "Critical") or risk in ("Critical", "High"):
            exit_code = 1

        results.append({
            "device": dev, "health": health, "risk": risk,
            "confidence": conf, "temp": temp, "power_on_hours": poh,
            "last_seen": ts, "stale": stale,
        })

    if args.json:
        _print_json(results)
    else:
        _print_table(
            ["Device", "Health", "Risk", "Confidence", "Temp", "POH", "Last seen", "Stale"],
            [[r["device"], _fmt_health(r["health"]), _fmt_risk(r["risk"]),
              r["confidence"], r["temp"], r["power_on_hours"], r["last_seen"],
              "yes" if r["stale"] else "—"]
             for r in results],
            [20, 14, 14, 11, 8, 8, 19, 5],
        )
        if all(r["stale"] for r in results):
            seen = [r["last_seen"] for r in results if r["last_seen"] != "—"]
            since = f" since {max(seen)}" if seen else ""
            print(f"WARNING: data is stale: DiskManager has not updated it{since}. "
                  "Start DiskManager to refresh.", file=sys.stderr)

    return exit_code


# ---------------------------------------------------------------------------
# Command: history
# ---------------------------------------------------------------------------

def cmd_history(args: argparse.Namespace) -> int:
    if not args.device:
        print("ERROR: --device is required for history command.", file=sys.stderr)
        return 1
    try:
        hs = _get_history_store()
    except Exception as exc:
        print(f"ERROR: Cannot open HistoryStore: {exc}", file=sys.stderr)
        return 2

    rows = hs.snapshots(args.device, limit=args.limit)
    if not rows:
        print(f"No SMART history for {args.device}.")
        return 2

    if args.json:
        _print_json(rows)
    else:
        print(f"SMART history for {args.device} (last {len(rows)} records):")
        _print_table(
            ["Timestamp", "Health", "Temp", "POH", "Attributes"],
            [[
                _fmt_ts(r["timestamp"]),
                _fmt_health(r["health_status"]),
                f"{r['temperature_c']:.0f}°C" if r.get("temperature_c") else "—",
                f"{r['power_on_hours']}h" if r.get("power_on_hours") else "—",
                str(len(r.get("attributes", []))),
            ] for r in rows],
            [19, 14, 7, 8, 10],
        )

    return 0


# ---------------------------------------------------------------------------
# Command: prognosis
# ---------------------------------------------------------------------------

def cmd_errors(args: argparse.Namespace) -> int:
    """Журнал ошибок самого диска + растёт ли счётчик (по серийному номеру)."""
    try:
        hs = _get_history_store()
    except Exception as exc:
        print(f"ERROR: Cannot open HistoryStore: {exc}", file=sys.stderr)
        return 2

    events = hs.error_events(args.device)
    series = hs.error_count_series(args.device)
    first_poh = hs.first_poh(args.device)
    for e in events:
        # Ошибка раньше первого нашего снимка — случилась до наблюдения (другой ПК/период)
        e["before_observation"] = first_poh is not None and e["lifetime_hours"] < first_poh

    if args.json:
        _print_json({"events": events, "count_series": series})
        return 0 if events or series else 2
    if not events and not series:
        print(f"No disk error log recorded for {args.device} yet "
              "(it fills in on the next SMART poll).")
        return 2
    if series:
        print(f"Error counter on the disk: {series[-1][1]} "
              f"(changes seen: {len(series) - 1}, since {_fmt_ts(series[0][0])})")
        if len(series) > 1 and series[-1][1] > series[0][1]:
            print(f"  GROWING: {series[0][1]} -> {series[-1][1]}")
    rows = [[f"{e['lifetime_hours']}h", str(e.get("error_number") or "—"),
             "before monitoring" if e["before_observation"] else "while monitored",
             (e.get("description") or "")[:60]] for e in events]
    if rows:
        _print_table(["Disk hour", "#", "When", "What"], rows, [10, 6, 18, 60])
    return 0


def cmd_checks(args: argparse.Namespace) -> int:
    """История проверок диска (самотесты, поверхность, badblocks, скорость, копирование)."""
    from core.check_kinds import kind_title
    try:
        hs = _get_history_store()
    except Exception as exc:
        print(f"ERROR: Cannot open HistoryStore: {exc}", file=sys.stderr)
        return 2
    from core.check_recorder import diff_latest
    rows = hs.checks(args.device, kind=args.kind, limit=args.limit)
    if not rows:
        print(f"No checks recorded for {args.device} yet.")
        return 2
    kinds = sorted({r["kind"] for r in rows})
    diffs = {k: diff_latest([r for r in rows if r["kind"] == k]) for k in kinds}
    if args.json:
        _print_json({"checks": rows, "changes": diffs})
        return 0
    _print_table(
        ["Date", "Check", "Result", "Disk hour", "Source"],
        [[_fmt_ts(r["started_at"]) + ("~" if r["source"] == "disk" else ""),
          kind_title(r["kind"]),
          r["result"], str(r["poh"] or "—"), r["source"]] for r in rows],
        [20, 18, 9, 10, 7])
    print("\n~ date estimated from the disk's own log (hours of operation)")
    for k, d in diffs.items():
        if d.get("changes"):
            ch = ", ".join(f"{m}: {v['prev']} -> {v['now']}" for m, v in d["changes"].items())
            print(f"Change since previous {k}: {ch}")
    return 0


def cmd_prognosis(args: argparse.Namespace) -> int:
    if not args.device:
        print("ERROR: --device is required for prognosis command.", file=sys.stderr)
        return 1
    try:
        hs = _get_history_store()
    except Exception as exc:
        print(f"ERROR: Cannot open HistoryStore: {exc}", file=sys.stderr)
        return 2

    rows = hs.prognosis_history(args.device, limit=args.limit)
    if not rows:
        print(f"No prognosis history for {args.device}.")
        return 2

    if args.json:
        _print_json(rows)
    else:
        print(f"Prognosis history for {args.device} (last {len(rows)} records):")
        _print_table(
            ["Timestamp", "Risk", "Confidence", "Lifetime"],
            [[
                _fmt_ts(r["timestamp"]),
                _fmt_risk(r["risk"]),
                f"{r['confidence']}%",
                r.get("lifetime_bucket", "—"),
            ] for r in rows],
            [19, 14, 11, 15],
        )

    # Exit 1 if latest prognosis is High/Critical
    latest_risk = rows[0].get("risk", "Unknown") if rows else "Unknown"
    return 1 if latest_risk in ("High", "Critical") else 0


# ---------------------------------------------------------------------------
# Command: recovery
# ---------------------------------------------------------------------------

def cmd_recovery(args: argparse.Namespace) -> int:
    if not args.device:
        print("ERROR: --device is required for recovery command.", file=sys.stderr)
        return 1
    try:
        hs = _get_history_store()
    except Exception as exc:
        print(f"ERROR: Cannot open HistoryStore: {exc}", file=sys.stderr)
        return 2

    rows = hs.recovery_sessions(args.device, limit=args.limit)
    if not rows:
        print(f"No recovery sessions for {args.device}.")
        return 2

    if args.json:
        _print_json(rows)
    else:
        print(f"Recovery sessions for {args.device} (last {len(rows)} records):")
        _print_table(
            ["Started", "Operation", "Outcome", "Duration"],
            [[
                _fmt_ts(r.get("started_at", "")),
                r.get("operation", "—"),
                f"{_icon(_OUTCOME_ICONS, r.get('outcome', ''))}{r.get('outcome', '—')}",
                _duration_str(r.get("started_at", ""), r.get("finished_at")),
            ] for r in rows],
            [19, 14, 14, 12],
        )

    return 0


def _duration_str(started: str, finished: Optional[str]) -> str:
    if not finished or not started:
        return "—"
    try:
        from datetime import datetime
        s = datetime.fromisoformat(started.replace("Z", "+00:00"))
        f = datetime.fromisoformat(finished.replace("Z", "+00:00"))
        delta = int((f - s).total_seconds())
        if delta < 0:
            return "—"
        if delta < 60:
            return f"{delta}s"
        if delta < 3600:
            return f"{delta // 60}m"
        return f"{delta // 3600}h {(delta % 3600) // 60}m"
    except Exception:
        return "—"


# ---------------------------------------------------------------------------
# Command: export
# ---------------------------------------------------------------------------

def cmd_export(args: argparse.Namespace) -> int:
    if not args.device:
        print("ERROR: --device is required for export command.", file=sys.stderr)
        return 1
    if not args.output:
        print("ERROR: --output path is required for export command.", file=sys.stderr)
        return 1
    try:
        hs = _get_history_store()
        from core.diagnostic_bundle import DiagnosticBundle
        bundle = DiagnosticBundle(args.device, history_store=hs)
        bundle.save(args.output)
        size = Path(args.output).stat().st_size
        print(f"Exported diagnostic bundle: {args.output} ({size} bytes)")
        return 0
    except Exception as exc:
        print(f"ERROR: Export failed: {exc}", file=sys.stderr)
        return 1


# ---------------------------------------------------------------------------
# Command: config
# ---------------------------------------------------------------------------

def cmd_config(args: argparse.Namespace) -> int:
    try:
        cfg = _get_app_config()
    except Exception as exc:
        print(f"ERROR: Cannot load AppConfig: {exc}", file=sys.stderr)
        return 2

    from core.app_config import _DEFAULTS
    output: dict[str, dict] = {}
    for section, keys in _DEFAULTS.items():
        output[section] = {}
        for key in keys:
            output[section][key] = cfg.get(section, key)

    if args.json:
        _print_json(output)
    else:
        for section, keys in output.items():
            print(f"\n[{section}]")
            for k, v in keys.items():
                print(f"  {k:<35} = {v}")

    return 0


# ---------------------------------------------------------------------------
# Argument parser
# ---------------------------------------------------------------------------

def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="diskmanager-cli",
        description="DiskManager Read-only CLI Companion (TODO 10.8). "
                    "All operations are read-only; no privileged I/O.",
    )
    p.add_argument("--json", action="store_true", help="Output in JSON format")
    sub = p.add_subparsers(dest="command", metavar="COMMAND")

    # devices
    sub.add_parser("devices", help="List all known devices from history store")

    # status
    sp = sub.add_parser("status", help="Show current health & prognosis status")
    sp.add_argument("--device", metavar="PATH", help="Filter by device path (e.g. /dev/sda)")

    # history
    sp = sub.add_parser("history", help="Show SMART snapshot history for a device")
    sp.add_argument("--device", required=True, metavar="PATH")
    sp.add_argument("--limit", type=int, default=10, metavar="N")

    # prognosis
    sp = sub.add_parser("errors", help="Show the disk's own error log and whether it grows")
    sp.add_argument("--device", required=True)

    sp = sub.add_parser("checks", help="History of tests run on a disk, with change since previous run")
    sp.add_argument("--device", required=True)
    sp.add_argument("--kind", default=None)
    sp.add_argument("--limit", type=int, default=50)

    sp = sub.add_parser("prognosis", help="Show prognosis audit history for a device")
    sp.add_argument("--device", required=True, metavar="PATH")
    sp.add_argument("--limit", type=int, default=5, metavar="N")

    # recovery
    sp = sub.add_parser("recovery", help="Show recovery session history for a device")
    sp.add_argument("--device", required=True, metavar="PATH")
    sp.add_argument("--limit", type=int, default=10, metavar="N")

    # export
    sp = sub.add_parser("export", help="Export diagnostic bundle to ZIP")
    sp.add_argument("--device", required=True, metavar="PATH")
    sp.add_argument("--output", required=True, metavar="FILE")

    # config
    sub.add_parser("config", help="Show current AppConfig values")

    return p


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

_COMMANDS = {
    "devices":   cmd_devices,
    "status":    cmd_status,
    "history":   cmd_history,
    "errors":    cmd_errors,
    "checks":    cmd_checks,
    "prognosis": cmd_prognosis,
    "recovery":  cmd_recovery,
    "export":    cmd_export,
    "config":    cmd_config,
}


def main(argv: Optional[list[str]] = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    if not args.command:
        parser.print_help()
        return 0
    fn = _COMMANDS.get(args.command)
    if fn is None:
        parser.print_help()
        return 1
    return fn(args)


if __name__ == "__main__":
    sys.exit(main())
