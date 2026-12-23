"""LiveMentor — Turn Any YouTube Tutorial Into Live On-Screen Step-by-Step Coaching.

Paste a YouTube tutorial URL (or custom steps), extract an actionable step list,
and let LiveMentor guide you on top of your actual apps (Blender, Excel, VS Code,
Photoshop, etc.) with a crisp glass spotlight ring and live step verification.
"""

from __future__ import annotations

import base64
import io
import json
import re
import sys
import threading
import time
import tkinter as tk
import urllib.error
import urllib.request
from pathlib import Path
from tkinter import messagebox, ttk

from PIL import Image, ImageGrab

APP_NAME = "LiveMentor"
APP_VERSION = "1.0.0"
CONFIG_PATH = Path.home() / ".livementor_config.json"

DEFAULT_LESSONS = {
    "Excel: Create a Quick Chart": [
        "Select the table cells containing your labels and numbers.",
        "Click the 'Insert' tab on the top ribbon.",
        "Click 'Recommended Charts' or choose the Column Chart icon.",
        "Click on the chart title and type a clear heading.",
    ],
    "VS Code: Run a Python File": [
        "Open your .py file in the VS Code editor.",
        "Click the 'Run Python File' play button in the top-right corner.",
        "Check the integrated Terminal panel at the bottom for output.",
    ],
    "Blender: Add & Scale a Cube": [
        "Click inside the 3D Viewport to focus it.",
        "Press Shift+A to open the Add menu and select Mesh -> Cube.",
        "Press S and drag your mouse to scale the cube, then left-click to confirm.",
    ],
}


def load_config(path: Path = CONFIG_PATH) -> dict:
    defaults = {
        "api_key": "",
        "model": "gemini-3.5-flash-lite",
        "base_url": "https://generativelanguage.googleapis.com/v1beta",
    }
    if path.exists():
        try:
            saved = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(saved, dict):
                defaults.update(saved)
        except (OSError, json.JSONDecodeError):
            pass
    return defaults


def save_config(cfg: dict, path: Path = CONFIG_PATH) -> None:
    path.write_text(json.dumps(cfg, indent=2), encoding="utf-8")


def extract_youtube_id(url: str) -> str | None:
    patterns = [
        r"(?:v=|/v/|youtu\.be/|/shorts/|/embed/)([A-Za-z0-9_-]{11})",
    ]
    for pat in patterns:
        m = re.search(pat, url)
        if m:
            return m.group(1)
    return None


def fetch_youtube_title(url: str) -> str:
    oembed = f"https://www.youtube.com/oembed?url={urllib.request.quote(url, safe='')}&format=json"
    req = urllib.request.Request(oembed, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return str(data.get("title", "YouTube Tutorial"))


def encode_screenshot(img: Image.Image, max_dim: int = 1280) -> str:
    work = img.convert("RGB")
    if max(work.width, work.height) > max_dim:
        work.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    work.save(buf, format="JPEG", quality=76)
    return base64.b64encode(buf.getvalue()).decode("ascii")


def parse_json_obj(raw: str) -> dict:
    txt = raw.strip()
    m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", txt, flags=re.DOTALL)
    if m:
        txt = m.group(1)
    else:
        s, e = txt.find("{"), txt.rfind("}")
        if s != -1 and e > s:
            txt = txt[s:e + 1]
    return json.loads(txt)


def generate_steps_from_topic(cfg: dict, title_or_url: str) -> list[str]:
    api_key = cfg.get("api_key", "").strip()
    if not api_key:
        raise RuntimeError("Add your Gemini API key in Settings first.")
    model = cfg.get("model", "gemini-3.5-flash-lite").strip()
    base_url = cfg.get("base_url", "https://generativelanguage.googleapis.com/v1beta").rstrip("/")
    url = f"{base_url}/models/{model}:generateContent?key={api_key}"
    prompt = (
        f"Break this software tutorial into 5 to 8 clear, atomic on-screen steps a beginner can follow live:\n"
        f"{title_or_url}\n"
        'Return ONLY JSON: {"steps": ["Step 1...", "Step 2..."]}'
    )
    payload = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0.2, "responseMimeType": "application/json"},
    }
    req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    obj = parse_json_obj(data["candidates"][0]["content"]["parts"][0]["text"])
    steps = [str(s).strip() for s in obj.get("steps", []) if str(s).strip()]
    if not steps:
        raise ValueError("No steps returned.")
    return steps


