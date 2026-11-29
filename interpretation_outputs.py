"""Shared display and audit handling for independent GSR and joystick windows."""

import json


class InterpretationOutputs:
    def setup_interpretations(self, baseline, gsr_stream, xbox_stream, interpreter=None,
                              audit_path=None, joystick_interpreter=None,
                              joystick_audit_path=None, task_context=None):
        self.baseline = baseline
        self.gsr = gsr_stream
        self.xbox = xbox_stream
        self.interpreter = interpreter
        self.audit_path = audit_path
        self.interpretation = None
        self.interpretation_error = None
        self.gsr_status = ""
        self.joystick_interpreter = joystick_interpreter
        self.joystick_audit_path = joystick_audit_path
        self.task_context = task_context or {}
        self.joystick_interpretation = None
        self.joystick_error = None
        self.xbox_status = ""

    def record_joystick(self, result):
        start, end, samples = self.xbox.rolling.last_window
        status, values = result
        record = self.joystick_interpreter.evaluate(start, end, values, samples, status, self.task_context)
        if hasattr(self.xbox, "path"):
            record["source_csv"] = str(self.xbox.path)
        if self.joystick_audit_path is not None:
            try:
                with self.joystick_audit_path.open("a", encoding="utf-8") as stream:
                    stream.write(json.dumps(record, allow_nan=False) + "\n")
            except OSError as error:
                self.joystick_error = f"Could not write joystick audit: {error}"
        self.joystick_interpretation = record

    def joystick_interpretation_text(self):
        if self.xbox.error or self.joystick_error:
            return f"uncertain · {self.xbox.error or self.joystick_error}"
        if self.xbox_status.startswith("Samples are stale"):
            if self.joystick_interpreter:
                self.joystick_interpreter.reset_persistence()
            self.joystick_interpretation = None
            return f"uncertain · {self.xbox_status}"
        record = self.joystick_interpretation
        if record is None:
            return f"uncertain · {self.xbox_status or 'Waiting for the first joystick window.'}"
        context = ", ".join(f"{key}={value}" for key, value in record["task_context"].items())
        coverage = record["coverage_percent"]
        lines = [
            f"Experimental interpretation · {record['state']}", record["timing_status"],
            f"Coverage {coverage:.2f}%" if coverage is not None else "Coverage unavailable",
            f"Task context · {context or 'unavailable'}",
        ]
        if record.get("experimental_notice"):
            lines.insert(0, record["experimental_notice"])
        for metric, item in record["features"].items():
            observed = item["observed_change"]
            detail = f" (observed {observed})" if observed != item["change_state"] else ""
            lines.append(f"{metric}: {item['change_state']}{detail}; current={item['value']}, "
                         f"baseline={item['baseline']['mean']}, difference={item['difference']}, tolerance={item.get('tolerance')}")
        if "confirmed_evidence" in record:
            lines.append("Temporal candidate only; confirmed evidence: NO; eligible for adaptation: NO.")
        if record.get("support_counts"):
            lines.append(f"Supporting voting features (idle excluded): {record['support_counts']}")
        if record.get("proposed_state"):
            lines.append(f"Observed candidate: {record['proposed_state']}; persistence: {record['persistence']}")
        feature_reasons = dict.fromkeys(
            reason for item in record["features"].values() for reason in item["reasons"]
        )
        return "\n".join(lines + list(dict.fromkeys([*record["reasons"], *feature_reasons])))

    def record_interpretation(self, result):
        self.write_interpretation(*self.gsr.rolling.last_window, result)

    def write_interpretation(self, start, end, samples, result):
        status, values = result
        current = values["mean_gsr_raw"] if values is not None else None
        record = self.interpreter.evaluate(start, end, current, samples, status)
        if hasattr(self.gsr, "path"):
            record["source_csv"] = str(self.gsr.path)
        if self.audit_path is not None:
            try:
                with self.audit_path.open("a", encoding="utf-8") as stream:
                    stream.write(json.dumps(record, allow_nan=False) + "\n")
            except OSError as error:
                self.interpretation_error = f"Could not write interpretation log: {error}"
        self.interpretation = record

    def interpretation_text(self):
        if self.gsr.error:
            return f"No valid prediction · {self.gsr.error}\nInterpretation state: uncertain"
        record = self.interpretation
        if self.gsr_status.startswith("Samples are stale"):
            if self.interpreter:
                self.interpreter.reset_persistence()
            self.interpretation = None
            return f"No valid prediction · {self.gsr_status}\nInterpretation state: uncertain"
        if record is None:
            return "No valid prediction · Waiting for a complete GSR window.\nInterpretation state: uncertain"
        if record.get("rules", {}).get("mode") == "baseline_comparison":
            from gsr_display import format_detection
            return format_detection(record, self.interpretation_error)
        if self.interpretation_error:
            return f"No valid prediction · {self.interpretation_error}"
        def number(value):
            return "unavailable" if value is None else f"{value:.4g}"
        lines = [
            f"Experimental interpretation · {record['state']}",
            record["timing_status"],
            f"Mean {number(record['raw_mean_adc'])} ADC · baseline {number(record['baseline_mean_adc'])} ADC · "
            f"change {number(record['difference_adc'])} ADC · z {number(record['z_score'])}",
            f"Coverage {number(record['coverage_percent'])}%",
            *record["reasons"],
        ]
        if record.get("observed_adc_change"):
            lines.append(f"Observed ADC change: {record['observed_adc_change']} (tolerance ±{record['tolerance_adc']} ADC)")
            lines.append(f"Reliability: {record['reliability']}; observed candidate: {record['proposed_state']}; persistence: {record['persistence']}")
        if "confirmed_evidence" in record and "reliability" in record:
            quality_label = "PASS" if record.get("baseline_quality_passed") else "FAIL / unavailable"
            lines[0:0] = [f"Reliability: {record['reliability']} · Baseline quality: {quality_label}"]
            if record.get("baseline_quality_warnings"):
                lines.insert(1, "Baseline quality warnings: " + "; ".join(record["baseline_quality_warnings"]))
            lines.append("Temporal persistence only — not confirmed arousal evidence. Adaptation eligible: NO.")
            shape = record.get("baseline_shape_quality") or {}
            if shape.get("available"):
                slopes = ", ".join(number(item.get("drift_adc_per_s")) for item in shape.get("segments", []))
                limits = shape.get("settings") or {}
                lines.append(f"Baseline first/final difference: {number(shape.get('first_last_difference_adc'))} ADC "
                             f"(experimental limit {number(limits.get('max_first_last_difference_adc'))}); "
                             f"local slopes: {slopes} ADC/s (limit ±{number(limits.get('max_abs_segment_drift'))}); "
                             f"turn: {number(shape.get('nonmonotonic_turn_adc'))} ADC "
                             f"(limit {number(limits.get('nonmonotonic_turn_adc'))}).")
        if "confirmed_evidence" in record and "reliability" not in record:
            lines.append("Temporal candidate only; confirmed evidence: NO; eligible for adaptation: NO.")
        if record.get("experimental_notice"):
            lines = [record["experimental_notice"], record["rules"]["direction_evidence"], *lines]
        return "\n".join(lines)

