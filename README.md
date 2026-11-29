# adaptive-flow-teleop

## Current workflow and audit

Current defaults are Method A (whole-baseline raw-sample mean), 30-second windows,
5-second stride and inclusive ±5 ADC neutral tolerance. ADC decrease below -5
shows HIGH candidate; increase above +5 shows LOW candidate. These are unvalidated
experimental hypotheses. Signal quality, temporal persistence, confirmed evidence
and adaptation eligibility are separate. All experimental outputs remain ineligible
for adaptation. See [CODEBASE_AUDIT.md](CODEBASE_AUDIT.md) for the current architecture,
verified fixes, research/hardware limits and pilot-readiness assessment.

For baseline collection use **Prepare / Stabilize GSR**, then **Begin Baseline**;
stabilization is not part of the 120-second baseline. The GSR serial connection
stays open through the file handover. See [GSR_STABILIZATION.md](GSR_STABILIZATION.md).
Current reliability and category-first display details are in
[GSR_RELIABILITY.md](GSR_RELIABILITY.md). Later sections explicitly labelled legacy
refer to earlier optional modes, not the current experimental presets.


## Offline controller analysis

Run these commands from the repository root with a CSV recorded by
`xbox_controller.py`.

```powershell
python features.py "data/recording.csv"
python features.py "data/recording.csv" --sliding
python features.py "data/recording.csv" --sliding --window-seconds 10 --step-seconds 5 --export --plot
python -m unittest -v test_features
```

The default sliding window is 30 seconds with a 5-second step. Start and end
times are seconds since the first `perf_counter_s` sample. A window is complete
when its nominal end is at or before the last timestamp in the recording.
Samples exactly on either boundary are included. A recording shorter than the
window yields no complete windows.

Each window uses the whole-recording formulas on its selected samples.
Observed duration is the span from the first to last selected sample, which can
be shorter than the nominal window. An interval counts toward idle or active
time according to its earlier sample. Only intervals with both endpoints in
the window count, including the interval that ends at the last selected
sample. No time is added before the first or after the last selected sample.
Reversals and input changes also use only samples within the window.
Windows with no samples and metrics with a zero denominator display `N/A`.

`--export` saves a timestamped window CSV in `analysis/`, with blanks for
unavailable values. `--plot` works with either mode and saves a standalone SVG
in the same folder. Open the SVG in a browser to inspect the four deadzone-adjusted
joystick axes against elapsed time. The plot uses the full recording.

## Arduino GSR logging

Connect the Grove GSR sensor to A0. Open
[`gsr_sensor/gsr_sensor.ino`](gsr_sensor/gsr_sensor.ino) in Arduino IDE,
select **Arduino UNO Q** with the Arduino Q/Zephyr core and the actual serial
port (currently COM6), and upload. The local target is `arduino:zephyr:unoq`.
For the separately supported legacy Uno Rev3, use **Arduino Uno** with the AVR
core instead; do not select the AVR target for UNO Q. Close Serial Monitor and
Serial Plotter before starting Python.

```powershell
python -m pip install pyserial
python gsr_logger.py --port COM6 --baud 9600
```

COM6 and 9600 baud are the defaults. The sketch starts idle. Python waits two
seconds for the Uno to settle after opening the port, clears the receive
buffer, and sends `START,<session-id>`. It retries while waiting for the
matching `ACK,<session-id>` and gives up after five seconds. The sketch then
sends `DATA,<session-id>,<arduino_millis>,<gsr_raw>` at roughly 8 Hz.
Python ignores samples before the matching acknowledgment and discards
samples from other sessions.

Before creating the CSV, Python waits for three consecutive sample intervals
between 75 and 200 ms on both clocks, with at most 50 ms disagreement per
interval. It reports the number of startup samples discarded and records
from the sample that completes the stability check. If sampling does not
stabilize within ten seconds, it ends the session without creating a CSV.

After startup, each valid sample becomes one row in `data/gsr_*.csv`.
`arduino_millis` is the original acquisition timestamp from the sketch.
`pc_perf_counter_s` is the PC's monotonic timestamp when the logger finishes
reading the line. Press Ctrl+C to flush the CSV and send
`STOP,<session-id>`. If the link drops, Python preserves the rows already
received and attempts STOP before closing the port. If no valid samples arrive
for five seconds, the logger ends the session.

