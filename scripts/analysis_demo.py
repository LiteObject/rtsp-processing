#!/usr/bin/env python3
"""Analyze one or more images with the configured vision model.

Run from the project root:

    python scripts/analysis_demo.py images/capture_1.jpg
    python scripts/analysis_demo.py            # uses a sample path
"""

import asyncio
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.image_analysis import process_multiple_images_async  # noqa: E402


def main() -> None:
    paths = sys.argv[1:] or ["images/capture_sample.jpg"]
    results = asyncio.run(process_multiple_images_async(paths))
    for path, result in zip(paths, results, strict=False):
        print(f"{path}: {json.dumps(result, default=str)}")


if __name__ == "__main__":
    main()
