<p align="center">
  <img src="resources/diskmanager.svg" width="96" alt="">
</p>

<h1 align="center">DiskManager</h1>

<p align="center"><b>English</b> · <a href="README.ru.md">Русский</a> · <a href="docs/README.zh-CN.md">简体中文</a> · <a href="docs/README.es.md">Español</a> · <a href="docs/README.pt-BR.md">Português</a> · <a href="docs/README.de.md">Deutsch</a> · <a href="docs/README.fr.md">Français</a></p>

<p align="center">
  <a href="https://github.com/solvikit/diskmanager/actions/workflows/ci.yml"><img src="https://github.com/solvikit/diskmanager/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="https://github.com/solvikit/diskmanager/releases/latest"><img src="https://img.shields.io/github/v/release/solvikit/diskmanager" alt="Release"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-GPL--3.0--only-blue" alt="License: GPL-3.0-only"></a>
</p>

> **Important:** DiskManager is a disk-health monitoring tool. Always make backups before using any recovery features. See [Risk warnings](docs/RISK_WARNINGS.md).

A desktop app for Linux that watches the health of your disks and warns you before you lose data. It sits in the system tray, reads SMART through proven low-level utilities, and explains the results in plain language — including what is safe to click and what is not.

![Summary](docs/screenshots/summary.png)

## Features

- **Tray monitoring** — aggregated status icon (black > red > yellow > unknown > green), per-disk submenu, multi-line tooltip
- **Full check** — one button runs every step and gives a plain-language verdict and a detailed report
- **Diagnostics** — SMART self-tests, error log, cable/port checks, SSD wear, temperature trends
- **Surface scan** — a map of slow and unreadable areas; the next report shows what changed
- **Maintenance** — TRIM scheduling, filesystem checks, refreshing slow blocks, erasing a disk before sale
- **E-mail alerts** — a message when a disk starts to fail (while the app is running)
- **Data recovery** — guided ddrescue/OpenSuperClone flows, fake-flash detection (F3)
- **Speed test** — fio-based benchmarking and a quick read-speed graph across the whole disk
- **AI access (MCP)** — an external AI client can request time-limited, human-approved permits for disk operations. Formatting, wiping and cloning are never available to AI. See [SECURITY.md](SECURITY.md)
- **15 languages** — interface and built-in help (community proofreading welcome)

| Diagnostics | Maintenance | Recovery |
|---|---|---|
| ![Diagnostics](docs/screenshots/diagnostics.png) | ![Maintenance](docs/screenshots/maintenance.png) | ![Recovery](docs/screenshots/recovery.png) |
| **Check history** | **Speed test** | **Settings** |
| ![Check history](docs/screenshots/history.png) | ![Speed test](docs/screenshots/speedtest.png) | ![Settings](docs/screenshots/settings.png) |

## Installation

Targets Debian 12, Ubuntu 24.04 or newer (or a distribution based on them).
Python 3.11 or newer is required. Automated CI currently covers Ubuntu 24.04
with Python 3.12; installation and hardware behavior on other systems need
separate validation.

