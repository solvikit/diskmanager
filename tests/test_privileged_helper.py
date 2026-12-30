import unittest
from unittest.mock import patch, MagicMock
from core.privileged_helper import (
    sg_reset_via_helper,
    nvme_reset_via_helper,
    pcie_flr_via_helper,
    sata_soft_plug_via_helper,
    sg_logs_via_helper,
    nvme_error_log_via_helper
)

class TestPrivilegedHelper(unittest.TestCase):
    @patch("subprocess.run")
    def test_sg_reset_via_helper(self, mock_run):
        mock_run.return_value = MagicMock(returncode=0, stdout='{"ok": true}', stderr="")
        res = sg_reset_via_helper("/dev/sda")
        self.assertTrue(res["ok"])
        mock_run.assert_called()
        args = mock_run.call_args[0][0]
        self.assertIn("sg-reset", args)
        self.assertIn("--device", args)
        self.assertIn("/dev/sda", args)

    @patch("subprocess.run")
    def test_nvme_reset_via_helper(self, mock_run):
        mock_run.return_value = MagicMock(returncode=0, stdout='{"ok": true}', stderr="")
        res = nvme_reset_via_helper("/dev/nvme0n1")
        self.assertTrue(res["ok"])
        mock_run.assert_called()
        args = mock_run.call_args[0][0]
        self.assertIn("nvme-reset", args)

    @patch("subprocess.run")
    def test_pcie_flr_via_helper(self, mock_run):
        mock_run.return_value = MagicMock(returncode=0, stdout='{"ok": true}', stderr="")
        res = pcie_flr_via_helper("0000:01:00.0")
        self.assertTrue(res["ok"])
        mock_run.assert_called()
        args = mock_run.call_args[0][0]
        self.assertIn("pcie-flr", args)
        self.assertIn("--bdf", args)
        self.assertIn("0000:01:00.0", args)

    @patch("subprocess.run")
    def test_sata_soft_plug_via_helper(self, mock_run):
        mock_run.return_value = MagicMock(returncode=0, stdout='{"ok": true}', stderr="")
        res = sata_soft_plug_via_helper("host0", "target0:0:0")
        self.assertTrue(res["ok"])
        mock_run.assert_called()
        args = mock_run.call_args[0][0]
        self.assertIn("sata-soft-plug", args)

    @patch("subprocess.run")
    def test_sg_logs_via_helper(self, mock_run):
        mock_run.return_value = MagicMock(returncode=0, stdout='{"ok": true, "stdout": "scsi logs"}', stderr="")
        res = sg_logs_via_helper("/dev/sda")
        self.assertTrue(res["ok"])
        self.assertEqual(res["stdout"], "scsi logs")
        mock_run.assert_called()
        args = mock_run.call_args[0][0]
        self.assertIn("sg-logs", args)

    @patch("subprocess.run")
    def test_nvme_error_log_via_helper(self, mock_run):
        mock_run.return_value = MagicMock(returncode=0, stdout='{"ok": true, "data": {"errors": []}}', stderr="")
        res = nvme_error_log_via_helper("/dev/nvme0n1")
        self.assertTrue(res["ok"])
        self.assertEqual(res["data"]["errors"], [])
        mock_run.assert_called()
        args = mock_run.call_args[0][0]
        self.assertIn("nvme-error-log", args)

class TestRecoveryProcessCheckClient(unittest.TestCase):
    @patch("subprocess.run")
    def test_recovery_process_check_via_helper(self, mock_run):
        from core.privileged_helper import recovery_process_check_via_helper
        mock_run.return_value = MagicMock(
            returncode=0,
            stdout='{"ok": true, "running": false, "confirmed": true}',
            stderr="")
        res = recovery_process_check_via_helper()
        self.assertTrue(res["ok"])
        self.assertFalse(res["running"])
        args = mock_run.call_args[0][0]
        self.assertIn("recovery-process-check", args)


if __name__ == "__main__":
    unittest.main()


