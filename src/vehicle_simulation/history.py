"""Versioned local simulation traces and an inference-free playback timeline."""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import asdict
import json
import math
from pathlib import Path
import re
import time

from .ai_scene import RoadMarker, RoutePlan
from .model import Point, Route, SimulationState, VehicleSnapshot


SCHEMA_VERSION = 1
ROUTE_VERSION = 1
MAX_BYTES = 32 * 1024 * 1024
RECORD_TYPES = {"state", "prediction", "decision", "action", "outcome"}
SESSION_PATTERN = re.compile(r"[0-9a-f]{32}")


def route_metadata(road: Route, plan: RoutePlan | None, meters_per_pixel: float,
                   speed_event: str | None, lab_class_id: int | None) -> dict:
    def points(route: Route):
        return [(point.x, point.y) for point in route.points]

    return dict(version=ROUTE_VERSION, meters_per_pixel=meters_per_pixel, road=points(road),
                configured=plan is not None, markers=[asdict(marker) for marker in plan.markers] if plan else [],
                side_roads=plan.side_roads if plan else (),
                right_route=points(plan.right_route) if plan and plan.right_route else None,
                speed_event=speed_event, lab_class_id=lab_class_id)


def _number(value, minimum, maximum):
    if type(value) not in (int, float) or not math.isfinite(value) or not minimum <= value <= maximum:
        raise ValueError("Invalid number in simulation history")
    return value


def _text(value, maximum=1024):
    if not isinstance(value, str) or len(value) > maximum:
        raise ValueError("Invalid text in simulation history")
    return value


def _header(row):
    if (not isinstance(row, dict) or row.get("type") != "session"
            or type(row.get("schema_version")) is not int or row["schema_version"] != SCHEMA_VERSION
            or not SESSION_PATTERN.fullmatch(_text(row.get("session_id"), 32))):
        raise ValueError("Unsupported or invalid simulation history header")
    _text(row.get("route_name"), 120)
    return row


def _route(row):
    if type(row["version"]) is not int or row["version"] != ROUTE_VERSION:
        raise ValueError("Unsupported recorded route version")
    _number(row["meters_per_pixel"], .001, 100)
    road = Route(row["road"])
    if not row["configured"]:
        return road, None
    markers = tuple(RoadMarker(**marker) for marker in row["markers"])
    if len(markers) > 16 or len(row["side_roads"]) > 16:
        raise ValueError("Recorded road contains too many markers or branches")
    for marker in markers:
        _text(marker.scene_sign, 80)
        _text(marker.segment, 100)
        _text(marker.applicable_event, 100)
        _number(marker.visible_from, 0, marker.distance)
        _number(marker.distance, 0, road.length)
    sides = tuple(tuple(tuple(point) for point in side) for side in row["side_roads"])
    for side in sides:
        Route(side)
        if len(side) != 2:
            raise ValueError("Invalid recorded side road")
    right = Route(row["right_route"]) if row["right_route"] else None
    return road, RoutePlan(road, markers, sides, right)


class HistoryWriter:
    """Single-writer JSONL file with bounded, periodic flushing."""

    def __init__(self, directory: Path, session_id: str, route_name: str, route: dict):
        header = _header(dict(type="session", schema_version=SCHEMA_VERSION,
                              session_id=session_id, route_name=route_name, route=route))
        directory.mkdir(parents=True, exist_ok=True)
        self.path = directory / f"session-{session_id}.jsonl"
        self.stream = self.path.open("xb")
        self.bytes_written = 0
        self.last_flush = time.monotonic()
        self.last_time = 0.
        try:
            self._write(header)
            self.stream.flush()
        except (OSError, ValueError):
            self.close()
            raise

    def _write(self, row: dict) -> None:
        line = (json.dumps(row, ensure_ascii=False, allow_nan=False, separators=(",", ":"))+"\n").encode("utf-8")
        if self.bytes_written + len(line) > MAX_BYTES:
            raise OSError("History size limit reached")
        self.stream.write(line)
        self.bytes_written += len(line)

    def record(self, kind: str, seconds: float, **fields) -> None:
        if kind not in RECORD_TYPES or not math.isfinite(seconds) or seconds < self.last_time:
            raise ValueError("Invalid history record or timestamp")
        self._write(dict(type=kind, t=round(seconds, 6), **fields))
        self.last_time = seconds
        now = time.monotonic()
        if now-self.last_flush >= 1:
            self.stream.flush()
            self.last_flush = now

    def close(self) -> None:
        self.stream.close()