The logger warns once per issue for duplicate or backward Arduino timestamps,
gaps over 500 ms between consecutive Arduino timestamps, or a difference over
1 second between the Arduino and PC elapsed times measured from the first
logged sample. It keeps valid rows and both timestamps as recorded. Review
timing warnings before synchronizing a recording with joystick data.

## Offline GSR analysis

```powershell
python gsr_features.py "data/gsr_recording.csv"
python gsr_features.py "data/gsr_recording.csv" --window-seconds 20 --step-seconds 5 --baseline "data/gsr_resting.csv" --export
python -m unittest -v test_gsr_features
```

By default, the analyzer calculates a raw ADC mean for each complete
30-second window, advancing 5 seconds at a time. Windows use the PC
timestamps relative to the first recorded sample and include both endpoints.
Each selected sample has equal weight. A complete window with no samples
has a count of zero and no mean. A recording shorter than the requested
window yields no results.

The optional resting baseline is the arithmetic mean of all samples in the
baseline CSV. The reported difference is the window mean minus the baseline
mean. `--export` writes a separate timestamped window CSV under `analysis/`.
The input files are opened read-only. Values are raw ADC counts, with no
calibration to skin conductance or validation as workload scores.

The analyzer rejects non-increasing PC timestamps. It checks both recordings
for PC or Arduino gaps greater than 0.5 seconds, non-increasing Arduino
timestamps, and disagreement greater than 1 second between the clocks'
elapsed times from the first sample. These issues produce warnings and leave
the source rows intact.

## Fuse concurrent Xbox and GSR recordings

Use the same Windows computer and boot for both loggers, with CPython 3.10 or
later. Keep the Arduino Serial Monitor closed. In one terminal, start GSR and
wait for its logging message. In a second terminal, start the Xbox logger as
usual. Record at least 30 seconds of overlap. Stop Xbox with B, then stop GSR
with Ctrl+C. Keep each new CSV with its accompanying `.clock.json` file.

```powershell
# Terminal 1
python gsr_logger.py --port COM6 --baud 9600
# Terminal 2
python xbox_controller.py
# After capture
python fuse_features.py "data/controller_inputs_....csv" "data/gsr_....csv"
```

The sidecars provide a hashed Windows machine identifier, the PC clock source,
and a wall-clock estimate of the PC counter origin. Fusion requires matching
machines and origins within one second. It uses the original absolute
`perf_counter` timestamps and applies no offset. For legacy files without
sidecars, pass `--confirm-shared-clock` only if you verified that both captures
ran on the same Windows boot with CPython 3.10 or later. Numeric overlap alone
cannot establish clock compatibility.

The first 30-second window starts at the later of the two first timestamps.
Windows advance by five seconds and include both boundaries. A window is
excluded if a sample interval crossing it exceeds 90 ms on Xbox or 225 ms on
either GSR clock. Non-increasing Arduino timestamps and Arduino/PC interval
differences over 75 ms also invalidate the affected windows. An Arduino/PC
elapsed-time difference over one second from the start of GSR capture rejects
the pair. Gaps indicate suspected missing or delayed samples.

The exported `analysis/fused_features_*.csv` includes absolute window bounds,
sample counts, the existing Xbox features, and mean raw GSR. Xbox features
use their observed sample span and GSR means weight each in-window sample
equally. Source files are opened read-only.

## Windows experiment controller

Launch from the repository root on the same Windows PC used for capture.

```powershell
python -m pip install pyserial
python experiment_controller.py
```

Enter a pseudonymous participant ID, such as `P001`. Session files go under
`data/participants/P001/`. Use the same participant ID for the baseline and
task. The app starts and stops GSR on COM6. It displays readiness after the
Arduino handshake and stable GSR sampling, and stores GSR diagnostics in
`gsr_process.log` in each session folder.

1. Select **Prepare / Stabilize GSR**, inspect at least 60 seconds of ADC trend,
   and choose **Begin Baseline** when ready. An unstable-signal override is recorded.
   Once the separate baseline CSV is recording, the operator manually
   starts `python xbox_controller.py` in a separate terminal and runs the
   standardized, familiar teleoperation task. Xbox capture is coupled to
   robot control, so the app leaves both startup and shutdown to the operator.
2. The baseline target is 120 seconds, excluding preparation. At least 40 seconds
   of clean overlap are still needed for three complete
   30-second windows with a 5-second step. Press **B** to close the Xbox
   capture, then select **Stop & Save Baseline** in the app and choose the
   closed Xbox CSV. Keep its clock sidecar beside it.
