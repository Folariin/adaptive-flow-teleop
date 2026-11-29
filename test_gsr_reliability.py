"""GSR shape quality gates reliability, never suppressing observed ADC changes."""
import csv
import io
import json
import tempfile
import threading
import unittest
from dataclasses import asdict, replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from experiment_session import Baseline, METRICS, Summary, summarize
from gsr_baseline_quality import DiagnosticSettings, interpretation_quality
from gsr_diagnostics import Recording, inspect_signal
from gsr_features import Sample
from gsr_interpretation import Interpreter, load_rules
from interpretation_outputs import InterpretationOutputs
from live_monitor import XboxSource, monitor_live
from replay_session import baseline_gsr_shape, load_replay
from rule_presets import EXPERIMENTAL,preset_path


def baseline_record(function=lambda t:500):
    return Recording([Sample(100+i/8,i*125,round(function(i/8))) for i in range(961)],0,[],0)


class GsrReliabilityTests(unittest.TestCase):
    def setUp(self):
        self.rules=replace(load_rules(preset_path('gsr',EXPERIMENTAL)),consecutive_windows=1)
        self.settings=DiagnosticSettings()

    def engine(self,recording,settings=None):
        quality,_=inspect_signal(recording)
        return Interpreter(summarize([s.raw for s in recording.samples]),quality,self.rules,
                           baseline_shape=interpretation_quality(recording,settings or self.settings))

    def evaluate(self,engine,delta=10,start=300):
        current=engine.baseline.mean+delta
        samples=[Sample(start+i/8,i*125,current) for i in range(241)]
        return engine.evaluate(start,start+30,current,samples,'Coverage OK')

    def test_shape_failure_reaches_reliability_but_preserves_observations(self):
        recording=baseline_record(lambda t:500+.3*abs(t-60))
        engine=self.engine(recording)
        self.assertAlmostEqual(engine.baseline_quality.drift_raw_per_s,0)
        for delta,expected in ((10,'adc_increased'),(-10,'adc_decreased'),(0,'baseline_like')):
            record=self.evaluate(engine,delta)
            self.assertEqual(record['observed_adc_change'],expected)
            self.assertAlmostEqual(record['difference_adc'],delta)
            self.assertEqual(record['reliability'],'unreliable_provisional')
            self.assertFalse(record['baseline_quality_passed'])
            self.assertFalse(record['confirmed_evidence'])
            self.assertFalse(record['adaptation_eligible'])
            self.assertTrue(record['baseline_shape_quality']['settings'])
        self.assertEqual(self.evaluate(engine)['state'],'lower_arousal_candidate')

    def test_each_shape_check_can_independently_fail(self):
        v=baseline_record(lambda t:500+.3*abs(t-60))
        local=self.engine(v,replace(self.settings,max_abs_overall_drift=1,max_first_last_difference_adc=100,nonmonotonic_turn_adc=100))
        self.assertTrue(any('Short-segment' in w for w in self.evaluate(local)['baseline_quality_warnings']))
        turning=self.engine(v,replace(self.settings,max_abs_overall_drift=1,max_abs_segment_drift=10,max_first_last_difference_adc=100))
        self.assertTrue(any('Non-monotonic' in w for w in self.evaluate(turning)['baseline_quality_warnings']))
        firstlast=self.engine(baseline_record(lambda t:500+.08*t),replace(self.settings,max_abs_segment_drift=10,nonmonotonic_turn_adc=100))
        self.assertTrue(any('First-versus-last' in w for w in self.evaluate(firstlast)['baseline_quality_warnings']))
        # Changes to quality settings affect reliability, not the 5 ADC comparison.
        relaxed=self.engine(v,replace(self.settings,max_abs_overall_drift=1,max_abs_segment_drift=10,max_first_last_difference_adc=100,nonmonotonic_turn_adc=100))
        record=self.evaluate(relaxed)
        self.assertTrue(record['baseline_quality_passed'])
        self.assertEqual(record['tolerance_adc'],5)
        self.assertEqual(record['observed_adc_change'],'adc_increased')

    def test_stable_quality_and_temporal_confirmation_are_not_validated_evidence(self):
        engine=self.engine(baseline_record())
        engine.rules=replace(engine.rules,consecutive_windows=3)
        records=[self.evaluate(engine,start=300+5*i) for i in range(3)]
        self.assertEqual([r['state'] for r in records],['uncertain','uncertain','lower_arousal_candidate'])
        self.assertTrue(records[-1]['baseline_quality_passed'])
        self.assertEqual(records[-1]['reliability'],'provisional_unverified_mapping')
        self.assertEqual(records[-1]['persistence']['confirmed'],'lower_arousal_candidate')
        self.assertFalse(records[-1]['confirmed_evidence'])
        self.assertFalse(records[-1]['adaptation_eligible'])
        failed=engine.evaluate(315,345,510,[],'missing')
        self.assertEqual(failed['observed_adc_change'],'adc_increased')
        self.assertEqual(failed['reliability'],'unreliable_provisional')
        self.assertEqual(failed['state'],'uncertain')

    def test_missing_or_invalid_quality_configuration_fails_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'baseline_profile.json'
            profile=Baseline('TEST','baseline_test',3,{k:Summary(3,500,500,1,1,1) for k in METRICS})
            bad=Path(directory)/'bad.json';bad.write_text('{"max_abs_segment_drift": -1}')
            quality=baseline_gsr_shape(path,profile,bad)
            self.assertFalse(quality['available'])
            self.assertTrue(quality['warnings'])
            quality=baseline_gsr_shape(path,profile)
            self.assertFalse(quality['available'])
        engine=self.engine(baseline_record());engine.baseline_shape=None
        self.assertEqual(self.evaluate(engine)['reliability'],'unreliable_provisional')
        short=interpretation_quality(Recording(baseline_record().samples[:241],0,[],0),self.settings)
        self.assertFalse(short['passed'])
        self.assertTrue(any('Insufficient' in w for w in short['warnings']))

    def test_display_explains_specific_quality_failure(self):
        engine=self.engine(baseline_record(lambda t:500+.3*abs(t-60)))
        outputs=InterpretationOutputs()
        outputs.setup_interpretations(None,SimpleNamespace(error=None),SimpleNamespace(error=None))
        outputs.interpretation=self.evaluate(engine)
        text=outputs.interpretation_text()
        for phrase in ('unreliable_provisional','Short-segment','Non-monotonic','local slopes','experimental limit','Adaptation eligible: NO','adc_increased'):
            self.assertIn(phrase,text)
        self.assertIn('Baseline quality: FAIL',text)
        self.assertIn('unreliable_provisional', '\n'.join(text.splitlines()[:4]))

    def test_live_and_replay_reassess_old_raw_baseline_with_same_rules(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);folder=root/'baseline_test';folder.mkdir();task=root/'task_test';task.mkdir()
            recording=baseline_record(lambda t:500+.3*abs(t-60))
            raw=folder/'gsr_original.csv'
            with raw.open('w',newline='') as file:
                writer=csv.writer(file);writer.writerow(('pc_perf_counter_s','arduino_millis','gsr_raw'))
                writer.writerows((s.pc_seconds,s.arduino_millis,s.raw) for s in recording.samples)
            before=raw.read_bytes()
            summary=summarize([s.raw for s in recording.samples])
            profile=Baseline('TEST','baseline_test',3,{k:Summary(3,500,500,1,1,1) for k in METRICS},
                             gsr_raw_summary=asdict(summary))
            # No cached shape diagnostics: old P004-style profiles must still work.
            profile_path=folder/'baseline_profile.json'
            current=summary.mean+10
            samples=[Sample(300+i/8,i*125,current) for i in range(241)]
            with (patch('replay_session.verify_shared_clock'),
                  patch('replay_session.features.read_recording',return_value=[SimpleNamespace(timestamp=300),SimpleNamespace(timestamp=330)]),
                  patch('replay_session.gsr_features.read_recording',return_value=samples),
                  patch('replay_session.load_baseline',return_value=profile)):
                replay=load_replay(profile_path,task/'gsr_task.csv',task/'xbox.csv',rules_path=preset_path('gsr',EXPERIMENTAL))
            panels=[]
            def recording_worker(directory,baseline,stop,publish,*,on_window,xbox_sources):
                tail=SimpleNamespace(path=task/'gsr_task.csv',error=None,rolling=SimpleNamespace(last_window=(300,330,samples)))
                with patch('live_monitor.time.perf_counter',return_value=330):
                    on_window('gsr',tail,('Coverage OK',{'mean_gsr_raw':current}))
                publish({'gsr':'Coverage OK','xbox':'Waiting for recording.'})
            with patch('live_monitor.monitor_task',side_effect=recording_worker):
                monitor_live(task,profile_path,profile,threading.Event(),panels.append,XboxSource(),gsr_rules_path=preset_path('gsr',EXPERIMENTAL))
            rows=[json.loads(line) for line in (task/'live_gsr_interpretation.jsonl').read_text().splitlines()]
            expected=replay.interpreter.evaluate(300,330,current,samples,'Coverage OK')
            for key in ('baseline_shape_quality','baseline_quality_warnings','reliability','confirmed_evidence','adaptation_eligible','observed_adc_change'):
                self.assertEqual(rows[1][key],expected[key])
            self.assertEqual(rows[1]['reliability'],'unreliable_provisional')
            self.assertIn('Non-monotonic',panels[0]['gsr_interpretation'])
            self.assertEqual(raw.read_bytes(),before)


if __name__=='__main__':unittest.main()
