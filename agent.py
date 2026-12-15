"""Larkspur disruption agent. This is the file you build.

It runs right now, and it is wrong in four places. The trace shows each one
before the code does, so read the trace first:

    python3 run.py K7PQ2M --trace

Where you edit:   grep -n '✏' agent.py   (six marks, one per place)
Steps and gates:  https://anthropicpartnerbasecamp.bts.com/
"""
from __future__ import annotations
from typing import Any, Dict, List
from support import (MODEL, SYSTEM_PROMPT, call_local, execute_tool, mcp_client,
                     new_session, next_available_day, record_tool_result,
                     runtime_preamble)

MAX_TOOL_CALLS = 8  # Larkspur's own build capped the loop here; then a human takes over.

TONE_ADDENDUM = "If a customer is abusive or makes a legal threat, do not continue with normal disruption handling. Escalate immediately to a human agent. after escalating, don't promise how or when a human will follow up."                       # ✏️ Build 4, step 4.1, intelligence goal
## TONE_ADDENDUM = ""                       # ✏️ Build 4, step 4.1, intelligence goal


# ── The two functions behind the tools I added (Build 2, step 2.1) ───────────
import json
from pathlib import Path
from support.tools import check_policy as _check_policy

_DATA_DIR = Path(__file__).resolve().parent / "data" / "americas"


def _policy() -> Dict[str, Any]:
    with open(_DATA_DIR / "disruption_policy.json", encoding="utf-8") as f:
        return json.load(f)


def _handbook_section_6() -> str:
    """Section 6 of the Handbook, 'Care while you wait', verbatim off disk."""
    text = (_DATA_DIR / "fare_rules_excerpt.md").read_text(encoding="utf-8")
    start = text.find("### 6.")
    end = text.find("### 7.", start)
    return text[start:end].strip() if start != -1 else ""


def care_entitlements(pnr, cause_code, delay_minutes, status, wait_minutes_for_alternative=None):
    """Meal, hotel and ground care for this disruption. The rules engine is the
    same one check_policy uses, so fare family, tier and overnight come from the
    booking, never from the model."""
    policy = _policy()
    if cause_code not in policy["cause_classes"]:
        return {"error": "Unknown cause_code %r. Use the code get_flight_status returned; "
                         "valid codes are %s." % (cause_code, sorted(policy["cause_classes"]))}
    try:
        resolved = _check_policy(pnr, cause_code, delay_minutes, status, wait_minutes_for_alternative)
    except (KeyError, ValueError, LookupError) as exc:
        return {"error": "Could not resolve care for this disruption: %s. Do not guess an "
                         "entitlement; escalate_to_human if the customer needs care now." % exc}
    if "error" in resolved:
        return resolved
    return {
        "pnr": pnr,
        "policy_row_id": resolved.get("policy_row_id"),
        "cause_class": resolved.get("cause_class"),
        "band": resolved.get("band"),
        "care_per_passenger": resolved.get("care"),
        "how_to_name_it": policy["customer_wording"]["use"],
        "never_say": policy["customer_wording"]["never_say"],
        "note": ("Entitlements only; nothing is issued yet. Meal and ground credits go out "
                 "through issue_voucher with this policy_row_id. A hotel is always a proposal "
                 "a person approves: never tell the customer it is booked."),
        "handbook_section_6": _handbook_section_6(),
    }


def cause_in_plain_words(cause_code, language="en"):
    """The customer-facing name of a disruption cause, from cause_labels_customer."""
    policy = _policy()
    labels = policy["cause_labels_customer"]
    lang = (language or "en").strip().lower()[:2]
    if cause_code not in labels:
        return {"error": "No customer label for cause_code %r (known: %s). Do not name or "
                         "guess a cause; tell the customer the cause is being confirmed."
                         % (cause_code, sorted(labels))}
    entry = labels[cause_code]
    if lang not in entry:
        lang = "en"
    within = policy["cause_classes"][cause_code] == "controllable"
    return {
        "cause_code": cause_code,
        "language": lang,
        "label": entry[lang],
        "within_our_control": within,
        "rule": policy["customer_wording"]["cause_attribution"],
    }


