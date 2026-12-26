<img src="app/static/logo.svg" alt="" width="96">

# Timesheet Buddy

**What is it?** A website where each person logs their shifts, sees which days are missing, and checks their
fortnight's hours. They can also text their hours to a WhatsApp bot. The bot asks each night about
days that aren't logged, and sends a PDF and Excel timesheet at the end of every fortnight.

## What it looks like

<p>
  <img src="docs/screenshots/login-light.png" alt="Login page with the logo and the line: Always forgetting to log your hours? Same here. This is built for you." width="32%">
  <img src="docs/screenshots/home.png" alt="This fortnight: total hours worked, a box to type hours into, and the total for each week" width="32%">
  <img src="docs/screenshots/week-light.png" alt="One week, with each shift drawn as a bar with a gap for lunch" width="32%">
  <img src="docs/screenshots/earlier-fortnight.png" alt="An earlier fortnight, with an orange button saying 2 days are not logged yet" width="32%">
  <img src="docs/screenshots/whatsapp-settings.png" alt="WhatsApp page, with the reminder time, timesheet time and file format" width="32%">
  <img src="docs/screenshots/timesheet.png" alt="PDF timesheet with both weeks, totals and a day marked Not recorded" width="32%">
</p>

The hours and phone number in these pictures are made up. The app follows your phone's light or dark setting.

## How it's built

**How does it work?** A Python (FastAPI) app builds each page on the server. There is no JavaScript. Data lives in
PostgreSQL. Both run in Docker. The app only listens on this server, and Tailscale or Cloudflare
passes requests to it over HTTPS.

| File | Job |
|---|---|
| `app/main.py` | Pages and forms |
| `app/shifts.py` | Hours rules, missing days, history, undo |
| `app/shift_parser.py` | Reads "8-6 lunch 12:30-1". Same file as the Discord bot |
| `app/db.py` | Database connection, and what the website and bot may each touch |
| `app/security.py` | Passwords, logins, invites, limits |
| `app/hook.py` | The only public part: Meta's messages and the privacy page |
| `app/whatsapp.py` | Handles stored messages in order and sends the replies |
| `app/bot.py` | What the bot says |
| `app/jobs.py` | Nightly reminders and finished timesheets, once each |
| `app/timesheet.py` | Makes the PDF and Excel files |
| `app/form.py` | Fills in a workplace's own timesheet form instead, if there is one |
| `app/linking.py` | Connecting a WhatsApp to an account with a code |
| `app/migrations/` | Database changes, run once each at startup. Add new files, never edit old ones |
| `scripts/` | Backup, restore test, automated tests |

## Install

You need Docker with the Compose plugin, and Tailscale. Run `git clone` on this repo and work inside it.

1. `cp .env.example .env && chmod 600 .env`, then fill in `DB_PASSWORD` (`openssl rand -hex 24`), `PUBLIC_URL`, and the
   backup and WhatsApp settings below.
2. `scripts/update.sh --downloaded` makes the other passwords, runs the tests, sets up the database and starts everything.
3. `tailscale serve --bg --https=8444 http://127.0.0.1:3060`

**To update later:** `scripts/update.sh`. It backs up, downloads, tests, then switches over, and stops if anything fails.

`PUBLIC_URL` must match the address people open exactly, including the port, or forms are refused.

## WhatsApp

**How does it work?** Meta sends each message to `https://bot.example.com/whatsapp/webhook`. The bot checks
Meta's signature, stores the message, and only then tells Meta it arrived. A worker then saves the hours and the reply
together, and sends the reply. If anything stops halfway, it carries on from there without losing or repeating a change.

The bot is its own container (port 3061). It's built from the same code as the website, but only answers three addresses:
the webhook, the privacy page and a health check. The website doesn't have to be public for the bot to work.

1. Run `scripts/set-whatsapp.sh` to save the Meta settings in `.env`.
2. `docker compose --profile whatsapp up -d --build --wait`
3. Add to the Cloudflare Tunnel `ingress` list, above the final catch-all rule:

       - hostname: bot.example.com
         service: http://127.0.0.1:3061

Always include `--profile whatsapp`, or the bot is left out. Problems show in `docker compose --profile whatsapp logs bot`.
Phone numbers, message text and tokens are never written to the logs.

### Reminders and timesheets

WhatsApp allows ordinary messages for 24 hours after someone last wrote. After that, it only allows wording it has
approved. Run `scripts/whatsapp-templates.sh` once to send the two messages in `app/cli.py` for approval, and again later
to see if they're approved. Until then, people who haven't written for a day don't get reminders or timesheets.

If it's unclear whether a message was sent, a reminder is skipped, but a timesheet is sent again. A second copy is better
than none.

**Using a workplace's own form:** save the blank Excel file as `private/timesheet-template.xlsx`. Everyone's Excel and PDF
timesheets are then made from it, with its formulas and protection kept. It stays out of git. The cells it needs are listed
at the top of `app/form.py`. The manager's box is always left empty, and leave isn't filled in.

To hear about it when the server goes down, point a monitor outside your home at the bot's `/healthz` address.

## Everyday commands

    docker compose exec web python -m app.cli invite
    docker compose exec web python -m app.cli reset-link you@example.com
    docker compose exec -T web python -m app.cli import-hours you@example.com < ~/discord-bot-main/hours.json

The import only checks the file until you add `--save` after the email. It is safe to run again.
It **overwrites** days on the website that differ from the file.

## Backups

Install the tools with `sudo apt install age rclone`, then run `rclone config` to connect storage away from this server and
set `BACKUP_REMOTE` in `.env`. Without it, backups stay on this server and the script reports a failure.

`scripts/backup.sh` locks the backup with a public key, so this server can't open its own backups. Make the key pair with
`age-keygen`, keep the private key in a password manager, and put only the public key in `.env`.
**Without the private key, backups can't be opened.** Backups older than 30 days are deleted.

Nightly at 2:15am (`crontab -e`):

    15 2 * * * /home/YOU/timesheet-buddy/scripts/backup.sh >> /home/YOU/timesheet-backups/backup.log 2>&1

Prove one works: run `scripts/restore-test.sh BACKUP.dump.age -`, paste the private key, then press Ctrl+D. The key is
never saved on this server.

## Putting the website online

The website and the bot can share one address. In the Cloudflare Tunnel `ingress` list, in this order:

    - hostname: timesheets.example.com
      path: ^/(whatsapp/webhook|privacy|healthz)$
      service: http://127.0.0.1:3061
    - hostname: timesheets.example.com
      service: http://127.0.0.1:3060

Then run `scripts/go-public.sh timesheets.example.com`. It changes `PUBLIC_URL`, and counts login tries by the address
Cloudflare reports. Only set `VISITOR_IP_HEADER` when every visitor comes through Cloudflare. Sign up still needs an invite.

## Security

- The website and bot each have their own database user, listed in `app/db.py`. The bot can't read emails, passwords,
  logins or invites, so a break-in there doesn't reach them.
- Passwords are stored with Argon2id. Logins, invites and reset links are stored only as hashes.
- Password tries are limited per person, per visitor and in total. A stranger can't lock someone out from one address.
- Every page and form is tested against someone with no account, a forged form, and another person's account
  (`tests/test_attacks.py`).
- Invite and reset codes are in links, so they expire, work once, and are never logged here.
