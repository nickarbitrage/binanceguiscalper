# rascor license server — Cloudflare Worker deployment

This is the **server side** of rascor's license / hardware-binding /
remote-ban system. It runs on Cloudflare's free tier (100k req/day for
Workers, 100k writes/day for D1 — well above what we need).

Cost: **0 ₽**. Always-on, HTTPS by default.

## Prerequisites

- Cloudflare account (free): https://dash.cloudflare.com/sign-up
- Node.js 18+ installed locally (for `wrangler` CLI).

## One-time deployment (5 minutes)

```bash
# 1. Install the Cloudflare CLI.
npm install -g wrangler

# 2. Login via browser.
wrangler login

# 3. Create the D1 SQLite database.
wrangler d1 create rascor-licenses
# → copy the printed `database_id = "xxxx..."` line.

# 4. Paste that database_id into worker/wrangler.toml.
#    Replace "PUT_YOUR_DATABASE_ID_HERE" with the real id.

# 5. Create the tables.
cd worker
wrangler d1 execute rascor-licenses --remote --file=./schema.sql

# 6. Set the admin token (used by admin_cli.py).
wrangler secret put ADMIN_TOKEN
# → paste any long random string, e.g.:
#     openssl rand -hex 32
#   This is the password that protects /admin/* endpoints.  Save it.

# 7. Deploy.
wrangler deploy
# → prints "Published rascor-license to https://rascor-license.<your>.workers.dev"
```

**Save two strings:**

1. The public URL (`https://rascor-license.<name>.workers.dev`) — paste it
   into `rascor/license/client.py` (`LICENSE_SERVER_URL`) before
   building the Windows ZIP.
2. The `ADMIN_TOKEN` — needed by `admin_cli.py` to generate codes.

## Updates

When the Worker code changes:

```bash
cd worker
wrangler deploy
```

## Verify it works

```bash
curl https://rascor-license.<your>.workers.dev/healthz
# → {"ok":true,"service":"rascor-license"}
```

## Generate codes

```bash
# In the bot repo root:
python admin_cli.py gen-daily    10000 --out daily_codes.csv
python admin_cli.py gen-lifetime  1000 --out lifetime_codes.csv
python admin_cli.py gen-unban     1000 --out unban_codes.csv
```

See `admin_cli.py --help` for the full list of commands.

## Free-tier limits

Cloudflare's free tier covers:

| Resource          | Free limit      | We use (estimate)              |
|-------------------|-----------------|--------------------------------|
| Worker requests   | 100,000 / day   | 288 per user / day → 340 users |
| D1 reads          | 5,000,000 / day | trivial                        |
| D1 writes         |   100,000 / day | 288 per user / day → 340 users |
| D1 storage        | 5 GB            | < 1 MB for years               |

If you cross 340 active users / day, Cloudflare's **Workers Paid plan**
costs $5/month and gives 10M req/day — still cheaper than a VPS.

## Troubleshooting

- **"D1_ERROR: no such table"** → forgot step 5 (`wrangler d1 execute`).
- **"unauthorized" on admin endpoints** → ADMIN_TOKEN mismatch. Re-run
  `wrangler secret put ADMIN_TOKEN` and update your local `.env`.
- **Worker URL returns 1101** → check `wrangler tail` for runtime errors.
