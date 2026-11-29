# Experimental GSR interpretation reliability

Current Method A remains the arithmetic mean of valid raw baseline samples, with
inclusive neutral bounds [-5,+5] ADC and the existing persistence configuration.
The joystick classifier and adaptation logic have not changed.

## What was missing and what changed

The new shape diagnostics previously appeared in baseline/method comparison
reports but were not passed into the GSR interpreter. Live and replay checked
overall slope, coverage and basic quality only. P004 could therefore pass that
limited baseline check despite its decline-then-rise.

Live and replay now use the same `baseline_gsr_shape` loader. At initialization it
re-reads the original raw baseline CSV and recomputes local slopes, first/final
segment mean differences and non-monotonicity using the current experimental
`config/gsr_baseline_diagnostics.json`. Historical cached pass/fail flags are not
accepted as proof of current quality; old profiles without saved shape diagnostics
are supported when their raw baseline recording is present. Source files are not
changed.

The loaded shape measurements, warnings and exact threshold settings are included
in every GSR window's `baseline_shape_quality` audit field. These settings are a
session-start snapshot; restart the session/replay after intentionally editing
configuration. No thresholds were changed for this update or tuned to obtain
particular labels.

A failing or unavailable shape check sets `baseline_quality_passed=false` and
`reliability=unreliable_provisional`. Missing raw recordings, unreadable/invalid
configuration and insufficient segments for assessing non-monotonicity also fail
reliability rather than silently assuming stability. Existing baseline timing,
saturation, coverage and overall-drift checks remain in force. Poor current-window
quality likewise gives unreliable status.

Raw/current ADC, baseline reference, delta, `observed_adc_change`, and provisional
candidate estimates remain visible. Quality failures do not rewrite timestamps or
force an observed ADC increase/decrease to neutral. Window/sample failures still
use the existing uncertain-state and persistence-reset behavior.

## Confirmation is not physiological evidence

For current experimental GSR comparison records:

- `state` and `persistence.confirmed` describe temporal consistency of a candidate
  rule output only. They can remain higher/lower candidates with an unreliable
  baseline; neither establishes physiological arousal.
- `temporal_confirmation_only=true` makes that distinction explicit.
- `confirmed_evidence=false` and `adaptation_eligible=false` are explicit
  machine-readable contract fields. They remain false even with a passing baseline
  because the direction mapping and interpretation have not been validated.
- Future consumers must not infer eligibility from the candidate string or from
  persistence alone. No adaptation decision logic or automatic action was added.

The shared Experiment Controller/replay display shows reliability and baseline
quality prominently, specific reasons, measured first/final differences, local
slopes and turning amplitude with their experimental limits. It explicitly says
that temporal persistence is not confirmed evidence and adaptation eligibility is NO.

## P004 check

A new hardware-free replay audit is saved under
`analysis/P004_gsr_reliability_20261125_131256_046853/`.

Its 26 replay windows all retain ADC-increased observations against **600.614072
ADC** with **5 ADC** tolerance. Two windows are pending/uncertain; 24 have temporally
persistent lower candidates. All 26 are now **unreliable_provisional**, all fail
baseline quality, and none are confirmed evidence or adaptation-eligible.

Reasons, with unchanged experimental thresholds:

- First/final 30-second difference: **+7.123932 ADC**, exceeding **5 ADC**.
- Local slopes: **−0.115926, +0.130946, +0.213316, +0.070553 ADC/s**; three exceed
  **±0.1 ADC/s** despite overall slope **+0.089624 ADC/s** passing its limit.
- Non-monotonic segment-mean turning amplitude: **2.795055 ADC**, exceeding **2 ADC**.

Original P004 source-file hashes were checked before and after replay and remained
unchanged. Counts follow the existing replay grid, which differs from independent
live GSR and fused-report window bounds.

## Launch and verify

```powershell
cd C:\Users\farou\Downloads\adaptive-flow-teleop
python experiment_controller.py
```

Close any older running application first. Open Replay Session, select P004's
baseline profile, task GSR CSV and archived Xbox CSV (clock sidecars alongside),
and keep the existing Experimental heuristic presets. After the first window,
look for **unreliable_provisional**, **Baseline quality: FAIL**, and the three
specific shape warnings. ADC observations and candidate persistence remain shown.
No hardware is accessed in replay.

```powershell
python -m unittest test_gsr_reliability -v
python -m unittest discover -q
```

Regression tests cover each independent shape-quality failure, retained increased/
decreased/neutral observations, configurable limits, stable baselines, persistence
versus evidence, missing/invalid diagnostics, explicit adaptation ineligibility,
GUI display text, and identical live/replay assessment of an old-style raw baseline.
The complete suite passed **145 tests**. Hardware behavior was not tested.

## Category-first GSR display

The Method A live/replay display now leads with a bold calculated category:
`HIGH AROUSAL candidate` for delta < -5 ADC, `LOW AROUSAL candidate` for delta > +5
ADC, or `BASELINE-LIKE` for inclusive [-5,+5]. Baseline quality and temporal
persistence do not replace that heading. The currently calculated category can
differ from a previously persistent candidate; both remain separately labelled.

Reliability appears beneath it as **Reliable (signal-quality checks only)** when
the existing quality checks pass, or **Unreliable/Provisional** when checks fail or
are unavailable. Reasons, confirmed-evidence status and adaptation eligibility
are separate lines. The backend reliability enum, quality checks, Method A mean,
±5 threshold, raw records and persistence logic are unchanged. Signal quality
passing does not validate the arousal mapping: confirmed evidence and adaptation
eligibility remain NO. Missing/nonfinite ADC data or baseline, missing sample
coverage, stale/invalid streams and disconnected input display **No valid
prediction** rather than a fabricated category. An audit-write failure marks an
otherwise available prediction unreliable without hiding the calculated category.
Legacy rule-mode displays are preserved.

`gsr_display.py` supplies the shared presentation formatter. Regression tests in
`test_gsr_display.py` cover reliable/unreliable categories, inclusive boundaries,
missing/stale/invalid data, persistence transitions, logging failures and bold
headings in both Tkinter interfaces. All **150 tests** passed; no hardware was
accessed. Restart the application to load the updated display.
