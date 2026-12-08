"""Membrane View reports startup failures in the review status."""
from pathlib import Path
from subprocess import CompletedProcess
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from pymolplugins.annotation import review_membrane_tmdet
from pymolplugins.annotation.review_membrane import estimate_membrane


class MembraneDiagnosticsTests(unittest.TestCase):
    def test_wsl_startup_error_from_stdout_has_recovery_steps(self):
        cmd = ["wsl.exe"]
        message = "无法启动服务。\r\n错误代码: Wsl/0x80070422"
        result = CompletedProcess(cmd, 0xFFFFFFFF, message.encode("utf-16-le"), b"")
        with patch.object(review_membrane_tmdet, "os", SimpleNamespace(name="nt", environ={})), \
                patch.object(review_membrane_tmdet, "_local_runner", return_value=cmd), \
                patch.object(review_membrane_tmdet.subprocess, "run", return_value=result):
            notice = estimate_membrane((), (), "END\n", {})

        self.assertFalse(notice.placed)
        self.assertIn("0x80070422", notice.text)
        self.assertIn("WSL Service (WSLService) to Manual", notice.text)
        self.assertIn("retry Membrane", notice.text)
        self.assertIn(message.replace("\r\n", "\n").splitlines()[0], notice.tooltip)

    def test_native_runtime_takes_precedence_over_legacy_wsl(self):
        home = Path("portable-tmdet")
        with patch.object(review_membrane_tmdet, "_windows_tmdet_home", return_value=home), \
                patch.object(review_membrane_tmdet, "_local_runner", side_effect=AssertionError("Unexpected WSL launch")), \
                patch.object(review_membrane_tmdet, "_run_windows_tmdet", return_value=b'<ROOT TMP="no"/>') as run:
            self.assertIsNone(review_membrane_tmdet.tmdet_slab("soluble fixture"))
        run.assert_called_once_with("soluble fixture", home)
