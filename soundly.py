"""Soundly: hold Right Ctrl, speak, release -> cleaned-up text is pasted where your cursor is.

Keys
  Hold Right Ctrl ............ talk while held
  Double-tap Right Ctrl ...... hands-free; tap again to finish, Esc to cancel
  Right Ctrl + Backspace ..... undo the last Soundly paste   (or say "undo that")
  Right Ctrl + R ............. swap the last paste for the raw transcript   (or say "raw version")
  Right Ctrl + M ............. switch Clean <-> Prompt mode   (or say "prompt mode" / "clean mode")
  Esc ........................ stop Talk back mid-sentence

While you talk, a small sound bar at the bottom of the screen moves with your voice (overlay.py).
Talk back (tray switch): Claude Code's replies are read aloud (talkback.py + talkback_hook.py).
"""

import ctypes
import datetime
import glob
import json
import os
import queue
import re
import sys
import threading
import time
import wave
import winsound



def alert(text, warning=False):
    """A small pop-up box, for problems you need to know about even with no console window."""
    ctypes.windll.user32.MessageBoxW(None, text, "Soundly", (0x30 if warning else 0x40) | 0x10000)


# Only one Soundly at a time: two would paste every dictation twice.
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
kernel32.CreateMutexW(None, False, "Soundly_single_instance")  # a name only one program can hold
if ctypes.get_last_error() == 183:  # 183 = "already exists": another Soundly holds it
    alert("Soundly is already running.\n\nLook for the coloured dot by the clock.")
    sys.exit(0)

os.environ["HF_HUB_DISABLE_SYMLINKS_WARNING"] = "1"
if sys.stdout is None:  # started with no console window (pythonw): send messages to soundly.log instead
    sys.stdout = sys.stderr = open(
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "soundly.log"), "w", encoding="utf-8", buffering=1
    )
for d in glob.glob(os.path.join(sys.prefix, "Lib", "site-packages", "nvidia", "*", "bin")):
    os.add_dll_directory(d)
    os.environ["PATH"] = d + os.pathsep + os.environ["PATH"]

import numpy as np
import pyperclip
import pystray
import sounddevice as sd
from PIL import Image, ImageDraw
from faster_whisper import WhisperModel
from pynput import keyboard, mouse

import ollama_check
import overlay
import talkback
from cleanup import VOCABULARY, cleanup, wait_for_ollama

RATE = 16000
TALK_KEY = keyboard.Key.ctrl_r
MIN_SECONDS = 0.4  # presses shorter than this are "taps", not hold-to-talk
# Shown to Whisper as "what came before" so it writes down Hindi/Hinglish faithfully in Roman letters (tested
# 27 Nov, step14_test_hindi.py). Without it, Hinglish was garbled, looped, or loosely translated by Whisper itself.
# English dictations are unchanged by it. cleanup.to_english() then translates the Hindi into English.
HINGLISH_HINT = ("Okay so basically mujhe yeh feature chahiye, kyunki kal wali file thodi slow thi. "
                 "Can you please check karo?")
DOUBLE_TAP_GAP = 0.4  # two taps within this many seconds = hands-free mode
HERE = os.path.dirname(os.path.abspath(__file__))
LOG_FILE = os.path.join(HERE, "dictations.log")
SETTINGS_FILE = os.path.join(HERE, "settings.json")


