"""Portable fake parent monitor contracts; no child or real application."""
import os
import unittest
from unittest.mock import patch
from test_job_queue import app

class ParentMonitor(unittest.TestCase):
    def test_manual_server_does_not_watch(self):
        with patch.dict(os.environ, {"BOOKBIND_PARENT": ""}), patch.object(app.os, "_exit") as stop:
            app.follow_parent()
            stop.assert_not_called()

    def test_parent_already_gone_does_not_wait(self):
        with patch.dict(os.environ, {"BOOKBIND_PARENT":"111"}), patch.object(app.os, "getppid", return_value=222), patch.object(app.time, "sleep") as pause, patch.object(app.os, "_exit", side_effect=SystemExit(0)):
            with self.assertRaises(SystemExit):
                app.follow_parent()
            pause.assert_not_called()

    def test_unavailable_kernel_watch_falls_back_to_parent_identity(self):
        with patch.dict(os.environ, {"BOOKBIND_PARENT":"111"}), patch.object(app.os, "getppid", side_effect=[111,111,222]), patch.object(app.select, "kqueue", side_effect=OSError("unavailable"), create=True), patch.object(app.time, "sleep") as pause, patch.object(app.os, "_exit", side_effect=SystemExit(0)):
            with self.assertRaises(SystemExit):
                app.follow_parent()
            pause.assert_called_once_with(1)
