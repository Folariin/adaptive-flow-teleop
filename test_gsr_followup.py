"""Regression tests for phase metadata, estimator diagnostics and baseline sweeps."""
import csv
import io
import json
import tempfile
import threading
import unittest
from contextlib import redirect_stdout,redirect_stderr
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock,patch

import features
import gsr_logger
from fuse_features import fuse_recordings
from gsr_baseline_quality import DiagnosticSettings
from gsr_diagnostics import Recording
from gsr_features import Sample
from gsr_followup_analysis import PAIR,TASK_STATS,threshold_rates,xbox_windows,investigate_gap
from gsr_phase_metadata import PhaseMetadata,calculate_gap
from gsr_reference_evaluation import evaluate
from gsr_interpretation import load_rules
from recording_clock import CLOCK_SOURCE,metadata_path
from rule_presets import preset_path,EXPERIMENTAL


def raw(path,samples):
    with path.open('w',newline='') as file:
        writer=csv.writer(file);writer.writerow(gsr_logger.COLUMNS);writer.writerows(samples)


def clock(path,host='test',origin=1000):
    metadata_path(path).write_text(json.dumps({'source':CLOCK_SOURCE,'host':host,'origin_unix_s':origin}))


def baseline():
    return Recording([Sample(100+i/8,i*125,500) for i in range(961)],0,[],0)


