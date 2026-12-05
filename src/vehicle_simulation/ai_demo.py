"""Run the virtual intersection with the real Demo 1.1 inference workers."""

from __future__ import annotations

from dataclasses import asdict, dataclass
import logging
import os
from pathlib import Path
import time
import tkinter as tk
from tkinter import ttk

import cv2
from PIL import Image, ImageTk

from ..traffic_sign_demo.alert_tracking import AlertTracks
from ..traffic_sign_demo.inference_service import DEFAULT_DEMO_DETECTOR, InferenceService
from ..traffic_sign_demo.simulation_events import JsonlSimulationPublisher, SimulationSession
from ..traffic_sign_demo.vision import DisplayFrame, InferenceResult, draw_overlay, overlay_rejection_reason
from .ai_scene import (
    HEIGHT, LAB_DISTANCES, RIGHT, ROUTES, SCENARIOS,
    SIGN_DISTANCE, SIGN_LAB, SPEED_APPROACH, STOP_LINE, STRAIGHT, WIDTH,
    IntersectionDrive, RoadCamera, RoadMarker, marker_face, sign_face, simulated_sign_face,
)
from .model import SimulationState
from .history import HistoryWriter, route_metadata
from .replay_panel import ReplayPanel
from .sign_registry import CONTROL_CLASS_IDS, SIGNS, SIGNS_BY_EVENT
from .road_canvas import RoadCanvas
from .road_world import WorldCamera, road_paths

PROJECT = Path(__file__).resolve().parents[2]
SIMULATION_RATE = .45
MAX_RESULT_AGE_MS = 2000
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class CameraSample:
    frame: DisplayFrame
    distance: float
    sign_box: tuple[int, int, int, int] | None
    marker: RoadMarker | None


