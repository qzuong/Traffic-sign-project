from __future__ import annotations

from dataclasses import dataclass
import json
import math
from pathlib import Path
import re


EVENT_ID_PATTERN = re.compile(r"^[a-f0-9]{32}:track-[1-9][0-9]*$")
SESSION_ID_PATTERN = re.compile(r"^[a-f0-9]{32}$")


@dataclass(frozen=True)
class SimulationEventRecord:
    event_id: str
    session_id: str
    event_type: str
    class_id: int
    class_name_vi: str
    track_id: int
    video_timestamp_ms: float
    source_frame_id: int
    confirmed: bool
    decision_status: str
    suggested_action: str | None
    parameters: dict[str, str | int | float]
    evidence: dict[str, object]
    created_at: str
    schema_version: str
    line_number: int


@dataclass(frozen=True)
class EventReadResult:
    records: tuple[SimulationEventRecord, ...]
    malformed_count: int
    withheld_count: int
    empty_file: bool


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _valid_record(value: object, line_number: int) -> SimulationEventRecord | tuple[str, str] | None:
    if not isinstance(value, dict):
        return ("malformed", "record is not a JSON object")
    try:
        event_id = value["event_id"]
        session_id = value["session_id"]
        event_type = value["event_type"]
        class_id = value["class_id"]
        class_name_vi = value["class_name_vi"]
        track_id = value["track_id"]
        video_timestamp_ms = value["video_timestamp_ms"]
        source_frame_id = value["source_frame_id"]
        confirmed = value["confirmed"]
        decision_status = value["decision_status"]
        suggested_action = value["suggested_action"]
        parameters = value["parameters"]
        evidence = value["evidence"]
        created_at = value["created_at"]
        schema_version = value["schema_version"]
    except KeyError as exc:
        return ("malformed", f"missing field: {exc.args[0]}")

    if not isinstance(event_id, str) or not EVENT_ID_PATTERN.fullmatch(event_id):
        return ("malformed", "invalid event_id")
    if not isinstance(session_id, str) or not SESSION_ID_PATTERN.fullmatch(session_id):
        return ("malformed", "invalid session_id")
    if not isinstance(event_type, str) or not re.fullmatch(r"[A-Z][A-Z0-9_]*", event_type):
        return ("malformed", "invalid event_type")
    if not _is_int(class_id) or not 0 <= class_id <= 42:
        return ("malformed", "invalid class_id")
    if not isinstance(class_name_vi, str) or not class_name_vi:
        return ("malformed", "invalid class_name_vi")
    if not _is_int(track_id) or track_id < 1:
        return ("malformed", "invalid track_id")
    if event_id != f"{session_id}:track-{track_id}":
        return ("malformed", "event_id does not match session_id and track_id")
    if (
        not isinstance(video_timestamp_ms, (int, float))
        or isinstance(video_timestamp_ms, bool)
        or not math.isfinite(float(video_timestamp_ms))
        or float(video_timestamp_ms) < 0
    ):
        return ("malformed", "invalid video_timestamp_ms")
    if not _is_int(source_frame_id) or source_frame_id < 0:
        return ("malformed", "invalid source_frame_id")
    if confirmed is not True:
        return ("malformed", "confirmed must be true")
    if decision_status not in ("confirmed", "withheld"):
        return ("malformed", "invalid decision_status")
    if suggested_action is not None and not isinstance(suggested_action, str):
        return ("malformed", "invalid suggested_action")
    if not isinstance(parameters, dict):
        return ("malformed", "invalid parameters")
    if not isinstance(evidence, dict):
        return ("malformed", "invalid evidence")
    if not isinstance(created_at, str) or not created_at:
        return ("malformed", "invalid created_at")
    if schema_version != "1.0":
        return ("malformed", "unsupported schema_version")

    return SimulationEventRecord(
        event_id=event_id,
        session_id=session_id,
        event_type=event_type,
        class_id=class_id,
        class_name_vi=class_name_vi,
        track_id=track_id,
        video_timestamp_ms=float(video_timestamp_ms),
        source_frame_id=source_frame_id,
        confirmed=True,
        decision_status=decision_status,
        suggested_action=suggested_action,
        parameters=parameters,
        evidence=evidence,
        created_at=created_at,
        schema_version=schema_version,
        line_number=line_number,
    )


def read_event_jsonl(path: str | Path) -> EventReadResult:
    event_path = Path(path)
    if not event_path.is_file():
        raise FileNotFoundError(f"Simulation Events JSONL file not found: {event_path}")

    parsed: list[SimulationEventRecord] = []
    malformed = 0
    withheld = 0
    saw_line = False

    with event_path.open("rb") as stream:
        for line_number, raw_line in enumerate(stream, start=1):
            if not raw_line.strip():
                continue
            saw_line = True
            try:
                line = raw_line.decode("utf-8-sig" if line_number == 1 else "utf-8")
                result = _valid_record(json.loads(line), line_number)
            except (ValueError, OverflowError, RecursionError):
                malformed += 1
                continue

            if isinstance(result, tuple):
                malformed += 1
            elif result.decision_status == "withheld":
                withheld += 1
            else:
                parsed.append(result)

    parsed.sort(key=lambda record: (record.video_timestamp_ms, record.line_number))
    return EventReadResult(
        records=tuple(parsed),
        malformed_count=malformed,
        withheld_count=withheld,
        empty_file=not saw_line,
    )

