# Architecture

## Overview

The web app, MCP server and Discord bot share the Scryfall, Spellbook and rules code. The web app adds the
advisor: a Claude tool-use loop in `brewbot/web/app.py`, streamed to a single-page front end in
`brewbot/web/pages/index.html`.

The browser holds the current chat and deck and sends both with every request. The server can restart
mid-conversation without losing anything, and the model always sees what the player sees. Signed-in
accounts also sync their chats to the server.

## One advisor turn

1. **Pick a model.** Conversations that involve a deck go to Sonnet. Small follow-ups and deck-free
   questions go to Haiku.
2. **Build the context.** The system prompt is followed by the player's profile, a condensed memory of
   older messages, and the current deck with its card text, combos and computed analysis.
3. **Run the tool loop.** Claude calls tools for up to 12 turns, then has to answer with what it has.
4. **Check the answer.** Cards outside the commander's color identity are caught in code. A second model
   call compares the reply with the deck evidence and returns small edits.
5. **Show proposals.** Suggested adds, cuts and swaps are validated on the server (real, legal, in
   identity, not a must-keep card), then shown as cards the player accepts or rejects. A swap can offer two
   or three cuts, each checked by itself, and the player picks one. A land is only offered as a cut for
   another land. "Never cut this" adds the card to the deck's must-keep list.

## Deck analysis

The default prompt doesn't use a computed plan: in blind tests it made suggestions worse, because the model
chased the plan's numbers. The deck editor asks the player for one sentence on how the deck wins instead,
and counts cards by their Scryfall tags.

`brewbot/analysis/card_sorter.py` picks those groups (`POST /deck/sort`). One Haiku call, about half a cent, gives
each nonland card the job it does in this deck, up to two others and a short reason. The page stores the result
with the card and only asks again for new cards. A group the player sets always wins; Scryfall's tags are the
fallback. It is for the deck view only: the template counts and the advisor don't use it.

When the deck has no gameplan yet, the same call also writes a short read of the deck: what the commander's text
asks for, the themes the other cards share (counted from their text in code) and up to three questions. The
player corrects or confirms it on the page. The advisor only sees what the player saves to the brief.

The older v1 and v2 prompts still use `brewbot/analysis/deck_insight.py`. One model call writes a plan: how
the deck wins and the jobs that takes. The rest is counting.

| Module | Job |
|---|---|
| `card_facts.py` | Structured facts read once from each card's text, then cached |
| `role_index.py` | Card roles from Scryfall's community tags |
| `card_power.py` | A grade for each card on its own, plus combo-completion and color-source checks |
| `deck_targets.py` | How many of each effect a deck wants |
| `deck_checks.py` | Checks that turn into facts for the model |

## Rules knowledge

- `brackets.py` holds the bracket rules and Game Changers list. It also corrects Scryfall's flags when
  they lag an announcement, so update it when the format changes.
- `rules_hooks.py` attaches the exact Comprehensive Rules text when a deck contains interactions that
  are easy to misread.
- `companions.py` and `rulebreakers.py` cover commanders and companions with their own deckbuilding rules.

## Search indexes

Two ChromaDB collections, both using the built-in MiniLM embedder:

- **Rules**, built from the official Comprehensive Rules by `rules_ingestion.py`.
- **Theory**, built from deckbuilding videos by `theory_ingestion.py`. `distill_theory.py` condenses it
  into the playbooks; the v1 and v2 prompts include `unified.md`.

ChromaDB is pinned because another version may not be able to read the files on disk.

## Prompt and cost

The default prompt is v3, one short file: `advisor/prompts/v3/advisor.md`. `brewbot/advisor/prompt_v3.py` adds
the bracket rules and trims the deck context to match (card text, combos and the player's brief, without
the computed deck analysis). Replies under v3 don't get the second read in `answer_review.py`. The longer v1
and v2 prompts remain: set `ADVISOR_PROMPT_DEFAULT=v2`, or pick a style in the page's settings.

`brewbot/advisor/deck_facts.py` adds two facts to the v3 context: which cards in the deck are affected when the
commander changes what other cards are, and what the player said about this deck's cards in earlier chats.

`brewbot/analysis/mana_facts.py` simulates how often the commander is castable on time and what each ramp card adds.
After `propose_changes`, the advisor is told what the swaps together do to those odds, if they move them.

`brewbot/advisor/refusals.py` works out from the transcript what the player has turned down and what has
changed in the deck since. `propose_changes` won't show a refused card again unless the deck changed.

`scryfall_search_cards` returns the most played matches first, then a spread of less played ones, with short rules
text. `brewbot/rules/rules_hooks.py` adds rules reminders to card lookups, one card or several at once.

Stable blocks come first and are cached. Later deck edits are sent as a diff
against a cached snapshot. `ADVISOR_COST_MODE` (`off`, `cache` or `full`) switches these savings for
comparison runs.
