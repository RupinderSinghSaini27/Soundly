"""Claude Code "Stop" hook: hand Claude's finished reply to Soundly, which reads it aloud
if its tray switch "Talk back" is on. Set up in your user-level Claude Code settings.json (see README).

It never blocks or breaks Claude Code: any problem (Soundly not running, no reply found)
just means nothing is spoken.
"""
import json
import os
import sys
import time
import urllib.request

URL = "http://127.0.0.1:47811/speak"
HERE = os.path.dirname(os.path.abspath(__file__))


def text_of(entry):
    content = (entry.get("message") or {}).get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n\n".join(b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text")
    return ""


def last_reply(transcript):
    """The text of Claude's last message, only if it came after your latest prompt."""
    entries = []
    with open(transcript, encoding="utf-8") as f:
        for line in f:
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if e.get("type") in ("user", "assistant") and not e.get("isSidechain"):
                entries.append(e)
    last_id = None
    for e in reversed(entries):
        if e["type"] == "user" and text_of(e).strip():
            return ""  # your prompt is newer than any reply: the reply isn't written yet
        if e["type"] == "assistant" and text_of(e).strip():
            last_id = (e.get("message") or {}).get("id")
            break
    if not last_id:
        return ""
    # one message can be stored as several lines (text, tool calls...): join its text pieces
    return "\n\n".join(t for e in entries if (e.get("message") or {}).get("id") == last_id
                       for t in [text_of(e)] if t.strip())


def main():
    data = json.loads(sys.stdin.buffer.read().decode("utf-8-sig") or "{}")  # -sig: ignore a BOM if present
    reply = data.get("last_assistant_message")
    if isinstance(reply, dict):
        reply = text_of({"message": reply})
    if not isinstance(reply, str) or not reply.strip():
        reply = ""
        path = data.get("transcript_path")
        for _ in range(8):  # the reply can reach the file a moment after this hook starts
            if path and os.path.exists(path):
                reply = last_reply(path)
            if reply:
                break
            time.sleep(0.25)
    if not reply.strip():
        return
    req = urllib.request.Request(URL, data=json.dumps({"text": reply}).encode("utf-8"),
                                 headers={"Content-Type": "application/json"})
    urllib.request.urlopen(req, timeout=2).read()


try:
    main()
except Exception as e:  # never bother Claude Code with errors; note them for checking later
    try:
        with open(os.path.join(HERE, "talkback_hook.log"), "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {type(e).__name__}: {e}\n")
    except OSError:
        pass
