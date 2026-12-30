"""
How often the commander comes down on time, what each ramp card is worth to that, and what a set of
proposed swaps does to it. Simulated opening turns with this deck's real lands, costs and colors; no
model calls.

Every version of the deck is played on the same shuffles, so a one-card change shows its own effect
and not luck. By turn T a player has seen 7 + T cards (nobody skips a draw in multiplayer), with one free
mulligan of a hand with fewer than 2 or more than 5 lands. Left out: card draw, Treasures, ritual mana.
"""
import functools
import random
import re

GAMES = 6000
_PIP = re.compile(r"\{([^}]+)\}")
WUBRG = set("WUBRG")


def _key(n) -> str:
    return str(n or "").split(" // ")[0].strip().lower()


def _cost(mana_cost: str) -> tuple[int, tuple]:
    """(total mana, colored pips as sets of the colors that pay each) of the front face; X is 0."""
    total, pips = 0, []
    for s in _PIP.findall((mana_cost or "").split(" // ")[0]):
        if s.isdigit():
            total += int(s)
        elif s != "X":
            total += 1
            colors = frozenset(WUBRG & set(s.split("/")))
            if colors and "P" not in s and not any(p.isdigit() for p in s.split("/")):
                pips.append(colors)
    return total, tuple(sorted(pips, key=len))


def compile_card(c: dict | None, identity: frozenset) -> tuple | None:
    """The card as the simulator sees it, or None when it neither is a land nor makes mana:
    ("land", colors, enters tapped, mana) or ("ramp", cost, pips, mana, colors, when, lands to hand);
    when: 0 = usable this turn, 1 = next turn."""
    if not c:
        return None
    sim = c.get("sim") or {}
    colors = frozenset(WUBRG & set(c.get("produced_mana") or [])) & identity
    if c.get("is_land"):
        return "land", (identity if sim.get("fetch") else colors), bool(sim.get("tapped")), int(sim.get("mana") or 1)
    cost, pips = _cost(c.get("mana_cost"))
    if sim.get("mana") and not sim.get("cond"):  # Mox Amber makes nothing before the commander
        return "ramp", cost, pips, int(sim["mana"]), colors, 1 if sim.get("dork") else 0, 0
    if sim.get("ramp_bf"):
        return "ramp", cost, pips, int(sim["ramp_bf"]), identity, 1 if sim.get("ramp_tapped") else 0, int(sim.get("ramp_hand") or 0)
    return None


def _pay(pool: list, cost: int, pips: tuple) -> list | None:
    """The pool after paying, or None. Pool = the colors each available mana can be; least flexible goes first."""
    if len(pool) < cost:
        return None
    left = sorted(pool, key=len)
    for want in pips:
        i = next((i for i, m in enumerate(left) if m & want), None)
        if i is None:
            return None
        left.pop(i)
    return left[cost - len(pips):]


def _game(hand: list, draws: list, cmd: tuple, last: int) -> int:
    """The first turn (1..last) the commander can be cast, or last + 1."""
    lands = [c for c in hand if c and c[0] == "land"]
    ramp = [c for c in hand if c and c[0] == "ramp"]
    table: list = []
    for turn in range(1, last + 1):
        c = draws[turn - 1]
        if c:
            (lands if c[0] == "land" else ramp).append(c)

        def play(land):
            """(commander castable, ramp mana made, ramp cast, permanents after) for this land drop"""
            pool, after, cast = list(table), list(table), []
            if land:
                mana = [land[1]] * land[3]
                after += mana
                pool += [] if land[2] else mana
            if _pay(pool, *cmd) is not None:
                return True, 0, cast, after
            grew = 0
            for r in sorted(ramp, key=lambda r: (r[1] - (r[3] if r[5] == 0 else 0), r[1])):
                left = _pay(pool, r[1], r[2])
                if left is None:
                    continue
                mana = [r[4]] * r[3]
                pool, grew = left + (mana if r[5] == 0 else []), grew + r[3]
                after += mana
                cast.append(r)
                if _pay(pool, *cmd) is not None:
                    return True, grew, cast, after
            return False, grew, cast, after

        have = frozenset().union(*table) if table else frozenset()
        # a tapped land is best played on a turn that doesn't need the mana, so it breaks ties
        best = max(((play(x), x) for x in (set(lands) or {None})),
                   key=lambda p: (p[0][0], p[0][1], len(p[1][1] - have) if p[1] else 0, bool(p[1] and p[1][2]),
                                  len(p[1][1]) if p[1] else 0))
        (done, _, cast, table), land = best
        if done:
            return turn
        if land:
            lands.remove(land)
        for r in cast:
            ramp.remove(r)
            lands += [("land", r[4], False, 1)] * r[6]
    return last + 1


