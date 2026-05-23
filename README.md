# QC RCA Agent

A conversational agent for root-cause analysis of delivery operations at Amazon's quick-commerce dark stores. Built as part of a Loadshare AI Engineering take-home assignment.

---

## What this does

When a store misses its OR2A SLA (Order Ready to Assignment — the time between an order being ready and a rider being dispatched), someone has to figure out why. Normally that means writing SQL queries and following a playbook manually.

This agent does it conversationally. You ask "why did STORE_091 underperform yesterday?" and it runs the full diagnostic — demand spikes, order pileups, booking gaps, utilization gaps — and explains the root cause in plain language.

It supports multi-turn conversations so you can drill down, switch stores mid-conversation, and ask follow-ups without losing context.

---

## Setup

You need Python 3.11+, Node.js 18+, and a free Groq API key (no credit card — sign up at console.groq.com).

```bash
# 1. Clone or unzip the repo
cd rca-agent

# 2. Create your .env file
echo "GROQ_API_KEY=gsk_your_key_here" > .env

# 3. Install dependencies
pip install -r requirements.txt

# 4. Start the server
cd backend
python main.py
```

Open http://localhost:8000 in your browser. That's it.

On first message the agent checks which Groq models are live on your account and picks the best available one automatically. You'll see something like:

```
[Agent] Selected model: qwen/qwen3-32b
[DB] Loaded 3813 rows from CSV
INFO: Uvicorn running on http://0.0.0.0:8000
```

---

## Things you can ask

The five sample questions from the brief, mapped to real store codes in the dataset:

```
How did Bangalore do on 2026-04-22?
Why did STORE_091 underperform that day?
Walk me through the morning hours at STORE_091
What about STORE_003?
How did STORE_054 do?
```

And some extras that work well:

```
Which city had the worst breach rate?
Compare STORE_091 and STORE_003
Show me the rider funnel for STORE_091
Which hours are worst in Bangalore?
How does pileup affect OR2A?
```

---

## How it works

**Stack:** Python + FastAPI + LangGraph + Groq (LLM) + DuckDB + vanilla JS frontend

**LangGraph** runs a ReAct loop — the LLM decides which tool to call, the tool runs, the result goes back to the LLM, repeat until it has enough to answer. Two nodes: agent and tools. The conditional edge routes to tools if the LLM made a tool call, otherwise ends.

**MCP** serves the three reference docs (RCA playbook, schema, OR2A definition) via `@modelcontextprotocol/server-filesystem` — an official open-source MCP server running as a subprocess over stdio. The agent fetches these when asked about methodology rather than having them baked into the prompt.

**DuckDB** loads the CSV into memory at startup. Zero setup, columnar analytics, no server process. The dataset date is read from the database dynamically — nothing is hardcoded.

**Eight tools** the agent can call:

| Tool | Used for |
|------|----------|
| `all_cities_summary()` | Cross-city comparison |
| `city_summary(city)` | City-level performance |
| `store_summary(store)` | Full RCA for a store |
| `hour_drilldown(store, hours)` | Morning / afternoon / specific hours |
| `compare_stores(store1, store2)` | Side-by-side store comparison |
| `rider_funnel(store)` | Where riders dropped off in the capacity funnel |
| `hour_heatmap(city)` | Which hours breach most across a city |
| `get_reference_doc(doc_name)` | Fetches docs via MCP |

**The RCA logic is deterministic Python** — the LLM never touches the threshold comparisons. Demand spike (>10% over forecast), booking gap (<90% slots filled), utilization gap (<85% man_hour ratio), sustained pileup (3+ consecutive hours) are all hard-coded checks. The LLM's job is deciding which tool to call and writing the narrative around the results.

**History trimming** — the backend is stateless. Each request carries the last 4 turns of conversation history (compressed to 400 chars per message) so context switches work without blowing past Groq's token limits.

---

## Project structure

```
rca-agent/
├── backend/
│   ├── main.py         FastAPI app — /chat, /health, serves frontend
│   ├── agent.py        LangGraph graph, system prompt, history trimming
│   ├── tools.py        All 8 tools + shared RCA logic
│   ├── db.py           DuckDB setup, dynamic date detection
│   └── mcp_client.py   MCP stdio client
├── frontend/
│   └── index.html      Single-file chat UI
├── data/
│   └── quick_commerce_orders_gold_20260422.csv
├── docs/               Served by MCP
│   ├── rca_logic.md
│   ├── schema.md
│   └── or2a.md
└── requirements.txt
```

---

## Dataset

One day of pre-aggregated store × hour data: 2026-04-22, 9 cities, 233 stores, 3,813 rows. Bangalore has 97 stores and 88,340 orders — the bulk of the data. Worst performing store is STORE_091 at 81.2% breach rate. Worst city is Noida at 23.6%.

---

## AI tools used

Used Claude (claude.ai) for one thing: sanity-checking the JSON-RPC message format for the MCP stdio transport after reading the MCP spec myself.

Everything else was written by hand — the LangGraph graph structure and state design, the deterministic RCA decision tree in tools.py (all three checks, sustained pileup detection, weighted aggregations), the tool argument design, the DuckDB integration, and the FastAPI layer. The system prompt went through several iterations manually.

Discarded an early version where the LLM computed the threshold comparisons — replaced with deterministic Python after realising the RCA logic should never vary for the same input. Also discarded a Streamlit frontend in favour of vanilla HTML to avoid the build overhead.
