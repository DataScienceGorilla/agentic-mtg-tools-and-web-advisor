"""
Sources for the Commander deckbuilding THEORY corpus (see theory_ingestion.py).

Each source is a YouTube channel; the ingester enumerates its uploads and pulls
the caption transcript for every video. Add or remove channels here, then re-run
theory_ingestion.py (it's incremental - only new videos get fetched).
"""

SOURCES = [
    {
        "name": "Rebel Lily",
        "author": "Rebel Lily",
        "channel_url": "https://www.youtube.com/@RebellLily/videos",
        # deckbuilding essays only: drop played games and a goldfishing session
        "exclude_title": ["Shocking Gameplay", "Commander Battle", "Battle Royale",
                          "Epic Commander Game", "Dragon STORM"],
    },
    {
        # The Magic Mirror Podcast is published on this channel too, so this one
        # source covers both The Trinket Mage's essays and the podcast.
        "name": "The Trinket Mage",
        "author": "The Trinket Mage",
        "channel_url": "https://www.youtube.com/@thetrinketmage/videos",
        "exclude_title": ["Commander Connect"],  # gameplay series
    },
    {
        "name": "3/3 Elk",
        "author": "3/3 Elk",
        "channel_url": "https://www.youtube.com/@33elk/videos",
        "exclude_title": ["Cube Draft", "Vintage Cube Run"],  # recorded draft matches
    },
    {
        "name": "Salubrious Snail",
        "author": "Salubrious Snail",
        "channel_url": "https://www.youtube.com/@salubrioussnail/videos",
    },
    {
        "name": "Commander Challenge",
        "author": "Commander Challenge",
        "channel_url": "https://www.youtube.com/@TheCommanderChallenge/videos",
    },
    {
        "name": "Wise Hoopoe",
        "author": "Wise Hoopoe",
        "channel_url": "https://www.youtube.com/@WiseHoopoeMTG/videos",
    },
    {
        # This channel hosts several shows (the podcast, Game Knights, Extra Turns,
        # Turn Talk...). We want ONLY the podcast, whose episodes are titled
        # "... | The Command Zone <number> | ...", so include-filter on that.
        "name": "The Command Zone",
        "author": "The Command Zone",
        "channel_url": "https://www.youtube.com/@commandcast/videos",
        # Older eps drop the "The", so match "Command Zone". A few Extra Turns games name
        # the show too; "| Extra Turns" drops those but keeps podcast eps that discuss it.
        "include_title": ["Command Zone"],
        "exclude_title": ["| Extra Turns"],
    },
    {
        # Builds commander decks professionally (deck techs, building guides, bracket
        # essays). The channel also carries his music - MTG parodies and original
        # tracks - and the odd box opening; those have no deckbuilding theory.
        "name": "DefCat",
        "author": "DefCat",
        "channel_url": "https://www.youtube.com/@DefCatMTG/videos",
        "exclude_title": ["Parody", "Box Opening", "OST", "It's Alive", "Shuffle Up and Play",
                          "Soundtrack", "Album", "Original EP", "Shrimpson", "Leviathan",
                          "Brain Crusade", "Subsistence", "Buried Up", "UberDanger", "Commission",
                          "Guitar", "Riff", "Song", "[Ache]", "Grim", "Hordville", "CHANNEL REVAMP",
                          "working w/ label", "DefCat - "],
    },
    {
        # Deckbuilding essays. Also the author of the "BDD" guide behind the plan targets.
        "name": "Based Deck Department",
        "author": "Based Deck Department",
        "channel_url": "https://www.youtube.com/@BasedDeckDept/videos",
    },
    {
        # Reviews of viewers' decks, cut from MaldHound's streams. The main channel
        # (@maldhound) is mostly raw streams and roasts, so it isn't ingested.
        "name": "MaldhoundVODs",
        "author": "MaldHound",
        "channel_url": "https://www.youtube.com/@VODHound/videos",
        "exclude_title": ["Slay the Spire", "Prerelease", "Translating League", "Reddit Simulator"],
    },
]
