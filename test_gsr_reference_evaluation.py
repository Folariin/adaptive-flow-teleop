"""Synthetic regression tests for diagnostic-only reference/threshold evaluation."""
import csv
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr
from dataclasses import asdict
from pathlib import Path

from experiment_session import Baseline,METRICS,Summary,write_baseline
from gsr_baseline_quality import DiagnosticSettings,adc_change
from gsr_diagnostics import Recording
from gsr_features import Sample
from gsr_interpretation import load_rules
from gsr_reference_evaluation import CONFIGURATIONS,CATEGORIES,evaluate,holdouts,main,references,summarize_rows
from recording_clock import CLOCK_SOURCE,metadata_path
from rule_presets import EXPERIMENTAL,preset_path


def record(duration=120,value=500,origin=100):
    return Recording([Sample(origin+i/8,i*125,value) for i in range(int(duration*8)+1)],0,[],0)


class ReferenceEvaluationTests(unittest.TestCase):
    def setUp(self):
        self.rules=load_rules(preset_path('gsr',EXPERIMENTAL));self.settings=DiagnosticSettings()

    def test_raw_median_even_odd_and_not_fused_mean(self):
        for values,mean,median in (([400,400,400,400,500],420,400),([400,400,500,500],450,450)):
            samples=[Sample(100+i/8,i*125,v) for i,v in enumerate(values)]
            self.assertEqual(references(samples),{'mean':mean,'median':median})
        self.assertEqual(references([]),{'mean':None,'median':None})
        with self.assertRaises(ValueError):references([Sample(100,0,float('nan'))])

    def test_all_four_threshold_boundaries_and_consistency(self):
        base=record()
        for delta in (-5.01,-5,-2.01,-2,0,2,2.01,5,5.01):
            rows,_=evaluate(base,record(30,500+delta,300),[(300,330)],self.settings,self.rules)
            for row in rows:
                expected=adc_change(delta,CONFIGURATIONS[row['configuration']][1])
                category={'adc_decreased':CATEGORIES[0],'adc_increased':CATEGORIES[1],'baseline_like':CATEGORIES[2]}[expected]
                self.assertEqual(row['predicted_category'],category)
                self.assertAlmostEqual(row['difference_adc'],delta)
                self.assertFalse(row['confirmed_evidence']);self.assertFalse(row['adaptation_eligible'])
        self.assertEqual(self.rules.adc_tolerance,5)
        self.assertEqual(self.rules.mode,'baseline_comparison')

    def test_missing_baseline_target_and_discontinuous_window(self):
        empty=Recording([],0,[],0)
        for base,target in ((empty,record(30,510,300)),(record(),empty)):
            rows,_=evaluate(base,target,[(300,330)],self.settings,self.rules)
            self.assertTrue(all(r['predicted_category']=='No valid prediction' for r in rows))
            self.assertTrue(all(not r['reliability_eligible'] for r in rows))
        target=record(30,510,300);target.samples=target.samples[:30]+target.samples[60:]
        rows,_=evaluate(record(),target,[(300,330)],self.settings,self.rules)
        self.assertTrue(all(r['predicted_category']=='No valid prediction' for r in rows))

    def test_holdouts_have_disjoint_reference_samples(self):
        base=record()
        splits=holdouts(base)
        self.assertEqual({x[0] for x in splits},{'heldout_final30','heldout_second_half'})
        for phase,training,bounds in splits:
            training_times={s.pc_seconds for s in training.samples}
            for start,end in bounds:
                evaluation_times={s.pc_seconds for s in base.samples if start<=s.pc_seconds<=end}
                self.assertFalse(training_times&evaluation_times)
            rows,_=evaluate(training,base,bounds,self.settings,self.rules,phase=phase)
            self.assertTrue(all(r['predicted_category']=='BASELINE-LIKE' for r in rows))
        self.assertEqual(len(splits[0][2]),1)
        self.assertEqual(len(splits[1][2]),7)

    def test_switches_and_exposure_do_not_double_count_overlap_or_bridge_gaps(self):
        base=record();target=record(45,500,300)
        rows,_=evaluate(base,target,[(300,330),(305,335),(310,340)],self.settings,self.rules)
        for row in rows:
            row['predicted_category']={330:CATEGORIES[0],335:CATEGORIES[2],340:CATEGORIES[1]}[row['end_pc_s']]
        summary=summarize_rows(rows,342)
        for detail in summary['configurations'].values():
            self.assertEqual(detail['transitions'],2)
            self.assertEqual(detail['monitored_seconds'],12)
            self.assertEqual([detail['decision_seconds'][c] for c in CATEGORIES[:3]],[5,2,5])
        # A missing update breaks the transition chain and leaves the gap unfilled.
        for row in rows:
            if row['end_pc_s']==335:row['predicted_category']='No valid prediction'
        summary=summarize_rows(rows,342)
        self.assertEqual(summary['configurations']['A']['transitions'],0)

    def test_bad_quality_is_provisional_without_hiding_category(self):
        base=record();base.samples=[Sample(s.pc_seconds,s.arduino_millis,500+round(.2*(s.pc_seconds-100))) for s in base.samples]
        rows,shape=evaluate(base,record(30,540,300),[(300,330)],self.settings,self.rules)
        self.assertFalse(shape['passed'])
        self.assertTrue(all(r['predicted_category']=='LOW candidate' for r in rows))
        self.assertTrue(all(not r['reliability_eligible'] and not r['adaptation_eligible'] for r in rows))
        self.assertTrue(all(r['quality_warnings'] for r in rows))

    def test_cli_preserves_source_files_and_refuses_existing_output(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);participant=root/'TEST';base=participant/'baseline_test';task=participant/'task_test'
            base.mkdir(parents=True);task.mkdir()
            for path,data in ((base/'gsr_base.csv',record()),(task/'gsr_task.csv',record(40,504,300))):
                with path.open('w',newline='') as file:
                    writer=csv.writer(file);writer.writerow(('pc_perf_counter_s','arduino_millis','gsr_raw'))
                    writer.writerows((s.pc_seconds,s.arduino_millis,s.raw) for s in data.samples)
                metadata_path(path).write_text(json.dumps({'source':CLOCK_SOURCE,'host':'synthetic','origin_unix_s':1000}))
            summary=Summary(3,500,500,1,1,1)
            profile=Baseline('TEST','baseline_test',3,dict.fromkeys(METRICS,summary))
            write_baseline(base/'baseline_profile.json',profile);write_baseline(task/'baseline_used.json',profile)
            before={str(p):p.read_bytes() for p in participant.rglob('*') if p.is_file()}
            production=Path(preset_path('gsr',EXPERIMENTAL));preset=production.read_bytes()
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                self.assertEqual(main(['--participants','TEST','--data-root',str(root),'--output-dir',str(root/'results')]),0)
                with self.assertRaises(SystemExit):
                    main(['--participants','TEST','--data-root',str(root),'--output-dir',str(root/'results')])
            self.assertEqual(before,{str(p):p.read_bytes() for p in participant.rglob('*') if p.is_file()})
            self.assertEqual(production.read_bytes(),preset)
            output=json.loads((root/'results'/'summary.json').read_text())
            self.assertTrue(output['original_files_unchanged'])
            self.assertEqual(output['results']['TEST']['tasks'][0]['summary']['configurations']['A']['counts']['BASELINE-LIKE'],3)
            self.assertEqual(output['results']['TEST']['tasks'][0]['summary']['configurations']['C']['counts']['LOW candidate'],3)
            self.assertTrue((root/'results'/'REPORT.md').exists())


if __name__=='__main__':unittest.main()
