from dataclasses import replace
from math import atan2, degrees
import tkinter as tk
import unittest

import numpy as np

from src.vehicle_simulation.ai_scene import CONTINUOUS_ROUTE, ROUTES, RoadCamera, marker_face
from src.vehicle_simulation.model import Vehicle
from src.vehicle_simulation.road_canvas import RoadCanvas
from src.vehicle_simulation.road_world import ROAD_HALF_WIDTH, WorldCamera, _segment_distance, marker_pose, road_paths
from src.vehicle_simulation.sign_registry import PROJECT_ROOT


class WorldRenderingTests(unittest.TestCase):
    def setUp(self):
        self.plan = ROUTES[CONTINUOUS_ROUTE]
        self.paths = road_paths(self.plan.road, self.plan)
        self.vehicle = Vehicle(self.plan.road)
        self.vehicle.start()

    def test_projection_follows_heading_and_uses_existing_sign_pixels(self):
        marker = self.plan.markers[0]
        reference = RoadCamera()
        camera = WorldCamera(reference)
        face = marker_face(PROJECT_ROOT, marker)
        snapshot = self.vehicle.snapshot()
        actual, box = camera.capture(snapshot, self.plan.road, self.paths, marker, face)
        legacy, expected = reference.capture_course(0, marker, face)
        self.assertEqual(box, expected)
        x1, y1, x2, y2 = box
        np.testing.assert_array_equal(actual[y1:y2, x1:x2], legacy[y1:y2, x1:x2])
        forward, _ = camera.capture(snapshot, self.plan.road, self.paths, None, None)
        reversed_image, _ = camera.capture(replace(snapshot, heading_degrees=180),
                                            self.plan.road, self.paths, None, None)
        self.assertFalse(np.array_equal(forward[330:], reversed_image[330:]))
        center, pole = marker_pose(self.plan.road, marker)
        self.assertEqual(center.y, snapshot.position.y)
        self.assertGreater(pole.y, center.y)

    def test_map_follow_and_overview_keep_car_visible(self):
        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        self.addCleanup(root.destroy)
        root.geometry("610x450")
        canvas = RoadCanvas(root)
        canvas.pack(fill="both", expand=True)
        root.update()
        canvas.set_world(self.plan.road, self.paths, self.plan.markers, {})
        for distance in (0, 128, 330, 769, 810, 968):
            if distance:
                self.vehicle.route = self.plan.right_route
                self.vehicle.advance((distance-self.vehicle.distance_moved)/55)
            canvas.render(self.vehicle.snapshot())
            left, top, right, bottom = canvas.bbox("ego")
            self.assertTrue(0 <= left < right <= canvas.winfo_width())
            self.assertTrue(0 <= top < bottom <= canvas.winfo_height())
        canvas.set_follow(False)
        self.assertIsNotNone(canvas.bbox("ego"))
        left, top, right, bottom = canvas.bbox("view-label")
        bx1, by1, bx2, by2 = canvas.bbox("view-badge")
        self.assertTrue(bx1 < left < right < bx2 and by1 < top < bottom < by2)
        snapshot = self.vehicle.snapshot()
        canvas.render(snapshot, waiting=True)
        self.assertTrue(canvas.find_withtag("waiting"))
        self.assertEqual(canvas._snapshot.position, snapshot.position)
        canvas.render(snapshot, waiting=False)
        self.assertFalse(canvas.find_withtag("waiting"))

    def test_all_configured_paths_cover_the_vehicle_and_place_signs_beside_roads(self):
        for name, plan in ROUTES.items():
            paths = road_paths(plan.road, plan)
            edges = [(a, b) for path in paths for a, b in zip(path, path[1:])]
            with self.subTest(route=name):
                for route in filter(None, (plan.road, plan.right_route)):
                    for distance in range(0, int(route.length), 5):
                        point, heading = route.point_at(distance)
                        self.assertLess(min(_segment_distance(point, a, b) for a, b in edges), 1e-7)
                        if distance + 1 < route.length:
                            ahead, next_heading = route.point_at(distance + 1)
                            if heading == next_heading:
                                self.assertAlmostEqual(heading, degrees(atan2(ahead.y - point.y, ahead.x - point.x)))
                for marker in plan.markers:
                    _, pole = marker_pose(plan.road, marker)
                    self.assertGreater(min(_segment_distance(pole, a, b) for a, b in edges), ROAD_HALF_WIDTH)
