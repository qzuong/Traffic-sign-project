import tempfile
import tkinter as tk
import unittest
from pathlib import Path
from unittest.mock import Mock

from src.traffic_sign_demo.vision import DisplayFrame, InferenceResult
from src.vehicle_simulation.ai_demo import AiIntersectionApp, CameraSample
from src.vehicle_simulation.ai_scene import CONTINUOUS_ROUTE, ROAD_METERS_PER_PIXEL, ROUTES, IntersectionDrive
from src.vehicle_simulation.history import HistoryWriter, RecordedSession, ReplayClock, route_metadata, saved_sessions
from src.vehicle_simulation.sign_registry import SIGNS_BY_EVENT
from tests.test_sign_registry import make_event


class HistoryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.plan = ROUTES[CONTINUOUS_ROUTE]
        self.session_id = "a" * 32
        self.route = route_metadata(self.plan.road, self.plan, ROAD_METERS_PER_PIXEL, None, None)

    def writer(self):
        writer = HistoryWriter(self.directory, self.session_id, CONTINUOUS_ROUTE, self.route)
        self.addCleanup(writer.close)
        return writer

    def state(self, writer, time, distance, *, waiting=False, stopped=False, limit=None):
        writer.record("state", time, state="paused" if stopped else "running",
                      x=50+distance, y=300, heading=0, distance=distance, remaining=875-distance,
                      speed_kmh=0 if stopped or waiting else 55 if limit is None else 50,
                      limit_kmh=limit, waiting=waiting, stop=stopped, active=True,
                      segment="Approach", movement="Waiting for sign" if waiting else "Driving",
                      action="STOP" if stopped else "No event action")

    def test_round_trip_keeps_waiting_stop_and_decisions_separate_from_actions(self):
        writer = self.writer()
        self.state(writer, 0, 0)
        self.state(writer, 2, 128, waiting=True)
        for status in ("stale", "withheld", "duplicate"):
            writer.record("decision", 2.5, label=status, disposition=status)
        writer.record("action", 3, label="Apply cap", event_type="SPEED_LIMIT_50")
        self.state(writer, 3, 128, limit=50)
        writer.record("action", 7, label="Apply STOP", event_type="STOP_SIGN")
        self.state(writer, 7, 330, stopped=True, limit=50)
        self.state(writer, 8.5, 330, limit=50)
        writer.record("outcome", 8.5, label="Interrupted · window closed")
        writer.close()

        history = RecordedSession(writer.path)
        self.assertEqual(history.plan.road.points, self.plan.road.points)
        self.assertEqual(len(history.log), 5)
        self.assertTrue(history.at("state", 2.9)["waiting"])
        self.assertIsNone(history.at("state", 2.999)["limit_kmh"])
        self.assertEqual(history.at("state", 3)["limit_kmh"], 50)
        self.assertEqual(history.snapshot(8.499).distance_moved, 330)
        self.assertTrue(history.at("state", 8.499)["stop"])
        self.assertFalse(history.at("state", 8.5)["stop"])
        self.assertTrue(history.outcome.startswith("Interrupted"))
        self.assertEqual([e["event_type"] for e in history.records["action"]],
                         ["SPEED_LIMIT_50", "STOP_SIGN"])
        self.assertIn(writer.path, saved_sessions(self.directory).values())

    def test_corruption_missing_files_and_incomplete_valid_prefix(self):
        writer = self.writer()
        self.state(writer, 0, 0)
        writer.close()
        self.assertIn("no final record", RecordedSession(writer.path).outcome)
        with self.assertRaises(FileExistsError):
            self.writer()
        with writer.path.open("ab") as stream:
            stream.write(b'{"type":"state","t":')
        for path in (writer.path, self.directory/"missing.jsonl"):
            with self.subTest(path=path.name), self.assertRaises(ValueError):
                RecordedSession(path)

    def test_clock_only_advances_while_playing_and_clamps_seek(self):
        writer = self.writer()
        self.state(writer, 0, 0)
        self.state(writer, 10, 100)
        writer.close()
        clock = ReplayClock(RecordedSession(writer.path))
        clock.advance(2)
        self.assertEqual(clock.position, 0)
        clock.playing = True
        clock.advance(2)
        self.assertEqual(clock.position, 2)
        clock.seek(-1)
        self.assertEqual(clock.position, 0)
        clock.advance(30)
        self.assertEqual(clock.position, 10)
        self.assertFalse(clock.playing)

    def test_real_drive_reports_exact_stop_boundaries_for_history(self):
        drive = IntersectionDrive("test", route_plan=self.plan)
        observed = []
        for index, marker in enumerate(self.plan.markers[:2]):
            event = make_event(SIGNS_BY_EVENT[marker.applicable_event].class_id, index+1)
            drive.step(12)
            self.assertTrue(drive.waiting)
            self.assertTrue(drive.offer(event, marker.distance, event.evidence.bbox_xyxy, marker))
            drive.step(2, lambda time: observed.append((time, drive.vehicle.distance_moved, drive.events.stop_active)))
        start, release = observed[1:]
        self.assertAlmostEqual(release[0]-start[0], 1.5)
        self.assertEqual(start[1:], (330, True))
        self.assertEqual(release[1:], (330, False))

    def test_expired_inference_records_a_rejection_without_offering_an_action(self):
        app = object.__new__(AiIntersectionApp)
        app.recorder = Mock()
        app.drive = Mock()
        app.prediction = Mock()
        app._history_record = Mock()
        app._preview = Mock()
        frame = DisplayFrame(1, 4, 0, 960, 540, None)
        app.sample = CameraSample(frame, 0, None, None)
        expired = InferenceResult(1, 4, 0, 10, 10.2, 200, ())
        app._observe_result(expired, now=13)
        self.assertEqual(app._history_record.call_args_list[0].args, ("prediction",))
        decision = app._history_record.call_args_list[1]
        self.assertEqual(decision.kwargs["disposition"], "stale")
        self.assertIn("expired", decision.kwargs["label"])
        app.drive.offer.assert_not_called()

    def test_tk_replay_seeks_vehicle_and_never_uses_live_inference(self):
        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        self.addCleanup(root.destroy)
        writer = self.writer()
        self.state(writer, 0, 0)
        self.state(writer, 2, 50, limit=50)
        writer.close()
        inference = Mock(session_id=1, worker_status={}, status="AI ready")
        app = AiIntersectionApp(root, self.directory/"events", inference=inference, activate=False)
        self.addCleanup(app.dispose)
        app.history_directory = self.directory
        live = app.drive.vehicle.snapshot()
        app.show_history()
        app.history_panel.open()
        app.history_panel.seek("2")
        self.assertIn("Limit 50 km/h", app.status.get())
        self.assertEqual(app.canvas._snapshot.distance_moved, 50)
        app._tick()
        inference.submit.assert_not_called()
        inference.poll_result.assert_not_called()
        self.assertEqual(app.drive.vehicle.snapshot(), live)
        app.return_to_live()
        self.assertEqual(app.canvas._snapshot, live)
