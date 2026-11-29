import csv
import io
import json
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch, mock_open

import features
import gsr_features
from experiment_session import Baseline, METRICS, Summary
from fuse_features import fuse_recordings
from live_features import CsvTail, monitor_task
from live_monitor import XboxSource, monitor_live


def recording(header, rows):
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(header)
    writer.writerows(rows)
    return output.getvalue().encode()


class LiveMonitorTests(unittest.TestCase):
    def setUp(self):
        self.baseline = Baseline("P001", "baseline_test", 5, {
            metric: Summary(5, 5, 5, 2, 1, 2) for metric in METRICS
        })

    def test_concurrent_partial_writes_emit_each_window_with_offline_values(self):
        xbox_rows = [(100 + i / 16, (i % 5) / 4, 0, 0, 0, 0, 0, 0, 0) for i in range(561)]
        gsr_rows = [(100 + i / 8, i * 125, 600 + i % 4) for i in range(281)]
        xbox_bytes = recording(features.REQUIRED_COLUMNS, xbox_rows)
        gsr_bytes = recording(gsr_features.COLUMNS, gsr_rows)
        xbox = CsvTail(Path("xbox.csv"), False)
        gsr = CsvTail(Path("gsr.csv"), True)
        calls = {"xbox": [], "gsr": []}
        snapshots = {}

        def open_file(path, *args, **kwargs):
            return io.BytesIO(snapshots[path.name])

        def callback(name, tail):
            def collect(result):
                calls[name].append((tail.rolling.last_window[:2], result))
            return collect

        with patch.object(Path, "open", open_file), patch("live_features.time.perf_counter") as clock:
            clock.return_value = 130
            # Neither stream has a full window and the final row is still incomplete.
            snapshots.update({"xbox.csv": recording(features.REQUIRED_COLUMNS, xbox_rows[:480]) + b"130,",
                              "gsr.csv": recording(gsr_features.COLUMNS, gsr_rows[:240]) + b"130,"})
            xbox.update(callback("xbox", xbox))
            gsr.update(callback("gsr", gsr))
            self.assertFalse(calls["xbox"] or calls["gsr"])
            snapshots.update({"xbox.csv": recording(features.REQUIRED_COLUMNS, xbox_rows[:481]),
                              "gsr.csv": recording(gsr_features.COLUMNS, gsr_rows[:241])})
            self.assertIsNotNone(gsr.update(callback("gsr", gsr))[1])
            self.assertIsNotNone(xbox.update(callback("xbox", xbox))[1])
            clock.return_value = 135
            snapshots.update({"xbox.csv": xbox_bytes, "gsr.csv": gsr_bytes})
            xbox.update(callback("xbox", xbox))
            gsr.update(callback("gsr", gsr))
            # Polling again must not duplicate processed windows.
            xbox.update(callback("xbox", xbox))
            gsr.update(callback("gsr", gsr))

        offline_xbox = features.read_samples(io.StringIO(xbox_bytes.decode()))
        offline_gsr = gsr_features.read_samples(io.StringIO(gsr_bytes.decode()), Path("gsr.csv"))
        windows = fuse_recordings(offline_xbox, offline_gsr)
        for name in calls:
            self.assertEqual(len(calls[name]), 2)
            for (bounds, (status, values)), expected in zip(calls[name], windows):
                self.assertEqual(bounds, (expected.start_pc_s, expected.end_pc_s))
                self.assertIn("Coverage OK", status)
                self.assertEqual(values, {key: getattr(expected, key) for key in values})

    def test_live_windows_use_shared_origin_like_offline_fusion(self):
        # GSR starts recording at pc=100.0 (8 Hz); Xbox is attached 2 seconds later (16 Hz),
        # matching the documented GSR-first workflow. Offline fusion/replay anchor shared
        # windows at max(first_gsr, first_xbox) = 102.0; live monitoring must match instead
        # of letting GSR self-anchor its own windows at its earlier start time, 100.0.
        gsr_rows = [(100 + i / 8, i * 125, 600) for i in range(320)]
        xbox_rows = [(102 + i / 16, 0, 0, 0, 0, 0, 0, 0, 0) for i in range(608)]
        gsr_bytes = recording(gsr_features.COLUMNS, gsr_rows)
        xbox_bytes = recording(features.REQUIRED_COLUMNS, xbox_rows)
        offline_gsr = gsr_features.read_samples(io.StringIO(gsr_bytes.decode()), Path("gsr.csv"))
        offline_xbox = features.read_samples(io.StringIO(xbox_bytes.decode()))
        expected = fuse_recordings(offline_xbox, offline_gsr)[0]

        snapshots = {
            "gsr_test.csv": recording(gsr_features.COLUMNS, gsr_rows[:40]),
            "controller_inputs_test.csv": recording(features.REQUIRED_COLUMNS, xbox_rows[:40]),
        }

        def open_file(path, *args, **kwargs):
            return io.BytesIO(snapshots[path.name])

        root = Path("task")
        gsr_path = root / "gsr_test.csv"
        xbox_path = Path("controller_inputs_test.csv")
        source = XboxSource()
        source.set(xbox_path)
        stop = threading.Event()
        windows = {"gsr": [], "xbox": []}

        def on_window(name, tail, result):
            if result[1] is not None:
                windows[name].append(tail.rolling.last_window[:2])

        steps = iter([
            lambda: snapshots.update({"gsr_test.csv": gsr_bytes, "controller_inputs_test.csv": xbox_bytes}),
            lambda: stop.set(),
        ])

        def wait(_seconds):
            next(steps, stop.set)()
            return False

        with (
            patch.object(Path, "glob", return_value=[gsr_path]),
            patch.object(Path, "open", open_file),
            patch("live_features.verify_shared_clock"),
            patch("live_features.time.perf_counter", return_value=140),
            patch.object(stop, "wait", side_effect=wait),
        ):
            monitor_task(root, self.baseline, stop, lambda result: None, on_window=on_window, xbox_sources=source)

        self.assertEqual(windows["gsr"][0], (expected.start_pc_s, expected.end_pc_s))
        self.assertEqual(windows["xbox"][0], (expected.start_pc_s, expected.end_pc_s))

    def test_delayed_xbox_discovery_does_not_block_gsr(self):
        source = XboxSource()
        root = Path("task")
        gsr = root / "gsr_test.csv"
        xbox = Path("data/controller_inputs_test.csv")
        stop = threading.Event()
        results = []
        polls = 0

        def publish(result):
            results.append(result)
            source.set(xbox)
            if len(results) == 2:
                stop.set()

        def wait(_seconds):
            nonlocal polls
            polls += 1
            return False

        with (
            patch.object(Path, "glob", side_effect=lambda pattern: [gsr] if pattern == "gsr_*.csv" else []),
            patch("live_features.verify_shared_clock") as verify,
            patch.object(CsvTail, "update", return_value=("Coverage OK", {"mean_gsr_raw": 600})),
            patch.object(stop, "wait", side_effect=wait),
        ):
            monitor_task(root, self.baseline, stop, publish, xbox_sources=source)
        self.assertIn("600", results[0]["gsr"])
        self.assertIn("attach an active Xbox CSV", results[0]["xbox"])
        verify.assert_called_once_with(xbox, gsr)
        self.assertIn("600", results[1]["xbox"])

    def test_temporary_read_failure_recovers_without_losing_rows(self):
        content = recording(gsr_features.COLUMNS, [(100, 0, 600), (100.125, 125, 601)])
        tail = CsvTail(Path("gsr.csv"), True)
        with (
            patch.object(Path, "open", side_effect=[PermissionError("writer busy"), io.BytesIO(content)]),
            patch("live_features.time.perf_counter", return_value=100.125),
        ):
            self.assertIn("Temporarily", tail.update()[0])
            self.assertIsNone(tail.error)
            tail.update()
        self.assertEqual(tail.stream.timestamps, [100, 100.125])

    def test_live_interpretations_logged_and_published_without_calibration(self):
        gsr_samples = [gsr_features.Sample(100 + i / 8, i * 125, 600) for i in range(241)]
        xbox_samples = [features.Sample(100 + i / 16, (0, 0, 0, 0), True) for i in range(481)]
        tails = {
            name: SimpleNamespace(error=None, rolling=SimpleNamespace(last_window=(100, 130, samples)))
            for name, samples in (("gsr", gsr_samples), ("xbox", xbox_samples))
        }
        output = []
        writes = []

        class Log(io.StringIO):
            def close(self):
                writes.append(self.getvalue())
                super().close()

        def run(directory, baseline, stop, publish, *, on_window, xbox_sources):
            on_window("gsr", tails["gsr"], ("Coverage OK", {"mean_gsr_raw": 600}))
            xbox_values = dict.fromkeys(METRICS[:-1], 0)
            xbox_values["reversals_per_active_minute"] = None
            on_window("xbox", tails["xbox"], ("Coverage OK", xbox_values))
            publish({"gsr": "Coverage OK", "xbox": "Coverage OK"})
            publish({"gsr": "Samples are stale", "xbox": "Samples are stale"})

        with (
            patch("live_monitor.baseline_gsr_quality", return_value=(None, [])),
            patch("live_monitor.monitor_task", side_effect=run),
            patch("live_monitor.time.perf_counter", return_value=130),
            patch.object(Path, "open", side_effect=lambda *args, **kwargs: Log()),
        ):
            monitor_live(Path("task"), Path("baseline.json"), self.baseline,
                         threading.Event(), output.append, XboxSource())
        self.assertIn("Experimental interpretation · uncertain", output[0]["gsr_interpretation"])
        self.assertIn("Experimental interpretation · uncertain", output[0]["xbox_interpretation"])
        self.assertIn("Samples are stale", output[1]["gsr_interpretation"])
        records = [json.loads(record) for record in writes]
        windows = [record for record in records if record["type"].endswith("_window")]
        self.assertEqual(len(windows), 2)
        self.assertTrue(all(record["state"] == "uncertain" for record in windows))


if __name__ == "__main__":
    unittest.main()
