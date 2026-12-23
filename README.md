# Options Sizer

**Click a contract on your options chain, and Options Sizer tells you how many contracts to buy and what your stop loss and take profit are worth in dollars. It updates within a fraction of a second as the contract's price moves.**

It reads your screen with the text recognition built into Windows. It doesn't log into your broker, connect to any account or place orders. It only looks at what's visible on screen.

---

## Download

1. Go to the **Releases** section on the right side of this GitHub page and open the latest release.
2. Download **OptionsSizer.exe**.
3. Put it in its own folder, for example `Desktop\Options Sizer`. Your settings are saved next to it.
4. Double-click it to run. There's nothing to install.

**"Windows protected your PC" message:** the app isn't code-signed, so Windows SmartScreen warns about it the first time. Click **More info → Run anyway**.

**Requirements:** Windows 10 or 11 with an OCR language pack, which English Windows already has.

---

## Quick start

1. Open **OptionsSizer.exe** (or the **Options Sizer (App)** shortcut on your Desktop).
2. Open your options chain in Webull.
3. Click **1. Select chain area** and drag a box around the chain:
   - Start the box **just below the dark strip** above the chain. The result line appears in that strip.
   - Include the **header row** (Strike, Bid, Ask...).
4. It starts by itself. Next time, just click **2. Start**; your chain area is remembered.
5. **Click any contract row in the chain.** That's it.

The app follows the blue outline Webull draws around the row you pick, so it works even when Webull runs as administrator (Windows hides clicks from other apps then). In brokers without an outline it uses your clicks.

To switch contracts, click a different row. To stop tracking, click **Clear selection**.

---

## What you'll see

A **white box** around the contract you clicked, and one line above the chain:

**`15 contracts   SL -$225   TP +$375   600P @ $1.00`**

| Part | Colour | Meaning |
|---|---|---|
| `15 contracts` | white | How many contracts your Sizing $ buys at the current ask |
| `SL -$225` | red | What you lose if your stop loss is hit |
| `TP +$375` | green | What you make if your take profit is hit |
| `600P @ $1.00` | grey | The contract you're tracking and its current ask |

The panel shows the same numbers, plus what you'd spend and the exact **stop price** and **target price**.

The price is checked **about 5 times a second**. The app follows the contract by its **strike and Calls/Puts**, so it keeps tracking the same one even if the chain scrolls. If it can't find the contract for a few seconds (for example it scrolled off screen), the box disappears and the line turns grey and says "not visible". Scroll back and it picks up again.

A price that can't be read clearly (for example a missing decimal point) is never used: the last good price stays up until the next clear read.

The box and text don't block your clicks and don't appear in screenshots.

---

## Settings

| Setting | Example | Meaning |
|---|---|---|
| **Sizing $** | 1500 | Total dollars you put into each trade |
| **Stop loss %** | 15 | You exit if the contract falls this % from your entry |
| **Take profit %** | 25 | You exit if the contract rises this % from your entry |
| **Rounding** | Down / Up | How to turn your Sizing $ into whole contracts (see below) |

Changes apply as you type. A number that isn't valid turns red and the last good one is used. Settings are saved in `settings.json` next to the app and remembered when you reopen it. Closing the app with the X also saves. Until you've used it that day, it reminds you to check your sizing.

---

## The math

Market orders fill at the **ask**, so the ask is your entry price.

- **Cost of 1 contract** = ask × 100
- **Contracts** = Sizing $ ÷ cost of 1 contract, rounded **down** or **up**
- **SL $** = what you spend × Stop loss %
- **TP $** = what you spend × Take profit %

### Round down vs. round up ($1,500 sizing, 15% SL, 25% TP)

| Ask | Round **down** | Round **up** |
|---|---|---|
| $1.00 | 15 contracts · $1,500 · SL -$225 · TP +$375 | 15 contracts · $1,500 · SL -$225 · TP +$375 |
| $1.01 | 14 contracts · $1,414 · SL -$212 · TP +$354 | 15 contracts · $1,515 · SL -$227 · TP +$379 |
| $0.99 | 15 contracts · $1,485 · SL -$223 · TP +$371 | 16 contracts · $1,584 · SL -$238 · TP +$396 |
| $16.00 | **0** (one contract costs more than $1,500) | 1 contract · $1,600 · SL -$240 · TP +$400 |

- **Down** never spends more than your Sizing $.
- **Up** always buys enough to reach your Sizing $, so it can go a little over.

---

## Tips

- **Keep the chain visible.** The app can only read what's on screen, so don't let the panel or other windows cover it.
- **Clicking the Strike cell** of a calls | Strike | puts chain may pick either side. Click on the call or put side of the row instead.
- **After hours** prices don't move, so the numbers stay the same. That's expected.
- **Only clicks inside the chain area** are used. Clicks anywhere else are ignored, and the app never blocks or changes your clicks.

## "Windows protected your PC"

The app isn't code-signed, so Windows SmartScreen may warn the first time. Click **More info → Run anyway**.

---

## Important

This is a calculator. It isn't financial advice. Fills, slippage and fast markets can make real results differ from the SL/TP numbers shown. Always confirm the contract and price in your broker before you buy.

---

## Files

| File | What it is |
|---|---|
| `OptionsSizer.exe` | The app. Double-click to run; no install needed |
| `settings.json` | Your saved settings and chain area (created automatically) |
| `README.md` | This guide |
| `sizer.py`, `tracker.py`, `chain_parser.py`, `ocr_engine.py` | The source code the .exe was built from |
| `test_tracker.py` | For developers: tests, run with `.venv\Scripts\python -m unittest` |
| `run.bat`, `demo_chain.py` | For developers: `run.bat demo` runs the source version with a fake moving chain for practice (needs Python) |
| `build.bat`, `requirements.txt` | For developers: rebuilds `OptionsSizer.exe` (needs Python 3.10+) |
| `app_icon.ico` | The app icon |
