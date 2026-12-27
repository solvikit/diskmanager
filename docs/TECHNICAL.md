# Technical notes

**English** · [Русский](TECHNICAL.ru.md)

Internals and configuration reference, moved out of the README for readability.

## Single instance

The app uses a PID lock (`~/.local/share/diskmanager/diskmanager.pid`); a second instance exits immediately.

## Configuration (`config.ini`)

Settings live in `config.ini`: `~/.config/diskmanager/` for the installed app, next to `main.py` when running from source. Managed via **Settings** (tray menu or the section in the main window).

### Sections

| Section           | Key parameters                                                                                                                                                                       |
| ----------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `[ui]`            | `mode`, `language`, `theme`, `start_minimized`, `minimize_to_tray`, `remember_last_device`, `window_mode`, `open_window_on_critical`, `open_window_on_recovery`, `start_with_system` |
| `[monitoring]`    | `interval_seconds`, `smartctl_timeout`, `telemetry_enabled`, `history_length`                                                                                                        |
| `[permissions]`   | `helper_fallback_enabled`, `helper_mode`, `helper_path`                                                                                                                              |
| `[prognosis]`     | `enabled`, `conservativeness`, `auto_recommend_safe_copy`, `llm_enabled`, `llm_mode`                                                                                                 |
| `[notifications]` | `status_change_alerts`, `controller_error_alerts`, `delivery_channel`                                                                                                                |
| `[mail]`          | `enabled`, `host`, `port`, `security`, `login`, `to` (the password is in the system keyring)                                                                                         |
| `[recovery]`      | `manual_mode_only`, `triple_confirmation`, `log_path`                                                                                                                                |
| `[advanced]`      | `debug_logging`, `show_raw_smart`                                                                                                                                                    |

All defaults are defined in `core/app_config.py` (`_DEFAULTS`). Changes are logged.

### Interface mode (`ui.mode`)

```ini
[ui]
# auto   — tray if available, otherwise window (default)
# tray   — tray only (exits if no tray)
# window — always windowed
mode = auto
```

### Window startup mode (`ui.window_mode`)

```ini
window_mode = tray-first   # window opens only on request
# window_mode = window-first  # window opens at startup
# window_mode = hybrid         # tray + window together
```

### Theme (`ui.theme`)

```ini
theme = system   # Qt system theme (default)
# theme = light
# theme = dark
```

Applied via `core/theme.py` at startup. Changing the theme requires a restart.

### Language (`ui.language`)

```ini
language = auto   # detected from the system locale
# language = ru
# language = en
```

### Start with system (`ui.start_with_system`)

```ini
start_with_system = false   # autostart at login (disabled by default)
# start_with_system = true
```

Autostart works without root via `~/.config/autostart/diskmanager.desktop`.
Managed through **Settings → Interface → "Start with system"**.

Changing the language requires an application restart (a warning is shown in Settings).

## Status indication

- The tray shows an aggregated status (priority: black > red > yellow > unknown > green).
- The tray menu has a "Status" submenu — a list of devices with a colour status marker and a "no data" note for `unknown`.
- The tray tooltip is multi-line: total disk count, per-status breakdown, and a short list of problem devices.
- If the kernel reports `failed to IDENTIFY` and no `/dev/sdX` is created, a diagnostic entry like `controller:ataN` with a black marker is added to the menu.
- The same `controller:ataN` entry is published to `DeviceStateStore` and shown in the disk list of the windowed mode.
- Each device submenu shows SMART identification (`model`, `serial` when available) to help match the entry to a physical disk.
- `black` — controller/channel hardware fault.
- `unknown` (grey) — no SMART data / access problems.
- In windowed mode status badges are localized:
  - RU: `Хорошо`, `Внимание`, `Плохо`, `Критично`, `Нет данных`, `Ошибка контроллера`
  - EN: `Good`, `Caution`, `Bad`, `Failed`, `Unknown`, `Controller Fault`

## Disk icons

Each device type has its own bundled SVG icon in `resources/`:

