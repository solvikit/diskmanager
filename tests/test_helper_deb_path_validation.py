"""tests/test_helper_deb_path_validation.py — helper .deb path / URL allowlist tests.

Covers:
  - scripts/diskmanager-helper.py :: _is_allowed_deb_path / _resolve_allowed_cache_path
  - scripts/diskmanager-helper.py :: _is_allowed_repo_url
  - scripts/diskmanager-helper.py :: _cmd_install_local_deb (path gate)
  - scripts/diskmanager-helper.py :: _cmd_download_verified_deb (size cap, atomic write)
  - scripts/diskmanager-helper.py :: _cmd_sata_soft_plug/_cmd_ata_host_reset (fullmatch)
"""

import hashlib
import importlib.util
import io
import json
import os
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

_helper_path = Path(__file__).resolve().parent.parent / "scripts" / "diskmanager-helper.py"
_spec = importlib.util.spec_from_file_location("diskmanager_helper", _helper_path)
_helper = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_helper)

_BASE = "/var/cache/diskmanager"


def _make_logger():
    import logging
    return logging.getLogger("test_helper_deb")


def _capture(fn, *args, **kwargs):
    out = []
    with patch("sys.stdout") as mock_stdout:
        mock_stdout.write = lambda s: out.append(s)
        rc = fn(*args, **kwargs)
    payload = json.loads("".join(out))
    return rc, payload


# ---------------------------------------------------------------------------
# _is_allowed_deb_path
# ---------------------------------------------------------------------------

class TestIsAllowedDebPath:
    def test_valid_deb_accepted(self):
        assert _helper._is_allowed_deb_path(f"{_BASE}/pkg_1.0_amd64.deb") is True

    def test_nested_subdir_accepted(self):
        assert _helper._is_allowed_deb_path(f"{_BASE}/sub/dir/pkg.deb") is True

    def test_dotdot_traversal_rejected(self):
        assert _helper._is_allowed_deb_path(f"{_BASE}/../../tmp/evil.deb") is False

    def test_dotdot_suffix_stays_inside_accepted(self):
        # /var/cache/diskmanager/sub/../x.deb resolves inside base — allowed
        assert _helper._is_allowed_deb_path(f"{_BASE}/sub/../x.deb") is True

    def test_empty_string_rejected(self):
        assert _helper._is_allowed_deb_path("") is False

    def test_relative_path_rejected(self):
        assert _helper._is_allowed_deb_path("var/cache/diskmanager/x.deb") is False

    def test_base_dir_itself_rejected(self):
        assert _helper._is_allowed_deb_path(f"{_BASE}/") is False

    def test_non_deb_suffix_rejected(self):
        assert _helper._is_allowed_deb_path(f"{_BASE}/evil.sh") is False
        assert _helper._is_allowed_deb_path(f"{_BASE}/x.deb.sh") is False

    def test_prefix_only_no_slash_rejected(self):
        # /var/cache/diskmanager-evil/x.deb must NOT pass a prefix check
        assert _helper._is_allowed_deb_path("/var/cache/diskmanager-evil/x.deb") is False

    def test_symlink_escape_rejected(self, tmp_path):
        """A symlink inside the cache dir pointing outside must be rejected."""
        outside = tmp_path / "evil.deb"
        outside.write_bytes(b"deb")
        link = Path(_BASE) / "link_evil.deb"
        try:
            Path(_BASE).mkdir(parents=True, exist_ok=True)
            link.symlink_to(outside)
        except OSError as e:
            pytest.skip(f"cannot create cache-dir symlink: {e}")
        try:
            assert _helper._is_allowed_deb_path(str(link)) is False
        finally:
            link.unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# _cmd_install_local_deb — path gate integration
# ---------------------------------------------------------------------------

