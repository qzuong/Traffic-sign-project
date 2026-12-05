"""Tkinter controls for opening and seeking recorded simulation sessions."""

from pathlib import Path
import tkinter as tk
from tkinter import ttk

from .history import RecordedSession, ReplayClock, saved_sessions


class ReplayPanel(ttk.Frame):
    def __init__(self, parent, on_open, on_render, on_live):
        super().__init__(parent)
        self.on_open, self.on_render = on_open, on_render
        self.clock: ReplayClock | None = None
        self.sessions = {}
        self.selection = tk.StringVar(master=self)
        self.message = tk.StringVar(master=self)
        self.position = tk.DoubleVar(master=self)
        self.time = tk.StringVar(master=self, value="0.00 s")
        self.columnconfigure(0, weight=1)

        controls = ttk.Frame(self)
        controls.grid(row=0, column=0, columnspan=2, sticky="ew")
        self.chooser = ttk.Combobox(controls, textvariable=self.selection, state="readonly", width=36)
        self.chooser.pack(side="left", padx=(0, 5))
        ttk.Button(controls, text="Open session", command=self.open).pack(side="left", padx=(0, 6))
        self.play = ttk.Button(controls, text="Play", command=self.resume)
        self.pause_button = ttk.Button(controls, text="Pause", command=self.pause)
        self.restart_button = ttk.Button(controls, text="Restart", command=self.restart)
        for button in (self.play, self.pause_button, self.restart_button):
            button.pack(side="left", padx=(0, 5))
        ttk.Button(controls, text="Return to Live", command=on_live).pack(side="left")
        self.timeline = ttk.Scale(self, from_=0, to=1, variable=self.position, command=self.seek)
        self.timeline.grid(row=1, column=0, sticky="ew", pady=(4, 0))
        ttk.Label(self, textvariable=self.time, width=20).grid(row=1, column=1, padx=(6, 0))
        ttk.Label(self, textvariable=self.message).grid(row=2, column=0, columnspan=2, sticky="w")
        self.sync()

    def list_sessions(self, directory: Path, active_path: Path | None = None) -> None:
        try:
            self.sessions = {label: path for label, path in saved_sessions(directory).items()
                             if path != active_path}
        except OSError:
            self.sessions = {}
            self.message.set("Could not read the history directory.")
        else:
            self.message.set("" if self.sessions else "No saved sessions.")
        choices = tuple(self.sessions)
        self.chooser.configure(values=choices)
        if choices and self.selection.get() not in self.sessions:
            self.selection.set(choices[0])

    def open(self) -> None:
        path = self.sessions.get(self.selection.get())
        if path is None:
            self.message.set("Choose a saved session.")
            return
        try:
            session = RecordedSession(path)
        except ValueError as exc:
            self.message.set(str(exc))
            return
        self.on_open()
        self.clock = ReplayClock(session)
        self.timeline.configure(to=session.duration or 1)
        self.message.set(session.outcome)
        self.sync()
        self.on_render()

    def resume(self) -> None:
        if self.clock is not None and self.clock.position < self.clock.session.duration:
            self.clock.playing = True
        self.sync()

    def pause(self) -> None:
        if self.clock is not None:
            self.clock.playing = False
        self.sync()

    def restart(self) -> None:
        if self.clock is not None:
            self.clock.seek(0)
            self.resume()
            self.on_render()

    def seek(self, value: str) -> None:
        if self.clock is not None:
            self.clock.playing = False
            self.clock.seek(float(value))
            self.sync()
            self.on_render()

    def sync(self) -> None:
        clock = self.clock
        loaded = clock is not None
        playing = loaded and clock.playing
        self.timeline.configure(state="normal" if loaded else "disabled")
        self.play.configure(state="normal" if loaded and not playing and clock.position < clock.session.duration
                            else "disabled", text="Resume" if loaded and clock.position else "Play")
        self.pause_button.configure(state="normal" if playing else "disabled")
        self.restart_button.configure(state="normal" if loaded else "disabled")
        if loaded:
            self.position.set(clock.position)
            self.time.set(f"{clock.position:.2f} / {clock.session.duration:.2f} s")
        else:
            self.position.set(0)
            self.time.set("0.00 s")
