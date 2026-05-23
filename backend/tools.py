"""
Agent tools — 8 improvements:
1. Rider funnel analysis
2. PEAK vs NON-PEAK breakdown in RCA
3. Exact playbook output format with threshold
4. compare_stores tool
5. store_comparison tool
6. Better structured RCA output
7. hour_heatmap tool
8. all_cities_summary tool
"""
from __future__ import annotations
import json
import re
from typing import Optional
from langchain_core.tools import tool
from db import run_query, get_default_date
from mcp_client import get_doc


# ── Tool 1: All Cities Summary ────────────────────────────────────────────────

@tool
def all_cities_summary() -> str:
    """
    Compare all cities by breach rate and OR2A.
    Use for: "Which city had the worst breach rate?", "Compare all cities", "City overview"
    No arguments needed.
    """
    try:
        date = get_default_date()
        rows = run_query(f"""
            SELECT city,
                COUNT(DISTINCT store) as stores,
                SUM(total_orders) as total_orders,
                SUM(breached_count) as breached,
                ROUND(SUM(breached_count)*100.0/NULLIF(SUM(total_orders),0),1) as breach_pct,
                ROUND(SUM(avg_or2a * total_orders)/NULLIF(SUM(total_orders),0),1) as avg_or2a,
                SUM(is_problem_hour) as problem_hours
            FROM orders
            WHERE charge_date = '{date}'
            GROUP BY city ORDER BY breach_pct DESC
        """)
        if not rows: return "No data found."
        lines = [
            f"### All Cities — {date}",
            "",
            "| City | Stores | Orders | Breach % | Avg OR2A | Problem Hours |",
            "|------|--------|--------|----------|----------|---------------|",
        ]
        for r in rows:
            lines.append(f"| {r['city']} | {r['stores']} | {r['total_orders']} | {r['breach_pct']}% | {r['avg_or2a']} min | {r['problem_hours']} |")
        lines += ["", f"**Worst:** {rows[0]['city']} at {rows[0]['breach_pct']}% | **Best:** {rows[-1]['city']} at {rows[-1]['breach_pct']}%"]
        return "\n".join(lines)
    except Exception as e:
        return f"all_cities_summary error: {e}"


# ── Tool 2: City Summary ──────────────────────────────────────────────────────

@tool
def city_summary(city: str) -> str:
    """
    Get performance summary for a city.
    Use for: "How did Bangalore do?", "Summarise Mumbai", "How was Hyderabad?"
    Args:
        city: city name e.g. Bangalore, Mumbai, Hyderabad, Delhi, Gurgaon, Noida, Chennai, Pune, Faridabad
    """
    try:
        date = get_default_date()
        all_cities = run_query("SELECT DISTINCT city FROM orders")
        city_names = [r["city"] for r in all_cities]
        matched = next(
            (c for c in city_names if city.lower() in c.lower() or c.lower() in city.lower()), city
        )
        rows = run_query(f"""
            SELECT store,
                SUM(total_orders) as total_orders,
                SUM(breached_count) as breached,
                ROUND(SUM(breached_count)*100.0/NULLIF(SUM(total_orders),0),1) as breach_pct,
                ROUND(SUM(avg_or2a*total_orders)/NULLIF(SUM(total_orders),0),1) as avg_or2a,
                SUM(is_problem_hour) as problem_hours
            FROM orders
            WHERE city='{matched}' AND charge_date='{date}'
            GROUP BY store ORDER BY breach_pct DESC
        """)
        if not rows: return f"No data for {city} on {date}"

        total_orders = sum(r["total_orders"] or 0 for r in rows)
        total_breached = sum(r["breached"] or 0 for r in rows)
        city_breach = round(total_breached*100/total_orders, 1) if total_orders else 0
        city_or2a = round(sum((r["avg_or2a"] or 0)*(r["total_orders"] or 0) for r in rows)/total_orders, 1) if total_orders else 0

        # PEAK vs NON-PEAK breakdown
        slot_rows = run_query(f"""
            SELECT slot_type,
                SUM(total_orders) as orders,
                ROUND(SUM(breached_count)*100.0/NULLIF(SUM(total_orders),0),1) as breach_pct
            FROM orders WHERE city='{matched}' AND charge_date='{date}'
            GROUP BY slot_type ORDER BY slot_type
        """)
        slot_summary = " | ".join([f"{r['slot_type']}: {r['breach_pct']}% ({r['orders']} orders)" for r in slot_rows])

        lines = [
            f"### {matched} — {date}",
            f"**Orders:** {total_orders} | **Breached:** {total_breached} ({city_breach}%) | **Avg OR2A:** {city_or2a} min | **Stores:** {len(rows)}",
            f"**Slot breakdown:** {slot_summary}",
            "",
            "| Store | Orders | Breach % | Avg OR2A | Problem Hours |",
            "|-------|--------|----------|----------|---------------|",
        ]
        for r in rows[:10]:
            lines.append(f"| {r['store']} | {r['total_orders']} | {r['breach_pct']}% | {r['avg_or2a']} min | {r['problem_hours']} |")
        if len(rows) > 10:
            lines.append(f"_...and {len(rows)-10} more stores_")
        lines += ["", f"**Worst performer:** {rows[0]['store']} ({rows[0]['breach_pct']}% breach rate)"]
        return "\n".join(lines)
    except Exception as e:
        return f"city_summary error: {e}"


