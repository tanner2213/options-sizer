"""Turn OCR words from an options-chain screenshot into structured contracts.

Works with:
  * single-sided chains (one contract per row), and
  * straddle chains (calls | Strike | puts) where Bid/Ask/etc. appear on both sides.
Columns are located by their header text, so the layout of your broker doesn't matter
as long as the header row is inside the selected region.
"""
import re
import statistics
from dataclasses import dataclass, field

# canonical column -> header spellings (lowercase, punctuation mostly stripped)
ALIASES = {
    "strike": ["strike", "strike price", "strikes"],
    "bid": ["bid", "bid price"],
    "ask": ["ask", "ask price", "offer"],
    "last": ["last", "last price", "ltp", "mark", "mid", "price", "last trade"],
    "pct_change": ["% chg", "%chg", "% change", "%change", "chg %", "change %", "pct chg",
                   "pct change", "% ch", "chg%", "change%"],
    "change": ["chg", "change", "net chg", "net change", "$ chg", "net"],
    "volume": ["vol", "volume", "vol."],
    "oi": ["oi", "open int", "open interest", "open int.", "openint", "op int"],
    "iv": ["iv", "imp vol", "implied vol", "implied volatility", "iv %", "iv%", "impl vol"],
    "delta": ["delta", "δ"],
    "gamma": ["gamma"],
    "theta": ["theta"],
    "vega": ["vega"],
}
_LOOKUP = {}
for canon, names in ALIASES.items():
    for n in names:
        _LOOKUP[n] = canon
        _LOOKUP[n.replace(" ", "")] = canon


def _norm(s):
    s = re.sub(r"[^a-z0-9%$δ ]", "", s.lower())
    return re.sub(r"\s+", " ", s).strip()


_NUM = re.compile(r"[-+]?\d[\d,]*\.?\d*|[-+]?\.\d+")


def parse_number(text):
    """'1,234' -> 1234, '+12.5%' -> 12.5, '(0.35)' -> -0.35, '3.2K' -> 3200, '--' -> None."""
    t = text.strip().replace("O", "0") if re.fullmatch(r"[\dO.,]+", text.strip()) else text.strip()
    neg = t.startswith("(") and t.endswith(")")
    t = t.replace("$", "").replace("−", "-").replace("–", "-")
    m = _NUM.search(t)
    if not m:
        return None
    try:
        v = float(m.group().replace(",", ""))
    except ValueError:
        return None
    rest = t[m.end():].strip().lower()
    if rest.startswith("k"):
        v *= 1_000
    elif rest.startswith("m"):
        v *= 1_000_000
    return -abs(v) if neg else v


@dataclass
class Column:
    name: str
    side: str  # "call", "put" or "any"
    cx: float
    left: float
    right: float


@dataclass
class Contract:
    side: str
    values: dict
    bbox: tuple  # (x1, y1, x2, y2) in screen pixels
    row_index: int = 0
    score: float = 0.0
    contracts: int = 0
    premium: float = 0.0
    reasons: list = field(default_factory=list)

    def get(self, k):
        return self.values.get(k)

    def label(self):
        strike = self.get("strike")
        s = f"{strike:g}" if strike is not None else "?"
        side = {"call": "C", "put": "P"}.get(self.side, "")
        return f"{s}{side}"


def group_rows(words, tol_factor=0.55):
    if not words:
        return []
    med_h = statistics.median(w.h for w in words) or 10
    rows = []
    for w in sorted(words, key=lambda w: w.cy):
        if rows and abs(w.cy - rows[-1]["cy"]) <= med_h * tol_factor:
            r = rows[-1]
            r["words"].append(w)
            r["cy"] = sum(x.cy for x in r["words"]) / len(r["words"])
        else:
            rows.append({"cy": w.cy, "words": [w]})
    for r in rows:
        r["words"].sort(key=lambda w: w.x)
    return rows


