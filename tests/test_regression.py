"""
Weekly regression tests for the advisor - free (no Anthropic calls), stdlib unittest only.

Guards the things that have broken SILENTLY before: the advisor's searches returning an error
string instead of results (a ChromaDB version that can't read the on-disk corpus), and rules
knowledge dropping out of the system prompt. Run by ops/run_weekly_tests.ps1, or by hand:

    python -m unittest discover -s tests -v
"""
import asyncio
import json
import os
import re
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

# Throwaway account/state paths so importing the app never touches real player data
# (same setup as smoke_test.py; load_dotenv never overrides variables already set).
_tmp = Path(tempfile.mkdtemp())
os.environ.setdefault("ADVISOR_USERS", "regtest:regtest-pass")
os.environ.setdefault("ADVISOR_PASSWORD", "")
os.environ.setdefault("ADVISOR_SITE_CODE", "regtest-code")
os.environ.setdefault("ADVISOR_SESSION_SECRET", "regtest-secret")
os.environ["ADVISOR_AI_PASSWORD"] = "regtest-ai"
os.environ["ADVISOR_ACCOUNTS_FILE"] = str(_tmp / "accounts.json")
os.environ["ADVISOR_USER_PREFS_FILE"] = str(_tmp / "user_prefs.json")
os.environ["ADVISOR_USER_CHATS_DIR"] = str(_tmp / "user_chats")
os.environ["ADVISOR_USER_PROFILES_DIR"] = str(_tmp / "user_profiles")

from brewbot import paths  # noqa: E402
from brewbot.analysis import role_index  # noqa: E402
from brewbot.web import app as advisor_app  # noqa: E402
from brewbot import mtg_tools  # noqa: E402
from brewbot.rules import companions  # noqa: E402
from brewbot.rules import rulebreakers  # noqa: E402
from brewbot.rules import rules_hooks  # noqa: E402
from brewbot.ingest.theory_sources import SOURCES  # noqa: E402


# A fresh clone (or CI) has no search indexes: skip those tests. An index that exists but can't be
# read still fails, which is the silent breakage these tests are here to catch.
needs_rules = unittest.skipUnless(paths.RULES_DB.exists(), "rules index not built")
needs_theory = unittest.skipUnless(paths.THEORY_DB.exists(), "theory index not built")

if not paths.ROLE_INDEX.exists():  # building it downloads ~18,000 cards; no test needs real roles
    role_index._CACHE = {"_meta": {}, "cards": {}}


def run(coro):
    return asyncio.run(coro)


class ChromaVersion(unittest.TestCase):
    def test_installed_chromadb_matches_pin(self):
        """The server's chromadb must be the version the corpora were written with."""
        import chromadb
        pin = re.search(r"chromadb==([\d.]+)", (REPO / "requirements.txt").read_text())
        self.assertIsNotNone(pin, "requirements.txt should pin chromadb==<version>")
        self.assertEqual(chromadb.__version__, pin.group(1),
                         "installed chromadb differs from the pin - the corpora may be unreadable")


@needs_rules
class RulesSearch(unittest.TestCase):
    def test_rules_search_returns_rules(self):
        out = run(mtg_tools.mtg_rules_search("commander tax additional cost command zone", 3))
        self.assertNotIn("not available", out)
        self.assertNotIn("Error", out[:200])
        self.assertIn("903", out, "the Commander rules (903.x) should come back for a commander-tax query")

    def test_rules_corpus_size(self):
        col = run(mtg_tools.get_rules_collection_async())
        self.assertIsNotNone(col)
        self.assertGreater(col.count(), 2000)


@needs_theory
class TheorySearch(unittest.TestCase):
    def test_deckbuilding_search_returns_theory(self):
        out = run(advisor_app.deckbuilding_search("how many lands should a commander deck run", 3))
        self.assertTrue(out.startswith("**Deckbuilding theory for:**"), out[:300])

    def test_every_source_is_in_the_corpus(self):
        col = run(advisor_app.get_theory_collection_async())
        self.assertIsNotNone(col)
        for s in SOURCES:
            with self.subTest(source=s["name"]):
                got = col.get(where={"source": s["name"]}, limit=1)
                self.assertTrue(got["ids"], f"no chunks for {s['name']!r} - run python -m brewbot.ingest.theory_ingestion")


class SystemPrompt(unittest.TestCase):
    MUST_HAVE = [
        "# COLOR IDENTITY",
        "# BRACKET DISCIPLINE",
        "# RULES INTERACTIONS",
        "THE COMMAND ZONE",
        "never drawn, milled or tutored",  # tutors don't find the commander
        "DOUBLING only helps effects that stack",  # Cyberdrive Awakener + Panharmonicon
        "effects that set P/T apply before anthems, counters and pumps",  # layer 7b before 7c
        "# SYSTEMS & OVERLAP",  # coverage over slot quotas
        "COUNT COVERAGE, NOT SLOTS",
        "RANGE OF OUTCOMES",  # the player's card-inclusion questions (best / common / worst / EV)
        "RATTLESNAKE",
        "# JUSTIFYING RECOMMENDATIONS",  # cite the deck's own evidence, compare against competitors
        "WHY THIS CARD AND NOT THE OTHERS",
        "costs {2} more per earlier cast",  # commander tax
        "# COMPANIONS",
        "# RULEBREAKER COMMANDERS",
    ]

    def test_both_variants_carry_the_rules(self):
        for name in ("SYSTEM_PROMPT", "SYSTEM_PROMPT_V2"):
            prompt = " ".join(getattr(advisor_app, name).split())  # a phrase may wrap across lines
            for marker in self.MUST_HAVE:
                with self.subTest(prompt=name, marker=marker):
                    self.assertIn(marker, prompt)

    def test_v2_reuses_every_knowledge_section(self):
        from brewbot.advisor import prompt_v2
        for head in prompt_v2.KNOWLEDGE + prompt_v2.MECHANICS:
            with self.subTest(section=head):
                self.assertIn(head, advisor_app.SYSTEM_PROMPT_V2)

    def test_v3_is_the_default_and_carries_what_the_app_needs(self):
        p = " ".join(advisor_app.SYSTEM_PROMPT_V3.split())
        self.assertNotIn("{{", p)
        for marker in ("[[Sol Ring]]", "%%IDENTITY:XX%%", "propose_changes", "ask_player", "start_deck",
                       "BUILD MODE", "@deck", "(Recommander)", "`changed`", "NO two-card combos",
                       "never drawn, milled or tutored", "Doubling an effect that sets a value"):
            with self.subTest(marker=marker):
                self.assertIn(marker, p)
        self.assertLess(len(p.split()), 3000)  # short is the point: it replaced 12,850 words
        blocks = advisor_app._cached_system(variant="v3")
        self.assertTrue(blocks[0]["text"].startswith(advisor_app.SYSTEM_PROMPT_V3))

    def test_v3_details_keep_cards_and_combos(self):
        from brewbot.advisor import prompt_v3
        got = prompt_v3.trim_details(
            "MANA BASE: 38 land sources\nCONCRETE ROLES (x): Draw 9\nMULTI-ROLE CARDS (y): A\n[C] Sol Ring {1}\n"
            "## Spellbook power read\nCombos detected: 1\n\n(Weigh these signals against x:)\n- B1 stuff\n"
            "# RULES THAT GOVERN THIS DECK'S INTERACTIONS\nCR 613")
        for keep in ("38 land sources", "Sol Ring", "Combos detected: 1", "CR 613"):
            self.assertIn(keep, got)
        for gone in ("CONCRETE ROLES", "MULTI-ROLE", "B1 stuff"):
            self.assertNotIn(gone, got)

    def test_both_situation_blocks_build(self):
        from brewbot.advisor import prompt_v2, prompt_v3
        deck = {"commander": ["A"], "cards": [{"name": "A", "qty": 1}, {"name": "Forest", "qty": 104}]}
        tpl = {"targets": {"ramp": 10}, "have": {"ramp": 14}}
        self.assertIn("cutting down", prompt_v2.situation_block(deck, tpl))
        short = prompt_v3.situation_block(deck, tpl, "", [])
        self.assertIn("ramp 14 (typical 10)", short)
        self.assertNotIn("crowded", short)


