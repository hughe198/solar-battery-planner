# Solar Battery Planner

Recommends how much to charge a home battery overnight on a cheap tariff, based on predicted
household usage and solar generation for the next day. Two planning modes:

- **Maximise own usage** (default): charge enough to cover the house until solar takes over.
- **Maximise export revenue**: count export income too, so when export pays more than
  charging costs it fills up from the grid and sells more solar.

## Roadmap

1. **Accounts and system setup**: sign up, log in, describe your battery, solar arrays,
   location and tariff.
2. **Data import**: Fox ESS cloud API and CSV upload, matched to historical weather
   (`backend/app/importers`, `backend/app/weather`). See [Data import](#data-import).
3. **Prediction model**: forecast tomorrow's load and solar per half hour, with
   a likely range and recent accuracy (`backend/app/forecasting`). See
   [Prediction model](#prediction-model).
4. **Planner** (this step): turn the forecast into an overnight charge target, review past
   charges and chart the last week (`backend/app/planner`). See [Planner](#planner).

## Running locally

Once both are set up as below, `./start.sh` (Git Bash on Windows, or bash elsewhere) starts the
backend and frontend together and stops both with Ctrl+C. From PowerShell, use `.\start.ps1`,
which runs the same script in Git Bash.

Backend (FastAPI, Python 3.12+), on http://localhost:8000 with API docs at `/docs`:

```bash
cd backend
python -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
python setup_env.py   # writes backend/.env, see Configuration
python -m app.accounts create you@example.com   # sign-ups are closed by default
uvicorn app.main:app --reload
pytest
ruff check .   # lint (settings in backend/ruff.toml); CI runs it too, so run it before a PR
```

Frontend (Angular 22; Node 22.22.3+, 24.15+ or 26+), on http://localhost:4200. The dev server
proxies `/api` to the backend:

```bash
cd frontend
npm install
npm start
npm test
```

## Configuration

Backend settings are read from environment variables (or `backend/.env`) with the `SBP_`
prefix.

### Generating `backend/.env`

`backend/setup_env.py` walks through every setting below, explains it, suggests a value and
generates the two secrets with Python's `secrets` module. It uses only the standard library, so
it runs before `pip install`:

```bash
cd backend
python setup_env.py              # ask about each setting (Enter accepts the suggestion)
python setup_env.py --advanced   # also ask about the token algorithm and API addresses
python setup_env.py --defaults   # accept every suggestion, just generate fresh secrets
python setup_env.py --print      # show the result instead of writing it
```

If `backend/.env` already exists it asks before overwriting (`--force` skips the question) and
offers the current values as defaults, so re-running keeps your secrets. Typing `new` at a
secret generates a fresh one; replacing `SBP_CREDENTIALS_SECRET` asks again, because saved
Fox ESS keys can't be decrypted afterwards. The file is written readable by its owner only.
The backend refuses to start if `.env` contains keys it doesn't know, so any such lines are
carried over commented out. `tests/test_setup_env.py` fails if a setting is added to
`app/config.py` without adding it to the script.

### Settings

| Variable | Default | Notes |
| --- | --- | --- |
| `SBP_DATABASE_URL` | `sqlite:///./solar.db` | Any SQLAlchemy URL, e.g. Postgres |
| `SBP_JWT_SECRET` | dev-only value | **Must** be set to a long random string in production |
| `SBP_JWT_ALGORITHM` | `HS256` | |
| `SBP_ACCESS_TOKEN_MINUTES` | `10080` (7 days) | |
| `SBP_REGISTRATION_OPEN` | `false` | Lets anyone create an account from the sign-up page. While it's off the page says new accounts aren't being taken, and accounts are made on the server instead (see [Accounts](#accounts)) |
| `SBP_CORS_ORIGINS` | `["http://localhost:4200"]` | JSON list |
| `SBP_CREDENTIALS_SECRET` | dev-only value | Encrypts stored Fox ESS API keys. **Must** be set in production and kept stable |
| `SBP_FOX_ESS_BASE_URL` | `https://www.foxesscloud.com` | |
| `SBP_AUTO_APPLY` | `false` | Run the nightly automatic apply of inverter control in this process. Set on one process only, or run `python -m app.control.nightly` from cron instead |
| `SBP_OPEN_METEO_ARCHIVE_URL` / `SBP_OPEN_METEO_RECENT_URL` / `SBP_OPEN_METEO_FORECAST_URL` | Open-Meteo public APIs | Point at a paid/self-hosted instance for commercial use |

SQLite is the default and is fine for development or a single small server. For a multi-user
deployment use Postgres (`SBP_DATABASE_URL=postgresql+psycopg://…` and `pip install psycopg`).

### Accounts

Sign-ups are closed unless `SBP_REGISTRATION_OPEN=true`, so a server isn't open to strangers
until its owner chooses. Make an account, or set a new password for one, on the server from the
`backend` folder, as the user the service runs as so it uses the same settings and database:

```bash
python -m app.accounts create you@example.com
python -m app.accounts password you@example.com
```

The password is typed at a hidden prompt, twice. On a server deployed with `deploy.ps1`:
`cd /opt/solar-battery-planner/current/backend && sudo -u solar .venv/bin/python -m app.accounts create you@example.com`.
To open sign-ups later, set `SBP_REGISTRATION_OPEN=true` in the settings file and restart the
service.

Tables are created on startup. Migrations (Alembic) will be added once the schema starts
changing with real data in it.

## Deploying from Windows

`deploy\deploy.ps1` deploys from a Windows PC to an Ubuntu 24.04 server over SSH. It needs only
what Windows ships (OpenSSH `ssh`/`scp`, `tar`) plus Git and Node (22.22.3+, 24.15+ or 26+), and does the manual steps
below for you apart from nginx.

1. Copy `deploy\deploy.config.example.psd1` to `deploy\deploy.config.psd1` (git ignores it) and
   set `SshTarget` (`user@host` or an alias from `~\.ssh\config`) and `PublicUrl`.
2. If Windows refuses to run scripts: `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`.
3. Run it from the repo root:

   ```powershell
   .\deploy\deploy.ps1 -Status     # what's set up on the server, which release is live
   .\deploy\deploy.ps1 -Setup      # first time: packages, user, Postgres, settings, service, then deploy
   .\deploy\deploy.ps1             # test, build, upload, switch, health-check
   .\deploy\deploy.ps1 -SkipTests
   .\deploy\deploy.ps1 -Rollback   # back to the previous release (-Release <name> for another)
   ```

Each run asks for your SSH key passphrase twice (upload, then commands) and your sudo password
once. To type the passphrase once per login, start the "OpenSSH Authentication Agent" Windows
service and run `ssh-add`.

**What it does.** Locally: refuses uncommitted changes (`-AllowDirty` deploys the last commit
anyway), runs the backend and frontend tests, builds the frontend, and packages the committed
`backend/` with the built site. On the server (`deploy/remote.sh`, run with sudo), each release
gets its own folder and a `current` link is switched to it:

```
/opt/solar-battery-planner/
  releases/<date>-<time>-<commit>/   backend/ frontend/ VERSION   (root-owned, read-only to the app)
  current -> releases/...            what systemd, cron and nginx use
  venvs/<hash>/                      reused while requirements.txt is unchanged
  shared/.env                        settings: written once by setup_env.py, never by a deploy
  shared/backups/                    a pg_dump before every deploy (last 10 kept)
  deploys.log
```

Before switching, the new release must load `.env` (unknown keys fail here, while the old
release is still serving) and reach the database. After the restart it must answer
`/api/health`, which also queries the database, within 40 seconds; otherwise `current` goes back
to the previous release and the last log lines are shown. The database isn't rolled back
automatically: the app updates tables on startup, so the script prints the restore command for
the backup it just took. The last five releases are kept.

**`-Setup`** checks each of steps 1 to 5 below and does only what's missing: installs
`python3-venv` and `postgresql`, creates the `solar` user, folders, Postgres role and database,
writes `shared/.env` by running `setup_env.py` (database URL and origins filled in; it copies the
`.env` from an older manual install at `/opt/solar-battery-planner/app` instead, if there is
one), writes the systemd unit and adds the cron line if `NightlyCron` is on. Then it deploys. It
is safe to run again.

**nginx** is yours to set up as in step 7, with `root /opt/solar-battery-planner/current/frontend;`.
After each deploy the script checks `PublicUrl/api/health` through it and warns if that fails.

## Deploying on Ubuntu

The manual steps, which `deploy.ps1 -Setup` follows. A single-server setup: uvicorn behind nginx under systemd, Postgres for the database, and nginx
serving the built frontend with `/api` passed to the backend, so browser and API share one
origin. Ubuntu 24.04 ships Python 3.12, which is enough; the paths and the `solar` user below are
examples.

1. **User, code and packages.**

   ```bash
   sudo apt install python3-venv postgresql nginx
   sudo useradd --system --create-home --home-dir /opt/solar-battery-planner solar
   sudo -u solar git clone https://github.com/hughe198/solar-battery-planner /opt/solar-battery-planner/app
   cd /opt/solar-battery-planner/app/backend
   sudo -u solar python3 -m venv .venv
   sudo -u solar .venv/bin/pip install -r requirements.txt "psycopg[binary]"
   ```

2. **Database.**

   ```bash
   sudo -u postgres createuser solar
   sudo -u postgres createdb -O solar solar
   ```

   With the app running as the `solar` Unix user, Postgres's default peer login needs no
   password: the URL is `postgresql+psycopg://solar@/solar`.

3. **Settings.** Run the setup script as the service user so it owns `backend/.env` (mode 600):

   ```bash
   sudo -u solar python3 setup_env.py
   ```

   Use the Postgres URL above, set the allowed origins to `https://your-domain`, and leave
   auto-apply off (see step 5). Copy `SBP_CREDENTIALS_SECRET` into a password manager: without
   it, saved Fox ESS keys can't be decrypted after a rebuild. The backend reads `.env` from the
   directory it is started in, which is why the unit below sets `WorkingDirectory`. Settings
   given as real environment variables (for example a systemd `EnvironmentFile=`) win over
   `.env`.

4. **Backend service.** `/etc/systemd/system/solar-battery-planner.service`:

   ```ini
   [Unit]
   Description=Solar Battery Planner API
   After=network-online.target postgresql.service

   [Service]
   User=solar
   WorkingDirectory=/opt/solar-battery-planner/app/backend
   ExecStart=/opt/solar-battery-planner/app/backend/.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000 --workers 2 --proxy-headers
   Restart=on-failure

   [Install]
   WantedBy=multi-user.target
   ```

   ```bash
   sudo systemctl daemon-reload && sudo systemctl enable --now solar-battery-planner
   journalctl -u solar-battery-planner -f
   ```

5. **Nightly auto-apply.** With more than one worker, keep `SBP_AUTO_APPLY=false`: each worker
   would run its own loop. Run the pass from cron instead, every five minutes like the built-in
   loop (`sudo crontab -u solar -e`):

   ```cron
   */5 * * * * cd /opt/solar-battery-planner/app/backend && .venv/bin/python -m app.control.nightly
   ```

6. **Frontend.** Build it (Node 22.22.3+, 24.15+ or 26+; on another machine is fine) and copy
   `dist/frontend/browser` to the server:

   ```bash
   cd frontend && npm ci && npx ng build
   rsync -a dist/frontend/browser/ server:/var/www/solar-battery-planner/
   ```

7. **nginx.** `/etc/nginx/sites-available/solar-battery-planner`, then link it into
   `sites-enabled`, `sudo nginx -t && sudo systemctl reload nginx`, and add HTTPS with
   `sudo certbot --nginx -d your-domain` (package `python3-certbot-nginx`):

   ```nginx
   server {
       listen 80;
       server_name your-domain;
       root /var/www/solar-battery-planner;

       location /api/ {
           proxy_pass http://127.0.0.1:8000;
           proxy_set_header Host $host;
           proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
           proxy_set_header X-Forwarded-Proto $scheme;
       }

       # Angular routes such as /plan are handled in the browser.
       location / {
           try_files $uri $uri/ /index.html;
       }
   }
   ```

   Leave `/docs` unproxied as above unless you want the API docs public.

**Updating:** `git pull`, then `.venv/bin/pip install -r requirements.txt` and
`sudo systemctl restart solar-battery-planner`, then rebuild and copy the frontend. Tables are
created on startup. Back up the database (`sudo -u solar pg_dump solar > backup.sql`) and
`backend/.env` together.

## Tariffs

A tariff is a list of rate bands for import and another for export, each with a start and end
in local clock time (on the hour or half hour), a rate in p/kWh and whether it applies every day,
Monday to Friday or at weekends. A band can cross midnight, and start = end means all day. For
each direction and each kind of day the bands must cover all 24 hours exactly once; the API
rejects gaps and overlaps with a plain message (e.g. "Import has no rate for 02:00-05:00"), and
the setup form shows the same check and a 24-hour strip of the rates as you type. There is also
a standing charge in p/day. Presets (single rate, Economy 7, Octopus Go, Intelligent Go, Flux,
Cosy) come from `GET /api/system/tariff-presets` and fill in typical times and example prices
for the user to correct. Dynamic tariffs such as Agile, and bank-holiday rates, aren't modelled.

Code that prices energy should use `app.tariffs.TariffSchedule` rather than the bands:

```python
from app.tariffs import TariffSchedule

schedule = TariffSchedule.from_system(system)
schedule.rate_at(interval.start, "import")   # p/kWh; naive datetimes are UTC
schedule.day_rates(day, "export")            # [(utc_start, p/kWh)] for each half hour of a local day
schedule.standing_charge_pence_per_day
```

Changing the rates keeps the old tariff in `past_tariffs`, with the day the new rates began (today
unless given; `GET /api/system/tariff-history` lists them). Plans use the current tariff.
Anything about past days uses `TariffTimeline`, which has the same `rate_at`, so they're priced at
what they really cost. Choosing a day before the current tariff began replaces whatever applied
from then on, which is how to correct a mistake. Past tariffs can't be recovered for changes made
before this existed, so those days are priced at the tariff that was current when tracking began.

Databases from step 1 (one cheap window) are converted to bands on startup
(`app/migrations.py`).

## Data import

Usage is stored per half hour (UTC) and weather per hour, both against the user's system.
The Data page (`/data`) and `/api/import/*` endpoints cover:

- **Fox ESS Open API.** Each user creates an API key in Fox ESS Cloud (User Profile → API
  Management) and enters it with their inverter serial. The key is checked against the device
  list, then stored encrypted. Imports run in the background, one history call per local day
  (5-minute power samples summed into half-hour kWh, plus end-of-interval SoC), newest day
  first, paced at about one call a second. Fox allows 1440 calls per inverter per day, shared
  with any other app the user runs, so days already stored are skipped and one import is
  capped at 366 days. Only read endpoints are called.
- **CSV upload** with `start, load_kwh, solar_kwh, grid_import_kwh, grid_export_kwh` and optional
  `battery_soc_percent`. Naive times are read in the system's time zone.
- **Weather** from Open-Meteo at the system's coordinates: the ERA5 archive for older days and
  the historical-forecast API for the last week (the archive lags by several days). Radiation is
  re-keyed to the start of the hour it averages over, so each half hour joins to the hour it
  sits in. Moving the system replaces its weather with the new location's straight away, in the
  background (the next import does it if that fails). Fox ESS isn't called: usage was measured at
  the inverter, so it doesn't change.
- **Deletion.** `DELETE /api/import/data` removes all imported data and the Fox key;
  `DELETE /api/auth/me` deletes the account and everything with it.

`GET /api/import/intervals?start=&end=` returns half hours joined to their weather, which is
what the prediction model in step 3 will train on.

## Prediction model

Plain statistics with numpy, no machine learning: each fit is a few small least-squares solves,
so the model is retrained on every request and always reflects the latest import. It predicts
household **usage** and **solar generation**, not grid import/export, because those depend on
how the battery was charged; the planner (step 4) simulates the battery on top of the forecast.

- **Solar.** A physics estimate per array: sun position (NOAA approximations), Open-Meteo's
  global and diffuse irradiance transposed onto the panel's tilt and azimuth (isotropic sky),
  and a cell-temperature derating. Hourly radiation is split into half hours by sun height. A
  ridge regression then learns one multiplier per array from the user's history (shading,
  inverter losses, soiling, wrong kWp), shrunk towards a standard 85% performance ratio.
- **Usage.** A weighted regression with one value per local half hour for weekdays and another
  for weekends, plus heating-degree terms (below 15.5 °C daily mean) for four blocks of the day.
  Recent days weigh more (60-day half-life), and it is shrunk towards a typical UK home
  (Ofgem 2,700 kWh/year, Elexon profile shape) scaled to the user's average.
- **Thin history.** Both priors are worth three days of data, so with no history the forecast is
  the typical home and panel physics, and the user's own data takes over within a couple of
  weeks. The response says which (`learned`, `blended`, `typical`, `physics`).
- **Accuracy and ranges.** With three weeks of complete days, the last quarter (7–28 days) is
  held out, predicted from a model trained on the earlier days with the weather that actually
  happened, and compared with what was measured; physics-only solar is shown alongside. The
  10th–90th percentile errors give the ranges: per four-hour block for usage, as ratios for
  solar. Solar ranges are then widened (×1.5, with a floor) because tomorrow's weather is
  itself a forecast. Logging forecasts to calibrate that allowance is a later improvement.

`GET /api/forecast?day=YYYY-MM-DD` (today to 7 days ahead, default tomorrow) returns the
half-hourly forecast, daily totals with ranges, the method used, the learned array multipliers
and the backtest. `GET /api/forecast/accuracy` returns just the backtest and needs no weather
fetch. The Tonight page (`/tonight`) shows the forecast, and the History page (`/history`) the
accuracy.

## Planner

The planner (`backend/app/planner`) picks the overnight charge by simulation, not a formula.

- **Cycle.** The charge window that ends on the planned day, then the day until the next window
  opens. The window is read from the tariff: the longest run of the cheapest import rate between
  18:00 and noon (none on a single-rate tariff, so no grid charge). Overnight the battery charges to the target and holds while the house runs on cheap
  grid power; by day the inverter is in self-use (solar feeds the house, surplus fills the
  battery then exports, shortfalls come from the battery down to its minimum charge, then the
  grid). Charge and discharge rates, minimum charge and round-trip losses come from the system.
- **Forecast span.** The forecast behind a plan covers the whole cycle, including window hours
  before midnight and usage after the next midnight, so a 02:00 window plans through to 02:00.
- **Starting level.** Unless one is entered, the plan starts from the latest imported battery
  level, simulated in self-use up to the window opening (`app/planner/lead_in.py`). A reading from
  before the previous charge window closed, or after this one opened, isn't used, and the plan
  then assumes the battery's minimum charge. The response says which (`start_soc_source`), and
  nightly auto-apply uses the same rule, so import recent data for it to apply.
- **Candidates and scenarios.** Every whole-percent target from tonight's starting level to the
  most the window can reach is simulated half-hourly, all at once as one numpy array, on the
  expected forecast, a dull day (usage high, solar low, from the forecast ranges) and a bright
  day. The score is the weighted cost (50/25/25), crediting energy left in the battery at the
  price of recharging it.
- **Modes.** *Own usage* scores import cost only, so it never buys grid energy just to push your
  own solar out. *Export revenue* subtracts export income as well.
- **Over-charging** is caught by the simulation: grid energy bought overnight that leaves the
  battery full by mid-morning forces later solar out at the export rate (or for nothing, in own
  usage mode). The planner takes the lowest target within 2p of the best average, so it leans
  under when extra charge only pays off on a dull day, and explains its choice in plain words.
- **Prices** for every half hour come from `TariffSchedule.rate_at`, so any number of import
  and export bands, weekday or weekend, are priced as they are.
- **Force charge timing.** An inverter in forced charge keeps drawing from the grid until its
  schedule ends, so each recommendation comes with a start and stop time. The charge is timed to
  finish as the charge window closes. The time it takes uses the charge rate learned from recent
  grid-charging half hours, with a slower rate above 90% if history shows one. Without that
  history it uses the battery's charge rate, which is read from the Fox ESS schedule on connect
  when one is set. From the window opening until the charge starts the battery is held, so the
  house runs on the cheap (or free) grid instead of spending stored energy that would only be
  bought back with losses. With no charge needed, the whole window is a hold. Fox ESS has no
  grid-only mode, so the hold is written as a forced charge to the lowest level the inverter
  accepts: a forced charge stops at its level and the rest of the period runs the house from the
  grid. One owner has seen this by hand, both after a charge to 90% and when starting 15 points
  above the level, where the battery stayed flat. It can be set by hand in the Fox app, and the
  Tonight page says how.
- **Discharge before a free window.** When the charge window is free (import at 0p or less)
  and export pays, whatever is above the battery's reserve is force discharged (exported) in up
  to 90 minutes ending as the window opens, since the window refills it for nothing. The charge
  is then planned from the reserve. On Fox ESS this is a ForceDischarge period stopping at the
  minimum charge, or the lowest level the inverter accepts.
- **Battery wear.** An optional wear cost per full cycle (battery price ÷ rated cycles) is
  charged on every kWh stored, overnight or from solar, so grid charging and the pre-window
  discharge only happen when they pay after wear. Each recommendation also lists its downsides:
  cycles, hours near full, and the cost if the day turns out dull.
- **Replay.** Past days with imported battery level are replayed from the charge that was
  actually made. Simulated import, export and battery level are compared with the meter to check
  the simulator, and every other target is simulated on the same day to find the best charge
  with hindsight and what the actual decision cost. The latest day becomes a plain-language
  review.

`GET /api/plan?day=&start_soc_percent=` returns a recommendation per mode (the system's mode
first) with outcomes for each scenario, reasons, the cost of every candidate and the expected
half-hourly timeline. `GET /api/plan/replay?days=30` returns the replay and review,
`GET /api/plan/replay/YYYY-MM-DD` one day in full for the calendar, and
`GET /api/history?days=7` the metered half hours and daily totals for the charts.

The Home page (`/`) answers what someone wants on signing in: what happened yesterday and with last
night's charge, then what's suggested for tonight. If the readings are over 30 minutes old and Fox
ESS is connected, opening it fetches yesterday and today (read-only, one or two calls, as complete
days are skipped). The Tonight page (`/tonight`) shows the full plan, and the History page
(`/history`) the review, look-back calendar and charts.

## Inverter control (opt-in)

Users can let the planner write the next overnight charge to their Fox ESS inverter. It is off
by default and needs explicit consent on the **Automation** page (`/automation`, API `/api/control`;
the old `/inverter` link redirects there).

- Writes go to the inverter's mode schedule through Fox's Scheduler V3
  (`/op/v3/device/scheduler/get` and `/enable`, with each period's settings in `extraParam` and
  `isDefault: false`). V3 has no master switch, so V1's `/op/v1/device/scheduler/set/flag` is
  called only when the schedule must be switched on from off, or off. The plan is written as
  `ForceCharge` and `ForceDischarge` periods with `fdSoc`, `fdPwr`, `minSocOnGrid` (never below
  10%) and `maxSoc` when the inverter has one, clamped to the ranges it reports. Periods that
  cross midnight are split. **Applying writes the whole day:** the planner's forced periods, and
  `SelfUse` at every other minute, down to the minimum and filling from solar up to `maxSoc`,
  carrying the installer's solar, export and import limits from the inverter's own periods. The
  user's periods are replaced. Fox's all-day default period is never sent, and a day with nothing
  forced is written as two halves. The night's grid charge never goes above the battery's **grid
  charge maximum** (System page; 100% means no limit), leaving room for the next day's solar.
- Preview lists every call Apply would make, in order, with its body and which ones change the
  inverter, and the user ticks to authorise them before **Authorise and send**. Apply recomputes
  the proposal and refuses if it differs from the preview. Every write is read back and compared,
  and every action (with what was sent and read back) goes in an audit log.
- Before a write, the schedule on the inverter is saved as the user's **latest manual schedule**
  unless it's the one the planner last wrote (so a change made by hand in the Fox app is kept).
  **Restore** puts that back and turns off the nightly apply, so the planner leaves the inverter
  alone until the user turns it on again. **Remove planner periods** takes out only the planner's
  forced periods; their times run in self-use.
- A six-step write test must pass step 6 before Apply unlocks: a live 10-minute charge the user
  allows, which Fox's readings show charging the battery from the grid. Apply also needs no test
  period left on the inverter, and auto-apply also needs one good manual apply. See [the test protocol](docs/inverter-control-test-protocol.md).
- **Plan lock** (`app/planner/locking.py`): the next charge's plan follows each new forecast and
  reading until it locks, then is kept (`locked_plans`) and shown and applied as it was. It locks
  10 minutes before the cheap window opens, or at a local time the user sets on the Automation
  page (a set time after that counts as just before the window). Tonight and Home say when it
  locks. A plan nobody has asked for is locked on time by the auto-apply loop, or else the next
  time it is asked for. Just before the loop locks a plan it syncs the latest half hours from Fox
  ESS (today, and yesterday if it isn't stored in full), once a night, so the plan starts from
  the battery's level at the lock time. If Fox fails, or a sync is already running, the plan
  locks from the readings already stored, and the service log says so.
- Auto-apply (`app/control/nightly.py`) runs each system once a night, from the moment its plan
  locks, and sends the locked plan. **Send at the last minute** asks for the same thing for one
  night only, without turning on full automation. Both need the loop running (`SBP_AUTO_APPLY`),
  which now passes every minute.
- **Writes are off on the server by default.** `SBP_INVERTER_WRITES=false` makes the Fox client
  refuse both write calls before anything is sent, so only reads, the preview, step 1 of the write
  test and the dry run work. Turn it on only for the live stages of
  [the trust ladder](docs/inverter-trust-ladder.md).
- The dry run, `python -m app.control.dryrun --email you@example.com --out dryrun.md`, reads the
  schedule once and prints a review pack: the plan, the schedule before and after, automated
  checks, the exact requests Apply would send, and checklists for a person and an AI reviewer.

None of this has been tested against a live inverter yet.
