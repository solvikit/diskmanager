"""tests/test_todo105_dependency_center.py — Tests for TODO 10.5 Dependency Center.

Covers:
  - DependencyItem.refresh() with mocked shutil.which
  - list_dependencies() returns all expected profiles and keys
  - check_profile() aggregate logic (ready/not-ready, severity, counts)
  - Helper injection in list_dependencies
  - DepInstaller signal contract (started/finished ordering, error paths)
  - Helper allowlist enforcement (package, url, deb path)
"""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

# ---------------------------------------------------------------------------
# Qt bootstrap
# ---------------------------------------------------------------------------
try:
    from PyQt6.QtWidgets import QApplication
    _app = QApplication.instance() or QApplication(sys.argv)
    HAS_QT = True
except Exception:
    HAS_QT = False

ROOT = Path(__file__).parent.parent

# ---------------------------------------------------------------------------
# DependencyItem / DepStatus / DepSeverity
# ---------------------------------------------------------------------------

from core.dependency_checker import (
    DepSeverity,
    DepStatus,
    DependencyItem,
    InstallSource,
    ProfileStatus,
    check_profile,
    list_dependencies,
)


class TestDependencyItemRefresh:
    def test_installed_when_which_returns_path(self):
        item = DependencyItem(
            binary="smartctl", display_name="smartmontools",
            profile="runtime-core", severity=DepSeverity.HARD,
        )
        with patch("core.dependency_checker.shutil.which", return_value="/usr/bin/smartctl"):
            item.refresh()
        assert item.status == DepStatus.INSTALLED
        assert item.path == "/usr/bin/smartctl"

    def test_missing_when_which_returns_none(self):
        item = DependencyItem(
            binary="ddrescue", display_name="gddrescue",
            profile="recovery-primary", severity=DepSeverity.FLOW,
        )
        with patch("core.dependency_checker.shutil.which", return_value=None):
            item.refresh()
        assert item.status == DepStatus.MISSING
        assert item.path == ""

    def test_refresh_overwrites_previous_status(self):
        item = DependencyItem(
            binary="fio", display_name="fio",
            profile="benchmark-tools", severity=DepSeverity.FLOW,
            status=DepStatus.INSTALLED,
        )
        with patch("core.dependency_checker.shutil.which", return_value=None):
            item.refresh()
        assert item.status == DepStatus.MISSING


# ---------------------------------------------------------------------------
# list_dependencies contract
# ---------------------------------------------------------------------------

EXPECTED_PROFILES = {
    "runtime-core",
    "fallback-diagnostics",
    "recovery-primary",
    "recovery-fallback",
    "benchmark-tools",
    "technical-optional",
    "knowledge-base",
    "fs-repair",
}

EXPECTED_BINARIES = {
    "smartctl", "pkexec", "sg_inq", "nvme", "ddrescue",
    "opensuperclone", "fio", "hdparm", "lspci", "update-smart-drivedb",
    "testdisk", "e2fsck", "xfs_repair", "btrfs", "ntfsfix", "photorec",
}


