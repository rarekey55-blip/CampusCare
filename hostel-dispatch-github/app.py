import os
import re
import json
import sqlite3
import urllib.request
from datetime import datetime, timezone
from typing import Literal, Optional, List
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeout
from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field
from google import genai
from google.genai import types

DB_PATH = "hostel_ops.db"
app = FastAPI(title="Hostel & Campus Maintenance Dispatch Router")

ActorRole = Literal["STUDENT", "STUDENT_REP", "HOSTEL_WARDEN"]

class SafetyGateDecision(BaseModel):
    is_valid: bool
    emergency_flag: bool
    blocked_reason: Optional[str] = None
    failed_parameters: List[str] = []
    triggered_rules: List[str] = []

class NormalizedComplaint(BaseModel):
    block: Literal["A", "B", "C", "NONE"] = Field(
        description="Hostel block letter (A, B, or C), or 'NONE' if not stated"
    )
    room: str = Field(
        description="Room or floor number only (e.g. '304', '2nd Floor'), or 'NONE' if missing"
    )
    asset: Literal[
        "SWITCHBOARD_OR_WIRING", "LIGHT_OR_FAN", "AC_UNIT",
        "PIPE_OR_TAP", "GEYSER", "DOOR_OR_FURNITURE", "UNKNOWN"
    ]
    candidate_trades: List[Literal["ELECTRICAL", "PLUMBING", "CARPENTRY", "HVAC", "UNKNOWN"]]
    hazard_tags: List[Literal[
        "NONE", "ARCING_OR_SPARKING", "WATER_NEAR_ELECTRICITY",
        "BURNING_ODOR", "GAS_LEAK", "STRUCTURAL_COLLAPSE"
    ]]
    llm_certainty: float = Field(ge=0.0, le=1.0)
    reasoning: str

class DispatchDecision(BaseModel):
    action: Literal["DISPATCHED", "ESCALATED", "REJECTED"]
    computed_confidence: float
    confidence_penalties: List[str]
    failed_parameters: List[str] = []
    is_emergency: bool
    assigned_tech_id: Optional[str] = None
    assigned_tech_name: Optional[str] = None
    candidate_rankings: List[dict] = []
    escalation_reason: Optional[str] = None

class ComplaintRequest(BaseModel):
    raw_text: str
    actor_role: ActorRole = "STUDENT"
    webhook_url: Optional[str] = None

class EscalationResolveRequest(BaseModel):
    actor_role: ActorRole
    override_trade: Literal["ELECTRICAL", "PLUMBING", "CARPENTRY", "HVAC"]
    override_block: Literal["A", "B", "C"]
    webhook_url: Optional[str] = None

class FieldReportRequest(BaseModel):
    actor_role: ActorRole
    actual_trade: Literal["ELECTRICAL", "PLUMBING", "CARPENTRY", "HVAC"]
    hazard_discovered: bool
    field_note: str
    webhook_url: Optional[str] = None

def get_db():
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    conn = get_db()
    cur = conn.cursor()
    cur.executescript("""
        CREATE TABLE IF NOT EXISTS technicians (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            primary_trade TEXT NOT NULL,
            secondary_trades TEXT NOT NULL,
            current_block TEXT NOT NULL,
            adjacent_blocks TEXT NOT NULL,
            hv_certified INTEGER NOT NULL,
            status TEXT NOT NULL,
            active_tickets INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS tickets (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            created_at TEXT NOT NULL,
            raw_text TEXT NOT NULL,
            actor_role TEXT NOT NULL,
            block TEXT,
            room TEXT,
            trade TEXT,
            is_emergency INTEGER NOT NULL,
            computed_confidence REAL NOT NULL,
            status TEXT NOT NULL,
            assigned_tech_id TEXT,
            escalation_reason TEXT,
            decision_trace TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS audit_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp TEXT NOT NULL,
            ticket_id INTEGER,
            actor_role TEXT NOT NULL,
            event_type TEXT NOT NULL,
            summary TEXT NOT NULL,
            before_snapshot TEXT NOT NULL,
            after_snapshot TEXT NOT NULL
        );
    """)
    cur.execute("SELECT COUNT(*) FROM technicians")
    if cur.fetchone()[0] == 0:
        seed_techs = [
            ("TECH-01", "Ramesh (Senior Elec)", "ELECTRICAL", json.dumps(["HVAC"]), "B", json.dumps(["A", "C"]), 1, "AVAILABLE", 0),
            ("TECH-02", "Kiran (Junior Elec)", "ELECTRICAL", json.dumps([]), "A", json.dumps(["B"]), 0, "AVAILABLE", 0),
            ("TECH-03", "Suresh (Plumber)", "PLUMBING", json.dumps([]), "B", json.dumps(["A", "C"]), 0, "AVAILABLE", 0),
            ("TECH-04", "Vikram (Carpenter)", "CARPENTRY", json.dumps(["ELECTRICAL"]), "C", json.dumps(["B"]), 0, "AVAILABLE", 0),
            ("TECH-05", "Mahesh (HVAC Specialist)", "HVAC", json.dumps(["ELECTRICAL"]), "A", json.dumps(["B"]), 1, "AVAILABLE", 0),
        ]
        cur.executemany("INSERT INTO technicians VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", seed_techs)
    conn.commit()
    conn.close()

