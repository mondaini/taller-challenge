"""
Team engineering productivity insights.

validate events -> compute metrics -> build prompt -> call LLM -> validate reply
The LLM only ever sees the aggregated metrics, never the raw events.
"""
import json
from datetime import datetime

EVENT_TYPES = {"pr_opened", "pr_merged", "deployment", "incident"}
PR_EVENTS = {"pr_opened", "pr_merged"}


class InvalidEventError(ValueError):
    """Malformed input event -> 422 at the API layer."""


class LLMError(RuntimeError):
    """LLM unavailable or returned garbage -> 502 at the API layer."""


# ---- validation -------------------------------------------------------------

def parse_timestamp(value, idx: int) -> datetime:
    if not isinstance(value, str) or not value.endswith("Z"):
        raise InvalidEventError(f"event {idx}: timestamp must be ISO-8601 ending in Z")
    try:
        # fromisoformat on 3.10 doesn't understand 'Z', swap it for an explicit offset
        return datetime.fromisoformat(value[:-1] + "+00:00")
    except ValueError:
        raise InvalidEventError(f"event {idx}: bad timestamp {value!r}") from None


def validate_events(events) -> list[dict]:
    if not isinstance(events, list):
        raise InvalidEventError("events must be a list")

    cleaned = []
    for i, ev in enumerate(events):
        if not isinstance(ev, dict):
            raise InvalidEventError(f"event {i}: expected an object")
        etype = ev.get("type")
        if not isinstance(etype, str) or etype not in EVENT_TYPES:
            raise InvalidEventError(f"event {i}: unknown type {etype!r}")
        pr_id = ev.get("id")
        if etype in PR_EVENTS and not (isinstance(pr_id, str) and pr_id):
            raise InvalidEventError(f"event {i}: {etype} needs a string id")
        cleaned.append({"type": etype, "id": pr_id, "ts": parse_timestamp(ev.get("timestamp"), i)})
    return cleaned


# ---- metrics ----------------------------------------------------------------

def compute_metrics(events: list[dict]) -> dict:
    opened, merged = {}, {}
    deployments = incidents = 0
    for ev in events:
        if ev["type"] == "pr_opened":
            opened[ev["id"]] = ev["ts"]
        elif ev["type"] == "pr_merged":
            merged[ev["id"]] = ev["ts"]
        elif ev["type"] == "deployment":
            deployments += 1
        else:
            incidents += 1

    cycle_hours = []
    for pr_id, merged_at in merged.items():
        opened_at = opened.get(pr_id)
        if opened_at is None:
            continue  # merge without a matching open (opened before the window etc) - skip for cycle time
        hours = (merged_at - opened_at).total_seconds() / 3600
        if hours < 0:
            raise InvalidEventError(f"pr {pr_id}: merged before it was opened")
        cycle_hours.append(hours)

    return {
        "merged_prs": len(merged),
        "average_pr_cycle_time_hours": round(sum(cycle_hours) / len(cycle_hours), 2) if cycle_hours else None,
        "deployments": deployments,
        "incidents": incidents,
    }


# ---- LLM --------------------------------------------------------------------

def build_prompt(metrics: dict) -> str:
    # only aggregates in here: no ids, no timestamps, no people
    return (
        "You are summarising engineering productivity for a software team.\n"
        "Talk about the team as a whole; never mention, rank or compare individual engineers.\n"
        "average_pr_cycle_time_hours is null when no PR was both opened and merged in the period.\n"
        f"Metrics: {json.dumps(metrics)}\n"
        'Reply with JSON only, shaped like {"summary": "...", "recommendations": ["..."]}'
    )


def parse_llm_response(raw) -> dict:
    try:
        data = json.loads(raw)
    except (TypeError, ValueError) as e:
        raise LLMError("LLM returned invalid JSON") from e
    if not isinstance(data, dict):
        raise LLMError("LLM response is not a JSON object")

    summary = data.get("summary")
    recs = data.get("recommendations")
    if not isinstance(summary, str):
        raise LLMError("LLM response: summary must be a string")
    if not isinstance(recs, list) or not all(isinstance(r, str) for r in recs):
        raise LLMError("LLM response: recommendations must be a list of strings")
    return {"summary": summary, "recommendations": recs}


def call_llm(llm_client, prompt: str, timeout_seconds: float) -> dict:
    # retry once, and only for transient transport failures. a bad reply isn't
    # transient so it goes straight to LLMError via parse_llm_response.
    last_exc = None
    for _ in range(2):
        try:
            return parse_llm_response(llm_client.complete(prompt, timeout_seconds))
        except (TimeoutError, ConnectionError) as e:
            last_exc = e
    raise LLMError("LLM unavailable after retry") from last_exc


# ---- entry point ------------------------------------------------------------

def generate_team_insight(team_id: str, events: list[dict], llm_client, timeout_seconds: float = 10.0) -> dict:
    if not isinstance(team_id, str) or not team_id:
        raise ValueError("team_id must be a non-empty string")

    metrics = compute_metrics(validate_events(events))
    insight = call_llm(llm_client, build_prompt(metrics), timeout_seconds)
    return {"team_id": team_id, "metrics": metrics, "insight": insight}
