"""GSR category heading must be independent of reliability and persistence."""
import copy
import unittest
import tkinter as tk
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import patch

from experiment_controller import ExperimentController
from gsr_display import format_detection
from gsr_baseline_quality import DiagnosticSettings, interpretation_quality
from gsr_diagnostics import Recording, inspect_signal
from gsr_features import Sample
from gsr_interpretation import Interpreter,load_rules
from experiment_session import Summary
from interpretation_outputs import InterpretationOutputs
from replay_dialog import ReplayDialog
from rule_presets import EXPERIMENTAL,preset_path


class GsrDisplayTests(unittest.TestCase):
    def setUp(self):
        baseline=Recording([Sample(100+i/8,i*125,500) for i in range(961)],0,[],0)
        quality,_=inspect_signal(baseline)
        self.engine=Interpreter(Summary(961,500,500,1,1,1),quality,
            load_rules(preset_path('gsr',EXPERIMENTAL)),baseline_shape=interpretation_quality(baseline,DiagnosticSettings()))

    def record(self,delta,start=300):
        current=500+delta
        return self.engine.evaluate(start,start+30,current,
            [Sample(start+i/8,i*125,current) for i in range(241)],'Coverage OK')

    def test_categories_first_for_good_and_bad_quality_including_endpoints(self):
        for delta,heading in ((-5.01,'HIGH AROUSAL candidate'),(5.01,'LOW AROUSAL candidate'),
                              (-5,'BASELINE-LIKE'),(5,'BASELINE-LIKE'),(0,'BASELINE-LIKE')):
            record=self.record(delta)
            good=format_detection(record)
            self.assertEqual(good.splitlines()[0],heading)
            self.assertIn('Reliability: Reliable (signal-quality checks only)',good)
            bad=copy.deepcopy(record)
            bad.update(baseline_quality_passed=False,reliability='unreliable_provisional',
                       baseline_quality_warnings=['Non-monotonic baseline drift.'],quality_warnings=['Non-monotonic baseline drift.'])
            before=copy.deepcopy(bad)
            text=format_detection(bad)
            self.assertEqual(text.splitlines()[0],heading)
            self.assertIn('Reliability: Unreliable/Provisional',text)
            self.assertIn('Non-monotonic baseline drift.',text)
            self.assertIn('Confirmed evidence: NO',text)
            self.assertIn('Eligible for adaptation: NO',text)
            self.assertEqual(bad,before)  # Presentation does not alter classifier/audit data.

    def test_category_does_not_wait_for_or_reuse_persistence_state(self):
        records=[self.record(10,300+5*i) for i in range(3)]
        self.assertEqual(records[0]['state'],'uncertain')
        self.assertEqual(format_detection(records[0]).splitlines()[0],'LOW AROUSAL candidate')
        self.assertEqual(records[-1]['state'],'lower_arousal_candidate')
        reversing=self.record(-10,315)
        self.assertEqual(reversing['state'],'lower_arousal_candidate')
        self.assertEqual(format_detection(reversing).splitlines()[0],'HIGH AROUSAL candidate')
        self.assertFalse(reversing['adaptation_eligible'])

    def test_missing_or_invalid_data_produces_no_valid_prediction(self):
        record=self.record(10)
        variants=[]
        for field,value in (('raw_mean_adc',None),('raw_mean_adc',float('nan')),
                            ('raw_mean_adc',1024),('baseline_mean_adc',None),('difference_adc',float('inf'))):
            variant=copy.deepcopy(record);variant[field]=value;variants.append(variant)
        variant=copy.deepcopy(record);variant['window_quality']=None;variants.append(variant)
        missing=self.engine.evaluate(300,330,None,[],'missing');variants.append(missing)
        for variant in variants:
            self.assertEqual(format_detection(variant).splitlines()[0],'No valid prediction')
        outputs=InterpretationOutputs()
        outputs.setup_interpretations(None,SimpleNamespace(error=None),SimpleNamespace(error=None))
        self.assertTrue(outputs.interpretation_text().startswith('No valid prediction'))
        outputs.interpretation=record;outputs.gsr_status='Samples are stale'
        self.assertTrue(outputs.interpretation_text().startswith('No valid prediction'))
        outputs.gsr_status='';outputs.gsr.error='Disconnected'
        self.assertTrue(outputs.interpretation_text().startswith('No valid prediction'))

    def test_audit_failure_keeps_category_and_marks_unreliable(self):
        record=self.record(-10)
        text=format_detection(record,'Could not write GSR audit')
        self.assertEqual(text.splitlines()[0],'HIGH AROUSAL candidate')
        self.assertIn('Reliability: Unreliable/Provisional',text)
        self.assertIn('Could not write GSR audit',text)
        outputs=InterpretationOutputs()
        outputs.setup_interpretations(None,SimpleNamespace(error=None),SimpleNamespace(error=None))
        outputs.interpretation=record;outputs.interpretation_error='Could not write GSR audit'
        self.assertEqual(outputs.interpretation_text().splitlines()[0],'HIGH AROUSAL candidate')

    def test_controller_and_replay_emphasize_category_without_changing_joystick(self):
        root=tk.Tk();root.withdraw()
        self.addCleanup(root.destroy)
        with patch('subprocess.Popen') as spawn:
            app=ExperimentController(root)
            text=format_detection(self.record(10))
            app.display_interpretations(text,'Joystick unchanged')
            self.assertEqual(app.interpretation_outputs[0].get('1.0','1.end'),'LOW AROUSAL candidate')
            self.assertTrue(app.interpretation_outputs[0].tag_ranges('prediction_heading'))
            self.assertEqual(app.interpretation_outputs[1].get('1.0','end-1c'),'Joystick unchanged')
            replay=ReplayDialog(root)
            try:
                replay.show_interpretations(text,'Joystick unchanged')
                self.assertEqual(replay.interpretations[0].get('1.0','1.end'),'LOW AROUSAL candidate')
                self.assertTrue(replay.interpretations[0].tag_ranges('prediction_heading'))
            finally:replay.close()
            spawn.assert_not_called()


if __name__=='__main__':unittest.main()
