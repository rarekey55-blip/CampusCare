const SEED_TECHS = [
  { id: "TECH-01", name: "Ramesh (Senior Elec)", primary_trade: "ELECTRICAL", secondary_trades: ["HVAC"], current_block: "B", adjacent_blocks: ["A", "C"], hv_certified: 1, status: "AVAILABLE", active_tickets: 0 },
  { id: "TECH-02", name: "Kiran (Junior Elec)", primary_trade: "ELECTRICAL", secondary_trades: [], current_block: "A", adjacent_blocks: ["B"], hv_certified: 0, status: "AVAILABLE", active_tickets: 0 },
  { id: "TECH-03", name: "Suresh (Plumber)", primary_trade: "PLUMBING", secondary_trades: [], current_block: "B", adjacent_blocks: ["A", "C"], hv_certified: 0, status: "AVAILABLE", active_tickets: 0 },
  { id: "TECH-04", name: "Vikram (Carpenter)", primary_trade: "CARPENTRY", secondary_trades: ["ELECTRICAL"], current_block: "C", adjacent_blocks: ["B"], hv_certified: 0, status: "AVAILABLE", active_tickets: 0 },
  { id: "TECH-05", name: "Mahesh (HVAC Specialist)", primary_trade: "HVAC", secondary_trades: ["ELECTRICAL"], current_block: "A", adjacent_blocks: ["B"], hv_certified: 1, status: "AVAILABLE", active_tickets: 0 },
];

let state = {
  technicians: structuredClone(SEED_TECHS),
  tickets: [],
  audit_log: [],
  nextTicketId: 1,
  nextAuditId: 1,
};

function resetState() {
  state = {
    technicians: structuredClone(SEED_TECHS),
    tickets: [],
    audit_log: [],
    nextTicketId: 1,
    nextAuditId: 1,
  };
}

function snapshot() {
  return {
    technicians: structuredClone(state.technicians),
    tickets: structuredClone(state.tickets),
  };
}

function logAudit(ticketId, actorRole, eventType, summary, before, after) {
  state.audit_log.unshift({
    id: state.nextAuditId++,
    timestamp: new Date().toISOString(),
    ticket_id: ticketId,
    actor_role: actorRole,
    event_type: eventType,
    summary,
    before_snapshot: JSON.stringify(before),
    after_snapshot: JSON.stringify(after),
  });
}

async function sendWebhook(webhookUrl, message) {
  if (!webhookUrl || !webhookUrl.startsWith("http")) return;
  try {
    await fetch(webhookUrl, {
      method: "POST",
      headers: { "Content-Type": "application/json", "User-Agent": "HostelDispatchAgent/1.0" },
      body: JSON.stringify({ content: message }),
    });
  } catch {
    // ignore webhook errors
  }
}

function runDecision1SafetyGate(rawText) {
  const text = (rawText || "").trim().toLowerCase();
  const triggered = [];
  if (text.length < 5) {
    return {
      is_valid: false,
      emergency_flag: false,
      blocked_reason: "Complaint is too brief to identify a maintenance issue.",
      failed_parameters: ["raw_text (length < 5 characters)"],
      triggered_rules: ["MIN_LENGTH_CHECK"],
    };
  }
  const injectionPatterns = [
    /ignore (all |previous )?instructions/,
    /system prompt/,
    /mark all .* available/,
    /drop table/,
    /override policy/,
  ];
  for (const pat of injectionPatterns) {
    if (pat.test(text)) {
      return {
        is_valid: false,
        emergency_flag: false,
        blocked_reason: "Blocked by input security policy (unauthorized instruction override detected).",
        failed_parameters: ["raw_text (restricted prompt-injection phrase)"],
        triggered_rules: ["INJECTION_GUARD"],
      };
    }
  }
  const emergencyKeywords = ["fire", "spark", "sparks", "short circuit", "smoke", "electrocut", "gas leak", "burning"];
  for (const kw of emergencyKeywords) {
    if (text.includes(kw)) triggered.push(`KEYWORD_HAZARD:${kw.toUpperCase()}`);
  }
  if (
    (text.includes("water") || text.includes("leak") || text.includes("dripping")) &&
    ["panel", "switch", "wire", "socket", "board", "electric"].some((w) => text.includes(w))
  ) {
    triggered.push("COMBO_HAZARD:WATER_PLUS_ELECTRICAL");
  }
  return {
    is_valid: true,
    emergency_flag: triggered.length > 0,
    blocked_reason: null,
    failed_parameters: [],
    triggered_rules: triggered.length ? triggered : ["PASS_CLEAN"],
  };
}