def _match_header(row_words):
    """Greedy longest match of 1-3 consecutive words against the alias table."""
    found = []
    i = 0
    n = len(row_words)
    while i < n:
        hit = None
        for span in (3, 2, 1):
            if i + span > n:
                continue
            ws = row_words[i:i + span]
            # words in a multi-word header must be close together
            if span > 1 and any(ws[k + 1].x - (ws[k].x + ws[k].w) > ws[k].h * 1.6 for k in range(span - 1)):
                continue
            txt = _norm(" ".join(w.text for w in ws))
            canon = _LOOKUP.get(txt) or _LOOKUP.get(txt.replace(" ", ""))
            if canon:
                hit = (canon, ws, span)
                break
        if hit:
            canon, ws, span = hit
            x1, x2 = ws[0].x, ws[-1].x + ws[-1].w
            found.append((canon, (x1 + x2) / 2, x1, x2))
            i += span
        else:
            i += 1
    return found


def find_header(rows):
    best = None
    for idx, r in enumerate(rows):
        cols = _match_header(r["words"])
        names = {c[0] for c in cols}
        if len(names) >= 3 and names & {"bid", "ask", "last", "strike"}:
            if best is None or len(cols) > len(best[1]):
                best = (idx, cols)
    return best


def build_columns(header_cols):
    names = [c[0] for c in header_cols]
    straddle = "strike" in names and any(names.count(n) > 1 for n in ("bid", "ask", "last", "volume"))
    strike_x = next((c[1] for c in header_cols if c[0] == "strike"), None)
    cols = []
    for canon, cx, x1, x2 in header_cols:
        if straddle and canon != "strike":
            side = "call" if cx < strike_x else "put"
        else:
            side = "any"
        cols.append(Column(canon, side, cx, x1, x2))
    cols.sort(key=lambda c: c.cx)
    return cols, straddle


NOT_TICKERS = {"VOL", "IV", "HV", "OI", "OPEN", "HIGH", "LOW", "CHG", "TAV", "BID", "ASK", "LAST"}


def find_underlying(rows, strikes=()):
    """Stock price from a banner row like 'SPY: 721.14 -6.94 -0.95%' (Webull shows this at the ATM line)."""
    lo = min(strikes) * 0.8 if strikes else 1
    hi = max(strikes) * 1.2 if strikes else 1e6
    for r in rows:
        ws = r["words"]
        for i, w in enumerate(ws):
            t = w.text.strip()
            m = re.fullmatch(r"([A-Z]{1,5}):([\d,.]*)", t)
            if not m or m.group(1) in NOT_TICKERS:
                continue
            raw = m.group(2) or (ws[i + 1].text.strip() if i + 1 < len(ws) else "")
            mm = re.match(r"[\d,]+(?:\.\d+)?", raw)  # OCR may glue on the change: "721.14-6.94"
            if not mm or raw[mm.end():mm.end() + 1] in ("K", "k", "M", "m", "B", "%"):
                continue  # e.g. "VOL: 13.03M" or "IV: 22.47%"
            v = parse_number(mm.group())
            if v and lo <= v <= hi:
                return m.group(1), v
    return None, None


