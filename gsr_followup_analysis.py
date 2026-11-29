"""Offline follow-up: median pairs, disjoint threshold sweep, Xbox baselines/gaps."""
import argparse
import csv
import hashlib
import json
import math
import statistics
from bisect import bisect_left,bisect_right
from collections import Counter
from dataclasses import asdict
from pathlib import Path
from datetime import datetime

import features
from experiment_session import METRICS,load_baseline,summarize
from fuse_features import MAX_XBOX_GAP_SECONDS,coverage_slice,fuse_recordings
from gsr_baseline_comparison import read_bounds
from gsr_baseline_quality import load_diagnostic_settings
from gsr_diagnostics import read_diagnostic_recording
from gsr_phase_metadata import calculate_gap
from gsr_reference_evaluation import evaluate,holdouts,references,robustness,summarize_rows,table,write_csv
from joystick_interpretation import Interpreter as XboxInterpreter,load_configuration
from rule_presets import EXPERIMENTAL,preset_path
from gsr_interpretation import load_rules
from recording_clock import verify_shared_clock,read_clock_metadata
from session_validation import validate_association

PAIR={'A':('mean',5.0),'B':('median',5.0)}
TASK_STATS={'A':'mean','B':'median'}


def threshold_rates(base,settings,rules,participant,session):
    rows=[];windows=[]
    configs={f'T{i}':('median',float(i)) for i in range(1,11)}
    for phase,training,bounds in holdouts(base):
        evaluated,quality=evaluate(training,base,bounds,settings,rules,participant=participant,session=session,
            phase=phase,configurations=configs,task_statistics={k:'median' for k in configs})
        windows.extend(evaluated)
        for key,(_,threshold) in configs.items():
            selected=[r for r in evaluated if r['configuration']==key]
            counts=Counter(r['predicted_category'] for r in selected)
            n=sum(counts[c] for c in ('HIGH candidate','LOW candidate','BASELINE-LIKE'))
            h,l,b=(counts[c] for c in ('HIGH candidate','LOW candidate','BASELINE-LIKE'))
            pct=lambda value:100*value/n if n else None
            rows.append(dict(participant=participant,baseline_session=session,split=phase,threshold_adc=threshold,
                reference_count=len(training.samples),reference_last_pc_s=training.samples[-1].pc_seconds,
                evaluated_windows=n,missing_windows=counts['No valid prediction'],
                high_candidates=h,high_percent=pct(h),low_candidates=l,low_percent=pct(l),
                baseline_like=b,baseline_like_percent=pct(b),combined_candidate_percent=pct(h+l),
                reference_quality_passed=quality['passed'],reference_quality_warnings=' | '.join(quality['warnings']),
                recording_context='standardized teleoperation baseline; not verified resting/constant-arousal data',
                confirmed_evidence=False,adaptation_eligible=False))
    return rows,windows


def xbox_windows(samples,phase=None):
    times=features.recording_timestamps(samples)
    gaps=[i for i,(a,b) in enumerate(zip(times,times[1:]),1) if b-a>MAX_XBOX_GAP_SECONDS]
    windows=[]
    for window in features.calculate_windows(samples):
        start,end=times[0]+window.start,times[0]+window.end
        if phase and (start<phase[0] or end>phase[1]):continue
        selection=coverage_slice(times,gaps,start,end)
        if selection is not None:
            windows.append((start,end,features.calculate_features(samples[selection])))
    return windows


def values(result):
    return dict(movement_variability=result.movement_variability,reversals=result.reversals,
                reversals_per_active_minute=result.reversals_per_active_minute,
                input_roughness_per_s=result.input_roughness,idle_seconds=result.idle_seconds,idle_percent=result.idle_percent)


def xbox_summaries(windows):
    return {metric:summarize([values(w[2])[metric] for w in windows if values(w[2])[metric] is not None]) for metric in METRICS[:-1]}