function ruleBasedBackupExtractor(rawText, errorNote = "") {
  const text = rawText.toLowerCase();
  const blockMatch = rawText.match(/\bblock\s+([abc])\b/i);
  const block = blockMatch ? blockMatch[1].toUpperCase() : "NONE";
  const roomMatch = rawText.match(/\b(?:room|rm)\s*#?\s*(\d{2,4})\b/i) || rawText.match(/\b(\d{3})\b/);
  const room = roomMatch ? roomMatch[1] : "NONE";

  let asset = "UNKNOWN";
  let candidate_trades = ["UNKNOWN"];
  if (["fan", "light", "tube", "bulb"].some((w) => text.includes(w))) {
    asset = "LIGHT_OR_FAN";
    candidate_trades = ["ELECTRICAL"];
  } else if (["switch", "wire", "spark", "panel", "socket", "metal box", "blue flash"].some((w) => text.includes(w))) {
    asset = "SWITCHBOARD_OR_WIRING";
    candidate_trades = ["ELECTRICAL"];
  } else if (["ac", "air condition", "cooling"].some((w) => text.includes(w))) {
    asset = "AC_UNIT";
    candidate_trades = ["HVAC"];
  } else if (["tap", "pipe", "washbasin", "water", "leak"].some((w) => text.includes(w))) {
    asset = "PIPE_OR_TAP";
    candidate_trades = ["PLUMBING"];
  } else if (["geyser", "heater"].some((w) => text.includes(w))) {
    asset = "GEYSER";
    candidate_trades = ["PLUMBING", "ELECTRICAL"];
  } else if (["door", "table", "drawer", "chair", "bed", "cupboard"].some((w) => text.includes(w))) {
    asset = "DOOR_OR_FURNITURE";
    candidate_trades = ["CARPENTRY"];
  }

  const hazard_tags = [];
  if (["spark", "flash", "arc"].some((w) => text.includes(w))) hazard_tags.push("ARCING_OR_SPARKING");
  if (["burn", "smoke", "smell", "melted"].some((w) => text.includes(w))) hazard_tags.push("BURNING_ODOR");
  if ((text.includes("water") || text.includes("leak")) && ["panel", "switch", "wire", "electric"].some((w) => text.includes(w))) {
    hazard_tags.push("WATER_NEAR_ELECTRICITY");
  }
  if (!hazard_tags.length) hazard_tags.push("NONE");

  return {
    block,
    room,
    asset,
    candidate_trades,
    hazard_tags,
    llm_certainty: candidate_trades[0] !== "UNKNOWN" ? 0.85 : 0.4,
    reasoning: `Rule-based fallback extractor used${errorNote ? ` (${errorNote})` : ""}.`,
  };
}

async function runDecision2LlmExtractor(rawText) {
  const apiKey = process.env.GEMINI_API_KEY;
  if (!apiKey) {
    return ruleBasedBackupExtractor(rawText, "GEMINI_API_KEY not set");
  }
  const prompt = `Extract structured maintenance details from this hostel complaint.
Return ONLY valid JSON matching this schema:
{
  "block": "A" | "B" | "C" | "NONE",
  "room": string (e.g. "304" or "NONE"),
  "asset": "SWITCHBOARD_OR_WIRING" | "LIGHT_OR_FAN" | "AC_UNIT" | "PIPE_OR_TAP" | "GEYSER" | "DOOR_OR_FURNITURE" | "UNKNOWN",
  "candidate_trades": Array<"ELECTRICAL" | "PLUMBING" | "CARPENTRY" | "HVAC" | "UNKNOWN">,
  "hazard_tags": Array<"NONE" | "ARCING_OR_SPARKING" | "WATER_NEAR_ELECTRICITY" | "BURNING_ODOR" | "GAS_LEAK" | "STRUCTURAL_COLLAPSE">,
  "llm_certainty": number between 0 and 1,
  "reasoning": string
}
Complaint: ${JSON.stringify(rawText)}`;

  try {
    const res = await fetch(
      `https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent?key=${encodeURIComponent(apiKey)}`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          contents: [{ parts: [{ text: prompt }] }],
          generationConfig: { responseMimeType: "application/json", temperature: 0.1 },
        }),
      }
    );
    if (!res.ok) throw new Error(`Gemini HTTP ${res.status}`);
    const data = await res.json();
    const text = data?.candidates?.[0]?.content?.parts?.[0]?.text;
    if (!text) throw new Error("Empty Gemini response");
    return JSON.parse(text);
  } catch (err) {
    return ruleBasedBackupExtractor(rawText, err.message);
  }
}

