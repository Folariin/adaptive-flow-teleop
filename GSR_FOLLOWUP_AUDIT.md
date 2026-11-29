# Follow-up GSR audit — 2026-11-25

Production decisions remain unchanged: whole-baseline raw mean, 30-second task
means, 5-second stride, ±5 ADC inclusive neutral band, and the existing direction
hypothesis. Reliability/evidence/adaptation safeguards and joystick production
baselines/classification were not changed. No hardware was accessed.

## 1. Implemented continuity fallback and phase metadata

**Decision:** retain the existing separate baseline/task acquisition workflow.
Extending one logger through baseline analysis, task, rest, cancellation and
restarts requires a broader acquisition/controller lifecycle with acknowledged
phase transitions and failure recovery. Silently adding this to the current
process-per-capture state machine risks mixing phases, losing samples or using
the wrong session. This task therefore implements the explicitly permitted
fallback: trustworthy baseline-to-task sample-gap logging.

For future GUI recordings, `gsr_logger.py` writes a separate `.phase.json` beside
each CSV when supplied participant/session metadata. The Experiment Controller
supplies these arguments automatically. It records:

- Participant ID, experiment session and acquisition-session UUID.
- Phase (`stabilization`, `baseline`, `task`; optional standalone `rest` tag).
- Original first/last written PC reception and Arduino acquisition timestamps,
  sample count, finalization time and stop/rollover/error outcome.
- For tasks, the verified first-task-sample minus last-baseline-sample interval,
  source CSVs and acquisition IDs, with explicit warnings about missing data.

The clock sidecars must verify a shared PC clock. Missing/incompatible clocks,
invalid sources, known participant conflicts, or overlapping phases leave the gap
unavailable, never guessed or replaced by zero. Sample gaps are not exact
port-closed durations and include startup/processing/operator delay. No samples
between baseline and task are recorded under this fallback; metadata explicitly
says so. Different acquisition IDs remain separate. No interpolation, fabricated
timestamps or claims of continuous acquisition were added.

Stabilization-to-baseline rollover still keeps one connection and routes the next
sample into the new CSV without duplication or loss. New metadata uses callbacks
only after rows reach the CSV writer; the raw three-column format, serial protocol,
startup discard policy and flush behavior remain unchanged. Actual sample/file bounds are captured at each rollover or close. Auxiliary metadata
disk I/O is deferred until STOP, so it cannot delay sample reads across rollover.
Sidecars are saved after CSV closure on normal stop or an exception. Metadata-write failure is warned
without suppressing STOP or discarding CSV data. A hard process kill/power loss may
leave no phase sidecar; absence must not be treated as evidence of a clean phase.
An I/O-error outcome is not a guarantee that every buffered row reached disk.

Historical verified baseline-last to task-first gaps:

| Participant | Sample gap |
|---|---:|
| P004 | 46.508197 s |
| P008 | 29.678873 s |
| P009 | 30.541934 s |

These describe unobserved intervals, not sensor settling or physiological effects.

## 2. Mean-to-mean versus median-to-median

The new offline evaluator reuses the existing ADC comparisons and quality checks,
with configurable diagnostic estimators only. A uses raw baseline mean and task
window mean; B uses raw baseline median and task window median. Both use ±5 ADC,
identical actual timestamp bounds and identical valid raw sample selections.
Per-window CSVs retain both means and medians. They do not modify production.

Nine compatible tasks across DEV001/P001/P002/P003/P004/P008/P009 were evaluated.
Unassociated GSR-only tasks and empty sessions were listed as skipped rather than
assigned an assumed baseline. Full results for all sessions are in `RESULTS.md`.

| Participant/method | HIGH | LOW | Neutral | Switches | Seconds HIGH / LOW / neutral | Candidate quality-eligible / provisional |
|---|---:|---:|---:|---:|---|---|
| P004 A | 0 | 30 | 0 | 0 | 0 / 146.708 / 0 | 0 / 30 |
| P004 B | 0 | 30 | 0 | 0 | 0 / 146.708 / 0 | 0 / 30 |
| P008 A | 23 | 0 | 17 | 1 | 115 / 0 / 84.609 | 0 / 23 |
| P008 B | 14 | 0 | 26 | 2 | 70 / 0 / 129.609 | 0 / 14 |
| P009 A | 0 | 12 | 28 | 1 | 0 / 56.951 / 140 | 12 / 0 |
| P009 B | 0 | 11 | 29 | 1 | 0 / 51.951 / 145 | 11 / 0 |

A/B disagree on 0, 9 and 1 windows in P004, P008 and P009 respectively. P004/P008
fail baseline-quality checks. P009 passes quality, but neither method supplies
confirmed physiological evidence or adaptation eligibility. Other compatible
records do not establish a general advantage: DEV001's first task changes from
25 HIGH/5 LOW/7 neutral to 24/7/6; its other tasks and P001–P003 retain their
one-sided candidate patterns. Their quality remains provisional.

