# Codebase audit — 2026-11-25

## Scope and architecture

Reviewed the Python acquisition, analysis, interpretation, Tkinter, replay,
reporting/conversion modules, Arduino sketch, configurations, tests and research
notes. Existing tracked/untracked edits were preserved. The pre-edit source copies,
Git diff/status, function/test inventory and protected-data hashes are under
`analysis/codebase_audit_20261125_143755_659574/`. No commit, reset, pull or robot
operation was performed.

Data flow:

1. UNO Q sketch waits for session-tagged START, acknowledges, reports acquisition
   settings and emits timestamped A0 readings every 125 ms at configured 10-bit ADC.
   `gsr_logger.py` records original Arduino acquisition and PC reception timestamps,
   rejects stale sessions, checks arrival buffering, flushes CSVs and sends STOP.
2. GSR preparation assesses a rolling 60-second trend. Beginning baseline rolls
   into a separate CSV on the same serial connection; preparation samples are not
   baseline samples. The baseline target remains 120 seconds.
3. Xbox teleoperation is manually launched and remains coupled to robot control.
   Its CSV includes processed/raw input and joint commands; it flushes every 0.5 s.
   The GUI never enables motors or launches this process automatically.
4. Baseline creation stores raw GSR mean/SD and quality/shape diagnostics, plus
   joystick feature summaries from accepted fused 30-second/5-second windows.
5. Live readers tail complete CSV rows in worker threads. GSR/Xbox produce separate
   features, baseline comparisons, experimental candidates, quality and JSONL audits.
   GUI updates are queued onto Tkinter's thread. Replay uses the same calculations
   on a shared virtual PC clock without opening devices.
6. Offline fusion requires compatible clock sidecars and valid common coverage.
   Current reports use whole-raw-baseline GSR statistics. Alternative references,
   thresholds and provisional conductance conversion remain offline-only tools.

Production decisions are unchanged: Method A raw mean, 30 s windows, 5 s stride,
±5 ADC inclusive neutral band; current joystick feature definitions/tolerances and
voting unchanged. No threshold was tuned. No adaptation exists.

## Confirmed issues and implemented corrections

| Severity | Finding and consequence | Correction / affected files |
|---|---|---|
| Critical | Clock-compatible files could be paired with another known participant, another experiment session, or a different task baseline snapshot. No such mismatch was found in the nine saved pairs verified here. | Added `session_validation.py`; live, replay and session analysis reject known conflicts before analysis/archiving. Legacy external files without identity metadata retain compatibility with an explicit manual-verification warning. |
| High | Saved profiles could accept unsafe session identifiers, malformed raw summaries, negative scales, invalid IQRs and boolean counts; later code could crash or normalize against invalid statistics. | Validated identifiers, schema/count types, all feature scales, raw ADC summary and requested duration in `experiment_session.py`; checked known directory identity. |
| High | Live-monitor initialization exceptions could terminate its worker without a useful GUI update. | `live_monitor.py` now reports known initialization/input failures with No valid prediction and a visible error; recording is not silently stopped or reconfigured. |
| High | Legacy interpreter reset methods cleared the new persistence object but left older streak/pattern counters intact, allowing stale evidence to contribute after reset. | Fully reset both generations of GSR/joystick temporal state. Candidate rules and thresholds unchanged. |
| High | Duplicate headers and extra CSV fields could silently replace/ignore values. | Strict GSR/Xbox readers reject ambiguous structure; diagnostic GSR parsing counts and locates malformed rows instead of treating them as valid. |
| Medium | Finite but impossible processed axes, triggers and button states could enter offline features. | `features.py` validates existing normalized input domains; no control mappings, deadzone or formulas changed. |
| Medium | Empty GSR inputs to fusion helpers produced an unhandled IndexError. | `fuse_features.py` handles empty gap input and raises an actionable ValueError for empty fusion input. |
| Medium | Evidence/adaptation flags were absent from legacy GSR and joystick audit outputs, leaving temporal confirmation less explicit across modes. | Added false evidence/eligibility flags and temporal-only labels to newly generated experimental outputs; existing audits untouched. |
| Medium | README still described AVR Uno, Start Baseline and z-score presets as current despite UNO Q, stabilization and Method A implementation. | Corrected board/workflow/default instructions and explicitly separated legacy modes in `README.md`. |

Other files changed: `live_features.py`, `replay_session.py`, `replay_dialog.py`,
`gsr_features.py`, `gsr_diagnostics.py`, `gsr_interpretation.py`,
`joystick_interpretation.py`, `baseline_detection.py`, `interpretation_outputs.py`.
New regression suite: `test_codebase_audit.py`. Existing integration test updated
for the new explicit external-recording identity warning.

