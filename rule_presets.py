"""Named rule sets used by the live and replay interfaces."""
from pathlib import Path

EXPERIMENTAL = "Experimental heuristic"
CONSERVATIVE = "Conservative"
NOTICE = "Experimental heuristic — arousal interpretation not validated"
RULE_OPTIONS = (EXPERIMENTAL, CONSERVATIVE)
CONFIG_DIR = Path(__file__).resolve().parent / "config"


def preset_path(source, selection):
    return CONFIG_DIR / f"{source}_experimental.json" if selection == EXPERIMENTAL else None
