"""core/dependency_checker.py — Dependency validation for DiskManager.

Extracted from main.py to keep startup logic testable and reusable.

Public API (v2 — structured report, TODO 10.5):
  list_dependencies(*, helper_path) -> list[DependencyItem]
    Returns full structured list of all known dependencies with live status.

  check_profile(profile) -> ProfileStatus
    Returns aggregate status for a named dependency profile.

  check_dependencies(logger, *, helper_only_mode, helper_path) -> bool  [startup-adapter]
    Legacy API — returns True if all hard dependencies are satisfied.
    Shows Qt dialogs for missing/recommended packages.

Dependency profiles:
  runtime-core         — fatal blocking (smartctl, pkexec, helper)
  fallback-diagnostics — warning (sg_inq, nvme)
  recovery-primary     — flow-blocking for Recovery (ddrescue)
  recovery-fallback    — optional (opensuperclone)
  benchmark-tools      — flow-blocking for Benchmark (fio)
  technical-optional   — degraded diagnostics (hdparm, lspci)
  knowledge-base       — degraded enrichment (update-smart-drivedb)
"""

from __future__ import annotations

import logging
import shutil
import subprocess
from dataclasses import dataclass, field
from enum import Enum
from core.i18n import _
from pathlib import Path
from typing import Optional


# ---------------------------------------------------------------------------
# Structured data model
# ---------------------------------------------------------------------------

class DepStatus(str, Enum):
    INSTALLED = "installed"
    MISSING   = "missing"
    UNKNOWN   = "unknown"


class DepSeverity(str, Enum):
    HARD     = "hard"       # fatal — app cannot start without this
    FLOW     = "flow"       # flow-blocking — specific feature disabled
    WARNING  = "warning"    # recommended — popup warning, app continues
    OPTIONAL = "optional"   # logged only, no popup


@dataclass
class InstallSource:
    """One installation source for a dependency."""
    label: str          # e.g. "APT (primary)", "Alt repo", "Local .deb"
    source_type: str    # "apt" | "alt_repo" | "local_deb"
    package: str        # package name or path
    repo_url: str = ""  # required for source_type="alt_repo"
    risk_note: str = "" # displayed risk/origin note


def _half_configured(package: str) -> bool:
    try:
        proc = subprocess.run(
            ["dpkg-query", "-W", "-f", "${db:Status-Status}", package],
            capture_output=True, text=True, timeout=5, check=False)
    except (OSError, subprocess.SubprocessError):
        return False
    return proc.stdout.strip() in ("half-configured", "half-installed", "unpacked")


@dataclass
class DependencyItem:
    """Structured description and live status of a single system dependency."""
    binary: str                          # executable name checked via shutil.which
    display_name: str                    # human-readable name
    profile: str                         # dependency profile group
    severity: DepSeverity
    install_sources: list[InstallSource] = field(default_factory=list)
    impact: str = ""                     # functional impact if missing
    status: DepStatus = DepStatus.UNKNOWN
    version: str = ""                    # filled if binary found (future: --version)
    path: str = ""                       # resolved binary path

    def refresh(self) -> None:
        """Update status by probing the binary via shutil.which."""
        found = shutil.which(self.binary)
        # Файл на месте, но пакет не донастроен (не собрался модуль ядра):
        # показываем как отсутствующий, чтобы была кнопка «Установить».
        if found and not (self.binary == "opensuperclone" and _half_configured(self.binary)):
            self.status = DepStatus.INSTALLED
            self.path = found
        else:
            self.status = DepStatus.MISSING
            self.path = ""


@dataclass
class ProfileStatus:
    profile: str
    total: int
    installed: int
    missing: int
    severity: DepSeverity  # worst severity among missing items
    ready: bool            # True if no flow/hard items are missing


# ---------------------------------------------------------------------------
# Dependency registry
# ---------------------------------------------------------------------------

def _apt(pkg: str, note: str = "") -> InstallSource:
    return InstallSource(
        label=f"APT ({pkg})",
        source_type="apt",
        package=pkg,
        risk_note=note or _("Официальный репозиторий дистрибутива"),
    )


