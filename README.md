# Timesheet Buddy

**What is it?** A website where each person logs their shifts, sees which days are missing, and checks their
fortnight's hours. A WhatsApp bot (phase 2) and PDF and Excel timesheets (phase 3) come next.

**How does it work?** A Python (FastAPI) app builds each page on the server. There is no JavaScript. Data lives in
PostgreSQL. Both run in Docker. The app only listens on this server, and Tailscale passes requests to it over HTTPS.

| File | Job |
|---|---|
| `app/main.py` | Pages and forms |
| `app/shifts.py` | Hours rules, missing days, history, undo |
| `app/shift_parser.py` | Reads "8-6 lunch 12:30-1". Same file as the Discord bot |
| `app/security.py` | Passwords, logins, invites, limits |
| `app/migrations/` | Database changes, run once each at startup. Add new files, never edit old ones |
| `scripts/` | Backup, restore test, automated tests |

## Install

1. `cp .env.example .env && chmod 600 .env`, then fill in `DB_PASSWORD` (`openssl rand -hex 24`) and `PUBLIC_URL`.
2. `scripts/test.sh`
3. `docker compose up -d --build --wait web`
4. `tailscale serve --bg --https=8444 http://127.0.0.1:3060`

`PUBLIC_URL` must match the address people open exactly, including the port, or forms are refused.

## Everyday commands

    docker compose exec web python -m app.cli invite
    docker compose exec web python -m app.cli reset-link you@example.com
    docker compose exec -T web python -m app.cli import-hours you@example.com < ~/discord-bot-main/hours.json

The import only checks the file until you add `--save` after the email. It is safe to run again.
It **overwrites** days on the website that differ from the file.

## Backups

`scripts/backup.sh` locks the backup with a public key, so this server can't open its own backups. Make the key pair with
`age-keygen`, keep the private key in a password manager, and put only the public key in `.env`.
**Without the private key, backups can't be opened.** Backups older than 30 days are deleted.

Nightly at 2:15am (`crontab -e`):

    15 2 * * * /home/YOU/timesheet-buddy/scripts/backup.sh >> /home/YOU/timesheet-backups/backup.log 2>&1

Prove one works: `scripts/restore-test.sh BACKUP.dump.age PRIVATE_KEY_FILE`

## Before this goes on the public internet (phase 4)

Login limits use the visitor's address, which currently comes from Tailscale. Behind Cloudflare Tunnel, change it to use
`CF-Connecting-IP`, or people could dodge the limit.
