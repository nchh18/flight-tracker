# Flightbook · Singapore flight tracker V3

The [mobile dashboard](https://nchh18.github.io/flight-tracker/) compares Google Flights quotes from Singapore. Scans run every eight hours on GitHub Actions. No laptop is required.

## Using the dashboard

- **Discover** ranks recent quotes. Personal fit combines history (30%), Singapore leave efficiency (25%), budget (20%), outbound convenience (15%) and favourite airports (10%). Missing factors drop out and the remaining weights rescale. Historical percentiles require 15 earlier, distinct travel-date pairs for the same route, party, cabin and stop count, within similar travel seasons, booking lead times and trip lengths. Lower percentiles are cheaper. The optional Sunday Telegram shortlist uses default weights and only adequately sampled public returns.
- **My trips** accepts exact dates or a flexible departure window, a range of nights, different arrival and departure airports, a home deadline, passenger count, target, bag request, carrier and stop limit. Search suggestions optimise leave without claiming a price. Check airport transfers separately. Prices for a party are divided by passenger count for display. Confirm taxes, bags, totals and both legs before booking.
- **Explore** filters current fares. **History** compares the same dates or a whole route and shows observed daily lows. Historical prices are not evidence of availability.
- **Preferences** lets you adjust weights, enter favourite airports, block exams and projects, allow study time, and select same-day or overnight arrival. Leave counts weekdays including departure and arrival less [2027 Singapore holidays](https://www.mom.gov.sg/newsroom/press-releases/2026/0618-public-holidays-for-2027). Enter employer days off or later holidays manually.

### Private watches

Saving a trip stores it in the current browser. **Schedule** prepares a private `TRACKER_TRIPS` Actions secret for unattended return searches. Copy it only into the repository's Actions secrets. A new secret overrides the sealed schedule. Keep the same archive key when editing an existing schedule. An owner link ending in `#watch=<archive-key>` opens the encrypted results on another trusted device. Anyone with the link can read the archive. The page removes the fragment and stores the key in local browser storage. Disconnect to forget it. Use only trusted devices and a trusted GitHub Pages origin.

For deployment without a new secret, the trusted main-branch job publishes a public recipient key in `data/watch.pub`. The job derives a separate recipient key with HKDF from `TRACKER_WATCH_SECRET` if configured, otherwise the existing high-entropy bot token. Only the runner needs that secret. `watch_key.seal(root, config)` locally seals the JSON settings to the public key with libsodium. Commit only `data/watches.sealed` and the encrypted snapshot. Repository write access governs schedule changes. After rotating the runner secret, regenerate the recipient key and reseal the settings with the original archive key, or set the private Actions secret directly. Access to the runner secret can expose past sealed configurations.

At most a third of a batch, capped at 12, goes to priority watches. Their return flights must be within 355 days. Private prices, checks and detailed observations are in `docs/watches.bin` under AES-GCM. Public logs include only status and aggregate counts for those rows. The dashboard reads current data from main when bot commits have not refreshed Pages. Telegram receives private target hits and new lows through the configured chat. Verify the chat is private before activating watches.

### Research data for V4

The two-year rolling archive starts with existing observations. No missing history is invented. Monthly JSON Lines files contain public query outcomes, lead time, length, search constraints, fare distribution, nonstop price, and up to three outbound options including segments, local times, durations, layovers and emissions when available. One discovery slot rotates through 7-, 14- and 30-day repeat observations where possible. Errors do not establish availability. There is no trained forecast yet. Retention applies to current files. Git history can retain older versions, including ciphertext.

Run `python -m unittest discover -s tests` and `node --test tests/*.test.js`, then `python tracker.py --dashboard` to rebuild the production files from `web/`. The main-branch job builds the site using the public discovery history. Keep local experiments separate. The classic HTML and Markdown summaries remain available.

**Destinations:**

- **Asia-Pacific:** Thailand, Vietnam, Hong Kong, Taiwan, China, Japan, Korea, Australia and New Zealand. Return trips only.
- **Europe:** Portugal, Spain, France, Ireland, Netherlands, Belgium, Germany, Luxembourg, Italy, Greece, Croatia, Slovenia, Austria, Czechia, Hungary, Denmark, Sweden, Finland, Iceland and Norway. Both one-way and return.

Departures start two weeks ahead. During recovery the last flight must fall within 330 days. At full volume the window extends to 365 days.

**Airline preferences** use the names in `exclude_airlines` in `config.toml`, known aliases and matching carrier codes when available. On return searches Google provides a round-trip price with outbound details. Check the return carrier and stops before booking.

**What you get:**

- **Classic dashboard.** It shows the 3 cheapest fares per destination, the cheapest fare in each city, and how each compares with the usual price. Tap a fare to open it in Google Flights.
- **Telegram alerts.** You get one when a fare is at least 25% below what that route usually costs, or under a target price you set. You also get a short daily summary.

## How it works

GitHub Actions schedules `tracker.py` for 08:17, 16:17 and 00:17 Singapore time. Actual starts can be delayed. The tracker rotates airports and departure weeks, reserving space for rechecks of recent low fares. Coverage is sampled. A search can miss other travel dates and airlines.

### v1.1 · Collection and recovery

The pinned [fast-flights revision](https://github.com/AWeirdDev/flights/commit/7c105db4ed5f73fbadbf6b0e9f6bdfd71f352d97) includes both result groups and tolerates unpriced entries. One transient network or server failure gets one retry after five seconds. Verification, access refusal and rate limits stop the scan immediately. Six consecutive failed searches or a 35-minute search budget also stop it.

Each scan starts at the current limit. Two healthy scans in a row raise the limit one step through 6, 12, 24, 48, 96 and 179 searches. A degraded scan reduces it one step. An unhealthy or interrupted scan resets it to six. The dashboard shows the scan size, answered searches and distinct timestamps for the last attempt, last healthy scan and latest fare.

| Status | Conditions |
|---|---|
| Healthy | At least 90% of the planned searches answered, at least one fare and no early stop |
| Degraded | At least 70% answered with a fare, but below 90% or stopped early |
| Unhealthy | Under 70% answered or zero fares |

A valid answer includes a fare, an explicit empty result or all priced results filtered out. Errors and skipped searches stay in the denominator. Stopped and unhealthy scans exit with a failure code while preserving data. They pause the digest and median alerts. Fresh target hits can still be sent with a partial-scan label. Telegram warnings are limited to one per Singapore day. Never store bot tokens in this repository.

### Free backup alerts

When Google has a source error, the first attempt of a scheduled scan on
`main` can try [WhentoFly](https://whentofly.io/integrators). A Google
verification challenge or rate limit still stops Google immediately.
The backup never runs on a manual job, rerun, dry run, dashboard build,
or a scan with only empty or filtered results. Disable it with
`[backup] whentofly = false` in `config.toml`.

- Each affected scan tries at most two routes from the failed or skipped
  public plan. The daily budget is 60 live lookups, counting eight for each
  request even on a cache hit or error. That allows seven requests per UTC
  day. A provider limit stops further requests in the scan. There are no
  retries, payment details, API keys or paid upgrades.
- The request shares airports, dates, adult count and search filters with
  WhentoFly. It omits price targets and Telegram details. Google seller
  quotes are disabled. WhentoFly may still perform its own route comparison.
  Existing private watches are never forwarded. A separate opt-in encrypted
  `data/backup.sealed` can reserve the first slot for a rotating, same-airport
  return watch. Its matching uses local nights at the destination.
- Telegram receives at most one qualifying quote per route. It must meet
  the configured absolute target per adult, with a current seller timestamp,
  known marketing carriers for all segments and no self-transfer. Cached,
  mixed, undated and ambiguous offers are withheld. The original booking
  link may earn WhentoFly a commission. Verify the price and operating
  carriers before booking.
- The dashboard shows aggregate counts under **Scan details**. Backup results
  never enter Google history, median alerts, the digest or recovery metrics.
  Only usage counters, a rotation cursor and encrypted re-alert thresholds
  persist. A Telegram acknowledgement does not prove receipt.

### v1.2 · Quote history and display

- `data/prices.csv` keeps observed fares for two calendar years. Changes to airline preferences affect rankings and comparisons without deleting history.
- `data/checks.csv` records all planned lookups, including skipped dates, retry counts and final error categories. It is created on the first new scan and keeps at least 14 days. Earlier scans did not record individual outcomes.
- A completed no-match or filtered check retires that quote immediately. A failed recheck moves a recent quote to a separate unverified list, outside the digest and rankings. A skipped search leaves the previous result alone.
- **Check failed searches on Google Flights** reopens up to six failed date combinations in your browser. Each link is a search with no confirmed price.
- The original 30-day median needs 15 distinct date combinations per airport and trip type. It compares different dates. One-way prices appear in the index when there is no eligible return quote.

## Setup (about 15 minutes)

### 1. Create a Telegram bot

1. In Telegram, open a chat with **@BotFather**, send `/newbot` and follow the prompts. It gives you a **token** like `123456789:AAH...`.
2. Open a chat with your new bot and send it any message, for example `hi`.
3. In a browser, open `https://api.telegram.org/bot<YOUR_TOKEN>/getUpdates`, with your token pasted in.
4. Find `"chat":{"id":123456789`. That number is your **chat id**.

### 2. Decide: public or private repo

| | Public repo | Private repo |
|---|---|---|
| Dashboard | A proper web page at `https://<you>.github.io/<repo>/`, which works well on your phone | The `DASHBOARD.md` file in your repo, opened on github.com or in the GitHub app |
| Who can see it | Anyone with the link can see the fares and your destination list. Your Telegram details stay secret either way. | Only you |
| Free run time | Unlimited | 2,000 minutes a month; this uses about 1,400 |

GitHub Pages, the free web hosting, only works on public repos unless you pay for GitHub Pro.

### 3. Put the code on GitHub

1. Create a new repository on github.com.
2. Upload everything in this folder, keeping the structure:
   - `.github/workflows/tracker.yml`
   - `.gitignore`
   - `config.toml`
   - `requirements.txt`
   - `tracker.py`
   - `checks.py`
   - `fare_source.py`
   - `tests/`
   - `README.md`

**Add file → Upload files** accepts dragged folders. If the `.github` folder doesn't come through:

1. Use **Add file → Create new file**.
2. Type `.github/workflows/tracker.yml` as the name.
3. Paste in the file's contents.

### 4. Add your Telegram secrets

1. Go to **Settings → Secrets and variables → Actions → New repository secret**.
2. Add two secrets:
   - `TELEGRAM_BOT_TOKEN`
   - `TELEGRAM_CHAT_ID`

### 5. Run it once

1. Go to the **Actions** tab, open **Flight tracker**, and click **Run workflow**.
2. Wait about 15 minutes.
3. Afterwards, the repo has a `data` folder, a `docs` folder and a `DASHBOARD.md`.

If the last step fails with a permissions error:

1. Go to **Settings → Actions → General → Workflow permissions**.
2. Choose **Read and write permissions**.
3. Run it again.

### 6. Public repo only: turn on the dashboard page

1. Go to **Settings → Pages**.
2. Under **Build and deployment**, choose **Deploy from a branch**.
3. Pick branch **main** and folder **/docs**, then click **Save**.

After a minute or two the page link appears at the top of that settings page.

To get the link in your daily Telegram summary, paste it into `config.toml`:

```toml
[dashboard]
url = "https://<you>.github.io/<repo>/"
```

That's it. From now on it runs by itself every 8 hours.

## Reading the dashboard

The top of the page lists every destination with its cheapest return fare, cheapest first, split into Asia-Pacific and Europe. Use it to see where it's cheap to go right now.

Under each destination you'll see:

- **The 3 cheapest fares**, each with its dates, airline, stops and when it was last checked.
- **A "below typical" tag** when a fare is at least 5% under the usual price for that city. The usual price is the median of everything seen in the last 30 days.
- **"Cheapest in each city"**, which expands to show the best fare for every airport in that destination.

Only fares seen in the last 7 days are shown. Older prices may no longer be available.

Sparse results can reflect a small recovery scan or a provider outage. Check scan health before interpreting missing fares.

## Tuning (`config.toml`)

Edit it on github.com with the pencil icon. Changes apply from the next run.

Destinations are listed under `[regions.<name>]`. Each belongs to a group, `[groups.asia]` or `[groups.europe]`, which holds shared settings. A setting on a destination overrides its group's.

| Setting | What it does |
|---|---|
| `exclude_airlines` | Airlines to skip (budget carriers by default). Remove a name to allow it, or add one as Google Flights spells it. |
| `airports` per destination | Where to search. Add or remove IATA codes. |
| `trips` per group or destination | `["return"]`, `["one-way"]`, or both |
| `trip_lengths` per group or destination | Return-trip lengths to try, in days |
| `round_trip_target`, `one_way_target` | Telegram alert whenever a fare is at or below this. These are rough starting guesses for full-service airlines, so adjust them after a week. Set to `0` to turn off. |
| `drop_pct` | How far below typical counts as a deal for alerts (default 25%) |
| `top_n`, `lookback_days` (under `[dashboard]`) | Fares shown per destination, and how recent they must be |
| `days_ahead_min` / `days_ahead_max` | Departure window (default 14–365 days) |
| `one_way_samples` / `round_trip_samples` | Searches per airport per run. More means faster coverage but longer runs. Europe uses 2 because it has many airports. |
| `max_stops` | Uncomment to cap stops. Transits are allowed by default. |
| `hide_self_transfer` | Hides separate-ticket itineraries, which are cheaper but unprotected if you miss a connection |

To add a destination, copy a block such as `[regions.greece]`, give it a new name, set its `group`, and list its airports. You can also give an airport a display name under `[names]`.

Changing the airline list resets weekly search coverage. Excluded observations remain in the raw history until normal expiry.

To change how often it runs, edit the `cron` line in `.github/workflows/tracker.yml`. Times are in UTC.

## Testing on your own computer (optional)

Use Python 3.12. The **Tracker regression tests** workflow runs offline checks for code changes. Its manual **live_check** option tries up to three searches on a GitHub runner, with no Telegram credentials and no changes to saved prices. A development branch push that triggers this workflow can opt in with `[live-check]` in its commit message. Normal scheduled runs still use **Flight tracker**.

```bash
pip install -r requirements.txt
python -m unittest discover -s tests -v                 # offline, no Telegram or Google requests
python tracker.py --dry-run --limit 3 --force-digest    # live lookups with no alerts or data changes
python tracker.py --dashboard                           # rebuild the dashboard from saved data
```

## Good to know

- **Unofficial data source.** The provider can change its response or restrict access. A verification page can have HTTP status 200. Inspect the reported failure category and respect provider restrictions. Persistent access failures may require a different source.
- **Fares a year out are patchy.** Airlines usually open sales about 11 months ahead, so the far end of the window often has no flights yet. Those weeks fill in over time.
- **Prices are a snapshot.** They're for 1 adult in economy, and budget airlines may not include bags. Always confirm on the booking page.
- **Schedule stopped?** GitHub can pause scheduled workflows in inactive repos. The tracker's own commits normally prevent that. If it does happen, re-enable it from the Actions tab.
