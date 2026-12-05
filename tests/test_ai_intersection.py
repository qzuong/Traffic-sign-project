import unittest
from dataclasses import replace

from src.traffic_sign_demo.simulation_events import SimulationEvent, SimulationEvidence
from src.vehicle_simulation.ai_scene import (
    COURSE, COURSE_RIGHT, INTERSECTION, ROAD_METERS_PER_PIXEL, SIGN_DISTANCE, STOP_LINE,
    IntersectionDrive, RoadCamera, speed_face,
)
from src.vehicle_simulation.model import SimulationState
from src.vehicle_simulation.sign_registry import SIGNS_BY_EVENT


class AiIntersectionTests(unittest.TestCase):
    def setUp(self):
        self.drive = IntersectionDrive("test")
        self.box = (100, 100, 150, 150)

    def event(self, event_type):
        return SimulationEvent(
            "test:track-1", "test", event_type, SIGNS_BY_EVENT[event_type].class_id, "Fixture", 1, 0, 0,
            True, "confirmed", "Fixture", {},
            SimulationEvidence(2, 1, None, self.box, (960, 540)), "fixture",
        )

    def test_waits_at_line_without_confirmed_spatially_associated_event(self):
        event = self.event("STOP_SIGN")
        for invalid in (replace(event, decision_status="withheld"),
                        replace(event, session_id="old"),
                        replace(event, event_type="YIELD_SIGN")):
            self.assertFalse(self.drive.offer(invalid, 0, self.box))
        self.assertFalse(self.drive.offer(event, 0, (300, 100, 350, 150)))
        self.assertFalse(self.drive.offer(event, SIGN_DISTANCE, self.box))
        self.drive.step(12)
        self.assertTrue(self.drive.waiting)
        self.assertAlmostEqual(self.drive.vehicle.distance_moved, STOP_LINE)
        self.assertIsNone(self.drive.applied)

    def test_stop_runs_at_road_line_and_releases_after_simulated_hold(self):
        stop = self.event("STOP_SIGN")
        self.assertTrue(self.drive.offer(stop, 0, self.box))
        self.assertFalse(self.drive.offer(stop, 0, self.box))
        self.drive.step(2)
        self.assertIs(self.drive.vehicle.state, SimulationState.RUNNING)
        self.drive.step(1.4)
        self.assertIs(self.drive.vehicle.state, SimulationState.PAUSED)
        self.assertAlmostEqual(self.drive.vehicle.distance_moved, STOP_LINE)
        self.drive.step(1.5)
        self.assertIs(self.drive.vehicle.state, SimulationState.RUNNING)
        self.assertGreater(self.drive.vehicle.distance_moved, STOP_LINE)

    def test_speed_limit_activation_and_route_choice_use_separate_markers(self):
        speed = self.event("SPEED_LIMIT_50")
        self.assertTrue(self.drive.offer(speed, 0, self.box))
        vehicle = self.drive.vehicle
        marker_seconds = SIGN_DISTANCE * ROAD_METERS_PER_PIXEL / (55 / 3.6)
        self.drive.step(marker_seconds - .1)
        self.assertAlmostEqual(vehicle.speed_kmh, 55)
        self.assertIsNone(vehicle.speed_limit_kmh)
        self.drive.step(.1)
        self.assertAlmostEqual(vehicle.distance_moved, SIGN_DISTANCE)
        self.assertEqual(vehicle.speed_limit_kmh, 50)
        self.assertAlmostEqual(vehicle.speed_kmh, 55)
        for duration, expected_average, expected_final in ((.25, 54.1, 53.2), (.25, 52.3, 51.4)):
            before = vehicle.distance_moved
            self.drive.step(duration)
            measured = (vehicle.distance_moved - before) * ROAD_METERS_PER_PIXEL / duration * 3.6
            self.assertAlmostEqual(measured, expected_average)
            self.assertAlmostEqual(vehicle.speed_kmh, expected_final)
        vehicle.pause()
        frozen = self.drive.elapsed_seconds, vehicle.distance_moved
        self.drive.step(5)
        self.assertEqual((self.drive.elapsed_seconds, vehicle.distance_moved), frozen)
        self.assertEqual(vehicle.speed_kmh, 0)
        vehicle.resume()
        self.assertAlmostEqual(vehicle.speed_kmh, 51.4)
        self.drive.step(1)
        before = vehicle.distance_moved
        self.drive.step(.5)
        self.assertAlmostEqual((vehicle.distance_moved - before) * ROAD_METERS_PER_PIXEL / .5 * 3.6, 50)
        self.assertAlmostEqual(vehicle.speed_kmh, 50)
        for kind, branch, heading in (("KEEP_RIGHT", "right", 0), ("STRAIGHT_ONLY", "straight", -90)):
            with self.subTest(kind=kind):
                drive = IntersectionDrive("test")
                self.assertTrue(drive.offer(self.event(kind), 0, self.box))
                drive.step((INTERSECTION-1) * ROAD_METERS_PER_PIXEL / (55 / 3.6))
                self.assertIsNone(drive.branch)
                drive.step(.2)
                self.assertEqual(drive.branch, branch)
                self.assertEqual(drive.vehicle.heading_degrees, heading)

    def test_camera_projects_larger_sign_as_vehicle_approaches(self):
        camera = RoadCamera()
        face = speed_face()
        distant, a = camera.capture(0, face)
        _, b = camera.capture(STOP_LINE, face)
        self.assertEqual(distant.shape, (540, 960, 3))
        self.assertGreater(b[2]-b[0], a[2]-a[0])
        _, absent = camera.capture(INTERSECTION, face)
        self.assertIsNone(absent)

    def test_braking_distance_is_independent_of_step_size(self):
        coarse, fine = (IntersectionDrive("test") for _ in range(2))
        for drive in (coarse, fine):
            self.assertTrue(drive.offer(self.event("SPEED_LIMIT_50"), 0, self.box))
        coarse.step(6)
        for _ in range(120):
            fine.step(.05)
        for drive in (coarse, fine):
            self.assertAlmostEqual(drive.actions[0].distance, SIGN_DISTANCE)
            self.assertAlmostEqual(drive.vehicle.speed_kmh, 50)
        braking_time = (55 - 50) / 3.6 / 2
        marker_time = SIGN_DISTANCE * ROAD_METERS_PER_PIXEL / (55 / 3.6)
        expected_meters = SIGN_DISTANCE * ROAD_METERS_PER_PIXEL
        expected_meters += (55 + 50) / 2 / 3.6 * braking_time
        expected_meters += 50 / 3.6 * (6 - marker_time - braking_time)
        self.assertAlmostEqual(coarse.vehicle.distance_moved * ROAD_METERS_PER_PIXEL, expected_meters)
        self.assertAlmostEqual(coarse.vehicle.distance_moved, fine.vehicle.distance_moved)

    def test_continuous_course_waits_for_applicable_events_and_completes(self):
        drive = IntersectionDrive("test", continuous=True)
        vehicle = drive.vehicle
        old = None
        for i, marker in enumerate(COURSE, 1):
            drive.step(20)
            self.assertTrue(drive.waiting)
            self.assertAlmostEqual(vehicle.distance_moved, marker.distance)
            valid = replace(self.event(marker.applicable_event), event_id=f"test:track-{i}", track_id=i)
            wrong = replace(valid, event_type="KEEP_RIGHT" if marker.applicable_event != "KEEP_RIGHT" else "STRAIGHT_ONLY")
            self.assertFalse(drive.offer(wrong, marker.distance, self.box, marker))
            self.assertFalse(drive.offer(replace(valid, decision_status="withheld"), marker.distance, self.box, marker))
            self.assertFalse(drive.offer(valid, marker.visible_from-1, self.box, marker))
            if old is not None:
                event, passed_marker = old
                self.assertFalse(drive.offer(event, passed_marker.distance, self.box, passed_marker))
            self.assertTrue(drive.offer(valid, marker.distance, self.box, marker))
            self.assertFalse(drive.offer(valid, marker.distance, self.box, marker))
            drive.step(.05)
            self.assertAlmostEqual(drive.actions[-1].distance, marker.distance)
            self.assertEqual(vehicle.speed_limit_kmh, 50)
            if marker.applicable_event == "STOP_SIGN":
                self.assertTrue(drive.events.stop_active)
                self.assertEqual(vehicle.speed_kmh, 0)
                drive.step(1.4)
                self.assertAlmostEqual(vehicle.distance_moved, marker.distance)
                drive.step(.1)
                self.assertIs(vehicle.state, SimulationState.RUNNING)
                self.assertAlmostEqual(vehicle.speed_kmh, 50)
            old = valid, marker
        drive.step(20)
        self.assertIs(drive.vehicle, vehicle)
        self.assertIs(vehicle.state, SimulationState.COMPLETED)
        self.assertIs(vehicle.route, COURSE_RIGHT)
        self.assertEqual(vehicle.position, COURSE_RIGHT.points[-1])
        self.assertEqual([action.branch for action in drive.actions], [None, None, "straight", "right"])

    def test_course_camera_reveals_signs_only_in_their_approaches(self):
        camera, face = RoadCamera(), speed_face()
        for marker in COURSE[1:]:
            _, hidden = camera.capture_course(marker.visible_from-1, marker, face)
            _, visible = camera.capture_course(marker.visible_from, marker, face)
            self.assertIsNone(hidden)
            self.assertIsNotNone(visible)
