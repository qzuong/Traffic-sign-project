import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

import numpy as np

from src.traffic_sign_demo.desktop_ui import DesktopVideoPlayer
from src.traffic_sign_demo.full_analysis import FullAnalysis
from src.traffic_sign_demo.playback_controller import PlaybackState
from src.traffic_sign_demo.vision import InferenceResult


class FullAnalysisTests(unittest.TestCase):
    def test_slow_frame_is_kept_until_resume_and_next_frame_is_never_read_early(self):
        with TemporaryDirectory() as folder:
            ui = object.__new__(DesktopVideoPlayer)
            ui.inference = Mock(session_id=7, status="AI Ready")
            ui.inference.worker_status = {"yolo": {"state": "ready"}, "cnn": {"state": "ready"}}
            ui.inference.submit.side_effect = [False, True]
            ui.inference.poll_result.side_effect = [
                None, InferenceResult(7, 0, 0.0, 1.0, 6.0, 5000.0, ()),
            ]
            ui.controller = Mock(state=PlaybackState.PLAYING, fps=30.0, frame_count=2, frame_index=1)
            ui._full = analysis = FullAnalysis(Path(folder), "test.avi", 0)
            ui._display_frame = Mock()
            ui._show_raw_signs = Mock()
            ui._display_fps = Mock(return_value=0.0)
            ui.analysis_progress = Mock()
            ui._frame_interval = 1 / 30
            ui._next_frame_time = 0
            image = np.zeros((4, 4, 3), dtype=np.uint8)
            try:
                ui._queue_full_frame(image, 0)
                ui._poll_full_analysis()
                self.assertEqual(analysis.sent, 0)
                ui._poll_full_analysis()
                self.assertEqual(analysis.sent, 1)
                ui._poll_full_analysis()
                ui.controller.state = PlaybackState.PAUSED
                ui._poll_full_analysis()
                self.assertEqual((analysis.analyzed, analysis.displayed), (1, 0))
                ui.controller.poll_sequential_frame.assert_not_called()
                ui._display_frame.assert_not_called()
                ui.controller.state = PlaybackState.PLAYING
                ui._poll_full_analysis()
                self.assertEqual(ui._display_frame.call_args.args[0].frame_id, 0)
                self.assertEqual(analysis.displayed, 1)
                ui.inference.poll_result.assert_called()
            finally:
                ui._finish_full_segment("test")
            rows = [json.loads(line) for line in analysis.path.read_text(encoding="utf8").splitlines()]
            self.assertEqual([row["status"] for row in rows], ["begin", "analyzed", "end"])
            self.assertEqual(rows[-1]["unprocessed"], 0)

    def test_cancelled_decoded_frame_is_accounted_for(self):
        with TemporaryDirectory() as folder:
            ui = object.__new__(DesktopVideoPlayer)
            ui.inference = Mock(session_id=7)
            ui.controller = Mock(fps=30)
            ui.analysis_progress = Mock()
            ui._full = analysis = FullAnalysis(Path(folder), "test.avi", 4)
            ui._queue_full_frame(np.zeros((4, 4, 3), dtype=np.uint8), 4)
            ui._finish_full_segment("seek")
            rows = [json.loads(line) for line in analysis.path.read_text(encoding="utf8").splitlines()]
            self.assertEqual(rows[1]["status"], "cancelled")
            self.assertEqual(rows[1]["frame"], 4)
            self.assertEqual(rows[-1]["unprocessed"], 1)
