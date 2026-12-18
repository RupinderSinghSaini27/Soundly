"""Soundly's sound bar: a small pill near the bottom of the screen.

- On the left sits Soundly's logo, the "Bar S": an S cut into five coloured bars. On the Orb it is a
  small badge on the ball's corner.
- While you talk: it moves with your voice. The S pulses slowly in hands-free mode.
- While Soundly turns your speech into text: it turns orange and ripples, and so does the S.
- When the text is pasted (or you cancel), it fades away.

There are six styles (pick one from the tray menu, "Sound bar style"):
  Aurora        bars that warm from teal to pink as you get louder
  Spectrum      every bar keeps its own rainbow colour
  Silk Wave     three soft coloured waves instead of bars
  Timeline      your voice scrolls right to left, with a timer
  Orb           a glowing ball that grows and sends out rings
  Studio Meter  green, yellow and red lights like a mixing desk

It is drawn with Windows' own tools: it never takes the keyboard focus and clicks pass
straight through it, so the paste still goes to the app you were typing in.

Use from soundly.py:
  overlay.start()                      once, at startup
  overlay.show(state, handsfree)       state = "recording", "working" or "idle"
  overlay.feed(audio_block)            every microphone block while recording
  overlay.set_style(name)              one of STYLES
  overlay.preview()                    show the current style for 3 seconds
"""
import colorsys
import ctypes
import math
import threading
import time
from ctypes import wintypes

import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

# --- How it looks (sizes at 100% Windows scaling; 125%/150% scaling is applied on top) -----
SIZE = 1.3                   # make the whole pill bigger or smaller: 1.0 = original, 1.3 = 30% bigger
STYLES = {"aurora": "Aurora", "spectrum": "Spectrum", "silk": "Silk Wave", "timeline": "Timeline",
          "orb": "Orb", "meter": "Studio Meter"}
SIZES = {"aurora": (108, 32), "spectrum": (120.4, 32), "silk": (120, 32), "timeline": (150, 32),
         "orb": (44, 44), "meter": (118, 32)}  # (width, height) of each style's pill
MARGIN = 10                  # room around the pill for its soft shadow
GAP_BELOW = 14               # space between the pill and the taskbar
PILL = (17, 17, 19, 242)     # near-black, very slightly see-through
RIM = (255, 255, 255, 40)    # faint light edge so the pill shows on dark windows too
# Bar colours by height: (how tall, 0-1, colour). Colours in between are blended smoothly.
COLOURS = [
    (0.00, (200, 200, 208)),  # silence: soft grey dots
    (0.08, (45, 212, 191)),   # soft voice: teal
    (0.35, (56, 189, 248)),   # sky blue
    (0.60, (167, 139, 250)),  # normal voice: violet
    (0.85, (244, 114, 182)),  # loud voice: pink
]
RED = (239, 68, 68, 255)
ORANGE = (245, 158, 11, 255)  # same orange as the tray dot's "working"
METER = [(34, 197, 94, 255)] * 3 + [(234, 179, 8, 255), (239, 68, 68, 255)]  # lights, bottom to top
BALL = [(0, (255, 255, 255)), (0.3, (125, 211, 252)), (0.72, (167, 139, 250)), (1, (244, 114, 182))]
AMBER_BALL = [(0, (254, 243, 199)), (0.5, (245, 158, 11)), (1, (217, 119, 6))]
# Soundly's logo, the "Bar S", drawn on a 48 x 48 grid: the S's centre line (five curves) is cut into
# five coloured bars.
S_CURVES = [((33.5, 14.5), (30.5, 10), (25, 9), (21, 10)), ((21, 10), (16, 11.3), (14, 15), (15, 18.5)),
            ((15, 18.5), (16.2, 22.5), (21, 23.5), (25, 24.6)), ((25, 24.6), (30, 26), (34, 28), (33.5, 32.5)),
            ((33.5, 32.5), (33, 37.5), (27, 39.5), (21.5, 38.5)), ((21.5, 38.5), (18, 37.8), (15.5, 36), (14, 33.5))]