@functools.lru_cache(maxsize=16)
def _shuffles(size: int, turns: int, games: int, seed: int = 11) -> tuple:
    rng = random.Random(seed)
    return tuple((tuple(rng.sample(range(size), 7)), tuple(rng.sample(range(size), 7 + turns))) for _ in range(games))


def _play(lib: list, shuffle: tuple, cmd: tuple, last: int) -> int:
    first, order = shuffle
    n = sum(1 for i in order[:7] if lib[i] and lib[i][0] == "land")
    if not 2 <= n <= 5:
        # the free mulligan: a fresh seven, then the same draws unless they were in it
        hand = [lib[i] for i in first]
        rest = [i for i in order if i not in first]
        return _game(hand, [lib[i] for i in rest[:last]] + [None] * last, cmd, last)
    return _game([lib[i] for i in order[:7]], [lib[i] for i in order[7:]], cmd, last)


class Deck:
    """One deck and commander, ready to compare versions of."""

    def __init__(self, deck: dict, commander: str, games: int = GAMES):
        cmdrs = {_key(n) for n in deck.get("commander") or []}
        cards = [c for c in deck.get("cards") or [] if isinstance(c, dict) and c.get("name")]
        cmd = next((c for c in cards if _key(c["name"]) == _key(commander)), None)
        self.identity = frozenset(WUBRG & {x for c in cards if _key(c["name"]) in cmdrs
                                           for x in c.get("color_identity") or []})
        self.cost = _cost((cmd or {}).get("mana_cost") or "")
        self.names, self.lib = [], []
        for c in cards:
            if _key(c["name"]) not in cmdrs:
                n = int(c.get("qty") or 1)
                self.names += [_key(c["name"])] * n
                self.lib += [compile_card(c, self.identity)] * n
        pad = max(0, 100 - len(cmdrs) - len(self.lib))
        self.names += [""] * pad
        self.lib += [None] * pad
        mv = self.cost[0]
        self.turns = [t for t in (mv - 2, mv - 1, mv) if t >= 2][:3]
        self.last = self.turns[-1] if self.turns else 0
        lands = [c for c in self.lib if c and c[0] == "land"]
        # colorless utility lands are fine; mostly colorless means the color data is missing
        known = not self.identity or sum(1 for c in lands if c[1]) >= len(lands) / 2
        self.ok = bool(cmd) and 3 <= mv <= 8 and len(lands) >= 20 and known
        if self.ok:
            self.shuffles = _shuffles(len(self.lib), self.last, games)
            self.base = [_play(self.lib, s, self.cost, self.last) for s in self.shuffles]

    def odds(self, results: list | None = None) -> dict:
        r = self.base if results is None else results
        return {t: sum(x <= t for x in r) / len(r) for t in self.turns}

    def swapped(self, changes: list) -> dict:
        """Odds after changes = [(slot index, compiled card or None)]; only games that see a changed slot are replayed."""
        lib = list(self.lib)
        for i, c in changes:
            lib[i] = c
        slots = {i for i, _ in changes}
        return self.odds([_play(lib, s, self.cost, self.last) if slots & {*s[0], *s[1]} else b
                          for s, b in zip(self.shuffles, self.base)])

    def slot(self, name: str, used=()) -> int | None:
        return next((i for i, n in enumerate(self.names) if n == _key(name) and i not in used), None)


