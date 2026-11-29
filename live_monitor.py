"""Background orchestration of live features, independent interpretations, and audits."""

import csv
import json
import threading
import time
from dataclasses import asdict, replace
from types import SimpleNamespace

from gsr_interpretation import Interpreter as GsrInterpreter, Rules as GsrRules, load_rules
from interpretation_outputs import InterpretationOutputs
from joystick_interpretation import Interpreter as JoystickInterpreter, Rules as JoystickRules, load_configuration
from live_features import monitor_task
from replay_session import baseline_gsr_quality, baseline_gsr_shape, gsr_reference


class XboxSource:
    def __init__(self):
        self.lock = threading.Lock()
        self.path = None

    def set(self, path):
        with self.lock:
            self.path = path

    def get(self):
        with self.lock:
            return self.path


def _monitor_live(directory, baseline_path, baseline, stop, publish, xbox_sources,
                 gsr_rules_path=None, joystick_rules_path=None):
    outputs = InterpretationOutputs()
    warnings = []
    try:
        gsr_rules = load_rules(gsr_rules_path) if gsr_rules_path else GsrRules()
    except (OSError, ValueError) as error:
        warnings.append(f"GSR configuration rejected: {error}")
        gsr_rules = GsrRules()
    try:
        joystick_rules, context = load_configuration(joystick_rules_path) if joystick_rules_path else (JoystickRules(), {})
    except (OSError, ValueError) as error:
        warnings.append(f"Joystick configuration rejected: {error}")
        joystick_rules, context = JoystickRules(), {}
    quality, baseline_recordings = baseline_gsr_quality(baseline_path, baseline)
    outputs.setup_interpretations(
        baseline, SimpleNamespace(error=None), SimpleNamespace(error=None),
        GsrInterpreter(gsr_reference(baseline_path, baseline, gsr_rules), quality, gsr_rules,
                       baseline_shape=baseline_gsr_shape(baseline_path, baseline) if gsr_rules.mode == "baseline_comparison" else None),
        directory / "live_gsr_interpretation.jsonl",
        JoystickInterpreter(baseline.metrics, joystick_rules),
        directory / "live_joystick_interpretation.jsonl", context,
    )
    try:
        for path, rules in (
            (outputs.audit_path, gsr_rules), (outputs.joystick_audit_path, joystick_rules),
        ):
            with path.open("x", encoding="utf-8") as file:
                file.write(json.dumps({
                    "type": "live_metadata", "participant": baseline.participant_id,
                    "baseline_profile": str(baseline_path),
                    "baseline_gsr": [str(path) for path in baseline_recordings],
                    "rules": asdict(rules), "task_context": context, "warnings": warnings,
                }) + "\n")
    except OSError as error:
        warnings.append(f"Could not initialize live audit: {error}")
        outputs.interpretation_error = outputs.joystick_error = str(error)

    def on_window(name, tail, result):
        _, end, _ = tail.rolling.last_window
        if abs(time.perf_counter() - end) > 2:
            result = ("Window is stale on the current PC clock.", None)
        if name == "gsr":
            outputs.gsr = tail
            outputs.record_interpretation(result)
        else:
            outputs.xbox = tail
            outputs.record_joystick(result)

    def update(results):
        outputs.gsr_status, outputs.xbox_status = results["gsr"], results["xbox"]
        texts = {}
        for name, status, text in (
            ("gsr_interpretation", results["gsr"], outputs.interpretation_text()),
            ("xbox_interpretation", results["xbox"], outputs.joystick_interpretation_text()),
        ):
            if not status.startswith(("Coverage OK", "Missing or discontinuous")):
                interpreter = outputs.interpreter if name == "gsr_interpretation" else outputs.joystick_interpreter
                interpreter.reset_persistence()
                if name == "gsr_interpretation":
                    outputs.interpretation = None
                else:
                    outputs.joystick_interpretation = None
            # Never display a previous candidate while a source is unavailable.
            texts[name] = text if status.startswith(("Coverage OK", "Missing or discontinuous")) else f"{'No valid prediction' if name == 'gsr_interpretation' else 'uncertain'} · {status}"
        publish({**results, **texts, "monitor_warnings": "\n".join(warnings)})

    try:
        display_baseline = replace(baseline, gsr_raw_summary=asdict(outputs.interpreter.baseline))
        monitor_task(directory, display_baseline, stop, update, on_window=on_window, xbox_sources=xbox_sources)
    except (OSError, ValueError, csv.Error) as error:
        publish({
            "gsr": f"Live monitor error: {error}", "xbox": f"Live monitor error: {error}",
            "gsr_interpretation": "No valid prediction", "xbox_interpretation": "uncertain",
            "monitor_warnings": str(error),
        })


def monitor_live(directory, baseline_path, baseline, stop, publish, xbox_sources,
                 gsr_rules_path=None, joystick_rules_path=None):
    """Report initialization failures instead of silently losing the worker."""
    try:
        _monitor_live(directory,baseline_path,baseline,stop,publish,xbox_sources,
                      gsr_rules_path,joystick_rules_path)
    except (OSError,ValueError,TypeError,KeyError,csv.Error) as error:
        publish({"gsr":f"Live monitor initialization failed: {error}",
                 "xbox":f"Live monitor initialization failed: {error}",
                 "gsr_interpretation":"No valid prediction", "xbox_interpretation":"uncertain",
                 "monitor_warnings":str(error)})
