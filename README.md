# Swing Desk v5 (Phases 1-5)

## Upgrade from v3 (keeps your account, keys and data)
1. Unzip the v4 package. In your GitHub repo click "Add file > Upload files", drag in ALL files and the `templates` folder, and Commit (this replaces the old versions). Render redeploys on its own; new database tables are created automatically.
2. Open Settings and save your Gemini key (and Groq key). Model names are optional.
3. Dashboard: connect Upstox (and Zerodha), then use Scanner > Start Nifty 500 scan.

## New pages
Scanner, Watchlist, ETFs, Holdings (click a symbol for AI research), Stats (target-hit statistics, linked from Scanner/ETFs), Journal, Alerts.
Optional: set `CRON_KEY` (16+ random characters) in Render and have a free cron service open `https://YOUR-SITE/cron/alerts?key=CRON_KEY` to check alerts without you opening the page.
Fresh install? Follow the v3 steps: new private GitHub repo, Neon database, Render Blueprint with `DATABASE_URL`.

## v4.1 changes
Dark dashboard layout; Gemini model is now auto-detected (no more "model not available" errors); 💡 score explanations; Retracement scan; many more ETFs with scores and targets; plain-English target odds. Upload all files to your GitHub repo and commit, as in the upgrade steps above.

## v5 (single package)
Pages: Dashboard, Holdings, Nifty 500 scanner, Stock screener, Retracement, ETF scanner, ETF planner, Stock planner, Research, Settings.
Removed: Journal, Watchlist, Alerts.
Update: replace ALL files (including the templates folder), keep your venv and data folders, restart with `python app.py`, then run: Scanner > Start Nifty 500 scan (it also reads news), Stock screener > Run full stock screen, ETFs > Scan all ETFs.
News comes from Google News headlines (free, no key). Keyword-based sentiment is a rough guide: hover a news chip to read the headline.

## v6
Added: Breakout retest view (1-year-high breakout, pullback holding old resistance, tightening near the base high). Fixed: Zerodha cash now reads live balance; Upstox margin shown separately (it includes pledged shares); Zerodha MTF quantities come from each holding's `mtf` field.

## v8
Added: Positions & today's trades tab, profit column and clickable KPI cards on Holdings, Stock lookup and comparison (up to 4 stocks, with 3/6/12-month weekly breakout-retest check), stock planner now sizes by live price and takes a stock count, ETF planner sizes by live price.

## v12
- Fixed: a stock whose WEEKLY chart is still in a downtrend (no confirmed 4+ week base/retest above an old resistance) can no longer be rated "Strong candidate" in the Stock screener or Stock lookup — its score is capped and a "weekly chart caution" note is shown. This was the root cause of the KFINTECH false-positive.
- Fixed: a background-thread bug in Stock lookup that could silently break under load (threads now get a proper app/database context).
- AI research: now explicitly asks for how the stock compares to its own industry/peers (using our own Nifty 500 scan as context) and the sector's recent outlook; added a free-text question box so you can ask it anything about the stock.
- Retracement scan: added "held the support for at least N weeks" filter (4/6/8/10) and a weekly Donchian-vs-Bollinger filter. Note: Donchian-above-Bollinger is a volatility-contraction signal, not a standalone bullish signal by itself — read it together with the trend-quality label.
- Nifty 500 scanner: added a stock name/symbol search box; KPI cards are now clickable and filter the table.
- ETF scanner: KPI cards are now clickable and filter the table.
- Login removed: the app now opens straight to the dashboard as a single local user (no sign-in). Your data stays in the local database; this is only safe because the app runs on your own machine.
- Stock lookup is now a single unified view per stock: Nifty 500 rank, retracement-scan status, industry rank, weekly trend, and news sentiment all appear together with the final score.

## v14
Fixed: "AttributeError: 'NoneType' object has no attribute 'id'" on Research and other pages — this happened when the app was started with a leftover/old session cookie pointing to a user that doesn't exist in the current database (e.g. after copying files between folders). The app now self-heals in that case instead of crashing.
Renamed "Stock lookup" to "360° Stock View" (same page, at /lookup) — this is the unified view with the final score, Nifty 500 rank, retracement status, industry rank, weekly trend and news all together.
Reminder: the full left sidebar (Dashboard, Holdings, Scanner, 360° Stock View, Screener, Retracement, Breakout retest, ETFs, planners, Settings) is already on every page — no need to use the browser's back button; use the sidebar links.

## v16
- Acceleration meter (home page): 1-100 score for how much Nifty currently supports buying equities. Components: Nifty technicals (35%), Nifty 50 company fundamentals (25%, loaded with "Load Nifty 50 fundamentals"), sentiment from headlines, India VIX and breadth (25%), and a key-level check (15%) for the 26,000 level.
- Key level rule: "decisive" = three straight closes above the level. Rejections and closes just below cap the meter at 60 and show a plain-English situation line.
- The key level can be changed by saving a setting named nifty_key_level.
- Regression tested under Python 3.9 with mock data; the live Nifty and VIX feeds were not tested from here.

