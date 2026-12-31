#!/usr/bin/env python3
"""Standalone Streamlit entry point: ``streamlit run run_ui.py``."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from src.ui_dashboard import main  # noqa: E402

if __name__ == "__main__":
    main()
