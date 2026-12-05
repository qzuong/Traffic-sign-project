from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import math
from typing import Iterable


ROUTE_VIEW_SIZE = (960, 540)
SPEED_LIMIT_DECELERATION_MPS2 = 2.0
RECOVERY_ACCELERATION_MPS2 = 1.5
DEFAULT_ROUTE = (
    (100, 450),
    (100, 180),
    (220, 100),
    (560, 100),
    (760, 220),
    (760, 450),
    (620, 520),
    (300, 520),
)


class SimulationState(str, Enum):
    IDLE = "idle"
    RUNNING = "running"
    PAUSED = "paused"
    COMPLETED = "completed"


@dataclass(frozen=True)
class Point:
    x: float
    y: float


@dataclass(frozen=True)
class VehicleSnapshot:
    state: SimulationState
    position: Point
    heading_degrees: float
    distance_moved: float
    remaining_distance: float


class Route:
    """A finite, deterministic polyline route in virtual pixels."""

    def __init__(self, points: Iterable[tuple[float, float]]) -> None:
        route = tuple(Point(float(x), float(y)) for x, y in points)
        if len(route) < 2:
            raise ValueError("A route requires at least two points.")
        if any(
            not math.isfinite(point.x) or not math.isfinite(point.y)
            for point in route
        ):
            raise ValueError("Route coordinates must be finite.")

        self.points = route
        segment_lengths: list[float] = []
        for start, end in zip(route, route[1:]):
            segment_lengths.append(
                math.hypot(end.x - start.x, end.y - start.y)
            )
        if any(length <= 0 for length in segment_lengths):
            raise ValueError("Route segments must have positive length.")
        if any(
            point.x < 0 or point.x > ROUTE_VIEW_SIZE[0]
            or point.y < 0 or point.y > ROUTE_VIEW_SIZE[1]
            for point in route
        ):
            raise ValueError("Route points must remain inside the 960x540 environment.")

        self.segment_lengths = tuple(segment_lengths)
        self.length = sum(segment_lengths)
        self._segment_starts: tuple[float, ...] = tuple(
            sum(segment_lengths[:index]) for index in range(len(segment_lengths))
        )

    def point_at(self, distance: float) -> tuple[Point, float]:
        if not math.isfinite(distance):
            raise ValueError("Route distance must be finite.")
        distance = min(max(distance, 0.0), self.length)

        for index, segment_length in enumerate(self.segment_lengths):
            start_distance = self._segment_starts[index]
            local_distance = distance - start_distance
            if local_distance <= segment_length:
                start = self.points[index]
                end = self.points[index + 1]
                ratio = local_distance / segment_length
                position = Point(
                    start.x + (end.x - start.x) * ratio,
                    start.y + (end.y - start.y) * ratio,
                )
                heading = math.degrees(math.atan2(
                    end.y - start.y, end.x - start.x
                ))
                return position, heading

        last = self.points[-1]
        previous = self.points[-2]
        heading = math.degrees(math.atan2(
            last.y - previous.y, last.x - previous.x
        ))
        return last, heading

    def contains(self, position: Point) -> bool:
        return (
            0 <= position.x <= ROUTE_VIEW_SIZE[0]
            and 0 <= position.y <= ROUTE_VIEW_SIZE[1]
        )


