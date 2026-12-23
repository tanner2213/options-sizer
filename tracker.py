"""Follows one contract on the options chain. No UI in here.

Three kinds of read keep it quick:
  * row read    - a thin strip around one row (~0.02 s). Every price shown comes from one.
  * header read - the column headers and the Calls/Puts label (~0.03 s), whenever that area changes.
  * full read   - the whole chain area (~0.25 s). Finds where every row is. Done on a second thread when the
                  selected row isn't where it was, and every FULL_S as a check, so clicks don't wait for it.
The contract is picked by the broker's own blue outline around the selected row (Webull draws one), or by a
click. The outline matters: when Webull runs as administrator, Windows hides clicks in it from normal apps.
Text recognition is skipped while the pixels haven't changed.
"""
import threading
import time
from dataclasses import dataclass

from chain_parser import parse_chain

OUTLINE_S = 0.05     # how often to look for the broker's outline around the selected row
ROW_S = 0.2          # how often the selected row is checked
HEAD_S = 0.5         # how often the header area is checked
FULL_S = 5.0         # how often the whole area is checked
BLIND_S = 0.4        # ... while the chain or the selected contract can't be found
STALE_MISSES = 4     # failed checks in a row before the numbers are greyed out
NOTE_S = 3.0         # how long a message about a click stays up
JUMP = 1.25          # a price move bigger than this must be read twice before it is believed
READS = ((2.0, 1.6), (3.0, 1.1), (2.5, 2.2))  # (zoom, padding in text heights); each misreads differently


def clicked_side(info, x):
    """In a calls | Strike | puts chain, which side of the Strike column the click was on."""
    if info.get("straddle") and info.get("strike_cx") is not None:
        return "call" if x < info["strike_cx"] else "put"
    return None


def contract_at(contracts, y, side, reach):
    """The contract whose row is at height y. Rows are much taller than their text, so `reach` (half the
    distance between rows) decides how far from the text a click still counts."""
    rows = [c for c in contracts if not side or c.side == side]
    best = min(rows, key=lambda c: abs(y - middle(c)), default=None)
    return best if best and abs(y - middle(best)) <= reach else None


def middle(c):
    return (c.bbox[1] + c.bbox[3]) / 2


