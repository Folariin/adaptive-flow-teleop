# Experimental baseline-comparison detection

Launch from PowerShell:

```powershell
cd C:\Users\farou\Downloads\adaptive-flow-teleop
python experiment_controller.py
```

Both main recording and Replay Session default to **Experimental heuristic**. The
preset JSON files now select `mode: baseline_comparison`. Conservative and older
`experimental_heuristic` configurations remain supported with their original
z-score definitions. Existing saved audits are never rewritten.

## Baseline

The baseline duration field defaults to 120 seconds and is editable before
capture. It measures time from detection of the ready GSR recording file; it is
not a guarantee of 120 seconds of shared Xbox/GSR coverage. GSR stops cooperatively
when the timer expires. Stop the manually operated Xbox process with its existing
B control and select its closed CSV. No automatic motor control is added. An early
manual stop remains available. At least three valid fused windows are required;
delayed Xbox startup or gaps can leave insufficient overlap.

New profiles retain the existing window summaries and additionally save
`gsr_raw_summary` (valid raw samples, arithmetic mean and population SD),
`gsr_quality` (including fitted drift), and `requested_duration_seconds`.
Joystick summaries still use the existing overlapping 30-second windows at 5-second
steps. Their SD is the population SD of window features, not of joystick samples.
Raw recordings and clock sidecars are preserved.

For existing profiles, comparison mode reconstructs the raw GSR summary from the
associated original baseline CSV without modifying the profile. If neither the
saved raw summary nor raw baseline recording is available, interpretation is
uncertain; it does not silently substitute a mean of window means. Older rule
modes retain their original window-summary reference. Offline comparison CSVs
retain their established window-summary normalization.

## Independent rules

GSR: delta = task-window arithmetic mean ADC minus baseline raw-sample mean ADC.
The default tolerance is 5 ADC counts, configurable through `adc_tolerance` in
`config/gsr_experimental.json`. Both endpoints are neutral: [-5,+5]. Below -5 is
`adc_decreased`; above +5 is `adc_increased`. Under the explicitly unverified
`lower_counts` hypothesis these propose higher and lower candidates respectively.
Unknown direction prevents directional interpretation. This is not a calibrated
conductance or validated physiological classification.

Raw comparisons remain visible with poor baseline quality. Drift beyond the
configured 0.1 ADC/s limit, missing diagnostics, poor coverage, or baseline quality
flags mark interpretation `unreliable_provisional`. A passing baseline still has
`provisional_unverified_mapping` reliability because the direction is unvalidated.
Window quality failures prevent confirmation and reset persistence. Quality checks
are not disabled to obtain labels.

Joystick: tolerance(feature) = max(tolerance_sd_multiplier * baseline feature SD,
minimum_tolerances[feature]). Defaults use multiplier 2 and minimums:

| Feature | Minimum tolerance | Role |
| --- | ---: | --- |
| Movement variability | 0.05 joystick units | Voting |
| Reversals per active minute | 5 reversals/active minute | Voting |
| Input roughness per second | 0.05 joystick units/s | Voting |
| Idle percentage | 5 percentage points | Display only |

These are configurable engineering settings, not validated arousal thresholds.
Differences strictly above/below tolerance are increased/decreased; inclusive
endpoints are baseline-like. Two increased voting features propose higher; two
decreased propose lower; all three neutral propose baseline-like. Other patterns
or any unavailable voting feature are uncertain. No reversal rate is invented
when active time is zero. Count and idle-second metrics remain displayed and
normalized but do not vote. If no tolerance is configured for those ancillary
metrics their change state is explicitly uncertain. Zero SD remains usable for
tolerances because of the minimum, while its undefined z-score remains unavailable.
`mapping_evidence` documents the experimental hypothesis; removing it disables
interpretation. Optional `mapping_context` must match supplied task context.

Both paths retain configurable `consecutive_windows: 3`. The same proposal must
persist across three consecutive 5-second updates. This also debounces return to
baseline-like. Until then the UI and audit show the observed candidate, pending
count, and previous confirmed state separately. Invalid windows, gaps in window
sequence, and joystick context changes reset persistence. No adaptation is
implemented or triggered.

## Hardware-free P003 verification

1. Launch the application and open **Replay Session**.
2. Select `data/participants/P003/baseline_20261120_144603_833527/baseline_profile.json`.
3. Select the task GSR CSV in `data/participants/P003/task_20261120_144930_684750/`.
4. Select the controller CSV in that task's `xbox/` directory. Leave clock overrides
   empty when sidecars remain alongside the CSVs.
5. Keep both Experimental heuristic presets selected; click Start. First windows
   appear after 30 seconds of replay data; confirmation requires three qualifying
   windows (about 40 seconds). Pause/resume and independent warnings remain active.
6. Inspect raw differences, tolerances, observed classifications, support counts,
   pending/confirmed interpretations, and quality warnings in separate panels.

An accelerated hardware-free replay of this saved P003 task produced 38 GSR
windows (2 pending/uncertain, then 36 lower candidates) and 35 joystick windows
(19 uncertain, 7 baseline-like, 9 higher candidates). GSR raw baseline mean was
502.906397 ADC; final task window mean was 551.653846 ADC, delta +48.747449.
Baseline drift was flagged, making GSR interpretations unreliable/provisional.
These results establish software behavior only, not physiological accuracy.
New timestamped interpretation JSONL files are in `analysis/`. Raw originals and
profiles were not changed. Live and replay use the same calculations and display
and audit code; interpretation records include complete rule configuration,
references, tolerances, feature changes, quality, and persistence information.

## Tests

```powershell
python -m unittest discover -q
```

Synthetic tests cover inclusive ADC boundaries, both directions, unstable-baseline
visibility, feature-specific floors and zero SD, voting and conflict, missing
data, persistence, display/audit fields, raw baseline profile round trips, legacy
references, and replay agreement with the unchanged feature calculations. Existing
live, CSV-tail, synchronization, GUI, logger, feature, and interpretation tests
remain included. No Arduino connection, Xbox acquisition, or robot operation is
required by these tests. Real hardware timing and physiological validity have not
been verified for this change.

## Replay initialization: unexpected `adc_tolerance`

The current `gsr_interpretation.Rules` model accepts `adc_tolerance`; both live and
replay load it through the same `load_rules` function. An older running Tkinter
process retains previously imported Python classes even after source files change.
If an unexpected-keyword error persists, close the experiment application and
relaunch the current checkout explicitly:

```powershell
cd C:\Users\farou\Downloads\adaptive-flow-teleop
python .\experiment_controller.py
```

Confirm the imported model and preset in a new process:

```powershell
python -c "import inspect, gsr_interpretation as g; from pathlib import Path; print(g.__file__); print(inspect.signature(g.Rules)); print(g.load_rules(Path('config/gsr_experimental.json')))"
python -m unittest test_gsr_preset_initialization -v
```

The signature must contain `adc_tolerance` and the loaded rules must show
`mode='baseline_comparison', adc_tolerance=5.0`. A different module path indicates
a different checkout/import source. Do not remove the tolerance or select another
mode to bypass the mismatch. Regression tests load the actual preset in-process
and in a fresh interpreter, and initialize both real live/replay classifiers with
mock recording I/O and no hardware.
