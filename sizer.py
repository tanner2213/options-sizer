"""Options Sizer - click a contract on your options chain and see, live every second:
how many contracts your Sizing $ buys, and what your stop loss and take profit are worth in $.

Run:  OptionsSizer.exe   (or  run.bat  from source)
"""
import ctypes
import ctypes.wintypes as wt
import datetime as dt
import json
import math
import queue
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import ttk, messagebox


def _make_dpi_aware():
    u = ctypes.windll.user32
    try:
        u.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        u.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
        return
    except Exception:
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            u.SetProcessDPIAware()
        except Exception:
            pass


_make_dpi_aware()

from chain_parser import parse_chain  # noqa: E402

APP_DIR = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent
RES_DIR = Path(getattr(sys, "_MEIPASS", APP_DIR))
SETTINGS_FILE = APP_DIR / "settings.json"
DEFAULTS = {"sizing_dollars": 1500.0, "stop_pct": 15.0, "tp_pct": 25.0, "rounding": "down", "region": None,
            "sizing_date": None}
INTERVAL_S = 1.0
OCR_SCALE = 2.0

user32 = ctypes.windll.user32
GWL_EXSTYLE = -20
WS_EX_LAYERED, WS_EX_TRANSPARENT, WS_EX_TOOLWINDOW, WS_EX_NOACTIVATE = 0x80000, 0x20, 0x80, 0x08000000
WDA_EXCLUDEFROMCAPTURE = 0x11
KEY = "#010101"  # transparent colour key for the overlay


# --------------------------------------------------------------------------- helpers
def virtual_screen():
    try:
        import mss
        with mss.MSS() if hasattr(mss, "MSS") else mss.mss() as s:
            m = s.monitors[0]
            return m["left"], m["top"], m["width"], m["height"]
    except Exception:
        return (user32.GetSystemMetrics(76), user32.GetSystemMetrics(77),
                user32.GetSystemMetrics(78), user32.GetSystemMetrics(79))


def top_hwnd(win):
    return user32.GetParent(win.winfo_id()) or win.winfo_id()


def exclude_from_capture(win):
    if "--debug-capture" in sys.argv:
        return
    try:
        user32.SetWindowDisplayAffinity(top_hwnd(win), WDA_EXCLUDEFROMCAPTURE)
    except Exception:
        pass


def load_settings():
    s = dict(DEFAULTS)
    if SETTINGS_FILE.exists():
        try:
            s.update(json.loads(SETTINGS_FILE.read_text()))
        except Exception:
            pass
    return s


def save_settings(s):
    SETTINGS_FILE.write_text(json.dumps(s, indent=2))


def size_trade(price, s):
    """contracts, $ spent, SL $, TP $ for one trade at this price."""
    if not price or price <= 0:
        return None
    cost = price * 100
    raw = s["sizing_dollars"] / cost
    n = math.ceil(raw - 1e-9) if s["rounding"] == "up" else math.floor(raw + 1e-9)
    spent = n * cost
    return {"contracts": n, "cost": cost, "spent": spent,
            "sl": spent * s["stop_pct"] / 100, "tp": spent * s["tp_pct"] / 100,
            "sl_price": price * (1 - s["stop_pct"] / 100), "tp_price": price * (1 + s["tp_pct"] / 100)}


def clicked_side(info, x):
    """In a calls | Strike | puts chain, which side of the Strike column the click was on."""
    if info.get("straddle") and info.get("strike_cx") is not None:
        return "call" if x < info["strike_cx"] else "put"
    return None


def contract_at(contracts, x, y, side=None):
    """The contract row under a screen point (None if the click wasn't on a contract row)."""
    best, best_d = None, None
    for c in contracts:
        if side and c.side != side:
            continue
        x1, y1, x2, y2 = c.bbox
        h = max(y2 - y1, 8)
        if not (y1 - h * 0.6 <= y <= y2 + h * 0.6):
            continue
        dy = abs(y - (y1 + y2) / 2)
        dx = 0 if x1 - 8 <= x <= x2 + 8 else min(abs(x - x1), abs(x - x2))
        d = dx * 2 + dy
        if best is None or d < best_d:
            best, best_d = c, d
    return best