class Refusals(unittest.TestCase):
    """A refused card comes back only when the deck changed since, once, or when the player names it."""

    @staticmethod
    def _deck(*names):
        return {"commander": ["Muldrotha"], "cards": [{"name": n, "qty": 1} for n in names]}

    def _hist(self, *props, note=""):
        h = [{"role": "user", "text": "hi"}, {"role": "assistant", "text": "a", "proposals": list(props)}]
        return h + [{"role": "user", "text": "ok", "note": note}]

    def _no(self, **kw):
        return {"status": "rejected", **kw}

    def test_blocked_until_the_deck_changes(self):
        from brewbot.advisor import refusals as R
        no = self._no(add="Bojuka Bog", note="no room")
        same = R.collect(self._hist(no), self._deck("Forest"))
        self.assertIn("no room", R.problem("", "Bojuka Bog", "", same))
        self.assertIn("hasn't changed", R.problem("", "Bojuka Bog", "Crop Rotation", same))  # a made-up change
        got = R.collect(self._hist(no, note="[Deck edits since your last reply: +Crop Rotation; -Duress]"),
                        self._deck("Forest", "Crop Rotation"))
        self.assertIsNone(R.problem("", "Bojuka Bog", "Crop Rotation", got))
        self.assertIsNone(R.problem("", "Bojuka Bog", "duress", got))
        self.assertIsNotNone(R.problem("", "Bojuka Bog", "", got))
        self.assertIsNotNone(R.problem("", "Bojuka Bog", "Sol Ring", got))
        self.assertIn("+Crop Rotation, -Duress", "\n".join(R.lines(got)))

    def test_second_no_is_final_unless_the_player_asks(self):
        from brewbot.advisor import refusals as R
        no = self._no(add="Bojuka Bog")
        h = self._hist(no, note="[Deck edits since your last reply: +Crop Rotation]")
        h += [{"role": "assistant", "proposals": [dict(no)]},
              {"role": "user", "note": "[Deck edits since your last reply: +Expedition Map]"}]
        got = R.collect(h, self._deck("Crop Rotation", "Expedition Map"))
        self.assertIn("twice", R.problem("", "Bojuka Bog", "Expedition Map", got))
        self.assertIsNone(R.problem("", "Bojuka Bog", "", got, "actually, how about bojuka bog?"))

    def test_a_refused_swap_blocks_that_swap(self):
        from brewbot.advisor import refusals as R
        deck = self._deck("Sigil of Sleep", "Opt")
        got = R.collect(self._hist(self._no(cut="Sigil of Sleep", add="Mox Amber")), deck)
        self.assertIsNotNone(R.problem("Sigil of Sleep", "Mox Amber", "", got))
        self.assertIsNone(R.problem("Opt", "Mox Amber", "", got))
        got = R.collect(self._hist(self._no(cut="Sigil of Sleep", add="Mox Amber"),
                                   self._no(cut="Sigil of Sleep", add="Ponder")), deck)
        self.assertIsNotNone(R.problem("Sigil of Sleep", "Preordain", "", got))

    def test_settled_refusals_drop_out(self):
        from brewbot.advisor import refusals as R
        h = self._hist(self._no(add="Opt"), self._no(cut="Duress"), {"status": "skipped", "add": "Ponder"})
        self.assertEqual(R.collect(h, self._deck("Opt")), [])

    def test_validator_refuses_it(self):
        from brewbot.advisor import refusals as R
        deck = self._deck("Forest", "Duress")
        got = R.collect(self._hist(self._no(cut="Duress")), deck)
        shown, refused = run(advisor_app._validate_proposals([{"cut": "Duress", "reason": "x"}], deck, "BGU", got))
        self.assertEqual(shown, [])
        self.assertIn("turned down cutting Duress", refused[0])


class DeckFacts(unittest.TestCase):
    """The Ygra misses: the commander's effect on other cards, and reasons given in earlier chats."""
    DETAILS = "\n".join([
        '[BG] Ygra, Eater of All {3}{B}{G} - Legendary Creature - Cat [6/6]: Ward. Other creatures are Food artifacts '
        'in addition to their other types and have "{2}: You gain 3 life."',
        "[C] Karn, the Great Creator {4} - Legendary Planeswalker: Activated abilities of artifacts your opponents "
        "control can't be activated.",
        "[G] Creeping Corrosion {2}{G}{G} - Sorcery: Destroy all artifacts.",
        "[B] Snuff Out {3}{B} - Instant: Destroy target nonblack creature.",
        "[G] Treasure Map {2} - Artifact: Create a Treasure artifact token. Search for an artifact card."])

    def test_commander_that_changes_types(self):
        from brewbot.advisor import deck_facts as F
        line = "\n".join(F.commander_lines(["Ygra, Eater of All"], self.DETAILS))
        self.assertIn("Karn, the Great Creator; Creeping Corrosion.", line)
        self.assertIn("opponents' included", line)
        self.assertNotIn("Snuff Out", line)
        self.assertNotIn("Treasure Map", line)
        self.assertEqual(F.commander_lines(["Karn, the Great Creator"], self.DETAILS), [])
        ash = ("[G] Ashaya, Soul of the Wild {3}{G}{G} - Legendary Creature [*/*]: Nontoken creatures you control are "
               "Forest lands in addition to their other types.\n[G] Quirion Ranger {G} - Creature [1/1]: Return a "
               "Forest you control to its owner's hand: Untap target creature.")
        line = "\n".join(F.commander_lines(["Ashaya, Soul of the Wild"], ash))
        self.assertIn("Quirion Ranger", line)
        self.assertNotIn("opponents", line)

    def test_words_from_earlier_chats(self):
        import json
        import tempfile
        from pathlib import Path
        from brewbot.advisor import deck_facts as F
        names = ["Ygra, Eater of All", "Karn, the Great Creator", "Forest", "Wild Growth"]
        deck = {"commander": names[:1], "cards": [{"name": n, "qty": 1} for n in names]}
        conv = [{"role": "user", "text": "first chat"},
                {"role": "assistant", "text": "a", "proposals": [
                    {"cut": names[1], "add": "Skullclamp", "status": "rejected", "note": "Karn shuts off their creatures"},
                    {"cut": "Gone Card", "add": "Opt", "status": "rejected", "note": "no thanks"},
                    {"cut": "Forest", "add": "Wild Growth", "status": "rejected", "note": "settled"}]},
                {"role": "user", "text": "I run wild growth because turn 3 matters. ok"}]
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "a.json").write_text(json.dumps({"deck": deck, "conversation": conv, "updatedAt": 1}), "utf-8")
            other = {"commander": ["Dina"], "cards": deck["cards"]}
            (Path(d) / "b.json").write_text(json.dumps({"deck": other, "conversation": conv}), "utf-8")
            (Path(d) / "c.json").write_text("not json Ygra", "utf-8")
            got = F.earlier_words(Path(d), deck, [{"role": "user", "text": "new chat"}])
            self.assertEqual(got.count("Karn shuts off their creatures"), 1)
            self.assertIn("I run wild growth because turn 3 matters.", got)
            self.assertNotIn("no thanks", got)
            self.assertNotIn("settled", got)
            self.assertEqual(F.earlier_words(Path(d), deck, conv[:1]), "")  # the chat they're in
            self.assertEqual(F.earlier_words(Path(d) / "none", deck, []), "")


from brewbot.analysis import deck_targets  # noqa: E402


class ManaFacts(unittest.TestCase):
    """Commander-on-time odds and what a swap does to them."""

    @staticmethod
    def _deck(ramp=8, lands=36, cost="{3}{G}{G}", color="G"):
        c = lambda n, q=1, **k: {"name": n, "qty": q, "sim": {}, "is_land": False, **k}
        return {"commander": ["Boss"], "cards": [
            c("Boss", mana_cost=cost, color_identity=["B", "G"]),
            c("Forest", lands, is_land=True, produced_mana=[color]),
            *(c(f"Elf {i}", mana_cost="{G}", produced_mana=["G"], sim={"mana": 1, "dork": True}) for i in range(ramp)),
            c("Wild Growth", mana_cost="{G}", produced_mana=["G"], sim={"mana": 1}),
            c("Filler", 98 - lands - ramp, mana_cost="{2}")]}

    def test_odds_move_the_right_way(self):
        from brewbot.analysis import mana_facts as M
        odds = lambda **k: M.Deck(self._deck(**k), "Boss", 2000).odds()
        few, many = odds(ramp=2), odds(ramp=14)
        self.assertLess(few[4], many[4])
        self.assertLess(few[3], few[5])
        self.assertEqual(odds(color="B", ramp=0)[5], 0)  # no green source for {G}{G}
        self.assertFalse(M.Deck(self._deck(color="C"), "Boss", 50).ok)  # no color data: say nothing
        no_ramp = M.Deck({"commander": ["Boss"], "cards": [c for c in self._deck(ramp=0)["cards"]
                                                          if c["name"] != "Wild Growth"]}, "Boss", 2000).odds()
        self.assertEqual((no_ramp[3], no_ramp[4]), (0, 0))  # five mana takes five lands
        # with no ramp it's a plain draw problem: 5+ lands in 12 cards, and the one mulligan only helps
        exact = deck_targets.p_at_least(36, 5, 12)
        self.assertTrue(exact - 0.04 < no_ramp[5] < exact + 0.12, (exact, no_ramp[5]))

    def test_ramp_profiles(self):
        p = lambda t, text: advisor_app._sim_profile({"type_line": t, "oracle_text": text})
        self.assertEqual(p("Enchantment \u2014 Aura", "Enchant land\nWhenever enchanted land is tapped for mana, its "
                           "controller adds an additional {G}."), {"mana": 1})
        self.assertTrue(p("Legendary Artifact", "{T}: Add one mana of any color among legendary creatures and "
                          "planeswalkers you control.")["cond"])
        self.assertTrue(p("Artifact \u2014 Equipment", 'Equipped creature has "{T}: Add one mana of any color."')["cond"])
        self.assertNotIn("cond", p("Artifact", "{T}: Add {C}{C}."))
        find = "earch your library for {} and put {} onto the battlefield, then shuffle."
        self.assertEqual(p("Instant", "As an additional cost to cast this spell, sacrifice a land.\nS"
                           + find.format("a land card", "that card")), {})
        self.assertEqual(p("Instant", "As an additional cost to cast this spell, sacrifice a land.\nS"
                           + find.format("up to two basic land cards", "them"))["ramp_bf"], 1)

    def test_swap_note(self):
        from brewbot.analysis import mana_facts as M
        deck = self._deck()
        self.assertIn("Wild Growth", M.deck_lines(deck)[0])
        cut = [{"cut": f"Elf {i}", "add": "Opt", "addCard": {"name": "Opt", "mana_cost": "{U}"}} for i in range(4)]
        self.assertIn("Boss on time goes from", M.swap_note(deck, cut))
        self.assertEqual(M.swap_note(deck, [{"cut": "Filler", "add": "Opt", "addCard": {"mana_cost": "{U}"}}]), "")
        self.assertEqual(M.deck_lines({"commander": [], "cards": deck["cards"]}), [])


