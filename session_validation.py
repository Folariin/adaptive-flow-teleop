"""Verify available participant/session metadata without inventing legacy identity."""
from pathlib import Path


def recording_context(path):
    for folder in Path(path).resolve().parents:
        if folder.name.startswith(('task_','baseline_')):
            snapshot=folder/'baseline_used.json'
            if folder.parent.parent.name=='participants' or snapshot.is_file():
                return folder
    return None


def validate_association(participant, paths, *, baseline=None, expected_session=None):
    from experiment_session import load_baseline
    warnings=[];sessions=set()
    for path in paths:
        folder=recording_context(path)
        if folder is None:
            warnings.append(f'Participant/session identity unavailable for {Path(path).name}; verify the selected external recording manually.')
            continue
        if folder.parent.parent.name=='participants' and folder.parent.name!=participant:
            raise ValueError(f'Recording participant mismatch: {folder.parent.name} versus {participant}.')
        if expected_session is not None and folder.name!=expected_session:
            raise ValueError(f'Recording session mismatch: {folder.name} versus {expected_session}.')
        sessions.add(folder.resolve())
        snapshot=folder/'baseline_used.json'
        if snapshot.is_file():
            saved=load_baseline(snapshot)
            if saved.participant_id!=participant:
                raise ValueError('Recording baseline snapshot belongs to another participant.')
            if baseline is not None and (saved.session!=baseline.session or saved.metrics!=baseline.metrics
                                        or saved.gsr_raw_summary!=baseline.gsr_raw_summary):
                raise ValueError('Selected baseline does not match the task baseline snapshot.')
    if len(sessions)>1:
        raise ValueError('Selected recordings belong to different experiment sessions.')
    return list(dict.fromkeys(warnings))