# ── Tool 3: Store Summary ─────────────────────────────────────────────────────

@tool
def store_summary(store: str) -> str:
    """
    Get full RCA + rider funnel for a store.
    Use for: "Why did STORE_091 underperform?", "What about STORE_003?", "How did store 54 do?"
    Args:
        store: store code like STORE_091, or just the number like 91 or 003
    """
    try:
        if not store.upper().startswith("STORE_"):
            store = f"STORE_{int(store.strip()):03d}"
        store = store.upper()
        date = get_default_date()
        return _run_rca_logic(store=store, date=date, hours=None)
    except Exception as e:
        return f"store_summary error: {e}"


# ── Tool 4: Hour Drill-down ───────────────────────────────────────────────────

@tool
def hour_drilldown(store: str, hours: str) -> str:
    """
    Run RCA for specific hours at a store.
    Use when user asks about specific hours e.g. "walk me through the morning hours at STORE_091"
    Args:
        store: store code like STORE_091
        hours: "morning" (6-11), "afternoon" (12-16), "evening" (17-22), or comma-separated like "9,10,11"
    """
    try:
        if not store.upper().startswith("STORE_"):
            store = f"STORE_{int(store.strip()):03d}"
        store = store.upper()
        date = get_default_date()
        h = hours.strip().lower()
        if h in ("all", ""): hour_list = None
        elif h == "morning": hour_list = [6,7,8,9,10,11]
        elif h == "afternoon": hour_list = [12,13,14,15,16]
        elif h == "evening": hour_list = [17,18,19,20,21,22]
        else: hour_list = [int(x.strip()) for x in re.split(r"[,\s]+", h) if x.strip().isdigit()]
        return _run_rca_logic(store=store, date=date, hours=hour_list)
    except Exception as e:
        return f"hour_drilldown error: {e}"


# ── Tool 5: Compare Stores ────────────────────────────────────────────────────

