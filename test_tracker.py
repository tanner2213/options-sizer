"""Runs the tracker on drawn chains with the real Windows OCR.  .venv\\Scripts\\python -m unittest"""
import time
import unittest

from PIL import Image, ImageDraw, ImageFont

from ocr_engine import ScreenOCR
from tracker import Tracker

W, H, ROW, TOP = 963, 1728, 40, 90
XS = (60, 230, 400, 570, 740)
FONT = ImageFont.truetype("segoeui.ttf", 20)
REGION = (300, 100, W, H)


def chain(label="Puts", scroll=0, header=True, asks=None, lasts=None, raw=None, outline=None):
    """Strikes 560, 561... Ask of strike k is (k - 550) / 10 unless given."""
    im = Image.new("RGB", (W, H), (18, 20, 24))
    d = ImageDraw.Draw(im)
    d.text((60, 8), label, font=FONT, fill="white")
    if header:
        for x, t in zip(XS, ("Strike", "Bid", "Ask", "Last", "Volume")):
            d.text((x, 48), t, font=FONT, fill=(170, 170, 170), anchor="ma")
    for i in range((H - TOP) // ROW):
        k = 560 + i + scroll
        ask = (asks or {}).get(k, (k - 550) / 10)
        last = (lasts or {}).get(k, ask - 0.01)
        cells = (f"{k}", f"{ask - 0.02:.2f}", (raw or {}).get(k, f"{ask:.2f}"), f"{last:.2f}", "1234")
        for x, t in zip(XS, cells):
            d.text((x, TOP + i * ROW), t, font=FONT, fill="white", anchor="ma")
    if outline:
        y = TOP + (outline - 560 - scroll) * ROW + 14
        d.rectangle((20, y - 20, W - 10, y + 20), outline=(4, 157, 250))
    return im


def at(k, scroll=0):
    return REGION[0] + 400, REGION[1] + TOP + (k - 560 - scroll) * ROW + 14


class FakeScreen(ScreenOCR):
    reads = 0

    def grab(self, box):
        l, t, w, h = box
        x, y = l - REGION[0], t - REGION[1]
        return self.screen.crop((x, y, x + w, y + h))

    def ocr_image(self, *a, **k):
        self.reads += 1
        return super().ocr_image(*a, **k)


class TrackerTest(unittest.TestCase):
    def setUp(self):
        self.now = 0.0
        self.ocr = FakeScreen()
        self.t = Tracker(self.ocr, clock=lambda: self.now)

    def step(self, screen=None, click=None, n=1):
        if screen:
            self.ocr.screen = screen
        for _ in range(n):
            self.now += 0.2
            r = self.t.step(REGION, click)
            click = None
        return r

    def select(self, k=575, **kw):
        self.step(chain(**kw))
        r = self.step(click=at(k))
        self.assertIsNotNone(r["sel"], r)
        return r["sel"]

    def test_click_picks_the_row_and_is_quick(self):
        self.step(chain())
        t0 = time.perf_counter()
        sel = self.step(click=at(575))["sel"]
        ms = (time.perf_counter() - t0) * 1000
        self.assertEqual((sel["label"], sel["price"]), ("575P", 2.5))
        self.assertLess(ms, 150)
        print(f"\nclick to result: {ms:.0f} ms")

    def test_every_row_can_be_clicked(self):
        self.step(chain())
        for k in range(560, 600):
            sel = self.step(click=at(k))["sel"]
            self.assertEqual((sel["label"], sel["price"]), (f"{k}P", round((k - 550) / 10, 2)))

    def test_whole_height_of_the_row_can_be_clicked(self):
        self.step(chain())
        for off in (-18, -10, 10, 18):
            x, y = at(575)
            self.assertEqual(self.step(click=(x, y + off))["sel"]["label"], "575P", off)

    def test_crossed_quote_can_be_clicked_and_followed(self):
        sel = self.select(raw={575: "2.46"})  # bid is 2.48
        self.assertEqual((sel["label"], sel["price"]), ("575P", 2.46))

    def test_click_right_after_switching_to_calls(self):
        self.select()
        self.assertEqual(self.step(chain(label="Calls"), click=at(580))["sel"]["label"], "580C")

    def test_header_click_keeps_the_contract(self):
        self.select()
        self.assertEqual(self.step(click=(REGION[0] + 400, REGION[1] + 15))["sel"]["label"], "575P")

    def test_unreadable_row_does_not_leave_the_old_contract_up(self):
        self.select()
        r = self.step(chain(raw={580: ""}), click=at(580))
        self.assertIsNone(r["sel"])
        self.assertTrue(r["note"])

    def test_outline_selects_without_any_click(self):
        self.step(chain())
        self.assertEqual(self.step(chain(outline=575))["sel"]["label"], "575P")
        self.assertEqual(self.step(chain(outline=582))["sel"]["label"], "582P")
        self.assertEqual(self.step(chain(outline=582, scroll=5))["sel"]["label"], "582P")
        self.assertEqual(self.step(chain(outline=590, scroll=5))["sel"]["label"], "590P")

    def test_outline_already_there_at_start(self):
        self.assertEqual(self.step(chain(outline=575))["sel"]["label"], "575P")

    def test_cleared_contract_stays_away_until_another_is_picked(self):
        self.step(chain(outline=575))
        self.t.clear()
        self.assertIsNone(self.step(n=3)["sel"])
        self.assertIsNone(self.step(chain(outline=575, scroll=4), n=3)["sel"])
        self.assertEqual(self.step(chain(outline=580))["sel"]["label"], "580P")
        self.assertEqual(self.step(chain(outline=575))["sel"]["label"], "575P")

    def test_price_moves(self):
        self.select()
        self.assertEqual(self.step(chain(asks={575: 2.61}))["sel"]["price"], 2.61)

    def test_big_real_move_is_followed(self):
        self.select()
        self.assertEqual(self.step(chain(asks={575: 4.8}), n=3)["sel"]["price"], 4.8)

    def test_missing_decimal_point_is_never_used(self):
        self.select()
        self.assertEqual(self.step(chain(raw={575: "250"}), n=3)["sel"]["price"], 2.5)

    def test_missing_ask_does_not_fall_back_to_last(self):
        self.select()
        r = self.step(chain(raw={575: ""}, lasts={575: 1.8}), n=8)["sel"]
        self.assertEqual(r["price"], 2.5)
        self.assertTrue(r["stale"])

    def test_old_last_price_can_be_clicked(self):
        self.assertEqual(self.select(lasts={575: 9.9})["price"], 2.5)

    def test_scroll_is_followed_at_once(self):
        before = self.select()["bbox"][1]
        sel = self.step(chain(scroll=5))["sel"]
        self.assertEqual(sel["price"], 2.5)
        self.assertAlmostEqual(sel["bbox"][1], before - 5 * ROW, delta=4)

    def test_scrolled_away_and_back(self):
        self.select()
        sel = self.step(chain(scroll=30), n=8)["sel"]
        self.assertTrue(sel["stale"])
        self.assertIsNone(sel["bbox"])
        sel = self.step(chain(), n=3)["sel"]
        self.assertFalse(sel["stale"])
        self.assertIsNotNone(sel["bbox"])

    def test_click_after_scroll(self):
        self.step(chain())
        self.assertEqual(self.step(chain(scroll=30), click=at(615, 30))["sel"]["label"], "615P")

    def test_one_missed_header_changes_nothing(self):
        self.select()
        self.now += 5
        r = self.step(chain(header=False))
        self.assertTrue(r["chain_ok"])
        self.assertFalse(r["sel"]["stale"])

    def test_unreadable_label_keeps_the_contract(self):
        self.select()
        self.now += 5
        sel = self.step(chain(label=""), n=6)["sel"]
        self.assertEqual((sel["label"], sel["stale"]), ("575P", False))

    def test_switch_to_calls_is_not_shown_as_the_put(self):
        self.select()
        sel = self.step(chain(label="Calls", asks={575: 7.7}), n=8)["sel"]
        self.assertEqual((sel["price"], sel["stale"]), (2.5, True))

    def test_switch_with_almost_the_same_price_is_noticed(self):
        self.select()
        sel = self.step(chain(label="Calls", asks={575: 2.52}), n=9)["sel"]
        self.assertIsNone(sel["bbox"])
        self.assertEqual(sel["label"], "575P")
        self.assertTrue(self.step(n=4)["sel"]["stale"])

    def test_nothing_is_read_while_nothing_changes(self):
        self.select()
        self.step()
        before = self.ocr.reads
        self.step(n=40)
        self.assertEqual(self.ocr.reads, before)

    def test_click_off_the_rows(self):
        r = self.step(chain(), click=(REGION[0] + 400, REGION[1] + 15))
        self.assertIsNone(r["sel"])
        self.assertTrue(self.step()["note"])


if __name__ == "__main__":
    unittest.main()