S_THICK = 9.5                 # how thick the S is
S_BARS = [(9.4, (45, 212, 191)), (15.4, (56, 189, 248)), (21.4, (138, 164, 251)), (27.4, (167, 139, 250)),
          (33.4, (244, 114, 182))]  # (left edge, colour) of each bar: teal, sky blue, periwinkle, violet, pink
S_BAR_W = 3.8
S_BOX = 18                    # size of the S's square in the pill, in size units (where the red dot used to be)
S_BADGE = 13.5                # size of the S on the Orb's corner badge
QUIET_DB, LOUD_DB = -58, -24  # mic loudness that shows as flat bars / full-height bars
FPS = 30
SS = 4                        # draw 4x bigger, then shrink: gives smooth, round edges

# --- Windows plumbing ------------------------------------------------------------------
user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32")
kernel32 = ctypes.WinDLL("kernel32")
shcore = ctypes.WinDLL("shcore")

# Draw sharply on scaled screens (125%, 150%...). This has to happen before any window exists.
user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_ssize_t]
user32.SetProcessDpiAwarenessContext(-4)  # "per-monitor aware v2"

LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)


class WNDCLASSW(ctypes.Structure):
    _fields_ = [("style", wintypes.UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int), ("hInstance", wintypes.HINSTANCE), ("hIcon", wintypes.HICON),
                ("hCursor", wintypes.HANDLE), ("hbrBackground", wintypes.HBRUSH),
                ("lpszMenuName", wintypes.LPCWSTR), ("lpszClassName", wintypes.LPCWSTR)]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG),
                ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
                ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD), ("biClrImportant", wintypes.DWORD)]


class BLENDFUNCTION(ctypes.Structure):
    _fields_ = [("BlendOp", ctypes.c_ubyte), ("BlendFlags", ctypes.c_ubyte),
                ("SourceConstantAlpha", ctypes.c_ubyte), ("AlphaFormat", ctypes.c_ubyte)]


class MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT), ("rcWork", wintypes.RECT),
                ("dwFlags", wintypes.DWORD)]


user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.DefWindowProcW.restype = LRESULT
user32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
user32.RegisterClassW.restype = wintypes.ATOM
user32.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
                                   ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.HWND,
                                   wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID]
user32.CreateWindowExW.restype = wintypes.HWND
user32.SetTimer.argtypes = [wintypes.HWND, ctypes.c_size_t, wintypes.UINT, ctypes.c_void_p]
user32.SetTimer.restype = ctypes.c_size_t
user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
user32.GetMessageW.restype = wintypes.BOOL
user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
user32.DispatchMessageW.restype = LRESULT
user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
user32.SetWindowPos.argtypes = [wintypes.HWND, ctypes.c_ssize_t, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                ctypes.c_int, wintypes.UINT]
user32.UpdateLayeredWindow.argtypes = [wintypes.HWND, wintypes.HDC, ctypes.POINTER(wintypes.POINT),
                                       ctypes.POINTER(wintypes.SIZE), wintypes.HDC, ctypes.POINTER(wintypes.POINT),
                                       wintypes.COLORREF, ctypes.POINTER(BLENDFUNCTION), wintypes.DWORD]
user32.UpdateLayeredWindow.restype = wintypes.BOOL
user32.GetForegroundWindow.restype = wintypes.HWND
user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
user32.MonitorFromWindow.restype = wintypes.HMONITOR
user32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(MONITORINFO)]
user32.GetDC.argtypes = [wintypes.HWND]
user32.GetDC.restype = wintypes.HDC
shcore.GetDpiForMonitor.argtypes = [wintypes.HMONITOR, ctypes.c_int, ctypes.POINTER(wintypes.UINT),
                                    ctypes.POINTER(wintypes.UINT)]
shcore.GetDpiForMonitor.restype = ctypes.c_long
gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
gdi32.CreateCompatibleDC.restype = wintypes.HDC
gdi32.CreateDIBSection.argtypes = [wintypes.HDC, ctypes.c_void_p, wintypes.UINT, ctypes.POINTER(ctypes.c_void_p),
                                   wintypes.HANDLE, wintypes.DWORD]
gdi32.CreateDIBSection.restype = wintypes.HBITMAP
gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
gdi32.SelectObject.restype = wintypes.HGDIOBJ
gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
kernel32.GetModuleHandleW.restype = wintypes.HMODULE

