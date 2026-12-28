"""
Sorts a deck's cards by the job each does in THIS deck, for the groups in the deck editor.

Scryfall's tags (role_index.py) say what a card does in general. They leave payoffs, enablers and
finishers untagged, and can't see that a mana altar is a sacrifice outlet here. One light-model call
reads the whole deck and gives each nonland card a main group, up to two others, and a short why. The
page keeps the result with the card and only asks again for cards added since.

For the player's deck view only. The template counts and the advisor don't use it.
"""
import json
import re

# the page's group names (DECK_ROLES in index.html), with the player's own definitions
GROUPS = {
    "Ramp": "makes mana or gets extra lands: mana creatures, mana rocks, land fetch, Treasure makers, rituals, cost reducers",
    "Draw": "its main output is more cards to use: drawing, looking at the top few cards and taking some, playing cards from "
            "the library or exile. Wins over Payoff when an 'if X happens' card mostly gives you cards",
    "Tutor": "searches the whole library for a nonland card you choose. Not land fetch, not 'look at the top X'",
    "Recursion": "brings cards back from the graveyard",
    "Target Interaction": "answers one or a few chosen things: removal, counterspells, making a player discard or sacrifice",
    "Mass Interaction": "wipes or resets many permanents at once, one-sided or not",
    "Protection": "keeps your own things safe or stops you losing: hexproof, indestructible, phasing, fogs. Not counterspells",
    "Stax": "keeps opponents from playing normally: taxes, locks, 'can't' effects",
    "Enabler": "makes the game plan work: sets up, feeds or repeatedly does what the deck is built around. Sacrifice "
               "outlets, token makers and fodder in a sacrifice deck; the creatures themselves in a deck whose plan is big creatures",
    "Payoff": "rewards you when an enabler does its thing: death, token, attack or landfall rewards, and anthems for a wide board",
    "Force Multiplier": "rare. Doubles or turbocharges the enablers themselves (Doubling Season, trigger doublers). Never anthems",
    "Threats": "a permanent whose job is to pressure opponents or draw their removal, when attacking isn't simply the plan",
    "Finisher": "expected to end the game when it resolves or connects: a true alternate win, or a big closing card",
    "Combo": "here mainly as a piece of a combo in this deck, and it would hardly make the list otherwise",
    "Misc Value": "helps in some less direct way and fits none of the others",
}
MAX_CARDS = 120

SYSTEM = ("You sort the cards of one Commander deck into groups, by the job each card does in THIS deck.\n\n"
          "The groups:\n" + "\n".join(f"- {k}: {v}." for k, v in GROUPS.items())
          + """

Read how the deck wins and what the commander does first, then ask of each card: why is it in this deck? That is its main group, even when the card does something else in other decks. A card that does a plain job here (mana, cards, removal) goes to that job; don't call it an Enabler just because the deck needs it. Judge by the card's printed text and what the commander changes about it, never by its name.

"also" is for other groups it clearly fills here, two at most, usually none. "why" says what it does here in at most 10 plain words, naming the card or plan it works with when that is the point. Where the player has assigned a job or explained a card, follow them.

Answer for every numbered card, using its number.""")

SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["cards"],
    "properties": {"cards": {"type": "array", "items": {
        "type": "object", "additionalProperties": False, "required": ["n", "why", "main", "also"],
        "properties": {"n": {"type": "integer"}, "why": {"type": "string"},
                       "main": {"type": "string", "enum": list(GROUPS)},
                       "also": {"type": "array", "items": {"type": "string", "enum": list(GROUPS)}}}}}}}


# When the player hasn't said how the deck wins, the same call also writes a read of the deck for them to
# correct. The page shows it to the player; the advisor only gets what they confirm (deck.intake.plan).
READ_SYSTEM = """

The player hasn't said how this deck wins, so first write your read of it, for them to correct.
"read": two or three plain sentences, 400 characters at most, said the way a player would. First, what the commander's own text asks for, exactly (which creatures, what size, when, what kind of damage), and which cards here give it that. Then the themes the rest of the deck shares: WHAT THE CARDS CARE ABOUT lists what they were chosen for, so include one the commander never mentions when many cards share it. End with how it wins. Don't mention counts, mana rocks or card groups.
"shows": three to six cards from the list that show that theme best.
"questions": up to three short questions, each about one card you can't explain in this deck. Ask only what it's for here, without describing or judging the card. Leave the list empty when nothing puzzles you."""

READ_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["read", "shows", "questions", "cards"],
    "properties": {"read": {"type": "string"}, "shows": {"type": "array", "items": {"type": "string"}},
                   "questions": {"type": "array", "items": {
                       "type": "object", "additionalProperties": False, "required": ["card", "ask"],
                       "properties": {"card": {"type": "string"}, "ask": {"type": "string"}}}},
                   "cards": SCHEMA["properties"]["cards"]}}


