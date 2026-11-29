"""Session-tagged firmware acquisition reports and recording sidecars."""

import json
from pathlib import Path


def unknown_acquisition() -> dict:
    return {
        "schema_version": 1, "status": "unverified",
        "adc_bits": None, "adc_min": None, "adc_max": None,
        "sampling_interval_ms": None, "board": None, "core": None,
        "reason": "No session-matched firmware acquisition report.",
    }


def parse_acquisition(line: bytes, session: bytes) -> dict | None:
    fields = line.split(b",")
    if len(fields) != 6 or fields[:2] != [b"META", session]:
        return None
    bits, interval, board, core = fields[2:]
    if bits != b"10" or interval != b"125" or (board, core) not in (
        (b"uno_q", b"zephyr"), (b"uno_r3", b"avr"),
    ):
        return None
    return {
        "schema_version": 1, "status": "firmware_reported",
        "adc_bits": 10, "adc_min": 0, "adc_max": 1023,
        "sampling_interval_ms": 125, "board": board.decode("ascii"), "core": core.decode("ascii"),
        "reason": "Settings reported by the firmware for the active START session.",
    }


def acquisition_path(recording: Path) -> Path:
    return recording.with_suffix(".acquisition.json")


def read_acquisition(recording: Path) -> dict:
    """Absence of a sidecar never implies a 10-bit historical recording."""
    try:
        with acquisition_path(recording).open(encoding="utf-8") as stream:
            return json.load(stream)
    except FileNotFoundError:
        return unknown_acquisition()


def write_acquisition(recording: Path, metadata: dict, session: bytes, port: str, baud: int) -> None:
    with acquisition_path(recording).open("x", encoding="utf-8") as stream:
        json.dump({
            **metadata, "serial_session_id": session.decode("ascii"),
            "port": port, "baud": baud,
            "calibration_status": "unverified",
            "adc_reference_voltage": None,
            "limitations": "ADC scale report does not verify sensor calibration, supply voltage, or conductance accuracy.",
        }, stream, indent=2)
