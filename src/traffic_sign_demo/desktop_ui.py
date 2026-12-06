from __future__ import annotations

from collections import Counter, deque
from concurrent.futures import CancelledError, Future, ThreadPoolExecutor
from threading import Event
from dataclasses import replace
from datetime import datetime
from io import BytesIO
import logging
import math
import os
import time
import tkinter as tk
from pathlib import Path
import sqlite3
from tkinter import filedialog, messagebox, ttk

import cv2
import numpy as np
from PIL import Image, ImageTk

from ..vehicle_simulation.tk_renderer import SimulationPanel
from .alert_tracking import AlertTrack
from .full_analysis import FullAnalysis
from .inference_service import DEFAULT_DEMO_DETECTOR, InferenceService
from .playback_controller import PlaybackController, PlaybackEvent, PlaybackEventType, PlaybackState, PlaybackStateError
from .recognition_history import (
    RecognitionHistoryEntry,
    RecognitionHistorySession,
    RecognitionHistoryStore,
    RecognitionHistoryTracker,
    recognition_overlay,
    video_fingerprint,
)
from .simulation_events import JsonlSimulationPublisher, SimulationEvent, SimulationSession
from .vision import (
    ClassifiedDetection,
    DisplayFrame,
    InferenceResult,
    clip_bbox,
    draw_overlay,
    overlay_rejection_reason,
)
from .video_reader import VideoReaderError
from .sign_tracking import SignTracker
from .tracked_voice_alerts import TrackedVoiceAlerts
from .vietnamese_labels import VIETNAMESE_CLASSES

logger = logging.getLogger(__name__)
SIGN_IMAGE_DIRECTORY = Path(__file__).resolve().parents[2] / "assets" / "traffic_signs"


class FrameDisplayError(Exception):
    """Raised when a decoded frame cannot be displayed."""


