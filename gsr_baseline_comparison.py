"""Compare whole, final-segment and extrapolated-trend GSR references offline."""
import argparse
import csv
import hashlib
import json
import statistics
from bisect import bisect_left,bisect_right
from collections import Counter
from dataclasses import asdict
from datetime import datetime
from pathlib import Path

from gsr_baseline_quality import DiagnosticSettings, adc_change, describe_baseline
from gsr_diagnostics import Recording, inspect_signal, read_diagnostic_recording
from gsr_features import calculate_windows, mean_raw
from recording_clock import verify_shared_clock
from fuse_features import coverage_slice, gsr_bad_gaps


def compare(recording, task, settings, *, clock_verified, bounds=None):
    baseline = recording.samples
    diagnostic = describe_baseline(recording,settings)
    origin = baseline[0].pc_seconds
    fit = statistics.linear_regression([s.pc_seconds-origin for s in baseline],[s.raw for s in baseline]) if len(baseline)>1 else None
    timestamps=[s.pc_seconds for s in task.samples]
    gaps=gsr_bad_gaps(task.samples)
    task_quality, _ = inspect_signal(task)
    if bounds is None:
        bounds=[(timestamps[0]+w.start_s,timestamps[0]+w.end_s) for w in calculate_windows(task.samples)]
    rows=[]
    for start,end in bounds:
        left,right=bisect_left(timestamps,start),bisect_right(timestamps,end)
        selected=task.samples[left:right]
        valid=(end-start == 30 and start >= timestamps[0] and end <= timestamps[-1]
               and coverage_slice(timestamps,gaps,start,end) is not None)
        invalid_times=task.invalid_times
        if task.invalid_timestamps or task_quality.max_elapsed_disagreement_s > 1 or any(start<=t<=end for t in invalid_times):
            valid=False
        warnings=[]
        if not valid:
            warnings.append('Task window missing, incomplete, or discontinuous; classifications withheld.')
        if any(s.raw in (0,1023) for s in selected):
            warnings.append('Task ADC rail samples; classifications withheld.')
            valid=False
        mean_time=statistics.mean(s.pc_seconds for s in selected) if selected else None
        current=mean_raw(selected) if selected else None
        expected=fit.intercept+fit.slope*(mean_time-origin) if clock_verified and fit and mean_time is not None else None
        horizon=end-baseline[-1].pc_seconds
        c_warnings=list(diagnostic['warnings'])
        if not clock_verified:
            c_warnings.append('PC clocks not verified; trend reference unavailable.')
        if horizon>0:
            c_warnings.append('Trend extrapolates beyond observed baseline; persistence of drift is unverified.')
        if horizon>settings.max_extrapolation_seconds:
            c_warnings.append('Extrapolation horizon exceeds configured experimental limit.')
        if expected is not None and not 0<=expected<=1023:
            c_warnings.append('Trend predicts outside ADC range; do not treat as physical prediction.')
        references=(diagnostic['whole_mean_adc'],
                    diagnostic['final_segment_mean_adc'] if diagnostic['quality']['duration_s']>=settings.segment_seconds else None,
                    expected)
        row=dict(start_pc_s=start,end_pc_s=end,reference_timestamp_pc_s=mean_time,
                 sample_count=len(selected),mean_gsr_raw=current,tolerance_adc=settings.tolerance_adc,
                 baseline_quality_warnings=' | '.join(diagnostic['warnings']),
                 task_quality_warnings=' | '.join(warnings),trend_extrapolation_s=horizon,
                 trend_quality_warnings=' | '.join(c_warnings),
                 trend_reliable=bool(valid and expected is not None and not c_warnings))
        for method,reference in zip(('A','B','C'),references):
            delta=current-reference if current is not None and reference is not None else None
            row.update({f'{method}_reference_adc':reference,f'{method}_difference_adc':delta,
                        f'{method}_adc_change':adc_change(delta,settings.tolerance_adc) if valid else 'uncertain'})
        rows.append(row)
    diagnostic['trend_fit']={'origin_pc_s':origin,'intercept_adc':fit.intercept if fit else None,
                             'slope_adc_per_s':fit.slope if fit else None}
    counts={m:dict(Counter(r[f'{m}_adc_change'] for r in rows)) for m in ('A','B','C')}
    return rows,dict(baseline=diagnostic,counts=counts,window_count=len(rows),clock_verified=clock_verified)


