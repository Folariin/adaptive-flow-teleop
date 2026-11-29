"""Offline regression against the archived DEV001 session, when present."""

import csv
import json
import unittest
from pathlib import Path
from unittest.mock import patch

import features
import gsr_features
from experiment_session import load_baseline
from gsr_interpretation import Interpreter as GsrInterpreter, Rules as GsrRules
from joystick_interpretation import Interpreter as JoystickInterpreter, Rules as JoystickRules
from replay_session import ReplayStream, baseline_gsr_quality
from recording_clock import verify_shared_clock
from live_features import CsvTail


TASK = Path(__file__).resolve().parent / "data/participants/DEV001/task_20261117_180431_467313"


def read_audit(path):
    with path.open(encoding="utf-8") as file:
        records = [json.loads(line) for line in file]
    return records[0], records[1:]


def replay_windows(rows, is_gsr, origin, profile, metadata, quality):
    """Use replay's incremental window dispatcher and the recorded live rules."""
    stream = ReplayStream(rows, is_gsr, origin)
    interpreter = (
        GsrInterpreter(profile.metrics["mean_gsr_raw"], quality, GsrRules(**metadata["rules"]))
        if is_gsr else JoystickInterpreter(profile.metrics, JoystickRules(**metadata["rules"]))
    )
    results = []

    def on_window(result):
        start, end, samples = stream.rolling.last_window
        status, values = result
        if is_gsr:
            record = interpreter.evaluate(start, end, values["mean_gsr_raw"] if values else None, samples, status)
        else:
            record = interpreter.evaluate(start, end, values, samples, status, metadata["task_context"])
        results.append(record)

    stream.advance(stream.timestamps[-1], on_window)
    return results


