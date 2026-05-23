"""
FastAPI backend for the RCA agent.
Endpoints:
  POST /chat        — stateless chat (history in request)
  GET  /health      — liveness + dataset info
  GET  /stores      — store list
  GET  /            — serves frontend
"""
import os
import json
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()

# Also check parent directory for .env
_parent_env = Path(__file__).parent.parent / ".env"
if _parent_env.exists():
    load_dotenv(dotenv_path=_parent_env, override=False)

if not os.environ.get("GROQ_API_KEY"):
    raise RuntimeError("GROQ_API_KEY not set. Add it to .env")

from agent import chat, get_agent
from db import run_query, get_conn, get_default_date, get_available_dates

app = FastAPI(title="QC RCA Agent", version="2.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

FRONTEND_DIR = Path(__file__).parent.parent / "frontend"


# ── Models ────────────────────────────────────────────────────────────────────

class Message(BaseModel):
    role: str
    content: str

class ChatRequest(BaseModel):
    message: str
    history: list[Message] = []

class ChatResponse(BaseModel):
    reply: str
    history: list[Message]


# ── Endpoints ─────────────────────────────────────────────────────────────────

@app.get("/health")
def health():
    try:
        conn = get_conn()
        count = conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0]
        return {
            "status": "ok",
            "rows": count,
            "date": get_default_date(),
            "dates": get_available_dates(),
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/stores")
def list_stores():
    rows = run_query("""
        SELECT city, store,
               SUM(total_orders) as total_orders,
               ROUND(SUM(breached_count)*100.0/SUM(total_orders),1) as breach_pct
        FROM orders GROUP BY city, store ORDER BY city, store
    """)
    return {"stores": rows}


@app.post("/chat", response_model=ChatResponse)
def chat_endpoint(req: ChatRequest):
    try:
        history = [{"role": m.role, "content": m.content} for m in req.history]
        reply, updated_history = chat(req.message, history)
        return ChatResponse(
            reply=reply,
            history=[Message(role=m["role"], content=m["content"]) for m in updated_history],
        )
    except Exception as e:
        err = str(e)
        # Friendly error messages
        if "rate_limit" in err.lower() or "429" in err:
            raise HTTPException(status_code=429, detail="Rate limit reached. Please wait 10 seconds and try again.")
        elif "model_decommissioned" in err.lower():
            raise HTTPException(status_code=503, detail="LLM model was deprecated. Restart the server to auto-select a new model.")
        elif "tool_use_failed" in err.lower():
            raise HTTPException(status_code=500, detail="Tool call failed. Try rephrasing your question.")
        raise HTTPException(status_code=500, detail=err)


# Serve frontend
@app.get("/")
def serve_frontend():
    return FileResponse(FRONTEND_DIR / "index.html")

@app.get("/{path:path}")
def serve_static(path: str):
    file_path = FRONTEND_DIR / path
    if file_path.exists():
        return FileResponse(file_path)
    return FileResponse(FRONTEND_DIR / "index.html")


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=False)
