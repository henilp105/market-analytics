# Market Lab: an NSE market dashboard you run on your own computer

A free, open-source dashboard for the Indian stock market. It runs on **your** computer, fetches **public**
data, and does every calculation locally. Nobody sends you tips:
you look at the market and decide for yourself.

> **Educational software, not investment advice.** The authors are not SEBI-registered investment advisers or
> research analysts. Patterns, backtests and research notes are produced by fixed rules from public data and may be
> wrong or delayed. Backtests are not promises: past results do not predict future returns. You are responsible for
> every trade you take.

![Smart Money: every F&O stock's move since the open, the strongest and weakest stocks, sectors and live tiles](docs/smart-money.jpg)

<table><tr>
<td width="50%"><img src="docs/swing-chart.png" alt="Daily chart with the swing rules' past signals, stop and target boxes, and the current setup"><br><sub><b>Charts:</b> past signals of the swing rules with stop/target boxes, and where today's setup stands</sub></td>
<td width="50%"><img src="docs/research-note.png" alt="Plain-language company note: business, results, valuation"><br><sub><b>Research note:</b> what the company does in plain words, quarterly results and valuation from NSE filings</sub></td>
</tr></table>

![Sector Map: which sectors are beating Nifty today](docs/sector-map.jpg)

⭐ **If this helps you, please star the repo.** It helps other traders find it.

## Quick start (no coding needed)

**You do not need Claude or any AI subscription.** No paid account of any kind. This is ordinary free software that runs on your own computer.

**What you need**
- Any Windows, Mac or Linux computer with an internet connection
- **Python** (free) from [python.org/downloads](https://www.python.org/downloads/)
  - On Windows, tick **"Add python.exe to PATH"** at the bottom of the installer
- About **1 GB** of free disk space, and **10-20 minutes** for the first setup

**Windows**
1. Click the green **Code** button at the top of this page, then **Download ZIP**
2. Right-click the ZIP file and choose **Extract All**
3. Open the **extracted** folder (not the ZIP itself) and double-click **`install.bat`**. The first run takes 10-20 minutes; keep the window open
   - If a blue **"Windows protected your PC"** box appears, click **More info**, then **Run anyway**. It shows for any script downloaded from the internet
   - If it says Python was not found, install Python from python.org with **"Add python.exe to PATH"** ticked, then run `install.bat` again
4. When it finishes, double-click **`run.bat`**. The dashboard opens in your browser at **http://localhost:8810**

**Mac**
1. Click **Code**, then **Download ZIP**, then double-click the ZIP to unpack it
2. Open **Terminal** (press Cmd+Space, type "Terminal") and run:
   ```bash
   cd ~/Downloads/market-lab-main
   bash install.sh
   ```
3. After that, start it any time with:
   ```bash
   cd ~/Downloads/market-lab-main && bash run.sh
   ```

The dashboard keeps running while the window (or Terminal) stays open, and prices update on their own.
To refresh the history and re-run the backtest, run `install.bat` (Windows) or `bash install.sh` (Mac) again.

## Prices from NSE's official MCP

No broker account, API key, or login. The dashboard talks to two free NSE servers:

| | Bhavcopy | CM Market Live |
|---|---|---|
| Address | `https://mcp.nseindia.in/bhavcopy/cm/mcp` | `https://mcp.nseindia.in/cmmkt/mcp` |
| What it is | About five years of end-of-day history and analytics for NSE stocks and indices | Cash-market snapshots during the session |
| How fresh | After the close | Every 1–3 minutes, 09:15–15:30 IST, Monday to Friday |

The bar at the top shows **NSE Official MCP • CM Live (1–3m)** while the market is open and **NSE Official MCP • Bhavcopy EOD** after the close, on weekends, and on holidays.

Daily prices from bhavcopy are raw. Before any indicator or swing level is calculated, splits and bonuses are adjusted (prices before the ex-date are scaled by NSE's adjustment factor, and volume is divided by that factor). The cash-market feed is a snapshot — open, high, low, last, previous close, and volume — not a tick stream. While the app is running it records those snapshots into today's minute path.

Intraday history (1-minute, 5-minute, 1-hour charts and Smart Money replay) still uses the bars already saved on this computer. NSE's cash-market MCP does not publish that history.

## What's inside
- **Smart Money:** every F&O stock's move since the open, the waterfall of strongest and weakest stocks, sector chips,
  live tiles, and smart-money structure (break of structure, order blocks, fair-value gaps, liquidity sweeps).
- **Smart Money Replay:** pick any saved day and replay the tape minute by minute (Play, speed 1-8x, time slider).
  The 5-minute history grows every evening while the dashboard runs.
- **Sector Map:** which sectors are beating Nifty today, this week and this month; drill into a sector and its stocks.
- **Charts:** 1-minute to daily candles with the smart-money layers. Stock charts open on the daily view and show
  the swing rules' past signals with their stop and target boxes (you can switch this layer off).
- **Research note under every stock chart:** what the company does in plain words, results for the last quarters
  (from NSE filings), valuation against its sector, peers, which parts of the economy move it, and a strengths /
  weaknesses list built from the numbers.
- **Swing Lab:** a backtest of 23 swing strategies on 5 years of daily data **that you run yourself**, a radar of
  stocks whose pattern is forming, and what kind of stocks the rules worked best in, on your data.

## Install (once)
You need **Python 3.10 or newer** ([python.org/downloads](https://www.python.org/downloads/); on Windows tick
"Add Python to PATH").

**Mac / Linux**
```bash
git clone https://github.com/heysanjeevv/market-lab.git   # or: Code > Download ZIP
cd market-lab
bash install.sh
```

**Windows:** download the repository as ZIP (green *Code* button, *Download ZIP*), unzip it, and double-click
`install.bat`.

The installer creates a private Python environment inside the folder, installs four libraries (numpy, pandas,
tzdata, requests), downloads about 5 years of daily prices for ~520 NSE stocks and indices from NSE bhavcopy, and runs the
backtest. It takes 10-20 minutes the first time.

## Run
- Mac / Linux: `bash run.sh`
- Windows: double-click `run.bat`

Then open **http://localhost:8810** (it opens by itself). Keep the window running while you use it.
Refresh the data and backtest any time with `.venv/bin/python -m lab.setup` (Windows: `.venv\Scripts\python -m lab.setup`).

## Data sources
NSE's official MCP servers (daily bhavcopy history and live cash-market snapshots), NSE's public website (index members and company filings), Yahoo Finance (intraday chart history), Google News RSS
(headlines) and Wikipedia (company summaries), each fetched from your own computer for your own use. Check each source's terms before using the data for anything else.

## Updating from an older version
Download the new ZIP, extract it, copy your old `data` folder into the new folder (keeps your history and backtest),
then run `install.bat` (Windows) or `bash install.sh` (Mac) once. Broker API keys from older versions are ignored.

## License
MIT. See [LICENSE](LICENSE).
