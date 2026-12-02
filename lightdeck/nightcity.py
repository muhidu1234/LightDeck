"""LightDeck's Night City window: a side bar with pages, drawn on tkinter canvases (+ Pillow for glow).

Pages: Lights (every light, on/off, live colors) · Light settings (effect, colors, speed... for one light or
all) · Preview (every LED, live) · Effects (gallery with live samples) · Palettes (ready-made Night City
palettes + "My palettes" slots you can save, share and use on any light) · Wallpaper (the desktop
picture's colors on any light, any effect; mix effects in the same colors) · Settings (app options).
Everything is drawn on canvases so it can animate: rain and a skyline behind the pages, a glitching title,
sliding menu, pages that glitch in. The classic window is still there (Settings > Classic window);
it is also where splitting cables, LED counts, Wi-Fi lights and device recording live for now.
"""
import colorsys
import math
import os
import random
import subprocess
import sys
import time
import types
import webbrowser
import tkinter as tk
import tkinter.font as tkfont
from tkinter import colorchooser, messagebox, simpledialog

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageTk

import apps
import report
import startup
import tray
import wallpaper
from effect_base import (PALETTE_GROUPS, PALETTE_PRESETS, PALETTE_SLOTS, apply_palette, can_take_colors,
                         color_param, own_colors_chosen, palette_param, parse_share_code, share_code)
from engine import APP_DIR, DRIVERS_DIR, EFFECTS_DIR, FPS_MAX, FPS_MIN, GLOBAL, VERSION

NAVY, PANEL, CARD, CARD_HI, EDGE = "#060a1c", "#0b1230", "#0e1640", "#15205a", "#1f3a7a"
CYAN, BLUE, LAV, PINK, RED, WHITE, DIM = "#3ee0ff", "#2f6bff", "#a78bff", "#ff4f9a", "#ff3355", "#f2f6ff", "#8fa6e6"
OFF = "#3a4677"
SIDE, TICK = 210, 26
SLIDE_DIST, SLIDE_TIME = 48.0, 0.34        # page change: how far the new page glides in (px) and for how long (s)
PAGES = [("lights", "Lights"), ("settings", "Light settings"), ("preview", "Preview"), ("effects", "Effects"),
         ("palettes", "Palettes"), ("wallpaper", "Wallpaper"), ("app", "Settings")]


def rgb(h):
    return tuple(int(h[i:i + 2], 16) for i in (1, 3, 5))


def hexc(c):
    return "#%02x%02x%02x" % tuple(max(0, min(255, int(v))) for v in c)


def mix(a, b, t):
    return tuple(a[i] + (b[i] - a[i]) * t for i in range(3))


def chamfer(x, y, w, h, c=12):
    return [x, y, x + w - c, y, x + w, y + c, x + w, y + h, x + c, y + h, x, y + h - c]


NAVY_RGB, CARD_RGB = rgb(NAVY), rgb(CARD)


