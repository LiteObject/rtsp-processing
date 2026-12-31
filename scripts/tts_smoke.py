#!/usr/bin/env python3
"""Manual TTS smoke test.

Generates speech with every available engine and prints the results.
Run from the project root:

    python scripts/tts_smoke.py
"""

import logging
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.tts_service import TTSService  # noqa: E402  (path setup must come first)


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s - %(levelname)s - %(message)s",
    )
    tts = TTSService()
    print("Available TTS methods:", [m.value for m in tts.get_available_methods()])
    best = tts.get_best_method()
    print("Best method for this platform:", best.value if best else "None")

    for method in tts.get_available_methods():
        path = tts.generate("Testing TTS engine", method, 1.5)
        print(f"{method.value}: {'generated ' + path if path else 'failed'}")
        if path:
            try:
                os.remove(path)
            except OSError:
                pass


if __name__ == "__main__":
    main()
