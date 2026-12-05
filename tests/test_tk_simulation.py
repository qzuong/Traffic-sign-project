from types import SimpleNamespace
import tkinter as tk
import unittest
from unittest.mock import Mock, patch

from src.traffic_sign_demo.desktop_ui import DesktopVideoPlayer
from src.traffic_sign_demo.simulation_events import DECISIONS
from src.traffic_sign_demo.vietnamese_labels import VIETNAMESE_CLASSES
from src.vehicle_simulation.model import Route, SimulationState, Vehicle
from src.vehicle_simulation.tk_renderer import SimulationPanel


class TkSimulationTests(unittest.TestCase):
    def setUp(self) -> None:
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk display unavailable: {exc}")
        self.addCleanup(self.root.destroy)
        self.root.withdraw()
        self.panel = SimulationPanel(self.root, Vehicle(Route(((0, 0), (100, 0)))))

    def test_panel_follows_presented_frames_without_a_timer(self) -> None:
        panel = self.panel
        timers = self.root.tk.call("after", "info")
        panel.live.reset("session")
        panel.live.present("session", 0, 0)
        panel.live.present("session", 30, 1000)
        panel.refresh()
        self.assertEqual(panel.vehicle.distance_moved, 55)
        panel.live.pause()
        panel.refresh()
        self.assertIn("0 px/s", panel.status.get())
        panel.live.resume()
        panel.live.present("session", 45, 1500)
        self.assertEqual(panel.vehicle.distance_moved, 82.5)
        panel.live.reset()
        panel.refresh()
        self.assertIs(panel.vehicle.state, SimulationState.IDLE)
        self.assertEqual(panel.vehicle.distance_moved, 0)
        self.assertEqual(self.root.tk.call("after", "info"), timers)

    def test_canvas_reuses_items_when_vehicle_moves_and_on_resize(self) -> None:
        panel = self.panel
        canvas = panel.canvas
        canvas._resize(SimpleNamespace(width=300, height=170))
        items = canvas.find_all()
        road = canvas.coords(canvas._road)
        body = canvas.coords(canvas._body)
        panel.live.reset("session")
        panel.live.present("session", 0, 0)
        panel.live.present("session", 60, 2000)
        panel.refresh()
        self.assertIs(panel.vehicle.state, SimulationState.COMPLETED)
        self.assertNotEqual(canvas.coords(canvas._body), body)
        self.assertEqual(canvas.coords(canvas._road), road)
        canvas._resize(SimpleNamespace(width=420, height=220))
        self.assertNotEqual(canvas.coords(canvas._road), road)
        self.assertEqual(canvas.find_all(), items)

    def test_minimum_window_fits_exported_event_labels(self) -> None:
        with (
            patch("src.traffic_sign_demo.desktop_ui.InferenceService", return_value=Mock(status="AI Ready")),
            patch("src.traffic_sign_demo.desktop_ui.JsonlSimulationPublisher"),
            patch("src.traffic_sign_demo.desktop_ui.TrackedVoiceAlerts"),
            patch.object(DesktopVideoPlayer, "_schedule_ai_poll"),
        ):
            player = DesktopVideoPlayer(self.root)
        self.root.geometry("960x620")
        self.root.deiconify()
        self.root.update()
        bottom = self.root.winfo_rooty() + self.root.winfo_height()
        for class_id, decision in DECISIONS.items():
            with self.subTest(event=decision.event_type):
                player.simulation_sign_var.set(VIETNAMESE_CLASSES[class_id])
                player.simulation_event_type_var.set(decision.event_type)
                player.simulation_action_var.set(decision.suggested_action)
                self.root.update_idletasks()
                card = player.event_card
                self.assertLessEqual(card.winfo_rooty() + card.winfo_height(), bottom)
