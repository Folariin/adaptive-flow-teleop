"""Hardware-free regression tests for the baseline stabilization workflow."""
import csv
import io
import json
import tempfile
import threading
import unittest
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from contextlib import redirect_stdout, redirect_stderr

import tkinter as tk
import gsr_logger
from experiment_controller import ExperimentController
from experiment_session import Session, Stage, Workflow, create_baseline, load_baseline, write_baseline
from gsr_features import Sample
from gsr_stabilization import RollingSignal, StabilitySettings, assess
from live_features import CsvTail
from test_experiment_session import window


def samples(duration=60, slope=0, origin=100):
    return [Sample(origin+i/8, i*125, 500+slope*i/8) for i in range(int(duration*8)+1)]


class SignalTests(unittest.TestCase):
    def test_sixty_seconds_drift_sd_and_configurable_limit(self):
        signal=RollingSignal(StabilitySettings())
        signal.append(samples(59))
        self.assertEqual(signal.update(159)[1]['state'],'insufficient_data')
        signal.append([Sample(160,60000,500)])
        result=signal.update(160)[1]
        self.assertEqual(result['state'],'unstable')  # Deliberate one-second sampling gap.
        for slope, expected in ((0,'stable'),(.1,'stable'),(.2,'unstable'),(-.2,'unstable')):
            signal=RollingSignal(StabilitySettings())
            signal.append(samples(slope=slope))
            result=signal.update(160)[1]
            self.assertEqual(result['state'],expected)
            self.assertAlmostEqual(result['drift_adc_per_s'],slope)
            self.assertIsNotNone(result['sd_adc'])
        signal=RollingSignal(StabilitySettings(max_abs_drift_adc_per_s=.25))
        signal.append(samples(slope=.2))
        self.assertEqual(signal.update(160)[1]['state'],'stable')

    def test_rolls_out_old_drift_and_detects_stale_saturation_and_clock_errors(self):
        signal=RollingSignal(StabilitySettings())
        signal.append(samples(slope=.2))
        signal.append([Sample(160+i/8,60000+i*125,512) for i in range(1,481)])
        self.assertEqual(signal.update(220)[1]['state'],'stable')
        self.assertAlmostEqual(signal.update(220)[1]['drift_adc_per_s'],0)
        self.assertEqual(signal.update(223)[1]['state'],'insufficient_data')
        result=assess([Sample(s.pc_seconds,s.arduino_millis,1023) for s in samples()],StabilitySettings(),160)
        self.assertEqual(result['state'],'unstable')
        self.assertIn('ADC saturation/rail samples.',result['warnings'])
        with self.assertRaises(ValueError):
            signal.append([Sample(221,100,500)])
        for value in (float('nan'),float('inf'),-1):
            with self.assertRaises(ValueError):
                StabilitySettings(max_abs_drift_adc_per_s=value)

    def test_csv_partial_rows_and_real_timestamps(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'gsr_test.csv'
            with path.open('w',newline='') as file:
                writer=csv.writer(file);writer.writerow(gsr_logger.COLUMNS)
                for s in samples():writer.writerow((s.pc_seconds,s.arduino_millis,int(s.raw)))
                file.write('160.125,60125,')
            tail=CsvTail(path,True);tail.stream=RollingSignal(StabilitySettings())
            with patch('live_features.time.perf_counter',return_value=160):
                self.assertEqual(tail.update()[1]['state'],'stable')
            with path.open('a') as file:file.write('501\n')
            with patch('live_features.time.perf_counter',return_value=160.125):
                result=tail.update()[1]
            self.assertEqual(result['latest_adc'],501)
            self.assertEqual(result['latest_pc_s'],160.125)

    def test_profile_preserves_override_and_actual_baseline_quality(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            (root/'gsr_test.csv').write_text('pc_perf_counter_s,arduino_millis,gsr_raw\n100,0,400\n130,30000,500\n160,60000,600\n')
            snapshot={'state':'unstable','settings':asdict(StabilitySettings()),'researcher_override':True,
                      'warnings':['baseline drift at start']}
            (root/'baseline_settings.json').write_text(json.dumps({'duration_seconds':120,'stabilization':snapshot}))
            baseline=create_baseline(Session('TEST','baseline',root),[window(500)]*3)
            self.assertEqual(baseline.stabilization,snapshot)
            self.assertAlmostEqual(baseline.gsr_quality['drift_raw_per_s'],10/3)
            self.assertTrue(any('Researcher' in warning for warning in baseline.gsr_quality_warnings))
            path=root/'baseline_profile.json';write_baseline(path,baseline)
            self.assertEqual(load_baseline(path).stabilization,snapshot)


class RolloverTests(unittest.TestCase):
    def test_handover_preserves_every_sample_without_duplicates(self):
        begin=threading.Event()
        first=(100.,1000,500)
        def incoming():
            yield (100.125,1125,501)
            begin.set()
            yield (100.25,1250,502)
            yield (100.375,1375,503)
            raise KeyboardInterrupt
        stream=incoming();preview=io.StringIO();baseline=io.StringIO()
        next_first=gsr_logger.log_samples(stream,preview,first,rotate_requested=begin)
        with self.assertRaises(KeyboardInterrupt):gsr_logger.log_samples(stream,baseline,next_first)
        preview_rows=list(csv.reader(io.StringIO(preview.getvalue())))
        baseline_rows=list(csv.reader(io.StringIO(baseline.getvalue())))
        self.assertEqual(preview_rows[0],list(gsr_logger.COLUMNS))
        self.assertEqual(baseline_rows[0],preview_rows[0])
        self.assertEqual([row[0] for row in preview_rows[1:]+baseline_rows[1:]],
                         ['100.0','100.125','100.25','100.375'])

    def test_one_port_and_handshake_for_two_csvs_with_original_sidecars(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);preview=root/'stabilization';baseline=root/'baseline'
            connection=MagicMock();connection.__enter__.return_value=connection
            serial=SimpleNamespace(Serial=MagicMock(return_value=connection),SerialException=OSError)
            class Worker:
                def __init__(self,target,args,daemon):self.args=args
                def start(self):self.args[1].set()  # Simulate BEGIN, without EOF yet.
            with (patch.dict('sys.modules',{'serial':serial}),patch('gsr_logger.threading.Thread',Worker),
                  patch('gsr_logger.start_session') as handshake,
                  patch('gsr_logger.session_samples',return_value=iter([(100.125,1125,501),KeyboardInterrupt()])),
                  patch('gsr_logger.wait_for_stable_sampling',return_value=((100.,1000,500),3)),
                  patch('gsr_logger.write_clock_metadata') as clock,
                  patch('gsr_logger.write_acquisition') as acquisition,
                  patch('gsr_logger.log_samples',side_effect=[(100.125,1125,501),KeyboardInterrupt()]) as log,
                  redirect_stdout(io.StringIO()),redirect_stderr(io.StringIO())):
                result=gsr_logger.main(['--output-dir',str(preview),'--baseline-output-dir',str(baseline),'--stop-on-stdin'])
            self.assertEqual(result,0)
            serial.Serial.assert_called_once();handshake.assert_called_once()
            self.assertEqual(log.call_count,2)
            self.assertEqual(clock.call_count,2);self.assertEqual(acquisition.call_count,2)
            self.assertEqual(acquisition.call_args_list[0].args[2],acquisition.call_args_list[1].args[2])
            connection.write.assert_called_once() # STOP only; handshake is mocked.
            self.assertTrue(connection.write.call_args.args[0].startswith(b'STOP,'))
            self.assertIn('rotate_requested',log.call_args_list[0].kwargs)
            self.assertNotIn('rotate_requested',log.call_args_list[1].kwargs)

    def test_stdin_begin_then_eof_and_stabilization_state_transitions(self):
        stop=threading.Event();begin=threading.Event()
        with patch('gsr_logger.sys.stdin',io.StringIO('BEGIN_BASELINE\n')):
            gsr_logger.watch_baseline_stdin(stop,begin)
        self.assertTrue(stop.is_set());self.assertTrue(begin.is_set())
        flow=Workflow();flow.start('baseline',False);flow.move(Stage.STABILIZING)
        flow.move(Stage.RECORDING);flow.move(Stage.STOPPING);flow.move(Stage.AWAITING_XBOX)
        self.assertEqual(flow.stage,Stage.AWAITING_XBOX)


class StabilizationGuiTests(unittest.TestCase):
    def setUp(self):
        self.root=tk.Tk();self.root.withdraw();self.addCleanup(self.root.destroy)
        self.app=ExperimentController(self.root)

    def test_begin_is_disabled_until_stabilizing_and_does_not_restart_port(self):
        app=self.app
        self.assertEqual(str(app.start_baseline['state']),'disabled')
        with tempfile.TemporaryDirectory() as folder:
            app.session=Session('TEST','baseline',Path(folder));app.process=MagicMock()
            app.active_baseline_duration=120;app.workflow.move(Stage.STARTING);app.workflow.move(Stage.STABILIZING)
            snapshot=assess(samples(),StabilitySettings(),160)
            app.show_signal(snapshot)
            with patch('experiment_controller.time.perf_counter',return_value=160),patch('subprocess.Popen') as spawn:
                app.begin_baseline()
            spawn.assert_not_called()
            app.process.stdin.write.assert_called_once_with(b'BEGIN_BASELINE\n')
            self.assertTrue(app.baseline_requested)
            self.assertEqual(str(app.start_baseline['state']),'disabled')
            self.assertIn('stable',app.signal_text.get())
            self.assertFalse(json.loads((Path(folder)/'baseline_settings.json').read_text())['stabilization']['researcher_override'])

    def test_unstable_override_confirmation_and_stale_block(self):
        app=self.app
        with tempfile.TemporaryDirectory() as folder:
            app.session=Session('TEST','baseline',Path(folder));app.process=MagicMock();app.active_baseline_duration=120
            app.workflow.move(Stage.STARTING);app.workflow.move(Stage.STABILIZING)
            app.show_signal(assess(samples(slope=.2),StabilitySettings(),160))
            with patch('experiment_controller.time.perf_counter',return_value=160),patch('experiment_controller.messagebox.askyesno',return_value=False):
                app.begin_baseline()
            app.process.stdin.write.assert_not_called()
            with patch('experiment_controller.time.perf_counter',return_value=163):app.begin_baseline()
            app.process.stdin.write.assert_not_called()
            with patch('experiment_controller.time.perf_counter',return_value=160),patch('experiment_controller.messagebox.askyesno',return_value=True):
                app.begin_baseline()
            settings=json.loads((Path(folder)/'baseline_settings.json').read_text())
            self.assertTrue(settings['stabilization']['researcher_override'])
            self.assertTrue(settings['stabilization']['warnings'])

    def test_preview_timer_does_not_run_and_can_stop_without_xbox_analysis(self):
        app=self.app
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            (root/'stabilization').mkdir()
            (root/'stabilization'/'gsr_preview.csv').write_text('preview remains separate')
            app.session=Session('TEST','baseline',root)
            process=app.process=MagicMock();process.poll.return_value=None
            app.workflow.move(Stage.STARTING);app.workflow.move(Stage.STABILIZING)
            app.active_baseline_duration=120
            with patch('experiment_controller.time.monotonic',return_value=1000):app.poll()
            self.assertIsNone(app.started_at)
            self.assertEqual(app.workflow.stage,Stage.STABILIZING)
            app.stop()
            process.stdin.close.assert_called_once()
            app.capture_finished(0)
            self.assertEqual(app.workflow.stage,Stage.IDLE)
            self.assertFalse((root/'baseline_profile.json').exists())

    def test_baseline_timer_starts_after_new_baseline_csv_appears(self):
        app=self.app
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            app.session=Session('TEST','baseline',root)
            app.process=MagicMock();app.process.poll.return_value=None
            app.workflow.move(Stage.STARTING);app.workflow.move(Stage.STABILIZING)
            app.baseline_requested=True;app.active_baseline_duration=120
            (root/'gsr_baseline.csv').write_text('pc_perf_counter_s,arduino_millis,gsr_raw\n')
            with patch('experiment_controller.time.monotonic',return_value=500),patch.object(app,'start_signal_monitor') as monitor:
                app.poll()
            self.assertEqual(app.started_at,500)
            self.assertEqual(app.workflow.stage,Stage.RECORDING)
            monitor.assert_called_once_with(root)



if __name__=='__main__':unittest.main()
