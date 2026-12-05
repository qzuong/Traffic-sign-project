from dataclasses import replace
import unittest

from src.traffic_sign_demo.simulation_events import SimulationEvent, SimulationEvidence
from src.vehicle_simulation.live_session import LiveSimulation
from src.vehicle_simulation.model import Route, SimulationState, Vehicle


class LiveSimulationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.live = LiveSimulation(Vehicle(Route(((0, 0), (900, 0)))))
        self.live.reset("city")
        self.live.present("city", 0, 0)

    def event(self, event_type, track_id=1, **changes):
        timestamp, frame_id = self.live.frame
        event = SimulationEvent(
            f"city:track-{track_id}", "city", event_type, 2, "Sign", track_id,
            timestamp, frame_id, True, "confirmed", "Test action", {},
            SimulationEvidence(2, 1.0, None, (0, 0, 10, 10), (20, 20)), "test",
        )
        return replace(event, **changes)

    def test_only_fresh_confirmed_supported_event_changes_vehicle(self) -> None:
        for event in (
            self.event("SPEED_LIMIT_50", decision_status="withheld"),
            self.event("SPEED_LIMIT_50", confirmed=False),
            self.event("SPEED_LIMIT_50", session_id="old", event_id="old:track-1"),
            self.event("SPEED_LIMIT_50", source_frame_id=1),
            self.event("SPEED_LIMIT_50", video_timestamp_ms=20),
            self.event("YIELD_SIGN", track_id=2),
        ):
            self.assertFalse(self.live.accept(event))
            self.assertEqual(self.live.vehicle.speed_pixels_per_second, 55)
        speed = self.event("SPEED_LIMIT_50")
        self.assertTrue(self.live.accept(speed))
        self.assertFalse(self.live.accept(speed))
        self.assertTrue(self.live.accept(self.event("KEEP_RIGHT", track_id=3)))
        self.assertEqual(self.live.vehicle.speed_pixels_per_second, 50)

    def test_stop_uses_media_time_preserves_limit_and_survives_pause(self) -> None:
        self.live.accept(self.event("SPEED_LIMIT_50"))
        self.live.present("city", 30, 1000)
        stop = self.event("STOP_SIGN", track_id=2)
        self.assertTrue(self.live.accept(stop))
        self.assertFalse(self.live.accept(stop))
        self.assertEqual(self.live.vehicle.distance_moved, 50)
        self.live.pause()
        self.live.present("city", 40, 2000)
        self.assertEqual(self.live.elapsed_seconds, 1)
        self.live.resume()
        self.assertIs(self.live.vehicle.state, SimulationState.PAUSED)
        self.live.present("city", 60, 2000)
        self.assertEqual(self.live.vehicle.distance_moved, 50)
        self.live.present("city", 90, 3000)
        self.assertIs(self.live.vehicle.state, SimulationState.RUNNING)
        self.assertEqual(self.live.vehicle.distance_moved, 75)
        self.assertEqual(self.live.vehicle.speed_pixels_per_second, 50)

    def test_session_reset_anchors_seek_and_finish_freezes_position(self) -> None:
        previous = self.event("SPEED_LIMIT_50")
        self.assertTrue(self.live.accept(previous))
        self.live.present("city", 30, 1000)
        self.live.reset("seek")
        self.live.present("city", 31, 1033)
        self.assertIsNone(self.live.frame)
        self.live.present("seek", 600, 20000)
        self.assertFalse(self.live.accept(previous))
        self.assertEqual(self.live.vehicle.distance_moved, 0)
        self.assertEqual(self.live.vehicle.speed_pixels_per_second, 55)
        self.live.present("seek", 630, 21000)
        self.live.present("seek", 601, 20033)
        self.live.finish()
        self.live.present("seek", 660, 22000)
        self.assertEqual(self.live.vehicle.distance_moved, 55)
        self.assertEqual(self.live.sync_status, "Video ended")
        self.live.reset()
        self.assertIs(self.live.vehicle.state, SimulationState.IDLE)
        self.assertEqual(self.live.vehicle.distance_moved, 0)
