import csv
import io
import json
import statistics
import tempfile
import unittest
from contextlib import redirect_stdout
from dataclasses import asdict
from pathlib import Path
from unittest.mock import mock_open, patch

from gsr_conversion import (
    Calibration, analyze, baseline_reference, convert_adc, convert_recording, load_calibration, main,
)
from gsr_features import COLUMNS, calculate_windows, read_samples


CALIBRATION = Calibration(649, 10, "synthetic", "10-bit synthetic fixture")


def csv_data(raws, timestamps=None):
    stream = io.StringIO(newline="")
    writer = csv.writer(stream)
    writer.writerow(COLUMNS)
    timestamps = timestamps if timestamps is not None else [100 + i / 8 for i in range(len(raws))]
    writer.writerows((stamp, round((stamp - 100) * 1000), raw) for stamp, raw in zip(timestamps, raws))
    return stream.getvalue()


class ConversionTests(unittest.TestCase):
    def test_known_formula_examples(self):
        # At A=500, R=20,240,000/149 ohms and G=7.361660079 uS.
        result = convert_adc(500, CALIBRATION, 10)
        self.assertEqual(result.validity, "provisional_valid")
        self.assertAlmostEqual(result.estimated_resistance_ohms, 20240000 / 149)
        self.assertAlmostEqual(result.estimated_conductance_us, 7.361660079051384)
        self.assertGreater(convert_adc(495, CALIBRATION, 10).estimated_conductance_us,
                           convert_adc(570, CALIBRATION, 10).estimated_conductance_us)

    def test_boundary_and_invalid_samples_never_produce_negative_values(self):
        for raw, reason in (
            (649, "adc_at_or_above_reference"), (650, "adc_at_or_above_reference"),
            (1024, "invalid_adc"), (-1, "invalid_adc"), (None, "invalid_adc"),
            (float("nan"), "invalid_adc"), (1.5, "invalid_adc"),
        ):
            with self.subTest(raw=raw):
                result = convert_adc(raw, CALIBRATION, 10)
                self.assertIsNone(result.estimated_resistance_ohms)
                self.assertIsNone(result.estimated_conductance_us)
                self.assertEqual(result.validity, reason)

    def test_calibration_and_resolution_validation(self):
        for reference in (0, -1, 1024, True, None, float("nan")):
            with self.subTest(reference=reference), self.assertRaises(ValueError):
                Calibration(reference, 10, "test", "test")
        with self.assertRaisesRegex(ValueError, "only 10-bit"):
            Calibration(649, 12, "test", "test")
        for calibration, bits, reason in (
            (None, 10, "missing_calibration"),
            (CALIBRATION, None, "unknown_recording_adc_resolution"),
            (CALIBRATION, 12, "incompatible_recording_adc_resolution"),
        ):
            self.assertEqual(convert_adc(500, calibration, bits).validity, reason)
        with patch.object(Path, "open", return_value=io.StringIO('{"reference_adc":649}')):
            with self.assertRaisesRegex(ValueError, "Invalid calibration"):
                load_calibration(Path("incomplete.json"))

    def analyze(self, content, baseline_mean=None):
        with patch.object(Path, "open", side_effect=lambda *args, **kwargs: io.StringIO(content)):
            return analyze(Path("fixture.csv"), CALIBRATION, 10, baseline_mean)

    def test_windows_average_individual_conversions_and_preserve_raw_features(self):
        content = csv_data([400, 600] * 140 + [400])
        _, samples, windows, quality = self.analyze(content, baseline_mean=5)
        original = calculate_windows(read_samples(io.StringIO(content), Path("fixture.csv")))
        first = windows[0]
        expected = statistics.mean(sample["estimated_conductance_us"] for sample in samples[:241])
        self.assertEqual(first["mean_estimated_conductance_us"], expected)
        self.assertEqual(first["difference_estimated_conductance_us"], expected - 5)
        converted_average = 100 * (649 - first["mean_gsr_raw"]) / (1024 + 2 * first["mean_gsr_raw"])
        self.assertNotAlmostEqual(expected, converted_average)
        self.assertEqual(first["coverage_percent"], 100)
        for new, old in zip(windows, original):
            self.assertEqual({key: new[key] for key in old._fields}, old._asdict())
        reference, flags = baseline_reference(samples, quality)
        self.assertEqual(reference, statistics.mean(sample["estimated_conductance_us"] for sample in samples))
        self.assertFalse(flags)

    def test_baseline_task_comparison_uses_mean_of_converted_samples(self):
        _, baseline, _, quality = self.analyze(csv_data([500] * 241))
        reference, flags = baseline_reference(baseline, quality)
        self.assertFalse(flags)
        _, _, task, _ = self.analyze(csv_data([550] * 241), baseline_mean=reference)
        expected = convert_adc(550, CALIBRATION, 10).estimated_conductance_us
        self.assertAlmostEqual(task[0]["mean_estimated_conductance_us"], expected)
        self.assertAlmostEqual(task[0]["difference_estimated_conductance_us"], expected - reference)

    def test_reference_boundary_invalidates_whole_window_and_baseline(self):
        raws = [500] * 281
        raws[10] = 649
        _, samples, windows, quality = self.analyze(csv_data(raws), 5)
        self.assertEqual(windows[0]["invalid_conversion_count"], 1)
        self.assertIsNone(windows[0]["mean_estimated_conductance_us"])
        self.assertIsNone(windows[0]["difference_estimated_conductance_us"])
        self.assertEqual(windows[1]["validity"], "provisional_valid")
        self.assertIsNone(baseline_reference(samples, quality)[0])

    def test_missing_invalid_and_duplicate_rows_are_flagged(self):
        for raw in ("", "bad", 1024):
            with self.subTest(raw=raw):
                raws = [500] * 241
                raws[8] = raw
                _, rows, windows, _ = self.analyze(csv_data(raws))
                self.assertEqual(len(rows), 241)
                self.assertIsNone(windows[0]["mean_estimated_conductance_us"])
                self.assertEqual(windows[0]["invalid_conversion_count"], 1)
        times = [100 + i / 8 for i in range(241)]
        times[8] = times[7]
        _, _, windows, _ = self.analyze(csv_data([500] * 241, times))
        self.assertIn("invalid_recording_timestamps", windows[0]["validity"])
        self.assertIsNone(windows[0]["mean_estimated_conductance_us"])
        times = [100 + i / 8 for i in range(241) if i != 8]
        _, _, windows, _ = self.analyze(csv_data([500] * len(times), times))
        self.assertIn("suspect_sample_intervals", windows[0]["validity"])
        self.assertIsNone(windows[0]["mean_estimated_conductance_us"])

    def test_unknown_resolution_keeps_raw_windows_but_suppresses_estimates(self):
        content = csv_data([500] * 241)
        with patch.object(Path, "open", side_effect=lambda *args, **kwargs: io.StringIO(content)):
            _, rows, windows, _ = analyze(Path("old.csv"), CALIBRATION, None)
        self.assertTrue(all(row["validity"] == "unknown_recording_adc_resolution" for row in rows))
        self.assertEqual(windows[0]["mean_gsr_raw"], 500)
        self.assertEqual(windows[0]["invalid_conversion_count"], 241)
        self.assertIsNone(windows[0]["mean_estimated_conductance_us"])

    def test_gap_at_window_boundary_is_not_double_counted_in_coverage(self):
        # The second window starts at 105, inside a gap from 104.875 to 105.125.
        times = [100 + i / 8 for i in range(281) if i != 40]
        _, _, windows, _ = self.analyze(csv_data([500] * len(times), times))
        self.assertEqual(windows[1]["validity"], "suspect_sample_intervals")
        self.assertAlmostEqual(windows[1]["coverage_percent"], 100 * 29.875 / 30)

    def test_raw_and_timestamp_strings_are_preserved(self):
        content = "pc_perf_counter_s,arduino_millis,gsr_raw\r\n100.0000000,00123,00500\r\n"
        with patch.object(Path, "open", return_value=io.StringIO(content)) as source:
            _, rows = convert_recording(Path("raw.csv"), CALIBRATION, 10)
        source.assert_called_once_with(encoding="utf-8-sig", newline="")
        self.assertEqual([rows[0][key] for key in COLUMNS], ["100.0000000", "00123", "00500"])

    def test_cli_exports_metadata_and_leaves_sources_unchanged(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            calibration = folder / "calibration.json"
            task = folder / "task.csv"
            baseline = folder / "baseline.csv"
            calibration.write_text(json.dumps(asdict(CALIBRATION)), encoding="utf-8")
            task.write_text(csv_data([550] * 241), encoding="utf-8")
            baseline.write_text(csv_data([500] * 241), encoding="utf-8")
            original = {path: path.read_bytes() for path in (calibration, task, baseline)}
            output = folder / "analysis"
            with patch("gsr_conversion.ANALYSIS_DIR", output), redirect_stdout(io.StringIO()):
                self.assertEqual(main([
                    str(task), "--calibration", str(calibration), "--recording-adc-bits", "10",
                    "--baseline", str(baseline), "--baseline-adc-bits", "10",
                ]), 0)
            for path, data in original.items():
                self.assertEqual(path.read_bytes(), data)
            metadata, = output.glob("*_metadata.json")
            details = json.loads(metadata.read_text(encoding="utf-8"))
            self.assertEqual(details["calibration"]["reference_adc"], 649)
            self.assertEqual(details["recording_adc_bits_declared"], 10)
            self.assertFalse(details["baseline_flags"])
            window_csv, = [path for path in output.glob("*_windows.csv") if not path.name.endswith("_baseline_windows.csv")]
            with window_csv.open(newline="", encoding="utf-8") as stream:
                rows = list(csv.DictReader(stream))
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["validity"], "provisional_valid")