class PhaseMetadataTests(unittest.TestCase):
    def test_gap_verified_only_on_compatible_clocks_and_sources_unchanged(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);b=root/'baseline.csv';t=root/'task.csv'
            raw(b,[(80,0,500),(90,10000,501)]);raw(t,[(100,0,502),(100.125,125,503)])
            clock(b);clock(t);before=(b.read_bytes(),t.read_bytes())
            gap=calculate_gap(b,t)
            self.assertEqual(gap['sample_gap_s'],10)
            self.assertEqual(gap['status'],'verified_sample_gap')
            self.assertFalse(gap['between_phase_samples_recorded'])
            clock(t,origin=2000)
            self.assertIsNone(calculate_gap(b,t)['sample_gap_s'])
            metadata_path(t).unlink()
            self.assertEqual(calculate_gap(b,t)['status'],'unavailable')
            self.assertEqual(before,(b.read_bytes(),t.read_bytes()))

    def test_rollover_callback_has_no_lost_or_duplicate_samples(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);a=PhaseMetadata(root/'preview.csv','TEST','baseline_test','stabilization','session')
            b=PhaseMetadata(root/'baseline.csv','TEST','baseline_test','baseline','session')
            event=threading.Event()
            def source():
                yield (100.125,125,501)
                event.set();yield (100.25,250,502)
                yield (100.375,375,503)
                raise KeyboardInterrupt
            stream=source();preview=io.StringIO();base=io.StringIO()
            next_sample=gsr_logger.log_samples(stream,preview,(100,0,500),rotate_requested=event,on_sample=a.observe)
            with self.assertRaises(KeyboardInterrupt):gsr_logger.log_samples(stream,base,next_sample,on_sample=b.observe)
            first=a.save(101,'rollover');second=b.save(102,'stopped')
            self.assertEqual(first['sample_count']+second['sample_count'],4)
            self.assertEqual((first['last_sample_pc_s'],second['first_sample_pc_s']),(100.125,100.25))
            self.assertEqual(first['acquisition_session'],second['acquisition_session'])
            self.assertEqual(second['participant_id'],'TEST')
            with self.assertRaises(FileExistsError):b.save(103,'stopped')

    def test_logger_finalizes_metadata_on_stop_and_disconnect_without_hardware(self):
        for failure,expected,outcome,metadata_failure in ((KeyboardInterrupt(),0,'stopped',False),(OSError('disconnected'),1,'error',False),(KeyboardInterrupt(),0,'stopped',True)):
            with self.subTest(outcome=outcome),tempfile.TemporaryDirectory() as folder:
                root=Path(folder);base=root/'baseline';base.mkdir();task=root/'task';task.mkdir()
                b=base/'gsr_base.csv';raw(b,[(80,0,500),(90,10000,501)]);clock(b)
                connection=MagicMock();connection.__enter__.return_value=connection
                serial=SimpleNamespace(Serial=MagicMock(return_value=connection),SerialException=OSError)
                def incoming():
                    yield (100.125,1125,501)
                    raise failure
                errors=io.StringIO()
                original_save=PhaseMetadata.save
                def save_after_stop(tracker,*args):
                    connection.write.assert_called_once()
                    return original_save(tracker,*args)
                metadata_context=patch.object(PhaseMetadata,'save',side_effect=OSError('metadata disk error')) if metadata_failure else patch.object(PhaseMetadata,'save',autospec=True,side_effect=save_after_stop)
                with (metadata_context,patch.dict('sys.modules',{'serial':serial}),patch('gsr_logger.time.sleep'),
                      patch('gsr_logger.start_session'),patch('gsr_logger.session_samples',return_value=incoming()),
                      patch('gsr_logger.wait_for_stable_sampling',return_value=((100,1000,500),3)),
                      patch('gsr_logger.write_clock_metadata',side_effect=clock),
                      redirect_stdout(io.StringIO()),redirect_stderr(errors)):
                    status=gsr_logger.main(['--output-dir',str(task),'--participant-id','TEST','--experiment-session','task_test',
                        '--phase','task','--baseline-dir',str(base)])
                self.assertEqual(status,expected);serial.Serial.assert_called_once()
                connection.write.assert_called_once();self.assertTrue(connection.write.call_args.args[0].startswith(b'STOP,'))
                csv_path=next(task.glob('*.csv'))
                if metadata_failure:
                    with csv_path.open(newline='') as file:
                        self.assertEqual(len(list(csv.DictReader(file))),2)
                    self.assertIn('could not save phase metadata',errors.getvalue())
                    self.assertFalse(csv_path.with_suffix('.phase.json').exists())
                    continue
                metadata=json.loads(csv_path.with_suffix('.phase.json').read_text())
                self.assertEqual(metadata['outcome'],outcome)
                self.assertEqual(metadata['sample_count'],2)
                self.assertEqual(metadata['baseline_to_task_gap']['sample_gap_s'],10)
                with csv_path.open(newline='') as file:
                    self.assertEqual(len(list(csv.DictReader(file))),2)

    def test_bad_acquisition_metadata_does_not_fabricate_gap(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);b=root/'b.csv';t=root/'t.csv';raw(b,[(1,0,500)]);raw(t,[(2,0,500)])
            clock(b);clock(t);b.with_suffix('.acquisition.json').write_text('[]')
            report=calculate_gap(b,t)
            self.assertEqual(report['status'],'unavailable');self.assertIsNone(report['sample_gap_s'])


    def test_controller_supplies_phase_and_gap_metadata_arguments_without_robot(self):
        import tkinter as tk
        from experiment_controller import ExperimentController
        from experiment_session import Session,Baseline,METRICS,Summary
        with tempfile.TemporaryDirectory() as folder:
            root=tk.Tk();root.withdraw()
            try:
                with patch('experiment_controller.ExperimentController.capture_environment_error',return_value=None):
                    app=ExperimentController(root)
                app.participant.set('TEST')
                directory=Path(folder)/'task_test';directory.mkdir()
                summary=Summary(3,500,500,1,1,1)
                app.baseline=(Path(folder)/'baseline_test'/'baseline_profile.json',
                              Baseline('TEST','baseline_test',3,dict.fromkeys(METRICS,summary)))
                with (patch('experiment_controller.Session.create',return_value=Session('TEST','task',directory)),
                      patch('experiment_controller.subprocess.Popen') as process,
                      patch('experiment_controller.threading.Thread')):
                    app.start('task')
                command=process.call_args.args[0]
                for flag,value in (('--participant-id','TEST'),('--experiment-session','task_test'),('--phase','task'),
                                   ('--baseline-dir',str(Path(folder)/'baseline_test'))):
                    self.assertEqual(command[command.index(flag)+1],value)
                self.assertNotIn('xbox_controller.py',command)
            finally:root.destroy()