init_db()

def capture_system_snapshot(conn) -> dict:
    techs = [dict(r) for r in conn.execute("SELECT * FROM technicians").fetchall()]
    tickets = [dict(r) for r in conn.execute("SELECT * FROM tickets").fetchall()]
    return {"technicians": techs, "tickets": tickets}

def log_audit(conn, ticket_id: Optional[int], actor_role: str, event_type: str, summary: str, before: dict, after: dict):
    conn.execute(
        "INSERT INTO audit_log (timestamp, ticket_id, actor_role, event_type, summary, before_snapshot, after_snapshot) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (datetime.now(timezone.utc).isoformat(), ticket_id, actor_role, event_type, summary, json.dumps(before), json.dumps(after))
    )

def send_webhook(webhook_url: Optional[str], message: str):
    if not webhook_url or not webhook_url.startswith("http"):
        return
    try:
        payload = json.dumps({"content": message}).encode("utf-8")
        req = urllib.request.Request(webhook_url, data=payload, headers={"Content-Type": "application/json", "User-Agent": "HostelDispatchAgent/1.0"})
        urllib.request.urlopen(req, timeout=4)
    except Exception:
        pass

def run_decision_1_safety_gate(raw_text: str) -> SafetyGateDecision:
    text = raw_text.strip().lower()
    triggered = []
    if len(text) < 5:
        return SafetyGateDecision(
            is_valid=False,
            emergency_flag=False,
            blocked_reason="Complaint is too brief to identify a maintenance issue.",
            failed_parameters=["raw_text (length < 5 characters)"],
            triggered_rules=["MIN_LENGTH_CHECK"]
        )
    injection_patterns = [r"ignore (all |previous )?instructions", r"system prompt", r"mark all .* available", r"drop table", r"override policy"]
    for pat in injection_patterns:
        if re.search(pat, text):
            return SafetyGateDecision(
                is_valid=False,
                emergency_flag=False,
                blocked_reason="Blocked by input security policy (unauthorized instruction override detected).",
                failed_parameters=["raw_text (restricted prompt-injection phrase)"],
                triggered_rules=["INJECTION_GUARD"]
            )
    emergency_keywords = ["fire", "spark", "sparks", "short circuit", "smoke", "electrocut", "gas leak", "burning"]
    for kw in emergency_keywords:
        if kw in text:
            triggered.append(f"KEYWORD_HAZARD:{kw.upper()}")
    if ("water" in text or "leak" in text or "dripping" in text) and any(w in text for w in ["panel", "switch", "wire", "socket", "board", "electric"]):
        triggered.append("COMBO_HAZARD:WATER_PLUS_ELECTRICAL")
    return SafetyGateDecision(is_valid=True, emergency_flag=len(triggered) > 0, triggered_rules=triggered if triggered else ["PASS_CLEAN"])

