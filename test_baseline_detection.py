"""Boundary, quality, persistence and shared-display tests for comparison mode."""
import json
import unittest
from dataclasses import replace
from types import SimpleNamespace
from pathlib import Path
import test_experimental_heuristics as fixtures
from gsr_interpretation import Interpreter as GSR, load_rules
from joystick_interpretation import Interpreter as Xbox, load_configuration
from interpretation_outputs import InterpretationOutputs
from rule_presets import preset_path, EXPERIMENTAL


class BaselineComparisonTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.ExperimentalHeuristicsTests()
        self.fixture.setUp()
        self.gsr_rules = load_rules(preset_path('gsr', EXPERIMENTAL))
        self.xbox_rules, _ = load_configuration(preset_path('joystick', EXPERIMENTAL))

    def test_adc_boundaries_and_directions(self):
        for delta, observed, candidate in ((-5,'baseline_like','baseline_like'),(5,'baseline_like','baseline_like'),
                (-5.01,'adc_decreased','higher_arousal_candidate'),(5.01,'adc_increased','lower_arousal_candidate'),(0,'baseline_like','baseline_like')):
            engine = GSR(self.fixture.summary, self.fixture.quality, replace(self.gsr_rules, consecutive_windows=1))
            record = self.fixture.gsr(engine, delta / 10)
            self.assertEqual(record['observed_adc_change'], observed)
            self.assertEqual(record['state'], candidate)
            json.dumps(record, allow_nan=False)

    def test_drifty_baseline_remains_visible_and_provisional(self):
        quality = replace(self.fixture.quality, drift_raw_per_s=.2)
        engine = GSR(self.fixture.summary, quality, replace(self.gsr_rules, consecutive_windows=1))
        record = self.fixture.gsr(engine, -1)
        self.assertEqual(record['observed_adc_change'], 'adc_decreased')
        self.assertEqual(record['reliability'], 'unreliable_provisional')
        self.assertTrue(record['baseline_quality_warnings'])
        self.assertEqual(record['state'], 'higher_arousal_candidate')

    def test_joystick_patterns_and_zero_variance_floor(self):
        for scores, expected in (((3,3,0),'higher_arousal_candidate'),((-3,-3,0),'lower_arousal_candidate'),
                                 ((0,0,0),'baseline_like'),((3,-3,0),'uncertain')):
            engine = Xbox(self.fixture.baselines, replace(self.xbox_rules, consecutive_windows=1))
            record = self.fixture.joystick(engine, scores)
            self.assertEqual(record['state'], expected)
            self.assertEqual(sum(record['support_counts'].values()),3)
            self.assertNotIn('idle_percent',record['voting_metrics'])
        baselines = {k: replace(v,stddev=0) for k,v in self.fixture.baselines.items()}
        engine = Xbox(baselines, replace(self.xbox_rules, consecutive_windows=1))
        record = self.fixture.joystick(engine,(0,0,0))
        self.assertEqual(record['state'],'baseline_like')
        self.assertEqual(record['features']['movement_variability']['tolerance'],.05)

    def test_missing_data_and_three_window_persistence(self):
        engine = GSR(self.fixture.summary,self.fixture.quality,self.gsr_rules)
        records = [self.fixture.gsr(engine,-1,100+5*i) for i in range(3)]
        self.assertEqual([r['state'] for r in records],['uncertain','uncertain','higher_arousal_candidate'])
        self.assertEqual(records[1]['persistence']['consecutive_windows'],2)
        self.assertEqual(records[1]['proposed_state'],'higher_arousal_candidate')
        missing = engine.evaluate(115,145,None,[],'missing')
        self.assertEqual(missing['state'],'uncertain')
        engine = Xbox(self.fixture.baselines,self.xbox_rules)
        self.assertEqual(self.fixture.joystick(engine,(3,3,0),valid=False)['state'],'uncertain')
        self.assertEqual([self.fixture.joystick(engine,(3,3,0),100+5*i)['state'] for i in range(3)],
                         ['uncertain','uncertain','higher_arousal_candidate'])

    def test_display_and_audit_content(self):
        out=InterpretationOutputs()
        out.setup_interpretations(None,SimpleNamespace(error=None),SimpleNamespace(error=None))
        engine=GSR(self.fixture.summary,self.fixture.quality,self.gsr_rules)
        out.interpretation=self.fixture.gsr(engine,-1)
        text=out.interpretation_text()
        for phrase in ('adc_decreased','tolerance','pending 1/3','provisional'):
            self.assertIn(phrase,text)
        out.joystick_interpretation=self.fixture.joystick(Xbox(self.fixture.baselines,self.xbox_rules),(3,3,0))
        self.assertIn('Supporting voting features',out.joystick_interpretation_text())
        self.assertIn('baseline=',out.joystick_interpretation_text())



    def test_unknown_direction_mapping_and_context(self):
        engine=GSR(self.fixture.summary,self.fixture.quality,replace(self.gsr_rules,direction='unknown'))
        record=self.fixture.gsr(engine,-1)
        self.assertEqual(record['state'],'uncertain')
        self.assertEqual(record['observed_adc_change'],'adc_decreased')
        engine=Xbox(self.fixture.baselines,replace(self.xbox_rules,mapping_evidence=''))
        self.assertEqual(self.fixture.joystick(engine,(3,3,0))['state'],'uncertain')
        engine=Xbox(self.fixture.baselines,replace(self.xbox_rules,mapping_context={'difficulty':'hard'}))
        self.assertEqual(self.fixture.joystick(engine,(3,3,0))['state'],'uncertain')

    def test_raw_baseline_summary_and_legacy_profile_compatibility(self):
        import tempfile
        from experiment_session import Session, create_baseline, write_baseline, load_baseline
        from test_experiment_session import window
        from replay_session import gsr_reference
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)
            (path/'gsr_test.csv').write_text('pc_perf_counter_s,arduino_millis,gsr_raw\n100,0,400\n120,20000,500\n140,40000,600\n')
            (path/'baseline_settings.json').write_text('{"duration_seconds":120}')
            profile = create_baseline(Session('P003','baseline',path),[window(450),window(450),window(450)])
            self.assertEqual(profile.gsr_raw_summary['mean'],500)
            self.assertAlmostEqual(profile.gsr_raw_summary['stddev'],(20000/3)**.5)
            self.assertAlmostEqual(profile.gsr_quality['drift_raw_per_s'],5)
            self.assertEqual(profile.requested_duration_seconds,120)
            target=path/'baseline_profile.json'
            write_baseline(target,profile)
            loaded=load_baseline(target)
            self.assertEqual(gsr_reference(target,loaded,self.gsr_rules).mean,500)
            self.assertEqual(gsr_reference(target,loaded,replace(self.gsr_rules,mode='experimental_heuristic')).mean,450)

    def test_replay_matches_direct_window_calculations(self):
        import features
        from experiment_session import Baseline, METRICS
        from replay_session import ReplaySession
        xbox=[fixtures.XboxSample(100+i/16, (.2 if i%2 else -.2,0,0,0),False) for i in range(641)]
        gsr=self.fixture.gsr_samples(490,100)+[fixtures.Sample(130+i/8,30000+i*125,490) for i in range(1,81)]
        profile=Baseline('P003','synthetic',5,dict(self.fixture.baselines,mean_gsr_raw=self.fixture.summary))
        replay=ReplaySession(xbox,gsr,profile,GSR(self.fixture.summary,self.fixture.quality,self.gsr_rules),
                             joystick_interpreter=Xbox(self.fixture.baselines,self.xbox_rules))
        replay.resume(0)
        replay.tick(40)
        for name,engine,result in (('gsr',GSR(self.fixture.summary,self.fixture.quality,self.gsr_rules),replay.interpretation),
                                   ('xbox',Xbox(self.fixture.baselines,self.xbox_rules),replay.joystick_interpretation)):
            stream=getattr(replay,name)
            start,end,samples=stream.rolling.last_window
            if name=='gsr':
                expected=engine.evaluate(start,end,490,samples,'test')
                self.assertEqual(result['difference_adc'],expected['difference_adc'])
                self.assertEqual(result['observed_adc_change'],expected['observed_adc_change'])
            else:
                offline=features.calculate_features(samples)
                self.assertEqual(result['features']['movement_variability']['value'],offline.movement_variability)
                self.assertEqual(result['features']['input_roughness_per_s']['value'],offline.input_roughness)
                self.assertEqual(result['features']['reversals_per_active_minute']['value'],offline.reversals_per_active_minute)


if __name__=='__main__':
    unittest.main()
