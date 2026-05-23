"""
LangGraph RCA Agent — Groq backend with auto model selection.
Graph: user_message → agent_node ⇄ tool_node (loop) → END
"""
from __future__ import annotations
import os
import time
from typing import Annotated, Optional
from typing_extensions import TypedDict

from langchain_groq import ChatGroq
from langchain_core.messages import BaseMessage, SystemMessage, HumanMessage, AIMessage
from langgraph.graph import StateGraph, END
from langgraph.graph.message import add_messages
from langgraph.prebuilt import ToolNode

from tools import ALL_TOOLS
from db import get_default_date


class AgentState(TypedDict):
    messages: Annotated[list[BaseMessage], add_messages]
    current_store: Optional[str]
    current_city: Optional[str]
    current_date: Optional[str]
    current_hours: Optional[list[int]]


SYSTEM_PROMPT = """You are an RCA agent for Loadshare quick-commerce ops. Help users understand OR2A SLA breaches.

Tools — use in this exact priority:
- all_cities_summary() — "which city was worst?", "compare all cities"
- city_summary(city) — "how did Bangalore do?", "Mumbai summary"
- store_summary(store) — "why did STORE_091 underperform?", "what about STORE_003?"
- hour_drilldown(store, hours) — "morning hours at STORE_091", hours: "morning"/"afternoon"/"evening"/"9,10,11"
- compare_stores(store1, store2) — "compare STORE_091 and STORE_003", "STORE_091 vs STORE_003"
- rider_funnel(store) — "rider funnel for STORE_091", "where did riders drop off?", "capacity situation"
- hour_heatmap(city) — "which hours are worst in Bangalore?", "heatmap", "peak problem hours"
- get_reference_doc(doc_name) — methodology questions. doc_name: rca_logic.md, schema.md, or2a.md

Facts: stores=STORE_001..STORE_233, cities: Bangalore, Mumbai  north, Hyderabad city, New delhi, Gurgaon, Noida, Chennai, Pune city east, Faridabad.
Store numbers: "store 91" = STORE_091. Date is auto-detected from dataset.

Rules: maintain context across turns, ALWAYS call a tool before answering, respond in markdown.
"""

PREFERRED_MODELS = [
    "qwen/qwen3-32b",
    "llama-3.3-70b-versatile",
    "llama-3.1-8b-instant",
]


def pick_model(api_key: str) -> str:
    try:
        from groq import Groq
        client = Groq(api_key=api_key)
        live = {m.id for m in client.models.list().data}
        print(f"[Agent] Live Groq models: {sorted(live)}")
        for model in PREFERRED_MODELS:
            if model in live:
                print(f"[Agent] Selected model: {model}")
                return model
        first = sorted(live)[0]
        print(f"[Agent] Fallback model: {first}")
        return first
    except Exception as e:
        print(f"[Agent] Could not list models ({e}), defaulting to qwen/qwen3-32b")
        return "qwen/qwen3-32b"


def build_agent():
    api_key = os.environ.get("GROQ_API_KEY", "")
    model = pick_model(api_key)

    llm = ChatGroq(
        model=model,
        temperature=0,
        max_tokens=2048,
        api_key=api_key,
    ).bind_tools(ALL_TOOLS)

    tool_node = ToolNode(ALL_TOOLS)

    def agent_node(state: AgentState) -> AgentState:
        messages = [SystemMessage(content=SYSTEM_PROMPT)] + state["messages"]
        for attempt in range(3):
            try:
                response = llm.invoke(messages)
                return {"messages": [response]}
            except Exception as e:
                if "rate_limit" in str(e).lower() or "429" in str(e):
                    wait = 10 * (attempt + 1)
                    print(f"[Agent] Rate limit hit, waiting {wait}s (attempt {attempt+1}/3)...")
                    time.sleep(wait)
                else:
                    raise
        response = llm.invoke(messages)
        return {"messages": [response]}

    def should_continue(state: AgentState) -> str:
        last = state["messages"][-1]
        if hasattr(last, "tool_calls") and last.tool_calls:
            return "tools"
        return END

    graph = StateGraph(AgentState)
    graph.add_node("agent", agent_node)
    graph.add_node("tools", tool_node)
    graph.set_entry_point("agent")
    graph.add_conditional_edges("agent", should_continue, {"tools": "tools", END: END})
    graph.add_edge("tools", "agent")

    return graph.compile()


_agent = None

def get_agent():
    global _agent
    if _agent is None:
        _agent = build_agent()
    return _agent


def chat(message: str, history: list[dict]) -> tuple[str, list[dict]]:
    agent = get_agent()

    # Keep last 4 turns, compress assistant replies to save tokens
    trimmed = history[-8:] if len(history) > 8 else history
    compact = []
    for m in trimmed:
        if m["role"] == "assistant" and len(m["content"]) > 400:
            compact.append({"role": m["role"], "content": m["content"][:400] + "..."})
        else:
            compact.append(m)

    lc_messages: list[BaseMessage] = []
    for m in compact:
        if m["role"] == "user":
            lc_messages.append(HumanMessage(content=m["content"]))
        elif m["role"] == "assistant":
            lc_messages.append(AIMessage(content=m["content"]))
    lc_messages.append(HumanMessage(content=message))

    state: AgentState = {
        "messages": lc_messages,
        "current_store": None,
        "current_city": None,
        "current_date": get_default_date(),
        "current_hours": None,
    }

    result = agent.invoke(state)
    final_msg = result["messages"][-1]
    reply = final_msg.content if hasattr(final_msg, "content") else str(final_msg)

    updated_history = history + [
        {"role": "user", "content": message},
        {"role": "assistant", "content": reply},
    ]
    return reply, updated_history
