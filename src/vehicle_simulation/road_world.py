"""Shared route-space geometry for the map and the live camera."""

from __future__ import annotations

import math

import cv2
import numpy as np

from .ai_scene import HEIGHT, STOP_LINE, WIDTH, RoadCamera, RoadMarker, RoutePlan
from .model import Point, Route, VehicleSnapshot

ROAD_HALF_WIDTH = 19
SIGN_OFFSET = 29


def axes(heading: float) -> tuple[tuple[float, float], tuple[float, float]]:
    angle = math.radians(heading)
    x, y = math.cos(angle), math.sin(angle)
    return (x, y), (-y, x)


def marker_pose(road: Route, marker: RoadMarker) -> tuple[Point, Point]:
    """Return the action point on the road and the corresponding roadside pole."""
    center, heading = road.point_at(marker.distance)
    pole_at = marker.distance
    if marker.applicable_event in ("STRAIGHT_ONLY", "KEEP_RIGHT"):
        # Put directional signs before the junction, clear of the branch lane.
        pole_at = max(marker.visible_from, marker.distance-34)
    base, heading = road.point_at(pole_at)
    _, right = axes(heading)
    return center, Point(base.x+right[0]*SIGN_OFFSET, base.y+right[1]*SIGN_OFFSET)


def road_paths(road: Route, plan: RoutePlan | None, alternative: Route | None = None):
    paths = [road.points]
    if plan:
        paths.extend(tuple(Point(*p) for p in branch) for branch in plan.side_roads)
    elif alternative:
        paths.append(alternative.points[-2:])
    return paths


