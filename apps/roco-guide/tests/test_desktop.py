import runpy
import unittest
from pathlib import Path
from unittest.mock import Mock, patch


class DesktopTests(unittest.TestCase):
    def setUp(self):
        entry = Path(__file__).resolve().parents[1] / "windows" / "desktop.py"
        self.main = runpy.run_path(str(entry))["main"]
        self.profile = Mock(mode="simulation")
        self.profile.prepare.return_value = ("demo", "index", "input", "route", "progress.db")
        self.worker = Mock()
        self.worker.is_alive.return_value = False
        self.worker.latest.state = "finished"
        self.worker.latest.update.progress.status = "complete"
        self.launch = Mock(return_value=self.worker)
        self.enterContext(patch.dict(self.main.__globals__, Profile=Mock(load=Mock(return_value=self.profile)),
                                     LiveRun=self.launch))

    def check_replay(self):
        return self.main(["--check-profile", "demo.json"])

    def test_screen_and_missing_argument_never_launch(self):
        self.profile.mode = "screen"
        self.assertEqual(self.check_replay(), 2)
        self.assertEqual(self.main(["--check-profile"]), 2)
        self.profile.prepare.assert_not_called()
        self.launch.assert_not_called()

    def test_replay_ignores_progress_and_checks_completion(self):
        self.assertEqual(self.check_replay(), 0)
        self.launch.assert_called_once_with("index", "input", "route")
        self.worker.latest.update.progress.status = "paused"
        self.assertEqual(self.check_replay(), 3)

    def test_timeout_stops_and_joins(self):
        self.worker.is_alive.return_value = True
        self.assertEqual(self.check_replay(), 1)
        self.worker.request.assert_called_once_with("stopped")
        self.assertEqual(self.worker.join.call_count, 2)