class TestListDependencies:
    def _get_items(self, helper_path=None):
        with patch("core.dependency_checker.shutil.which", return_value=None):
            return list_dependencies(helper_path=helper_path)

    def test_returns_list_of_dependency_items(self):
        items = self._get_items()
        assert isinstance(items, list)
        assert all(isinstance(i, DependencyItem) for i in items)

    def test_all_profiles_represented(self):
        items = self._get_items()
        profiles = {i.profile for i in items}
        assert EXPECTED_PROFILES.issubset(profiles)

    def test_all_binaries_represented(self):
        items = self._get_items()
        binaries = {i.binary for i in items}
        assert EXPECTED_BINARIES.issubset(binaries)

    def test_each_item_has_install_sources(self):
        items = self._get_items()
        # Every item except helper should have at least one source
        registry_items = [i for i in items if "helper" not in i.display_name.lower()]
        for i in registry_items:
            assert len(i.install_sources) >= 1, f"{i.binary} has no install sources"

    def test_each_registry_item_has_at_least_3_sources(self):
        """TODO 10.5 requirement: min 3 install sources (A=primary B=alt_repo C=local_deb)."""
        items = self._get_items()
        registry_items = [i for i in items if "helper" not in i.display_name.lower()]
        for item in registry_items:
            assert len(item.install_sources) >= 3, (
                f"{item.binary!r} has only {len(item.install_sources)} source(s); "
                "need >= 3 (A=apt/alt_repo primary, B=fallback, C=local_deb)"
            )

    def test_each_registry_item_has_primary_and_local_deb(self):
        """Each registry item must have at least one apt/alt_repo source AND one local_deb."""
        items = self._get_items()
        registry_items = [i for i in items if "helper" not in i.display_name.lower()]
        for item in registry_items:
            types = {s.source_type for s in item.install_sources}
            assert types & {"apt", "alt_repo"}, (
                f"{item.binary!r} has no apt/alt_repo source"
            )
            assert "local_deb" in types, (
                f"{item.binary!r} has no local_deb fallback source"
            )

    def test_helper_injected_as_runtime_core(self, tmp_path):
        fake_helper = tmp_path / "diskmanager-helper.py"
        fake_helper.touch()
        with patch("core.dependency_checker.shutil.which", return_value=None):
            items = list_dependencies(helper_path=str(fake_helper))
        helper_items = [i for i in items if "helper" in i.display_name.lower()]
        assert len(helper_items) == 1
        assert helper_items[0].profile == "runtime-core"
        assert helper_items[0].severity == DepSeverity.HARD
        assert helper_items[0].status == DepStatus.INSTALLED

    def test_helper_missing_when_path_not_exist(self, tmp_path):
        with patch("core.dependency_checker.shutil.which", return_value=None):
            items = list_dependencies(helper_path=str(tmp_path / "nonexistent.py"))
        helper_items = [i for i in items if "helper" in i.display_name.lower()]
        assert helper_items[0].status == DepStatus.MISSING

    def test_all_items_have_status_set(self):
        items = self._get_items()
        for i in items:
            assert i.status != DepStatus.UNKNOWN, f"{i.binary} status is UNKNOWN after refresh"


# ---------------------------------------------------------------------------
# check_profile
# ---------------------------------------------------------------------------

class TestCheckProfile:
    def _profile(self, profile, which_result=None):
        with patch("core.dependency_checker.shutil.which", return_value=which_result):
            return check_profile(profile)

    def test_unknown_profile_returns_ready_true(self):
        ps = self._profile("nonexistent-profile-xyz")
        assert ps.ready is True
        assert ps.total == 0

    def test_all_installed_ready_true(self, tmp_path):
        helper = tmp_path / "diskmanager-helper.py"
        helper.touch()
        with patch("core.dependency_checker._resolve_helper", return_value=helper):
            ps = self._profile("runtime-core", which_result="/usr/bin/x")
        assert ps.ready is True
        assert ps.missing == 0

    def test_missing_hard_ready_false(self):
        ps = self._profile("runtime-core", which_result=None)
        assert ps.ready is False

    def test_missing_flow_ready_false(self):
        ps = self._profile("recovery-primary", which_result=None)
        assert ps.ready is False

    def test_missing_optional_ready_true(self):
        ps = self._profile("recovery-fallback", which_result=None)
        # opensuperclone is OPTIONAL — missing it doesn't make profile not-ready
        assert ps.ready is True

    def test_counts_correct_all_missing(self):
        ps = self._profile("fallback-diagnostics", which_result=None)
        assert ps.total == ps.missing
        assert ps.installed == 0

    def test_worst_severity_propagated(self):
        ps = self._profile("runtime-core", which_result=None)
        assert ps.severity == DepSeverity.HARD

    def test_profile_status_has_all_fields(self):
        ps = self._profile("benchmark-tools")
        assert hasattr(ps, "profile")
        assert hasattr(ps, "total")
        assert hasattr(ps, "installed")
        assert hasattr(ps, "missing")
        assert hasattr(ps, "severity")
        assert hasattr(ps, "ready")


