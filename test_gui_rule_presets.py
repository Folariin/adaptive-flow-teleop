import tkinter as tk
import unittest
from unittest.mock import patch

from experiment_controller import ExperimentController
from replay_dialog import ReplayDialog
from rule_presets import CONSERVATIVE, EXPERIMENTAL, preset_path


class GuiRulePresetTests(unittest.TestCase):
    def setUp(self):
        self.root = tk.Tk()
        self.root.withdraw()
        self.addCleanup(self.root.destroy)

    def test_controller_defaults_and_conservative_switch(self):
        with patch("subprocess.Popen") as process:
            app = ExperimentController(self.root)
            self.assertEqual(app.baseline_duration.get(), "120")
            self.assertEqual(app.gsr_rule_selection.get(), EXPERIMENTAL)
            self.assertEqual(app.joystick_rule_selection.get(), EXPERIMENTAL)
            self.assertEqual(app.gsr_rules_path, preset_path("gsr", EXPERIMENTAL))
            self.assertEqual(app.joystick_rules_path, preset_path("joystick", EXPERIMENTAL))
            app.gsr_rule_selection.set(CONSERVATIVE)
            app.select_rules("gsr")
            self.assertIsNone(app.gsr_rules_path)
            self.assertEqual(app.joystick_rules_path, preset_path("joystick", EXPERIMENTAL))
            app.gsr_rule_selection.set(EXPERIMENTAL)
            app.select_rules("gsr")
            self.assertEqual(app.gsr_rules_path, preset_path("gsr", EXPERIMENTAL))
            process.assert_not_called()

    def test_replay_defaults_use_same_configuration(self):
        dialog = ReplayDialog(self.root)
        try:
            self.assertEqual(dialog.gsr_selection.get(), EXPERIMENTAL)
            self.assertEqual(dialog.joystick_selection.get(), EXPERIMENTAL)
            self.assertEqual(dialog.sources[5].get(), str(preset_path("gsr", EXPERIMENTAL)))
            self.assertEqual(dialog.sources[6].get(), str(preset_path("joystick", EXPERIMENTAL)))
        finally:
            dialog.close()
