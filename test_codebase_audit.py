"""Focused regression tests for confirmed issues found in the codebase audit."""
import csv
import io
import json
import tempfile
import threading
import unittest
from dataclasses import asdict,replace
from pathlib import Path
from unittest.mock import patch

import features
import gsr_features
from experiment_session import Baseline,METRICS,Session,Summary,analyze_session,archive_xbox,load_baseline,write_baseline,write_csv
from fuse_features import fuse_recordings,gsr_bad_gaps
from gsr_diagnostics import read_diagnostic_recording
from gsr_interpretation import Interpreter as GsrInterpreter,Rules as GsrRules
from joystick_interpretation import Interpreter as JoystickInterpreter,Rules as JoystickRules
from live_monitor import XboxSource,monitor_live
from recording_clock import metadata_path
from replay_session import load_replay
from session_validation import validate_association


def profile(participant='P009',session='baseline_test'):
    summary=Summary(3,500,500,1,1,1)
    return Baseline(participant,session,3,dict.fromkeys(METRICS,summary),gsr_raw_summary=asdict(summary))


class AssociationTests(unittest.TestCase):
    def test_wrong_participant_session_and_baseline_snapshot_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)/'participants'
            task=root/'P009'/'task_current';task.mkdir(parents=True)
            other=root/'P008'/'task_other';other.mkdir(parents=True)
            baseline=profile();write_baseline(task/'baseline_used.json',baseline)
            with self.assertRaisesRegex(ValueError,'participant mismatch'):
                validate_association('P009',[other/'gsr.csv'],baseline=baseline)
            with self.assertRaisesRegex(ValueError,'different experiment sessions'):
                second=root/'P009'/'task_second';second.mkdir()
                validate_association('P009',[task/'gsr.csv',second/'xbox.csv'],baseline=baseline)
            with self.assertRaisesRegex(ValueError,'baseline snapshot'):
                validate_association('P009',[task/'gsr.csv'],baseline=replace(baseline,session='baseline_other'))
            self.assertEqual(validate_association('P009',[task/'gsr.csv'],baseline=baseline),[])
            self.assertTrue(validate_association('P009',[Path(directory)/'external.csv'],baseline=baseline))

    def test_replay_checks_association_before_rule_initialization(self):
        with tempfile.TemporaryDirectory() as directory:
            task=Path(directory)/'participants'/'P008'/'task_wrong';task.mkdir(parents=True)
            with (patch('replay_session.verify_shared_clock'),patch('replay_session.features.read_recording'),
                  patch('replay_session.gsr_features.read_recording'),patch('replay_session.load_baseline',return_value=profile()),
                  patch('replay_session.load_rules') as rules):
                with self.assertRaisesRegex(ValueError,'participant mismatch'):
                    load_replay(Path('profile'),task/'gsr.csv',task/'xbox.csv',rules_path=Path('rules'))
                rules.assert_not_called()

    def test_analyze_rejects_wrong_baseline_before_archiving_or_outputs(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);(root/'gsr_test.csv').write_text('raw unchanged')
            with patch('experiment_session.archive_xbox') as archive:
                with self.assertRaisesRegex(ValueError,'participant'):
                    analyze_session(Session('P009','task',root),root/'xbox.csv',profile('P008'),lambda _:None)
                archive.assert_not_called()
                self.assertFalse((root/'fused_features.csv').exists())


class BaselineValidationTests(unittest.TestCase):
    def test_corrupt_raw_summary_identifiers_and_iqr_fail_cleanly(self):
        original=asdict(profile())
        mutations=[lambda d:d.update(session='../baseline_other'),lambda d:d.update(window_count=True),
                   lambda d:d.update(schema_version=True),
                   lambda d:d['gsr_raw_summary'].update(mad=-1),lambda d:d['gsr_raw_summary'].update(mean=float('nan')),
                   lambda d:d['gsr_raw_summary'].update(count=True),lambda d:d['gsr_raw_summary'].update(count=1),
                   lambda d:d['metrics']['mean_gsr_raw'].update(iqr=float('inf'))]
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'profile.json'
            for mutate in mutations:
                data=json.loads(json.dumps(original));mutate(data);path.write_text(json.dumps(data))
                with self.assertRaisesRegex(ValueError,'Cannot load baseline'):load_baseline(path)
            path.write_text(json.dumps(original));self.assertEqual(load_baseline(path),profile())

    def test_known_directory_identity_is_verified(self):
        with tempfile.TemporaryDirectory() as directory:
            folder=Path(directory)/'participants'/'P008'/'baseline_test';folder.mkdir(parents=True)
            write_baseline(folder/'baseline_profile.json',profile('P009'))
            with self.assertRaisesRegex(ValueError,'participant'):
                load_baseline(folder/'baseline_profile.json')


