# Formaly pension chat

Agencies upload pension and insurance data and ask questions about it in a
chatbot that answers through the Claude API. **No value that identifies a
person is ever sent to the API.** Rules: [docs/llm-guidelines.md](docs/llm-guidelines.md).

Status: all parts are built and tested on synthetic data: file import
(Mislaka XML / ZIP, Har HaBituach XLSX / CSV) with a summary, identity vault,
DLP, LLM gateway, single- and multi-client chat, audit log, limits, and the
chat, upload and admin screens. Not yet done: checks against real files, the
real SSO token, and a run against the real Claude API.

## Architecture

```
browser ──JWT──> FastAPI
                   │
     ┌─────────────┼──────────────────────────────┐
     │ chat / API  │ import service (next step)   │
     │ role: app   │ role: import                 │
     ▼             ▼                              ▼
 analytics schema            vault schema (encrypted identities)
 tokens only                 read by: import, reid (display), dlp (blocklist)
     │
     ▼
 LLM gateway ──> DLP scan ──> Claude API ──> DLP scan ──> tokens ──> re-identify for display
 (app/llm_gateway: the only code that imports the Anthropic SDK)
```

| Module | Job |
|---|---|
| `app/auth.py` | Verifies the JWT, yields a `Principal` (user, agency, role). Dev-signed tokens for now. |
| `app/db.py` | Opens a transaction for one principal on one DB role; Postgres RLS filters rows. |
| `app/vault/` | Random tokens, AES-256-GCM field encryption, keyed HMAC for re-upload matching, re-identification, DLP blocklist. |
| `app/dlp/` | ID check digit, phone, e-mail, full dates, client names, known values; question check; streaming guard. |
| `app/llm_gateway/` | Allow-list schemas, per-request policy aliases, outgoing and response DLP, the API call, metadata logging. |
| `app/chat/` | Chat service (tokenized conversation storage, audit), per-agency limits and feature flag, data loading, the three server-side tools. |
| `app/main.py`, `app/web/` | HTTP API with streaming (SSE) and the Hebrew RTL chat screen. Self-hosted Heebo font, strict CSP, no third-party requests. |
| `app/importer/` | Parsers (Mislaka XML validated against the XSDs; Har HaBituach XLSX / CSV) and the import service. Field mapping: [docs/field-mapping.md](docs/field-mapping.md). |
| `app/retention.py` | Daily job: deletes conversations older than 90 days. |
| `config/` | System prompt and DLP word lists (editable without code changes). |

## Database roles

| Role | Can read | Used by |
|---|---|---|
| `formaly_app` | analytics only; an agent sees assigned clients, an agency admin the whole agency | chat, API |
| `formaly_import` | vault + analytics of the uploader's agency, read/write | import service |
| `formaly_reid` | vault, only clients the principal may see | re-identification for display |
| `formaly_dlp` | names, IDs, phones, e-mails, policy numbers of the agency | DLP blocklist, in memory per request |
| `formaly_owner` | owns the schema | migrations only |

## What is sent to the model (single-client chat)

Client token, age, and per policy: a per-request alias (`policy_1`...), product
type, managing company, status, balance, monthly deposit, both fee
percentages, investment track, join month and year, coverage types and amounts.
Nothing else can be sent: `app/llm_gateway/schemas.py` forbids extra fields.

## What is sent to the model ("all my clients")

No rows are sent up front. The model calls one of three server-side tools; the
server validates the arguments (enums taken from the agency's own data, and
numeric ranges; never free text into SQL), runs the query under the asking
user's row-level security, and returns at most 200 rows.

| Tool | Returns |
|---|---|
| `filter_clients` | per client: token, age in a 5-year band, number of policies, total balance, highest accumulation and deposit fee %, total monthly deposit |
| `aggregate_by_company` | per managing company and product type: clients, policies, total balance, fee statistics. No tokens. |
| `get_client_summary` | one client: exact age, policies under per-request aliases, coverages |

