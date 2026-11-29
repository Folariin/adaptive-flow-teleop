"""Optional provisional Grove GSR conversion of saved 10-bit ADC samples."""

import argparse
import csv
import hashlib
import json
import math
import statistics
from bisect import bisect_left, bisect_right
from collections import Counter
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path

from gsr_diagnostics import inspect_signal, read_diagnostic_recording
from gsr_features import ANALYSIS_DIR, calculate_windows
from gsr_logger import MAX_ELAPSED_DISAGREEMENT_SECONDS


FORMULA = "R_ohms=((1024+2*A)*10000)/(C-A); G_uS=1000000/R_ohms"
SOURCE = "https://wiki.seeedstudio.com/Grove-GSR_Sensor/"


@dataclass(frozen=True)
class Calibration:
    reference_adc: float
    adc_bits: int
    calibration_id: str
    hardware_notes: str
    reference_status: str = "provisional"

    def __post_init__(self):
        if type(self.adc_bits) is not int or self.adc_bits != 10:
            raise ValueError("The documented 1024-based formula supports only 10-bit ADC counts.")
        if type(self.reference_adc) not in (int, float) or not math.isfinite(self.reference_adc) or not 0 < self.reference_adc <= 1023:
            raise ValueError("reference_adc must be finite and greater than 0 and at most 1023.")
        if not isinstance(self.calibration_id, str) or not self.calibration_id.strip():
            raise ValueError("A calibration_id is required.")
        if not isinstance(self.hardware_notes, str) or not self.hardware_notes.strip():
            raise ValueError("hardware_notes must identify the calibration setup.")
        if self.reference_status != "provisional":
            raise ValueError("This implementation labels its conversion as provisional.")


@dataclass(frozen=True)
class Converted:
    estimated_resistance_ohms: float | None
    estimated_conductance_us: float | None
    validity: str


def load_calibration(path: Path) -> Calibration:
    try:
        with path.open(encoding="utf-8-sig") as stream:
            return Calibration(**json.load(stream))
    except (TypeError, ValueError) as error:
        raise ValueError(f"Invalid calibration configuration in {path}: {error}") from error


def convert_adc(raw, calibration: Calibration | None, recording_adc_bits: int | None) -> Converted:
    """Return unavailable estimates with a reason for every unsupported sample."""
    if calibration is None:
        return Converted(None, None, "missing_calibration")
    if recording_adc_bits is None:
        return Converted(None, None, "unknown_recording_adc_resolution")
    if type(recording_adc_bits) is not int or recording_adc_bits != calibration.adc_bits:
        return Converted(None, None, "incompatible_recording_adc_resolution")
    if type(raw) not in (int, float) or not math.isfinite(raw) or raw != int(raw) or not 0 <= raw <= 1023:
        return Converted(None, None, "invalid_adc")
    if raw >= calibration.reference_adc:
        return Converted(None, None, "adc_at_or_above_reference")
    resistance = ((1024 + 2 * raw) * 10000) / (calibration.reference_adc - raw)
    if not math.isfinite(resistance) or resistance <= 0:
        return Converted(None, None, "nonfinite_conversion")
    conductance = 1000000 / resistance
    return Converted(resistance, conductance, "provisional_valid")


def convert_recording(path, calibration, recording_adc_bits):
    """Preserve every source row and timestamp field, including invalid rows."""
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream, strict=True)
        header = reader.fieldnames
        if not header or not {"pc_perf_counter_s", "arduino_millis", "gsr_raw"}.issubset(header):
            raise ValueError(f"{path}: missing required GSR logger columns.")
        extra = tuple(Converted.__dataclass_fields__)
        if set(extra).intersection(header):
            raise ValueError(f"{path}: already contains conversion fields.")
        rows = []
        for line, row in enumerate(reader, 2):
            if None in row:
                raise ValueError(f"{path}, line {line}: extra CSV fields.")
            try:
                raw = float(row["gsr_raw"])
            except (TypeError, ValueError):
                raw = None
            result = convert_adc(raw, calibration, recording_adc_bits)
            rows.append({**row, **asdict(result)})
    if not rows:
        raise ValueError(f"{path}: no samples.")
    return [*header, *extra], rows


