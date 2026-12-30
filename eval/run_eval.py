#!/usr/bin/env python3
"""兼容入口：python3 eval/run_eval.py"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from app.eval import run_eval

if __name__ == "__main__":
    run_eval()
