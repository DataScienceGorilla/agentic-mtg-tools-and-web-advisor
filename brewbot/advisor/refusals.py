"""
What the player has turned down in this chat, and what has changed in the deck since.

Everything comes from the transcript the browser sends with each message: the advisor's proposals with
the player's decisions, and the editor's "[Deck edits since your last reply: ...]" notes. Nothing extra
is stored.

A refused card stays refused until the deck changes. Then the advisor may raise it once more, if it can
name the card that came in or went out since the no. The advisor judges whether that change matters; this
module only checks that it really happened. A second no is final. The player can bring a card back any time
by naming it.
"""
import re

REFUSED = ("rejected", "withdrawn")
_NOTE = re.compile(r"\[Deck edits since your last reply: (.*?)\](?=\n|$)", re.S)
_QTY = re.compile(r"^\d+ (?=\D)")


def _key(name) -> str:
    return str(name or "").split(" // ")[0].strip().lower()


def _edits(note: str) -> tuple[list[str], list[str], bool]:
    """(added, removed, unlisted) from an editor note; unlisted = too many changes for it to name."""
    added, removed, unlisted = [], [], False
    for body in _NOTE.findall(note or ""):
        for part in body.split("; "):
            if part.startswith("+"):
                added.append(_QTY.sub("", part[1:]))
            elif part.startswith("-"):
                removed.append(part[1:])
            elif part.startswith("deck heavily changed"):
                unlisted = True
    return added, removed, unlisted


def collect(history: list | None, deck: dict | None) -> list[dict]:
    """Refusals that still matter, oldest first: {cut, add, why, times, added, removed, unlisted}."""
    have = {_key(c.get("name")) for c in (deck or {}).get("cards") or [] if isinstance(c, dict)}
    found: dict[tuple, dict] = {}
    for i, m in enumerate(history or []):
        if not isinstance(m, dict):
            continue
        added, removed, unlisted = _edits(str(m.get("note") or "")) if m.get("role") == "user" else ([], [], False)
        for r in found.values():
            r["added"] += [n for n in added if n not in r["added"]]
            r["removed"] += [n for n in removed if n not in r["removed"]]
            r["unlisted"] = r["unlisted"] or unlisted
        for p in m.get("proposals") or []:
            if not isinstance(p, dict) or not (p.get("cut") or p.get("add")):
                continue
            k = (_key(p.get("cut")), _key(p.get("add")))
            if p.get("status") in REFUSED:
                rc = p.get("reconsider") if isinstance(p.get("reconsider"), dict) else {}
                why = " ".join(str(p.get("note") or rc.get("note") or "").split())[:200]
                old = found.pop(k, None)
                found[k] = {"cut": p.get("cut") or "", "add": p.get("add") or "",
                            "why": why or (old or {}).get("why", ""), "times": (old or {}).get("times", 0) + 1,
                            "added": [], "removed": [], "unlisted": False}
            elif p.get("status") == "accepted":
                found.pop(k, None)
    out = []
    for r in found.values():
        # settled some other way: the card went in, or the card they defended is gone
        if (r["add"] and _key(r["add"]) in have) or (r["cut"] and _key(r["cut"]) not in have):
            continue
        r["added"] = [n for n in r["added"] if _key(n) in have]
        r["removed"] = [n for n in r["removed"] if _key(n) not in have]
        out.append(r)
    return out


def _what(r: dict) -> str:
    if r["cut"] and r["add"]:
        return f"cutting {r['cut']} for {r['add']}"
    return f"adding {r['add']}" if r["add"] else f"cutting {r['cut']}"


def lines(refusals: list[dict], limit: int = 20, max_changes: int = 30) -> list[str]:
    """The refusals as [SITUATION] lines, with one shared list of what changed in the deck."""
    if not refusals:
        return []
    refusals = refusals[-limit:]
    out = ["- They turned down: " + "; ".join(
        _what(r) + (f" (\"{r['why']}\")" if r["why"] else "") + (" (twice: final)" if r["times"] > 1 else "")
        for r in refusals) + "."]
    changes = {}  # latest first: the newest refusal's list holds only what came after it
    for r in reversed(refusals):
        for sign, names in (("+", r["added"]), ("-", r["removed"])):
            for n in names:
                changes.setdefault(f"{sign}{n}")
    if changes:
        out.append(f"- Deck changes since then, newest first: {', '.join(list(changes)[:max_changes])}.")
    elif any(r["unlisted"] for r in refusals):
        out.append("- The deck has changed a lot since then.")
    return out


def _mentions(text: str, name: str) -> bool:
    """The player named this card, in full or by the part before the comma."""
    full = _key(name)
    short = full.split(",")[0]
    return any(re.search(rf"(?<!\w){re.escape(n)}(?!\w)", (text or "").lower())
               for n in {full, short} if len(n) > 3)


def _matching(cut: str, add: str, refusals: list[dict]) -> dict | None:
    """The refusal this proposal repeats. A refused swap covers that exact swap: no to "Sigil out, Mox in"
    doesn't say which half was wrong. Two refused swaps over the same card do."""
    for r in refusals:
        same = (_key(r["cut"]), _key(r["add"])) == (_key(cut), _key(add))
        if same or (r["add"] and not r["cut"] and _key(r["add"]) == _key(add)) \
                or (r["cut"] and not r["add"] and _key(r["cut"]) == _key(cut)):
            return r
    for side, name in (("add", add), ("cut", cut)):
        hits = [r for r in refusals if name and r[side] and _key(r[side]) == _key(name)]
        if len(hits) > 1:
            return hits[-1]
    return None


def problem(cut: str, add: str, changed: str, refusals: list[dict], player_message: str = "") -> str | None:
    """Why this proposal can't be shown, or None when it can."""
    r = _matching(cut, add, refusals)
    if not r or any(_mentions(player_message, n) for n in (cut, add) if n):
        return None
    no = f"the player already turned down {_what(r)}" + (f" (\"{r['why']}\")" if r["why"] else "")
    if r["times"] > 1:
        return no + " twice; only they can bring it back"
    if r["unlisted"] and changed:
        return None
    if changed and _key(changed) in {_key(n) for n in r["added"] + r["removed"]}:
        return None
    if r["added"] or r["removed"]:
        return no + ("; to raise it again, `changed` must name a card added or removed since then that makes it "
                     "better now")
    return no + ", and the deck hasn't changed since"
