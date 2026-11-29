"""Play saved samples on a shared virtual PC clock without opening devices."""

import csv
import json
import math
from bisect import bisect_left, bisect_right
from datetime import datetime
from pathlib import Path

import features
import gsr_features
from experiment_session import load_baseline
from gsr_diagnostics import inspect_signal, read_diagnostic_recording
from gsr_interpretation import Interpreter, Rules, load_rules
from joystick_interpretation import Interpreter as JoystickInterpreter
from joystick_interpretation import Rules as JoystickRules
from joystick_interpretation import load_configuration
from live_features import RollingStream, format_comparison
from recording_clock import verify_shared_clock
from interpretation_outputs import InterpretationOutputs


class ReplayStream:
    def __init__(self, rows, is_gsr, origin):
        self.rows = rows
        self.timestamps = [row.pc_seconds if is_gsr else row.timestamp for row in rows]
        self.rolling = RollingStream(is_gsr, window_origin=origin)
        self.index = 0
        self.error = None

    def advance(self, pc_time, on_window=None):
        if self.error:
            return self.error, None
        limit = bisect_right(self.timestamps, pc_time, lo=self.index)
        try:
            if on_window is not None and self.index == 0 and limit:
                self.rolling.append(self.rows[:1])
                self.index = 1
            # Evaluate each reachable boundary even if a UI tick delivers multiple windows.
            while on_window is not None and self.index < limit:
                boundary = bisect_left(self.timestamps, self.rolling.next_end, self.index, limit)
                if boundary == limit:
                    break
                self.rolling.append(self.rows[self.index:boundary + 1])
                self.index = boundary + 1
                while self.rolling.next_end <= self.timestamps[boundary]:
                    result = self.rolling.update(self.timestamps[boundary], latest_window=False)
                    on_window(result)
            self.rolling.append(self.rows[self.index:limit])
            self.index = limit
            ended = limit == len(self.rows)
            status, values = self.rolling.update(self.timestamps[-1] if ended else pc_time)
        except ValueError as error:
            self.error = f"Invalid recording: {error}"
            return self.error, None
        if ended:
            if self.rolling.latest is None:
                return "End of recording · Insufficient samples for a complete 30-second window.", None
            return f"End of recording · {status}", values
        return status, values


class ReplaySession(InterpretationOutputs):
    def __init__(
        self, xbox, gsr, baseline, interpreter=None, audit_path=None, *,
        joystick_interpreter=None, joystick_audit_path=None, task_context=None,
    ):
        xbox_times = features.recording_timestamps(xbox)
        self.first_pc = min(xbox_times[0], gsr[0].pc_seconds)
        self.last_pc = max(xbox_times[-1], gsr[-1].pc_seconds)
        overlap_start = max(xbox_times[0], gsr[0].pc_seconds)
        overlap_end = min(xbox_times[-1], gsr[-1].pc_seconds)
        if overlap_end <= overlap_start:
            raise ValueError("The recordings do not overlap on the shared PC clock.")
        self.gsr = ReplayStream(gsr, True, overlap_start)
        self.xbox = ReplayStream(xbox, False, overlap_start)
        self.baseline = baseline
        self.duration = self.last_pc - self.first_pc
        self.position = 0.0
        self.started_at = None
        self.setup_interpretations(
            baseline, self.gsr, self.xbox, interpreter, audit_path,
            joystick_interpreter, joystick_audit_path, task_context,
        )

    @property
    def finished(self):
        return self.position >= self.duration

    def resume(self, now):
        if self.started_at is None and not self.finished:
            self.started_at = now - self.position

    def pause(self, now):
        self.tick(now)
        self.started_at = None

    def tick(self, now):
        if self.started_at is not None:
            self.position = min(self.duration, max(self.position, now - self.started_at))
            if self.finished:
                self.started_at = None
        pc_time = self.last_pc if self.finished else self.first_pc + self.position
        gsr = self.gsr.advance(pc_time, self.record_interpretation if self.interpreter else None)
        self.gsr_status = gsr[0]
        if self.interpreter and self.gsr.error:
            rolling = self.gsr.rolling
            while rolling.next_end is not None and rolling.next_end <= min(pc_time, self.gsr.timestamps[-1]):
                end = rolling.next_end
                self.write_interpretation(end - gsr_features.DEFAULT_WINDOW_SECONDS, end, [], gsr)
                rolling.next_end += gsr_features.DEFAULT_STEP_SECONDS
        xbox = self.xbox.advance(pc_time, self.record_joystick if self.joystick_interpreter else None)
        self.xbox_status = xbox[0]
        return format_comparison(*gsr, self.baseline, gsr_reference=self.interpreter.baseline if self.interpreter else None), format_comparison(*xbox, self.baseline)