def analyze(path, calibration, recording_adc_bits, baseline_mean=None):
    header, rows = convert_recording(path, calibration, recording_adc_bits)
    # Diagnostic parsing counts invalid rows without altering the source.
    recording = read_diagnostic_recording(path)
    quality, gaps = inspect_signal(recording)
    samples = recording.samples
    origin = samples[0].pc_seconds
    positioned = []
    unlocated = False
    for row in rows:
        try:
            stamp = float(row["pc_perf_counter_s"])
            if not math.isfinite(stamp):
                raise ValueError
        except (TypeError, ValueError):
            unlocated = True
            continue
        positioned.append((stamp, row))
    positioned.sort(key=lambda item: item[0])
    times = [stamp for stamp, _ in positioned]
    windows = []
    for original in calculate_windows(samples):
        start, end = origin + original.start_s, origin + original.end_s
        selected = [row for _, row in positioned[bisect_left(times, start):bisect_right(times, end)]]
        counts = Counter(row["validity"] for row in selected)
        invalid = len(selected) - counts["provisional_valid"]
        flags = []
        if not selected:
            flags.append("missing_samples")
        if invalid:
            flags.append("invalid_conversion_samples")
        if unlocated or quality.invalid_timestamps:
            flags.append("invalid_recording_timestamps")
        suspect = [(a, b) for a, b in gaps if a < end and b > start]
        local_samples = [s for s in samples if start <= s.pc_seconds <= end]
        observed = local_samples[-1].pc_seconds - local_samples[0].pc_seconds if len(local_samples) > 1 else 0
        uncovered = math.fsum(
            max(0, min(local_samples[-1].pc_seconds, b) - max(local_samples[0].pc_seconds, a))
            for a, b in suspect
        ) if local_samples else 0
        coverage = 100 * max(0, observed - uncovered) / (end - start)
        if suspect:
            flags.append("suspect_sample_intervals")
        if quality.max_elapsed_disagreement_s > MAX_ELAPSED_DISAGREEMENT_SECONDS:
            flags.append("recording_clock_disagreement")
        if any(s.raw in (0, 1023) for s in local_samples):
            flags.append("adc_rail")
        mean = None
        # Suppress the complete-window estimate if any row or coverage is suspect.
        if not flags:
            mean = statistics.mean(row["estimated_conductance_us"] for row in selected)
        windows.append({
            **original._asdict(),
            "start_pc_s": start, "end_pc_s": end,
            "source_row_count": len(selected), "invalid_conversion_count": invalid,
            "conversion_validity_counts": json.dumps(counts, sort_keys=True),
            "coverage_percent": coverage,
            "mean_estimated_conductance_us": mean,
            "baseline_estimated_conductance_us": baseline_mean,
            "difference_estimated_conductance_us": mean - baseline_mean if mean is not None and baseline_mean is not None else None,
            "validity": "|".join(flags) or "provisional_valid",
        })
    return header, rows, windows, quality


def baseline_reference(rows, quality):
    flags = []
    if any(row["validity"] != "provisional_valid" for row in rows):
        flags.append("baseline_invalid_conversion_samples")
    if (
        quality.invalid_rows or quality.suspect_interval_count or quality.rail_samples
        or quality.max_elapsed_disagreement_s > MAX_ELAPSED_DISAGREEMENT_SECONDS
    ):
        flags.append("baseline_signal_quality")
    if quality.duration_s < 30:
        flags.append("baseline_shorter_than_30_seconds")
    mean = statistics.mean(row["estimated_conductance_us"] for row in rows) if not flags else None
    return mean, flags


def write_csv(path, header, rows):
    with path.open("x", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=header)
        writer.writeheader()
        writer.writerows(rows)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("recording", type=Path)
    parser.add_argument("--calibration", type=Path, required=True)
    parser.add_argument("--recording-adc-bits", type=int, help="explicit recording resolution declaration; CSV cannot prove it")
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--baseline-adc-bits", type=int, help="separate baseline resolution declaration")
    args = parser.parse_args(argv)
    try:
        calibration = load_calibration(args.calibration)
        reference, baseline_flags = None, []
        baseline_analysis = None
        if args.baseline:
            baseline_analysis = analyze(args.baseline, calibration, args.baseline_adc_bits)
            reference, baseline_flags = baseline_reference(baseline_analysis[1], baseline_analysis[3])
        header, rows, windows, quality = analyze(args.recording, calibration, args.recording_adc_bits, reference)
        if baseline_flags:
            for window in windows:
                window["validity"] += "|" + "|".join(baseline_flags)
        ANALYSIS_DIR.mkdir(exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        output = ANALYSIS_DIR / f"{args.recording.stem}_{stamp}_estimated_gsr"
        sample_path = output.with_name(output.name + "_samples.csv")
        write_csv(sample_path, header, rows)
        if windows:
            write_csv(output.with_name(output.name + "_windows.csv"), list(windows[0]), windows)
        if baseline_analysis and baseline_analysis[2]:
            write_csv(output.with_name(output.name + "_baseline_windows.csv"),
                      list(baseline_analysis[2][0]),
                      baseline_analysis[2])
        def source(path):
            return {"path": str(path.resolve()), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
        metadata = {
            "calibration": asdict(calibration), "calibration_source": source(args.calibration),
            "formula": FORMULA, "formula_source": SOURCE,
            "recording": source(args.recording),
            "recording_adc_bits_declared": args.recording_adc_bits,
            "baseline": source(args.baseline) if args.baseline else None,
            "baseline_adc_bits_declared": args.baseline_adc_bits,
            "baseline_mean_estimated_conductance_us": reference,
            "baseline_flags": baseline_flags,
            "recording_quality": asdict(quality),
            "baseline_quality": asdict(baseline_analysis[3]) if baseline_analysis else None,
            "limitations": [
                "Provisional estimate; hardware calibration and acquisition compatibility are user-declared, not verified.",
                "Historical CSV files do not establish ADC resolution, supply voltage, potentiometer setting, or sensor identity.",
                "Conductance averages convert each individual sample before arithmetic averaging.",
                "No arousal classification or conductance-based z-score is calculated.",
            ],
        }
        with output.with_name(output.name + "_metadata.json").open("x", encoding="utf-8") as stream:
            json.dump(metadata, stream, indent=2, allow_nan=False)
        print(f"Provisional estimates: {sample_path}")
        print(f"Conversion status counts: {dict(Counter(row['validity'] for row in rows))}")
        print(f"Complete windows: {len(windows)}; baseline reference: {reference}")
        print("Acquisition compatibility must be checked against the calibration setup.")
        if baseline_flags:
            print(f"Baseline comparison unavailable: {', '.join(baseline_flags)}")
    except (OSError, ValueError, csv.Error) as error:
        parser.exit(1, f"Conversion failed: {error}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
