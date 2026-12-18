# Orangeville policy desk

A web app for All-Risks Insurance Brokers (Orangeville) that tracks every policy from the moment a broker asks for it to be uploaded until head office pays it. Monthly broker payroll is done outside the app, by the Accounting login with the separate payroll tool (`orangeville-payroll`), and the result is uploaded back: paid policies and PCH changes are marked Settled, renewals added, and each broker's statement posted.

It replaces three spreadsheets:

| Sheet | Replaced by |
|---|---|
| Uploading sheet | **Add policy** (brokers and staff) and the **Upload queue** (staff) |
| AR Daily Account | **Policies** (each policy with its renewal history; each client with their policies) and **Payroll** (download policies for the payroll tool, upload its result) |
| Brokers 2026 | **Broker statements** (PDF, same approved layout), **Brokers** (rates) and **My statements** for each broker |

## Who can do what

| | Owners | Office staff | Accounting | Brokers |
|---|---|---|---|---|
| Add a policy to upload | any broker | no | no | their own only |
| Policies list | all | no (they open policies from the upload queue) | all (look only) | their own only |
| Pick up an upload, mark it uploaded with its policy #, mark a PCH done, mark lost or cancelled | yes | yes | no | no |
| Ask for a policy change (PCH) | any policy | any policy | no | their own policies |
| Renewals: renew, send an expected renewal for upload, mark not renewing | everyone's | no | no | their own clients |
| Payroll: download policies, upload the payroll result, see each month, email or download statements | no | no | yes | no |
| Payroll totals (one line per month: commission, broker pay, branch share, held, transfer) | yes | no | yes | no |
| Broker statements | their own, as a broker | no | everyone's | their own, under **My statements** |
| Brokers and rates, people and roles, activity log | yes | no | no | no |

Accounting is kept separate from the owners on purpose: owners see monthly totals, not each broker's pay.

Home pages differ by role. Office staff see stats on their own work (uploading now, PCHs in progress, done this month and to date) and what's waiting. Brokers see pending follow-ups, open PCHs, premium written this month and policies pending upload, then their follow-up list and recent policies. The upload queue page has two queues: new policies, and policy changes (PCH).

## The monthly routine