## P009 findings: intentional behavior versus bugs

- Baseline mean **580.554487 ADC**, median **581 ADC**. Its baseline passes the
  configured shape/timing checks. That establishes signal-quality eligibility only.
- ADC-direction mapping and physiological arousal interpretation remain unvalidated.
  `confirmed_evidence=false` and `adaptation_eligible=false` are intentional safeguards,
  not defects. Three overlapping agreeing windows establish temporal consistency,
  not independent physiological confirmation. They must not enable adaptation.
- Saved live GSR: **40** independent-stream windows, bounds beginning at PC
  **10873.4517814 s**. Saved fused comparison: **30** rows. Xbox begins at
  **10888.6930188 s**, so common coverage provides **36** candidate windows;
  one Xbox sampling gap invalidates **six**, leaving 30. GSR ends at
  **11100.4026481 s**, Xbox at **11098.0603117 s**. Different origins, end coverage
  and gap exclusions explain the difference; no threshold or feature mismatch.
- The current shared-origin replay produces **37 GSR** and **36 joystick** outputs;
  its per-stream outputs need not all be valid fused windows. Identical valid bounds
  match offline features exactly within numerical comparison tolerance.

## Verification

- Starting complete suite: **157 passed**.
- Final complete suite: **169 passed, zero failures** (`python -m unittest discover -q`).
- Twelve new audit tests cover association, malformed baseline statistics, duplicate/
  extra CSV fields, input domains, empty data, worker error reporting, legacy reset,
  interrupted atomic writes and missing-sidecar archive recovery. Existing threshold,
  median, shape reliability, display, timing, pause/resume, feature and protocol
  tests remain in the full suite.
- Accelerated hardware-free replay of **nine** saved sessions (DEV001 ×3, P001,
  P002, P003, P004, P008, P009): **301 valid fused windows** matched GSR means and
  all joystick features at identical bounds. All GSR outputs remained adaptation-
  ineligible. Per-session new audits and `saved_replay_verification.json` are in
  the audit folder above. No clock checks were bypassed.
- **294 pre-existing recording/report/config metadata files** were hashed and
  verified unchanged; `protected_verification.json` records the result. Robot source,
  firmware and experimental configuration hashes are checked separately.
- Existing atomic result writes already preserve prior results on write failure;
  archive retry already preserves original CSVs after a missing sidecar. Added
  tests rather than rewriting these working paths.

## Research and hardware limitations

No Arduino, Xbox, SO-ARM101 movement, torque, USB reconnect, sensor contact or
physical timing was tested. Firmware was source-reviewed; no new upload/compile
or hardware validation is claimed. XInput/LeRobot motor code and motion limits
were left unchanged. Hardware-specific ports/robot ID remain explicit local
settings; there is no safe controller-only acquisition mode in this repository.

Current candidate directions, feature voting, minimum tolerances, coverage/shape
screens and optional ADC conversion are experimental assumptions. Passing quality
cannot validate arousal, distinguish contact/motion/task artifacts, or calibrate
conductance. Mean/median and ±2 comparisons do not justify changing ±5. Overlapping
windows are correlated. Existing session/calibration metadata are not authenticated;
flat legacy files cannot prove participant identity, hence the explicit warning.

No scientific threshold, response direction or adaptation decision was changed.
Legacy z-score branches and some duplicated quality computations remain for
compatibility; simplifying them wholesale would risk changing research behavior.
Optional conversion stays provisional; acquisition metadata alone is not calibration.

## Remaining work and readiness

Implemented: acquisition, stabilization, paired baseline/task workflow, independent
live/replay comparisons, exploratory candidates, quality warnings, audit/reporting
and offline sensitivity tools. Genuinely unfinished: independent physiological
validation, justified joystick mapping validation, robust study/recovery procedures,
controller-only acquisition, and any actual task adaptation. These are not fixed by
forcing confirmation flags true. Automatic serial reconnect is deliberately absent:
a disconnect ends the recording, preserves raw data and requires a new handshake/
session rather than silently joining discontinuous clocks.

**Ready for further supervised engineering pilot checks, not validated participant
arousal detection or adaptation.** Before collecting new study data: verify the
actual UNO Q board/10-bit firmware/port, sensor setup and settling behavior; verify
manual Xbox startup/stop and all physical robot safety settings in the normal
controlled setup; exercise clean stop, sensor disconnect and restart; inspect CSVs,
sidecars, participant associations, new quality warnings and audit completeness.
Do not import or run `xbox_controller.py` as a hardware-free check: its motor workflow
requires the intended physical setup. Launch only the desktop/replay app for offline
verification: `python experiment_controller.py`.
