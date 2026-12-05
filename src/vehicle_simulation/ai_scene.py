"""A small simulated intersection and camera for the AI-only demo."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Callable, TYPE_CHECKING

import cv2
import numpy as np

from .event_controller import EventController, SUPPORTED_EVENT_TYPES
from .model import Route, SimulationState, Vehicle
from .sign_registry import SIGNS, SIGNS_BY_EVENT, control_rejection

if TYPE_CHECKING:
    from ..traffic_sign_demo.simulation_events import SimulationEvent

WIDTH, HEIGHT = 960, 540
# One route-coordinate pixel represents 0.28 m, independent of Canvas zoom.
# The 968 px course is 271.04 m. At 55 km/h this scale leaves the camera
# approaches close to their original traversal times for CPU inference.
ROAD_METERS_PER_PIXEL = 0.28
START, JUNCTION = (440, 500), (440, 240)
STRAIGHT = Route((START, JUNCTION, (440, 55)))
RIGHT = Route((START, JUNCTION, (820, 240)))
INTERSECTION = STRAIGHT.segment_lengths[0]
STOP_LINE = 183.0
SIGN_DISTANCE = 224.0
SCENARIOS = {"STOP": 14, "50 km/h": 2, "Straight only": 35, "Keep right": 38}
CONTINUOUS_ROUTE = "Continuous Route"
SIGN_LAB = "43-Class Sign Lab"
SPEED_APPROACH = "Speed Limit Approach"
LAB_DISTANCES = (100, 113, 126)
# The original PNGs stay available to the evaluator and Video Recognition.
SIMULATED_SPEED_ART = {0: 20, 2: 50, 4: 70}
COURSE_START = (50, 300)
FIRST_JUNCTION, SECOND_JUNCTION = (580, 300), (820, 300)
COURSE_PREFIX = (COURSE_START, FIRST_JUNCTION, SECOND_JUNCTION)
COURSE_STRAIGHT = Route((*COURSE_PREFIX, (925, 300)))
COURSE_RIGHT = Route((*COURSE_PREFIX, (820, 498)))


@dataclass(frozen=True)
class RoadMarker:
    scene_sign: str
    applicable_event: str
    visible_from: float
    distance: float
    segment: str = ""
    required_limit_kmh: int | None = None


COURSE = (
    RoadMarker("50 km/h", "SPEED_LIMIT_50", 0, 128, "Speed zone"),
    RoadMarker("STOP", "STOP_SIGN", 186, 330, "Stop line"),
    RoadMarker("Straight only", "STRAIGHT_ONLY", 390, 530, "First junction"),
    RoadMarker("Keep right", "KEEP_RIGHT", 610, 770, "Second junction"),
)


@dataclass(frozen=True)
class RoutePlan:
    road: Route
    markers: tuple[RoadMarker, ...]
    side_roads: tuple[tuple[tuple[int, int], tuple[int, int]], ...] = ()
    right_route: Route | None = None


_URBAN_JUNCTION = (660, 330)
_URBAN_APPROACH = ((70, 390), (220, 330), (440, 330), _URBAN_JUNCTION)
_FIRST_FORK, _SECOND_FORK = (440, 210), (690, 210)
_INTERSECTION_APPROACH = ((50, 260), (180, 210), _FIRST_FORK)
_INTERSECTION_PREFIX = (*_INTERSECTION_APPROACH, _SECOND_FORK)
_INTERSECTION_EXIT = (690, 490)
ROUTES = {
    CONTINUOUS_ROUTE: RoutePlan(
        COURSE_STRAIGHT, COURSE,
        ((FIRST_JUNCTION, (580, 145)), (SECOND_JUNCTION, (820, 498))), COURSE_RIGHT,
    ),
    "Urban Route": RoutePlan(
        Route((*_URBAN_APPROACH, (900, 330))),
        (RoadMarker("50 km/h", "SPEED_LIMIT_50", 0, 140, "Urban approach"),
         RoadMarker("STOP", "STOP_SIGN", 186, 340, "Stop line"),
         RoadMarker("Straight only", "STRAIGHT_ONLY", 420, Route(_URBAN_APPROACH).length, "Urban intersection")),
        ((_URBAN_JUNCTION, (660, 125)),),
    ),
    "Speed Control Route": RoutePlan(
        Route(((80, 340), (890, 340))),
        (RoadMarker("50 km/h", "SPEED_LIMIT_50", 0, 140, "50 km/h zone"),
         RoadMarker("80 km/h", "SPEED_LIMIT_80", 192, 365, "80 km/h zone"),
         RoadMarker("End 80", "END_SPEED_LIMIT_80", 432, 620, "End of 80 km/h zone", required_limit_kmh=80)),
    ),
    "Intersection Route": RoutePlan(
        Route((*_INTERSECTION_PREFIX, (915, 210))),
        (RoadMarker("Straight only", "STRAIGHT_ONLY", 125, Route(_INTERSECTION_APPROACH).length, "First fork"),
         RoadMarker("Keep right", "KEEP_RIGHT", 460, Route(_INTERSECTION_PREFIX).length, "Second fork")),
        ((_FIRST_FORK, (440, 60)), (_SECOND_FORK, _INTERSECTION_EXIT)),
        Route((*_INTERSECTION_PREFIX, _INTERSECTION_EXIT)),
    ),
}


@dataclass(frozen=True)
class RoadAction:
    event: SimulationEvent
    distance: float
    elapsed_seconds: float
    speed_limit: float | None
    branch: str | None


def speed_face(style: int = 5, *, number: int = 50) -> np.ndarray:
    """Original speed-sign art rendered using OpenCV strokes."""
    font, scale, stroke, inner = (
        (cv2.FONT_HERSHEY_SIMPLEX, 4.0, 11, 83),
        (cv2.FONT_HERSHEY_DUPLEX, 4.4, 10, 82),
        (cv2.FONT_HERSHEY_COMPLEX, 4.0, 9, 85),
        (cv2.FONT_HERSHEY_TRIPLEX, 4.4, 11, 84),
        (cv2.FONT_HERSHEY_SIMPLEX, 4.7, 14, 85),
        (cv2.FONT_HERSHEY_DUPLEX, 3.4, 9, 79),
    )[style]
    face = np.zeros((240, 240, 4), dtype=np.uint8)
    cv2.circle(face, (120, 120), 117, (240, 240, 240, 255), -1, cv2.LINE_AA)
    cv2.circle(face, (120, 120), 111, (20, 24, 211, 255), -1, cv2.LINE_AA)
    cv2.circle(face, (120, 120), inner, (232, 235, 237, 255), -1, cv2.LINE_AA)
    text = str(number)
    (width, _), _ = cv2.getTextSize(text, font, scale, stroke)
    if len(text) > 2 and width > inner * 1.6:
        scale *= inner * 1.6 / width
    (w, h), _ = cv2.getTextSize(text, font, scale, stroke)
    cv2.putText(face, text, ((240-w)//2, (240+h)//2), font, scale,
                (30, 30, 30, 255), stroke, cv2.LINE_AA)
    return face


def sign_face(project: Path, scenario: str) -> np.ndarray:
    return simulated_sign_face(project, SCENARIOS[scenario])


def marker_face(project: Path, marker: RoadMarker) -> np.ndarray:
    return simulated_sign_face(project, SIGNS_BY_EVENT[marker.applicable_event].class_id)


def simulated_sign_face(project: Path, class_id: int) -> np.ndarray:
    number = SIMULATED_SPEED_ART.get(class_id)
    return speed_face(number=number) if number is not None else asset_face(project, class_id)


def asset_face(project: Path, class_id: int) -> np.ndarray:
    asset = cv2.imread(str(project / SIGNS[class_id].asset), cv2.IMREAD_UNCHANGED)
    if asset is None or asset.ndim != 3 or asset.shape[2] != 4:
        raise ValueError(f"Could not load the sign image for class {class_id}")
    return asset


class RoadCamera:
    def __init__(self) -> None:
        scene = np.empty((HEIGHT, WIDTH, 3), dtype=np.uint8)
        scene[:244] = (220, 182, 132)
        scene[244:] = (68, 132, 81)
        cv2.fillConvexPoly(scene, np.array([(414, 245), (547, 245), (901, 539), (48, 539)]), (125, 122, 120))
        cv2.fillConvexPoly(scene, np.array([(424, 245), (536, 245), (861, 539), (88, 539)]), (77, 75, 74))
        for y1, y2 in ((250, 254), (264, 273), (292, 312), (346, 385), (447, 520)):
            a, b = max(1, round((y1-244)*.021)), max(1, round((y2-244)*.021))
            cv2.fillConvexPoly(scene, np.array([(480-a, y1), (480+a, y1), (480+b, y2), (480-b, y2)]),
                               (221, 221, 211))
        self.exit_road = scene.copy()
        cv2.fillConvexPoly(scene, np.array([(558, 253), (960, 253), (960, 320), (607, 292)]), (100, 96, 94))
        self.approach = scene

    def capture(self, distance: float, face: np.ndarray, *, show_stop_line: bool = True):
        if distance >= INTERSECTION:
            return self.exit_road.copy(), None
        image = self.approach.copy()
        remaining = SIGN_DISTANCE - distance
        if remaining <= 0:
            return image, None
        size = round(104 * 290 / (remaining + 290))
        x, y = round(760 + (size-88)*1.5), round(300 + (size-88)*.48)
        tile = cv2.resize(face, (size, size), interpolation=cv2.INTER_AREA)
        left, top = x-size//2, y-size//2
        cv2.line(image, (x, y), (x, y+size+29), (151, 151, 146), 5, cv2.LINE_AA)
        if show_stop_line and distance <= STOP_LINE:
            lane_depth = max(0, distance / STOP_LINE)
            line_y = round(263 + 235 * lane_depth**2)
            line_width = round(57 + 324 * lane_depth)
            cv2.line(image, (480-line_width//2, line_y), (480+line_width//2, line_y),
                     (222, 220, 215), max(2, round(2+lane_depth*6)), cv2.LINE_AA)
        mask = tile[:, :, 3].astype(np.float32)[:, :, None] / 255
        patch = image[top:top+size, left:left+size]
        patch[:] = np.rint(patch*(1-mask) + tile[:, :, :3]*mask).astype(np.uint8)
        return image, (left, top, left+size, top+size)

    def capture_course(self, distance: float, marker: RoadMarker | None, face: np.ndarray | None):
        if marker is None or distance < marker.visible_from or face is None:
            return self.exit_road.copy(), None
        fraction = (distance-marker.visible_from) / (marker.distance-marker.visible_from)
        return self.capture(min(1.0, fraction) * STOP_LINE, face,
                            show_stop_line=marker.applicable_event == "STOP_SIGN")

    def capture_lab(self, distance: float, face: np.ndarray):
        """Use the same road camera while preserving the sign asset's aspect ratio."""
        height, width = face.shape[:2]
        size = max(height, width)
        y, x = (size-height)//2, (size-width)//2
        padded = np.zeros((size, size, 4), dtype=np.uint8)
        padded[y:y+height, x:x+width] = face
        image, (left, top, right, bottom) = self.capture(distance, padded, show_stop_line=False)
        alpha = cv2.resize(padded[:, :, 3], (right-left, bottom-top), interpolation=cv2.INTER_AREA)
        dx, dy, w, h = cv2.boundingRect((alpha >= 128).astype(np.uint8))
        return image, (left+dx, top+dy, left+dx+w, top+dy+h)