def load_replay(
    baseline: Path, gsr: Path, xbox: Path,
    gsr_sidecar: Path | None = None, xbox_sidecar: Path | None = None,
    rules_path: Path | None = None, joystick_rules_path: Path | None = None, *, audit=False,
) -> ReplaySession:
    verify_shared_clock(xbox, gsr, xbox_sidecar=xbox_sidecar, gsr_sidecar=gsr_sidecar)
    xbox_samples = features.read_recording(xbox)
    gsr_samples = gsr_features.read_recording(gsr)
    profile = load_baseline(baseline)
    from session_validation import validate_association
    association_warnings=validate_association(profile.participant_id,[gsr,xbox],baseline=profile)
    rules = load_rules(rules_path) if rules_path is not None else Rules()
    joystick_rules, context = load_configuration(joystick_rules_path) if joystick_rules_path else (JoystickRules(), {})
    quality, recordings = baseline_gsr_quality(baseline, profile)
    session = ReplaySession(
        xbox_samples, gsr_samples, profile, Interpreter(gsr_reference(baseline, profile, rules), quality, rules,
                    baseline_shape=baseline_gsr_shape(baseline, profile) if rules.mode == "baseline_comparison" else None),
        joystick_interpreter=JoystickInterpreter(profile.metrics, joystick_rules), task_context=context,
    )
    session.association_warnings=association_warnings
    if audit:
        folder = gsr_features.ANALYSIS_DIR
        folder.mkdir(exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        session.audit_path = folder / f"{gsr.stem}_{stamp}_interpretation.jsonl"
        with session.audit_path.open("x", encoding="utf-8") as stream:
            stream.write(json.dumps({
                "type": "replay_metadata", "participant": profile.participant_id,
                "association_warnings": association_warnings,
                "baseline_profile": str(baseline), "baseline_gsr": [str(path) for path in recordings],
                "gsr": str(gsr), "rules_file": str(rules_path) if rules_path else None,
            }) + "\n")
        session.joystick_audit_path = folder / f"{xbox.stem}_{stamp}_joystick_interpretation.jsonl"
        with session.joystick_audit_path.open("x", encoding="utf-8") as stream:
            stream.write(json.dumps({
                "type": "replay_metadata", "participant": profile.participant_id,
                "association_warnings": association_warnings,
                "baseline_profile": str(baseline), "xbox": str(xbox),
                "rules_file": str(joystick_rules_path) if joystick_rules_path else None,
            }) + "\n")
    return session


def baseline_gsr_quality(baseline, profile):
    baseline_folder = baseline.parent.parent / profile.session
    if baseline.parent.name == profile.session:
        baseline_folder = baseline.parent
    recordings = (
        list(baseline_folder.glob("gsr_*.csv"))
        if profile.session.startswith("baseline_") and Path(profile.session).name == profile.session else []
    )
    quality = None
    if len(recordings) == 1:
        try:
            quality, _ = inspect_signal(read_diagnostic_recording(recordings[0]))
        except (OSError, ValueError, csv.Error):
            pass
    return quality, recordings


def gsr_reference(path, profile, rules):
    """New rules use raw samples; legacy rules retain window-summary references."""
    from experiment_session import Summary, summarize
    if rules.mode != "baseline_comparison":
        return profile.metrics["mean_gsr_raw"]
    if profile.gsr_raw_summary is not None:
        from experiment_session import gsr_comparison_summary
        return gsr_comparison_summary(profile)
    _, recordings = baseline_gsr_quality(path, profile)
    if len(recordings) == 1:
        recording = read_diagnostic_recording(recordings[0])
        return summarize([sample.raw for sample in recording.samples])
    return Summary(0, None, None, None, None, None)


def baseline_gsr_shape(baseline, profile, settings_path=None):
    """Reassess original raw baseline with current settings for live and replay.

    Missing/invalid diagnostics cannot silently count as a stable baseline. Old
    saved profiles (including P004) are evaluated without changing their files.
    """
    from dataclasses import asdict
    from gsr_baseline_quality import load_diagnostic_settings, interpretation_quality
    settings = None
    try:
        settings = load_diagnostic_settings(settings_path)
        _, recordings = baseline_gsr_quality(baseline, profile)
        if len(recordings) != 1:
            raise ValueError("Expected one original raw GSR baseline CSV to verify local drift and shape.")
        result = interpretation_quality(read_diagnostic_recording(recordings[0]), settings)
        result["source_csv"] = str(recordings[0])
        return result
    except (OSError, ValueError, TypeError, KeyError, csv.Error) as error:
        return {"available": False, "passed": False,
                "warnings": [f"Baseline shape quality unavailable: {error}"],
                "settings": asdict(settings) if settings is not None else None,
                "notice": "Experimental quality thresholds; not physiologically validated."}
