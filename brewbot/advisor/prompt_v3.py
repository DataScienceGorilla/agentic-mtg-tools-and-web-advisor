"""
System prompt v3 ("short") - prompts/v3/advisor.md, plus the smaller deck context that goes with it.

A blind test on nine of the player's decks (2026-12-25) found a two-paragraph prompt picked cuts at least
as well as the 12,850-word v2, on a quarter of the reading. So v3 says how to judge a card once, states what the app
needs, and leaves out the framework, the playbook and the computed deck analysis (jobs over / under
target, power grades, "lightest cards"). It gives the facts and leaves the judging to the model.
"""
import re

from brewbot import paths
from brewbot.advisor import prompt_v2, refusals

_LISTED_ROLES = ("CONCRETE ROLES", "MULTI-ROLE CARDS")


def build(bracket_rules: str) -> str:
    text = (paths.PROMPTS / "v3" / "advisor.md").read_text(encoding="utf-8").strip()
    return text.replace("{{BRACKET_RULES}}", bracket_rules.strip())


def trim_details(details: str) -> str:
    """Card details without the role tallies, and without the bracket rules the prompt already carries."""
    details = "\n".join(ln for ln in details.split("\n") if not ln.startswith(_LISTED_ROLES))
    details = re.sub(r"\. Use this density to judge synergy[^\n]*", ".", details)
    return re.sub(r"\n\(Weigh these signals against.*?(?=\n# RULES THAT GOVERN|\Z)", "", details, flags=re.S)


def situation_block(deck: dict | None, template: dict | None, note: str = "", refused: list | None = None) -> str:
    """The [SITUATION] note on the player's latest message: facts only, no advice."""
    stage = prompt_v2.stage(deck)[1]
    out = ["[SITUATION - from the app; the player doesn't see this]", f"- {stage}"]
    if (note or "").strip():
        out.append("- They edited the deck since your last reply (listed above).")
    t = template if isinstance(template, dict) else {}
    want, have = t.get("targets") or {}, t.get("have") or {}
    if (deck or {}).get("cards"):
        rows = [f"{k} {prompt_v2._num(have.get(k))} (typical {prompt_v2._num(want.get(k))})"
                for k in ("lands", "ramp", "draw", "interaction") if k in want]
        if rows:
            out.append("- Counts on their deck panel: " + ", ".join(rows) + ". Typical is a general template, not a goal "
                       "the player set: their gameplan decides.")
    return "\n".join(out + refusals.lines(refused or []))
