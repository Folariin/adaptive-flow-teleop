"""Presentation-only GSR category, separated from quality and persistence."""
import math
from gsr_baseline_quality import adc_change
from gsr_interpretation import candidate_from_adc_change, MISSING_DIRECTION_EVIDENCE


NO_PREDICTION = "No valid prediction"


def format_detection(record, audit_error=None):
    def finite(value):
        return type(value) in (int,float) and math.isfinite(value)
    def number(value):
        return 'unavailable' if not finite(value) else f'{value:.4g}'
    current,baseline,delta=(record.get(key) for key in ('raw_mean_adc','baseline_mean_adc','difference_adc'))
    quality=record.get('window_quality') or {}
    flags=record.get('quality_flags') or []
    valid=(all(finite(v) for v in (current,baseline,delta)) and 0<=current<=1023 and 0<=baseline<=1023
           and quality.get('valid_samples',0)>=2
           and not set(flags).intersection(('invalid_adc_mean','invalid_adc_samples','missing_samples','replay_window_unavailable')))
    tolerance=record.get('tolerance_adc',5.0)
    if not finite(tolerance) or tolerance<0:
        valid=False
    observed=adc_change(delta,tolerance) if valid else 'uncertain'
    candidate=candidate_from_adc_change(observed,record.get('rules',{}).get('direction','unknown'))
    heading={'higher_arousal_candidate':'HIGH AROUSAL candidate', 'lower_arousal_candidate':'LOW AROUSAL candidate',
             'baseline_like':'BASELINE-LIKE'}.get(candidate,NO_PREDICTION)
    warnings=list(dict.fromkeys([*record.get('quality_warnings',[]),*record.get('baseline_quality_warnings',[]),*flags]))
    if valid and candidate=='uncertain':
        warnings.append('Configured sensor-response direction is unknown; no directional arousal prediction is available.')
    evidence=record.get('rules',{}).get('direction_evidence','')
    if (not isinstance(evidence,str) or not evidence.strip()) and MISSING_DIRECTION_EVIDENCE not in warnings:
        warnings.append(MISSING_DIRECTION_EVIDENCE)
    if audit_error:
        warnings.append(audit_error)
    if not valid:
        warnings.append('Valid current-window ADC samples and baseline reference are required.')
    reliable=bool(valid and record.get('baseline_quality_passed') and not warnings
                  and record.get('reliability') in ('provisional_unverified_mapping','reliable'))
    label='Reliable (signal-quality checks only)' if reliable else 'Unreliable/Provisional'
    if not reliable and not warnings:
        warnings.append('Signal quality is failed, unavailable, or unverified.')
    lines=[heading,
           f"Reliability: {label} [{record.get('reliability','unavailable')}]",
           'Confirmed evidence: NO', 'Eligible for adaptation: NO',
           'Reasons for unreliability: '+('; '.join(warnings) if warnings else 'None from signal-quality checks.'),
           f"Task mean {number(current)} ADC · baseline mean {number(baseline)} ADC · difference {number(delta)} ADC",
           f"Observed ADC change: {observed} · tolerance ±{number(tolerance)} ADC (endpoints baseline-like)",
           f"Baseline quality: {'PASS' if record.get('baseline_quality_passed') else 'FAIL / unavailable'}",
           'Experimental candidates only; the ADC-direction hypothesis is unvalidated. Reliable signal quality is not validated arousal evidence.',
           'Temporal persistence only — not confirmed arousal evidence. Adaptation eligible: NO.',
           f"Temporal classifier state: {record.get('state','uncertain')} · observed candidate: {record.get('proposed_state','uncertain')}",
           f"Persistence: {record.get('persistence')}",record.get('timing_status',''),
           f"Coverage: {number(record.get('coverage_percent'))}% · z: {number(record.get('z_score'))}"]
    shape=record.get('baseline_shape_quality') or {}
    if shape.get('available'):
        limits=shape.get('settings') or {}
        slopes=', '.join(number(s.get('drift_adc_per_s')) for s in shape.get('segments',[]))
        lines.append(f"Baseline first/final difference: {number(shape.get('first_last_difference_adc'))} ADC "
                     f"(experimental limit {number(limits.get('max_first_last_difference_adc'))}); "
                     f"local slopes: {slopes} ADC/s (limit ±{number(limits.get('max_abs_segment_drift'))}); "
                     f"turn: {number(shape.get('nonmonotonic_turn_adc'))} ADC (limit {number(limits.get('nonmonotonic_turn_adc'))}).")
    lines.extend(record.get('reasons',[]))
    return '\n'.join(lines)