def compare_xbox_task(task,profile,full_summary,phase_summary,rules,context):
    paths=list((task/'xbox').glob('*.csv'))
    if len(paths)!=1:return [],{'status':'No unique archived Xbox task recording.'}
    samples=features.read_recording(paths[0]);times=features.recording_timestamps(samples)
    gaps=[i for i,(a,b) in enumerate(zip(times,times[1:]),1) if b-a>MAX_XBOX_GAP_SECONDS]
    audit=task/'live_joystick_interpretation.jsonl'
    if audit.exists():
        audit_rows=[json.loads(line) for line in audit.read_text().splitlines()]
        bounds=[(r['start_pc_s'],r['end_pc_s']) for r in audit_rows if r.get('type')=='experimental_joystick_window']
    else:bounds=[]
    if not bounds:bounds=[(times[0]+w.start,times[0]+w.end) for w in features.calculate_windows(samples)]
    metrics={'production_fused':profile.metrics,'xbox_only_full':full_summary,'xbox_only_in_phase':phase_summary}
    engines={name:XboxInterpreter(summary,rules) for name,summary in metrics.items()}
    rows=[]
    for start,end in bounds:
        selected=samples[bisect_left(times,start):bisect_right(times,end)]
        valid=start>=times[0] and end<=times[-1] and coverage_slice(times,gaps,start,end) is not None
        current=values(features.calculate_features(selected)) if valid else None
        row=dict(participant=profile.participant_id,task=task.name,start_pc_s=start,end_pc_s=end,sample_count=len(selected))
        for name,engine in engines.items():
            r=engine.evaluate(start,end,current,selected,'Coverage OK' if valid else 'Invalid coverage',context)
            row[name+'_state']=r['state'];row[name+'_proposed']=r.get('proposed_state',r['state'])
        rows.append(row)
    summary=dict(windows=len(rows),states={name:dict(Counter(r[name+'_state'] for r in rows)) for name in metrics},
        proposed_differences={name:sum(r[name+'_proposed']!=r['production_fused_proposed'] for r in rows) for name in metrics if name!='production_fused'},
        state_differences={name:sum(r[name+'_state']!=r['production_fused_state'] for r in rows) for name in metrics if name!='production_fused'})
    return rows,summary