class DesktopVideoPlayer:
    MAX_DISPLAY_SIZE = (960, 540)
    REALTIME_DISPLAY_SIZE = (480, 270)
    SIMULATION_SIGN_IMAGE_SIZE = (80, 80)
    DEBUG_METRIC_INTERVAL_SECONDS = 5.0
    vehicle_simulation: SimulationPanel | None = None
    _full: FullAnalysis | None = None
    _full_mode = False
    _compact_video = False
    _realtime_enabled = False
    _realtime = False
    _history_reviewing = False
    UI_COLORS = {
        "window": "#F3F6FA",
        "surface": "#FFFFFF",
        "video": "#111827",
        "text": "#1F2937",
        "muted": "#64748B",
        "border": "#D8E1EC",
        "navy": "#17324D",
        "blue": "#2563EB",
        "blue_active": "#1D4ED8",
        "disabled": "#D6DEE8",
    }
    UI_FONT = "Segoe UI"

    def __init__(
        self,
        root: tk.Tk,
        controller: PlaybackController | None = None,
        image_size: int = 640,
        confidence: float = 0.25,
        max_overlay_age_ms: int = 2000,
        display_buffer_ms: int = 1800,
        ai_frame_interval_ms: int = 0,
        debug_seek: bool = False,
        detector: str = DEFAULT_DEMO_DETECTOR,
        alert_observations: int = 2,
        simulation_export_directory: Path | None = None,
        history_directory: Path | None = None,
        parent: tk.Misc | None = None,
        inference: InferenceService | None = None,
    ) -> None:
        if not 0 <= max_overlay_age_ms <= 2000:
            raise ValueError("Maximum overlay age must be between 0 and 2000 ms.")
        if not 0 <= display_buffer_ms <= 2000:
            raise ValueError("Display buffer must be between 0 and 2000 ms.")
        if not 0 <= ai_frame_interval_ms <= 5000:
            raise ValueError("AI frame interval must be between 0 and 5000 ms.")
        if display_buffer_ms > max_overlay_age_ms:
            raise ValueError("Display buffer cannot exceed the maximum overlay age.")
        self.root = root
        self._realtime_enabled = True
        self._rt_pending: DisplayFrame | None = None
        self._rt_decoded: DisplayFrame | None = None
        self._rt_latest: InferenceResult | None = None
        self._rt_counts: Counter[str] = Counter()
        self._rt_render_ms = 0.0
        self._rt_position_update_at = 0.0
        self._rt_metrics_update_at = 0.0
        self._rt_preview: tuple[np.ndarray, Image.Image] | None = None
        self._history_executor: ThreadPoolExecutor | None = None
        self._history_write: tuple[str, int, Future[int]] | None = None
        self._rt_media_ms: float | None = None
        self._rt_wall: float | None = None
        self._rt_last_pts: float | None = None
        self.controller = controller or PlaybackController()
        self.max_overlay_age_ms = max_overlay_age_ms
        self.display_buffer_ms = display_buffer_ms
        self.ai_frame_interval_ms = ai_frame_interval_ms
        self._last_ai_submit_at: float | None = None
        self._after_id: str | None = None
        self._next_frame_time = 0.0
        self._frame_interval = 0.0
        self._clock_started: float | None = None
        self._clock_frame = 0
        self._waiting_for_workers = False
        self._tracker = SignTracker()
        directory = simulation_export_directory or (
            Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "TrafficSignDemo" / "simulation-events"
        )
        self._simulation_publisher = JsonlSimulationPublisher(directory)
        self._analysis_directory = directory.parent / "video-analysis"
        self._history_store = RecognitionHistoryStore(history_directory)
        self._history_tracker = RecognitionHistoryTracker()
        self._history_session_id: str | None = None
        self._history_sessions: tuple[RecognitionHistorySession, ...] = ()
        self._history_entries: tuple[RecognitionHistoryEntry, ...] = ()
        self._history_frames: dict[int, DisplayFrame] = {}
        self._history_reviewing = False
        self._history_overlay = False
        self._history_seek_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="history-seek")
        self._history_seek: tuple[RecognitionHistoryEntry, Future[tuple[PlaybackController, np.ndarray] | None], Event] | None = None
        self._history_seek_next: tuple[RecognitionHistoryEntry, str | None] | None = None
        self._history_seek_after: str | None = None
        self._history_seek_revision = 0
        self._history_review_snapshot: DisplayFrame | None = None
        self._history_selected_index: int | None = None
        self._history_recorded_frame_ids: set[int] = set()
        self._simulation = SimulationSession(self._simulation_publisher)
        self._alerts = TrackedVoiceAlerts(
            min_observations=alert_observations,
            on_confirmation=self._observe_simulation_event,
            on_observation=self._show_detection_status,
        )
        self._pause_rewind = False
        self._photo: ImageTk.PhotoImage | None = None
        self._presented_image: Image.Image | None = None
        self._simulation_image_directory = SIGN_IMAGE_DIRECTORY
        self._simulation_image_cache: dict[int | tuple[int, int], ImageTk.PhotoImage | None] = {}
        self._active_simulation_image: ImageTk.PhotoImage | None = None
        self._updating_seekbar = False
        self._seeking_drag = False
        self._ai_poll_after_id: str | None = None
        self._frame_buffer: deque[DisplayFrame] = deque()
        self._buffered_results: dict[int, InferenceResult] = {}
        self._pending_immediate_frame: tuple[np.ndarray, DisplayFrame] | None = None
        self._buffer_delay_frames = 0
        self._source_eof = False
        self._displayed_frame_id: int | None = None
        self._displayed_session_id: int | None = None
        self._displayed_timestamp_ms: float | None = None
        self._current_display_frame: np.ndarray | None = None
        self._current_source_size: tuple[int, int] | None = None
        self._display_times: deque[float] = deque(maxlen=120)
        self._overlay_status: str | None = None
        self._last_analysis_status: str | None = None
        self._last_overlay_latency_ms: float | None = None
        self._overlay_drop_log_times: dict[str, float] = {}
        self._overlay_rejection_counts: dict[str, int] = {}
        self._last_debug_metrics_at = 0.0
        self._reported_ai_error = False
        # Keep frame conversion and AI preprocessing from competing with the CPU workers.
        cv2.setNumThreads(1)
        self._owns_inference = inference is None
        self._disposed = False
        self.inference = inference if inference is not None else InferenceService(
            image_size=image_size, confidence=confidence, preload_workers=True,
            detector=detector,
        )
        self.controller.add_event_listener(self._handle_playback_event)

        container = root if parent is None else parent
        if parent is None:
            root.title("Traffic Sign Video Demo 1.1")
            root.geometry("1320x720")
            root.minsize(960, 620)
            root.protocol("WM_DELETE_WINDOW", self.close)
            root.configure(background=self.UI_COLORS["window"])
        self._configure_styles(root)

        container.columnconfigure(0, weight=1)
        container.rowconfigure(0, weight=1)
        content = ttk.Frame(container, style="App.TFrame", padding=16 if parent is None else 8)
        content.grid(row=0, column=0, sticky="nsew")
        self.content_frame = content
        content.columnconfigure(0, weight=7 if parent is None else 8, uniform="main-content")
        content.columnconfigure(1, weight=3, uniform="main-content")
        content.rowconfigure(0, weight=1)

        video_column = ttk.Frame(content, style="App.TFrame")
        video_column.grid(row=0, column=0, sticky="nsew", padx=(0, 14))
        self.video_column = video_column
        video_column.columnconfigure(0, weight=1)
        video_column.rowconfigure(0, weight=1)

        video_card = ttk.Frame(
            video_column, style="VideoCard.TFrame", padding=1
        )
        video_card.grid(row=0, column=0, sticky="nsew", pady=(0, 12))
        video_card.columnconfigure(0, weight=1)
        video_card.rowconfigure(0, weight=1)
        video_card.grid_propagate(False)
        self.video_card = video_card
        self.video_label = ttk.Label(
            video_card,
            anchor=tk.CENTER,
            text="Open an MP4 or AVI video",
            style="Video.TLabel",
            padding=8,
        )
        self.video_label.grid(row=0, column=0, sticky="nsew")
        video_card.bind("<Configure>", self._resize_video_view)

        sidebar = ttk.Frame(content, style="EventPanel.TFrame")
        sidebar.grid(row=0, column=1, sticky="nsew")
        sidebar.columnconfigure(0, weight=1)
        if parent is None:
            self.vehicle_simulation = SimulationPanel(sidebar)
            self.vehicle_simulation.grid(row=0, column=0, sticky="ew", pady=(0, 10))

        events_panel = ttk.Frame(sidebar, style="EventPanel.TFrame")
        if parent is None:
            events_panel.grid(row=1, column=0, sticky="ew")
        events_panel.columnconfigure(0, weight=1)
        self.events_panel = events_panel

        self._compact_video = parent is not None
        if not self._compact_video:
            self.events_heading = ttk.Label(
                events_panel,
                text="Simulation Events",
                style="EventHeader.TLabel",
            )
            self.events_heading.grid(row=0, column=0, sticky="ew")

            event_card = ttk.Frame(
                events_panel, style="EventCard.TFrame", padding=(14, 10)
            )
            event_card.grid(row=1, column=0, sticky="ew", pady=(10, 0))
            event_card.columnconfigure(0, weight=1)
            self.event_card = event_card

            self.simulation_var = tk.StringVar(value="No simulation event")
            self.simulation_sign_var = tk.StringVar(value="—")
            self.simulation_event_type_var = tk.StringVar(value="—")
            self.simulation_action_var = tk.StringVar(value="No event")
            self.detection_status_var = tk.StringVar(value="No traffic signs detected")

            # The standalone player already uses sidebar space for its vehicle panel.
            standalone = self.vehicle_simulation is not None
            self.detection_status_label = ttk.Label(
                video_column if standalone else event_card,
                textvariable=self.detection_status_var,
                style="Status.TLabel" if standalone else "EventAction.TLabel",
                wraplength=300, justify=tk.LEFT,
            )
            self.detection_status_label.grid(row=4 if standalone else 7, column=0, sticky="w", pady=(8, 0))
            self.raw_sign_panel = ttk.Frame(video_column if standalone else event_card,
                                            style="App.TFrame" if standalone else "EventContent.TFrame")
            self.raw_sign_panel.columnconfigure(1, weight=1)
            self.raw_sign_image = ttk.Label(self.raw_sign_panel, style="EventImage.TLabel")
            self.raw_sign_image.grid(row=0, column=0, sticky="nw", padx=(0, 4))
            self.raw_sign_picker = ttk.Combobox(self.raw_sign_panel, state="readonly", width=15)
            self.raw_sign_picker.grid(row=0, column=1, sticky="ew")
            self.raw_sign_picker.bind("<<ComboboxSelected>>", self._select_raw_sign)
            self._raw_detections: tuple[ClassifiedDetection, ...] = ()

            ttk.Label(
                event_card, text="Last Confirmed Sign", style="EventField.TLabel"
            ).grid(row=0, column=0, sticky="w")
            sign_row = ttk.Frame(event_card, style="EventContent.TFrame")
            sign_row.grid(row=1, column=0, sticky="ew", pady=(4, 8))
            sign_row.columnconfigure(1, weight=1)
            self.simulation_image_frame = ttk.Frame(
                sign_row,
                style="EventImage.TFrame",
                width=self.SIMULATION_SIGN_IMAGE_SIZE[0],
                height=self.SIMULATION_SIGN_IMAGE_SIZE[1],
            )
            self.simulation_image_frame.grid(
                row=0, column=0, sticky="nw", padx=(0, 12)
            )
            self.simulation_image_frame.grid_propagate(False)
            self.simulation_image_label = ttk.Label(
                self.simulation_image_frame,
                text="—",
                style="EventImage.TLabel",
                anchor=tk.CENTER,
            )
            self.simulation_image_label.grid(row=0, column=0, sticky="nsew")
            self.simulation_sign_label = ttk.Label(
                sign_row,
                textvariable=self.simulation_sign_var,
                style="EventSign.TLabel",
                wraplength=300,
                justify=tk.LEFT,
            )
            self.simulation_sign_label.grid(row=0, column=1, sticky="nw")

            ttk.Label(
                event_card, text="Event", style="EventField.TLabel"
            ).grid(row=2, column=0, sticky="w")
            self.simulation_event_type_label = ttk.Label(
                event_card,
                textvariable=self.simulation_event_type_var,
                style="EventType.TLabel",
                wraplength=300,
                justify=tk.LEFT,
            )
            self.simulation_event_type_label.grid(
                row=3, column=0, sticky="w", pady=(4, 8)
            )

            ttk.Separator(event_card, orient=tk.HORIZONTAL).grid(
                row=4, column=0, sticky="ew", pady=(0, 8)
            )
            ttk.Label(
                event_card, text="Confirmation", style="EventField.TLabel"
            ).grid(row=5, column=0, sticky="w")
            self.simulation_action_label = ttk.Label(
                event_card,
                textvariable=self.simulation_action_var,
                style="EventAction.TLabel",
                wraplength=300,
                justify=tk.LEFT,
            )
            self.simulation_action_label.grid(
                row=6, column=0, sticky="w", pady=(4, 0)
            )
            self.simulation_label = self.simulation_sign_label
            events_panel.bind("<Configure>", self._resize_simulation_text)

        self._history_list_session_id: str | None = None
        self._history_photos: dict[int, ImageTk.PhotoImage] = {}
        self._next_history_refresh = 0.0
        if self._compact_video:
            signs = ttk.Frame(sidebar, style="EventCard.TFrame", padding=10)
            signs.grid(row=0, column=0, sticky="ew")
            signs.columnconfigure(0, weight=1)
            ttk.Label(signs, text="Current Detections", style="EventSign.TLabel").grid(sticky="w")
            self.current_empty = ttk.Label(signs, text="No traffic signs detected", style="EventField.TLabel")
            self.current_empty.grid(row=1, column=0, sticky="w", pady=(6, 0))
            self.result_origin = tk.StringVar(value="")
            self.result_origin_label = ttk.Label(signs, textvariable=self.result_origin,
                                                style="EventField.TLabel", wraplength=190)
            self.result_origin_label.grid(row=3, column=0, sticky="w")
            self._current_sign_classes: tuple[int, ...] = ()
            self.current_signs = self._scrolling_sign_list(signs, 2, height=3)
            self.current_signs.master.grid_remove()

        history_panel = ttk.Frame(sidebar, style="EventCard.TFrame", padding=10)
        history_row = 2 if parent is None else 1
        sidebar.rowconfigure(history_row, weight=1)
        history_panel.grid(row=history_row, column=0, sticky="nsew", pady=(8, 0))
        history_panel.columnconfigure(0, weight=1)
        history_panel.rowconfigure(2, weight=1)
        self.history_panel = history_panel
        ttk.Label(history_panel, text="Recognition History", style="EventSign.TLabel").grid(sticky="w")
        self.history_session_picker = ttk.Combobox(history_panel, state="readonly", width=14)
        self.history_session_picker.grid(row=1, column=0, sticky="ew", pady=(6, 5))
        self.history_session_picker.bind("<<ComboboxSelected>>", self._select_history_session)
        self.history_tree = self._scrolling_sign_list(history_panel, 2, height=4)
        self.history_tree.bind("<<TreeviewSelect>>", self._select_history_entry)
        self.history_overlay_button = ttk.Button(
            history_panel, text="Detection Overlay", command=self._toggle_history_overlay,
            style="Secondary.TButton",
        )
        self.history_overlay_button.grid(row=3, column=0, sticky="ew", pady=(6, 0))
        self.history_status_var = tk.StringVar(value="No recognition history")
        ttk.Label(history_panel, textvariable=self.history_status_var,
                  style="EventField.TLabel", wraplength=180).grid(row=4, column=0, sticky="w", pady=(4, 0))

        self.ai_status_var = tk.StringVar(value=self.inference.status)
        self.worker_status_var = tk.StringVar(value="YOLO: not started | CNN: not started")

        seek_controls = ttk.Frame(video_column, style="App.TFrame")
        seek_controls.grid(row=1, column=0, sticky="ew", pady=(0, 8))

        self.seek_var = tk.DoubleVar(value=0)
        self.seek_bar = ttk.Scale(
            seek_controls,
            from_=0,
            to=0,
            orient=tk.HORIZONTAL,
            variable=self.seek_var,
            state=tk.DISABLED,
            style="Horizontal.TScale",
        )
        self.seek_bar.bind("<ButtonPress-1>", self._begin_seek_drag)
        self.seek_bar.bind("<ButtonRelease-1>", self._seek_from_bar)

        self.time_var = tk.StringVar(value="00:00.000 / --:--")
        ttk.Label(
            seek_controls,
            textvariable=self.time_var,
            width=0 if debug_seek else 20,
            anchor=tk.E,
            style="Time.TLabel",
        ).pack(
            side=tk.RIGHT, padx=(14, 0)
        )
        self.seek_text = tk.StringVar()
        self.seek_button = ttk.Button(
            seek_controls, text="Go", width=5, command=self._seek_from_entry,
            state=tk.DISABLED, style="Secondary.TButton",
        )
        self.seek_entry = ttk.Entry(
            seek_controls, textvariable=self.seek_text, width=12, state=tk.DISABLED
        )
        self.seek_entry.bind("<Return>", self._seek_from_entry)
        self.debug_seek = debug_seek
        if debug_seek:
            self.seek_button.pack(side=tk.RIGHT, padx=(4, 0))
            self.seek_entry.pack(side=tk.RIGHT, padx=(8, 0))
            ttk.Label(seek_controls, text="Frame or mm:ss.sss").pack(side=tk.RIGHT, padx=(8, 0))
        self.seek_bar.pack(side=tk.LEFT, fill=tk.X, expand=True)

        controls = ttk.Frame(video_column, style="App.TFrame")
        controls.grid(row=2, column=0, sticky="ew", pady=(0, 8))

        button_width = 11
        self.open_button = ttk.Button(
            controls,
            text="Open Video",
            command=self.open_video,
            state=tk.DISABLED,
            style="Primary.TButton",
            width=button_width,
        )
        self.open_button.pack(side=tk.LEFT, padx=(0, 8))

        self.pause_button = ttk.Button(
            controls, text="Pause", command=self.pause_video, state=tk.DISABLED,
            style="Secondary.TButton", width=button_width,
        )
        self.pause_button.pack(side=tk.LEFT, padx=(0, 8))

        self.resume_button = ttk.Button(
            controls, text="Resume", command=self.resume_video, state=tk.DISABLED,
            style="Secondary.TButton", width=button_width,
        )
        self.resume_button.pack(side=tk.LEFT, padx=(0, 8))

        self.replay_button = ttk.Button(
            controls, text="Replay", command=self.replay_video, state=tk.DISABLED,
            style="Secondary.TButton", width=button_width,
        )
        self.replay_button.pack(side=tk.LEFT, padx=(0, 8))

        self.stop_button = ttk.Button(
            controls, text="Stop", command=self.stop_video, state=tk.DISABLED,
            style="Secondary.TButton", width=button_width,
        )
        self.stop_button.pack(side=tk.LEFT)

        self.status_var = tk.StringVar(value="Ready")
        self.status_label = ttk.Label(
            video_column,
            textvariable=self.status_var,
            anchor=tk.W,
            style="Status.TLabel",
        )
        if debug_seek:
            self.status_label.grid(row=3, column=0, sticky="ew")
        self.ai_readiness_var = tk.StringVar(value="")
        ttk.Label(
            video_column, textvariable=self.ai_readiness_var, style="Status.TLabel", wraplength=540,
        ).grid(row=7, column=0, sticky="ew")
        self.full_analysis_var = tk.BooleanVar(value=False)
        self.mode_button = ttk.Checkbutton(video_column, text="Full Analysis", variable=self.full_analysis_var)
        self.mode_button.grid(row=5, column=0, sticky="w")
        self.analysis_progress = tk.StringVar(value="")
        self.analysis_progress_label = ttk.Label(
            video_column, textvariable=self.analysis_progress, style="Status.TLabel", wraplength=540,
        )
        self.analysis_progress_label.grid(row=4, column=0, sticky="w")
        self.analysis_progress_label.grid_remove()
        self._refresh_history_sessions()
        self._refresh_controls()
        self._schedule_ai_poll()

    @staticmethod
    def _scrolling_sign_list(parent: tk.Misc, row: int, height: int) -> ttk.Treeview:
        surface = ttk.Frame(parent, style="EventCard.TFrame")
        surface.grid(row=row, column=0, sticky="nsew")
        surface.columnconfigure(0, weight=1)
        surface.rowconfigure(0, weight=1)
        tree = ttk.Treeview(surface, show="tree", height=height, selectmode="browse",
                            style="History.Treeview")
        tree.column("#0", stretch=True, width=100, minwidth=75)
        tree.grid(row=0, column=0, sticky="nsew")
        scrollbar = ttk.Scrollbar(surface, orient=tk.VERTICAL, command=tree.yview)
        scrollbar.grid(row=0, column=1, sticky="ns")
        tree.configure(yscrollcommand=scrollbar.set)
        return tree

    @classmethod
    def _configure_styles(cls, root: tk.Tk) -> None:
        colors = cls.UI_COLORS
        style = ttk.Style(root)
        style.theme_use("clam")
        style.configure("TFrame", background=colors["window"])
        style.configure(
            "App.TFrame",
            background=colors["window"],
        )
        style.configure(
            "VideoCard.TFrame",
            background=colors["surface"],
            bordercolor=colors["border"],
            borderwidth=1,
            relief="solid",
        )
        style.configure(
            "Video.TLabel",
            background=colors["video"],
            foreground="#CBD5E1",
            font=(cls.UI_FONT, 12),
        )
        style.configure(
            "EventPanel.TFrame",
            background=colors["window"],
        )
        style.configure(
            "EventHeader.TLabel",
            background=colors["navy"],
            foreground=colors["surface"],
            font=(cls.UI_FONT, 13, "bold"),
            padding=(16, 13),
        )
        style.configure(
            "EventCard.TFrame",
            background=colors["surface"],
            bordercolor=colors["border"],
            borderwidth=1,
            relief="solid",
        )
        style.configure(
            "EventContent.TFrame",
            background=colors["surface"],
        )
        style.configure(
            "EventImage.TFrame",
            background=colors["window"],
            bordercolor=colors["border"],
            borderwidth=1,
            relief="solid",
        )
        style.configure(
            "EventImage.TLabel",
            background=colors["window"],
            foreground=colors["muted"],
            font=(cls.UI_FONT, 16, "bold"),
        )
        style.configure(
            "EventField.TLabel",
            background=colors["surface"],
            foreground=colors["muted"],
            font=(cls.UI_FONT, 9, "bold"),
        )
        style.configure(
            "EventSign.TLabel",
            background=colors["surface"],
            foreground=colors["text"],
            font=(cls.UI_FONT, 16, "bold"),
        )
        style.configure(
            "EventType.TLabel",
            background=colors["surface"],
            foreground=colors["text"],
            font=(cls.UI_FONT, 11, "bold"),
        )
        style.configure(
            "EventAction.TLabel",
            background=colors["surface"],
            foreground=colors["text"],
            font=(cls.UI_FONT, 12),
        )
        style.configure(
            "Time.TLabel",
            background=colors["window"],
            foreground=colors["text"],
            font=(cls.UI_FONT, 10, "bold"),
        )
        style.configure(
            "Status.TLabel",
            background=colors["window"],
            foreground=colors["muted"],
            font=(cls.UI_FONT, 10),
        )
        style.configure(
            "History.Treeview",
            background=colors["surface"],
            fieldbackground=colors["surface"],
            foreground=colors["text"],
            rowheight=26,
            font=(cls.UI_FONT, 9),
            bordercolor=colors["border"],
            borderwidth=1,
        )
        style.map(
            "History.Treeview",
            background=[("selected", colors["blue"])],
            foreground=[("selected", colors["surface"])],
        )
        style.configure(
            "Horizontal.TScale",
            background=colors["window"],
            troughcolor="#DCE4EF",
            sliderthickness=14,
            borderwidth=0,
        )
        style.configure(
            "Primary.TButton",
            background=colors["blue"],
            foreground=colors["surface"],
            borderwidth=0,
            padding=(12, 9),
            font=(cls.UI_FONT, 10, "bold"),
        )
        style.map(
            "Primary.TButton",
            background=[
                ("disabled", colors["disabled"]),
                ("active", colors["blue_active"]),
            ],
            foreground=[
                ("disabled", colors["muted"]),
                ("active", colors["surface"]),
            ],
        )
        style.configure(
            "Secondary.TButton",
            background=colors["surface"],
            foreground=colors["text"],
            bordercolor=colors["border"],
            borderwidth=1,
            padding=(12, 9),
            font=(cls.UI_FONT, 10, "bold"),
        )
        style.map(
            "Secondary.TButton",
            background=[
                ("disabled", "#EDF1F6"),
                ("active", "#E8EEF6"),
            ],
            foreground=[
                ("disabled", colors["muted"]),
                ("active", colors["text"]),
            ],
        )

    def _resize_simulation_text(self, event: tk.Event[tk.Misc]) -> None:
        self.simulation_sign_label.configure(
            wraplength=max(120, event.width - 128)
        )
        wraplength = max(160, event.width - 52)
        self.simulation_event_type_label.configure(wraplength=wraplength)
        self.simulation_action_label.configure(wraplength=wraplength)
        self.detection_status_label.configure(wraplength=wraplength)

    def _refresh_history_sessions(self) -> None:
        try:
            self._history_sessions = self._history_store.list_sessions()
        except (OSError, sqlite3.Error):
            logger.exception("Could not load recognition history.")
            self.history_status_var.set("Could not load recognition history")
            return
        labels = [
            f"{Path(session.video_name).stem[:22]} · "
            f"{datetime.fromisoformat(session.created_at).astimezone():%d/%m %H:%M}"
            for session in self._history_sessions
        ]
        self.history_session_picker.configure(values=labels)
        if self._history_session_id:
            selected = next(
                (index for index, item in enumerate(self._history_sessions)
                 if item.session_id == self._history_session_id),
                None,
            )
        else:
            selected = 0 if self._history_sessions else None
        if selected is None:
            self.history_session_picker.set("")
            self._history_entries = ()
            self._history_list_session_id = None
            self.history_tree.delete(*self.history_tree.get_children())
            if not self._history_sessions:
                self.history_status_var.set("No recognition history")
            return
        self.history_session_picker.current(selected)
        self._show_history_entries(self._history_sessions[selected].session_id)

    def _select_history_session(self, _event: tk.Event | None = None) -> None:
        index = self.history_session_picker.current()
        if 0 <= index < len(self._history_sessions):
            self._cancel_history_seek()
            self._show_history_entries(self._history_sessions[index].session_id)

    def _show_history_entries(self, session_id: str) -> None:
        try:
            entries = self._history_store.list_entries(session_id)
        except (OSError, sqlite3.Error):
            logger.exception("Could not read recognition entries for %s.", session_id)
            self.history_status_var.set("Could not load recognition history")
            return
        same_session = session_id == self._history_list_session_id
        previous = self._history_entries if same_session else ()
        if not same_session:
            self.history_tree.delete(*self.history_tree.get_children())
            self._history_photos.clear()
            self._history_selected_index = None
            self._history_overlay = False
            self.history_overlay_button.configure(text="Detection Overlay")
        self._history_entries = entries
        self._history_list_session_id = session_id
        previous_by_id = {entry.entry_id: entry for entry in previous}
        reordered = tuple(entry.entry_id for entry in entries[:len(previous)]) != tuple(previous_by_id)
        selected = previous[self._history_selected_index].entry_id if (
            self._history_selected_index is not None and self._history_selected_index < len(previous)
        ) else None
        for position, entry in enumerate(entries):
            prior = previous_by_id.get(entry.entry_id)
            iid = str(entry.entry_id)
            if entry.entry_id == selected:
                self._history_selected_index = position
            if reordered and prior is not None and self.history_tree.index(iid) != position:
                self.history_tree.move(iid, "", position)
            if prior is not None and prior.timestamp_ms == entry.timestamp_ms and prior.thumbnail == entry.thumbnail:
                continue
            seconds = int(entry.timestamp_ms / 1000)
            minutes, seconds = divmod(seconds, 60)
            timestamp = f"{minutes:02d}:{seconds:02d}.{int(entry.timestamp_ms % 1000 / 100)}"
            options = {"image": "", "text": f"{timestamp}  {entry.class_name_vi}"}
            self._history_photos.pop(entry.entry_id, None)
            if entry.thumbnail:
                try:
                    with Image.open(BytesIO(entry.thumbnail)) as thumbnail:
                        photo = ImageTk.PhotoImage(thumbnail, master=self.root)
                except (OSError, ValueError, tk.TclError):
                    logger.warning("Could not display a saved recognition thumbnail.")
                else:
                    self._history_photos[entry.entry_id] = photo
                    options["image"] = photo
            if prior is None:
                self.history_tree.insert("", position, iid=iid, **options)
            else:
                self.history_tree.item(iid, **options)
        self.history_status_var.set("" if self._history_entries else "No detections saved in this session")
        if not same_session:
            self._refresh_controls()

    def _start_history_session(self, path: Path) -> None:
        try:
            session = self._history_store.start_session(path)
        except (OSError, sqlite3.Error, ValueError) as exc:
            logger.exception("Could not create recognition history for %s.", path)
            self._history_session_id = None
            self.history_status_var.set("Could not save recognition history")
            messagebox.showerror(
                "Recognition History",
                f"Could not create recognition history:\n{exc}",
                parent=self.root,
            )
            return
        self._history_session_id = session.session_id
        self._history_reviewing = False
        self._history_recorded_frame_ids.clear()
        self._history_frames.clear()
        self._history_tracker.reset()
        self._refresh_history_sessions()

    def _select_history_entry(self, _event: tk.Event | None = None) -> None:
        selected = self.history_tree.selection()
        if not selected:
            return
        entry_id = int(selected[0])
        index = next(
            (i for i, entry in enumerate(self._history_entries) if entry.entry_id == entry_id),
            None,
        )
        if index is not None:
            self._review_history_entry(index)

    def _review_history_entry(self, index: int) -> None:
        if not 0 <= index < len(self._history_entries):
            return
        entry = self._history_entries[index]
        self._history_seek_revision += 1
        self._cancel_scheduled_frame()
        if self.controller.state is PlaybackState.PLAYING:
            self.controller.pause()
        self._alerts.suspend()
        self._finish_full_segment("history_review")
        self._full_mode = False
        self._history_reviewing = True
        self._history_session_id = None
        self._history_review_snapshot = None
        self._history_selected_index = None
        self._invalidate_ai("history review")
        self._clear_frame()
        self.video_label.configure(text="Loading saved frame...")
        self.history_status_var.set("Loading saved frame...")
        self._refresh_controls()
        self._queue_history_seek(entry)

    def _queue_history_seek(self, entry: RecognitionHistoryEntry, replacement: str | None = None) -> None:
        if self._history_seek is not None:
            self._history_seek[2].set()
            self._history_seek_next = (entry, replacement)
            return
        cancel = Event()
        job = self._history_seek_pool.submit(self._decode_history_frame, entry, replacement, cancel)
        self._history_seek = entry, job, cancel
        self._history_seek_after = self.root.after(15, self._poll_history_seek)

    def _decode_history_frame(
        self, entry: RecognitionHistoryEntry, replacement: str | None, cancel: Event,
    ) -> tuple[PlaybackController, np.ndarray] | None:
        session = self._history_store.get_session(entry.session_id)
        if session is None:
            raise VideoReaderError("Recognition history session is unavailable.")
        path = Path(replacement or session.video_path)
        if not path.is_file() or video_fingerprint(path, cancel=cancel) != session.fingerprint:
            if replacement is None:
                return None
            raise VideoReaderError("The selected file does not match this history session.")
        if cancel.is_set():
            raise CancelledError
        decoder = PlaybackController()
        try:
            decoder.start(path)
            decoder.pause()
            frame = decoder.seek_exact(entry.representative_frame_index, cancelled=cancel.is_set)
            if cancel.is_set():
                raise CancelledError
            if replacement is not None:
                self._history_store.relink_session(entry.session_id, path)
            return decoder, frame
        except BaseException:
            decoder.close()
            raise

    def _poll_history_seek(self) -> None:
        self._history_seek_after = None
        entry, job, cancel = self._history_seek
        if not job.done():
            self._history_seek_after = self.root.after(15, self._poll_history_seek)
            return
        self._history_seek = None
        if cancel.is_set():
            self._discard_history_seek(job)
            if self._history_seek_next is not None:
                next_entry, replacement = self._history_seek_next
                self._history_seek_next = None
                self._queue_history_seek(next_entry, replacement)
            return
        try:
            decoded = job.result()
        except (OSError, sqlite3.Error, PlaybackStateError, VideoReaderError) as exc:
            logger.exception("Could not open historical frame %s.", entry.representative_frame_index)
            self.history_status_var.set(str(exc))
            self._set_status("Historical frame unavailable.")
            return
        if decoded is None:
            revision = self._history_seek_revision
            selected = filedialog.askopenfilename(
                title="Locate the original video for this history session",
                filetypes=(("Supported videos", "*.mp4 *.avi"),),
            )
            if revision != self._history_seek_revision:
                return
            if selected:
                self._queue_history_seek(entry, selected)
            elif not selected:
                self.history_status_var.set("The original video is unavailable.")
                self._refresh_controls()
            return
        decoder, frame = decoded
        try:
            index = next((i for i, item in enumerate(self._history_entries) if item == entry), None)
            if index is None:
                return
            self.controller.adopt_history_position(decoder)
        finally:
            decoder.close()
        self._history_selected_index = index
        self._history_overlay = True
        self._render_history_frame(frame, entry.representative_frame_index, entry.timestamp_ms, entry)
        self.history_overlay_button.configure(text="Original View")
        self.history_status_var.set("")
        self._set_status(f"Reviewing saved recognition at frame {entry.representative_frame_index}.")

    @staticmethod
    def _discard_history_seek(job: Future[tuple[PlaybackController, np.ndarray] | None]) -> None:
        try:
            result = job.result()
        except (CancelledError, OSError, sqlite3.Error, PlaybackStateError, VideoReaderError):
            return
        if result is not None:
            result[0].close()

    def _cancel_history_seek(self) -> None:
        self._history_seek_revision = getattr(self, "_history_seek_revision", 0) + 1
        pending = getattr(self, "_history_seek", None)
        if pending is not None:
            pending[2].set()
            self._history_seek_next = None

    def _render_history_frame(
        self,
        frame: np.ndarray,
        frame_index: int,
        timestamp_ms: float,
        entry: RecognitionHistoryEntry | None,
    ) -> None:
        height, width = frame.shape[:2]
        snapshot = DisplayFrame(
            self.inference.session_id, frame_index, timestamp_ms,
            width, height, frame,
        )
        self._history_review_snapshot = snapshot
        if self._compact_video:
            self.result_origin.set("")
            self._show_current_signs((entry.class_id,) if entry is not None else ())
        self._displayed_session_id = snapshot.session_id
        self._displayed_frame_id = snapshot.frame_id
        self._displayed_timestamp_ms = snapshot.timestamp_ms
        self._current_display_frame = frame
        self._current_source_size = (width, height)
        self._presented_image = Image.fromarray(
            cv2.cvtColor(
                recognition_overlay(frame, entry)
                if entry is not None and self._history_overlay else frame,
                cv2.COLOR_BGR2RGB,
            )
        )
        self._resize_video_view()

    def _toggle_history_overlay(self) -> None:
        snapshot = self._history_review_snapshot
        if snapshot is None or self._history_selected_index is None:
            return
        self._history_overlay = not self._history_overlay
        entry = (
            self._history_entries[self._history_selected_index]
            if self._history_selected_index is not None
            and 0 <= self._history_selected_index < len(self._history_entries)
            else None
        )
        self.history_overlay_button.configure(
            text="Original View" if self._history_overlay else "Detection Overlay"
        )
        self._render_history_frame(
            snapshot.image, snapshot.frame_id, snapshot.timestamp_ms,
            entry,
        )

    def open_video(self) -> None:
        if not self._refresh_ai_readiness():
            return
        selected = filedialog.askopenfilename(
            title="Select a video",
            filetypes=(
                ("Supported videos", "*.mp4 *.avi"),
                ("MP4 video", "*.mp4"),
                ("AVI video", "*.avi"),
            ),
        )
        if not selected or not self._refresh_ai_readiness():
            return

        self._cancel_history_seek()
        logger.info("Loading video %s.", Path(selected).name)
        self._history_reviewing = False
        self._cancel_scheduled_frame()
        self._clear_frame()
        try:
            frame = self.controller.start(Path(selected))
        except VideoReaderError as exc:
            logger.error(
                "Video loading failed for %s (%s).",
                Path(selected).name,
                type(exc).__name__,
            )
            self._invalidate_ai("invalid video selection")
            self._set_status(str(exc))
            messagebox.showerror("Cannot open video", str(exc), parent=self.root)
            return

        self._begin_playback(frame, f"Playing: {Path(selected).name}")

    def pause_video(self, *, analyze_current_frame: bool = True) -> None:
        self._cancel_scheduled_frame()
        if self.controller.state is not PlaybackState.COMPLETED:
            self.controller.pause()
        if self.vehicle_simulation is not None:
            self.vehicle_simulation.live.pause()
            self.vehicle_simulation.refresh()
        self._alerts.suspend()
        if self._realtime:
            self._rt_wall = None
            self._set_status("Paused.")
            return
        if self._full_mode:
            self._set_status("Paused.")
            return
        if (
            self._displayed_frame_id is not None
            and self.controller.frame_count is not None
        ):
            try:
                self._pause_rewind = True
                try:
                    frame = self.controller.seek(self._displayed_frame_id)
                finally:
                    self._pause_rewind = False
            except (PlaybackStateError, VideoReaderError) as exc:
                logger.warning(
                    "Could not resubmit paused frame %s for AI inference: %s",
                    self._displayed_frame_id,
                    exc,
                )
                self._set_status(f"Paused. Could not analyze this frame: {exc}")
                return
            else:
                actual_index = self.controller.frame_index - 1
                self._source_eof = False
                self._set_overlay_buffer_depth()
                try:
                    self._queue_frame(
                        frame, actual_index, display_immediately=True, analyze=analyze_current_frame,
                    )
                except FrameDisplayError as exc:
                    self._set_status(str(exc))
                    messagebox.showerror(
                        "Display error", str(exc), parent=self.root
                    )
                    return
        self._set_status("Paused.")
        self._refresh_controls()

    def resume_video(self) -> None:
        if not self._refresh_ai_readiness():
            return
        self._cancel_history_seek()
        reviewing = self._history_reviewing
        self.controller.resume()
        if reviewing and self.controller.path is not None:
            self._start_history_session(self.controller.path)
            self._invalidate_ai("resume", preserve_alerts=True)
            self._simulation.begin(self.inference.session_id)
            self._full_mode = self.full_analysis_var.get()
            self._realtime = not self._full_mode
            self._frame_interval = 1.0 / self.controller.fps
            self._next_frame_time = time.perf_counter()
            if self._realtime:
                self._start_realtime_clock()
                self._set_status("Playing.")
                self._schedule_next_frame()
                return
            try:
                self._full = FullAnalysis(self._analysis_directory, self.controller.path.name,
                                          self.controller.frame_index)
            except OSError as exc:
                self._fail_full_analysis(exc)
                return
        if self._full_mode:
            self._set_status("Playing.")
            return
        if self._realtime:
            if self.vehicle_simulation is not None:
                self.vehicle_simulation.live.resume()
            self._start_realtime_clock()
            self._set_status("Playing.")
            self._schedule_next_frame()
            return
        snapshot = self._current_snapshot()
        if self.vehicle_simulation is not None:
            live = self.vehicle_simulation.live
            live.resume()
            if live.frame is None and snapshot is not None and self._workers_finished_loading():
                self._present_vehicle(snapshot)
            self.vehicle_simulation.refresh()
        self._invalidate_ai("resume", preserve_alerts=True)
        if snapshot is not None:
            self._display_frame(snapshot, count_for_fps=False)
        self._start_clock()
        self._waiting_for_workers = not self._workers_finished_loading()
        self._set_status(
            "Loading models. Playback will start automatically."
            if self._waiting_for_workers else "Playing."
        )
        self._refresh_controls()
        self._schedule_next_frame()

    def replay_video(self) -> None:
        if not self._refresh_ai_readiness():
            return
        self._cancel_history_seek()
        self._cancel_scheduled_frame()
        self._history_reviewing = False
        try:
            frame = self.controller.replay()
        except (PlaybackStateError, VideoReaderError) as exc:
            self._set_status(str(exc))
            messagebox.showerror("Cannot replay video", str(exc), parent=self.root)
            return

        self._begin_playback(frame, "Playing from the beginning.")

    def _seek_from_bar(self, _event: tk.Event[tk.Misc] | None = None) -> None:
        if self._updating_seekbar:
            return
        try:
            requested_index = int(round(self.seek_var.get()))
        except (tk.TclError, ValueError):
            self._seeking_drag = False
            return
        self._seek_to_frame(requested_index)

    def _seek_from_entry(self, _event: tk.Event[tk.Misc] | None = None) -> None:
        if self.seek_entry.instate(("disabled",)):
            return
        try:
            requested_index = self._parse_seek_position(self.seek_text.get(), self.controller.fps)
        except (ValueError, OverflowError):
            self._set_status("Enter a zero-based frame number or a time such as 00:45.267.")
            return
        self._seek_to_frame(requested_index)

    def _seek_to_frame(self, requested_index: int) -> None:
        if not self._refresh_ai_readiness():
            return
        self._cancel_history_seek()
        previous_state = self.controller.state
        if previous_state is PlaybackState.PLAYING:
            self._cancel_scheduled_frame()

        if self._history_reviewing:
            self._history_reviewing = False
            self._full_mode = self.full_analysis_var.get()
            self._realtime = not self._full_mode
            self._frame_interval = 1.0 / self.controller.fps
        try:
            frame = self.controller.seek(requested_index)
        except (PlaybackStateError, VideoReaderError) as exc:
            self._seeking_drag = False
            self._set_status(str(exc))
            messagebox.showerror("Cannot seek video", str(exc), parent=self.root)
            if self._full_mode:
                self.stop_video()
                return
            if previous_state is PlaybackState.PLAYING:
                self._next_frame_time = time.perf_counter() + self._frame_interval
                self._schedule_next_frame()
            return

        self._seeking_drag = False
        actual_index = self.controller.frame_index - 1
        self.seek_var.set(actual_index)
        self._source_eof = False
        if self._realtime:
            self._present_realtime(self._realtime_snapshot(frame, actual_index))
            self._start_realtime_clock()
            self._set_status("Playing." if self.controller.state is PlaybackState.PLAYING else "Paused.")
            self._schedule_next_frame()
            return
        if self._full_mode:
            self._clear_frame()
            self._start_full_segment(frame, actual_index)
            if self._full is not None:
                self._full.preview_while_paused = self.controller.state is PlaybackState.PAUSED
                self._set_status("Paused." if self._full.preview_while_paused else "Playing.")
            return
        self._set_overlay_buffer_depth()
        try:
            self._queue_frame(frame, actual_index, display_immediately=True)
        except FrameDisplayError as exc:
            self.controller.stop()
            self._set_status(str(exc))
            messagebox.showerror("Display error", str(exc), parent=self.root)
            return
        if self.controller.state is PlaybackState.PLAYING:
            self._start_clock()
            self._set_status(
                "Loading models. Playback will start automatically."
                if self._waiting_for_workers else "Playing from the selected position."
            )
            self._schedule_next_frame()
        else:
            if self.vehicle_simulation is not None:
                self.vehicle_simulation.live.pause()
                self.vehicle_simulation.refresh()
            self._set_status("Paused at the selected position.")
        if actual_index != requested_index:
            self._set_status(
                f"Decoder returned frame {actual_index} for requested frame {requested_index}."
            )
        self._refresh_controls()

    def stop_video(self) -> None:
        self._cancel_history_seek()
        self._cancel_scheduled_frame()
        self.controller.stop()
        self._history_reviewing = False
        self._history_review_snapshot = None
        self._history_selected_index = None
        self._clear_frame()
        self._set_status("Stopped. Ready to open a video.")

    def _cancel_ai_poll(self) -> None:
        if self._ai_poll_after_id is not None:
            self.root.after_cancel(self._ai_poll_after_id)
            self._ai_poll_after_id = None

    def suspend_mode(self) -> None:
        self._cancel_history_seek()
        if self.controller.state is PlaybackState.PLAYING or (
            self._source_eof and self._frame_buffer
        ):
            self.pause_video(analyze_current_frame=False)
        else:
            self._alerts.suspend()
        self._cancel_scheduled_frame()
        self._cancel_ai_poll()
        self._pending_immediate_frame = None
        self._waiting_for_workers = False
        if self._full is not None and self._full.submitted and self._full.result is None:
            pending = self.inference.poll_result()
            if pending is not None:
                try:
                    self._accept_full_result(pending)
                except (OSError, FrameDisplayError) as exc:
                    self._fail_full_analysis(exc)
            if self._full is not None and self._full.result is None:
                self._full.interrupted += 1
                self._full.submitted = False
                logger.info("Inference interrupted by tab switch for frame %s; retained for Resume.",
                            self._full.frame.frame_id)
        self.inference.invalidate("video tab hidden")
        if self._realtime:
            if self._rt_pending is not None:
                self._rt_counts["cancelled"] += 1
                self._rt_pending = None
            self._rt_latest = None
            self._show_realtime_detections()
        self._simulation.rebind(self.inference.session_id)

    def activate_mode(self) -> None:
        self._simulation.rebind(self.inference.session_id)
        self._refresh_controls()
        self._schedule_ai_poll()

    def dispose(self) -> None:
        if self._disposed:
            return
        self._disposed = True
        self._cancel_history_seek()
        if self._history_seek_after is not None:
            self.root.after_cancel(self._history_seek_after)
        if self._history_seek is not None:
            self._history_seek[1].add_done_callback(self._discard_history_seek)
        self._history_seek_pool.shutdown(wait=False, cancel_futures=True)
        self._cancel_scheduled_frame()
        self._cancel_ai_poll()
        self.controller.close()
        self._complete_history_write(wait=True)
        if self._history_executor is not None:
            self._history_executor.shutdown()
        if self._realtime:
            self._finish_realtime("close")
        self._finish_full_segment("close")
        self._simulation_publisher.close()
        self._alerts.close()
        if self._owns_inference:
            self.inference.close()

    def close(self) -> None:
        self.dispose()
        self._close_after_export(time.monotonic() + 2)

    def _close_after_export(self, deadline: float) -> None:
        if self._simulation_publisher.done.is_set():
            self.root.destroy()
        elif time.monotonic() >= deadline:
            logger.warning("Simulation export did not drain before closing.")
            self.root.destroy()
        else:
            self.root.after(25, self._close_after_export, deadline)

    def _schedule_next_frame(self) -> None:
        if self._full_mode:
            return
        is_playing = self.controller.state is PlaybackState.PLAYING
        draining = self._source_eof and bool(self._frame_buffer)
        if self._after_id is not None or self._waiting_for_workers or not (is_playing or draining):
            return
        delay = max(0.0, self._next_frame_time - time.perf_counter())
        delay_ms = max(0 if self._realtime else 1, round(delay * 1000))
        self._after_id = self.root.after(delay_ms, self._advance_frame)

    def _advance_frame(self) -> None:
        self._after_id = None
        if self._realtime:
            self._advance_realtime()
            return
        if self.controller.state is not PlaybackState.PLAYING:
            if self._source_eof:
                self._display_next_buffered_frame()
                self._schedule_display_deadline()
                self._schedule_next_frame()
            return

        try:
            frame = self.controller.read_next(self._clock_index())
        except VideoReaderError as exc:
            self.controller.stop()
            self._set_status(str(exc))
            messagebox.showerror("Video read error", str(exc), parent=self.root)
            return
        except PlaybackStateError:
            self.controller.stop()
            self._set_status("Playback stopped because the session state was invalid.")
            raise

        if frame is None:
            self._source_eof = True
            self._set_status("Displaying the final buffered frames.")
            self._refresh_controls()
            self._display_next_buffered_frame()
            self._schedule_display_deadline()
            self._schedule_next_frame()
            return

        frame_id = max(0, self.controller.frame_index - 1)
        try:
            self._queue_frame(frame, frame_id)
        except FrameDisplayError as exc:
            self.controller.stop()
            self._set_status(str(exc))
            messagebox.showerror("Display error", str(exc), parent=self.root)
            return
        self._next_frame_time = self._clock_started + (
            self.controller.frame_index - self._clock_frame
        ) * self._frame_interval
        self._display_next_buffered_frame()
        self._schedule_next_frame()

    def _start_clock(self) -> None:
        self._clock_started = time.perf_counter()
        self._clock_frame = self.controller.frame_index - 1
        self._next_frame_time = self._clock_started + self._frame_interval

    def _start_realtime_clock(self) -> None:
        self._rt_wall = time.perf_counter()
        timestamp = self._displayed_timestamp_ms
        if timestamp is None:
            timestamp = max(0, self.controller.frame_index - 1) * self._frame_interval * 1000
        self._rt_media_ms = timestamp
        self._next_frame_time = self._rt_wall

    def _realtime_snapshot(self, image: np.ndarray, frame_id: int) -> DisplayFrame:
        timestamp = self.controller.timestamp_ms
        nominal = frame_id / self.controller.fps * 1000
        if timestamp is None or (frame_id > 0 and timestamp <= 0) or (
            self._rt_last_pts is not None and timestamp <= self._rt_last_pts
        ):
            self._rt_counts["timestamp_fallback"] += 1
            timestamp = nominal if self._rt_last_pts is None else max(
                nominal, self._rt_last_pts + 1000 / self.controller.fps
            )
        self._rt_last_pts = timestamp
        self._rt_counts["decoded"] += 1
        height, width = image.shape[:2]
        return DisplayFrame(self.inference.session_id, frame_id, timestamp, width, height, image)

    def _advance_realtime(self) -> None:
        if self.controller.state is not PlaybackState.PLAYING:
            return
        try:
            if self._rt_decoded is None:
                ready, image = self.controller.poll_sequential_frame(self._realtime_preparation())
                if ready and image is None:
                    self._source_eof = True
                    self._set_status("Video playback completed.")
                    self._update_position()
                    if self._rt_pending is None:
                        self._finish_realtime("eof")
                    return
                if ready:
                    self._rt_counts["decode_ms"] += self.controller.decode_elapsed_ms
                    self._rt_decoded = self._realtime_snapshot(image, self.controller.frame_index - 1)
                    self._rt_preview = self.controller.prepared_frame
                    # Decode the following frame while this one waits for its PTS.
                    self.controller.prefetch_sequential_frame(self._realtime_preparation())
            now = time.perf_counter()
            self._next_frame_time = now + 0.002
            if self._rt_decoded is not None:
                deadline = self._rt_wall + (self._rt_decoded.timestamp_ms - self._rt_media_ms) / 1000
                if deadline <= now:
                    frame, self._rt_decoded = self._rt_decoded, None
                    last_frame = frame.frame_id == (self.controller.frame_count or 0) - 1
                    displayed_at = self._displayed_timestamp_ms or 0.0
                    if (not last_frame and self.controller.prefetched_ready
                            and now - deadline > 3 * self._frame_interval
                            and frame.timestamp_ms - displayed_at < 100):
                        # Drop an overdue presentation only when its successor is already decoded.
                        self._rt_counts["viewport_skipped"] += 1
                        self._sample_realtime(frame)
                    else:
                        self._present_realtime(frame)
                    # Adopt the prefetched frame on the next Tk turn. Only wait
                    # when it is still decoding or its presentation time is ahead.
                    self._next_frame_time = now
                    self._rt_preview = None
                else:
                    self._next_frame_time = deadline
        except (FrameDisplayError, VideoReaderError, cv2.error) as exc:
            logger.exception("Real-time playback failed.")
            self.controller.stop()
            self._set_status(str(exc))
            messagebox.showerror("Video playback error", str(exc), parent=self.root)
            return
        self._schedule_next_frame()

    def _realtime_preparation(self):
        max_width, max_height = self.REALTIME_DISPLAY_SIZE
        viewport_width = self.video_card.winfo_width() - 18
        viewport_height = self.video_card.winfo_height() - 18
        if viewport_width > 0 and viewport_height > 0:
            max_width = min(viewport_width, max_width)
            max_height = min(viewport_height, max_height)

        def prepare(image):
            small = self._resize_for_display(image, (max_width, max_height))
            return small, Image.fromarray(cv2.cvtColor(small, cv2.COLOR_BGR2RGB))

        return prepare

    def _present_realtime(self, frame: DisplayFrame) -> None:
        self._sample_realtime(frame)
        started = time.perf_counter()
        small, preview = self._rt_preview or self._realtime_preparation()(frame.image)
        snapshot = replace(frame, session_id=self.inference.session_id,
                           image=small)
        self._display_frame(snapshot, preview=preview)
        self._rt_counts["displayed"] += 1
        self._rt_render_ms += (time.perf_counter() - started) * 1000
        self._show_realtime_detections()

    def _sample_realtime(self, frame: DisplayFrame) -> None:
        if self._rt_pending is None and self._workers_finished_loading() and self.inference.submit(
            frame.image, frame.frame_id, frame.timestamp_ms, copy_frame=False, replace_pending=False,
        ):
            self._rt_pending = replace(frame, session_id=self.inference.session_id)
            self._rt_counts["submitted"] += 1
        else:
            self._rt_counts["not_sampled"] += 1

    def _handle_realtime_result(self, result: InferenceResult) -> None:
        frame = self._rt_pending
        if frame is None or overlay_rejection_reason(
            result, frame.session_id, frame.frame_id, frame.timestamp_ms,
            result.completed_monotonic, math.inf,
        ):
            self._log_overlay_drop(result, "does not match the sampled frame")
            return
        self._rt_pending = None
        self._rt_latest = result
        self._rt_counts["analyzed"] += 1
        latency = (time.perf_counter() - result.submitted_monotonic) * 1000
        logger.debug("Real-time analysis frame=%d timestamp_ms=%.3f latency_ms=%.1f stages_ms=%s",
                     result.frame_id, result.timestamp_ms, latency, result.stage_ms)
        evidence_frame = replace(frame, image=self._resize_for_display(frame.image))
        self._record_history_result(result, evidence_frame)
        if self.controller.state is PlaybackState.PLAYING:
            self._alerts.observe(evidence_frame, result.detections)
        if (frame.frame_id, frame.session_id) == (self._displayed_frame_id, self._displayed_session_id):
            snapshot = self._current_snapshot()
            if snapshot is not None:
                self._display_frame(snapshot, result.detections, count_for_fps=False)
            self._rt_counts["current_frame_results"] += 1
        else:
            self._rt_counts["earlier_frame_results"] += 1
        if not self._compact_video:
            self._show_raw_signs(frame, result.detections)
        self._show_realtime_detections()
        if self._source_eof:
            self._finish_realtime("eof")

    def _show_realtime_detections(self) -> None:
        latest = self._rt_latest
        if self._compact_video:
            self._show_current_signs(tuple(d.cnn_class_id for d in latest.detections) if latest else ())
            text = ""
            if latest is not None and (latest.frame_id, latest.session_id) != (
                self._displayed_frame_id, self._displayed_session_id
            ):
                text = f"Earlier analyzed frame ({latest.timestamp_ms / 1000:.2f} s)"
            if self.result_origin.get() != text:
                self.result_origin.set(text)

    def _finish_realtime(self, reason: str) -> None:
        if reason == "eof":
            self._complete_history_write(wait=True)
            if self._history_session_id and self._history_list_session_id == self._history_session_id:
                self._show_history_entries(self._history_session_id)
        if self._rt_counts:
            counts = self._rt_counts.copy()
            counts["cancelled"] += self._rt_pending is not None
            counts["decoded_not_displayed"] = counts["decoded"] - counts["displayed"]
            counts["render_ms"] = round(self._rt_render_ms, 1)
            logger.info("Real-time playback %s: %s", reason, dict(counts))
            self._rt_counts.clear()
            self._rt_render_ms = 0.0
        if reason == "eof":
            self._alerts.complete()
            self._simulation.finish()

    def _clock_index(self, display_delay_ms: int = 0) -> int:
        elapsed = time.perf_counter() - self._clock_started - display_delay_ms / 1000
        return self._clock_frame + math.floor(elapsed / self._frame_interval)

    def _schedule_display_deadline(self) -> None:
        if self._frame_buffer:
            self._next_frame_time = (
                self._clock_started + self.display_buffer_ms / 1000
                + (self._frame_buffer[0].frame_id - self._clock_frame) * self._frame_interval
            )

    def _display_frame(
        self,
        snapshot: DisplayFrame,
        detections: tuple[ClassifiedDetection, ...] = (),
        count_for_fps: bool = True,
        preview: Image.Image | None = None,
    ) -> None:
        try:
            overlays = (
                self._tracker.update(snapshot, detections)
                if not self._full_mode and not self._realtime
                and self.controller.state is PlaybackState.PLAYING else detections
            )
            display_frame = (
                draw_overlay(
                    snapshot.image,
                    overlays,
                    snapshot.source_width,
                    snapshot.source_height,
                )
                if overlays
                else snapshot.image
            )
            self._presented_image = (
                preview if preview is not None and not overlays else
                Image.fromarray(cv2.cvtColor(display_frame, cv2.COLOR_BGR2RGB))
            )
            self._resize_video_view()
        except (cv2.error, tk.TclError, ValueError) as exc:
            raise FrameDisplayError("Could not display a decoded video frame.") from exc

        self._current_display_frame = snapshot.image
        self._current_source_size = (snapshot.source_width, snapshot.source_height)
        self._displayed_session_id = snapshot.session_id
        self._displayed_frame_id = snapshot.frame_id
        self._displayed_timestamp_ms = snapshot.timestamp_ms
        if not self._waiting_for_workers and (
            self.controller.state is PlaybackState.PLAYING or self._source_eof
        ):
            self._present_vehicle(snapshot)
        if (
            not self._realtime and
            (self.controller.state is PlaybackState.PLAYING or (self._source_eof and self._frame_buffer))
            and snapshot.session_id == self.inference.session_id
        ):
            self._alerts.observe(snapshot, detections)
        elif (
            not self._full_mode and not self._realtime
            and detections and self.controller.state is PlaybackState.PAUSED
            and snapshot.session_id == self.inference.session_id
        ):
            self._show_detection_status(snapshot, detections)
        if self.vehicle_simulation is not None:
            self.vehicle_simulation.refresh()
        if count_for_fps:
            now = time.perf_counter()
            self._display_times.append(now)
            if not self._realtime or now >= self._rt_position_update_at:
                self._update_position()
                if self._realtime:
                    self._rt_position_update_at = now + 0.1

    def _resize_video_view(self, _event: tk.Event | None = None) -> None:
        image = self._presented_image
        if image is None:
            return
        width = self.video_card.winfo_width() - 18
        height = self.video_card.winfo_height() - 18
        if width < 1 or height < 1:
            return
        scale = min(width / image.width, height / image.height, 1.0)
        if scale < 1.0:
            size = (max(1, round(image.width * scale)), max(1, round(image.height * scale)))
            image = image.resize(size, Image.Resampling.BILINEAR)
        if self._photo is None or (self._photo.width(), self._photo.height()) != image.size:
            self._photo = ImageTk.PhotoImage(image=image, master=self.root)
            self.video_label.configure(image=self._photo, text="")
        else:
            self._photo.paste(image)

    def _present_vehicle(self, snapshot: DisplayFrame) -> None:
        if self.vehicle_simulation is not None and snapshot.session_id == self.inference.session_id:
            self.vehicle_simulation.live.present(
                self._simulation.session_id, snapshot.frame_id, snapshot.timestamp_ms
            )

    @classmethod
    def _resize_for_display(
        cls, frame: np.ndarray, max_size: tuple[int, int] | None = None
    ) -> np.ndarray:
        height, width = frame.shape[:2]
        max_width, max_height = max_size or cls.MAX_DISPLAY_SIZE
        scale = min(max_width / width, max_height / height, 1.0)
        if scale >= 1.0:
            return frame

        size = (max(1, round(width * scale)), max(1, round(height * scale)))
        return cv2.resize(frame, size, interpolation=cv2.INTER_LINEAR)

    def _clear_frame(self) -> None:
        self._photo = None
        self._presented_image = None
        self.video_label.configure(image="", text="Open an MP4 or AVI video")
        self._current_display_frame = None
        self._current_source_size = None
        self._displayed_frame_id = None
        self._displayed_session_id = None
        self._displayed_timestamp_ms = None

    def _current_snapshot(self) -> DisplayFrame | None:
        if (
            self._displayed_session_id is None
            or self._displayed_frame_id is None
            or self._displayed_timestamp_ms is None
            or self._current_display_frame is None
            or self._current_source_size is None
        ):
            return None
        return DisplayFrame(
            self._displayed_session_id,
            self._displayed_frame_id,
            self._displayed_timestamp_ms,
            *self._current_source_size,
            self._current_display_frame,
        )

    def _begin_playback(self, frame: np.ndarray, status: str) -> None:
        self._full_mode = self.full_analysis_var.get()
        self._realtime = self._realtime_enabled and not self._full_mode
        self._frame_interval = 1.0 / self.controller.fps
        if self._realtime:
            if hasattr(self, "analysis_progress_label"):
                self.analysis_progress_label.grid_remove()
            self._present_realtime(self._realtime_snapshot(frame, 0))
            self.controller.prefetch_sequential_frame(self._realtime_preparation())
            self._start_realtime_clock()
            self._set_status(status)
            self._schedule_next_frame()
            return
        if self._full_mode:
            if hasattr(self, "analysis_progress_label"):
                self.analysis_progress_label.grid()
            self._clear_frame()
            self._next_frame_time = time.perf_counter()
            self._start_full_segment(frame, 0)
            if self._full is not None:
                self._set_status(status)
            return
        self.analysis_progress.set("Normal playback (may skip analysis frames)")
        self._start_clock()
        self._source_eof = False
        self._set_overlay_buffer_depth()
        try:
            self._queue_frame(frame, frame_id=0, display_immediately=True)
        except FrameDisplayError as exc:
            self.controller.stop()
            self._set_status(str(exc))
            messagebox.showerror("Display error", str(exc), parent=self.root)
            return
        self._set_status(
            "Loading models. Playback will start automatically."
            if self._waiting_for_workers
            else status
        )
        self._refresh_controls()
        self._schedule_next_frame()

    def _set_overlay_buffer_depth(self) -> None:
        fps = self.controller.fps
        self._buffer_delay_frames = max(
            0, math.floor(self.display_buffer_ms * fps / 1000.0)
        )

    def _start_full_segment(self, image: np.ndarray, frame_id: int) -> None:
        try:
            self._full = FullAnalysis(self._analysis_directory, self.controller.path.name, frame_id)
            self._queue_full_frame(image, frame_id)
            self.analysis_progress.set("Full Analysis: waiting for the first frame")
        except OSError as exc:
            self._fail_full_analysis(exc)

    def _queue_full_frame(self, image: np.ndarray, frame_id: int) -> None:
        height, width = image.shape[:2]
        self._full.frame = DisplayFrame(self.inference.session_id, frame_id,
                                       frame_id / self.controller.fps * 1000,
                                       width, height, image)
        self._full.decoded += 1

    def _accept_full_result(self, result: InferenceResult) -> None:
        analysis = self._full
        frame = analysis.frame
        if frame is None or analysis.result is not None or overlay_rejection_reason(
            result, frame.session_id, frame.frame_id, frame.timestamp_ms,
            result.completed_monotonic, math.inf,
        ):
            raise FrameDisplayError(f"Unexpected analysis result for frame {result.frame_id}.")
        self._record_history_result(result, frame)
        analysis.accept(result)

    def _record_history_result(
        self, result: InferenceResult, frame: DisplayFrame | None
    ) -> None:
        session_id = getattr(self, "_history_session_id", None)
        if (
            session_id is None
            or getattr(self, "_history_reviewing", False)
            or not result.detections
            or result.frame_id in getattr(self, "_history_recorded_frame_ids", set())
        ):
            return

        track_by_index: dict[int, int] = {}
        if frame is not None and frame.session_id == result.session_id:
            for index, _, track_id in self._history_tracker.observe(
                frame, result.detections
            ):
                track_by_index[index] = track_id

        if self._realtime:
            if self._history_executor is None:
                self._history_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="video-history")
            write = self._history_executor.submit(
                self._write_history_frame, session_id, result, frame, track_by_index,
            )
            self._history_write = (session_id, result.frame_id, write)
            return
        try:
            frame_saved = self._write_history_frame(session_id, result, frame, track_by_index)
        except (OSError, sqlite3.Error, ValueError, cv2.error) as exc:
            self._show_history_error(exc)
        else:
            self._history_frame_saved(session_id, result.frame_id, frame_saved)

    def _write_history_frame(
        self, session_id: str, result: InferenceResult, frame: DisplayFrame | None,
        track_by_index: dict[int, int],
    ) -> int:
        records = []
        for index, detection in enumerate(result.detections):
            thumbnail = None
            if frame is not None:
                height, width = frame.image.shape[:2]
                scale = (width / frame.source_width, height / frame.source_height) * 2
                box = clip_bbox(tuple(a * b for a, b in zip(detection.bbox, scale)), width, height)
                if box is not None:
                    x1, y1, x2, y2 = box
                    crop = cv2.resize(frame.image[y1:y2, x1:x2], (26, 26), interpolation=cv2.INTER_AREA)
                    encoded, data = cv2.imencode(".png", crop)
                    if encoded:
                        thumbnail = data.tobytes()
            records.append((detection, track_by_index.get(index), index, thumbnail))
        return self._history_store.record_frame(session_id, result.frame_id, result.timestamp_ms, records)

    def _complete_history_write(self, *, wait: bool = False) -> bool:
        pending = getattr(self, "_history_write", None)
        if pending is None:
            return True
        session_id, frame_id, write = pending
        if not wait and not write.done():
            return False
        self._history_write = None
        try:
            saved = write.result()
        except (OSError, sqlite3.Error, ValueError, cv2.error) as exc:
            self._show_history_error(exc)
        else:
            self._history_frame_saved(session_id, frame_id, saved)
        return True

    def _show_history_error(self, exc: Exception) -> None:
        logger.exception("Could not save recognition frame.")
        self.history_status_var.set(f"History write failed: {type(exc).__name__}")

    def _history_frame_saved(self, session_id: str, frame_id: int, saved: int) -> None:
        if not saved or self._history_session_id != session_id:
            return
        self._history_recorded_frame_ids.add(frame_id)
        if (not getattr(self, "_disposed", False) and not getattr(self, "_history_reviewing", False)
                and not (self._realtime and self._source_eof)
                and self._history_list_session_id == session_id and time.monotonic() >= self._next_history_refresh):
            self._next_history_refresh = time.monotonic() + (2.0 if self._realtime else 0.8)
            self._show_history_entries(session_id)

    def _poll_full_analysis(self) -> None:
        analysis = self._full
        if analysis is None:
            return
        try:
            status = self.inference.status
            if status.startswith("AI Error:"):
                raise FrameDisplayError(status)
            if analysis.submitted and analysis.result is None:
                result = self.inference.poll_result()
                if result is not None:
                    self._accept_full_result(result)
            playing = self.controller.state is PlaybackState.PLAYING
            if not playing and not analysis.preview_while_paused:
                return
            if analysis.frame is None and time.perf_counter() >= self._next_frame_time:
                ready, image = self.controller.poll_sequential_frame()
                if ready and image is None:
                    early = self.controller.frame_count and self.controller.frame_index < self.controller.frame_count
                    self._finish_full_segment("early_eof" if early else "eof")
                    if early:
                        self.analysis_progress.set(self.analysis_progress.get() + " | Video ended early")
                    if self._history_list_session_id == self._history_session_id and self._history_session_id:
                        self._show_history_entries(self._history_session_id)
                    self._simulation.finish()
                    self._alerts.complete()
                    if self.vehicle_simulation is not None:
                        self.vehicle_simulation.live.finish()
                        self.vehicle_simulation.refresh()
                    self._set_status("Video playback completed.")
                    return
                if ready:
                    self._queue_full_frame(image, self.controller.frame_index - 1)
            if analysis.result is not None:
                frame = replace(analysis.frame, session_id=self.inference.session_id,
                                image=self._resize_for_display(analysis.frame.image))
                detections = analysis.result.detections
                self._display_frame(frame, detections)
                self._show_raw_signs(frame, detections)
                self._last_overlay_latency_ms = (time.perf_counter() - analysis.result.submitted_monotonic)*1000
                analysis.displayed += 1
                analysis.frame = analysis.result = None
                analysis.submitted = analysis.preview_while_paused = False
                self._next_frame_time = time.perf_counter() + self._frame_interval
            elif analysis.frame is not None and not analysis.submitted and self._workers_finished_loading():
                if analysis.frame.session_id != self.inference.session_id:
                    analysis.frame = replace(analysis.frame, session_id=self.inference.session_id)
                frame = analysis.frame
                analysis.submitted = self.inference.submit(
                    frame.image, frame.frame_id, frame.timestamp_ms, copy_frame=False, replace_pending=False,
                )
                if analysis.submitted:
                    analysis.sent += 1
            total = self.controller.frame_count
            message = (f"Full Analysis: {analysis.analyzed}/{analysis.decoded} decoded frames analyzed"
                       f" | Display: {self._display_fps():.1f} FPS")
            if total:
                message += f" | Position: {self.controller.frame_index}/{total}"
            if self.analysis_progress.get() != message:
                self.analysis_progress.set(message)
        except (OSError, FrameDisplayError, PlaybackStateError, VideoReaderError, cv2.error) as exc:
            self._fail_full_analysis(exc)

    def _finish_full_segment(self, reason: str) -> None:
        analysis, self._full = self._full, None
        if analysis is None:
            return
        try:
            analysis.finish(reason)
        except OSError:
            logger.exception("Could not save full-analysis results to %s.", analysis.path)
            self.analysis_progress.set("Could not save the analysis log")
            return
        logger.info("Full analysis %s: decoded=%s submitted=%s analyzed=%s displayed=%s log=%s",
                    reason, analysis.decoded, analysis.sent, analysis.analyzed, analysis.displayed, analysis.path)
        self.analysis_progress.set(
            f"Full Analysis: {analysis.analyzed}/{analysis.decoded} frames | "
            f"{analysis.yolo} detections | {analysis.cnn} classifications"
        )

    def _fail_full_analysis(self, error: Exception) -> None:
        logger.error("Full analysis stopped: %s", error)
        self._finish_full_segment("error")
        self.controller.stop()
        self._set_status("Could not analyze video.")
        self.analysis_progress.set(f"Analysis stopped: {error}")

    def _show_current_signs(self, class_ids: tuple[int, ...]) -> None:
        if class_ids == self._current_sign_classes:
            return
        self._current_sign_classes = class_ids
        self.current_signs.delete(*self.current_signs.get_children())
        if not class_ids:
            self.current_signs.master.grid_remove()
            self.current_empty.grid()
            return
        self.current_empty.grid_remove()
        self.current_signs.master.grid()
        self.current_signs.configure(height=min(3, len(class_ids)))
        for class_id in class_ids:
            image = self._sign_photo(class_id, size=26)
            options = {"image": image} if image is not None else {}
            self.current_signs.insert("", tk.END, text=VIETNAMESE_CLASSES[class_id], **options)

    def _show_raw_signs(self, frame: DisplayFrame, detections: tuple[ClassifiedDetection, ...]) -> None:
        if self._compact_video:
            self._show_current_signs(tuple(d.cnn_class_id for d in detections))
            return
        self._raw_detections = detections
        summary = f"Frame {frame.frame_id} | Signs detected: {len(detections)}"
        self.detection_status_var.set(summary)
        if detections:
            self.raw_sign_picker.configure(values=[
                f"{index}. {VIETNAMESE_CLASSES[d.cnn_class_id]}"
                for index, d in enumerate(detections, 1)
            ])
            self.raw_sign_panel.grid(row=6 if self.vehicle_simulation is not None else 8,
                                     column=0, sticky="ew", pady=(3, 0))
            self.raw_sign_picker.current(0)
            self._select_raw_sign()
        else:
            self.raw_sign_panel.grid_remove()

    def _select_raw_sign(self, _event: tk.Event | None = None) -> None:
        index = self.raw_sign_picker.current()
        if 0 <= index < len(self._raw_detections):
            photo = self._sign_photo(self._raw_detections[index].cnn_class_id)
            self.raw_sign_image.configure(image=photo or "", text="" if photo else "—")

    def _queue_frame(
        self,
        frame: np.ndarray,
        frame_id: int,
        display_immediately: bool = False,
        analyze: bool = True,
    ) -> None:
        height, width = frame.shape[:2]
        timestamp_ms = frame_id / self.controller.fps * 1000.0
        try:
            display_image = self._resize_for_display(frame)
        except cv2.error as exc:
            raise FrameDisplayError("Could not resize a decoded video frame.") from exc
        snapshot = DisplayFrame(
            session_id=self.inference.session_id,
            frame_id=frame_id,
            timestamp_ms=timestamp_ms,
            source_width=width,
            source_height=height,
            image=display_image,
        )
        history_frames = getattr(self, "_history_frames", None)
        if history_frames is not None:
            history_frames[frame_id] = snapshot
            while len(history_frames) > 32:
                history_frames.pop(next(iter(history_frames)))
        if display_immediately:
            self._overlay_status = None
            self._waiting_for_workers = analyze and not self._workers_finished_loading()
            self._display_frame(snapshot)
            if not analyze:
                return
            if self._waiting_for_workers:
                self._pending_immediate_frame = (frame, snapshot)
            elif not self.inference.status.startswith("AI Error:"):
                self._submit_immediate_frame(frame, snapshot)
            return

        capacity = self._buffer_delay_frames + 2
        if len(self._frame_buffer) >= capacity:
            dropped = self._frame_buffer.popleft()
            self._buffered_results.pop(dropped.frame_id, None)
            logger.debug(
                "Dropped buffered display frame %s because the bounded buffer was full.",
                dropped.frame_id,
            )
        self._frame_buffer.append(snapshot)
        if self._should_submit_ai_frame(time.perf_counter()):
            # The decoder owns a new array for each frame and rendering leaves it untouched.
            self.inference.submit(frame, frame_id, timestamp_ms, copy_frame=False, max_queue_age_ms=250)

    def _submit_immediate_frame(self, frame: np.ndarray, snapshot: DisplayFrame) -> None:
        self._last_ai_submit_at = time.perf_counter()
        self.inference.submit(frame, snapshot.frame_id, snapshot.timestamp_ms, copy_frame=False)

    def _display_next_buffered_frame(self) -> None:
        if not self._frame_buffer:
            if self._source_eof:
                self._complete_video()
            return
        if self._clock_started is None:
            return
        due_frame = self._clock_index(self.display_buffer_ms)
        if self._frame_buffer[0].frame_id > due_frame:
            return
        # Prefer an on-time positive up to 100 ms behind the clock.
        # Its own image is presented, and the next tick catches up normally.
        preferred = max(
            (
                frame.frame_id for frame in self._frame_buffer
                if 0 <= due_frame - frame.frame_id <= self.controller.fps * 0.1
                and (candidate := self._buffered_results.get(frame.frame_id)) is not None
                and candidate.detections
                and overlay_rejection_reason(
                    candidate, frame.session_id, frame.frame_id, frame.timestamp_ms,
                    candidate.completed_monotonic, self.max_overlay_age_ms,
                ) is None
            ),
            default=due_frame,
        )
        while len(self._frame_buffer) > 1 and self._frame_buffer[1].frame_id <= preferred:
            dropped = self._frame_buffer.popleft()
            self._buffered_results.pop(dropped.frame_id, None)

        self._overlay_status = None
        snapshot = self._frame_buffer.popleft()
        result = self._buffered_results.pop(snapshot.frame_id, None)
        detections: tuple[ClassifiedDetection, ...] = ()
        if result is not None:
            rejection = overlay_rejection_reason(
                result,
                snapshot.session_id,
                snapshot.frame_id,
                snapshot.timestamp_ms,
                # A matching result that finished on time stays with its buffered frame.
                result.completed_monotonic,
                self.max_overlay_age_ms,
            )
            if rejection is None:
                detections = result.detections
                self._last_overlay_latency_ms = (
                    time.perf_counter() - result.submitted_monotonic
                ) * 1000.0
                self._overlay_status = (
                    "Detection Found" if detections else "No Detection"
                )
            else:
                self._log_overlay_drop(result, rejection)
                if result.detections:
                    self._overlay_status = (
                        f"Detection Found | Overlay skipped ({rejection})"
                    )
        try:
            self._display_frame(snapshot, detections=detections)
        except FrameDisplayError as exc:
            self.controller.stop()
            self._set_status(str(exc))
            messagebox.showerror("Display error", str(exc), parent=self.root)
            return
        if self._source_eof and not self._frame_buffer:
            self._complete_video()

    def _complete_video(self) -> None:
        self._alerts.complete()
        self._clear_simulation_session()
        if self.vehicle_simulation is not None:
            self.vehicle_simulation.live.finish()
            self.vehicle_simulation.refresh()
        self._set_status("Video playback completed.")
        self._refresh_controls()

    def _handle_playback_event(self, event: object) -> None:
        if self._full is not None:
            reason = event.event_type.value if isinstance(event, PlaybackEvent) else "interrupted"
            self._finish_full_segment(reason)
        self._invalidate_ai(event, preserve_alerts=self._pause_rewind)
        if (
            isinstance(event, PlaybackEvent)
            and event.event_type in {
                PlaybackEventType.OPEN_NEW_VIDEO,
                PlaybackEventType.REPLAY,
                PlaybackEventType.SEEK,
            }
            and not self._pause_rewind
            and not getattr(self, "_history_reviewing", False)
            and self.controller.path is not None
        ):
            self._start_history_session(self.controller.path)

    def _invalidate_ai(self, reason: object, *, preserve_alerts: bool = False) -> None:
        if self._realtime:
            self._finish_realtime(getattr(getattr(reason, "event_type", None), "value", str(reason)))
            self._rt_counts.clear()
            self._rt_decoded = self._rt_pending = self._rt_latest = None
            self._rt_preview = None
            self._rt_last_pts = None
            self._rt_position_update_at = 0.0
            if self._compact_video:
                self.result_origin.set("")
                self._show_current_signs(())
        self.inference.invalidate(reason)
        self._tracker.reset()
        if not preserve_alerts:
            self._alerts.reset(getattr(getattr(reason, "event_type", None), "value", str(reason)))
        if preserve_alerts:
            self._simulation.rebind(self.inference.session_id)
        elif isinstance(reason, PlaybackEvent) and reason.event_type in {
            PlaybackEventType.OPEN_NEW_VIDEO, PlaybackEventType.REPLAY, PlaybackEventType.SEEK,
        }:
            self._simulation.begin(self.inference.session_id)
            if self.vehicle_simulation is not None:
                self.vehicle_simulation.live.reset(self._simulation.session_id)
                self.vehicle_simulation.refresh()
            self._clear_simulation_panel()
        else:
            self._clear_simulation_session()
            if self.vehicle_simulation is not None:
                self.vehicle_simulation.live.reset()
                self.vehicle_simulation.refresh()
        self._waiting_for_workers = False
        self._pending_immediate_frame = None
        self._frame_buffer.clear()
        self._buffered_results.clear()
        self._source_eof = False
        self._overlay_status = None
        self._last_analysis_status = None
        self._last_overlay_latency_ms = None
        self._last_ai_submit_at = None
        self._display_times.clear()
        self._overlay_drop_log_times.clear()
        self._overlay_rejection_counts.clear()
        self._update_ai_metrics()

    def _observe_simulation_event(self, frame, track) -> None:
        event = self._simulation.observe(frame, track)
        if event is not None:
            if self._full is not None:
                if event.decision_status == "confirmed":
                    self._full.confirmed += 1
                else:
                    self._full.withheld += 1
            if self.vehicle_simulation is not None and self.vehicle_simulation.live.accept(event):
                logger.debug("Vehicle applied %s at frame %s (%s).",
                             event.event_type, event.source_frame_id,
                             self.vehicle_simulation.vehicle.state.value)
            logger.debug(
                "Simulation panel event id=%s type=%s class_id=%s track_id=%s status=%s.",
                event.event_id,
                event.event_type,
                event.class_id,
                event.track_id,
                event.decision_status,
            )
            formatted = self._format_simulation_event(event)
            if not self._compact_video and formatted is not None:
                self.simulation_var.set(formatted)
                self.simulation_sign_var.set(event.class_name_vi)
                self.simulation_event_type_var.set(event.event_type)
                self.simulation_action_var.set("Confirmed")
                self._set_simulation_sign_image(event.class_id)

    def _show_detection_status(
        self,
        frame: DisplayFrame,
        detections: tuple[ClassifiedDetection, ...],
        tracks: list[AlertTrack] | None = None,
    ) -> None:
        if self._compact_video or self._full_mode:
            return  # Raw results are refreshed once per presented analysis frame.
        if tracks is None:
            entries = [
                (d.cnn_class_id, "Ineligible" if d.speech_veto else "Unconfirmed")
                for d in detections
            ]
            title = "Paused Frame Detections"
        else:
            entries = [
                (
                    track.votes[-1][1] if track.votes and track.votes[-1][0] == frame.timestamp_ms else None,
                    "Ineligible" if track.speech_block else
                    "Awaiting confirmation" if track.confirmed is None else "Eligible",
                )
                for track in tracks
            ]
            title = "Latest Detections"
        labels = [f"{VIETNAMESE_CLASSES.get(label, 'Unclassified')} · {status}"
                  for label, status in entries[:3]]
        if len(entries) > 3:
            labels.append(f"+{len(entries) - 3} more signs")
        if labels:
            self.detection_status_var.set(
                "\n".join([f"{title} ({frame.timestamp_ms / 1000:.3f} s)", *labels])
            )

    @staticmethod
    def _format_simulation_event(event: SimulationEvent) -> str | None:
        if (
            not event.confirmed
            or event.decision_status != "confirmed"
            or not event.suggested_action
        ):
            return None
        return (
            f"Sign: {event.class_name_vi}\n\n"
            f"Event: {event.event_type}\n\n"
            "Confirmation: Confirmed"
        )

    def _sign_photo(self, class_id: int | None, size: int = 80) -> ImageTk.PhotoImage | None:
        if class_id is None:
            photo = None
        elif (key := class_id if size == 80 else (class_id, size)) in self._simulation_image_cache:
            photo = self._simulation_image_cache[key]
        else:
            image_path = self._simulation_image_directory / f"{class_id}.png"
            try:
                with Image.open(image_path) as source:
                    image = source.convert("RGBA")
                image.thumbnail(
                    (size, size), Image.Resampling.LANCZOS
                )
                photo = ImageTk.PhotoImage(image, master=self.root)
            except (OSError, ValueError, tk.TclError) as exc:
                logger.warning(
                    "Unable to load simulation sign image %s: %s",
                    image_path.name,
                    exc,
                )
                photo = None
            self._simulation_image_cache[key] = photo
        return photo

    def _set_simulation_sign_image(self, class_id: int | None) -> None:
        photo = self._sign_photo(class_id)
        self._active_simulation_image = photo
        self.simulation_image_label.configure(
            image=photo if photo is not None else "",
            text="" if photo is not None else "—",
        )
        self.simulation_image_label.image = photo

    def _clear_simulation_panel(self) -> None:
        if self._compact_video:
            self._show_current_signs(())
            return
        self.simulation_var.set("No simulation event")
        self.simulation_sign_var.set("—")
        self.simulation_event_type_var.set("—")
        self.simulation_action_var.set("No event")
        self.detection_status_var.set("No traffic signs detected")
        if self._full_mode:
            self.raw_sign_panel.grid_remove()
            self._raw_detections = ()
        self._set_simulation_sign_image(None)

    def _clear_simulation_session(self) -> None:
        self._simulation.finish()
        self._clear_simulation_panel()

    def _should_submit_ai_frame(self, now: float) -> bool:
        interval = self.ai_frame_interval_ms / 1000.0
        if (
            self._last_ai_submit_at is not None
            and now - self._last_ai_submit_at < interval
        ):
            return False
        self._last_ai_submit_at = now
        return True

    def _schedule_ai_poll(self) -> None:
        if self._ai_poll_after_id is None:
            reviewing_result = self._realtime and self._rt_pending is not None
            self._ai_poll_after_id = self.root.after(10 if reviewing_result else 25, self._poll_ai_results)

    def _poll_ai_results(self) -> None:
        self._ai_poll_after_id = None
        self._refresh_ai_readiness()
        if self._full_mode:
            self._poll_full_analysis()
            self._schedule_ai_poll()
            return
        if self._waiting_for_workers and self._workers_finished_loading():
            self._waiting_for_workers = False
            pending = self._pending_immediate_frame
            self._pending_immediate_frame = None
            if self.inference.status.startswith("AI Error:"):
                if not self._reported_ai_error:
                    self._set_status("AI Error")
                    self._reported_ai_error = True
            else:
                if pending is not None:
                    frame, snapshot = pending
                    if (snapshot.session_id == self.inference.session_id
                            and snapshot.frame_id == self._displayed_frame_id):
                        self._submit_immediate_frame(frame, snapshot)
                        if self.controller.state is PlaybackState.PLAYING:
                            self._present_vehicle(snapshot)
                            if self.vehicle_simulation is not None:
                                self.vehicle_simulation.refresh()
                if self.controller.state is PlaybackState.PLAYING:
                    self._reported_ai_error = False
                    self._start_clock()
                    self._set_status("Playing.")
                    self._schedule_next_frame()
        result = self.inference.poll_result() if self._complete_history_write() else None
        if result is not None:
            try:
                self._handle_inference_result(result)
            except FrameDisplayError as exc:
                logger.exception("Could not render AI result for frame %s.", result.frame_id)
                self._set_status(str(exc))
        now = time.perf_counter()
        if not self._realtime or now >= self._rt_metrics_update_at:
            self._update_ai_metrics()
            if self._realtime:
                self._rt_metrics_update_at = now + 0.25
        if self.inference.status.startswith("AI Error:") and not self._reported_ai_error:
            if self._realtime and self._rt_pending is not None:
                self._rt_pending = None
                self._rt_counts["failed"] += 1
                if self._source_eof:
                    self._finish_realtime("eof")
            self._set_status("AI Error")
            self.status_label.grid(row=3, column=0, sticky="ew")
            self._reported_ai_error = True
        elif not self.inference.status.startswith("AI Error:"):
            self._reported_ai_error = False
        self._log_debug_metrics()
        self._schedule_ai_poll()

    def _workers_finished_loading(self) -> bool:
        if self.inference.status.startswith("AI Error:"):
            return True
        return all(details["state"] == "ready" for details in self.inference.worker_status.values())

    def _handle_inference_result(self, result: InferenceResult) -> None:
        if getattr(self, "_history_reviewing", False):
            return
        if self._realtime:
            self._handle_realtime_result(result)
            return
        if result.session_id != self.inference.session_id:
            self._log_overlay_drop(
                result,
                f"old session (current session {self.inference.session_id})",
            )
            return

        history_frames = getattr(self, "_history_frames", {})
        self._record_history_result(result, history_frames.get(result.frame_id))
        outcome = "Detection Found" if result.detections else "No Detection"
        self._last_analysis_status = f"{outcome} (frame {result.frame_id})"
        buffered = next(
            (frame for frame in self._frame_buffer if frame.frame_id == result.frame_id),
            None,
        )
        snapshot = self._current_snapshot()
        if (
            snapshot is not None
            and snapshot.session_id == result.session_id
            and snapshot.frame_id == result.frame_id
        ):
            rejection = overlay_rejection_reason(
                result,
                snapshot.session_id,
                snapshot.frame_id,
                snapshot.timestamp_ms,
                time.perf_counter(),
                (
                    math.inf
                    if self.controller.state is PlaybackState.PAUSED
                    else self.max_overlay_age_ms
                ),
            )
            if rejection is None:
                if result.detections:
                    self._display_frame(
                        snapshot, detections=result.detections, count_for_fps=False
                    )
                    self._last_overlay_latency_ms = (
                        time.perf_counter() - result.submitted_monotonic
                    ) * 1000.0
                self._overlay_status = outcome
            elif result.detections:
                self._reject_overlay(result, rejection)
            return

        if buffered is not None:
            self._buffered_results[result.frame_id] = result
            return

        if result.detections:
            self._reject_overlay(result, "source frame is no longer buffered or displayed")
        elif self._displayed_frame_id is not None and result.frame_id < self._displayed_frame_id:
            self._log_overlay_drop(
                result, "no-detection result belongs to an already displayed frame"
            )

    def _reject_overlay(self, result: InferenceResult, reason: str) -> None:
        self._log_overlay_drop(result, reason)
        self._overlay_status = f"Detection Found | Overlay skipped ({reason})"

    def _log_overlay_drop(self, result: InferenceResult, reason: str) -> None:
        now = time.perf_counter()
        self._overlay_rejection_counts[reason] = (
            self._overlay_rejection_counts.get(reason, 0) + 1
        )
        if now - self._overlay_drop_log_times.get(reason, 0.0) >= 5.0:
            self._overlay_drop_log_times[reason] = now
            logger.debug(
                "Rejected AI result session=%s frame=%s: %s.",
                result.session_id,
                result.frame_id,
                reason,
            )

    def _display_fps(self) -> float:
        now = time.perf_counter()
        while self._display_times and now - self._display_times[0] > 5.0:
            self._display_times.popleft()
        if len(self._display_times) < 2:
            return 0.0
        elapsed = self._display_times[-1] - self._display_times[0]
        return (len(self._display_times) - 1) / elapsed if elapsed > 0 else 0.0

    def _update_ai_metrics(self) -> None:
        inference_status = self.inference.status
        outcome = self._overlay_status or self._last_analysis_status
        status = inference_status
        if outcome and not inference_status.startswith("AI Error:"):
            status = outcome
            if inference_status == "AI Processing":
                status = f"AI Processing | {outcome}"
        latency = self.inference.last_latency_ms
        latency_text = f"{latency:.0f} ms" if latency is not None else "--"
        overlay_latency = self._last_overlay_latency_ms
        overlay_latency_text = (
            f"{overlay_latency:.0f} ms" if overlay_latency is not None else "--"
        )
        ai_summary = (
            f"{status} | Display FPS: {self._display_fps():.1f} "
            f"| AI FPS: {self.inference.ai_fps:.1f} "
            f"| Inference: {latency_text} "
            f"| Overlay delay: {overlay_latency_text}"
        )
        if self.ai_status_var.get() != ai_summary:
            self.ai_status_var.set(ai_summary)
        worker_status = self.inference.worker_status
        worker_summaries = []
        for name in ("yolo", "cnn"):
            details = worker_status[name]
            state = str(details["state"]).title()
            startup_seconds = details.get("startup_seconds")
            started_at = details.get("started_monotonic")
            if state == "Starting" and isinstance(started_at, (int, float)):
                state = f"Loading ({time.perf_counter() - float(started_at):.0f}s)"
            elif state == "Ready" and isinstance(startup_seconds, (int, float)):
                state += f" ({float(startup_seconds):.1f}s)"
            error = details.get("error")
            if error:
                state += f": {error}"
            worker_summaries.append(f"{name.upper()}: {state}")
        diagnostics = self.inference.diagnostics
        source_frames = max(0, self.controller.frame_index - self._clock_frame)
        if source_frames and self.controller.state is PlaybackState.PLAYING:
            coverage = diagnostics["frames_analyzed"] / source_frames
            worker_summaries.append(f"Analyzed {coverage:.1%} of source frames")
        frame_id = diagnostics["last_frame_id"]
        detections = diagnostics["last_yolo_detection_count"]
        crops = diagnostics["last_valid_crop_count"]
        classifications = diagnostics["last_cnn_classification_count"]
        if frame_id is None:
            pipeline_summary = "No frame processed"
        else:
            timestamp_ms = diagnostics["last_timestamp_ms"]
            pipeline_summary = (
                f"Frame {frame_id} ({timestamp_ms / 1000:.3f}s): "
                f"YOLO detections {detections}, valid crops {crops if crops is not None else '--'}, "
                f"CNN labels {classifications if classifications is not None else '--'}"
            )
        rejected = sum(self._overlay_rejection_counts.values())
        pipeline_summary += f" | Overlay rejections: {rejected}"
        worker_summary = " | ".join(worker_summaries) + f" | {self._alerts.status} | {pipeline_summary}"
        if self.worker_status_var.get() != worker_summary:
            self.worker_status_var.set(worker_summary)

    @staticmethod
    def _user_status(message: str) -> str:
        normalized = message.casefold()
        if "reviewing saved recognition" in normalized:
            return "Reviewing saved detections"
        if "ai error" in normalized or "worker failed" in normalized:
            return "Traffic sign recognition is unavailable. Check the application log."
        if "loading models" in normalized:
            return "Loading AI Models"
        if "ready to open" in normalized or normalized == "ready":
            return "Ready"
        if "pause" in normalized:
            return "Paused"
        if "stop" in normalized or "stopped" in normalized:
            return "Stopped"
        if "completed" in normalized or "ended" in normalized:
            return "Video ended"
        if "playing" in normalized:
            return "Playing"
        if "detection found" in normalized or "ai processing" in normalized:
            return "Analyzing traffic signs"
        if "no detection" in normalized:
            return "Playing"
        if "invalid" in normalized or "error" in normalized or "could not" in normalized:
            return "Could not process the video. Check the application log."
        if "loading" in normalized:
            return "Loading"
        return "Processing video"

    def _set_status(self, message: str) -> None:
        self.status_var.set(self._user_status(message))
        self._refresh_controls()

    def _log_debug_metrics(self) -> None:
        now = time.perf_counter()
        if now - self._last_debug_metrics_at < self.DEBUG_METRIC_INTERVAL_SECONDS:
            return
        self._last_debug_metrics_at = now
        diagnostics = self.inference.diagnostics
        alert_diagnostics = self._alerts.diagnostics
        logger.debug(
            "Performance display_fps=%.2f ai_fps=%.2f inference_ms=%s "
            "overlay_ms=%s frames_analyzed=%s overlay_rejections=%s "
            "simulation_events_dropped=%s voice_generated=%s voice_played=%s voice_expired=%s.",
            self._display_fps(),
            self.inference.ai_fps,
            self.inference.last_latency_ms,
            self._last_overlay_latency_ms,
            diagnostics.get("frames_analyzed"),
            sum(self._overlay_rejection_counts.values()),
            self._simulation_publisher.dropped,
            alert_diagnostics.get("generated", 0),
            alert_diagnostics.get("played", 0),
            alert_diagnostics.get("expired", 0),
        )
        if self._realtime and self._rt_counts:
            logger.debug("Real-time playback progress: %s", dict(self._rt_counts))

    def _ai_readiness(self) -> tuple[bool, str]:
        workers = self.inference.worker_status
        status = self.inference.status
        for name in ("yolo", "cnn"):
            worker = workers.get(name, {})
            if worker.get("state") == "error":
                return False, f"{name.upper()} unavailable: {worker.get('error') or status}"
        if status.startswith("AI Error:"):
            return False, status
        if all(workers.get(name, {}).get("state") == "ready" for name in ("yolo", "cnn")):
            return True, "AI models ready"
        return False, "Loading AI models..."

    def _refresh_ai_readiness(self) -> bool:
        ready, message = self._ai_readiness()
        if self.ai_readiness_var.get() != message:
            self._refresh_controls()
        return ready

    def _refresh_controls(self) -> None:
        ready, message = self._ai_readiness()
        self.ai_readiness_var.set(message)
        state = self.controller.state
        has_video = self.controller.path is not None
        can_seek = (
            ready and has_video
            and self.controller.frame_count is not None
            and state
            in {
                PlaybackState.PLAYING,
                PlaybackState.PAUSED,
                PlaybackState.COMPLETED,
            }
        )

        self.open_button.configure(state=tk.NORMAL if ready else tk.DISABLED)
        self.pause_button.configure(
            state=tk.NORMAL if state is PlaybackState.PLAYING else tk.DISABLED
        )
        self.resume_button.configure(
            state=tk.NORMAL if ready and state is PlaybackState.PAUSED else tk.DISABLED
        )
        self.stop_button.configure(
            state=tk.NORMAL
            if has_video and state is not PlaybackState.STOPPED
            else tk.DISABLED
        )
        self.replay_button.configure(
            state=tk.NORMAL if ready and has_video else tk.DISABLED
        )
        if hasattr(self, "mode_button"):
            self.mode_button.configure(
                state=tk.DISABLED if state in {PlaybackState.PLAYING, PlaybackState.PAUSED} else tk.NORMAL
            )
        self.seek_bar.configure(
            to=max(0, (self.controller.frame_count or 1) - 1),
            state=tk.NORMAL if can_seek else tk.DISABLED,
        )
        seek_state = tk.NORMAL if can_seek else tk.DISABLED
        self.seek_button.configure(state=seek_state)
        self.seek_entry.configure(state=seek_state)
        if hasattr(self, "history_overlay_button"):
            self.history_overlay_button.configure(
                state=tk.NORMAL if self._history_selected_index is not None else tk.DISABLED
            )
        self._update_position()

    def _update_position(self) -> None:
        state = self.controller.state
        has_video = self.controller.path is not None
        if not has_video:
            current_time = 0.0
            total_time = None
            seek_position = 0
        else:
            fps = self.controller.fps
            total_time = self.controller.duration
            if (
                state is PlaybackState.COMPLETED
                and self._source_eof
                and not self._frame_buffer
                and total_time is not None
            ):
                current_time = total_time
            elif state is PlaybackState.STOPPED:
                current_time = 0.0
            elif self._realtime and self._displayed_timestamp_ms is not None:
                current_time = self._displayed_timestamp_ms / 1000
            else:
                current_time = (
                    max(0, self._displayed_frame_id) / fps
                    if self._displayed_frame_id is not None
                    else 0.0
                )
            seek_position = (
                max(0, self._displayed_frame_id)
                if self._displayed_frame_id is not None
                else 0
            )

        if not self._seeking_drag:
            self._updating_seekbar = True
            try:
                self.seek_var.set(seek_position)
            finally:
                self._updating_seekbar = False
        minutes, millis = divmod(round(current_time * 1000), 60_000)
        seconds, millis = divmod(millis, 1000)
        current = f"{minutes:02d}:{seconds:02d}.{millis:03d}"
        total = self._format_time(total_time) if total_time is not None else "--:--"
        frame = f"   Frame {seek_position}" if self.debug_seek and self._displayed_frame_id is not None else ""
        self.time_var.set(f"{current} / {total}{frame}")

    @staticmethod
    def _parse_seek_position(text: str, fps: float) -> int:
        minutes, separator, seconds = text.strip().partition(":")
        if not separator:
            return int(minutes)
        minute_value = int(minutes)
        second_value = float(seconds)
        if minute_value < 0 or not 0 <= second_value < 60:
            raise ValueError("Invalid timestamp.")
        return round((minute_value * 60 + second_value) * fps)

    @staticmethod
    def _format_time(seconds: float) -> str:
        total_seconds = max(0, round(seconds))
        minutes, seconds_part = divmod(total_seconds, 60)
        return f"{minutes:02d}:{seconds_part:02d}"

    def _begin_seek_drag(self, _event: tk.Event[tk.Misc] | None = None) -> None:
        self._seeking_drag = True
        if self.controller.state is PlaybackState.PLAYING:
            self._cancel_scheduled_frame()

    def _cancel_scheduled_frame(self) -> None:
        if self._after_id is not None:
            self.root.after_cancel(self._after_id)
            self._after_id = None