class ShortPromptChat(unittest.TestCase):
    """/chat end to end with the model call faked: what v3 sends, and that a refusal reaches the validator."""

    def test_chat_sends_the_short_prompt_and_refusals(self):
        from fastapi.testclient import TestClient
        A, seen = advisor_app, {}

        async def fake_stream(sid, turn, *a, **kw):
            seen.update(kw, turn=turn)
            yield A._sse("done", {})

        async def fake_context(deck, short=False):
            seen["context_short"] = short
            return "# CURRENT DECK\nx", "1 Forest", "G"

        saved = {k: getattr(A, k) for k in ("agent_stream", "_deck_context", "_save_chat", "_maybe_learn", "_route_light")}

        async def no_light(*a):
            return False
        A.agent_stream, A._deck_context, A._route_light = fake_stream, fake_context, no_light
        A._save_chat = A._maybe_learn = lambda *a, **k: None
        A.app.dependency_overrides[A.require_ai] = lambda: None
        history = [{"role": "user", "text": "tune this"},
                   {"role": "assistant", "text": "Try a Bog.", "proposals": [
                       {"add": "Bojuka Bog", "status": "rejected", "note": "no room"}]},
                   {"role": "user", "text": "what else?", "note": "[Deck edits since your last reply: +Forest]"}]
        body = {"message": "what else?", "session_id": "regtest-v3", "history": history,
                "deck": {"commander": ["Omnath"], "cards": [{"name": "Omnath", "qty": 1}, {"name": "Forest", "qty": 99}]}}
        try:
            with_default = TestClient(A.app).post("/chat", json=body)
            self.assertEqual(with_default.status_code, 200)
            if A.PROMPT_DEFAULT == "v3":
                self.assertTrue(seen["short"] and seen["context_short"])
            TestClient(A.app).post("/chat", json={**body, "prompt_variant": "v3"})
            self.assertTrue(seen["system"][0]["text"].startswith(A.SYSTEM_PROMPT_V3))
            last = seen["turn"][-1]["content"]
            last = last if isinstance(last, str) else " ".join(b.get("text", "") for b in last)
            self.assertIn('adding Bojuka Bog ("no room")', last)
            self.assertEqual(seen["refused_before"][0]["add"], "Bojuka Bog")
            TestClient(A.app).post("/chat", json={**body, "prompt_variant": "v2"})
            self.assertFalse(seen["short"] or seen["context_short"])
            self.assertTrue(seen["system"][0]["text"].startswith(A.SYSTEM_PROMPT_V2))
        finally:
            A.app.dependency_overrides.pop(A.require_ai, None)
            for k, v in saved.items():
                setattr(A, k, v)


class Rulebreakers(unittest.TestCase):
    def test_is_rulebreaker(self):
        self.assertTrue(rulebreakers.is_rulebreaker("Grizzlegom, Hurloon Hero"))
        self.assertTrue(rulebreakers.is_rulebreaker("valko indorian"))
        self.assertFalse(rulebreakers.is_rulebreaker("Atraxa, Praetors' Voice"))
        self.assertFalse(rulebreakers.is_rulebreaker(""))


def _card(name, type_line, oracle="", mana_cost=""):
    return {"name": name, "type_line": type_line, "oracle_text": oracle, "mana_cost": mana_cost}


class Companions(unittest.TestCase):
    def test_lutri_is_banned_as_companion(self):
        r = companions.check("Lutri, the Spellchaser", [])
        self.assertFalse(r["ok"])
        self.assertIn("banned", r["note"])

    def test_yorion_needs_no_max_commander(self):
        r = companions.check("Yorion, Sky Nomad", [(_card("Atraxa", "Legendary Creature"), 1)], {"atraxa"})
        self.assertFalse(r["ok"])

    def test_not_a_companion(self):
        self.assertFalse(companions.check("Sol Ring", [])["ok"])


class RulesHooks(unittest.TestCase):
    """The deck context attaches the exact rules for tricky interactions (doubling, layer 7, copies,
    entering attacking) - patterns must keep matching real Oracle text, and the rule text must
    come out of the corpus."""
    DETAILS = "\n".join([
        "[C] Panharmonicon {4} - Artifact: If an artifact or creature entering causes a triggered ability of a permanent you control to trigger, that ability triggers an additional time.",
        "[U] Cyberdrive Awakener {5}{U} - Artifact Creature — Construct [4/4]: Flying When this creature enters, each noncreature artifact you control becomes a 4/4 artifact creature until end of turn.",
        "[W] Humility [GAME CHANGER] {2}{W}{W} - Enchantment: All creatures lose all abilities and have base power and toughness 1/1.",
        "[R] Twinflame {1}{R} - Sorcery: Choose any number of target creatures you control. For each of them, create a token that's a copy of that creature, except it has haste.",
        "[W] Adeline, Resplendent Cathar {1}{W}{W} - Legendary Creature — Human Knight [*/4]: Whenever you attack, for each opponent, create a 1/1 white Human creature token that's tapped and attacking that player.",
        "[C] Sol Ring {1} - Artifact: {T}: Add {C}{C}.",
    ])

    def test_patterns(self):
        found = {h["key"]: names for h, names in rules_hooks.matches(self.DETAILS)}
        self.assertEqual(found.get("doubling"), ["Panharmonicon"])
        self.assertEqual(found.get("set_pt"), ["Cyberdrive Awakener", "Humility"])
        self.assertEqual(found.get("copy"), ["Twinflame"])
        self.assertEqual(found.get("enters_attacking"), ["Adeline, Resplendent Cathar"])

    @needs_rules
    def test_deck_block_has_rule_text(self):
        col = asyncio.run(mtg_tools.get_rules_collection_async())
        block = rules_hooks.deck_block(self.DETAILS, col)
        for n in ("603.2d", "613.4b", "613.4c", "704.5j", "508.4"):
            self.assertRegex(block, rf"CR {re.escape(n)}: \S", f"rule {n} text missing from the deck block")

    def test_get_card_notes(self):
        notes = rules_hooks.tool_notes("**Cyberdrive Awakener** {5}{U}\n*Artifact Creature*\nWhen this creature "
                                       "enters, each noncreature artifact you control becomes a 4/4 artifact creature.")
        self.assertIn("idempotent", notes)
        self.assertEqual(rules_hooks.tool_notes("**Sol Ring** {1}\n{T}: Add {C}{C}."), "")