def investigate_gap(task):
    path=next((task/'xbox').glob('*.csv'))
    samples=features.read_recording(path);times=features.recording_timestamps(samples)
    gsr_path=next(task.glob('gsr_*.csv'))
    gsr=read_diagnostic_recording(gsr_path).samples
    clock_ok=False;clock_warning=None;clock_difference=None
    try:
        verify_shared_clock(path,gsr_path)
        a,b=read_clock_metadata(path),read_clock_metadata(gsr_path)
        clock_difference=abs(a.origin_unix_s-b.origin_unix_s);clock_ok=True
    except (OSError,ValueError) as error:clock_warning=str(error)
    origin=max(times[0],gsr[0].pc_seconds);end=min(times[-1],gsr[-1].pc_seconds)
    intervals=[b-a for a,b in zip(times,times[1:])]
    with path.open(newline='') as file:raw=list(csv.DictReader(file))
    gaps=[]
    for i,delta in enumerate(intervals,1):
        if delta<=MAX_XBOX_GAP_SECONDS:continue
        affected=[];index=0
        while origin+index*5+30<=end:
            start=origin+index*5;stop=start+30
            if times[i-1]<stop and times[i]>start:affected.append(dict(start_pc_s=start,end_pc_s=stop))
            index+=1
        gaps.append(dict(previous_timestamp_text=raw[i-1]['perf_counter_s'],next_timestamp_text=raw[i]['perf_counter_s'],
            previous_pc_s=times[i-1],next_pc_s=times[i],duration_s=delta,
            previous_csv_line=i+1,next_csv_line=i+2,affected_fused_windows=affected,
            previous_row=raw[i-1],next_row=raw[i],
            nearby_gsr_pc_intervals_s=[b.pc_seconds-a.pc_seconds for a,b in zip(gsr,gsr[1:])
                if clock_ok and a.pc_seconds>=times[i-1]-.5 and b.pc_seconds<=times[i]+.5]))
    logs=[str(p) for p in task.rglob('*.log')]
    return dict(recording=str(path),clock_verified=clock_ok,clock_warning=clock_warning,
                clock_origin_difference_s=clock_difference,expected_interval_s=1/30,observed_median_interval_s=statistics.median(intervals),
                gap_exclusion_limit_s=MAX_XBOX_GAP_SECONDS,gaps=gaps,available_logs=logs,
                confirmed='PC loop-start sampling interval exceeded the existing 90 ms exclusion limit. This is not proof of lost controller packets.',
                cause='Undetermined. The controller loop performs robot I/O, CSV writes and scheduling between loop-start timestamps; available logs do not isolate which delayed the loop. Do not infer an Arduino or physiological cause.')


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--data-root',type=Path,default=Path(__file__).resolve().parent/'data'/'participants')
    parser.add_argument('--output-dir',type=Path)
    args=parser.parse_args(argv)
    out=args.output_dir or Path(__file__).resolve().parent/'analysis'/('gsr_followup_evaluation_'+datetime.now().strftime('%Y%m%d_%H%M%S_%f'))
    out.mkdir(parents=True,exist_ok=False)
    settings=load_diagnostic_settings();rules=load_rules(preset_path('gsr',EXPERIMENTAL))
    xr,context=load_configuration(preset_path('joystick',EXPERIMENTAL))
    task_rows=[];rate_rows=[];rate_windows=[];feature_rows=[];sensitivity_rows=[]
    result={'tasks':[],'baselines':{},'skipped':[],'production_rules':asdict(rules),'quality_settings':asdict(settings)}
    for task in sorted(args.data_root.glob('*/task_*')):
        profile_path=task/'baseline_used.json';targets=list(task.glob('gsr_*.csv'))
        if not profile_path.exists() or len(targets)!=1:
            result['skipped'].append(dict(session=str(task),reason='No unambiguous saved baseline association and task CSV.'));continue
        profile=load_baseline(profile_path);folder=task.parent/profile.session;paths=list(folder.glob('gsr_*.csv'))
        if len(paths)!=1:
            result['skipped'].append(dict(session=str(task),reason='No unique associated baseline GSR CSV.'));continue
        validate_association(profile.participant_id,[targets[0]],baseline=profile)
        base=read_diagnostic_recording(paths[0]);target=read_diagnostic_recording(targets[0])
        audit=task/'live_gsr_interpretation.jsonl'
        bounds=read_bounds(audit) if audit.exists() else []
        if not bounds:
            from gsr_features import calculate_windows
            first=target.samples[0].pc_seconds
            bounds=[(first+w.start_s,first+w.end_s) for w in calculate_windows(target.samples)]
        rows,shape=evaluate(base,target,bounds,settings,rules,participant=profile.participant_id,session=task.name,
                            configurations=PAIR,task_statistics=TASK_STATS)
        task_rows.extend(rows)
        summary=summarize_rows(rows,target.samples[-1].pc_seconds,PAIR)
        key=profile.participant_id+'/'+profile.session
        r=dict(participant=profile.participant_id,session=task.name,baseline=key,comparison=summary,
               gap=calculate_gap(paths[0],targets[0]))
        if key not in result['baselines']:
            b=dict(raw_references=references(base.samples),quality=shape,robustness=robustness(base.samples))
            rates,windows=threshold_rates(base,settings,rules,profile.participant_id,profile.session)
            for row in rates:
                row['full_baseline_quality_passed']=shape['passed']
                row['full_baseline_quality_warnings']=' | '.join(shape['warnings'])
            rate_rows.extend(rates);rate_windows.extend(windows)
            xpaths=list((folder/'xbox').glob('*.csv'))
            if len(xpaths)==1:
                verify_shared_clock(xpaths[0],paths[0])
                xbox=features.read_recording(xpaths[0]);full=xbox_windows(xbox)
                phase=xbox_windows(xbox,(base.samples[0].pc_seconds,base.samples[-1].pc_seconds))
                fused=fuse_recordings(xbox,base.samples,lambda _:None)
                fs,ps=xbox_summaries(full),xbox_summaries(phase)
                b['xbox']=dict(production_windows=profile.window_count,recomputed_fused_windows=len(fused),
                    xbox_only_full_windows=len(full),xbox_only_in_phase_windows=len(phase),
                    extra_full_windows=len(full)-profile.window_count,extra_in_phase_windows=len(phase)-profile.window_count,
                    outside_gsr_phase_windows=len(full)-len(phase))
                b['full_summary']={k:asdict(v) for k,v in fs.items()};b['phase_summary']={k:asdict(v) for k,v in ps.items()}
                for metric in METRICS[:-1]:
                    old=profile.metrics[metric]
                    feature_rows.append(dict(participant=profile.participant_id,baseline_session=profile.session,metric=metric,
                        production_count=old.count,production_mean=old.mean,production_sd=old.stddev,
                        xbox_full_count=fs[metric].count,xbox_full_mean=fs[metric].mean,xbox_full_sd=fs[metric].stddev,
                        xbox_in_phase_count=ps[metric].count,xbox_in_phase_mean=ps[metric].mean,xbox_in_phase_sd=ps[metric].stddev))
            result['baselines'][key]=b
        b=result['baselines'][key]
        if b.get('full_summary'):
            from experiment_session import Summary
            fs={k:Summary(**v) for k,v in b['full_summary'].items()};ps={k:Summary(**v) for k,v in b['phase_summary'].items()}
            sx,summary_x=compare_xbox_task(task,profile,fs,ps,xr,context)
            sensitivity_rows.extend(sx);r['xbox_sensitivity']=summary_x
        result['tasks'].append(r)
    p009=sorted((args.data_root/'P009').glob('task_*'))
    result['P009_gap']=investigate_gap(p009[-1]) if p009 else {'status':'P009 task not available.'}
    for name,rows in [('mean_vs_median_windows.csv',task_rows),('baseline_threshold_rates.csv',rate_rows),
                      ('baseline_threshold_windows.csv',rate_windows),('xbox_baseline_statistics.csv',feature_rows),
                      ('xbox_task_sensitivity.csv',sensitivity_rows)]:write_csv(out/name,rows)
    (out/'followup_results.json').write_text(json.dumps(result,indent=2,allow_nan=False),encoding='utf-8')
    report=['# GSR follow-up diagnostic results','',
        'Offline-only: A mean/mean ±5; B median/median ±5. Baselines are standardized teleoperation recordings, not verified resting or constant-arousal data. No production change or adaptation eligibility is inferred.','']
    for r in result['tasks']:
        report += [f"## {r['participant']} {r['session']}",'',*table(r['comparison']),'',
                   f"Category disagreements: {r['comparison']['pairwise_disagreements']}. Verified sample gap: {r['gap'].get('sample_gap_s')} s.",'']
    report += ['## Median/median baseline threshold sweep','',
        'Reference and target samples are disjoint chronological splits. Percentages use valid windows only. Overlapping windows are dependent and are not validated false-positive observations. The 60-second half-reference lacks three full segments needed for shape quality; final-30-second checks provide only one window per baseline. No separate labelled resting recordings were identified.','',
        '| Participant | Split | Threshold ADC | N | HIGH % | LOW % | Neutral % | Candidate % | Reference quality |',
        '|---|---|---:|---:|---:|---:|---:|---:|---|']
    for row in rate_rows:
        fmt=lambda x:'N/A' if x is None else f'{x:.2f}'
        report.append(f"| {row['participant']} | {row['split']} | {row['threshold_adc']:g} | {row['evaluated_windows']} | {fmt(row['high_percent'])} | {fmt(row['low_percent'])} | {fmt(row['baseline_like_percent'])} | {fmt(row['combined_candidate_percent'])} | {'PASS' if row['reference_quality_passed'] else 'FAIL'} |")
    report += ['', '## Xbox-only baseline coverage','',
        'Full-file windows can extend beyond the GSR-labelled baseline phase; in-phase alternatives keep the existing recorded phase bounds. No production profile or joystick rule was changed. Feature changes are in xbox_baseline_statistics.csv; task outputs at identical bounds are in xbox_task_sensitivity.csv.','',
        '| Baseline | Production | Xbox-only full | Xbox-only in phase | Outside phase |',
        '|---|---:|---:|---:|---:|']
    for key,b in result['baselines'].items():
        if 'xbox' in b:
            x=b['xbox'];report.append(f"| {key} | {x['production_windows']} | {x['xbox_only_full_windows']} | {x['xbox_only_in_phase_windows']} | {x['outside_gsr_phase_windows']} |")
    report += ['', '## P009 Xbox sampling gap','', '```json',json.dumps(result['P009_gap'],indent=2),'```']
    (out/'RESULTS.md').write_text('\n'.join(report)+'\n',encoding='utf-8')
    print(out)
    for r in result['tasks']:
        print(r['participant'],r['session'],{k:(v['counts'],v['transitions']) for k,v in r['comparison']['configurations'].items()},r.get('xbox_sensitivity'))
    print('P009 gap',[(g['previous_timestamp_text'],g['next_timestamp_text'],g['duration_s'],len(g['affected_fused_windows'])) for g in result['P009_gap'].get('gaps',[])])
    return 0


if __name__=='__main__':raise SystemExit(main())