3. After the baseline is saved, select **Start Task** and repeat the manual
   Xbox startup for the actual task. Capture at least 30 seconds of clean
   overlap. Press **B**, select **Stop & Analyze Task**, and choose the Xbox
   CSV. **View Results** opens the latest result file.

The app archives the selected Xbox CSV and clock sidecar without altering the
originals. Each session includes the GSR CSV and its sidecar. The app uses
the existing shared-clock and coverage checks to produce `fused_features.csv`.
Baseline sessions save `baseline_profile.json`. Task sessions save
`task_comparison.csv` and a snapshot of the baseline used.

The baseline uses valid overlapping windows from the familiar task for joystick statistics. It
stores each feature's count, arithmetic mean, median, population standard
deviation, median absolute deviation (MAD), and interquartile range. Task
results include the difference from the baseline mean, the difference divided
by the population standard deviation, and a robust deviation from the median
divided by `1.4826 × MAD`. Normalized fields are blank when the baseline has
fewer than three valid values for that feature or the relevant scale is zero.
GSR comparisons in current reports use the whole raw-baseline summary and explicitly
name the reference. Overlapping windows are descriptive, dependent observations.
GSR values remain raw ADC counts; experimental candidate labels are not validated
physiological arousal or workload classifications.

During a main task, wait for **GSR is recording**, click **Copy Task Xbox
Command**, and paste the command into the terminal where you normally run
LeRobot. The command adds `--live-output-dir` to share the Xbox CSV in this
task's folder. The baseline workflow still uses the usual Xbox command.
Keep the live output on the local disk. The app reads complete rows from the
two CSVs in a background thread. Capture flushes periodically, so the display
can lag the latest sample briefly.

Each live panel uses its own first sample on the absolute PC clock to anchor
30-second windows at five-second steps. The Xbox panel checks both clock
sidecars before showing comparisons. The panels show their window bounds
and sample coverage separately. A gap invalidates only the windows that cross
it, and a stream that stops publishing clears its comparison after two
seconds. Offline fusion still uses common overlapping windows, so its
window boundaries can differ from the live panels. The calculations agree
when the samples and bounds are the same.

For a hardware check, use a saved baseline, start a task, and record for at
least 40 seconds after manually starting Xbox. Confirm both panels show
comparisons and then advance by five seconds. Press **B** in the Xbox
terminal, then select **Stop & Analyze Task** and choose the CSV from
`xbox_live/`. The live tables contain feature values and descriptive
baseline deviations. They do not estimate physiological arousal.

### Replay a saved session

Run `python experiment_controller.py` from the repository root. From the idle
screen, click **Replay Session**. Select a saved baseline JSON and the GSR and
Xbox CSVs from the same concurrent recording. Clock sidecars are loaded next
to the CSVs by default. Use the two optional clock fields when the corresponding
`.clock.json` files are stored elsewhere. Replay requires verified matching
clock sidecars and overlapping recordings. Playback reads the files without
opening any device or starting either logger.

Click **Start**. Replay runs at the original pace, starting at the earliest PC
timestamp and preserving the delay before the second recording begins.
**Pause** freezes the virtual clock, **Resume** continues from that position,
and **Stop** resets playback so you can start again. After the first complete
30-second window, the two panels show feature values and baseline deviations
at five-second steps. Watch the progress bar and original PC window bounds to
verify playback.

Replay uses the later of the two first timestamps as the window origin, like
offline fusion. At identical bounds, valid per-stream features and deviations
use the same samples and formulas as offline analysis, with rounding in the
display. A panel can still report a valid window when the other stream has a
gap or has already ended. Offline fusion exports only windows valid in both.
Replay retains each panel's last evaluated window at end of file. Live capture
anchors each panel to its own first sample, so its window bounds can differ.

Run the hardware-free playback tests with
`python -B -m unittest -v test_replay_session test_live_features`.

### GSR diagnostics for P001

Use the standardized teleoperation baseline CSV as the reference. Run from
the repository root in PowerShell.