class AiIntersectionApp:
    def __init__(
        self, root: tk.Tk, export_directory: Path | None = None, *,
        parent: tk.Misc | None = None, inference: InferenceService | None = None,
        activate: bool = True,
    ) -> None:
        self.root = root
        if parent is None:
            root.title("Traffic Sign Demo · AI Intersection")
            root.geometry("1140x610")
            root.minsize(875, 525)
            root.protocol("WM_DELETE_WINDOW", self.close)
        self.camera = RoadCamera()
        self.world_camera = WorldCamera(self.camera)
        cv2.setNumThreads(1)
        self._owns_inference = inference is None
        self.inference = inference if inference is not None else InferenceService(
            project_root=PROJECT, image_size=640, confidence=.25,
            detector=DEFAULT_DEMO_DETECTOR, preload_workers=True,
        )
        directory = export_directory or (
            Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "TrafficSignDemo" / "ai-simulation-events"
        )
        self.publisher = JsonlSimulationPublisher(directory)
        self.session = SimulationSession(self.publisher)
        self.history_directory = directory.parent / "simulation-history"
        self.recorder: HistoryWriter | None = None
        self.history_error = ""
        self.after_id: str | None = None
        self.closed = False
        self.photo = None
        self._build(root if parent is None else parent)
        self.reset()
        if activate:
            self.activate_mode()

    def _build(self, parent: tk.Misc) -> None:
        shell = ttk.Frame(parent, padding=12)
        shell.pack(fill="both", expand=True)
        shell.columnconfigure(0, weight=5, uniform="view")
        shell.columnconfigure(1, weight=3, uniform="view")
        shell.rowconfigure(2, weight=1)
        toolbar = ttk.Frame(shell)
        toolbar.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 10))
        toolbar.columnconfigure(0, weight=1)
        controls = ttk.Frame(toolbar)
        controls.grid(row=0, column=0, sticky="ew")
        ttk.Label(controls, text="Route / scenario").pack(side="left", padx=(0, 6))
        self.scenario = tk.StringVar(master=self.root, value="STOP")
        self.scenario_chooser = ttk.Combobox(controls, textvariable=self.scenario,
                               values=(*SCENARIOS, *ROUTES, SIGN_LAB, SPEED_APPROACH),
                               state="readonly", width=21)
        self.scenario_chooser.pack(side="left", padx=(0, 12))
        self.scenario_chooser.bind("<<ComboboxSelected>>", lambda _event: self.reset())
        self.buttons = {}
        for label, command in (("Start", self.start), ("Pause", self.pause),
                               ("Resume", self.resume), ("Reset", self.reset)):
            button = ttk.Button(controls, text=label, command=command)
            button.pack(side="left", padx=(0, 5))
            self.buttons[label] = button
        ttk.Button(controls, text="History", command=self.show_history).pack(side="left", padx=(0, 5))
        self.history_panel = ReplayPanel(toolbar, self.enter_replay, self.render_replay, self.return_to_live)
        self.sign_choices = {f"{sign.class_id:02d} · {sign.vietnamese_name}": sign for sign in SIGNS.values()}
        self.sign_choice = tk.StringVar(master=self.root)
        self.sign_chooser = ttk.Combobox(controls, textvariable=self.sign_choice, state="readonly", width=23)
        self.sign_chooser.bind("<<ComboboxSelected>>", lambda _event: self.reset())
        self.camera_heading = tk.StringVar(master=self.root, value="Latest analyzed camera frame")
        ttk.Label(shell, textvariable=self.camera_heading, font=("Segoe UI", 10, "bold")).grid(
            row=1, column=1, sticky="w", padx=(12, 0), pady=(0, 4))
        self.road_heading = tk.StringVar(master=self.root)
        ttk.Label(shell, textvariable=self.road_heading, wraplength=490,
                  font=("Segoe UI", 11, "bold")).grid(row=1, column=0, sticky="w", pady=(0, 4))
        video = ttk.Frame(shell)
        video.grid(row=2, column=1, sticky="nsew", padx=(12, 0))
        video.grid_propagate(False)
        video.columnconfigure(0, weight=1)
        video.rowconfigure(0, weight=1)
        self.camera_view = ttk.Label(video, anchor="center", background="#111827")
        self.camera_view.grid(sticky="nsew")
        log_frame = ttk.Frame(video)
        log_frame.columnconfigure(0, weight=1)
        log_frame.rowconfigure(0, weight=1)
        self.history_log_frame = log_frame
        self.history_log = tk.Listbox(log_frame, font=("Segoe UI", 10), activestyle="none")
        self.history_log.grid(sticky="nsew")
        scrollbar = ttk.Scrollbar(log_frame, command=self.history_log.yview)
        scrollbar.grid(row=0, column=1, sticky="ns")
        self.history_log.configure(yscrollcommand=scrollbar.set)
        self.shown_log = None
        self.canvas = RoadCanvas(shell)
        self.canvas.grid(row=2, column=0, sticky="nsew")
        follow = tk.BooleanVar(master=self.root, value=True)
        ttk.Checkbutton(controls, text="Follow car", variable=follow,
                        command=lambda: self.canvas.set_follow(follow.get())).pack(side="left", padx=6)
        self.prediction = tk.StringVar(master=self.root, value="Waiting for inference")
        self.status = tk.StringVar(master=self.root)
        self.recognized = tk.StringVar(master=self.root)
        self.action = tk.StringVar(master=self.root)
        ttk.Label(shell, textvariable=self.prediction, wraplength=310).grid(row=3, column=1, sticky="w", padx=(12, 0), pady=5)
        details = ttk.Frame(shell)
        details.grid(row=3, column=0, sticky="ew", pady=5)
        for variable in (self.recognized, self.action):
            ttk.Label(details, textvariable=variable, wraplength=540).pack(anchor="w")
        ttk.Label(shell, textvariable=self.status, font=("Segoe UI", 10, "bold")).grid(
            row=4, column=0, columnspan=2, sticky="w")
        self.camera_view.bind("<Configure>", lambda _event: self._paint())

    def reset(self) -> None:
        if self.history_panel.clock is not None:
            return
        self._discard_pending("simulation reset")
        self._finish_history("Interrupted · reset or route changed")
        scenario = self.scenario.get()
        plan = ROUTES.get(scenario)
        self.in_lab = scenario == SIGN_LAB
        self.lab_observations = 0
        speed_event = None
        expected_event = None
        self.approach_notice = ""
        if self.in_lab or scenario == SPEED_APPROACH:
            choices = tuple(label for label, sign in self.sign_choices.items()
                            if self.in_lab or sign.response == "set_limit")
            self.sign_chooser.configure(values=choices)
            self.sign_chooser.pack(side="right", padx=(4, 0))
            if self.sign_choice.get() not in choices:
                self.sign_choice.set(choices[0])
            sign = self.sign_choices[self.sign_choice.get()]
            self.faces = {scenario: simulated_sign_face(PROJECT, sign.class_id)}
            if not self.in_lab:
                speed_event = sign.decision.event_type
                if sign.class_id not in CONTROL_CLASS_IDS:
                    self.approach_notice = "Selected sign is informational only · vehicle control is unvalidated"
        else:
            self.sign_chooser.pack_forget()
            self.faces = ({marker.scene_sign: marker_face(PROJECT, marker) for marker in plan.markers}
                          if plan else {scenario: sign_face(PROJECT, scenario)})
            if plan is None:
                expected_event = SIGNS[SCENARIOS[scenario]].decision.event_type
        self.inference.invalidate("simulation reset")
        self.session.begin(self.inference.session_id)
        self.drive = IntersectionDrive(self.session.session_id, route_plan=plan, speed_event=speed_event,
                                       expected_event=expected_event)
        self._setup_world()
        self.tracks = AlertTracks()
        self.rejected_predictions: set[tuple[RoadMarker | None, int, str | None]] = set()
        self.sample: CameraSample | None = None
        self.frame_id = 0
        self.active = self.started = False
        self.history_error = ""
        self.history_last_sample = -1.
        self.history_actions = 0
        self.history_duplicates = set()
        self.last_tick = time.perf_counter()
        self.prediction.set("Waiting for inference")
        self.recognized.set("No confirmed event")
        self.action.set(self.approach_notice or "No confirmed event")
        self._preview()
        self._refresh()

    def start(self) -> None:
        if not self.started:
            self.active = self.started = True
            self.last_tick = time.perf_counter()
            self._start_history()
            self._record_state(force=True)
            self._refresh()

    def pause(self) -> None:
        if not self.active:
            return
        self.active = False
        self._discard_pending("simulation paused")
        self.inference.invalidate("simulation pause")
        self.session.rebind(self.inference.session_id)
        self.sample = None
        self._record_state(force=True)
        self._preview()
        self._refresh()

    def resume(self) -> None:
        if self.started and not self.active and not self._completed():
            self.active = True
            self.last_tick = time.perf_counter()
            self._record_state(force=True)
            self._refresh()

    def _tick(self) -> None:
        self.after_id = None
        if self.closed:
            return
        now = time.perf_counter()
        elapsed = now-self.last_tick
        delta = elapsed*SIMULATION_RATE
        self.last_tick = now
        if self.history_panel.clock is not None:
            clock = self.history_panel.clock
            if clock.playing:
                clock.advance(elapsed)
                self.history_panel.sync()
                self.render_replay()
            self.after_id = self.root.after(40, self._tick)
            return
        if self.active and all(worker["state"] == "ready" for worker in self.inference.worker_status.values()):
            result = self.inference.poll_result()
            if result is not None:
                self._observe_result(result, now)
            if not self.inference.status.startswith("AI Error:"):
                if not self.in_lab:
                    self.drive.step(delta, self._record_transition if self.recorder is not None else None)
                if self._completed():
                    self.active = False
                    self._discard_pending("simulation completed")
                    self._record_state(force=True)
                    self._finish_history("Completed")
                elif self.sample is None:
                    self._submit_frame()
                self._record_state()
        if self.active and self.inference.status.startswith("AI Error:") and self.recorder is not None:
            self._discard_pending("AI worker error")
            self._record_state(force=True)
            self._finish_history("Interrupted · AI worker error")
        self._refresh()
        self.after_id = self.root.after(40, self._tick)

    def _submit_frame(self) -> None:
        distance = self.drive.vehicle.distance_moved
        image, sign_box, marker = self._capture()
        timestamp = self.lab_observations * 160. if self.in_lab else self.drive.elapsed_seconds * 1000
        frame = DisplayFrame(self.inference.session_id, self.frame_id, timestamp,
                             WIDTH, HEIGHT, image)
        self.frame_id += 1
        self.sample = CameraSample(frame, distance, sign_box, marker)
        self.inference.submit(image, frame.frame_id, frame.timestamp_ms, copy_frame=False)

    def _observe_result(self, result: InferenceResult, now: float) -> None:
        sample = self.sample
        self.sample = None
        prediction = " · ".join(
            f"{d.cnn_class_name} (#{d.cnn_class_id})  YOLO {d.yolo_confidence:.0%}  CNN {d.cnn_score:.0%}"
            for d in result.detections[:3]
        ) or "No detections"
        if self.recorder is not None:
            self._history_record("prediction", label=prediction, frame_id=result.frame_id,
                                 capture_ms=result.timestamp_ms, inference_ms=result.elapsed_ms,
                                 detections=[dict(bbox=d.bbox, yolo_class=d.yolo_class_name,
                                                  yolo_class_id=d.yolo_class_id, yolo_score=d.yolo_confidence,
                                                  cnn_class=d.cnn_class_name, cnn_class_id=d.cnn_class_id,
                                                  cnn_score=d.cnn_score, veto=d.speech_veto)
                                             for d in result.detections])
        if sample is None:
            self._history_record("decision", label="Rejected · no pending inference frame",
                                 frame_id=result.frame_id, disposition="stale")
            return
        frame = sample.frame
        rejection = overlay_rejection_reason(result, frame.session_id, frame.frame_id, frame.timestamp_ms,
                                             now, MAX_RESULT_AGE_MS)
        if rejection is not None:
            self._history_record("decision", label=f"Rejected inference · {rejection}",
                                 frame_id=result.frame_id, disposition="stale")
            self.prediction.set("Inference result expired or mismatched")
            self._preview()
            return
        detections = result.detections
        if self.in_lab:
            self.lab_observations += 1
        self.camera_heading.set(f"Forward camera · analyzed frame {frame.frame_id}")
        rendered = draw_overlay(frame.image, detections, WIDTH, HEIGHT) if detections else frame.image
        self._show(rendered)
        self.prediction.set(prediction)
        if self.drive.continuous and sample.marker is not self.drive.next_marker:
            if detections:
                self._history_record("decision", label="Rejected inference · road marker changed",
                                     frame_id=frame.frame_id, disposition="stale")
            return
        for track in self.tracks.update(frame, detections, now):
            marker = sample.marker
            if not self.in_lab and track.confirmed is not None:
                prediction = SIGNS[track.confirmed].decision.event_type
                reason = self.drive.recognition_rejection(track.confirmed, prediction)
                if reason is not None:
                    key = marker, track.confirmed, track.speech_block
                    status = "withheld" if track.speech_block else "confirmed"
                    if key not in self.rejected_predictions:
                        self.rejected_predictions.add(key)
                        logger.info("Route %s, frame %d: %s (%s) rejected: %s",
                                    self.scenario.get(), frame.frame_id, prediction, status, reason)
                        self._history_record("decision", label=f"{prediction} · {status} · {reason}",
                                             frame_id=frame.frame_id, disposition="rejected",
                                             class_id=track.confirmed, track_id=track.id,
                                             recognition_status=status, evidence_block=track.speech_block)
                    self.recognized.set(f"AI result: {prediction} ({status}) · {reason}")
                    if self.drive.pending is None:
                        self.action.set(reason)
                    continue
            event = self.session.observe(frame, track)
            if (event is None and self.recorder is not None and track.simulation_session == self.session.session_id
                    and track.confirmed is not None and track.id not in self.history_duplicates):
                self.history_duplicates.add(track.id)
                self._history_record("decision", label=f"Duplicate · track {track.id} already recorded",
                                     frame_id=frame.frame_id, track_id=track.id, disposition="duplicate")
            if event is not None:
                self.recognized.set(f"AI event: {event.event_type} ({event.decision_status})")
                if self.in_lab:
                    self._record_decision(event, "observation only")
                    reason = ("Recognition only in Sign Lab" if event.class_id in CONTROL_CLASS_IDS
                              else "Informational only · vehicle control is unvalidated")
                    self.action.set(reason)
                    continue
                scheduled = self.drive.offer(event, sample.distance, sample.sign_box, sample.marker)
                self._record_decision(event, "queued" if scheduled else self.drive.rejection_reason)
                if marker is not None and not scheduled:
                    logger.info("Route %s, frame %d: %s (%s) did not pass the action gate at %s.",
                                self.scenario.get(), frame.frame_id, event.event_type,
                                event.decision_status, marker.segment)
                if scheduled:
                    self.action.set(f"{event.event_type} confirmed · awaiting road marker")
                elif self.drive.pending is None and (self.drive.continuous or self.drive.applied is None):
                    self.action.set(f"{event.event_type} · {event.decision_status}, no action")

    def _history_time(self) -> float:
        return self.lab_observations*.16 if self.in_lab else self.drive.elapsed_seconds

    def _start_history(self) -> None:
        if self.history_panel.winfo_ismapped():
            self.history_panel.grid_remove()
        try:
            route = route_metadata(self.drive.vehicle.route, self.drive.route_plan,
                                   self.drive.vehicle.meters_per_pixel, self.drive.speed_event,
                                   self.sign_choices[self.sign_choice.get()].class_id if self.in_lab else None)
            self.recorder = HistoryWriter(self.history_directory, self.session.session_id,
                                          self.scenario.get(), route)
        except (OSError, ValueError) as exc:
            self._history_failed(exc)

    def _history_failed(self, exc: Exception) -> None:
        logger.warning("Simulation history could not be saved: %s", type(exc).__name__)
        self.history_error = "The active session could not be fully saved."
        if self.recorder is not None:
            try:
                self.recorder.close()
            except OSError:
                pass
            self.recorder = None

    def _history_record(self, kind: str, seconds: float | None = None, **fields) -> None:
        if self.recorder is not None:
            try:
                self.recorder.record(kind, self._history_time() if seconds is None else seconds, **fields)
            except (OSError, ValueError) as exc:
                self._history_failed(exc)

    def _discard_pending(self, reason: str) -> None:
        if self.recorder is not None and self.sample is not None:
            self._history_record("decision", label=f"Invalidated request · {reason}",
                                 frame_id=self.sample.frame.frame_id, disposition="invalidated")

    def _record_decision(self, event, decision: str) -> None:
        if self.recorder is not None:
            suffix = event.decision_status
            if decision != suffix:
                suffix += f" · {decision}"
            self._history_record("decision", label=f"{event.event_type} · {suffix}",
                                 disposition=decision, event=asdict(event))

    def _record_transition(self, seconds: float) -> None:
        if len(self.drive.actions) > self.history_actions:
            action = self.drive.actions[-1]
            self.history_actions += 1
            self._history_record("action", seconds, label=f"Applied · {action.event.event_type}",
                                 event_id=action.event.event_id, event_type=action.event.event_type,
                                 distance=action.distance, speed_limit_kmh=action.speed_limit, branch=action.branch)
        self._record_state(seconds, force=True)

    def _record_state(self, seconds: float | None = None, *, force: bool = False) -> None:
        if self.recorder is None:
            return
        seconds = self._history_time() if seconds is None else seconds
        if not force and seconds-self.history_last_sample < .05:
            return
        self.history_last_sample = seconds
        drive, vehicle = self.drive, self.drive.vehicle
        snapshot = vehicle.snapshot()
        ready = (not self.inference.status.startswith("AI Error:")
                 and all(worker["state"] == "ready" for worker in self.inference.worker_status.values()))
        moving = (self.active and ready and not self.in_lab and not drive.waiting
                  and vehicle.state is SimulationState.RUNNING)
        action = self.approach_notice or drive.events.snapshot().current_action
        if drive.pending:
            action = f"Awaiting marker · {drive.pending.event_type}"
        elif drive.applied:
            action = f"Applied {drive.applied.event_type} · {action}"
        movement = ("Complete" if self._completed() else "Paused" if not self.active
                    else "Waiting for AI workers" if not ready
                    else "Sign Lab" if self.in_lab else "Waiting for sign" if drive.waiting
                    else "Stopped at stop line" if drive.events.stop_active else "Driving")
        marker = drive.next_marker
        self._history_record("state", seconds, x=snapshot.position.x, y=snapshot.position.y,
                             heading=snapshot.heading_degrees, state=snapshot.state.value,
                             distance=snapshot.distance_moved, remaining=snapshot.remaining_distance,
                             speed_kmh=vehicle.speed_kmh if moving else 0, limit_kmh=vehicle.speed_limit_kmh,
                             waiting=drive.waiting, stop=drive.events.stop_active, active=self.active,
                             segment=marker.segment if marker else "", movement=movement, action=action,
                             branch=drive.branch)

    def _finish_history(self, outcome: str) -> None:
        if self.recorder is not None:
            self._history_record("outcome", label=outcome)
            if self.recorder is not None:
                try:
                    self.recorder.close()
                except OSError as exc:
                    self._history_failed(exc)
                self.recorder = None
            if not self.closed and self.history_panel.winfo_ismapped():
                self.show_history()

    def show_history(self) -> None:
        panel = self.history_panel
        panel.grid(row=1, column=0, sticky="ew", pady=(5, 0))
        panel.list_sessions(self.history_directory, self.recorder.path if self.recorder else None)
        if self.history_error:
            panel.message.set(self.history_error)

    def enter_replay(self) -> None:
        if self.active:
            self.pause()
        self.scenario_chooser.configure(state="disabled")
        self.sign_chooser.configure(state="disabled")
        for button in self.buttons.values():
            button.configure(state="disabled")
        self.camera_heading.set("Recorded results · camera images were not saved")
        self.camera_view.grid_remove()
        self.history_log_frame.grid(row=0, column=0, sticky="nsew")
        self.history_log.delete(0, tk.END)
        self.shown_log = None
        self.last_tick = time.perf_counter()

    def render_replay(self) -> None:
        clock = self.history_panel.clock
        session, seconds = clock.session, clock.position
        if self.shown_log is None:
            scenario = session.header["route_name"]
            metadata = session.header["route"]
            class_id = metadata.get("lab_class_id")
            if session.plan:
                markers = session.plan.markers
                faces = {m.scene_sign: marker_face(PROJECT, m) for m in markers
                         if m.applicable_event in SIGNS_BY_EVENT}
            else:
                sign = SIGNS.get(class_id) or SIGNS.get(SCENARIOS.get(scenario))
                if sign is None and metadata.get("speed_event"):
                    sign = next((s for s in SIGNS.values() if s.decision.event_type==metadata["speed_event"]), None)
                markers = (self._single_marker(scenario, sign.decision.event_type),) if sign else ()
                faces = {scenario: simulated_sign_face(PROJECT, sign.class_id)} if sign else {}
            self.canvas.set_world(session.road, road_paths(session.road, session.plan, RIGHT if
                                  not session.plan and session.road.points == STRAIGHT.points else None), markers, faces)
        row = session.at("state", seconds)
        self.canvas.render(session.snapshot(seconds), waiting=row["waiting"])
        heading = session.header["route_name"]
        if row["segment"]:
            heading += f" · {row['segment']}"
        self.road_heading.set(f"Replay · {heading}")
        scale = session.header["route"]["meters_per_pixel"]
        limit = f"{row['limit_kmh']:g} km/h" if row["limit_kmh"] is not None else "none"
        distance = row["distance"]*scale
        total = (row["distance"]+row["remaining"])*scale
        self.status.set(f"Replay · {row['movement']}  |  {row['speed_kmh']:.1f} km/h  |  "
                        f"Limit {limit}  |  {distance:.1f} / {total:.1f} m")
        prediction = session.at("prediction", seconds)
        decision = session.at("decision", seconds)
        self.prediction.set(f"Recorded · {prediction['label']}" if prediction else "No recorded prediction yet")
        action = session.at("action", seconds)
        self.recognized.set(decision["label"] if decision else "No recorded decision yet")
        self.action.set(row["action"] if action or row["action"] != "No event action" else "No recorded action yet")
        end = session.log_length_at(seconds)
        previous = self.shown_log or 0
        if end < previous:
            self.history_log.delete(end, tk.END)
        elif end > previous:
            lines = [f"{entry['t']:7.2f} s   {entry['label']}" for entry in session.log[previous:end]]
            self.history_log.insert(tk.END, *lines)
        if end != previous:
            self.history_log.see(tk.END)
        self.shown_log = end

    def return_to_live(self) -> None:
        panel = self.history_panel
        was_replaying = panel.clock is not None
        panel.clock = None
        panel.grid_remove()
        if was_replaying:
            self.session.rebind(self.inference.session_id)
            self.history_log_frame.grid_remove()
            self.camera_view.grid()
            self.camera_heading.set("Latest analyzed camera frame")
            self.scenario_chooser.configure(state="readonly")
            self.sign_chooser.configure(state="readonly")
            self._setup_world()
            self.prediction.set("Resume live inference to refresh predictions")
            last = self.session.last_event
            self.recognized.set(f"AI event: {last.event_type} ({last.decision_status})" if last else "No confirmed event")
            self.action.set(self.approach_notice or "No confirmed event")
            self._preview()
            self._refresh()

    @staticmethod
    def _single_marker(scenario, event):
        distance = STOP_LINE if event == "STOP_SIGN" else SIGN_DISTANCE
        return RoadMarker(scenario, event, 0, distance)

    def _setup_world(self):
        plan = self.drive.route_plan
        self.world_road = plan.road if plan else STRAIGHT
        self.world_paths = road_paths(self.world_road, plan, RIGHT)
        self.single_marker = self._single_marker(
            self.scenario.get(), self.drive.expected_event or "Observation")
        markers = plan.markers if plan else (self.single_marker,)
        self.canvas.set_world(self.world_road, self.world_paths, markers, self.faces)
        self.world_camera.trees = self.canvas.trees

    def _capture(self):
        marker = self.drive.next_marker
        if self.in_lab:
            pose = LAB_DISTANCES[min(self.lab_observations, len(LAB_DISTANCES)-1)]
            image, box = self.camera.capture_lab(pose, self.faces[SIGN_LAB])
        else:
            visible = marker if self.drive.continuous else self.single_marker
            face = self.faces[visible.scene_sign] if visible else None
            image, box = self.world_camera.capture(self.drive.vehicle.snapshot(), self.world_road,
                                                    self.world_paths, visible, face,
                                                    individual=not self.drive.continuous)
        return image, box, marker if box is not None else None

    def _completed(self) -> bool:
        if self.in_lab:
            return self.lab_observations >= len(LAB_DISTANCES)
        return self.drive.vehicle.state is SimulationState.COMPLETED

    def _preview(self) -> None:
        self.camera_heading.set("Forward camera · preview")
        self._show(self._capture()[0])

    def _show(self, bgr) -> None:
        self.image = Image.fromarray(cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB))
        self._paint()

    def _paint(self) -> None:
        size = self.camera_view.winfo_width(), self.camera_view.winfo_height()
        if min(size) < 2:
            return
        view = self.image.copy()
        view.thumbnail(size, Image.Resampling.BILINEAR)
        if self.photo is None or (self.photo.width(), self.photo.height()) != view.size:
            self.photo = ImageTk.PhotoImage(view, master=self.root)
            self.camera_view.configure(image=self.photo)
        else:
            self.photo.paste(view)

    def _refresh(self) -> None:
        drive = self.drive
        vehicle = drive.vehicle
        self.canvas.render(vehicle.snapshot(), waiting=drive.waiting)
        ready = all(worker["state"] == "ready" for worker in self.inference.worker_status.values())
        speed = vehicle.speed_kmh if (
            self.active and ready and not self.in_lab and not drive.waiting
            and vehicle.state is SimulationState.RUNNING
        ) else 0
        if self.inference.status.startswith("AI Error:"):
            status = self.inference.status
        elif not ready:
            status = "Loading YOLO and CNN"
        elif self.in_lab:
            status = f"Sign Lab · {self.lab_observations}/{len(LAB_DISTANCES)} camera views analyzed"
        elif self.active and drive.waiting:
            status = "At marker · waiting for a matching confirmed sign"
        elif self.active:
            status = "Driving" if speed else "Stopped at stop line"
        else:
            status = "Complete" if vehicle.state is SimulationState.COMPLETED else (
                "Paused" if self.started else "Ready"
            )
        plan = drive.route_plan
        marker = drive.next_marker
        segment = (marker.segment if marker else (
            "Route complete" if vehicle.state is SimulationState.COMPLETED else "Exit segment"))
        heading = f"{self.scenario.get()} · {segment}" if plan else self.scenario.get()
        if self.road_heading.get() != heading:
            self.road_heading.set(heading)
        route_length = plan.right_route.length if plan and plan.right_route else vehicle.route.length
        scale = vehicle.meters_per_pixel
        progress = f"{vehicle.distance_moved * scale:.1f} / {route_length * scale:.1f} m"
        if plan:
            progress += f"  |  {len(drive.actions)}/{len(plan.markers)} markers"
        limit = vehicle.speed_limit_kmh
        limit_text = f"{limit:g} km/h" if limit is not None else "none"
        self.status.set(f"{status}  |  {speed:.1f} km/h  |  Limit {limit_text}  |  {progress}")
        if self.history_error:
            self.status.set(f"{self.status.get()}  |  {self.history_error}")
        if drive.pending:
            self.action.set(f"{drive.pending.event_type} confirmed · awaiting road marker")
        elif drive.applied:
            event = drive.events.snapshot()
            action = f"Decelerating toward {limit:g} km/h" if limit is not None and speed > limit + 1e-6 else event.current_action
            self.action.set(f"{drive.applied.event_type} applied · {action}")
        self.buttons["Start"].configure(state="disabled" if self.started else "normal")
        self.buttons["Pause"].configure(state="normal" if self.active else "disabled")
        resumable = self.started and not self.active and not self._completed()
        self.buttons["Resume"].configure(state="normal" if resumable else "disabled")

    def _cancel_tick(self) -> None:
        if self.after_id is not None:
            self.root.after_cancel(self.after_id)
            self.after_id = None

    def suspend_mode(self) -> None:
        self._cancel_tick()
        if self.history_panel.clock is not None:
            self.history_panel.pause()
            return
        if self.active:
            self.pause()
        else:
            self.inference.invalidate("simulation tab hidden")
            self.session.rebind(self.inference.session_id)
            self.sample = None

    def activate_mode(self) -> None:
        if self.after_id is None and not self.closed:
            if self.history_panel.clock is None:
                self.session.rebind(self.inference.session_id)
            self.last_tick = time.perf_counter()
            self._tick()

    def dispose(self) -> None:
        if self.closed:
            return
        self.closed = True
        self._cancel_tick()
        self._discard_pending("application closed")
        if self.recorder is not None:
            self.active = False
            self._record_state(force=True)
            self._finish_history("Interrupted · application closed")
        if self._owns_inference:
            self.inference.close()
        self.publisher.close()

    def close(self) -> None:
        self.dispose()
        self._finish_close(time.monotonic()+2)

    def _finish_close(self, deadline: float) -> None:
        if self.publisher.done.is_set() or time.monotonic() >= deadline:
            self.root.destroy()
        else:
            self.root.after(25, self._finish_close, deadline)


def main() -> None:
    root = tk.Tk()
    AiIntersectionApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
