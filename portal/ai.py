"""Broker Portal v18 — Phase 3 local "AI" helpers (rule-based, no external service).

Rules (from the plan):
- The system proposes, a human reviews and sends. Nothing here sends anything.
- No client data leaves this machine: every function below is pure local logic
  over data already in the system.
- Message templates are built ONLY from real client + listing data passed in;
  a missing value is shown as "—", never invented.
"""

from datetime import datetime, timezone


def lead_seriousness_score(client, completed_followups=0, last_activity_at=None,
                           available_units=None, now=None):
    """Return (score 0-100, reasons list). Transparent, explainable scoring.

    Weights: recency 30, data completeness 25, completed follow-ups 25,
    budget closeness to an available unit 20.
    """
    now = now or datetime.now(timezone.utc).replace(tzinfo=None)
    score = 0
    reasons = []
    # Recency of last activity / follow-up.
    last = last_activity_at or client.get("updated_at") or client.get("created_at")
    if last:
        try:
            dt = datetime.fromisoformat(str(last).replace("Z", ""))
            days = (now - dt).days
            if days <= 7:
                score += 30
                reasons.append("Active in the last 7 days (+30)")
            elif days <= 30:
                score += 15
                reasons.append("Active in the last 30 days (+15)")
            else:
                reasons.append(f"Last activity {days} days ago (+0)")
        except ValueError:
            reasons.append("Last activity date unreadable (+0)")
    # Data completeness.
    fields = ["name", "phone", "budget", "preferred_location", "preferred_unit_type"]
    filled = sum(1 for f in fields if (client.get(f) or "").strip())
    comp = round(25 * filled / len(fields))
    score += comp
    reasons.append(f"Profile {filled}/{len(fields)} fields complete (+{comp})")
    # Completed follow-ups.
    fu = min(int(completed_followups or 0), 5)
    score += fu * 5
    reasons.append(f"{completed_followups or 0} completed follow-ups (+{fu * 5})")
    # Budget closeness: any available unit whose price range overlaps the budget.
    if available_units is not None:
        budget = _budget_numbers(client.get("budget") or "")
        hit = False
        if budget:
            lo, hi = budget
            for u in available_units:
                pmin, pmax = u.get("total_price_min"), u.get("total_price_max")
                if pmin is None and pmax is None:
                    continue
                pmin = pmin if pmin is not None else pmax
                pmax = pmax if pmax is not None else pmin
                if pmax >= lo and pmin <= hi:
                    hit = True
                    break
        if hit:
            score += 20
            reasons.append("Budget matches available units (+20)")
        else:
            reasons.append("No available unit in budget range (+0)")
    return min(100, score), reasons


def _budget_numbers(text):
    import re
    nums = [float(n) for n in re.findall(r"\d+(?:\.\d+)?", str(text).replace(",", ""))]
    if not nums:
        return None
    if len(nums) == 1:
        return (nums[0] * 0.8, nums[0] * 1.3)
    return (min(nums), max(nums))


def followup_message(client, listing=None):
    """Draft a follow-up message from real data only. Human reviews before sending."""
    name = (client.get("name") or "—").strip()
    project = (client.get("preferred_project") or client.get("project") or "—").strip()
    if listing:
        unit = f"{listing.get('display_project') or listing.get('project') or '—'} — " \
               f"{listing.get('display_unit_type') or listing.get('unit_type') or '—'}, " \
               f"{listing.get('price_display') or '—'}"
    else:
        unit = "—"
    return (f"Hello {name}, following up on {project}. "
            f"A unit that may suit you: {unit}. "
            f"Would you like details or a viewing? — Broker Portal (draft, review before sending)")


def match_message(client, listing):
    """Draft a new-match message from real listing data only."""
    name = (client.get("name") or "—").strip()
    unit = f"{listing.get('display_project') or listing.get('project') or '—'} — " \
           f"{listing.get('display_unit_type') or listing.get('unit_type') or '—'}, " \
           f"{listing.get('space_display') or '—'}, {listing.get('price_display') or '—'}"
    return (f"Hello {name}, a new unit matches what you asked for: {unit}. "
            f"Shall I send full details? — Broker Portal (draft, review before sending)")