```powershell
$baseline = "data/participants/P001/baseline_20261106_202110_344575/gsr_20261106_202113_456559.csv"
$task = "data/participants/P001/task_20261106_202743_478838/gsr_20261106_202746_617227.csv"
python gsr_diagnostics.py $task --baseline $baseline
python -m pip install matplotlib
python gsr_diagnostics.py $task --baseline $baseline --plot
python -B -m unittest -v test_gsr_diagnostics test_gsr_features
```

The command prints diagnostics for both recordings and writes a separate CSV
in `analysis/`. With `--plot` it also saves one PNG per recording, showing raw
samples, existing 30-second means at their window midpoints, the baseline
reference, shaded suspect intervals, and a recording-wide linear fit.

- The reference is the arithmetic mean across the valid raw samples in the
  baseline GSR CSV, consistent with the GSR-only baseline option in
  `gsr_features.py`. The experiment profile uses the mean of fused window
  means and can give a different reference. The diagnostic delta is the
  window mean minus the raw recording reference, in ADC counts.
- Trend is an ordinary least-squares slope on actual PC elapsed time, in
  counts per second. Variability is the population standard deviation of
  the observed counts. The whole-recording slope describes possible drift.
  A slope can also reflect changes during the task.
- Coverage is the percentage of the usable first-to-last PC time span bridged
  by nonsuspect intervals. Suspect intervals include gaps over 225 ms on either
  clock, non-increasing Arduino timestamps, interval disagreement over 75 ms,
  and identifiable invalid ADC rows between valid samples. Median cadence
  is the reciprocal of the median PC intersample interval. Coverage is a
  timing diagnostic and does not verify electrode contact.
- Malformed data rows are counted and excluded from feature calculations.
  Invalid timestamps that cannot be placed on the time axis and cumulative
  clock disagreement over 1 second flag the recording's windows. Counts at
  either ADC rail (0 or 1023) remain visible and flag possible clipping.
  The logger can discard invalid input before CSV output, so CSV diagnostics
  count only invalid rows that appear in the file. Treat flagged windows as
  descriptive and inspect the samples and baseline quality before using them.