def _alt(pkg: str, note: str, repo_url: str) -> InstallSource:
    return InstallSource(
        label=f"Alt repo ({pkg})",
        source_type="alt_repo",
        package=pkg,
        repo_url=repo_url,
        risk_note=note,
    )


def _deb(path: str, note: str = "") -> InstallSource:
    return InstallSource(
        label=f"Local .deb ({path})",
        source_type="local_deb",
        package=path,
        risk_note=note or _("Локальный пакет — проверьте целостность перед установкой"),
    )


_DEPENDENCY_REGISTRY: list[DependencyItem] = [
    # --- runtime-core ---
    # Sources: A=APT (primary), B=alt_repo (Ubuntu Backports), C=local .deb
    DependencyItem(
        binary="smartctl",
        display_name="smartmontools (smartctl)",
        profile="runtime-core",
        severity=DepSeverity.HARD,
        impact=_("Без smartctl диагностика SMART невозможна. Приложение не запустится."),
        install_sources=[
            _apt("smartmontools"),
            _alt("smartmontools",
                 _("Ubuntu Backports — более свежая версия smartmontools"),
                 "https://ppa.launchpad.net"),
            _deb("/var/cache/diskmanager/smartmontools.deb"),
        ],
    ),
    # pkexec: A=policykit-1 (old Debian/Ubuntu), B=polkit (new name), C=local .deb
    # No PPA exists for polkit; two APT names cover distro variants; local .deb as C.
    DependencyItem(
        binary="pkexec",
        display_name="polkit (pkexec)",
        profile="runtime-core",
        severity=DepSeverity.HARD,
        impact=_("Без pkexec привилегированные операции (Recovery, Install) недоступны."),
        install_sources=[
            _apt("policykit-1"),
            _apt("polkit"),
            InstallSource(
                label=_("Ручная настройка polkit"),
                source_type="setup_script",
                package="scripts/setup_pkexec_helper_policy.sh",
                risk_note=_(
                    "Если пакетные источники недоступны, настройте helper вручную:\n"
                    "sudo bash scripts/setup_pkexec_helper_policy.sh"
                ),
            ),
            _deb("/var/cache/diskmanager/polkit.deb",
                 _("Локальный пакет polkit — только для систем без APT-доступа")),
        ],
    ),
    # --- fallback-diagnostics ---
    # Sources: A=APT, B=alt_repo (Ubuntu Universe), C=local .deb
    DependencyItem(
        binary="sg_inq",
        display_name="sg3-utils (sg_inq)",
        profile="fallback-diagnostics",
        severity=DepSeverity.WARNING,
        impact=_("Hardware Fallback bypass-probe для SATA/USB недоступен."),
        install_sources=[
            _apt("sg3-utils"),
            _alt("sg3-utils",
                 _("Ubuntu Universe — альтернативный канал для sg3-utils"),
                 "https://ppa.launchpad.net"),
            _deb("/var/cache/diskmanager/sg3-utils.deb"),
        ],
    ),
    DependencyItem(
        binary="sg_logs",
        display_name="sg3-utils (sg_logs)",
        profile="fallback-diagnostics",
        severity=DepSeverity.WARNING,
        impact=_("Deep Diagnostic log extraction недоступен."),
        install_sources=[
            _apt("sg3-utils"),
            _alt("sg3-utils",
                 _("Ubuntu Universe — альтернативный канал для sg3-utils"),
                 "https://ppa.launchpad.net"),
            _deb("/var/cache/diskmanager/sg3-utils.deb"),
        ],
    ),
    DependencyItem(
        binary="sg_reset",
        display_name="sg3-utils (sg_reset)",
        profile="fallback-diagnostics",
        severity=DepSeverity.WARNING,
        impact=_("Deep Recovery: сброс SATA контроллера (sg_reset) недоступен."),
        install_sources=[
            _apt("sg3-utils"),
            _alt("sg3-utils",
                 _("Ubuntu Universe — альтернативный канал для sg3-utils"),
                 "https://ppa.launchpad.net"),
            _deb("/var/cache/diskmanager/sg3-utils.deb"),
        ],
    ),
    DependencyItem(
        binary="nvme",
        display_name="nvme-cli (nvme)",
        profile="fallback-diagnostics",
        severity=DepSeverity.WARNING,
        impact=_("Hardware Fallback bypass-probe для NVMe недоступен."),
        install_sources=[
            _apt("nvme-cli"),
            _alt("nvme-cli",
                 _("Ubuntu Universe — альтернативный канал для nvme-cli"),
                 "https://ppa.launchpad.net"),
            _deb("/var/cache/diskmanager/nvme-cli.deb"),
        ],
    ),
    # --- recovery-primary ---
    # Sources: A=APT, B=alt_repo (Ubuntu Backports — newer ddrescue), C=local .deb
    DependencyItem(
        binary="ddrescue",
        display_name="gddrescue (ddrescue)",
        profile="recovery-primary",
        severity=DepSeverity.FLOW,
        impact=_("Recovery модуль (Safe Copy / ddrescue) будет недоступен."),
        install_sources=[
            _apt("gddrescue"),
            _alt("gddrescue",
                 _("Ubuntu Backports — более новая версия gddrescue"),
                 "https://ppa.launchpad.net"),
            _deb("/var/cache/diskmanager/gddrescue.deb"),
        ],
    ),
    # --- recovery-fallback ---
    # opensuperclone: APT may be unavailable on some systems; keep alt/local fallback.
    DependencyItem(
        binary="opensuperclone",
        display_name="OpenSuperClone",
        profile="recovery-fallback",
        severity=DepSeverity.OPTIONAL,
        impact=_("Запасной способ восстановления (OpenSuperClone) недоступен."),
        install_sources=[
            _apt("opensuperclone",
                 _("Если пакет отсутствует в текущих APT-репозиториях, используйте alt_repo/local .deb")),
            _alt("opensuperclone",
                 _("Официальный сайт OpenSuperClone — проверьте подпись пакета"),
                 "https://www.opensuperclone.com/dists"),
            _deb("/var/cache/diskmanager/opensuperclone_2.6-1_amd64.deb",
                 _("Проверенный fallback: .deb из GitHub Releases (v2.6.0). Требуется sidecar .sha256.")),
            InstallSource(
                label=_("One-click: GitHub Releases (verified .deb)"),
                source_type="verified_deb",
                package="opensuperclone",
                risk_note=_("Скачивание через helper в /var/cache/diskmanager с проверкой SHA-256 и автоустановкой."),
            ),
            _deb("/var/cache/diskmanager/opensuperclone.deb",
                 _("Локальный пакет — проверьте подпись GPG перед установкой")),
            InstallSource(
                label=_("Ручная подготовка .deb из GitHub Releases"),
                source_type="setup_script",
                package="manual:opensuperclone-github-release",
                risk_note=_(
                    "Проверенный сценарий:\n"
                    "1) mkdir -p /var/cache/diskmanager\n"
                    "2) curl -L -o /var/cache/diskmanager/opensuperclone_2.6-1_amd64.deb "
                    "https://github.com/ISpillMyDrink/OpenSuperClone/releases/download/v2.6.0/opensuperclone_2.6-1_amd64.deb\n"
                    "3) sha256sum /var/cache/diskmanager/opensuperclone_2.6-1_amd64.deb > "
                    "/var/cache/diskmanager/opensuperclone_2.6-1_amd64.deb.sha256\n"
                    "4) В Dependency Center выберите Local .deb и установите пакет."
                ),
            ),
            InstallSource(
                label=_("Ручная сборка из исходников"),
                source_type="setup_script",
                package="manual:opensuperclone-build",
                risk_note=_(
                    "Альтернатива: собрать из исходников по официальной инструкции:\n"
                    "https://github.com/ISpillMyDrink/OpenSuperClone/wiki/Compiling-from-Source"
                ),
            ),
        ],
    ),
    # --- benchmark-tools ---
    # Sources: A=APT, B=alt_repo (Ubuntu Universe/Backports), C=local .deb
    DependencyItem(
        binary="fio",
        display_name="fio",
        profile="benchmark-tools",
        severity=DepSeverity.FLOW,
        impact=_("Benchmark модуль будет недоступен без fio."),
        install_sources=[
            _apt("fio"),
            _alt("fio",
                 _("Ubuntu Backports — более новая версия fio для benchmark"),
                 "https://ppa.launchpad.net"),
            _deb("/var/cache/diskmanager/fio.deb"),
        ],
    ),
    # --- technical-optional ---
    # Sources: A=APT, B=alt_repo (Ubuntu Universe), C=local .deb
    DependencyItem(
        binary="hdparm",
        display_name="hdparm",
        profile="technical-optional",
        severity=DepSeverity.OPTIONAL,
        impact=_("Управление питанием HDD и ATA-функции будут ограничены."),
        install_sources=[
            _apt("hdparm"),
            _alt("hdparm",
                 _("Ubuntu Universe — альтернативный канал для hdparm"),
                 "https://ppa.launchpad.net"),
            _deb("/var/cache/diskmanager/hdparm.deb"),
        ],
    ),
    DependencyItem(
        binary="lspci",
        display_name="pciutils (lspci)",
        profile="technical-optional",
        severity=DepSeverity.OPTIONAL,
        impact=_("Информация о PCI-контроллерах недоступна."),
        install_sources=[
            _apt("pciutils"),
            _alt("pciutils",
                 _("Ubuntu Universe — альтернативный канал для pciutils"),
                 "https://ppa.launchpad.net"),
            _deb("/var/cache/diskmanager/pciutils.deb"),
        ],
    ),
    # --- knowledge-base ---
    # Sources: A=APT (smartmontools), B=alt_repo (Backports), C=local .deb
    DependencyItem(
        binary="update-smart-drivedb",
        display_name="update-smart-drivedb",
        profile="knowledge-base",
        severity=DepSeverity.OPTIONAL,
        impact=_("Обновление базы данных smartmontools (drivedb) недоступно."),
        install_sources=[
            _apt("smartmontools",
                 _("Входит в пакет smartmontools — обновите пакет целиком")),
            _alt("smartmontools",
                 _("Ubuntu Backports — свежая версия smartmontools с drivedb"),
                 "https://ppa.launchpad.net"),
            _deb("/var/cache/diskmanager/smartmontools.deb",
                 _("Локальный пакет smartmontools включает update-smart-drivedb")),
        ],
    ),
    # --- fs-repair ---
    DependencyItem(
        binary="testdisk",
        display_name="testdisk",
        profile="fs-repair",
        severity=DepSeverity.FLOW,
        impact=_("FS Repair недоступен без testdisk."),
        install_sources=[
            _apt("testdisk"),
            _alt("testdisk",
                 _("Ubuntu Universe — альтернативный канал для testdisk/photorec"),
                 "https://ppa.launchpad.net"),
            _deb("/var/cache/diskmanager/testdisk.deb"),
        ],
    ),
    DependencyItem(
        binary="e2fsck",
        display_name="e2fsprogs (e2fsck)",
        profile="fs-repair",
        severity=DepSeverity.FLOW,
        impact=_("Проверка/восстановление ext2/3/4 недоступно."),
        install_sources=[
            _apt("e2fsprogs"),
            _alt("e2fsprogs",
                 _("Ubuntu Backports — альтернативный канал для e2fsprogs"),
                 "https://ppa.launchpad.net"),
            _deb("/var/cache/diskmanager/e2fsprogs.deb"),
        ],
    ),
    DependencyItem(
        binary="xfs_repair",
        display_name="xfsprogs (xfs_repair)",
        profile="fs-repair",
        severity=DepSeverity.FLOW,
        impact=_("Проверка/восстановление XFS недоступно."),
        install_sources=[
            _apt("xfsprogs"),
            _alt("xfsprogs",
                 _("Ubuntu Universe — альтернативный канал для xfsprogs"),
                 "https://ppa.launchpad.net"),
            _deb("/var/cache/diskmanager/xfsprogs.deb"),
        ],
    ),
    DependencyItem(
        binary="btrfs",
        display_name="btrfs-progs (btrfs check)",
        profile="fs-repair",
        severity=DepSeverity.FLOW,
        impact=_("Проверка/восстановление Btrfs недоступно."),
        install_sources=[
            _apt("btrfs-progs"),
            _alt("btrfs-progs",
                 _("Ubuntu Universe — альтернативный канал для btrfs-progs"),
                 "https://ppa.launchpad.net"),
            _deb("/var/cache/diskmanager/btrfs-progs.deb"),
        ],
    ),
    DependencyItem(
        binary="ntfsfix",
        display_name="ntfs-3g (ntfsfix)",
        profile="fs-repair",
        severity=DepSeverity.FLOW,
        impact=_("Проверка/восстановление NTFS недоступно."),
        install_sources=[
            _apt("ntfs-3g"),
            _alt("ntfs-3g",
                 _("Ubuntu Universe — альтернативный канал для ntfs-3g"),
                 "https://ppa.launchpad.net"),
            _deb("/var/cache/diskmanager/ntfs-3g.deb"),
        ],
    ),
    DependencyItem(
        binary="photorec",
        display_name="photorec (optional)",
        profile="fs-repair",
        severity=DepSeverity.OPTIONAL,
        impact=_("File carving (PhotoRec) недоступен."),
        install_sources=[
            _apt("testdisk"),
            _alt("testdisk",
                 _("Ubuntu Universe — альтернативный канал для testdisk/photorec"),
                 "https://ppa.launchpad.net"),
            _deb("/var/cache/diskmanager/testdisk.deb"),
        ],
    ),
    # --- image-rescue (итерация 2в): файлы из образа карты ---
    DependencyItem(
        binary="tsk_recover",
        display_name="sleuthkit (tsk_recover)",
        profile="fs-repair",
        severity=DepSeverity.OPTIONAL,
        impact=_("Извлечение файлов из образа по записям ФС недоступно."),
        install_sources=[
            _apt("sleuthkit"),
            _alt("sleuthkit",
                 _("Ubuntu Universe — альтернативный канал для sleuthkit"),
                 "https://ppa.launchpad.net"),
            _deb("/var/cache/diskmanager/sleuthkit.deb"),
        ],
    ),
    DependencyItem(
        binary="dcraw_emu",
        display_name="libraw-bin (dcraw_emu)",
        profile="fs-repair",
        severity=DepSeverity.OPTIONAL,
        impact=_("Проверка RAW-снимков декодером недоступна."),
        install_sources=[
            _apt("libraw-bin"),
            _alt("libraw-bin",
                 _("Ubuntu Universe — альтернативный канал для libraw-bin"),
                 "https://ppa.launchpad.net"),
            _deb("/var/cache/diskmanager/libraw-bin.deb"),
        ],
    ),
    # --- surface-maintenance ---
    DependencyItem(
        binary="badblocks",
        display_name="e2fsprogs (badblocks)",
        profile="surface-maintenance",
        severity=DepSeverity.FLOW,
        impact=_("Проверка записью без потери данных недоступна."),
        install_sources=[
            _apt("e2fsprogs"),
            _alt("e2fsprogs",
                 _("Ubuntu Backports — альтернативный канал для e2fsprogs"),
                 "https://ppa.launchpad.net"),
            _deb("/var/cache/diskmanager/e2fsprogs.deb"),
        ],
    ),
    DependencyItem(
        binary="f3write",
        display_name="f3 (f3write/f3read)",
        profile="fallback-diagnostics",
        severity=DepSeverity.OPTIONAL,
        impact=_("Проверка флешки на поддельный объём недоступна."),
        install_sources=[
            _apt("f3"),
            _alt("f3",
                 _("Ubuntu Universe — альтернативный канал для f3"),
                 "https://ppa.launchpad.net"),
            _deb("/var/cache/diskmanager/f3.deb"),
        ],
    ),
]