def load_settings():
    try:
        with open(SETTINGS_FILE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_settings():
    with open(SETTINGS_FILE, "w", encoding="utf-8") as f:
        json.dump({"mode": MODE, "bar_style": overlay.current_style(), "talkback": TALKBACK}, f)


MODE = load_settings().get("mode", "prompt")  # "prompt" (default) or "clean"; remembered between restarts
TALKBACK = load_settings().get("talkback", False)  # read Claude Code's replies aloud? (tray switch)
overlay.set_style(load_settings().get("bar_style", "aurora"))  # the sound bar's look, also remembered

# Windows key codes used by the hotkey filter
VK_RCONTROL, VK_BACK, VK_R, VK_M, VK_ESCAPE = 0xA3, 0x08, 0x52, 0x4D, 0x1B
WM_KEYDOWN, WM_SYSKEYDOWN, WM_KEYUP, WM_SYSKEYUP = 0x100, 0x104, 0x101, 0x105
HOTKEYS = {VK_BACK: "undo", VK_R: "raw", VK_M: "toggle"}

# Spoken commands: if the whole dictation is one of these, do the action instead of pasting
SPOKEN = {
    "undo": "undo", "undo that": "undo",
    "raw": "raw", "raw version": "raw", "use raw": "raw", "use the raw version": "raw", "paste raw": "raw",
    "prompt mode": "prompt", "switch to prompt mode": "prompt",
    "clean mode": "clean", "switch to clean mode": "clean", "normal mode": "clean",
}

kb = keyboard.Controller()
lock = threading.Lock()  # protects the recording state below
paste_lock = threading.Lock()  # one paste / undo at a time
ollama_lock = threading.Lock()  # a dictation's cleanup and an Ollama restart never happen at the same time
recording = False
processing = False  # True while a dictation is being transcribed / cleaned up
handsfree = False
ignore_next_release = False
press_time = 0.0
last_tap_time = 0.0
chunks = []
rctrl_down = False
esc_eaten = False  # True between an Esc press that stopped Talk back and its release
pending_action = None  # "undo" / "raw", run when Right Ctrl is released
# What Soundly last pasted, so it can be undone. "valid" turns False once you type or click elsewhere.
last = {"text": "", "raw": "", "valid": False}


# --- Tray icon: a coloured dot by the clock ---------------------------------------------
COLOURS = {"prompt": (37, 99, 235), "clean": (22, 163, 74), "recording": (220, 38, 38), "working": (245, 158, 11)}
tray = None


def dot(rgb):
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    ImageDraw.Draw(img).ellipse((6, 6, 58, 58), fill=rgb + (255,), outline=(255, 255, 255, 255), width=4)
    return img


ICONS = {name: dot(rgb) for name, rgb in COLOURS.items()}


def set_state(state):
    """state: 'idle', 'recording' or 'working'. Idle shows the current mode's colour."""
    overlay.show(state, handsfree)  # the sound bar at the bottom of the screen
    if tray is None:
        return
    key = MODE if state == "idle" else state
    tray.icon = ICONS[key]
    tray.title = {"recording": "Soundly: recording...", "working": "Soundly: working..."}.get(
        state, f"Soundly: ready ({MODE.capitalize()} mode)")


def beep(freq, ms):
    threading.Thread(target=winsound.Beep, args=(freq, ms), daemon=True).start()


def buzz():  # "can't do that"
    beep(200, 250)


def log(kind, **fields):
    stamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    lines = [f"[{stamp}] {kind}"] + [f"  {k.upper()}: {v}" for k, v in fields.items()]
    with open(LOG_FILE, "a", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n\n")


# --- 1. Load and warm up both models -------------------------------------------------
print("Loading speech model...")
whisper = WhisperModel("large-v3-turbo", device="cuda", compute_type="float16")
list(whisper.transcribe(np.zeros(RATE, dtype=np.float32), language="en")[0])
print("Loading cleanup AI...")
if not wait_for_ollama():  # right after the PC starts, Ollama may still be starting up
    print("Ollama did not answer within 3 minutes, so Soundly stopped.", flush=True)
    alert("Soundly can't reach Ollama (its cleanup AI), so it stopped.\n\n"
          "Start Ollama from the Start menu, then start Soundly again.", warning=True)
    sys.exit(1)

CPU_WARNING = ("Soundly's cleanup AI is running on the slow CPU instead of the graphics card, "
               "even after restarting Ollama.\n\nDictation still works, but each one will take 10-30 seconds. "
               "Restarting the PC usually fixes it.")


def warn_cpu():
    threading.Thread(target=alert, args=(CPU_WARNING, True), daemon=True).start()  # pop-up that doesn't pause Soundly


# Safety check: is the cleanup AI on the graphics card? If Ollama started without seeing it
# (this happened after an Ollama update on 25 Nov), restart Ollama. See ollama_check.py.
where = ollama_check.make_sure_on_gpu()
print(f"  GPU CHECK: cleanup AI is on the {where.upper() if where else 'UNKNOWN'}.")
if where == "split":
    print("  (the graphics card is nearly full, e.g. a game or video editor is open, so part of it is on the CPU)")
elif where == "cpu":
    warn_cpu()


# --- 2. Microphone: always open, we only keep audio while recording ------------------
def on_audio(indata, frames, t, status):
    if recording:
        chunks.append(indata.copy())
    if recording or overlay.previewing():
        overlay.feed(indata)  # makes the sound bar move with your voice


mic = sd.InputStream(samplerate=RATE, channels=1, dtype="float32", callback=on_audio)
mic.start()


# --- 3. Paste, undo, swap to raw -----------------------------------------------------
def paste(text, raw):
    """Paste text at the cursor, then put the old clipboard back. Call while holding paste_lock."""
    text = text.replace("\r\n", "\n")
    old = pyperclip.paste()
    pyperclip.copy(text)
    time.sleep(0.05)
    with kb.pressed(keyboard.Key.ctrl):
        kb.press("v")
        kb.release("v")
    time.sleep(0.3)  # give the app time to paste before we put the old clipboard back
    pyperclip.copy(old)
    last.update(text=text, raw=raw, valid=True)


def erase_last():
    """Delete the last pasted text with Backspace. Returns False if it is no longer safe."""
    if not last["valid"] or not last["text"]:
        print("  (can't undo: nothing to undo, or you typed/clicked since the last paste)")
        buzz()
        return False
    for _ in range(len(last["text"])):
        kb.press(keyboard.Key.backspace)
        kb.release(keyboard.Key.backspace)
    last["valid"] = False
    return True


def set_mode(new_mode):
    global MODE
    MODE = new_mode
    save_settings()
    set_state("idle")
    notes = (523, 659, 784) if MODE == "prompt" else (784, 659, 523)  # rising = prompt, falling = clean
    for i, n in enumerate(notes):
        threading.Timer(i * 0.1, beep, args=(n, 80)).start()
    print(f"  MODE: {MODE.upper()}")


def do_action(action):
    if action in ("prompt", "clean"):
        set_mode(action)
        return
    if action == "toggle":
        set_mode("clean" if MODE == "prompt" else "prompt")
        return
    with paste_lock:
        if action == "undo":
            removed = last["text"]
            if erase_last():
                beep(660, 60)
                threading.Timer(0.08, beep, args=(440, 90)).start()
                print(f"  UNDO: removed {removed.strip()!r}")
                log("UNDO", removed=removed.strip())
        elif action == "raw":
            raw = last["raw"]
            if last["valid"] and raw and raw + " " != last["text"] and erase_last():
                paste(raw + " ", raw)
                print(f"  SWAPPED TO RAW: {raw}")
                log("SWAPPED TO RAW", raw=raw)
            elif last["valid"] and raw + " " == last["text"]:
                print("  (already the raw version)")
            else:
                buzz()
                print("  (can't swap to raw: nothing to swap, or you typed/clicked since the last paste)")


REC_DIR = os.path.join(HERE, "recordings")
KEEP_RECORDINGS = 50


def save_recording(audio):
    """Keep the audio of every dictation (the newest 50), so your words survive even if a later step fails."""
    try:
        os.makedirs(REC_DIR, exist_ok=True)
        path = os.path.join(REC_DIR, datetime.datetime.now().strftime("%Y-%m-%d_%H-%M-%S") + ".wav")
        with wave.open(path, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(RATE)
            w.writeframes((np.clip(audio, -1, 1) * 32767).astype(np.int16).tobytes())
        for old in sorted(glob.glob(os.path.join(REC_DIR, "*.wav")))[:-KEEP_RECORDINGS]:
            os.remove(old)
    except Exception as e:
        print(f"  (couldn't save the recording: {e})", flush=True)


def process(audio):
    global processing
    processing = True
    set_state("working")
    save_recording(audio)
    try:
        _process(audio)
    finally:
        processing = False
        set_state("idle")


# Made-up text (15 Dec): Whisper listens in 30-second windows. When the last window holds only a little real
# sound, the rest is silence, and Whisper sometimes invents words there ("Transcription by CastingWords",
# "I mean, right" over and over, Russian/Vietnamese words). Those segments start at or after the real end
# of the recording. Letters from scripts the speaker never uses (Cyrillic, Greek, Chinese, Japanese, Korean,
# Thai, Hebrew) are also dropped. Arabic script stays: Whisper sometimes writes Hindi words in Urdu letters.
FOREIGN_WORD = re.compile(r"\S*[Ͱ-ϿЀ-ԯ֐-׿฀-๿"
                          r"぀-ヿ㐀-䶿一-鿿가-힯]\S*")


def _real_text(segment, seconds):
    if segment.start >= seconds - 0.3:
        print(f"  (dropped made-up text after the recording ended: {segment.text.strip()!r})")
        return ""
    text = FOREIGN_WORD.sub("", segment.text)
    if text != segment.text:
        print(f"  (dropped foreign-script words from: {segment.text.strip()!r})")
    return re.sub(r"\s{2,}", " ", text).strip()


def _process(audio):
    t0 = time.time()
    segments, _ = whisper.transcribe(
        audio, language="en", beam_size=5, vad_filter=True,
        hotwords=", ".join(VOCABULARY) or None,  # nudges Whisper to hear these names correctly
        initial_prompt=HINGLISH_HINT,  # Hindi/Hinglish comes out in Roman letters instead of translated (step 14)
    )
    raw = " ".join(t for t in (_real_text(s, len(audio) / RATE) for s in segments) if t).strip()
    if not raw:
        print("  (heard nothing)")
        return
    command = SPOKEN.get(re.sub(r"[^a-z ]", "", raw.lower()).strip())
    if command:
        print(f"  SPOKEN COMMAND: {raw}")
        do_action(command)
        return
    try:
        with ollama_lock:  # if Soundly is restarting Ollama right now, wait for it to finish
            text = cleanup(raw, MODE)
    except Exception as e:  # never lose a dictation: paste what you said, uncleaned
        print(f"  (cleanup failed: {e}; pasting the raw transcript instead)")
        buzz()
        text = raw
    print(f"  RAW:   {raw}\n  {MODE.upper()}: {text}  ({time.time() - t0:.2f}s)")
    log(f"DICTATION ({MODE})", raw=raw, clean=text)
    with paste_lock:
        paste(text + " ", raw)


# --- 4. Hotkeys ----------------------------------------------------------------------
def finish():
    """Stop recording and send the audio off to be transcribed and pasted. Call while holding `lock`."""
    global recording, handsfree
    recording = handsfree = False
    audio = np.concatenate(chunks).flatten() if chunks else np.zeros(0, dtype=np.float32)
    beep(440, 60)
    if len(audio) >= MIN_SECONDS * RATE:
        threading.Thread(target=process, args=(audio,), daemon=True).start()
    else:
        set_state("idle")


def key_filter(msg, data):
    """Runs before every key event. Blocks our Right Ctrl + key shortcuts so the app never sees them."""
    global rctrl_down, pending_action, recording, esc_eaten
    if data.flags & 0x10:  # typed by Soundly itself (paste / undo), not by you
        return True
    is_down = msg in (WM_KEYDOWN, WM_SYSKEYDOWN)
    if data.vkCode == VK_ESCAPE and (esc_eaten or (is_down and talkback.speaking())):
        if is_down:  # Esc while Talk back is speaking: stop it, and don't pass Esc on to the app
            talkback.stop()
            esc_eaten = True
            print("  (talk back stopped)", flush=True)
        else:
            esc_eaten = False
        listener.suppress_event()
    if data.vkCode == VK_RCONTROL:
        rctrl_down = is_down
    elif rctrl_down and data.vkCode in HOTKEYS:
        if is_down:  # no lock here: waiting in this function can make Windows switch the key listener off
            pending_action = HOTKEYS[data.vkCode]
            if recording and not handsfree:
                recording = False  # it was a shortcut, not dictation: throw away the audio
        listener.suppress_event()  # the app never sees this key
    return True


# Windows switches a key listener off, silently, if it is ever slow to answer (7 Dec: every Right Ctrl press
# was ignored for hours). So the listener only drops each key into this queue, and key_worker does the real work.
key_events = queue.Queue()


def on_press(key, injected=False):
    key_events.put((handle_press, key, injected, time.time()))


def on_release(key, injected=False):
    key_events.put((handle_release, key, injected, time.time()))


def key_worker():
    while True:
        handler, key, injected, t = key_events.get()
        try:
            handler(key, injected, t)
        except Exception as e:
            print(f"  (key handling error: {e})", flush=True)


def handle_press(key, injected, t):
    global recording, handsfree, chunks, press_time, ignore_next_release
    if injected:  # keys Soundly itself sends (Ctrl+V, Backspace) are not you typing
        return
    if key != TALK_KEY:
        last["valid"] = False  # you typed something: the cursor may have moved, so undo is no longer safe
    else:
        talkback.stop()  # you're about to talk: stop reading aloud, so the mic doesn't hear it
    with lock:
        if key == TALK_KEY:
            if handsfree:  # tap while hands-free = stop and paste
                ignore_next_release = True
                finish()
            elif not recording:  # Windows repeats key-down while held; only start once
                chunks = []
                recording = True
                press_time = t
                beep(880, 60)
                set_state("recording")
        elif handsfree and key == keyboard.Key.esc:
            recording = handsfree = False
            beep(300, 150)
            set_state("idle")
            print("  (hands-free cancelled)")
        elif recording and not handsfree:  # another key with Right Ctrl held = a shortcut, not dictation
            recording = False
            set_state("idle")
            print("  (cancelled: shortcut key used)")


def handle_release(key, injected, t):
    global recording, handsfree, last_tap_time, ignore_next_release, pending_action
    with lock:
        if injected or key != TALK_KEY:
            return
        if pending_action:  # Right Ctrl + Backspace / R / M: act now that Ctrl is no longer held
            action, pending_action = pending_action, None
            set_state("idle")
            threading.Timer(0.05, do_action, args=(action,)).start()
            return
        if ignore_next_release:
            ignore_next_release = False
            return
        if not recording or handsfree:
            return
        now = t
        if now - press_time >= MIN_SECONDS:  # it was a hold: normal push-to-talk
            finish()
        elif now - last_tap_time <= DOUBLE_TAP_GAP + MIN_SECONDS:  # second quick tap: go hands-free
            handsfree = True
            overlay.show("recording", handsfree=True)  # the sound bar's red dot pulses
            last_tap_time = 0.0
            beep(880, 60)
            threading.Timer(0.09, beep, args=(1320, 90)).start()
            print("  (hands-free: tap Right Ctrl to finish, Esc to cancel)")
        else:  # first quick tap: wait to see if a second one follows
            recording = False
            last_tap_time = now
            set_state("idle")


def on_click(x, y, button, pressed, injected=False):
    if pressed and not injected:
        last["valid"] = False  # a click may move the cursor, so undo is no longer safe


print(f"\nSoundly is ready ({MODE.upper()} mode). Hold Right Ctrl and speak. (Right-click the tray icon to quit.)\n",
      flush=True)
winsound.Beep(880, 80)
winsound.Beep(1320, 120)
overlay.start()
talkback.start(is_on=lambda: TALKBACK, is_busy=lambda: recording)  # loads the voice in the background
mouse.Listener(on_click=on_click).start()


def start_listener():
    global listener
    listener = keyboard.Listener(on_press=on_press, on_release=on_release, win32_event_filter=key_filter)
    listener.start()


def key_watchdog():
    """Safety net: 10 times a second, ask Windows whether Right Ctrl is really held, and compare with what the
    key listener reported. If they disagree for 0.4s, the listener missed it (Windows switched it off): handle the
    press/release anyway, so the dictation isn't lost, and start a fresh listener."""
    global rctrl_down
    get_key = ctypes.windll.user32.GetAsyncKeyState
    mismatch, last_restart = 0, 0.0
    while True:
        time.sleep(0.1)
        really_down = bool(get_key(VK_RCONTROL) & 0x8000)
        if really_down == rctrl_down:
            mismatch = 0
            continue
        mismatch += 1
        if mismatch < 4:
            continue
        mismatch = 0
        rctrl_down = really_down
        what = "press" if really_down else "release"
        key_events.put((handle_press if really_down else handle_release, TALK_KEY, False, time.time()))
        if time.time() - last_restart > 30:  # at most one restart every 30s
            last_restart = time.time()
            listener.stop()
            start_listener()
            what += "; started a fresh key listener"
        print(f"  (KEY WATCHDOG: the key listener missed a Right Ctrl {what})", flush=True)
        log("KEY WATCHDOG", fixed=f"the key listener missed a Right Ctrl {what}")


start_listener()
threading.Thread(target=key_worker, daemon=True).start()
threading.Thread(target=key_watchdog, daemon=True).start()


def open_log(icon, item):
    if os.path.exists(LOG_FILE):
        os.startfile(LOG_FILE)


def pick_style(name):
    overlay.set_style(name)
    save_settings()
    overlay.preview()  # shows the new look for 3 seconds: say something to see it move
    print(f"  SOUND BAR STYLE: {overlay.STYLES[name]}")


def toggle_talkback(icon, item):
    """Tray switch: read Claude Code's replies aloud, or not."""
    global TALKBACK
    TALKBACK = not TALKBACK
    save_settings()
    if TALKBACK:
        talkback.say("Talk back is on.")
    else:
        talkback.stop()
        beep(440, 80)
    print(f"  TALK BACK: {'ON' if TALKBACK else 'OFF'}", flush=True)


def style_item(name, label):
    return pystray.MenuItem(label, lambda icon, item: pick_style(name),
                            checked=lambda item: overlay.current_style() == name, radio=True)


def gpu_watch():
    """Every minute: if the cleanup AI has slipped onto the slow CPU (e.g. Ollama updated itself
    during the day), restart Ollama. Tries at most once every 30 minutes, and warns once if it can't fix it."""
    last_try, warned = 0.0, False
    while True:
        time.sleep(60)
        if ollama_check.where_is_model() != "cpu" or time.time() - last_try < 30 * 60:
            continue
        if not ollama_lock.acquire(blocking=False):  # a dictation is being cleaned up: try again next minute
            continue
        last_try = time.time()
        try:
            if not recording:
                tray.icon, tray.title = ICONS["working"], "Soundly: restarting Ollama (cleanup AI)..."
            where = ollama_check.make_sure_on_gpu()
            if where == "cpu" and not warned:
                warned = True
                warn_cpu()
        except Exception as e:
            print(f"  GPU CHECK failed: {e}")
        finally:
            if not recording and not processing:  # back to the normal dot
                tray.icon, tray.title = ICONS[MODE], f"Soundly: ready ({MODE.capitalize()} mode)"
            ollama_lock.release()


def quit_app(icon, item):
    icon.stop()
    os._exit(0)  # also stops the microphone and keyboard listeners


tray = pystray.Icon(
    "Soundly",
    ICONS[MODE],
    f"Soundly: ready ({MODE.capitalize()} mode)",
    menu=pystray.Menu(
        pystray.MenuItem("Prompt mode", lambda icon, item: set_mode("prompt"),
                         checked=lambda item: MODE == "prompt", radio=True),
        pystray.MenuItem("Clean mode", lambda icon, item: set_mode("clean"),
                         checked=lambda item: MODE == "clean", radio=True),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Talk back (read Claude's replies aloud)", toggle_talkback,
                         checked=lambda item: TALKBACK),
        pystray.MenuItem("Sound bar style", pystray.Menu(*[style_item(k, v) for k, v in overlay.STYLES.items()])),
        pystray.MenuItem("Open dictation log", open_log),
        pystray.MenuItem("Quit Soundly", quit_app),
    ),
)
threading.Thread(target=gpu_watch, daemon=True).start()
tray.run()  # shows the icon; keeps Soundly running until "Quit Soundly"