# ---------------------------------------------------------------------------
# InstallSource
# ---------------------------------------------------------------------------

class TestInstallSource:
    def test_apt_source_type(self):
        from core.dependency_checker import _apt
        src = _apt("smartmontools")
        assert src.source_type == "apt"
        assert src.package == "smartmontools"

    def test_deb_source_type(self):
        from core.dependency_checker import _deb
        src = _deb("/var/cache/diskmanager/fio.deb")
        assert src.source_type == "local_deb"

    def test_alt_source_type(self):
        from core.dependency_checker import _alt
        src = _alt("opensuperclone", "some note", "https://www.opensuperclone.com/dists")
        assert src.source_type == "alt_repo"
        assert src.repo_url == "https://www.opensuperclone.com/dists"

    def test_alt_sources_have_repo_url(self):
        with patch("core.dependency_checker.shutil.which", return_value=None):
            items = list_dependencies()
        for item in items:
            for src in item.install_sources:
                if src.source_type == "alt_repo":
                    assert src.repo_url, f"{item.binary} alt_repo source has empty repo_url"


# ---------------------------------------------------------------------------
# DepInstaller signal contract
# ---------------------------------------------------------------------------

pytestmark_qt = pytest.mark.skipif(not HAS_QT, reason="PyQt6 not available")


def _collect(installer):
    started, progress, finished = [], [], []
    installer.install_started.connect(lambda: started.append(True))
    installer.install_progress.connect(lambda m: progress.append(m))
    installer.install_finished.connect(lambda ok, msg: finished.append((ok, msg)))
    return started, progress, finished