Decision-time totals assign an output to at most the next 5 seconds, capped by the
next update and recording end, excluding initial warm-up. Thirty-second overlapping
windows are not counted as 30 new independent seconds. Switches are between
contiguous valid categories, not persistence-confirmed evidence.

Synthetic unusual-reading tests show that 12 high nonrail readings among 241 can
raise a window mean while leaving its median unchanged. This demonstrates
mathematical robustness, not that those readings would be artifacts: medians can
also suppress genuine short-lived changes. P009's raw baseline mean/median are
580.554487/581 ADC; P008's are 601.536325/600; P004's are 600.614072/600.
Without independent labels there is no evidence that fewer or more candidates are
more accurate. **Keep mean-to-mean production unchanged.**

## 3. Median/median baseline candidate rates, thresholds 1–10

Two disjoint chronological protocols were used: first portion references the final
30 seconds (one evaluation window), and first half references complete windows in
the second half (seven overlapping windows for P004/P008/P009). Reference samples
never belong to their evaluation windows. Full baseline quality and reference-only
quality are reported separately; the shorter half-reference cannot pass all
non-monotonicity checks. No separate labelled resting recordings were identified.
These were standardized teleoperation baselines, so **these are descriptive
baseline-deviation rates, not validated resting false-positive rates**.

Final-30-second holdout, N=1 per participant:

| Participant | Thresholds ADC | HIGH % | LOW % | Neutral % | Combined candidate % | Reference quality |
|---|---|---:|---:|---:|---:|---|
| P004 | 1–6 | 0 | 100 | 0 | 100 | FAIL |
| P004 | 7–10 | 0 | 0 | 100 | 0 | FAIL |
| P008 | 1–2 | 100 | 0 | 0 | 100 | FAIL |
| P008 | 3–10 | 0 | 0 | 100 | 0 | FAIL |
| P009 | 1–10 | 0 | 0 | 100 | 0 | PASS |

Half-split holdout, N=7 per participant; every reference fails full shape assessment:

| Threshold ADC | P004 HIGH/LOW/neutral | P008 HIGH/LOW/neutral | P009 HIGH/LOW/neutral |
|---:|---|---|---|
| 1 | 0/7/0 | 7/0/0 | 0/0/7 |
| 2 | 0/7/0 | 7/0/0 | 0/0/7 |
| 3 | 0/7/0 | 7/0/0 | 0/0/7 |
| 4 | 0/6/1 | 4/0/3 | 0/0/7 |
| 5 | 0/5/2 | 0/0/7 | 0/0/7 |
| 6 | 0/4/3 | 0/0/7 | 0/0/7 |
| 7 | 0/1/6 | 0/0/7 | 0/0/7 |
| 8 | 0/0/7 | 0/0/7 | 0/0/7 |
| 9 | 0/0/7 | 0/0/7 | 0/0/7 |
| 10 | 0/0/7 | 0/0/7 | 0/0/7 |

The CSV provides HIGH/LOW/neutral counts and percentages, combined percentage,
missing-window counts, participant, baseline, split, quality flags and warnings
for all seven compatible baselines at all ten thresholds. P009's zero observed
candidates cannot establish a low physiological false-positive rate from one
quality-eligible window. No threshold was chosen to achieve preferred labels.

## 4. Xbox-only baseline investigation

Xbox features can mathematically be calculated without GSR, using the same
30/5-second windows and existing Xbox gap/coverage rules. A synthetic GSR-gap test
confirms usable Xbox windows can be excluded solely by fusion in principle.
The actual recordings gave a different result:

| Baseline | Production fused | Xbox-only full record | Xbox-only within recorded baseline phase |
|---|---:|---:|---:|
| DEV001 | 13 | 13 | 13 |
| P001 | 15 | 15 | 15 |
| P002 | 21 | 21 | 21 |
| P003 | 30 | 30 | 30 |
| P004 | 6 | 8 | 6 |
| P008 | 16 | 17 | 16 |
| P009 | 15 | 16 | 15 |

Every apparent extra window here ends outside the GSR-recorded baseline phase.
There are **zero recovered in-phase windows** across these baselines. Recording
continues manually on Xbox, so these extra samples cannot automatically be assumed
to belong to the intended standardized baseline task. Clock compatibility was
verified before using GSR timestamps as phase boundaries.

Unrestricted full-file alternatives change statistics and task outputs:

- P004 movement variability mean 0.065186 → 0.101462; roughness 0.045398 → 0.102642;
  reversal-rate mean 21.809130 → 37.214428. Six of 24 temporal task outputs change.
- P008 movement variability 0.305086 → 0.301583; roughness 0.376507 → 0.372664;
  reversal rate 23.977054 → 22.721902. Two of 34 temporal outputs change.
- P009 movement variability 0.580889 → 0.573591; roughness 0.936541 → 0.909749;
  reversal rate 99.987633 → 96.577230. Four of 36 temporal outputs change.