def locate_step_on_screen(cfg: dict, step_text: str, img_b64: str, width: int, height: int) -> dict:
    api_key = cfg.get("api_key", "").strip()
    if not api_key:
        raise RuntimeError("Add your Gemini API key in Settings first.")
    model = cfg.get("model", "gemini-3.5-flash-lite").strip()
    base_url = cfg.get("base_url", "https://generativelanguage.googleapis.com/v1beta").rstrip("/")
    url = f"{base_url}/models/{model}:generateContent?key={api_key}"
    prompt = (
        f"You are LiveMentor coaching a user on a {width}x{height} screen.\n"
        f"Current tutorial step: {step_text}\n"
        "Look at the screenshot. Use normalized coordinates (0..1000 for x and y).\n"
        "Respond with ONLY JSON:\n"
        '{"completed": false, "x": 500, "y": 300, "label": "Short action label (max 8 words)"}'
    )
    payload = {
        "contents": [{
            "role": "user",
            "parts": [
                {"text": prompt},
                {"inline_data": {"mime_type": "image/jpeg", "data": img_b64}},
            ],
        }],
        "generationConfig": {"temperature": 0.1, "responseMimeType": "application/json"},
    }
    req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=35) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return parse_json_obj(data["candidates"][0]["content"]["parts"][0]["text"])


class SpotlightOverlay:
    CHROMA = "#ff00ff"

    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.win: tk.Toplevel | None = None

    def show(self, x: int, y: int, text: str) -> None:
        self.clear()
        win = tk.Toplevel(self.root)
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        w, h = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        win.geometry(f"{w}x{h}+0+0")
        if sys.platform.startswith("win"):
            win.configure(bg=self.CHROMA)
            win.attributes("-transparentcolor", self.CHROMA)
            bg = self.CHROMA
        else:
            win.attributes("-alpha", 0.35)
            bg = "#f8fafc"
        c = tk.Canvas(win, width=w, height=h, bg=bg, highlightthickness=0)
        c.pack(fill="both", expand=True)
        c.create_oval(x - 28, y - 28, x + 28, y + 28, outline="#0284c7", width=4)
        c.create_oval(x - 5, y - 5, x + 5, y + 5, fill="#ffffff", outline="#0284c7", width=2)
        bx, by = min(w - 300, max(16, x + 36)), max(16, y - 18)
        tid = c.create_text(bx + 12, by + 10, text=text, anchor="nw", fill="#0f172a", font=("Segoe UI", 10, "bold"), width=260)
        bb = c.bbox(tid)
        if bb:
            rid = c.create_rectangle(bb[0] - 10, bb[1] - 8, bb[2] + 10, bb[3] + 8, fill="#f8fafc", outline="#0284c7", width=2)
            c.tag_raise(tid, rid)
        c.bind("<Button-1>", lambda _e: self.clear())
        self.win = win

    def clear(self) -> None:
        if self.win is not None:
            try:
                self.win.destroy()
            except tk.TclError:
                pass
            self.win = None


