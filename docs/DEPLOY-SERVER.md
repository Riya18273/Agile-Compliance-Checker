# Run the agent on a server (Docker)

The container does what the Windows scheduled tasks do on the laptop: `run` Mon-Fri 12:00 and `heartbeat` 14:00 (India time), so nothing depends on the laptop being on.
Written 9 Dec 2026. The image has not been built or run yet: follow the dry-run step before switching real posting on.

## What lives where
| Item | Where | Why |
|---|---|---|
| Code, Dockerfile, compose file | the image / the folder `~/compliance` on the server | from the repo (committed files only) |
| `.env` (Jira, Confluence, Teams, tokens) | `~/compliance/.env` on the server, `chmod 600` | secrets are never in the image |
| `rules/m5r.yaml` | `~/compliance/rules/m5r.yaml` | git-ignored, copied by hand |
| `runs/` (post counters, heartbeat, dismissed, audit) | `~/compliance/runs/` (a volume) | must survive restarts, or posts repeat |

## 1. On the laptop: package the committed code (no secrets in it)
```powershell
git archive --format=tar.gz -o $env:TEMP\agile.tar.gz HEAD
```
Copy these to the server (WinSCP, or `scp`): `agile.tar.gz`, your `.env`, `rules\m5r.yaml`, and the three state files `runs\teams_posts.json`, `runs\heartbeat.json`, `runs\dismissed.json` (so the ladders carry on instead of starting again).

## 2. On the server: unpack and build
```bash
mkdir -p ~/compliance/src ~/compliance/rules ~/compliance/runs ~/compliance/reports
tar -xzf ~/agile.tar.gz -C ~/compliance/src
cp ~/compliance/src/docker-compose.yml ~/compliance/
mv ~/.env ~/compliance/.env && chmod 600 ~/compliance/.env
mv ~/m5r.yaml ~/compliance/rules/
mv ~/teams_posts.json ~/heartbeat.json ~/dismissed.json ~/compliance/runs/
cd ~/compliance/src && docker build -t agile-compliance:latest .
```
The container runs as user id 1000. If your login is not 1000, give it the folders: `sudo chown -R 1000:1000 ~/compliance/runs ~/compliance/reports`.

## 3. Dry run first (nothing is posted)
Keep `COMPLIANCE_APPLY: "0"` in `docker-compose.yml`, then check the connection and one real run:
```bash
cd ~/compliance && docker compose run --rm compliance python -m agent.doctor --team m5r --board 71
docker compose run --rm compliance python -m agent.cli run --team m5r --board 71 --project M5R
```
Expect `0 fail` and `Mode: dry run`.

## 4. Switch over, once
1. **Disable the laptop tasks first** (otherwise every card posts twice): `Disable-ScheduledTask -TaskName ComplianceHelper-Run, ComplianceHelper-Heartbeat`
2. On the server set `COMPLIANCE_APPLY: "1"` in `docker-compose.yml`, then `cd ~/compliance && docker compose up -d`.
3. Watch it: `docker compose logs -f` and `tail ~/compliance/runs/scheduler.log`. The first line shows the time zone, the times and `apply=True`.

## Everyday
- Update after a code change: repeat steps 1 and 2 (build), then `docker compose up -d`.
- Stop real posting: set `COMPLIANCE_APPLY: "0"` and `docker compose up -d`.
- The server reboots: `restart: unless-stopped` starts the container again. A job whose time passed during the downtime still runs if it is within 2 hours, once a day.

## Limits
- **The heartbeat runs on the same server.** If the server or container is down, nobody is told. Add an outside uptime alert for the server.
- **Keep `runs/` backed up** if you want to keep the history. Losing the counters repeats posts that were already sent.
- **The server needs outbound HTTPS** to Atlassian and the Teams Workflows addresses (Atlassian was reachable on 9 Dec).
- **Never send the image or `.env` to a public place.** The image holds no secrets, but the repo is public: keep the server copy private anyway.