1. **During the month.** Brokers (or staff) add each new policy on **Add policy**. It appears in the **Upload queue** as *Waiting to upload*.
   - Staff click **Pick up**, so everyone can see who has it and how long it has been in progress. It is now *Processing upload*; this can take a couple of hours or a couple of days.
   - When head office has it, staff type the policy number and click **Mark uploaded**. A policy can't be marked uploaded without a policy number. There is no separate "issued" step.
   - **Follow-up (broker).** An uploaded policy is *Pending follow-up*: the broker waits for the insurer's documents in SIG (usually 1–2 days), checks them, sends them to the client and clicks **Follow-up complete**. Each broker's home page lists their follow-ups in their own section, red after 2 days. The office can complete one too.
   - It's then *Pending payment* until the payroll month that pays it is uploaded, when it becomes *Settled*.
   - **Policy changes (PCH).** A broker opens one of their policies, types the change needed in the box, picks how urgent it is (**green** routine, **yellow** soon, **red** urgent) and sends it. It joins the Upload queue marked **PCH**, with red requests at the top, then yellow, then everything else oldest first. The broker or the office can change the urgency until it's done. Staff pick it up (*Processing*) and click **Done** when it's complete, with an optional note the broker can read. Then it follows the same path as a new policy: *Pending follow-up* (the broker sends the new documents to the client and clicks **Follow-up complete**, or **No premium change** to settle it straight away), *Pending payment*, and *Settled* when a payroll upload shows head office paid a PCH on that policy. The office can **Mark settled** one head office never pays.
   - **History.** Every action is recorded with who did it, which client and policy it was about, and what changed from → to (status, policy #, premium, urgency, rates...). The office sees the full timeline at the bottom of each policy page; owners see everything on **Activity**, with a search box.
   - Colours follow the AR sheet: red is waiting for the office, yellow is being processed, orange is pending follow-up, blue is pending payment, green is settled, purple is a PCH.
   - **Links.** Every policy has its own address, `/policies/<number>/`. **Copy link** on the policy page copies it; whoever opens it signs in (if they aren't already) and lands on that policy, provided they're allowed to see it. Each client has a page too, listing all their policies.
2. **Renewals (brokers).** Each broker opens **Renewals** for next month and, for each of their clients' policies due, clicks **Renew** (it goes to the upload queue) or **Not renewing**. Optionally, **Add these as expected renewals** lists them with last year's premium, to **Send for upload** once confirmed.
3. **Statement day (Accounting).** Open **Payroll → Download policies**. Run the payroll tool (or ask Claude with the `orangeville-payroll` skill) with that file, head office's PrdRpt PDF, the Commission Summary figures and any AR charge-backs. It checks that the month adds up and matches head office's transfer, asks who each held line belongs to, and makes every broker's statement plus one upload ZIP.
4. **Upload (Accounting).** **Payroll → Upload payroll** with the ZIP. Every paid policy becomes Settled with head office's premium and rate, PCH requests head office paid are settled, renewals head office paid that weren't in the app are added, each broker's PDF goes to their **My statements**, and the owners' **Payroll totals** get the month. The upload is refused if policies changed since the download (download again and rebuild). Uploading the same month again replaces it.
5. **Send.** On the month's page, click **Email statements**, or **Download all statements (ZIP)**.

## How the pay is worked out

In the payroll tool, not in this app; see its README for the rules. Run on November 2026 through this app's download and upload, it gives the same result as the old built-in payroll: 426 policies paid, 40 renewals added, 26 statements, $90,826.67 broker pay.

## Trying it on your own computer

You need Python 3.13 (on a Mac: `brew install python@3.13`). Without `DATABASE_URL` the app uses a local SQLite file, so no database server is needed.

```bash
python3.13 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
export DEBUG=1                       # required locally; set it again in every new Terminal window
python manage.py migrate
python manage.py setup_roles
python manage.py createsuperuser     # sign in with this *username*, not an email
python manage.py seed_demo           # optional: made-up brokers, policies and an uploaded November payroll
python manage.py runserver           # then open http://127.0.0.1:8000
```

`seed_demo` only runs with `DEBUG=1`. Add `--reset` to wipe the app's data and start again. Sample logins (password `demo-password-1`): `owner@demo.test`, `staff@demo.test`, `accounting@demo.test`, `bob@demo.test`, `hana@demo.test`, `priya@demo.test`. A superuser counts as an owner.

## Deploying

The app is a standard Django site with a Postgres database. PDFs are stored in the database, so one database backup holds everything and the app runs on hosts whose disk is wiped on every deploy.

Client names, policy numbers and premiums are personal information. Put the app on a managed service in a **Canadian region**, with HTTPS and automatic database backups. Don't put it on a home server.

### Option 1: a managed platform (recommended)

Any platform that runs a Dockerfile and offers managed Postgres works, for example Render, Railway, Fly.io, DigitalOcean App Platform, AWS App Runner with RDS, or Azure Container Apps. Pick a Canadian region (Toronto or Montreal) for both.

1. Put this folder in a private Git repository and connect it to the platform as a **web service built from the Dockerfile**.
2. Create a **managed Postgres** database in the same region, with daily backups on. The platform gives you its `DATABASE_URL`.
3. Set the environment variables from `.env.example`: `SECRET_KEY` (a long random string), `DEBUG=0`, `ALLOWED_HOSTS`, `CSRF_TRUSTED_ORIGINS`, `SITE_URL`, `DATABASE_URL`, and the email settings for invites and statements.
4. Deploy. On start, the container runs the database migrations, creates the Owners, Office staff and Accounting groups, and starts the web server on `$PORT` (8000 if unset).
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

Run one month both ways. Import the history as above, run the payroll tool on the latest head office statement with a policies download, and check that the pay by broker matches what the sheets gave. Then stop updating the sheets and keep them read-only as an archive.

## Security

- Each person has their own login. Brokers only ever see their own policies and statements. Owners see payroll totals only; broker-by-broker pay is for the Accounting login.
- Passwords are at least 10 characters. Sessions end after 12 hours. Cookies are HTTPS-only when `DEBUG=0`.
- When someone leaves, click **Disable** on the People page. For a broker, also untick **Active** on their broker page.
- **Activity** logs every change: who submitted, uploaded, edited, downloaded policies, uploaded payroll and emailed what.
- `/admin/` is Django's admin, for administrators only. Use it to fix data the pages don't cover.

## Working on the code

```bash
pip install -r requirements.txt
DEBUG=1 python manage.py migrate
DEBUG=1 python manage.py runserver
DEBUG=1 python manage.py test desk  # made-up data only
```

With no `DATABASE_URL`, the app uses a local SQLite file.

| Where | What |
|---|---|
| `desk/payroll_io.py` | The policies download and the payroll upload (format `policy-desk-export` / `policy-desk-payroll`, version 1) |
| `desk/services.py` | Renewals, merge brokers, statements ZIP, emailing statements |
| `desk/importers.py`, `management/commands/import_sheets.py` | The one-time import from the Google Sheets exports |
| `desk/models.py` | Broker, Rate, Insurer, Client, Policy, PolicyTerm, PolicyChange, Statement (one uploaded payroll month), BrokerStatement, AuditEvent |
| `desk/views.py`, `desk/templates/desk/` | The pages |

Other commands: `generate_renewals --month 2027-01`, `setup_roles`, `invite_user`.

## Not included yet

- No two-factor sign-in. If your host offers a sign-in gateway (for example Cloudflare Access), put it in front of the app.
- No client documents (applications, pink slips). Policies hold the payroll facts only.

## Account exec and account rep

Each broker can have a parent broker (Brokers page). When a broker with a parent adds a policy, the parent is the
account exec and the broker is the account rep. Without a parent, the broker is the account exec and Deepa Gupta (the
active login named Deepa Gupta, or the login whose email is in `DEFAULT_ACCOUNT_REP_EMAIL`) is the account rep.

## Clearing all data

    docker compose exec web python manage.py clear_data --yes

Deletes every policy, client, broker, rate, insurer, payroll month, statement, change request and history entry.
Login accounts are kept.
