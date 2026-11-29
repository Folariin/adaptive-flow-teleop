# Focused independent-review fixes — 2026-11-29

Scope is limited to three reported issues. Production Method A mean/mean,
30-second/5-second windows, ±5 ADC, sensor-direction hypothesis, current joystick
thresholds, persistence and adaptation restrictions are unchanged. No hardware,
parallel agents, commits or pushes were used.

## Reproduction

`test_review_regressions.py` was added before production edits. The original code
failed direction, ignored-configuration and empty-evidence regressions. The initial
nine methods produced 14 failures including subtests. The original output and
five source snapshots are in
`analysis/focused_review_20261129_161757_667748/reproduction.txt` and `before_*.py`.
A further regression reproduced a historical cached quality-eligible display with
missing evidence; formatting now rejects that cached reliability as well.

## Exact corrections

| File | Change |
|---|---|
| `joystick_interpretation.py` | Fixed-vote `baseline_comparison` and `experimental_heuristic` explicitly reject nondefault `family_metrics` and conflict policies other than `majority_direction`. No voting math changed. Omitted/null policy resolves to the historical effective majority behavior in those modes; conservative defaults to full-pattern policy as before. |
| `gsr_interpretation.py` | Added the shared `candidate_from_adc_change` mapping and missing-evidence reason. It maps the immediate observation using configured direction, independently of quality or temporal persistence. |
| `baseline_detection.py` | GSR uses that shared mapping and records `observed_candidate_state`. Empty/whitespace evidence downgrades reliability and adds a specific warning. Presence and verification are separate flags; verification remains false. Raw ADC changes, signal-only baseline quality and persistent candidate rules remain separate. Joystick vote implementation untouched. |
| `gsr_display.py` | Uses configured direction through the shared backend helper, including old records without the new candidate field. Unknown direction abstains from HIGH/LOW; neutral observations remain baseline-like. Missing evidence cannot inherit a cached reliable label from old records. |
| `gsr_reference_evaluation.py` | Labels the backend's immediate candidate instead of hardcoding ADC-to-HIGH/LOW direction. Diagnostic rows include immediate candidate and configured direction; estimators and thresholds unchanged. |
| `README.md` | Documents configuration scope, rejection behavior, mode-specific defaults and evidence limitations. |
| `test_review_regressions.py` | Eleven targeted tests for all reported issues, parser errors, supported conservative options, unknown direction, missing evidence and default behavior. |

### Configuration compatibility

The shipped joystick preset already uses default families and majority voting, so
it is unaffected. Those fixed-vote modes use movement variability, reversal rate
and roughness; idle does not vote. Supporting count/idle alternatives or different
conflict algorithms would redefine the experimental voting rule. The minimal fix
is to reject such configurations rather than silently reinterpret them. Legacy
conservative mode still implements family selection and its three documented
conflict policies, with its own z-score configuration. A custom fast-mode JSON
which previously specified an ignored option now produces an actionable error.
Live initialization reports the rejected configuration instead of silently using
it; replay configuration loading rejects it. No production preset was edited.

### Direction and reliability outputs

| Situation | Corrected behavior |
|---|---|
| Current `lower_counts`, delta > +5 | LOW candidate, unchanged. |
| Current `lower_counts`, delta < −5 | HIGH candidate, unchanged. |
| `higher_counts`, delta > +5 | HIGH candidate, matching backend; previously display/evaluation incorrectly said LOW. |
| `higher_counts`, delta < −5 | LOW candidate, matching backend; previously display/evaluation incorrectly said HIGH. |
| Unknown direction, nonneutral ADC change | Raw increase/decrease remains; no guessed HIGH/LOW prediction. |
| Neutral ADC change | Baseline-like independently of direction. |
| Missing/whitespace direction evidence | Unreliable/Provisional with missing-evidence reason; calculated observations/candidates remain visible under a configured direction. |
| Nonempty unverified hypothesis text | Presence is recorded but not treated as verified calibration. Signal-quality eligibility can remain unchanged; physiological confirmation and adaptation eligibility remain false. |

`baseline_quality_passed` describes signal checks, not calibration. Missing-evidence
warnings therefore downgrade interpretation reliability without pretending the
baseline waveform failed its signal checks. `observed_candidate_state` is immediate;
`state`/`persistence` remain temporal outputs and may intentionally lag during a
transition. Neither establishes physiological evidence. The existing unverified
`lower_counts` hypothesis was preserved verbatim.

## Verification

```powershell
python -m unittest test_review_regressions -v
python -m unittest discover -q
```

- Eleven targeted regressions pass.
- Complete suite: **192 tests passed**, no failures.
- A before/after synthetic matrix matched **54 default joystick predictions** across
  both fast modes, including conflicts, neutral and opposite-direction votes.
- On identical saved live bounds, default Method A GSR counts remained unchanged:
  P004 HIGH/LOW/neutral **0/30/0**, P008 **23/0/17**, P009 **0/12/28**.
- Configuration-file hashes are unchanged. No raw recordings or historical reports
  were rewritten. Default verification details are in
  `analysis/focused_review_20261129_161757_667748/default_behavior_verification.json`.
- All tests were hardware-free. No scientific validation or calibration evidence
  was inferred from these software checks.