class NightCity:
    def __init__(self, root, engine):
        self.root = root
        self.engine = engine
        engine.start()
        fams = set(tkfont.families(root))
        self.font = "Bahnschrift" if "Bahnschrift" in fams else "Segoe UI"
        self.mono = "Consolas" if "Consolas" in fams else "Courier New"
        self.cache = {}
        self.page = "lights"
        self.target = GLOBAL
        self.n = 0
        self.leds = []            # live LEDs on the page: (core items, halo items, light key, last colors)
        self.gallery = []         # effect samples on the Effects page
        self.toggles = []
        self.slide = 0.0
        self.bars = []
        self.trans = None
        self.editing = None       # ready-made palette open in the Palettes page editor
        self._job = None
        self.hover_items = {}
        self.lights_sig = None
        self.save_timer = 0
        self.message = ""
        self.start = time.perf_counter()
        self.last_frame = self.start

        root.title(f"LightDeck {VERSION}")
        try:
            icon = APP_DIR / "lightdeck.ico"
            if icon.exists():
                root.iconbitmap(default=str(icon))
        except Exception:
            pass
        root.configure(bg=NAVY)
        root.geometry("1280x820")
        root.minsize(1100, 700)
        root.protocol("WM_DELETE_WINDOW", self.on_close)

        self.side = tk.Canvas(root, width=SIDE, bg=PANEL, highlightthickness=0)
        self.side.place(x=0, y=0, width=SIDE, relheight=1, height=-TICK)
        self.tick = tk.Canvas(root, height=TICK, bg="#050916", highlightthickness=0)
        self.tick.place(x=0, rely=1, y=-TICK, relwidth=1, height=TICK)
        self.view = tk.Canvas(root, bg=NAVY, highlightthickness=0, yscrollincrement=24)
        self.view.place(x=SIDE, y=0, relwidth=1, width=-SIDE, relheight=1, height=-TICK)
        self.view.bind("<Configure>", self.on_resize)
        self.view.bind_all("<MouseWheel>", self.on_wheel)
        self.vw, self.vh = 1070, 794
        self.top = 0.0
        self.build_side()
        self.build_ticker()
        self.build_backdrop()
        self.show("lights", instant=True)
        engine.scan_wallpaper(force=False)       # wallpaper colors ready for the Wallpaper page (background)
        startup.refresh()
        self.background = tray.Background(self, APP_DIR / "lightdeck.ico" if (APP_DIR / "lightdeck.ico").exists() else "")
        if startup.started_by_windows():
            if engine.cfg.get("background", True):
                self.background.hide()           # straight to the icon next to the clock
            else:
                root.iconify()
        self.frame()
        self.slow()

    # ================= small helpers =================
    def uid(self):
        self.n += 1
        return f"w{self.n}"

    def f(self, size, bold=False):
        return (self.font, size, "bold" if bold else "normal")

    def text(self, x, y, s, size=11, color=WHITE, anchor="w", bold=False, width=0, tags=()):
        return self.view.create_text(x, y, text=s, anchor=anchor, fill=color, font=self.f(size, bold),
                                     width=width or 0, tags=("page",) + tuple(tags))

    def bind_click(self, tag, fn, hover=None):
        v = self.view
        v.tag_bind(tag, "<Button-1>", lambda e: fn())
        v.tag_bind(tag, "<Enter>", lambda e: (v.config(cursor="hand2"), hover and hover(True)))
        v.tag_bind(tag, "<Leave>", lambda e: (v.config(cursor=""), hover and hover(False)))

    def card(self, x, y, w, h, tags=(), pulse=True, fill=CARD):
        v = self.view
        poly = v.create_polygon(chamfer(x, y, w, h, 14), fill=fill, outline=EDGE, tags=("page",) + tuple(tags))
        if pulse:
            v.create_rectangle(x, y + 3, x + 3, y + h - 14, fill=PINK, outline="", tags=("page", "pulse") + tuple(tags))
        return poly

    def button(self, x, y, label, cmd, accent=False, small=False):
        """A chamfered button; returns its width."""
        v, tag = self.view, self.uid()
        w = int(len(label) * (7 if small else 8.2)) + (22 if small else 30)
        h = 26 if small else 32
        fill, fg = (PINK, NAVY) if accent else (CARD_HI, WHITE)
        poly = v.create_polygon(chamfer(x, y, w, h, 8), fill=fill, outline=PINK if accent else EDGE,
                                tags=("page", tag))
        v.create_text(x + w / 2, y + h / 2, text=label, fill=fg, font=self.f(9 if small else 10), tags=("page", tag))

        def hover(on):
            v.itemconfig(poly, outline=CYAN if on else (PINK if accent else EDGE),
                         fill=(PINK if accent else ("#1d2c74" if on else CARD_HI)))
        self.bind_click(tag, cmd, hover)
        return w

    def chip(self, x, y, label, selected, cmd):
        v, tag = self.view, self.uid()
        w = int(len(label) * 7.6) + 24
        rect = v.create_rectangle(x, y, x + w, y + 28, fill=PINK if selected else CARD, outline=PINK if selected else EDGE,
                                  tags=("page", tag))
        v.create_text(x + w / 2, y + 14, text=label, fill=NAVY if selected else DIM, font=self.f(10), tags=("page", tag))
        if not selected:
            self.bind_click(tag, cmd, lambda on: v.itemconfig(rect, outline=CYAN if on else EDGE))
        return w

    def chips(self, x, y, labels, selected, cmd, width):
        """A wrapping row of chips. Returns the y below them."""
        cx, cy = x, y
        for lab in labels:
            w = int(len(lab) * 7.6) + 24
            if cx + w > x + width and cx > x:
                cx, cy = x, cy + 36
            self.chip(cx, cy, lab, lab == selected, lambda lab=lab: cmd(lab))
            cx += w + 8
        return cy + 36

    def slider(self, x, y, w, lo, hi, step, value, on_change, fmt=str):
        v, tag = self.view, self.uid()
        v.create_line(x, y, x + w, y, fill=EDGE, width=4, tags=("page", tag))
        fill = v.create_line(x, y, x, y, fill=PINK, width=4, tags="page")
        knob = v.create_polygon(0, 0, 0, 0, fill=WHITE, outline=PINK, width=2, tags=("page", tag))
        lbl = v.create_text(x + w + 16, y, text="", anchor="w", fill=WHITE, font=self.f(10), tags="page")
        is_int = float(step).is_integer()

        def place(val):
            f = 0 if hi == lo else (val - lo) / (hi - lo)
            kx = x + f * w + self.slide_offset()
            ox = self.slide_offset()
            v.coords(fill, x + ox, y, kx, y)
            v.coords(knob, kx, y - 10, kx + 9, y, kx, y + 10, kx - 9, y)
            v.itemconfig(lbl, text=fmt(int(val) if is_int else round(val, 3)))

        def drag(e):
            f = max(0.0, min(1.0, (v.canvasx(e.x) - x - self.slide_offset()) / w))
            val = lo + round(f * (hi - lo) / step) * step
            val = int(val) if is_int else round(val, 3)
            place(val)
            on_change(val)

        for ev in ("<Button-1>", "<B1-Motion>"):
            v.tag_bind(tag, ev, drag)
        v.tag_bind(tag, "<Enter>", lambda e: v.config(cursor="sb_h_double_arrow"))
        v.tag_bind(tag, "<Leave>", lambda e: v.config(cursor=""))
        place(value)

    def slide_offset(self):
        return self.slide

    def toggle(self, x, y, on, on_change):
        v, tag = self.view, self.uid()
        bg = v.create_rectangle(x, y, x + 46, y + 22, fill=PINK if on else EDGE, outline="", tags=("page", tag))
        knob = v.create_oval(0, 0, 0, 0, fill=WHITE, outline="", tags=("page", tag))
        t = {"bg": bg, "knob": knob, "x": x, "y": y, "pos": 1.0 if on else 0.0, "on": on}
        self.toggles.append(t)

        def click():
            t["on"] = not t["on"]
            on_change(t["on"])
        self.bind_click(tag, click)
        self.place_toggle(t)

    def place_toggle(self, t):
        ox = self.slide
        kx = t["x"] + ox + 11 + t["pos"] * 24
        self.view.coords(t["knob"], kx - 8, t["y"] + 3, kx + 8, t["y"] + 19)
        self.view.itemconfig(t["bg"], fill=hexc(mix(rgb(EDGE), rgb(PINK), t["pos"])))

    def strip(self, x, y, w, key, max_leds=None, h=14):
        """A row of live LEDs showing what light `key` shows right now (a soft halo behind each)."""
        prev = self.engine.preview.get(key) or []
        n = len(prev) or (max_leds or 30)
        if max_leds:
            n = min(n, max_leds)
        step = w / max(1, n)
        lw = max(2, min(16, step - 2))
        cores = []
        v = self.view
        for i in range(n):                         # one shape per LED: the fill is the LED, its wide border the glow
            cx = x + i * step + step / 2
            cores.append(v.create_rectangle(cx - lw / 2, y, cx + lw / 2, y + h, fill=OFF, outline=CARD, width=3,
                                            tags="page"))
        self.leds.append([cores, None, key, [None] * n])

    def glow_box(self, w, h, color):
        key = ("box", w, h, color)
        if key not in self.cache:
            pad = 18
            img = Image.new("RGBA", (w + 2 * pad, h + 2 * pad), (0, 0, 0, 0))
            ImageDraw.Draw(img).polygon(chamfer(pad, pad, w, h, 10), fill=rgb(color) + (190,))
            self.cache[key] = ImageTk.PhotoImage(img.filter(ImageFilter.GaussianBlur(9)))
        return self.cache[key]

    # ================= side bar, ticker, backdrop =================
    def build_side(self):
        s = self.side
        s.create_line(SIDE - 1, 0, SIDE - 1, 3000, fill=EDGE)
        self.title = [s.create_text(24, 42, text="LIGHTDECK", anchor="w", fill=c, font=self.f(21, True))
                      for c in (PINK, LAV, CYAN)]
        s.create_text(26, 70, text=f"// NIGHT CITY RGB  ·  {VERSION}", anchor="w", fill=PINK, font=self.f(9))
        self.nav_glow = s.create_image(0, 0, image=self.glow_box(170, 40, CYAN), anchor="nw")
        self.marker = s.create_rectangle(6, 112, 10, 152, fill=PINK, outline="")
        self.nav = {}
        for i, (key, label) in enumerate(PAGES):
            y = 112 + i * 52
            tag = f"nav{i}"
            poly = s.create_polygon(chamfer(18, y, 172, 40), fill="#14204d", outline="", tags=tag)
            txt = s.create_text(36, y + 20, text="◆  " + label, anchor="w", fill=DIM, font=self.f(11), tags=tag)
            self.nav[key] = {"poly": poly, "text": txt, "y": y, "dx": 0.0, "hover": False}
            s.tag_bind(tag, "<Button-1>", lambda e, k=key: self.show(k))
            s.tag_bind(tag, "<Enter>", lambda e, k=key: (self.nav[k].update(hover=True), s.config(cursor="hand2")))
            s.tag_bind(tag, "<Leave>", lambda e, k=key: (self.nav[k].update(hover=False), s.config(cursor="")))
        ly = 112 + len(PAGES) * 52 + 24                                       # status under the menu
        self.link_dot = s.create_oval(26, ly - 4, 34, ly + 4, fill=CYAN, outline="")
        self.link_text = s.create_text(42, ly, text="Connecting...", anchor="w", fill=DIM, font=self.f(9), width=150)
        for item in (self.link_dot, self.link_text):
            s.tag_bind(item, "<Button-1>", lambda e: self.show("app"))
            s.tag_bind(item, "<Enter>", lambda e: s.config(cursor="hand2"))
            s.tag_bind(item, "<Leave>", lambda e: s.config(cursor=""))
        self.fps_text = s.create_text(26, ly + 24, text="", anchor="w", fill=LAV, font=(self.mono, 9))

    def build_ticker(self):
        t = self.tick
        t.create_line(0, 0, 4000, 0, fill=PINK)
        self.tick_text = t.create_text(1300, TICK / 2, text=self.ticker_text(), anchor="w", fill=CYAN,
                                       font=(self.mono, 9))

    def build_backdrop(self):
        """The city behind the pages. Painted once as ONE picture (skyline, lit windows, neon haze, screen
        lines): redrawing one picture is far cheaper for Windows than hundreds of little shapes. Only the
        rain and a handful of flickering windows are separate shapes."""
        v = self.view
        v.delete("bg")
        self.windows, self.drops = [], []
        w, h = max(200, self.vw), max(200, self.vh)
        rnd = random.Random(7)
        img = Image.new("RGB", (w, h), NAVY_RGB)
        d = ImageDraw.Draw(img)
        for y in range(h):                                                    # a little lighter toward the horizon
            f = max(0.0, (y / h - .45) / .55)
            d.line([(0, y), (w, y)], fill=tuple(int(c) for c in mix(NAVY_RGB, (16, 24, 70), f * .8)))
        haze = Image.new("RGB", (w, h), (0, 0, 0))                            # neon glow behind the skyline
        hd = ImageDraw.Draw(haze)
        hd.ellipse((-w * .1, h * .62, w * .55, h * 1.15), fill=(70, 20, 60))
        hd.ellipse((w * .45, h * .58, w * 1.1, h * 1.12), fill=(10, 50, 80))
        img = ImageChops.add(img, haze.filter(ImageFilter.GaussianBlur(60)))
        d = ImageDraw.Draw(img)
        x, lit = 0, []
        while x < w:
            bw, bh = rnd.randint(30, 90), rnd.randint(70, int(h * .38))
            d.rectangle((x, h - bh, x + bw, h), fill=(10, 18, 54))
            d.line([(x, h - bh), (x + bw, h - bh)], fill=(26, 44, 110))
            for _ in range(bw * bh // 600):
                wx, wy = x + rnd.randint(4, bw - 8), h - bh + rnd.randint(6, bh - 10)
                col = rnd.choice([(28, 95, 117), (106, 37, 80), (43, 58, 138), (10, 18, 54)])
                d.rectangle((wx, wy, wx + 3, wy + 2), fill=col)
                lit.append((wx, wy, col))
            x += bw + 4
        for y in range(0, h, 4):                                              # screen lines
            d.line([(0, y), (w, y)], fill=tuple(int(c * .82) for c in img.getpixel((min(w - 1, 5), y))))
        self.backdrop = ImageTk.PhotoImage(img)
        v.create_image(0, 0, image=self.backdrop, anchor="nw", tags=("bg", "fixed"))
        for wx, wy, col in rnd.sample(lit, min(14, len(lit))):                # a few windows flicker
            c = hexc(col if col != (10, 18, 54) else (106, 37, 80))
            item = v.create_rectangle(wx, wy, wx + 3, wy + 2, outline="", fill=c, tags=("bg", "fixed"))
            self.windows.append((item, c, rnd.random() * 40))
        for _ in range(int(w * h / 18000)):
            x, y, ln = random.uniform(0, w), random.uniform(0, h), random.uniform(10, 24)
            self.drops.append([v.create_line(x, y, x - 3, y + ln, fill="#22366e", tags="bg"), x, y, ln,
                               random.uniform(7, 13)])
        self.top = 0.0
        v.tag_lower("bg")

    def on_resize(self, e):
        if abs(e.width - self.vw) < 4 and abs(e.height - self.vh) < 4:
            return
        self.vw, self.vh = e.width, e.height
        if getattr(self, "_resize_job", None):
            self.root.after_cancel(self._resize_job)

        def redo():
            self._resize_job = None
            self.build_backdrop()
            self.show(self.page, instant=True, keep_scroll=True)
        self._resize_job = self.root.after(150, redo)

    def on_wheel(self, e):
        if self.page_h > self.vh:
            self.view.yview_scroll(int(-e.delta / 120) * 2, "units")

    # ================= pages =================
    def show(self, page, instant=False, keep_scroll=False):
        v = self.view
        y_frac = v.yview()[0] if keep_scroll else 0.0
        if page != self.page and not getattr(self, "_keep_message", False):
            self.message = ""                    # a notice belongs to the page it was shown on
            self.editing = None
        self._keep_message = False
        self.page = page
        v.delete("page")
        self.leds, self.gallery, self.toggles = [], [], []
        self.slide = 0.0
        self.x0 = 34
        self.cw = min(self.vw - 68, 1000)
        y = getattr(self, "page_" + page)()
        self.page_h = max(self.vh, int(y + 40))
        v.configure(scrollregion=(0, 0, self.vw, self.page_h))
        v.yview_moveto(y_frac)
        for k, b in self.nav.items():
            on = k == page
            self.side.itemconfig(b["poly"], fill=CYAN if on else "#14204d")
            self.side.itemconfig(b["text"], fill=NAVY if on else DIM)
        for item in self.bars:
            v.delete(item)
        self.bars = []
        self.trans = None
        if not instant:
            # "scan wipe": the new page sits in place under a dark curtain, and a glowing cyan edge sweeps
            # left to right uncovering it (time-based, so it is equally smooth on any PC)
            top = v.canvasy(0)
            curtain = v.create_rectangle(0, top, self.vw + 40, top + self.vh, fill=NAVY, outline="")
            glow = v.create_line(-5, top, -5, top + self.vh, fill=LAV, width=8)
            edge = v.create_line(0, top, 0, top + self.vh, fill=CYAN, width=2)
            self.bars = [curtain, glow, edge]
            self.trans = time.perf_counter()
            self.frame_now()

    def rerender(self):
        self.show(self.page, instant=True, keep_scroll=True)

    def head(self, title, sub, y=34):
        t = self.text(self.x0, y, title, 17, WHITE, bold=True)
        x = self.view.bbox(t)[2] + 12
        self.text(x, y + 1, "// " + sub, 11, PINK)
        if self.message:
            self.text(self.x0, y + 26, self.message, 10, CYAN, width=self.cw)
            return y + 56
        return y + 34

    def target_name(self, target=None):
        target = self.target if target is None else target
        if target == GLOBAL:
            return "All lights"
        z = self.zone(target)
        return self.label(z) if z else target

    def label(self, z):
        """A light's name; lights with the same name (e.g. two RAM sticks) get their device's name added."""
        eng = self.engine
        name = eng.light_name(z)
        twins = [o for o in eng.zones if o.leds > 0 and eng.light_name(o) == name]
        if len(twins) > 1:
            dev = eng.display_name(z.device, z.device)
            name = f"{name} · {dev}" if dev != name else f"{name} {twins.index(z) + 1}"
            if [self.label_raw(o) for o in twins].count(name) > 1:
                name = f"{eng.light_name(z)} {twins.index(z) + 1}"
        return name

    def label_raw(self, z):
        eng = self.engine
        dev = eng.display_name(z.device, z.device)
        name = eng.light_name(z)
        return f"{name} · {dev}" if dev != name else name

    def zone(self, key):
        return next((z for z in self.engine.zones if z.key == key), None)

    def effect_text(self, z):
        eng = self.engine
        if not eng.is_enabled(z.key):
            return "Off"
        if eng.uses_own_effect(z.key):
            e = eng.get_effect(z.key)
            return e.name if e else "-"
        g = eng.get_effect(GLOBAL)
        return f"All lights · {g.name if g else '-'}"

    # ---------- Lights ----------
    def page_lights(self):
        eng = self.engine
        zones = [z for z in eng.zones if z.leds > 0]
        y = self.head("YOUR LIGHTS", f"{len(zones)} online" if zones else "looking for lights")
        x, w = self.x0, self.cw
        g = eng.get_effect(GLOBAL)
        tag = self.uid()
        self.card(x, y, w, 66, tags=(tag,), fill=CARD_HI)
        self.text(x + 24, y + 22, "ALL LIGHTS", 13, CYAN, bold=True, tags=(tag,))
        self.text(x + 24, y + 45, f"Effect: {g.name if g else '-'}  ·  click to change", 10, DIM, tags=(tag,))
        followers = [z for z in zones if not eng.uses_own_effect(z.key) and eng.is_enabled(z.key)] or zones
        if followers:
            self.strip(x + 380, y + 26, w - 420, max(followers, key=lambda z: z.leds).key, 40, 14)
        self.bind_click(tag, lambda: self.open_settings(GLOBAL))
        y += 86
        if not zones:
            self.text(x, y, eng.status or "Connecting to OpenRGB...", 11, DIM)
            return y + 30
        device = None
        for z in zones:
            if z.device != device:
                device = z.device
                self.text(x, y + 10, eng.display_name(device, device).upper(), 10, PINK, bold=True)
                y += 28
            on = eng.is_enabled(z.key)
            tag = self.uid()
            self.card(x, y, w, 54, tags=(tag,))
            self.text(x + 24, y + 27, eng.light_name(z), 12, WHITE if on else DIM, tags=(tag,), width=280)
            self.text(x + 316, y + 27, self.effect_text(z), 10, LAV if on else OFF, tags=(tag,), width=210)
            self.strip(x + 540, y + 20, max(40, w - 750), z.key, 30, 14)
            self.bind_click(tag, lambda k=z.key: self.open_settings(k))
            self.button(x + w - 186, y + 14, "Blink", lambda k=z.key: eng.identify_lights([k]), small=True)
            self.toggle(x + w - 70, y + 16, on, lambda val, k=z.key: (eng.set_enabled(k, val), self.root.after(250, self.rerender)))
            y += 62
        if eng.other_devices:
            y += 10
            self.text(x, y, f"Found, not controllable: {len(eng.other_devices)} device"
                            f"{'s' if len(eng.other_devices) != 1 else ''}. Open the classic window "
                            f"(Settings) to report one or record it for a new driver.", 10, DIM, width=w)
            y += 30
        return y

    def open_settings(self, target):
        self.target = target
        self.show("settings")

    # ---------- Light settings ----------
    def page_settings(self):
        eng = self.engine
        x, w = self.x0, self.cw
        y = self.head("LIGHT SETTINGS", self.target_name())
        zones = [z for z in eng.zones if z.leds > 0]
        if self.target != GLOBAL and not self.zone(self.target):
            self.target = GLOBAL
        # which light
        self.text(x, y + 6, "LIGHT", 9, LAV)
        names = ["All lights"] + [self.label(z) for z in zones]
        keys = [GLOBAL] + [z.key for z in zones]
        y = self.chips(x, y + 22, names, self.target_name(), lambda n: self.open_target(keys[names.index(n)]), w)
        target = self.target
        following = target != GLOBAL and not eng.uses_own_effect(target)
        y += 8
        # this light
        if target != GLOBAL:
            self.card(x, y, w, 64)
            self.text(x + 24, y + 32, "On", 11)
            self.toggle(x + 60, y + 21, eng.is_enabled(target), lambda val: eng.set_enabled(target, val))
            bx = x + 140
            bx += self.button(bx, y + 16, "Blink to find it", lambda: eng.identify_lights([target])) + 10
            bx += self.button(bx, y + 16, "Rename", self.rename_target) + 10
            z = self.zone(target)
            self.text(x + w - 24, y + 32, f"{getattr(z, 'lit', z.leds)} LEDs", 10, DIM, anchor="e")
            y += 80
        # live strip
        followers = [z for z in zones if not eng.uses_own_effect(z.key) and eng.is_enabled(z.key)] or zones
        live = target if target != GLOBAL else (max(followers, key=lambda z: z.leds).key if followers else None)
        if live:
            self.text(x, y + 4, "LIVE", 9, LAV)
            self.strip(x, y + 20, w, live, 80, 16)
            y += 52
        # effect
        self.card(x, y, w, 10, pulse=False)
        top_card = y
        self.text(x + 24, y + 24, "EFFECT", 9, LAV)
        opts = (["Follow All lights"] if target != GLOBAL else []) + eng.effect_names()
        eff = None if following else eng.get_effect(target)
        current = "Follow All lights" if following else (eff.name if eff else "")
        y = self.chips(x + 24, y + 40, opts, current, self.choose_effect, w - 48)
        if following:
            g = eng.get_effect(GLOBAL)
            self.text(x + 24, y + 4, f"Runs the All lights effect ({g.name if g else '-'}). Pick an effect above to "
                                     f"give this light its own.", 10, DIM, width=w - 48)
            y += 30
        elif eff is not None:
            if eff.description:
                d = self.text(x + 24, y + 6, eff.description, 10, DIM, width=w - 48, anchor="nw")
                y = self.view.bbox(d)[3] + 12
            self.button(x + 24, y, "Reset to default", lambda: (eng.reset_effect(target), self.rerender()), small=True)
            y += 40
            if can_take_colors(eff):                                       # wallpaper colors
                role = eng.wallpaper_role(target)
                wcols = eng.wallpaper_colors()
                self.text(x + 24, y + 10, "WALLPAPER COLORS", 9, LAV)
                if role:
                    ex = self.diamonds(x + 160, y + 1, wallpaper.for_role(wcols, role)[:6], 18, 4) + 8
                    self.text(ex, y + 10, f"following your wallpaper ({role.lower()}): they stay when you switch "
                                          f"effects", 9, CYAN)
                    y += 32
                    bx = x + 24
                    for r in wallpaper.ROLES:
                        if r != role:
                            bx += self.button(bx, y, r, lambda r=r: (eng.link_wallpaper(target, r), self.rerender()),
                                              small=True) + 8
                    self.button(bx, y, "Stop following", lambda: (eng.link_wallpaper(target, None), self.rerender()),
                                small=True)
                else:
                    if wcols:
                        self.diamonds(x + 160, y + 1, wcols[:6], 18, 4)
                    y += 32

                    def follow():
                        if not eng.wallpaper_colors():
                            eng.scan_wallpaper(force=False)
                            return self.say("Scanning your wallpaper... click again in a second.")
                        eng.link_wallpaper(target, "All colors")
                        self.rerender()
                    self.button(x + 24, y, "Use my wallpaper colors", follow, accent=True, small=True)
                y += 40
        self.resize_card(top_card, x, w, y - top_card)
        y += 16
        if eff is None or following:
            for err in eng.effect_errors:
                self.text(x, y, "⚠ " + err, 10, RED, width=w)
                y += 24
            return y
        # effect settings
        shown = [(k, p) for k, p in eff.params.items() if p.visible(eff.values)]
        self.controllers = {k for p in eff.params.values() for k in (p.show_if or {})}
        if shown:
            card_top = y
            self.card(x, y, w, 10, pulse=False)
            self.text(x + 24, y + 24, f"{eff.name.upper()} SETTINGS", 9, LAV)
            y += 48
            for key, p in shown:
                y = self.param_row(x + 24, y, w - 48, key, p, eff.values.get(key, p.default))
            self.resize_card(card_top, x, w, y - card_top + 6)
            y += 20
        for err in eng.effect_errors:
            self.text(x, y, "⚠ " + err, 10, RED, width=w)
            y += 24
        return y

    def resize_card(self, top, x, w, h):
        """Stretch the card that starts at `top` to its final height (cards are drawn before their content)."""
        v = self.view
        for item in v.find_withtag("page"):
            if v.type(item) == "polygon":
                c = v.coords(item)
                if len(c) == 12 and abs(c[1] - top) < .5 and abs(c[0] - x) < .5:
                    v.coords(item, *chamfer(x, top, w, h, 14))
                    v.tag_lower(item)
                    v.tag_lower("bg")
                    return

    def open_target(self, key):
        self.target = key
        self.show("settings", instant=True)

    def choose_effect(self, name):
        eng, target = self.engine, self.target
        if name == "Follow All lights":
            eng.set_override(target, False)
        else:
            if target != GLOBAL:
                eng.set_override(target, True)
            eng.set_effect(target, name)
        self.rerender()

    def rename_target(self):
        if self.target == GLOBAL:
            return
        z = self.zone(self.target)
        new = simpledialog.askstring("Rename", "New name (empty = original name):",
                                     initialvalue=self.engine.light_name(z), parent=self.root)
        if new is not None:
            self.engine.rename(z.key if z.part else z.hw_key, new)
            self.rerender()

    def set_value(self, key, value, target=None):
        """Change one effect setting of `target` (default: the light picked on Light settings)."""
        eng = self.engine
        target = self.target if target is None else target
        eff = eng.get_effect(target)
        if eff is not None and key in eff.values:
            eff.values[key] = value
            # picking your own colors on a light that follows the wallpaper: it stops following
            if eng.wallpaper_role(target) and own_colors_chosen(eff, key):
                eng.link_wallpaper(target, None)
                self.message = "Your own colors now: this light no longer follows the wallpaper."
                self._keep_message = True
                self.root.after(10, self.rerender)
            if key in getattr(self, "controllers", ()):
                self.root.after(10, self.rerender)

    def param_row(self, x, y, w, key, p, value, target=None):
        v = self.view
        self.text(x, y + 13, p.label, 11, WHITE, width=200)
        cx, cw = x + 220, w - 220
        if p.kind == "number":
            self.slider(cx, y + 13, cw - 70, p.min, p.max, p.step, value, lambda val, k=key: self.set_value(k, val, target))
            y += 30
        elif p.kind == "color":
            tag = self.uid()
            v.create_rectangle(cx, y, cx + 70, y + 26, fill=value, outline=EDGE, width=2, tags=("page", tag))
            self.text(cx + 82, y + 13, value, 10, DIM)

            def pick(k=key, cur=value):
                res = colorchooser.askcolor(color=cur, title=p.label, parent=self.root)
                if res and res[1]:
                    self.set_value(k, res[1], target)
                    self.rerender()
            self.bind_click(tag, pick)
            y += 34
        elif p.kind == "choice":
            y = self.chips(cx, y, list(p.options), value, lambda val, k=key: (self.set_value(k, val, target), self.rerender()), cw) - 4
        elif p.kind == "bool":
            self.toggle(cx, y + 2, bool(value), lambda val, k=key: self.set_value(k, val, target))
            y += 32
        elif p.kind == "palette":
            y = self.palette_row(cx, y, cw, key, p, list(value or p.default), target)
        if getattr(p, "hint", None):
            t = self.text(x + 220, y + 2, p.hint, 9, DIM, width=w - 220, anchor="nw")
            y = self.view.bbox(t)[3] + 6
        return y + 10

    def palette_row(self, x, y, w, key, p, colors, target=None):
        v = self.view

        def commit(cols):
            self.set_value(key, list(cols), target)
            self.rerender()

        for i, col in enumerate(colors):
            tag = self.uid()
            sx = x + i * 36
            v.create_polygon(sx + 15, y, sx + 30, y + 15, sx + 15, y + 30, sx, y + 15, fill=col, outline="",
                             tags=("page", tag))

            def edit(i=i):
                res = colorchooser.askcolor(color=colors[i], title=f"{p.label} - color {i + 1}", parent=self.root)
                if res and res[1]:
                    cols = list(colors)
                    cols[i] = res[1]
                    commit(cols)

            def remove(_e=None, i=i):
                if len(colors) > 1:
                    commit(colors[:i] + colors[i + 1:])
            self.bind_click(tag, edit)
            v.tag_bind(tag, "<Button-3>", remove)
        ax = x + len(colors) * 36
        if len(colors) < 16:
            def add():
                res = colorchooser.askcolor(color=colors[-1], title=f"{p.label} - add a color", parent=self.root)
                if res and res[1]:
                    commit(colors + [res[1]])
            self.button(ax, y + 2, "+", add, small=True)
        y += 40
        v.create_image(x, y, image=self.blend_image(colors, int(w), 6), anchor="nw", tags="page")   # the blend
        y += 16
        self.text(x, y + 6, "Click a color to change it  ·  right-click to remove it", 9, DIM)
        y += 24
        slots = [s for s in self.engine.palette_slots() if s]
        if slots:
            self.text(x, y + 6, "MY PALETTES", 9, LAV)
            y = self.chips(x, y + 20, [s["name"] for s in slots], None,
                           lambda n: commit(next(s["colors"] for s in slots if s["name"] == n)), w)

        def save():
            free = [i for i, s in enumerate(self.engine.palette_slots()) if s is None]
            if not free:
                self.say(f"All {PALETTE_SLOTS} slots are full: clear one on the Palettes page first.")
                return
            self.save_slot(free[0], colors)
        bx = x
        bx += self.button(bx, y, "All palettes", lambda: self.show("palettes"), small=True) + 8
        bx += self.button(bx, y, "Save to My palettes", save, small=True) + 8

        def vivid():
            out = []
            for col in colors:
                r, g, b = (int(col[k:k + 2], 16) / 255 for k in (1, 3, 5))
                h, s, val = colorsys.rgb_to_hsv(r, g, b)
                if s < .08:
                    out.append(col)
                    continue
                r, g, b = colorsys.hsv_to_rgb(h, max(s, .97), max(val, .9))
                out.append(hexc((r * 255, g * 255, b * 255)))
            commit(out)
        self.button(bx, y, "Make vivid", vivid, small=True)
        return y + 34

    # ---------- Palettes ----------
    def blend_image(self, colors, w, h):
        """A smooth color bar through `colors`, as one picture (cheap to redraw)."""
        key = ("blend", tuple(colors), w, h)
        if key not in self.cache:
            n, w = len(colors), max(2, w)
            px = []
            for k in range(w):
                f = k / (w - 1) * (n - 1)
                i = min(int(f), max(n - 2, 0))
                c = rgb(colors[0]) if n == 1 else mix(rgb(colors[i]), rgb(colors[i + 1]), f - i)
                px.append(tuple(int(c_) for c_ in c))
            img = Image.new("RGB", (w, 1))
            img.putdata(px)
            self.cache[key] = ImageTk.PhotoImage(img.resize((w, max(1, h))))
        return self.cache[key]

    def palette_target(self):
        """(light key, effect) the Palettes page changes: the chosen light if it has its own effect,
        otherwise All lights."""
        t = self.target
        if t != GLOBAL and (not self.zone(t) or not self.engine.uses_own_effect(t)):
            t = GLOBAL
        return t, self.engine.get_effect(t)

    def current_palette(self):
        _, eff = self.palette_target()
        key = palette_param(eff) if eff else None
        return [c.lower() for c in eff.values.get(key) or []] if key else None

    def use_palette(self, name, colors):
        t, eff = self.palette_target()
        if eff is None or not apply_palette(eff, colors):
            self.say(f"{eff.name if eff else 'This effect'} has no colors to change: pick an effect with a palette "
                     f"first (see the list above).")
            return
        self.engine.link_wallpaper(t, None)                   # a chosen palette replaces the wallpaper colors
        self.say(f"{name} is now on {'All lights' if t == GLOBAL else self.target_name()} ({eff.name}).")

    def page_palettes(self):
        eng = self.engine
        x, w = self.x0, self.cw
        t, eff = self.palette_target()
        tname = "All lights" if t == GLOBAL else self.target_name()
        y = self.head("PALETTES", f"click one to use it on: {tname}")
        if eff is None or not palette_param(eff):
            fits = sorted(n for n, cls in eng.effect_classes.items() if palette_param(cls))
            self.text(x, y, f"{eff.name if eff else 'This effect'} has no colors to pick. Palettes work with: "
                            f"{', '.join(fits)}.", 10, RED, width=w)
        else:
            self.text(x, y, f"Changes the colors of {eff.name} on {tname}. To color another light, pick it in "
                            f"Light settings first.", 10, DIM, width=w)
        y += 34
        cur = self.current_palette()
        rows = {orig: (name, cols, changed) for g in eng.palette_groups().values() for orig, name, cols, changed in g}
        if self.editing in rows:                                               # the palette being edited
            y = self.palette_editor(x, y, w, self.editing, *rows[self.editing]) + 18
        # the wallpaper's colors (they follow the wallpaper, see the Wallpaper page)
        wcols = eng.wallpaper_colors()
        if wcols and eff is not None and can_take_colors(eff):
            role = eng.wallpaper_role(t)
            tag = self.uid()
            poly = self.card(x, y, w, 64, tags=(tag,), pulse=False, fill=CARD_HI if role else CARD)
            self.text(x + 18, y + 22, "FROM YOUR WALLPAPER", 10, PINK if role else CYAN, bold=True, tags=(tag,))
            self.text(x + 18, y + 44, "following it" if role else "click to use it: changes with your wallpaper", 9,
                      DIM, tags=(tag,))
            self.view.create_image(x + 300, y + 24, image=self.blend_image(wcols, int(w - 430), 16), anchor="nw",
                                   tags=("page", tag))

            def use_wall():
                eng.link_wallpaper(t, "All colors")
                self.say(f"Your wallpaper colors are now on {tname} ({eff.name}), and follow the wallpaper.")
            self.bind_click(tag, use_wall, lambda hov: self.view.itemconfig(poly, outline=CYAN if hov else EDGE))
            self.button(x + w - 112, y + 19, "Wallpaper", lambda: self.show("wallpaper"), small=True)
            y += 82
        # your own palettes
        self.text(x, y + 6, "MY PALETTES", 10, PINK, bold=True)
        self.text(x + 124, y + 6, "save your own colors in a slot: every light and every effect can use them", 9, DIM)
        y += 28
        cols = max(2, min(4, int(w // 300)))
        cw = (w - (cols - 1) * 14) / cols
        for i, slot in enumerate(eng.palette_slots()):
            self.slot_card(i, slot, x + (i % cols) * (cw + 14), y + (i // cols) * 142, cw, cur)
        y += ((PALETTE_SLOTS + cols - 1) // cols) * 142 + 12
        # ready-made ones
        cols = max(2, min(4, int(w // 230)))
        cw = (w - (cols - 1) * 14) / cols
        for group, pals in eng.palette_groups().items():
            self.text(x, y + 6, group.upper(), 10, PINK, bold=True)
            if group == "Classic":
                self.text(x + 90, y + 6, "click a palette to use it  ·  Edit to rename it or change its colors", 9, DIM)
            y += 28
            for k, (orig, name, colors, changed) in enumerate(pals):
                self.preset_card(orig, name, colors, changed, x + (k % cols) * (cw + 14), y + (k // cols) * 90, cw,
                                 cur)
            y += ((len(pals) + cols - 1) // cols) * 90 + 12
        return y

    def preset_card(self, orig, name, colors, changed, x, y, w, cur):
        v, tag = self.view, self.uid()
        on = cur is not None and [c.lower() for c in colors] == cur
        editing = orig == self.editing
        poly = self.card(x, y, w, 76, tags=(tag,), pulse=False, fill=CARD_HI if on or editing else CARD)
        if editing:
            v.itemconfig(poly, outline=CYAN)
        self.text(x + 18, y + 22, name + ("  ✎" if changed else ""), 11, PINK if on else WHITE, bold=True,
                  tags=(tag,), width=w - 90)
        v.create_image(x + 18, y + 40, image=self.blend_image(colors, int(w - 36), 18), anchor="nw",
                       tags=("page", tag))
        self.bind_click(tag, lambda: self.use_palette(name, colors),
                        lambda hov: v.itemconfig(poly, outline=CYAN if hov or editing else EDGE))
        self.button(x + w - 62, y + 9, "Edit", lambda: self.edit_preset(orig), small=True)

    def edit_preset(self, orig):
        if self.page != "palettes":
            self.message = ""
            self.page = "palettes"                         # (so show() doesn't close the editor as a page change)
        self.editing = orig
        self.show("palettes", instant=True)              # the editor is at the top of the page

    def palette_editor(self, x, y, w, orig, name, colors, changed):
        """Card to rename a ready-made palette and change its colors (kept in your settings)."""
        v, eng = self.view, self.engine
        top = y
        self.card(x, y, w, 10, fill=CARD_HI)
        self.text(x + 24, y + 26, "EDITING", 9, LAV)
        t = self.text(x + 90, y + 26, name, 14, PINK, bold=True)
        if changed:
            self.text(v.bbox(t)[2] + 12, y + 27, f"(was: {orig})" if name != orig else "(your colors)", 9, DIM)
        y += 50

        def put(cols):
            eng.edit_palette(orig, colors=cols)
            self.rerender()
        for k, col in enumerate(colors):                                       # color diamonds
            tag = self.uid()
            sx = x + 24 + k * 40
            v.create_polygon(sx + 16, y, sx + 32, y + 16, sx + 16, y + 32, sx, y + 16, fill=col, outline="",
                             tags=("page", tag))

            def edit(k=k):
                res = colorchooser.askcolor(color=colors[k], title=f"{name} - color {k + 1}", parent=self.root)
                if res and res[1]:
                    put(colors[:k] + [res[1]] + colors[k + 1:])

            def remove(_e=None, k=k):
                if len(colors) > 1:
                    put(colors[:k] + colors[k + 1:])
            self.bind_click(tag, edit)
            v.tag_bind(tag, "<Button-3>", remove)
        if len(colors) < 16:
            def add():
                res = colorchooser.askcolor(color=colors[-1], title=f"{name} - add a color", parent=self.root)
                if res and res[1]:
                    put(colors + [res[1]])
            self.button(x + 24 + len(colors) * 40, y + 3, "+", add, small=True)
        y += 44
        v.create_image(x + 24, y, image=self.blend_image(colors, int(w - 48), 10), anchor="nw", tags="page")
        y += 18
        self.text(x + 24, y + 8, "Click a color to change it  ·  right-click to remove it  ·  + adds one", 9, DIM)
        y += 26

        def rename():
            new = simpledialog.askstring("Rename palette", "New name (empty = original name):", initialvalue=name,
                                         parent=self.root)
            if new is not None:
                eng.edit_palette(orig, name=new)
                self.rerender()

        def copy():
            free = [i for i, s in enumerate(eng.palette_slots()) if s is None]
            if not free:
                self.say(f"All {PALETTE_SLOTS} slots are full: clear one first.")
                return
            eng.set_palette_slot(free[0], name, colors)
            self.say(f"Copied \"{name}\" to slot {free[0] + 1}.")

        def reset():
            eng.edit_palette(orig, reset=True)
            self.say(f"{orig} is back to its original name and colors.")

        def done():
            self.editing = None
            self.rerender()
        bx = x + 24
        bx += self.button(bx, y, "Use it", lambda: self.use_palette(name, colors), accent=True, small=True) + 8
        bx += self.button(bx, y, "Rename", rename, small=True) + 8
        bx += self.button(bx, y, "Copy to My palettes", copy, small=True) + 8
        if changed:
            bx += self.button(bx, y, "Reset to original", reset, small=True) + 8
        self.button(bx, y, "Done", done, small=True)
        y += 44
        self.resize_card(top, x, w, y - top)
        return y

    def slot_card(self, i, slot, x, y, w, cur):
        v, eng = self.view, self.engine
        if slot is None:
            self.card(x, y, w, 128, pulse=False)
            self.text(x + 18, y + 22, f"EMPTY SLOT {i + 1}", 10, DIM, bold=True)
            v.create_rectangle(x + 18, y + 42, x + w - 18, y + 62, outline=EDGE, dash=(4, 3), tags="page")
            bx = x + 18
            bx += self.button(bx, y + 84, "Save current colors", lambda: self.save_slot(i), small=True) + 8
            self.button(bx, y + 84, "Paste code", lambda: self.paste_slot(i), small=True)
            return
        name, colors = slot["name"], slot["colors"]
        on = cur is not None and [c.lower() for c in colors] == cur
        self.card(x, y, w, 128, fill=CARD_HI if on else CARD)
        self.text(x + 18, y + 20, name, 11, PINK if on else WHITE, bold=True)
        v.create_image(x + 18, y + 34, image=self.blend_image(colors, int(w - 36), 6), anchor="nw", tags="page")

        def put(cols):
            eng.set_palette_slot(i, name, cols)
            self.rerender()
        fit = max(1, int((w - 36 - 30) // 26))                            # color diamonds that fit on the card
        for k, col in enumerate(colors[:fit]):
            tag = self.uid()
            sx, sy = x + 18 + k * 26, y + 48
            v.create_polygon(sx + 11, sy, sx + 22, sy + 11, sx + 11, sy + 22, sx, sy + 11, fill=col, outline="",
                             tags=("page", tag))

            def edit(k=k):
                res = colorchooser.askcolor(color=colors[k], title=f"{name} - color {k + 1}", parent=self.root)
                if res and res[1]:
                    put(colors[:k] + [res[1]] + colors[k + 1:])

            def remove(_e=None, k=k):
                if len(colors) > 1:
                    put(colors[:k] + colors[k + 1:])
            self.bind_click(tag, edit)
            v.tag_bind(tag, "<Button-3>", remove)
        ax = x + 18 + min(len(colors), fit) * 26
        if len(colors) > fit:
            self.text(ax, y + 59, f"+{len(colors) - fit}", 9, DIM)
        elif len(colors) < 16:
            def add():
                res = colorchooser.askcolor(color=colors[-1], title=f"{name} - add a color", parent=self.root)
                if res and res[1]:
                    put(colors + [res[1]])
            self.button(ax, y + 49, "+", add, small=True)
        bx = x + 18
        bx += self.button(bx, y + 86, "Use", lambda: self.use_palette(name, colors), accent=True, small=True) + 6
        bx += self.button(bx, y + 86, "Rename", lambda: self.rename_slot(i), small=True) + 6
        bx += self.button(bx, y + 86, "Share", lambda: self.share_slot(i), small=True) + 6
        self.button(bx, y + 86, "Clear", lambda: self.clear_slot(i), small=True)

    def save_slot(self, i, colors=None):
        """Save colors (default: the current effect's palette) into slot i, asking for a name."""
        if colors is None:
            _, eff = self.palette_target()
            key = palette_param(eff) if eff else None
            colors = list(eff.values.get(key) or []) if key else []
            colors = colors or list(PALETTE_PRESETS["Night City"])
        name = simpledialog.askstring("My palettes", "Name for this palette:", initialvalue=f"My palette {i + 1}",
                                      parent=self.root)
        if name is None:
            return
        self.engine.set_palette_slot(i, name, colors)
        self.say(f"Saved in slot {i + 1}. Every light and effect can use it now (Palettes page, or the My "
                 f"palettes buttons under an effect's colors).")

    def paste_slot(self, i):
        try:
            text = self.root.clipboard_get()
        except tk.TclError:
            text = ""
        got = parse_share_code(text)
        if not got:
            self.say("Copy a palette code first: a line that starts with \"LightDeck palette:\" (friends get it "
                     "with Share).")
            return
        self.engine.set_palette_slot(i, got[0], got[1])
        self.say(f"Added \"{got[0]}\" to slot {i + 1}.")

    def share_slot(self, i):
        slot = self.engine.palette_slots()[i]
        if slot:
            self.root.clipboard_clear()
            self.root.clipboard_append(share_code(slot["name"], slot["colors"]))
            self.say("Palette code copied. Send it to a friend: they click Paste code on an empty slot.")

    def rename_slot(self, i):
        slot = self.engine.palette_slots()[i]
        if not slot:
            return
        new = simpledialog.askstring("Rename", "New name:", initialvalue=slot["name"], parent=self.root)
        if new and new.strip():
            self.engine.set_palette_slot(i, new, slot["colors"])
            self.rerender()

    def clear_slot(self, i):
        slot = self.engine.palette_slots()[i]
        if slot and messagebox.askyesno("Clear slot", f"Remove \"{slot['name']}\" from slot {i + 1}?",
                                        parent=self.root):
            self.engine.set_palette_slot(i, None, None)
            self.rerender()

    # ---------- Wallpaper ----------
    def wall_image(self, w, h):
        """The wallpaper, cropped to fill w x h (cached until the next scan)."""
        key = ("wall", self.engine.wall_version, w, h)
        if key not in self.cache:
            for k in [k for k in self.cache if k[0] == "wall"]:
                del self.cache[k]
            img = self.engine.wall_thumb
            if img is None:
                return None
            f = max(w / img.width, h / img.height)
            big = img.resize((max(w, int(img.width * f + .5)), max(h, int(img.height * f + .5))), Image.LANCZOS)
            l, t = (big.width - w) // 2, (big.height - h) // 2
            self.cache[key] = ImageTk.PhotoImage(big.crop((l, t, l + w, t + h)))
        return self.cache[key]

    def diamonds(self, x, y, colors, size=32, gap=8):
        for k, col in enumerate(colors):
            sx, r = x + k * (size + gap), size / 2
            self.view.create_polygon(sx + r, y, sx + size, y + r, sx + r, y + size, sx, y + r, fill=col, outline="",
                                     tags="page")
        return x + len(colors) * (size + gap)

    def page_wallpaper(self):
        eng = self.engine
        x, w = self.x0, self.cw
        y = self.head("WALLPAPER", "what's on your desktop, on your lights")
        wp = eng.cfg["wallpaper"]
        source = wp.get("source") if wp.get("source") in wallpaper.SOURCES else wallpaper.SOURCES[0]
        colors = eng.wallpaper_colors()
        if eng.wall_thumb is None or not colors:
            eng.scan_wallpaper(force=False)                    # the page redraws when the scan is done
        # --- the picture and the colors found in it ---
        top = y
        self.card(x, y, w, 10, fill=CARD_HI)
        iw, ih = 336, 189
        img = self.wall_image(iw, ih)
        self._wall_item = None
        if img is not None:
            self._wall_item = (self.view.create_image(x + 22, y + 22, image=img, anchor="nw", tags="page"), iw, ih)
        else:
            self.text(x + 22 + iw / 2, y + 22 + ih / 2, eng.wall_error or "Reading the colors...", 10, DIM,
                      anchor="center", width=iw - 20)
        self.view.create_rectangle(x + 21, y + 21, x + 23 + iw, y + 23 + ih, outline=CYAN, tags="page")
        self.button(x + 22, y + ih + 38, "Scan again", lambda: eng.scan_wallpaper(force=True), small=True)
        note = eng.wall_error or ("Reads what's behind LightDeck's own window too." if source == "Screen" else
                                  "Every clearly different color of the picture, main color first.")
        self.text(x + 130, y + ih + 51, note, 9, PINK if eng.wall_error else DIM, width=iw - 100)

        def set_wp(**kw):
            wp.update(kw)
            eng.scan_wallpaper(force=True)
            eng.save_config()
            self.rerender()
        rx, rw = x + iw + 54, w - iw - 76
        self.text(rx, y + 30, "READ FROM", 9, LAV)
        self.chips(rx, y + 42, list(wallpaper.SOURCES), source, lambda src: set_wp(source=src, sig=""), rw)
        self.text(rx, y + 86, wallpaper.SOURCE_HINTS.get(source, ""), 9, DIM, width=rw)
        self.text(rx, y + 114, f"COLORS FOUND: {len(colors)}" if colors else "COLORS FOUND", 9, LAV)
        self.text(rx + 140, y + 114, "main color first  ·  % = how much of the picture has it", 9, DIM)
        if colors:
            shares = wp.get("shares") or {}
            gap = min(44, max(30, int(rw // max(1, len(colors)))))       # up to 9 colors fit
            self.diamonds(rx, y + 128, colors, gap - 10, 10)
            for k, col in enumerate(colors):
                if col in shares:
                    sh = shares[col] * 100
                    self.text(rx + k * gap + (gap - 10) / 2, y + 128 + gap, f"{sh:.0f}%" if sh >= 1 else "<1%", 8,
                              DIM, anchor="center")
            self.view.create_image(rx, y + 182, image=self.blend_image(colors, int(rw), 8), anchor="nw", tags="page")
        self.text(rx, y + 216, "How many", 10, WHITE)
        want = str(wp.get("how_many", "auto"))
        self.chips(rx + 120, y + 203, ["Auto", "3", "4", "5", "6", "8"], "Auto" if want == "auto" else want,
                   lambda n: set_wp(how_many="auto" if n == "Auto" else int(n)), rw - 120)
        self.text(rx, y + 254, "LED boost", 10, WHITE)
        self.toggle(rx + 120, y + 243, bool(wp.get("vivid", True)), lambda val: set_wp(vivid=val))
        self.text(rx + 180, y + 254, "pale colors look white on LEDs: this keeps them strong", 9, DIM, width=rw - 180)
        self.text(rx, y + 288, "Follow changes", 10, WHITE)
        self.toggle(rx + 120, y + 277, bool(wp.get("follow", True)),
                    lambda val: (wp.update(follow=val), eng.save_config()))
        self.text(rx + 180, y + 288, "lights follow the screen, fading smoothly" if source == "Screen" else
                  "new wallpaper = new light colors, by itself", 9, DIM, width=rw - 180)
        y += 318
        self.resize_card(top, x, w, y - top)
        y += 22
        # --- quick ways to use them ---
        self.text(x, y + 6, "USE IT ON YOUR LIGHTS", 10, PINK, bold=True)
        y += 28
        cw = (w - 28) / 3
        undo = eng._mix_undo is not None

        def use_all():
            if not colors:
                return self.say("No wallpaper colors yet: click Scan again.")
            eng.use_wallpaper_everywhere()
            self.say("Every light now uses your wallpaper colors, with the effect it already had.")

        def mix_up():
            if not colors:
                return self.say("No wallpaper colors yet: click Scan again.")
            n = eng.mix_wallpaper_effects()
            self.say(f"Mixed: {n} different effects, all in your wallpaper colors. Click Mix again for a new mix.")

        def undo_mix():
            if eng.undo_mix():
                self.say("Your effects from before the mix are back.")

        def stop():
            eng.stop_wallpaper_everywhere()
            self.say("Lights keep the colors they have now, but won't change with the wallpaper any more.")
        boxes = [("SAME EFFECTS, NEW COLORS", "Every light keeps its effect and takes the wallpaper colors.",
                  "Use on every light", use_all),
                 ("MIX EFFECTS", "Every light gets a different effect, all in the same wallpaper colors.",
                  "Mix effects", mix_up),
                 ("STOP FOLLOWING", "Lights keep their colors as they are now, but stop following the wallpaper.",
                  "Stop", stop)]
        for k, (title, desc, label, fn) in enumerate(boxes):
            bx = x + k * (cw + 14)
            self.card(bx, y, cw, 128, pulse=k < 2)
            self.text(bx + 20, y + 24, title, 10, CYAN, bold=True)
            self.text(bx + 20, y + 42, desc, 9, DIM, width=cw - 40, anchor="nw")
            bw = self.button(bx + 20, y + 86, label, fn, accent=k < 2, small=True)
            if k == 1 and undo:
                self.button(bx + 30 + bw, y + 86, "Undo mix", undo_mix, small=True)
        y += 146
        # --- each light on its own (click one: its settings drop down under it) ---
        self.text(x, y + 6, "EACH LIGHT", 10, PINK, bold=True)
        self.text(x + 100, y + 6, "how each light uses the colors  ·  click a light to open its effect and settings",
                  9, DIM)
        y += 30
        zones = [z for z in eng.zones if z.leds > 0]
        rows = [(GLOBAL, "All lights", None)] + [(z.key, self.label(z), z) for z in zones]
        options = ["Off"] + list(wallpaper.ROLES)
        g_role = eng.wallpaper_role(GLOBAL)
        self.controllers = set()
        opened = getattr(self, "wall_open", set())
        for key, name, z in rows:
            following = key != GLOBAL and not eng.uses_own_effect(key)
            on = key == GLOBAL or eng.is_enabled(key)
            eff = eng.get_effect(GLOBAL if following else key)
            role = g_role if following else eng.wallpaper_role(key)
            is_open = key in opened
            tag = self.uid()                          # the whole row opens / closes its drop-down
            poly = self.card(x, y, w, 62, tags=(tag,), pulse=False, fill=CARD_HI if role and not following else CARD)
            if is_open:
                self.view.itemconfig(poly, outline=CYAN)
            self.text(x + 18, y + 31, "▼" if is_open else "▶", 11, CYAN if is_open else LAV, tags=(tag,))
            self.text(x + 42, y + 22, name, 11, WHITE if on else DIM, bold=True, width=240, tags=(tag,))
            sub = ("Off" if not on else f"follows All lights · {eff.name if eff else '-'}" if following
                   else (eff.name if eff else "-"))
            self.text(x + 42, y + 43, sub, 9, LAV if on else OFF, tags=(tag,), width=240)
            self.bind_click(tag, lambda k=key: self.toggle_light_panel(k),
                            lambda hov, pl=poly, o=is_open: self.view.itemconfig(pl, outline=CYAN if hov or o else EDGE))
            if following:
                self.text(x + 300, y + 31, "uses the All lights colors  ·  open it to give it its own effect", 9, DIM)
            elif eff is None or not can_take_colors(eff):
                self.text(x + 300, y + 31, "This effect has no colors to set.", 9, DIM)
            else:
                self.chips(x + 300, y + 17, options, role or "Off",
                           lambda r, k=key: (eng.link_wallpaper(k, None if r == "Off" else r), self.rerender()),
                           w - 300 - 150)
            if role and colors:
                self.diamonds(x + w - 136, y + 21, wallpaper.for_role(colors, role)[:6], 18, 4)
            y += 70
            if is_open:
                y = self.light_panel(x, y - 4, w, key, following) + 12
        return y

    def toggle_light_panel(self, key):
        """Open or close a light's drop-down settings on the Wallpaper page."""
        opened = getattr(self, "wall_open", set())
        opened.symmetric_difference_update({key})
        self.wall_open = opened
        self.rerender()

    def light_panel(self, x, y, w, key, following):
        """The drop-down under a light on the Wallpaper page: on/off, live LEDs, effect and its settings."""
        eng = self.engine
        top, px, pw = y, x + 18, w - 18
        poly = self.card(px, y, pw, 10, pulse=False, fill=PANEL)
        self.view.itemconfig(poly, outline=CYAN)
        y += 18
        ix, iw = px + 24, pw - 48
        # on/off, blink, live LEDs
        if key != GLOBAL:
            self.text(ix, y + 12, "On", 10, WHITE)
            self.toggle(ix + 34, y + 1, eng.is_enabled(key),
                        lambda val, k=key: (eng.set_enabled(k, val), self.root.after(250, self.rerender)))
            bw = self.button(ix + 100, y - 1, "Blink to find it", lambda k=key: eng.identify_lights([k]), small=True)
            live, lx = key, ix + 100 + bw + 20
        else:
            zones = [z for z in eng.zones if z.leds > 0 and not eng.uses_own_effect(z.key) and eng.is_enabled(z.key)]
            live, lx = (max(zones, key=lambda z: z.leds).key if zones else None), ix
        if live:
            self.strip(lx, y + 5, ix + iw - lx, live, 60, 14)
        y += 40
        # effect
        self.text(ix, y + 6, "EFFECT", 9, LAV)
        y += 20
        eff = None if following else eng.get_effect(key)
        opts = (["Follow All lights"] if key != GLOBAL else []) + eng.effect_names()
        current = "Follow All lights" if following else (eff.name if eff else "")

        def pick(name, k=key, was_following=following):
            if name == "Follow All lights":
                eng.set_override(k, False)
            else:
                if k != GLOBAL:
                    eng.set_override(k, True)
                eng.set_effect(k, name)
                # a light that followed All lights keeps the wallpaper colors it had
                if was_following and not eng.wallpaper_role(k) and eng.wallpaper_role(GLOBAL):
                    eng.link_wallpaper(k, eng.wallpaper_role(GLOBAL))
            self.rerender()
        y = self.chips(ix, y, opts, current, pick, iw)
        if following:
            self.text(ix, y + 4, "Runs the All lights effect. Pick an effect above to give this light its own: it keeps "
                                 "the wallpaper colors.", 9, DIM, width=iw)
            y += 34
        elif eff is not None:
            if eff.description:
                d = self.text(ix, y + 4, eff.description, 9, DIM, width=iw, anchor="nw")
                y = self.view.bbox(d)[3] + 12
            role = eng.wallpaper_role(key)
            color_key = palette_param(eff) or color_param(eff)
            self.controllers |= {k for p in eff.params.values() for k in (p.show_if or {})}
            shown = [(k, p) for k, p in eff.params.items() if p.visible(eff.values) and not (role and k == color_key)]
            if shown or role:
                self.text(ix, y + 6, f"{eff.name.upper()} SETTINGS", 9, LAV)
                y += 28
            if role and color_key:
                cols = wallpaper.for_role(eng.wallpaper_colors(), role)
                self.text(ix, y + 10, "Colors", 11, WHITE)
                ex = self.diamonds(ix + 220, y + 1, cols[:9], 18, 4) + 8
                self.text(ex, y + 10, f"from your wallpaper ({role.lower()})", 9, CYAN)
                y += 34
            for k, p in shown:
                y = self.param_row(ix, y, iw, k, p, eff.values.get(k, p.default), target=key)
            bx = ix
            bx += self.button(bx, y, "Reset to default", lambda k=key: (eng.reset_effect(k), self.rerender()),
                              small=True) + 8
            self.button(bx, y, "Open in Light settings", lambda k=key: self.open_settings(k), small=True)
            y += 38
        self.resize_card(top, px, pw, y - top)
        return y

    # ---------- Preview ----------
    def page_preview(self):
        eng = self.engine
        x, w = self.x0, self.cw
        y = self.head("PREVIEW", "every LED, live")
        zones = [z for z in eng.zones if z.leds > 0]
        if not zones:
            self.text(x, y, "No lights yet.", 11, DIM)
            return y + 30
        self.text(x, y, "What every light shows right now. Lights you switched off stay dark.", 10, DIM)
        y += 30
        label_w = 240
        device = None
        for z in zones:
            if z.device != device:
                device = z.device
                self.text(x, y + 8, eng.display_name(device, device).upper(), 9, PINK, bold=True)
                y += 24
            self.text(x + 8, y + 9, eng.light_name(z), 10, WHITE if eng.is_enabled(z.key) else OFF, width=label_w - 16)
            self.strip(x + label_w, y + 2, w - label_w, z.key, None, 14)
            y += 28
        return y

    # ---------- Effects ----------
    def page_effects(self):
        eng = self.engine
        x, w = self.x0, self.cw
        y = self.head("EFFECTS", f"click one to use it on: {self.target_name()}")
        names = eng.effect_names()
        cols = max(2, min(4, int(w // 240)))
        cw = (w - (cols - 1) * 14) / cols
        current = None if (self.target != GLOBAL and not eng.uses_own_effect(self.target)) else \
            (eng.get_effect(self.target).name if eng.get_effect(self.target) else None)
        for k, name in enumerate(names):
            cx, cy = x + (k % cols) * (cw + 14), y + (k // cols) * 150
            tag = self.uid()
            self.card(cx, cy, cw, 136, tags=(tag,), fill=CARD_HI if name == current else CARD)
            self.text(cx + 22, cy + 26, name, 12, PINK if name == current else WHITE, bold=True, tags=(tag,))
            cls = eng.effect_classes.get(name)
            desc = (getattr(cls, "description", "") or "")[:70]
            self.text(cx + 22, cy + 98, desc + ("…" if len(getattr(cls, "description", "") or "") > 70 else ""), 9, DIM,
                      width=cw - 40, anchor="nw", tags=(tag,))
            n = 14
            items = []
            step = (cw - 44) / n
            for i in range(n):
                lx = cx + 22 + i * step
                items.append(self.view.create_rectangle(lx + 1, cy + 54, lx + step - 5, cy + 72, fill=OFF,
                                                        outline=CARD, width=3, tags=("page", tag)))
            try:
                inst = cls(None)
            except Exception:
                inst = None
            zone = types.SimpleNamespace(key=f"gallery {name}", index=k, leds=n, name=name, hw_name=name,
                                         hw_key=name, device="gallery", part=None, matrix=None, kind="strip", lit=n)
            self.gallery.append([inst, zone, {}, items])
            self.bind_click(tag, lambda nm=name: self.use_effect(nm))
        return y + ((len(names) + cols - 1) // cols) * 150

    def use_effect(self, name):
        eng = self.engine
        if self.target != GLOBAL:
            eng.set_override(self.target, True)
        eng.set_effect(self.target, name)
        self.message = f"{name} is now on {self.target_name()}."
        self._keep_message = True
        self.show("settings")
        self.root.after(4000, self.clear_message)

    def clear_message(self):
        if self.message:
            self.message = ""
            if self.page == "settings":
                self.rerender()

    # ---------- Settings ----------
    def page_app(self):
        eng = self.engine
        x, w = self.x0, self.cw
        y = self.head("SETTINGS", "system")

        def row(title, hint, h=72):
            nonlocal y
            self.card(x, y, w, h)
            self.text(x + 24, y + 24, title, 12, WHITE, bold=True)
            if hint:
                self.text(x + 24, y + 48, hint, 9, DIM, width=w - 360)
            top = y
            y += h + 12
            return top

        state, line, rows = eng.sync_status()
        self._sync_seen = (state, line, rows, eng.sync_log)
        h = 120 + 26 * len(rows)
        top = row("Light sync", "", h)
        self.text(x + 24, top + 48, line, 10, {"ok": CYAN, "busy": LAV, "problem": RED}[state])
        self._sync_item = self.text(x + 24, top + 70, self.sync_when(), 9, DIM, width=w - 260)
        self.text(x + 24, top + 88, "Lights look wrong anyway? Press Re-sync now (they freeze for a few seconds).", 9, DIM)
        self.button(x + w - 180, top + 20, "Re-sync now", self.resync_now, accent=True)
        ry = top + 118
        for name, ok, words in rows:
            self.text(x + 24, ry, "◆", 9, CYAN if ok else RED)
            self.text(x + 44, ry, eng.display_name(name, name), 10, WHITE if ok else RED, width=350)
            self.text(x + 410, ry, words, 10, DIM if ok else RED, width=w - 430)
            ry += 26
        top = row("Keep running in the background", "Closing the window hides LightDeck: your lights keep going. Click "
                                                    "its icon next to the clock to open it, right-click to quit.")
        self.toggle(x + w - 80, top + 24, eng.cfg.get("background", True), self.set_background)
        top = row("Start with Windows", "Starts in the background when you sign in, so your lights come on by themselves.")
        self.toggle(x + w - 80, top + 24, startup.is_enabled(), lambda val: startup.set_enabled(val))
        top = row("Smoothness", "Frames per second sent to the lights. Slow devices are capped on their own.")
        self.slider(x + w - 330, top + 34, 230, FPS_MIN, FPS_MAX, 1, eng.cfg.get("fps", 60),
                    lambda val: eng.set_fps(val), fmt=lambda v: f"{v} fps")
        top = row("Devices", "Look for new lights now (also happens by itself every few seconds).")
        self.button(x + w - 200, top + 20, "Rescan devices", lambda: (eng.rescan(), self.say("Looking for devices...")))
        running = apps.running_rgb_apps()
        h = 72 + 30 * len(running)
        top = row("Other RGB apps", "" if running else "No other RGB app is running.", h)
        ry = top + 56
        for name, how, tip in running:
            word = {"bridge": "works with LightDeck", "ok": "fine", "close": "close it"}[how]
            self.text(x + 24, ry, f"{name}  ·  {word}", 10, RED if how == "close" else CYAN)
            if how == "close":
                self.button(x + w - 140, ry - 13, "Close it", lambda n=name: self.close_app(n), small=True)
            ry += 30
        top = row("Report a device", "A device that doesn't light up? Saves a short list of what LightDeck sees "
                                     "(names and USB IDs, nothing personal) and opens the request form.")
        self.button(x + w - 200, top + 20, "Report a device", self.make_report)
        top = row("Folders", "Add your own effects and drivers: they load by themselves.")
        bx = x + w - 340
        bx += self.button(bx, top + 20, "Effects folder", lambda: os.startfile(EFFECTS_DIR)) + 10
        self.button(bx, top + 20, "Drivers folder", lambda: os.startfile(DRIVERS_DIR))
        top = row("Classic window", "Splitting cables, LED counts, Wi-Fi lights and recording a device are in the "
                                    "classic window for now. LightDeck restarts in it (your lights blink once).")
        self.button(x + w - 230, top + 20, "Open classic window", lambda: switch_ui(self, "classic"), accent=True)
        return y

    def sync_when(self):
        eng = self.engine
        ago = int(time.time() - eng.sync_checked) if eng.sync_checked else None
        when = "Not checked yet" if ago is None else f"Checked {ago} s ago"
        return when + (f"  ·  {eng.sync_log}" if eng.sync_log else "")

    def resync_now(self):
        self.engine.resync()
        self.say("Re-syncing your lights...")

    def set_background(self, on):
        self.engine.cfg["background"] = bool(on)

    def say(self, msg):
        self.message = msg
        self.rerender()
        self.root.after(5000, self.clear_message_any)

    def clear_message_any(self):
        if self.message:
            self.message = ""
            self.rerender()

    def close_app(self, name):
        ok = apps.close_app(name)
        self.say(f"Closed {name}." if ok else f"Windows didn't let LightDeck close {name}: close it from its tray "
                                              f"icon (next to the clock) or turn its lighting off.")

    def make_report(self):
        try:
            path, text = report.save(self.engine)
        except OSError as e:
            self.say(f"Could not save the report: {e}")
            return
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        url = report.issue_url()
        if url:
            webbrowser.open(url)
            self.say(f"Report saved as {path.name} and copied. The form opened in your browser: paste it (Ctrl+V).")
        else:
            os.startfile(str(path))
            self.say(f"Report saved as {path.name} and copied.")

    # ================= animation =================
    def frame(self):
        self._job = None
        if self.background.hidden or self.root.state() != "normal" and self.root.state() != "zoomed":
            self._job = self.root.after(300, self.frame)      # nobody is looking: don't draw anything
            return
        try:
            busy = self.animate()
        except tk.TclError:
            return
        # 60 frames a second while something moves (page change, menu, switches), 30 when calm
        self._job = self.root.after(16 if busy else 33, self.frame)

    def frame_now(self):
        """Start the fast frames right away (a click shouldn't wait for the next calm frame)."""
        if getattr(self, "_job", None):
            self.root.after_cancel(self._job)
            self._job = self.root.after(1, self.frame)

    def animate(self):
        v, s = self.view, self.side
        now = time.perf_counter()
        dt, self.last_frame = min(.1, now - self.last_frame), now
        k30 = dt * 30                                                          # "frames" at 30 fps
        busy = False
        t = now - self.start
        top = v.canvasy(0)
        if top != self.top:
            v.move("fixed", 0, top - self.top)
            self.top = top
        g = (t % 3.7) > 3.45                                                  # title glitch
        jx = random.randint(-4, 4) if g else 0
        s.coords(self.title[0], 24 + jx, 42)
        s.coords(self.title[1], 24 - jx, 42 + (random.randint(-2, 2) if g else 0))
        s.coords(self.title[2], 24 + (random.randint(-2, 2) if g else 0), 42)
        ease_nav = 1 - math.exp(-dt * 16)
        for k, b in self.nav.items():                                          # menu slide
            target = 8.0 if b["hover"] and k != self.page else 0.0
            diff = target - b["dx"]
            if abs(diff) > .05:
                busy = True
                b["dx"] = target if abs(diff) < .3 else b["dx"] + diff * ease_nav
                s.coords(b["poly"], *chamfer(18 + b["dx"], b["y"], 172, 40))
                s.coords(b["text"], 36 + b["dx"], b["y"] + 20)
        ty = self.nav[self.page]["y"]
        my = s.coords(self.marker)[1]
        if abs(ty - my) > .3:                                                  # marker + glow glide
            busy = True
            ny = my + (ty - my) * (1 - math.exp(-dt * 13))
        else:
            ny = ty
        s.coords(self.marker, 6, ny, 10, ny + 40)
        s.coords(self.nav_glow, 0, ny - 18)
        x0 = self.tick.coords(self.tick_text)[0] - 1.8 * k30                 # ticker
        bb = self.tick.bbox(self.tick_text)
        if bb[2] < 0:
            self.tick.itemconfig(self.tick_text, text=self.ticker_text())
            x0 = self.root.winfo_width()
        self.tick.coords(self.tick_text, x0, TICK / 2)
        if self.trans is not None:                                             # page change: scan wipe
            busy = True
            p = min(1.0, (now - self.trans) / SLIDE_TIME)
            e = 1 - (1 - p) ** 3                                               # ease-out: quick start, soft landing
            curtain, glow, edge = self.bars
            ex = e * (self.vw + 30)
            v.coords(curtain, ex, top, self.vw + 40, top + self.vh)
            v.coords(glow, ex - 5, top, ex - 5, top + self.vh)
            v.coords(edge, ex, top, ex, top + self.vh)
            v.itemconfig(glow, fill=hexc(mix(rgb(LAV), NAVY_RGB, .55 + .45 * p)))
            if p >= 1:
                for item in self.bars:
                    v.delete(item)
                self.bars, self.trans = [], None
            # everything else waits for the ~third of a second the wipe takes: Windows then only has to
            # redraw the thin strip the edge passes over, which keeps the wipe silky
        else:
            self.animate_page(v, t, dt, top, k30)
        ease_tg = 1 - math.exp(-dt * 18)
        for tg in self.toggles:                                                # toggle switches
            goal = 1.0 if tg["on"] else 0.0
            if abs(goal - tg["pos"]) > .01:
                busy = True
                tg["pos"] += (goal - tg["pos"]) * ease_tg
                self.place_toggle(tg)
        return busy

    def animate_page(self, v, t, dt, top, k30):
        """Rain, flickering windows, pulsing card edges, live LEDs and effect samples."""
        for d in self.drops:                                                   # rain
            d[2] += d[4] * k30
            d[1] -= .6 * k30
            if d[2] > self.vh:
                d[1], d[2] = random.uniform(0, self.vw + 100), -30
            v.coords(d[0], d[1], top + d[2], d[1] - 3, top + d[2] + d[3])
        for item, col, ph in self.windows[int(t * 10) % 3::3]:                 # flickering windows
            v.itemconfig(item, fill=col if math.sin(t * 2 + ph) > -.6 else "#0a1236")
        v.itemconfig("pulse", fill=hexc(mix(rgb("#3a1530"), rgb(PINK), (math.sin(t * 3) + 1) / 2)))
        prev = self.engine.preview                                             # live LEDs
        for cores, _, key, last in self.leds:
            cols = prev.get(key)
            if not cols:
                continue
            n = len(cores)
            stride = len(cols) / n
            for i in range(n):
                c = cols[int(i * stride)]
                if c != last[i]:
                    last[i] = c
                    bright = max(c) / 255
                    v.itemconfig(cores[i], fill=hexc(c) if bright > .04 else OFF,
                                 outline=hexc(mix(CARD_RGB, c, .4 * bright)))
        for inst, zone, state, items in self.gallery:                          # effect samples
            if inst is None:
                continue
            try:
                cols = list(inst.render(t, dt, len(items), zone, state))
            except Exception:
                continue
            for item, c in zip(items, cols):
                c = tuple(max(0, min(255, int(x))) for x in c[:3])
                v.itemconfig(item, fill=hexc(c), outline=hexc(mix(CARD_RGB, c, .4 * max(c) / 255)))

    def ticker_text(self):
        eng = self.engine
        zones = [z for z in eng.zones if z.leds > 0]
        parts = ["SYS ONLINE" if eng.client else "CONNECTING", f"{len(zones)} LIGHTS",
                 f"{sum(z.leds for z in zones)} LEDS", f"{eng.actual_fps:.0f} FPS"]
        clash = apps.conflicts()
        parts += [f"CLOSE {n.upper()}: IT FIGHTS LIGHTDECK" for n, _, _ in clash] or ["NO RGB CONFLICTS"]
        if eng.last_error:
            parts.append("WARNING: " + eng.last_error)
        g = eng.get_effect(GLOBAL)
        parts.append(f"ALL LIGHTS: {g.name.upper() if g else '-'}")
        parts.append("RAIN OVER NIGHT CITY")
        return "  //  ".join(parts) + "  //"

    def slow(self):
        """Every half second: status, device changes, hot-reloaded effects, autosave."""
        eng = self.engine
        try:
            ok = bool(eng.client)
            state, line, rows = eng.sync_status()
            blink = int(time.time() * 2) % 2
            self.side.itemconfig(self.link_dot, fill={"ok": CYAN if blink else "#1f6f86", "busy": LAV if blink else EDGE,
                                                      "problem": RED}[state])
            self.side.itemconfig(self.link_text, text=line, fill=RED if state == "problem" else DIM)
            if self.page == "app":
                if (state, line, rows, eng.sync_log) != self._sync_seen:
                    self.rerender()
                else:
                    self.view.itemconfig(self._sync_item, text=self.sync_when())
            self.side.itemconfig(self.fps_text, text=f"{eng.actual_fps:5.0f} fps" if ok else "")
            if eng.reload_if_changed() and self.page in ("settings", "effects"):
                self.rerender()
            if eng.wall_colors_version != getattr(self, "_wall_colors_seen", 0):   # new wallpaper colors
                self._wall_colors_seen = eng.wall_colors_version
                self._wall_seen = eng.wall_version
                if self.page in ("wallpaper", "palettes", "settings"):
                    self.rerender()
            elif eng.wall_version != getattr(self, "_wall_seen", 0):           # only the picture changed
                self._wall_seen = eng.wall_version
                item = getattr(self, "_wall_item", None)
                if self.page == "wallpaper":
                    if item:
                        self.view.itemconfig(item[0], image=self.wall_image(item[1], item[2]))
                    else:
                        self.rerender()
            sig = (tuple((z.key, z.leds) for z in eng.zones), tuple(eng.cfg["disabled"]), tuple(eng.cfg["overrides"]),
                   tuple(sorted(eng.cfg["names"].items())), len(eng.other_devices))
            if sig != self.lights_sig:
                first = self.lights_sig is None
                self.lights_sig = sig
                if not first and self.page in ("lights", "preview", "settings"):
                    self.rerender()
            self.save_timer += 1
            if self.save_timer % 4 == 0:
                self.tick.itemconfig(self.tick_text, text=self.ticker_text())
            if self.save_timer >= 20:
                self.save_timer = 0
                try:
                    eng.save_config()
                except Exception:
                    pass
        except tk.TclError:
            return
        self.root.after(500, self.slow)

    def on_close(self):
        self.background.on_close()               # hides to the icon next to the clock, or quits

    def on_shown(self):
        self.rerender()

    def quit(self):
        self.background.close()
        try:
            self.engine.save_config()
        finally:
            self.engine.stop()
            self.root.destroy()


def switch_ui(ui, name):
    """Remember which window to use and restart LightDeck in it."""
    eng = ui.engine
    eng.cfg["ui"] = name
    ui.background.close()
    try:
        eng.save_config()
    finally:
        eng.stop()
        if getattr(sys, "frozen", False):
            cmd = [sys.executable]
        else:
            cmd = [sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), "app.py")]
        tray.release()
        subprocess.Popen(cmd + [tray.RESTART], cwd=os.path.dirname(cmd[-1]))
        ui.root.destroy()