class DeckInsight(unittest.TestCase):
    """The computed analysis: jobs counted from card facts with speed / scope limits, odds, the block."""
    def test_counting(self):
        from brewbot.analysis import deck_insight as di
        F = lambda tag, scope="any", speed="instant", cost="free", rep=True: {  # noqa: E731
            "tag": tag, "scope": scope, "speed": speed, "cost": cost, "repeatable": rep}
        facts = {
            "krark-clan ironworks": {"facts": [F("sac_outlet", "artifact")], "needs": [
                {"tag": "fodder", "scope": "artifact", "count": 1}], "summary": "s"},
            "ashnod's altar": {"facts": [F("sac_outlet", "creature")], "needs": [], "summary": "s"},
            "evereth": {"facts": [F("sac_outlet", "any", speed="sorcery")], "needs": [], "summary": "s"},
            "ichor wellspring": {"facts": [F("fodder", "artifact", "trigger", "mana", False)], "needs": [],
                                 "summary": "s"},
            "gut": {"facts": [F("sac_outlet", "any", "trigger")], "needs": [], "summary": "s"},
            "giant growth": {"facts": [], "needs": [], "summary": "s"},
        }
        card = lambda n, t="Artifact": {"name": n, "type_line": t, "cmc": 2}  # noqa: E731
        deck = [card(n) for n in ("Krark-Clan Ironworks", "Ashnod's Altar", "Evereth", "Ichor Wellspring")] \
            + [card("Giant Growth", "Instant")]
        plan = {"role": {"role": "amplifier", "evidence": "e", "covers": []}, "engine": "loop", "traps": [],
                "plan": {"name": "P", "win": "w", "engine_turn": 4, "win_turn": 7},
                "jobs": [{"key": "instant_artifact_outlets", "description": "d", "target": 3, "also": [], "except": [],
                          "match": [{"tag": "sac_outlet", "scope": "artifact", "speeds": ["instant"],
                                     "repeatable_only": False, "free_only": True}]},
                         {"key": "artifact_fodder", "description": "d", "target": 10, "also": [], "except": [],
                          "match": [{"tag": "fodder", "scope": "artifact", "speeds": [], "repeatable_only": False,
                                     "free_only": False}]}],
                "lines": [{"key": "line_0", "name": "KCI loop", "needs": [
                    {"kind": "card", "name": "Krark-Clan Ironworks", "count": 1},
                    {"kind": "job", "name": "artifact_fodder", "count": 1}]}]}
        out = di.compute(plan, [card("Gut", "Legendary Creature")], deck, facts)
        # Ashnod's (creature-only) and Evereth (sorcery speed) don't count as instant artifact outlets
        self.assertEqual(out["members"]["instant_artifact_outlets"], ["krark-clan ironworks"])
        rows = {c["name"]: c for c in out["cards"]}
        self.assertEqual(rows["Giant Growth"]["jobs"], [])
        self.assertIn("KCI loop", rows["Krark-Clan Ironworks"]["lines"])
        self.assertLess(rows["Krark-Clan Ironworks"]["p_works"], 1.0)  # 1 artifact fodder in the list
        self.assertTrue(0 < out["lines"][0]["odds"] < 1)
        a = {"role": plan["role"], "engine": "loop", "traps": [], "plan": plan["plan"], "lines": out["lines"],
             "seen": out["seen"], "cmd_jobs": out["cmd_jobs"], "cards": out["cards"],
             "jobs": [{**j, "count": out["counts"][j["key"]], "members": out["members"][j["key"]]} for j in plan["jobs"]]}
        block = "\n".join(di.context_lines(a))
        self.assertIn("instant_artifact_outlets 1/3 THIN", block)
        unplaced, lightest = block.split("UNPLACED CARDS")[1].split("LIGHTEST CARDS")
        self.assertIn("Giant Growth", unplaced)  # no job in the plan is a question, never a cut lead
        self.assertNotIn("Giant Growth", lightest)


class JobCheckAndTopUp(unittest.TestCase):
    """The card sort places each nonland card in the jobs its text does (basics included) and only sorts
    cards no sort has seen; the fact top-up judges cached cards only for the tags added since, and keeps
    their other facts. Model calls stubbed."""
    F = staticmethod(lambda tag: {"tag": tag, "scope": "any", "speed": "trigger", "cost": "free", "repeatable": True})

    def setUp(self):
        from brewbot.analysis import deck_insight as di
        self.di, self._old = di, di._ask_sort
        F = self.F
        self.facts = {"puppet master": {"facts": [F("attack_payoff")]}, "ingris": {"facts": [F("attack_payoff")]},
                      "master of barbs": {"facts": []}, "heroic intervention": {"facts": []},
                      "animate dead": {"facts": []}, "reanimate": {"facts": []}}
        self.deck = [{"name": n, "type_line": "Creature", "oracle_text": "x"} for n in
                     ("Puppet Master", "Ingris", "Master of Barbs", "Heroic Intervention", "Animate Dead", "Reanimate")]
        self.deck.append({"name": "Forest", "type_line": "Basic Land — Forest", "oracle_text": ""})
        self.plan = {"plan": {"name": "P", "win": "w", "engine_turn": 4}, "engine": "e", "lines": [],
                     "jobs": [{"key": "attack_drain", "description": "damage on attack", "kind": "skill", "needed_by": 4,
                               "also": [], "except": [], "match": [{"tag": "attack_payoff", "scope": "any", "speeds": [],
                                                                    "repeatable_only": False, "free_only": False}]}]}
        self.prompts = []

    def tearDown(self):
        self.di._ask_sort = self._old

    def answer(self, cards, new_jobs=()):
        def ask(prompt):
            self.prompts.append(prompt)
            return {"cards": cards, "new_jobs": list(new_jobs)}, 0.01
        self.di._ask_sort = ask

    def test_sort_places_cards_and_adds_a_missed_job(self):
        di = self.di
        self.answer([{"name": "Puppet Master", "jobs": ["ramp"]}, {"name": "Ingris", "jobs": ["attack_drain", "bogus"]},
                     {"name": "Master of Barbs", "jobs": ["attack_drain"]},
                     {"name": "Heroic Intervention", "jobs": ["protection"]},
                     {"name": "Animate Dead", "jobs": ["recursion"]}, {"name": "Reanimate", "jobs": ["recursion"]}],
                    [{"key": "Recursion", "description": "brings cards back"}])
        out, cost = di.sort_cards(self.plan, [], self.deck, self.facts, log=lambda m: None)
        self.assertNotIn("Forest", self.prompts[0])  # lands are never sorted
        self.assertEqual(out["placed"]["ingris"], ["attack_drain"])  # unknown keys dropped
        self.assertIn("recursion", [j["key"] for j in out["jobs"]])
        a = di.compute(di.core_keys(out), [], self.deck, self.facts)
        m = a["members"]
        self.assertEqual(set(m["attack_drain"]), {"ingris", "master of barbs"})  # the filter's misfit is out
        self.assertEqual(m["ramp"], ["puppet master"])
        self.assertEqual(set(m["recursion"]), {"animate dead", "reanimate"})
        inter = next(j for j in a["jobs"] if j["key"] == "interaction")
        self.assertEqual(inter["parts"]["protection"], ["Heroic Intervention"])
        self.assertEqual(m["interaction"], ["heroic intervention"])

    def test_only_added_cards_are_sorted_and_skipped_ones_keep_their_guess(self):
        di = self.di
        plan = {**self.plan, "placed": {n: [] for n in ("ingris", "master of barbs", "heroic intervention",
                                                         "animate dead", "reanimate")}}
        self.answer([])  # the answer skips the one card it was asked about
        out, _ = di.sort_cards(plan, [], self.deck, self.facts, log=lambda m: None)
        self.assertIn("Puppet Master", self.prompts[0])
        self.assertNotIn("Ingris -", self.prompts[0])
        self.assertIn("attack_drain", out["placed"]["puppet master"])  # its tag-based guess
        again, cost = di.sort_cards(out, [], self.deck, self.facts, log=lambda m: None)
        self.assertEqual((len(self.prompts), cost), (1, 0.0))  # nothing left to sort: no call

    def test_top_up_adds_only_new_tags(self):
        from brewbot.analysis import card_facts as cf
        F = lambda tag: {"tag": tag, "scope": "any", "speed": "trigger", "cost": "free", "repeatable": True}  # noqa: E731
        old_cache, old_ask, old_save = cf._cache, cf._ask, cf._save
        cf._cache = {"kardur": {"facts": [F("stax")], "needs": [], "summary": "s", "v": 2},
                     "fresh": {"facts": [], "needs": [], "summary": "s", "v": cf.VERSION}}
        seen = []
        cf._ask = lambda prompt, model=cf.MODEL, schema=None: (seen.append(prompt), [{"name": "Kardur", "facts": [F("goad"), F("stax")]}])[1]
        cf._save = lambda: None
        try:
            cf._top_up([{"name": "Kardur", "type_line": "Creature"}, {"name": "Fresh", "type_line": "Creature"}], log=lambda m: None)
            got = cf._cache["kardur"]
        finally:
            cf._cache, cf._ask, cf._save = old_cache, old_ask, old_save
        self.assertEqual(len(seen), 1)
        self.assertNotIn("Fresh", seen[0])
        self.assertEqual(sorted(f["tag"] for f in got["facts"]), ["goad", "stax"])  # old stax kept, stray stax dropped
        self.assertEqual(got["v"], cf.VERSION)


class AdvisorSeesJobOverrides(unittest.TestCase):
    """The advisor's DECK ANALYSIS counts the player's job overrides, the way the deck panel does."""
    def test_overrides_reach_the_block(self):
        from brewbot.analysis import deck_insight as di
        row = lambda n, jobs: {"name": n, "jobs": jobs, "lines": [], "thin_jobs": [], "sole_jobs": [],  # noqa: E731
                               "surplus": False, "competes_with": [], "p_works": 1.0, "needs": [], "summary": "",
                               "facts": "", "mv": 2, "is_land": False, "needs_unclear": [], "cmdr_synergy": []}
        a = {"kind": "insight", "role": {"role": "engine", "evidence": "e", "covers": []}, "engine": "e",
             "traps": [], "plan": {"name": "P", "win": "w", "engine_turn": 4, "win_turn": 7},
             "jobs": [{"key": "ramp", "description": "d", "target": 9, "count": 1, "members": ["mind stone"]},
                      {"key": "fodder", "description": "d", "target": 6, "count": 2, "members": ["chromatic star", "mind stone"]}],
             "cards": [row("Mind Stone", ["fodder", "ramp"]), row("Chromatic Star", ["fodder"]), row("Sol Ring", [])],
             "lines": [], "seen": [11, 14], "cmd_jobs": [], "n_cards": 99, "drift": {"added": [], "removed": []}}
        deck = {"cards": [{"name": "Chromatic Star", "job": ["ramp", "fodder"]}, {"name": "Sol Ring", "role": "Ramp"},
                          {"name": "Mind Stone", "job": "__none"}, {"name": "Swamp", "job": ["ramp"]}]}
        b = advisor_app._with_overrides(deck, a)
        counts = {j["key"]: j["count"] for j in b["jobs"]}
        self.assertEqual(counts, {"ramp": 2, "fodder": 1})
        rows = {c["name"]: c["jobs"] for c in b["cards"]}
        self.assertEqual(rows, {"Mind Stone": [], "Chromatic Star": ["fodder", "ramp"], "Sol Ring": ["ramp"]})
        self.assertIn("ramp 2/9", "\n".join(di.context_lines(b)))
        self.assertEqual(a["jobs"][0]["count"], 1)  # the cached analysis is untouched