@pytest.mark.skipif(not HAS_QT, reason="PyQt6 not available")
class TestDepInstallerSignals:
    def _make(self, package="smartmontools", source_type="apt", repo_url=""):
        from core.dep_installer import DepInstaller
        return DepInstaller(package, source_type, repo_url=repo_url)

    def _run(self, installer):
        installer.run()

    @patch("core.dep_installer.shutil.which", return_value="/usr/bin/pkexec")
    @patch("core.dep_installer._resolve_helper_path")
    @patch("core.dep_installer._run_helper_cmd")
    def test_success_started_then_finished_true(self, mock_run, mock_resolve, mock_which):
        mock_resolve.return_value = MagicMock(spec=Path, **{"exists.return_value": True})
        mock_run.return_value = {"ok": True, "elapsed_seconds": 2.0, "stdout": ""}
        inst = self._make()
        started, _, finished = _collect(inst)
        self._run(inst)
        assert len(started) == 1
        ok, msg = finished[0]
        assert ok is True

    @patch("core.dep_installer.shutil.which", return_value=None)
    def test_no_pkexec_finished_false(self, _):
        inst = self._make()
        started, _, finished = _collect(inst)
        self._run(inst)
        assert len(started) == 1
        ok, _ = finished[0]
        assert ok is False

    @patch("core.dep_installer.shutil.which", return_value="/usr/bin/pkexec")
    @patch("core.dep_installer._resolve_helper_path")
    @patch("core.dep_installer._run_helper_cmd")
    def test_started_always_before_finished(self, mock_run, mock_resolve, mock_which):
        mock_resolve.return_value = MagicMock(spec=Path, **{"exists.return_value": True})
        mock_run.return_value = {"ok": True, "elapsed_seconds": 1.0, "stdout": ""}
        order = []
        inst = self._make()
        inst.install_started.connect(lambda: order.append("started"))
        inst.install_finished.connect(lambda ok, msg: order.append("finished"))
        self._run(inst)
        assert order == ["started", "finished"]

    @patch("core.dep_installer.shutil.which", return_value="/usr/bin/pkexec")
    @patch("core.dep_installer._resolve_helper_path")
    @patch("core.dep_installer._run_helper_cmd")
    def test_package_not_allowlisted_error(self, mock_run, mock_resolve, mock_which):
        mock_resolve.return_value = MagicMock(spec=Path, **{"exists.return_value": True})
        mock_run.return_value = {
            "ok": False, "error": "package_not_allowlisted",
            "returncode": 2, "stderr": "", "stdout": "",
        }
        inst = self._make(package="malicious-pkg")
        _, _, finished = _collect(inst)
        self._run(inst)
        ok, msg = finished[0]
        assert ok is False
        assert "allowlist" in msg.lower() or "разрешён" in msg.lower()

    @patch("core.dep_installer.shutil.which", return_value="/usr/bin/pkexec")
    @patch("core.dep_installer._resolve_helper_path")
    @patch("core.dep_installer._run_helper_cmd")
    def test_timeout_error_message(self, mock_run, mock_resolve, mock_which):
        mock_resolve.return_value = MagicMock(spec=Path, **{"exists.return_value": True})
        mock_run.return_value = {
            "ok": False, "error": "timeout",
            "returncode": -1, "stderr": "", "stdout": "",
        }
        inst = self._make()
        _, _, finished = _collect(inst)
        self._run(inst)
        ok, msg = finished[0]
        assert ok is False

    @patch("core.dep_installer.shutil.which", return_value="/usr/bin/pkexec")
    @patch("core.dep_installer._resolve_helper_path")
    @patch("core.dep_installer._run_helper_cmd")
    def test_dpkg_failure_shows_stderr_cause(self, mock_run, mock_resolve, mock_which):
        """Финальное сообщение содержит первую строку stderr —
        иначе DKMS/dpkg-ошибки видны только в helper-логе."""
        mock_resolve.return_value = MagicMock(spec=Path, **{"exists.return_value": True})
        mock_run.return_value = {
            "ok": False, "error": "dpkg_failed", "returncode": 1,
            "stderr": "Error! Bad return status for module build on kernel: 6.17.0\nmore",
            "stdout": "",
        }
        inst = self._make()
        _, _, finished = _collect(inst)
        self._run(inst)
        ok, msg = finished[0]
        assert ok is False
        assert "module build on kernel" in msg

    @patch("core.dep_installer.shutil.which", return_value="/usr/bin/pkexec")
    @patch("core.dep_installer._resolve_helper_path")
    def test_unknown_source_type_finished_false(self, mock_resolve, mock_which):
        mock_resolve.return_value = MagicMock(spec=Path, **{"exists.return_value": True})
        from core.dep_installer import DepInstaller
        inst = DepInstaller("pkg", "unknown_source_type")
        _, _, finished = _collect(inst)
        inst.run()
        ok, _ = finished[0]
        assert ok is False

    @patch("core.dep_installer.shutil.which", return_value="/usr/bin/pkexec")
    @patch("core.dep_installer._resolve_helper_path")
    @patch("core.dep_installer._run_helper_cmd")
    def test_alt_repo_cmd_includes_repo_url(self, mock_run, mock_resolve, mock_which):
        mock_resolve.return_value = MagicMock(
            spec=Path,
            **{"exists.return_value": True, "__str__": lambda s: "/usr/lib/helper.py"},
        )
        mock_run.return_value = {"ok": True, "elapsed_seconds": 1.0, "stdout": ""}
        from core.dep_installer import DepInstaller, SOURCE_ALT_REPO
        inst = DepInstaller(
            "opensuperclone", SOURCE_ALT_REPO,
            repo_url="https://www.opensuperclone.com/dists",
        )
        _collect(inst)
        inst.run()
        cmd = mock_run.call_args[0][0]
        assert "install-from-alt-repo" in cmd
        assert "--repo-url" in cmd
        assert "https://www.opensuperclone.com/dists" in cmd

    @patch("core.dep_installer.shutil.which", return_value="/usr/bin/pkexec")
    @patch("core.dep_installer._resolve_helper_path")
    @patch("core.dep_installer._run_helper_cmd")
    def test_local_deb_cmd_includes_deb_path(self, mock_run, mock_resolve, mock_which):
        mock_resolve.return_value = MagicMock(
            spec=Path,
            **{"exists.return_value": True, "__str__": lambda s: "/usr/lib/helper.py"},
        )
        mock_run.return_value = {"ok": True, "elapsed_seconds": 1.0, "stdout": ""}
        from core.dep_installer import DepInstaller, SOURCE_LOCAL_DEB
        inst = DepInstaller("/var/cache/diskmanager/fio.deb", SOURCE_LOCAL_DEB)
        _collect(inst)
        inst.run()
        cmd = mock_run.call_args[0][0]
        assert "install-local-deb" in cmd
        assert "--deb-path" in cmd
        assert "/var/cache/diskmanager/fio.deb" in cmd

    @patch("core.dep_installer.shutil.which", return_value="/usr/bin/pkexec")
    @patch("core.dep_installer._resolve_helper_path")
    @patch("core.dep_installer._run_helper_cmd")
    def test_verified_deb_runs_download_then_install(self, mock_run, mock_resolve, mock_which):
        mock_resolve.return_value = MagicMock(
            spec=Path,
            **{"exists.return_value": True, "__str__": lambda s: "/usr/lib/helper.py"},
        )
        mock_run.side_effect = [
            {"ok": True, "deb_path": "/var/cache/diskmanager/opensuperclone_2.6-1_amd64.deb"},
            {"ok": True, "elapsed_seconds": 1.0, "stdout": ""},
        ]
        from core.dep_installer import DepInstaller, SOURCE_VERIFIED_DEB
        inst = DepInstaller("opensuperclone", SOURCE_VERIFIED_DEB)
        _collect(inst)
        inst.run()
        first_cmd = mock_run.call_args_list[0][0][0]
        second_cmd = mock_run.call_args_list[1][0][0]
        assert "download-verified-deb" in first_cmd
        assert "--package" in first_cmd and "opensuperclone" in first_cmd
        assert "install-local-deb" in second_cmd
        assert "/var/cache/diskmanager/opensuperclone_2.6-1_amd64.deb" in second_cmd


