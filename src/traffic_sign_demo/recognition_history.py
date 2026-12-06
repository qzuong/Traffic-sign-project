"""Persistent, per-video recognition evidence and historical frame review data."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from contextlib import contextmanager
import hashlib
import json
import math
import os
from pathlib import Path
from threading import Event
from concurrent.futures import CancelledError
import sqlite3
import time
from uuid import uuid4

import cv2
import numpy as np

from .alert_tracking import AlertTracks
from .vision import ClassifiedDetection, DisplayFrame, clip_bbox, draw_overlay
from .vietnamese_labels import VIETNAMESE_CLASSES

_FINGERPRINT_BLOCK_BYTES = 1024 * 1024


@dataclass(frozen=True)
class RecognitionHistorySession:
    session_id: str
    video_path: str
    video_name: str
    fingerprint: str
    created_at: str
    detection_count: int


@dataclass(frozen=True)
class RecognitionHistoryEntry:
    entry_id: int
    session_id: str
    track_id: int | None
    class_id: int
    class_name_vi: str
    yolo_class_id: int
    yolo_class_name: str
    yolo_confidence: float
    cnn_confidence: float | None
    first_frame_index: int
    last_frame_index: int
    representative_frame_index: int
    first_seen_timestamp_ms: float
    last_seen_timestamp_ms: float
    timestamp_ms: float
    bbox: tuple[float, float, float, float]
    thumbnail: bytes | None = None


def video_fingerprint(path: str | Path, *, cancel: Event | None = None) -> str:
    """Compute a content SHA-256 so moved or replaced files can be distinguished."""
    video_path = Path(path)
    digest = hashlib.sha256()
    with video_path.open("rb") as stream:
        while block := stream.read(_FINGERPRINT_BLOCK_BYTES):
            if cancel is not None and cancel.is_set():
                raise CancelledError
            digest.update(block)
    return digest.hexdigest()


class RecognitionHistoryStore:
    """Store analysis sessions and one representative record per tracked sign."""

    def __init__(self, directory: Path | None = None) -> None:
        base = directory or (
            Path(os.environ.get("LOCALAPPDATA") or Path.home())
            / "TrafficSignDemo"
            / "recognition-history"
        )
        self.directory = Path(base)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.path = self.directory / "recognition-history.sqlite3"
        with self._connection() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS sessions (
                    session_id TEXT PRIMARY KEY,
                    video_path TEXT NOT NULL,
                    video_name TEXT NOT NULL,
                    fingerprint TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS detections (
                    entry_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id TEXT NOT NULL REFERENCES sessions(session_id),
                    track_key TEXT NOT NULL,
                    track_id INTEGER,
                    class_id INTEGER NOT NULL,
                    class_name_vi TEXT NOT NULL,
                    yolo_class_id INTEGER NOT NULL,
                    yolo_class_name TEXT NOT NULL,
                    yolo_confidence REAL NOT NULL,
                    cnn_confidence REAL,
                    first_frame_index INTEGER NOT NULL,
                    last_frame_index INTEGER NOT NULL,
                    representative_frame_index INTEGER NOT NULL,
                    first_seen_timestamp_ms REAL NOT NULL,
                    last_seen_timestamp_ms REAL NOT NULL,
                    timestamp_ms REAL NOT NULL,
                    bbox_json TEXT NOT NULL,
                    UNIQUE(session_id, track_key)
                );
                CREATE INDEX IF NOT EXISTS detections_by_session
                    ON detections(session_id, representative_frame_index, entry_id);
                """
            )
            if not any(row["name"] == "thumbnail" for row in connection.execute("PRAGMA table_info(detections)")):
                connection.execute("ALTER TABLE detections ADD COLUMN thumbnail BLOB")

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=5.0)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    @contextmanager
    def _connection(self):
        connection = self._connect()
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def start_session(self, video_path: str | Path) -> RecognitionHistorySession:
        path = Path(video_path).resolve()
        fingerprint = video_fingerprint(path)
        session_id = uuid4().hex
        created_at = datetime.now(timezone.utc).isoformat()
        with self._connection() as connection:
            connection.execute(
                """INSERT INTO sessions
                   (session_id, video_path, video_name, fingerprint, created_at)
                   VALUES (?, ?, ?, ?, ?)""",
                (session_id, str(path), path.name, fingerprint, created_at),
            )
        return RecognitionHistorySession(
            session_id, str(path), path.name, fingerprint, created_at, 0
        )

    def list_sessions(self) -> tuple[RecognitionHistorySession, ...]:
        with self._connection() as connection:
            rows = connection.execute(
                """SELECT s.session_id, s.video_path, s.video_name, s.fingerprint,
                          s.created_at, COUNT(d.entry_id) AS detection_count
                   FROM sessions s LEFT JOIN detections d USING (session_id)
                   GROUP BY s.session_id
                   ORDER BY s.created_at DESC"""
            ).fetchall()
        return tuple(self._session_from_row(row) for row in rows)

    def get_session(self, session_id: str) -> RecognitionHistorySession | None:
        with self._connection() as connection:
            row = connection.execute(
                """SELECT s.session_id, s.video_path, s.video_name, s.fingerprint,
                          s.created_at, COUNT(d.entry_id) AS detection_count
                   FROM sessions s LEFT JOIN detections d USING (session_id)
                   WHERE s.session_id = ? GROUP BY s.session_id""",
                (session_id,),
            ).fetchone()
        return self._session_from_row(row) if row is not None else None

    def relink_session(self, session_id: str, video_path: str | Path) -> None:
        path = Path(video_path).resolve()
        with self._connection() as connection:
            cursor = connection.execute(
                "UPDATE sessions SET video_path = ?, video_name = ? WHERE session_id = ?",
                (str(path), path.name, session_id),
            )
            if cursor.rowcount != 1:
                raise ValueError(f"Unknown recognition history session: {session_id}")

    def list_entries(self, session_id: str) -> tuple[RecognitionHistoryEntry, ...]:
        with self._connection() as connection:
            rows = connection.execute(
                """SELECT * FROM detections WHERE session_id = ?
                   ORDER BY representative_frame_index, entry_id""",
                (session_id,),
            ).fetchall()
        return tuple(self._entry_from_row(row) for row in rows)

    def record_detection(
        self,
        session_id: str,
        detection: ClassifiedDetection,
        frame_id: int,
        timestamp_ms: float,
        track_id: int | None,
        detection_index: int,
        thumbnail: bytes | None = None,
    ) -> bool:
        return self.record_frame(
            session_id, frame_id, timestamp_ms, [(detection, track_id, detection_index, thumbnail)]
        ) == 1

    def record_frame(
        self,
        session_id: str,
        frame_id: int,
        timestamp_ms: float,
        detections: list[tuple[ClassifiedDetection, int | None, int, bytes | None]],
    ) -> int:
        if not detections:
            return 0
        with self._connection() as connection:
            return sum(
                self._record_detection(connection, session_id, detection, frame_id, timestamp_ms,
                                       track_id, detection_index, thumbnail)
                for detection, track_id, detection_index, thumbnail in detections
            )

    @staticmethod
    def _record_detection(
        connection: sqlite3.Connection,
        session_id: str,
        detection: ClassifiedDetection,
        frame_id: int,
        timestamp_ms: float,
        track_id: int | None,
        detection_index: int,
        thumbnail: bytes | None,
    ) -> bool:
        if frame_id < 0 or detection.cnn_class_id not in VIETNAMESE_CLASSES:
            return False
        values = (
            detection.yolo_confidence,
            detection.cnn_score,
            timestamp_ms,
            *detection.bbox,
        )
        if not all(math.isfinite(float(value)) for value in values):
            return False
        if not (0 <= detection.yolo_confidence <= 1 and 0 <= detection.cnn_score <= 1):
            return False
        if clip_bbox(detection.bbox, 1_000_000, 1_000_000) is None:
            return False
        track_key = (
            f"track:{track_id}"
            if track_id is not None
            else f"frame:{frame_id}:detection:{detection_index}"
        )
        existing = connection.execute(
            "SELECT * FROM detections WHERE session_id = ? AND track_key = ?",
            (session_id, track_key),
        ).fetchone()
        if existing is None:
            connection.execute(
                """INSERT INTO detections (
                    session_id, track_key, track_id, class_id, class_name_vi,
                    yolo_class_id, yolo_class_name, yolo_confidence, cnn_confidence,
                    first_frame_index, last_frame_index, representative_frame_index,
                    first_seen_timestamp_ms, last_seen_timestamp_ms, timestamp_ms,
                    bbox_json, thumbnail
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    session_id,
                    track_key,
                    track_id,
                    detection.cnn_class_id,
                    VIETNAMESE_CLASSES[detection.cnn_class_id],
                    detection.yolo_class_id,
                    detection.yolo_class_name,
                    detection.yolo_confidence,
                    detection.cnn_score,
                    frame_id,
                    frame_id,
                    frame_id,
                    timestamp_ms,
                    timestamp_ms,
                    timestamp_ms,
                    json.dumps(detection.bbox),
                    thumbnail,
                ),
            )
            return True

        use_as_representative = detection.cnn_score >= (
            existing["cnn_confidence"] if existing["cnn_confidence"] is not None else -1
        )
        connection.execute(
            """UPDATE detections SET
                class_id = ?, class_name_vi = ?, yolo_class_id = ?,
                yolo_class_name = ?, yolo_confidence = ?, cnn_confidence = ?,
                first_frame_index = MIN(first_frame_index, ?),
                last_frame_index = MAX(last_frame_index, ?),
                first_seen_timestamp_ms = MIN(first_seen_timestamp_ms, ?),
                last_seen_timestamp_ms = MAX(last_seen_timestamp_ms, ?),
                representative_frame_index = CASE WHEN ? THEN ? ELSE representative_frame_index END,
                timestamp_ms = CASE WHEN ? THEN ? ELSE timestamp_ms END,
                bbox_json = CASE WHEN ? THEN ? ELSE bbox_json END,
                thumbnail = CASE WHEN ? THEN ? ELSE thumbnail END
               WHERE entry_id = ?""",
            (
                detection.cnn_class_id if use_as_representative else existing["class_id"],
                VIETNAMESE_CLASSES[detection.cnn_class_id]
                if use_as_representative else existing["class_name_vi"],
                detection.yolo_class_id
                if use_as_representative else existing["yolo_class_id"],
                detection.yolo_class_name
                if use_as_representative else existing["yolo_class_name"],
                detection.yolo_confidence
                if use_as_representative else existing["yolo_confidence"],
                detection.cnn_score
                if use_as_representative else existing["cnn_confidence"],
                frame_id,
                frame_id,
                timestamp_ms,
                timestamp_ms,
                use_as_representative,
                frame_id,
                use_as_representative,
                timestamp_ms,
                use_as_representative,
                json.dumps(detection.bbox),
                use_as_representative,
                thumbnail,
                existing["entry_id"],
            ),
        )
        return True

    @staticmethod
    def _session_from_row(row: sqlite3.Row) -> RecognitionHistorySession:
        return RecognitionHistorySession(
            row["session_id"],
            row["video_path"],
            row["video_name"],
            row["fingerprint"],
            row["created_at"],
            row["detection_count"],
        )

    @staticmethod
    def _entry_from_row(row: sqlite3.Row) -> RecognitionHistoryEntry:
        return RecognitionHistoryEntry(
            row["entry_id"],
            row["session_id"],
            row["track_id"],
            row["class_id"],
            row["class_name_vi"],
            row["yolo_class_id"],
            row["yolo_class_name"],
            row["yolo_confidence"],
            row["cnn_confidence"],
            row["first_frame_index"],
            row["last_frame_index"],
            row["representative_frame_index"],
            row["first_seen_timestamp_ms"],
            row["last_seen_timestamp_ms"],
            row["timestamp_ms"],
            tuple(json.loads(row["bbox_json"])),
            row["thumbnail"],
        )


class RecognitionHistoryTracker:
    """Reuse the app's visual sign association for history-only track identities."""

    def __init__(self) -> None:
        self._tracker = AlertTracks()

    def reset(self) -> None:
        self._tracker = AlertTracks()

    def observe(
        self, frame: DisplayFrame, detections: tuple[ClassifiedDetection, ...]
    ) -> tuple[tuple[int, ClassifiedDetection, int], ...]:
        image_height, image_width = frame.image.shape[:2]
        scale = (image_width / frame.source_width, image_height / frame.source_height) * 2
        valid = tuple(
            (index, detection)
            for index, detection in enumerate(detections[:32])
            if clip_bbox(
                tuple(value * factor for value, factor in zip(detection.bbox, scale)),
                image_width,
                image_height,
            )
            is not None
        )
        tracks = self._tracker.update(frame, detections, time.perf_counter())
        return tuple(
            (index, detection, track.id)
            for (index, detection), track in zip(valid, tracks)
        )


def recognition_overlay(
    image: np.ndarray, entry: RecognitionHistoryEntry
) -> np.ndarray:
    """Render the stored recognition result, without running either AI model."""
    detection = ClassifiedDetection(
        bbox=entry.bbox,
        yolo_class_id=entry.yolo_class_id,
        yolo_class_name=entry.yolo_class_name,
        yolo_confidence=entry.yolo_confidence,
        cnn_class_id=entry.class_id,
        cnn_class_name=entry.class_name_vi,
        cnn_score=entry.cnn_confidence if entry.cnn_confidence is not None else 0.0,
    )
    height, width = image.shape[:2]
    annotated = draw_overlay(image, (detection,), width, height)
    box = clip_bbox(entry.bbox, width, height)
    if box is None:
        return annotated
    x1, y1, x2, y2 = box
    cv2.rectangle(annotated, (x1, y1), (x2, y2), (0, 190, 255), 4)
    return annotated
