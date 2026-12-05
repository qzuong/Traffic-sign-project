import unittest
from dataclasses import replace

from src.vehicle_simulation.ai_scene import ROAD_METERS_PER_PIXEL, ROUTES, IntersectionDrive
from src.vehicle_simulation.model import SimulationState
from src.vehicle_simulation.sign_registry import SIGNS_BY_EVENT
from tests.test_sign_registry import make_event


class RoutePlanTests(unittest.TestCase):
    def setUp(self):
        self.plan = ROUTES["Speed Control Route"]
        self.drive = IntersectionDrive("test", route_plan=self.plan)

    def offer_marker(self, drive, marker, track):
        sign = SIGNS_BY_EVENT[marker.applicable_event]
        event = make_event(sign.class_id, track)
        return drive.offer(event, marker.visible_from, event.evidence.bbox_xyxy, marker)

    def test_configured_routes_keep_order_and_use_valid_branch_geometry(self):
        self.assertEqual(len(ROUTES), 4)
        self.assertEqual(len({plan.road.points for plan in ROUTES.values()}), len(ROUTES))
        for name, plan in ROUTES.items():
            with self.subTest(route=name):
                self.assertLess(plan.markers[-1].distance, plan.road.length)
                previous = 0
                for marker in plan.markers:
                    self.assertGreaterEqual(marker.visible_from, previous)
                    self.assertLess(marker.visible_from, marker.distance)
                    self.assertIn(marker.applicable_event, SIGNS_BY_EVENT)
                    if marker.applicable_event == "KEEP_RIGHT":
                        self.assertIsNotNone(plan.right_route)
                        self.assertEqual(plan.right_route.point_at(marker.distance)[0],
                                         plan.road.point_at(marker.distance)[0])
                        self.assertEqual(plan.right_route.point_at(marker.distance-.01),
                                         plan.road.point_at(marker.distance-.01))
                    previous = marker.distance

    def test_wrong_label_old_session_and_wrong_location_cannot_move_vehicle(self):
        marker = self.drive.next_marker
        speed = make_event(2)
        box = speed.evidence.bbox_xyxy
        self.assertFalse(self.drive.offer(make_event(5), 0, box, marker))
        self.assertFalse(self.drive.offer(replace(speed, class_id=5), 0, box, marker))
        self.assertFalse(self.drive.offer(replace(speed, session_id="old"), 0, box, marker))
        self.assertFalse(self.drive.offer(replace(speed, decision_status="withheld"), 0, box, marker))
        self.assertFalse(self.drive.offer(speed, 0, (210, 210, 260, 260), marker))
        self.assertFalse(self.drive.offer(speed, 0, box, self.plan.markers[1]))
        self.drive.step(10)
        self.assertTrue(self.drive.waiting)
        self.assertEqual(self.drive.vehicle.distance_moved, marker.distance)
        self.assertIsNone(self.drive.vehicle.speed_limit_kmh)

    def test_speed_release_requires_prior_80_cap_and_does_not_change_cruise(self):
        drive = self.drive
        for index, marker in enumerate(self.plan.markers, 1):
            drive.step(10)
            self.assertEqual(drive.vehicle.distance_moved, marker.distance)
            if index == 3:
                drive.vehicle.speed_limit_kmh = 50
                self.assertFalse(self.offer_marker(drive, marker, index))
                self.assertEqual(drive.vehicle.speed_limit_kmh, 50)
                drive.vehicle.speed_limit_kmh = 80
            self.assertTrue(self.offer_marker(drive, marker, index))
            drive.step(.01)
        self.assertEqual([action.speed_limit for action in drive.actions], [50, 80, None])
        before = drive.vehicle.distance_moved
        drive.step(.5)
        self.assertAlmostEqual((drive.vehicle.distance_moved-before)*ROAD_METERS_PER_PIXEL*3.6/.5, 55)
        drive.step(12)
        self.assertIs(drive.vehicle.state, SimulationState.COMPLETED)

    def test_intersection_turn_is_taken_only_after_second_confirmed_marker(self):
        plan = ROUTES["Intersection Route"]
        drive = IntersectionDrive("test", route_plan=plan)
        for index, marker in enumerate(plan.markers, 1):
            drive.step(20)
            self.assertTrue(drive.waiting)
            self.assertIs(drive.vehicle.route, plan.road)
            self.assertTrue(self.offer_marker(drive, marker, index))
            drive.step(.5)
        self.assertEqual([action.branch for action in drive.actions], ["straight", "right"])
        self.assertAlmostEqual(drive.vehicle.heading_degrees, 90)
        drive.step(20)
        self.assertEqual(drive.vehicle.position, plan.right_route.points[-1])