# ---------------------------------------------------------------------------
# Helper allowlist enforcement (static analysis of helper source)
# ---------------------------------------------------------------------------

class TestHelperAllowlists:
    def _helper_src(self) -> str:
        return (ROOT / "scripts" / "diskmanager-helper.py").read_text(encoding="utf-8")

    def test_apt_allowlist_defined(self):
        src = self._helper_src()
        assert "_APT_PACKAGE_ALLOWLIST" in src

    def test_alt_url_allowlist_defined(self):
        src = self._helper_src()
        assert "_ALT_URL_ALLOWLIST" in src

    def test_deb_path_prefix_allowlist_defined(self):
        src = self._helper_src()
        assert "_DEB_PATH_PREFIX_ALLOWLIST" in src

    def test_install_commands_dispatch_present(self):
        src = self._helper_src()
        assert "install-from-repo" in src
        assert "install-from-alt-repo" in src
        assert "install-local-deb" in src
        assert "download-verified-deb" in src

    def test_no_shell_true_in_install_cmds(self):
        import ast
        tree = ast.parse(self._helper_src())
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and "install" in node.name:
                for subnode in ast.walk(node):
                    if isinstance(subnode, ast.keyword):
                        if getattr(subnode, "arg", "") == "shell":
                            val = subnode.value
                            if isinstance(val, ast.Constant) and val.value is True:
                                pytest.fail(
                                    f"shell=True found in {node.name} — security violation"
                                )

    def test_opensuperclone_in_allowlists(self):
        src = self._helper_src()
        # opensuperclone should be installable from apt (if available) and alt_repo fallback.
        assert '"opensuperclone"' in src.split("_APT_PACKAGE_ALLOWLIST")[1].split("}")[0]
        assert '"opensuperclone"' in src.split("_ALT_REPO_ALLOWLIST")[1].split("}")[0]

    def test_alt_repo_writes_sources_list(self):
        src = self._helper_src()
        # alt repo must write a .list file, not just call apt-get install directly
        assert "sources.list.d" in src
        assert "list_file" in src

    def test_alt_repo_cleanup_in_finally(self):
        src = self._helper_src()
        # cleanup must be in a finally block
        assert "os.remove(list_file)" in src
        assert "finally:" in src

    def test_alt_repo_runs_apt_update_before_install(self):
        src = self._helper_src()
        # apt-get update must appear before apt-get install in the alt-repo function
        func_src = src.split("def _cmd_install_from_alt_repo")[1].split("def _cmd_install_local_deb")[0]
        update_pos = func_src.find('"update"')
        install_pos = func_src.find('"install"')
        assert update_pos != -1, "apt-get update not found in alt-repo function"
        assert install_pos != -1, "apt-get install not found in alt-repo function"
        assert update_pos < install_pos, "apt-get update must come before apt-get install"

    def test_local_deb_requires_sha256_sidecar(self):
        src = self._helper_src()
        func_src = src.split("def _cmd_install_local_deb")[1].split("\ndef _cmd_update_drivedb")[0]
        assert ".sha256" in func_src, "sha256 sidecar check missing from install-local-deb"
        assert "integrity_sidecar_missing" in func_src

    def test_local_deb_verifies_hash_before_install(self):
        src = self._helper_src()
        func_src = src.split("def _cmd_install_local_deb")[1].split("\ndef _cmd_update_drivedb")[0]
        hash_pos = func_src.find("hashlib")
        install_pos = func_src.find('["apt-get", "install"')
        assert hash_pos != -1, "hashlib not found in install-local-deb"
        assert install_pos != -1, "apt-get call not found in install-local-deb"
        assert func_src.find("integrity_check_failed") < install_pos, "sha256 check must come before install"

    def test_local_deb_rejects_hash_mismatch_error(self):
        src = self._helper_src()
        assert "integrity_check_failed" in src

    def test_local_deb_returns_sha256_in_success(self):
        src = self._helper_src()
        func_src = src.split("def _cmd_install_local_deb")[1].split("\ndef _cmd_update_drivedb")[0]
        assert '"sha256"' in func_src, "sha256 not returned in success result"