def overlaps_sign(box, sign_box) -> bool:
    if sign_box is None:
        return False
    x1, y1, x2, y2 = box
    left, top, right, bottom = sign_box
    intersection = max(0, min(right, x2)-max(left, x1)) * max(0, min(bottom, y2)-max(top, y1))
    union = (x2-x1)*(y2-y1) + (right-left)*(bottom-top) - intersection
    return union > 0 and intersection / union >= .35


class IntersectionDrive:
    """Apply a confirmed sign at its road marker using the shared event actions."""

    def __init__(self, session_id: str, *, continuous: bool = False, speed_event: str | None = None,
                 route_plan: RoutePlan | None = None, expected_event: str | None = None) -> None:
        self.route_plan = route_plan or (ROUTES[CONTINUOUS_ROUTE] if continuous else None)
        self.continuous = self.route_plan is not None
        self.speed_event = speed_event
        self.expected_event = expected_event if expected_event is not None else speed_event
        road = self.route_plan.road if self.route_plan is not None else STRAIGHT
        self.vehicle = Vehicle(road,
                               meters_per_pixel=ROAD_METERS_PER_PIXEL)
        self.events = EventController(self.vehicle, session_id=session_id)
        self.session_id = session_id
        self.pending: SimulationEvent | None = None
        self.applied: SimulationEvent | None = None
        self.branch: str | None = None
        self.elapsed_seconds = 0.0
        self.waiting = False
        self.rejection_reason: str | None = None
        self.actions: list[RoadAction] = []
        self.vehicle.start()

    @property
    def next_marker(self) -> RoadMarker | None:
        markers = self.route_plan.markers if self.route_plan is not None else ()
        return markers[len(self.actions)] if len(self.actions) < len(markers) else None

    def offer(self, event: SimulationEvent, observed_distance: float, sign_box,
              marker: RoadMarker | None = None) -> bool:
        self.rejection_reason = self._rejection(event, observed_distance, sign_box, marker)
        if self.rejection_reason is not None:
            return False
        self.pending = event
        self.waiting = False
        return True

    def recognition_rejection(self, class_id: int, event_type: str) -> str | None:
        marker = self.next_marker
        return control_rejection(class_id, event_type, marker.applicable_event if marker else self.expected_event)

    def _rejection(self, event: SimulationEvent, observed_distance: float, sign_box,
                   marker: RoadMarker | None) -> str | None:
        if event.session_id != self.session_id:
            return "stale session"
        if not event.confirmed or event.decision_status != "confirmed":
            return "withheld"
        reason = self.recognition_rejection(event.class_id, event.event_type)
        if reason is not None:
            return reason
        upcoming = self.next_marker
        if self.continuous:
            if upcoming is None or marker is not upcoming:
                return "stale or missing marker"
            if event.event_type != upcoming.applicable_event:
                return "not applicable to marker"
            if not upcoming.visible_from <= observed_distance <= upcoming.distance + 1e-8:
                return "outside signed approach"
            if (upcoming.required_limit_kmh is not None
                    and self.vehicle.speed_limit_kmh != upcoming.required_limit_kmh):
                return "active restriction does not match release sign"
            approach_limit = upcoming.distance
        else:
            if self.applied is not None:
                return "action already applied"
            if not 0 <= observed_distance <= STOP_LINE:
                return "outside signed approach"
            if self.speed_event is not None and event.event_type != self.speed_event:
                return "not applicable to speed approach"
            if event.event_type not in SUPPORTED_EVENT_TYPES and event.event_type != self.speed_event:
                return "unsupported event"
            approach_limit = STOP_LINE
        if self.pending is not None:
            return "action already pending"
        if self.vehicle.distance_moved > approach_limit + 1e-8:
            return "vehicle passed approach"
        if not overlaps_sign(event.evidence.bbox_xyxy, sign_box):
            return "box did not match roadside sign"
        return None

    def _apply_pending(self, boundary: float) -> None:
        event = self.pending
        self.pending = None
        if event is None or not self.events.accept(event, boundary):
            return
        self.applied = event
        if event.event_type in ("STRAIGHT_ONLY", "KEEP_RIGHT"):
            self.branch = "right" if event.event_type == "KEEP_RIGHT" else "straight"
            if self.route_plan is not None:
                self.vehicle.route = (self.route_plan.right_route if self.branch == "right"
                                      else self.route_plan.road)
            else:
                self.vehicle.route = RIGHT if self.branch == "right" else STRAIGHT
        self.actions.append(RoadAction(event, self.vehicle.distance_moved, boundary,
                                       self.vehicle.speed_limit_kmh, self.branch))

    def step(self, delta: float, on_transition: Callable[[float], None] | None = None) -> None:
        if self.vehicle.state is not SimulationState.RUNNING and not self.events.stop_active:
            return
        end = self.elapsed_seconds + delta
        while self.elapsed_seconds < end:
            now = self.elapsed_seconds
            if self.events.stop_active:
                boundary = min(end, self.events.next_transition_seconds)
                self.events.update(boundary)
                if on_transition and not self.events.stop_active:
                    on_transition(boundary)
            elif self.vehicle.state is not SimulationState.RUNNING:
                break
            else:
                upcoming = self.next_marker
                waiting_at_marker = self.pending is None and (
                    upcoming is not None if self.continuous else self.applied is None
                )
                marker = self.vehicle.route.length
                if self.continuous:
                    if upcoming is not None:
                        marker = upcoming.distance
                elif waiting_at_marker:
                    marker = STOP_LINE
                elif self.pending is not None:
                    marker = SIGN_DISTANCE if self.speed_event else {
                        "STOP_SIGN": STOP_LINE, "SPEED_LIMIT_50": SIGN_DISTANCE,
                        "STRAIGHT_ONLY": INTERSECTION, "KEEP_RIGHT": INTERSECTION,
                    }[self.pending.event_type]
                elif self.branch is None:
                    marker = INTERSECTION
                travel_time = self.vehicle.seconds_to_cover(max(0.0, marker-self.vehicle.distance_moved))
                if travel_time > end-now:
                    self.vehicle.advance(end-now)
                    self.elapsed_seconds = end
                    return
                boundary = min(end, now+travel_time)
                self.vehicle.advance(travel_time, boundary_pixels=marker)
                if waiting_at_marker:
                    newly_waiting = not self.waiting
                    self.waiting = True
                    if newly_waiting and on_transition:
                        on_transition(boundary)
                    break
                if self.pending is not None:
                    self._apply_pending(boundary)
                    if on_transition:
                        on_transition(boundary)
                elif not self.continuous and self.branch is None:
                    self.branch = "straight"
                else:
                    if on_transition and self.vehicle.state is SimulationState.COMPLETED:
                        on_transition(boundary)
                    break
            self.elapsed_seconds = boundary
        self.elapsed_seconds = end