class TestSupervisedHelperCmd(unittest.TestCase):
    """refresh-run: по дедлайну НЕ убиваем — просим хелпер остановиться
    сам (refresh-stop → SIGTERM → abort между блоками + fsync)."""

    def _popen(self, seq):
        proc = MagicMock()
        proc.pid = 4321
        proc.returncode = 0
        proc.communicate = MagicMock(side_effect=seq)
        return proc

    @patch("core.privileged_helper.os.killpg")
    @patch("core.privileged_helper.subprocess.run")
    @patch("core.privileged_helper.subprocess.Popen")
    def test_soft_stop_on_timeout(self, mock_popen, mock_run, mock_killpg):
        from core import privileged_helper as ph
        import subprocess as _sp

        proc = self._popen([
            _sp.TimeoutExpired(cmd="x", timeout=1),
            ('{"ok": true, "aborted": true, "stop_requested": true}', ""),
        ])
        mock_popen.return_value = proc
        res = ph._run_helper_cmd_supervised(
            ["pkexec", "h", "refresh-run", "--device", "/dev/sdb"],
            timeout=1, stop_cmd=["pkexec", "h", "refresh-stop"],
            log=ph.logger)
        # Мягкая остановка вызвана; SIGKILL не понадобился.
        stop_calls = [c[0][0] for c in mock_run.call_args_list]
        assert any("refresh-stop" in c for c in stop_calls)
        mock_killpg.assert_not_called()
        assert res["ok"] is True and res["aborted"] is True

    @patch("core.privileged_helper.os.killpg")
    @patch("core.privileged_helper.subprocess.run")
    @patch("core.privileged_helper.subprocess.Popen")
    def test_sigkill_after_grace(self, mock_popen, mock_run, mock_killpg):
        from core import privileged_helper as ph
        import subprocess as _sp
        import signal as _sig

        proc = self._popen([
            _sp.TimeoutExpired(cmd="x", timeout=1),
            _sp.TimeoutExpired(cmd="x", timeout=1),
            ("", ""),  # after SIGKILL
        ])
        proc.returncode = -9
        mock_popen.return_value = proc
        res = ph._run_helper_cmd_supervised(
            ["pkexec", "h", "refresh-run", "--device", "/dev/sdb"],
            timeout=1, grace=1,
            stop_cmd=["pkexec", "h", "refresh-stop"],
            log=ph.logger)
        mock_killpg.assert_called_once_with(4321, _sig.SIGKILL)
        assert res["error"] == "helper_timeout"

    @patch("core.privileged_helper.os.killpg")
    @patch("core.privileged_helper.subprocess.run")
    @patch("core.privileged_helper.subprocess.Popen")
    def test_stuck_helper_bounded_wait(self, mock_popen, mock_run, mock_killpg):
        """killpg не срабатывает (root не принимает сигнал) + процесс
        завис → финальное ожидание ОГРАНИЧЕНО, возвращаем helper_stuck,
        а не висим вечно."""
        from core import privileged_helper as ph
        import subprocess as _sp

        proc = self._popen([
            _sp.TimeoutExpired(cmd="x", timeout=1),   # soft deadline
            _sp.TimeoutExpired(cmd="x", timeout=1),   # grace
            _sp.TimeoutExpired(cmd="x", timeout=1),   # post-kill wait
        ])
        mock_popen.return_value = proc
        mock_killpg.side_effect = PermissionError("root helper")
        res = ph._run_helper_cmd_supervised(
            ["pkexec", "h", "refresh-run", "--device", "/dev/sdb"],
            timeout=1, grace=1,
            stop_cmd=["pkexec", "h", "refresh-stop"],
            log=ph.logger)
        assert res["error"] == "helper_stuck"
        assert res["killed"] is False
        # communicate НИ РАЗУ не вызван без timeout — вечного ожидания нет.
        assert all(c.kwargs.get("timeout") is not None
                   for c in proc.communicate.call_args_list)

    @patch("core.privileged_helper.subprocess.run")
    def test_refresh_stop_via_helper(self, mock_run):
        from core.privileged_helper import refresh_stop_via_helper
        mock_run.return_value = MagicMock(
            returncode=0, stdout='{"ok": true, "data": {"pid": 42}}',
            stderr="")
        res = refresh_stop_via_helper("/dev/sdb", expect_pid=42)
        args = mock_run.call_args[0][0]
        self.assertIn("refresh-stop", args)
        self.assertIn("42", args)


class TestSessionToolPersistence(unittest.TestCase):
    pass


class TestRefreshRunToken(unittest.TestCase):
    """Отложенный stop по таймауту привязан к run-token своего прогона."""

    @patch("core.privileged_helper.shutil.which", return_value="/usr/bin/pkexec")
    @patch("core.privileged_helper._run_helper_cmd_supervised")
    @patch("core.privileged_helper._resolve_helper_path")
    def test_stop_cmd_carries_same_token(
            self, mock_resolve, mock_supervised, mock_which):
        from core import privileged_helper as ph
        helper = MagicMock()
        helper.exists.return_value = True
        helper.__str__ = lambda self: "/helper"
        mock_resolve.return_value = helper
        mock_supervised.return_value = {"ok": True}
        ph.refresh_run_via_helper("/dev/sdb", "S1")

        cmd = mock_supervised.call_args[0][0]
        stop_cmd = mock_supervised.call_args.kwargs["stop_cmd"]
        run_tok = cmd[cmd.index("--run-token") + 1]
        stop_tok = stop_cmd[stop_cmd.index("--expect-token") + 1]
        assert run_tok and run_tok == stop_tok


