"""Options Sizer - click a contract on your options chain and see, live:
how many contracts your Sizing $ buys, and what your stop loss and take profit are worth in $.

Run:  OptionsSizer.exe   (or  run.bat  from source)
"""
import ctypes
import ctypes.wintypes as wt
import datetime as dt
import json
import math
import sys
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
from pathlib import Path
from tkinter import ttk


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

from tracker import Worker  # noqa: E402

APP_DIR = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent
RES_DIR = Path(getattr(sys, "_MEIPASS", APP_DIR))
SETTINGS_FILE = APP_DIR / "settings.json"
LOG_FILE = APP_DIR / "sizer.log"
DEFAULTS = {"sizing_dollars": 1500.0, "stop_pct": 15.0, "tp_pct": 25.0, "rounding": "down", "region": None,
            "sizing_date": None, "window": None}
OCR_SCALE = 2.0
FIELDS = (("sizing_dollars", "Sizing $"), ("stop_pct", "Stop loss %"), ("tp_pct", "Take profit %"))

user32 = ctypes.windll.user32
_window_from_point = ctypes.WinDLL("user32").WindowFromPoint
_window_from_point.argtypes, _window_from_point.restype = [wt.POINT], wt.HWND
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
    """False if the file is locked for a moment (OneDrive does that while syncing)."""
    try:
        SETTINGS_FILE.write_text(json.dumps(s, indent=2))
        return True
    except OSError:
        return False


def log(line):
    """Which contract was shown when, for finding out what went wrong. Stays on this PC; starts over at 200 KB."""
    try:
        big = LOG_FILE.exists() and LOG_FILE.stat().st_size > 200_000
        with LOG_FILE.open("w" if big else "a") as f:
            f.write(f"{dt.datetime.now():%Y-%m-%d %H:%M:%S.%f}"[:-3] + f"  {line}\n")
    except OSError:
        pass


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


# --------------------------------------------------------------------------- click watcher
class RawInputDevice(ctypes.Structure):
    _fields_ = [("page", wt.USHORT), ("usage", wt.USHORT), ("flags", wt.DWORD), ("hwnd", wt.HWND)]


class RawPresses:
    """Windows' own list of mouse button presses. Unlike checking the button every few ms, it can't miss a
    quick touchpad tap, and unlike a mouse hook it can't slow the mouse down. Use from one thread only."""
    WM_INPUT, RID_INPUT, RIDEV_INPUTSINK, RIDEV_REMOVE = 0xFF, 0x10000003, 0x100, 0x1
    HEADER = 8 + 2 * ctypes.sizeof(ctypes.c_void_p)

    def __init__(self):
        u = self.u = ctypes.WinDLL("user32")  # own copy, so these signatures don't affect anything else
        u.CreateWindowExW.argtypes = [wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD] + [ctypes.c_int] * 4 + [
            wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID]
        u.CreateWindowExW.restype = wt.HWND
        u.GetRawInputData.argtypes = [wt.LPARAM, wt.UINT, ctypes.c_void_p, ctypes.POINTER(wt.UINT), wt.UINT]
        self.hwnd = u.CreateWindowExW(0, "STATIC", "", 0, 0, 0, 0, 0, wt.HWND(-3), None, None, None)  # hidden
        self.buf = ctypes.create_string_buffer(256)
        self.msg = wt.MSG()

    def listen(self, on):
        dev = RawInputDevice(1, 2, self.RIDEV_INPUTSINK if on else self.RIDEV_REMOVE, self.hwnd if on else None)
        self.u.RegisterRawInputDevices(ctypes.byref(dev), 1, ctypes.sizeof(dev))
        self.wait(0)  # drop anything left over

    def wait(self, ms):
        """Wait up to ms for mouse input. True if the left button was pressed."""
        self.u.MsgWaitForMultipleObjects(0, None, False, ms, 0x04FF)
        pressed = False
        while self.u.PeekMessageW(ctypes.byref(self.msg), None, 0, 0, 1):
            if self.msg.message == self.WM_INPUT:
                size = wt.UINT(len(self.buf))
                got = self.u.GetRawInputData(self.msg.lParam, self.RID_INPUT, self.buf, ctypes.byref(size),
                                             self.HEADER)
                if got > 0 and int.from_bytes(self.buf.raw[0:4], "little") == 0:  # 0 = a mouse
                    flags = int.from_bytes(self.buf.raw[self.HEADER + 4:self.HEADER + 6], "little")
                    pressed = pressed or bool(flags & 1)
            self.u.DispatchMessageW(ctypes.byref(self.msg))
        return pressed