class DeckInsightFixes(unittest.TestCase):
    """The Dina-test fixes: no plan for near-empty lists, plan reuse while a list grows, colour identity in
    the plan prompt, needs that basics / creature cards meet, mistagged needs, broad 'plan lines',
    the cheap-fodder job, and commander synergies kept out of the cut leads. Stub facts, no network."""
    F = staticmethod(lambda tag, scope="any", speed="static", cost="free", rep=True: {
        "tag": tag, "scope": scope, "speed": speed, "cost": cost, "repeatable": rep})

    def setUp(self):
        from brewbot.analysis import deck_insight
        self.di = deck_insight
        self._dir, self._ask, self._get = deck_insight.DIR, deck_insight._ask, deck_insight.cf.get
        deck_insight.DIR = Path(tempfile.mkdtemp())

        def no_model(*a, **k):
            raise AssertionError("no model call expected")
        deck_insight._ask = no_model
        self._sort = deck_insight._ask_sort
        deck_insight._ask_sort = no_model  # a failed sort leaves the plan as is
        deck_insight.cf.get = lambda cards, log=None: {}

    def tearDown(self):
        self.di.DIR, self.di._ask, self.di.cf.get = self._dir, self._ask, self._get
        self.di._ask_sort = self._sort

    @staticmethod
    def card(name, type_line="Creature — Elf", cmc=2, oracle="", power=None, ci=("G",)):
        c = {"name": name, "type_line": type_line, "cmc": cmc, "oracle_text": oracle, "color_identity": list(ci)}
        if power is not None:
            c["power"], c["toughness"] = str(power), "1"
        return c

    def plan(self, **kw):
        p = {"role": {"role": "amplifier", "evidence": "e", "covers": []}, "engine": "e", "traps": [],
             "plan": {"name": "P", "win": "w", "engine_turn": 4, "win_turn": 7}, "jobs": [], "lines": []}
        p.update(kw)
        return p

    @staticmethod
    def job(key, tag, scope="any", target=4, also=()):
        return {"key": key, "description": "d", "target": target, "also": list(also), "except": [],
                "match": [{"tag": tag, "scope": scope, "speeds": [], "repeatable_only": False, "free_only": False}]}

    def test_small_list_skips_the_plan(self):
        cmdr = [self.card("Dina, Essence Brewer", "Legendary Creature — Elf", ci=("B", "G"))]
        deck = [self.card(f"Card {i}") for i in range(25)] + [self.card("Forest", "Basic Land — Forest")] * 10
        a = self.di.analyze(cmdr, deck, bracket=3, log=lambda m: None)
        self.assertTrue(a["skipped"])
        self.assertEqual(a["cost"], 0.0)
        block = "\n".join(self.di.context_lines(a))
        self.assertIn("not computed yet", block)
        self.assertNotIn("LIGHTEST", block)

    def test_reuse_while_growing(self):
        old = {f"c{i}" for i in range(30)}
        self.assertTrue(self.di._reuse_ok(old | {f"n{i}" for i in range(10)}, old, 70, 60)[0])  # 40 contain 30
        grown, why = self.di._reuse_ok(old | {f"n{i}" for i in range(20)}, old, 80, 60)
        self.assertFalse(grown, why)  # 50 nonbasic vs 30 analysed: > 1.5x, re-plan
        self.assertIn("grew", why)
        more = old | {f"n{i}" for i in range(10)}
        self.assertFalse(self.di._reuse_ok(more, old, 99, 70)[0])  # crossed from <80 to a full list
        self.assertTrue(self.di._reuse_ok(more, old, 99, None)[0])  # old plans without n_cards
        self.assertTrue(self.di._reuse_ok(old | {"x"}, old, 99, 70)[0])  # only basics added: same plan
        edited = (old - {"c0", "c1", "c2"}) | {"e1", "e2", "e3"}
        ok, why = self.di._reuse_ok(edited, old, 99, 99)
        self.assertTrue(ok)
        self.assertIn("similar", why)
        self.assertFalse(self.di._reuse_ok({f"z{i}" for i in range(30)}, old, 99, 99)[0])

    def test_find_plan_by_containment_and_identity_in_prompt(self):
        import json as _json
        cmdr = [self.card("Dina, Essence Brewer", "Legendary Creature — Elf", ci=("B", "G"))]
        deck = [self.card(f"Card {i}") for i in range(45)] + [self.card("Forest", "Basic Land — Forest")] * 10
        names = sorted({c["name"].lower() for c in deck[:30]})
        stored = {**self.plan(), "commanders": ["Dina, Essence Brewer"], "bracket": 3, "theme": "", "deck": names,
                  "n_cards": 30, "made": "then", "v": self.di.PLAN_VERSION}
        (self.di.DIR / "dina-essence-brewer-b3-old.json").write_text(_json.dumps(stored), encoding="utf-8")
        notes = []
        a = self.di.analyze(cmdr, deck, bracket=3, log=notes.append)  # 30 analysed, all still in the 45
        self.assertTrue(a["plan_reused"])
        self.assertIn("contained", a["plan_note"])
        # a fresh list for other commanders makes a plan, and the prompt carries the colour identity
        seen = {}

        def fake_ask(prompt):
            seen["prompt"] = prompt
            return self.plan(), 0.0, ""
        self.di._ask = fake_ask
        other = [self.card("Someone Else", "Legendary Creature — Elf", ci=("B", "G"))]
        a = self.di.analyze(other, deck, bracket=3, log=lambda m: None)
        self.assertIn("new plan", a["plan_note"])
        self.assertIn("COLOR IDENTITY: BG (black, green only)", seen["prompt"])
        self.assertIn("10 basic lands", seen["prompt"])  # copies of a basic count

    def test_needs_basics_creatures_and_mistags(self):
        F = self.F
        facts = {
            "utopia sprawl": {"facts": [F("ramp_land", "land")], "summary": "s",
                              "needs": [{"tag": "fixing", "scope": "land", "count": 1}]},
            "germination practicum": {"facts": [F("counters_payoff", "creature")], "summary": "s",
                                      "needs": [{"tag": "creature_tokens", "scope": "creature", "count": 2}]},
            "aetherflux reservoir": {"facts": [F("lifegain"), F("cast_payoff")], "summary": "s",
                                     "needs": [{"tag": "cast_payoff", "scope": "any", "count": 1}]},
        }
        deck = [self.card("Utopia Sprawl", "Enchantment — Aura", 1, "Enchant Forest\nWhenever enchanted Forest is "
                          "tapped for mana, its controller adds an additional one mana."),
                self.card("Germination Practicum", "Sorcery", 5),
                self.card("Aetherflux Reservoir", "Artifact", 4)] \
            + [self.card("Forest", "Basic Land — Forest", 0)] * 20 + [self.card("Swamp", "Basic Land — Swamp", 0)] * 15 \
            + [self.card(f"Bear {i}") for i in range(20)] + [self.card("Bear 1")]
        out = self.di.compute(self.plan(jobs=[self.job("ramp", "ramp_land")]), [self.card("C", "Legendary Enchantment")],
                              deck, facts)
        rows = {c["name"]: c for c in out["cards"]}
        self.assertIn("(20 in list)", rows["Utopia Sprawl"]["needs"][0])  # the 20 Forests, not the Swamps
        self.assertGreater(rows["Utopia Sprawl"]["p_works"], 0.8)
        self.assertIn("(21 in list)", rows["Germination Practicum"]["needs"][0])  # creature cards are bodies too
        self.assertGreater(rows["Germination Practicum"]["p_works"], 0.5)
        self.assertEqual(rows["Aetherflux Reservoir"]["needs_unclear"], ["cast_payoff"])
        self.assertEqual(rows["Aetherflux Reservoir"]["p_works"], 1.0)
        self.assertIn("need unclear", rows["Aetherflux Reservoir"]["needs"][0])
        self.assertEqual(len([c for c in out["cards"] if c["name"] == "Bear 1"]), 1)

    def test_plan_lines_fodder_job_and_commander_synergy(self):
        F = self.F
        facts = {
            "dina, essence brewer": {"facts": [F("sac_outlet", "creature", "instant", "mana"),
                                               F("counters_payoff", "creature", "instant", "mana")],
                                     "needs": [], "summary": "s"},
            "jarad": {"facts": [F("sac_outlet", "creature", "instant", "mana")], "needs": [], "summary": "s"},
            "terrasymbiosis": {"facts": [F("draw_engine", "creature", "trigger")], "summary": "draws X",
                               "needs": [{"tag": "counters_payoff", "scope": "creature", "count": 2}]},
            "odd payoff": {"facts": [F("drain")], "needs": [], "summary": "s"},
        }
        for i in range(6):
            facts[f"gainer {i}"] = {"facts": [F("lifegain")], "needs": [], "summary": "s"}
        deck = [self.card("Jarad", "Legendary Creature — Zombie", 4, power=2),
                self.card("Terrasymbiosis", "Enchantment", 3),
                self.card("Odd Payoff", "Enchantment", 6),
                self.card("Monoist Sentry", "Artifact Creature — Construct", 1, power=4)] \
            + [self.card(f"Gainer {i}", "Instant", 2) for i in range(6)] \
            + [self.card("Forest", "Basic Land — Forest", 0)] * 30
        plan = self.plan(
            jobs=[self.job("outlets", "sac_outlet", "creature"), self.job("lifegain_sources", "lifegain"),
                  self.job("card_flow", "draw_engine", target=2), self.job("drain", "drain", target=1)],
            lines=[{"key": "l1", "name": "Lifegain drain loop", "needs": [{"kind": "job", "name": "lifegain_sources",
                                                                          "count": 2}]},
                   {"key": "l2", "name": "Jarad fling", "needs": [{"kind": "card", "name": "Jarad", "count": 1}]}],
            commander_synergies=[{"card": "Odd Payoff", "why": "drains for each counter Dina places"}])
        cmdr = [self.card("Dina, Essence Brewer", "Legendary Creature — Elf", 3, power=2, ci=("B", "G"))]
        out = self.di.compute(plan, cmdr, deck, facts)
        kinds = {ln["name"]: ln["kind"] for ln in out["lines"]}
        self.assertEqual(kinds, {"Lifegain drain loop": "plan", "Jarad fling": "combo"})
        self.assertIn("cheap_fodder", out["members"])  # the deck sacrifices creatures and named no fodder job
        self.assertIn("monoist sentry", out["members"]["cheap_fodder"])
        rows = {c["name"]: c for c in out["cards"]}
        self.assertTrue(rows["Terrasymbiosis"]["cmdr_synergy"])  # its need is met by Dina's counters
        self.assertTrue(rows["Odd Payoff"]["cmdr_synergy"])  # named by the plan
        self.assertFalse(rows["Jarad"]["cmdr_synergy"])
        a = {"role": plan["role"], "engine": "e", "traps": [], "plan": plan["plan"], "lines": out["lines"],
             "seen": out["seen"], "cmd_jobs": out["cmd_jobs"], "cards": out["cards"],
             "jobs": [{**j, "count": out["counts"][j["key"]], "members": out["members"][j["key"]]}
                      for j in out["jobs"]]}
        block = "\n".join(self.di.context_lines(a))
        core, weak = block.split("LIGHTEST CARDS")
        self.assertIn("Terrasymbiosis", core)
        self.assertIn("COMMANDER SYNERGY", core)
        self.assertNotIn("Terrasymbiosis", weak)
        self.assertNotIn("Odd Payoff", weak)
        self.assertEqual(rows["Monoist Sentry"]["jobs"], ["cheap_fodder"])
        self.assertIn("Plan lines", block)
        win = [ln for ln in block.splitlines() if ln.startswith("Winning lines")][0]
        self.assertIn("Jarad fling", win)
        self.assertNotIn("Lifegain drain loop", win)


