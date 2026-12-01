# Ask Your Data

Ask business questions about your data in plain English and get an answer,
a chart, and the exact SQL behind it.

> "Show monthly revenue for the last 6 months"
> → *Revenue over the last 6 full months was $475,719. It peaked in July…*
> plus a chart, the data table, and the SQL query.

![Ask Your Data chat page](docs/app-screenshot.png)

It works with a **built-in sample database** (fake data, nothing to set up)
and with **Microsoft Fabric** (a Warehouse or Lakehouse SQL analytics endpoint).

---

## How it works

```
 Your question
      │
      ▼
 1. WRITE SQL ─── Claude gets: the table structure, your business rules
      │            (config/semantic_layer.yaml) and the question.
      │            It replies with a SQL query + a one-line explanation.
      ▼
 2. SAFETY CHECK ─ Only a single SELECT is allowed. DELETE, UPDATE, DROP,
      │            INSERT etc. are blocked, and the database connection
      │            is opened read-only as well.
      ▼
 3. RUN SQL ────── If the database returns an error, Claude sees the error
      │            and fixes the query (up to 3 attempts).
      ▼
 4. ANSWER ─────── Claude gets the question + result rows and writes a short
                   plain-English answer and picks a chart.
```

Each question costs two AI calls, plus one for each retry. Follow-up questions
work: "now only for the North region" remembers what you asked before.

### Why the business rules file matters

The AI can read table and column names, but it can't guess your business
rules. `config/semantic_layer.yaml` tells it things like:

- "Revenue = SUM(net_amount), **excluding cancelled orders**"
- "Number of orders = COUNT(DISTINCT order_id), not the number of rows"

Without these, it might count cancelled orders as revenue. **The better this
file, the better the answers.** Describing your tables well is the main job
when you point it at real data.

---

## Run it on your laptop

You need **Python 3.10 or newer** and an **Anthropic API key**.

### 1. Get an API key
Sign up at **console.anthropic.com** → *API Keys* → *Create Key*. Using the
API costs money: you add credit first, and each question costs roughly a few
cents. Keep the key secret. Never put it in code or commit it to GitHub.

### 2. Install

```bash
git clone https://github.com/<your-username>/ask-your-data.git
cd ask-your-data
python -m venv .venv
.venv\Scripts\activate          # Windows  (Mac/Linux: source .venv/bin/activate)
pip install -e ".[dev]"
python sample_data/create_sample_db.py
```

### 3. Start the chat page

```bash
streamlit run app.py
```

Your browser opens at http://localhost:8501. Paste your API key in the
sidebar, then click an example question or type your own.

Or use the command line. Set the key first:

```powershell
$env:ANTHROPIC_API_KEY = "sk-ant-..."      # Windows PowerShell (Mac/Linux: export ANTHROPIC_API_KEY=...)
ask-data "Which 5 products had the highest gross margin this year?"
ask-data                                    # interactive chat; 'new' starts over, 'quit' exits
```

### 4. Run the tests (free, no API key needed)

```bash
pytest
```

The tests use a fake AI with scripted replies, so they check the safety rules,
the retry logic and the web page without calling the real API.

---

## Questions to try on the sample data

- What was our total revenue last month?
- Show revenue by region for the last 6 months
- Which 5 products had the highest gross margin this year?
- What's the average order value by customer segment?
- Which customers haven't ordered in the last 90 days?
- *(follow-up)* Now only for the Wholesale segment

The sample database (`sample_data/sales.db`) is a fictional food & beverage
distributor: `dim_customer` (120 customers), `dim_product` (30 products) and
`fact_sales` (about 11,000 order lines over 18 months).

---

## Using it with Microsoft Fabric

1. Install the extras and the **Microsoft ODBC Driver 18 for SQL Server**:
   ```bash
   pip install -e ".[fabric]"
   ```
2. In Fabric, open your Warehouse (or the Lakehouse's SQL analytics endpoint)
   → **Settings** → copy the **SQL connection string** (the server name).
3. In the app sidebar, choose **Microsoft Fabric** and fill in:
   - the server,
   - the Warehouse/Lakehouse name,
   - the sign-in method (*interactive* opens a browser login),
   - the **tables the assistant may use**.
4. Copy `config/semantic_layer.yaml`, describe **your** tables and business
   rules in it, and enter its path in the sidebar.

For the command line, set environment variables instead: `ASK_DATA_SOURCE=fabric`,
`FABRIC_SQL_SERVER`, `FABRIC_SQL_DATABASE`, `FABRIC_AUTH` and `FABRIC_TABLES`.

**Fabric queries use T-SQL** (e.g. `TOP 10` instead of `LIMIT 10`). The
assistant is told which dialect to write.

---

## Safety and privacy

- **Read-only, three ways:** generated SQL must be a single SELECT, the
  connection is opened read-only, and with Fabric it connects with
  `ApplicationIntent=ReadOnly`. **For real data, also sign in with an account
  that only has read permission.** That's the protection that matters most.
- **Limits:** at most 1,000 rows are fetched per query, and slow queries are
  stopped.
- **What is sent to Anthropic:** your question, the table and column names
  with descriptions, example values of short text columns (like region names),
  and up to 60 result rows. **Check with your company before using it on real
  or confidential data.** This repository only contains fake data.
- **Always check the SQL** (click *SQL* under each answer) before trusting a
  number for a decision. The AI can misunderstand a question.

---

## Project layout

```
app.py                     chat web page (Streamlit)
ask_your_data/
  assistant.py             the question → SQL → answer workflow (Claude API calls)
  safety.py                blocks anything that isn't a read-only SELECT
  database.py              SQLite + Microsoft Fabric connections, schema reading
  semantic.py              turns schema + business rules into text for the AI
  cli.py                   command-line version (ask-data)
config/semantic_layer.yaml business rules and table descriptions
sample_data/               script that builds the sample database
tests/                     tests (use a fake AI, no API key needed)
```

### Settings you can change (in `ask_your_data/assistant.py`)

| Setting | Default | Meaning |
|---|---|---|
| `MODEL` | `claude-opus-5-5` | Which Claude model writes SQL and answers |
| `MAX_SQL_ATTEMPTS` | 3 | How many times it may fix a failing query |
| `ROWS_SENT_TO_MODEL` | 60 | Result rows the AI sees when writing the answer |
| `HISTORY_TURNS` | 4 | Earlier questions remembered for follow-ups |
| `sql_effort` / `answer_effort` | medium / low | How hard the model thinks per step |