class TestSurfaceScanStartResume(unittest.TestCase):
    """surface_scan_start_via_helper: --start-lba пробрасывается в pkexec."""

    def _helper(self, mock_resolve):
        helper = MagicMock()
        helper.exists.return_value = True
        helper.__str__ = lambda self: "/helper"
        mock_resolve.return_value = helper

    @patch("core.privileged_helper.shutil.which", return_value="/usr/bin/pkexec")
    @patch("core.privileged_helper._run_helper_cmd")
    @patch("core.privileged_helper._resolve_helper_path")
    def test_start_lba_appended(self, mock_resolve, mock_run, mock_which):
        from core.privileged_helper import surface_scan_start_via_helper
        self._helper(mock_resolve)
        mock_run.return_value = {"ok": True}
        surface_scan_start_via_helper("/dev/sda", "S1", start_lba=5)
        cmd = mock_run.call_args[0][0]
        self.assertIn("--start-lba", cmd)
        self.assertEqual(cmd[cmd.index("--start-lba") + 1], "5")

    @patch("core.privileged_helper.shutil.which", return_value="/usr/bin/pkexec")
    @patch("core.privileged_helper._run_helper_cmd")
    @patch("core.privileged_helper._resolve_helper_path")
    def test_no_start_lba_same_cmd(self, mock_resolve, mock_run, mock_which):
        from core.privileged_helper import surface_scan_start_via_helper
        self._helper(mock_resolve)
        mock_run.return_value = {"ok": True}
        surface_scan_start_via_helper("/dev/sda", "S1")
        cmd = mock_run.call_args[0][0]
        self.assertNotIn("--start-lba", cmd)
        self.assertIn("surface-scan-start", cmd)
        self.assertIn("--serial", cmd)


class TestMediaMarkForwarding(unittest.TestCase):
    """--media-mark пробрасывается даже когда он пуст: пустая строка —
    тоже метка (карта без разметки); None — «метку не передавали»."""

    def _helper(self, mock_resolve):
        helper = MagicMock()
        helper.exists.return_value = True
        helper.__str__ = lambda self: "/helper"
        mock_resolve.return_value = helper

    @patch("core.privileged_helper.shutil.which", return_value="/usr/bin/pkexec")
    @patch("core.privileged_helper._run_helper_cmd")
    @patch("core.privileged_helper._resolve_helper_path")
    def test_empty_mark_sent_to_surface_scan(self, mock_resolve, mock_run, mock_which):
        from core.privileged_helper import surface_scan_start_via_helper
        self._helper(mock_resolve)
        mock_run.return_value = {"ok": True}
        surface_scan_start_via_helper("/dev/sda", "S1", media_mark="")
        cmd = mock_run.call_args[0][0]
        self.assertIn("--media-mark", cmd)
        self.assertEqual(cmd[cmd.index("--media-mark") + 1], "")

    @patch("core.privileged_helper.shutil.which", return_value="/usr/bin/pkexec")
    @patch("core.privileged_helper._run_helper_cmd")
    @patch("core.privileged_helper._resolve_helper_path")
    def test_empty_mark_sent_to_badblocks(self, mock_resolve, mock_run, mock_which):
        from core.privileged_helper import badblocks_start_via_helper
        self._helper(mock_resolve)
        mock_run.return_value = {"ok": True}
        badblocks_start_via_helper("/dev/sda", "S1", media_mark="")
        cmd = mock_run.call_args[0][0]
        self.assertIn("--media-mark", cmd)
        self.assertEqual(cmd[cmd.index("--media-mark") + 1], "")

    @patch("core.privileged_helper.shutil.which", return_value="/usr/bin/pkexec")
    @patch("core.privileged_helper.subprocess.Popen")
    @patch("core.privileged_helper._resolve_helper_path")
    def test_empty_mark_sent_to_disk_erase(self, mock_resolve, mock_popen, mock_which):
        from core.privileged_helper import disk_erase_popen
        self._helper(mock_resolve)
        disk_erase_popen("/dev/sda", "S1", 1024, media_mark="")
        cmd = mock_popen.call_args[0][0]
        self.assertIn("--media-mark", cmd)
        self.assertEqual(cmd[cmd.index("--media-mark") + 1], "")

    @patch("core.privileged_helper.shutil.which", return_value="/usr/bin/pkexec")
    @patch("core.privileged_helper._run_helper_cmd")
    @patch("core.privileged_helper._resolve_helper_path")
    def test_no_mark_flag_when_none(self, mock_resolve, mock_run, mock_which):
        from core.privileged_helper import surface_scan_start_via_helper
        self._helper(mock_resolve)
        mock_run.return_value = {"ok": True}
        surface_scan_start_via_helper("/dev/sda", "S1")
        cmd = mock_run.call_args[0][0]
        self.assertNotIn("--media-mark", cmd)