@tool
def compare_stores(store1: str, store2: str) -> str:
    """
    Side-by-side RCA comparison of two stores.
    Use for: "Compare STORE_091 and STORE_003", "STORE_091 vs STORE_003"
    Args:
        store1: first store code e.g. STORE_091
        store2: second store code e.g. STORE_003
    """
    try:
        date = get_default_date()
        for s in [store1, store2]:
            if not s.upper().startswith("STORE_"):
                s = f"STORE_{int(s.strip()):03d}"

        def get_store_stats(store):
            rows = run_query(f"""
                SELECT store, city,
                    SUM(total_orders) as orders,
                    SUM(breached_count) as breached,
                    ROUND(SUM(breached_count)*100.0/NULLIF(SUM(total_orders),0),1) as breach_pct,
                    ROUND(SUM(avg_or2a*total_orders)/NULLIF(SUM(total_orders),0),1) as avg_or2a,
                    SUM(is_problem_hour) as problem_hours,
                    SUM(CASE WHEN pileup_flag=1 THEN 1 ELSE 0 END) as pileup_hours,
                    SUM(noshow_count) as noshows,
                    ROUND(AVG(current_capacity_booked)*100,1) as avg_booking_pct,
                    ROUND(AVG(man_hour)*100,1) as avg_util_pct
                FROM orders
                WHERE store='{store}' AND charge_date='{date}'
                GROUP BY store, city
            """)
            return rows[0] if rows else None

        s1 = get_store_stats(store1.upper())
        s2 = get_store_stats(store2.upper())

        if not s1: return f"No data for {store1}"
        if not s2: return f"No data for {store2}"

        lines = [
            f"### Store Comparison — {date}",
            "",
            f"| Metric | {store1.upper()} | {store2.upper()} | Winner |",
            "|--------|--------|--------|--------|",
        ]
        def winner(v1, v2, lower_better=True):
            if lower_better: return store1.upper() if v1 < v2 else store2.upper() if v2 < v1 else "Tie"
            return store1.upper() if v1 > v2 else store2.upper() if v2 > v1 else "Tie"

        metrics = [
            ("Orders", s1["orders"], s2["orders"], False, ""),
            ("Breach Rate", f"{s1['breach_pct']}%", f"{s2['breach_pct']}%", True, "raw"),
            ("Avg OR2A", f"{s1['avg_or2a']} min", f"{s2['avg_or2a']} min", True, "raw"),
            ("Problem Hours", s1["problem_hours"], s2["problem_hours"], True, ""),
            ("Pileup Hours", s1["pileup_hours"], s2["pileup_hours"], True, ""),
            ("Avg Booking %", f"{s1['avg_booking_pct']}%", f"{s2['avg_booking_pct']}%", False, "raw"),
            ("Avg Utilization %", f"{s1['avg_util_pct']}%", f"{s2['avg_util_pct']}%", False, "raw"),
            ("No-shows", s1["noshows"], s2["noshows"], True, ""),
        ]
        for name, v1, v2, lower_better, typ in metrics:
            if typ == "raw":
                w = "—"
            else:
                w = winner(v1, v2, lower_better)
            lines.append(f"| {name} | {v1} | {v2} | {w} |")

        return "\n".join(lines)
    except Exception as e:
        return f"compare_stores error: {e}"


# ── Tool 6: Rider Funnel ──────────────────────────────────────────────────────

