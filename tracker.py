"""Follows one contract on the options chain. No UI in here.

Two kinds of read keep it quick:
  * full read - the whole chain area. Finds the columns, the rows and Calls/Puts. Slow (~0.2 s), so it is only
                done when the header area changes (columns, Calls/Puts), when the selected row isn't where it was,
                and every FULL_MAX_S as a check.
  * row read  - a thin strip around one row. Very quick (~0.01-0.02 s). Every price shown comes from one.
Text recognition is skipped while the pixels haven't changed.
"""
import threading
import time
from dataclasses import dataclass

from chain_parser import parse_chain

ROW_S = 0.2          # how often the selected row is checked
FULL_S = 1.5         # how often to check whether the header area changed
FULL_MAX_S = 5.0     # a full read is never older than this
BLIND_S = 0.4        # ... while the chain or the selected contract can't be found
STALE_MISSES = 4     # failed checks in a row before the numbers are greyed out
NOTE_S = 3.0         # how long a message about a click stays up
JUMP = 1.25          # a price move bigger than this must be read twice before it is believed
READS = ((2.0, 1.6), (3.0, 1.1), (2.5, 2.2))  # (zoom, padding in row heights); each misreads differently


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


def price_of(contract, columns):
    """The ask. Last is only used by chains that have no Ask column at all."""
    key = "ask" if any(c.endswith(":ask") for c in columns) else "last"
    v = contract.get(key)
    if not v or key in contract.no_decimal:
        return None
    return v


def close(a, b, ratio):
    return max(a, b) <= min(a, b) * ratio + 0.05


@dataclass
class Selection:
    side: str
    strike: float
    bbox: tuple
    price: float
    misses: int = 0
    placed: bool = True  # False while the row isn't where it was (scrolling): don't draw the box

    def label(self):
        return f"{self.strike:g}" + {"call": "C", "put": "P"}.get(self.side, "")


