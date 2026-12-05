from collections import Counter
import unittest
from unittest.mock import Mock, patch

import numpy as np

from src.traffic_sign_demo.desktop_ui import DesktopVideoPlayer
from src.traffic_sign_demo.playback_controller import PlaybackState
from src.traffic_sign_demo.vision import DisplayFrame, InferenceResult


class RealTimePlaybackTests(unittest.TestCase):
    def setUp(self):
        self.player = player = object.__new__(DesktopVideoPlayer)
        self.image = np.zeros((4, 8, 3), dtype=np.uint8)
        player.inference = Mock(session_id=3)
        player.controller = Mock(state=PlaybackState.PLAYING, fps=25.0)
        player._rt_counts = Counter()
        player._rt_pending = player._rt_latest = player._rt_last_pts = None
        player._rt_preview = None
        player._rt_render_ms = 0.0
        player._display_frame = Mock()
        player.video_card = Mock()
        player.video_card.winfo_width.return_value = 800
        player.video_card.winfo_height.return_value = 400
        player._present_vehicle = Mock()
        player._show_realtime_detections = Mock()
        player._record_history_result = Mock()
        player._alerts = Mock()
        player._compact_video = True
        player._source_eof = False

    def test_playback_does_not_wait_for_models_or_replace_active_request(self):
        player = self.player
        player._workers_finished_loading = Mock(side_effect=[False, True])
        for index in range(3):
            frame = DisplayFrame(3, index, index * 40.0, 8, 4, self.image)
            player._present_realtime(frame)

        self.assertEqual([call.args[0].frame_id for call in player._display_frame.call_args_list], [0, 1, 2])
        self.assertEqual(player._rt_counts["not_sampled"], 2)
        player.inference.submit.assert_called_once_with(
            self.image, 1, 40.0, copy_frame=False, replace_pending=False
        )
        self.assertEqual(player._rt_pending.frame_id, 1)

    def test_frame_can_be_sampled_without_being_drawn(self):
        player = self.player
        player._workers_finished_loading = Mock(return_value=True)
        frame = DisplayFrame(3, 4, 160.0, 8, 4, self.image)
        player._sample_realtime(frame)
        self.assertEqual(player._rt_pending.frame_id, 4)
        self.assertEqual(player._rt_counts["submitted"], 1)
        player._display_frame.assert_not_called()

    def test_late_analysis_is_recorded_without_drawing_on_a_different_frame(self):
        player = self.player
        frame = DisplayFrame(3, 1, 41.0, 8, 4, self.image)
        player._rt_pending = frame
        player._displayed_frame_id = 2
        player._displayed_session_id = 3
        wrong = InferenceResult(2, 1, 41.0, 1.0, 2.0, 1000.0, ())
        with patch.object(player, "_log_overlay_drop") as log_drop:
            player._handle_realtime_result(wrong)
            log_drop.assert_called_once()
        self.assertIs(player._rt_pending, frame)
        result = InferenceResult(3, 1, 41.0, 1.0, 2.0, 1000.0, ())
        player._handle_realtime_result(result)

        player._record_history_result.assert_called_once()
        recorded_result, recorded_frame = player._record_history_result.call_args.args
        self.assertIs(recorded_result, result)
        self.assertEqual(
            (recorded_frame.session_id, recorded_frame.frame_id, recorded_frame.timestamp_ms),
            (frame.session_id, frame.frame_id, frame.timestamp_ms),
        )
        np.testing.assert_array_equal(recorded_frame.image, frame.image)
        player._alerts.observe.assert_called_once_with(recorded_frame, ())
        player._display_frame.assert_not_called()
        self.assertEqual(player._rt_counts["earlier_frame_results"], 1)

    def test_decoder_timestamps_drive_the_clock_with_explicit_fallback(self):
        player = self.player
        player.controller.timestamp_ms = 15.0
        self.assertEqual(player._realtime_snapshot(self.image, 0).timestamp_ms, 15.0)
        player.controller.timestamp_ms = 70.0
        self.assertEqual(player._realtime_snapshot(self.image, 1).timestamp_ms, 70.0)
        player.controller.timestamp_ms = 70.0
        self.assertEqual(player._realtime_snapshot(self.image, 2).timestamp_ms, 110.0)
        self.assertEqual(player._rt_counts["timestamp_fallback"], 1)
