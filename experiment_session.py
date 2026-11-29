"""Session state, participant baselines, and offline task comparison."""

import csv
import filecmp
import json
import math
import re
import shutil
import statistics
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from datetime import datetime
from enum import Enum, auto
from pathlib import Path

import features
import gsr_features
from fuse_features import FusedWindow, STEP_SECONDS, WINDOW_SECONDS, fuse_recordings
from recording_clock import metadata_path, verify_shared_clock


DATA_DIR = Path(__file__).resolve().parent / "data"
PARTICIPANTS_DIR = DATA_DIR / "participants"
BASELINE_FILENAME = "baseline_profile.json"
MIN_BASELINE_WINDOWS = 3
MAD_SCALE = 1.4826
METRICS = (
    "movement_variability", "reversals", "reversals_per_active_minute",
    "input_roughness_per_s", "idle_seconds", "idle_percent", "mean_gsr_raw",
)
COMPARISONS = ("difference_from_mean", "z_score", "robust_z_score")


class Stage(Enum):
    IDLE = auto()
    STARTING = auto()
    STABILIZING = auto()
    RECORDING = auto()
    STOPPING = auto()
    AWAITING_XBOX = auto()
    ANALYZING = auto()


TRANSITIONS = {
    Stage.IDLE: {Stage.STARTING},
    Stage.STARTING: {Stage.STABILIZING, Stage.RECORDING, Stage.STOPPING, Stage.IDLE},
    Stage.STABILIZING: {Stage.RECORDING, Stage.STOPPING, Stage.IDLE},
    Stage.RECORDING: {Stage.STOPPING, Stage.IDLE},
    Stage.STOPPING: {Stage.AWAITING_XBOX, Stage.IDLE},
    Stage.AWAITING_XBOX: {Stage.ANALYZING, Stage.IDLE},
    Stage.ANALYZING: {Stage.AWAITING_XBOX, Stage.IDLE},
}


@dataclass
class Workflow:
    stage: Stage = Stage.IDLE

    def move(self, target: Stage) -> None:
        if target not in TRANSITIONS[self.stage]:
            raise ValueError(f"Cannot move from {self.stage.name} to {target.name}.")
        self.stage = target

    def start(self, kind: str, has_baseline: bool) -> None:
        if kind not in ("baseline", "task"):
            raise ValueError("Unknown experiment phase.")
        if kind == "task" and not has_baseline:
            raise ValueError("Save a valid participant baseline before starting a task.")
        self.move(Stage.STARTING)


def participant_directory(participant: str) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,31}", participant):
        raise ValueError("Use 1–32 letters, digits, hyphens, or underscores, starting with a letter or digit.")
    if re.fullmatch(r"CON|PRN|AUX|NUL|COM[0-9]|LPT[0-9]", participant, re.IGNORECASE):
        raise ValueError("Choose a participant ID that is not a reserved Windows name.")
    return PARTICIPANTS_DIR / participant.upper()


@dataclass(frozen=True)
class Session:
    participant: str
    kind: str
    directory: Path

    @classmethod
    def create(cls, participant: str, kind: str) -> "Session":
        folder = participant_directory(participant)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        directory = folder / f"{kind}_{stamp}"
        directory.mkdir(parents=True)
        return cls(folder.name, kind, directory)


@dataclass(frozen=True)
class Summary:
    count: int
    mean: float | None
    median: float | None
    stddev: float | None
    mad: float | None
    iqr: float | None


@dataclass(frozen=True)
class Baseline:
    participant_id: str
    session: str
    window_count: int
    metrics: dict[str, Summary]
    window_seconds: int = WINDOW_SECONDS
    step_seconds: int = STEP_SECONDS
    task: str = "standardized familiar teleoperation"
    schema_version: int = 1
    gsr_raw_summary: dict | None = None
    gsr_quality: dict | None = None
    requested_duration_seconds: float | None = None
    stabilization: dict | None = None
    gsr_quality_warnings: list | None = None
    gsr_shape_diagnostics: dict | None = None


