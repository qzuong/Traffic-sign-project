import unittest
from dataclasses import replace

from src.traffic_sign_demo.class_mapping import load_class_mapping
from src.traffic_sign_demo.simulation_events import DECISIONS, SimulationEvent, SimulationEvidence
from src.traffic_sign_demo.vietnamese_labels import VIETNAMESE_CLASSES
from src.vehicle_simulation.ai_scene import LAB_DISTANCES, SIGN_DISTANCE, IntersectionDrive, RoadCamera, asset_face
from src.vehicle_simulation.sign_registry import CONTROL_CLASS_IDS, PROJECT_ROOT, SIGNS, SIGNS_BY_EVENT


def make_event(class_id, track_id=1):
    decision = DECISIONS[class_id]
    return SimulationEvent(
        f"test:track-{track_id}", "test", decision.event_type, class_id,
        VIETNAMESE_CLASSES[class_id], track_id, 0, 0, True, "confirmed",
        decision.suggested_action, dict(decision.parameters),
        SimulationEvidence(2, 1, None, (100, 100, 150, 150), (960, 540)), "fixture",
    )


class TrafficSignRegistryTests(unittest.TestCase):
    def test_catalog_matches_training_labels_events_and_all_renderable_assets(self):
        names = load_class_mapping(PROJECT_ROOT / "models/model.py")
        self.assertEqual(set(SIGNS), set(range(43)))
        self.assertEqual(set(SIGNS), set(names) & set(VIETNAMESE_CLASSES) & set(DECISIONS))
        self.assertEqual(len(SIGNS_BY_EVENT), 43)
        camera = RoadCamera()
        for class_id, sign in SIGNS.items():
            with self.subTest(class_id=class_id):
                self.assertEqual(sign.model_name, names[class_id])
                self.assertEqual(sign.vietnamese_name, VIETNAMESE_CLASSES[class_id])
                self.assertEqual(sign.decision, DECISIONS[class_id])
                image, (left, top, right, bottom) = camera.capture_lab(
                    LAB_DISTANCES[0], asset_face(PROJECT_ROOT, class_id))
                self.assertEqual(image.shape, (540, 960, 3))
                self.assertTrue(0 <= left < right <= 960 and 0 <= top < bottom <= 540)

    def test_every_signed_limit_uses_physical_units_and_never_commands_acceleration_above_cruise(self):
        for sign in SIGNS.values():
            if sign.response != "set_limit":
                continue
            with self.subTest(class_id=sign.class_id):
                drive = IntersectionDrive("test", speed_event=sign.decision.event_type)
                event = make_event(sign.class_id)
                self.assertFalse(drive.offer(replace(event, decision_status="withheld"), 0, event.evidence.bbox_xyxy))
                self.assertFalse(drive.offer(make_event(14), 0, event.evidence.bbox_xyxy))
                limit = dict(sign.decision.parameters)["limit_kmh"]
                if sign.class_id not in CONTROL_CLASS_IDS:
                    self.assertFalse(drive.offer(event, 0, event.evidence.bbox_xyxy))
                    self.assertIsNone(drive.vehicle.speed_limit_kmh)
                    self.assertTrue(drive.events.accept(event, 0))
                    drive.vehicle.advance(6)
                    self.assertEqual(drive.vehicle.speed_limit_kmh, limit)
                    self.assertAlmostEqual(drive.vehicle.speed_kmh, min(55, limit))
                    continue
                self.assertTrue(drive.offer(event, 0, event.evidence.bbox_xyxy))
                drive.step(9.5 if limit == 20 else 7.8)
                self.assertAlmostEqual(drive.actions[0].distance, SIGN_DISTANCE)
                self.assertEqual(drive.vehicle.speed_limit_kmh, limit)
                self.assertAlmostEqual(drive.vehicle.speed_kmh, min(55, limit))

    def test_release_matches_the_active_restriction_and_recovers_to_cruise(self):
        drive = IntersectionDrive("test")
        vehicle, rules = drive.vehicle, drive.events
        self.assertTrue(rules.accept(make_event(0), 0))
        vehicle.advance(6)
        self.assertAlmostEqual(vehicle.speed_kmh, 20)
        self.assertTrue(rules.accept(make_event(6, 2), 6))
        self.assertEqual(vehicle.speed_limit_kmh, 20)
        self.assertFalse(rules.accept(make_event(18, 3), 6))
        self.assertFalse(rules.accept(make_event(13, 4), 6))
        self.assertFalse(rules.accept(make_event(17, 5), 6))
        self.assertFalse(rules.accept(make_event(12, 6), 6))
        self.assertTrue(rules.accept(make_event(32, 7), 6))
        self.assertIsNone(vehicle.speed_limit_kmh)
        vehicle.advance(1)
        self.assertAlmostEqual(vehicle.speed_kmh, 25.4)
        self.assertTrue(rules.accept(make_event(5, 8), 7))
        self.assertEqual(vehicle.speed_limit_kmh, 80)
        self.assertTrue(rules.accept(make_event(6, 9), 7))
        self.assertIsNone(vehicle.speed_limit_kmh)
