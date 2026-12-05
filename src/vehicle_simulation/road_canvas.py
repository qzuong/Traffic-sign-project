"""Top-down map for live and recorded AI simulation."""

from __future__ import annotations

import math
import tkinter as tk

import cv2
from PIL import Image, ImageTk

from .ai_scene import STRAIGHT
from .road_world import ROAD_HALF_WIDTH, axes, marker_pose, roadside_trees


class RoadCanvas(tk.Canvas):
    def __init__(self, parent):
        super().__init__(parent, background="#345748", highlightthickness=0, width=320, height=260)
        self.route = STRAIGHT
        self.paths, self.markers, self.trees = (), (), ()
        self._snapshot = None
        self._center = None
        self.available_signs = {}
        self.follow = True
        self.waiting = False
        self.scale = 1.
        self.bind("<Configure>", self._redraw)

    def set_world(self, road, paths, markers, faces):
        self.route, self.paths, self.markers = road, paths, markers
        self.trees = roadside_trees(paths)
        self.available_signs = {}
        for name, face in faces.items():
            icon = Image.fromarray(cv2.cvtColor(face, cv2.COLOR_BGRA2RGBA))
            icon.thumbnail((33, 33), Image.Resampling.LANCZOS)
            self.available_signs[name] = ImageTk.PhotoImage(icon, master=self)
        self._center = None
        self._redraw()

    def set_follow(self, follow):
        self.follow = follow
        self._center = None
        self._redraw()

    def render(self, snapshot, *, waiting=False):
        if snapshot != self._snapshot or waiting != self.waiting:
            self._snapshot = snapshot
            self.waiting = waiting
            self._redraw()

    def _redraw(self, _event=None):
        width, height = self.winfo_width(), self.winfo_height()
        if min(width, height) < 4 or not self.paths:
            return
        snap = self._snapshot
        if self.follow and snap:
            forward, _ = axes(snap.heading_degrees)
            target = (snap.position.x+forward[0]*53, snap.position.y+forward[1]*53)
            if self._center is None or math.dist(self._center, target) > 175:
                self._center = target
            else:
                self._center = tuple(x+(y-x)*.22 for x,y in zip(self._center,target))
            center = self._center
            self.scale = min(2.35, max(1.75, height/230))
        else:
            points = [p for path in self.paths for p in path]
            xs, ys = [p.x for p in points], [p.y for p in points]
            center = ((min(xs)+max(xs))/2,(min(ys)+max(ys))/2)
            self.scale = min((width-12)/(max(xs)-min(xs)+130),(height-12)/(max(ys)-min(ys)+130))
        scale = self.scale

        def view(x,y):
            return ((x-center[0])*scale+width/2,(y-center[1])*scale+height/2)

        self.delete("world")
        for point in self.trees:
            x,y = view(point.x,point.y)
            if -25 < x < width+25 and -25 < y < height+25:
                r = 6.8*scale
                self.create_oval(x-r+2,y-r+3,x+r+2,y+r+3,fill="#294639",outline="",tags="world")
                self.create_oval(x-r,y-r,x+r,y+r,fill="#5D8264",outline="#699471",tags="world")
        paths = [tuple(coord for p in path for coord in view(p.x,p.y)) for path in self.paths]
        for color, road_width in (("#ADAFA4", 2*ROAD_HALF_WIDTH+12),("#555C61",2*ROAD_HALF_WIDTH)):
            for coords in paths:
                self.create_line(*coords,fill=color,width=max(1,road_width*scale),
                                 capstyle=tk.ROUND,joinstyle=tk.ROUND,tags="world")
        for path in self.paths:
            for a,b in zip(path,path[1:]):
                _, normal = axes(math.degrees(math.atan2(b.y-a.y,b.x-a.x)))
                for offset,color,dash in ((-15,"#BEC4C3",None),(15,"#BEC4C3",None),(-5,"#DEC17E",(7,7))):
                    self.create_line(*view(a.x+normal[0]*offset,a.y+normal[1]*offset),
                                     *view(b.x+normal[0]*offset,b.y+normal[1]*offset),
                                     fill=color,width=max(1,scale*.6),dash=dash,tags="world")
        for marker in self.markers:
            center_point, pole = marker_pose(self.route,marker)
            x,y = view(pole.x,pole.y)
            if -70 < x < width+70 and -70 < y < height+70:
                face = self.available_signs.get(marker.scene_sign)
                if face:
                    self.create_oval(x-18,y-18,x+18,y+18,fill="#1F3331",outline="",tags="world")
                    self.create_image(x,y,image=face,tags="world")
                self.create_text(x,y+22,text=marker.scene_sign,fill="#F0F4EE",
                                 anchor="n",font=("Segoe UI",8,"bold"),tags="world")
            if marker.applicable_event=="STOP_SIGN":
                _, normal = axes(self.route.point_at(marker.distance)[1])
                self.create_line(*view(center_point.x-normal[0]*16,center_point.y-normal[1]*16),
                                 *view(center_point.x+normal[0]*16,center_point.y+normal[1]*16),
                                 fill="#FAF8EA",width=max(2,2*scale),tags="world")
        if snap:
            if self.waiting:
                x, y = view(snap.position.x, snap.position.y)
                radius = max(17, 12 * scale)
                self.create_oval(x-radius, y-radius, x+radius, y+radius, outline="#FFE4A0",
                                 width=2, dash=(4, 3), tags=("world", "waiting"))
            self._place_car(snap, view)
        self.create_text(20,height-22,text="FOLLOW" if self.follow else "ROUTE OVERVIEW",anchor="w",
                         fill="#E0ECE2",font=("Segoe UI",8,"bold"),tags=("world", "view-label"))
        x1, y1, x2, y2 = self.bbox("view-label")
        badge = self.create_rectangle(x1-8, y1-4, x2+8, y2+4,
                                      fill="#243D33", outline="", tags=("world", "view-badge"))
        self.tag_lower(badge, "view-label")

    def _place_car(self,snap,view):
        x,y = view(snap.position.x,snap.position.y)
        f,r = axes(snap.heading_degrees)
        scale = max(self.scale,1.25)

        def shape(points,color,outline=""):
            screen = [coordinate for a,b in points for coordinate in (
                x+(a*f[0]+b*r[0])*scale,y+(a*f[1]+b*r[1])*scale)]
            self.create_polygon(*screen,fill=color,outline=outline,tags=("world","ego"))

        body = ((-9,-3),(-7,-4),(6,-4),(9,-2.7),(9,2.7),(6,4),(-7,4),(-9,3))
        shape(tuple((a-1,b+1) for a,b in body),"#303335")
        shape(body,"#FFB64B","#FFF1CA")
        shape(((-5,-3),(3,-3),(5,-2),(5,2),(3,3),(-5,3),(-7,2),(-7,-2)),"#344B56")
        shape(((-2,-2.6),(2,-2.6),(2,2.6),(-2,2.6)),"#F6A338")
        for side in (-1,1):
            shape(((7,side*2),(8.5,side*2),(8.5,side*2.7),(7,side*2.7)),"#FFF2BC")
            shape(((-8.5,side*2),(-7,side*2),(-7,side*3),(-8.5,side*3)),"#C13A30")
        shape(((13,-2.5),(17,0),(13,2.5)),"#FFDB93")
