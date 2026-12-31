"""
Event broadcasting system for real-time UI updates.
"""
import collections
import contextlib
import json
import logging
import os
import sqlite3
import tempfile
import threading
import time
from typing import Dict, Any, List
from datetime import datetime

from .event_schema import EventType
from .event_store import EventStore, new_run_id


class EventBroadcaster:
    """Thread-safe event broadcaster for real-time UI updates."""

    def __init__(self, max_events: int = 100, persist_file: str = "events.json",
                 batch_interval: float = 2.0, store: EventStore | None = None,
                 run_id: str | None = None):
        self.events: collections.deque[Dict[str, Any]] = collections.deque(
            maxlen=max_events)
        self._lock = threading.Lock()
        self.persist_file = persist_file
        self.max_events = max_events
        self._last_load_time = 0.0
        self._batch_interval = batch_interval
        self._persist_timer: threading.Timer | None = None
        self._dirty = False
        self._store: EventStore | None = None
        self.run_id = run_id or new_run_id()
        self._load_persisted_events()
        if store is not None:
            self.attach_store(store)

    def attach_store(self, store: EventStore) -> None:
        """Write future events to the SQLite store and import legacy JSON once."""
        store.initialize()
        store.import_json(self.persist_file)
        self._store = store

    def detach_store(self) -> None:
        """Stop writing to the SQLite store."""
        self._store = None

    def _load_persisted_events(self):
        """Load persisted events from file if newer than last load."""
        if not os.path.exists(self.persist_file):
            return

        try:
            # Check if file is newer than our last load
            file_mtime = os.path.getmtime(self.persist_file)
            if file_mtime <= self._last_load_time:
                return  # No need to reload

            with open(self.persist_file, 'r', encoding='utf-8') as f:
                data = json.load(f)

            if not isinstance(data, dict):
                return

            # Build the replacement window first so a bad row cannot clear it.
            loaded = []
            for event_data in data.get('events', []):
                if not isinstance(event_data, dict):
                    continue
                try:
                    event_data = dict(event_data)
                    event_data['timestamp'] = datetime.fromisoformat(
                        event_data['timestamp'])
                except (KeyError, TypeError, ValueError):
                    continue
                loaded.append(event_data)

            self.events.clear()
            self.events.extend(loaded)
            self._last_load_time = file_mtime
        except (json.JSONDecodeError, KeyError, ValueError, OSError, TypeError):
            # If file is corrupted or invalid, start fresh
            pass

    def _persist_events(self) -> bool:
        """Write the event window atomically so readers never see partial JSON.

        Returns True when the file was replaced; callers keep the buffer dirty
        on failure so the next attempt can retry.
        """
        try:
            events_data = []
            for event in self.events:
                # Convert datetime to ISO string for JSON serialization
                event_copy = event.copy()
                event_copy['timestamp'] = event['timestamp'].isoformat()
                events_data.append(event_copy)

            data = {
                'events': events_data,
                'last_updated': datetime.now().isoformat()
            }

            directory = os.path.dirname(os.path.abspath(self.persist_file))
            os.makedirs(directory, exist_ok=True)
            file_descriptor, temp_path = tempfile.mkstemp(
                prefix=".events-", suffix=".tmp", dir=directory)
            try:
                with os.fdopen(file_descriptor, 'w', encoding='utf-8') as handle:
                    json.dump(data, handle, ensure_ascii=False, indent=2)
                    handle.flush()
                    os.fsync(handle.fileno())

                # Windows can refuse the replace while a reader holds the file.
                for attempt in range(6):
                    try:
                        os.replace(temp_path, self.persist_file)
                        break
                    except PermissionError:
                        if attempt == 5:
                            raise
                        time.sleep(0.05 * (attempt + 1))
            except OSError:
                with contextlib.suppress(OSError):
                    os.unlink(temp_path)
                raise
        except (OSError, TypeError):
            # If persistence fails, continue without it and retry next time.
            logging.debug("Event persistence failed", exc_info=True)
            return False
        return True

    def emit(self, event_type: "EventType | str", data: Dict[str, Any],
             frame_id: str | None = None, camera: str | None = None):
        """Emit an event with timestamp, optional frame id, and camera name."""
        if isinstance(event_type, EventType):
            event_type = event_type.value
        event = {
            'timestamp': datetime.now(),
            'type': event_type,
            'data': data,
            'run_id': self.run_id,
        }
        if frame_id:
            event['frame_id'] = frame_id
        if camera:
            event['camera'] = camera
        with self._lock:
            self.events.append(event)
            if self._store is not None:
                try:
                    self._store.append(event)
                except (sqlite3.Error, RuntimeError, ValueError, TypeError) as exc:
                    logging.warning("Event store append failed: %s", exc)
            self._dirty = True
            self._schedule_persist()

    def get_recent_events(self, limit: int = 50) -> List[Dict[str, Any]]:
        """Get recent events without memory churn."""
        # Reload from file to get latest events from other processes
        with self._lock:
            self._load_persisted_events()
            return list(self.events)[-limit:] if limit < len(self.events) else list(self.events)

    def _schedule_persist(self):
        """Schedule persistence after a delay to batch multiple events."""
        if self._persist_timer and self._persist_timer.is_alive():
            self._persist_timer.cancel()

        self._persist_timer = threading.Timer(
            self._batch_interval, self._persist_if_dirty)
        self._persist_timer.start()

    def _persist_if_dirty(self):
        """Persist events only if there are changes."""
        with self._lock:
            if self._dirty and self._persist_events():
                self._dirty = False

    def cleanup(self):
        """Clean up timer resources and flush pending events."""
        if self._persist_timer and self._persist_timer.is_alive():
            self._persist_timer.cancel()
        # Persist any remaining dirty events before cleanup
        with self._lock:
            if self._dirty and self._persist_events():
                self._dirty = False


# Global broadcaster instance
broadcaster = EventBroadcaster()
