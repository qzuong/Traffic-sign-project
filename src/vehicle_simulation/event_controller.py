from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from .event_reader import SimulationEventRecord
from .model import Vehicle
from .sign_registry import SIGNS_BY_EVENT

if TYPE_CHECKING:
    from ..traffic_sign_demo.simulation_events import SimulationEvent


SUPPORTED_EVENT_TYPES = {
    "STOP_SIGN",
    "SPEED_LIMIT_50",
    "STRAIGHT_ONLY",
    "KEEP_RIGHT",
}

STOP_DURATION_SECONDS = 1.5


@dataclass(frozen=True)
class EventControllerSnapshot:
    event_status: str
    last_accepted_event: str
    current_action: str


class EventController:
    """Deterministically applies a small set of verified JSONL event types."""

    def __init__(
        self,
        vehicle: Vehicle,
        events: tuple[SimulationEventRecord, ...] = (),
        *,
        session_id: str | None = None,
    ) -> None:
        self.vehicle = vehicle
        self.events = tuple(events)
        self.base_speed = vehicle.speed_pixels_per_second if vehicle.meters_per_pixel is None else None
        self._cursor = 0
        self._processed_ids: set[str] = set()
        self._stop_until: float | None = None
        self._stopped_by_event = False
        self._active_session = session_id or (
            events[0].session_id if events else None
        )
        self.event_status = (
            "No confirmed events loaded"
            if not events
            else f"Waiting for events (session {self._active_session[:8]})"
        )
        self.last_accepted_event = "—"
        self.current_action = "No event action"

    def reset(self) -> None:
        self._cursor = 0
        self._processed_ids.clear()
        self._stop_until = None
        self._stopped_by_event = False
        if self.base_speed is not None:
            self.vehicle.speed_pixels_per_second = self.base_speed
        self.vehicle.reset_speed()
        self.event_status = (
            "No confirmed events loaded"
            if not self.events
            else f"Waiting for events (session {self._active_session[:8]})"
        )
        self.last_accepted_event = "—"
        self.current_action = "No event action"

    def load(self, events: tuple[SimulationEventRecord, ...], session_id: str | None = None) -> None:
        self.events = tuple(events)
        self._active_session = session_id or (
            events[0].session_id if events else None
        )
        self.reset()

    def snapshot(self) -> EventControllerSnapshot:
        return EventControllerSnapshot(
            event_status=self.event_status,
            last_accepted_event=self.last_accepted_event,
            current_action="Stop for 1.5 virtual seconds" if self.stop_active else self.current_action,
        )

    @property
    def stop_active(self) -> bool:
        return self._stop_until is not None

    @property
    def next_transition_seconds(self) -> float:
        next_event = (
            self.events[self._cursor].video_timestamp_ms / 1000
            if self._cursor < len(self.events) else float("inf")
        )
        return min(next_event, self._stop_until) if self._stop_until is not None else next_event

    def update(self, elapsed_seconds: float) -> None:
        if self._stop_until is not None:
            if elapsed_seconds >= self._stop_until:
                if self._stopped_by_event:
                    self.vehicle.resume()
                    self._stopped_by_event = False
                self._stop_until = None
                self.current_action = "Stop action complete"

        while (
            self._cursor < len(self.events)
            and elapsed_seconds >= self.events[self._cursor].video_timestamp_ms / 1000
        ):
            record = self.events[self._cursor]
            self._cursor += 1
            self.accept(record, elapsed_seconds)

    def accept(self, record: SimulationEventRecord | SimulationEvent, elapsed_seconds: float) -> bool:
        if (
            record.confirmed is not True
            or record.decision_status != "confirmed"
            or record.event_id in self._processed_ids
            or record.session_id != self._active_session
        ):
            return False
        self._processed_ids.add(record.event_id)
        sign = SIGNS_BY_EVENT.get(record.event_type)
        physical_rule = (
            self.vehicle.meters_per_pixel is not None and sign is not None
            and sign.response in {"set_limit", "end_matching_limit", "end_limit"}
        )
        if record.event_type not in SUPPORTED_EVENT_TYPES and not physical_rule:
            self.event_status = f"Unknown event ignored: {record.event_type}"
            return False
        self.last_accepted_event = f"{record.event_type} ({record.class_name_vi})"
        self.event_status = f"Processed confirmed event at {record.video_timestamp_ms / 1000:.2f}s"
        if physical_rule:
            self._apply_speed_rule(sign.response, dict(sign.decision.parameters))
        else:
            self._apply(record, elapsed_seconds)
        return True

    def _apply_speed_rule(self, response: str, parameters: dict) -> None:
        if response == "set_limit":
            limit = parameters["limit_kmh"]
            self.vehicle.speed_limit_kmh = float(limit)
            self.current_action = f"Apply {limit} km/h speed limit"
        elif response == "end_limit" or self.vehicle.speed_limit_kmh == parameters["ended_limit_kmh"]:
            self.vehicle.speed_limit_kmh = None
            self.current_action = "Clear the active speed limit"
        else:
            self.current_action = "No matching speed limit to clear"

    def _apply(self, record: SimulationEventRecord | SimulationEvent, elapsed_seconds: float) -> None:
        if record.event_type == "STOP_SIGN":
            self.vehicle.pause()
            self._stopped_by_event = True
            self._stop_until = elapsed_seconds + STOP_DURATION_SECONDS
            self.current_action = "Stop for 1.5 virtual seconds"
        elif record.event_type == "SPEED_LIMIT_50":
            self.vehicle.speed_pixels_per_second = min(self.base_speed, 50.0)
            self.current_action = "Cap speed at 50 px/s"
        elif record.event_type == "STRAIGHT_ONLY":
            self.current_action = "Continue route (straight only)"
        elif record.event_type == "KEEP_RIGHT":
            self.current_action = "Continue route (keep right)"