def read_bounds(path):
    if path.suffix=='.jsonl':
        rows=[json.loads(s) for s in path.read_text(encoding='utf-8').splitlines()]
        return [(r['start_pc_s'],r['end_pc_s']) for r in rows if r.get('type')=='experimental_gsr_window']
    with path.open(newline='',encoding='utf-8-sig') as file:
        return [(float(r['start_pc_s']),float(r['end_pc_s'])) for r in csv.DictReader(file)]


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--baseline',required=True,type=Path)
    parser.add_argument('--task',required=True,type=Path)
    parser.add_argument('--profile',type=Path)
    parser.add_argument('--window-bounds',type=Path,help='optional audit JSONL or fused-window CSV; use identical bounds for fair comparisons')
    parser.add_argument('--settings',type=Path,default=Path(__file__).resolve().parent/'config'/'gsr_baseline_diagnostics.json')
    parser.add_argument('--output-dir',type=Path)
    args=parser.parse_args(argv)
    try:
        settings=DiagnosticSettings(**json.loads(args.settings.read_text(encoding='utf-8-sig')))
        baseline=read_diagnostic_recording(args.baseline)
        task=read_diagnostic_recording(args.task)
        clock=True;clock_warning=None
        try:verify_shared_clock(args.baseline,args.task)
        except ValueError as error:clock=False;clock_warning=str(error)
        rows,summary=compare(baseline,task,settings,clock_verified=clock,
                             bounds=read_bounds(args.window_bounds) if args.window_bounds else None)
        summary['clock_warning']=clock_warning
        inputs=[args.baseline,args.task,args.settings]
        if args.window_bounds:inputs.append(args.window_bounds)
        if args.profile:
            inputs.append(args.profile)
            from experiment_session import load_baseline
            from replay_session import gsr_reference
            from types import SimpleNamespace
            profile=load_baseline(args.profile)
            reference=gsr_reference(args.profile,profile,SimpleNamespace(mode="baseline_comparison"))
            summary['profile_audit']={'saved_raw_summary':profile.gsr_raw_summary,
                'legacy_fused_window_summary':asdict(profile.metrics['mean_gsr_raw']),
                'current_raw_reference_adc':reference.mean,
                'raw_csv_mean_adc':mean_raw(baseline.samples),
                'saved_reference_matches_csv':abs(reference.mean-mean_raw(baseline.samples))<1e-9 if reference.mean is not None else False}
        summary['input_hashes']={str(p.resolve()):hashlib.sha256(p.read_bytes()).hexdigest() for p in inputs}
        folder=args.output_dir or Path(__file__).resolve().parent/'analysis'/('gsr_baseline_comparison_'+datetime.now().strftime('%Y%m%d_%H%M%S_%f'))
        folder.mkdir(parents=True,exist_ok=False)
        with (folder/'windows.csv').open('x',newline='',encoding='utf-8') as file:
            fields=list(rows[0]) if rows else ['start_pc_s','end_pc_s','mean_gsr_raw']
            writer=csv.DictWriter(file,fieldnames=fields);writer.writeheader();writer.writerows(rows)
        (folder/'summary.json').write_text(json.dumps(summary,indent=2,allow_nan=False),encoding='utf-8')
        print(json.dumps({'output':str(folder),'counts':summary['counts'],'warnings':summary['baseline']['warnings'],'clock_warning':clock_warning},indent=2))
        return 0
    except (OSError,ValueError,TypeError,KeyError,csv.Error) as error:
        parser.exit(1,f'Cannot compare baselines: {error}\n')


if __name__=='__main__':raise SystemExit(main())
