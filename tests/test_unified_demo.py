import tkinter as tk
import unittest
from unittest.mock import Mock, call, patch

from src.traffic_sign_demo.desktop_ui import DesktopVideoPlayer
from src.traffic_sign_demo.playback_controller import PlaybackState
from src.traffic_sign_demo.unified import UnifiedDemo
from src.vehicle_simulation.ai_demo import AiIntersectionApp


class UnifiedDemoTests(unittest.TestCase):
    def test_switching_suspends_before_activating_the_other_mode(self):
        app = object.__new__(UnifiedDemo)
        app.closing = False
        app.selected = "video"
        app.notebook = Mock()
        app.notebook.select.return_value = "simulation"
        modes = Mock()
        app.modes = {"video": modes.video, "simulation": modes.simulation}
        app._switch_mode(None)
        app._switch_mode(None)
        app.notebook.select.return_value = "video"
        app._switch_mode(None)
        self.assertEqual(modes.mock_calls, [
            call.video.suspend_mode(), call.simulation.activate_mode(),
            call.simulation.suspend_mode(), call.video.activate_mode(),
        ])

    def test_hiding_video_cancels_analysis_and_leaves_session_bound(self):
        player = object.__new__(DesktopVideoPlayer)
        player.controller = Mock(state=PlaybackState.PLAYING)
        player.inference = Mock(session_id=5)
        player._simulation = Mock()
        player.root = Mock()
        player._ai_poll_after_id = "poll"
        player._after_id = "play"
        player.pause_video = Mock()
        player._pending_immediate_frame = object()
        player.suspend_mode()
        player.pause_video.assert_called_once_with(analyze_current_frame=False)
        player.inference.invalidate.assert_called_once()
        player._simulation.rebind.assert_called_once_with(5)
        self.assertIsNone(player._ai_poll_after_id)
        self.assertIsNone(player._after_id)
        self.assertIsNone(player._pending_immediate_frame)

    def test_hiding_running_simulation_cancels_tick_without_reset(self):
        app = object.__new__(AiIntersectionApp)
        app.root = Mock()
        app.inference = Mock(session_id=8)
        app.session = Mock()
        app.active = True
        app.history_panel = Mock(clock=None)
        app.after_id = "tick"
        app.sample = object()
        app._preview = Mock()
        app._refresh = Mock()
        app._discard_pending = Mock()
        app._record_state = Mock()
        app.suspend_mode()
        self.assertFalse(app.active)
        self.assertIsNone(app.sample)
        self.assertIsNone(app.after_id)
        app.root.after_cancel.assert_called_once_with("tick")
        app.session.rebind.assert_called_once_with(8)
        app.session.begin.assert_not_called()

    def test_notebook_hosts_one_worker_service_and_two_frames(self):
        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk display unavailable: {exc}")
        self.addCleanup(root.destroy)
        root.withdraw()
        with (
            patch("src.traffic_sign_demo.unified.InferenceService") as inference,
            patch("src.traffic_sign_demo.unified.DesktopVideoPlayer") as video,
            patch("src.traffic_sign_demo.unified.AiIntersectionApp") as simulation,
        ):
            app = UnifiedDemo(root)
        inference.assert_called_once()
        self.assertIs(video.call_args.kwargs["parent"], app.video_tab)
        self.assertIs(simulation.call_args.kwargs["parent"], app.simulation_tab)
        self.assertIs(video.call_args.kwargs["inference"], inference.return_value)
        self.assertIs(simulation.call_args.kwargs["inference"], inference.return_value)
        self.assertFalse(simulation.call_args.kwargs["activate"])
        self.assertEqual([app.notebook.tab(tab, "text") for tab in app.notebook.tabs()],
                         ["Video Recognition", "AI Vehicle Simulation"])

    def test_returning_to_a_tab_rebinds_to_the_current_worker_generation(self):
        player = object.__new__(DesktopVideoPlayer)
        player.inference = Mock(session_id=12)
        player._simulation = Mock()
        player._refresh_controls = Mock()
        player._schedule_ai_poll = Mock()
        player.activate_mode()
        player._simulation.rebind.assert_called_once_with(12)
        player._simulation.begin.assert_not_called()

        app = object.__new__(AiIntersectionApp)
        app.inference = Mock(session_id=12)
        app.session = Mock()
        app.after_id = None
        app.closed = False
        app.history_panel = Mock(clock=None)
        app._tick = Mock()
        app.activate_mode()
        app.session.rebind.assert_called_once_with(12)
        app.session.begin.assert_not_called()

    def test_close_disposes_each_mode_and_waits_for_the_shared_worker(self):
        app = object.__new__(UnifiedDemo)
        app.closing = False
        app.root = Mock()
        app.video = Mock()
        app.simulation = Mock()
        app.inference = Mock()
        with patch("src.traffic_sign_demo.unified.Thread") as thread:
            thread.return_value.is_alive.return_value = True
            app.close()
            app.close()
            app.root.destroy.assert_not_called()
            app.root.after.assert_called_once()
            thread.return_value.is_alive.return_value = False
            app._finish_close(float("inf"))
        app.video.dispose.assert_called_once_with()
        app.simulation.dispose.assert_called_once_with()
        thread.assert_called_once_with(target=app.inference.close, name="demo-worker-shutdown")
        thread.return_value.start.assert_called_once_with()
        app.root.destroy.assert_called_once_with()