class Tracker:
    """One step() at a time; the Worker below calls it in a loop. `ocr` is a ScreenOCR."""

    def __init__(self, ocr, clock=time.monotonic):
        self.ocr, self.clock = ocr, clock
        self.reset()

    def reset(self):
        self.info = None         # from the last good full read
        self.contracts = []
        self.sel = None
        self.full_at = None
        self.full_px = self.row_px = self.head = None
        self.header_misses = 0
        self.note, self.note_until = None, 0

    # ---- reads
    def full_read(self, region):
        """Refresh columns, rows and Calls/Puts. True if the chain is readable."""
        self.full_at = self.clock()
        img = self.ocr.grab(region)
        px = img.tobytes()
        if not (px == self.full_px and self.info and not self.header_misses):
            self.full_px = px
            contracts, info = parse_chain(self.ocr.ocr_image(img, region[:2]))
            if not info["ok"]:
                self.header_misses += 1
                return False
            self.header_misses = 0
            self.info, self.contracts = info, contracts
            # everything above the first contract: column headers and the Calls/Puts label
            h = int(min((c.bbox[1] for c in contracts), default=region[1])) - region[1]
            self.head = ((*region[:3], h), img.crop((0, 0, img.width, h)).tobytes()) if h > 0 else None
        self._place()
        return True

    def _place(self):
        """Find the selected contract among the rows of the last full read."""
        s = self.sel
        if not s:
            return
        rows = [c for c in self.contracts if c.get("strike") == s.strike]
        if self.info["straddle"]:
            rows = [c for c in rows if c.side == s.side]
        else:
            seen = self.info["side"]  # "any" when the Calls/Puts label wasn't readable this time
            if s.side == "any":
                s.side = seen
            elif seen not in ("any", s.side):
                rows = []  # the chain was switched between Calls and Puts
        s.placed = bool(rows)
        if rows:
            # the same strike can be listed under two expiries: stay with the nearest one
            s.bbox = min(rows, key=lambda c: abs(c.bbox[1] - s.bbox[1])).bbox

    def strip_box(self, region, y1, y2, pad):
        l, t, w, h = region
        p = max(y2 - y1, 12) * pad
        top, bottom = max(t, int(y1 - p)), min(t + h, int(y2 + p))
        return (l, top, w, bottom - top) if bottom - top >= 8 else None

    def rows_near(self, region, y1, y2, attempt=0):
        """Read just the rows around y1..y2, using the columns we already know."""
        zoom, pad = READS[attempt]
        box = self.strip_box(region, y1, y2, pad)
        if not box or not self.info:
            return []
        words = self.ocr.ocr_image(self.ocr.grab(box), box[:2], scale=zoom)
        return parse_chain(words, side_hint=self.info["side"], layout=self.info["layout"])[0]

    # ---- selecting
    def _row_height(self):
        hs = sorted(c.bbox[3] - c.bbox[1] for c in self.contracts)
        return hs[len(hs) // 2] if hs else 20

    def _wide(self, c):
        """Box as wide as that side of the table, so it doesn't change width between reads."""
        same = [k.bbox for k in self.contracts if k.side == c.side] or [c.bbox]
        return (min(b[0] for b in same), c.bbox[1], max(b[2] for b in same), c.bbox[3])

    def select(self, region, x, y):
        """Handle a click. True if it landed on a contract that could be read."""
        for refresh in (False, True):
            # normally the columns are already known, so a click only needs a quick row read
            if (refresh or not self.info) and not self.full_read(region):
                return False
            known = {c.get("strike") for c in self.contracts}
            side = clicked_side(self.info, x)
            half = self._row_height() / 2
            for attempt in range(len(READS)):
                hit = contract_at(self.rows_near(region, y - half, y + half, attempt), x, y, side)
                price = hit and hit.get("strike") in known and price_of(hit, self.info["columns"])
                if price:
                    self.sel = Selection(hit.side, hit.get("strike"), self._wide(hit), price)
                    self.row_px = None
                    return True
        return False

    # ---- following
    def _read_selected(self, region, attempt):
        s = self.sel
        rows = [c for c in self.rows_near(region, s.bbox[1], s.bbox[3], attempt)
                if c.get("strike") == s.strike and (c.side == s.side or not self.info["straddle"])]
        return min(rows, key=lambda c: abs(c.bbox[1] - s.bbox[1])) if rows else None

    def follow(self, region):
        """Update the selected contract's price. False if its row couldn't be read."""
        s = self.sel
        if not s.placed:
            return False
        box = self.strip_box(region, s.bbox[1], s.bbox[3], 0.3)
        px = (box, self.ocr.grab(box).tobytes()) if box else None
        if px and px == self.row_px:
            return True
        self.row_px = None
        candidate = None
        for attempt in range(len(READS)):
            hit = self._read_selected(region, attempt)
            price = hit and price_of(hit, self.info["columns"])
            if not price:
                continue
            if not close(price, s.price, JUMP):
                if candidate is None or not close(price, candidate, 1.03):
                    candidate = price  # a big jump: only believe it if another read says the same
                    continue
                # ...and make sure the chain wasn't just switched between Calls and Puts
                if not self.full_read(region) or not s.placed:
                    return False
            s.price, s.bbox = price, self._wide(hit)
            box = self.strip_box(region, s.bbox[1], s.bbox[3], 0.3)
            if px and box == px[0]:
                self.row_px = px
            return True
        return False

    def _full_due(self):
        if self.full_at is None:
            return True
        age = self.clock() - self.full_at
        if self.header_misses or not self.info or (self.sel and not self.sel.placed):
            return age >= BLIND_S
        if age < FULL_S:
            return False
        return age >= FULL_MAX_S or not self.head or self.ocr.grab(self.head[0]).tobytes() != self.head[1]

    def step(self, region, click=None):
        """One round. Returns what to show."""
        if click:
            self.note = None
            if self.select(region, *click):
                return self._result()  # just read, so show it right away
            if self.info and not self.header_misses:
                self.note, self.note_until = "Couldn't read that row - click it again", self.clock() + NOTE_S
        s = self.sel
        if self._full_due():
            self.full_read(region)
        if s:
            ok = self.follow(region)
            if not ok and s.placed:
                # the row probably scrolled: look for it now instead of waiting for the next full read
                ok = self.full_read(region) and self.follow(region)
                s.placed = ok
            s.misses = 0 if ok else s.misses + 1
        return self._result()

    def _result(self):
        s = self.sel
        note = self.note if self.clock() < self.note_until else None
        return {"chain_ok": bool(self.info) and self.header_misses < 3, "n": len(self.contracts), "note": note,
                "sel": s and {"label": s.label(), "price": s.price, "bbox": s.bbox if s.placed else None,
                              "stale": s.misses >= STALE_MISSES}}


class Worker(threading.Thread):
    """Runs the Tracker off the UI thread. Only the newest result is kept, so the UI never falls behind."""

    def __init__(self, make_ocr):
        super().__init__(daemon=True)
        self.make_ocr = make_ocr
        self.cond = threading.Condition()
        self.region = None
        self.running = False
        self.gen = 0          # goes up on every start/stop/clear, so older results can be dropped
        self.pending = None
        self.latest = None

    def configure(self, region, running):
        """Start, stop or start over (which also forgets the selected contract)."""
        with self.cond:
            self.region = tuple(region) if region else None
            self.running = bool(running and region)
            self.gen += 1
            self.pending = self.latest = None
            self.cond.notify()

    def click(self, x, y):
        with self.cond:
            r = self.region
            if self.running and r[0] <= x <= r[0] + r[2] and r[1] <= y <= r[1] + r[3]:
                self.pending = (x, y)
                self.cond.notify()

    def take(self):
        with self.cond:
            r, self.latest = self.latest, None
            return r

    def run(self):
        tracker = gen = None
        while True:
            with self.cond:
                if self.running and not self.pending and gen == self.gen:
                    self.cond.wait(ROW_S)
                while not self.running:
                    self.cond.wait()
                click, self.pending = self.pending, None
                region, new_gen = self.region, self.gen
            t0 = time.perf_counter()
            try:
                if tracker is None:
                    tracker = Tracker(self.make_ocr())  # made here: screen capture and OCR are tied to a thread
                if new_gen != gen:
                    tracker.reset()
                    gen = new_gen
                result = tracker.step(region, click)
            except Exception as e:  # e.g. the screen can't be captured while Windows is locked
                result = {"error": str(e) or type(e).__name__}
                time.sleep(0.5)
            result["ms"] = (time.perf_counter() - t0) * 1000
            with self.cond:
                if new_gen == self.gen:
                    self.latest = result