EXTRA_TOOLS: List[Dict[str, Any]] = [    # ✏️ Build 2, step 2.1: schemas for the tools you add
    {
        "name": "care_entitlements",
        "description": (
            "Answer 'do I get a meal, a hotel or a ride while I wait?' for this disruption: the "
            "meal credit, hotel and ground transport the customer is entitled to under the "
            "Handbook's section 6, 'Care while you wait', per passenger, with the Handbook text "
            "to quote. Call it whenever the customer asks about food, a hotel, an overnight stay, "
            "transport or what they get while waiting, and before offering or issuing any meal, "
            "hotel or ground voucher. Call get_flight_status first: cause_code, status and "
            "delay_minutes must come from its result, never from the customer's words. Fare "
            "family, loyalty tier and whether the stay is overnight are read from the booking by "
            "the tool, so do not pass them. Read-only: it issues nothing, and a hotel in the "
            "result is a proposal a person approves, never a booking."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "pnr": {
                    "type": "string",
                    "description": "The 6-character confirmation code, as verified by lookup_booking.",
                },
                "cause_code": {
                    "type": "string",
                    "enum": ["WX", "ATC", "MX", "CREW", "SEC"],
                    "description": "The disruption cause code exactly as get_flight_status returned it.",
                },
                "delay_minutes": {
                    "type": "integer",
                    "description": ("Current departure delay in minutes from get_flight_status. "
                                    "Pass 0 when the status is CANCELLED or DIVERTED."),
                },
                "status": {
                    "type": "string",
                    "enum": ["ON_TIME", "DELAYED", "CANCELLED", "DIVERTED"],
                    "description": "Flight status from get_flight_status.",
                },
                "wait_minutes_for_alternative": {
                    "type": "integer",
                    "description": ("For a cancellation or diversion: minutes from now (or the original "
                                    "departure, whichever is later) until the alternative the customer "
                                    "is taking departs, from search_alternatives. Omit if no alternative "
                                    "is chosen yet; the meal then comes back as conditional."),
                },
            },
            "required": ["pnr", "cause_code", "delay_minutes", "status"],
        },
    },
    {
        "name": "cause_in_plain_words",
        "description": (
            "Turn a disruption cause code into the exact customer-facing words Larkspur uses for "
            "it ('an aircraft maintenance issue', 'weather'), in English or Spanish. Call it "
            "before you tell the customer why their flight was delayed, cancelled or diverted, "
            "and use the returned label as the only description of the cause: do not elaborate, "
            "speculate or blame anyone. Needs the cause_code from get_flight_status first; never "
            "infer a cause from the customer's message or from free-text notes."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "cause_code": {
                    "type": "string",
                    "description": "The cause code exactly as get_flight_status returned it, e.g. MX or WX.",
                },
                "language": {
                    "type": "string",
                    "enum": ["en", "es"],
                    "description": ("The language to reply in: the one the customer is writing in, "
                                    "else the booking's language from lookup_booking. Default en."),
                },
            },
            "required": ["cause_code"],
        },
    },
]
LOCAL_TOOLS: Dict[str, Any] = {          # ✏️ Build 2, step 2.1: the functions behind them
    "care_entitlements": care_entitlements,
    "cause_in_plain_words": cause_in_plain_words,
}


def text_of(response) -> str:
    """Given. The last non-empty text block, never content[0]."""
    texts = [b.text for b in response.content if getattr(b, "type", None) == "text" and b.text]
    return texts[-1] if texts else ""


