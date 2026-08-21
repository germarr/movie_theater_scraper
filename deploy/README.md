# Deployment

Two machines run this project:

- **Pi** (existing) — scrapes both chains into local SQLite, syncs to
  Postgres, still runs the legacy FastAPI at `:8010`. Deploy artefacts
  in this directory that concern the Pi: `cinepolis-dashboard.service`
  plus three timer/service pairs — `cinemex-scrape.*` (10:30),
  `cinepolis-dashboard-snapshot.*` (10:45) and
  `cinepolis-sync-postgres.*` (11:00). Each `.service` carries its own
  install commands in a header comment. The 10:00 Cinépolis scrape is
  the one job still on cron; see the root README for the full chain.
- **VM** (new) — reads the Postgres mirror and serves the Astro
  dashboard. Deploy artefact: `movie-webapp.service`.

## Fresh-VM bootstrap

Assumes an empty Linux VM. Substitute `<user>` for whichever account
you use (the systemd unit currently hardcodes `gerardomartinez`; if
that's not you, edit the unit before installing).

### 1. System packages

```bash
# Node 22 via NodeSource
curl -fsSL https://deb.nodesource.com/setup_22.x | sudo -E bash -
sudo apt-get install -y nodejs git

# uv for the Python side
curl -LsSf https://astral.sh/uv/install.sh | sh
```

### 2. Clone and install

```bash
cd ~
git clone <repo-url> movie_theater_scraper
cd movie_theater_scraper

# Python deps (psycopg is included, scraper deps aren't needed on the VM
# but `uv sync` installs them harmlessly)
uv sync --extra dev

# Node deps + build
cd movie_webapp
npm ci
npm run build
cd ..
```

### 3. Credentials

Copy `.env.example` to `.env` and fill in the Postgres block from a
password manager. Both the Python snapshot builders and the Astro
Node process read this file.

```bash
cp .env.example .env
$EDITOR .env
# Verify Postgres reachable
uv run python scripts/build_dashboard_snapshot.py --chain cinepolis --source postgres --stdout | head -5
```

### 4. First snapshots

```bash
uv run python scripts/build_dashboard_snapshot.py --chain cinepolis --source postgres
uv run python scripts/build_dashboard_snapshot.py --chain cinemex   --source postgres
ls -l data/dashboard_snapshot_*.json
```

### 5. Rebuild Astro against the fresh snapshots

```bash
cd movie_webapp && npm run build && cd ..
```

### 6. Install the systemd unit

```bash
sudo cp deploy/movie-webapp.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now movie-webapp
sudo systemctl status movie-webapp        # active, listening on :8321
curl -si http://127.0.0.1:8321/ | head -3 # 200 OK
```

### 7. Cron

```bash
crontab -e
```

Add:

```
# Default source stays sqlite unless overridden; the VM has no sqlite.
CINEPOLIS_DASHBOARD_SOURCE=postgres

REPO=/home/<user>/movie_theater_scraper
UV=/home/<user>/.local/bin/uv

# Rebuild each chain's snapshot JSON from the Postgres mirror.
# 15/16 minutes past 11 leaves the Pi's 11:00 sync a comfortable window.
15 11 * * * cd $REPO && $UV run python scripts/build_dashboard_snapshot.py --chain cinepolis >> logs/dashboard_snapshot.log 2>&1
16 11 * * * cd $REPO && $UV run python scripts/build_dashboard_snapshot.py --chain cinemex   >> logs/dashboard_snapshot.log 2>&1

# Rebuild the Astro app so the SSG landings pick up the fresh JSONs;
# restart so the SSR routes reload compiled code too.
20 11 * * * cd $REPO/movie_webapp && /usr/bin/npm run build >> $REPO/logs/webapp_build.log 2>&1 && sudo systemctl restart movie-webapp
```

For `sudo systemctl restart movie-webapp` from cron, add a sudoers
entry:

```
# /etc/sudoers.d/movie-webapp
<user> ALL=NOPASSWD: /bin/systemctl restart movie-webapp
```

### 8. Reverse proxy (Traefik/Caddy/nginx)

The Astro service binds `0.0.0.0:8321`; expose it behind whatever
reverse proxy this VM already runs. This repo doesn't ship a Traefik
config -- the routing lives in your platform's own configuration.

## Cutover from the Pi FastAPI to the VM Astro app

See ADR-0001 Task 18. Summary:

1. VM live and rendering correct data.
2. Public DNS / reverse proxy points at the VM.
3. Watch for a week.
4. On the Pi: `sudo systemctl disable --now cinepolis-dashboard`.
5. Two weeks later: delete `theater_scraper/web/`, `frontend/`,
   `deploy/cinepolis-dashboard.service`, `tests/test_web_isolation.py`,
   `tests/test_web_app.py`, and the FastAPI-related rows in
   `pyproject.toml` / `uv.lock`. Also `theater_scraper/dashboard/queries.py`
   -- its only consumer was the Pi's cron path, which no longer runs.
