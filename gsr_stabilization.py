"""Rolling raw-ADC stability diagnostics; no arousal interpretation."""
import math
from bisect import bisect_left
from dataclasses import asdict, dataclass

from gsr_diagnostics import Recording, inspect_signal
from live_features import CsvTail, STALE_SECONDS


@dataclass(frozen=True)
class StabilitySettings:
    max_abs_drift_adc_per_s: float = 0.1
    window_seconds: float = 60.0
    min_coverage_percent: float = 98.0

    def __post_init__(self):
        for value in asdict(self).values():
            if type(value) not in (int, float) or not math.isfinite(value):
                raise ValueError('Stability settings must be finite numbers.')
        if self.max_abs_drift_adc_per_s < 0 or self.window_seconds <= 0 or not 0 < self.min_coverage_percent <= 100:
            raise ValueError('Invalid stability threshold, window, or coverage.')


def assess(samples, settings, now, *, full_window=None):
    warnings = []
    quality = None
    if samples:
        quality, _ = inspect_signal(Recording(samples, 0, [], 0))
    enough = full_window if full_window is not None else bool(quality and quality.duration_s >= settings.window_seconds)
    if not enough:
        warnings.append(f'Need {settings.window_seconds:g} seconds of signal history.')
    if not samples or abs(now - samples[-1].pc_seconds) > STALE_SECONDS:
        warnings.append('Missing, stale, or incompatible PC timestamps.')
        enough = False
    if quality:
        if quality.suspect_interval_count or quality.invalid_timestamps:
            warnings.append('Timestamp gaps or acquisition/reception interval disagreement.')
        if quality.max_elapsed_disagreement_s > 1:
            warnings.append('Arduino and PC elapsed times disagree.')
        if quality.rail_samples:
            warnings.append('ADC saturation/rail samples.')
        if quality.covered_percent is None or quality.covered_percent < settings.min_coverage_percent:
            warnings.append('Insufficient sample coverage.')
        if quality.drift_raw_per_s is None:
            warnings.append('Drift is unavailable.')
        elif abs(quality.drift_raw_per_s) > settings.max_abs_drift_adc_per_s:
            warnings.append('Absolute ADC drift exceeds the configured experimental threshold.')
    state = 'insufficient_data' if not enough else 'unstable' if warnings else 'stable'
    return dict(state=state, latest_adc=samples[-1].raw if samples else None,
                latest_pc_s=samples[-1].pc_seconds if samples else None,
                drift_adc_per_s=quality.drift_raw_per_s if quality else None,
                sd_adc=quality.sd_raw if quality else None,
                quality=asdict(quality) if quality else None, warnings=warnings,
                settings=asdict(settings),
                notice='Experimental stability screen; not a scientifically validated threshold or arousal measure.')


class RollingSignal:
    is_gsr = True

    def __init__(self, settings):
        self.settings = settings
        self.samples = []
        self.first = None

    def append(self, samples):
        for sample in samples:
            if self.samples and sample.pc_seconds <= self.samples[-1].pc_seconds:
                raise ValueError('PC timestamps are not strictly increasing.')
            self.first = self.first or sample
            if abs((sample.pc_seconds-self.first.pc_seconds) - (sample.arduino_millis-self.first.arduino_millis)/1000) > 1:
                raise ValueError('Arduino and PC elapsed times disagree.')
            self.samples.append(sample)
        if self.samples:
            cutoff = self.samples[-1].pc_seconds-self.settings.window_seconds
            left = max(0, bisect_left([s.pc_seconds for s in self.samples], cutoff)-1)
            del self.samples[:left]

    def update(self, now):
        if not self.samples:
            return 'Waiting for raw ADC samples.', assess([],self.settings,now)
        cutoff = self.samples[-1].pc_seconds-self.settings.window_seconds
        selected = [s for s in self.samples if s.pc_seconds >= cutoff]
        full = self.samples[-1].pc_seconds-self.first.pc_seconds >= self.settings.window_seconds
        result = assess(selected,self.settings,now,full_window=full)
        # Include gaps crossing the left edge of the rolling window.
        if len(self.samples) != len(selected):
            edge, _ = inspect_signal(Recording(self.samples[:2],0,[],0))
            if edge.suspect_interval_count:
                result['warnings'].append('Sampling gap crosses rolling-window boundary.')
                if full:
                    result['state']='unstable'
        result['trend'] = [(s.pc_seconds-self.samples[-1].pc_seconds, s.raw) for s in selected]
        return result['state'], result


def monitor_signal(directory, settings, stop, publish):
    """Tail complete CSV rows in a worker; never access hardware or Tk widgets."""
    tail = None
    while not stop.is_set():
        try:
            if tail is None:
                paths = sorted(directory.glob('gsr_*.csv'))
                if len(paths) == 1:
                    tail = CsvTail(paths[0], True)
                    tail.stream = RollingSignal(settings)
            if tail is None:
                publish(dict(state='insufficient_data', warnings=['Waiting for the logger handshake and CSV.']))
            else:
                status, result = tail.update()
                if result is None:
                    publish(dict(state='insufficient_data', warnings=[status]))
                else:
                    result["source_csv"] = str(tail.path)
                    publish(result)
        except (OSError, ValueError) as error:
            publish(dict(state='insufficient_data', warnings=[str(error)]))
        stop.wait(0.5)
