"""Drive the virtual vehicle from the displayed video timeline."""

from __future__ import annotations

from typing import TYPE_CHECKING

from .event_controller import EventController
from .model import SimulationState, Vehicle

if TYPE_CHECKING:
    from ..traffic_sign_demo.simulation_events import SimulationEvent


class LiveSimulation:
    def __init__(self, vehicle: Vehicle) -> None:
        self.vehicle = vehicle
        self.events = EventController(vehicle)
        self.reset()

    def reset(self, session_id: str | None = None) -> None:
        self.session_id = session_id
        self.frame: tuple[float, int] | None = None
        self.elapsed_seconds = 0.0
        self.playing = False
        self._paused = False
        self.sync_status = "Waiting for video" if session_id is None else "Waiting for playback"
        self.vehicle.reset()
        self.events.load((), session_id)

    def present(self, session_id: str | None, frame_id: int, timestamp_ms: float) -> None:
        frame = (timestamp_ms, frame_id)
        if (
            self._paused or session_id is None or session_id != self.session_id
            or (self.frame is not None and frame <= self.frame)
        ):
            return
        if self.frame is None:
            self.vehicle.start()
        else:
            end = self.elapsed_seconds + (timestamp_ms - self.frame[0]) / 1000.0
            while self.elapsed_seconds < end:
                boundary = min(end, self.events.next_transition_seconds)
                self.vehicle.advance(boundary - self.elapsed_seconds)
                self.elapsed_seconds = boundary
                self.events.update(boundary)
        self.frame = frame
        self.playing = True
        self.sync_status = "Following video"

    def accept(self, event: SimulationEvent) -> bool:
        if (
            not self.playing
            or event.session_id != self.session_id
            or self.frame != (event.video_timestamp_ms, event.source_frame_id)
            or event.event_id != f"{event.session_id}:track-{event.track_id}"
            or self.vehicle.state is SimulationState.COMPLETED
        ):
            return False
        return self.events.accept(event, self.elapsed_seconds)

    def pause(self) -> None:
        self._paused = True
        self.playing = False
        self.sync_status = "Video paused"
        self.vehicle.pause()

    def resume(self) -> None:
        self._paused = False
        self.playing = self.frame is not None
        self.sync_status = "Following video" if self.playing else "Waiting for playback"
        if not self.events.stop_active:
            self.vehicle.resume()

    def finish(self) -> None:
        self.pause()
        self.session_id = None
        self.sync_status = "Video ended"