| Type      | File               | Description                                 |
| --------- | ------------------ | ------------------------------------------- |
| HDD       | `hdd-icon.svg`     | Enclosure with a round platter and LED      |
| SSD       | `ssd-icon.svg`     | Slim body with blue memory chips            |
| NVMe      | `nvme-icon.svg`    | M.2 board with a purple controller          |
| Removable | `usb-icon.svg`     | USB stick with green board, yellow plug     |
| Optical   | `optical-icon.svg` | CD/DVD drive with disc and eject button     |

Icons always come from `resources/` (the system theme is not used) — this guarantees they stay distinguishable on dark backgrounds.

## Controller error handling (`controller:ataN`)

`controller:ataN` entries are synthetic: they mark an ATA channel failure with no real block device.

**Behaviour in Diagnostics / Repair:**
- SMART Self-Test, Error Log, Stabilization and Test Status blocks are **hidden**.
- The **Hardware reset** block stays visible: `SATA Soft-plug` and `ATA Host Reset` may restore access without a reboot.
- The yellow banner **updates on every device selection** and shows:
  - **Channel** — ATA port number (e.g. `ata8`)
  - **Interface** — `SATA` (from `DeviceSnapshot.transport` when the kernel reports the error)
- After any hardware reset, **filtered dmesg lines are appended to the operation log** automatically:
  - Source: `journalctl -k -n 60` (fallback: `dmesg --notime`)
  - Filtered by channel number and keywords (`ata`, `reset`, `IDENTIFY`, `error`, `timeout`)
  - `ata8: SATA link up` — the reset helped, `ata8.00: failed to IDENTIFY` — the device is not answering

**Health prognosis:**
- Risk level: `Unknown` (not `Critical`) — no SMART data, no assessment possible.
- Confidence: 0%.
- Factors explain this is a controller-error entry, not a real disk.

## Monitoring

- Background SMART monitoring via `SmartMonitor` (QThread).
- Intervals and timeouts are configured in `config.ini` (`[monitoring]`).
- D-state protection and a 12 s smartctl timeout.
- **Cache preloading at startup:** `main.py` reads `~/.local/share/diskmanager/diagnostics_last.json` and immediately publishes all cached snapshots to `DeviceStateStore`, so the Diagnostics tab shows the previous session's data instantly instead of waiting for the first SmartMonitor scan (10–30 s).

## dmesg analysis after a hardware reset

After every hardware reset (`SATA Soft-plug`, `ATA Host Reset`) the app:
1. Reads `journalctl -k -n 60` (fallback: `dmesg --notime`) and prints filtered lines to the operation log.
2. **Automatically analyses patterns** in the dmesg output and prints a diagnostic conclusion.

| dmesg pattern                                   | Conclusion                                                                   |
| ----------------------------------------------- | ---------------------------------------------------------------------------- |
| `SATA link up` + no errors                      | ✅ Channel restored, the disk should appear                                  |
| `link up` + `failed to IDENTIFY` + `qc timeout` | ⚠ Link is up but the disk does not answer + likely causes (~%) + advice     |
| + `limiting SATA link speed`                    | Extra line: the kernel lowered link speed — unstable signal/power            |
| `SATA link down` without `link up`              | ❌ Link never came up, check the cables                                      |
| `hard resetting link` + `failed to IDENTIFY`    | ⚠ The kernel keeps resetting on its own, a software reset does not help      |
| No new events                                   | ℹ Try ATA Host Reset                                                         |

Implemented in `ui/views/repair_view.py`: `_log_dmesg_after_reset()` → `_analyze_dmesg_lines()`.

## Threshold configuration

- File `config/smart_thresholds.{json|yaml|yml}`.
- Separate thresholds for NVMe and SATA; customisation supported.
- Evaluation methodology: `docs/SMART_EVALUATION.md`.

## Tests

```bash
venv/bin/pip install -r requirements-dev.txt
QT_QPA_PLATFORM=offscreen venv/bin/python3 -m pytest tests/ -v
```
