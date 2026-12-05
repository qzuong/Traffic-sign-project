"""Host the two demo modes and give the selected tab exclusive inference access."""

from __future__ import annotations

from pathlib import Path
from threading import Thread
import time
import tkinter as tk
from tkinter import ttk

from ..vehicle_simulation.ai_demo import AiIntersectionApp
from .desktop_ui import DesktopVideoPlayer
from .inference_service import DEFAULT_DEMO_DETECTOR, InferenceService


class UnifiedDemo:
    def __init__(
        self, root: tk.Tk, *, debug_seek: bool = False, alert_observations: int = 2,
        export_directory: Path | None = None,
    ) -> None:
        self.root = root
        self.closing = False
        root.title("Traffic Sign Demo 1.1")
        root.geometry("1320x720")
        root.minsize(960, 620)
        root.protocol("WM_DELETE_WINDOW", self.close)

        self.notebook = ttk.Notebook(root)
        self.notebook.pack(fill="both", expand=True)
        self.video_tab = ttk.Frame(self.notebook)
        self.simulation_tab = ttk.Frame(self.notebook)
        self.notebook.add(self.video_tab, text="Video Recognition")
        self.notebook.add(self.simulation_tab, text="AI Vehicle Simulation")
        self.inference = InferenceService(
            image_size=640, confidence=.25, detector=DEFAULT_DEMO_DETECTOR, preload_workers=True,
        )
        self.video = DesktopVideoPlayer(
            root, parent=self.video_tab, inference=self.inference, debug_seek=debug_seek,
            alert_observations=alert_observations,
            simulation_export_directory=export_directory / "video" if export_directory else None,
        )
        self.simulation = AiIntersectionApp(
            root, parent=self.simulation_tab, inference=self.inference, activate=False,
            export_directory=export_directory / "simulation" if export_directory else None,
        )
        self.modes = {str(self.video_tab): self.video, str(self.simulation_tab): self.simulation}
        self.selected = str(self.video_tab)
        self.notebook.bind("<<NotebookTabChanged>>", self._switch_mode)

    def _switch_mode(self, _event: tk.Event) -> None:
        selected = self.notebook.select()
        if self.closing or selected == self.selected:
            return
        self.modes[self.selected].suspend_mode()
        self.selected = selected
        self.modes[selected].activate_mode()

    def close(self) -> None:
        if self.closing:
            return
        self.closing = True
        self.root.withdraw()
        self.video.dispose()
        self.simulation.dispose()
        self.worker_shutdown = Thread(target=self.inference.close, name="demo-worker-shutdown")
        self.worker_shutdown.start()
        self._finish_close(time.monotonic()+2)

    def _finish_close(self, export_deadline: float) -> None:
        exports_finished = self.video._simulation_publisher.done.is_set() and self.simulation.publisher.done.is_set()
        if not self.worker_shutdown.is_alive() and (exports_finished or time.monotonic() >= export_deadline):
            self.root.destroy()
        else:
            self.root.after(25, self._finish_close, export_deadline)