class InputValidationTests(unittest.TestCase):
    def test_duplicate_and_extra_columns_not_silently_ignored(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'gsr.csv'
            for text in ('pc_perf_counter_s,arduino_millis,gsr_raw,gsr_raw\n100,0,500,501\n',
                         'pc_perf_counter_s,arduino_millis,gsr_raw\n100,0,500,501\n'):
                path.write_text(text)
                with self.assertRaises(ValueError):gsr_features.read_recording(path)
            path.write_text('pc_perf_counter_s,arduino_millis,gsr_raw\n100,0,500\n100.125,125,501,extra\n100.25,250,502\n')
            diagnostic=read_diagnostic_recording(path)
            self.assertEqual(diagnostic.invalid_rows,1)
            self.assertEqual(diagnostic.invalid_times,[100.125])
            self.assertEqual([s.raw for s in diagnostic.samples],[500,502])
        header=','.join(features.REQUIRED_COLUMNS)
        with self.assertRaises(ValueError):features.read_samples(io.StringIO(header+',perf_counter_s\n100,0,0,0,0,0,0,0,0,101\n'))
        with self.assertRaises(ValueError):features.read_samples(io.StringIO(header+'\n100,0,0,0,0,0,0,0,0,extra\n'))

    def test_invalid_processed_axes_triggers_and_buttons_rejected(self):
        for index,value in ((1,1.1),(5,-.1),(6,1.1),(7,.5),(8,2)):
            row=[100,0,0,0,0,0,0,0,0];row[index]=value
            data=io.StringIO();writer=csv.writer(data);writer.writerow(features.REQUIRED_COLUMNS);writer.writerow(row);data.seek(0)
            with self.assertRaises(ValueError):features.read_samples(data)

    def test_empty_fusion_inputs_have_actionable_errors(self):
        self.assertEqual(gsr_bad_gaps([]),[])
        with self.assertRaisesRegex(ValueError,'GSR recording contains no samples'):fuse_recordings([],[])


class RecoveryTests(unittest.TestCase):
    def test_live_worker_initialization_error_reaches_ui(self):
        updates=[]
        with patch('live_monitor.gsr_reference',side_effect=ValueError('invalid raw baseline')):
            monitor_live(Path('task'),Path('baseline.json'),profile(),threading.Event(),updates.append,XboxSource())
        self.assertEqual(len(updates),1)
        self.assertEqual(updates[0]['gsr_interpretation'],'No valid prediction')
        self.assertIn('invalid raw baseline',updates[0]['monitor_warnings'])

    def test_interrupted_write_preserves_existing_result_and_retry_succeeds(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'result.csv';path.write_text('prior result\n')
            def interrupted():
                yield (1,)
                raise OSError('disk error')
            with self.assertRaises(OSError):write_csv(path,['value'],interrupted())
            self.assertEqual(path.read_text(),'prior result\n')
            write_csv(path,['value'],[(2,)])
            self.assertEqual(path.read_text().splitlines(),['value','2'])

    def test_missing_clock_archive_can_be_retried_without_overwriting_raw(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);session_dir=root/'baseline_new';session_dir.mkdir()
            raw=root/'controller.csv';raw.write_text('raw unchanged')
            session=Session('P009','baseline',session_dir)
            with self.assertRaises(FileNotFoundError):archive_xbox(raw,session)
            metadata_path(raw).write_text('{}')
            archived=archive_xbox(raw,session)
            self.assertEqual(archived.read_text(),'raw unchanged')
            self.assertEqual(raw.read_text(),'raw unchanged')

    def test_legacy_streaks_reset_completely_after_stale_input(self):
        from test_experimental_heuristics import ExperimentalHeuristicsTests
        fixtures=ExperimentalHeuristicsTests();fixtures.setUp()
        gsr=GsrInterpreter(fixtures.summary,fixtures.quality,replace(fixtures.gsr_rules,mode='conservative',baseline_band_abs_z=.5))
        fixtures.gsr(gsr,-2,100);fixtures.gsr(gsr,-2,105)
        self.assertEqual(gsr.streak,2);gsr.reset_persistence()
        self.assertEqual(fixtures.gsr(gsr,-2,110)['state'],'uncertain')
        joystick=JoystickInterpreter(fixtures.baselines,replace(fixtures.joystick_rules,mode='conservative',baseline_band_abs_z=.5))
        fixtures.joystick(joystick,(3,3,3),100);fixtures.joystick(joystick,(3,3,3),105)
        self.assertEqual(joystick.pattern_streak,2);joystick.reset_persistence()
        result=fixtures.joystick(joystick,(3,3,3),110)
        self.assertEqual(result['state'],'uncertain');self.assertEqual(joystick.pattern_streak,1)
        self.assertFalse(result['confirmed_evidence']);self.assertFalse(result['adaptation_eligible'])


if __name__=='__main__':unittest.main()
