import io
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from gsr_acquisition import (
    acquisition_path, parse_acquisition, read_acquisition, unknown_acquisition, write_acquisition,
)
from gsr_logger import session_samples


SESSION = b"a" * 32
REPORT = b"META," + SESSION + b",10,125,uno_q,zephyr"


class AcquisitionTests(unittest.TestCase):
    def test_current_session_report_is_separate_from_csv_samples(self):
        metadata = unknown_acquisition()
        lines = iter([
            (0.0, REPORT),
            (1.0, b"DATA," + SESSION + b",1000,600"),
        ])
        samples = session_samples(lines, SESSION, metadata)
        self.assertEqual(next(samples), (1.0, 1000, 600))
        self.assertEqual(metadata["status"], "firmware_reported")
        self.assertEqual(metadata["adc_bits"], 10)
        self.assertEqual((metadata["board"], metadata["core"]), ("uno_q", "zephyr"))

    def test_stale_or_invalid_metadata_never_verifies_a_recording(self):
        for line in (
            REPORT.replace(SESSION, b"b" * 32), REPORT.replace(b",10,", b",12,"),
            REPORT.replace(b",125,", b",100,"), REPORT.replace(b"zephyr", b"unknown"),
            REPORT + b",extra", b"META,broken",
        ):
            with self.subTest(line=line):
                self.assertIsNone(parse_acquisition(line, SESSION))
        metadata = unknown_acquisition()
        samples = session_samples(iter([(1, b"DATA," + SESSION + b",1000,600")]), SESSION, metadata)
        self.assertEqual(next(samples), (1, 1000, 600))
        self.assertEqual(metadata["status"], "unverified")
        self.assertIsNone(metadata["adc_bits"])

    def test_old_recordings_remain_unverified_and_are_not_modified(self):
        with patch.object(Path, "open", side_effect=FileNotFoundError) as open_sidecar:
            metadata = read_acquisition(Path("legacy.csv"))
        self.assertEqual(metadata["status"], "unverified")
        self.assertIsNone(metadata["adc_bits"])
        self.assertEqual(acquisition_path(Path("legacy.csv")), Path("legacy.acquisition.json"))
        open_sidecar.assert_called_once_with(encoding="utf-8")

    def test_sidecar_preserves_session_and_does_not_claim_calibration(self):
        class Capture(io.StringIO):
            def close(self):
                self.contents = self.getvalue()
                super().close()

        output = Capture()
        with patch.object(Path, "open", return_value=output) as open_sidecar:
            write_acquisition(Path("recording.csv"), parse_acquisition(REPORT, SESSION), SESSION, "COM6", 9600)
        open_sidecar.assert_called_once_with("x", encoding="utf-8")
        result = json.loads(output.contents)
        self.assertEqual(result["serial_session_id"], SESSION.decode())
        self.assertEqual(result["adc_max"], 1023)
        self.assertEqual(result["sampling_interval_ms"], 125)
        self.assertEqual(result["calibration_status"], "unverified")
        self.assertIsNone(result["adc_reference_voltage"])


@unittest.skipUnless(shutil.which("g++"), "Host C++ compiler is unavailable")
class SketchProtocolTests(unittest.TestCase):
    def test_uno_q_and_native_uno_setup_and_protocol(self):
        sketch = Path(__file__).resolve().parent / "gsr_sensor/gsr_sensor.ino"
        header = r"""
#pragma once
#include <cassert>
#include <cstddef>
#include <string>
#define F(s) s
constexpr int A0 = 0;
unsigned long clockMs = 0;
int resolutionCalls = 0;
unsigned long millis() { return clockMs; }
int analogRead(int pin) { assert(pin == A0); return 600; }
#ifdef ARDUINO_UNO_Q
void analogReadResolution(int bits) { assert(bits == 10); ++resolutionCalls; }
#endif
struct MockSerial {
  std::string input, output;
  void begin(int baud) { assert(baud == 9600); }
  int available() { return static_cast<int>(input.size()); }
  int read() { char c = input.front(); input.erase(0, 1); return c; }
  void print(const char* s) { output += s; }
  void print(char c) { output += c; }
  void print(int n) { output += std::to_string(n); }
  void print(unsigned long n) { output += std::to_string(n); }
  void println(const char* s) { output += std::string(s) + "\r\n"; }
  void println(int n) { output += std::to_string(n) + "\r\n"; }
} Serial;
"""
        harness = r"""
int main() {
  const std::string id(32, 'a');
  setup();
#ifdef ARDUINO_UNO_Q
  assert(resolutionCalls == 1);
  const std::string boardCore = "uno_q,zephyr";
#else
  assert(resolutionCalls == 0);
  const std::string boardCore = "uno_r3,avr";
#endif
  loop();
  assert(Serial.output.empty());
  Serial.input = "START," + id + "\n";
  loop();
  assert(Serial.output == "ACK," + id + "\r\nMETA," + id + ",10,125," + boardCore + "\r\n");
  Serial.output.clear();
  clockMs = 124; loop(); assert(Serial.output.empty());
  clockMs = 125; loop();
  assert(Serial.output == "DATA," + id + ",125,600\r\n");
  Serial.output.clear();
  Serial.input = "STOP," + id + "\n";
  clockMs = 250; loop();
  assert(Serial.output.empty());
}
"""
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            (folder / "Arduino.h").write_text(header)
            source = folder / "test.cpp"
            source.write_text(f'#include "{sketch.as_posix()}"\n' + harness)
            for defines in (("-DARDUINO_UNO_Q", "-DARDUINO_ARCH_ZEPHYR"), ("-DARDUINO_AVR_UNO",)):
                with self.subTest(defines=defines):
                    executable = folder / "protocol.exe"
                    compiled = subprocess.run(
                        [shutil.which("g++"), "-pipe", "-std=c++11", "-Wall", "-Wextra", "-Werror",
                         *defines, "-I", str(folder), str(source), "-o", str(executable)],
                        capture_output=True, text=True,
                    )
                    self.assertEqual(compiled.returncode, 0, compiled.stderr)
                    subprocess.run([str(executable)], check=True, capture_output=True, text=True)


if __name__ == "__main__":
    unittest.main()