# What a card's text reacts to. Counted over the deck for the read, because the model otherwise reads the
# commander and stops there (Bard, King of Dale: tokens and draws every time, never the 15 cards that pay
# the player when opponents do things).
_CARES = {
    "opponents doing things (drawing, casting, searching, attacking, playing permanents)":
        r"(?:whenever|if|for each) (?:an opponent|one or more opponents|opponent)[^.]*?(?:draw|cast|search|attack|play|enters|activate|discard|lose|sacrific|gain)"
        r"|(?:permanent|creature|artifact|land)s? (?:an opponent|your opponents) controls? enters?",
    "creatures or permanents dying or being sacrificed": r"(?:whenever|when|if)[^.]*?(?:dies|die,|is put into a graveyard|sacrifice)|sacrifice (?:a|an|another|two|x) [^.:]*:",
    "creatures or tokens entering": r"whenever[^.]*?(?:creature|token|permanent)[^.]*?(?:enter|created)",
    "lands entering": r"landfall|whenever[^.]*?lands? [^.]*?enters?",
    "attacking or combat damage": r"whenever[^.]*?(?:attacks?|combat damage)",
    "you casting spells": r"whenever you cast|magecraft|prowess|storm",
    "you drawing or discarding": r"whenever you (?:draw|discard)|would draw a card",
    "life gained or lost": r"whenever (?:you|a player|an opponent) (?:gains?|loses?) life",
    "counters": r"[+-]1/[+-]1 counters? (?:on|are put|is put)|proliferate|poison|toxic|blight",
    "the graveyard": r"from (?:your|a) graveyard|mill|flashback|escape",
    "artifacts": r"(?:whenever|for each|sacrifice|tap an untapped)[^.]*?artifact|artifacts you control",
    "enchantments": r"(?:whenever|for each)[^.]*?enchantment|enchantments you control",
    "copying or retriggering": r"triggers an additional time|copy (?:that|target|it)|twice that many",
}


def cares_about(cards: dict, commanders: list, least: int = 5) -> str:
    """The things at least `least` cards react to, with the cards, as facts for the read. `cards` is {name: rules text}."""
    cmd = {str(c).lower() for c in commanders or []}
    rows = []
    for what, pattern in _CARES.items():
        rx = re.compile(pattern, re.I)
        hits = [n for n, t in cards.items() if n.lower() not in cmd and rx.search(re.sub(r"\([^)]*\)", "", t))]
        if len(hits) >= least:
            said = any(rx.search(t) for n, t in cards.items() if n.lower() in cmd)
            rows.append((len(hits), f"- {what}{'' if said else ' (the commander never mentions this)'}: {'; '.join(hits)}"))
    if not rows:
        return ""
    return "# WHAT THE CARDS CARE ABOUT (matched from their text, most cards first)\n" + "\n".join(
        r for _, r in sorted(rows, key=lambda x: -x[0]))


def sortable(deck: dict, names: list | None = None) -> list[str]:
    """The deck's cards that get a group (no lands, no commander), limited to `names` when given."""
    skip = {str(n).lower() for n in deck.get("commander") or []}
    want = {str(n).lower() for n in names} if names is not None else None
    out = [c["name"] for c in deck.get("cards") or []
           if isinstance(c, dict) and isinstance(c.get("name"), str) and not c.get("is_land")
           and c["name"].lower() not in skip and (want is None or c["name"].lower() in want)]
    return list(dict.fromkeys(out))[:MAX_CARDS]


def message(facts: str, names: list[str]) -> str:
    return facts + "\n\n# SORT THESE CARDS\n" + "\n".join(f"{i}. {n}" for i, n in enumerate(names, 1))


def read_answer(text: str, names: list[str]) -> dict:
    """{card: {"in": [main group, others...], "why": str}} for each card answered properly."""
    try:
        rows = json.loads(text).get("cards") or []
    except (json.JSONDecodeError, AttributeError):
        return {}
    out = {}
    for r in rows:
        n = r.get("n") if isinstance(r, dict) else None
        if not isinstance(n, int) or not 1 <= n <= len(names) or r.get("main") not in GROUPS:
            continue
        also = [g for g in dict.fromkeys(r.get("also") or []) if g in GROUPS and g != r["main"]][:2]
        out[names[n - 1]] = {"in": [r["main"], *also], "why": " ".join(str(r.get("why") or "").split())[:140]}
    return out


def read_deck(text: str, names: list[str]) -> dict | None:
    """{"text", "shows", "questions": [{card, ask}]} from a READ_SCHEMA answer, naming only cards in the list."""
    try:
        d = json.loads(text)
        known = {n.lower(): n for n in names}
        known.update({n.split(" // ")[0].lower(): n for n in names})
        said = " ".join(str(d.get("read") or "").split())
        if len(said) > 600:  # whole sentences only
            said = said[:said.rfind(".", 0, 600) + 1] or said[:600]
        asks = [{"card": known[str(q.get("card")).lower()], "ask": " ".join(str(q.get("ask") or "").split())[:200]}
                for q in d.get("questions") or [] if str(q.get("card")).lower() in known and q.get("ask")]
        shows = [known[str(n).lower()] for n in d.get("shows") or [] if str(n).lower() in known]
    except (json.JSONDecodeError, AttributeError):
        return None
    return {"text": said, "shows": list(dict.fromkeys(shows))[:6], "questions": asks[:3]} if said else None
