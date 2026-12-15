# Orangeville policy desk

A web app for All-Risks Insurance Brokers (Orangeville) that tracks every policy from the moment a broker asks for it to be uploaded until head office pays it, then runs the monthly broker payroll and builds each broker's statement.

It replaces three spreadsheets:

| Sheet | Replaced by |
|---|---|
| Uploading sheet | **Add policy** (brokers and staff) and the **Upload queue** (staff) |
| AR Daily Account | **Policies** (one row per policy term) and **Payroll** (head office statement import and matching) |
| Brokers 2026 | **Broker statements** (PDF, same approved layout), **Brokers** (rates) and **My statements** for each broker |

## Who can do what

| | Owners | Office staff | Brokers |
|---|---|---|---|
| Add a policy to upload | any broker | any broker | their own only |
| See policies | all | all | their own only |
| Mark uploaded, enter policy #, mark lost or cancelled | yes | yes | no |
| Renewals page | yes | yes | no |
| Import head office's statement | yes | no | no |
| Exceptions: give a held line to a broker, match again | yes | yes | no |
| Approve payroll, add charge-backs and adjustments | yes | no | no |
| Download or email broker statements | yes | download only | their own, after approval |
| Brokers and rates, people, activity log | yes | no | no |

## The monthly routine

1. **During the month.** Brokers (or staff) add each new policy on **Add policy**. Staff upload it to head office, click **Uploaded**, then enter the policy number when it's issued.
2. **Renewals.** Near month end, open **Renewals** for next month and click **Add these as expected renewals**. Mark the ones that don't renew as **Lost**.
3. **Statement day.** An owner opens **Payroll → Import a statement**, uploads head office's PrdRpt PDF, and copies the figures from page 1 of the Commission Summary: overrides, E&O, VOIP, total transfer and the AR charge-backs (one per line: `client | policy # | balance | account executive`). Matching runs straight away.
4. **Check.** Both boxes on the month page should say **Adds up** and **Matches**. On **Exceptions**, deal with held lines. The best fix is to add the missing policy, then click **Match again**. Otherwise, give the line to a broker; that choice is kept if matching runs again.
5. **Approve.** An owner clicks **Approve payroll**. Every matched policy becomes Paid with head office's premium and rate. Renewals head office paid that weren't in the app are added. Every broker's PDF statement is built.
6. **Send.** Click **Email to brokers**, or **Download all statements (ZIP)**. Brokers can also open theirs under **My statements**.

## How the pay is worked out

The same rules as the payroll skills, confirmed by Gautam in December 2026. The app reproduced November 2026 line for line: A 431 / A0 4 / B 40 / C 733 / D 8, $90,824.27 broker pay, and the same broker for every line.

- Head office's statement is the source of truth. Its commission is the branch's 75%; total commission = commission ÷ 0.75.
- **Owners** (Kevin Parmar, Apurav Gupta) get 75% of total, so the whole branch share. The **House** account gets 0%.
- **Producers head office knows** (they have a memo section) get head office's own amount on lines it codes to them, and otherwise their usual head office rate.
- **Everyone else** gets their rate on the Brokers page, or 50% if none is set.
- **Changes and cancellations** are charged to whoever owns the policy. **AR charge-backs** go to the policy's broker, or else head office's account executive.
- A broker with **no policies in the last 3 months**, or marked inactive, has their lines go to the house.
- E&O, VOIP and overrides stay at business level. A negative month is called out and deducted later.

Each line on the statement gets one outcome:

| | Meaning | What approval does |
|---|---|---|
| A | Pays an unpaid policy term (matched by policy #, or by client name plus start date within 7 days) | Marks the term Paid |
| A0 | Reversed on the same statement (nets to zero) | Nothing |
| B | A renewal or new term that isn't in the app; the policy's last owner is paid | Adds the term as Paid |
| C | A change, cancellation, rewrite, or an adjustment to a term already paid | Shows on the owner's statement |
| D | No owner found: held, not paid | Stays held |
| M | A held line you gave to a broker by hand | Shows on their statement |

## Deploying

The app is a standard Django site with a Postgres database. PDFs are stored in the database, so one database backup holds everything and the app runs on hosts whose disk is wiped on every deploy.

Client names, policy numbers and premiums are personal information. Put the app on a managed service in a **Canadian region**, with HTTPS and automatic database backups. Don't put it on a home server.

### Option 1: a managed platform (recommended)

Any platform that runs a Dockerfile and offers managed Postgres works, for example Render, Railway, Fly.io, DigitalOcean App Platform, AWS App Runner with RDS, or Azure Container Apps. Pick a Canadian region (Toronto or Montreal) for both.

1. Put this folder in a private Git repository and connect it to the platform as a **web service built from the Dockerfile**.
2. Create a **managed Postgres** database in the same region, with daily backups on. The platform gives you its `DATABASE_URL`.
3. Set the environment variables from `.env.example`: `SECRET_KEY` (a long random string), `DEBUG=0`, `ALLOWED_HOSTS`, `CSRF_TRUSTED_ORIGINS`, `SITE_URL`, `DATABASE_URL`, and the email settings for invites and statements.
4. Deploy. On start, the container runs the database migrations, creates the Owners and Office staff groups, and starts the web server on `$PORT` (8000 if unset).
5. Open the platform's shell for the service and do the first-time setup below.

### Option 2: one machine with Docker Compose

On a cloud VM in Canada with Docker installed:

```bash
cp .env.example .env        # fill it in
docker compose up -d --build
docker compose exec web python manage.py createsuperuser
```

Put a reverse proxy with HTTPS in front (Caddy is the simplest), and back up the `pgdata` volume, for example with a nightly `pg_dump` to cloud storage.

### First-time setup

```bash
# 1. Your own login (an administrator; also add yourself to Owners on the People page)
python manage.py createsuperuser

# 2. Load the history from the two Google Sheets exports (File > Download as text, one block per tab)
python manage.py import_sheets "AR Daily Account.txt" "Brokers 2026.txt" \
    --rate "Sanjeev Malik=0.25" --rate "Dilpreet=0.25" --close-before 2025-12

# 3. Invite people (or use the People page)
python manage.py invite_user kevin@yourbrokerage.ca --owner --broker "Kevin Parmar" --base-url https://desk.yourbrokerage.ca
python manage.py invite_user office@yourbrokerage.ca --staff --base-url https://desk.yourbrokerage.ca
python manage.py invite_user gurpreet@example.com --broker Gurpreet --base-url https://desk.yourbrokerage.ca
```

About the import:

- Every month tab becomes policy terms, paid or not as ticked in the sheet. Brokers and their aliases (Bhanu → Bhavitesh Garg, Anandbhai → Anand Parmar, Serveright → Amit) and the rate card come along.
- `--rate` overrides a rate from the Brokers export. Rates can be changed later on the Brokers page, with the date they start.
- `--close-before 2025-12` imports unpaid terms from before December 2025 as Lost, so the open list starts clean. If head office pays one later, it still matches.
- The import also creates a separate broker for each spelling it doesn't know (for example "Mahendar" next to "Mahender Singh Malik"). Fix these on the broker's page with **Same person as another broker? → Merge**.

### Switching over safely

Run one month both ways. Import the history as above, import the latest head office statement, and check that the pay by broker matches what the sheets gave. Then stop updating the sheets and keep them read-only as an archive.

## Security

- Each person has their own login. Brokers only ever see their own policies and statements, after approval.
- Passwords are at least 10 characters. Sessions end after 12 hours. Cookies are HTTPS-only when `DEBUG=0`.
- When someone leaves, click **Disable** on the People page. For a broker, also untick **Active** on their broker page.
- **Activity** logs every change: who submitted, uploaded, edited, matched, assigned, approved and emailed what.
- `/admin/` is Django's admin, for administrators only. Use it to fix data the pages don't cover.

## Working on the code

```bash
pip install -r requirements.txt      # also needs pdftotext (poppler-utils)
DEBUG=1 python manage.py migrate
DEBUG=1 python manage.py runserver
DEBUG=1 python manage.py test desk  # 19 tests, made-up data only
```

With no `DATABASE_URL`, the app uses a local SQLite file.

| Where | What |
|---|---|
| `desk/engine/parser.py` | Reads head office's PrdRpt PDF (via `pdftotext -layout`) |
| `desk/engine/matching.py` | Matching and pay rules, ported unchanged from the payroll skill's `reconcile.py` and `rates.py` |
| `desk/engine/make_statement.py` | The locked broker statement layout (layout 1.0, Dec 2026). Don't edit it. |
| `desk/services.py` | Import, match, approve, broker statements, renewals, charge-backs, merge brokers |
| `desk/importers.py`, `management/commands/import_sheets.py` | The one-time import from the Google Sheets exports |
| `desk/models.py` | Broker, Rate, Insurer, Client, Policy, PolicyTerm, Statement, StatementLine, Adjustment, BrokerStatement, AuditEvent |
| `desk/views.py`, `desk/templates/desk/` | The pages |

Other commands: `import_statement` (the statement import from the command line), `generate_renewals --month 2027-01`, `setup_roles`, `invite_user`.

## Not included yet

- The Commission Summary PDF is partly images, so its figures are typed in on the import page rather than read automatically.
- No two-factor sign-in. If your host offers a sign-in gateway (for example Cloudflare Access), put it in front of the app.
- No client documents (applications, pink slips). Policies hold the payroll facts only.
