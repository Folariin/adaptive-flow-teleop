"""Regression: the shipped ADC-comparison preset must initialize live and replay."""
import json
import subprocess
import sys
import tempfile
import threading
import unittest
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from experiment_session import Baseline, METRICS, Summary
from gsr_diagnostics import Recording, inspect_signal
from gsr_features import Sample
from gsr_interpretation import Interpreter, Rules, load_rules
from live_monitor import XboxSource, monitor_live
from replay_session import load_replay
from rule_presets import EXPERIMENTAL, preset_path

ROOT = Path(__file__).resolve().parent
PRESET = ROOT / 'config' / 'gsr_experimental.json'


class GsrPresetInitializationTests(unittest.TestCase):
    def setUp(self):
        self.samples = [Sample(100 + i / 8, i * 125, 490) for i in range(241)]
        self.quality, _ = inspect_signal(Recording(self.samples, 0, [], 0))
        summary = Summary(241, 500, 500, 1, 1, 1)
        self.baseline = Baseline('TEST', 'baseline_test', 5,
            {metric: Summary(5, 1, 1, .1, .1, .1) for metric in METRICS},
            gsr_raw_summary=asdict(summary))

    def test_actual_preset_loads_and_initializes_classifier(self):
        self.assertEqual(preset_path('gsr', EXPERIMENTAL), PRESET)
        config = json.loads(PRESET.read_text(encoding='utf-8-sig'))
        self.assertEqual(config['adc_tolerance'], 5)
        self.assertEqual(config['mode'], 'baseline_comparison')
        rules = load_rules(PRESET)
        self.assertIsInstance(rules, Rules)
        engine = Interpreter(Summary(**self.baseline.gsr_raw_summary), self.quality, rules)
        record = engine.evaluate(100, 130, 490, self.samples, 'Coverage OK')
        self.assertEqual(record['tolerance_adc'], 5)
        self.assertEqual(record['observed_adc_change'], 'adc_decreased')
        self.assertEqual(record['proposed_state'], 'higher_arousal_candidate')
        self.assertIn('provisional', record['reliability'])

    def test_actual_preset_in_fresh_python_process(self):
        # A running Tkinter process retains imported classes until restarted.
        script = '''import json, gsr_interpretation as g
from pathlib import Path
rules = g.load_rules(Path('config/gsr_experimental.json'))
engine = g.Interpreter(None, None, rules)
print(json.dumps({'module': g.__file__, 'mode': engine.rules.mode,
                  'adc_tolerance': engine.rules.adc_tolerance}))
'''
        result = subprocess.run([sys.executable, '-B', '-c', script], cwd=ROOT,
                                capture_output=True, text=True, timeout=30,
                                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        self.assertEqual(result.returncode, 0, result.stderr)
        result = json.loads(result.stdout)
        self.assertEqual(Path(result['module']).resolve(), ROOT / 'gsr_interpretation.py')
        self.assertEqual(result['mode'], 'baseline_comparison')
        self.assertEqual(result['adc_tolerance'], 5)

    def test_live_and_replay_initialize_same_actual_configuration(self):
        # Mock only recording I/O and clock validation; parse the real preset and
        # initialize real classifiers in both production entry points. No devices.
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            profile = folder / 'baseline_profile.json'
            with (
                patch('replay_session.verify_shared_clock'),
                patch('replay_session.features.read_recording', return_value=[
                    SimpleNamespace(timestamp=100), SimpleNamespace(timestamp=130)]),
                patch('replay_session.gsr_features.read_recording', return_value=self.samples),
                patch('replay_session.load_baseline', return_value=self.baseline),
                patch('replay_session.baseline_gsr_quality', return_value=(self.quality, [])),
            ):
                replay = load_replay(profile, folder/'gsr.csv', folder/'xbox.csv', rules_path=PRESET)
            captures = []

            def recording(directory, baseline, stop, publish, *, on_window, xbox_sources):
                tail = SimpleNamespace(path=folder/'gsr.csv', error=None,
                    rolling=SimpleNamespace(last_window=(100, 130, self.samples)))
                with patch('live_monitor.time.perf_counter', return_value=130):
                    on_window('gsr', tail, ('Coverage OK', {'mean_gsr_raw': 490}))
                publish({'gsr': 'Coverage OK', 'xbox': 'Waiting for recording.'})

            with (
                patch('live_monitor.baseline_gsr_quality', return_value=(self.quality, [])),
                patch('live_monitor.monitor_task', side_effect=recording),
            ):
                monitor_live(folder, profile, self.baseline, threading.Event(),
                             captures.append, XboxSource(), gsr_rules_path=PRESET)
            rows = [json.loads(line) for line in (folder/'live_gsr_interpretation.jsonl').read_text().splitlines()]
            self.assertEqual(rows[0]['warnings'], [])  # No silent fallback to conservative mode.
            self.assertEqual(rows[1]['rules'], asdict(replay.interpreter.rules))
            expected = replay.interpreter.evaluate(100,130,490,self.samples,'Coverage OK')
            for key in ('state','proposed_state','observed_adc_change','tolerance_adc','reliability'):
                self.assertEqual(rows[1][key], expected[key])
            self.assertIn('adc_decreased', captures[0]['gsr_interpretation'])


if __name__ == '__main__':
    unittest.main()
