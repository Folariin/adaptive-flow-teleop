"""Configurable experimental comparisons; no validated physiological boundaries."""
import math
from dataclasses import asdict, replace

NOTICE = "Experimental candidate interpretation; mapping and tolerances are not physiologically validated."
VOTING = ("movement_variability", "reversals_per_active_minute", "input_roughness_per_s")


def transition(engine, record, proposed, end, valid):
    state, persistence = engine.transition.update(proposed, end, engine.rules.consecutive_windows, valid)
    record.update(state=state, proposed_state=proposed, persistence=persistence,
                  confirmed_evidence=False, adaptation_eligible=False, temporal_confirmation_only=True,
                  consecutive_candidate_windows=persistence["consecutive_windows"],
                  rules=asdict(engine.rules), experimental_notice=NOTICE)
    if valid and persistence['consecutive_windows'] < engine.rules.consecutive_windows:
        record['reasons'].append(f"{proposed} (pending {persistence['consecutive_windows']}/{engine.rules.consecutive_windows}); confirmed state: {state}.")
    return record


def gsr_window(engine, start, end, current, samples, status):
    # Reuse the existing quality diagnostics and normalization, without invoking its z-rule.
    from gsr_interpretation import Interpreter, quality_flags, candidate_from_adc_change, MISSING_DIRECTION_EVIDENCE
    rules = engine.rules
    record = Interpreter(engine.baseline, engine.baseline_quality,
                         replace(rules, mode='conservative', baseline_band_abs_z=None, candidate_abs_z=None)).evaluate(start, end, current, samples, status)
    delta = record['difference_adc']
    observed = 'uncertain' if delta is None else (
        'adc_decreased' if delta < -rules.adc_tolerance else
        'adc_increased' if delta > rules.adc_tolerance else 'baseline_like')
    baseline_reasons = []
    quality = engine.baseline_quality
    if quality is None:
        baseline_reasons.append('Raw baseline diagnostics unavailable.')
    else:
        baseline_reasons.extend(quality_flags(quality))
        if quality.duration_s < 30 or quality.drift_raw_per_s is None:
            baseline_reasons.append('Baseline too short to assess stability.')
        elif rules.max_baseline_abs_drift_raw_per_s is None or abs(quality.drift_raw_per_s) > rules.max_baseline_abs_drift_raw_per_s:
            baseline_reasons.append('Baseline drift exceeds stability limit or limit is unconfigured.')
        if rules.min_coverage_percent is None or quality.covered_percent is None or quality.covered_percent < rules.min_coverage_percent:
            baseline_reasons.append('Baseline coverage insufficient or unconfigured.')
    shape = engine.baseline_shape
    if shape is None:
        baseline_reasons.append('Baseline local-drift and shape diagnostics unavailable.')
    else:
        baseline_reasons.extend(shape.get('warnings', []))
        if not shape.get('available') or not shape.get('passed'):
            if not shape.get('warnings'):
                baseline_reasons.append('Baseline local-drift and shape quality could not be verified.')
    baseline_reasons = list(dict.fromkeys(baseline_reasons))
    reasons = list(record['quality_flags'])
    if rules.min_coverage_percent is None or record['coverage_percent'] is None or record['coverage_percent'] < rules.min_coverage_percent:
        reasons.append('Window coverage insufficient or unconfigured.')
    if delta is None or not math.isfinite(delta):
        reasons.append('Current value or baseline mean unavailable.')
    observed_candidate = candidate_from_adc_change(observed, rules.direction)
    proposed = observed_candidate
    if observed != 'baseline_like' and rules.direction == 'unknown':
        reasons.append('Sensor-response direction unknown.')
    evidence_warnings = []
    evidence_present = bool(rules.direction_evidence.strip())
    if not evidence_present:
        evidence_warnings.append(MISSING_DIRECTION_EVIDENCE)
    valid = not reasons
    record.update(observed_adc_change=observed, tolerance_adc=rules.adc_tolerance,
                  reliability='unreliable_provisional' if baseline_reasons or reasons or evidence_warnings else 'provisional_unverified_mapping',
                  observed_candidate_state=observed_candidate,
                  direction_evidence_present=evidence_present, direction_evidence_verified=False,
                  interpretation_warnings=evidence_warnings,
                  baseline_shape_quality=shape,
                  quality_warnings=list(dict.fromkeys([*baseline_reasons, *reasons, *evidence_warnings])),
                  confirmed_evidence=False, adaptation_eligible=False,
                  temporal_confirmation_only=True,
                  baseline_quality_passed=not baseline_reasons,
                  baseline_quality_warnings=baseline_reasons,
                  reasons=reasons + ['Unverified hardware-direction hypothesis; not a validated arousal classification.'] + baseline_reasons + evidence_warnings)
    return transition(engine, record, proposed if valid else 'uncertain', end, valid)


def joystick_window(engine, start, end, values, samples, status, context):
    from joystick_interpretation import Interpreter
    rules = engine.rules
    context = dict(context or {})
    record = Interpreter(engine.baseline, replace(rules, mode='conservative', baseline_band_abs_z=None, change_abs_z=None)).evaluate(start, end, values, samples, status, context)
    if context != engine.transition_context:
        engine.transition.reset()
    engine.transition_context = context
    for metric, item in record['features'].items():
        baseline = item['baseline']
        floor = rules.minimum_tolerances.get(metric)
        sd = baseline['stddev']
        tolerance = max(rules.tolerance_sd_multiplier * sd, floor) if (
            floor is not None and sd is not None and math.isfinite(sd) and sd >= 0) else None
        reasons = list(record['quality_flags'])
        if baseline['count'] < 3 or tolerance is None or item['difference'] is None:
            reasons.append('Feature, baseline, or feature-specific tolerance unavailable.')
        direction = 'uncertain'
        if not reasons:
            delta = item['difference']
            direction = 'increased' if delta > tolerance else 'decreased' if delta < -tolerance else 'baseline_like'
        item.update(tolerance=tolerance, observed_change=direction, change_state=direction, reasons=reasons)
    directions = [record['features'][metric]['observed_change'] for metric in VOTING]
    counts = {name: directions.count(name) for name in ('increased', 'decreased', 'baseline_like', 'uncertain')}
    reasons = list(record['quality_flags'])
    proposed = 'uncertain'
    if counts['uncertain']:
        reasons.append('One or more voting features unavailable.')
    elif any(context.get(key) != value for key, value in rules.mapping_context.items()):
        reasons.append('Task context does not match configured context.')
    elif not rules.mapping_evidence.strip():
        reasons.append('Experimental behavioural mapping evidence/justification missing.')
    elif counts['increased'] >= 2:
        proposed = 'higher_arousal_candidate'
    elif counts['decreased'] >= 2:
        proposed = 'lower_arousal_candidate'
    elif counts['baseline_like'] == 3:
        proposed = 'baseline_like'
    else:
        reasons.append('Conflicting pattern or insufficient two-of-three agreement.')
    record.update(support_counts=counts, voting_metrics=list(VOTING), reasons=reasons)
    return transition(engine, record, proposed, end, not reasons)