def parse_chain(words, side_hint="any", layout=None):
    """Return (contracts, info). side_hint is used for single-sided chains ('call'/'put'/'any').

    layout is info["layout"] from an earlier full read. Pass it to parse a few rows on their own,
    without the header row in the picture.
    """
    rows = group_rows(words)
    if layout:
        hidx, (cols, straddle) = -1, layout
    else:
        hdr = find_header(rows)
        if not hdr:
            return [], {"ok": False, "msg": "No options-chain header found (need e.g. Strike/Bid/Ask/Volume)."}
        hidx, header_cols = hdr
        cols, straddle = build_columns(header_cols)
    has_strike = any(c.name == "strike" for c in cols)
    # single-sided chain (e.g. Webull "Puts" view): read Calls/Puts from the screen if visible
    if not straddle and side_hint == "any":
        texts = {re.sub(r"[^a-z]", "", w.text.lower()) for w in words}
        if "puts" in texts and "calls" not in texts:
            side_hint = "put"
        elif "calls" in texts and "puts" not in texts:
            side_hint = "call"
    contracts = []
    pct_votes = {}
    for ri, r in enumerate(rows[hidx + 1:]):
        per_side = {}
        for w in r["words"]:
            # nearest column by horizontal distance (to its center or edges)
            def dist(c):
                if c.left - 4 <= w.cx <= c.right + 4:
                    return 0
                return min(abs(w.cx - c.cx), abs(w.x - c.left), abs(w.x + w.w - c.right))
            c = min(cols, key=dist)
            if dist(c) > max(60, w.h * 6):
                continue
            sides = ["call", "put"] if (straddle and c.side == "any") else [c.side]
            for sd in sides:
                slot = per_side.setdefault(sd, {"vals": {}, "words": []})
                slot["vals"].setdefault(c.name, []).append(w.text)
                slot["words"].append(w)
        if not per_side:
            continue
        # strike is shared across both sides in a straddle chain
        shared_strike = None
        if straddle:
            for sd in per_side.values():
                if "strike" in sd["vals"]:
                    shared_strike = sd["vals"]["strike"]
        for sd, slot in per_side.items():
            vals = {}
            no_decimal = set()
            for k, texts in slot["vals"].items():
                joined = "".join(texts)
                if k == "change":  # decided per column after all rows are read (see below)
                    pct_votes.setdefault(sd, [0, 0])
                    pct_votes[sd][0] += "%" in joined
                    pct_votes[sd][1] += 1
                v = parse_number(joined)  # OCR sometimes splits "15.20" into "1" "5.20"
                if v is not None:
                    vals[k] = v
                    if k in ("bid", "ask", "last") and v and not re.search(r"[.,]\d", joined):
                        no_decimal.add(k)
            # reject rows whose prices are inconsistent (usually a misread digit). Last is not checked:
            # on a thinly traded contract it can be hours old and far from the current bid/ask.
            b, a = vals.get("bid"), vals.get("ask")
            # A slightly crossed quote (bid 0.90, ask 0.89) is normal: the two sides update separately.
            if b is not None and a is not None and a < b * 0.8 - 0.05:
                continue
            if straddle and shared_strike and "strike" not in vals:
                v = parse_number(" ".join(shared_strike))
                if v is not None:
                    vals["strike"] = v
            numeric = [k for k in vals if k != "strike"]
            if has_strike and "strike" not in vals:
                continue  # banner rows like "SPY: 721.14 -6.94" or expiry headers
            if len(numeric) < 2:
                continue  # not a real data row (sub-header, expiry banner, etc.)
            ws = slot["words"]
            bbox = (min(w.x for w in ws), min(w.y for w in ws),
                    max(w.x + w.w for w in ws), max(w.y + w.h for w in ws))
            side = sd if sd != "any" else side_hint
            ct = Contract(side, vals, bbox, row_index=ri)
            ct._sd = sd
            ct.no_decimal = no_decimal  # prices read without a decimal point: "1.02" misread as "102"
            contracts.append(ct)
    # a "Chg" column whose cells are mostly "x.x%" is really % change (OCR often drops the % sign)
    for sd, (hits, total) in pct_votes.items():
        if total and hits / total >= 0.5:
            for ct in contracts:
                if ct._sd == sd and "change" in ct.values:
                    ct.values["pct_change"] = ct.values.pop("change")
    # widen boxes so each contract highlight spans its full side of the table
    if contracts:
        for side in {c.side for c in contracts}:
            group = [c for c in contracts if c.side == side]
            x1 = min(c.bbox[0] for c in group)
            x2 = max(c.bbox[2] for c in group)
            for c in group:
                c.bbox = (x1, c.bbox[1], x2, c.bbox[3])
    und_sym, und_px = find_underlying(rows, [c.get("strike") for c in contracts if c.get("strike")])
    names = {c.name for c in cols}
    wanted ={"volume": "Volume", "oi": "Open Int", "delta": "Delta"}
    missing = [label for k, label in wanted.items() if k not in names]
    if not names & {"pct_change", "change"}:
        missing.insert(0, "% Change")
    if not names & {"last"}:
        missing.append("Last")
    return contracts, {"ok": True, "straddle": straddle, "columns": [f"{c.side}:{c.name}" for c in cols],
                       "strike_cx": next((c.cx for c in cols if c.name == "strike"), None),
                       "side": side_hint, "missing": missing, "layout": (cols, straddle), "underlying": und_px, "symbol": und_sym,
                       "msg": f"{len(contracts)} contracts read"}
