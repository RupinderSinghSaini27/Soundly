"""Talk back: Soundly reads Claude Code's replies aloud.

How it fits together
  1. When Claude Code finishes a reply, its "Stop" hook runs talkback_hook.py.
  2. That script sends the reply's text to Soundly at http://127.0.0.1:47811/speak.
  3. If the tray switch "Talk back" is on, Soundly speaks it with the Kokoro voice,
     sentence by sentence, on the processor (4 threads, so the rest of the PC stays quick).

Stop it mid-sentence with Esc (or by holding Right Ctrl to dictate).
Measured 26 Nov 2026 on the i5-14600K: first words after ~0.7 s, ~6% processor while talking.

Use from soundly.py:
  talkback.start(is_on, is_busy)   once, at startup (loads the voice in the background)
  talkback.say(text)               speak text now (stops anything already being spoken)
  talkback.stop()                  stop talking; returns True if it was talking
  talkback.speaking()              True while talking
"""
import json
import os
import queue
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import numpy as np
import sounddevice as sd

HERE = os.path.dirname(os.path.abspath(__file__))
MODEL = os.path.join(HERE, "models", "kokoro-v1.0.onnx")
VOICES = os.path.join(HERE, "models", "voices-v1.0.bin")
VOICE = "af_heart"      # Kokoro's warm US English voice. Others: am_michael, bf_emma, bm_george
SPEED = 1.0             # 1.1 = a little faster
THREADS = 4             # processor threads for the voice: ~6% of the processor while talking
PORT = 47811            # where talkback_hook.py sends replies (only this PC can reach it)
RATE = 24000            # Kokoro's sample rate

_tts = None
_ready = False
_cancel = threading.Event()      # set = stop the current speech
_talking = threading.Event()     # set while a reply is being spoken
_is_on = lambda: True
_is_busy = lambda: False


# --- 1. Turn a written reply into words worth hearing ------------------------------------
def speakable(text):
    """Strip what sounds like gibberish read aloud: code, tables, links, file paths, symbols."""
    text = re.sub(r"```.*?(```|$)", " ", text, flags=re.S)                 # code blocks
    lines = []
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("|") or re.fullmatch(r"[-=*_ ]{3,}", s):  # tables, dividers
            continue
        s = re.sub(r"^#+\s*", "", s)                                        # headings
        s = re.sub(r"^(\s*[-*+•]|\s*\d+[.)])\s+", "", s)                    # bullets, numbered points
        s = s.lstrip("> ")
        if not re.search(r"[.!?:;]$", s):
            s += "."                                                        # each line ends a sentence
        lines.append(s)
    text = " ".join(lines)
    text = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", lambda m: " " if re.fullmatch(r"\S*[./\\]\S*", m.group(1))
                  else m.group(1), text)                                    # [words](link) -> words; file links dropped
    text = re.sub(r"`([^`]*)`", lambda m: " " if re.search(r"[\\/._()=<>{}:]", m.group(1))
                  or len(m.group(1)) > 30 else m.group(1), text)          # code-ish `bits` dropped
    text = re.sub(r"https?://\S+", " ", text)                               # web addresses
    text = re.sub(r"\b[A-Za-z]:[\\/]\S*", " ", text)                        # D:\... file paths
    text = re.sub(r"\*\*|__|\*|~~", "", text)                               # bold / italics marks
    for a, b in (("→", " to "), ("->", " to "), ("×", " times "), ("&", " and "), ("e.g.", "for example"),
                 ("i.e.", "that is"), ("~", "about "), ("≈", "about "), ("—", ", "), ("–", " to ")):
        text = text.replace(a, b)
    text = re.sub(r"\(\s*\)", "", text)
    text = re.sub(r"\s+([.,!?;:])", r"\1", text)
    text = re.sub(r"[:;,]\s*\.", ".", text)       # "snapshot:." -> "snapshot."
    text = re.sub(r"([.!?])[.:;]+", r"\1", text)
    return re.sub(r"\s+", " ", text).strip()


def sentences(text):
    """Split into sentences (each spoken as soon as it's ready), keeping each piece a sensible size."""
    parts, out = re.split(r"(?<=[.!?])\s+", text), []
    for p in parts:
        while len(p) > 300:  # very long sentence: break at a comma near the middle
            cut = p.rfind(", ", 0, 300)
            cut = cut + 1 if cut > 80 else 300
            out.append(p[:cut].strip())
            p = p[cut:].strip()
        if re.search(r"[A-Za-z0-9]", p):
            out.append(p)
    return out


