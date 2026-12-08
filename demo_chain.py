"""Fake options chain (calls | strike | puts) driven by a moving fake stock price, for practising.

Prices follow the stock through delta, so "% per $1 move" and the lag check behave realistically.
The 602.5 call is deliberately sluggish (moves at 25% of what it should) so its "!" lagging warning
can be seen.
"""
import ctypes
import math
import random
import tkinter as tk

try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    pass

SIDE_COLS = ["Last", "% Chg", "Bid", "Ask", "Volume", "Delta"]
HEAD = SIDE_COLS + ["Strike"] + SIDE_COLS
STRIKES = [594, 596, 598, 600, 602.5, 605, 607.5, 610]
LAGGARD = ("c", 602.5)
SIGMA = 4.0  # spread of the fake delta curve, in $


def ncdf(x):
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def fair(side, k, spot):
    z = (spot - k) / SIGMA
    if side == "c":
        delta = ncdf(z)
        intrinsic = max(0.0, spot - k)
    else:
        delta = ncdf(z) - 1
        intrinsic = max(0.0, k - spot)
    time_value = 1.6 * math.exp(-z * z / 2) + 0.08
    return intrinsic + time_value, delta


class Demo(tk.Tk):
    def __init__(self, x=80, y=120):
        super().__init__()
        self.title("DEMO options chain - SPY (fake data)")
        self.geometry(f"+{x}+{y}")
        self.configure(bg="#111")
        self.spot = 601.0
        self.drift = 0.0
        self.data = {}
        for k in STRIKES:
            for side in ("c", "p"):
                px, _ = fair(side, k, self.spot)
                self.data[(side, k)] = {"px": px, "prev": px * random.uniform(0.7, 1.3),
                                        "vol": random.randint(300, 9000)}
        bold = ("Segoe UI", 12, "bold")
        tk.Label(self, text="CALLS", fg="#6f6", bg="#111", font=bold).grid(row=0, column=0, columnspan=6)
        tk.Label(self, text="PUTS", fg="#f66", bg="#111", font=bold).grid(row=0, column=7, columnspan=6)
        for j, h in enumerate(HEAD):
            tk.Label(self, text=h, fg="#ccc", bg="#222", font=bold, width=9).grid(
                row=1, column=j, sticky="nsew", padx=1, pady=1)
        self.cells = []
        for i in range(len(STRIKES)):
            row = []
            for j in range(len(HEAD)):
                lb = tk.Label(self, text="", fg="white", bg="#333" if j == 6 else "#1a1a1a",
                              font=("Segoe UI", 12), width=9)
                lb.grid(row=i + 2, column=j, sticky="nsew", padx=1, pady=1)
                row.append(lb)
            self.cells.append(row)
        self.banner = tk.Label(self, text="", fg="#ff5577", bg="#000", font=bold)
        self.banner.grid(row=len(STRIKES) + 2, column=0, columnspan=len(HEAD), sticky="nsew", pady=2)
        self.tick()

    def tick(self):
        # trending random walk for the stock
        self.drift = 0.8 * self.drift + random.uniform(-0.12, 0.12)
        self.spot += self.drift + random.uniform(-0.05, 0.05)
        for (side, k), d in self.data.items():
            target, d["delta"] = fair(side, k, self.spot)
            follow = 0.25 if (side, k) == LAGGARD else 1.0
            d["px"] = max(0.05, d["px"] + follow * (target - d["px"]) + random.uniform(-0.01, 0.01))
            d["vol"] += random.randint(0, 150)
        for i, k in enumerate(STRIKES):
            vals = self.fmt(self.data[("c", k)]) + [f"{k:g}"] + self.fmt(self.data[("p", k)])
            for lb, v in zip(self.cells[i], vals):
                lb.config(text=v)
        self.banner.config(text=f"SPY: {self.spot:.2f}")
        self.after(1000, self.tick)

    @staticmethod
    def fmt(d):
        last = round(d["px"], 2)
        pct = (last - d["prev"]) / d["prev"] * 100
        return [f"{last:.2f}", f"{pct:+.1f}%", f"{last - 0.02:.2f}", f"{last + 0.02:.2f}",
                f"{d['vol']:,}", f"{d['delta']:.4f}"]


if __name__ == "__main__":
    Demo().mainloop()