Balances and coverage amounts are rounded to ₪1,000 and monthly deposits to
₪100. The full request is DLP-scanned again before every call of the loop, and
the loop is capped at 5 tool rounds. Strict tool schemas (structured outputs),
prompt caching, the Files API and batches are not used.

The DLP blocklist is read on a read-only role, lives in memory for one request,
is never logged and is never cached, so it cannot cross agencies.

## File import

- Uploads are sent one file per request as a raw body and held in memory only
  (50MB limit). Nothing of the raw file is written to disk, stored or logged;
  the file name is echoed to the uploader and kept nowhere.
- Identities (ID or passport number, name, phone, e-mail, address, date of
  birth, policy numbers, a policy owner who is not the insured) go to the vault,
  encrypted. Analytics gets tokens, the age and month/year dates only.
- Health underwriting, exclusions, medical loadings, claims, employer details
  and all free text are never read.
- The same client or policy uploaded again is updated, not duplicated. A
  Har HaBituach file adds premiums and never overwrites Mislaka data.
- A new client is assigned to the agent mapped to the file's distributor number
  (admin screen), otherwise to the uploader. Admins can reassign.
- A fee the source does not give stays empty ("לא זמין"), never 0.

## Checking a real file without sharing it

Run on your own machine, on a real Mislaka or Har HaBituach file:

```bash
python scripts/validate_file.py PATH --out report.json
```

The report holds no values from the file: counts per element, code
distributions (1-3 digit codes only), unknown codes, empty elements, how many
policies have each field the import relies on, and rejected rows by reason and
location. The file name is not in the report. Nothing is written to the
database and nothing is sent anywhere. Read the report before sharing it.
`--show-vocabulary` adds the distinct labels of the Har HaBituach category
columns (branch, product, premium type); that version does contain cell values
and says so at the top.

## Operations

- **Feature flag, rate limit, daily spend limit**: one row per agency in
  `analytics.agency_settings` (defaults: on, 30 requests/minute, $50/day).
  Crossing the spend limit blocks further questions and sends one alert.
- **Audit log**: every question, blocked or answered: who, which client(s), when,
  outcome, tools used. Agency admins read it at `/api/admin/audit`.
- **Alerts** (DLP block, spend limit): always logged; POSTed to `ALERT_WEBHOOK_URL` when set.
- **Stored conversations** hold tokens only and are deleted after 90 days.

## Remaining risk

- **Names of people who are not clients** (a spouse, a child) cannot be looked
  up. A common Hebrew first name triggers a confirm-or-edit warning; uncommon
  names, nicknames and transliterations pass. The UI hint tells agents not to
  type names.
- **Names that are everyday or domain words** (`config/ambiguous_name_words.txt`,
  `config/dlp_vocabulary.txt`), e.g. "אור" or "הראל", are not treated as a
  client's name when they stand alone. With the other half of the name they are caught.
- **Quasi-identifiers**: age, exact balances and join month together can narrow
  down a person. Multi-client mode rounds amounts and bands ages; the range
  filters of `filter_clients` still run on exact values server side, so repeated
  questions could narrow an exact balance or age.
- **False blocks** are possible and intended: an 8-9 digit number in free text
  that happens to pass the ID check digit is blocked. Typed amounts inside data
  objects skip that heuristic but are still compared with every known ID, phone
  and policy number of the agency.

## Run locally

```bash
sudo -u postgres scripts/dev_db.sh
```

```bash
pip install -e ".[dev]" && cp .env.example .env
```

To try the screen with synthetic clients and no API key (answers come from a
canned stand-in that runs through the real gateway, DLP and tools):

```bash
python scripts/dev_server.py
```

Then open `http://127.0.0.1:8000/dev/login` (add `?role=admin` for the agency admin).

For a real setup, fill the keys in `.env`, export it, then:

```bash
alembic upgrade head
```

```bash
uvicorn app.main:app --reload
```

## Tests

```bash
python -m pytest
```

Tests use synthetic data only and never call the real API.
`tests/test_no_identifier_leaves.py` records every request handed to the API
client and fails if any value from the vault appears in one.