class TestInstallLocalDebGate:
    def test_traversal_path_rejected(self):
        rc, payload = _capture(
            _helper._cmd_install_local_deb,
            f"{_BASE}/../../tmp/evil.deb", _make_logger(),
        )
        assert rc == 2
        assert payload["error"] == "path_not_allowlisted"

    def test_non_deb_suffix_rejected(self):
        rc, payload = _capture(
            _helper._cmd_install_local_deb,
            f"{_BASE}/evil.sh", _make_logger(),
        )
        assert rc == 2
        assert payload["error"] == "path_not_allowlisted"

    def test_apt_installs_verified_private_copy(self, tmp_path):
        """apt-get получает проверенную копию (не исходный путь) и не удаляет пакеты."""
        deb = tmp_path / "pkg.deb"
        deb.write_bytes(b"fake-deb")
        import hashlib as _h
        (tmp_path / "pkg.deb.sha256").write_text(_h.sha256(b"fake-deb").hexdigest())
        with patch.object(_helper, "_DEB_CACHE_BASE", str(tmp_path)), \
             patch.object(_helper, "subprocess") as mock_sp:
            seen = []

            def fake_run(argv, **_kw):
                seen.append((argv, Path(argv[-1]).read_bytes(),
                             Path(argv[-1]).parent.stat().st_mode & 0o777))
                return MagicMock(returncode=0, stdout="ok", stderr="")

            mock_sp.run.side_effect = fake_run
            rc, payload = _capture(
                _helper._cmd_install_local_deb, str(deb), _make_logger())
        assert rc == 0, payload
        argv, content, dir_mode = seen[0]
        assert argv[:-1] == ["apt-get", "install", "-y", "--no-remove"]
        assert argv[-1].endswith("/pkg.deb") and argv[-1] != str(deb)
        assert content == b"fake-deb"
        assert dir_mode == 0o700
        assert not Path(argv[-1]).parent.exists()  # копия убрана


# ---------------------------------------------------------------------------
# _is_allowed_repo_url
# ---------------------------------------------------------------------------

class TestIsAllowedRepoUrl:
    def test_legit_opensuperclone(self):
        assert _helper._is_allowed_repo_url(
            "https://www.opensuperclone.com/dists") is True

    def test_legit_ppa(self):
        assert _helper._is_allowed_repo_url("https://ppa.launchpad.net") is True
        assert _helper._is_allowed_repo_url(
            "https://ppa.launchpad.net/user/ppa/ubuntu") is True

    def test_domain_suffix_evil_rejected(self):
        assert _helper._is_allowed_repo_url(
            "https://ppa.launchpad.net.evil.com/x") is False

    def test_http_scheme_rejected(self):
        assert _helper._is_allowed_repo_url("http://ppa.launchpad.net") is False

    def test_userinfo_rejected(self):
        assert _helper._is_allowed_repo_url(
            "https://user@ppa.launchpad.net") is False

    def test_nonstandard_port_rejected(self):
        assert _helper._is_allowed_repo_url(
            "https://ppa.launchpad.net:8443/x") is False

    def test_unicode_homoglyph_rejected(self):
        # Cyrillic 'а' in host — never equal to allowlisted host
        assert _helper._is_allowed_repo_url(
            "https://рра.launchpad.net") is False

    def test_malformed_url_rejected(self):
        assert _helper._is_allowed_repo_url("not-a-url") is False
        assert _helper._is_allowed_repo_url("") is False
        assert _helper._is_allowed_repo_url("https://") is False

    def test_wrong_path_prefix_rejected(self):
        # host allowlisted but required path prefix missing
        assert _helper._is_allowed_repo_url(
            "https://www.opensuperclone.com/other") is False

    def test_newline_sources_list_injection_rejected(self):
        # '\n' in path would inject an extra deb line into sources.list.d
        assert _helper._is_allowed_repo_url(
            "https://ppa.launchpad.net/\ndeb http://evil.com/repo ./") is False

    def test_spaces_and_controls_rejected(self):
        assert _helper._is_allowed_repo_url(
            "https://ppa.launchpad.net/x y") is False
        assert _helper._is_allowed_repo_url(
            "https://ppa.launchpad.net/x\tdeb") is False


class TestInstallFromAltRepoGate:
    def test_evil_domain_rejected(self):
        rc, payload = _capture(
            _helper._cmd_install_from_alt_repo,
            "opensuperclone", "https://ppa.launchpad.net.evil.com/x",
            _make_logger(),
        )
        assert rc == 2
        assert payload["error"] == "repo_url_not_allowlisted"


