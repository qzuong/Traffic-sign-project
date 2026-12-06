from collections import deque
from contextlib import ExitStack
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import numpy as np
from PIL import Image

from src.traffic_sign_demo import main as app_main
from src.traffic_sign_demo.class_mapping import load_class_mapping
from src.traffic_sign_demo.desktop_ui import SIGN_IMAGE_DIRECTORY, DesktopVideoPlayer
from src.traffic_sign_demo.playback_controller import PlaybackState
from src.traffic_sign_demo.recognition_history import (
    RecognitionHistoryEntry,
    RecognitionHistoryStore,
    RecognitionHistoryTracker,
)
from src.traffic_sign_demo.vision import ClassifiedDetection, DisplayFrame, InferenceResult


class DesktopVideoPlayerTests(unittest.TestCase):
    def test_launch_defaults_to_gtsdb_and_accepts_original_rollback(self) -> None:
        for args, detector in ((["--video-only"], "gtsdb"), (["--detector", "original"], "original")):
            with (
                self.subTest(args=args),
                patch.object(sys, "argv", ["traffic_sign_demo", *args]),
                patch.object(app_main.tk, "Tk") as create_root,
                patch.object(app_main, "DesktopVideoPlayer") as create_player,
                patch.object(app_main, "configure_logging") as configure_logging,
            ):
                app_main.main()
                configure_logging.assert_called_once_with(False)
                create_player.assert_called_once_with(
                    create_root.return_value, image_size=640, debug_seek=False, detector=detector
                )
                create_root.return_value.mainloop.assert_called_once_with()
                configure_logging.return_value.close.assert_called_once_with()

    def test_default_launch_opens_unified_window(self) -> None:
        with (
            patch.object(app_main.tk, "Tk") as create_root,
            patch.object(app_main, "UnifiedDemo") as unified,
            patch.object(app_main, "configure_logging"),
        ):
            app_main.main([])
        unified.assert_called_once_with(create_root.return_value, debug_seek=False)
        create_root.return_value.mainloop.assert_called_once_with()

    def test_debug_flag_is_recognized_without_changing_other_cli_defaults(self) -> None:
        args = app_main._parse_args(["--debug"])

        self.assertTrue(args.debug)
        self.assertEqual(args.imgsz, 640)
        self.assertEqual(args.detector, "gtsdb")
        self.assertFalse(args.debug_seek)

    def test_debug_flag_enables_debug_terminal_logging(self) -> None:
        with (
            patch.object(app_main.tk, "Tk") as create_root,
            patch.object(app_main, "UnifiedDemo"),
            patch.object(app_main, "configure_logging") as configure_logging,
        ):
            app_main.main(["--debug"])

        configure_logging.assert_called_once_with(True)
        configure_logging.return_value.close.assert_called_once_with()

    def test_ui_layout_places_events_beside_video_and_hides_diagnostics(self) -> None:
        class FakeVariable:
            def __init__(self, value=None):
                self.value = value

            def get(self):
                return self.value

            def set(self, value):
                self.value = value

        widgets = []

        def widget_factory(*args, **kwargs):
            widget = Mock()
            widget.parent = args[0] if args else None
            widget.options = kwargs
            if kwargs.get("style") == "History.Treeview":
                widget.get_children.return_value = ()
            widgets.append(widget)
            return widget

        root = Mock()
        controller = Mock()
        controller.state = PlaybackState.STOPPED
        controller.path = None
        controller.frame_count = None
        inference = Mock(status="AI Ready")
        inference.worker_status = {"yolo": {"state": "starting"}, "cnn": {"state": "not started"}}
        history_store = Mock()
        history_store.list_sessions.return_value = ()
        style = Mock()
        patches = (
            patch("src.traffic_sign_demo.desktop_ui.ttk.Frame", side_effect=widget_factory),
            patch("src.traffic_sign_demo.desktop_ui.ttk.LabelFrame", side_effect=widget_factory),
            patch("src.traffic_sign_demo.desktop_ui.ttk.Label", side_effect=widget_factory),
            patch("src.traffic_sign_demo.desktop_ui.ttk.Scale", side_effect=widget_factory),
            patch("src.traffic_sign_demo.desktop_ui.ttk.Separator", side_effect=widget_factory),
            patch("src.traffic_sign_demo.desktop_ui.ttk.Treeview", side_effect=widget_factory),
            patch("src.traffic_sign_demo.desktop_ui.ttk.Scrollbar", side_effect=widget_factory),
            patch("src.traffic_sign_demo.desktop_ui.ttk.Button", side_effect=widget_factory),
            patch("src.traffic_sign_demo.desktop_ui.ttk.Checkbutton", side_effect=widget_factory),
            patch("src.traffic_sign_demo.desktop_ui.ttk.Combobox", side_effect=widget_factory),
            patch("src.traffic_sign_demo.desktop_ui.ttk.Entry", side_effect=widget_factory),
            patch("src.traffic_sign_demo.desktop_ui.tk.Scale", side_effect=widget_factory),
            patch("src.traffic_sign_demo.desktop_ui.ttk.Style", return_value=style),
            patch("src.traffic_sign_demo.desktop_ui.tk.StringVar", side_effect=FakeVariable),
            patch("src.traffic_sign_demo.desktop_ui.tk.DoubleVar", side_effect=FakeVariable),
            patch("src.traffic_sign_demo.desktop_ui.tk.BooleanVar", side_effect=FakeVariable),
            patch("src.traffic_sign_demo.desktop_ui.cv2.setNumThreads"),
            patch("src.traffic_sign_demo.desktop_ui.InferenceService", return_value=inference),
            patch("src.traffic_sign_demo.desktop_ui.JsonlSimulationPublisher"),
            patch("src.traffic_sign_demo.desktop_ui.SimulationSession"),
            patch("src.traffic_sign_demo.desktop_ui.TrackedVoiceAlerts"),
            patch("src.traffic_sign_demo.desktop_ui.SignTracker"),
            patch("src.traffic_sign_demo.desktop_ui.SimulationPanel", side_effect=widget_factory),
            patch(
                "src.traffic_sign_demo.desktop_ui.RecognitionHistoryStore",
                return_value=history_store,
            ),
            patch.object(DesktopVideoPlayer, "_schedule_ai_poll"),
        )
        with ExitStack() as stack:
            for patcher in patches:
                stack.enter_context(patcher)
            tab = Mock()
            embedded = DesktopVideoPlayer(root, controller=controller, parent=tab, inference=inference)
            self.assertIsNone(embedded.vehicle_simulation)
            embedded.events_panel.grid.assert_not_called()
            embedded.status_label.grid.assert_not_called()
            embedded.open_button.configure.assert_called_with(state="disabled")
            self.assertEqual(embedded.ai_readiness_var.get(), "Loading AI models...")
            inference.worker_status = {"yolo": {"state": "ready"}, "cnn": {"state": "starting"}}
            self.assertFalse(embedded._refresh_ai_readiness())
            embedded.open_button.configure.assert_called_with(state="disabled")
            inference.worker_status["cnn"]["state"] = "ready"
            self.assertTrue(embedded._refresh_ai_readiness())
            embedded.open_button.configure.assert_called_with(state="normal")
            self.assertEqual(embedded.ai_readiness_var.get(), "AI models ready")
            inference.worker_status["yolo"].update(state="error", error="Worker disconnected")
            self.assertFalse(embedded._refresh_ai_readiness())
            embedded.open_button.configure.assert_called_with(state="disabled")
            self.assertIn("Worker disconnected", embedded.ai_readiness_var.get())
            inference.worker_status["yolo"]["state"] = "ready"
            self.assertEqual(embedded.current_empty.options["text"], "No traffic signs detected")
            self.assertEqual(embedded.history_overlay_button.options["text"], "Detection Overlay")
            self.assertEqual(embedded.history_panel.grid.call_args.kwargs["row"], 1)
            self.assertEqual(embedded.content_frame.columnconfigure.call_args_list[0].kwargs["weight"], 8)
            widgets.clear()
            style.reset_mock()
            player = DesktopVideoPlayer(root, controller=controller)

        self.assertEqual(player.video_column.grid.call_args.kwargs["column"], 0)
        self.assertEqual(player.events_panel.parent.grid.call_args.kwargs["column"], 1)
        self.assertIs(player.vehicle_simulation.parent, player.events_panel.parent)
        self.assertEqual(player.vehicle_simulation.grid.call_args.kwargs["row"], 0)
        self.assertEqual(player.events_panel.grid.call_args.kwargs["row"], 1)
        self.assertNotIn("pady", player.video_label.grid.call_args.kwargs)
        self.assertEqual(player.video_card.options["style"], "VideoCard.TFrame")
        self.assertEqual(player.events_heading.options["style"], "EventHeader.TLabel")
        self.assertEqual(player.open_button.options["style"], "Primary.TButton")
        self.assertEqual(player.pause_button.options["style"], "Secondary.TButton")
        self.assertEqual(player.seek_bar.options["style"], "Horizontal.TScale")
        self.assertEqual(player.simulation_sign_var.get(), "—")
        self.assertEqual(player.simulation_event_type_var.get(), "—")
        self.assertEqual(player.simulation_action_var.get(), "No event")
        self.assertEqual(player.simulation_image_label.options["text"], "—")
        self.assertEqual(
            (player.simulation_image_frame.options["width"],
             player.simulation_image_frame.options["height"]),
            DesktopVideoPlayer.SIMULATION_SIGN_IMAGE_SIZE,
        )
        style.theme_use.assert_called_once_with("clam")
        style.configure.assert_any_call(
            "EventHeader.TLabel",
            background=DesktopVideoPlayer.UI_COLORS["navy"],
            foreground=DesktopVideoPlayer.UI_COLORS["surface"],
            font=(DesktopVideoPlayer.UI_FONT, 13, "bold"),
            padding=(16, 13),
        )
        self.assertEqual(
            [item.kwargs["weight"] for item in player.content_frame.columnconfigure.call_args_list],
            [7, 3],
        )
        visible_variables = {
            widget.options["textvariable"]
            for widget in widgets
            if "textvariable" in widget.options
        }
        self.assertNotIn(player.ai_status_var, visible_variables)
        self.assertNotIn(player.worker_status_var, visible_variables)
        self.assertIn(player.status_var, visible_variables)
        self.assertNotIn(player.simulation_var, visible_variables)
        self.assertIn(player.simulation_sign_var, visible_variables)
        self.assertIn(player.simulation_event_type_var, visible_variables)
        self.assertIn(player.simulation_action_var, visible_variables)
        self.assertFalse(
            any("Simulator: Not Connected" in str(widget.options) for widget in widgets)
        )

    def test_sign_images_match_all_cnn_class_ids_load_at_80px_and_are_cached(self) -> None:
        project_root = Path(__file__).resolve().parents[1]
        mapping = load_class_mapping(project_root / "models" / "model.py")
        image_paths = {
            int(path.stem): path
            for path in SIGN_IMAGE_DIRECTORY.glob("*.png")
            if path.stem.isdigit()
        }

        self.assertEqual(set(mapping), set(range(43)))
        self.assertEqual(set(image_paths), set(mapping))
        self.assertEqual(mapping[0], "Speed limit (20km/h)")
        self.assertEqual(mapping[13], "Yield")
        self.assertEqual(mapping[14], "Stop")
        self.assertEqual(mapping[42], "End no passing veh > 3.5 tons")

        source_sizes = {}
        for class_id, path in image_paths.items():
            with Image.open(path) as image:
                source_sizes[class_id] = image.size

        player = object.__new__(DesktopVideoPlayer)
        player.root = Mock()
        player._simulation_image_directory = SIGN_IMAGE_DIRECTORY
        player._simulation_image_cache = {}
        player._active_simulation_image = None
        player.simulation_image_label = Mock()
        resized_images = []

        def create_photo(image, master):
            resized_images.append(image.copy())
            return object()

        image_open = Image.open
        with (
            patch(
                "src.traffic_sign_demo.desktop_ui.Image.open",
                wraps=image_open,
            ) as open_image,
            patch(
                "src.traffic_sign_demo.desktop_ui.ImageTk.PhotoImage",
                side_effect=create_photo,
            ) as photo_factory,
        ):
            for class_id in mapping:
                player._set_simulation_sign_image(class_id)
            for class_id in mapping:
                player._set_simulation_sign_image(class_id)

        self.assertEqual(open_image.call_count, 43)
        self.assertEqual(photo_factory.call_count, 43)
        self.assertEqual(set(player._simulation_image_cache), set(mapping))
        self.assertEqual(len(resized_images), 43)
        for class_id, image in zip(mapping, resized_images):
            with self.subTest(class_id=class_id):
                self.assertEqual(max(image.size), 80)
                self.assertAlmostEqual(
                    image.width / image.height,
                    source_sizes[class_id][0] / source_sizes[class_id][1],
                    delta=0.02,
                )

    def test_missing_or_invalid_sign_image_uses_neutral_placeholder(self) -> None:
        player = object.__new__(DesktopVideoPlayer)
        player.root = Mock()
        player._simulation_image_cache = {}
        player._active_simulation_image = None
        player.simulation_image_label = Mock()

        with TemporaryDirectory() as temporary_directory:
            player._simulation_image_directory = Path(temporary_directory)
            with self.assertLogs("src.traffic_sign_demo.desktop_ui", "WARNING"):
                player._set_simulation_sign_image(13)
            player.simulation_image_label.configure.assert_called_with(
                image="", text="—"
            )

            invalid_image = player._simulation_image_directory / "14.png"
            invalid_image.write_bytes(b"not a PNG image")
            with self.assertLogs("src.traffic_sign_demo.desktop_ui", "WARNING"):
                player._set_simulation_sign_image(14)
            player.simulation_image_label.configure.assert_called_with(
                image="", text="—"
            )

        self.assertIsNone(player._simulation_image_cache[13])
        self.assertIsNone(player._simulation_image_cache[14])

    def test_playback_status_is_short_and_english(self) -> None:
        self.assertEqual(DesktopVideoPlayer._user_status("Ready to open a video."), "Ready")
        self.assertEqual(DesktopVideoPlayer._user_status("Paused."), "Paused")
        self.assertEqual(DesktopVideoPlayer._user_status("Playing."), "Playing")
        self.assertEqual(DesktopVideoPlayer._user_status("Loading models."), "Loading AI Models")
        self.assertEqual(
            DesktopVideoPlayer._user_status("AI Error: CNN worker failed"),
            "Traffic sign recognition is unavailable. Check the application log.",
        )

    def test_debug_logging_retains_performance_and_event_metrics(self) -> None:
        player = object.__new__(DesktopVideoPlayer)
        player._last_debug_metrics_at = 0.0
        player.inference = Mock(
            diagnostics={"frames_analyzed": 12},
            ai_fps=2.0,
            last_latency_ms=420.0,
        )
        player._last_overlay_latency_ms = 480.0
        player._overlay_rejection_counts = {"expired": 1}
        player._simulation_publisher = Mock(dropped=3)
        player._alerts = Mock(diagnostics={
            "generated": 2, "played": 1, "expired": 1
        })
        player._display_times = deque()

        with self.assertLogs("src.traffic_sign_demo.desktop_ui", "DEBUG") as records:
            player._log_debug_metrics()

        self.assertIn("display_fps=", records.output[0])
        self.assertIn("ai_fps=2.00", records.output[0])
        self.assertIn("inference_ms=420.0", records.output[0])
        self.assertIn("overlay_ms=480.0", records.output[0])
        self.assertIn("frames_analyzed=12", records.output[0])
        self.assertIn("simulation_events_dropped=3", records.output[0])

    def test_aspect_ratio_is_preserved_when_resizing(self) -> None:
        frame = np.zeros((721, 1280, 3), dtype=np.uint8)

        resized = DesktopVideoPlayer._resize_for_display(frame)

        self.assertAlmostEqual(
            resized.shape[1] / resized.shape[0],
            frame.shape[1] / frame.shape[0],
            delta=1 / resized.shape[0],
        )

    def test_open_video_displays_and_submits_first_frame_automatically(self) -> None:
        player = object.__new__(DesktopVideoPlayer)
        frame = np.zeros((4, 4, 3), dtype=np.uint8)
        player._after_id = None
        player.controller = Mock(fps=30.0, frame_index=1, state=PlaybackState.PLAYING)
        player.controller.start.return_value = frame
        player.inference = Mock(session_id=7)
        player.inference.status = "AI Ready"
        player.inference.worker_status = {"yolo": {"state": "ready"}, "cnn": {"state": "ready"}}
        player.display_buffer_ms = 1200
        player._clear_frame = Mock()
        player._display_frame = Mock()
        player._refresh_controls = Mock()
        player._schedule_next_frame = Mock()
        player.status_var = Mock()
        player.ai_readiness_var = Mock()
        player.full_analysis_var = Mock()
        player.full_analysis_var.get.return_value = False
        player.analysis_progress = Mock()

        with patch("src.traffic_sign_demo.desktop_ui.filedialog.askopenfilename", return_value="demo.mp4"):
            player.open_video()

        player.controller.start.assert_called_once_with(Path("demo.mp4"))
        snapshot = player._display_frame.call_args.args[0]
        self.assertEqual((snapshot.session_id, snapshot.frame_id, snapshot.timestamp_ms), (7, 0, 0))
        player.inference.submit.assert_called_once_with(frame, 0, 0, copy_frame=False)
        player._schedule_next_frame.assert_called_once_with()

    def test_open_video_rechecks_readiness_after_the_file_dialog(self) -> None:
        player = object.__new__(DesktopVideoPlayer)
        player.controller = Mock()
        player.inference = Mock(status="AI Ready")
        player.ai_readiness_var = Mock()
        player._refresh_controls = Mock()
        player.inference.worker_status = {"yolo": {"state": "ready"}, "cnn": {"state": "starting"}}

        def disconnect(**_):
            player.inference.worker_status["yolo"].update(state="error", error="Disconnected")
            return "demo.mp4"

        with patch("src.traffic_sign_demo.desktop_ui.filedialog.askopenfilename", side_effect=disconnect) as choose:
            player.open_video()
            choose.assert_not_called()
            player.inference.worker_status["cnn"]["state"] = "ready"
            player.open_video()
            choose.assert_called_once()
        player.controller.start.assert_not_called()

    def test_format_time_rounds_to_nearest_second(self) -> None:
        self.assertEqual(DesktopVideoPlayer._format_time(12.4), "00:12")
        self.assertEqual(DesktopVideoPlayer._format_time(40.625), "00:41")
        self.assertEqual(DesktopVideoPlayer._format_time(59.6), "01:00")

    def test_exact_seek_accepts_frame_number_and_millisecond_timestamp(self) -> None:
        for position in ("1358", "00:45.267"):
            with self.subTest(position=position):
                self.assertEqual(DesktopVideoPlayer._parse_seek_position(position, 30), 1358)
        for position in ("00:60", "00:nan", "45.267"):
            with self.subTest(position=position), self.assertRaises(ValueError):
                DesktopVideoPlayer._parse_seek_position(position, 30)

    def test_history_review_seeks_stored_frame_without_submitting_inference(self) -> None:
        entry = RecognitionHistoryEntry(
            1, "session", 7, 13, "Nhường đường", 0, "traffic_sign",
            0.9, 0.95, 10, 12, 11, 333.0, 400.0, 366.0,
            (12.0, 15.0, 42.0, 45.0),
        )
        player = object.__new__(DesktopVideoPlayer)
        player._history_entries = (entry,)
        from concurrent.futures import Future
        from threading import Event

        player.controller = Mock()
        decoder = Mock()
        frame = np.zeros((60, 80, 3), dtype=np.uint8)
        job = Future()
        job.set_result((decoder, frame))
        player._history_seek = entry, job, Event()
        player.history_overlay_button = Mock()
        player.history_status_var = Mock()
        player._render_history_frame = Mock()
        player._set_status = Mock()
        player.inference = Mock()

        player._poll_history_seek()

        player.controller.adopt_history_position.assert_called_once_with(decoder)
        player._render_history_frame.assert_called_once_with(frame, 11, 366.0, entry)
        player.inference.submit.assert_not_called()

    def test_cancelled_history_decode_releases_reader_without_presenting_frame(self) -> None:
        from concurrent.futures import Future
        from threading import Event

        player = object.__new__(DesktopVideoPlayer)
        decoder = Mock()
        job = Future()
        job.set_result((decoder, np.zeros((2, 2, 3))))
        player._history_seek = Mock(), job, Event()
        player._history_seek_next = None
        player._render_history_frame = Mock()

        player._cancel_history_seek()
        player._poll_history_seek()

        self.assertIsNone(player._history_seek)
        decoder.close.assert_called_once_with()
        player._render_history_frame.assert_not_called()

    def test_inference_result_persists_all_signs_before_temporal_confirmation(self) -> None:
        with TemporaryDirectory() as folder:
            video = Path(folder) / "road.mp4"
            video.write_bytes(b"video")
            store = RecognitionHistoryStore(Path(folder) / "history")
            session = store.start_session(video)
            player = object.__new__(DesktopVideoPlayer)
            player._history_session_id = session.session_id
            player._history_reviewing = False
            player._history_tracker = RecognitionHistoryTracker()
            player._history_store = store
            player._history_record_keys = set()
            player._history_recorded_frame_ids = set()
            player._history_list_session_id = None
            player.history_status_var = Mock()
            image = np.zeros((80, 180, 3), dtype=np.uint8)
            image[15:50, 15:50] = 255
            image[15:50, 110:145] = 255
            frame = DisplayFrame(4, 20, 666.0, 180, 80, image)
            detections = tuple(
                ClassifiedDetection(
                    bbox=box,
                    yolo_class_id=0,
                    yolo_class_name="traffic_sign",
                    yolo_confidence=.9,
                    cnn_class_id=13,
                    cnn_class_name="yield",
                    cnn_score=.8,
                )
                for box in ((15, 15, 50, 50), (110, 15, 145, 50))
            )
            result = InferenceResult(4, 20, 666.0, 1.0, 2.0, 10.0, detections)

            player._record_history_result(result, frame)
            player._record_history_result(result, frame)

            records = store.list_entries(session.session_id)
            self.assertEqual(len(records), 2)
            self.assertEqual({record.class_id for record in records}, {13})
            self.assertEqual({record.representative_frame_index for record in records}, {20})
            self.assertTrue(all(record.thumbnail.startswith(b"\x89PNG") for record in records))

    def test_history_sessions_and_entries_reload_from_persistent_store(self) -> None:
        with TemporaryDirectory() as folder:
            root = Path(folder)
            video = root / "road.mp4"
            video.write_bytes(b"video")
            store = RecognitionHistoryStore(root / "history")
            session = store.start_session(video)
            detection = ClassifiedDetection(
                bbox=(12.0, 15.0, 42.0, 45.0),
                yolo_class_id=0,
                yolo_class_name="traffic_sign",
                yolo_confidence=.9,
                cnn_class_id=13,
                cnn_class_name="yield",
                cnn_score=.95,
            )
            store.record_detection(session.session_id, detection, 11, 366.0, 5, 0)

            player = object.__new__(DesktopVideoPlayer)
            player._history_store = RecognitionHistoryStore(root / "history")
            player._history_session_id = None
            player._history_photos = {}
            player._history_list_session_id = None
            player.history_session_picker = Mock()
            player.history_tree = Mock()
            player.history_tree.get_children.return_value = ()
            player.history_overlay_button = Mock()
            player.history_status_var = Mock()
            player._history_selected_index = None
            player._refresh_controls = Mock()

            player._refresh_history_sessions()

            self.assertEqual(player._history_sessions[0].session_id, session.session_id)
            self.assertEqual(len(player._history_entries), 1)
            self.assertEqual(player._history_entries[0].representative_frame_index, 11)
            player.history_session_picker.current.assert_called_once_with(0)
            player.history_tree.insert.assert_called_once()

    def test_resize_for_display_downscales_once_without_mutating_source(self) -> None:
        frame = np.zeros((2160, 3840, 3), dtype=np.uint8)
        original_shape = frame.shape

        resized = DesktopVideoPlayer._resize_for_display(frame)

        self.assertEqual(resized.shape, (540, 960, 3))
        self.assertEqual(frame.shape, original_shape)

    def test_resize_for_display_does_not_upscale_small_frames(self) -> None:
        frame = np.zeros((480, 640, 3), dtype=np.uint8)

        resized = DesktopVideoPlayer._resize_for_display(frame)

        self.assertIs(resized, frame)

    def test_schedule_next_frame_does_not_create_duplicate_callbacks(self) -> None:
        player = object.__new__(DesktopVideoPlayer)
        player._after_id = None
        player._next_frame_time = 0.0
        player._source_eof = False
        player._waiting_for_workers = False
        player._frame_buffer = deque()
        player.root = Mock()
        player.root.after.return_value = "after#1"
        player.controller = Mock()
        player.controller.state = PlaybackState.PLAYING

        player._schedule_next_frame()
        player._schedule_next_frame()

        player.root.after.assert_called_once()
        self.assertEqual(player._after_id, "after#1")

    def test_model_startup_releases_playback_automatically(self) -> None:
        player = object.__new__(DesktopVideoPlayer)
        frame = np.zeros((4, 4, 3), dtype=np.uint8)
        player._workers_finished_loading = Mock(side_effect=[False, False, True])
        player._refresh_ai_readiness = Mock()
        player.controller = Mock(state=PlaybackState.PLAYING, fps=30.0)
        player.inference = Mock(session_id=7)
        player.inference.status = "AI Ready"
        player.inference.poll_result.return_value = None
        player._displayed_frame_id = 0
        player._display_frame = Mock()
        player._start_clock = Mock()
        player._present_vehicle = Mock()
        player.vehicle_simulation = Mock()
        player._schedule_next_frame = Mock()
        player._schedule_ai_poll = Mock()
        player._update_ai_metrics = Mock()
        player._log_debug_metrics = Mock()
        player._refresh_controls = Mock()
        player.status_var = Mock()
        player._reported_ai_error = False

        player._simulation_publisher = Mock(failures=0, dropped=0)
        player.simulation_status_var = Mock()
        with patch("src.traffic_sign_demo.desktop_ui.time.perf_counter", return_value=10.0):
            player._queue_frame(frame, 0, display_immediately=True)
        player.inference.submit.assert_not_called()
        player._poll_ai_results()
        player._schedule_next_frame.assert_not_called()
        with patch("src.traffic_sign_demo.desktop_ui.time.perf_counter", return_value=90.0):
            player._poll_ai_results()
        player.inference.submit.assert_called_once_with(frame, 0, 0, copy_frame=False)
        player._present_vehicle.assert_called_once()
        self.assertEqual(player._last_ai_submit_at, 90.0)
        self.assertIsNone(player._pending_immediate_frame)
        player._schedule_next_frame.assert_called_once_with()
        player._start_clock.assert_called_once_with()
        self.assertFalse(player._waiting_for_workers)

    def test_ai_frame_submission_is_throttled_to_the_configured_interval(self) -> None:
        player = object.__new__(DesktopVideoPlayer)
        player.ai_frame_interval_ms = 500
        player._last_ai_submit_at = None

        self.assertTrue(player._should_submit_ai_frame(10.0))
        self.assertFalse(player._should_submit_ai_frame(10.25))
        self.assertTrue(player._should_submit_ai_frame(10.5))


if __name__ == "__main__":
    unittest.main()