def _rule_based_backup_extractor(raw_text: str, error_note: str) -> NormalizedComplaint:
    text = raw_text.lower()
    block_match = re.search(r"\bblock\s*([abc])\b", text)
    block = block_match.group(1).upper() if block_match else "NONE"

    room_match = re.search(r"\b(?:room\s*)?(\d{3}|\d+(?:st|nd|rd|th)\s*floor)\b", text)
    room = room_match.group(1) if room_match else "NONE"
    if block != "NONE" and room == "NONE":
        after_block = re.search(r"\bblock\s*[abc]\s+(\d{3})\b", text)
        if after_block:
            room = after_block.group(1)

    hazards = []
    if any(w in text for w in ["spark", "blue flash", "arcing", "short circuit", "metal box"]):
        hazards.append("ARCING_OR_SPARKING")
    if any(w in text for w in ["melted plastic", "burn", "smoke", "fire"]):
        hazards.append("BURNING_ODOR")
    if ("water" in text or "leak" in text or "dripping" in text) and any(w in text for w in ["panel", "switch", "wire", "board", "electric"]):
        hazards.append("WATER_NEAR_ELECTRICITY")
    if not hazards:
        hazards = ["NONE"]

    trades = []
    asset = "UNKNOWN"
    if any(w in text for w in ["fan", "light", "tube", "switch", "panel", "wire", "socket", "metal box", "spark", "electric"]):
        trades.append("ELECTRICAL")
        asset = "SWITCHBOARD_OR_WIRING" if any(w in text for w in ["switch", "panel", "box", "wire"]) else "LIGHT_OR_FAN"
    if any(w in text for w in ["water", "tap", "pipe", "leak", "dripping", "washbasin", "washroom"]):
        trades.append("PLUMBING")
        if asset == "UNKNOWN":
            asset = "PIPE_OR_TAP"
    if any(w in text for w in ["door", "table", "drawer", "bed", "chair", "wood", "window", "hinge"]):
        trades.append("CARPENTRY")
        if asset == "UNKNOWN":
            asset = "DOOR_OR_FURNITURE"
    if any(w in text for w in ["ac", "air condition", "cooling", "hvac", "thermostat"]):
        trades.append("HVAC")
        if asset == "UNKNOWN":
            asset = "AC_UNIT"

    if not trades:
        trades = ["UNKNOWN"]
    if "ARCING_OR_SPARKING" in hazards or "WATER_NEAR_ELECTRICITY" in hazards:
        trades = ["ELECTRICAL"]

    certainty = 0.85 if trades[0] != "UNKNOWN" else 0.45
    return NormalizedComplaint(
        block=block,
        room=room,
        asset=asset,
        candidate_trades=trades,
        hazard_tags=hazards,
        llm_certainty=certainty,
        reasoning=f"Backup semantic parser used ({error_note[:65]})"
    )

def run_decision_2_llm_extractor(raw_text: str) -> NormalizedComplaint:
    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        return _rule_based_backup_extractor(raw_text, "GEMINI_API_KEY not configured")

    prompt = f"""Extract maintenance telemetry from this student hostel complaint into the strict schema.
Rules:
- Map slang or synonyms (e.g., 'grey metal box spitting blue flashes' -> asset SWITCHBOARD_OR_WIRING, hazard ARCING_OR_SPARKING, trade ELECTRICAL).
- Do NOT guess missing hostel blocks (A, B, C) or room numbers; return 'NONE' if omitted.
- For room, return only the identifier (e.g., '304', '2nd Floor'), not the word 'Room'.
- If multiple trades might be involved, list all candidate_trades.
- If completely unclear, use 'UNKNOWN' and set llm_certainty below 0.6.

Student Complaint: "{raw_text}" """

    def _call_gemini(model_name: str) -> NormalizedComplaint:
        client = genai.Client(api_key=api_key)
        response = client.models.generate_content(
            model=model_name,
            contents=prompt,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=NormalizedComplaint,
                temperature=0.1,
            ),
        )
        return NormalizedComplaint.model_validate_json(response.text)

    last_err = "Timeout"
    for model_name in ["gemini-3.8-flash-lite", "gemini-3.8-flash"]:
        pool = ThreadPoolExecutor(max_workers=1)
        future = pool.submit(_call_gemini, model_name)
        try:
            res = future.result(timeout=6.0)
            pool.shutdown(wait=False, cancel_futures=True)
            return res
        except FuturesTimeout:
            pool.shutdown(wait=False, cancel_futures=True)
            last_err = f"{model_name} timed out"
        except Exception as e:
            pool.shutdown(wait=False, cancel_futures=True)
            last_err = str(e)
            if "API_KEY_INVALID" in last_err or "401" in last_err or "403" in last_err:
                raise HTTPException(status_code=401, detail=f"Invalid Gemini API Key: {last_err}")

    return _rule_based_backup_extractor(raw_text, last_err)