@functools.lru_cache(maxsize=32)
def _deck_for(key: str, commander: str) -> Deck:
    import json
    return Deck(json.loads(key), commander)


def _load(deck: dict) -> list[tuple[str, Deck]]:
    import json
    keep = ("name", "qty", "mana_cost", "produced_mana", "sim", "is_land", "color_identity")
    slim = {"commander": deck.get("commander") or [],
            "cards": [{k: c.get(k) for k in keep} for c in deck.get("cards") or [] if isinstance(c, dict)]}
    key = json.dumps(slim, sort_keys=True)
    out = [(n, _deck_for(key, n)) for n in slim["commander"][:2]]
    return [(n, d) for n, d in out if d.ok]


_EARLY = re.compile(r"\bturn (?:one|two|three|four|five|six|[1-7])\b|\bt[1-7]\b|as soon as|\basap\b|\bearl(?:y|ier|iest)\b"
                    r"|\bquick|\bfast|on curve|on time|\bramp|too slow|\bget \w+ out\b", re.I)
_NOT_EARLY = re.compile(r"\b(?:not|never|no|without|late|later)\b|(?:do|does|did|wo|ca|is)n['\u2019]?t\b", re.I)


def wants_early(*said) -> bool:
    """True when the player says they want the commander or their mana early. Many decks don't, and the odds on
    their own read as a problem to fix: Bard, a late-game deck, was offered four ramp cards twice in a row."""
    return any(_EARLY.search(part) and not _NOT_EARLY.search(part)
               for text in said for part in re.split(r"[.!?;,\n]+", str(text or "")))


def _pct(odds: dict) -> str:
    return ", ".join(f"turn {t} {p:.0%}" for t, p in odds.items())


def deck_lines(deck: dict) -> list[str]:
    """The odds, and what each ramp card adds to them, as deck context."""
    out = []
    for name, d in _load(deck):
        worth = []
        for n in sorted({n for n, c in zip(d.names, d.lib) if c and c[0] == "ramp"}):
            after = d.swapped([(d.slot(n), None)])
            worth.append((n, {t: d.odds()[t] - after[t] for t in d.turns[:2]}))
        full = {_key(c["name"]): c["name"].split(" // ")[0] for c in deck["cards"] if c.get("name")}
        worth.sort(key=lambda w: -sum(w[1].values()))
        line = f"COMMANDER ON TIME (simulated with this deck's lands, costs and colors): {name} castable by {_pct(d.odds())}."
        if worth:
            a, *b = d.turns[:2]
            line += (f" Points each ramp card adds (turn {a}" + (f" / turn {b[0]}" if b else "") + "): "
                     + "; ".join(f"{full.get(n, n)} " + "/".join(f"{100 * max(0, v):.0f}" for v in w.values())
                                 for n, w in worth) + ".")
        out.append(line)
    return out


def swap_note(deck: dict, items: list) -> str:
    """What the proposed changes together do to the commander's odds, or "" when it barely moves."""
    notes = []
    for name, d in _load(deck):
        changes, used = [], set()
        for it in items:
            i = d.slot(it.get("cut") or "", used)
            if i is None:
                i = next((i for i, n in enumerate(d.names) if n == "" and i not in used), None)
            if i is None or not (it.get("cut") or it.get("add")):
                continue
            used.add(i)
            changes.append((i, compile_card(it.get("addCard"), d.identity) if it.get("add") else None))
        if not changes:
            continue
        before, after = d.odds(), d.swapped(changes)
        if max(abs(after[t] - before[t]) for t in d.turns) >= 0.015:
            notes.append(f"{name} on time goes from {_pct(before)} to {_pct(after)}")
    return "; ".join(notes)