# --------------------------------------------------------------------------- click watcher
class ClickWatcher(threading.Thread):
    """Notices left clicks anywhere on screen (read-only; it never blocks or changes your clicks)."""

    def __init__(self, on_click):
        super().__init__(daemon=True)
        self.on_click = on_click
        self.enabled = threading.Event()

    def run(self):
        _make_dpi_aware()
        was_down = False
        pt = wt.POINT()
        while True:
            down = bool(user32.GetAsyncKeyState(0x01) & 0x8000)
            if down and not was_down and self.enabled.is_set():
                user32.GetCursorPos(ctypes.byref(pt))
                self.on_click(pt.x, pt.y)
            was_down = down
            time.sleep(0.015)


# --------------------------------------------------------------------------- region picker
class RegionPicker(tk.Toplevel):
    def __init__(self, master, on_done):
        super().__init__(master)
        self.on_done = on_done
        x, y, w, h = virtual_screen()
        self.vx, self.vy = x, y
        self.overrideredirect(True)
        self.geometry(f"{w}x{h}+{x}+{y}")
        self.attributes("-topmost", True)
        self.attributes("-alpha", 0.30)
        self.configure(bg="black", cursor="crosshair")
        self.c = tk.Canvas(self, bg="black", highlightthickness=0)
        self.c.pack(fill="both", expand=True)
        self.c.create_text(w // 2, 60, fill="white", font=("Segoe UI", 20, "bold"),
                           text="Drag a box around the options chain (include the header row).  Esc = cancel")
        self.start = None
        self.rect = None
        self.c.bind("<ButtonPress-1>", self.press)
        self.c.bind("<B1-Motion>", self.drag)
        self.c.bind("<ButtonRelease-1>", self.release)
        self.bind("<Escape>", lambda e: self.destroy())
        self.focus_force()

    def press(self, e):
        self.start = (e.x, e.y)
        self.rect = self.c.create_rectangle(e.x, e.y, e.x, e.y, outline="#00ff66", width=3)

    def drag(self, e):
        if self.rect:
            self.c.coords(self.rect, *self.start, e.x, e.y)

    def release(self, e):
        if not self.start:
            return
        x1, y1 = self.start
        l, t = min(x1, e.x), min(y1, e.y)
        w, h = abs(e.x - x1), abs(e.y - y1)
        self.destroy()
        if w > 40 and h > 30:
            self.on_done((l + self.vx, t + self.vy, w, h))


# --------------------------------------------------------------------------- overlay
class Overlay(tk.Toplevel):
    """Full-screen, transparent, click-through, always-on-top drawing layer."""

    def __init__(self, master):
        super().__init__(master)
        self.title("Options Sizer overlay")
        x, y, w, h = virtual_screen()
        self.vx, self.vy = x, y
        self.overrideredirect(True)
        self.geometry(f"{w}x{h}+{x}+{y}")
        self.configure(bg=KEY)
        self.attributes("-transparentcolor", KEY)
        self.attributes("-topmost", True)
        self.c = tk.Canvas(self, bg=KEY, highlightthickness=0)
        self.c.pack(fill="both", expand=True)
        self.update_idletasks()
        hwnd = top_hwnd(self)
        style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        user32.SetWindowLongW(hwnd, GWL_EXSTYLE,
                              style | WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE)
        exclude_from_capture(self)

    def _line(self, region, parts):
        """One line of text in the strip just above the chain area."""
        c, ox, oy = self.c, self.vx, self.vy
        tx, ty = region[0] - ox + 10, region[1] - oy - 8
        for text, color, size in parts:
            font = ("Segoe UI", size, "bold")
            c.create_text(tx + 1, ty + 1, anchor="sw", text=text, fill="#000000", font=font)  # shadow
            tid = c.create_text(tx, ty, anchor="sw", text=text, fill=color, font=font)
            tx = c.bbox(tid)[2] + 26

    def draw(self, region, sel=None, note=None, stale=False):
        c = self.c
        c.delete("all")
        if not region:
            return
        ox, oy = self.vx, self.vy
        l, t, w, h = region
        c.create_rectangle(l - ox, t - oy, l + w - ox, t + h - oy, outline="#3a7bd5", width=1, dash=(4, 4))
        if sel:
            x1, y1, x2, y2 = sel["bbox"]
            color = "#888888" if stale else "#ffffff"
            c.create_rectangle(x1 - ox - 6, y1 - oy - 4, x2 - ox + 6, y2 - oy + 4, outline=color, width=2)
            z = sel["size"]
            n = z["contracts"]
            self._line(region, [
                (f"{n} contract{'s' if n != 1 else ''}", "#ffffff", 15),
                (f"SL -${z['sl']:,.0f}", "#ff4d4d", 15),
                (f"TP +${z['tp']:,.0f}", "#33dd77", 15),
                (f"{sel['label']} @ ${sel['price']:.2f}" + ("  (not found - click it again)" if stale else ""),
                 "#a0a0a0", 11),
            ])
        elif note:
            self._line(region, [(note, "#b0b0b0", 12)])


