# GSR stabilization before baseline collection

Launch in PowerShell:

```powershell
cd C:\Users\farou\Downloads\adaptive-flow-teleop
python experiment_controller.py
```

1. Connect the Grove GSR sensor through the Arduino on the existing COM6/9600
   setup. Close Arduino Serial Monitor and any other logger using the port. No
   firmware change is needed for this workflow if START/ACK/DATA is already working.
2. Enter the pseudonymous participant ID. Leave baseline duration at 120 seconds
   initially. Before capture, configure the **Experimental |drift| limit (ADC/s)**
   if needed; the default is 0.1 ADC/s. This affects only the new stability screen,
   not the existing interpretation rules. It is an engineering setting, not a
   scientifically validated physiological threshold.
3. Click **Prepare / Stabilize GSR**. This opens only the GSR logger. It does not
   start Xbox or command the robot. Keep sensor placement and the intended baseline
   conditions consistent. Do not start the standardized baseline task yet.
4. Watch the latest raw ADC, auto-scaled rolling trace, fitted 60-second drift,
   population SD, and status. The first 60 seconds show **insufficient_data**.
   Subsequently **stable** means the rolling drift and timing/coverage checks pass;
   **unstable** means at least one check fails. Wait longer if drift remains large.
   The screen updates approximately twice per second, allowing for CSV flushing.
5. Click **Begin Baseline** once readings appear reasonably stable. Beginning with
   unstable or insufficient-history data requires explicit confirmation. Stale or
   missing current samples block beginning. A confirmed override and its warnings
   remain saved. Passing this screen does not establish a valid arousal baseline.
6. Once the app reports baseline recording, follow the existing manual Xbox
   workflow and standardized familiar teleoperation task. Start Xbox manually;
   this application never enables robot control. The 120-second baseline timer
   starts when the separate baseline CSV becomes visible, not during stabilization.
   Delayed Xbox startup can reduce valid overlap; the existing minimum fused-window
   requirement still applies.
7. Stop Xbox using its existing B control. Use **Stop & Save Baseline**, or allow
   the baseline timer to stop GSR, and select the closed Xbox CSV as before.
   Review quality warnings and the saved baseline diagnostics before starting a task.
   **Stop & Save Baseline** during preparation simply ends stabilization without
   creating a baseline or requesting Xbox data.

For a GSR-only check of the new panel, perform steps 1–4 and then stop. No Xbox or
robot is required to test stabilization. Saving the complete experiment baseline
still uses the existing paired Xbox workflow; this change does not introduce a
controller-only robot-control mode.

## Calculations and limitations

The rolling period is based on actual `pc_perf_counter_s` timestamps, using samples
within the latest 60 seconds. A boundary-spanning interval is checked for missing
coverage. Drift is the ordinary least-squares slope of raw ADC versus elapsed PC
seconds (ADC/s); SD is the population SD of raw sample values (ADC). Neither is
converted into physiological units. SD is displayed, not assigned an arbitrary
physiological cutoff. The trace auto-scales its ADC range and labels that range.

A full rolling history is required for **stable**. The default screen additionally
requires at least 98% interval-based coverage, no detected timestamp gaps or clock
interval disagreement, no ADC rails (0/1023), and |drift| <= the configured limit.
Stale reception timestamps, missing rows, invalid samples, non-increasing timestamps,
and acquisition/PC clock disagreement prevent a stable result. Existing timestamp
and buffering protections remain active. This is a practical diagnostic screen:
flat signals, electrode contact problems, nonlinear drift, and other artifacts
can still require researcher inspection even if the drift check passes.

Signal analysis and CSV reading run in a worker thread. Tkinter receives queued
snapshots and draws the plot on its main thread. Partial CSV rows are held until
complete. Preparation and baseline use one serial connection, one START session,
and a file handover at the next received sample. There is no port reopen, Arduino
reset, timestamp rewriting, or overlap of samples between the two files.

## Files

Within the participant's new `baseline_<timestamp>/` directory:

- `stabilization/gsr_<timestamp>.csv`: preparation samples only, with the existing
  clock and acquisition sidecars.
- `gsr_<timestamp>.csv`: baseline samples only, with the unchanged three-column
  schema `pc_perf_counter_s,arduino_millis,gsr_raw` and matching sidecars.
- `baseline_settings.json`: requested duration, chosen stability settings, the
  latest pre-baseline diagnostics, request timestamp, and any researcher override.
- `baseline_profile.json`: existing feature summaries and raw GSR statistics,
  actual full-baseline drift/quality, stabilization snapshot, and quality warnings.
- `baseline_gsr_quality.json`: full-baseline GSR diagnostics, warnings, and the
  pre-baseline stabilization snapshot, alongside the profile for inspection.

Preparation samples are never included in baseline mean, SD, drift, or fused
windows. Baseline quality is reassessed from the actual baseline recording; a
stable preparation period cannot erase later drift or timing warnings. A failed
or cancelled session retains its captured files. Historical recordings/profiles
are not changed. Older profiles remain loadable. Main-task acquisition, GSR and
joystick interpretation rules, replay and adaptation behavior are unchanged.

## Verification

```powershell
python -m unittest test_gsr_stabilization -v
python -m unittest discover -q
```

Tests use synthetic timestamps and mock serial/GUI inputs. They cover 60-second
history, signed drift, configurable/inclusive limits, SD, rolling history expiry,
missing intervals, stale samples, rails, clock mismatch, partial CSV rows,
continuous-connection handover, unchanged sample timestamps/schema, sidecars,
START/STOP lifecycle, timer boundaries, override persistence, profile round trips,
and UI confirmation/control states. No physical hardware is accessed by these
checks. Real sensor settling time and reproducibility must be checked separately;
waiting for a stable screen does not establish physiological validity or guarantee
that a subsequent task has no systematic ADC offset.
