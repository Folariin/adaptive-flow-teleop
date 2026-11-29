"""Regression tests for three independent-review findings; no hardware access."""
import unittest
from dataclasses import replace
from pathlib import Path

from experiment_session import METRICS,Summary
from features import Sample as XboxSample
from gsr_baseline_quality import DiagnosticSettings,interpretation_quality
from gsr_diagnostics import Recording,inspect_signal
from gsr_display import format_detection
from gsr_features import Sample
from gsr_interpretation import Interpreter as GSR,load_rules
from gsr_reference_evaluation import evaluate
from joystick_interpretation import Rules as XboxRules,Interpreter as Xbox,load_configuration,FAMILIES
from rule_presets import preset_path,EXPERIMENTAL


class ReviewRegressionTests(unittest.TestCase):
    def setUp(self):
        self.gsr_rules=replace(load_rules(preset_path('gsr',EXPERIMENTAL)),consecutive_windows=1)
        self.xbox_rules,_=load_configuration(preset_path('joystick',EXPERIMENTAL))
        self.base=Recording([Sample(100+i/8,i*125,500) for i in range(961)],0,[],0)
        self.quality,_=inspect_signal(self.base)
        self.shape=interpretation_quality(self.base,DiagnosticSettings())
        self.summary=Summary(961,500,500,1,1,1)
        self.xsummary={key:Summary(5,10,10,2,1,3) for key in METRICS[:-1]}
        self.xsamples=[XboxSample(300+i/16,(0,0,0,0),True) for i in range(481)]

    def gsr(self,delta=10,direction='lower_counts',evidence='Unverified synthetic hypothesis'):
        rules=replace(self.gsr_rules,direction=direction,direction_evidence=evidence)
        samples=[Sample(300+i/8,i*125,500+delta) for i in range(241)]
        return GSR(self.summary,self.quality,rules,baseline_shape=self.shape).evaluate(300,330,500+delta,samples,'Coverage OK')

    def test_fast_modes_reject_unsupported_family_metrics(self):
        for mode in ('baseline_comparison','experimental_heuristic'):
            for family,metric in (('reversals','reversals'),('idle','idle_seconds')):
                metrics=dict(self.xbox_rules.family_metrics,**{family:metric})
                with self.subTest(mode=mode,family=family),self.assertRaisesRegex(ValueError,'family_metrics'):
                    replace(self.xbox_rules,mode=mode,family_metrics=metrics)

    def test_fast_modes_reject_unsupported_conflict_policies(self):
        for mode in ('baseline_comparison','experimental_heuristic'):
            for policy in ('require_full_pattern','allow_baseline_like'):
                with self.subTest(mode=mode,policy=policy),self.assertRaisesRegex(ValueError,'conflict_policy'):
                    replace(self.xbox_rules,mode=mode,conflict_policy=policy)

    def test_fast_default_votes_remain_two_of_three(self):
        for mode in ('baseline_comparison','experimental_heuristic'):
            rules=replace(self.xbox_rules,mode=mode,consecutive_windows=1)
            for changes,expected in (((10,10,-10),'higher_arousal_candidate'),((-10,-10,10),'lower_arousal_candidate'),
                                     ((0,0,0),'baseline_like'),((10,-10,0),'uncertain')):
                values=dict.fromkeys(METRICS[:-1],10)
                for key,delta in zip(('movement_variability','reversals_per_active_minute','input_roughness_per_s'),changes):
                    values[key]+=delta
                record=Xbox(self.xsummary,rules).evaluate(300,330,values,self.xsamples,'Coverage OK')
                self.assertEqual(record['state'],expected)
            default=XboxRules(mode=mode)
            self.assertEqual(default.conflict_policy,'majority_direction')

    def test_conservative_family_and_conflict_options_still_have_effect(self):
        rules=XboxRules(.5,2,1,98,higher_pattern={'reversals':'increased'},mapping_evidence='synthetic')
        values=dict.fromkeys(METRICS[:-1],10);values['reversals']=20
        selected=replace(rules,family_metrics=dict(rules.family_metrics,reversals='reversals'))
        self.assertEqual(Xbox(self.xsummary,rules).evaluate(300,330,values,self.xsamples,'test')['state'],'baseline_like')
        self.assertEqual(Xbox(self.xsummary,selected).evaluate(300,330,values,self.xsamples,'test')['state'],'higher_arousal_candidate')
        rules=replace(rules,higher_pattern={'movement_variability':'increased','reversals':'increased'})
        values['movement_variability']=20
        self.assertEqual(Xbox(self.xsummary,rules).evaluate(300,330,values,self.xsamples,'test')['state'],'uncertain')
        relaxed=replace(rules,conflict_policy='allow_baseline_like')
        self.assertEqual(Xbox(self.xsummary,relaxed).evaluate(300,330,values,self.xsamples,'test')['state'],'higher_arousal_candidate')

    def test_display_uses_configured_direction_and_backend_candidate(self):
        for direction in ('higher_counts','lower_counts'):
            for delta in (-10,10):
                record=self.gsr(delta,direction)
                label='HIGH AROUSAL candidate' if record['proposed_state']=='higher_arousal_candidate' else 'LOW AROUSAL candidate'
                with self.subTest(direction=direction,delta=delta):
                    self.assertEqual(format_detection(record).splitlines()[0],label)

    def test_offline_labels_use_same_direction_as_backend(self):
        task=Recording([Sample(300+i/8,i*125,510) for i in range(241)],0,[],0)
        for direction,label in (('higher_counts','HIGH candidate'),('lower_counts','LOW candidate')):
            rows,_=evaluate(self.base,task,[(300,330)],DiagnosticSettings(),replace(self.gsr_rules,direction=direction),
                            configurations={'A':('mean',5)})
            self.assertEqual(rows[0]['predicted_category'],label)
            self.assertEqual(rows[0]['observed_adc_change'],'adc_increased')

    def test_unknown_direction_never_invents_high_or_low(self):
        for delta in (-10,10):
            record=self.gsr(delta,'unknown')
            self.assertEqual(record['proposed_state'],'uncertain')
            self.assertEqual(format_detection(record).splitlines()[0],'No valid prediction')
        neutral=self.gsr(0,'unknown')
        self.assertEqual(format_detection(neutral).splitlines()[0],'BASELINE-LIKE')
        task=Recording([Sample(300+i/8,i*125,510) for i in range(241)],0,[],0)
        rows,_=evaluate(self.base,task,[(300,330)],DiagnosticSettings(),replace(self.gsr_rules,direction='unknown'),configurations={'A':('mean',5)})
        self.assertEqual(rows[0]['predicted_category'],'No valid prediction')
        self.assertFalse(rows[0]['reliability_eligible'])

    def test_missing_direction_evidence_downgrades_reliability_not_adc_observation(self):
        for evidence in ('','   '):
            for delta in (-10,0,10):
                record=self.gsr(delta,evidence=evidence)
                self.assertTrue(record['baseline_quality_passed'])
                self.assertEqual(record['reliability'],'unreliable_provisional')
                self.assertTrue(any('evidence' in text.lower() for text in record['quality_warnings']))
                self.assertNotEqual(record['observed_adc_change'],'uncertain')
                self.assertFalse(record['direction_evidence_present']);self.assertFalse(record['direction_evidence_verified'])
                self.assertFalse(record['confirmed_evidence']);self.assertFalse(record['adaptation_eligible'])
                self.assertIn('Reliability: Unreliable/Provisional',format_detection(record))
                self.assertNotEqual(format_detection(record).splitlines()[0],'No valid prediction')

    def test_nonempty_unverified_hypothesis_is_not_validated_evidence(self):
        record=self.gsr()
        self.assertEqual(record['reliability'],'provisional_unverified_mapping')
        self.assertFalse(record['confirmed_evidence']);self.assertFalse(record['adaptation_eligible'])
        self.assertTrue(record['direction_evidence_present'])
        self.assertFalse(record['direction_evidence_verified'])
        self.assertIn('unvalidated',format_detection(record))


    def test_configuration_parser_reports_unsupported_options(self):
        import tempfile,json
        from joystick_interpretation import load_configuration
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'rules.json'
            for mode in ('baseline_comparison','experimental_heuristic'):
                path.write_text(json.dumps({'mode':mode,'conflict_policy':'require_full_pattern'}))
                with self.assertRaisesRegex(ValueError,'Invalid joystick configuration.*conflict_policy'):
                    load_configuration(path)
            path.write_text(preset_path('joystick',EXPERIMENTAL).read_text())
            loaded,_=load_configuration(path)
            self.assertEqual(loaded,self.xbox_rules)

    def test_historical_missing_evidence_cannot_keep_cached_reliable_display(self):
        record=self.gsr()
        record['rules']['direction_evidence']=''
        # Old audits could contain the incorrect quality-eligible status.
        record['quality_warnings']=[]
        record['reliability']='provisional_unverified_mapping'
        text=format_detection(record)
        self.assertIn('Reliability: Unreliable/Provisional',text)
        self.assertEqual(text.splitlines()[0],'LOW AROUSAL candidate')


if __name__=='__main__':unittest.main()
