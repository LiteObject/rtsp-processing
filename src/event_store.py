"""SQLite event store for the dashboard (UIM-01/UIM-17).

The worker appends events; the dashboard opens the same file read-only. WAL
mode lets readers run while the writer appends, and retention pruning bounds
the file so a long-running deployment does not grow without limit.

Note: SQLite cannot open a WAL database read-only unless the ``-shm``/``-wal``
files exist or the directory is writable, so the worker must have created the
database before the dashboard connects. The dashboard surfaces a clear error
state when it cannot attach.
"""

import json
import logging
import os
import sqlite3
import threading
import uuid
from datetime import datetime, timedelta
from typing import Any, Optional

LOGGER = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    run_id TEXT,
    camera TEXT,
    type TEXT NOT NULL,
    status TEXT,
    frame_id TEXT,
    payload TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_ts ON events(ts);
CREATE INDEX IF NOT EXISTS idx_events_type_status ON events(type, status);
"""


class StoreUnavailable(RuntimeError):
    """Raised when the dashboard cannot attach to the event database."""


def _row_to_event(row: sqlite3.Row) -> dict[str, Any]:
    """Convert a database row into the event shape used by the UI."""
    payload = {}
    try:
        payload = json.loads(row["payload"])
    except (TypeError, json.JSONDecodeError):
        LOGGER.warning("Skipping malformed event payload id=%s", row["id"])
    return {
        "id": row["id"],
        "timestamp": datetime.fromisoformat(row["ts"]),
        "type": row["type"],
        "data": payload,
        "frame_id": row["frame_id"],
        "run_id": row["run_id"],
        # Legacy rows predate the column; read-only clients may open a database
        # the worker has not migrated yet.
        "camera": row["camera"] if "camera" in row.keys() else None,
    }


class EventStore:
    """Append-only event store with read-only queries for the dashboard."""

    def __init__(self, path: str = "events.db", retention_days: int = 30,
                 max_rows: int = 100_000, read_only: bool = False):
        self.path = path
        self.retention_days = max(1, int(retention_days))
        self.max_rows = max(100, int(max_rows))
        self.read_only = read_only
        self._connection: Optional[sqlite3.Connection] = None
        self._camera_column: Optional[bool] = None
        # Reentrant: append() prunes while holding the lock.
        self._lock = threading.RLock()
        self._appends_since_prune = 0

    # -- lifecycle ---------------------------------------------------------

    def initialize(self) -> "EventStore":
        """Create the database, enable WAL, and prune once at startup."""
        if self.read_only:
            return self
        directory = os.path.dirname(os.path.abspath(self.path))
        os.makedirs(directory, exist_ok=True)
        connection = self._connect()
        connection.executescript(SCHEMA)
        self._migrate_camera_column(connection)
        connection.execute("PRAGMA journal_mode=WAL")
        connection.commit()
        self.prune()
        return self

    def _migrate_camera_column(self, connection: sqlite3.Connection) -> None:
        """Add the camera column to stores created before multi-camera support."""
        columns = {row["name"] for row in connection.execute(
            "PRAGMA table_info(events)").fetchall()}
        if "camera" not in columns:
            LOGGER.info("Migrating event store: adding camera column")
            connection.execute("ALTER TABLE events ADD COLUMN camera TEXT")
        self._camera_column = True
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_events_camera_ts"
            " ON events(camera, ts)")

    def _has_camera_column(self) -> bool:
        """True when the store supports the camera column (legacy DBs may not)."""
        if self._camera_column is None:
            try:
                columns = {row["name"] for row in self._connect().execute(
                    "PRAGMA table_info(events)").fetchall()}
            except sqlite3.Error:
                columns = set()
            self._camera_column = "camera" in columns
        return self._camera_column

    def _connect(self) -> sqlite3.Connection:
        if self._connection is not None:
            return self._connection
        if self.read_only:
            uri = f"file:{self.path}?mode=ro"
            try:
                connection = sqlite3.connect(
                    uri, uri=True, timeout=2.0, check_same_thread=False)
                connection.row_factory = sqlite3.Row
                connection.execute("SELECT 1 FROM events LIMIT 1")
            except sqlite3.Error as exc:
                raise StoreUnavailable(
                    f"Cannot open the event store read-only: {exc}. Start the "
                    "worker once so it creates events.db and its WAL files.") from exc
            self._connection = connection
            return connection

        connection = sqlite3.connect(
            self.path, timeout=5.0, check_same_thread=False)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA synchronous=NORMAL")
        connection.execute("PRAGMA busy_timeout=2000")
        self._connection = connection
        return connection

    def close(self) -> None:
        if self._connection is not None:
            try:
                self._connection.close()
            except sqlite3.Error:
                pass
            self._connection = None

    def __enter__(self) -> "EventStore":
        return self.initialize()

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.close()

    # -- writes ------------------------------------------------------------

    def append(self, event: dict[str, Any], run_id: Optional[str] = None) -> Optional[int]:
        """Insert one broadcaster event; returns the new row id."""
        if self.read_only:
            raise RuntimeError("The read-only event store cannot append")
        payload = event.get("data") or {}
        status = payload.get("status") or payload.get("reason")
        timestamp = event.get("timestamp")
        if isinstance(timestamp, datetime):
            ts = timestamp.isoformat()
        else:
            ts = str(timestamp or datetime.now().isoformat())

        with self._lock:
            connection = self._connect()
            cursor = connection.execute(
                "INSERT INTO events (ts, run_id, camera, type, status, frame_id, payload)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (ts, event.get("run_id") or run_id, event.get("camera"),
                 event.get("type"), status, event.get("frame_id"),
                 json.dumps(payload, default=str)),
            )
            connection.commit()
            self._appends_since_prune += 1
            if self._appends_since_prune >= 500:
                self._appends_since_prune = 0
                try:
                    self.prune()
                except sqlite3.Error as exc:
                    LOGGER.warning("Event store pruning failed: %s", exc)
            return cursor.lastrowid

    def import_json(self, path: str) -> int:
        """Import a legacy ``events.json`` file when the store is empty."""
        if self.read_only or not path or not os.path.exists(path):
            return 0
        if self.count() > 0:
            return 0
        try:
            with open(path, "r", encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, json.JSONDecodeError) as exc:
            LOGGER.warning("Could not import %s: %s", path, exc)
            return 0

        imported = 0
        for event in data.get("events", []) if isinstance(data, dict) else []:
            if not isinstance(event, dict) or "type" not in event:
                continue
            try:
                self.append(event)
            except (sqlite3.Error, TypeError, ValueError):
                continue
            imported += 1
        if imported:
            LOGGER.info("Imported %d events from %s", imported, path)
        return imported

    def prune(self) -> int:
        """Delete events outside the retention window or row cap."""
        if self.read_only:
            return 0
        cutoff = (datetime.now() -
                  timedelta(days=self.retention_days)).isoformat()
        deleted = 0
        with self._lock:
            connection = self._connect()
            cursor = connection.execute(
                "DELETE FROM events WHERE ts < ?", (cutoff,))
            deleted += cursor.rowcount
            cursor = connection.execute(
                "DELETE FROM events WHERE id NOT IN "
                "(SELECT id FROM events ORDER BY id DESC LIMIT ?)",
                (self.max_rows,),
            )
            deleted += cursor.rowcount
            connection.commit()
            try:
                connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                if deleted > 1000:
                    connection.execute("VACUUM")
            except sqlite3.Error as exc:
                LOGGER.warning("Event store maintenance failed: %s", exc)
        if deleted:
            LOGGER.info("Pruned %d old events", deleted)
        return deleted

    # -- reads -------------------------------------------------------------

    def count(self, event_type: Optional[str] = None,
              status: Optional[str] = None,
              since: Optional[datetime] = None) -> int:
        """Count events matching the filters."""
        query = "SELECT COUNT(*) AS total FROM events WHERE 1=1"
        params: list[Any] = []
        if event_type:
            query += " AND type = ?"
            params.append(event_type)
        if status:
            query += " AND status = ?"
            params.append(status)
        if since:
            query += " AND ts >= ?"
            params.append(since.isoformat())
        row = self._connect().execute(query, params).fetchone()
        return int(row["total"]) if row else 0

    def recent(self, limit: int = 100, after_id: int = 0,
               event_type: Optional[str] = None,
               status: Optional[str] = None,
               search: Optional[str] = None,
               offset: int = 0,
               camera: Optional[str] = None) -> list[dict[str, Any]]:
        """Return recent events newest-first, optionally filtered."""
        query = "SELECT * FROM events WHERE id > ?"
        params: list[Any] = [int(after_id)]
        if event_type:
            query += " AND type = ?"
            params.append(event_type)
        if status:
            query += " AND status = ?"
            params.append(status)
        if camera and self._has_camera_column():
            query += " AND camera = ?"
            params.append(camera)
        if search:
            query += " AND payload LIKE ?"
            params.append(f"%{search}%")
        query += " ORDER BY id DESC LIMIT ? OFFSET ?"
        params.extend([int(limit), int(offset)])
        rows = self._connect().execute(query, params).fetchall()
        return [_row_to_event(row) for row in rows]

    def latest_person_alert(self, camera: Optional[str] = None,
                            statuses: Optional[Any] = None) -> Optional[dict[str, Any]]:
        """Return the newest gate-accepted person detection event.

        Gate-accepted means the vision model confirmed a person (the
        detection statuses in ``statuses``); this is pre-notification, so
        muted/outside-schedule announcements still count. ``None`` matches
        any camera, matching the legacy rows without a camera column.
        """
        if not statuses:
            return None
        placeholders = ",".join("?" for _ in statuses)
        query = (
            "SELECT * FROM events WHERE type = 'detection'"
            f" AND status IN ({placeholders})"
        )
        params: list[Any] = list(statuses)
        if camera:
            if not self._has_camera_column():
                return None
            query += " AND camera = ?"
            params.append(camera)
        query += " ORDER BY id DESC LIMIT 1"
        row = self._connect().execute(query, params).fetchone()
        return _row_to_event(row) if row else None

    def latest_subject_alert(self, camera: Optional[str] = None,
                             person_statuses: Optional[Any] = None,
                             animal_statuses: Optional[Any] = None,
                             ) -> Optional[dict[str, Any]]:
        """Return the newest qualifying subject alert for the Live dot.

        A fresh person (vision-confirmed) takes precedence over an animal
        when both are within reach; otherwise the newest of the two kinds
        wins. The returned event gains a ``subject_label``: "person" for
        people, generic "animal" for every animal_subject event (the raw
        YOLO species stays in the payload as raw_subject for debugging).
        """
        person = (self.latest_person_alert(camera=camera,
                                           statuses=person_statuses)
                  if person_statuses else None)
        animal = (self.latest_person_alert(camera=camera,
                                           statuses=animal_statuses)
                  if animal_statuses else None)
        chosen = None
        if person is not None and animal is not None:
            chosen = (person
                      if (person.get("timestamp") or datetime.min)
                      >= (animal.get("timestamp") or datetime.min)
                      else animal)
            # Person precedence when both are fresh is deliberate: the
            # newest-person check above already picks the later event;
            # equal timestamps keep the person.
        elif person is not None:
            chosen = person
        elif animal is not None:
            chosen = animal
        if chosen is None:
            return None
        payload = chosen.get("data") or {}
        is_person = bool(
            person_statuses and payload.get("status") in person_statuses)
        subject = str(payload.get("subject") or "").strip().casefold()
        if not is_person:
            # Collapse every animal species: older events carrying a raw
            # species (dog/cat/...) in subject still display as generic.
            subject = "animal"
        elif not subject or subject != "person":
            subject = "person"
        chosen = dict(chosen)
        chosen["subject_label"] = subject
        return chosen

    def cameras(self) -> list[str]:
        """Return the distinct camera names recorded in the store."""
        if not self._has_camera_column():
            return []
        rows = self._connect().execute(
            "SELECT DISTINCT camera FROM events"
            " WHERE camera IS NOT NULL AND camera != '' ORDER BY camera"
        ).fetchall()
        return [row["camera"] for row in rows]

    def hourly_activity(self, hours: int = 24) -> list[dict[str, Any]]:
        """Count events per hour for the timeline chart."""
        since = (datetime.now() - timedelta(hours=hours)).isoformat()
        rows = self._connect().execute(
            "SELECT substr(ts, 1, 13) AS bucket, COUNT(*) AS total "
            "FROM events WHERE ts >= ? GROUP BY bucket ORDER BY bucket",
            (since,),
        ).fetchall()
        return [{"bucket": row["bucket"], "total": int(row["total"])}
                for row in rows]

    def hourly_activity_by_camera(self, hours: int = 24) -> list[dict[str, Any]]:
        """Count events per hour and camera for the timeline chart."""
        if not self._has_camera_column():
            return [{"bucket": row["bucket"], "camera": "",
                     "total": row["total"]} for row in self.hourly_activity(hours)]
        since = (datetime.now() - timedelta(hours=hours)).isoformat()
        rows = self._connect().execute(
            "SELECT substr(ts, 1, 13) AS bucket,"
            " COALESCE(camera, '') AS camera, COUNT(*) AS total"
            " FROM events WHERE ts >= ? GROUP BY bucket, camera ORDER BY bucket",
            (since,),
        ).fetchall()
        return [{"bucket": row["bucket"], "camera": row["camera"],
                 "total": int(row["total"])} for row in rows]

    def camera_type_totals(
        self, since: Optional[datetime] = None
    ) -> dict[str, dict[str, int]]:
        """Return per-camera event counts keyed by type; legacy rows are 'unknown'."""
        if not self._has_camera_column():
            return {"unknown": self.type_totals(since)}
        query = ("SELECT COALESCE(NULLIF(camera, ''), 'unknown') AS camera,"
                 " type, COUNT(*) AS total FROM events")
        params: list[Any] = []
        if since:
            query += " WHERE ts >= ?"
            params.append(since.isoformat())
        query += " GROUP BY camera, type"
        rows = self._connect().execute(query, params).fetchall()
        totals: dict[str, dict[str, int]] = {}
        for row in rows:
            totals.setdefault(row["camera"], {})[row["type"]] = int(row["total"])
        return totals

    def type_totals(self, since: Optional[datetime] = None) -> dict[str, int]:
        """Return total counts per event type."""
        query = "SELECT type, COUNT(*) AS total FROM events"
        params: list[Any] = []
        if since:
            query += " WHERE ts >= ?"
            params.append(since.isoformat())
        query += " GROUP BY type"
        rows = self._connect().execute(query, params).fetchall()
        return {row["type"]: int(row["total"]) for row in rows}

    def token_totals(self, since: Optional[datetime] = None) -> dict[str, int]:
        """Sum the vision tokens recorded on analysis events (DPS-09)."""
        query = (
            "SELECT COALESCE(SUM(CAST(json_extract(payload, '$.input_tokens') "
            "AS INTEGER)), 0) AS input_tokens, "
            "COALESCE(SUM(CAST(json_extract(payload, '$.output_tokens') "
            "AS INTEGER)), 0) AS output_tokens FROM events "
            "WHERE type = 'analysis'"
        )
        params: list[Any] = []
        if since:
            query += " AND ts >= ?"
            params.append(since.isoformat())
        row = self._connect().execute(query, params).fetchone()
        if row is None:
            return {"input_tokens": 0, "output_tokens": 0}
        return {
            "input_tokens": int(row["input_tokens"] or 0),
            "output_tokens": int(row["output_tokens"] or 0),
        }

    def events_for_frame(self, frame_id: str) -> list[dict[str, Any]]:
        """Return every event recorded for one capture cycle, oldest first."""
        rows = self._connect().execute(
            "SELECT * FROM events WHERE frame_id = ? ORDER BY id",
            (frame_id,),
        ).fetchall()
        return [_row_to_event(row) for row in rows]

    def events_for_image(self, image_path: str,
                         camera: Optional[str] = None) -> list[dict[str, Any]]:
        """Return every event tied to one capture, oldest first.

        The saved image and the renamed ``_Detected`` copy share a prefix, so a
        name match finds both. Frame correlation then pulls in events that omit
        the path (analysis failures, detection decisions) so the detail view
        has the full story even for old rows. Pass ``camera`` to keep identical
        filenames in different camera folders from cross-linking.
        """
        stem = os.path.basename(image_path).replace("_Detected", "")
        escaped = (stem.replace("\\", "\\\\").replace("%", "\\%")
                   .replace("_", "\\_"))
        query = "SELECT * FROM events WHERE payload LIKE ? ESCAPE '\\'"
        params: list[Any] = [f"%{escaped}%"]
        if camera and self._has_camera_column():
            query += " AND camera = ?"
            params.append(camera)
        rows = self._connect().execute(query, tuple(params)).fetchall()
        frame_ids = {row["frame_id"] for row in rows if row["frame_id"]}
        if frame_ids:
            placeholders = ", ".join("?" for _ in frame_ids)
            rows = list(rows) + self._connect().execute(
                f"SELECT * FROM events WHERE frame_id IN ({placeholders})",
                tuple(frame_ids),
            ).fetchall()
        events = {row["id"]: _row_to_event(row) for row in rows}
        return [events[key] for key in sorted(events)]

    def latest_notification(self, image_path: str,
                            camera: Optional[str] = None) -> Optional[dict[str, Any]]:
        """Return the newest notification event that references an image path."""
        query = ("SELECT * FROM events WHERE type = 'notification'"
                 " AND payload LIKE ?")
        params: list[Any] = [f'%{os.path.basename(image_path)}%']
        if camera and self._has_camera_column():
            query += " AND camera = ?"
            params.append(camera)
        query += " ORDER BY id DESC LIMIT 1"
        rows = self._connect().execute(query, tuple(params)).fetchall()
        return _row_to_event(rows[0]) if rows else None

    def last_error(self) -> Optional[dict[str, Any]]:
        """Return the newest analysis or detection error, if any."""
        rows = self._connect().execute(
            "SELECT * FROM events WHERE status IN ('error', 'hourly_cap', 'cooldown') "
            "ORDER BY id DESC LIMIT 1"
        ).fetchall()
        return _row_to_event(rows[0]) if rows else None


def new_run_id() -> str:
    """Short identifier for one worker process, used to group a run's events."""
    return uuid.uuid4().hex[:8]