class WorldCamera:
    """Draw the route from its current vehicle pose, retaining calibrated sign optics."""

    def __init__(self, reference: RoadCamera):
        self.reference = reference
        self.trees = ()
        self.background = np.empty((HEIGHT, WIDTH, 3), dtype=np.uint8)
        self.background[:238] = (220, 182, 132)
        self.background[238:] = (68, 132, 81)

    def capture(self, pose: VehicleSnapshot, road: Route, paths, marker: RoadMarker | None,
                face: np.ndarray | None, *, individual=False):
        image = self.background.copy()
        forward, right = axes(pose.heading_degrees)
        x, y = pose.position.x, pose.position.y

        def relative(point):
            dx, dy = point.x-x, point.y-y
            return dx*forward[0]+dy*forward[1], dx*right[0]+dy*right[1]

        def project(depth, side):
            scale = 620/(depth+15)
            return (round(450+side*scale), round(222+14*scale))

        def segment(a, b, normal, half_width):
            d0, u0 = relative(a)
            d1, u1 = relative(b)
            if max(d0, d1) < 2 or min(d0, d1) > 420:
                return None
            if d0 < d1:
                d0, u0, d1, u1 = d1, u1, d0, u0
            if d1 < 2:
                u1 += (u0-u1)*(2-d1)/(d0-d1)
                d1 = 2
            if d0 > 420:
                u0 = u1+(u0-u1)*(420-d1)/(d0-d1)
                d0 = 420
            depth_offset = half_width*(normal[0]*forward[0]+normal[1]*forward[1])
            side_offset = half_width*(normal[0]*right[0]+normal[1]*right[1])
            return np.array([project(max(2, d+depth_offset*m), u+side_offset*m)
                             for d, u, m in ((d0,u0,-1),(d0,u0,1),(d1,u1,1),(d1,u1,-1))], dtype=np.int32)

        for path in paths:
            for a, b in zip(path, path[1:]):
                _, normal = axes(math.degrees(math.atan2(b.y-a.y, b.x-a.x)))
                polygon = segment(a, b, normal, ROAD_HALF_WIDTH+3)
                if polygon is not None:
                    cv2.fillConvexPoly(image, polygon, (155, 154, 142))
        for path in paths:
            for a, b in zip(path, path[1:]):
                _, normal = axes(math.degrees(math.atan2(b.y-a.y, b.x-a.x)))
                polygon = segment(a, b, normal, ROAD_HALF_WIDTH)
                if polygon is None:
                    continue
                cv2.fillConvexPoly(image, polygon, (77, 75, 74))
                length = math.hypot(b.x-a.x, b.y-a.y)
                for start in range(4, int(length), 22):
                    end = min(start+9, length)
                    p, q = (Point(a.x+(b.x-a.x)*d/length, a.y+(b.y-a.y)*d/length)
                            for d in (start, end))
                    stripe = segment(p, q, normal, .65)
                    if stripe is not None:
                        cv2.fillConvexPoly(image, stripe, (202, 204, 198))

        # Each tree has a world position shared with the map.
        for point in self.trees:
            depth, side = relative(point)
            if 24 < depth < 320:
                ix, iy = project(depth, side)
                radius = max(2, round(950/(depth+15)))
                if 0 < ix < WIDTH:
                    cv2.line(image, (ix, iy), (ix, iy-radius), (80, 92, 95), max(1, radius//5))
                    cv2.circle(image, (ix, iy-radius), radius, (57, 110, 69), -1)

        if marker is None or face is None or pose.distance_moved < marker.visible_from:
            return image, None
        _, pole = marker_pose(road, marker)
        depth, side = relative(pole)
        if side < -6:
            return image, None
        if individual:
            profile = pose.distance_moved
        else:
            profile = min(1., (pose.distance_moved-marker.visible_from)/(marker.distance-marker.visible_from))*STOP_LINE
        reference, box = self.reference.capture(profile, face, show_stop_line=False)
        if box is None:
            return image, None
        left, top, right_px, bottom = box
        # Preserve the tested, antialiased sign tile and its collar. The pole
        # belongs to the world marker; the lens calibration preserves CNN crops.
        collar = 5
        shift = round(max(-14, min(14, (side-SIGN_OFFSET)*85/(max(0, depth)+55))))
        image[top-collar:bottom+collar,left-collar+shift:right_px+collar+shift] = (
            reference[top-collar:bottom+collar,left-collar:right_px+collar])
        left, right_px = left+shift, right_px+shift
        foot_x = (left+right_px)//2
        cv2.line(image, (foot_x, bottom+collar), (foot_x, min(HEIGHT-1, bottom+34)), (151,151,146), 5)
        if marker.applicable_event == "STOP_SIGN":
            center, _ = marker_pose(road, marker)
            depth, lateral = relative(center)
            # At the stop line the camera is ahead of the front axle visually.
            depth = max(17, depth)
            cv2.line(image, project(depth, lateral-ROAD_HALF_WIDTH+2),
                     project(depth, lateral+ROAD_HALF_WIDTH-2), (222,220,215), 5, cv2.LINE_AA)
        return image, (left, top, right_px, bottom)


def roadside_trees(paths) -> tuple[Point, ...]:
    candidates = []
    segments = [(a,b) for path in paths for a,b in zip(path,path[1:])]
    for a,b in segments:
        length = math.hypot(b.x-a.x,b.y-a.y)
        for distance in range(44, int(length)-16, 47):
            dx, dy = (b.x-a.x)/length, (b.y-a.y)/length
            for margin in (47, -49):
                p = Point(a.x+dx*distance-dy*margin,a.y+dy*distance+dx*margin)
                if 0 < p.x < WIDTH and 0 < p.y < HEIGHT and all(
                    _segment_distance(p,start,end) > ROAD_HALF_WIDTH+10 for start,end in segments
                ):
                    candidates.append(p)
    return tuple(candidates)


def _segment_distance(point, a, b):
    dx, dy = b.x-a.x, b.y-a.y
    t = min(1, max(0, ((point.x-a.x)*dx+(point.y-a.y)*dy)/(dx*dx+dy*dy)))
    return math.hypot(point.x-a.x-t*dx, point.y-a.y-t*dy)