# --- 2. Speak -----------------------------------------------------------------------------
def say(text):
    """Speak text now. Anything already being spoken stops first."""
    global _cancel
    if not _ready:
        print("  (talk back: the voice is still loading)", flush=True)
        return
    stop()
    pieces = sentences(speakable(text))
    if not pieces:
        return
    cancel = _cancel = threading.Event()
    _talking.set()
    print(f"  TALK BACK: speaking {len(pieces)} sentence(s)", flush=True)
    ready = queue.Queue(maxsize=3)  # voice made ahead of time, at most 3 sentences
    threading.Thread(target=_make, args=(pieces, ready, cancel), daemon=True, name="talkback voice").start()
    threading.Thread(target=_play, args=(ready, cancel), daemon=True, name="talkback speaker").start()


def _make(pieces, ready, cancel):
    try:
        for p in pieces:
            if cancel.is_set():
                break
            audio, _ = _tts.create(p, voice=VOICE, speed=SPEED, lang="en-us")
            while not cancel.is_set():
                try:
                    ready.put(audio.astype(np.float32), timeout=0.2)
                    break
                except queue.Full:
                    pass
    except Exception as e:
        print(f"  (talk back: couldn't make the voice: {e})", flush=True)
    finally:
        try:
            ready.put(None, timeout=1)  # "no more sentences"
        except queue.Full:  # the speaker was stopped and isn't listening any more
            pass


def _play(ready, cancel):
    try:
        with sd.OutputStream(samplerate=RATE, channels=1, dtype="float32") as out:
            while not cancel.is_set():
                audio = ready.get()
                if audio is None:
                    break
                while _is_busy() and not cancel.is_set():  # you're dictating: wait, so the mic doesn't hear me
                    time.sleep(0.1)
                pause = np.zeros(int(RATE * 0.12), np.float32)  # a short breath between sentences
                for i in range(0, len(audio), 2400):  # 0.1 s at a time, so Esc stops it at once
                    if cancel.is_set():
                        break
                    out.write(audio[i:i + 2400])
                if not cancel.is_set():
                    out.write(pause)
    except Exception as e:
        print(f"  (talk back: couldn't play sound: {e})", flush=True)
    finally:
        if _cancel is cancel:
            _talking.clear()


def stop():
    """Stop talking. Returns True if something was being spoken."""
    was = _talking.is_set()
    _cancel.set()
    _talking.clear()
    return was


def speaking():
    return _talking.is_set()


# --- 3. Receive replies from Claude Code ----------------------------------------------------
class _Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        if self.path != "/speak":
            self.send_response(404)
            self.end_headers()
            return
        try:
            body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            text = json.loads(body.decode("utf-8")).get("text", "")
        except Exception:
            text = ""
        self.send_response(200)
        self.end_headers()
        if text.strip() and _is_on():
            threading.Thread(target=say, args=(text,), daemon=True).start()

    def log_message(self, *args):  # keep soundly.log tidy
        pass


def _load():
    global _tts, _ready
    try:
        import onnxruntime as ort
        from kokoro_onnx import Kokoro
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = THREADS
        session = ort.InferenceSession(MODEL, opts, providers=["CPUExecutionProvider"])
        _tts = Kokoro.from_session(session, VOICES)
        _tts.create("Ready.", voice=VOICE, lang="en-us")  # warm-up: the first one is slow
        _ready = True
        print("  Talk back voice ready.", flush=True)
    except Exception as e:
        print(f"  (talk back unavailable: couldn't load the voice: {e})", flush=True)
        return
    try:
        server = ThreadingHTTPServer(("127.0.0.1", PORT), _Handler)
    except OSError as e:
        print(f"  (talk back unavailable: port {PORT} is taken: {e})", flush=True)
        return
    server.serve_forever()


def start(is_on, is_busy):
    """is_on(): is the tray switch on?  is_busy(): is Soundly recording right now?"""
    global _is_on, _is_busy
    _is_on, _is_busy = is_on, is_busy
    threading.Thread(target=_load, daemon=True, name="talkback").start()