class ClickWatcher(threading.Thread):
    """Notices left clicks anywhere on screen (read-only; it never blocks or changes your clicks)."""

    def __init__(self, on_click):
        super().__init__(daemon=True)
        self.on_click = on_click
        self.enabled = threading.Event()

    @staticmethod
    def on_own_window(pt):
        """The panel can sit on top of the chain; using it must not count as clicking the chain."""
        pid = wt.DWORD()
        user32.GetWindowThreadProcessId(wt.HWND(_window_from_point(pt)), ctypes.byref(pid))
        return pid.value == ctypes.windll.kernel32.GetCurrentProcessId()

    def run(self):
        _make_dpi_aware()
        presses = RawPresses()
        pt = wt.POINT()
        while True:
            self.enabled.wait()
            presses.listen(True)
            was_down, last = True, 0.0  # True: ignore the click that pressed Start
            while self.enabled.is_set():
                pressed = presses.wait(10)
                down = bool(user32.GetAsyncKeyState(0x01) & 0x8000)
                now = time.monotonic()
                # both ways of noticing usually see the same click, so only take the first
                if (pressed or (down and not was_down)) and now - last > 0.1:
                    last = now
                    user32.GetCursorPos(ctypes.byref(pt))
                    if not self.on_own_window(pt):
                        self.on_click(pt.x, pt.y)
                was_down = down
            presses.listen(False)


# --------------------------------------------------------------------------- region picker
class RegionPicker(tk.Toplevel):
    def __init__(self, master, on_done, on_cancel):
        super().__init__(master)
        self.on_done, self.on_cancel = on_done, on_cancel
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
        self.bind("<Escape>", lambda e: self.cancel())
        self.focus_force()

    def cancel(self):
        self.destroy()
        self.on_cancel()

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
        else:
            self.on_cancel()


