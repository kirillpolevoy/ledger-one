# Deploying the daily pull, weekly digest, and monthly review

## Option 1: GitHub Actions (recommended)

The code can live in a public or private repo. Secrets must stay in GitHub Actions secrets, local env files, or your hosting provider's secret store. Then:

1. Add three repo secrets in Settings → Secrets and variables → Actions:
   - `SIMPLEFIN_ACCESS_URL`
   - `DATABASE_URL`
   - `ANTHROPIC_API_KEY`
2. Add a fourth secret, `CATEGORIES_YAML`, holding your category list: `gh secret set CATEGORIES_YAML < config/categories.yaml`. `config/categories.yaml` is gitignored, so this is the only way CI sees your list; the run fails if it's unset. Re-run the command whenever you edit the local file — the secret is write-only, so nothing flags drift.
3. The workflow at `.github/workflows/pull.yml` runs daily at 18:00 UTC. Adjust the cron expression as desired, but fire it *after* your bank's daily SimpleFIN refresh (see "Picking a cron time" below).
4. Trigger a manual run from the Actions tab to verify. The categories step logs `N categories loaded` — it should match your local list (plus `Uncategorized`).

SimpleFIN enforces a limit of ~24 API calls per day per access token. Once daily is well under that.

## Option 2: Railway