@unittest.skipUnless((TASK / "task_comparison.csv").exists(), "Archived DEV001 recording is not installed")
class Dev001RegressionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.profile = load_baseline(TASK / "baseline_used.json")
        cls.gsr_path, = TASK.glob("gsr_*.csv")
        cls.xbox_path, = (TASK / "xbox").glob("controller_inputs_*.csv")
        verify_shared_clock(cls.xbox_path, cls.gsr_path)
        cls.gsr = gsr_features.read_recording(cls.gsr_path)
        cls.xbox = features.read_recording(cls.xbox_path)
        cls.quality, cls.baseline_paths = baseline_gsr_quality(TASK / "baseline_used.json", cls.profile)
        cls.gsr_meta, cls.gsr_live = read_audit(TASK / "live_gsr_interpretation.jsonl")
        cls.xbox_meta, cls.xbox_live = read_audit(TASK / "live_joystick_interpretation.jsonl")

    def test_gsr_replays_all_live_windows_and_retains_drift_gate(self):
        replay = replay_windows(self.gsr, True, self.gsr[0].pc_seconds, self.profile, self.gsr_meta, self.quality)
        self.assertEqual(len(replay), 59)
        self.assertAlmostEqual(self.quality.drift_raw_per_s, 0.15831453112929275)
        self.assertEqual(self.gsr_meta["rules"]["max_baseline_abs_drift_raw_per_s"], 0.1)
        for expected, actual in zip(self.gsr_live, replay):
            for key in ("start_pc_s", "end_pc_s", "raw_mean_adc", "z_score", "state", "reasons", "persistence"):
                self.assertEqual(actual[key], expected[key])
            self.assertEqual(actual["state"], "uncertain")
            self.assertEqual(actual["quality_flags"], [])
            self.assertEqual(actual["reasons"], ["Baseline drift exceeds the configured stability limit."])

    def test_joystick_replay_sequence_matches_live_without_repeated_windows(self):
        replay = replay_windows(self.xbox, False, self.xbox[0].timestamp,
                                self.profile, self.xbox_meta, self.quality)
        replay = [row for row in replay if row["end_pc_s"] <= self.xbox_live[-1]["end_pc_s"]]
        self.assertEqual(len(replay), 55)
        self.assertEqual(len({row["end_pc_s"] for row in replay}), 55)
        for expected, actual in zip(self.xbox_live, replay):
            for key in ("start_pc_s", "end_pc_s", "state", "reasons", "persistence", "quality_flags"):
                self.assertEqual(actual[key], expected[key])
            for metric, observed in actual["features"].items():
                saved = expected["features"][metric]
                for key in ("value", "difference", "z_score", "robust_z_score"):
                    if saved[key] is None:
                        self.assertIsNone(observed[key])
                    else:
                        self.assertAlmostEqual(observed[key], saved[key], places=10)
                self.assertEqual(observed["change_state"], saved["change_state"])
        self.assertEqual(replay[2]["state"], "higher_arousal_candidate")
        self.assertEqual(replay[47]["state"], "lower_arousal_candidate")
        self.assertIsNone(replay[50]["features"]["reversals_per_active_minute"]["value"])
        self.assertEqual(replay[50]["state"], "uncertain")
        self.assertEqual(replay[53]["state"], "lower_arousal_candidate")
        self.assertTrue(all(row["task_context"] == {} for row in replay))
        self.assertTrue(all("context" not in " ".join(row["reasons"]) for row in replay))

    def test_offline_features_and_common_origin_replay_match_at_identical_bounds(self):
        origin = max(self.xbox[0].timestamp, self.gsr[0].pc_seconds)
        replay_gsr = replay_windows(self.gsr, True, origin, self.profile, self.gsr_meta, self.quality)
        replay_xbox = replay_windows(self.xbox, False, origin, self.profile, self.xbox_meta, self.quality)
        by_end = {row["end_pc_s"]: row for row in replay_gsr}
        xbox_by_end = {row["end_pc_s"]: row for row in replay_xbox}
        with (TASK / "task_comparison.csv").open(newline="") as stream:
            offline = list(csv.DictReader(stream))
        self.assertEqual(len(offline), 55)
        for row in offline:
            end = float(row["end_pc_s"])
            self.assertEqual(by_end[end]["raw_mean_adc"], float(row["mean_gsr_raw"]))
            self.assertEqual(by_end[end]["z_score"], float(row["mean_gsr_raw_z_score"]))
            for metric, item in xbox_by_end[end]["features"].items():
                for field, column in (("value", metric), ("z_score", metric + "_z_score")):
                    if row[column]:
                        self.assertAlmostEqual(item[field], float(row[column]), places=10)
                    else:
                        self.assertIsNone(item[field])

    def test_live_csv_reader_and_replay_dispatch_identical_window_sequences(self):
        for source, path, rows, metadata in (
            ("gsr", self.gsr_path, self.gsr, self.gsr_meta),
            ("joystick", self.xbox_path, self.xbox, self.xbox_meta),
        ):
            is_gsr = source == "gsr"
            engine = (
                GsrInterpreter(self.profile.metrics["mean_gsr_raw"], self.quality, GsrRules(**metadata["rules"]))
                if is_gsr else JoystickInterpreter(self.profile.metrics, JoystickRules(**metadata["rules"]))
            )
            tail = CsvTail(path, is_gsr)
            live = []

            def callback(result):
                start, end, samples = tail.rolling.last_window
                status, values = result
                record = (
                    engine.evaluate(start, end, values["mean_gsr_raw"] if values else None, samples, status)
                    if is_gsr else engine.evaluate(start, end, values, samples, status, metadata["task_context"])
                )
                live.append(record)

            end = rows[-1].pc_seconds if is_gsr else rows[-1].timestamp
            with patch("live_features.time.perf_counter", return_value=end):
                while tail.offset < path.stat().st_size and not tail.error:
                    tail.update(callback)
            self.assertIsNone(tail.error)
            origin = rows[0].pc_seconds if is_gsr else rows[0].timestamp
            replay = replay_windows(rows, is_gsr, origin, self.profile, metadata, self.quality)
            self.assertEqual(live, replay)


if __name__ == "__main__":
    unittest.main()
