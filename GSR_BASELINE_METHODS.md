# GSR baseline reference audit and method comparison

The production `baseline_comparison` GSR interpreter remains on Method A, ±5 ADC,
with its existing direction hypothesis, quality gate and persistence. Alternative
methods are offline diagnostics only. Joystick rules and task adaptation are unchanged.

## Fixed reference mismatch

Raw GSR baseline summaries use the arithmetic mean and population SD of every
valid raw baseline sample. Baseline `metrics.mean_gsr_raw` stores a different
statistic: the equally weighted summary of accepted fused 30-second window means.
Those windows depend on Xbox overlap, rejected gaps, and overlapping sample weights.
It is not generally the whole-recording raw mean.

Previously live/replay interpretation already used `gsr_raw_summary` in current
comparison mode, but the feature table and task report used the fused-window
summary. Current task reports now use the same raw summary, raw SD/MAD normalization,
and explicitly append `gsr_baseline_reference_adc` and
`gsr_baseline_reference_method`. GSR live/replay feature tables use the active
interpreter reference. Legacy interpreter modes still use their original references.
Joystick normalization is unchanged. Old recordings, baseline profiles, reports
and audits are not rewritten.

Old profiles lacking a raw summary are reconstructed from the associated baseline
CSV for current live/replay/session reporting. Missing raw references remain
unavailable rather than being silently treated as an ADC-comparison baseline.
Direct legacy in-memory feature-summary callers retain their legacy behavior.

## Diagnostic CLI

```powershell
cd C:\Users\farou\Downloads\adaptive-flow-teleop
python gsr_baseline_comparison.py --baseline data/participants/P004/baseline_20261125_123824_675573/gsr_20261125_124118_342655.csv --task data/participants/P004/task_20261125_124402_078922/gsr_20261125_124405_189340.csv --profile data/participants/P004/baseline_20261125_123824_675573/baseline_profile.json --window-bounds data/participants/P004/task_20261125_124402_078922/live_gsr_interpretation.jsonl
```

This creates a fresh timestamped folder under `analysis/` containing `windows.csv`
and `summary.json`. `--output-dir` selects a new folder and refuses an existing one.
`--window-bounds` accepts a live/replay audit JSONL or fused-window CSV; choose
identical bounds when comparing methods. Without it, complete 30-second windows
advance every 5 seconds from the first task GSR sample. No Xbox or hardware access
is required. `--profile` audits saved versus reconstructed references.

Every row reports ADC mean, sample count, absolute PC bounds, each reference/delta/
ADC change state, baseline and task quality warnings, extrapolation horizon and
trend reliability. Input SHA-256 hashes and configuration are saved. Invalid or
missing task coverage withholds classifications. No samples or timestamps are
invented. Missing/incompatible cross-session clock sidecars disable Method C;
A/B level comparisons can still be inspected.

Methods:

- A: mean of all valid baseline samples.
- B: mean of the final 30 seconds ending at the last valid baseline PC timestamp.
- C: linear least-squares fit on baseline PC timestamps, evaluated at each task
  sample timestamp and averaged. This equals evaluation at the mean actual sample
  timestamp, not necessarily the geometric window midpoint. Baseline and task
  clocks must be verified; they are never independently reset to zero for fitting.

All three use inclusive neutral bounds [-5,+5] ADC by default. Counts in comparison
reports are raw ADC-change categories, without temporal persistence or physiological
arousal claims. Method C values remain visible for sensitivity analysis even when
flagged unreliable. Its fitted slope is not assumed to persist into a task.

## Experimental quality settings

`config/gsr_baseline_diagnostics.json` configures overall slope (0.1 ADC/s),
30-second segment slopes (0.1 ADC/s), first/final segment difference (5 ADC),
non-monotonic turning amplitude (2 ADC), and extrapolation horizon (60 s).
Use `--settings path/to/config.json` for a diagnostic run. These are engineering
screens, not validated physiological boundaries. Changing them does not change
production classification tolerances or its rule preset.

The non-monotonic proxy measures a drop followed by recovery (or rise followed by
fall) in complete consecutive segment means, requiring changes on both sides of
an interior turning point. The smaller side determines its amplitude. It can miss
changes within a segment and should accompany trace inspection. Segment bins are
[start,end); first/final reference segments include their endpoints. Incomplete
trailing bins are not treated as complete segment slopes.

New baseline profiles and `baseline_gsr_quality.json` additionally save shape
diagnostics and warnings. These reveal a global slope that hides local trends;
they do not automatically change the production interpreter's gating or select a
reference method. Existing baseline profiles are left untouched; use this CLI to
inspect them retrospectively.

## P004 artifacts and conclusions

See `analysis/P004_baseline_methods_live_bounds/REPORT.md` for the full audit,
per-window table, quality findings and recommendation. Companion folders contain
results on actual replay bounds and saved fused-report bounds. A fresh production
replay and a corrected **copy** of the saved task comparison are also included.
Counts differ between grids because existing live GSR, replay overlap and fused
coverage policies have different bounds; each method is compared fairly within
its specified grid.

P004 is not a clean stationary baseline. Keep A as the transparent default while
improving prospective stability checks. B is worth pre-specified evaluation only
when its final segment is independently stable and timing/task conditions match;
its neutral labels are not evidence of accuracy. C is especially weak here because
a non-monotonic baseline is extrapolated well beyond observed data. None validates
higher/lower physiological arousal or separates sensor drift from physiological
changes.

```powershell
python -m unittest test_gsr_baseline_comparison -v
python -m unittest discover -q
```

## Reliability integration update

These shape diagnostics now also affect live/replay **reliability**, while the
Method A reference, ±5 ADC rule and temporal candidate persistence remain unchanged.
See [GSR_RELIABILITY.md](GSR_RELIABILITY.md) for the evidence/eligibility contract,
P004 verification, and startup behavior for missing or invalid quality diagnostics.