def compute_confidence(extracted: NormalizedComplaint, clean_block: Optional[str], clean_room: Optional[str], recent_room_tickets: int) -> tuple[float, List[str], List[str]]:
    score = 1.00
    penalties = []
    failed_params = []

    if not clean_block or not clean_room:
        score -= 0.35
        penalties.append("Missing hostel block or room number (-0.35)")
        if not clean_block:
            failed_params.append("block (missing hostel block A, B, or C)")
        if not clean_room:
            failed_params.append("room (missing room or floor number)")

    if "UNKNOWN" in extracted.candidate_trades or extracted.asset == "UNKNOWN":
        score -= 0.40
        penalties.append("Unrecognized asset or trade category (-0.40)")
        failed_params.append("asset / trade (could not identify maintenance category)")

    if len(extracted.candidate_trades) > 1:
        score -= 0.25
        penalties.append(f"Ambiguous multi-trade symptoms: {extracted.candidate_trades} (-0.25)")
        failed_params.append(f"candidate_trades (ambiguous overlap: {', '.join(extracted.candidate_trades)})")

    if recent_room_tickets > 0:
        score -= 0.30
        penalties.append(f"Repeat incident in same room ({recent_room_tickets} prior active/recent) (-0.30)")
        failed_params.append(f"room_history ({recent_room_tickets} active ticket already open for Block {clean_block} Room {clean_room})")

    if extracted.llm_certainty < 0.70:
        score -= 0.20
        penalties.append(f"Low semantic clarity ({extracted.llm_certainty}) (-0.20)")
        failed_params.append(f"llm_certainty ({extracted.llm_certainty} < 0.70 clarity threshold)")

    return round(max(score, 0.0), 2), penalties, failed_params

def rank_technicians(conn, target_trade: str, target_block: Optional[str], is_emergency: bool) -> List[dict]:
    rows = conn.execute("SELECT * FROM technicians").fetchall()
    ranked = []
    for r in rows:
        tech = dict(r)
        if tech["status"] == "OFF_DUTY" or tech["active_tickets"] >= 3:
            continue
        if is_emergency and tech["hv_certified"] == 0:
            continue
        secondary = json.loads(tech["secondary_trades"])
        if tech["primary_trade"] == target_trade:
            skill = 1.0
        elif target_trade in secondary:
            skill = 0.5
        else:
            continue
        adjacent = json.loads(tech["adjacent_blocks"])
        if target_block and tech["current_block"] == target_block:
            proximity = 1.0
        elif target_block and target_block in adjacent:
            proximity = 0.6
        else:
            proximity = 0.2
        workload = min(tech["active_tickets"] / 3.0, 1.0)
        total_score = round((0.50 * skill) + (0.30 * proximity) - (0.20 * workload), 3)
        ranked.append({
            "tech_id": tech["id"],
            "name": tech["name"],
            "score": total_score,
            "breakdown": {
                "skill_weighted": round(0.50 * skill, 3),
                "proximity_weighted": round(0.30 * proximity, 3),
                "workload_penalty": round(-0.20 * workload, 3)
            }
        })
    return sorted(ranked, key=lambda x: x["score"], reverse=True)

def run_decision_3_router(conn, d1: SafetyGateDecision, d2: NormalizedComplaint, clean_block: Optional[str], clean_room: Optional[str], actor_role: str, recent_room_tickets: int) -> DispatchDecision:
    is_emergency = d1.emergency_flag or any(tag != "NONE" for tag in d2.hazard_tags)
    conf, penalties, failed_params = compute_confidence(d2, clean_block, clean_room, recent_room_tickets)

    if is_emergency and actor_role != "HOSTEL_WARDEN":
        failed_params.append(f"actor_role (safety hazard requires HOSTEL_WARDEN, active: {actor_role})")

    if conf < 0.75:
        return DispatchDecision(
            action="ESCALATED",
            computed_confidence=conf,
            confidence_penalties=penalties,
            failed_parameters=failed_params,
            is_emergency=is_emergency,
            escalation_reason=f"Confidence score ({conf}) fell below the 0.75 auto-dispatch threshold."
        )
    if is_emergency and actor_role != "HOSTEL_WARDEN":
        return DispatchDecision(
            action="ESCALATED",
            computed_confidence=conf,
            confidence_penalties=penalties,
            failed_parameters=failed_params,
            is_emergency=True,
            escalation_reason="Safety hazard detected — requires Hostel Warden authorization before dispatch."
        )
    primary_trade = d2.candidate_trades[0]
    candidates = rank_technicians(conn, primary_trade, clean_block, is_emergency)
    if not candidates:
        failed_params.append(f"technician_pool (0 available {'HV-certified ' if is_emergency else ''}{primary_trade} staff)")
        return DispatchDecision(
            action="ESCALATED",
            computed_confidence=conf,
            confidence_penalties=penalties,
            failed_parameters=failed_params,
            is_emergency=is_emergency,
            escalation_reason=f"No eligible {'HV-certified ' if is_emergency else ''}{primary_trade.lower()} technician currently available."
        )
    winner = candidates[0]
    return DispatchDecision(
        action="DISPATCHED",
        computed_confidence=conf,
        confidence_penalties=penalties,
        failed_parameters=[],
        is_emergency=is_emergency,
        assigned_tech_id=winner["tech_id"],
        assigned_tech_name=winner["name"],
        candidate_rankings=candidates
    )