# ---------------------------------------------------------------------------
# Public structured API (TODO 10.5)
# ---------------------------------------------------------------------------

def list_dependencies(
    *,
    helper_path: Optional[str] = None,
) -> list[DependencyItem]:
    """Return full list of DependencyItems with refreshed live status.

    The helper binary is checked separately and injected into the
    runtime-core group if helper_only_mode is implied by helper_path.
    """
    items: list[DependencyItem] = []

    for item in _DEPENDENCY_REGISTRY:
        item.refresh()
        items.append(item)

    # Inject helper as a runtime-core item.
    # The helper is not a .deb package — it is deployed via a setup script.
    # source_type="setup_script" signals to the UI that no automated install
    # is possible; the UI should show manual instructions instead.
    resolved_helper = _resolve_helper(helper_path)
    helper_item = DependencyItem(
        binary=str(resolved_helper),
        display_name=f"diskmanager-helper ({resolved_helper.name})",
        profile="runtime-core",
        severity=DepSeverity.HARD,
        impact=_("Без helper привилегированные операции недоступны."),
        install_sources=[
            InstallSource(
                label=_("Ручная установка: scripts/setup_pkexec_helper_policy.sh"),
                source_type="setup_script",
                package="scripts/setup_pkexec_helper_policy.sh",
                risk_note=_(
                    "Запустите скрипт вручную: "
                    "sudo bash scripts/setup_pkexec_helper_policy.sh\n"
                    "Автоматическая установка через Dependency Center для helper недоступна."
                ),
            ),
        ],
    )
    if resolved_helper.exists():
        helper_item.status = DepStatus.INSTALLED
        helper_item.path = str(resolved_helper)
    else:
        helper_item.status = DepStatus.MISSING
    items.append(helper_item)

    return items