class TestOpModeHelperGate(unittest.TestCase):
    """Последний рубеж op_mode: деструктивные helper-actions в Авто-режиме
    режутся на уровне pkexec-вызова — pkexec не должен даже запуститься."""

    def setUp(self):
        import core.privileged_helper as ph
        self._ph = ph
        ph.set_manual_gate(None)

    def tearDown(self):
        self._ph.set_manual_gate(None)

    @patch("subprocess.run")
    def test_destructive_blocked_in_auto(self, mock_run):
        self._ph.set_manual_gate(lambda: False)
        res = self._ph._run_helper_cmd(
            ["pkexec", "/h", "sg-reset", "/dev/sda"], log=MagicMock())
        self.assertEqual(res["error"], "op_mode_blocked")
        mock_run.assert_not_called()

    @patch("subprocess.run")
    def test_destructive_allowed_in_manual(self, mock_run):
        self._ph.set_manual_gate(lambda: True)
        mock_run.return_value = MagicMock(
            returncode=0, stdout='{"ok": true}', stderr="")
        res = self._ph._run_helper_cmd(
            ["pkexec", "/h", "sector-remap", "/dev/sda"], log=MagicMock())
        self.assertTrue(res["ok"])

    @patch("subprocess.run")
    def test_readonly_fsck_passes_in_auto(self, mock_run):
        self._ph.set_manual_gate(lambda: False)
        mock_run.return_value = MagicMock(
            returncode=0, stdout='{"ok": true}', stderr="")
        res = self._ph._run_helper_cmd(
            ["pkexec", "/h", "fsck-ext", "/dev/sda1", "--readonly"],
            log=MagicMock())
        self.assertTrue(res["ok"])

    @patch("subprocess.run")
    def test_write_fsck_blocked_in_auto(self, mock_run):
        self._ph.set_manual_gate(lambda: False)
        res = self._ph._run_helper_cmd(
            ["pkexec", "/h", "fsck-ext", "/dev/sda1"], log=MagicMock())
        self.assertEqual(res["error"], "op_mode_blocked")
        mock_run.assert_not_called()

    @patch("subprocess.run")
    def test_safe_actions_unaffected(self, mock_run):
        self._ph.set_manual_gate(lambda: False)
        mock_run.return_value = MagicMock(
            returncode=0, stdout='{"ok": true}', stderr="")
        res = self._ph._run_helper_cmd(
            ["pkexec", "/h", "smart-attributes", "/dev/sda"], log=MagicMock())
        self.assertTrue(res["ok"])

    @patch("subprocess.run")
    def test_no_gate_means_no_restriction(self, mock_run):
        # гейт не зарегистрирован (headless CLI/MCP) — поведение как раньше
        mock_run.return_value = MagicMock(
            returncode=0, stdout='{"ok": true}', stderr="")
        res = self._ph._run_helper_cmd(
            ["pkexec", "/h", "sg-reset", "/dev/sda"], log=MagicMock())
        self.assertTrue(res["ok"])

    @patch("subprocess.run")
    def test_gate_exception_blocks(self, mock_run):
        self._ph.set_manual_gate(MagicMock(side_effect=RuntimeError("boom")))
        res = self._ph._run_helper_cmd(
            ["pkexec", "/h", "sg-reset", "/dev/sda"], log=MagicMock())
        self.assertEqual(res["error"], "op_mode_blocked")
        mock_run.assert_not_called()

    @patch("core.privileged_helper.subprocess.Popen")
    def test_supervised_blocked_in_auto(self, mock_popen):
        self._ph.set_manual_gate(lambda: False)
        res = self._ph._run_helper_cmd_supervised(
            ["pkexec", "/h", "badblocks-run", "/dev/sda"],
            timeout=10, stop_cmd=["pkexec", "/h", "badblocks-stop"],
            log=MagicMock())
        self.assertEqual(res["error"], "op_mode_blocked")
        mock_popen.assert_not_called()