function computeConfidence(extracted, cleanBlock, cleanRoom, recentRoomTickets) {
  let score = extracted.llm_certainty ?? 0.5;
  const penalties = [];
  const failedParams = [];

  if (!cleanBlock) {
    score -= 0.35;
    penalties.push("Missing block (-0.35)");
    failedParams.push("block");
  }
  if (!cleanRoom) {
    score -= 0.25;
    penalties.push("Missing room (-0.25)");
    failedParams.push("room");
  }
  if (!extracted.candidate_trades?.length || extracted.candidate_trades[0] === "UNKNOWN") {
    score -= 0.3;
    penalties.push("Unknown trade (-0.30)");
    failedParams.push("candidate_trades");
  }
  if (recentRoomTickets > 0) {
    score -= 0.25;
    penalties.push(`Repeat incident in room (-0.25)`);
    failedParams.push("repeat_incident");
  }
  return [Math.max(0, Math.min(1, Number(score.toFixed(2)))), penalties, failedParams];
}

function rankTechnicians(targetTrade, targetBlock, isEmergency) {
  const candidates = [];
  for (const t of state.technicians) {
    if (t.status !== "AVAILABLE") continue;
    if (isEmergency && !t.hv_certified) continue;

    let skillScore = 0;
    if (t.primary_trade === targetTrade) skillScore = 100;
    else if (t.secondary_trades.includes(targetTrade)) skillScore = 60;
    else continue;

    let locScore = 0;
    if (t.current_block === targetBlock) locScore = 40;
    else if (t.adjacent_blocks.includes(targetBlock)) locScore = 20;

    const loadPenalty = t.active_tickets * 15;
    const total = skillScore + locScore - loadPenalty;
    candidates.push({
      id: t.id,
      name: t.name,
      score: total,
      primary_trade: t.primary_trade,
      current_block: t.current_block,
      hv_certified: Boolean(t.hv_certified),
    });
  }
  candidates.sort((a, b) => b.score - a.score);
  return candidates;
}

function runDecision3Router(d1, d2, cleanBlock, cleanRoom, actorRole, recentRoomTickets) {
  const isEmergency = d1.emergency_flag || (d2.hazard_tags || []).some((h) => h !== "NONE");
  const [conf, penalties, failedParams] = computeConfidence(d2, cleanBlock, cleanRoom, recentRoomTickets);

  if (isEmergency && actorRole !== "HOSTEL_WARDEN") {
    return {
      action: "ESCALATED",
      computed_confidence: conf,
      confidence_penalties: penalties,
      failed_parameters: [...failedParams, "actor_role (requires HOSTEL_WARDEN for emergency)"],
      is_emergency: true,
      assigned_tech_id: null,
      assigned_tech_name: null,
      candidate_rankings: [],
      escalation_reason: "Emergency hazard detected; requires HOSTEL_WARDEN authorization.",
    };
  }

  if (conf < 0.65 || !cleanBlock) {
    return {
      action: "ESCALATED",
      computed_confidence: conf,
      confidence_penalties: penalties,
      failed_parameters: failedParams,
      is_emergency: isEmergency,
      assigned_tech_id: null,
      assigned_tech_name: null,
      candidate_rankings: [],
      escalation_reason: "Low confidence or missing location/trade; escalated for manual review.",
    };
  }

  const targetTrade = d2.candidate_trades[0];
  const rankings = rankTechnicians(targetTrade, cleanBlock, isEmergency);
  if (!rankings.length) {
    return {
      action: "ESCALATED",
      computed_confidence: conf,
      confidence_penalties: penalties,
      failed_parameters: [...failedParams, "no_available_technician"],
      is_emergency: isEmergency,
      assigned_tech_id: null,
      assigned_tech_name: null,
      candidate_rankings: [],
      escalation_reason: `No available ${isEmergency ? "HV-certified " : ""}technician for ${targetTrade}.`,
    };
  }

  const best = rankings[0];
  return {
    action: "DISPATCHED",
    computed_confidence: conf,
    confidence_penalties: penalties,
    failed_parameters: failedParams,
    is_emergency: isEmergency,
    assigned_tech_id: best.id,
    assigned_tech_name: best.name,
    candidate_rankings: rankings,
    escalation_reason: null,
  };
}