@tool
def rider_funnel(store: str) -> str:
    """
    Show the complete rider capacity funnel for a store: how many riders were planned,
    adjusted, booked, showed up, and completed. Reveals where supply broke down.
    Use for: "Where did riders drop off at STORE_091?", "Show me the rider funnel",
    "How many riders showed up?", "What's the capacity situation?"
    Args:
        store: store code like STORE_091
    """
    try:
        if not store.upper().startswith("STORE_"):
            store = f"STORE_{int(store.strip()):03d}"
        store = store.upper()
        date = get_default_date()

        rows = run_query(f"""
            SELECT
                SUM(orginal_size) as central_planned,
                SUM(current_size) as manager_set,
                SUM(booked_size) as booked,
                SUM(completed_count) as showed_up,
                SUM(noshow_count) as noshows,
                SUM(cancelled_count) as cancelled,
                SUM(incompleted_count) as incompleted,
                SUM(total_orders) as total_orders,
                ROUND(SUM(booked_size)*100.0/NULLIF(SUM(current_size),0),1) as booking_rate,
                ROUND(SUM(completed_count)*100.0/NULLIF(SUM(booked_size),0),1) as show_rate,
                ROUND(SUM(rider_hours_per_hour)/60.0,1) as actual_rider_hours,
                ROUND(SUM(booked_hours_per_hour)/60.0,1) as booked_rider_hours
            FROM orders
            WHERE store='{store}' AND charge_date='{date}'
        """)

        if not rows or not rows[0]["central_planned"]:
            return f"No rider data for {store} on {date}"

        r = rows[0]
        central = r["central_planned"] or 0
        manager = r["manager_set"] or 0
        booked = r["booked"] or 0
        showed = r["showed_up"] or 0
        noshows = r["noshows"] or 0
        cancelled = r["cancelled"] or 0
        incompleted = r["incompleted"] or 0

        manager_change = manager - central
        manager_change_str = f"+{manager_change}" if manager_change >= 0 else str(manager_change)

        # Calculate drop-offs
        booking_drop = manager - booked
        noshow_drop = booked - showed

        lines = [
            f"### Rider Funnel — {store} — {date}",
            "",
            "```",
            f"Central planned capacity:  {central:>6}  slots",
            f"Manager adjustment:        {manager_change_str:>6}  slots  → {manager} total",
            f"Actually booked:           {booked:>6}  slots  ({r['booking_rate']}% of capacity)  ← {booking_drop} unfilled",
            f"Showed up & completed:     {showed:>6}  riders ({r['show_rate']}% of booked)       ← {noshow_drop} lost",
            "                                  ┌─────────────────────",
            f"                         No-shows:│ {noshows}",
            f"                        Cancelled:│ {cancelled}",
            f"                      Incompleted:│ {incompleted}",
            "                                  └─────────────────────",
            f"Actual rider-hours on ground: {r['actual_rider_hours']} hrs",
            f"Scheduled rider-hours:        {r['booked_rider_hours']} hrs",
            "```",
            "",
        ]

        # Diagnosis
        issues = []
        if r["booking_rate"] and r["booking_rate"] < 90:
            issues.append(f"**Booking gap** — only {r['booking_rate']}% of capacity was booked ({booking_drop} slots unfilled)")
        if r["show_rate"] and r["show_rate"] < 85:
            issues.append(f"**Utilization gap** — only {r['show_rate']}% of booked riders showed up ({noshows} no-shows, {cancelled} cancelled)")
        if not issues:
            issues.append("Rider supply was adequate — look at demand or pileup as root cause")

        lines += ["**Funnel diagnosis:**"]
        for issue in issues:
            lines.append(f"- {issue}")

        return "\n".join(lines)
    except Exception as e:
        return f"rider_funnel error: {e}"


# ── Tool 7: Hour Heatmap ──────────────────────────────────────────────────────

@tool
def hour_heatmap(city: str) -> str:
    """
    Show which hours of the day have the worst breach rates for a city.
    Use for: "Which hours are worst in Bangalore?", "When do most breaches happen?",
    "Show me the heatmap", "Peak problem hours"
    Args:
        city: city name e.g. Bangalore
    """
    try:
        date = get_default_date()
        all_cities = run_query("SELECT DISTINCT city FROM orders")
        city_names = [r["city"] for r in all_cities]
        matched = next(
            (c for c in city_names if city.lower() in c.lower() or c.lower() in city.lower()), city
        )
        rows = run_query(f"""
            SELECT CAST(hour AS INT) as hr,
                SUM(total_orders) as orders,
                SUM(breached_count) as breached,
                ROUND(SUM(breached_count)*100.0/NULLIF(SUM(total_orders),0),1) as breach_pct,
                ROUND(SUM(avg_or2a*total_orders)/NULLIF(SUM(total_orders),0),1) as avg_or2a,
                COUNT(DISTINCT store) as stores_with_data
            FROM orders
            WHERE city='{matched}' AND charge_date='{date}'
            GROUP BY hr ORDER BY hr
        """)
        if not rows: return f"No data for {city}"

        lines = [
            f"### Hour-by-Hour Heatmap — {matched} — {date}",
            "",
            "| Hour | Orders | Breach % | Avg OR2A | Severity |",
            "|------|--------|----------|----------|----------|",
        ]
        for r in rows:
            bp = r["breach_pct"] or 0
            if bp >= 30: sev = "🔴 Critical"
            elif bp >= 20: sev = "🟠 High"
            elif bp >= 10: sev = "🟡 Medium"
            elif bp > 0: sev = "🟢 Low"
            else: sev = "✅ None"
            lines.append(f"| {int(r['hr']):02d}:00 | {r['orders']} | {r['breach_pct']}% | {r['avg_or2a']} min | {sev} |")

        worst = max(rows, key=lambda r: r["breach_pct"] or 0)
        best = min(rows, key=lambda r: r["breach_pct"] or 0)
        lines += [
            "",
            f"**Worst hour:** {int(worst['hr']):02d}:00 ({worst['breach_pct']}% breach rate)",
            f"**Best hour:** {int(best['hr']):02d}:00 ({best['breach_pct']}% breach rate)",
        ]
        return "\n".join(lines)
    except Exception as e:
        return f"hour_heatmap error: {e}"


