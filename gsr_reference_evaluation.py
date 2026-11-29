"""Offline-only 2x2 mean/median and 5/2 ADC sensitivity evaluation."""
import argparse
import csv
import hashlib
import json
import math
import statistics
from bisect import bisect_left, bisect_right
from collections import Counter
from dataclasses import asdict, replace
from datetime import datetime
from itertools import combinations
from pathlib import Path

from experiment_session import load_baseline, summarize
from fuse_features import coverage_slice, gsr_bad_gaps
from gsr_baseline_comparison import read_bounds
from gsr_baseline_quality import interpretation_quality, load_diagnostic_settings
from gsr_diagnostics import Recording, inspect_signal, read_diagnostic_recording
from gsr_features import calculate_windows, mean_raw
from gsr_interpretation import Interpreter, load_rules
from recording_clock import verify_shared_clock
from rule_presets import EXPERIMENTAL, preset_path

CONFIGURATIONS={'A':('mean',5.0),'B':('median',5.0),'C':('mean',2.0),'D':('median',2.0)}
CATEGORIES=('HIGH candidate','LOW candidate','BASELINE-LIKE','No valid prediction')
CANDIDATE_LABELS={'higher_arousal_candidate':CATEGORIES[0],'lower_arousal_candidate':CATEGORIES[1],'baseline_like':CATEGORIES[2]}


def references(samples):
    if not samples:
        return {'mean':None,'median':None}
    if any(not math.isfinite(s.raw) or not 0<=s.raw<=1023 for s in samples):
        raise ValueError('Invalid raw baseline ADC sample.')
    return {'mean':mean_raw(samples),'median':statistics.median(s.raw for s in samples)}


def evaluate(reference_recording, target, bounds, settings, rules, *, participant='', session='', phase='task', external_warnings=(), configurations=None, task_statistics=None):
    """Same samples/bounds for all configurations; no production settings changed."""
    configurations=CONFIGURATIONS if configurations is None else configurations
    task_statistics=task_statistics or {}
    if any(kind not in ('mean','median') for kind in task_statistics.values()):
        raise ValueError('Task statistic must be mean or median.')
    refs=references(reference_recording.samples)
    baseline_summary=summarize([s.raw for s in reference_recording.samples])
    if reference_recording.samples:
        quality,_=inspect_signal(reference_recording)
        shape=interpretation_quality(reference_recording,settings)
    else:
        quality=None
        shape={'available':False,'passed':False,'warnings':['No reference samples.'],'settings':asdict(settings)}
    engines={key:Interpreter(replace(baseline_summary,mean=refs[kind]),quality,
                             replace(rules,adc_tolerance=tolerance),baseline_shape=shape)
             for key,(kind,tolerance) in configurations.items()}
    samples=target.samples
    times=[s.pc_seconds for s in samples]
    gaps=gsr_bad_gaps(samples) if samples else []
    target_quality=inspect_signal(target)[0] if samples else None
    rows=[]
    for start,end in bounds:
        if not all(math.isfinite(x) for x in (start,end)) or not math.isclose(end-start,30,abs_tol=1e-6):
            raise ValueError('Evaluation windows must have finite PC bounds spanning 30 seconds.')
        selected=samples[bisect_left(times,start):bisect_right(times,end)]
        covered=bool(times and start>=times[0] and end<=times[-1]
                     and coverage_slice(times,gaps,start,end) is not None)
        if target.invalid_timestamps or any(start<=t<=end for t in target.invalid_times):
            covered=False
        if target_quality and target_quality.max_elapsed_disagreement_s>1:
            covered=False
        window_mean=mean_raw(selected) if selected and covered else None
        window_median=statistics.median(s.raw for s in selected) if selected and covered else None
        for key,(kind,tolerance) in configurations.items():
            statistic=task_statistics.get(key,'mean')
            current=window_median if statistic=='median' else window_mean
            record=engines[key].evaluate(start,end,current,selected,'Coverage OK' if covered else 'Missing or invalid coverage')
            warnings=list(dict.fromkeys([*record['quality_warnings'],*external_warnings]))
            category=CANDIDATE_LABELS.get(record['observed_candidate_state'],'No valid prediction')
            eligible=bool(category!='No valid prediction' and record['baseline_quality_passed'] and not warnings)
            rows.append(dict(participant=participant,session=session,phase=phase,configuration=key,
                reference_kind=kind,tolerance_adc=tolerance,start_pc_s=start,end_pc_s=end,
                sample_count=len(selected),task_window_mean_adc=window_mean,task_window_median_adc=window_median,
                selected_task_statistic=statistic,selected_task_value_adc=current,
                baseline_mean_adc=refs['mean'],baseline_median_adc=refs['median'],
                selected_reference_adc=refs[kind],difference_adc=record['difference_adc'],
                predicted_category=category,observed_adc_change=record['observed_adc_change'],
                observed_candidate_state=record['observed_candidate_state'],configured_direction=rules.direction,
                reliability='quality_eligible_experimental' if eligible else 'unreliable_provisional',
                reliability_eligible=eligible,quality_warnings=' | '.join(warnings),
                temporal_classifier_state=record['state'],confirmed_evidence=False,adaptation_eligible=False))
    return rows,shape


