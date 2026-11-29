# GSR mean/median and tolerance evaluation

This is an offline-only sensitivity evaluation. Production remains **A: raw mean
±5 ADC**. No joystick, UI, acquisition, reliability-gate, classifier, adaptation,
raw-recording or existing-report file was modified for this evaluation.

## Run

```powershell
cd C:\Users\farou\Downloads\adaptive-flow-teleop
python gsr_reference_evaluation.py --participants P009 P004 P008
python -m unittest test_gsr_reference_evaluation -v
python -m unittest discover -q
```

The evaluator creates a new timestamped `analysis/gsr_mean_median_evaluation_*`
folder. `--output-dir` may choose a new folder; an existing one is refused. Task
baseline associations come from each task's `baseline_used.json`. Current quality
checks and ADC comparison code are reused through independent in-memory interpreter
instances. Median is calculated directly from raw baseline samples. The original
configuration files are never changed.

All four configurations use the same 30-second task-window arithmetic means and
actual PC timestamp bounds: A mean/5, B median/5, C mean/2, D median/2. The existing
live audit provides the original GSR grid; if unavailable, complete 30/5-second
windows are built from the first task GSR timestamp. The evaluator runs offline
in chronological order, not at wall-clock replay speed, and needs no hardware.

## Delivered report

The evaluation for P004/P008/P009 is in
`analysis/gsr_mean_median_threshold_review_20261125_final/`:

- `REPORT.md`: per-participant counts, switching, decision-time totals, quality,
  pairwise configuration disagreements, holdout findings, robustness and limitations.
- `task_windows.csv`: 440 rows (110 windows × four configurations), including raw
  baseline mean/median, selected reference, difference, predicted category and quality.
- `baseline_holdout_windows.csv`: 96 rows (24 held-out windows × four configurations),
  with disjoint reference/evaluation sample sets and reference-quality warnings.
- `summary.json`: complete measurements, configuration, quality diagnostics, original
  source/configuration/code hashes and unchanged-source verification.

Counts represent immediate experimental categories, not persistence-confirmed
physiological states. Quality-eligible means only that signal checks passed.
Confirmed evidence and adaptation eligibility remain false for every row.

## Findings

| Participant | Raw mean ADC | Raw median ADC | Full-baseline quality |
|---|---:|---:|---|
| P004 | 600.614072 | 600 | Fails local drift, first/final difference, non-monotonicity |
| P008 | 601.536325 | 600 | Fails local drift |
| P009 | 580.554487 | 581 | Passes configured checks |

On P009, A/B/C/D give HIGH/LOW/neutral counts of 0/12/28, 0/11/29, 0/19/21 and
3/17/20. A/B/C switch once; D twice. Two switches alone do not show excessive
switching. Mean/median differences change only one P009 category at ±5, but change
five categories at ±2. The median shifts this participant's reference upward;
it does not simply reduce candidate output.

P004 remains LOW throughout under all settings, all provisional. P008 produces
23/17/29/27 HIGH candidates under A/B/C/D respectively, all provisional. Differences
across participants demonstrate sensitivity to reference and quality, not accuracy.

Final-30-second holdouts use only earlier baseline samples for their references.
Each participant provides just one such output: P004 LOW in all methods; P008
neutral with ±5 and HIGH with ±2; P009 neutral with all methods. Only P009's training
reference passes current quality checks. One quality-eligible held-out baseline
window is not enough to estimate a false-positive rate.

The chronological half split yields seven overlapping held-out windows per person.
P009 remains neutral in all four configurations. P008 yields no candidates with
±5 and seven HIGH with ±2. P004 yields 6/5/7/7 LOW candidates under A/B/C/D. All
half-split references lack enough complete 30-second segments for current
non-monotonicity checks, and P004/P008 also have local drift. These results remain
provisional. Baselines involved standardized teleoperation, not separately labelled
constant-arousal rest, so none of these counts is a validated physiological
false-positive rate.

P009's raw minimum is 565 ADC, but that does not establish an artifact. Five-percent
symmetric trimming changes its mean by only +0.128 ADC; median differs by +0.446 ADC.
Hypothetical one-sample rail contamination leaves these datasets' medians unchanged
while shifting means by about 0.45–0.64 ADC. This illustrates robustness to isolated
extremes, not proof that median gives better arousal estimates. Such rail readings
would trigger existing quality checks. No original sample was altered.

Time totals assign each output at its nominal window end to at most the following
5 seconds, capped by the next update and recording end. They exclude initial
30-second warm-up and do not count each overlapping window as 30 new seconds.
A final holdout output at the recording end has zero post-output exposure time;
its category still contributes one descriptive window count.

## Recommendation

**Keep A (mean ±5 ADC) as the production pilot default.** B deserves prospective
comparison if a robust reference is needed, but this small unlabeled dataset
provides no accuracy advantage. ±2 yields more candidates, including provisional
within-baseline deviations in P008, without evidence they are useful detections.
P009's neutral holdouts also mean the results do not prove ±2 is universally too
sensitive. Collect longer independent baseline/test recordings, standardized task
conditions and justified independent reference labels before choosing a threshold.
Do not choose a method merely to obtain more HIGH/LOW outputs or more neutral ones.

New code: `gsr_reference_evaluation.py` and `test_gsr_reference_evaluation.py`.
All **157 tests** passed, including seven new evaluator tests. Verification was
hardware-free. Production files and participant inputs remain unchanged.

Development-run reports were also retained without overwriting them:
`analysis/gsr_mean_median_evaluation_20261125_141951_634045/` and
`analysis/gsr_mean_median_threshold_review_20261125/`. Each contains the same four
artifact types (`REPORT.md`, `task_windows.csv`, `baseline_holdout_windows.csv`,
`summary.json`). Use the `_final` folder above for the final evaluated code and
source hashes. No earlier project reports were modified.
