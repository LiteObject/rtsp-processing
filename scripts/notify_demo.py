#!/usr/bin/env python3
"""Send demo notifications through the configured providers.

Run from the project root:

    python scripts/notify_demo.py            # one announcement + dedup demo
    python scripts/notify_demo.py --test     # also speak to every provider
"""

import argparse
import asyncio
import logging
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.config import Config  # noqa: E402
from src.notification_dispatcher import NotificationDispatcher  # noqa: E402


def main(send_test: bool = False) -> None:
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s - %(levelname)s - %(message)s")

    if not Config.GOOGLE_DEVICE_IP:
        logging.info(
            "GOOGLE_DEVICE_IP is not set; only the local speaker is configured")

    dispatcher = NotificationDispatcher(
        google_device_ip=Config.GOOGLE_DEVICE_IP or "",
        google_device_name=Config.GOOGLE_DEVICE_NAME,
    )

    try:
        success = dispatcher.dispatch(
            "Person detected: Someone is at the door")
        print(f"Notification sent: {success}")

        duplicate = dispatcher.dispatch(
            "Person detected: Someone is at the door")
        print(f"Duplicate suppressed: {duplicate}")

        if send_test:
            results = asyncio.run(dispatcher.test_all_providers())
            for target, result in results.items():
                print(f"{target.value}: {'OK' if result else 'FAILED'}")
    finally:
        dispatcher.cleanup()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Notification dispatcher demo")
    parser.add_argument("--test", action="store_true",
                        help="Send a test message to every provider")
    main(send_test=parser.parse_args().test)