class BuilderMode(unittest.TestCase):
    """Builder mode is the default; the AI password unlocks the advisor per account, and going
    back to builder is free."""

    def test_switch(self):
        from starlette.testclient import TestClient
        c = TestClient(advisor_app.app, base_url="https://testserver")  # the session cookie is Secure
        r = c.post("/login", data={"username": "regtest", "password": "regtest-pass"}, follow_redirects=False)
        self.assertEqual(r.status_code, 303)
        advisor_app._login_fails.clear()
        self.assertTrue(c.get("/me").json()["builder"])
        self.assertIn('data-builder="1"', c.get("/").text)  # the page paints in the account's mode
        self.assertEqual(c.post("/chat", json={"message": "hi"}).status_code, 403)
        self.assertEqual(c.post("/me/profile/learn").status_code, 403)
        self.assertEqual(c.post("/me/builder", json={"on": False, "password": "nope"}).status_code, 403)
        self.assertTrue(c.get("/me").json()["builder"])
        self.assertFalse(c.post("/me/builder", json={"on": False, "password": "regtest-ai"}).json()["builder"])
        self.assertFalse(c.get("/me").json()["builder"])
        self.assertIn('data-builder="0"', c.get("/").text)
        self.assertNotEqual(c.post("/me/profile/learn").status_code, 403)
        self.assertTrue(c.post("/me/builder", json={"on": True}).json()["builder"])
        self.assertTrue(c.get("/me").json()["builder"])
        advisor_app._login_fails.clear()


class ChangePassword(unittest.TestCase):
    """Players change their own password; .env logins and wrong current passwords can't."""

    def setUp(self):
        from starlette.testclient import TestClient
        self.client = lambda: TestClient(advisor_app.app, base_url="https://testserver")
        advisor_app._login_fails.clear()
        advisor_app.accounts.create("PwTest", "old-pass")
        self.addCleanup(advisor_app._login_fails.clear)
        self.addCleanup(advisor_app.accounts.remove, "PwTest")

    def _login(self, user, password):
        c = self.client()
        r = c.post("/login", data={"username": user, "password": password}, follow_redirects=False)
        return c, r.headers["location"] == "/"

    def _change(self, c, current="old-pass", new="new-pass", confirm=None):
        return c.post("/me/password", json={"current": current, "new": new,
                                            "confirm": new if confirm is None else confirm})

    def test_change(self):
        c, ok = self._login("PwTest", "old-pass")
        self.assertTrue(ok)
        self.assertTrue(c.get("/me").json()["can_change_password"])
        self.assertEqual(self._change(c).status_code, 200)
        self.assertFalse(self._login("PwTest", "old-pass")[1])
        self.assertTrue(self._login("PwTest", "new-pass")[1])

    def test_rejected_changes_keep_the_old_password(self):
        c, _ = self._login("PwTest", "old-pass")
        self.assertEqual(self._change(c, new="short").status_code, 400)
        self.assertEqual(self._change(c, confirm="different").status_code, 400)
        self.assertEqual(self._change(c, current="wrong").status_code, 403)
        self.assertEqual(c.post("/me/password", content=b"junk").status_code, 400)
        self.assertTrue(self._login("PwTest", "old-pass")[1])

    def test_guessing_hits_the_login_brake(self):
        from unittest import mock
        c, _ = self._login("PwTest", "old-pass")
        with mock.patch.object(advisor_app, "LOGIN_MAX_FAILS", 1):
            self.assertEqual(self._change(c, current="wrong").status_code, 403)
            self.assertEqual(self._change(c).status_code, 429)  # even with the right one

    def test_who_can(self):
        self.assertEqual(self._change(self.client()).status_code, 401)
        c, _ = self._login("regtest", "regtest-pass")  # an .env login
        self.assertFalse(c.get("/me").json()["can_change_password"])
        self.assertEqual(self._change(c).status_code, 404)