The [Seeed Grove sensor documentation](https://wiki.seeedstudio.com/Grove-GSR_Sensor/)
describes an analog voltage output from resistance sensing. The nominal 8 Hz
recording can show changes over several seconds, but these files lack a
documented calibration and a validated way to distinguish phasic responses
from grip changes, electrode motion, and electronics artifacts. Response
counts and amplitudes are therefore withheld. Established electrodermal
measures include skin conductance level and skin conductance response
amplitude in microsiemens, as described in the [SPR publication
recommendations](https://doi.org/10.1111/j.1469-8986.2012.01384.x).
The diagnostic mean, signed delta, slope, and variability describe raw ADC
readings. The sign indicates the direction of count change and carries no
established physiological interpretation for this setup.

### Legacy conservative GSR interpretation in replay

Run `python experiment_controller.py`, open **Replay Session**, and choose
the participant baseline profile and concurrent GSR and Xbox CSVs as usual.
For P001, use `baseline_used.json` and the GSR CSV in
`data/participants/P001/task_20261106_202743_478838/`, plus the CSV in its
`xbox/` directory. Replay locates the raw GSR baseline in the profile's
baseline session. Keep that session directory with the profile when moving
the recordings. Missing baseline diagnostics produce uncertainty.

Choose **Conservative** to inspect the legacy conservative mode; the current
Experimental heuristic preset instead uses the raw-ADC Method A rules above.
The GSR interpretation panel displays the current mean in ADC counts, the
saved profile mean, the signed difference, the normalized deviation, and
the evidence behind its state. Each replay writes a separate
`analysis/*_interpretation.jsonl` audit with window bounds, measurements,
baseline and signal diagnostics, rule settings, and reasons. The existing
GSR and joystick replay comparisons remain available in their own panels.

An optional JSON file can supply these experimental settings. The following
is a disabled configuration, equivalent to leaving the field blank.

```json
{
  "direction": "unknown",
  "direction_evidence": "",
  "baseline_band_abs_z": null,
  "candidate_abs_z": null,
  "max_baseline_abs_drift_raw_per_s": null,
  "min_coverage_percent": null,
  "consecutive_windows": 1
}
```

Use `higher_counts` or `lower_counts` only after establishing which count
direction corresponds to increased conductance for the actual setup.
`direction_evidence` should identify the calibration record. The software
requires that reference but cannot verify the calibration itself.
Set both z boundaries, a maximum absolute baseline drift, and a minimum
coverage percentage explicitly. The candidate boundary must exceed the
baseline band. The rule uses the ordinary z-score against the saved fused
GSR baseline summary. Robust z is included in the audit for inspection.

Windows inside the band are `baseline_like`. Windows beyond the candidate
boundary can become `higher_arousal_candidate` or `lower_arousal_candidate`
after the configured number of successive valid windows in the same
direction. Missing windows, quality failures, and changes of direction
reset that sequence. The intermediate band is `uncertain`. Coverage uses
the observed usable span divided by the nominal 30 seconds, so inclusive
sample selection can leave a small fraction uncovered at the boundaries.
Successive windows overlap and are statistically dependent.

Before using candidates to interpret participant studies, establish the
response direction and usable range with bench calibration. Quantify drift,
repeatability, and motion or grip artifacts under the actual task setup.
Compare against calibrated electrodermal measurements and independently
defined experimental conditions. Specify the rule before evaluation and
assess errors and the uncertainty rate on held-out sessions. Calibration
establishes the electrical response, while the experimental comparison is
needed to assess whether the candidate labels support an arousal claim.

### Legacy conservative joystick change detection in replay

Run `python experiment_controller.py` and open **Replay Session**. For the
saved P001 task, select `baseline_used.json` and the GSR CSV from
`data/participants/P001/task_20261106_202743_478838/`, then select the Xbox
CSV under that folder's `xbox/` directory. Leave the clock overrides blank
if the sidecars are beside the CSVs. Press **Start** and wait for the first
complete 30-second window. Windows advance every five seconds.

The **Joystick behaviour** panel shows the existing features and baseline
comparisons. The **Joystick experimental interpretation** panel shows the
quality checks, feature-level changes, and candidate state. The joystick
audit in `analysis/*_joystick_interpretation.jsonl` records each window
separately from the GSR audit. Leave **Joystick rules and context** blank to
inspect the default, which reports `uncertain` with no configured rule.

To exercise behavioural changes only, save the following as
`analysis/joystick_change_demo.json` and select it in **Joystick rules and
context**. These values are software demonstration settings with no
physiological validation.

```json
{
  "baseline_band_abs_z": 0.5,
  "change_abs_z": 2.0,
  "consecutive_windows": 2,
  "min_coverage_percent": 98,
  "higher_pattern": {},
  "mapping_evidence": "",
  "task_context": {}
}
```

Feature changes use the saved baseline's ordinary z-score. The audit also
includes the signed raw difference and robust z-score when available.
An unchanged feature within the band reports `baseline_like`. A change
beyond the configured boundary reports `increased` or `decreased` once
the direction persists for the configured number of windows. The space
between the boundaries, a zero baseline standard deviation, a missing
measurement, or a failed coverage check yields `uncertain` for that
feature. Coverage measures the observed sample span relative to 30 seconds.
The replay coverage checks also reject timestamp gaps.

To evaluate an experimental arousal mapping, supply `higher_pattern` as a
mapping from a behavioural family to `increased` or `decreased`, and cite
its justification in `mapping_evidence`. An opposing pattern corresponds to
the lower candidate. Supported families are `movement_variability`,
`reversals`, `input_roughness`, and `idle`. Each contributes at most one
direction. `family_metrics` can select reversal count or reversal rate
(default), and idle seconds or idle percentage (default). When overriding
it, list one existing metric for each of the four families. All six
metrics remain visible in the audit.

The default `conflict_policy`, `require_full_pattern`, requires all mapped
families to agree. `allow_baseline_like` permits neutral families alongside
an agreeing direction. `majority_direction` permits a directional majority
and abstains on ties. An unavailable mapped feature blocks the pattern in
all modes. The same observed pattern must persist across consecutive valid
windows. The windows overlap and do not provide independent confirmations.

Supply known `task_type` or `difficulty` as text in `task_context`.
`mapping_context` can require exact values for either field. A mismatch or
missing required context yields `uncertain`. The audit leaves unknown
context empty. Context changes reset persistence. Candidate states are
experimental interpretations of joystick behaviour. Changes in manipulation
demand and task strategy can also alter these features.

Run the targeted tests with
`python -B -m unittest -v test_joystick_interpretation test_replay_session test_gsr_interpretation test_live_features test_fuse_features`.

### Verify live monitoring during a hardware task

Launch the updated application with `python experiment_controller.py` from
this repository. Select the participant with the saved baseline. Optional
**GSR Rules** and **Joystick Rules** buttons select the same JSON rule formats
used in replay. The default Experimental heuristic settings display candidate outputs with
separate quality and uncertainty information; Conservative remains available.

1. Close Arduino Serial Monitor and click **Start Task**. Wait for stable GSR
   capture. The GSR feature panel counts down toward its first window.
2. Click **Copy Task Xbox Command** and run the command in the terminal with
   the LeRobot environment. Its `--live-output-dir` directs the active Xbox
   CSV to the task's `xbox_live/` directory for automatic discovery. If you
   already launched the usual `python xbox_controller.py` command, use
   **Attach Active Xbox CSV** and choose the file named in that terminal.
   The clock sidecar must be beside it.
3. After about 30 seconds of valid GSR samples, confirm a GSR window appears
   while the task is running, even if Xbox has not started. About 30 seconds
   after Xbox capture starts, its own window appears. Check that each stream's
   displayed window end advances by five seconds. Allow roughly one second
   for file flushing and polling. Scroll the main window to see the two
   experimental interpretation panels.
4. Verify GSR shows the calculated candidate separately from reliability,
   with confirmed evidence and adaptation eligibility set to NO. In Conservative
   mode, missing calibration or mapping should instead explain uncertainty. Inspect the separate
   `live_gsr_interpretation.jsonl` and `live_joystick_interpretation.jsonl`
   files in the task directory for window measurements, rules, source CSV
   paths, and decisions.
5. Press **B** to stop Xbox. If you leave GSR running briefly, the Xbox display
   reports stale samples while GSR continues updating. Then click
   **Stop & Analyze Task**, choose the closed Xbox CSV, and inspect the usual
   offline result.

Both loggers periodically flush their CSV buffers while capturing. Xbox now
does this for the ordinary manual command as well as `--live-output-dir`.
The live reader retains partial rows until a newline arrives and retries
temporary file access failures. It reads and analyzes on a background thread.
Separate panels report waiting, clock verification failures, gaps, or stale
samples. Live windows remain anchored independently to each stream's first
sample. Offline common-window bounds can differ. Their feature calculations
agree when the sample selection and bounds match.

The earlier live monitor only discovered Xbox files in `xbox_live/` and
had no live interpretation callbacks. Launching the ordinary Xbox command
therefore needed a later manual CSV import for offline results. The current
attachment control addresses file discovery, and live callbacks process and
audit each completed window using the same interpretation modules as replay.

### Current experimental presets and legacy compatibility

Live and replay default to **Experimental heuristic**, loading
`config/gsr_experimental.json` and `config/joystick_experimental.json` in
`baseline_comparison` mode. GSR compares the whole raw-baseline mean with a
30-second task mean using ±5 ADC, with local/overall/shape quality checks.
Quality failures keep observed changes visible but mark interpretation unreliable.
Joystick uses feature-specific tolerances `max(2 × baseline feature SD, minimum)`
and two-of-three voting; idle is monitored without voting. See
[DETECTION_COMPARISON.md](DETECTION_COMPARISON.md) and
[GSR_RELIABILITY.md](GSR_RELIABILITY.md) for the explicit experimental assumptions.

Persistence requires three consecutive 5-second updates, including return to
baseline-like. This is temporal consistency only, not physiological confirmation.
Stale/invalid data reset the sequence. Candidate labels, quality, evidence status,
and adaptation eligibility must not be conflated. Each pathway has its own audit.

Configuration scope: `baseline_comparison` and `experimental_heuristic` accept
only the default `family_metrics` and `conflict_policy="majority_direction"`.
Alternative family metrics or conflict policies are rejected, not silently ignored.
An omitted/null conflict policy resolves to majority voting in those modes and to
`require_full_pattern` in `conservative`. Conservative mode supports custom families
and all three documented policies with its own z-score rule configuration; it is
not a drop-in replacement for baseline-comparison feature tolerances.

GSR display/evaluation direction follows the backend configuration: `lower_counts`
maps ADC decreases to HIGH candidates; `higher_counts` reverses that mapping.
Unknown direction cannot produce HIGH/LOW labels. Missing/blank direction evidence
marks comparison interpretations Unreliable/Provisional without hiding ADC changes.
Provided text records an assumption or evidence reference, not verified calibration;
physiological confirmation and adaptation eligibility remain false.

Earlier `experimental_heuristic` z-score modes and conservative custom rules remain
available for historical compatibility. The z fields retained in preset schemas
apply to those older modes; they do not replace Method A's ±5 ADC tolerance or the
current joystick feature-specific tolerances. Mean/median and ±2 comparisons are
offline-only evaluations in [GSR_REFERENCE_EVALUATION.md](GSR_REFERENCE_EVALUATION.md).
No thresholds are automatically selected from their results.

## Optional provisional resistance and conductance conversion

`gsr_conversion.py` reads saved GSR CSVs and exports new derived files under
`analysis/`. The configuration is independent of the interpretation rule
files. This offline command preserves each original raw ADC and timestamp
field in a derived sample CSV. It also exports 30-second windows at five-second
steps and a metadata JSON containing calibration details, declared recording
resolutions, source hashes, the formula, and diagnostic results.

The preliminary check used an Arduino UNO Q, Grove GSR v1.2, a Seeed Base
Shield v2.1 at 3.3 V, and 10-bit ADC output. The user observed unworn electrodes
at 649 counts, worn electrodes at about 495–570, and a return to 649 after
removal. `config/gsr_calibration_provisional.json` records these observations.
The reference C = 649 is provisional. That check has not established Seeed's
potentiometer-minimum calibration condition.

Seeed describes an unworn-electrode procedure that adjusts the potentiometer
to minimize output and records that output as the reference. Repeat and
document the unworn/worn/removed observations, ADC resolution and reference
voltage, supply/shield voltage, sensor identity, potentiometer position, and
the actual logging sketch. Changing those conditions requires a new
compatibility assessment. Conversion uses the published formula in the
10-bit count domain. [Seeed Grove GSR documentation](https://wiki.seeedstudio.com/Grove-GSR_Sensor/)

```text
R_ohms = ((1024 + 2*A) * 10000) / (C - A)
G_microsiemens = 1000000 / R_ohms
```

The logging sketch, `gsr_sensor/gsr_sensor.ino`, now explicitly selects
10-bit output with `analogReadResolution(10)` for an Arduino UNO Q Zephyr
build. It samples A0 every 125 ms. An AVR Uno build retains its native
10-bit scale, since that core has no resolution setter. Other board targets
are rejected at compile time until their acquisition setup is defined.
The installed local core was confirmed as Arduino Q Boards 1.0.0, with
FQBN `arduino:zephyr:unoq`. That core previously defaulted to 10-bit, but
historical CSV counts alone cannot establish which firmware acquired them.
The UNO Q supports selectable ADC resolution and a default 3.3 V ADC
reference. Verify the deployed sketch and core configuration.
[UNO Q ADC documentation](https://docs.arduino.cc/tutorials/uno-q/user-manual/)

Run the following only for files whose acquisition settings you have checked
against the provisional calibration setup.

```powershell
python gsr_conversion.py "data/compatible_task.csv" --calibration "config/gsr_calibration_provisional.json" --recording-adc-bits 10 --baseline "data/compatible_baseline.csv" --baseline-adc-bits 10
python -B -m unittest -v test_gsr_conversion test_gsr_features test_gsr_diagnostics
```

The bit arguments declare acquisition settings that the CSV cannot verify.
Omitting either declaration makes that recording's conversion unavailable.
Unsupported bit depths, missing or invalid calibration settings, out-of-range
counts, and A ≥ C are explicitly rejected or flagged. The implementation
does not scale higher-resolution values into the 10-bit formula. At A = C
the equation is singular. Above C it gives a nonphysical result, so both
estimated values are blank. Raw counts remain available in the derived output.

Every individual sample is converted before arithmetic averaging. Converting
the average ADC value would generally give a different result. A window with
any invalid conversion, identifiable missing sample interval, clock problem,
or ADC-rail reading gets a blank estimated conductance mean and explicit
flags. Diagnostic coverage measures the observed usable time span relative
to the nominal window. The optional baseline reference averages all individual
converted baseline samples, and task differences are window mean minus that
reference, in estimated microsiemens. Invalid baseline rows, suspect timing,
rail readings, or a baseline shorter than 30 seconds suppress the reference.
Existing raw ADC window fields are included alongside the estimates.

Old DEV001 and P001 recordings were collected before these UNO Q calibration
details were established. A later C = 649 reading cannot establish that their
sensor, gain setting, supply voltage, ADC reference, or resolution matched.
Their raw ADC analysis remains available. Any exploratory conversion of old
files needs a documented compatibility justification. The metadata continues
to label all resulting quantities as provisional, including when bit depths
are declared.

Electrodermal activity reflects sympathetic control of sweat-gland activity
and relates to several emotional and cognitive processes. A conductance
change alone cannot identify mental workload or its cause. Tonic skin
conductance level (SCL) describes slower level variation; phasic skin
conductance responses (SCRs) describe transient responses. These exported
window means are exploratory estimated conductance summaries. No tonic/phasic
decomposition or SCR detection is performed. [Critchley (2002)](https://pubmed.ncbi.nlm.nih.gov/11954558/)

The Grove voltage output, adjustable gain, nickel contacts, provisional
reference, roughly 8 Hz sampling, and possible pressure/contact artifacts
limit interpretation. Absolute accuracy and response dynamics require
independent calibration and evaluation for this hardware. The measurement
and calibration recommendations in Boucsein et al. guide that evaluation;
they do not establish validation of this setup or the joystick heuristics.
Raw ADC interpretation continues through its existing rules. Any proposal
to replace its normalization or direction with conductance-based rules
requires a separate decision. [Boucsein et al. (2012)](https://doi.org/10.1111/j.1469-8986.2012.01384.x)

### Acquisition metadata for new GSR sessions

Upload the updated `gsr_sensor/gsr_sensor.ino` to **Arduino UNO Q** using
the installed **Arduino Q Boards** package. The sketch must be uploaded
again for the explicit ADC configuration and metadata report to take effect.
Close Serial Monitor before running the existing logger or experiment app.

```powershell
python gsr_logger.py --port COM6 --baud 9600
python -B -m unittest discover -v
```

START, ACK, DATA, and STOP keep their existing formats. After the matching
ACK, updated firmware also sends the optional session-tagged line
`META,<session-id>,10,125,uno_q,zephyr`. The Python logger consumes this
report separately from samples. New captures get a
`gsr_*.acquisition.json` sidecar alongside the existing CSV and clock
sidecar. It records the reported board, core family, 10-bit count limits,
125 ms sampling interval, session ID, port, and baud. The report originates
from the running sketch, so Python does not infer ADC configuration from
the range of received values.

When the matching firmware report is received, metadata status is
`firmware_reported`. If an older sketch supplies no report, capture still
works and the sidecar explicitly records `unverified` with unknown ADC
settings. Missing sidecars on historical recordings also mean unverified.
No metadata is backfilled onto historical recordings.

The count scale report does not verify the ADC reference voltage, supply
voltage, potentiometer setting, or the provisional C = 649 calibration.
Those remain separate acquisition/calibration checks. The converter still
uses explicit bit-depth declarations for each input file, and its formula
and classification rules have not been changed.

### GSR stabilization before baseline

Baseline collection now begins with **Prepare / Stabilize GSR**, followed by an
explicit **Begin Baseline** action. See [GSR_STABILIZATION.md](GSR_STABILIZATION.md)
for Grove sensor testing, the rolling 60-second drift/SD screen, configurable
experimental limits, preserved warnings, and the unchanged manual Xbox workflow.

### Auditing GSR baseline references

See [GSR_BASELINE_METHODS.md](GSR_BASELINE_METHODS.md) for the corrected report
reference, experimental nonlinear-baseline diagnostics, and offline comparison
of whole-mean, final-segment and trend references. The production GSR method
remains the whole-baseline raw mean; alternatives are not selected automatically.

### GSR quality now affects interpretation reliability

Live and replay now apply the experimental local-drift, first/final segment and
non-monotonicity diagnostics to reliability. ADC observations remain visible;
poor-quality interpretations are explicitly unreliable/provisional and are not
confirmed evidence or adaptation-eligible. See [GSR_RELIABILITY.md](GSR_RELIABILITY.md).

### GSR follow-up investigations and phase metadata

New GUI recordings retain the current process-per-capture workflow and add
`.phase.json` files with original sample bounds, identifiers and clock-verified
baseline/task sample gaps. They do not claim continuous acquisition across the
unrecorded interval. Median/median, threshold sweeps and Xbox-only baselines remain
non-production evaluations. See [GSR_FOLLOWUP_AUDIT.md](GSR_FOLLOWUP_AUDIT.md).
