"""Independent Tkinter presentation of the shared route and vehicle."""

from __future__ import annotations

import math
import tkinter as tk
from tkinter import ttk

from .live_session import LiveSimulation
from .model import DEFAULT_ROUTE, ROUTE_VIEW_SIZE, Route, SimulationState, Vehicle, VehicleSnapshot


class VehicleCanvas(tk.Canvas):
    """Keep the road items in place and move only the vehicle on each update."""

    def __init__(self, parent: tk.Misc, route: Route) -> None:
        super().__init__(parent, width=240, height=144, background="#E9F1EB", highlightthickness=0)
        self.route = route
        self._snapshot: VehicleSnapshot | None = None
        self._scale = 1.0
        self._offset = (0.0, 0.0)
        line = (0, 0, 1, 1)
        self._road_edge = self.create_line(*line, fill="#34434D", capstyle=tk.ROUND, joinstyle=tk.ROUND)
        self._road = self.create_line(*line, fill="#52616A", capstyle=tk.ROUND, joinstyle=tk.ROUND)
        self._centerline = self.create_line(*line, fill="#E4EAE3", dash=(5, 4), joinstyle=tk.ROUND)
        self._body = self.create_polygon(*line, 0, 1, fill="#2563EB", outline="#132B55")
        self._windshield = self.create_polygon(*line, 0, 1, fill="#C5E6FF")
        self.bind("<Configure>", self._resize)

    def _point(self, x: float, y: float) -> tuple[float, float]:
        return (self._offset[0] + x * self._scale, self._offset[1] + y * self._scale)

    def _resize(self, event: tk.Event) -> None:
        width, height = ROUTE_VIEW_SIZE
        self._scale = min(max(1, event.width - 12) / width, max(1, event.height - 12) / height)
        self._offset = ((event.width - width * self._scale) / 2,
                        (event.height - height * self._scale) / 2)
        points = [coord for point in self.route.points for coord in self._point(point.x, point.y)]
        for item, road_width in ((self._road_edge, 62), (self._road, 52), (self._centerline, 3)):
            self.coords(item, *points)
            self.itemconfigure(item, width=max(1, road_width * self._scale))
        if self._snapshot is not None:
            self._place_vehicle(self._snapshot)

    def render(self, snapshot: VehicleSnapshot) -> None:
        if snapshot != self._snapshot:
            self._snapshot = snapshot
            self._place_vehicle(snapshot)

    def _place_vehicle(self, snapshot: VehicleSnapshot) -> None:
        center_x, center_y = self._point(snapshot.position.x, snapshot.position.y)
        radians = math.radians(snapshot.heading_degrees)
        cosine, sine = math.cos(radians), math.sin(radians)
        scale = max(0.44, self._scale)
        for item, polygon in (
            (self._body, ((-19, -10), (13, -10), (19, -6), (19, 6), (13, 10), (-19, 10))),
            (self._windshield, ((3, -7), (10, -7), (10, 7), (3, 7))),
        ):
            coords = []
            for x, y in polygon:
                coords.extend((center_x + scale * (x * cosine - y * sine),
                               center_y + scale * (x * sine + y * cosine)))
            self.coords(item, *coords)


class SimulationPanel(ttk.Frame):
    """Render the vehicle using the main window's playback callbacks."""

    def __init__(self, parent: tk.Misc, vehicle: Vehicle | None = None, *, compact: bool = False) -> None:
        super().__init__(parent, style="EventCard.TFrame", padding=10)
        self.vehicle = vehicle if vehicle is not None else Vehicle(Route(DEFAULT_ROUTE))
        self.live = LiveSimulation(self.vehicle)
        self._minimum_canvas_height = 62 if compact else 80
        self.columnconfigure(0, weight=1)
        ttk.Label(self, text="2D Vehicle Simulation", style="EventSign.TLabel").grid(
            row=0, column=0, sticky="w"
        )
        self.sync = tk.StringVar(master=self)
        ttk.Label(self, textvariable=self.sync, style="EventField.TLabel").grid(
            row=1, column=0, sticky="w", pady=(0, 5)
        )
        self.canvas = VehicleCanvas(self, self.vehicle.route)
        self.canvas.grid(row=2, column=0, sticky="ew")
        self.bind("<Configure>", self._fit_canvas)
        self.status = tk.StringVar(master=self)
        ttk.Label(self, textvariable=self.status, style="EventField.TLabel").grid(
            row=3, column=0, sticky="w", pady=(5, 1)
        )
        self.last_event = tk.StringVar(master=self)
        self.action = tk.StringVar(master=self)
        self.event_label = ttk.Label(self, textvariable=self.last_event, style="EventField.TLabel")
        self.event_label.grid(row=4, column=0, sticky="w")
        self.action_label = ttk.Label(self, textvariable=self.action, style="EventField.TLabel")
        self.action_label.grid(row=5, column=0, sticky="w")
        self.refresh()

    def _fit_canvas(self, event: tk.Event) -> None:
        minimum = self._minimum_canvas_height
        height = max(minimum, min(144, round(minimum + (event.width - 275) / 2)))
        if height != int(self.canvas.cget("height")):
            self.canvas.configure(height=height)
        for label in (self.event_label, self.action_label):
            label.configure(wraplength=max(1, event.width - 20))

    def refresh(self) -> None:
        state = self.vehicle.state
        speed = self.vehicle.speed_pixels_per_second if state is SimulationState.RUNNING else 0.0
        event = self.live.events.snapshot()
        for variable, value in (
            (self.sync, self.live.sync_status),
            (self.status, f"{state.value.title()}  |  {speed:g} px/s"),
            (self.last_event, f"Last: {event.last_accepted_event}"),
            (self.action, event.current_action),
        ):
            if variable.get() != value:
                variable.set(value)
        self.canvas.render(self.vehicle.snapshot())