class OfflineFollowupTests(unittest.TestCase):
    def setUp(self):
        self.rules=load_rules(preset_path('gsr',EXPERIMENTAL));self.settings=DiagnosticSettings()

    def test_median_pair_changes_only_diagnostic_estimator(self):
        samples=[Sample(300+i/8,i*125,1000 if i<12 else 500) for i in range(241)]
        target=Recording(samples,0,[],0)
        rows,_=evaluate(baseline(),target,[(300,330)],self.settings,self.rules,configurations=PAIR,task_statistics=TASK_STATS)
        a,b=rows
        self.assertEqual(a['predicted_category'],'LOW candidate')
        self.assertEqual(b['predicted_category'],'BASELINE-LIKE')
        self.assertEqual(b['task_window_median_adc'],500)
        self.assertAlmostEqual(a['task_window_mean_adc'],500+6000/241)
        self.assertEqual(a['task_window_mean_adc'],b['task_window_mean_adc'])
        self.assertEqual(self.rules.adc_tolerance,5)
        self.assertTrue(all(not row['adaptation_eligible'] for row in rows))

    def test_sweep_inclusive_threshold_and_disjoint_training(self):
        source=baseline();source.samples=[s._replace(raw=503 if s.pc_seconds>=160 else 500) for s in source.samples]
        rows,windows=threshold_rates(source,self.settings,self.rules,'TEST','baseline_test')
        half=[r for r in rows if r['split']=='heldout_second_half']
        self.assertEqual([r['threshold_adc'] for r in half],list(range(1,11)))
        self.assertTrue(all(r['evaluated_windows']==7 for r in half))
        self.assertEqual([r['combined_candidate_percent'] for r in half],[100,100,0,0,0,0,0,0,0,0])
        self.assertTrue(all(r['reference_last_pc_s']<min(w['start_pc_s'] for w in windows if w['phase']==r['split']) for r in rows))
        self.assertTrue(all(not r['reference_quality_passed'] for r in half))

    def test_xbox_only_can_recover_gsr_gap_windows_without_changing_features(self):
        xbox=[features.Sample(i/20,(.2,0,0,0),False) for i in range(1301)]
        gsr=[Sample(i/8,i*125,500) for i in range(521) if not 10<=i/8<=10.375]
        xwindows=xbox_windows(xbox);fused=fuse_recordings(xbox,gsr,lambda _:None)
        self.assertGreater(len(xwindows),len(fused))
        self.assertEqual(len(xwindows),8)
        self.assertEqual(len(xbox_windows(xbox,(0,65))),8)
        self.assertAlmostEqual(xwindows[0][2].input_roughness,0)

    def test_gap_investigation_reports_bounds_without_asserting_cause(self):
        with tempfile.TemporaryDirectory() as folder:
            task=Path(folder);(task/'xbox').mkdir()
            with (task/'xbox'/'x.csv').open('w',newline='') as file:
                writer=csv.writer(file);writer.writerow(features.REQUIRED_COLUMNS)
                for i in range(1301):
                    if i in (541,542):continue
                    writer.writerow((i/20,.2,0,0,0,0,0,0,0))
            raw(task/'gsr_test.csv',[(i/8,i*125,500) for i in range(521)])
            result=investigate_gap(task);gap=result['gaps'][0]
            self.assertAlmostEqual(gap['duration_s'],.15)
            self.assertEqual(len(gap['affected_fused_windows']),6)
            self.assertIn('Undetermined',result['cause'])
            self.assertAlmostEqual(result['expected_interval_s'],1/30)


if __name__=='__main__':unittest.main()
