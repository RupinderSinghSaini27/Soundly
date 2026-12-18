# Soundly

Push-to-talk voice dictation for Windows that runs **entirely on your own PC**. No cloud and no subscription.

Hold **Right Ctrl**, speak, and release. Soundly turns your speech into text on your graphics card, a local AI cleans it up, and the result is pasted wherever your cursor is (VS Code, a browser, Gmail, Claude and so on).

## What it does

- **Push to talk:** hold Right Ctrl to talk. Double-tap Right Ctrl for hands-free mode, then tap once to paste or press Esc to cancel.
- **Local speech to text:** [faster-whisper](https://github.com/SYSTRAN/faster-whisper), model `large-v3-turbo`, on an NVIDIA GPU.
- **Local AI cleanup:** an [Ollama](https://ollama.com) model (`qwen3.5:9b`) removes "um"s and fixes grammar without adding anything that wasn't said.
- **Spoken corrections:** "sorry, not Tuesday, Wednesday", "scratch that" and "no wait" are applied, and only the final version is typed.
- **Two modes:**
  - **Prompt** (default) turns speech into a clear message for an AI, in your own voice.
  - **Clean** turns speech into a tidy message, e.g. for email.

  Switch with Right Ctrl+M, or say "prompt mode" / "clean mode".
- **Undo:** Right Ctrl+Backspace (or say "undo that") removes the last paste.
- **Raw version:** Right Ctrl+R (or say "raw version") swaps the cleaned text for the exact transcript.
- **Hindi / Hinglish in, English out:** you can speak Hindi or a Hindi-English mix, and Soundly types English.
- **Your own word list:** `vocabulary.txt` makes sure tool and company names are spelled right.
- **Sound bar:** a small on-screen bar shows that it's listening. Six styles are available from the tray menu.
- **Tray icon:** blue = ready (Prompt), green = ready (Clean), red = recording, orange = working.
- **Talk back (optional):** Claude Code's replies can be read aloud by a local voice ([Kokoro](https://github.com/thewh1teagle/kokoro-onnx)).

If the AI cleanup ever fails, the raw transcript is pasted instead, so a dictation is never lost.

## What you need

- **Windows 10 or 11**
- **An NVIDIA graphics card with about 12 GB of video memory.** The speech model and the 9B cleanup model use about 10.7 GB together. With less memory, try the smaller `qwen3.5:4b` (set `MODEL` in `cleanup.py`). It's faster but follows the rules less reliably.
- **Python 3.14.** faster-whisper had no build for 3.15 when this was written.
- **Ollama**, installed and running.
- **A microphone**

## Setup

Open PowerShell in this folder and run:

```powershell
# 1. Python environment (must be called .venv: soundly.py loads the NVIDIA DLLs from it)
py -3.14 -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt

# 2. The cleanup AI
ollama pull qwen3.5:9b

# 3. Start Soundly
.venv\Scripts\python.exe soundly.py
```

The first start takes a little longer because the speech model downloads (about 1.6 GB) and both models warm up. Soundly is ready when the coloured dot appears in the system tray.

Afterwards, double-click **`Start Soundly.bat`** to run it with no console window. Messages then go to `soundly.log`.

### Start with Windows (optional)

Press Win+R, type `shell:startup`, and in that folder create a **shortcut** with:

- **Target:** `<this folder>\.venv\Scripts\pythonw.exe soundly.py`
- **Start in:** `<this folder>`

Use a shortcut. A copy of `Start Soundly.bat` placed in the Startup folder will not work.

### Talk back (optional)

1. Download `kokoro-v1.0.onnx` and `voices-v1.0.bin` from the [kokoro-onnx release `model-files-v1.0`](https://github.com/thewh1teagle/kokoro-onnx/releases) and put them in a `models` folder here.
2. Add a `Stop` hook to your user-level Claude Code settings (`%USERPROFILE%\.claude\settings.json`), using your own folder path:

   ```json
   "hooks": {
     "Stop": [{ "hooks": [{
       "type": "command",
       "command": "<this folder>/.venv/Scripts/python.exe",
       "args": ["<this folder>/talkback_hook.py"],
       "timeout": 15,
       "async": true
     }]}]
   }
   ```

3. Turn on **Talk back** in the tray menu. Press Esc to stop it mid-sentence.

Without the model files, Talk back stays off and everything else works normally.

## Make it yours

- **`vocabulary.txt`:** replace the example list with the names you use. If a name keeps coming out wrong, add what Soundly hears after a colon, for example `Claude Code: cloud code, claud code`. Restart Soundly after changing it.
- **Hotkey:** `TALK_KEY` in `soundly.py`.
- **Cleanup rules:** `CLEAN_RULES` and `PROMPT_RULES` in `cleanup.py`. Small wording changes can change the results a lot, so test with real dictations after editing.

## Files

| File | What it is |
|---|---|
| `soundly.py` | The app: hotkeys, recording, speech to text, pasting, undo, tray icon |
| `cleanup.py` | The cleanup AI rules and the Hindi-to-English step |
| `overlay.py` | The on-screen sound bar |
| `ollama_check.py` | Checks that Ollama is running on the GPU and restarts it if it fell back to the processor |
| `talkback.py`, `talkback_hook.py` | Talk back |
| `vocabulary.txt` | Names to spell exactly |

## Privacy

Soundly sends nothing over the internet, apart from the one-time model downloads. It creates these files on your PC:

- `dictations.log`: every dictation, with both the raw and the cleaned text
- `recordings/`: the audio of the last 50 dictations
- `settings.json`: your chosen mode and sound bar style

They are listed in `.gitignore`, so they won't be uploaded if you put this folder on GitHub.

## Good to know

- **Known weakness:** a long "scratch that" that abandons a whole multi-clause reason isn't always removed. Short corrections work well.
- **Slow dictations (10 seconds or more):** Ollama has probably fallen back to the processor, often after an automatic update. Soundly checks for this every minute and restarts Ollama. To check by hand, run `.venv\Scripts\python.exe ollama_check.py`.
- **Ollama address:** Soundly calls Ollama at `127.0.0.1`, not `localhost`. On Windows, `localhost` adds about 2 seconds to every request.
- **Only one copy runs at a time.** Two copies would paste every dictation twice.

## License

MIT: free to use, change and share, as long as the copyright notice in [LICENSE](LICENSE) is kept.