# ── Tool 8: Reference Docs via MCP ───────────────────────────────────────────

@tool
def get_reference_doc(doc_name: str) -> str:
    """
    Fetch a reference document via MCP filesystem server.
    Use when user asks about methodology, thresholds, or how metrics work.
    Args:
        doc_name: one of rca_logic.md, schema.md, or2a.md
    """
    valid = {"rca_logic.md", "schema.md", "or2a.md"}
    if doc_name not in valid:
        return f"Unknown doc. Available: {', '.join(sorted(valid))}"
    return get_doc(doc_name)


# ── Shared RCA Logic ──────────────────────────────────────────────────────────

def _run_rca_logic(store: str, date: str, hours: Optional[list[int]]) -> str:
    hour_filter = f"AND hour IN ({','.join(str(h) for h in hours)})" if hours else ""

    rows = run_query(f"""
        SELECT store, city, hour, avg_or2a, total_orders, breached_count,
               breached_rate, is_problem_hour, order_projection, pileup_count,
               pileup_flag, current_size, booked_size, current_capacity_booked,
               rider_hours_per_hour, booked_hours_per_hour, man_hour,
               noshow_count, completed_count, cancelled_count,
               slot_type, orginal_size, incompleted_count
        FROM orders
        WHERE charge_date='{date}' AND store='{store}' {hour_filter}
        ORDER BY hour
    """)

    if not rows: return f"No data found for {store} on {date}."

    problem_rows = rows if hours else [r for r in rows if r.get("is_problem_hour") == 1]

    # Cap to worst 6 hours to stay within token limits
    if not hours and len(problem_rows) > 6:
        problem_rows = sorted(problem_rows, key=lambda r: r.get("avg_or2a") or 0, reverse=True)[:6]
        problem_rows = sorted(problem_rows, key=lambda r: r.get("hour") or 0)

    if not problem_rows:
        total_orders = sum(r["total_orders"] or 0 for r in rows)
        avg = sum((r["avg_or2a"] or 0)*(r["total_orders"] or 0) for r in rows)/total_orders if total_orders else 0
        return f"### {store} — {date}\nNo problem hours. Total orders: {total_orders}, avg OR2A: {avg:.1f} min. All within SLA."

    all_orders = sum(r["total_orders"] or 0 for r in rows)
    all_breached = sum(r["breached_count"] or 0 for r in rows)
    day_rate = all_breached/all_orders if all_orders else 0
    day_or2a = sum((r["avg_or2a"] or 0)*(r["total_orders"] or 0) for r in rows)/all_orders if all_orders else 0

    # PEAK vs NON-PEAK breakdown
    peak_rows = [r for r in rows if r.get("slot_type") == "PEAK"]
    nonpeak_rows = [r for r in rows if r.get("slot_type") == "NON-PEAK"]
    peak_orders = sum(r["total_orders"] or 0 for r in peak_rows)
    peak_breached = sum(r["breached_count"] or 0 for r in peak_rows)
    nonpeak_orders = sum(r["total_orders"] or 0 for r in nonpeak_rows)
    nonpeak_breached = sum(r["breached_count"] or 0 for r in nonpeak_rows)
    peak_pct = round(peak_breached*100/peak_orders, 1) if peak_orders else 0
    nonpeak_pct = round(nonpeak_breached*100/nonpeak_orders, 1) if nonpeak_orders else 0

    # Rider funnel for the store-day
    funnel = run_query(f"""
        SELECT SUM(orginal_size) as planned, SUM(current_size) as capacity,
               SUM(booked_size) as booked, SUM(completed_count) as completed,
               SUM(noshow_count) as noshows,
               ROUND(SUM(booked_size)*100.0/NULLIF(SUM(current_size),0),1) as booking_rate,
               ROUND(SUM(completed_count)*100.0/NULLIF(SUM(booked_size),0),1) as show_rate
        FROM orders WHERE store='{store}' AND charge_date='{date}'
    """)
    f = funnel[0] if funnel else {}

    pileup_hours = sorted([r["hour"] for r in rows if r.get("pileup_flag") == 1])
    sustained = _find_sustained_runs(pileup_hours)

    lines = [
        f"### {store} ({rows[0].get('city','')}) — {date}",
        f"**Day summary:** {all_orders} orders | {all_breached} breached ({day_rate:.1%}) | avg OR2A: {day_or2a:.1f} min",
        f"**Slot breakdown:** PEAK {peak_pct}% breach ({peak_orders} orders) | NON-PEAK {nonpeak_pct}% breach ({nonpeak_orders} orders)",
        f"**Rider funnel:** Planned {f.get('planned','?')} → Capacity {f.get('capacity','?')} → Booked {f.get('booked','?')} ({f.get('booking_rate','?')}%) → Completed {f.get('completed','?')} ({f.get('show_rate','?')}% show rate) | No-shows: {f.get('noshows','?')}",
        f"**Problem hours shown:** {[int(r['hour']) for r in problem_rows]}",
        "",
    ]

    for r in problem_rows:
        hour = r["hour"]
        avg_or2a = r.get("avg_or2a") or 0
        total_orders = r.get("total_orders") or 0
        order_projection = r.get("order_projection") or 0
        pileup_count = r.get("pileup_count") or 0
        pileup_flag = r.get("pileup_flag") or 0
        current_size = r.get("current_size") or 0
        booked_size = r.get("booked_size") or 0
        cap_booked = r.get("current_capacity_booked") or 0
        man_hour = r.get("man_hour") or 0
        noshow = r.get("noshow_count") or 0
        slot_type = r.get("slot_type") or ""

        demand_spike = order_projection > 0 and total_orders > order_projection * 1.10
        demand_pct = (total_orders - order_projection)/order_projection*100 if order_projection else 0
        has_pileup = pileup_flag == 1
        is_sustained = hour in sustained
        booking_gap = cap_booked < 0.90
        util_gap = man_hour < 0.85

        flags = []
        if demand_spike: flags.append("demand spike")
        if has_pileup: flags.append("pileup" + (" (sustained)" if is_sustained else ""))
        if booking_gap: flags.append("booking gap")
        if util_gap: flags.append("utilization gap")
        cause = ", ".join(flags) if flags else "no single clear root cause"

        # Exact playbook output format
        lines += [
            f"#### {store} — Hour {int(hour)} — avg OR2A: {avg_or2a:.1f} min (threshold: >0 min) [{slot_type}]",
            f"1. **Demand Spike:** {'YES' if demand_spike else 'NO'} — {total_orders} orders vs {order_projection:.0f} projected ({demand_pct:+.1f}%)",
            f"2. **Pileup:** {'YES' if has_pileup else 'NO'} — {pileup_count} orders carried from previous hour" + (" [SUSTAINED 3+ hours]" if is_sustained else ""),
            f"3. **Supply:**",
            f"   a. Booking: {booked_size} of {current_size} slots booked ({cap_booked:.0%})" + (" ⚠️ BOOKING GAP" if booking_gap else ""),
            f"   b. Utilization: man_hour ratio {man_hour:.2f} ({noshow} no-shows)" + (" ⚠️ UTILIZATION GAP" if util_gap else ""),
            f"",
            f"**Summary:** OR2A was {avg_or2a:.1f} min over threshold due to **{cause}**.",
            "",
        ]

    return "\n".join(lines)


def _find_sustained_runs(hours: list, min_run: int = 3) -> set:
    if not hours: return set()
    hours = sorted(set(int(h) for h in hours))
    sustained = set()
    run = [hours[0]]
    for h in hours[1:]:
        if h == run[-1]+1: run.append(h)
        else:
            if len(run) >= min_run: sustained.update(run)
            run = [h]
    if len(run) >= min_run: sustained.update(run)
    return sustained


ALL_TOOLS = [all_cities_summary, city_summary, store_summary, hour_drilldown,
             compare_stores, rider_funnel, hour_heatmap, get_reference_doc]