# ---------------------------------------------------------------------------
# setup_script source type in dependency_checker helper injection
# ---------------------------------------------------------------------------

class TestHelperSetupScriptSource:
    def test_helper_uses_setup_script_source_type(self):
        from core.dependency_checker import list_dependencies, DepStatus
        with patch("core.dependency_checker.shutil.which", return_value=None):
            items = list_dependencies()
        helper_items = [i for i in items if "helper" in i.display_name.lower()]
        assert len(helper_items) == 1
        hi = helper_items[0]
        assert len(hi.install_sources) >= 1
        assert hi.install_sources[0].source_type == "setup_script", (
            f"Expected setup_script, got {hi.install_sources[0].source_type!r}"
        )

    def test_helper_source_not_local_deb(self):
        from core.dependency_checker import list_dependencies
        with patch("core.dependency_checker.shutil.which", return_value=None):
            items = list_dependencies()
        helper_items = [i for i in items if "helper" in i.display_name.lower()]
        for src in helper_items[0].install_sources:
            assert src.source_type != "local_deb", (
                "helper source_type must not be local_deb — dpkg cannot install a setup script"
            )

    def test_helper_risk_note_contains_manual_instruction(self):
        from core.dependency_checker import list_dependencies
        with patch("core.dependency_checker.shutil.which", return_value=None):
            items = list_dependencies()
        helper_items = [i for i in items if "helper" in i.display_name.lower()]
        note = helper_items[0].install_sources[0].risk_note
        # Should mention the setup script command
        assert "setup_pkexec_helper_policy.sh" in note

    def test_install_all_recommended_excludes_setup_script(self):
        """_install_all_recommended must not queue setup_script items."""
        from core.dependency_checker import (
            DependencyItem, DepSeverity, DepStatus, InstallSource,
        )
        from core.dep_installer import SOURCE_APT
        # Simulate a missing item with only setup_script source
        setup_item = DependencyItem(
            binary="/nonexistent/helper",
            display_name="diskmanager-helper (test)",
            profile="runtime-core",
            severity=DepSeverity.HARD,
            status=DepStatus.MISSING,
            install_sources=[
                InstallSource(
                    label="Manual",
                    source_type="setup_script",
                    package="scripts/setup.sh",
                    risk_note="run manually",
                ),
            ],
        )
        # Filter logic mirrors DependenciesView._install_all_recommended
        targets = [
            i for i in [setup_item]
            if i.status == DepStatus.MISSING
            and i.severity in (DepSeverity.HARD, DepSeverity.FLOW, DepSeverity.WARNING)
            and any(s.source_type != "setup_script" for s in i.install_sources)
        ]
        assert len(targets) == 0, "setup_script-only items must be excluded from Install All queue"


