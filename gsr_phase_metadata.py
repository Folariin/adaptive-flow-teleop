"""GSR phase/sample bounds and verified inter-recording gaps; no signal changes."""
import csv
import json
import math
from pathlib import Path
from recording_clock import verify_shared_clock
from gsr_acquisition import read_acquisition


def sample_bounds(path):
    first=last=None;count=0
    with Path(path).open(newline='',encoding='utf-8-sig') as file:
        reader=csv.DictReader(file,strict=True)
        required=('pc_perf_counter_s','arduino_millis','gsr_raw')
        if not reader.fieldnames or len(reader.fieldnames)!=len(set(reader.fieldnames)) or not set(required)<=set(reader.fieldnames):
            raise ValueError('Invalid GSR CSV header for phase bounds.')
        for row in reader:
            if None in row:raise ValueError('Malformed GSR CSV row in phase bounds.')
            pc=float(row[required[0]]);arduino=int(row[required[1]]);raw=int(row[required[2]])
            if not math.isfinite(pc) or not 0<=arduino<=0xffffffff or not 0<=raw<=1023 or (last and pc<=last[0]):
                raise ValueError('Invalid GSR sample while determining phase bounds.')
            sample=(pc,arduino,raw);first=first or sample;last=sample;count+=1
    if first is None:raise ValueError('No valid GSR samples for phase bounds.')
    return dict(first_sample=first,last_sample=last,sample_count=count)


def calculate_gap(baseline_path,task_path,task_first_sample=None):
    result=dict(status='unavailable',baseline_csv=str(baseline_path) if baseline_path else None,
                task_csv=str(task_path),sample_gap_s=None,continuous_acquisition=False,
                between_phase_samples_recorded=False,warnings=[])
    try:
        if baseline_path is None:raise ValueError('No unique baseline recording was identified.')
        base=sample_bounds(baseline_path)
        first=task_first_sample or sample_bounds(task_path)['first_sample']
        result.update(baseline_last_sample_pc_s=base['last_sample'][0],task_first_sample_pc_s=first[0])
        def participant(path):
            for folder in Path(path).resolve().parents:
                if folder.name.startswith(('task_','baseline_')) and folder.parent.parent.name=='participants':
                    return folder.parent.name
        left,right=participant(baseline_path),participant(task_path)
        if left and right and left!=right:raise ValueError('Baseline and task belong to different participants.')
        verify_shared_clock(Path(baseline_path),Path(task_path))
        gap=first[0]-base['last_sample'][0]
        if gap<0:raise ValueError('Task starts before the selected baseline recording ends.')
        base_acq=read_acquisition(Path(baseline_path));task_acq=read_acquisition(Path(task_path))
        if not isinstance(base_acq,dict) or not isinstance(task_acq,dict):
            raise ValueError('Invalid acquisition metadata for phase gap.')
        a,b=base_acq.get('serial_session_id'),task_acq.get('serial_session_id')
        result.update(status='verified_sample_gap',sample_gap_s=gap,
                      baseline_acquisition_session=a,task_acquisition_session=b,
                      same_acquisition_session=(a==b) if a and b else None)
        result['warnings'].append('Gap is first task sample minus last baseline sample, not exact port-closed time. No between-phase samples are available; no interpolation was applied.')
    except (OSError,ValueError,TypeError,KeyError,csv.Error) as error:
        result['warnings'].append(str(error))
    return result


class PhaseMetadata:
    def __init__(self,path,participant,experiment_session,phase,acquisition_session,baseline_dir=None):
        self.path=Path(path);self.count=0;self.first=self.last=None
        self.participant=participant;self.experiment_session=experiment_session
        self.phase=phase;self.acquisition_session=acquisition_session
        self.baseline_dir=Path(baseline_dir) if baseline_dir else None

    def observe(self,sample):
        self.first=self.first or sample;self.last=sample;self.count+=1

    def save(self,closed_pc_s,outcome):
        record=dict(schema_version=1,participant_id=self.participant,experiment_session=self.experiment_session,
            phase=self.phase,acquisition_session=self.acquisition_session,csv=str(self.path),
            first_sample_pc_s=self.first[0] if self.first else None,last_sample_pc_s=self.last[0] if self.last else None,
            first_arduino_millis=self.first[1] if self.first else None,last_arduino_millis=self.last[1] if self.last else None,
            sample_count=self.count,file_closed_pc_s=closed_pc_s,outcome=outcome,
            bounds_definition='Original first/last successfully written sample timestamps, not inferred phase-command times.')
        if self.phase=='task':
            paths=list(self.baseline_dir.glob('gsr_*.csv')) if self.baseline_dir else []
            record['baseline_to_task_gap']=calculate_gap(paths[0] if len(paths)==1 else None,self.path,self.first) if self.first else dict(status='unavailable',sample_gap_s=None,warnings=['No task samples written.'])
        target=self.path.with_suffix('.phase.json')
        if target.exists():raise FileExistsError(f'Phase metadata already exists: {target}')
        temporary=target.with_suffix('.json.tmp')
        with temporary.open('x',encoding='utf-8') as file:json.dump(record,file,indent=2,allow_nan=False)
        temporary.replace(target)
        return record
