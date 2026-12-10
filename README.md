# Warren scanner

> **Guiding line: this is a Warren Buffett computer.** Every rule asks Buffett's
> questions: is this a wonderful business, and is it on sale?

A free stock screen that checks the whole US market for Buffett-style businesses
and flags them when they get cheap or drop sharply. It runs by itself on GitHub,
costs $0, and writes its findings to **ALERTS.md**, which the Warren analyst reads.

It only reads public data. It never buys or sells anything, and its flags are
starting points for research, not recommendations.

## What each job does

**Job 1: quality grading** (every night about 10:15 PM New York time, after the watcher
stops; Sunday night's run also sends the weekly digest)
Downloads about 10 years of yearly numbers for every US public company from the
SEC (net income, revenue, operating cash flow, capital spending, shareholders'
equity, long-term debt, operating income, dividends, buybacks, diluted share count and
the market value on each 10-K's cover page). Because it runs every night, a company that
starts to qualify joins the list within a day. A company makes the **quality list** only
if it passes all of these (each number can be changed in `settings.toml`):

- At least 8 years of data, and lost money in no more than 1 year.
- Average return on equity above 15% over the last 5 years.
- Free cash flow (operating cash flow minus capital spending) negative in no more than 2 years.
- Long-term debt no more than 4 times the latest year's net income.
- Earnings growing: the latest 3-year average is above the earliest 3-year average.
- Latest yearly revenue of at least $100 million (skips shell companies).
- **Honest earnings:** over the 10 years, cash from operations is at least 80% of
  reported net income (profits that turn into cash, not just accounting entries).
- **Light spending:** over the 10 years, capital spending takes at most 70% of cash
  from operations, so most of what the business earns is left over.
- **Share count:** the diluted share count grows by no more than 2% a year on average
  (flat or shrinking from buybacks passes). SEC doesn't restate older years for later
  stock splits, so a one-year jump of more than 40% is treated as a split and skipped.

Two more of Buffett's tests are **signals**, shown with each stock but never a reason to
drop it, because Buffett weighs them with judgment:

- **The $1 test:** over the last 5 years, did each $1 of retained earnings (net income
  minus dividends and buybacks) add at least $1 of market value? Market value here is
  the "public float" from each 10-K's cover page (stock held by outside investors),
  the only market-value history in SEC's free data, so it's an approximation: it leaves
  out insiders' shares and moves with the market.
- **Steady margins:** a warning if the operating margin swings by more than 5 points
  from year to year or the latest 3 years average 25% below the earliest 3 (pricing
  power fading). Companies that don't report operating income use the net margin.

Missing data never fails a company on these five; it shows as "no data". Each stock's
results are in `buffett_checks` in `data/quality_list.json`, and any signal that came out
"worth a look" appears in its emails. The list also records how many companies the three
newer pass/fail tests kept off it (`newer_tests`).

For each company that passes, it gets the share count, industry and 52-week high
from Finnhub and estimates a conservative **intrinsic value per share**:

1. Owner earnings = average free cash flow of the last 3 years.
2. Grow it for 10 years at the company's own past growth rate, but never more than 8% (and never below 0%).
3. After that, 3% a year forever.
4. Discount everything back at 10% a year.
5. **Buy-below price** = intrinsic value x 0.70 (a 30% margin of safety).

**Banks, insurers and brokers** (by SEC industry code) get Buffett's rules for
financial companies instead, because deposits and insurance float make their cash flow
and "debt" look bad when they aren't. They must have: an average return on equity of at
least 12% over 5 years, with at least 8% in 8 of every 10 years; book value growing at
least 3% a year; owners' equity at least 8% of assets for a bank, 15% for an insurer and
5% for a broker; profits in at least 9 of 10 years; and growing earnings. Their
intrinsic value is more conservative, because their earnings are leveraged: the middle
of the last 3 years' net income (so a one-time gain doesn't count), growth capped at
5%, and a 12% return demanded. That puts the buy-below price at roughly 6.5 to 9 times
earnings. They also take the share-count test and the $1 test, but not the honest-earnings,
light-spending or margin tests, which don't fit their accounts. Their moat footprint uses
lower return-on-equity bars and leaves out free cash flow, capital spending and margins.
REITs still go to Warren to value.

It also reads each company's latest quarterly report (10-Q or 10-K) to show how this
year to date compares with a year earlier, with a warning if net income fell 25% or
more or revenue fell 10% or more. Results go to `data/quality_list.json`. Companies that failed just one test are
listed in `data/near_misses.json`, in case you want to look at them.

**Job 2: nightly whole-market check** (weeknights about 8:20 PM New York time, as soon as
Massive has the day's prices; backup runs at 8:37 PM and 1 AM do nothing if it already ran)
Downloads the closing price of every US stock from Massive in one request for each of
three days: the latest trading day, the day before, and about a month earlier.
It flags a quality-list stock that:
- fell 10% or more in one day, or
- fell 20% or more over about a month, or
- closed at or below its buy-below price.

**Job 3: the all-day watcher** (weekdays, 6 AM to 10 PM New York time)
One long run that, about every 10 minutes:
- **reads new SEC reports** from quality-list companies as soon as they're filed (many
  come out before 9:30 AM or just after 4 PM). A 10-Q or 10-K is read right away: this
  year to date is compared with the same period a year earlier, trailing-12-month
  figures are built, and the company is regraded and revalued. If the report breaks
  the quality tests or moves the buy-below price by 10% or more, that's an act-now
  email; otherwise it goes in the next watch email. An 8-K earnings press release
  (Item 2.02) is noted right away; its full numbers arrive with the 10-Q or 10-K.
- **spots insiders buying** (SEC Form 4, code P): an officer, director or 10% owner of a
  quality-list company buying at least $50,000 of stock on the open market with their
  own money. It goes in the watch email, marked "after a drop" if the price is 20% or
  more below its 52-week high or the stock is already flagged. It's supporting evidence,
  never a reason to buy on its own. Grants, option exercises and sales are ignored.
- **checks Berkshire Hathaway's 13F** about once an hour. When a new one appears, its
  changes (new positions, additions, reductions, exits of 5% or more) are listed in
  ALERTS.md and the digest, and a quality-list stock Berkshire bought goes in the
  watch email. Holdings are matched to the list by company name.
- **checks a live Finnhub price** for every quality-list stock while the market is open
  (a full pass takes about 5 minutes on Finnhub's free limit), flagging any at or below
  its buy-below price, down 10% or more today, or within 10% of its buy-below price;
- **sends the watch emails** at noon and 4:30 PM;
- **runs the nightly check** (Job 2) once Massive has the day's prices, about 8:20 PM.

It doesn't depend on GitHub starting a run on time. GitHub stops runs after 6 hours,
so each run stops itself in time and the next scheduled one carries on.

## Alerts

- **ALERTS.md**: every current flag in a table (ticker, price, buy-below, intrinsic value,
  discount, reason, time), plus when each job last ran and any problems it had.
- **data/alerts.json**: the same, for programs.
- **Emails** (each one is a GitHub Issue, which GitHub emails to you). Few emails,
  but nothing worth acting on is missed:
  1. **Act now**, sent the run it happens, all new items in ONE email: a quality stock
     at or below its buy-below price, a new report that changes the grade or price,
     or the scanner itself breaking.
  2. **Watch**, one email at noon and one after the close (about 4:30 PM New York),
     each only if something is new: 10%+ one-day or 20%+ one-month drops still above buy-below,
     stocks within 10% of their buy-below price, new reports, insiders buying, and
     Berkshire buying a quality-list stock.
  3. **Everything else** goes in the **Sunday digest** (DIGEST.md plus one email):
     who joined or left the quality list since last Sunday's digest, what's closest to
     buy-below, everything flagged. The list is regraded every night, but only Sunday
     night's grading writes the digest and emails it, once a week.

  Each email has a short block per stock: price, buy-below, how far above or below it,
  why it was flagged in a plain sentence, its key quality numbers, its moat footprint,
  and links to its SEC filings and ALERTS.md. The same stock and reason is never
  emailed twice while it lasts; if it goes away for two trading days and comes back,
  you hear about it again. If one email lists many stocks at once, it says so, because
  with Buffett's approach that should be rare.
- **Health checks**: a broken data feed must never look like "no alerts". If SEC returns
  numbers for too few companies, the quality list would shrink by more than 60% from one
  night's grading to the next, Massive returns prices for fewer than 3,000 stocks, Finnhub
  answers for less than half the list, the nightly prices go stale, or the list hasn't been
  regraded for 3 days, the scanner keeps
  the previous results and sends one "Scanner problem" email until it works again.
- **Moat footprint** (0-100, in each email and in data/quality_list.json): a
  numbers-only proxy built from SEC data (return on equity level and consistency,
  gross- and operating-margin steadiness, how rarely profits fall hard, steady free cash
  flow, light capital spending).
  It hints at a moat; judging the real moat is Warren's job.
- **What it does** (in each email, the digest and ALERTS.md): one plain sentence on what
  the business does. The lines are hand-written in `descriptions.toml` (edit them freely).
  A company that joins the list later gets the first sentence of its Massive company
  profile, looked up once by the nightly grading and kept in `data/descriptions.json`;
  if Massive has none, SEC's industry name.

## Changing settings

Every threshold lives in `settings.toml`, with a note next to each one.
On GitHub: open `settings.toml`, click the pencil icon, change a number, then click
**Commit changes**. The next run uses the new value. Percentages are written as
decimals: `0.15` means 15%.

Grading thresholds take effect at the next nightly grading (or run it by hand, below).

## Running a job by hand

1. Open the repository on GitHub and click the **Actions** tab.
2. Click **Warren scanner** on the left.
3. Click **Run workflow** (on the right), choose the job, and click the green **Run workflow** button.
   - `weekly` regrades the quality list now, the same grading that runs every night
     (takes about 10 to 30 minutes). Run by hand on a weekday it doesn't send the digest.
   - `nightly` checks the last closing prices.
   - `intraday` checks live quotes. Run by hand, it works even when the market is closed.
   - `tests` checks the math with sample data.
4. Click the run to watch it. A green tick means it worked. The summary at the
   bottom of a run lists any problems.

## Free limits it respects

| Source | What it provides | Free limit | What the scanner uses |
|---|---|---|---|
| SEC EDGAR | 10 years of financials, every company | 10 requests/second, name and email required | 4 per second |
| Finnhub | live quotes, share counts, industry, 52-week high | 60 calls/minute | 55 per minute |
| Massive (formerly Polygon.io) | every US stock's daily close in one call | 5 calls/minute, end-of-day only, 2 years of history | 4 per minute, 3 calls a night |
| GitHub Actions | runs the jobs | unlimited minutes for public repositories | the weekday watcher, plus about 10 to 30 minutes of grading a night |

Failed requests are retried politely (waiting longer each time). If one source
fails, the run logs it and carries on with the rest.

## Honest limits

- **SEC years are calendar years.** The SEC's whole-market "frames" pick the yearly
  number that best fits each calendar year. Companies whose fiscal year ends mid-year
  can have a gap, and a company with too few years is simply skipped.
- **Tag variations.** Companies label the same number in different ways. The scanner
  checks the common ones (listed in `scanner/sec.py`) but can still miss an unusual
  label. Banks often report no revenue or capital-spending figure: missing capital
  spending counts as zero (changeable in settings), and missing revenue skips the size test.
- **US-format filers only.** Foreign companies that report under international rules
  (IFRS, for example many ADRs) aren't in the SEC's US-GAAP data, so they aren't graded.
- **Negative equity.** Companies with negative shareholders' equity (often from big
  buybacks) fail the return-on-equity test, because the ratio means nothing then.
- **No buy-below price for some companies.** REITs, foreign 20-F/40-F filers such as
  ADRs (share counts and currency may not match the US price), and companies whose
  numbers don't add up (a price-to-earnings ratio below 3 at the 52-week high) stay on
  the list and still get drop alerts, but Warren values them instead of the formula.
- **Bank and insurer book value is total, not per share.** Buybacks shrink total equity,
  so the book-value bar is kept low (3% a year). Warren checks book value per share.
- **Bad SEC data is skipped.** A company whose net income is more than twice its revenue
  in any year has a units error in SEC's data and isn't graded. Each year's return on
  equity counts as at most 100% in the average.
- **Buffett's newer tests use the best free data, not perfect data.** Market value for
  the $1 test is the public float (outside investors' shares only, measured mid fiscal
  year). Share counts aren't restated for old splits, so big one-year jumps are skipped
  as splits; a genuine 40%+ dilution in one year (a big all-stock deal) is skipped too.
  Dividends or buybacks filed under an unusual label count as zero, which makes the $1
  test stricter, not looser.
- **Intrinsic value is a rough, mechanical estimate.** It ignores cash and debt on the
  balance sheet and knows nothing about the business's moat. That's Warren's job.
- **Timing.** GitHub's schedules use UTC and can start 5 to 30 minutes late, and
  occasionally skip a run when GitHub is busy. That's why the market-hours watcher is
  one long run with two backups, and the nightly check has a 1 AM backup. A run you
  start by hand during market hours can bump a waiting watcher run, so it's best to
  start runs by hand outside market hours. Massive's free plan has each day's
  prices from about 8:15 PM New York time.
- **Surprise market closures** (like a national day of mourning) aren't known in
  advance: add the date to `extra_closed_days` in `settings.toml`.
- GitHub pauses schedules in a repository with no activity for 60 days. The scanner's
  own nightly saves count as activity, so this shouldn't happen while it's running.

## Files

| File | What it is |
|---|---|
| `settings.toml` | every threshold, with notes |
| `descriptions.toml` | one plain sentence on what each company does, shown in every email |
| `run.py` | starts a job: `python run.py weekly`, `nightly`, `watch`, `intraday`, `filings` or `notify` |
| `scanner/` | the code (grading, valuation, flags, data sources) |
| `tests/` | checks of the math using made-up sample data |
| `data/` | the quality list, current alerts, email state, latest prices, Berkshire's 13F |
| `DIGEST.md` | the Sunday digest |
| `WARREN_PROMPT.md` | the prompt for Warren, the analyst that reads ALERTS.md |
| `brain/` | the "Buffett brain" Warren reads every run: `INDEX.md` first, then the checklist, moats, valuation, management, red flags, case library, mistakes, Munger, markets, sector playbooks and verified quotes; `SOURCES.md` lists what it covers and its gaps; `research/` holds the year-by-year notes |
| `ALERTS.md` | the current flags, for you and Warren |
| `setup/scanner.yml` | a copy of the GitHub schedule file (the live one is `.github/workflows/scanner.yml`) |

## Running it on your own computer (optional)

```
pip install -r requirements-dev.txt
python -m pytest -q
SEC_USER_AGENT="Your Name you@example.com" FINNHUB_API_KEY=... python run.py weekly
```