## v17
- Event gate: no new entries 0-3 days before results or ex-dividend, warnings within 10 days, and regulatory headlines (SEBI, USFDA, OAI, raid, fraud, probe...) block the stock in the Screener, Planner and 360° View.
- Gap-risk: the 95th-percentile overnight drop over the last year widens the stop when it would be hit by a normal gap, and the stock planner caps units so a gap-to-stop loss stays within the style's risk %.
- Headlines board (/news): scrolling ticker, green = good, red = bad, yellow = neutral, ranked by sentiment strength, searchable, covering holdings, shortlist, gold, silver, market and ETFs.
- News impact study (/news/study): logs headlines and measures the 5-session move after each, grouped by category. Reliable only after weeks of data (30+ per category).
- Global cue monitor (/cues): S&P 500, Nasdaq, Brent, USD/INR, gold, silver, India VIX; alert when 3+ are negative together. FII/DII: enter the net figure in Settings as fii_net_cr (automatic flow data not confirmed).
- Signal ledger and calibration: already present (/ledger), by score band, market mode and source.
- Colourful theme with coloured KPI cards and tiles.

## v18
- Nifty outlook: the shaded band is now zero-drift (it no longer just extends the last year's rally) and the page reports a band check on Nifty's own history: how often the actual 4-week-later level landed inside the 80% band. Its published number is the band's honesty, not a price target.
- Hedge helper (/hedge): per holding beta vs Nifty and the Nifty lots that offset it; scenarios from -10% to +10% showing unhedged, protective put and collar results; max loss and max profit. Lot size and premiums are inputs.
- Global progress bar at the top of every page (shows scan progress as a percentage) and a Refresh button at top right.

## v19
1. Outlook & regime: one page (/outlook) with the regime section and the Nifty outlook section, both showing all their previous content. The old /market and /nifty URLs still work.
2. Scanner probabilities: each stock shows how often its high reached +5% within 10 sessions and +10% within 20 sessions over its own history (a base rate, not conditioned on a setup). Run the Nifty 500 scan once to fill them.
3. Screener moved into the scanner: Nifty 500 scanner has a tab for the full Stock screener (/scanner?view=screen).
4. Recommendations: each candidate records its sources (Nifty 500 top, Screener 40, Retracement, Breakout retest, Long-term resistance retest). Tabs for each source, a "Best of the best" tab (3+ sources), and the top 2 ETFs. The long-term resistance retest checks a weekly close above a 1-5 year resistance in the last 12 weeks, now holding or retesting it (3% below to 8% above).
5. Home desk: KPI cards for Nifty, market mode, stocks ranked, strong candidates, breakouts ready, recommendations, portfolio value and returns (data from /api/desk). Walkthrough page at /walkthrough.
Also v18 items: zero-drift Nifty bands with a coverage check, per-scrip hedge helper, progress bar and refresh button.

## v20
- Run all scanners: a dashboard button runs every scanner in order and shows a percentage for each section plus a total.
- Walkthrough page removed.
- RSI weight reduced: 45-62 gives +1.0 (was +1.5 at 50-70), 62-70 gives +0.25, above 70 gives -1.0 (was -0.5).
- Breakout and retracement picks must show higher highs and higher lows (uptrend structure); lower highs and lower lows are rejected.
- Recommendation cards: if the price is already above the buy zone, the card says "Buy zone (missed)" and warns not to chase.
- ETF scanner: extended ETFs (more than 5% above the 20-day average, or up more than 15% in a month) lose 10 points and are flagged; each ETF shows a buy-near zone (20-day average plus or minus 0.5 ATR); no cap on the number of ETFs.
- Blast-out page: stocks whose last two weekly closes are above multi-year resistance, held on the way up. Add Nifty 1000 by saving the official CSV link as nifty1000_url in Settings.
- Ledger backup page: download the signal ledger as JSON and restore it later (duplicates are skipped).

## v21: login, Render hosting, paper trading and early warnings

### Deploy to Render (one time)
1. **GitHub:** create a private repository. Upload every file in this folder, including `templates`, `render.yaml` and `signals.py`.
2. **Neon:** create a project in region Ohio. Copy the connection string (it starts with `postgresql://`). Neon keeps the signal ledger, paper trades and settings, so they survive redeploys.
3. **Render:** New > Blueprint > choose the repository. Render reads `render.yaml`. Fill in:
   - `DATABASE_URL`: the Neon connection string.
   - `APP_EMAIL`: the email you will log in with.
   - `APP_PASSWORD`: a password of at least 10 characters. Keep it in your password manager.
   - `SECRET_KEY` is generated automatically; do not change it later, or saved keys become unreadable.
4. Deploy, then open the `.onrender.com` address and sign in. Your browser can save the login.
5. **Broker redirect URLs:** copy the Upstox and Zerodha redirect addresses shown in Settings, and register the public `https://...onrender.com/callback/...` addresses in each broker's developer console.
6. **API keys:** Settings > Import keys (or paste your keys file on the Import page). Keys are stored encrypted.

### What changed
- Login is required. The owner account comes from `APP_EMAIL` and `APP_PASSWORD`. Sessions stay signed in for 30 days.
- Import keys: a page that reads `name=value` lines from a text file or pasted text.
- **Paper trading** (page: Paper trading): a recommended stock whose price is inside its buy zone opens a simulated trade automatically. No real order is placed. Each trade tracks the stop-loss and both targets.
- **Early warnings:** each holding and each open paper trade is checked against the bearish list. Two checks show a pop-up (yellow); three or more show a red signal. The bullish list mirrors it. The list includes a double-top check.

### Limits to know before relying on it
- Upstox needs a fresh login each trading day. Until you log in, live prices and automatic paper trades stop.
- The free Render plan sleeps when idle. Paper trades and alerts run only while the app is awake, so the first visit each day can be slow. A scheduled job (Render cron) is the next step for true automatic checks.
- The OI, PCR and NSE delivery-percentage signals are not included yet; they need data sources that are not confirmed.
- Nothing here has been tested against live Upstox data or a real Render deployment.