# --------------------------------------------------------------------------- worker
class Worker(threading.Thread):
    def __init__(self, app):
        super().__init__(daemon=True)
        self.app = app
        self.running = threading.Event()
        self.wake = threading.Event()
        self.lock = threading.Lock()
        self.pending_click = None
        self.selected = None  # (side, strike)
        self.out = queue.Queue(maxsize=2)

    def click(self, x, y):
        with self.lock:
            self.pending_click = (x, y)
        self.wake.set()

    def clear(self):
        with self.lock:
            self.selected = None
            self.pending_click = None

    def run(self):
        from ocr_engine import ScreenOCR  # create in this thread (mss/WinRT are thread-bound)
        ocr = None
        last = None   # last good selection snapshot
        misses = 0
        while True:
            self.wake.wait(timeout=INTERVAL_S)
            self.wake.clear()
            s = dict(self.app.settings)
            if not self.running.is_set() or not s.get("region"):
                continue
            t0 = time.time()
            try:
                if ocr is None:
                    ocr = ScreenOCR(scale=OCR_SCALE)
                words = ocr.read_region(s["region"])
                contracts, info = parse_chain(words)
                with self.lock:
                    click, self.pending_click = self.pending_click, None
                note = None
                if click and info["ok"]:
                    x, y, tries = click if len(click) == 3 else (*click, 0)
                    hit = contract_at(contracts, x, y, clicked_side(info, x))
                    if hit and hit.get("strike") is not None:
                        with self.lock:
                            self.selected = (hit.side, hit.get("strike"))
                        last, misses = None, 0
                    elif tries < 3:
                        # that row may just have been misread this second - try again next read
                        with self.lock:
                            if self.pending_click is None:
                                self.pending_click = (x, y, tries + 1)
                        note = "Reading the contract you clicked..."
                    else:
                        note = "That click wasn't on a contract row - click a row in the chain"
                with self.lock:
                    selected = self.selected
                result = {"info": info, "n": len(contracts), "ms": (time.time() - t0) * 1000, "note": note,
                          "sel": None, "stale": False}
                if selected:
                    match = next((c for c in contracts if (c.side, c.get("strike")) == selected), None)
                    price = (match.get("ask") or match.get("last")) if match else None
                    if match and price:
                        last = {"label": match.label(), "price": price, "bbox": match.bbox,
                                "size": size_trade(price, s), "bid": match.get("bid"), "ask": match.get("ask")}
                        misses = 0
                    else:
                        misses += 1
                    if last:
                        # keep showing the last good numbers, then flag it if the row keeps going missing
                        last["size"] = size_trade(last["price"], s)
                        result["sel"] = last
                        result["stale"] = misses >= 3
            except Exception as e:
                result = {"info": {"ok": False, "msg": f"Error: {e}"}, "n": 0, "ms": 0, "note": None,
                          "sel": None, "stale": False}
            try:
                self.out.put_nowait(result)
            except queue.Full:
                pass