def saved_sessions(directory: Path) -> dict[str, Path]:
    sessions = {}
    for path in sorted(directory.glob("session-*.jsonl")):
        try:
            with path.open(encoding="utf-8") as stream:
                row = _header(json.loads(stream.readline(65536)))
                name = f"{row['route_name']} · {row['session_id'][:12]}"
        except (OSError, ValueError, TypeError, RecursionError):
            name = f"Invalid history · {path.stem}"
        sessions[name] = path
    return sessions


class RecordedSession:
    def __init__(self, path: Path):
        self.path = path
        self.records: dict[str, list] = {kind: [] for kind in RECORD_TYPES}
        self.times: dict[str, list] = {kind: [] for kind in RECORD_TYPES}
        self.log, self.log_times = [], []
        try:
            if path.stat().st_size > MAX_BYTES:
                raise ValueError("Simulation history exceeds 32 MiB")
            with path.open(encoding="utf-8") as stream:
                self.header = _header(json.loads(stream.readline(65536)))
                self.road, self.plan = _route(self.header["route"])
                last_time = 0
                for line in stream:
                    row = json.loads(line)
                    kind = row["type"]
                    timestamp = _number(row["t"], last_time, 1000000)
                    if kind not in RECORD_TYPES or self.records["outcome"]:
                        raise ValueError("Unexpected history record")
                    self._validate(kind, row)
                    self.records[kind].append(row)
                    self.times[kind].append(timestamp)
                    if kind in ("decision", "action"):
                        self.log.append(row)
                        self.log_times.append(timestamp)
                    last_time = timestamp
            if not self.records["state"] or self.times["state"][0] != 0:
                raise ValueError("Simulation history has no initial vehicle state")
            self.duration = last_time
        except (OSError, ValueError, KeyError, TypeError, OverflowError, RecursionError) as exc:
            raise ValueError("Could not open history. The file is missing, corrupt, or unsupported.") from exc

    @staticmethod
    def _validate(kind, row):
        if kind == "state":
            SimulationState(row["state"])
            _number(row["x"], 0, 960)
            _number(row["y"], 0, 540)
            _number(row["heading"], -180, 180)
            _number(row["distance"], 0, 100000)
            _number(row["remaining"], 0, 100000)
            _number(row["speed_kmh"], 0, 1000)
            if row["limit_kmh"] is not None:
                _number(row["limit_kmh"], 0, 1000)
            for key in ("waiting", "stop", "active"):
                if type(row[key]) is not bool:
                    raise ValueError("Invalid vehicle state flag")
            for key in ("segment", "movement", "action"):
                _text(row[key])
        else:
            _text(row["label"])

    def at(self, kind: str, seconds: float) -> dict | None:
        index = bisect_right(self.times[kind], seconds)-1
        return self.records[kind][index] if index >= 0 else None

    def snapshot(self, seconds: float) -> VehicleSnapshot:
        row = self.at("state", seconds)
        return VehicleSnapshot(SimulationState(row["state"]), Point(row["x"], row["y"]),
                               row["heading"], row["distance"], row["remaining"])

    def log_length_at(self, seconds: float) -> int:
        return bisect_right(self.log_times, seconds)

    @property
    def outcome(self) -> str:
        return self.records["outcome"][0]["label"] if self.records["outcome"] else "Interrupted · no final record"


class ReplayClock:
    def __init__(self, session: RecordedSession):
        self.session = session
        self.position = 0.
        self.playing = False

    def seek(self, seconds: float) -> None:
        self.position = min(max(0., seconds), self.session.duration)

    def advance(self, seconds: float) -> None:
        if self.playing:
            self.seek(self.position+max(0, seconds))
            if self.position >= self.session.duration:
                self.playing = False