def summarize(values: Sequence[float]) -> Summary:
    if not values:
        return Summary(0, None, None, None, None, None)
    center = statistics.median(values)
    quartiles = statistics.quantiles(values, n=4, method="inclusive") if len(values) > 1 else None
    return Summary(
        len(values), statistics.mean(values), center, statistics.pstdev(values),
        statistics.median(abs(value - center) for value in values),
        quartiles[2] - quartiles[0] if quartiles else None,
    )


def create_baseline(session: Session, windows: Sequence[FusedWindow]) -> Baseline:
    if len(windows) < MIN_BASELINE_WINDOWS:
        raise ValueError(f"Baseline needs at least {MIN_BASELINE_WINDOWS} valid fused windows (40 s minimum overlap).")
    summaries = {}
    for metric in METRICS:
        values = [getattr(window, metric) for window in windows]
        summaries[metric] = summarize([value for value in values if value is not None and math.isfinite(value)])
    raw_summary = quality_data = None
    recordings = list(session.directory.glob("gsr_*.csv"))
    if len(recordings) == 1:
        from gsr_diagnostics import read_diagnostic_recording, inspect_signal
        recording = read_diagnostic_recording(recordings[0])
        quality, _ = inspect_signal(recording)
        raw_summary = asdict(summarize([sample.raw for sample in recording.samples]))
        quality_data = asdict(quality)
    duration_path = session.directory / "baseline_settings.json"
    settings = json.loads(duration_path.read_text()) if duration_path.exists() else {}
    duration = settings.get("duration_seconds")
    stabilization = settings.get("stabilization")
    quality_warnings = []
    shape_diagnostics = None
    if quality_data is not None:
        from gsr_stabilization import assess, StabilitySettings
        screen = StabilitySettings(**stabilization["settings"]) if stabilization else StabilitySettings()
        result = assess(recording.samples, screen, recording.samples[-1].pc_seconds)
        quality_warnings = result["warnings"]
        from gsr_baseline_quality import DiagnosticSettings, describe_baseline
        configuration = Path(__file__).resolve().parent / "config" / "gsr_baseline_diagnostics.json"
        shape_settings = DiagnosticSettings(**json.loads(configuration.read_text(encoding="utf-8-sig"))) if configuration.exists() else DiagnosticSettings()
        shape_diagnostics = describe_baseline(recording, shape_settings)
        quality_warnings = list(dict.fromkeys([*quality_warnings, *shape_diagnostics["warnings"]]))
        if stabilization and stabilization.get("state") != "stable":
            quality_warnings.append("Researcher began baseline without a stable stabilization screen.")
    return Baseline(session.participant, session.directory.name, len(windows), summaries,
                    gsr_raw_summary=raw_summary, gsr_quality=quality_data,
                    requested_duration_seconds=duration, stabilization=stabilization,
                    gsr_quality_warnings=quality_warnings, gsr_shape_diagnostics=shape_diagnostics)


def deviations(value: float | None, baseline: Summary) -> tuple[float | None, float | None, float | None]:
    if value is None or not math.isfinite(value) or baseline.mean is None:
        return None, None, None
    difference = value - baseline.mean
    if baseline.count < MIN_BASELINE_WINDOWS:
        return difference, None, None
    z_score = difference / baseline.stddev if baseline.stddev else None
    robust_score = (value - baseline.median) / (MAD_SCALE * baseline.mad) if baseline.mad else None
    return difference, z_score, robust_score


def gsr_comparison_summary(baseline: Baseline) -> Summary:
    """Raw-sample reference for current reports; legacy window stats stay stored."""
    if baseline.gsr_raw_summary is None:
        return baseline.metrics["mean_gsr_raw"]  # Legacy in-memory callers only.
    summary = Summary(**baseline.gsr_raw_summary)
    validate_summary(summary)
    if summary == Summary(0, None, None, None, None, None):
        return summary  # Explicit unavailable reference; display/report blanks safely.
    if (summary.count < 2 or summary.mean is None or not math.isfinite(summary.mean)
            or not 0 <= summary.mean <= 1023 or summary.stddev is None
            or not math.isfinite(summary.stddev) or summary.stddev < 0):
        raise ValueError("Invalid raw GSR baseline summary.")
    return summary