class Vehicle:
    """A deterministic point-vehicle constrained to a finite Route."""

    def __init__(
        self,
        route: Route,
        *,
        speed_pixels_per_second: float = 55.0,
        meters_per_pixel: float | None = None,
        cruise_speed_kmh: float = 55.0,
    ) -> None:
        if not math.isfinite(speed_pixels_per_second) or speed_pixels_per_second <= 0:
            raise ValueError("Vehicle speed must be finite and positive.")
        self.route = route
        self._legacy_speed = speed_pixels_per_second
        self.meters_per_pixel = meters_per_pixel
        if meters_per_pixel is not None and (
            not math.isfinite(meters_per_pixel) or meters_per_pixel <= 0
            or not math.isfinite(cruise_speed_kmh) or cruise_speed_kmh <= 0
        ):
            raise ValueError("Road scale and cruise speed must be finite and positive.")
        self._cruise_speed_mps = cruise_speed_kmh / 3.6
        self.reset_speed()
        self.state = SimulationState.IDLE
        self.distance_moved = 0.0
        self.position, self.heading_degrees = route.point_at(0.0)

    @property
    def speed_pixels_per_second(self) -> float:
        if self.meters_per_pixel is None:
            return self._legacy_speed
        return self._speed_mps / self.meters_per_pixel

    @speed_pixels_per_second.setter
    def speed_pixels_per_second(self, value: float) -> None:
        self._legacy_speed = value

    @property
    def speed_kmh(self) -> float:
        return self._speed_mps * 3.6 if self.state is SimulationState.RUNNING else 0.0

    def reset_speed(self) -> None:
        self.speed_limit_kmh: float | None = None
        self._speed_mps = self._cruise_speed_mps

    def _speed_profile(self) -> tuple[float, float, float]:
        target = self._cruise_speed_mps
        if self.speed_limit_kmh is not None:
            target = min(target, self.speed_limit_kmh / 3.6)
        change = target - self._speed_mps
        acceleration = -SPEED_LIMIT_DECELERATION_MPS2 if change < 0 else RECOVERY_ACCELERATION_MPS2
        return target, acceleration, change / acceleration

    def seconds_to_cover(self, pixels: float) -> float:
        """Find the instant a route marker is reached under the current speed profile."""
        if self.meters_per_pixel is None:
            return pixels / self._legacy_speed
        meters = pixels * self.meters_per_pixel
        target, acceleration, change_time = self._speed_profile()
        change_distance = (self._speed_mps + target) * change_time / 2
        if meters >= change_distance:
            return change_time + (meters - change_distance) / target
        final_speed = math.sqrt(self._speed_mps**2 + 2 * acceleration * meters)
        return 2 * meters / (self._speed_mps + final_speed)

    def start(self) -> None:
        if self.state is SimulationState.IDLE:
            self.reset()
        elif self.state is SimulationState.COMPLETED:
            self.reset()
        else:
            return
        if self.state is SimulationState.IDLE:
            self.state = SimulationState.RUNNING

    def pause(self) -> None:
        if self.state is SimulationState.RUNNING:
            self.state = SimulationState.PAUSED

    def resume(self) -> None:
        if self.state is SimulationState.PAUSED:
            self.state = SimulationState.RUNNING

    def reset(self) -> None:
        self.state = SimulationState.IDLE
        self.reset_speed()
        self.distance_moved = 0.0
        self.position, self.heading_degrees = self.route.point_at(0.0)

    def advance(self, delta_seconds: float, *, boundary_pixels: float | None = None) -> None:
        if not math.isfinite(delta_seconds) or delta_seconds < 0:
            raise ValueError("Delta time must be finite and non-negative.")
        if self.state is not SimulationState.RUNNING:
            return

        if self.meters_per_pixel is None:
            pixels = self._legacy_speed * delta_seconds
        else:
            target, acceleration, change_time = self._speed_profile()
            ramp_time = min(change_time, delta_seconds)
            next_speed = target if ramp_time == change_time else self._speed_mps + acceleration * ramp_time
            meters = (self._speed_mps + next_speed) * ramp_time / 2
            meters += next_speed * (delta_seconds - ramp_time)
            self._speed_mps = next_speed
            pixels = meters / self.meters_per_pixel
        distance = self.distance_moved + pixels if boundary_pixels is None else boundary_pixels
        self.distance_moved = min(self.route.length, distance)
        self.position, self.heading_degrees = self.route.point_at(
            self.distance_moved
        )
        if self.distance_moved >= self.route.length:
            self.state = SimulationState.COMPLETED

    def snapshot(self) -> VehicleSnapshot:
        return VehicleSnapshot(
            state=self.state,
            position=self.position,
            heading_degrees=self.heading_degrees,
            distance_moved=self.distance_moved,
            remaining_distance=max(0.0, self.route.length - self.distance_moved),
        )