def summarize_rows(rows, recording_end, configurations=None):
    configurations=CONFIGURATIONS if configurations is None else configurations
    summaries={}
    for config in configurations:
        selected=sorted((r for r in rows if r['configuration']==config),key=lambda r:r['end_pc_s'])
        counts=Counter(r['predicted_category'] for r in selected)
        seconds=Counter();transitions=0;prior=None
        for index,row in enumerate(selected):
            category=row['predicted_category']
            end=row['end_pc_s']
            next_end=selected[index+1]['end_pc_s'] if index+1<len(selected) else recording_end
            # One 5-second decision interval per output, capped by the next output/end.
            duration=max(0,min(end+5,next_end,recording_end)-end)
            seconds[category]+=duration
            valid=category!='No valid prediction'
            if prior and valid and math.isclose(end-prior['end_pc_s'],5,abs_tol=1e-6):
                transitions+=category!=prior['predicted_category']
            prior=row if valid else None
        candidates=[r for r in selected if r['predicted_category'] in CATEGORIES[:2]]
        summaries[config]=dict(windows=len(selected),counts={c:counts[c] for c in CATEGORIES},transitions=transitions,
            decision_seconds={c:seconds[c] for c in CATEGORIES},monitored_seconds=sum(seconds.values()),
            reliability_eligible_windows=sum(r['reliability_eligible'] for r in selected),
            provisional_windows=sum(not r['reliability_eligible'] for r in selected),
            reliability_eligible_candidates=sum(r['reliability_eligible'] for r in candidates),
            provisional_candidates=sum(not r['reliability_eligible'] for r in candidates))
    grouped={config:{(r['start_pc_s'],r['end_pc_s']):r['predicted_category'] for r in rows if r['configuration']==config} for config in configurations}
    disagreements={}
    for a,b in combinations(configurations,2):
        shared=grouped[a].keys()&grouped[b].keys()
        disagreements[a+b]=sum(grouped[a][bound]!=grouped[b][bound] for bound in shared)
    return dict(configurations=summaries,pairwise_disagreements=disagreements)


def holdouts(recording):
    """No reference sample is in its evaluation window; no random leakage."""
    samples=recording.samples
    if len(samples)<2:
        return []
    first,last=samples[0].pc_seconds,samples[-1].pc_seconds
    result=[]
    for name,cut in (('heldout_final30',last-30),('heldout_second_half',first+(last-first)/2)):
        training=[s for s in samples if s.pc_seconds<cut]
        if not training or cut<=first:
            continue
        train=Recording(training,recording.invalid_rows,[t for t in recording.invalid_times if t<cut],recording.invalid_timestamps)
        bounds=[]
        end=cut+30
        while end<=last+1e-9:
            bounds.append((end-30,min(end,last)))
            end+=5
        result.append((name,train,bounds))
    return result


def robustness(samples):
    raw=sorted(s.raw for s in samples)
    mean=statistics.mean(raw);median=statistics.median(raw)
    result=dict(min_adc=raw[0],max_adc=raw[-1],sd_adc=statistics.pstdev(raw),mean_minus_median_adc=mean-median)
    for fraction in (.01,.05):
        trim=int(len(raw)*fraction)
        kept=raw[trim:len(raw)-trim] if trim else raw
        result[f'trimmed_{int(fraction*100)}pct_mean_adc']=statistics.mean(kept)
    result['hypothetical_one_added_rail_sample']={str(value):dict(mean_shift_adc=statistics.mean([*raw,value])-mean,
        median_shift_adc=statistics.median([*raw,value])-median) for value in (0,1023)}
    return result


def write_csv(path,rows):
    with path.open('x',newline='',encoding='utf-8') as file:
        writer=csv.DictWriter(file,fieldnames=list(rows[0]) if rows else ['participant','phase','configuration'])
        writer.writeheader();writer.writerows(rows)