def median(values, default):
    values = sorted(values)
    return values[len(values) // 2] if values else default


def is_outline_blue(p):
    r, g, b = p[:3]
    return b > 200 and b - r > 120 and b - g > 50 and g > 90


def find_outline(img, pitch):
    """Height of the middle of the outlined row in a narrow, full-height picture. None if there isn't one."""
    w, column = img.width, list(img.getdata())
    lines, start = [], None
    for y in range(img.height + 1):
        blue = y < img.height and all(is_outline_blue(p) for p in column[y * w:(y + 1) * w])
        if blue and start is None:
            start = y
        elif not blue and start is not None:
            if y - start <= 5:  # a thin line, not a blue button
                lines.append((start + y - 1) / 2)
            start = None
    for top, bottom in zip(lines, lines[1:]):
        if pitch * 0.75 <= bottom - top <= pitch * 1.3:
            return (top + bottom) / 2
    return None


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


@dataclass
class Scan:
    """A full read."""
    region: tuple
    pixels: bytes
    contracts: list
    info: dict
    head_box: tuple = None  # everything above the first contract: column headers and the Calls/Puts label
    head_px: bytes = None


def scan(ocr, region, unless=None):
    """Read the whole chain area. None if its pixels are still the same as `unless`."""
    img = ocr.grab(region)
    px = img.tobytes()
    if px == unless:
        return None
    contracts, info = parse_chain(ocr.ocr_image(img, region[:2]))
    out = Scan(region, px, contracts, info)
    h = int(min((c.bbox[1] for c in contracts), default=region[1])) - region[1]
    if h > 0:
        out.head_box = (*region[:3], h)
        out.head_px = img.crop((0, 0, img.width, h)).tobytes()
    return out


class Scanner(threading.Thread):
    """Does full reads in the background, one at a time."""

    def __init__(self, make_ocr, on_done):
        super().__init__(daemon=True)
        self.make_ocr, self.on_done = make_ocr, on_done
        self.go = threading.Event()
        self.busy = False
        self.job = self.result = None
        self.start()

    def request(self, region, unless):
        if not self.busy:
            self.busy, self.result, self.job = True, None, (region, unless)
            self.go.set()

    def take(self):
        r, self.result = self.result, None
        return r

    def run(self):
        ocr = None
        while True:
            self.go.wait()
            self.go.clear()
            try:
                ocr = ocr or self.make_ocr()
                self.result = scan(ocr, *self.job)
            except Exception:
                pass  # the row reads hit the same problem and report it
            self.busy = False
            self.on_done()


class Tracker:
    """One step() at a time; the Worker below calls it in a loop. `ocr` is a ScreenOCR.

    Without a scanner, full reads are done on the spot.
    """

    def __init__(self, ocr, clock=time.monotonic, scanner=None):
        self.ocr, self.clock, self.scanner = ocr, clock, scanner
        self.reset()

    def reset(self):
        self.info = None         # columns and Calls/Puts
        self.contracts = []      # from the last good full read
        self.text_h, self.pitch = 14, 28
        self.sel = None
        self.full_at = self.head_at = None
        self.full_px = self.row_px = self.head_box = self.head_px = None
        self.header_misses = 0
        self.note, self.note_until = None, 0
        self.row_at = None
        self.outline = None      # (side, y) of the outlined row that was last dealt with
        self.outline_tries = 0
        self.cleared = None      # contract dismissed with Clear: don't bring it back just because it's outlined

    def clear(self):
        self.cleared = self.sel and self.sel.label()
        self.sel = None
        self.note_until = 0

    # ---- the broker's outline
    def _find_outline(self, region):
        """(side, x, y) of the outlined row, or None."""
        found = []
        for c in self.info["layout"][0]:
            if c.name == "ask" or (c.name == "last" and "ask" not in self.names()):
                x = int(c.cx)
                y = find_outline(self.ocr.grab((x, region[1], 2, region[3])), self.pitch)
                if y is not None:
                    found.append((c.side, x, region[1] + y))
        return found[0] if len(found) == 1 else None  # around both sides: can't tell calls from puts

    def names(self):
        return {c.name for c in self.info["layout"][0]}

    def follow_outline(self, region):
        """Select the outlined row whenever the outline has moved. True if a contract was just read."""
        if not self.info or not self.contracts:
            return False
        o = self._find_outline(region)
        if not o:
            return False
        side, x, y = o
        if self.outline and self.outline[0] == side and abs(self.outline[1] - y) < 3:
            return False
        before = self.sel
        if self.select(region, x, y):
            self.outline, self.outline_tries = (side, y), 0
            if self.sel.label() == self.cleared:
                self.sel = before
                return False
            self.cleared = None
            self.note_until = 0
            return True
        self.outline_tries += 1
        if self.outline_tries >= 5:
            self.outline, self.outline_tries = (side, y), 0
            self.sel = None
            self._say_unreadable()
        return False

    def _say_unreadable(self):
        self.note, self.note_until = "Couldn't read that contract - click the row again", self.clock() + NOTE_S

    # ---- full reads
    def full_read(self, region):
        """Do a full read right now. True if the chain is readable."""
        self.full_at = self.clock()
        new = scan(self.ocr, region, self._same_px())
        if new:
            self._use(new)
        else:
            self._place()
        return not self.header_misses

    def _same_px(self):
        return self.full_px if self.info and not self.header_misses else None

    def _use(self, new):
        self.full_px = new.pixels
        if not new.info["ok"]:
            self.header_misses += 1
            return
        self.header_misses = 0
        self.info, self.contracts = new.info, new.contracts
        self.head_box, self.head_px = new.head_box, new.head_px
        self.text_h = max(8, median([c.bbox[3] - c.bbox[1] for c in new.contracts], self.text_h))
        ys = sorted({round(middle(c)) for c in new.contracts})
        gaps = [b - a for a, b in zip(ys, ys[1:]) if b - a > self.text_h * 0.8]
        self.pitch = max(self.text_h * 1.2, median(gaps, self.text_h * 2))
        self._place()

    def _refresh(self, region):
        """Full read in the background if there is a scanner; its result is picked up by a later step."""
        if not self.scanner:
            return self.full_read(region)
        self.full_at = self.clock()
        self.scanner.request(region, self._same_px() if self.sel is None or self.sel.placed else None)
        return False

    def _switched(self):
        """True if a one-sided chain now shows Calls while we follow a Put, or the other way round."""
        s, seen = self.sel, self.info["side"]
        if self.info["straddle"] or seen == "any":  # "any": the label wasn't readable this time
            return False
        if s.side == "any":
            s.side = seen
        return s.side != seen

    def _place(self):
        """Find the selected contract among the rows of the last full read."""
        s = self.sel
        if not s:
            return
        rows = [c for c in self.contracts if c.get("strike") == s.strike
                and (c.side == s.side or not self.info["straddle"])]
        s.placed = bool(rows) and not self._switched()
        if s.placed:
            # the same strike can be listed under two expiries: stay with the nearest one
            s.bbox = min(rows, key=lambda c: abs(c.bbox[1] - s.bbox[1])).bbox

    # ---- quick reads
    def check_head(self, region):
        """Notice changed columns or a switch between Calls and Puts, without a full read."""
        self.head_at = self.clock()
        if not self.head_box:
            return
        img = self.ocr.grab(self.head_box)
        px = img.tobytes()
        if px == self.head_px:
            return
        _, info = parse_chain(self.ocr.ocr_image(img, self.head_box[:2]))
        if not info["ok"]:
            self._refresh(region)
            return
        self.head_px, self.info = px, info
        if self.sel and self._switched():
            self.sel.placed = False

    def strip_box(self, region, y1, y2, pad):
        l, t, w, h = region
        p = self.text_h * pad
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
    def _wide(self, c):
        """Box as wide as that side of the table, so it doesn't change width between reads."""
        same = [k.bbox for k in self.contracts if k.side == c.side] or [c.bbox]
        return (min(b[0] for b in same), c.bbox[1], max(b[2] for b in same), c.bbox[3])

    def select(self, region, x, y):
        """Handle a click. True if it landed on a contract that could be read."""
        if not self.info and not self.full_read(region):
            return False
        self.check_head(region)
        if self._select_row(region, x, y):
            return True
        # maybe the columns or row heights are out of date: look at everything once, if anything changed
        before = self.full_px
        return self.full_read(region) and self.full_px != before and self._select_row(region, x, y)

    def _among_rows(self, y):
        """False for clicks on the headers, buttons or other expiries around the contracts."""
        ys = [middle(c) for c in self.contracts]
        return bool(ys) and min(ys) - self.pitch / 2 <= y <= max(ys) + self.pitch / 2

    def _select_row(self, region, x, y):
        known = {c.get("strike") for c in self.contracts}
        side = clicked_side(self.info, x)
        half = self.pitch / 2
        unknown = set()
        for attempt in range(len(READS)):
            hit = contract_at(self.rows_near(region, y - half, y + half, attempt), y, side, half + 1)
            price = hit and price_of(hit, self.info["columns"])
            if not price:
                continue
            strike = hit.get("strike")
            if strike not in known and strike not in unknown:
                unknown.add(strike)  # scrolled into view, or misread: believe it if a second read agrees
                continue
            self.sel = Selection(hit.side, strike, self._wide(hit), price)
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
                self.check_head(region)
                if not s.placed:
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
        lost = self.header_misses or not self.info or (self.sel and not self.sel.placed)
        return self.clock() - self.full_at >= (BLIND_S if lost else FULL_S)

    def step(self, region, click=None):
        """One round. Returns what to show."""
        done = self.scanner and self.scanner.take()
        if done and done.region == region:
            self._use(done)
        if click:
            self.note = None
            if self.select(region, *click):
                self.cleared = None
                return self._result()  # just read, so show it right away
            if self._among_rows(click[1]):
                self.sel = None  # never leave the old contract up as if it were the one just clicked
            if self.sel is None and self.info and not self.header_misses:
                self._say_unreadable()
        if self.full_at is None:
            self.full_read(region)
        elif self._full_due():
            self._refresh(region)
        if self.info and (self.head_at is None or self.clock() - self.head_at >= HEAD_S):
            self.check_head(region)
        if self.follow_outline(region):
            self.row_at = self.clock()
            return self._result()
        s = self.sel
        if s and (self.row_at is None or self.clock() - self.row_at >= ROW_S * 0.9):
            self.row_at = self.clock()
            ok = self.follow(region)
            if not ok and s.placed:
                # the row probably scrolled: look for it now instead of waiting for the next full read
                s.placed = False
                ok = self._refresh(region) and self.follow(region)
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
        self.clearing = False

    def clear(self):
        """Forget the selected contract but keep going."""
        with self.cond:
            self.clearing = True
            self.gen += 1
            self.pending = self.latest = None
            self.cond.notify()

    def configure(self, region, running):
        """Start, stop or start over (which also forgets the selected contract)."""
        with self.cond:
            self.region = tuple(region) if region else None
            self.running = bool(running and region)
            self.clearing = False
            self.gen += 1
            self.pending = self.latest = None
            self.cond.notify()

    def click(self, x, y):
        with self.cond:
            r = self.region
            if self.running and r[0] <= x <= r[0] + r[2] and r[1] <= y <= r[1] + r[3]:
                self.pending = (x, y)
                self.cond.notify()

    def _scanned(self):
        with self.cond:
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
                    self.cond.wait(OUTLINE_S)
                while not self.running:
                    self.cond.wait()
                click, self.pending = self.pending, None
                region, new_gen = self.region, self.gen
                clearing, self.clearing = self.clearing, False
            t0 = time.perf_counter()
            try:
                if tracker is None:
                    tracker = Tracker(self.make_ocr(), scanner=Scanner(self.make_ocr, self._scanned))  # made on this thread
                if clearing:
                    tracker.clear()
                elif new_gen != gen:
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