class BackendFixesDina(unittest.TestCase):
    """Fixes from a long live session: the profile learner never slices
    the profile, the colour check is time-bounded, the advisor knows the Goldfish report."""

    def setUp(self):
        from types import SimpleNamespace as NS
        self.NS = NS
        self.logs = []
        self._log, self._aclient = advisor_app.log_activity, advisor_app.aclient
        advisor_app.log_activity = self.logs.append

    def tearDown(self):
        advisor_app.log_activity, advisor_app.aclient = self._log, self._aclient

    def _stub_learner(self, outputs):
        NS, calls = self.NS, []

        async def create(**kw):
            calls.append(kw)
            text = outputs[min(len(calls), len(outputs)) - 1]
            return NS(content=[NS(type="text", text=text)], stop_reason="end_turn",
                      usage=NS(input_tokens=100, output_tokens=50))
        advisor_app.aclient = NS(messages=NS(create=create))
        return calls

    HISTORY = [{"role": "user", "text": "I always run 38 lands."}, {"role": "assistant", "text": "Noted."},
               {"role": "user", "text": "Decided on those - accepted 5, rejected 5."},
               {"role": "assistant", "text": "Ok."}]

    def _seed(self, user, text):
        advisor_app._save_profile(user, {"text": text, "notes": [], "learn": True, "learned": {}})

    def test_overshoot_retries_compress_and_never_slices(self):
        user = "regtest-learn-a"
        self._seed(user, "## Likes\n- Old profile.")
        cap = advisor_app.PROFILE_MAX_CHARS
        good = "## Deckbuilding habits\n- Runs 38 lands. " + "x" * (cap - 200) + " end."
        calls = self._stub_learner(["y" * (cap + 700), good])
        self.assertTrue(run(advisor_app._learn_profile(user, "sid-aaaaaaaa", self.HISTORY, None)))
        self.assertEqual(len(calls), 2)
        self.assertIn("over the", calls[1]["messages"][-1]["content"])  # the compress request
        prof = advisor_app._load_profile(user)
        self.assertEqual(prof["text"], good)
        self.assertEqual(prof["learned"]["sid-aaaaaaaa"], len(self.HISTORY))

    def test_still_over_keeps_previous_text(self):
        user = "regtest-learn-b"
        old = "## Likes\n- Pet card: Sol Ring. Complete sentence."
        self._seed(user, old)
        calls = self._stub_learner(["z" * (advisor_app.PROFILE_MAX_CHARS + 50)])
        run(advisor_app._learn_profile(user, "sid-bbbbbbbb", self.HISTORY, None))
        self.assertEqual(len(calls), 2)
        prof = advisor_app._load_profile(user)
        self.assertEqual(prof["text"], old)  # whole, not cut
        self.assertEqual(prof["learned"]["sid-bbbbbbbb"], len(self.HISTORY))  # no re-bill every message
        self.assertTrue(any("KEPT previous text" in s for s in self.logs), self.logs)

    def test_existing_profile_passed_whole(self):
        user = "regtest-learn-c"
        long_old = "## Decks\n- " + "w" * (advisor_app.PROFILE_MAX_CHARS + 2000) + " TAIL"
        self._seed(user, long_old)
        calls = self._stub_learner(["## Decks\n- short."])
        run(advisor_app._learn_profile(user, "sid-cccccccc", self.HISTORY, None))
        self.assertIn(long_old, calls[0]["messages"][0]["content"])

    def test_auto_decision_messages_annotated(self):
        ex = advisor_app._learn_excerpt(self.HISTORY + [
            {"role": "user", "text": "Done deciding - accepted 2, maybe 1, rejected 0. Take my decisions and reasons "
                                     "into account and keep going."}], 0, None)
        self.assertNotIn("Decided on those", ex)
        self.assertNotIn("Done deciding", ex)
        self.assertEqual(ex.count("[auto:"), 2)
        self.assertIn("I always run 38 lands.", ex)
        self.assertIsNone(advisor_app._AUTO_DECISION_RE.match("Decided on those - accepted 5, rejected 5. But why?"))

    def test_color_check_is_time_bounded(self):
        orig = advisor_app._batch_resolve

        async def slow(names):
            await asyncio.sleep(3)
        advisor_app._batch_resolve = slow
        try:
            async def go():
                t = asyncio.get_running_loop().time()
                await advisor_app._resolve_for_check(["Zzz Unknown Card"], timeout=0.2)
                return asyncio.get_running_loop().time() - t
            self.assertLess(run(go()), 1.0)
            self.assertTrue(any("unchecked" in s for s in self.logs), self.logs)
        finally:
            advisor_app._batch_resolve = orig

    def test_color_check_unresolved_names_unchecked(self):
        orig = advisor_app._batch_resolve

        async def fake(names):
            advisor_app.CARD_IMG_CACHE["regtest bolt"] = {"name": "Regtest Bolt", "color_identity": ["R"]}
        advisor_app._batch_resolve = fake
        try:
            off = run(advisor_app._check_off_color("Try [[Regtest Bolt]] and [[Regtest Mystery]].", "G"))
            self.assertEqual([o["name"] for o in off], ["Regtest Bolt"])
        finally:
            advisor_app._batch_resolve = orig
            advisor_app.CARD_IMG_CACHE.pop("regtest bolt", None)

    def test_color_check_skips_scryfall_lockout(self):
        orig, called = advisor_app._batch_resolve, []

        async def fake(names):
            called.append(names)
        advisor_app._batch_resolve = fake
        try:
            async def go():
                mtg_tools._scryfall_blocked_until = asyncio.get_running_loop().time() + 50
                await advisor_app._resolve_for_check(["Regtest Locked"])
            run(go())
            self.assertEqual(called, [])
        finally:
            advisor_app._batch_resolve = orig
            mtg_tools._scryfall_blocked_until = 0.0

    def test_failed_collection_skips_fuzzy_storm(self):
        import httpx
        orig_client, orig_resolve, fuzzed = advisor_app.scryfall_client, advisor_app._resolve_card, []

        class Down:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

            async def post(self, *a, **kw):
                raise httpx.ConnectError("down")

        async def resolve(n):
            fuzzed.append(n)
        advisor_app.scryfall_client = lambda **kw: Down()
        advisor_app._resolve_card = resolve
        try:
            run(advisor_app._batch_resolve(["Regtest Down One", "Regtest Down Two"]))
            self.assertEqual(fuzzed, [])
            self.assertNotIn("regtest down one", advisor_app.CARD_IMG_CACHE)  # retried next time
        finally:
            advisor_app.scryfall_client, advisor_app._resolve_card = orig_client, orig_resolve

    def test_v2_prompt_knows_goldfish_report(self):
        p = advisor_app.SYSTEM_PROMPT_V2
        self.assertIn("# GOLDFISH REPORT", p)
        self.assertIn("NO kill turn", p)


class CardSorter(unittest.TestCase):
    def test_what_gets_sorted_and_how_the_answer_is_read(self):
        import json
        from brewbot.analysis import card_sorter as S
        deck = {"commander": ["Ygra, Eater of All"], "cards": [
            {"name": "Ygra, Eater of All"}, {"name": "Forest", "is_land": True}, {"name": "Ashnod's Altar"}, {"name": "Sol Ring"}]}
        self.assertEqual(S.sortable(deck), ["Ashnod's Altar", "Sol Ring"])
        self.assertEqual(S.sortable(deck, ["sol ring", "Not Here"]), ["Sol Ring"])
        names = S.sortable(deck)
        text = json.dumps({"cards": [
            {"n": 1, "main": "Enabler", "also": ["Ramp", "Enabler", "Combo", "Draw"], "why": " sacrifice \n outlet "},
            {"n": 2, "main": "Rocks", "also": [], "why": ""}, {"n": 9, "main": "Ramp", "also": [], "why": ""}]})
        self.assertEqual(S.read_answer(text, names),
                         {"Ashnod's Altar": {"in": ["Enabler", "Ramp", "Combo"], "why": "sacrifice outlet"}})
        self.assertEqual(S.read_answer('{"cards": [', names), {})

    def test_the_page_knows_every_group(self):
        from brewbot.analysis import card_sorter as S
        page = (REPO / "brewbot/web/pages/index.html").with_name("index.dev.html")
        page = page if page.exists() else page.with_name("index.html")
        listed = page.read_text("utf-8").split("const DECK_ROLES = [", 1)[1].split("]", 1)[0]
        for g in S.GROUPS:
            self.assertIn(f"'{g}'", listed)


class CutChoices(unittest.TestCase):
    """A swap offers several cuts, each checked by itself; the player's must-keep list always wins."""
    DECK = {"commander": ["Ygra, Eater of All"], "bracket": 3, "intake": {"keep": ["Carrion Feeder"]},
            "cards": [{"name": n, "qty": 1, "is_land": n == "Bojuka Bog"} for n in
                      ("Ygra, Eater of All", "Carrion Feeder", "Seedtime", "Cauldron Familiar", "Bojuka Bog")]}

    def check(self, cuts, refused=None, **extra):
        async def card(name):
            return {"name": name, "type_line": "Creature", "color_identity": ["B"], "legalities": {"commander": "legal"}}
        key = advisor_app._deck_to_text(self.DECK)
        real, advisor_app._resolve_full_card = advisor_app._resolve_full_card, card
        advisor_app._DECK_DETAILS_CACHE[key] = "**COMBOS IN THE DECK (1)**\n- Cauldron Familiar + X\n**NOT COMBOS** Seedtime"
        try:
            ch = {"add": "Blood Artist", "reason": "r", "cut_options": [{"cut": c, "loses": "l"} for c in cuts], **extra}
            return asyncio.run(advisor_app._validate_proposals([ch], self.DECK, "BG", refused))
        finally:
            advisor_app._resolve_full_card = real
            advisor_app._DECK_DETAILS_CACHE.pop(key, None)

    def test_each_cut_is_checked_and_warned_about(self):
        shown, _ = self.check(["Seedtime", "Cauldron Familiar", "Bojuka Bog"])
        self.assertNotIn("cut", shown[0])
        self.assertEqual([o.get("warn") for o in shown[0]["options"]],
                         [None, "part of a combo in this deck"])  # a land never goes out for a nonland
        shown, refused = self.check(["Bojuka Bog"])
        self.assertFalse(shown)
        self.assertIn("a land only goes out for another land", refused[0])
        shown, _ = self.check(["Carrion Feeder", "Ygra, Eater of All", "Seedtime"])
        self.assertEqual(shown[0]["cut"], "Seedtime")  # the only one left is a plain swap
        self.assertNotIn("options", shown[0])
        shown, refused = self.check(["Carrion Feeder"])
        self.assertFalse(shown)
        self.assertIn("MUST KEEP", refused[0])

    def test_no_to_the_cuts_is_not_no_to_the_add(self):
        from brewbot.advisor import refusals
        offered = [{"cut": "Seedtime"}, {"cut": "Bojuka Bog"}]
        turn = lambda status: {"role": "assistant", "proposals": [{"add": "Blood Artist", "options": offered, "status": status}]}
        self.assertEqual(refusals.collect([turn("nocut"), turn("nocut")], self.DECK), [])
        self.assertTrue(self.check(["Seedtime", "Bojuka Bog"], refusals.collect([turn("nocut")] * 2, self.DECK))[0])
        self.assertFalse(self.check(["Seedtime", "Bojuka Bog"], refusals.collect([turn("rejected")], self.DECK))[0])
        self.assertIn("haven't turned the add down", advisor_app._decisions_summary(turn("nocut")))
        self.assertRegex("Done deciding - accepted 1, rejected 0, keeping Seedtime for good. Take my decisions and reasons "
                         "into account and keep going.", advisor_app._AUTO_DECISION_RE)