def table(summary):
    lines=['| Config | HIGH | LOW | Baseline-like | Missing | Switches | Seconds HIGH / LOW / neutral | Candidate eligible / provisional |',
           '|---|---:|---:|---:|---:|---:|---|---|']
    for name,row in summary['configurations'].items():
        c=row['counts'];s=row['decision_seconds']
        lines.append(f"| {name} | {c[CATEGORIES[0]]} | {c[CATEGORIES[1]]} | {c[CATEGORIES[2]]} | {c[CATEGORIES[3]]} | {row['transitions']} | "
                     f"{s[CATEGORIES[0]]:.2f} / {s[CATEGORIES[1]]:.2f} / {s[CATEGORIES[2]]:.2f} | {row['reliability_eligible_candidates']} / {row['provisional_candidates']} |")
    return lines


def build_report(results):
    lines=['# Experimental GSR mean/median × tolerance evaluation','',
        'A = raw baseline mean ±5 ADC (production); B = raw median ±5; C = raw mean ±2; D = raw median ±2. Task features remain 30-second arithmetic means at 5-second steps. All HIGH/LOW labels are experimental candidate hypotheses, not validated physiological classifications. No production configuration or source recording was changed.','',
        '## Timing, quality and interpretation','',
        'Task bounds come from each saved live GSR audit when available, otherwise complete windows from the first task GSR timestamp. Every configuration uses identical bounds and valid raw samples. Threshold endpoints are neutral. Categories are immediate ADC comparisons; temporal states are retained separately.','',
        'Quality-eligible means the existing signal/baseline checks pass; it does not mean validated arousal evidence or adaptation eligibility. Confirmed evidence and adaptation eligibility remain false. Missing data are not assigned a category.','',
        'Decision-time totals assign each output to [window end, min(end+5, next output, recording end)]. These are nominal window-boundary update times, not measured GUI render times. This avoids counting each overlapping 30-second window as 30 seconds of independent time. Warm-up before the first output is excluded. Gaps beyond 5 seconds are not filled. Switches count category changes only between contiguous valid 5-second outputs; invalid windows break the chain. These are rule-output exposure times, not independently labelled physiological durations.','',
        'Overlapping windows and small participant/session counts preclude treating these counts as independent observations. No workload/arousal ground-truth labels are available.','']
    for participant,details in results.items():
        lines.extend([f'## {participant}', '',f"Raw baseline: **mean {details['mean_adc']:.6f} ADC; median {details['median_adc']:.6f} ADC**, {details['sample_count']} samples, {details['duration_s']:.3f} s.",
            f"Baseline quality: **{'PASS' if details['baseline_quality']['passed'] else 'FAIL'}**. "+('; '.join(details['baseline_quality']['warnings']) or 'No configured baseline-quality flags.'),''])
        for task in details['tasks']:
            lines.extend([f"### Task {task['session']}",'',f"Grid: {task['bounds_source']}. Clock warning: {task['clock_warning'] or 'none'}. Profile warning: {details.get('profile_warning') or 'none'}.",'',*table(task['summary']),'',
                          'Per-window category disagreements: '+', '.join(f'{k}: {v}' for k,v in task['summary']['pairwise_disagreements'].items())+'.',''])
        lines.extend(['### Disjoint baseline checks','',
            'These are descriptive baseline-deviation checks, not validated false-positive estimates. A baseline window never contributes samples to its own reference.',''])
        for name,holdout in details['holdouts'].items():
            lines.extend([f'#### {name}', '',f"Reference samples: {holdout['reference_count']}, reference duration {holdout['reference_duration_s']:.3f} s; training quality: {'PASS' if holdout['shape']['passed'] else 'FAIL'}. "+'; '.join(holdout['shape']['warnings']),'',*table(holdout['summary']),''])
        r=details['robustness']
        lines.extend(['### Reference robustness','',f"Raw range {r['min_adc']}–{r['max_adc']} ADC; SD {r['sd_adc']:.4f}; mean minus median {r['mean_minus_median_adc']:+.4f} ADC. Removing 1% and 5% at each tail gives means {r['trimmed_1pct_mean_adc']:.4f} and {r['trimmed_5pct_mean_adc']:.4f} ADC. Trimming is diagnostic only; it is not an outlier or validity rule.",'',
            'Hypothetically appending one rail sample (not modifying recordings; such rails fail quality checks): '+json.dumps(r['hypothetical_one_added_rail_sample'])+'.',''])
    lines.extend(['## Limits on baseline false classifications','',
        'A held-out window ending at recording end has zero post-output decision exposure time; this is why a one-window holdout can have nonzero category counts but zero decision-time totals. The final-30-second holdout yields at most one evaluation window per approximately 120-second baseline; it cannot estimate a stable false-positive rate. The chronological half split gives multiple highly overlapping windows, but its roughly 60-second reference cannot assess all current non-monotonicity checks. Its outputs therefore remain provisional. These records were collected during standardized teleoperation, not independently verified constant-arousal resting conditions. Stabilization files are not assumed to be separate labelled rest recordings. Held-out fluctuations may reflect drift or genuine task/physiological changes.','',
        'Training and target quality are evaluated separately. Full-baseline quality is not used to certify held-out references, which would leak evaluation information. Category counts in these sections describe deviations only; HIGH+LOW divided by valid windows is not a physiological false-positive rate.','',
        '## Recommendation','',
        'Keep A (mean ±5 ADC) as the production pilot default pending independent validation. Compare B prospectively if robust-reference behavior is useful; do not adopt median merely because it produces different or fewer candidates. Reducing tolerance to ±2 makes any 2–5 ADC fluctuation a candidate and should not be adopted from these unlabeled sessions. Inspect P009 separately because its full baseline passes quality; P004/P008 cannot provide quality-eligible evidence that a threshold is physiologically better.','',
        'Median can resist isolated extreme observations, but it does not correct drift, guarantees no better state estimate, and can shift either direction. Trimmed-mean and contamination diagnostics show reference sensitivity, not proof of outliers or detector accuracy. Category switching and candidate frequency are descriptive; without ground truth neither a constant output nor more switches establishes usefulness. Keep all interpretations separate from joystick data and ineligible for adaptation.','',
        '## Reproduce','',
        '```powershell','python gsr_reference_evaluation.py --participants P009 P004 P008','python -m unittest test_gsr_reference_evaluation -v','python -m unittest discover -q','```','',
        'The output folder is new and contains per-window task/holdout CSVs, summary.json, and this report. Existing folders are refused. Source hashes are verified after evaluation.'])
    lines.extend(['', '## Data-derived contrasts', ''])
    for name,detail in results.items():
        for task in detail['tasks']:
            configurations=task['summary']['configurations']
            count_text=[]
            for key,row in configurations.items():
                count_text.append(f"{key}: {row['counts'][CATEGORIES[0]]+row['counts'][CATEGORIES[1]]}/{row['windows']} candidate windows, {row['transitions']} switches")
            lines.append(f"- {name}: "+'; '.join(count_text)+'.')
        for phase,holdout in detail['holdouts'].items():
            text=[]
            for key,row in holdout['summary']['configurations'].items():
                text.append(f"{key} {row['counts'][CATEGORIES[0]]+row['counts'][CATEGORIES[1]]}/{row['windows']-row['counts'][CATEGORIES[3]]}")
            lines.append(f"- {name} {phase} held-out candidates/valid windows: "+', '.join(text)+
                         f". Training quality {'passes' if holdout['shape']['passed'] else 'fails'}; these are descriptive deviations, not validated false positives.")
    return '\n'.join(lines)+'\n'


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--participants',nargs='+',default=['P009','P004','P008'])
    parser.add_argument('--data-root',type=Path,default=Path(__file__).resolve().parent/'data'/'participants')
    parser.add_argument('--output-dir',type=Path)
    args=parser.parse_args(argv)
    settings=load_diagnostic_settings();rules=load_rules(preset_path('gsr',EXPERIMENTAL))
    if rules.mode!='baseline_comparison':parser.error('Evaluation requires the existing baseline_comparison preset.')
    results={};task_rows=[];baseline_rows=[];tracked={}
    def track(path):
        tracked[str(path.resolve())]=hashlib.sha256(path.read_bytes()).hexdigest()
    try:
        for source in (Path(__file__),preset_path('gsr',EXPERIMENTAL),preset_path('joystick',EXPERIMENTAL),
                       Path(__file__).resolve().parent/'config'/'gsr_baseline_diagnostics.json',
                       Path(__file__).resolve().parent/'gsr_interpretation.py',
                       Path(__file__).resolve().parent/'baseline_detection.py',
                       Path(__file__).resolve().parent/'joystick_interpretation.py'):
            track(source)
        for name in args.participants:
            participant=args.data_root/name
            if not participant.is_dir():raise ValueError(f'Participant directory unavailable: {participant}')
            for p in participant.rglob('*'):
                if p.is_file():track(p)
            tasks=sorted(participant.glob('task_*'))
            if not tasks:raise ValueError(f'No tasks for {name}.')
            for task in tasks:
                profile=load_baseline(task/'baseline_used.json')
                if profile.participant_id!=name or not profile.session.startswith('baseline_') or Path(profile.session).name!=profile.session:
                    raise ValueError('Participant/baseline association mismatch.')
                folder=participant/profile.session
                paths=list(folder.glob('gsr_*.csv'));targets=list(task.glob('gsr_*.csv'))
                if len(paths)!=1 or len(targets)!=1:raise ValueError('Expected exactly one baseline and one task GSR CSV.')
                base=read_diagnostic_recording(paths[0]);target=read_diagnostic_recording(targets[0])
                refs=references(base.samples);shape=interpretation_quality(base,settings)
                profile_warning=None
                saved=profile.gsr_raw_summary
                if saved is not None and any(saved.get(kind) is None or not math.isclose(saved[kind],refs[kind],abs_tol=1e-9)
                                             for kind in ('mean','median')):
                    profile_warning='Saved baseline raw reference statistics disagree with original CSV.' 
                # Avoid ambiguous pooling when a participant has multiple saved baselines.
                key=name if len({load_baseline(t/'baseline_used.json').session for t in tasks})==1 else name+'/'+profile.session
                if key not in results:
                    quality,_=inspect_signal(base)
                    results[key]=dict(mean_adc=refs['mean'],median_adc=refs['median'],sample_count=len(base.samples),
                        duration_s=quality.duration_s,baseline_session=profile.session,baseline_quality=shape,profile_warning=profile_warning,
                        robustness=robustness(base.samples),tasks=[],holdouts={})
                    for phase,training,bounds in holdouts(base):
                        rows,train_shape=evaluate(training,base,bounds,settings,rules,participant=name,session=profile.session,phase=phase)
                        baseline_rows.extend(rows)
                        results[key]['holdouts'][phase]=dict(reference_count=len(training.samples),
                            reference_duration_s=training.samples[-1].pc_seconds-training.samples[0].pc_seconds,
                            shape=train_shape,summary=summarize_rows(rows,base.samples[-1].pc_seconds))
                warning=None
                try:verify_shared_clock(paths[0],targets[0])
                except ValueError as error:warning=str(error)
                audit=task/'live_gsr_interpretation.jsonl'
                bounds=read_bounds(audit) if audit.exists() else []
                grid='saved live GSR audit'
                if not bounds:
                    first=target.samples[0].pc_seconds
                    bounds=[(first+w.start_s,first+w.end_s) for w in calculate_windows(target.samples)]
                    grid='complete 30-second windows, 5-second steps from first GSR sample'
                rows,_=evaluate(base,target,bounds,settings,rules,participant=name,session=task.name,
                    external_warnings=[w for w in (warning,profile_warning) if w])
                task_rows.extend(rows)
                results[key]['tasks'].append(dict(session=task.name,bounds_source=grid,clock_warning=warning,
                    summary=summarize_rows(rows,target.samples[-1].pc_seconds)))
        for source,digest in tracked.items():
            if hashlib.sha256(Path(source).read_bytes()).hexdigest()!=digest:raise ValueError(f'Source changed during evaluation: {source}')
        folder=args.output_dir or Path(__file__).resolve().parent/'analysis'/('gsr_mean_median_evaluation_'+datetime.now().strftime('%Y%m%d_%H%M%S_%f'))
        folder.mkdir(parents=True,exist_ok=False)
        write_csv(folder/'task_windows.csv',task_rows);write_csv(folder/'baseline_holdout_windows.csv',baseline_rows)
        (folder/'summary.json').write_text(json.dumps(dict(results=results,quality_settings=asdict(settings),rules=asdict(rules),
            configurations=CONFIGURATIONS,source_hashes=tracked,original_files_unchanged=True),indent=2,allow_nan=False),encoding='utf-8')
        (folder/'REPORT.md').write_text(build_report(results),encoding='utf-8')
        print(folder)
        for name,detail in results.items():
            print(name,detail['mean_adc'],detail['median_adc'])
            for task in detail['tasks']:
                print(json.dumps(task['summary'],indent=2))
        return 0
    except (OSError,ValueError,TypeError,KeyError,csv.Error) as error:
        parser.exit(1,f'Cannot evaluate recordings: {error}\n')


if __name__=='__main__':raise SystemExit(main())
