import unittest
import io
import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import threading

from experiment_session import Baseline, METRICS, Summary
from features import Sample as XboxSample
from gsr_diagnostics import Recording, inspect_signal
from gsr_features import Sample
from gsr_interpretation import Interpreter as GsrInterpreter, Rules as GsrRules, load_rules
from joystick_interpretation import Interpreter as JoystickInterpreter, load_configuration
from replay_session import ReplaySession
from rule_presets import CONSERVATIVE, EXPERIMENTAL, preset_path
from live_monitor import XboxSource, monitor_live


class ExperimentalHeuristicsTests(unittest.TestCase):
    def setUp(self):
        self.summary = Summary(5, 500, 500, 10, 6, 12)
        self.baselines = {key: Summary(5, 10, 10, 2, 1, 3) for key in METRICS}
        self.gsr_rules = replace(load_rules(preset_path("gsr", EXPERIMENTAL)), mode="experimental_heuristic")
        self.joystick_rules, _ = load_configuration(preset_path("joystick", EXPERIMENTAL))
        self.joystick_rules = replace(self.joystick_rules, mode="experimental_heuristic")
        self.quality, _ = inspect_signal(Recording(self.gsr_samples(500, 100), 0, [], 0))

    def gsr_samples(self, value, start):
        return [Sample(start + i / 8, i * 125, value) for i in range(241)]

    def gsr(self, engine, z, start=100):
        return engine.evaluate(start, start + 30, 500 + z * 10,
                               self.gsr_samples(500 + z * 10, start), "Coverage OK")

    def joystick(self, engine, scores, start=100, valid=True):
        values = dict.fromkeys(METRICS[:-1], 10)
        for metric, score in zip(("movement_variability", "reversals_per_active_minute", "input_roughness_per_s"), scores):
            values[metric] = 10 + 2 * score
        samples = [XboxSample(start + i / 16, (0, 0, 0, 0), True) for i in range(481)]
        return engine.evaluate(start, start + 30, values if valid else None, samples, "test")

    def test_exact_gsr_thresholds(self):
        for z, expected in ((-2, "higher_arousal_candidate"), (2, "lower_arousal_candidate"),
                            (-1.999, "baseline_like"), (0, "baseline_like"), (1.999, "baseline_like")):
            engine = GsrInterpreter(self.summary, self.quality, replace(self.gsr_rules, consecutive_windows=1))
            with self.subTest(z=z):
                result = self.gsr(engine, z)
                self.assertEqual(result["state"], expected)
                self.assertIn("Unverified", result["rules"]["direction_evidence"])
        engine = GsrInterpreter(self.summary, self.quality, self.gsr_rules)
        self.assertEqual(self.gsr(engine, -2)["state"], "uncertain")
        engine.evaluate(105, 135, None, [], "missing")
        self.assertEqual(engine.transition.confirmed, "uncertain")

    def test_two_of_three_boundaries_and_idle_exclusion(self):
        for scores, expected in (
            ((2, 2, -2), "higher_arousal_candidate"), ((-2, -2, 2), "lower_arousal_candidate"),
            ((1.999, -1.999, 0), "baseline_like"), ((2, 0, 0), "uncertain"),
            ((-2, 0, 0), "uncertain"), ((2, -2, 0), "uncertain"),
        ):
            with self.subTest(scores=scores):
                engine = JoystickInterpreter(self.baselines, replace(self.joystick_rules, consecutive_windows=1))
                result = self.joystick(engine, scores)
                self.assertEqual(result["state"], expected)
        # Zero idle spread must not block the three voting features.
        self.baselines["idle_percent"] = replace(self.summary, stddev=0)
        self.baselines["idle_seconds"] = replace(self.summary, stddev=0)
        result = self.joystick(JoystickInterpreter(self.baselines, replace(self.joystick_rules, consecutive_windows=1)), (2, 2, 0))
        self.assertEqual(result["state"], "higher_arousal_candidate")

    def test_persistence_holds_candidate_and_debounces_baseline_return(self):
        for source in ("gsr", "joystick"):
            if source == "gsr":
                engine = GsrInterpreter(self.summary, self.quality, self.gsr_rules)
                evaluate = lambda value, start: self.gsr(engine, value, start)
            else:
                engine = JoystickInterpreter(self.baselines, self.joystick_rules)
                evaluate = lambda value, start: self.joystick(engine, (-value, -value, 0), start)
            states = [evaluate(value, 100 + i * 5)["state"] for i, value in enumerate((-2, -2, -2, 2, 2, 2, 0, 0, 0))]
            self.assertEqual(states, [
                "uncertain", "uncertain", "higher_arousal_candidate",
                "higher_arousal_candidate", "higher_arousal_candidate", "lower_arousal_candidate",
                "lower_arousal_candidate", "lower_arousal_candidate", "baseline_like",
            ])
            engine.reset_persistence()
            self.assertEqual(evaluate(-2, 150)["state"], "uncertain")

    def test_invalid_data_and_missing_baselines_clear_confirmed_state(self):
        engine = JoystickInterpreter(self.baselines, self.joystick_rules)
        for start in (100, 105, 110):
            result = self.joystick(engine, (2, 2, 0), start)
        self.assertEqual(result["state"], "higher_arousal_candidate")
        self.assertEqual(self.joystick(engine, (2, 2, 0), 115, valid=False)["state"], "uncertain")
        self.assertEqual(self.joystick(engine, (2, 2, 0), 120)["state"], "uncertain")
        for summary in (None, replace(self.summary, stddev=0), replace(self.summary, count=2)):
            engine = GsrInterpreter(summary, self.quality, self.gsr_rules)
            self.assertEqual(self.gsr(engine, -2)["state"], "uncertain")
        for metrics in ({}, dict(self.baselines, movement_variability=replace(self.summary, stddev=0))):
            engine = JoystickInterpreter(metrics, self.joystick_rules)
            self.assertEqual(self.joystick(engine, (2, 2, 0))["state"], "uncertain")

    def test_independent_replay_paths_and_fresh_session_reset(self):
        profile = Baseline("P001", "test", 5, dict(self.baselines, mean_gsr_raw=self.summary))
        xbox = [XboxSample(100 + i / 16, (0, 0, 0, 0), True) for i in range(641)]
        gsr = [Sample(100 + i / 8, i * 125, 480) for i in range(321)]
        session = ReplaySession(
            xbox, gsr, profile, GsrInterpreter(self.summary, self.quality, self.gsr_rules),
            joystick_interpreter=JoystickInterpreter(self.baselines, self.joystick_rules),
        )
        session.resume(0)
        session.tick(40)
        self.assertEqual(session.interpretation["state"], "higher_arousal_candidate")
        self.assertEqual(session.joystick_interpretation["state"], "uncertain")  # idle has no reversal rate
        self.assertEqual(session.interpretation["persistence"]["consecutive_windows"], 3)
        session.gsr_status = "Samples are stale"
        self.assertIn("uncertain", session.interpretation_text())
        self.assertIsNone(session.interpretation)
        self.assertEqual(self.gsr(session.interpreter, -2, 145)["state"], "uncertain")
        self.assertEqual(self.gsr(GsrInterpreter(self.summary, self.quality, self.gsr_rules), -2)["state"], "uncertain")
        self.assertIsNone(preset_path("gsr", CONSERVATIVE))
        conservative = GsrInterpreter(self.summary, self.quality, GsrRules())
        self.assertEqual(self.gsr(conservative, -2)["state"], "uncertain")

    def test_live_and_replay_use_identical_heuristic_parameters(self):
        profile = Baseline("P001", "test", 5, dict(self.baselines, mean_gsr_raw=self.summary))
        records = []
        panels = []

        class Log(io.StringIO):
            def close(self):
                records.extend(json.loads(row) for row in self.getvalue().splitlines())
                super().close()

        def run(directory, baseline, stop, publish, *, on_window, xbox_sources):
            for start in (100, 105, 110):
                tail = SimpleNamespace(error=None, path=Path("gsr.csv"),
                                       rolling=SimpleNamespace(last_window=(start, start + 30, self.gsr_samples(480, start))))
                with patch("live_monitor.time.perf_counter", return_value=start + 30):
                    on_window("gsr", tail, ("Coverage OK", {"mean_gsr_raw": 480}))
                publish({"gsr": "Coverage OK", "xbox": "Waiting for recording."})

        with (
            patch("live_monitor.baseline_gsr_quality", return_value=(self.quality, [])),
            patch("live_monitor.monitor_task", side_effect=run),
            patch.object(Path, "open", side_effect=lambda *args, **kwargs: Log()),
            patch("live_monitor.load_rules", return_value=self.gsr_rules),
            patch("live_monitor.load_configuration", return_value=(self.joystick_rules, {})),
        ):
            monitor_live(Path("task"), Path("baseline"), profile, threading.Event(), panels.append,
                         XboxSource(), Path("gsr_rules"), Path("joystick_rules"))
        windows = [record for record in records if record["type"] == "experimental_gsr_window"]
        engine = GsrInterpreter(self.summary, self.quality, self.gsr_rules)
        expected = [self.gsr(engine, -2, start) for start in (100, 105, 110)]
        for live, standalone in zip(windows, expected):
            for key in ("state", "z_score", "rules", "persistence"):
                self.assertEqual(live[key], standalone[key])
        self.assertEqual(len(windows), 3)
        self.assertIn("higher_arousal_candidate", panels[-1]["gsr_interpretation"])
        self.assertIn("uncertain", panels[-1]["xbox_interpretation"])


if __name__ == "__main__":
    unittest.main()
