import unittest
from dataclasses import replace

from src.vehicle_simulation.ai_scene import IntersectionDrive, ROUTES, STOP_LINE
from src.vehicle_simulation.sign_registry import CONTROL_CLASS_IDS, SIGNS, control_rejection
from tests.test_sign_registry import make_event


class ControlEligibilityTests(unittest.TestCase):
    def test_only_the_six_validated_classes_can_pass_the_class_gate(self):
        self.assertEqual(CONTROL_CLASS_IDS, {2, 5, 6, 14, 35, 38})
        for class_id, sign in SIGNS.items():
            event_type = sign.decision.event_type
            self.assertEqual(control_rejection(class_id, event_type, event_type) is None,
                             class_id in CONTROL_CLASS_IDS)

    def test_all_six_baseline_false_confirmations_are_blocked_at_their_approaches(self):
        for expected, predicted in ((0, 16), (3, 5), (4, 0), (29, 22), (31, 26), (40, 42)):
            with self.subTest(expected=expected, predicted=predicted):
                drive = IntersectionDrive("test", expected_event=SIGNS[expected].decision.event_type)
                event = make_event(predicted)
                self.assertFalse(drive.offer(event, 0, event.evidence.bbox_xyxy))
                drive.step(15)
                self.assertTrue(drive.waiting)
                self.assertEqual(drive.vehicle.distance_moved, STOP_LINE)
                self.assertIsNone(drive.vehicle.speed_limit_kmh)
                self.assertEqual(drive.actions, [])

    def test_verified_wrong_class_cannot_apply_to_stop_or_release_other_restriction(self):
        stop = IntersectionDrive("test", expected_event="STOP_SIGN")
        speed = make_event(5)
        self.assertFalse(stop.offer(speed, 0, speed.evidence.bbox_xyxy))
        release = make_event(6)
        self.assertFalse(stop.offer(release, 0, release.evidence.bbox_xyxy))
        fake_type = replace(speed, event_type="STOP_SIGN")
        self.assertFalse(stop.offer(fake_type, 0, fake_type.evidence.bbox_xyxy))
        real_stop = make_event(14)
        self.assertTrue(stop.offer(real_stop, 0, real_stop.evidence.bbox_xyxy))

    def test_continuous_route_checks_model_class_even_with_matching_event_name(self):
        drive = IntersectionDrive("test", route_plan=ROUTES["Continuous Route"])
        speed = make_event(2)
        mismatch = replace(speed, class_id=5)
        self.assertFalse(drive.offer(mismatch, 0, speed.evidence.bbox_xyxy, drive.next_marker))
        self.assertTrue(drive.offer(speed, 0, speed.evidence.bbox_xyxy, drive.next_marker))