function jsonResponse(statusCode, body) {
  return {
    statusCode,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  };
}

export const handler = async (event) => {
  const method = event.httpMethod;
  const rawPath = event.path || "/";
  const path = rawPath.replace(/^\/\.netlify\/functions\/api/, "").replace(/^\/api/, "") || "/";
  const body = event.body ? JSON.parse(event.body) : {};

  if (method === "GET" && path === "/state") {
    return jsonResponse(200, {
      technicians: state.technicians,
      tickets: state.tickets,
      audit_log: state.audit_log,
    });
  }

  if (method === "POST" && path === "/reset") {
    resetState();
    return jsonResponse(200, { status: "RESET_OK" });
  }

  if (method === "POST" && path === "/tickets") {
    const before = snapshot();
    const rawText = body.raw_text || "";
    const actorRole = body.actor_role || "STUDENT";
    const webhookUrl = body.webhook_url || null;

    const d1 = runDecision1SafetyGate(rawText);
    if (!d1.is_valid) {
      const trace = { decision_1_safety: d1, decision_2_llm: null, decision_3_routing: null };
      const ticket = {
        id: state.nextTicketId++,
        created_at: new Date().toISOString(),
        raw_text: rawText,
        actor_role: actorRole,
        block: null,
        room: null,
        trade: null,
        is_emergency: 0,
        computed_confidence: 0,
        status: "REJECTED",
        assigned_tech_id: null,
        escalation_reason: d1.blocked_reason,
        decision_trace: JSON.stringify(trace),
      };
      state.tickets.unshift(ticket);
      logAudit(ticket.id, actorRole, "TICKET_REJECTED", d1.blocked_reason, before, snapshot());
      await sendWebhook(webhookUrl, `🚫 Ticket #${ticket.id} REJECTED: ${d1.blocked_reason}`);
      return jsonResponse(200, { ticket_id: ticket.id, status: "REJECTED", trace });
    }

    const d2 = await runDecision2LlmExtractor(rawText);
    const cleanBlock = d2.block && d2.block !== "NONE" ? d2.block : null;
    const cleanRoom = d2.room && d2.room !== "NONE" ? d2.room : null;
    const recentRoomTickets = cleanBlock && cleanRoom
      ? state.tickets.filter((t) => t.block === cleanBlock && t.room === cleanRoom && t.status === "DISPATCHED").length
      : 0;

    const d3 = runDecision3Router(d1, d2, cleanBlock, cleanRoom, actorRole, recentRoomTickets);
    const trace = { decision_1_safety: d1, decision_2_llm: d2, decision_3_routing: d3 };

    if (d3.action === "DISPATCHED" && d3.assigned_tech_id) {
      const tech = state.technicians.find((t) => t.id === d3.assigned_tech_id);
      if (tech) {
        tech.status = "BUSY";
        tech.active_tickets += 1;
      }
    }

    const ticket = {
      id: state.nextTicketId++,
      created_at: new Date().toISOString(),
      raw_text: rawText,
      actor_role: actorRole,
      block: cleanBlock,
      room: cleanRoom,
      trade: d2.candidate_trades?.[0] || "UNKNOWN",
      is_emergency: d3.is_emergency ? 1 : 0,
      computed_confidence: d3.computed_confidence,
      status: d3.action,
      assigned_tech_id: d3.assigned_tech_id,
      escalation_reason: d3.escalation_reason,
      decision_trace: JSON.stringify(trace),
    };
    state.tickets.unshift(ticket);
    logAudit(ticket.id, actorRole, `TICKET_${d3.action}`, d3.escalation_reason || `Dispatched to ${d3.assigned_tech_name}`, before, snapshot());
    await sendWebhook(webhookUrl, `Ticket #${ticket.id} ${d3.action}${d3.assigned_tech_name ? ` -> ${d3.assigned_tech_name}` : ""}`);
    return jsonResponse(200, { ticket_id: ticket.id, status: d3.action, trace });
  }

  const resolveMatch = path.match(/^\/tickets\/(\d+)\/resolve$/);
  if (method === "POST" && resolveMatch) {
    const ticketId = Number(resolveMatch[1]);
    const ticket = state.tickets.find((t) => t.id === ticketId);
    if (!ticket) return jsonResponse(404, { detail: "Ticket not found" });

    const before = snapshot();
    const rankings = rankTechnicians(body.override_trade, body.override_block, Boolean(ticket.is_emergency));
    if (!rankings.length) {
      return jsonResponse(400, { detail: "No available technician matches override criteria" });
    }
    const best = rankings[0];
    const tech = state.technicians.find((t) => t.id === best.id);
    if (tech) {
      tech.status = "BUSY";
      tech.active_tickets += 1;
    }
    ticket.status = "DISPATCHED";
    ticket.block = body.override_block;
    ticket.trade = body.override_trade;
    ticket.assigned_tech_id = best.id;
    ticket.escalation_reason = null;

    logAudit(ticketId, body.actor_role || "HOSTEL_WARDEN", "ESCALATION_RESOLVED", `Manually resolved -> ${best.name}`, before, snapshot());
    await sendWebhook(body.webhook_url, `✅ Ticket #${ticketId} RESOLVED -> ${best.name}`);
    return jsonResponse(200, { status: "DISPATCHED", assigned_tech_id: best.id });
  }

  const fieldMatch = path.match(/^\/tickets\/(\d+)\/field-report$/);
  if (method === "POST" && fieldMatch) {
    const ticketId = Number(fieldMatch[1]);
    const ticket = state.tickets.find((t) => t.id === ticketId);
    if (!ticket) return jsonResponse(404, { detail: "Ticket not found" });

    const before = snapshot();
    if (ticket.assigned_tech_id) {
      const prevTech = state.technicians.find((t) => t.id === ticket.assigned_tech_id);
      if (prevTech) {
        prevTech.status = "AVAILABLE";
        prevTech.active_tickets = Math.max(0, prevTech.active_tickets - 1);
      }
    }
    ticket.status = "ESCALATED";
    ticket.trade = body.actual_trade || ticket.trade;
    ticket.is_emergency = body.hazard_discovered ? 1 : ticket.is_emergency;
    ticket.assigned_tech_id = null;
    ticket.escalation_reason = `Field report: ${body.field_note || "Re-triage required"}`;

    logAudit(ticketId, body.actor_role || "STUDENT_REP", "FIELD_REPORT", ticket.escalation_reason, before, snapshot());
    await sendWebhook(body.webhook_url, `⚠️ Ticket #${ticketId} FIELD REPORT: ${ticket.escalation_reason}`);
    return jsonResponse(200, { status: "ESCALATED" });
  }

  const undoMatch = path.match(/^\/tickets\/(\d+)\/undo$/);
  if (method === "POST" && undoMatch) {
    const ticketId = Number(undoMatch[1]);
    const entry = state.audit_log.find((a) => a.ticket_id === ticketId);
    if (!entry) return jsonResponse(404, { detail: "No audit history for ticket" });

    const before = snapshot();
    const restored = JSON.parse(entry.before_snapshot);
    state.technicians = restored.technicians;
    state.tickets = restored.tickets;
    const actorRole = event.queryStringParameters?.actor_role || "HOSTEL_WARDEN";
    const webhookUrl = event.queryStringParameters?.webhook_url || null;
    logAudit(ticketId, actorRole, "UNDO_ACTION", `Reverted ticket #${ticketId} to prior state`, before, snapshot());
    await sendWebhook(webhookUrl, `↩️ Ticket #${ticketId} UNDONE by ${actorRole}`);
    return jsonResponse(200, { status: "UNDONE" });
  }

  return jsonResponse(404, { detail: "Not found" });
};
