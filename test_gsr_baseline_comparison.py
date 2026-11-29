"""Reference consistency and diagnostic-only baseline-method regression tests."""
import math
import statistics
import unittest
from dataclasses import asdict, replace
from pathlib import Path

from experiment_session import Baseline, METRICS, Summary, compare_windows, gsr_comparison_summary
from gsr_baseline_comparison import compare
from gsr_baseline_quality import DiagnosticSettings, adc_change, describe_baseline
from gsr_diagnostics import Recording
from gsr_features import Sample
from gsr_interpretation import Rules
from live_features import format_comparison
from replay_session import gsr_reference
from test_experiment_session import window


def recording(duration=120, function=lambda t:500, origin=100):
    return Recording([Sample(origin+i/8,i*125,function(i/8)) for i in range(int(duration*8)+1)],0,[],0)


class DiagnosticComparisonTests(unittest.TestCase):
    def test_stable_and_drifting_baselines(self):
        stable=describe_baseline(recording(),DiagnosticSettings())
        self.assertEqual(stable['warnings'],[])
        self.assertEqual(stable['first_last_difference_adc'],0)
        drift=describe_baseline(recording(function=lambda t:500+.2*t),DiagnosticSettings())
        self.assertAlmostEqual(drift['quality']['drift_raw_per_s'],.2)
        self.assertTrue(any('Overall' in w for w in drift['warnings']))
        self.assertTrue(any('First-versus-last' in w for w in drift['warnings']))
        self.assertTrue(any('Short-segment' in w for w in drift['warnings']))
        self.assertFalse(any('Non-monotonic' in w for w in drift['warnings']))

    def test_nonmonotonic_baseline_hidden_by_overall_slope(self):
        result=describe_baseline(recording(function=lambda t:500+.3*abs(t-60)),DiagnosticSettings())
        self.assertAlmostEqual(result['quality']['drift_raw_per_s'],0)
        self.assertTrue(any('Non-monotonic' in w for w in result['warnings']))
        self.assertTrue(any('Short-segment' in w for w in result['warnings']))
        relaxed=describe_baseline(recording(function=lambda t:500+.3*abs(t-60)),
            replace(DiagnosticSettings(),max_abs_segment_drift=1,nonmonotonic_turn_adc=100))
        self.assertEqual(relaxed['warnings'],[])

    def test_inclusive_adc_tolerance(self):
        for difference, expected in ((-5,'baseline_like'),(5,'baseline_like'),(0,'baseline_like'),
            (-5.001,'adc_decreased'),(5.001,'adc_increased'),(None,'uncertain')):
            self.assertEqual(adc_change(difference),expected)
        self.assertEqual(adc_change(6,10),'baseline_like')

    def test_trend_uses_absolute_pc_time_and_mean_of_actual_sample_times(self):
        base=recording(function=lambda t:500+.1*t)
        times=[250+i/8+(.03 if i%3==1 else 0) for i in range(241)]
        task=Recording([Sample(t,round((t-250)*1000),500+.1*(t-100)) for t in times],0,[],0)
        rows,_=compare(base,task,DiagnosticSettings(),clock_verified=True,bounds=[(250,280)])
        row=rows[0]
        expected=500+.1*(statistics.mean(times)-100)
        self.assertAlmostEqual(row['C_reference_adc'],expected)
        self.assertAlmostEqual(row['C_difference_adc'],0)
        self.assertGreater(abs(expected-(500+.1*(265-100))),.0001)
        self.assertAlmostEqual(row['trend_extrapolation_s'],60)
        self.assertIn('unverified',row['trend_quality_warnings'])
        self.assertFalse(row['trend_reliable'])
        shifted_base=recording(function=lambda t:500+.1*t,origin=1100)
        shifted_task=Recording([Sample(s.pc_seconds+1000,s.arduino_millis,s.raw) for s in task.samples],0,[],0)
        shifted,_=compare(shifted_base,shifted_task,DiagnosticSettings(),clock_verified=True,bounds=[(1250,1280)])
        self.assertAlmostEqual(shifted[0]['C_reference_adc'],row['C_reference_adc'])

    def test_missing_samples_and_unverified_clock(self):
        base=recording()
        task=recording(duration=30,origin=250)
        rows,_=compare(base,task,DiagnosticSettings(),clock_verified=False)
        self.assertEqual(rows[0]['A_adc_change'],'baseline_like')
        self.assertEqual(rows[0]['C_adc_change'],'uncertain')
        self.assertIsNone(rows[0]['C_reference_adc'])
        missing=Recording(task.samples[:50]+task.samples[100:],0,[],0)
        rows,_=compare(base,missing,DiagnosticSettings(),clock_verified=True)
        self.assertEqual(rows[0]['A_adc_change'],'uncertain')
        self.assertTrue(rows[0]['task_quality_warnings'])
        self.assertEqual(compare(base,recording(duration=20,origin=250),DiagnosticSettings(),clock_verified=True)[0],[])

    def test_report_display_live_and_replay_use_raw_reference(self):
        old=Summary(6,604.3176454764438,604,1.1,1,2)
        raw=Summary(938,600.6140724946695,600,3.99,3,7)
        profile=Baseline('P004','baseline_synthetic',6,dict.fromkeys(METRICS,old),gsr_raw_summary=asdict(raw))
        live_reference=gsr_reference(Path('baseline_profile.json'),profile,Rules(mode='baseline_comparison'))
        replay_reference=gsr_reference(Path('baseline_profile.json'),profile,Rules(mode='baseline_comparison'))
        self.assertEqual(live_reference,replay_reference)
        self.assertEqual(live_reference,gsr_comparison_summary(profile))
        row=next(compare_windows([window(609.2820512820513)],profile))
        self.assertAlmostEqual(row[-3],8.667978787381799)
        display=format_comparison('test',{'mean_gsr_raw':609.2820512820513},profile)
        self.assertIn('600.6',display)
        self.assertNotIn('604.3',display)
        self.assertEqual(gsr_reference(Path('baseline_profile.json'),profile,Rules()).mean,old.mean)
        legacy_display=format_comparison('test',{'mean_gsr_raw':609.2820512820513},profile,gsr_reference=old)
        self.assertIn('604.3',legacy_display)
        # The three evaluation methods never rewrite the saved raw reference.
        self.assertEqual(profile.gsr_raw_summary['mean'],raw.mean)
        missing=replace(profile,gsr_raw_summary=asdict(Summary(0,None,None,None,None,None)))
        self.assertIn('—',format_comparison('test',{'mean_gsr_raw':609.28},missing))

    def test_final_segment_and_extrapolation_limit(self):
        base=recording(function=lambda t:500+t/10)
        task=recording(duration=30,origin=300,function=lambda t:520)
        rows,summary=compare(base,task,DiagnosticSettings(),clock_verified=True)
        selected=[s.raw for s in base.samples if s.pc_seconds>=base.samples[-1].pc_seconds-30]
        self.assertAlmostEqual(rows[0]['B_reference_adc'],statistics.mean(selected))
        self.assertIn('exceeds configured',rows[0]['trend_quality_warnings'])
        self.assertEqual(summary['window_count'],1)
        for method in ('A','B','C'):
            self.assertEqual(sum(summary['counts'][method].values()),1)


if __name__=='__main__':unittest.main()