In-phase alternatives reproduce existing statistics within floating-point precision
and change zero task outputs. All features, sample counts, means, SDs and task
sensitivity outputs are exported. No production profiles or joystick thresholds
were altered. Future independent-stream calibration is reasonable only with
explicit researcher-defined phase bounds and separate quality/coverage checks;
these records do not justify simply adding all trailing Xbox windows now.

## 5. P009 Xbox sampling gap

Confirmed from original CSV rows **584–585**:

- PC interval **10915.861053 → 10915.9827531 s**.
- Duration **0.1217001 s (121.7001 ms)**.
- Nominal target from existing 30 FPS controller: **33.3333 ms**.
- Observed recording-wide median interval: **47.49275 ms** (about 21 Hz).
- Existing exclusion threshold: **90 ms**; no threshold changed.
- Six common windows starting at PC 10888.6930188, 10893.6930188, 10898.6930188,
  10903.6930188, 10908.6930188 and 10913.6930188 cross that interval and were excluded.
  Thirty remain from 36 possible common windows.
- Xbox/GSR clock metadata verifies a common clock; origin estimates differ by
  **0.00770998 s**. Nearby GSR reception intervals remain roughly 128–130 ms.

The CSV timestamps are loop-start timestamps, and the source performs robot I/O,
file writes/flushes and scheduling between iterations. A delayed Xbox/control-loop
iteration is consistent with the observed interval; the precise cause is
**undetermined**. Only `gsr_process.log` is available, with normal Arduino startup/
shutdown messages, not per-iteration Xbox/robot timing. The packet number is not
logged. The evidence cannot identify a robot-serial stall, disk flush, scheduler
pause, controller-packet loss or other specific cause. It does not indicate an
Arduino clock synchronization problem. No data were repaired or filled in.

## 6. Files, tests and reproduction

Implemented/extended code:

- `gsr_phase_metadata.py`: additive metadata and verified gap calculation.
- `gsr_logger.py`: optional sample observers/phase metadata; raw format unchanged.
- `experiment_controller.py`: supplies participant/session/phase/baseline source.
- `gsr_reference_evaluation.py`: offline-only estimator/configuration parameters;
  existing mean-based defaults remain unchanged.
- `gsr_followup_analysis.py`: reproducible offline investigations; new output folder
  required, previous reports never overwritten.
- `test_gsr_followup.py`: nine regressions, including metadata stop/disconnect,
  handover sample accounting, missing/incompatible clocks, raw data preservation,
  median/mean divergence, inclusive sweep boundaries, Xbox-only recovery and GUI
  argument propagation without robot launch.

Authoritative outputs:
`analysis/gsr_followup_20261125_150002_803151/evaluation_verified/`:

- `RESULTS.md` and `followup_results.json`.
- `mean_vs_median_windows.csv`.
- `baseline_threshold_rates.csv` and `baseline_threshold_windows.csv`.
- `xbox_baseline_statistics.csv` and `xbox_task_sensitivity.csv`.

Pre-edit source copies and hashes are retained in the parent folder. Earlier
working runs were retained separately. **178 complete-suite tests passed**;
nine compatible saved replays also matched **301 valid fused windows** for GSR
means and all joystick features. All GSR predictions remained adaptation-ineligible.
**327 existing recording/report files remained unchanged**. Classification and
joystick decision modules, baseline-generation code, firmware, robot code and
configuration files are unchanged. Hardware timing and physical behavior were not
validated in this task.

```powershell
cd C:\Users\farou\Downloads\adaptive-flow-teleop
python experiment_controller.py
# New GUI captures generate phase sidecars after STOP.
python gsr_followup_analysis.py
# Optional: --output-dir analysis/a_new_followup_folder
python -m unittest test_gsr_followup -v
python -m unittest discover -q
```

For a Grove hardware check, follow the existing Prepare → Begin Baseline → Stop &
Save → Start Task → Stop & Analyze workflow. Inspect each new `.phase.json`, verify
sample counts/bounds against its CSV, and inspect the task's `baseline_to_task_gap`.
Keep clock/acquisition sidecars alongside CSVs. Test orderly stop and a deliberate
sensor-only disconnect in the normal controlled setup before relying on metadata;
no robot needs to move to test the GSR logger/metadata itself.

A standalone manual rest recording can be explicitly tagged, without any claim
of shared baseline/task continuity:

```powershell
python gsr_logger.py --participant-id TEST --experiment-session rest_check --phase rest
```

## 7. Recommendations

Keep production mean/mean ±5 ADC and current quality/evidence safeguards. Collect
longer independent reference/test recordings and justified labels before choosing
median/median or a threshold. Do not treat reduced candidate counts as validation.
Keep the explicit gap-logging fallback for now. If full baseline/task/rest continuity
is later required, implement a separately designed acquisition lifecycle with
acknowledged phase routing, durable metadata and tested cancellation/restart—not
an implicit extension of the current GUI subprocess. Investigate Xbox loop latency
using timing instrumentation only in an explicitly planned future change; do not
alter motion/control behavior in this investigation.