# --------------------------------------------------------------------------- overlay
class Overlay(tk.Toplevel):
    """Transparent, click-through, always-on-top layer over the chain area and the strip above it.

    The drawings are made once and then only changed when something is different, so nothing flickers.
    """
    PARTS = (("#ffffff", 15), ("#ff4d4d", 15), ("#33dd77", 15), ("#a0a0a0", 11))

    def __init__(self, master):
        super().__init__(master)
        self.title("Options Sizer overlay")
        self.withdraw()
        self.overrideredirect(True)
        self.configure(bg=KEY)
        self.attributes("-transparentcolor", KEY)
        self.attributes("-topmost", True)
        self.c = tk.Canvas(self, bg=KEY, highlightthickness=0)
        self.c.pack(fill="both", expand=True)
        self.frame = self.c.create_rectangle(0, 0, 0, 0, outline="#3a7bd5", dash=(4, 4))
        self.box = self.c.create_rectangle(0, 0, 0, 0, outline="#ffffff", width=2, state="hidden")
        self.fonts = [tkfont.Font(family="Segoe UI", size=size, weight="bold") for _, size in self.PARTS]
        self.texts = []
        for (color, _), font in zip(self.PARTS, self.fonts):
            shadow = self.c.create_text(0, 0, anchor="sw", fill="#000000", font=font)
            self.texts.append((shadow, self.c.create_text(0, 0, anchor="sw", fill=color, font=font)))
        self.strip = self.fonts[0].metrics("linespace") + 14
        self.region = self.shown = None
        self.update_idletasks()
        hwnd = top_hwnd(self)
        style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        user32.SetWindowLongW(hwnd, GWL_EXSTYLE,
                              style | WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE)

    def hide(self):
        self.withdraw()
        self.region = self.shown = None

    def _place(self, region):
        l, t, w, h = region
        vx, vy, vw, _ = virtual_screen()
        top = max(vy, t - self.strip)  # chain at the very top of the screen: the line goes over its first row
        width = min(max(w + 2, 1200), vx + vw - l)
        self.ox, self.oy = l, top
        self.geometry(f"{width}x{t + h + 2 - top}+{l}+{top}")
        self.c.coords(self.frame, 0, t - top, w, t - top + h)
        self.region, self.shown = region, None
        self.deiconify()
        self.attributes("-topmost", True)
        self.update_idletasks()
        exclude_from_capture(self)

    def draw(self, region, sel=None, size=None, note=None):
        """sel + size: the selected contract. note: one grey line instead."""
        region = tuple(region)
        if region != self.region:
            self._place(region)
        if sel:
            n = size["contracts"]
            parts = (f"{n} contract{'s' if n != 1 else ''}", f"SL -${size['sl']:,.0f}", f"TP +${size['tp']:,.0f}",
                     f"{sel['label']} @ ${sel['price']:.2f}" + ("  (not visible)" if sel["stale"] else ""))
            box, stale = sel["bbox"], sel["stale"]
        else:
            parts, box, stale = ("", "", "", note or ""), None, False
        if self.shown == (parts, box, stale):
            return
        self.shown = (parts, box, stale)
        x, y = 10, self.strip - 6
        for i, ((shadow, text), part) in enumerate(zip(self.texts, parts)):
            color = "#888888" if stale else self.PARTS[i][0]
            self.c.itemconfig(shadow, text=part)
            self.c.itemconfig(text, text=part, fill=color)
            self.c.coords(shadow, x + 1, y + 1)
            self.c.coords(text, x, y)
            if part:
                x += self.fonts[i].measure(part) + 26
        if box:
            x1, y1, x2, y2 = box
            self.c.coords(self.box, x1 - self.ox - 6, y1 - self.oy - 4, x2 - self.ox + 6, y2 - self.oy + 4)
        self.c.itemconfig(self.box, state="normal" if box else "hidden")


