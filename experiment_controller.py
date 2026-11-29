"""Tkinter controller for GSR capture and manually operated Xbox sessions."""

import math
import json

import importlib.util
import os
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from experiment_session import (
    DATA_DIR, Session, Stage, Workflow, analyze_session, latest_baseline, participant_directory,
)
from live_monitor import XboxSource, monitor_live
from replay_dialog import ReplayDialog
from gsr_stabilization import StabilitySettings, monitor_signal
from rule_presets import EXPERIMENTAL, NOTICE, RULE_OPTIONS, preset_path


ROOT = Path(__file__).resolve().parent
STOP_TIMEOUT_SECONDS = 8


class ExperimentController:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.workflow = Workflow()
        self.session = None
        self.process = None
        self.baseline = None
        self.result = None
        self.started_at = None
        self.stop_deadline = None
        self.forced_stop = False
        self.closing = False
        self.events = queue.Queue()
        self.live_stop = None
        self.live_updates = queue.SimpleQueue()
        self.signal_stop = None
        self.signal_updates = queue.SimpleQueue()
        self.signal_snapshot = None
        self.baseline_requested = False
        self.xbox_source = XboxSource()
        self.gsr_rules_path = preset_path("gsr", EXPERIMENTAL)
        self.joystick_rules_path = preset_path("joystick", EXPERIMENTAL)
        self.gsr_rule_selection = tk.StringVar(value=EXPERIMENTAL)
        self.joystick_rule_selection = tk.StringVar(value=EXPERIMENTAL)
        self.environment_error = self.capture_environment_error()

        self.participant = tk.StringVar()
        self.location = tk.StringVar()
        self.readiness = tk.StringVar()
        self.status = tk.StringVar(value="Enter a pseudonymous participant ID to begin.")
        self.elapsed = tk.StringVar(value="Elapsed: 0.0 s")
        self.files = tk.StringVar()
        self.gsr_live = tk.StringVar(value="Available during a task.")
        self.xbox_live = tk.StringVar(value="Available during a task.")
        self.monitor_warnings = tk.StringVar()

        root.title("Adaptive-Flow Task Structuring in Teleoperation")
        root.minsize(800, 500)
        root.geometry(f"1000x{min(850, root.winfo_screenheight() - 100)}")
        canvas = tk.Canvas(root, highlightthickness=0)
        scrollbar = ttk.Scrollbar(root, orient="vertical", command=canvas.yview)
        canvas.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)
        frame = ttk.Frame(canvas, padding=18)
        frame_window = canvas.create_window((0, 0), window=frame, anchor="nw")
        frame.bind("<Configure>", lambda _event: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>", lambda event: canvas.itemconfigure(frame_window, width=event.width))
        ttk.Label(frame, text="Experiment controller", font=("Segoe UI", 17, "bold")).pack(anchor="w")
        identity = ttk.Frame(frame)
        identity.pack(fill="x", pady=(12, 4))
        ttk.Label(identity, text="Participant ID").pack(side="left")
        self.entry = ttk.Entry(identity, textvariable=self.participant, width=18)
        self.entry.pack(side="left", padx=8)
        self.entry.focus_set()
        self.baseline_duration = tk.StringVar(value="120")
        ttk.Label(identity, text="Baseline duration (seconds)").pack(side="left")
        self.duration_entry = ttk.Entry(identity, textvariable=self.baseline_duration, width=8)
        self.duration_entry.pack(side="left")
        screen = ttk.LabelFrame(frame, text="GSR stabilization before baseline (raw ADC)", padding=6)
        screen.pack(fill="x", pady=4)
        self.drift_threshold = tk.StringVar(value="0.1")
        row = ttk.Frame(screen)
        row.pack(fill="x")
        ttk.Label(row, text="Experimental |drift| limit (ADC/s)").pack(side="left")
        self.threshold_entry = ttk.Entry(row, textvariable=self.drift_threshold, width=8)
        self.threshold_entry.pack(side="left", padx=6)
        self.signal_text = tk.StringVar(value="Prepare GSR, then wait for a rolling 60-second signal check.")
        ttk.Label(screen, textvariable=self.signal_text, wraplength=900).pack(anchor="w")
        ttk.Label(screen, text="Stability is an experimental screen, not a validated physiological criterion.").pack(anchor="w")
        self.trend_canvas = tk.Canvas(screen, height=90, background="white")
        self.trend_canvas.pack(fill="x")
        for variable in (self.location, self.readiness):
            ttk.Label(frame, textvariable=variable, wraplength=625).pack(anchor="w", pady=2)
        ttk.Separator(frame).pack(fill="x", pady=10)
        ttk.Label(
            frame, wraplength=625, justify="left",
            text=(
                "Manual Xbox / robot workflow\n"
                "After GSR is ready, run the copied Xbox command for a task, or python xbox_controller.py for baseline. "
                "Press B in the Xbox recording to stop it before using Stop in this app. "
                "Then select its closed CSV. Use the standardized familiar teleoperation task for baseline."
            ),
        ).pack(anchor="w", pady=(0, 10))

        buttons = ttk.Frame(frame)
        buttons.pack(fill="x", pady=(0, 8))
        self.prepare_gsr = ttk.Button(buttons, text="Prepare / Stabilize GSR", command=lambda: self.start("baseline"))
        self.start_baseline = ttk.Button(buttons, text="Begin Baseline", command=self.begin_baseline)
        self.stop_baseline = ttk.Button(buttons, text="Stop & Save Baseline", command=self.stop)
        self.start_task = ttk.Button(buttons, text="Start Task", command=lambda: self.start("task"))
        self.stop_task = ttk.Button(buttons, text="Stop & Analyze Task", command=self.stop)
        for button in (self.prepare_gsr, self.start_baseline, self.stop_baseline, self.start_task, self.stop_task):
            button.pack(side="left", padx=(0, 6))

        more = ttk.Frame(frame)
        more.pack(fill="x", pady=(0, 10))
        self.choose = ttk.Button(more, text="Select Xbox CSV", command=self.select_xbox)
        self.abandon = ttk.Button(more, text="End Without Analysis", command=self.abandon_session)
        self.view = ttk.Button(more, text="View Results", command=self.view_results)
        self.copy_xbox = ttk.Button(more, text="Copy Task Xbox Command", command=self.copy_xbox_command)
        self.replay = ttk.Button(more, text="Replay Session", command=lambda: ReplayDialog(self.root))
        for button in (self.choose, self.abandon, self.view, self.copy_xbox, self.replay):
            button.pack(side="left", padx=(0, 6))
        options = ttk.Frame(frame)
        options.pack(fill="x", pady=3)
        self.attach_xbox = ttk.Button(options, text="Attach Active Xbox CSV", command=self.attach_active_xbox)
        self.attach_xbox.pack(side="left", padx=(0, 6))
        for name, label in (("gsr", "GSR Rules"), ("joystick", "Joystick Rules")):
            ttk.Label(options, text=label).pack(side="left", padx=4)
            selector = ttk.Combobox(options, textvariable=getattr(self, f"{name}_rule_selection"),
                                    values=(*RULE_OPTIONS, "Custom JSON…"), state="readonly", width=23)
            selector.pack(side="left")
            selector.bind("<<ComboboxSelected>>", lambda _event, source=name: self.select_rules(source))
            setattr(self, f"{name}_rules_button", selector)
        ttk.Label(frame, text=NOTICE, wraplength=900).pack(anchor="w", pady=4)

        ttk.Label(frame, textvariable=self.elapsed).pack(anchor="w")
        ttk.Label(frame, textvariable=self.status, wraplength=625, justify="left").pack(anchor="w", pady=4)
        ttk.Label(frame, textvariable=self.files, wraplength=625, justify="left").pack(anchor="w", pady=4)
        for label, variable in (("GSR (raw ADC counts)", self.gsr_live), ("Joystick behaviour", self.xbox_live)):
            panel = ttk.LabelFrame(frame, text=label, padding=6)
            panel.pack(fill="x", pady=3)
            ttk.Label(panel, textvariable=variable, font=("Consolas", 9), wraplength=625, justify="left").pack(anchor="w")
        ttk.Label(
            frame, text="Live values and baseline deviations are descriptive. A dash means unavailable.",
            wraplength=625,
        ).pack(anchor="w", pady=3)
        self.interpretation_outputs = []
        interpretations = ttk.Frame(frame)
        interpretations.pack(fill="both", expand=True)
        for name in ("GSR", "Joystick"):
            panel = ttk.LabelFrame(interpretations, text=f"{name} experimental interpretation", padding=4)
            panel.pack(side="left", fill="both", expand=True, padx=2)
            output = tk.Text(panel, height=7, width=38, wrap="word", font=("Consolas", 9), state="disabled")
            scrollbar = ttk.Scrollbar(panel, command=output.yview)
            output.configure(yscrollcommand=scrollbar.set)
            output.pack(side="left", fill="both", expand=True)
            scrollbar.pack(side="right", fill="y")
            self.interpretation_outputs.append(output)
        ttk.Label(frame, textvariable=self.monitor_warnings, wraplength=625).pack(anchor="w")
        self.participant.trace_add("write", self.refresh_participant)
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.refresh_participant()
        root.after(200, self.poll)

    @staticmethod
    def capture_environment_error() -> str | None:
        if sys.platform != "win32" or sys.implementation.name != "cpython" or sys.version_info < (3, 10):
            return "Capture requires Windows with CPython 3.10 or later for clock verification."
        if importlib.util.find_spec("serial") is None:
            return "GSR requires pySerial. Install it with python -m pip install pyserial."
        return None

    def refresh_participant(self, *_args):
        self.baseline = None
        self.result = None
        self.participant_folder = None
        self.files.set("")
        try:
            participant = self.participant.get().strip()
            if not participant:
                self.location.set("Participant directory: enter an ID")
                return
            self.participant_folder = participant_directory(participant)
            self.location.set(f"Participant directory: {self.participant_folder}")
            self.baseline = latest_baseline(participant)
            if self.baseline is not None:
                self.result = self.baseline[0]
                self.files.set(f"Active baseline: {self.result}")
            tasks = sorted(self.participant_folder.glob("task_*/task_comparison.csv"))
            if tasks and (self.result is None or tasks[-1].parent.name[5:] > self.result.parent.name[9:]):
                self.result = tasks[-1]
                self.files.set(f"Latest result: {self.result}\nActive baseline: {self.baseline[0] if self.baseline else 'none'}")
        except (OSError, ValueError) as error:
            if self.participant_folder is None:
                self.location.set(str(error))
            else:
                self.files.set(str(error))
        finally:
            self.refresh_controls()

    def refresh_controls(self):
        stage = self.workflow.stage
        idle = stage is Stage.IDLE
        available = idle and self.participant_folder is not None and not self.environment_error
        stopping_allowed = stage in (Stage.STARTING, Stage.STABILIZING, Stage.RECORDING)
        kind = self.session.kind if self.session else None
        buttons = (
            (self.entry, idle),
            (self.prepare_gsr, available),
            (self.start_baseline, stage is Stage.STABILIZING and not self.baseline_requested),
            (self.duration_entry, idle),
            (self.threshold_entry, idle),
            (self.start_task, available and self.baseline is not None),
            (self.stop_baseline, stopping_allowed and kind == "baseline"),
            (self.stop_task, stopping_allowed and kind == "task"),
            (self.choose, stage is Stage.AWAITING_XBOX),
            (self.abandon, stage is Stage.AWAITING_XBOX),
            (self.view, idle and self.result is not None),
            (self.copy_xbox, stage is Stage.RECORDING and kind == "task"),
            (self.replay, idle),
            (self.attach_xbox, stage is Stage.RECORDING and kind == "task"),
            (self.gsr_rules_button, idle),
            (self.joystick_rules_button, idle),
        )
        for widget, enabled in buttons:
            state = "readonly" if isinstance(widget, ttk.Combobox) else "normal"
            widget.configure(state=state if enabled and not self.closing else "disabled")
        gsr = {
            Stage.IDLE: "GSR COM6: ready to check when capture starts",
            Stage.STARTING: "GSR COM6: waiting for handshake and timely sample arrival",
            Stage.STABILIZING: "GSR COM6: assessing raw signal stability (not baseline yet)",
            Stage.RECORDING: "GSR COM6: recording (signal quality assessed separately)",
            Stage.STOPPING: "GSR COM6: stopping",
            Stage.AWAITING_XBOX: "GSR COM6: stopped",
            Stage.ANALYZING: "GSR COM6: stopped",
        }[stage]
        baseline = "baseline saved" if self.baseline else "no valid baseline selected"
        self.readiness.set(f"{self.environment_error or gsr} | Xbox: manual | {baseline}")

    def start(self, kind):
        try:
            duration = float(self.baseline_duration.get())
            if not math.isfinite(duration) or duration < 40:
                raise ValueError("Baseline duration must be finite and at least 40 seconds.")
            self.active_stability_settings = StabilitySettings(max_abs_drift_adc_per_s=float(self.drift_threshold.get()))
            self.active_baseline_duration = duration
            self.workflow.start(kind, self.baseline is not None)
            self.session = Session.create(self.participant.get().strip(), kind)
            if kind == "task":
                (self.session.directory / "xbox_live").mkdir()
            if kind == "baseline":
                (self.session.directory / "baseline_settings.json").write_text(
                    json.dumps({"duration_seconds": duration}), encoding="utf-8")
            self.baseline_requested = False
            capture_dir = self.session.directory
            extra_args = ["--participant-id", self.session.participant,
                          "--experiment-session", self.session.directory.name, "--phase", kind]
            if kind == "task":
                extra_args += ["--baseline-dir", str(self.baseline[0].parent)]
            if kind == "baseline":
                capture_dir = self.session.directory / "stabilization"
                capture_dir.mkdir()
                extra_args += ["--baseline-output-dir", str(self.session.directory)]
            log_path = self.session.directory / "gsr_process.log"
            with log_path.open("xb") as log:
                self.process = subprocess.Popen(
                    [sys.executable, "-u", str(ROOT / "gsr_logger.py"), "--output-dir",
                     str(capture_dir), "--stop-on-stdin", *extra_args],
                    cwd=ROOT, stdin=subprocess.PIPE, stdout=log, stderr=subprocess.STDOUT,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
        except (OSError, ValueError) as error:
            if self.workflow.stage is Stage.STARTING and self.process is None:
                self.workflow.move(Stage.IDLE)
            self.status.set(f"Could not start capture: {error}")
            self.refresh_controls()
            return
        self.started_at = None
        self.forced_stop = False
        self.elapsed.set("Elapsed: 0.0 s")
        self.files.set(f"Session: {self.session.directory}\nGSR log: {log_path}")
        self.status.set("Starting GSR. Wait for stable capture before starting Xbox manually.")
        self.gsr_live.set("Waiting for capture." if kind == "task" else "Available during a task.")
        self.xbox_live.set("Waiting for capture." if kind == "task" else "Available during a task.")
        self.display_interpretations("No valid prediction · Waiting for a complete GSR window.", "Waiting for a complete joystick window.")
        self.monitor_warnings.set("")
        if kind == "baseline":
            self.start_signal_monitor(capture_dir)
            self.status.set("Stabilizing GSR. Do not start the baseline task or Xbox yet. Watch the 60-second trend.")
        if kind == "task":
            self.live_stop = threading.Event()
            self.xbox_source = XboxSource()
            updates = self.live_updates = queue.SimpleQueue()
            threading.Thread(
                target=monitor_live,
                args=(self.session.directory, self.baseline[0], self.baseline[1],
                      self.live_stop, updates.put, self.xbox_source,
                      self.gsr_rules_path, self.joystick_rules_path),
                daemon=True,
            ).start()
        self.refresh_controls()

    def start_signal_monitor(self, directory):
        if self.signal_stop is not None:
            self.signal_stop.set()
        self.signal_stop = threading.Event()
        self.signal_snapshot = None
        self.signal_text.set("Waiting for fresh ADC samples and 60 seconds of history.")
        self.trend_canvas.delete("all")
        updates = self.signal_updates = queue.SimpleQueue()
        threading.Thread(target=monitor_signal,
                         args=(directory, self.active_stability_settings, self.signal_stop, updates.put),
                         daemon=True).start()

    def show_signal(self, snapshot):
        self.signal_snapshot = snapshot
        def number(value):
            return "unavailable" if value is None else f"{value:.4g}"
        self.signal_text.set(
            f"{snapshot['state']} | Raw ADC: {number(snapshot.get('latest_adc'))} | "
            f"Rolling 60-s drift: {number(snapshot.get('drift_adc_per_s'))} ADC/s | "
            f"SD: {number(snapshot.get('sd_adc'))} ADC | " + "; ".join(snapshot.get('warnings', [])))
        self.trend_canvas.delete("all")
        points = snapshot.get("trend", [])
        if len(points) > 1:
            width = max(300, self.trend_canvas.winfo_width())
            low, high = min(y for _, y in points), max(y for _, y in points)
            coords = [coordinate for x, y in points for coordinate in
                      (10+(x+60)/60*(width-20), 70-(y-low)/max(1,high-low)*50)]
            self.trend_canvas.create_line(*coords, fill="#176da6")
            self.trend_canvas.create_text(8,80,anchor="w",text=f"-60 s to now | ADC range {low:g} to {high:g} (auto-scaled)")

    def begin_baseline(self):
        if self.workflow.stage is not Stage.STABILIZING or self.baseline_requested:
            return
        snapshot = dict(self.signal_snapshot or {})
        stamp = snapshot.get("latest_pc_s")
        if stamp is None or abs(time.perf_counter()-stamp) > 2:
            self.status.set("Cannot begin: wait for fresh GSR samples or restart stabilization after a disconnect.")
            return
        if snapshot.get("state") != "stable":
            if not messagebox.askyesno("Signal not stable",
                    "The signal is unstable or has insufficient history. Begin anyway? "
                    "The quality warnings and override will remain saved with the baseline.", parent=self.root):
                return
        # A modal confirmation can stay open while the logger disconnects.
        if self.workflow.stage is not Stage.STABILIZING or self.process is None:
            return
        snapshot = dict(self.signal_snapshot or {})
        stamp = snapshot.get("latest_pc_s")
        if stamp is None or abs(time.perf_counter()-stamp) > 2:
            self.status.set("Cannot begin: GSR samples became stale during confirmation.")
            return
        snapshot.pop("trend", None)
        snapshot["researcher_override"] = snapshot.get("state") != "stable"
        snapshot["begin_requested_pc_s"] = time.perf_counter()
        try:
            (self.session.directory / "baseline_settings.json").write_text(json.dumps({
                "duration_seconds": self.active_baseline_duration, "stabilization": snapshot}), encoding="utf-8")
            self.process.stdin.write(b"BEGIN_BASELINE\n")
            self.process.stdin.flush()
        except (OSError, ValueError) as error:
            self.status.set(f"Could not begin baseline: {error}")
            return
        self.baseline_requested = True
        self.status.set("Beginning baseline on the same serial connection; waiting for its new CSV.")
        self.refresh_controls()

    def select_rules(self, name):
        selection = getattr(self, f"{name}_rule_selection")
        if selection.get() == "Custom JSON…":
            path = filedialog.askopenfilename(parent=self.root, title=f"Select {name} rules",
                                             filetypes=[("JSON rules", "*.json")])
            if path:
                setattr(self, f"{name}_rules_path", Path(path))
                selection.set(Path(path).name)
                return
            selection.set(EXPERIMENTAL)
        setattr(self, f"{name}_rules_path", preset_path(name, selection.get()))

    def attach_active_xbox(self):
        path = filedialog.askopenfilename(parent=self.root, initialdir=DATA_DIR, title="Select the active Xbox CSV",
                                          filetypes=[("CSV recording", "*.csv")])
        if path:
            self.xbox_source.set(Path(path))
            self.status.set(f"Monitoring active Xbox CSV: {path}")

    def display_interpretations(self, *messages):
        for index, (output, message) in enumerate(zip(self.interpretation_outputs, messages)):
            if output.get("1.0", "end-1c") != message:
                output.configure(state="normal")
                output.delete("1.0", "end")
                output.insert("1.0", message)
                if index == 0:
                    output.tag_configure("prediction_heading", font=("Consolas", 12, "bold"))
                    output.tag_add("prediction_heading", "1.0", "1.end")
                output.configure(state="disabled")

    def copy_xbox_command(self):
        command = subprocess.list2cmdline(
            ["python", str(ROOT / "xbox_controller.py"), "--live-output-dir", str(self.session.directory / "xbox_live")]
        )
        self.root.clipboard_clear()
        self.root.clipboard_append(command)
        self.status.set("Xbox command copied. Run it manually in a terminal with your LeRobot environment.")

    def stop(self):
        if self.workflow.stage not in (Stage.STARTING, Stage.STABILIZING, Stage.RECORDING):
            return
        self.workflow.move(Stage.STOPPING)
        if self.signal_stop is not None:
            self.signal_stop.set()
        if self.live_stop is not None:
            self.live_stop.set()
        self.stop_deadline = time.monotonic() + STOP_TIMEOUT_SECONDS
        self.status.set("Stopping GSR and waiting for its CSV and clock sidecar to close.")
        try:
            self.process.stdin.close()
        except OSError:
            pass
        self.refresh_controls()

    def capture_finished(self, code):
        if self.signal_stop is not None:
            self.signal_stop.set()
        if self.live_stop is not None:
            self.live_stop.set()
            self.live_stop = None
        if self.session.kind == "task":
            self.gsr_live.set("Live capture ended.")
            self.xbox_live.set("Live capture ended.")
            self.display_interpretations("No valid prediction · Live capture ended.", "Live capture ended.")
        was_stopping = self.workflow.stage is Stage.STOPPING
        if self.process.stdin and not self.process.stdin.closed:
            self.process.stdin.close()
        self.process = None
        self.stop_deadline = None
        if self.closing:
            return
        recordings = list(self.session.directory.glob("gsr_*.csv"))
        if was_stopping and code == 0 and not self.forced_stop and len(recordings) == 1:
            self.workflow.move(Stage.AWAITING_XBOX)
            self.status.set("GSR saved. Stop Xbox with B if needed, then select its closed CSV.")
            self.root.after_idle(self.select_xbox)
        else:
            self.workflow.move(Stage.IDLE)
            if code == 0 and was_stopping and not self.forced_stop:
                self.status.set("Capture stopped before a GSR recording was ready.")
            elif self.forced_stop:
                self.status.set("GSR did not stop cooperatively. The process was terminated and this session was not analyzed.")
            else:
                log = self.session.directory / "gsr_process.log"
                try:
                    with log.open("rb") as stream:
                        stream.seek(max(0, log.stat().st_size - 2048))
                        tail = stream.read().decode(errors="replace").splitlines()
                    detail = tail[-1] if tail else f"exit code {code}"
                except OSError:
                    detail = f"exit code {code}"
                self.status.set(f"GSR capture ended unexpectedly. {detail}\nIf Xbox is running, stop it with B.")
        self.refresh_controls()

    def select_xbox(self):
        if self.closing or self.workflow.stage is not Stage.AWAITING_XBOX:
            return
        source = filedialog.askopenfilename(
            parent=self.root, initialdir=self.session.directory / "xbox_live" if self.session.kind == "task" else DATA_DIR,
            title="Select the Xbox CSV after stopping Xbox with B", filetypes=[("CSV recording", "*.csv")],
        )
        if not source:
            return
        self.workflow.move(Stage.ANALYZING)
        self.status.set("Validating shared clocks and sample coverage, then analyzing windows.")
        self.refresh_controls()
        baseline = self.baseline[1] if self.baseline else None

        def worker():
            warnings = []
            try:
                path = analyze_session(self.session, Path(source), baseline, warnings.append)
            except Exception as error:
                self.events.put((None, str(error), warnings))
            else:
                self.events.put((path, None, warnings))

        threading.Thread(target=worker, daemon=True).start()

    def analysis_finished(self, path, error, warnings):
        notes = "\n" + "\n".join(warnings) if warnings else ""
        if error is not None:
            self.workflow.move(Stage.AWAITING_XBOX)
            self.status.set(f"Analysis failed: {error}{notes}")
        else:
            self.workflow.move(Stage.IDLE)
            self.refresh_participant()
            self.result = path
            self.files.set(f"Result: {path}\nSession: {self.session.directory}")
            self.status.set(f"{'Baseline saved' if self.session.kind == 'baseline' else 'Task analyzed'}.{notes}")
        self.refresh_controls()

    def abandon_session(self):
        self.workflow.move(Stage.IDLE)
        self.status.set("Session ended without analysis. Captured files remain in the session directory.")
        self.refresh_controls()

    def view_results(self):
        if self.result is not None:
            try:
                os.startfile(self.result)
            except (AttributeError, OSError) as error:
                messagebox.showerror("Could not open result", f"{self.result}\n{error}", parent=self.root)

    def close(self):
        if self.process is not None:
            self.closing = True
            self.stop()
            self.refresh_controls()
        elif self.workflow.stage is Stage.ANALYZING:
            self.closing = True
            self.refresh_controls()
        else:
            self.root.destroy()

    def poll(self):
        if self.process is not None:
            now = time.monotonic()
            code = self.process.poll()
            if code is not None:
                self.capture_finished(code)
            elif self.stop_deadline is not None and now >= self.stop_deadline:
                self.forced_stop = True
                self.stop_deadline = None
                try:
                    self.process.terminate()
                except OSError as error:
                    self.status.set(f"Could not terminate the GSR process: {error}")
            elif (self.session.kind == "baseline" and self.workflow.stage is Stage.STARTING
                  and any((self.session.directory / "stabilization").glob("gsr_*.csv"))):
                self.workflow.move(Stage.STABILIZING)
                self.status.set("Watch the rolling 60-second drift and SD, then click Begin Baseline. Xbox remains manual.")
                self.refresh_controls()
            elif self.workflow.stage in (Stage.STARTING, Stage.STABILIZING) and any(self.session.directory.glob("gsr_*.csv")):
                self.started_at = now
                self.workflow.move(Stage.RECORDING)
                if self.session.kind == "baseline":
                    self.start_signal_monitor(self.session.directory)
                self.status.set(
                    "GSR is recording. Copy and manually run the task Xbox command."
                    if self.session.kind == "task" else "GSR is recording. The operator can now start Xbox manually."
                )
                self.refresh_controls()
            if self.started_at is not None and self.workflow.stage is Stage.RECORDING:
                self.elapsed.set(f"Elapsed: {now - self.started_at:.1f} s")
                if self.session.kind == "baseline" and now - self.started_at >= self.active_baseline_duration:
                    self.stop()
                    self.status.set("Baseline timer complete; GSR stopping. Stop Xbox manually with B, then select its closed CSV.")
        while True:
            try:
                snapshot = self.signal_updates.get_nowait()
            except queue.Empty:
                break
            if self.process is not None and self.session.kind == "baseline":
                self.show_signal(snapshot)
        try:
            result = self.events.get_nowait()
        except queue.Empty:
            pass
        else:
            self.analysis_finished(*result)
        while True:
            try:
                live = self.live_updates.get_nowait()
            except queue.Empty:
                break
            if self.workflow.stage in (Stage.STARTING, Stage.RECORDING):
                self.gsr_live.set(live["gsr"])
                self.xbox_live.set(live["xbox"])
                self.display_interpretations(live["gsr_interpretation"], live["xbox_interpretation"])
                self.monitor_warnings.set(live["monitor_warnings"])
        if self.closing and self.process is None and self.workflow.stage is not Stage.ANALYZING:
            self.root.destroy()
        else:
            self.root.after(200, self.poll)


def main():
    root = tk.Tk()
    ExperimentController(root)
    root.mainloop()


if __name__ == "__main__":
    main()