WS_POPUP = 0x80000000
# layered (see-through) | clicks pass through | always on top | no taskbar button | never takes focus
EX_STYLE = 0x00080000 | 0x00000020 | 0x00000008 | 0x00000080 | 0x08000000
SW_HIDE = 0
HWND_TOPMOST = -1
SWP_SHOW_NO_FOCUS = 0x0001 | 0x0002 | 0x0010 | 0x0040  # keep size, keep position, don't activate, show
WM_TIMER = 0x0113
ULW_ALPHA = 2


@WNDPROC
def _wndproc(hwnd, msg, wparam, lparam):
    return user32.DefWindowProcW(hwnd, msg, wparam, lparam)


class _SoundBar:
    def __init__(self):
        self.state = "idle"        # what Soundly is doing (set from other threads)
        self.handsfree = False
        self.style = "aurora"      # which design to draw (picked from the tray menu)
        self.built_style = None    # the design the window is currently sized for
        self.previewing = False    # True during the 3-second preview after picking a style
        self.preview_until = 0.0
        self.rec_start = time.perf_counter()  # when this recording started (for the Timeline timer)
        self.rec_frozen = 0.0      # the timer's value when Soundly started writing
        self.fonts = {}
        self.logos = {}            # ready-drawn Bar S pictures, by (size in pixels, working or not)
        self.peak = 0.0           # loudest mic block since the last frame (set by the mic thread)
        self.fresh = False         # True once a new mic block arrived since the last frame
        self.look = "recording"    # what we're drawing; kept while fading out
        self.alpha = 0.0           # 0 = invisible, 1 = fully shown
        self.visible = False
        self.on_screen = False
        self.raw = 0.0
        self.level = 0.0
        self.history = [0.0] * 90  # loudness 30 times a second, newest first (the last 3 seconds)
        self.scale = None
        self.size = None
        self.bits = self.bmp = None
        self.rect = None           # (x, y, width, height) on screen, handy for tests
        self.last_tick = time.perf_counter()

    # --- Window -------------------------------------------------------------------------
    def run(self):
        hinst = kernel32.GetModuleHandleW(None)
        wc = WNDCLASSW(lpfnWndProc=_wndproc, hInstance=hinst, lpszClassName="SoundlySoundBar")
        user32.RegisterClassW(ctypes.byref(wc))
        self.hwnd = user32.CreateWindowExW(EX_STYLE, "SoundlySoundBar", "Soundly sound bar", WS_POPUP,
                                           0, 0, 1, 1, None, None, hinst, None)
        if not self.hwnd:
            raise ctypes.WinError(ctypes.get_last_error())
        self.memdc = gdi32.CreateCompatibleDC(None)
        user32.SetTimer(self.hwnd, 1, 1000 // FPS, None)
        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            if msg.message == WM_TIMER:
                self.tick()
            else:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))

    def appear(self, fresh=True):
        """Place the pill at the bottom-centre of the screen you're working on."""
        mon = user32.MonitorFromWindow(user32.GetForegroundWindow(), 1)  # 1 = fall back to the main screen
        info = MONITORINFO(cbSize=ctypes.sizeof(MONITORINFO))
        user32.GetMonitorInfoW(mon, ctypes.byref(info))
        dpi_x, dpi_y = wintypes.UINT(96), wintypes.UINT(96)
        shcore.GetDpiForMonitor(mon, 0, ctypes.byref(dpi_x), ctypes.byref(dpi_y))
        scale = dpi_x.value / 96 * SIZE
        if scale != self.scale or self.style != self.built_style:
            self.build(scale)
        work = info.rcWork  # the screen minus the taskbar
        w, h = self.size
        x = work.left + (work.right - work.left - w) // 2
        y = work.bottom - round(GAP_BELOW * scale) - self.margin - self.pill_h
        self.rect = (x, y, w, h)
        if fresh:
            self.history = [0.0] * len(self.history)
            self.raw = self.level = 0.0
            self.visible, self.on_screen = True, False

    def build(self, scale):
        """Size everything for this screen scaling and style, and draw the parts that never change."""
        self.scale, s = scale, scale
        self.built_style = self.style
        self.margin = round(MARGIN * s)
        self.pill_w, self.pill_h = (round(v * s) for v in SIZES[self.style])
        w, h = self.pill_w + 2 * self.margin, self.pill_h + 2 * self.margin
        self.size = (w, h)

        # A drawing surface Windows can put on screen with see-through edges
        bmi = BITMAPINFOHEADER(biSize=ctypes.sizeof(BITMAPINFOHEADER), biWidth=w, biHeight=-h, biPlanes=1,
                               biBitCount=32, biCompression=0)
        bits = ctypes.c_void_p()
        bmp = gdi32.CreateDIBSection(self.memdc, ctypes.byref(bmi), 0, ctypes.byref(bits), None, 0)
        gdi32.SelectObject(self.memdc, bmp)
        if self.bmp:
            gdi32.DeleteObject(self.bmp)
        self.bmp, self.bits = bmp, bits

        # The pill itself, with a soft shadow underneath
        m, S = self.margin, SS
        big = Image.new("RGBA", (w * S, h * S), (0, 0, 0, 0))
        d = ImageDraw.Draw(big)
        box = (m * S, m * S, (m + self.pill_w) * S - 1, (m + self.pill_h) * S - 1)
        d.rounded_rectangle(box, radius=self.pill_h * S / 2, fill=RIM)
        rim = max(1, round(s)) * S
        d.rounded_rectangle((box[0] + rim, box[1] + rim, box[2] - rim, box[3] - rim),
                            radius=self.pill_h * S / 2 - rim, fill=PILL)
        pill = _shrink(big, (w, h))
        shadow = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        drop = round(2 * s)
        ImageDraw.Draw(shadow).rounded_rectangle((m, m + drop, m + self.pill_w - 1, m + self.pill_h - 1 + drop),
                                                 radius=self.pill_h / 2, fill=(0, 0, 0, 110))
        self.background = Image.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(5 * s)), pill)

    # --- Every frame (30 times a second) ------------------------------------------------
    def tick(self):
        now = time.perf_counter()
        dt, self.last_tick = min(now - self.last_tick, 0.1), now
        if self.previewing and now > self.preview_until:  # the style preview is over
            self.previewing = False
            self.state = "idle"
        wanted = self.state != "idle"
        if wanted:
            self.look = self.state
            if not self.visible:
                self.appear()
        if not self.visible:
            return
        if self.style != self.built_style:  # a new style was picked while the pill is showing
            self.appear(fresh=False)
        # fade in quickly, fade out a little slower
        self.alpha = min(1.0, self.alpha + dt / 0.12) if wanted else max(0.0, self.alpha - dt / 0.22)
        if self.alpha <= 0:
            user32.ShowWindow(self.hwnd, SW_HIDE)
            self.visible = self.on_screen = False
            return
        self.update_level()
        self.push(self.draw(now))
        if not self.on_screen:
            user32.SetWindowPos(self.hwnd, HWND_TOPMOST, 0, 0, 0, 0, SWP_SHOW_NO_FOCUS)
            self.on_screen = True

    def update_level(self):
        """Turn the loudest mic block since the last frame into a 0-1 bar height."""
        if self.fresh:
            peak, self.peak, self.fresh = self.peak, 0.0, False
            db = 20 * math.log10(peak + 1e-9)
            self.raw = min(1.0, max(0.0, (db - QUIET_DB) / (LOUD_DB - QUIET_DB)))
        if self.look != "recording" or self.state == "idle":
            self.raw = 0.0
        # jump up straight away, fall back gently, so the bars don't flicker
        self.level = self.raw if self.raw > self.level else self.level * 0.7 + self.raw * 0.3
        self.history = [self.level] + self.history[:-1]

    def draw(self, now):
        """Draw one frame: the fixed pill, then the chosen style's moving parts on top."""
        w, h = self.size
        self.u = self.scale * SS                        # pixels per size unit on the 4x drawing
        self.x0 = self.margin * SS                      # the pill's left edge on the 4x drawing
        self.cy = (self.margin + self.pill_h / 2) * SS  # the pill's middle, top to bottom
        self.now, self.working = now, self.look == "working"
        img = Image.new("RGBA", (w * SS, h * SS), (0, 0, 0, 0))
        self.canvas = img
        under =getattr(self, "draw_" + self.built_style)(img, ImageDraw.Draw(img))
        frame = self.background if under is None else Image.alpha_composite(self.background, under)
        return Image.alpha_composite(frame, _shrink(img, (w, h)))

    # --- Shared pieces ------------------------------------------------------------------
    # Positions and sizes below are in "size units": 1 unit = 1 pixel at 100% scaling and SIZE 1.0.
    def X(self, units):
        """A position across the pill, in size units, as pixels on the 4x drawing."""
        return self.x0 + units * self.u

    def pulse(self):
        return 0.55 + 0.45 * math.cos(self.now * 2 * math.pi * 0.8)

    def mark(self):
        """Soundly's Bar S on the left of the pill (where the red dot used to be)."""
        self.logo(self.X(17), self.cy, S_BOX)

    def logo(self, cx, cy, box):
        """The Bar S centred on (cx, cy), box size units wide: in its own colours while listening
        (pulsing slowly in hands-free), orange while Soundly writes."""
        px = max(8, round(box * self.u))
        key = (px, self.working)
        if key not in self.logos:
            self.logos[key] = _bar_s(px, ORANGE if self.working else None)
        pic = self.logos[key]
        if not self.working and self.handsfree:
            f = self.pulse()
            pic = pic.copy()
            pic.putalpha(pic.getchannel("A").point(lambda v: round(v * f)))
        self.canvas.alpha_composite(pic, dest=(round(cx - px / 2), round(cy - px / 2)))

    def bar_value(self, i, n):
        """(shape, height 0-1) for bar i of n. The centre bar is the newest sound; older sound
        ripples out to both sides. shape makes the middle bars taller than the outer ones."""
        k = abs(i - (n - 1) // 2)
        shape = 0.55 + 0.45 * math.cos(math.pi * k / (n - 1))
        if self.working:
            return shape, 0.25 + 0.45 * (0.5 + 0.5 * math.sin(self.now * 7 - k * 0.9))
        v = self.history[k]
        if v > 0.03:
            v *= 0.88 + 0.12 * math.sin(self.now * 11 + i * 1.9)  # a little life, like a real voice
        return shape, v

    def sweep(self, i, n, speed=0.9):
        """0-1: how close bar i is to the orange highlight that travels across while Soundly works."""
        pos = ((self.now * speed) % 1.4 - 0.2) * (n - 1)
        return max(0.0, 1 - abs(i - pos) / 2.5)

    def font(self, px):
        px = round(px)
        if px not in self.fonts:
            try:
                self.fonts[px] = ImageFont.truetype("consola.ttf", px)  # Consolas: digits all the same width
            except OSError:
                self.fonts[px] = ImageFont.load_default(px)
        return self.fonts[px]

    # --- The six styles -------------------------------------------------------------------
    def draw_aurora(self, img, d):
        """11 bars that grow from the middle and warm from teal to pink as you get louder."""
        self.mark()
        for i in range(11):
            shape, v = self.bar_value(i, 11)
            colour = ORANGE if self.working else _colour(shape * v)
            _rbar(d, self.X(31 + i * 6), self.cy, 3 * self.u, (3 + 15 * shape * v) * self.u, colour)

    def draw_spectrum(self, img, d):
        """15 bars, each with its own rainbow colour; your voice shows as height."""
        self.mark()
        n = 15
        for i in range(n):
            if self.working:
                w = self.sweep(i, n)
                h = 3 + 15 * (0.2 + 0.5 * w)
                colour = ORANGE[:3] + (round(255 * (0.35 + 0.65 * w)),) if w > 0.05 else (255, 255, 255, 51)
            else:
                shape, v = self.bar_value(i, n)
                h = 3 + 15 * shape * v
                r, g, b = colorsys.hls_to_rgb(i / (n - 1) * 285 / 360, 0.62, 0.88)  # red ... violet
                colour = (round(r * 255), round(g * 255), round(b * 255), 255 if v > 0.03 else 153)
            _rbar(d, self.X(31 + i * 5.2), self.cy, 2.6 * self.u, h * self.u, colour)

    def draw_silk(self, img, d):
        """Three soft coloured waves that swell with your voice."""
        self.mark()
        u, x0, width = self.u, self.X(29), (120 - 29 - 15) * self.u
        if self.working:
            amp = 6 * u
            waves = [((245, 158, 11), 1.5, 5, 0, 1), ((245, 158, 11), 2.2, -3.5, 1.3, .45),
                     ((253, 230, 138), 1.1, 4, 2.4, .35)]
        else:
            amp = (1.2 + sum(self.history[:3]) / 3 * 11) * u
            waves = [((34, 211, 238), 1.6, 3.1, 0, .9), ((167, 139, 250), 2.3, -2.4, 1.7, .9),
                     ((244, 114, 182), 1.1, 4.2, 3.1, .9)]
        for colour, freq, speed, phase, alpha in waves:  # each wave: colour, wiggles, speed, offset, opacity
            points = []
            for j in range(61):
                t = j / 60
                fade = math.sin(math.pi * t) ** 1.5  # flat at both ends, widest in the middle
                points.append((x0 + t * width,
                               self.cy + math.sin(t * math.pi * 2 * freq + self.now * speed + phase) * amp * fade))
            layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
            ImageDraw.Draw(layer).line(points, fill=colour + (round(255 * alpha),), width=max(1, round(1.7 * u)),
                                       joint="curve")
            img.alpha_composite(layer)  # so the waves blend where they cross

    def draw_timeline(self, img, d):
        """A timer, then your voice scrolling right to left like a voice-memo recorder."""
        self.mark()
        u, n, right = self.u, 19, self.X(150 - 14)
        secs = int(self.rec_frozen if self.working else self.now - self.rec_start)
        d.text((self.X(26), self.cy), f"{secs // 60}:{secs % 60:02d}", font=self.font(11 * u),
               fill=(255, 255, 255, 235), anchor="lm")
        for j in range(n):  # j = 0 is the newest sound, at the right; each bar is 0.1 seconds
            if self.working:
                w = self.sweep(n - 1 - j, n, 1.1)
                h = 6.5 + 8 * w
                colour = ORANGE[:3] + (round(255 * (0.35 + 0.65 * w)),) if w > 0.05 else (255, 255, 255, 46)
            else:
                h = 2.5 + 17.5 * max(self.history[j * 3: j * 3 + 3])
                colour = (52, 211, 153, round(255 * (0.3 + 0.7 * (1 - j / n))))  # older sound fades
            _rbar(d, right - 2 * u - j * 4 * u, self.cy, 2 * u, h * u, colour)

    def draw_orb(self, img, d):
        """A glowing ball that grows and sends out rings as you speak."""
        u, cx, cy, R = self.u, self.X(22), self.cy, 22 * self.u
        if self.working:  # an orange ball with a spinning arc around it
            r = 9 * u
            _ball(img, cx, cy, r, AMBER_BALL)
            start = math.degrees(self.now * 5) % 360
            d.arc((cx - 15.5 * u, cy - 15.5 * u, cx + 15.5 * u, cy + 15.5 * u), start, start + 144,
                  fill=ORANGE, width=round(2.2 * u))
            self.orb_badge(d, cx, cy, R)
            return self.glow(r, (245, 158, 11), 10)
        lvl = self.history[0]
        for offset in (0, 0.5):  # two rings ripple outwards, stronger when you're louder
            ph = (self.now * 1.4 + offset) % 1
            a = round(255 * (1 - ph) * lvl * 0.7)
            if a > 3:
                _circle(d, cx, cy, (10 + ph * 11) * u, outline=(196, 181, 253, a), width=max(1, round(1.2 * u)))
        quiet = lvl < 0.03
        r = (8.5 + lvl * 7 + (math.sin(self.now * 2.2) * 0.5 if quiet else 0)) * u  # gently breathes in silence
        _ball(img, cx, cy, r, BALL, 0.8 if quiet else 1.0)
        if self.handsfree:
            _circle(d, cx, cy, R - 2 * u, outline=RED[:3] + (round(255 * self.pulse()),),
                    width=max(1, round(1.6 * u)))
        self.orb_badge(d, cx, cy, R)
        return self.glow(r, (167, 139, 250), 6 + lvl * 18)

    def orb_badge(self, d, cx, cy, R):
        """The Bar S on a small dark badge at the ball's top-right corner."""
        u, bx, by = self.u, cx + R * .68, cy - R * .68
        _circle(d, bx, by, 8.2 * u, fill=RIM[:3] + (60,))         # faint light edge
        _circle(d, bx, by, 7.6 * u, fill=PILL[:3] + (255,))
        self.logo(bx, by, S_BADGE)

    def glow(self, r, colour, blur):
        """A soft coloured light behind the ball (drawn at normal size, then blurred)."""
        w, h = self.size
        under = Image.new("RGBA", (w, h), colour + (0,))
        cx, cy, rr = self.X(22) / SS, self.cy / SS, r / SS
        ImageDraw.Draw(under).ellipse((cx - rr, cy - rr, cx + rr, cy + rr), fill=colour + (220,))
        return under.filter(ImageFilter.GaussianBlur(blur / 2 / SIZE * self.scale))

    def draw_meter(self, img, d):
        """13 columns of green, yellow and red lights, like a music mixing desk."""
        self.mark()
        u, n, seg_h, seg_gap = self.u, 13, 2.6, 1.2
        bottom = self.cy + (5 * seg_h + 4 * seg_gap) / 2 * u
        scan = (math.sin(self.now * 3) * 0.5 + 0.5) * (n - 1)  # while working: a light sweeps back and forth
        for i in range(n):
            if self.working:
                lit = round(max(0.0, 1 - abs(i - scan) / 2) * 5)
            else:
                shape, v = self.bar_value(i, n)
                lit = max(1, round(shape * v * 5)) if v > 0.04 else 0
            x = self.X(31 + i * 5.8)
            for s in range(5):
                y = bottom - s * (seg_h + seg_gap) * u
                colour = (ORANGE if self.working else METER[s]) if s < lit else (255, 255, 255, 20)
                d.rounded_rectangle((x, y - seg_h * u, x + 3.4 * u, y), radius=0.8 * u, fill=colour)

    def push(self, img):
        """Hand the finished picture to Windows, at the current fade level."""
        a = np.asarray(img)
        px = np.empty_like(a)
        alpha = a[..., 3:4].astype(np.uint16)
        px[..., :3] = (a[..., 2::-1].astype(np.uint16) * alpha + 127) // 255  # RGB -> BGR, pre-multiplied
        px[..., 3] = a[..., 3]
        gdi32.GdiFlush()
        ctypes.memmove(self.bits, px.ctypes.data, px.nbytes)
        x, y, w, h = self.rect
        blend = BLENDFUNCTION(0, 0, round(self.alpha * 255), 1)
        user32.UpdateLayeredWindow(self.hwnd, None, ctypes.byref(wintypes.POINT(x, y)),
                                   ctypes.byref(wintypes.SIZE(w, h)), self.memdc,
                                   ctypes.byref(wintypes.POINT(0, 0)), 0, ctypes.byref(blend), ULW_ALPHA)


def _colour(height):
    """Colour for a bar this tall (0 = silent dot, 1 = full height), blended from COLOURS."""
    for (h0, c0), (h1, c1) in zip(COLOURS, COLOURS[1:]):
        if height <= h1:
            t = max(0.0, (height - h0) / (h1 - h0))
            return tuple(round(a + (b - a) * t) for a, b in zip(c0, c1)) + (255,)
    return COLOURS[-1][1] + (255,)


def _bar_s(px, solid=None):
    """Soundly's Bar S as a px x px picture with a see-through background.
    solid = one colour for every bar (orange while working); None = the logo's own colours."""
    k = px / 48
    points = []
    for p0, p1, p2, p3 in S_CURVES:  # walk along each curve of the S
        for j in range(25):
            t = j / 24
            a, b, c, e = (1 - t) ** 3, 3 * (1 - t) ** 2 * t, 3 * (1 - t) * t * t, t ** 3
            points.append(((a * p0[0] + b * p1[0] + c * p2[0] + e * p3[0]) * k,
                           (a * p0[1] + b * p1[1] + c * p2[1] + e * p3[1]) * k))
    shape = Image.new("L", (px, px), 0)  # white where the S is
    sd = ImageDraw.Draw(shape)
    sd.line(points, fill=255, width=max(1, round(S_THICK * k)), joint="curve")
    for x, y in (points[0], points[-1]):  # round ends
        _circle(sd, x, y, S_THICK * k / 2, fill=255)
    bars = Image.new("RGBA", (px, px), (0, 0, 0, 0))
    bd = ImageDraw.Draw(bars)
    for left, colour in S_BARS:
        bd.rounded_rectangle((left * k, 2 * k, (left + S_BAR_W) * k, 46 * k), radius=S_BAR_W / 2 * k,
                             fill=(solid or colour)[:3] + (255,))
    bars.putalpha(ImageChops.multiply(bars.getchannel("A"), shape))  # keep only the bars inside the S
    return bars


def _rbar(d, x, cy, w, h, fill):
    """A bar with round ends, centred on cy."""
    h = max(h, w)
    d.rounded_rectangle((x, cy - h / 2, x + w, cy + h / 2), radius=w / 2, fill=fill)


def _circle(d, x, y, r, fill=None, outline=None, width=0):
    d.ellipse((x - r, y - r, x + r, y + r), fill=fill, outline=outline, width=width)


def _ball(img, cx, cy, r, stops, alpha=1.0):
    """A shiny ball: light at the top-left, blending through the colours in stops towards the edge."""
    x0, y0, size = int(cx - r) - 1, int(cy - r) - 1, int(2 * r) + 3
    ys, xs = np.mgrid[0:size, 0:size].astype(np.float32) + 0.5
    xs += x0
    ys += y0
    t = np.clip(np.hypot(xs - (cx - 0.3 * r), ys - (cy - 0.35 * r)) / (1.3 * r), 0, 1)
    rgba = np.zeros((size, size, 4), np.uint8)
    for ch in range(3):
        rgba[..., ch] = np.interp(t, [p for p, _ in stops], [c[ch] for _, c in stops])
    rgba[..., 3] = np.where(np.hypot(xs - cx, ys - cy) <= r, round(255 * alpha), 0)
    img.alpha_composite(Image.fromarray(rgba), dest=(x0, y0))


def _shrink(img, size):
    # shrink with see-through edges blended correctly
    return img.convert("RGBa").resize(size, Image.Resampling.BOX).convert("RGBA")


_bar = _SoundBar()


def _run_safely():
    try:
        _bar.run()
    except Exception as e:  # the sound bar is a nice-to-have: dictation keeps working without it
        print(f"  (sound bar stopped: {e})", flush=True)


def start():
    threading.Thread(target=_run_safely, daemon=True, name="sound bar").start()


def show(state, handsfree=False):
    """state: 'recording', 'working' or 'idle' (idle fades the pill away)."""
    b = _bar
    if state == "recording" and (b.state != "recording" or b.previewing):
        b.rec_start = time.perf_counter()  # a new recording: the Timeline timer starts at 0:00
    if state == "working" and b.state == "recording":
        b.rec_frozen = time.perf_counter() - b.rec_start  # the timer stops while Soundly writes
    b.previewing = False
    b.handsfree = handsfree
    b.state = state


def set_style(name):
    """Pick the look: one of the names in STYLES. Unknown names are ignored."""
    if name in STYLES:
        _bar.style = name


def current_style():
    return _bar.style


def preview(seconds=3):
    """Show the current style for a few seconds (after you pick one from the tray menu)."""
    if _bar.state != "idle" and not _bar.previewing:
        return  # Soundly is busy with a real dictation: don't interrupt its sound bar
    show("recording")
    _bar.preview_until = time.perf_counter() + seconds
    _bar.previewing = True


def previewing():
    return _bar.previewing


def feed(block):
    """Give the sound bar one block of microphone audio (called from the mic thread)."""
    rms = float(np.sqrt(np.mean(np.square(block))))
    if rms > _bar.peak:
        _bar.peak = rms
    _bar.fresh = True
