# SMART Evaluation: Thresholds and Status Logic

## Overview

DiskManager evaluates disk health using SMART data from `smartctl -a -j`.
Each disk gets a color status: **green**, **yellow**, **red**, **unknown**, or **black**.

---

## Industry Defaults vs Project-Tuned Defaults

| Parameter | Industry Baseline | Project Default | Notes |
|---|---|---|---|
| Temperature warn | 55°C | **50°C** | Conservative for desktop HDDs |
| Temperature crit | 70°C | **70°C** | Matches most manufacturer limits |
| Reallocated sectors warn | 1 | **100** | Tolerates minor wear on older drives |
| Reallocated sectors crit | 500 | **1000** | Escalates only on severe degradation |
| Wear warn (SSD/NVMe) | 90% | **80%** | Earlier warning for enterprise use |
| Wear crit (SSD/NVMe) | 95% | **95%** | Standard end-of-life threshold |

**Industry baseline** = values commonly cited in drive manufacturer specs and field studies (Backblaze, Google).  
**Project default** = tuned for desktop/workstation use, slightly more conservative on temperature.

---

## Status Priority

When multiple metrics are evaluated, the worst wins:

```
black > red > yellow > unknown > green
```

If **all** metrics are `unknown` (no data available), the overall status is `unknown` — never falsely `green`.

`black` is reserved for hardware/controller path faults detected by Hardware Fallback Mode.

---

## SATA-specific Attributes (High-Predictive Set)

Based on field studies (Backblaze 2016–2023), these attributes are the strongest failure predictors:

| Attribute ID | Name | Threshold | Severity |
|---|---|---|---|
| 5 | Reallocated_Sector_Ct | ≥100 warn / ≥1000 crit | yellow/red |
| 184 | End-to-End_Error | ≥1 | **red** |
| 187 | Reported_Uncorrect | ≥1 | **red** |
| 188 | Command_Timeout | ≥1 warn / ≥10 crit | yellow/red |
| 196 | Reallocation_Event_Count | ≥1 | yellow |
| 197 | Current_Pending_Sector | ≥1 | **red** |
| 198 | Offline_Uncorrectable | ≥1 | **red** |
| 199 | UDMA_CRC_Error_Count | ≥1 warn / ≥100 crit | yellow/red |

---

## NVMe-specific Attributes

| Field | Threshold | Severity |
|---|---|---|
| `critical_warning` bitmask | any nonzero | **red** |
| `temperature` | ≥60°C warn / ≥80°C crit (default) | yellow/red |
| `percentage_used` | ≥80% warn / ≥95% crit | yellow/red |

---

## Unknown Status: Causes and Hints

`unknown` can mean two different things:

### 1. Unsupported (controller/device has no SMART)
- `smart_support_unavailable = True` in parsed data
- Hint shown: `"без SMART от контроллера: N"`
- No action needed — device simply doesn't support SMART

### 2. Permissions / No Data
- `smartctl` returned permission error or no useful payload
- SMART needs root: check that the pkexec helper is installed and the password was accepted

### 3. SAT/SCSI bridge limitations (USB-SATA and controller-dependent)

DiskManager can read SMART through SCSI/SAT paths, but reliability depends on bridge/controller support.

Operational notes:
- SMART via USB enclosures often requires explicit `smartctl -d ...` mode (`sat`, `sat,12`, `sat,16`, `scsi`, etc.);
- some bridges expose partial SMART only (temperature/health without full ATA table);
- some bridges do not forward SMART at all.

Runtime behavior requirements:
- show explicit degraded-mode hint when SMART is partial/unavailable;
- keep fallback diagnostics (kernel error stream, transport/link hints, inquiry data);
- never present unavailable SMART as healthy state.

## Black Status: Controller/Channel Faults

`black` means a hardware/controller communication fault was detected
(kernel I/O path errors, degraded PCIe/SATA link state, failed low-level probe, etc.).

Hint shown: `"ошибки контроллера:N"`.

If the device cannot be initialized at all (e.g. repeated `failed to IDENTIFY`),
DiskManager may show a controller placeholder entry (`controller:ataN`) even
without a `/dev/sdX` node. This entry is shown both in tray status menu and in
the window-mode left disk list (via `DeviceStateStore`).

---

## Configuration

Custom thresholds can be set in `config/smart_thresholds.json` or `config/smart_thresholds.yaml`:

```json
{
  "temperature": { "warn": 48, "crit": 65 },
  "reallocated": { "warn": 50, "crit": 500 },
  "wear": { "warn": 75, "crit": 90 },
  "nvme": {
    "temperature": { "warn": 60, "crit": 80 },
    "wear": { "warn": 80, "crit": 95 }
  },
  "sata": {
    "temperature": { "warn": 45, "crit": 60 },
    "reallocated": { "warn": 10, "crit": 100 }
  }
}
```

### Validation Rules

Invalid values are rejected silently (warning logged, default used):
- Temperature: must be float in `[-40, 150]`
- Reallocated: must be int in `[0, 100000]`
- Wear: must be float in `[0, 100]`