# --------------------------------------------------------------------------- control panel
class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Options Sizer")
        try:
            self.iconbitmap(str(RES_DIR / "app_icon.ico"))
        except Exception:
            pass
        self.attributes("-topmost", True)
        self.resizable(False, False)
        self.settings = load_settings()
        self.vars = {}
        self._build()
        self.overlay = Overlay(self)
        exclude_from_capture(self)
        self.worker = Worker(self)
        self.worker.start()
        self.clicks = ClickWatcher(self._on_click)
        self.clicks.start()
        self.after(100, self._poll)
        self.after(300, self._daily_check)
        self.protocol("WM_DELETE_WINDOW", self._quit)

    # ---- UI
    def _build(self):
        f = ttk.Frame(self, padding=10)
        f.grid(sticky="nsew")
        btns = ttk.Frame(f)
        btns.grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 8))
        ttk.Button(btns, text="1. Select chain area", command=self.pick_region).pack(side="left", padx=(0, 4))
        self.run_btn = ttk.Button(btns, text="2. Start", command=self.toggle)
        self.run_btn.pack(side="left", padx=4)
        ttk.Button(btns, text="Apply", command=self.apply).pack(side="left", padx=4)

        def field(key, label, row):
            ttk.Label(f, text=label).grid(row=row, column=0, sticky="w", pady=2)
            v = tk.StringVar(value=f"{self.settings[key]:g}")
            ttk.Entry(f, textvariable=v, width=10).grid(row=row, column=1, sticky="w", pady=2)
            self.vars[key] = v

        field("sizing_dollars", "Sizing $", 1)
        field("stop_pct", "Stop loss %", 2)
        field("tp_pct", "Take profit %", 3)
        ttk.Label(f, text="Rounding").grid(row=4, column=0, sticky="w", pady=2)
        self.vars["rounding"] = tk.StringVar(value=self.settings["rounding"])
        rb = ttk.Frame(f)
        rb.grid(row=4, column=1, sticky="w")
        ttk.Radiobutton(rb, text="Down", value="down", variable=self.vars["rounding"],
                        command=self.apply).pack(side="left")
        ttk.Radiobutton(rb, text="Up", value="up", variable=self.vars["rounding"],
                        command=self.apply).pack(side="left", padx=(8, 0))

        box = ttk.LabelFrame(f, text="Selected contract", padding=8)
        box.grid(row=5, column=0, columnspan=2, sticky="ew", pady=(10, 4))
        self.sel_title = tk.StringVar(value="Click a contract in your options chain")
        self.sel_main = tk.StringVar(value="")
        self.sel_detail = tk.StringVar(value="")
        ttk.Label(box, textvariable=self.sel_title, font=("Segoe UI", 11, "bold")).pack(anchor="w")
        ttk.Label(box, textvariable=self.sel_main, font=("Segoe UI", 13, "bold")).pack(anchor="w", pady=(4, 0))
        ttk.Label(box, textvariable=self.sel_detail, foreground="#666", justify="left").pack(anchor="w")
        ttk.Button(box, text="Clear selection", command=self.clear_selection).pack(anchor="w", pady=(6, 0))

        self.status = tk.StringVar(value="Select the chain area, then press Start.")
        ttk.Label(f, textvariable=self.status, foreground="#555", wraplength=330).grid(
            row=6, column=0, columnspan=2, sticky="w", pady=(6, 0))
        ttk.Label(f, text="Not financial advice. Always check the price in your broker.",
                  foreground="#999").grid(row=7, column=0, columnspan=2, sticky="w")

    # ---- actions
    def apply(self, quiet=False):
        try:
            for k in ("sizing_dollars", "stop_pct", "tp_pct"):
                v = float(self.vars[k].get().replace("$", "").replace(",", "").replace("%", "").strip())
                if v <= 0:
                    raise ValueError(f"{k} must be above 0")
                self.settings[k] = v
            self.settings["rounding"] = self.vars["rounding"].get()
            self.settings["sizing_date"] = dt.date.today().isoformat()
            save_settings(self.settings)
            if not quiet:
                self.status.set("Settings saved.")
            self.worker.wake.set()
            return True
        except ValueError as e:
            messagebox.showerror("Invalid setting", f"Please enter numbers above 0.\n{e}")
            return False

    def pick_region(self):
        def done(region):
            self.settings["region"] = list(region)
            save_settings(self.settings)
            self.worker.clear()
            self.overlay.draw(region, note="Chain area set")
            self.status.set("Chain area set. Press Start, then click a contract.")

        self.overlay.c.delete("all")
        RegionPicker(self, done)

    def toggle(self):
        if self.worker.running.is_set():
            self.worker.running.clear()
            self.clicks.enabled.clear()
            self.run_btn.config(text="2. Start")
            self.overlay.c.delete("all")
            self.status.set("Stopped.")
            return
        if not self.settings.get("region"):
            messagebox.showinfo("Select area", "First select the area of your screen showing the options chain.")
            return
        if self.apply(quiet=True):
            self.worker.running.set()
            self.clicks.enabled.set()
            self.worker.wake.set()
            self.run_btn.config(text="Stop")
            self.status.set("Running. Click a contract in the chain.")

    def clear_selection(self):
        self.worker.clear()
        self.sel_title.set("Click a contract in your options chain")
        self.sel_main.set("")
        self.sel_detail.set("")
        self.worker.wake.set()

    def _on_click(self, x, y):
        region = self.settings.get("region")
        if not region:
            return
        l, t, w, h = region
        if l <= x <= l + w and t <= y <= t + h:
            self.worker.click(x, y)

    def _daily_check(self):
        if self.settings.get("sizing_date") != dt.date.today().isoformat():
            messagebox.showinfo("Today's sizing", "New trading day: check your Sizing $, Stop loss % and "
                                                  "Take profit %, then press Apply (or Start).")

    def _poll(self):
        try:
            while True:
                self._show(self.worker.out.get_nowait())
        except queue.Empty:
            pass
        self.after(50, self._poll)

    def _show(self, r):
        if not self.worker.running.is_set():
            return
        info, sel = r["info"], r["sel"]
        stamp = time.strftime("%H:%M:%S")
        if not info["ok"]:
            msg = "Chain not found - reselect the area (include the Strike / Bid / Ask header row)"
            self.overlay.draw(self.settings["region"], note=msg)
        elif sel:
            self.overlay.draw(self.settings["region"], sel=sel, stale=r["stale"])
            msg = f"{r['n']} contracts read"
        else:
            msg = r["note"] or "Click a contract in the chain"
            self.overlay.draw(self.settings["region"], note=msg)
        self.status.set(f"[{stamp}] {msg}  ({r['ms']:.0f} ms)")
        if sel:
            z = sel["size"]
            n = z["contracts"]
            self.sel_title.set(f"{sel['label']}   ask ${sel['price']:.2f}" + ("   (not found)" if r["stale"] else ""))
            self.sel_main.set(f"{n} contract{'s' if n != 1 else ''}    SL -${z['sl']:,.0f}    TP +${z['tp']:,.0f}")
            extra = ""
            if n == 0:
                extra = f"\nOne contract costs ${z['cost']:,.0f}, more than your Sizing $ (try Rounding: Up)"
            self.sel_detail.set(
                f"Spend ${z['spent']:,.0f} (${z['cost']:,.0f} each, rounded {self.settings['rounding']})\n"
                f"Stop price ${z['sl_price']:.2f}   Target price ${z['tp_price']:.2f}" + extra)

    def _quit(self):
        try:
            self.apply(quiet=True)
        finally:
            self.destroy()


if __name__ == "__main__":
    app = App()
    if "--autostart" in sys.argv and app.settings.get("region"):
        app.after(800, app.toggle)
    app.mainloop()
