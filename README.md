# Formaly pension chat

Agencies upload pension and insurance data and ask questions about it in a
chatbot that answers through the Claude API. **No value that identifies a
person is ever sent to the API.** Rules: [docs/llm-guidelines.md](docs/llm-guidelines.md).

Status: skeleton, database, identity vault, DLP and LLM gateway are built and
tested. File import, chat UI, multi-client tools, limits and audit screens are next.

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
| `app/chat/` | Loads the selected client's data from the analytics schema. |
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

## Remaining risk

- **Names of people who are not clients** (a spouse, a child) cannot be looked
  up. A common Hebrew first name triggers a confirm-or-edit warning; uncommon
  names, nicknames and transliterations pass. The UI hint tells agents not to
  type names.
- **Names that are everyday or domain words** (`config/ambiguous_name_words.txt`,
  `config/dlp_vocabulary.txt`), e.g. "אור" or "הראל", are not treated as a
  client's name when they stand alone. With the other half of the name they are caught.
- **Quasi-identifiers**: age, exact balances and join month together can narrow
  down a person. Multi-client mode will round amounts.
- **False blocks** are possible and intended: an 8-9 digit number that happens
  to pass the ID check digit is blocked.

## Run locally

```bash
sudo -u postgres scripts/dev_db.sh
```

```bash
pip install -e ".[dev]" && cp .env.example .env
```

Fill the keys in `.env`, export it, then:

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