# --------------------------------------------------------------------------- control panel
def make_ocr():
    from ocr_engine import ScreenOCR
    return ScreenOCR(scale=OCR_SCALE)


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
        self.vars, self.entries = {}, {}
        self.running = False
        self.last = None        # newest result with a selected contract
        self.apply_job = None
        self.picking = False
        self._build()
        self._restore_position()
        self.overlay = Overlay(self)
        exclude_from_capture(self)
        self.worker = Worker(make_ocr)
        self.worker.start()
        self.clicks = ClickWatcher(self.worker.click)
        self.clicks.start()
        self.after(50, self._poll)
        self.protocol("WM_DELETE_WINDOW", self._quit)

    # ---- UI
    def _build(self):
        ttk.Style(self).configure("Bad.TEntry", foreground="#c00000")
        f = ttk.Frame(self, padding=10)
        f.grid(sticky="nsew")
        f.columnconfigure(1, weight=1)
        btns = ttk.Frame(f)
        btns.grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 8))
        ttk.Button(btns, text="1. Select chain area", command=self.pick_region).pack(side="left", padx=(0, 4))
        self.run_btn = ttk.Button(btns, text="2. Start", command=self.toggle)
        self.run_btn.pack(side="left", padx=4)

        for row, (key, label) in enumerate(FIELDS, 1):
            ttk.Label(f, text=label).grid(row=row, column=0, sticky="w", pady=2, padx=(0, 12))
            v = tk.StringVar(value=f"{self.settings[key]:.10g}")
            e = ttk.Entry(f, textvariable=v, width=10)
            e.grid(row=row, column=1, sticky="w", pady=2)
            e.bind("<Return>", lambda _e: self.apply())
            v.trace_add("write", lambda *_: self._typed())
            self.vars[key], self.entries[key] = v, e
        ttk.Label(f, text="Rounding").grid(row=4, column=0, sticky="w", pady=2)
        self.vars["rounding"] = tk.StringVar(value=self.settings["rounding"])
        rb = ttk.Frame(f)
        rb.grid(row=4, column=1, sticky="w")
        for text, pad in (("Down", 0), ("Up", 8)):
            ttk.Radiobutton(rb, text=text, value=text.lower(), variable=self.vars["rounding"],
                            command=self.apply).pack(side="left", padx=(pad, 0))

        # fixed width and a fixed number of lines, so the window never changes size while prices move
        box = ttk.LabelFrame(f, text="Selected contract", padding=8)
        box.grid(row=5, column=0, columnspan=2, sticky="ew", pady=(10, 4))
        self.sel_title, self.sel_main, self.sel_detail = tk.StringVar(), tk.StringVar(), tk.StringVar()
        ttk.Label(box, textvariable=self.sel_title, font=("Segoe UI", 11, "bold"), width=36).pack(anchor="w")
        ttk.Label(box, textvariable=self.sel_main, font=("Segoe UI", 13, "bold")).pack(anchor="w", pady=(4, 0))
        ttk.Label(box, textvariable=self.sel_detail, foreground="#666", justify="left").pack(anchor="w")
        ttk.Button(box, text="Clear selection", command=self.clear_selection).pack(anchor="w", pady=(6, 0))
        self._show_nothing()

        first = "Select the chain area, then press Start."
        if self.settings.get("region"):
            first = "Press Start, then click a contract."
        if self.settings.get("sizing_date") != dt.date.today().isoformat():
            first = "New trading day: check your Sizing $, Stop loss % and Take profit %. " + first
        self.status = tk.StringVar(value=first)
        st = ttk.Frame(f)
        st.grid(row=6, column=0, columnspan=2, sticky="ew", pady=(6, 0))
        self.update_idletasks()
        lines = 2 * tkfont.nametofont("TkDefaultFont").metrics("linespace") + 4
        st.configure(height=lines)
        st.pack_propagate(False)
        ttk.Label(st, textvariable=self.status, foreground="#555",
                  wraplength=box.winfo_reqwidth()).pack(anchor="nw")
        ttk.Label(f, text="Not financial advice. Always check the price in your broker.",
                  foreground="#999").grid(row=7, column=0, columnspan=2, sticky="w")

    def _restore_position(self):
        pos = self.settings.get("window")
        if pos:
            self.update_idletasks()
            vx, vy, vw, vh = virtual_screen()
            x = min(max(pos[0], vx), vx + vw - self.winfo_reqwidth() - 20)
            y = min(max(pos[1], vy), vy + vh - self.winfo_reqheight() - 60)
            self.geometry(f"+{x}+{y}")

    # ---- settings (applied as you type)
    def _typed(self):
        if self.apply_job:
            self.after_cancel(self.apply_job)
        self.apply_job = self.after(300, self.apply)

    def apply(self):
        """Take over the numbers in the boxes. Anything that isn't a number above 0 turns red and is ignored."""
        if self.apply_job:
            self.after_cancel(self.apply_job)
            self.apply_job = None
        new, bad = {"rounding": self.vars["rounding"].get()}, []
        for key, label in FIELDS:
            try:
                v = float(self.vars[key].get().replace("$", "").replace(",", "").replace("%", "").strip())
            except ValueError:
                v = 0
            ok = 0 < v < float("inf")
            self.entries[key].configure(style="TEntry" if ok else "Bad.TEntry")
            if ok:
                new[key] = v
            else:
                bad.append(label)
        self.settings.update(new)
        self.settings["sizing_date"] = dt.date.today().isoformat()
        save_settings(self.settings)
        if bad:
            self.status.set(f"{' and '.join(bad)} must be a number above 0. Still using the last good value.")
        elif not self.running:
            self.status.set("Settings saved.")
        if self.last:
            self._show_contract(self.last)
        return not bad

    # ---- actions
    def pick_region(self):
        if self.picking:
            return
        self.picking = True
        was_running = self.running
        self._stop()

        def finish(region=None):
            self.picking = False
            if region:
                self.settings["region"] = list(region)
                save_settings(self.settings)
            if region or was_running:
                self._start()  # drawing the box means you're ready to go

        RegionPicker(self, finish, finish)

    def toggle(self):
        if self.running:
            self._stop()
            self.status.set("Stopped.")
        elif not self.settings.get("region"):
            self.status.set("First press 1 and drag a box around the options chain.")
        elif self.apply():
            self._start()

    def _start(self):
        self.running = True
        self._uncover_chain()
        self._show_nothing()
        self.worker.configure(self.settings["region"], True)
        self.clicks.enabled.set()
        self.run_btn.config(text="Stop")
        self.status.set("Reading the chain...")
        self.overlay.draw(self.settings["region"], note="Reading the chain...")

    def _uncover_chain(self):
        """Rows under the panel can't be clicked, so move it next to the chain if there's room."""
        l, t, w, h = self.settings["region"]
        x, y, pw, ph = self.winfo_x(), self.winfo_y(), self.winfo_width(), self.winfo_height()
        if x >= l + w or x + pw <= l or y >= t + h or y + ph <= t:
            return
        vx, _, vw, _ = virtual_screen()
        for new_x in (l + w + 16, l - pw - 24):
            if vx <= new_x and new_x + pw <= vx + vw:
                self.geometry(f"+{new_x}+{y}")
                return

    def _stop(self):
        self.running = False
        self.clicks.enabled.clear()
        self.worker.configure(None, False)
        self.overlay.hide()
        self._show_nothing()
        self.run_btn.config(text="2. Start")

    def clear_selection(self):
        self._show_nothing()
        if self.running:
            self.worker.clear()

    # ---- showing results
    def _poll(self):
        r = self.worker.take()
        if r and self.running:
            self._show(r)
        self.after(25, self._poll)

    def _show(self, r):
        if "error" in r:
            self.status.set(f"Can't read the screen: {r['error']}")
            return
        msg = f"{r['n']} contracts read"
        if not r["chain_ok"]:
            msg = "Chain not found - keep the Strike / Bid / Ask header row inside the area"
        elif r["note"]:
            msg = r["note"]
        elif r["sel"] and r["sel"]["stale"]:
            msg = f"{r['sel']['label']} isn't visible. Scroll back to it or click another contract."
        elif not r["sel"]:
            msg += ". Click a contract in the chain."
        if self.status.get() != msg and self.apply_job is None:
            self.status.set(msg)
        if r["sel"]:
            if not self.last or self.last["label"] != r["sel"]["label"]:
                log(f"{r['sel']['label']} @ {r['sel']['price']:.2f}  read in {r['ms']:.0f} ms")
            self.last = r["sel"]
            self._show_contract(r["sel"])
        else:
            if self.last:
                self._show_nothing()
            self.overlay.draw(self.settings["region"],
                              note=msg if not r["chain_ok"] or r["note"] else "Click a contract in the chain")

    def _show_nothing(self):
        self.last = None
        self.sel_title.set("Click a contract in your options chain")
        self.sel_main.set("")
        self.sel_detail.set("\n\n")

    def _show_contract(self, sel):
        z = size_trade(sel["price"], self.settings)
        n = z["contracts"]
        self.overlay.draw(self.settings["region"], sel=sel, size=z)
        self.sel_title.set(f"{sel['label']}   ask ${sel['price']:.2f}" + ("   (not visible)" if sel["stale"] else ""))
        self.sel_main.set(f"{n} contract{'s' if n != 1 else ''}    SL -${z['sl']:,.0f}    TP +${z['tp']:,.0f}")
        extra = "1 contract costs more than your Sizing $ (try Up)" if n == 0 else ""
        self.sel_detail.set(
            f"Spend ${z['spent']:,.0f} (${z['cost']:,.0f} each, rounded {self.settings['rounding']})\n"
            f"Stop price ${z['sl_price']:.2f}   Target price ${z['tp_price']:.2f}\n{extra}")

    def _quit(self):
        self.settings["window"] = [self.winfo_x(), self.winfo_y()]
        if self.apply_job:
            self.apply()
        else:
            save_settings(self.settings)
        self.destroy()


if __name__ == "__main__":
    app = App()
    if "--autostart" in sys.argv and app.settings.get("region"):
        app.after(300, app.toggle)
    app.mainloop()
