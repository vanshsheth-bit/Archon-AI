# Archon AI BusinessOS: Finance & Tax Agent

The Finance & Tax department of Archon AI. It keeps double-entry books for Indian MSMEs, issues
GST-compliant invoices, tracks TDS and input tax credit, prepares GSTR-1 and GSTR-3B summaries, and
answers questions as a LangGraph agent. The CEO agent reads two outputs: a finance snapshot and an
affordability check.

## Quick start

```bash
uv sync                                   # Python 3.10+
cp .env.example .env                      # add LLM_API_KEY (Groq) for the chat agent
uv run pytest                             # 64 tests (finance + marketing)
uv run python scripts/demo.py             # seeds var/demo.db, writes an invoice PDF + outbox email
uv run uvicorn main:app --reload          # API docs at http://127.0.0.1:8000/docs
```

## Design rules

| Rule | How it is enforced |
| --- | --- |
| The LLM never does arithmetic | Every number comes from the deterministic engines in `gst.py`, `tds.py` and `ledger.py`. Tools return exact decimal strings. |
| Exact money | All amounts are `Decimal` and stored as integer paise (`ScaledDecimal`), identical on SQLite and Postgres. |
| No guessed tax rates | Sales GST rates come only from the owner-confirmed HSN/SAC table. An unknown code raises `UnknownHSNError` (HTTP 422); there is no 18% fallback. |
| Human confirmation for outside actions | Sending email and changing tax rates create a `PendingAction` with a hashed single-use token that expires. The token goes to the channel layer (WhatsApp/UI) and never into the LLM's context. Only `POST /approvals/{id}/approve` runs the action, inside a savepoint, so a failure leaves no partial effects. |
| Books always balance | Every event posts one balanced journal entry. Statements read only from the ledger. Cancelling an invoice posts a reversal and keeps the number in the series. |
| Tenant isolation | Every query is scoped by `business_id`. The agent gets the business from the run config, never from model arguments. |

## What it covers

- **GST:** CGST+SGST (UTGST for UTs without a legislature) vs IGST by place of supply, GSTIN checksum validation, slab validation including the 40% slab, bills of supply for unregistered businesses, rounding to the nearest rupee, amount in words in lakh/crore.
- **Invoices:** draft → issued (`INV/26-27/0001`, consecutive per financial year) → partially paid / paid → cancelled. PDFs carry the GST Rule 46 fields.
- **Payments:** partial payments and TDS withheld by customers (posted to TDS receivable).
- **Expenses:** 14 categories. Input tax credit (ITC) is claimed only when both parties are GST-registered; otherwise the GST becomes cost. Unpaid bills go to accounts payable.
- **TDS:** sections 194C, 194J, 194J-FTS, 194H, 194I. Thresholds per payment and per financial year, catch-up deduction on the untaxed backlog once the yearly limit is crossed, 20% without PAN (206AA), deposits.
- **Reports:** P&L, balance sheet, trial balance, direct-method cash flow, receivables aging.
- **GST returns:** GSTR-1 (B2B / B2CL / B2CS / HSN summary / document summary). GSTR-3B with Rule 88A set-off order (IGST credit first; CGST and SGST credit never cross). Monthly settlement posts the set-off and the cash payment, enforces period order and correctly handles late payments.
- **For the CEO:** `snapshot` (cash, month-to-date and year-to-date profit, receivables, statutory dues, runway, alerts, deadlines) and `affordability` (affordable / risky / not_affordable after dues and a cash reserve).

## Layout

```
main.py                      FastAPI app; other departments mount their routers here
archon/core/                 settings, DB session, ScaledDecimal money type
archon/finance/
  gst.py tds.py money.py     deterministic engines (no DB, no LLM)
  models.py ledger.py        schema + double-entry posting/balances
  catalog.py invoices.py expenses.py reports.py gst_returns.py insights.py   services
  approvals.py dispatch.py pdf.py templates/   confirmation gate, email, invoice PDF
  api.py schemas.py serialize.py               REST layer
  agent/ tools.py graph.py llm.py              LangGraph agent
tests/                       engine, bookkeeping, HTTP and agent tests
```

## API (prefix `/api/v1/finance`)

`POST /businesses` creates a tenant and its chart of accounts. Everything else is under
`/businesses/{id}`:

| Area | Endpoints |
| --- | --- |
| Master data | `GET/POST /customers`, `GET/POST /vendors`, `GET /tax-rates`, `PUT /tax-rates/{hsn}` |
| Tax math | `POST /gst/calculate`, `POST /tds/preview` |
| Invoices | `POST /invoices`, `GET /invoices`, `GET /invoices/{id}`, `GET /invoices/{id}/pdf`, `POST /invoices/{id}/issue \| cancel \| send \| remind \| payments` |
| Expenses | `POST/GET /expenses`, `POST /expenses/{id}/pay`, `POST /tds/deposit`, `POST /capital` |
| Reports | `GET /reports/profit-and-loss \| balance-sheet \| trial-balance \| cash-flow \| receivables` |
| GST returns | `GET /gst/{YYYY-MM}/gstr1`, `GET /gst/{YYYY-MM}/gstr3b`, `POST /gst/{YYYY-MM}/settle` |
| CEO signals | `GET /snapshot`, `POST /affordability` |
| Approvals | `GET /approvals`, `POST /approvals/{id}/approve \| reject` (body: `{"token": ...}`) |
| Agent | `POST /agent/chat` with `{"message", "thread_id"?}` → `{reply, thread_id, pending_approvals}` |

Money is always a string in JSON (`"118000.00"`). Errors return `{"error", "detail"}` with
400/403/404/422. Set `API_KEY` to require an `X-API-Key` header.

## Conversation memory

Chat history is stored per `thread_id` and survives restarts: in `archon_chat_history.db` next to
the SQLite books file (a separate file because SQLite allows one writer per file), or in the same
Postgres database when `DATABASE_URL` points at Supabase. Only the last 4 owner turns are re-sent
to the model to stay within token limits. Business data is always read fresh through tools, so
nothing about the books is ever "forgotten".

## Integrating with the CEO agent

```python
from archon.finance.agent.graph import build_finance_graph

finance = build_finance_graph()               # compiled graph; state key "messages"
ceo_graph.add_node("finance", finance)        # mount as a subgraph node
# invoke with config={"configurable": {"business_id": 42, "approval_sink": sink_list}}
```

To get numbers for spotting conflicts between departments (e.g. Marketing's ad budget vs cash),
call `insights.snapshot()` / `insights.affordability()` directly or over REST, rather than going
through the LLM. Anything the finance agent wants to send comes back in `approval_sink` /
`pending_approvals`. The WhatsApp layer shows the `summary` to the owner and calls approve with the
`token` when they reply "confirm".

## Marketing department (`/api/v1/marketing`)

Campaigns, channel-checked copy (WhatsApp, Instagram, Facebook, LinkedIn, Google Ads, email; never
PDFs), owner-confirmed offers and KPIs (CTR, CPC, CPL, CPA, ROAS, ROI). How it stays consistent with
Finance:

- **Budgets:** launches ask Finance about the campaign's unspent budget, counting cash already
  promised to other live campaigns. A `not_affordable` verdict blocks the launch, and it is checked
  again at approval time.
- **Ad spend:** each day's spend recorded on a campaign posts to Marketing & Advertising (5040) from
  bank, so cash, P&L and runway include it. Re-recording a day reverses the old entry first. Don't
  also enter the ad platform's bill as a finance expense, or it will be counted twice.
- **Offers:** expired offers are hidden from the agent, and new offers need owner confirmation.

## Differences from the PRD, on purpose

- `POST /dispatch/gmail-send {"confirmed": true}` is replaced by server-side approvals. A
  client-supplied boolean can be set by anyone, including a prompt-injected LLM.
- The PRD's GST snippet always split tax into CGST+SGST and defaulted unknown HSN codes to 18%.
  This build handles IGST and refuses unknown codes.
- WeasyPrint is used when its system libraries exist (Linux/Docker); otherwise xhtml2pdf, so it
  works on Windows with no extra setup.

## Known limits / next steps

- Rates in `tds.py` follow the Budget 2025 amendments with familiar section labels. The
  Income-tax Act 2025 renumbers them, so have a CA confirm the table each year.
- Not yet covered: credit/debit notes, e-invoicing (IRN/QR above the turnover limit), e-way bills,
  reverse charge, exports/SEZ, compensation cess, composition scheme, QRMP quarterly filing, bank
  statement import.
- Schema is created with `create_all`; add Alembic before the first production migration.
- The Postgres chat-history path (`pip install ".[postgres]"`) is wired but has only been run against SQLite so far.
- The default model is `groq/openai/gpt-oss-120b` (Llama 3.3 70B has been retired on Groq). Change it via
  `FINANCE_MODEL`; list what your key can use with `GET https://api.groq.com/openai/v1/models`.
- Groq's free tier allows 8k tokens/minute and each agent step sends about 2.5k, so busy turns wait on retries.
  If Groq still refuses after the retries, `/agent/chat` returns 429. A paid tier removes the wait.