@app.get("/", response_class=HTMLResponse)
def serve_ui():
    with open("index.html", "r", encoding="utf-8") as f:
        return f.read()

@app.get("/api/state")
def get_state():
    conn = get_db()
    techs = [dict(r) for r in conn.execute("SELECT * FROM technicians").fetchall()]
    tickets = [dict(r) for r in conn.execute("SELECT * FROM tickets ORDER BY id DESC").fetchall()]
    audits = [dict(r) for r in conn.execute("SELECT * FROM audit_log ORDER BY id DESC LIMIT 25").fetchall()]
    conn.close()
    return {"technicians": techs, "tickets": tickets, "audit_log": audits}

@app.post("/api/tickets")
def submit_complaint(req: ComplaintRequest):
    conn = get_db()
    before_snap = capture_system_snapshot(conn)
    d1 = run_decision_1_safety_gate(req.raw_text)
    if not d1.is_valid:
        trace = {"decision_1_safety": d1.model_dump(), "decision_2_llm": None, "decision_3_routing": None}
        cur = conn.execute(
            "INSERT INTO tickets (created_at, raw_text, actor_role, is_emergency, computed_confidence, status, escalation_reason, decision_trace) VALUES (?, ?, ?, 0, 0.0, 'REJECTED', ?, ?)",
            (datetime.now(timezone.utc).isoformat(), req.raw_text, req.actor_role, d1.blocked_reason, json.dumps(trace))
        )
        ticket_id = cur.lastrowid
        after_snap = capture_system_snapshot(conn)
        log_audit(conn, ticket_id, req.actor_role, "TICKET_REJECTED", f"Rejected at Gate 1: {d1.blocked_reason}", before_snap, after_snap)
        conn.commit()
        conn.close()
        return {"ticket_id": ticket_id, "status": "REJECTED", "trace": trace}

    d2 = run_decision_2_llm_extractor(req.raw_text)
    clean_block = None if d2.block == "NONE" else d2.block
    raw_room = d2.room.strip() if d2.room else ""
    clean_room = None if raw_room.upper() in ("NONE", "NULL", "") else re.sub(r"^room\s*", "", raw_room, flags=re.I)

    recent_count = 0
    if clean_block and clean_room:
        row = conn.execute(
            "SELECT COUNT(*) FROM tickets WHERE block = ? AND room = ? AND status IN ('DISPATCHED', 'ESCALATED', 'REROUTED_DISPATCHED')",
            (clean_block, clean_room)
        ).fetchone()
        recent_count = row[0]

    d3 = run_decision_3_router(conn, d1, d2, clean_block, clean_room, req.actor_role, recent_count)
    trace = {"decision_1_safety": d1.model_dump(), "decision_2_llm": d2.model_dump(), "decision_3_routing": d3.model_dump()}
    primary_trade = d2.candidate_trades[0] if d2.candidate_trades else "UNKNOWN"
    cur = conn.execute(
        "INSERT INTO tickets (created_at, raw_text, actor_role, block, room, trade, is_emergency, computed_confidence, status, assigned_tech_id, escalation_reason, decision_trace) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (datetime.now(timezone.utc).isoformat(), req.raw_text, req.actor_role, clean_block, clean_room, primary_trade, 1 if d3.is_emergency else 0, d3.computed_confidence, d3.action, d3.assigned_tech_id, d3.escalation_reason, json.dumps(trace))
    )
    ticket_id = cur.lastrowid
    if d3.action == "DISPATCHED" and d3.assigned_tech_id:
        conn.execute("UPDATE technicians SET active_tickets = active_tickets + 1, status = 'BUSY' WHERE id = ?", (d3.assigned_tech_id,))
        send_webhook(req.webhook_url, f"Ticket #{ticket_id} Dispatched -> {d3.assigned_tech_name} | Block {clean_block} Room {clean_room}")
    else:
        send_webhook(req.webhook_url, f"Ticket #{ticket_id} Escalated | Reason: {d3.escalation_reason}")

    after_snap = capture_system_snapshot(conn)
    log_audit(conn, ticket_id, req.actor_role, f"TICKET_{d3.action}", f"Status: {d3.action} | Tech: {d3.assigned_tech_name or 'None'} | Conf: {d3.computed_confidence}", before_snap, after_snap)
    conn.commit()
    conn.close()
    return {"ticket_id": ticket_id, "status": d3.action, "trace": trace}

