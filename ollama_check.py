"""Safety check: make sure Soundly's cleanup AI runs on the graphics card, not the slow CPU.

Why this exists: on 25 Nov 2026 Ollama updated itself at sign-in and started before the update had
finished installing. It couldn't find the graphics card, so every cleanup took 10-30 seconds instead
of 0.4 and dictations seemed to get lost. Restarting Ollama fixes it, so this file does that for you.

Try it on its own:  .venv\\Scripts\\python.exe ollama_check.py
"""

import json
import os
import subprocess
import time
import urllib.request

from cleanup import MODEL, OLLAMA_URL, cleanup, wait_for_ollama

PS_URL = OLLAMA_URL.replace("/api/chat", "/api/ps")  # lists the models Ollama has loaded, and where
OLLAMA_APP = os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs", "Ollama", "ollama app.exe")
NO_WINDOW = subprocess.CREATE_NO_WINDOW


def where_is_model():
    """Where the cleanup AI is loaded:
    'gpu'   = all on the graphics card (good)
    'split' = partly on the CPU because the graphics card is full (e.g. a game is running; a restart won't help)
    'cpu'   = all on the CPU: Ollama can't see the graphics card (a restart fixes this)
    None    = not loaded right now, or Ollama didn't answer"""
    try:
        with urllib.request.urlopen(PS_URL, timeout=3) as resp:
            models = json.loads(resp.read()).get("models", [])
    except (OSError, ValueError):
        return None
    for m in models:
        if MODEL in (m.get("name"), m.get("model")):
            on_card, size = m.get("size_vram", 0), m.get("size", 0)
            if on_card == 0:
                return "cpu"
            return "gpu" if on_card >= size else "split"
    return None


def _running(name_start):
    out = subprocess.run(["tasklist", "/FO", "CSV", "/NH"], capture_output=True, text=True,
                         creationflags=NO_WINDOW).stdout
    return any(line.lower().startswith('"' + name_start.lower()) for line in out.splitlines())


def restart_ollama():
    """Quit Ollama and start it again, so it looks for the graphics card afresh. True if it came back."""
    deadline = time.time() + 300
    while _running("OllamaSetup") and time.time() < deadline:  # never interrupt an Ollama update
        time.sleep(5)
    for exe in ("ollama app.exe", "ollama.exe"):  # /T also stops the model process Ollama started
        subprocess.run(["taskkill", "/F", "/T", "/IM", exe], capture_output=True, creationflags=NO_WINDOW)
    time.sleep(2)
    subprocess.Popen([OLLAMA_APP], cwd=os.path.dirname(OLLAMA_APP),
                     creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP)
    return wait_for_ollama(60)


def make_sure_on_gpu(say=print):
    """Load the cleanup AI, check where it is, and restart Ollama once if it is on the CPU.
    Returns 'gpu', 'split', 'cpu' (still on the CPU even after a restart) or None (couldn't tell)."""
    cleanup("warm up")  # loads the model if it isn't loaded yet
    where = where_is_model()
    if where != "cpu":
        return where
    say("  GPU CHECK: the cleanup AI is on the slow CPU, not the graphics card. Restarting Ollama...")
    if not restart_ollama():
        say("  GPU CHECK: Ollama did not come back after the restart.")
        return "cpu"
    cleanup("warm up")  # the first cleanup after a restart takes ~20 seconds while the graphics card warms up
    where = where_is_model()
    say(f"  GPU CHECK: after the restart the cleanup AI is on the {where.upper() if where else 'UNKNOWN'}.")
    return where


if __name__ == "__main__":
    print("Model is on:", where_is_model() or "not loaded")
    print("After check:", make_sure_on_gpu())