class DeckRead(unittest.TestCase):
    def test_theme_the_commander_never_mentions(self):
        from brewbot.analysis import card_sorter
        cards = {"Bard": "Draw two cards instead.", **{f"Card {i}": "Whenever an opponent draws a card, draw a card." for i in range(6)}}
        text = card_sorter.cares_about(cards, ["Bard"])
        self.assertIn("opponents doing things", text)
        self.assertIn("(the commander never mentions this)", text)
        self.assertEqual(card_sorter.cares_about({"A": "Flying"}, []), "")

    def test_only_cards_in_the_deck_and_only_saved_words(self):
        from brewbot.analysis import card_sorter
        got = card_sorter.read_deck(json.dumps({"read": " Wins big. ", "shows": ["seedtime", "Nope"], "questions": [
            {"card": "Nope", "ask": "?"}, {"card": "Seedtime", "ask": "What is it for?"}]}), ["Seedtime"])
        self.assertEqual(got, {"text": "Wins big.", "shows": ["Seedtime"], "questions": [{"card": "Seedtime", "ask": "What is it for?"}]})
        self.assertIsNone(card_sorter.read_deck("not json", ["Seedtime"]))
        self.assertIn("Seedtime: a second turn", "\n".join(advisor_app._brief_lines({"cardNotes": {"Seedtime": "a second turn"}})))
        page = next(p for p in (paths.PAGES / "index.dev.html", paths.PAGES / "index.html") if p.exists()).read_text(encoding="utf-8")
        chat = page[page.index("function deckForChat("):page.index("function deckSnapshot(")]
        self.assertNotIn("read:", chat)  # an unconfirmed read must not reach the advisor


class SaysWhyFirst(unittest.TestCase):
    """Bard, live: "I put the four ramp swaps below" with no word on why ramp."""
    def test_only_when_nothing_was_written_yet(self):
        self.assertFalse(advisor_app._said_something([]))
        self.assertFalse(advisor_app._said_something(["%%IDENTITY:WU%%\n\nHere are four swaps."]))
        self.assertTrue(advisor_app._said_something(["Bard costs six and comes down on turn five a third of the time. " * 4]))

    def test_odds_use_the_first_free_cut(self):
        items = [{"add": "A", "cut": "X"}, {"add": "B", "options": [{"cut": "X"}, {"cut": "Y"}]},
                 {"add": "C", "options": [{"cut": "Y"}]}, {"add": "D"}]
        self.assertEqual([p.get("cut") for p in advisor_app._with_first_cuts(items)], ["X", "Y", "Y", None])
        self.assertNotIn("cut", items[1])  # what the player sees is unchanged


class SorceryIsNotInstantSpeed(unittest.TestCase):
    """The advisor kept Requisition Raid as "instant-speed-adjacent". It's a sorcery."""
    RAID = {"name": "Requisition Raid", "mana_cost": "{W}", "type_line": "Sorcery",
            "oracle_text": "Spree. + {1} - Destroy target artifact."}
    SAID = ("Fair point. Requisition Raid is cheap, instant-speed-adjacent flexibility for a control deck, and its "
            "counter mode is a real token payoff. I'll keep it in.")

    def test_flags_only_real_mistakes(self):
        f = advisor_app._wrong_speed
        self.assertEqual([n for n, _ in f(self.SAID, [self.RAID])], ["Requisition Raid"])
        self.assertEqual(f("Requisition Raid isn't instant speed, but it's cheap.", [self.RAID]), [])
        self.assertEqual(f("Requisition Raid is cheap. Counterspell gives you instant-speed answers.", [self.RAID]), [])
        for tl in ("Instant", "Artifact", "Instant // Sorcery"):
            self.assertEqual(f(self.SAID, [{**self.RAID, "type_line": tl}]), [], tl)

    def _run(self, answers):
        sent, left = [], list(answers)

        async def create(**kw):
            sent.append(list(kw["messages"]))
            body = json.dumps({"verdict": "withdraw", "answer": left.pop(0), "new_cut": "", "new_add": "", "new_reason": ""})
            return types.SimpleNamespace(usage=types.SimpleNamespace(input_tokens=1, output_tokens=1),
                                         content=[types.SimpleNamespace(type="text", text=body)])

        async def full(entries):
            return [(self.RAID, 1)]

        async def ctx(deck, short=False):
            return "DECK", "", None

        async def words(*a):
            return ""

        class Req:
            async def json(self):
                return {"deck": {"cards": [{"name": "Requisition Raid", "qty": 1}], "commander": []},
                        "proposal": {"cut": "Requisition Raid"}, "note": "I like all three modes"}
        client = types.SimpleNamespace(messages=types.SimpleNamespace(create=create))
        with mock.patch.multiple(advisor_app, aclient=client, _full_cards=full, _deck_context=ctx, _earlier_words=words,
                                 _session_user=lambda r: None, log_activity=lambda *a: None):
            out = asyncio.run(advisor_app.proposal_reconsider(Req(), None))
        return json.loads(out.body), sent

    def test_asks_again_and_shows_the_corrected_answer(self):
        out, sent = self._run([self.SAID, "Fair point. It's cheap and flexible."])
        self.assertEqual(len(sent), 2)
        self.assertIn("is a sorcery", sent[1][-1]["content"])
        self.assertEqual(out, {"verdict": "withdraw", "answer": "Fair point. It's cheap and flexible."})

    def test_said_twice_never_reaches_the_player(self):
        out, sent = self._run([self.SAID, self.SAID])
        self.assertEqual(len(sent), 2)
        self.assertNotIn("instant", out["answer"])

    def test_a_right_answer_costs_one_call(self):
        self.assertEqual(len(self._run(["Fair point. It's cheap."])[1]), 1)


class CommanderOddsOnlyWhenWanted(unittest.TestCase):
    """Bard, live: a deck that wins late got ramp swaps because the odds of an early commander were in its context."""
    def test_reads_the_players_words(self):
        from brewbot.analysis.mana_facts import wants_early
        for yes in ("Get Ygra out and loop foods.", "for job 1 I want 2 of them by turn 3",
                    "assemble niv mizzet and curiosity as soon as possible", "It feels too slow", "do I need more ramp?"):
            self.assertTrue(wants_early(yes), yes)
        for no in ("", None, "Bard wants to stretch the game late so my force multipliers can land producing immense card draw.",
                   "the deck doesn't need my commander on turn 4, 5, nor 6", "I don\u2019t need him early",
                   "https://archidekt.com/decks/26747661/bard_hates_when_you_play_the_game"):
            self.assertFalse(wants_early(no), no)


class RulesNotesOnBatches(unittest.TestCase):
    def test_batch_lookup_carries_the_enters_attacking_note(self):
        """The advisor sold Hero of Bladehold's tokens as Squall triggers after a batch lookup, which had no note."""
        from brewbot.rules import rules_hooks
        got = rules_hooks.tool_notes("[W] Hero of Bladehold {2}{W}{W} - Creature [3/4]: Whenever this creature attacks, "
                                     "create two 1/1 white Soldier creature tokens that are tapped and attacking.\n"
                                     "[W] Serra Angel {3}{W}{W} - Creature [4/4]: Flying, vigilance")
        self.assertIn("Hero of Bladehold: These were never DECLARED", got)
        self.assertNotIn("Serra Angel", got)
        app = (paths.ROOT / "brewbot" / "web" / "app.py").read_text(encoding="utf-8")
        self.assertIn('block.name == "scryfall_get_decklist_details" and args.get("decklist_text") != deck_text', app)


class SearchSpread(unittest.TestCase):
    def test_top_half_then_less_played(self):
        cards = [{"name": str(i), "edhrec_rank": i * 100} for i in range(1, 301)]
        got = [c["edhrec_rank"] for c in mtg_tools._spread(cards, 15)]
        self.assertEqual(got[:8], [100 * i for i in range(1, 9)])
        self.assertEqual((len(got), got == sorted(got), max(got) <= mtg_tools.SEARCH_DEEPEST), (15, True, True))
        self.assertGreater(got[-1], 10000)
        self.assertEqual(len(mtg_tools._spread(cards[:9], 15)), 9)
        new = cards[:10] + [{"name": "unranked"}] * 10
        self.assertEqual(len(mtg_tools._spread(new, 15)), 15)


if __name__ == "__main__":
    unittest.main(verbosity=2)