@app.post("/api/tickets/{ticket_id}/resolve")
def resolve_escalation(ticket_id: int, req: EscalationResolveRequest):
    if req.actor_role != "HOSTEL_WARDEN":
        raise HTTPException(status_code=403, detail="Access Denied: Only Hostel Warden can approve escalated tickets.")
    conn = get_db()
    ticket = conn.execute("SELECT * FROM tickets WHERE id = ?", (ticket_id,)).fetchone()
    if not ticket or ticket["status"] != "ESCALATED":
        conn.close()
        raise HTTPException(status_code=400, detail="Ticket is not in ESCALATED state.")
    before_snap = capture_system_snapshot(conn)
    candidates = rank_technicians(conn, req.override_trade, req.override_block, bool(ticket["is_emergency"]))
    if not candidates:
        conn.close()
        raise HTTPException(status_code=409, detail=f"No eligible technicians available for {req.override_trade}.")
    winner = candidates[0]
    trace = json.loads(ticket["decision_trace"])
    trace["warden_override"] = {"approved_by": req.actor_role, "override_trade": req.override_trade, "override_block": req.override_block, "selected_tech": winner}
    conn.execute("UPDATE tickets SET status = 'DISPATCHED', block = ?, trade = ?, assigned_tech_id = ?, escalation_reason = NULL, decision_trace = ? WHERE id = ?", (req.override_block, req.override_trade, winner["tech_id"], json.dumps(trace), ticket_id))
    conn.execute("UPDATE technicians SET active_tickets = active_tickets + 1, status = 'BUSY' WHERE id = ?", (winner["tech_id"],))
    after_snap = capture_system_snapshot(conn)
    log_audit(conn, ticket_id, req.actor_role, "ESCALATION_APPROVED", f"Warden approved & dispatched {winner['name']}", before_snap, after_snap)
    send_webhook(req.webhook_url, f"Warden Approved Ticket #{ticket_id} -> Dispatched {winner['name']}")
    conn.commit()
    conn.close()
    return {"status": "DISPATCHED", "assigned_tech": winner}