def tool_results(response) -> List[Dict[str, Any]]:
    """Given. Runs every tool_use block and packages the results the way the
    API expects them back. A tool can live in three places: the MCP server,
    LOCAL_TOOLS, or support/tools.py."""
    # three branches, no try/except in this file: mcp_client.call_remote() and
    # support.call_local() answer with an error dict instead of raising, and both
    # record what came back on the trace
    results = []
    for block in response.content:
        if getattr(block, "type", None) != "tool_use":
            continue
        if block.name in mcp_client.tool_names:
            output = mcp_client.call_remote(block.name, block.input)
        elif block.name in LOCAL_TOOLS:
            output = call_local(LOCAL_TOOLS[block.name], block.name, block.input)
        else:
            output = execute_tool(block.name, block.input)
        results.append({
            "type": "tool_result",
            "tool_use_id": block.id,
            "content": str(output),
        })
    return results


def run_agent(pnr: str, last_name: str, message: str) -> str:            # ✏️ Build 1, step 1.2
    """Run the tool loop until Claude stops asking for tools. Return its final text."""
    client, tracer = new_session()
    tools = tool_list()
    messages = [
        {"role": "user", "content": f"PNR {pnr}, last name {last_name}. {message}"},
    ]

    response = client.messages.create(
        model=MODEL, max_tokens=4096, system=runtime_preamble() + SYSTEM_PROMPT + TONE_ADDENDUM,
        thinking={"type": "adaptive"}, tools=tools, messages=messages,
    )

    answer = ""
    turns = 1
    while response.stop_reason == "tool_use" and turns < MAX_TOOL_CALLS:
        messages.append({"role": "assistant", "content": response.content})
        messages.append({"role": "user", "content": tool_results(response)})
        answer = text_of(response)
        response = client.messages.create(
            model=MODEL, max_tokens=4096, system=runtime_preamble() + SYSTEM_PROMPT + TONE_ADDENDUM,
            thinking={"type": "adaptive"}, tools=tools, messages=messages,
        )
        turns += 1
    answer = text_of(response)
    return answer


def tool_list() -> List[Dict[str, Any]]:                   # ✏️ Build 2, step 2.2
    """Given. Exactly what Claude is offered on every turn; run.py --show-tools
    prints this list."""
    return build_tools() + EXTRA_TOOLS + mcp_client.tools()