def check_profile(profile: str, *, helper_path: Optional[str] = None) -> ProfileStatus:
    """Return aggregate status for a named dependency profile."""
    items = [i for i in list_dependencies(helper_path=helper_path) if i.profile == profile]
    if not items:
        return ProfileStatus(
            profile=profile, total=0, installed=0, missing=0,
            severity=DepSeverity.OPTIONAL, ready=True,
        )
    installed = sum(1 for i in items if i.status == DepStatus.INSTALLED)
    missing_items = [i for i in items if i.status == DepStatus.MISSING]
    worst = DepSeverity.OPTIONAL
    _rank = {DepSeverity.HARD: 3, DepSeverity.FLOW: 2,
             DepSeverity.WARNING: 1, DepSeverity.OPTIONAL: 0}
    for i in missing_items:
        if _rank.get(i.severity, 0) > _rank.get(worst, 0):
            worst = i.severity
    ready = not any(
        i.severity in (DepSeverity.HARD, DepSeverity.FLOW) for i in missing_items
    )
    return ProfileStatus(
        profile=profile,
        total=len(items),
        installed=installed,
        missing=len(missing_items),
        severity=worst,
        ready=ready,
    )


def _resolve_helper(helper_path: Optional[str]) -> Path:
    default = Path("/usr/libexec/diskmanager-helper.py")
    if not helper_path:
        return default
    candidate = Path(helper_path).expanduser()
    if candidate.is_absolute():
        return candidate
    return Path(__file__).resolve().parent.parent / candidate