def compare_windows(windows: Sequence[FusedWindow], baseline: Baseline, gsr_summary=None):
    for window in windows:
        scores = (
            score
            for metric in METRICS
            for score in deviations(getattr(window, metric),
                (gsr_summary or gsr_comparison_summary(baseline)) if metric == "mean_gsr_raw" else baseline.metrics[metric])
        )
        yield (*window, baseline.session, *scores)


def latest_baseline(participant: str) -> tuple[Path, Baseline] | None:
    folder = participant_directory(participant)
    paths = sorted(folder.glob(f"baseline_*/{BASELINE_FILENAME}"))
    if not paths:
        return None
    path = paths[-1]
    return path, load_baseline(path, folder.name)


def validate_summary(summary, maximum_count=None):
    if type(summary.count) is not int or summary.count<0 or (maximum_count is not None and summary.count>maximum_count):
        raise ValueError("invalid baseline sample count")
    values=(summary.mean,summary.median,summary.stddev,summary.mad,summary.iqr)
    if not summary.count:
        if any(value is not None for value in values):
            raise ValueError("invalid empty baseline feature")
        return
    if any(type(value) not in (int,float) or not math.isfinite(value) for value in values[:4]):
        raise ValueError("invalid baseline feature summary")
    if summary.iqr is not None and (type(summary.iqr) not in (int,float) or not math.isfinite(summary.iqr)):
        raise ValueError("invalid baseline IQR")
    if summary.stddev<0 or summary.mad<0 or (summary.iqr is not None and summary.iqr<0):
        raise ValueError("invalid baseline scale")