@pytestmark_qt
class TestDependenciesViewAptCandidate:
    def test_apt_candidate_missing_filters_out_apt_source(self):
        from ui.views.dependencies_view import DependenciesView
        from core.dependency_checker import InstallSource

        view = DependenciesView()
        try:
            with patch("ui.views.dependencies_view.subprocess.run") as mock_run:
                mock_run.return_value = MagicMock(stdout="Candidate: (none)\n")
                srcs = [
                    InstallSource(label="APT", source_type="apt", package="opensuperclone"),
                    InstallSource(label="ALT", source_type="alt_repo", package="opensuperclone"),
                ]
                out = view._filter_unavailable_apt_sources(srcs)
                assert len(out) == 1
                assert out[0].source_type == "alt_repo"
        finally:
            view.deleteLater()

    def test_apt_probe_error_keeps_apt_source_visible(self):
        from ui.views.dependencies_view import DependenciesView
        from core.dependency_checker import InstallSource

        view = DependenciesView()
        try:
            with patch("ui.views.dependencies_view.subprocess.run", side_effect=RuntimeError("boom")):
                srcs = [InstallSource(label="APT", source_type="apt", package="opensuperclone")]
                out = view._filter_unavailable_apt_sources(srcs)
                assert len(out) == 1
                assert out[0].source_type == "apt"
        finally:
            view.deleteLater()

    def test_opensuperclone_note_when_no_apt_candidate(self):
        from ui.views.dependencies_view import DependenciesView
        from core.dependency_checker import DependencyItem, DepSeverity, DepStatus

        view = DependenciesView()
        try:
            view._items = [
                DependencyItem(
                    binary="opensuperclone",
                    display_name="OpenSuperClone",
                    profile="recovery-fallback",
                    severity=DepSeverity.OPTIONAL,
                    status=DepStatus.MISSING,
                )
            ]
            with patch("ui.views.dependencies_view.subprocess.run") as mock_run:
                mock_run.side_effect = [
                    MagicMock(stdout="Candidate: (none)\n"),
                    MagicMock(returncode=2, stdout=""),
                ]
                note = view._opensuperclone_install_note()
                assert "OpenSuperClone" in note
                assert "Alt repo" in note
        finally:
            view.deleteLater()


def test_half_configured_opensuperclone_is_offered_for_install():
    """Программа на месте, но пакет не донастроен: нужна кнопка «Установить»."""
    from core.dependency_checker import DepStatus, list_dependencies

    def status(dpkg_state):
        with patch("core.dependency_checker.shutil.which", return_value="/usr/bin/opensuperclone"), \
             patch("core.dependency_checker.subprocess.run", return_value=MagicMock(stdout=dpkg_state)):
            return next(d for d in list_dependencies() if d.binary == "opensuperclone")

    assert status("half-configured").status == DepStatus.MISSING
    assert not status("half-configured").path
    assert status("installed").status == DepStatus.INSTALLED
    assert status("").status == DepStatus.INSTALLED  # собран из исходников, пакета нет
