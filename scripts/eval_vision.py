"""Labeled-frame quality evaluation for the vision stage (DPS-13).

Runs the configured vision provider over a folder of images and reports the
JSON-contract success rate, person-confirmation rate, latency, and token use.
This calls the real provider, so it needs credentials and may cost money.

Examples:
    python -m scripts.eval_vision samples/door
    python -m scripts.eval_vision samples/door --expect-present
    python -m scripts.eval_vision samples/empty --expect-absent --json out.json
"""

import argparse
import asyncio
import json
import os
import statistics
import sys
import time
from typing import Any, Dict, List

from src.config import Config
from src.image_analysis import analyze_image_async

IMAGE_EXTENSIONS = (".jpg", ".jpeg", ".png", ".bmp", ".webp")


def _collect(path: str) -> List[str]:
    """Return every usable image path under ``path``, sorted by name."""
    if os.path.isfile(path):
        return [path]
    found = []
    for root, _dirs, files in os.walk(path):
        for name in files:
            if name.lower().endswith(IMAGE_EXTENSIONS):
                found.append(os.path.join(root, name))
    return sorted(found)


def _percentile(values: List[float], fraction: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, int(round(fraction * (len(ordered) - 1))))
    return ordered[index]


async def evaluate(paths: List[str], provider: str) -> List[Dict[str, Any]]:
    """Analyze each image and return one result row per file."""
    rows: List[Dict[str, Any]] = []
    for image_path in paths:
        started = time.perf_counter()
        result = await analyze_image_async(
            image_path, provider=provider,
            temperature=Config.LLM_TEMPERATURE)
        elapsed_ms = (time.perf_counter() - started) * 1000
        rows.append({
            "file": image_path,
            "status": result.get("status"),
            "person_present": bool(result.get("person_present")),
            "announcement": result.get("announcement") or "",
            "description": result.get("description") or "",
            "provider": result.get("provider") or provider,
            "model": result.get("model"),
            "fallback_from": result.get("fallback_from"),
            "latency_ms": result.get("latency_ms", elapsed_ms),
            "input_tokens": int(result.get("input_tokens") or 0),
            "output_tokens": int(result.get("output_tokens") or 0),
        })
        print(
            f"{os.path.basename(image_path)}: {result.get('status')} "
            f"person={bool(result.get('person_present'))} "
            f"{elapsed_ms:.0f}ms")
    return rows


def summarize(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Aggregate parse success, person rate, latency, and token totals."""
    total = len(rows)
    completed = [row for row in rows if row["status"] == "person"
                 or row["status"] == "no_person"]
    latencies = [float(row["latency_ms"]) for row in completed]
    return {
        "images": total,
        "contract_ok": len(completed),
        "contract_ok_rate": len(completed) / total if total else 0.0,
        "person_rate": (
            sum(1 for row in completed if row["person_present"]) / len(completed)
            if completed else 0.0),
        "median_latency_ms": statistics.median(latencies) if latencies else 0.0,
        "p95_latency_ms": _percentile(latencies, 0.95),
        "input_tokens": sum(row["input_tokens"] for row in rows),
        "output_tokens": sum(row["output_tokens"] for row in rows),
        "empty_announcements": sum(
            1 for row in completed if not row["announcement"].strip()),
    }


def main(argv: List[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Evaluate the vision stage on a folder of labeled frames")
    parser.add_argument("path", help="Image file or directory to evaluate")
    parser.add_argument("--provider", default=Config.VISION_PROVIDER,
                        help="Provider name (default: VISION_PROVIDER)")
    parser.add_argument("--expect-present", action="store_true",
                        help="Fail when a frame is not confirmed as a person")
    parser.add_argument("--expect-absent", action="store_true",
                        help="Fail when a frame is confirmed as a person")
    parser.add_argument("--json", dest="json_path",
                        help="Write per-image rows and the summary to this file")
    args = parser.parse_args(argv)

    paths = _collect(args.path)
    if not paths:
        print(f"No images found under {args.path}", file=sys.stderr)
        return 2

    print(f"Evaluating {len(paths)} image(s) with provider={args.provider}")
    rows = asyncio.run(evaluate(paths, args.provider))
    summary = summarize(rows)
    print("\nSummary")
    for key, value in summary.items():
        print(f"  {key}: {value}")

    if args.json_path:
        with open(args.json_path, "w", encoding="utf-8") as handle:
            json.dump({"summary": summary, "rows": rows}, handle, indent=2)
        print(f"Wrote {args.json_path}")

    failures = summary["images"] - summary["contract_ok"]
    if args.expect_present:
        failures += sum(
            1 for row in rows
            if row["status"] in {"person", "no_person"} and not row["person_present"])
    if args.expect_absent:
        failures += sum(1 for row in rows if row["person_present"])
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