def load_baseline(path: Path, participant: str | None = None) -> Baseline:
    try:
        with path.open(encoding="utf-8") as stream:
            data = json.load(stream)
        data["metrics"] = {key: Summary(**data["metrics"][key]) for key in METRICS}
        baseline = Baseline(**data)
        if (type(baseline.schema_version) is not int or baseline.schema_version != 1
            or type(baseline.window_count) is not int or baseline.window_count < MIN_BASELINE_WINDOWS
            or (baseline.window_seconds, baseline.step_seconds) != (WINDOW_SECONDS, STEP_SECONDS)):
            raise ValueError("invalid baseline metadata")
        participant_directory(baseline.participant_id)
        if (not isinstance(baseline.session,str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*",baseline.session)):
            raise ValueError("invalid baseline session identifier")
        if participant is not None and (baseline.participant_id != participant or baseline.session != path.parent.name):
            raise ValueError("profile metadata does not match this participant or analysis")
        for folder in path.resolve().parents:
            if folder.name.startswith(("task_", "baseline_")) and folder.parent.parent.name == "participants":
                if folder.parent.name != baseline.participant_id:
                    raise ValueError("profile participant does not match its session directory")
                if path.name == BASELINE_FILENAME and folder.name.startswith("baseline_") and folder.name != baseline.session:
                    raise ValueError("profile baseline session does not match its directory")
                break
        for summary in baseline.metrics.values():
            validate_summary(summary, baseline.window_count)
        if baseline.gsr_raw_summary is not None:
            raw=Summary(**baseline.gsr_raw_summary)
            validate_summary(raw)
            if raw.count == 1:
                raise ValueError("raw GSR baseline needs at least two samples")
            if raw.count and any(not 0 <= value <= 1023 for value in (raw.mean,raw.median)):
                raise ValueError("invalid raw baseline ADC summary")
        duration=baseline.requested_duration_seconds
        if duration is not None and (type(duration) not in (int,float) or not math.isfinite(duration) or duration<=0):
            raise ValueError("invalid baseline requested duration")
    except (OSError, ValueError, TypeError, KeyError) as error:
        raise ValueError(f"Cannot load baseline {path}: {error}") from error
    return baseline


def write_csv(path: Path, columns, rows) -> None:
    temporary = path.with_suffix(".csv.tmp")
    with temporary.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream)
        writer.writerow(columns)
        writer.writerows(rows)
    temporary.replace(path)


def write_baseline(path: Path, baseline: Baseline) -> None:
    temporary = path.with_suffix(".json.tmp")
    with temporary.open("w", encoding="utf-8") as stream:
        json.dump(asdict(baseline), stream, indent=2, allow_nan=False)
    temporary.replace(path)


def archive_xbox(source: Path, session: Session) -> Path:
    folder = session.directory / "xbox"
    folder.mkdir(exist_ok=True)
    destination = folder / source.name
    for original, target in ((source, destination), (metadata_path(source), metadata_path(destination))):
        if target.exists():
            if not filecmp.cmp(original, target, shallow=False):
                raise ValueError(f"A different copy of {original.name} is already in this session.")
        else:
            temporary = target.with_suffix(target.suffix + ".tmp")
            shutil.copy2(original, temporary)
            if not filecmp.cmp(original, temporary, shallow=False):
                raise ValueError(f"{original.name} changed while copying. Stop Xbox capture with B first.")
            temporary.replace(target)
    return destination


def analyze_session(
    session: Session, xbox_source: Path, baseline: Baseline | None, warn: Callable[[str], None],
) -> Path:
    gsr_files = list(session.directory.glob("gsr_*.csv"))
    if len(gsr_files) != 1:
        raise ValueError("Expected one GSR recording in the session directory.")
    gsr = gsr_files[0]
    if session.kind == "task" and (baseline is None or baseline.participant_id != session.participant):
        raise ValueError("A baseline for this participant is required.")
    from session_validation import validate_association
    for warning in validate_association(session.participant, [gsr,xbox_source],
                                        baseline=baseline if session.kind == "task" else None,
                                        expected_session=session.directory.name):
        warn(warning)
    verify_shared_clock(xbox_source, gsr)
    xbox = archive_xbox(xbox_source, session)
    verify_shared_clock(xbox, gsr)
    windows = fuse_recordings(features.read_recording(xbox), gsr_features.read_recording(gsr), warn)
    write_csv(session.directory / "fused_features.csv", FusedWindow._fields, windows)
    if session.kind == "baseline":
        result = session.directory / BASELINE_FILENAME
        profile = create_baseline(session, windows)
        write_baseline(result, profile)
        diagnostic = session.directory / "baseline_gsr_quality.json"
        temporary = diagnostic.with_suffix(".json.tmp")
        temporary.write_text(json.dumps({"gsr_quality": profile.gsr_quality,
            "warnings": profile.gsr_quality_warnings, "stabilization": profile.stabilization,
            "shape_diagnostics": profile.gsr_shape_diagnostics},
            indent=2, allow_nan=False), encoding="utf-8")
        temporary.replace(diagnostic)
        for warning in profile.gsr_quality_warnings or []:
            warn("GSR baseline quality: " + warning)
    else:
        if baseline is None or baseline.participant_id != session.participant:
            raise ValueError("A baseline for this participant is required.")
        result = session.directory / "task_comparison.csv"
        columns = [f"{metric}_{comparison}" for metric in METRICS for comparison in COMPARISONS]
        write_baseline(session.directory / "baseline_used.json", baseline)
        # Reconstruct old raw references if needed, just as live/replay do.
        from replay_session import gsr_reference
        from types import SimpleNamespace
        reference = gsr_reference(session.directory / "baseline_used.json", baseline,
                                  SimpleNamespace(mode="baseline_comparison"))
        rows = ((*row, reference.mean, "whole_baseline_raw_samples")
                for row in compare_windows(windows, baseline, reference))
        write_csv(result, (*FusedWindow._fields, "baseline_session", *columns,
                          "gsr_baseline_reference_adc", "gsr_baseline_reference_method"), rows)
    return result