1. Download `diskmanager_<version>_all.deb` from the [latest release](https://github.com/solvikit/diskmanager/releases/latest).
2. Double-click the file — installation starts in your package manager (Discover, GDebi, etc.).
3. Confirm — the app appears in the menu and starts with the system.

Or in a terminal, from the download folder:

```bash
sha256sum -c diskmanager_*_all.deb.sha256   # optional: needs the .sha256 file from the same release
sudo apt install ./diskmanager_*_all.deb
```

Updates install the same way on top of the old version. To hear about new versions, press **Watch → Custom → Releases** on GitHub. To remove the app: `sudo apt remove diskmanager`.

**Other distros:** we start with `.deb` (Debian/Ubuntu). On Arch, Fedora or NixOS run from source as shown below — `PKGBUILD`/`.spec` contributions are welcome.

## Why not just `smartctl`?

`smartctl` is an API, not a product — and DiskManager actually calls it underneath, together with a dozen other tools (ddrescue, testdisk, f3, fio, hdparm...). If you are comfortable keeping every utility and its dangerous flags in your head, you do not need this app. DiskManager is for everyone else: it watches the disks for you, explains what the numbers mean, and stops you before a destructive flag loses your data.

## Running from source

Install the [system prerequisites](CONTRIBUTING.md#running-from-source) first, then:

```bash
git clone https://github.com/solvikit/diskmanager.git
cd diskmanager
python3 -m venv venv
venv/bin/pip install -r requirements.txt
scripts/setup_pkexec_helper_policy.sh
venv/bin/python3 main.py
```

The helper setup asks for administrator privileges; run the GUI as your regular user. Use the venv so Python dependencies are isolated from the system.

## SMART permissions

The kernel lets only root send SMART commands to a disk, so DiskManager reads SMART through a small privileged helper started with `pkexec`:

- The `.deb` package installs the helper; nothing else to configure.
- Every privileged helper operation requires an administrator password (`auth_admin`) — the package ships no passwordless polkit rules and gives no user direct access to the disks.
- When running from source, install the helper once: `scripts/setup_pkexec_helper_policy.sh`.

## Documentation

- [Operation modes](docs/OPERATION_MODES.md) — interface and monitoring modes in detail (in Russian)
- [Technical notes](docs/TECHNICAL.md) — `config.ini` reference, controller-error handling, internals
- [Risk warnings](docs/RISK_WARNINGS.md) — critical safety information
- [User help](resources/help/en.md) — the full user guide
- [AI/developer context](docs/AI_CONTEXT.md) — technical documentation (in Russian)
- [Contributing](CONTRIBUTING.md) — environment, checks, translations
- [Security policy](SECURITY.md) — how to report a vulnerability
- [Developer onboarding](docs/ONBOARDING.md) — quick start for contributors (in Russian)

### Safety

- ⚠️ **Never run as root** — a root GUI can damage the system
- 📁 **Always back up** — before any recovery operation
- 🔍 **Read-only by default** — automatic mode is read-only
- 🛡️ **Triple confirmation** — critical operations require three confirmations

### Support

- Found a bug or have an idea? [Open an issue](https://github.com/solvikit/diskmanager/issues/new/choose), in English or Russian.
- Found a vulnerability? [Report it privately](https://github.com/solvikit/diskmanager/security/advisories/new).
- The log is in `~/.local/share/diskmanager/diskmanager.log`. Remove serial numbers before you post it.
- What changed between versions: [CHANGELOG.md](CHANGELOG.md) (in Russian).

## What DiskManager is built on

DiskManager is a friendly shell over proven free-software utilities. They are what actually reads, tests and recovers disks; the app collects their output, explains it in plain words and warns you before dangerous steps. Thanks to the authors of these projects: DiskManager would not exist without them.

| Project                                                             | Role in the app                              |
| ------------------------------------------------------------------- | -------------------------------------------- |
| [smartmontools](https://www.smartmontools.org/)                     | reads SMART and runs self-tests              |
| [GNU ddrescue](https://www.gnu.org/software/ddrescue/ddrescue.html) | copies data off failing disks                |
| [OpenSuperClone](https://github.com/ISpillMyDrink/OpenSuperClone)   | images badly damaged drives                  |
| [TestDisk and PhotoRec](https://www.cgsecurity.org/)                | recover partitions and deleted files         |
| [F3](https://github.com/AltraMayor/f3)                              | detects counterfeit flash drives             |
| [e2fsprogs](https://e2fsprogs.sourceforge.net/)                     | checks surfaces and ext filesystems          |
| [NTFS-3G](https://github.com/tuxera/ntfs-3g)                        | fixes simple NTFS errors                     |
| [xfsprogs](https://xfs.wiki.kernel.org/)                            | repairs XFS                                  |
| [btrfs-progs](https://btrfs.readthedocs.io/)                        | checks and repairs Btrfs                     |
| [nvme-cli](https://github.com/linux-nvme/nvme-cli)                  | reads NVMe logs                              |
| [sg3_utils](https://sg.danny.cz/sg/)                                | works with SCSI and SAS disks                |
| [hdparm](https://sourceforge.net/projects/hdparm/)                  | configures drives, repairs sectors           |
| [fio](https://github.com/axboe/fio)                                 | measures speed                               |

The interface is built with [PyQt6](https://riverbankcomputing.com/software/pyqt/) and [Qt](https://www.qt.io/), charts are drawn by [PyQtGraph](https://www.pyqtgraph.org/). Also used: [NumPy](https://numpy.org/), [psutil](https://github.com/giampaolo/psutil), [pyudev](https://pyudev.readthedocs.io/) and [PyYAML](https://pyyaml.org/).

The utilities are not bundled in the DiskManager package: they are installed by the system, each under its own licence. DiskManager is an independent project; the utility authors do not take part in it and are not responsible for it.

## License

DiskManager is free software under **GPL-3.0-only**: GNU General Public License, version 3 only. The full text is in [LICENSE](LICENSE). The program is distributed **without any warranty**.

Third-party icon authors are credited in [packaging/copyright](packaging/copyright).