def check_dependencies(
    logger: logging.Logger,
    *,
    helper_only_mode: bool = False,
    helper_path: Optional[str] = None,
) -> bool:
    """Check all required and optional dependencies.

    Shows Qt message boxes for missing packages (requires QApplication to exist
    or creates one if needed).

    Returns:
        True  — all hard dependencies present (app may start)
        False — one or more hard dependencies missing (app must exit)
    """
    missing_deps: list[str] = []
    recommended_missing: list[str] = []
    fallback_optional_missing: list[str] = []

    # ------------------------------------------------------------------
    # Hard dependencies
    # ------------------------------------------------------------------

    if not shutil.which("smartctl"):
        missing_deps.append("smartmontools (smartctl)")
        logger.error("smartctl не найден")

    if helper_only_mode:
        if not shutil.which("pkexec"):
            missing_deps.append("policykit-1 (pkexec)")
            logger.error("pkexec не найден")

        resolved_helper = Path("/usr/libexec/diskmanager-helper.py")
        if helper_path:
            candidate = Path(helper_path).expanduser()
            resolved_helper = (
                candidate if candidate.is_absolute()
                else Path(__file__).resolve().parent.parent / candidate
            )
        if not resolved_helper.exists():
            missing_deps.append(f"diskmanager helper ({resolved_helper})")
            logger.error("helper не найден: %s", resolved_helper)

    # ------------------------------------------------------------------
    # Recommended tools (warning popup, app continues)
    # ------------------------------------------------------------------

    if not shutil.which("sg_inq") or not shutil.which("sg_logs") or not shutil.which("sg_reset"):
        recommended_missing.append(_("sg3-utils (sg_inq, sg_logs, sg_reset) — диагностика SATA/USB bypass & recovery"))
        logger.warning(_("sg3-utils не полны: Hardware Fallback и Deep Recovery могут быть недоступны"))
    if not shutil.which("nvme"):
        recommended_missing.append(_("nvme-cli (nvme)     — диагностика NVMe bypass"))
        logger.warning(_("nvme не найден: Hardware Fallback bypass-probe для NVMe недоступен"))
    if not shutil.which("ddrescue"):
        recommended_missing.append(_("gddrescue (ddrescue) — Safe Copy/Recovery v1 недоступен"))
        logger.warning(_("ddrescue не найден: Recovery модуль будет недоступен"))
    if not shutil.which("hdparm"):
        recommended_missing.append(_("hdparm (hdparm) — Power Management/ATA функции будут ограничены"))
        logger.warning(_("hdparm не найден: управление питанием HDD недоступно"))

    # ------------------------------------------------------------------
    # Optional tools (logged only, no popup)
    # ------------------------------------------------------------------

    if not shutil.which("opensuperclone"):
        fallback_optional_missing.append(
            _("OpenSuperClone (opensuperclone) — fallback recovery v1.1 недоступен")
        )
        logger.info(
            "opensuperclone не найден: fallback recovery path недоступен (необязательно)"
        )

    # ------------------------------------------------------------------
    # Show dialogs (Qt import deferred to avoid import-time side effects)
    # ------------------------------------------------------------------

    if missing_deps:
        _show_critical_dialog(missing_deps)
        return False

    if recommended_missing:
        _show_warning_dialog(recommended_missing, fallback_optional_missing)
    elif fallback_optional_missing:
        logger.info(
            "Опциональные recovery-инструменты отсутствуют: %s",
            ", ".join(fallback_optional_missing),
        )

    logger.info("Зависимости проверены успешно")
    return True


