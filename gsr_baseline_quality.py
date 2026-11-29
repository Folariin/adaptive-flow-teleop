"""Experimental shape diagnostics that do not alter any arousal rules."""
import math
from dataclasses import asdict, dataclass
from gsr_diagnostics import inspect_signal, slope
from gsr_features import mean_raw


@dataclass(frozen=True)
class DiagnosticSettings:
    segment_seconds: float = 30.0
    max_abs_overall_drift: float = 0.1
    max_abs_segment_drift: float = 0.1
    max_first_last_difference_adc: float = 5.0
    nonmonotonic_turn_adc: float = 2.0
    max_extrapolation_seconds: float = 60.0
    tolerance_adc: float = 5.0

    def __post_init__(self):
        for name, value in asdict(self).items():
            if type(value) not in (int,float) or not math.isfinite(value) or value < 0:
                raise ValueError(f'{name} must be finite and nonnegative.')
        if self.segment_seconds <= 0:
            raise ValueError('segment_seconds must be positive.')


def describe_baseline(recording, settings):
    samples = recording.samples
    quality, _ = inspect_signal(recording)
    first, last = samples[0].pc_seconds, samples[-1].pc_seconds
    width = settings.segment_seconds
    segments = []
    index = 0
    while first+(index+1)*width <= last:
        start, end = first+index*width, first+(index+1)*width
        selected = [s for s in samples if start <= s.pc_seconds < end]
        segments.append(dict(start_pc_s=start,end_pc_s=end,sample_count=len(selected),
                             mean_adc=mean_raw(selected) if selected else None,
                             drift_adc_per_s=slope(selected)))
        index += 1
    first_samples = [s for s in samples if s.pc_seconds <= first+width]
    final_samples = [s for s in samples if s.pc_seconds >= last-width]
    difference = mean_raw(final_samples)-mean_raw(first_samples)
    means = [s['mean_adc'] for s in segments if s['mean_adc'] is not None]
    # A reversal needs meaningful movement on both sides of a segment-mean extremum.
    turn = max((max(min(max(means[:i])-means[i],max(means[i+1:])-means[i]),
                    min(means[i]-min(means[:i]),means[i]-min(means[i+1:])))
                for i in range(1,len(means)-1)),default=0)
    warnings = []
    if quality.duration_s < width:
        warnings.append('Baseline shorter than final-segment duration; Method B unavailable.')
    if quality.drift_raw_per_s is None or abs(quality.drift_raw_per_s) > settings.max_abs_overall_drift:
        warnings.append('Overall baseline drift exceeds experimental limit or is unavailable.')
    if abs(difference) > settings.max_first_last_difference_adc:
        warnings.append('First-versus-last segment mean difference exceeds experimental limit.')
    if any(s['drift_adc_per_s'] is None or abs(s['drift_adc_per_s']) > settings.max_abs_segment_drift for s in segments):
        warnings.append('Short-segment drift exceeds experimental limit or is unavailable.')
    if turn > settings.nonmonotonic_turn_adc:
        warnings.append('Non-monotonic segment-mean change exceeds experimental turn limit.')
    if quality.invalid_rows or quality.suspect_interval_count or quality.rail_samples or quality.max_elapsed_disagreement_s > 1:
        warnings.append('Baseline contains invalid samples, timing issues, or ADC rails.')
    return dict(quality=asdict(quality),whole_mean_adc=mean_raw(samples),
                first_segment_mean_adc=mean_raw(first_samples),final_segment_mean_adc=mean_raw(final_samples),
                first_last_difference_adc=difference,nonmonotonic_turn_adc=max(0,turn),
                segments=segments,warnings=warnings,settings=asdict(settings),
                notice='Experimental diagnostic limits, not validated physiological boundaries.')


def adc_change(difference, tolerance=5.0):
    if difference is None or not math.isfinite(difference):
        return 'uncertain'
    return 'adc_decreased' if difference < -tolerance else 'adc_increased' if difference > tolerance else 'baseline_like'


def load_diagnostic_settings(path=None):
    """Use the same explicitly experimental thresholds in reports and interpreters."""
    import json
    from pathlib import Path
    path = Path(path) if path is not None else Path(__file__).resolve().parent / "config" / "gsr_baseline_diagnostics.json"
    return DiagnosticSettings(**json.loads(path.read_text(encoding="utf-8-sig")))


def interpretation_quality(recording, settings):
    """Fresh measurements, not a cached historical pass/fail decision."""
    result = describe_baseline(recording, settings)
    result["available"] = True
    if len(result["segments"]) < 3:
        result["warnings"].append("Insufficient complete baseline segments to assess non-monotonicity (need at least three).")
    result["passed"] = not result["warnings"]
    return result