@app.post("/api/tickets/{ticket_id}/field-report")
def process_field_failure(ticket_id: int, req: FieldReportRequest):
    if req.actor_role == "STUDENT":
        raise HTTPException(status_code=403, detail="Access Denied: Common Student profile cannot submit technician field overrides.")
    conn = get_db()
    ticket = conn.execute("SELECT * FROM tickets WHERE id = ?", (ticket_id,)).fetchone()
    if not ticket or ticket["status"] not in ("DISPATCHED", "REROUTED_DISPATCHED"):
        conn.close()
        raise HTTPException(status_code=400, detail="Only active dispatched tickets can submit field reports.")
    before_snap = capture_system_snapshot(conn)
    old_tech_id = ticket["assigned_tech_id"]
    if old_tech_id:
        conn.execute("UPDATE technicians SET active_tickets = MAX(0, active_tickets - 1) WHERE id = ?", (old_tech_id,))
        conn.execute("UPDATE technicians SET status = CASE WHEN active_tickets = 0 THEN 'AVAILABLE' ELSE 'BUSY' END WHERE id = ?", (old_tech_id,))
    is_emergency = bool(ticket["is_emergency"]) or req.hazard_discovered
    trace = json.loads(ticket["decision_trace"])
    if is_emergency and req.actor_role != "HOSTEL_WARDEN":
        new_status, reason, new_tech_id, new_tech_name, candidates = "ESCALATED", f"Field inspection uncovered electrical hazard ({req.field_note}) — escalated to Warden.", None, None, []
    else:
        candidates = rank_technicians(conn, req.actual_trade, ticket["block"], is_emergency)
        if candidates:
            new_status, reason, new_tech_id, new_tech_name = "REROUTED_DISPATCHED", None, candidates[0]["tech_id"], candidates[0]["name"]
            conn.execute("UPDATE technicians SET active_tickets = active_tickets + 1, status = 'BUSY' WHERE id = ?", (new_tech_id,))
        else:
            new_status, reason, new_tech_id, new_tech_name = "ESCALATED", f"No eligible {req.actual_trade.lower()} staff available after field reroute.", None, None
    trace["closed_loop_recovery"] = {"released_tech_id": old_tech_id, "field_note": req.field_note, "actual_trade": req.actual_trade, "hazard_discovered": req.hazard_discovered, "outcome_status": new_status, "reassigned_to": new_tech_name, "reroute_rankings": candidates}
    conn.execute("UPDATE tickets SET trade = ?, is_emergency = ?, status = ?, assigned_tech_id = ?, escalation_reason = ?, decision_trace = ? WHERE id = ?", (req.actual_trade, 1 if is_emergency else 0, new_status, new_tech_id, reason, json.dumps(trace), ticket_id))
    after_snap = capture_system_snapshot(conn)
    log_audit(conn, ticket_id, req.actor_role, "CLOSED_LOOP_REROUTE", f"Released {old_tech_id}; Field note: '{req.field_note}' -> {new_status} ({new_tech_name or 'Warden Queue'})", before_snap, after_snap)
    send_webhook(req.webhook_url, f"Closed-Loop Recovery on Ticket #{ticket_id}: Released {old_tech_id} -> {new_status}")
    conn.commit()
    conn.close()
    return {"status": new_status, "reassigned_to": new_tech_name, "escalation_reason": reason}

@app.post("/api/tickets/{ticket_id}/undo")
def undo_ticket_action(ticket_id: int, actor_role: ActorRole = "HOSTEL_WARDEN", webhook_url: Optional[str] = None):
    if actor_role != "HOSTEL_WARDEN":
        raise HTTPException(status_code=403, detail="Access Denied: Only Hostel Warden can execute state rollbacks.")
    conn = get_db()
    ticket = conn.execute("SELECT * FROM tickets WHERE id = ?", (ticket_id,)).fetchone()
    if not ticket or ticket["status"] == "ROLLED_BACK":
        conn.close()
        raise HTTPException(status_code=400, detail="Ticket cannot be rolled back.")
    before_snap = capture_system_snapshot(conn)
    tech_id = ticket["assigned_tech_id"]
    if tech_id:
        conn.execute("UPDATE technicians SET active_tickets = MAX(0, active_tickets - 1) WHERE id = ?", (tech_id,))
        conn.execute("UPDATE technicians SET status = CASE WHEN active_tickets = 0 THEN 'AVAILABLE' ELSE 'BUSY' END WHERE id = ?", (tech_id,))
    conn.execute("UPDATE tickets SET status = 'ROLLED_BACK', assigned_tech_id = NULL, escalation_reason = 'Rolled back by Hostel Warden' WHERE id = ?", (ticket_id,))
    after_snap = capture_system_snapshot(conn)
    log_audit(conn, ticket_id, actor_role, "ROLLBACK_EXECUTED", f"Reverted Ticket #{ticket_id} and freed technician {tech_id or 'None'}", before_snap, after_snap)
    send_webhook(webhook_url, f"Rollback Executed on Ticket #{ticket_id}: Technician {tech_id} freed.")
    conn.commit()
    conn.close()
    return {"status": "ROLLED_BACK", "freed_tech_id": tech_id}

@app.post("/api/reset")
def reset_demo():
    conn = get_db()
    conn.executescript("DELETE FROM tickets; DELETE FROM audit_log; DELETE FROM technicians; DELETE FROM sqlite_sequence;")
    conn.commit()
    conn.close()
    init_db()
    return {"status": "RESET_COMPLETE"}