class LiveMentorApp:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title(f"{APP_NAME} {APP_VERSION} — Interactive Tutorial Coach")
        self.root.geometry("520x520")
        self.root.attributes("-topmost", True)
        self.root.configure(bg="#f8fafc")

        self.cfg = load_config()
        self.overlay = SpotlightOverlay(root)
        self.steps: list[str] = list(DEFAULT_LESSONS["Excel: Create a Quick Chart"])
        self.current_idx = 0
        self._build_ui()
        self._refresh_list()

    def _build_ui(self) -> None:
        top = ttk.Frame(self.root, padding=10)
        top.pack(fill="x")
        ttk.Label(top, text="YouTube Tutorial URL or Software Topic:", font=("Segoe UI", 9, "bold")).pack(anchor="w")
        row = ttk.Frame(top)
        row.pack(fill="x", pady=(4, 0))
        self.url_var = tk.StringVar()
        ttk.Entry(row, textvariable=self.url_var).pack(side="left", fill="x", expand=True)
        ttk.Button(row, text="Load Steps", command=self._load_from_url).pack(side="left", padx=(6, 0))
        ttk.Button(row, text="Settings", command=self._open_settings).pack(side="left", padx=(4, 0))

        preset_row = ttk.Frame(self.root, padding=(10, 0, 10, 6))
        preset_row.pack(fill="x")
        ttk.Label(preset_row, text="Built-in Lessons:").pack(side="left")
        self.preset_var = tk.StringVar(value="Excel: Create a Quick Chart")
        cb = ttk.Combobox(preset_row, textvariable=self.preset_var, values=list(DEFAULT_LESSONS.keys()), state="readonly")
        cb.pack(side="left", fill="x", expand=True, padx=6)
        cb.bind("<<ComboboxSelected>>", self._on_preset)

        self.listbox = tk.Listbox(self.root, font=("Segoe UI", 10), bg="#ffffff", fg="#0f172a", selectbackground="#e0f2fe", selectforeground="#0369a1", relief="solid", bd=1)
        self.listbox.pack(fill="both", expand=True, padx=10, pady=6)
        self.listbox.bind("<<ListboxSelect>>", self._on_select)

        ctrl = ttk.Frame(self.root, padding=10)
        ctrl.pack(fill="x")
        ttk.Button(ctrl, text="Show Where to Click", command=self._guide_current_step).pack(side="left")
        ttk.Button(ctrl, text="Prev", command=lambda: self._move(-1)).pack(side="left", padx=4)
        ttk.Button(ctrl, text="Next Step", command=lambda: self._move(1)).pack(side="left")
        ttk.Button(ctrl, text="Clear Ring", command=self.overlay.clear).pack(side="right")

        self.status_var = tk.StringVar(value="Ready — Pick a lesson or paste a YouTube tutorial URL.")
        ttk.Label(self.root, textvariable=self.status_var, relief="sunken", anchor="w", padding=(10, 4)).pack(fill="x", side="bottom")

    def _on_preset(self, _e=None) -> None:
        self.steps = list(DEFAULT_LESSONS[self.preset_var.get()])
        self.current_idx = 0
        self._refresh_list()

    def _on_select(self, _e=None) -> None:
        sel = self.listbox.curselection()
        if sel:
            self.current_idx = sel[0]

    def _move(self, delta: int) -> None:
        if not self.steps:
            return
        self.current_idx = max(0, min(len(self.steps) - 1, self.current_idx + delta))
        self.overlay.clear()
        self._refresh_list()

    def _refresh_list(self) -> None:
        self.listbox.delete(0, "end")
        for i, s in enumerate(self.steps):
            prefix = "▶ " if i == self.current_idx else ("✓ " if i < self.current_idx else "  ")
            self.listbox.insert("end", f"{prefix}{i + 1}. {s}")
        if self.steps:
            self.listbox.selection_clear(0, "end")
            self.listbox.selection_set(self.current_idx)
            self.listbox.see(self.current_idx)

    def _load_from_url(self) -> None:
        raw = self.url_var.get().strip()
        if not raw:
            messagebox.showinfo(APP_NAME, "Paste a YouTube tutorial URL or type a topic like 'Blender donut modeling'.")
            return
        self.status_var.set("Extracting tutorial steps...")

        def worker() -> None:
            try:
                topic = raw
                if extract_youtube_id(raw):
                    try:
                        topic = f"{fetch_youtube_title(raw)} ({raw})"
                    except Exception:
                        pass
                steps = generate_steps_from_topic(self.cfg, topic)
                self.root.after(0, lambda: self._set_steps(steps, f"Loaded {len(steps)} steps."))
            except Exception as exc:
                self.root.after(0, lambda: self.status_var.set(f"Error: {exc}"))

        threading.Thread(target=worker, daemon=True).start()

    def _set_steps(self, steps: list[str], msg: str) -> None:
        self.steps = steps
        self.current_idx = 0
        self._refresh_list()
        self.status_var.set(msg)

    def _guide_current_step(self) -> None:
        if not self.steps:
            return
        step_text = self.steps[self.current_idx]
        self.status_var.set(f"Scanning screen for Step {self.current_idx + 1}...")

        def worker() -> None:
            try:
                self.root.after(0, self.root.withdraw)
                time.sleep(0.18)
                shot = ImageGrab.grab()
                self.root.after(0, self.root.deiconify)
                w, h = shot.size
                res = locate_step_on_screen(self.cfg, step_text, encode_screenshot(shot), w, h)
                if res.get("completed"):
                    self.root.after(0, lambda: (self._move(1), self.status_var.set("Step completed! Advanced to next step.")))
                    return
                px = max(0, min(w - 1, int(round((float(res.get("x", 500)) / 1000.0) * w))))
                py = max(0, min(h - 1, int(round((float(res.get("y", 500)) / 1000.0) * h))))
                label = str(res.get("label") or step_text)
                self.root.after(0, lambda: (self.overlay.show(px, py, label), self.status_var.set(f"Highlighted: {label}")))
            except Exception as exc:
                self.root.after(0, lambda: self.status_var.set(f"Error: {exc}"))

        threading.Thread(target=worker, daemon=True).start()

    def _open_settings(self) -> None:
        win = tk.Toplevel(self.root)
        win.title(f"{APP_NAME} Settings")
        win.geometry("420x220")
        win.attributes("-topmost", True)
        k_var = tk.StringVar(value=self.cfg["api_key"])
        m_var = tk.StringVar(value=self.cfg["model"])
        ttk.Label(win, text="Gemini API Key:").pack(anchor="w", padx=12, pady=(12, 2))
        ttk.Entry(win, textvariable=k_var, show="*").pack(fill="x", padx=12)
        ttk.Label(win, text="Model:").pack(anchor="w", padx=12, pady=(10, 2))
        ttk.Combobox(win, textvariable=m_var, values=["gemini-3.5-flash-lite", "gemini-3.8-flash", "gemini-3.6-flash"]).pack(fill="x", padx=12)

        def save() -> None:
            self.cfg["api_key"] = k_var.get().strip()
            self.cfg["model"] = m_var.get().strip()
            save_config(self.cfg)
            self.status_var.set(f"Saved ({self.cfg['model']})")
            win.destroy()

        ttk.Button(win, text="Save", command=save).pack(anchor="e", padx=12, pady=16)


def main() -> None:
    root = tk.Tk()
    LiveMentorApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
