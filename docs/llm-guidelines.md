# Claude API with Sensitive Data — Development Guidelines

Nov 24, 2026 · @ilanit hazan

No request to the Claude API may contain data that identifies a person. Every call goes through our pseudonymization gateway, and only the fields the task needs leave our servers.

## Purpose and scope

These rules apply to any Formaly code that sends data to an external LLM API (Claude via Anthropic, AWS Bedrock or Google Vertex). They cover:

- Mislaka Pensionit (המסלקה הפנסיונית) files and responses
- Har HaBituach (הר הביטוח) data
- Client, policy and agent data from Formaly's CRM and digital processes
- Any uploaded document (forms, PDFs, scans) that may hold personal details

If you are not sure whether a field is sensitive, treat it as sensitive and ask before you ship.

## Golden rules

1. **No direct identifiers leave our servers.** No ID number (ת"ז), name, phone, email, address, policy number or account number. Ever.
2. **Minimum data.** Send only the fields this specific prompt needs. "Might be useful" is not a reason.
3. **One door out.** Every LLM call goes through the shared gateway service. No direct calls to the API from feature code.
4. **Block, don't trust.** The gateway scans every outgoing payload and rejects it if it finds an identifier. A rejected call fails loudly; it is never sent "just this once".
5. **Re-identify only at home.** Tokens are mapped back to real people only inside our database, after the response returns.
6. **The model advises, people decide.** LLM output shown to agents or clients is labeled as AI-generated and is never the sole basis for a recommendation that has regulatory weight.

Test: if someone stole our request log, could they tell who the person is? If yes, we sent too much.

## Architecture

&#91;embedded content: LLM gateway data flow · 6 steps\]

Feature code never calls the API directly. It hands raw data to the gateway, which strips and tokenizes it, scans it, sends it, checks the answer and maps tokens back. The token vault never leaves our servers.

## What may and may not be sent

Default is **not allowed**. A field goes out only if it is in the "Send" or "Transform" rows below and the prompt actually uses it.

| Field | Rule | What goes out instead |
| --- | --- | --- |
| ID number (ת"ז) | Never | Random token, e.g. `client_8f3a` |
| Full name, first name | Never | Token, or "the client" |
| Phone, email, street address | Never | Nothing |
| Policy / fund account number | Never | Per-request token, e.g. `policy_1`, `policy_2` |
| Employer name and employer ID (ח.פ.) | Transform | Category: "employer A", "public sector", "self-employed" |
| Date of birth | Transform | Age in years |
| Exact dates (joining, last deposit) | Transform | Month and year, or months since |
| City | Transform | District, or drop it |
| Balances, deposits, salary base | Send if needed | Round when exact values don't change the answer |
| Management fees (deposit / accumulation) | Send | As is |
| Product type, managing company, investment track | Send | As is |
| Insurance coverages (death, disability) | Send | Amounts and types only |
| Gender, marital status, number of children | Send only if the calculation needs it | As is |
| Health details, medical underwriting | Never | Nothing; out of scope for LLM calls |
| Free text fields, notes, scanned documents | Never raw | Extract the needed fields in our code first, then send those |

A combination of transformed fields can still identify someone (age + rare employer + exact balance). When a request carries several quasi-identifiers, generalize one more step.

## Implementation

### 1. Pseudonymize

- Generate tokens with a cryptographically random generator (UUID4 or `secrets`). Never hash the ID number: a hash of a 9-digit ID can be reversed by brute force in seconds.
- Store the token-to-person map only in our database, encrypted, with access limited to the gateway service.
- Use **per-request** tokens for policy and account numbers, so the same policy never gets the same token in two requests.

### 2. Build the payload from an allow-list

- Each use case has its own schema (e.g. `PensionReviewInput`) that lists the allowed fields. The builder copies only those fields; anything else is dropped.
- Never serialize a whole CRM or Mislaka object into the prompt.

### 3. Validate before sending (DLP)

The gateway runs these checks on the final JSON and the prompt text. Any hit = reject and log the reason (not the value):

- Any 9-digit number (with or without leading zeros) that passes the Israeli ID check digit
- Israeli phone patterns (`05X-XXXXXXX`, `+972`), email addresses
- Strings that match a name list from the client record being processed
- Policy / account number patterns of the managing companies we work with

### 4. Write the prompt

- Put fixed instructions in the system prompt; put client data in a clearly marked data block.
- Tell the model to refer to people only by their token and to return structured JSON.
- Do not ask the model to "remember" anything between calls; each call carries what it needs.

### 5. Handle the response

- Validate the JSON against a schema before using it.
- Run the same DLP scan on the response (it should contain no identifiers; if it does, something leaked in).
- Map tokens back to real records in our code, then delete the per-request token map.

### Sketch

```python
import secrets, re, anthropic

client = anthropic.Anthropic()  # key from the secrets manager, never in code

def israeli_id_ok(s: str) -> bool:
    s = s.zfill(9)
    total = sum(sum(divmod(int(d) * (1 + i % 2), 10)) for i, d in enumerate(s))
    return total % 10 == 0

def contains_identifier(text: str) -> bool:
    for m in re.findall(r"\b\d{5,9}\b", text):
        if israeli_id_ok(m):
            return True
    return bool(re.search(r"(\+972|\b05\d)[-\s]?\d{7}|[\w.+-]+@[\w-]+\.[\w.]+", text))

def build_payload(client_rec, policies):
    token = "client_" + secrets.token_hex(4)
    mapping = {token: client_rec.id}
    items = []
    for p in policies:
        ptoken = "policy_" + secrets.token_hex(3)
        mapping[ptoken] = p.policy_number
        items.append({
            "policy": ptoken,
            "product": p.product_type,
            "company": p.managing_company,
            "balance": round(p.balance, -3),
            "fee_deposit_pct": p.fee_deposit,
            "fee_accum_pct": p.fee_accumulation,
            "track": p.investment_track,
        })
    payload = {"client": token, "age": client_rec.age, "policies": items}
    return payload, mapping

def ask_claude(payload: dict) -> str:
    body = str(payload)
    if contains_identifier(body):
        raise ValueError("DLP: identifier found, request blocked")
    msg = client.messages.create(
        model="claude-sonnet-5-5",
        max_tokens=2000,
        system="You analyse pension portfolios. Refer to people and policies only by their tokens. Reply in JSON.",
        messages=[{"role": "user", "content": body}],
    )
    out = msg.content[0].text
    if contains_identifier(out):
        raise ValueError("DLP: identifier in response")
    return out
```

The sketch shows the shape only. The real gateway needs tests, the full pattern list and the per-use-case schemas.

## Platform, contract and keys

Pseudonymization is our main protection; the contract is the second layer. Both are required.

**Anthropic API terms (checked 2026-11-24, re-check before go-live)**

- Commercial API data is not used for model training unless the customer opts in ([Anthropic data retention](https://platform.claude.com/docs/en/build-with-claude/api-and-data-retention)).
- Standard retention: prompts and outputs are deleted after a limited period set in the commercial policy; flagged requests may be kept longer for misuse review.
- **Zero Data Retention (ZDR)**: no prompts or responses stored at rest after the response returns, except for legal or misuse needs. Requested through Anthropic sales, per organization.
- Under ZDR, some features still store data: the Files API, certain batch calls, prompt caching and structured outputs. Do not use these on sensitive flows until we confirm they are covered.

**Hosting options**

| Option | Who processes the data | When to use |
| --- | --- | --- |
| Anthropic API direct | Anthropic | Fastest start; ask for ZDR + DPA |
| AWS Bedrock | AWS | If the client requires data to stay inside our existing AWS contract |
| Google Vertex AI | Google | Same, for Google Cloud |

On Bedrock and Vertex the cloud provider's retention terms apply. Check which regions offer the model version we need.

**Keys and access**

- API keys live only in the secrets manager. Never in code, `.env` files in git, or client-side code.
- Separate keys for dev, staging and production. Dev and staging use synthetic data only.
- Only the gateway service holds the production key. Rotate keys at least every 90 days and when someone leaves the team.
- Set spend limits and rate limits per key.

## Logging, monitoring and incidents

- **Log metadata, not content.** Log the use case, request ID, timestamp, token count, latency, status and DLP result. Do not log prompt or response bodies in production.
- If debugging needs bodies, log them only in staging with synthetic data.
- Never log the token-to-person map.
- Alert on: any DLP block in production, error-rate spikes, and spend above the daily limit.
- **Incident:** if identifiable data was sent, stop the flow (feature flag off), tell the CEO the same day, record what was sent, when and how many people, and assess whether a report to the Privacy Protection Authority is required.

## Regulation and documentation

Pseudonymized data is still personal data under Israeli law, because we hold the key to re-identify it. So the regulatory duties still apply; pseudonymization reduces the risk, it doesn't remove the duty.

- **Privacy Protection Law, Amendment 13** and the **Data Security Regulations**: the LLM flow must appear in our database documentation, risk assessment and security procedures.
- **Capital Market Authority** circulars on outsourcing and cloud: our insurance and pension clients are bound by them, so they will ask us to show compliance before approving the feature.
- **Client contracts**: check each client agreement for clauses on sub-processors and data leaving Israel before turning the feature on for that client.

For every LLM use case, keep a one-page record: purpose, fields sent, where the data goes, retention terms, DLP rules, owner. This is the document clients and auditors will ask for.

This section is a starting point, not legal advice. Legal counsel reviews each new use case before production.

## Pre-release checklist

- [ ] Use case has an allow-list schema; no whole objects serialized
- [ ] All identifiers replaced with random tokens; no hashing of IDs
- [ ] DLP scan runs on request and response; tests cover ID, phone, email, policy patterns
- [ ] Tested with synthetic data only in dev and staging
- [ ] No prompt or response bodies in production logs
- [ ] API key in secrets manager, production key held by the gateway only
- [ ] Files API, batch, prompt caching not used on this flow (or confirmed covered by our retention terms)
- [ ] ZDR / DPA status confirmed for the account in use
- [ ] Output labeled as AI-generated wherever an agent or client sees it
- [ ] One-page use-case record written and approved by legal
- [ ] Client contract checked for sub-processor clauses

Sources: [Anthropic — API and data retention](https://platform.claude.com/docs/en/build-with-claude/api-and-data-retention) · [Anthropic — ZDR scope and exceptions](https://privacy.claude.com/en/articles/8956058-i-have-a-zero-data-retention-agreement-with-anthropic-what-products-does-it-apply-to)