# ---------------------------------------------------------------------------
# _cmd_download_verified_deb
# ---------------------------------------------------------------------------

class _FakeResp:
    """Minimal context-manager streaming response for urlopen mocks."""

    def __init__(self, chunks):
        self._chunks = chunks

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self, n=-1):
        if n == -1:
            data = b"".join(self._chunks)
            self._chunks = []
            return data
        return self._chunks.pop(0) if self._chunks else b""


class TestDownloadVerifiedDeb:
    def _spec(self, tmp_path, content):
        dest = str(tmp_path / "pkg.deb")
        return {
            "url": "https://example.com/pkg.deb",
            "sha256": hashlib.sha256(content).hexdigest(),
            "dest": dest,
        }, dest

    def _ctx(self, tmp_path, spec, resp):
        return (
            patch.dict(_helper._VERIFIED_DEB_ALLOWLIST, {"pkg": spec}, clear=True),
            patch.object(_helper, "_DEB_CACHE_BASE", str(tmp_path)),
            patch("urllib.request.urlopen", return_value=resp),
        )

    def test_download_writes_deb_and_sidecar(self, tmp_path):
        content = b"fake-deb-content" * 10
        spec, dest = self._spec(tmp_path, content)
        c1, c2, c3 = self._ctx(tmp_path, spec, _FakeResp([content]))
        with c1, c2, c3:
            rc, payload = _capture(
                _helper._cmd_download_verified_deb, "pkg", _make_logger())
        assert rc == 0, payload
        assert Path(dest).read_bytes() == content
        sidecar = Path(dest + ".sha256")
        assert sidecar.exists()
        assert spec["sha256"] in sidecar.read_text()
        # no leftover temp files
        assert not [p for p in tmp_path.iterdir() if p.name.startswith(".dl-")]

    def test_sha_mismatch_rejected_no_file(self, tmp_path):
        spec, dest = self._spec(tmp_path, b"expected")
        c1, c2, c3 = self._ctx(tmp_path, spec, _FakeResp([b"different-bytes"]))
        with c1, c2, c3:
            rc, payload = _capture(
                _helper._cmd_download_verified_deb, "pkg", _make_logger())
        assert rc == 1
        assert payload["error"] == "integrity_check_failed"
        assert not Path(dest).exists()
        assert not [p for p in tmp_path.iterdir() if p.name.startswith(".dl-")]

    def test_oversize_download_aborted(self, tmp_path):
        spec, dest = self._spec(tmp_path, b"x")
        chunks = [b"y" * 65536] * 20  # >1 MiB; limit patched below
        c1, c2, c3 = self._ctx(tmp_path, spec, _FakeResp(chunks))
        with c1, c2, c3, patch.object(_helper, "_MAX_DEB_BYTES", 65536):
            rc, payload = _capture(
                _helper._cmd_download_verified_deb, "pkg", _make_logger())
        assert rc == 1
        assert payload["error"] in ("download_failed", "download_too_large")
        assert not Path(dest).exists()
        assert not [p for p in tmp_path.iterdir() if p.name.startswith(".dl-")]


# ---------------------------------------------------------------------------
# regex fullmatch hardening (trailing-newline bypass)
# ---------------------------------------------------------------------------

class TestRegexFullmatch:
    def test_host_with_newline_rejected(self):
        rc, payload = _capture(
            _helper._cmd_sata_soft_plug, "host0\n", "", _make_logger())
        assert rc == 2
        assert payload["error"] == "invalid_host"

    def test_target_with_newline_rejected(self):
        rc, payload = _capture(
            _helper._cmd_sata_soft_plug, "host0", "target0:0:0\n",
            _make_logger())
        assert rc == 2
        assert payload["error"] == "invalid_target"

    def test_ata_host_reset_newline_rejected(self):
        rc, payload = _capture(
            _helper._cmd_ata_host_reset, "host0\n", _make_logger())
        assert rc == 2
        assert payload["error"] == "invalid_host"

    def test_pcie_flr_newline_rejected(self):
        rc, payload = _capture(
            _helper._cmd_pcie_flr, "0000:00:1f.2\n", _make_logger())
        assert rc == 2
        assert payload["error"] == "invalid_bdf"