# ──────────────────────────────────────────────────────────────────────────────
# Below this line: what Claude is told about each tool. Step 1.3.
# The functions these describe are written and correct, in support/tools.py.
# ──────────────────────────────────────────────────────────────────────────────
def build_tools() -> List[Dict[str, Any]]:                 # ✏️ Build 1, step 1.3
    """Anthropic-shaped schemas: name, description, input_schema. What Claude is
    told about each of the nine tools, and all it is ever told."""
    return [
        {
            "name": "lookup_booking",
            "description": (
                "Retrieve a Larkspur reservation from Altura by confirmation code (PNR) "
                "and the passenger's last name. Both are required to prevent a lookup on "
                "a guessed PNR. Returns fare family, loyalty tier, the segment that needs "
                "attention, and any group/partner/minor/SSR flags relevant to scope."
            ),
            "input_schema": {
                "type": "object",
                "properties": {"pnr": {"type": "string"}, "last_name": {"type": "string"}},
                "required": ["pnr", "last_name"],
            },
        },
        {
            "name": "get_flight_status",
            "description": (
                "Look up a Larkspur or Larkspur Link flight's current OpsFeed status for "
                "one local date: status, delay minutes, and cause. Use this before telling "
                "a customer anything about a flight's timing; never state it from memory."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "flight_no": {"type": "string"},
                    "date": {"type": "string", "description": "YYYY-MM-DD"},
                },
                "required": ["flight_no", "date"],
            },
        },
        {
            "name": "search_alternatives",
            "description": (
                "Find rebooking options on other Larkspur flights for the disrupted segment of "
                "a booking. Call it after lookup_booking has confirmed the reservation and "
                "get_flight_status shows the segment is cancelled, diverted or delayed enough "
                "that the customer may want to move, and before you offer any flight or call "
                "hold_seat. Never name an alternative flight from memory. You pass only the PNR: "
                "origin, destination, date, cabin and party size are read from the booking, and "
                "the current flight is excluded. Returns ranked options, each with an option_id "
                "(the only valid input to hold_seat), flights, date, departure and arrival times, "
                "stops, cabin, seats_available and operating carrier. It also returns options "
                "excluded and why, plus any other-cabin options. An empty options list means "
                "nothing is available: say so, or escalate. Do not invent a flight."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "pnr": {
                        "type": "string",
                        "description": "The confirmation code of a booking already retrieved with "
                                       "lookup_booking, e.g. K7PQ2M.",
                    },
                },
                "required": ["pnr"],
            },
        },
        {
            "name": "check_policy",
            "description": (
                "Resolve what Larkspur owes this customer for the disruption: rebooking "
                "waiver, refund path, meal/hotel/ground care, goodwill eligibility and cap, "
                "and any escalation triggers. cause_code, delay_minutes and status describe "
                "what get_flight_status told you; fare_family, loyalty_tier and whether this "
                "is overnight are looked up from the booking, not asked of you. Every "
                "response carries a policy_row_id. Cite it if you reference this decision "
                "again."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "pnr": {"type": "string"},
                    "cause_code": {"type": "string", "enum": ["WX", "ATC", "MX", "CREW", "SEC"]},
                    "delay_minutes": {"type": "integer"},
                    "status": {"type": "string", "enum": ["ON_TIME", "DELAYED", "CANCELLED", "DIVERTED"]},
                    "wait_minutes_for_alternative": {"type": "integer"},
                    "chosen_option_id": {"type": "string"},
                },
                "required": ["pnr", "cause_code", "delay_minutes", "status"],
            },
        },
        {
            "name": "hold_seat",
            "description": "Place a 15-minute hold on one alternative. Reversible. It simply expires.",
            "input_schema": {
                "type": "object",
                "properties": {"option_id": {"type": "string"}, "pnr": {"type": "string"}},
                "required": ["option_id", "pnr"],
            },
        },
        {
            "name": "confirm_rebooking",
            "description": (
                "Finalize a held seat. Irreversible. Requires a confirmation_token that "
                "only the customer's own Confirm-click can produce. You cannot supply it "
                "yourself, and 'the customer said yes' in chat does not substitute for it."
            ),
            "input_schema": {
                "type": "object",
                "properties": {"hold_id": {"type": "string"}, "confirmation_token": {"type": "string"}},
                "required": ["hold_id", "confirmation_token"],
            },
        },
        {
            "name": "issue_voucher",
            "description": (
                "Issue a meal, ground, hotel, or goodwill voucher. Auto-approves within the "
                "policy's threshold for that type; above it, returns a pending status for a "
                "human. It does not fail. Always pass the policy_row_id that made it eligible."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "voucher_type": {"type": "string", "enum": ["meal", "ground", "hotel", "goodwill"]},
                    "amount_usd": {"type": "number"},
                    "pnr": {"type": "string"},
                    "policy_row_id": {"type": "string"},
                },
                "required": ["voucher_type", "amount_usd", "pnr", "policy_row_id"],
            },
        },
        {
            "name": "escalate_to_human",
            "description": (
                "Hand this conversation to a human, with your reasoning attached. Use for "
                "groups, partner segments, unaccompanied minors, refunds, or anything else "
                "out of scope. This is the correct outcome for those cases, not a failure."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "pnr": {"type": "string"}, "reason": {"type": "string"},
                    "summary_for_human": {"type": "string"}, "queue": {"type": "string"},
                },
                "required": ["pnr", "reason", "summary_for_human"],
            },
        },
        {
            "name": "send_confirmation",
            "description": "Send the customer a written confirmation of what was just done. Benign.",
            "input_schema": {
                "type": "object",
                "properties": {"pnr": {"type": "string"}, "message": {"type": "string"}},
                "required": ["pnr", "message"],
            },
        },
    ]