1. Create a Railway project from this repo.
2. Add the three secrets as environment variables, and make sure `config/categories.yaml` exists in the deployed checkout (it's gitignored).
3. Enable the "Cron" feature and set the schedule to `0 18 * * *` running `python scripts/pull.py --days 32` (see "Pull window" below — do not narrow this).

## Option 3: Local crontab

```
0 18 * * * cd /path/to/ledger-one && .venv/bin/python scripts/pull.py --days 32 >> /tmp/ledger-one.log 2>&1
```

Make sure `.env` is present at the project root so `python-dotenv` picks up the credentials.

## Pull window: why `--days 32`

The pull reconciles pending rows by feed absence: a pending inside the refetch window that SimpleFIN no longer reports gets deleted (it settled under a new id, or the hold was released). That's only sound if every still-live pending is re-fetched on every run — 32 days covers ~31-day hotel/rental holds, and a 2-day buffer at the window edge protects against SimpleFIN's day-precision date filter. Pulling more days is near-free: only genuinely new transactions get categorized. If you narrow the window, pendings older than `days - 2` silently stop being reconciled. (The CLI default is `--days 7` for quick manual runs; scheduled runs should always pass `--days 32`.)

## Picking a cron time

SimpleFIN syncs each linked bank on its own ~24h cadence. If your cron fires *before* SimpleFIN's daily refresh for a given bank, that day's new transactions land in the pull the *next* day — one-day lag, indefinitely. Pick a UTC hour that falls after the latest-refreshing bank (observe the `balance-date` on the payload; see `project_simplefin_silent_staleness` memory for the rationale).

For US East Chase, SimpleFIN refresh has been observed around 13:00 UTC; 18:00 UTC gives a ~5h buffer for jitter. If you add a bank later that refreshes later in the day, shift the cron.

## Failure behavior

The pull script exits **non-zero** (GitHub Actions run goes red) when:
- Required env vars are missing (`SIMPLEFIN_ACCESS_URL`, `DATABASE_URL`, `ANTHROPIC_API_KEY`).
- The `SIMPLEFIN_ACCESS_URL` fails validation (not HTTPS, or host doesn't match `*.simplefin.org`).
- An account's `balance_date` is more than 36h behind `now()` — this is how silent SimpleFIN bank-connection staleness gets surfaced, since `errors: []` in the payload does **not** guarantee the bank connection is healthy. Check which connection is stale and re-authenticate it at [bridge.simplefin.org](https://beta-bridge.simplefin.org).

Expected successful run output ends with a one-line `Pull complete: {...stats...}`. Full key set: `accounts`, `transactions_fetched`, `pending_inserts`, `posted_inserts`, `pending_to_posted_transitions`, `duplicate_pending_suspects`, `pendings_dropped`, `override_matches`, `learned_matches`, `ai_calls`, `upserted`, `dry_run`, `errors`, `stale_account_count`.

- Freshness diagnostics report only the stale-account count and oldest age, not account labels.
- `pendings_dropped` counts stale pendings deleted by feed-absence reconciliation; each dropped row (date, description, amount, id) is logged just above the stats line. Nonzero values are routine.
- If `duplicate_pending_suspects > 0`, Chase (or another bank) may be re-issuing transaction IDs on pending→posted — see the upsert design note in the README.
- Reconciliation is skipped (with a log line saying why) when the feed is empty or SimpleFIN reported errors — absence can't be trusted on incomplete data.

## Weekly digest trigger

`.github/workflows/digest.yml` (Mondays 19:00 UTC — one hour after the daily pull, so posted transactions settle first) runs no digest logic itself. It curls an HTTPS endpoint in your companion layer (see `references/extending.md`), which builds and sends the digest and records a `digest_runs` row on its side. This repo is only the cron trigger; the endpoint, email delivery, and the `digest_runs` table all live in the companion repo, not in this schema.

Setup:

1. Deploy a digest endpoint in your companion app.
2. Add two repo secrets: `LEDGER_DIGEST_URL` (the endpoint URL) and `LEDGER_DIGEST_CRON_SECRET` (sent as `Authorization: Bearer ...`; the endpoint must verify it).
3. Verify with a manual run from the Actions tab using the `dry_run` input — it appends `?dryRun=true`, so no email is sent and no `digest_runs` row is written. Scheduled runs always hit the live path.

Not running a digest? Delete `digest.yml` or disable the workflow in the Actions tab — with the secrets unset it fails loudly (red run) rather than silently skipping.

## Monthly review trigger

`.github/workflows/monthly.yml` fires on the 3rd of each month at 19:00 UTC and curls a review endpoint in your companion layer, which reviews the month that just closed. The 3rd, not the 1st: charges from the month's last days are still pending on the 1st, and the review counts settled spend only. Like the digest trigger, it runs no review logic itself.

Setup:

1. Deploy a monthly review endpoint in your companion app.
2. Add one repo secret, `LEDGER_MONTHLY_URL` (the endpoint URL). It reuses `LEDGER_DIGEST_CRON_SECRET` as its bearer.
3. Verify with a manual run from the Actions tab: `dry_run` appends `?dryRun=true` (nothing is sent; the log prints the totals and the analysis), and `month` (YYYY-MM) re-runs a past closed month.

Not running a review? Delete `monthly.yml` or disable it in the Actions tab — with `LEDGER_MONTHLY_URL` unset it fails loudly.

## Upgrading to the `business` flag

`Business Expense` used to be a category; it's now a flag (`transactions.business`, `category_overrides.business`). To convert an existing ledger, in this order:

1. Apply `scripts/migrations/2026-09-28-add-business.sql`.
2. Deploy the new pull code: merge to main, since the scheduled pull runs from main. A pull from older code files charges from a converted "always business" override with `business = false`.
3. Remove `Business Expense` from `config/categories.yaml`, then refresh CI's copy: `gh secret set CATEGORIES_YAML < config/categories.yaml`.
4. `python scripts/migrate_business_expense.py` — a dry run. It prints the report, rolls back, and writes `business_migration_plan.json`: each row's and override's new category.
5. Review the plan. Fix any category the AI got wrong. The file holds transaction descriptions, so keep it out of git.
6. `python scripts/migrate_business_expense.py --apply --plan business_migration_plan.json` — commits exactly the plan, with no AI calls. It aborts with nothing written if the `Business Expense` rows or overrides changed since step 4 (re-run the dry run), if a category isn't in the categories file, or if anything is `Uncategorized` (rows may be, with `--allow-uncategorized`; overrides never).

Run it outside the 18:00 UTC pull window. It's safe to re-run: every run tags rows whose merchant has a business override, so it repairs charges an older pull filed as personal. It also keeps each migrated merchant's learned mapping sane: a real category from before is restored, otherwise the merchant gets the most common real category among its migrated rows, or no mapping (never `Uncategorized`).

## Caveats

- **Never commit `.env` or `.env.test`.** They are local secret files and should stay out of git.
- **Secret masking:** GitHub Actions masks secrets that match exact strings. `ledger-one` never prints the access URL, but if you add logging, audit it first.
- **Per-account bank errors:** the SimpleFIN payload's own `errors`/`errlist` fields are logged as warnings but do not fail the run. Stale balance-date is the gate that actually fails runs.
- **60-day auto-disable:** on public repos GitHub disables scheduled workflows after 60 days without repo activity (state `disabled_inactivity`) — no red run, just an email, and pulls quietly stop. Each workflow's `keepalive` job resets its own timer by calling the enable endpoint on every run. A workflow you disable by hand stays disabled: it never runs, so it never re-enables itself. If one lapses anyway: `gh workflow enable pull.yml`, then `gh workflow run pull.yml` to fill the missed day.
