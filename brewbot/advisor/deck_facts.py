"""
Two facts about a deck that the advisor kept missing (Ygra, Eater of All, 2026-12-25):

- commander_lines: when the commander changes what other cards ARE ("Other creatures are Food artifacts"),
  which cards in the deck care. An artifact wipe is then a creature wipe.
- earlier_words: what the player said about this deck's cards in their earlier chats about the same deck,
  in their own words.

Plain text matching, no model calls. Facts only; the advisor does the judging.
"""
import json
import re
from pathlib import Path

from brewbot.advisor.refusals import REFUSED, _key, _mentions

_CARD = re.compile(r"^\[[WUBRGC]+\] (.+?) (?:\{\S*)? ?- ([^:]+): (.*)$", re.M)
_GRANT = re.compile(r"(?:^|(?<=[.\n] ))((?:Other |Nontoken |All |Each )*(creature|permanent|land|artifact|enchantment)s?"
                    r"(?: you control)?) (?:are|is) ([^.\"]*?) in addition to (?:their|its) other", re.I)
_TYPE = re.compile(r"\b(?:artifact|creature|enchantment|land|[A-Z][a-z]+)s?\b")
# text that names a type without touching permanents of that type already on the battlefield
_ELSEWHERE = re.compile(r"[Cc]reates? [^.]*?tokens?|noncreature(?:,)? (?:artifact|enchantment)s?|"
                        r"(?:artifact|creature|enchantment|land|[A-Z][a-z]+)(?: or \w+)? (?:card|spell)s?|"
                        r"[Tt]his (?:artifact|creature|enchantment|land)")


def card_texts(details: str) -> dict:
    """{card name: rules text} from the deck's card details."""
    out = {}
    for name, _, text in _CARD.findall(details or ""):
        out.setdefault(name.strip(), text)
    return out


def commander_lines(commanders: list, details: str) -> list[str]:
    """What the commander turns everything into, and the cards in this deck whose text that changes."""
    cards = card_texts(details)
    out = []
    for cmd in commanders or []:
        text = next((t for n, t in cards.items() if _key(n) == _key(cmd)), "")
        for who, kind, what in _GRANT.findall(text):
            types = [t for t in _TYPE.findall(what) if t.lower().rstrip("s") != kind.lower()]
            if not types:
                continue
            word = re.compile(r"\b(?:non)?(?:" + "|".join(re.escape(t.rstrip("s")) for t in types) + r")s?\b", re.I)
            hits = [n for n, t in cards.items() if _key(n) != _key(cmd) and word.search(_ELSEWHERE.sub(" ", t))]
            if not hits:
                continue
            own = "you control" in who.lower()
            out.append(f"WHAT THE COMMANDER CHANGES: with {cmd} out, {who[0].lower() + who[1:]} are also "
                       f"{' '.join(types)}" + ("" if own else ", opponents' included")
                       + f". So where these cards say {' or '.join(types)}, that means {kind}s too: "
                       + "; ".join(hits) + ". Judge them by what they do with the commander out.")
    return out


def _same_deck(a: dict, b: dict) -> bool:
    """Same commander and at least half the smaller list in common."""
    if {_key(c) for c in a.get("commander") or []} != {_key(c) for c in b.get("commander") or []}:
        return False
    x, y = ({_key(c.get("name")) for c in d.get("cards") or [] if isinstance(c, dict)} for d in (a, b))
    return bool(x and y) and len(x & y) >= min(len(x), len(y)) / 2


def _texts(conversation: list | None) -> list[str]:
    return [str(m.get("text") or "").strip() for m in (conversation or [])[:2] if isinstance(m, dict)]


def _said(conversation: list, deck: dict) -> list[str]:
    names = [c["name"] for c in deck.get("cards") or [] if isinstance(c, dict) and c.get("name")]
    have = {_key(n) for n in names}
    out = []
    for m in conversation:
        if not isinstance(m, dict):
            continue
        if m.get("role") == "user":
            for s in re.split(r"(?<=[.!?])\s+|\n", str(m.get("text") or "")):
                s = " ".join(s.split())
                if len(s.split()) >= 5 and "://" not in s and not s.startswith("Done deciding") \
                        and any(_mentions(s, n) for n in names):
                    out.append(f"\"{s[:240]}\"")
        for p in m.get("proposals") or []:
            if not isinstance(p, dict) or p.get("status") not in REFUSED:
                continue
            rc = p.get("reconsider") if isinstance(p.get("reconsider"), dict) else {}
            why = " ".join(str(p.get("note") or rc.get("note") or "").split())[:240]
            cut, add = p.get("cut") or "", p.get("add") or ""
            if not why or (cut and _key(cut) not in have) or (add and _key(add) in have):
                continue  # settled since: the card they defended is gone, or the one they refused is in
            what = f"cutting {cut} for {add}" if cut and add else f"adding {add}" if add else f"cutting {cut}"
            out.append(f"no to {what}: \"{why}\"")
    return out


def earlier_words(folder: Path, deck: dict, history: list | None = None, limit: int = 25) -> str:
    """The player's own words about this deck's cards from earlier chats, newest chat first."""
    cmdrs = [c for c in (deck or {}).get("commander") or [] if c]
    if not cmdrs or not Path(folder).is_dir():
        return ""
    now, chats = _texts(history), []
    needle = json.dumps(_key(cmdrs[0]), ensure_ascii=False)[1:-1]
    for p in Path(folder).glob("*.json"):
        try:
            raw = p.read_text(encoding="utf-8")
            chat = json.loads(raw) if needle in raw.lower() else None
        except (OSError, ValueError):
            continue
        if not isinstance(chat, dict) or not isinstance(chat.get("deck"), dict) or not _same_deck(chat["deck"], deck):
            continue
        conv = chat.get("conversation") if isinstance(chat.get("conversation"), list) else []
        then = _texts(conv)
        if now and then and then[:len(now)] == now[:len(then)]:
            continue  # this chat, already in front of the advisor
        chats.append((chat.get("updatedAt") or 0, conv))
    rows = []
    for _, conv in sorted(chats, key=lambda c: c[0], reverse=True):
        rows += [r for r in _said(conv, deck) if r not in rows]
    if not rows:
        return ""
    return ("# WHAT THEY'VE TOLD YOU ABOUT THIS DECK (their words, from earlier chats, newest chat first)\n"
            "They already explained these. Don't argue for the opposite unless the deck has changed in a way that "
            "matters, and then say what changed.\n" + "\n".join(f"- {r}" for r in rows[:limit]))
