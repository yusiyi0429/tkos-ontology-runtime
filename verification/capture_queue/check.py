"""Run TLC on the World Capture queue model and compare every config with its `expect:` line.

CaptureQueue.cfg and CaptureQueueFlaky.cfg are the code as written and must pass. Each mutations/*.cfg
turns one guard off (or rolls a rule back to before #462 / #474) and must break the rule that guard
protects. gaps/*.cfg records known gaps the code does not close; they are expected to break.

The TLC/Java pin and the runner live in verification/authority_fence/check.py; this file only points
them at CaptureQueue.tla.

Usage: uv run python verification/capture_queue/check.py [--trace] [NAME ...]
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
_runner = importlib.util.spec_from_file_location("authority_fence_check", HERE.parent / "authority_fence" / "check.py")
runner = importlib.util.module_from_spec(_runner)
_runner.loader.exec_module(runner)

if __name__ == "__main__":
    sys.exit(runner.main(HERE / "CaptureQueue.tla", __doc__))