def _show_critical_dialog(missing_deps: list[str]) -> None:
    """Show a critical QMessageBox listing hard-missing dependencies."""
    import sys
    from PyQt6.QtWidgets import QApplication, QMessageBox

    _app = QApplication.instance() or QApplication(sys.argv)
    msg = QMessageBox()
    msg.setIcon(QMessageBox.Icon.Critical)
    msg.setWindowTitle(_("Ошибка зависимостей"))
    msg.setText(_("Отсутствуют необходимые компоненты:"))
    msg.setDetailedText("\n".join(f"• {dep}" for dep in missing_deps))
    msg.setInformativeText(
        _("Установите зависимости и настройте helper:\n"
        "sudo apt install smartmontools policykit-1\n"
        "./scripts/setup_pkexec_helper_policy.sh")
    )
    msg.exec()


def _show_warning_dialog(
    recommended_missing: list[str],
    fallback_optional_missing: list[str],
) -> None:
    """Show a warning QMessageBox listing recommended-missing dependencies."""
    import sys
    from PyQt6.QtWidgets import QApplication, QMessageBox

    _app = QApplication.instance() or QApplication(sys.argv)
    msg = QMessageBox()
    msg.setIcon(QMessageBox.Icon.Warning)
    msg.setWindowTitle(_("Рекомендуемые пакеты отсутствуют"))
    msg.setText(
        _("Следующие инструменты не найдены.\n"
        "Hardware Fallback Mode будет работать в ограниченном режиме:")
    )
    details = [f"• {dep}" for dep in recommended_missing]
    if fallback_optional_missing:
        details.append("")
        details.append(_("Опционально:"))
        details.extend(f"• {dep}" for dep in fallback_optional_missing)
    msg.setDetailedText("\n".join(details))
    msg.setInformativeText(
        _("Для полной диагностики/восстановления установите:\n"
        "sudo apt install sg3-utils nvme-cli gddrescue hdparm\n"
        "(OpenSuperClone устанавливается отдельно при необходимости)")
    )
    msg.setStandardButtons(QMessageBox.StandardButton.Ok)
    msg.exec()
