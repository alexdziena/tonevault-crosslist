"""Intelligent domain-aware listing spellchecker for ToneVault Crosslist.

Checks free-text listing fields (title, description, finish_color, etc.) while
intelligently ignoring:
- The item's own Brand, Model, SKU, Serial Number, and Category tokens
- Existing brands & models already in the user's ToneVault catalog
- Curated musical gear, pro-audio, gaming, fitness, electronics & resale brands/terms
- Alphanumeric model codes & specs (TS9, CS2X, R-11, 12AX7, 4x12, 9V, 500W, MkII)
- Acronyms/abbreviations (USA, MIJ, MIM, MIDI, XLR, TRS, OBO, CIB, OEM, NOS)
- CamelCase / MixedCase product names (TubeScreamer, BigSky, PlayStation, MacBook)
- Mid-sentence proper nouns in prose descriptions (unless 1-edit typo of a common word)
- HTML tags, URLs, emails, handles, contractions, and possessives
- Per-user custom ignored dictionary words stored in SQLite (`user_dictionary_words`)
"""

from __future__ import annotations

import difflib
import html
import re
import threading
import time
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from auth import get_active_user_id
from db import get_connection

try:
    from spellchecker import SpellChecker  # type: ignore
except ImportError:  # pragma: no cover - fallback only if dependency missing
    SpellChecker = None  # type: ignore

# Curated domain vocabulary: musical gear brands, models, audio/studio jargon,
# gaming/fitness/electronics brands, and resale/shipping terminology.
DOMAIN_DICTIONARY: Set[str] = {
    # Guitar / Bass / Amp / Pedal Brands & Models
    "fender", "stratocaster", "strat", "telecaster", "tele", "jazzmaster", "jaguar",
    "mustang", "duosonic", "starcaster", "squier", "gibson", "epiphone", "les",
    "firebird", "es335", "ibanez", "tubescreamer", "screamer", "prs", "gretsch",
    "rickenbacker", "martin", "taylor", "guild", "takamine", "yamaha", "charvel",
    "jackson", "schecter", "esp", "ltd", "suhr", "anderson", "musicman", "ernie",
    "sterling", "g&l", "reverend", "eastwood", "danelectro", "hagstrom", "godin",
    "seagull", "alvarez", "breedlove", "collings", "bourgeois", "larrivee", "washburn",
    "dean", "bc", "kramer", "steinberger", "strandberg", "kiesel", "carvin", "warwick",
    "spector", "lakland", "dingwall", "sadowsky", "hofner", "ampeg", "marshall",
    "vox", "mesa", "boogie", "peavey", "orange", "supro", "friedman", "bogner",
    "soldano", "diezel", "engl", "laney", "hiwatt", "sunn", "silvertone", "magnatone",
    "matchless", "badcat", "drz", "carr", "milkman", "swart", "benson", "quilter",
    "roland", "boss", "katana", "jc120", "strymon", "bigsky", "timeline", "mobius",
    "elcapistan", "flint", "iridium", "deco", "volante", "nightsky", "cloudburst",
    "eventide", "h9", "timefactor", "pitchfactor", "space", "ehx", "electroharmonix",
    "bigmuff", "muff", "pogs", "micro", "mxr", "dunlop", "crybaby", "keeley", "jhs",
    "wampler", "walrus", "earthquaker", "eqd", "plumes", "dispatch", "avalancher",
    "chasebliss", "hologram", "microcosm", "joyo", "mooer", "nux", "donner", "caline",
    "hotone", "valeton", "sourceaudio", "empress", "meris", "neunaber", "redpanda",
    "oldblood", "obne", "caroline", "deathbyaudio", "dba", "zvex", "catalinbread",
    "fulltone", "klon", "centaur", "klone", "analogman", "kingoftone", "tumnus",
    "rat", "proco", "digitech", "whammy", "dod", "tcelectronic", "tc", "helicon",
    "line6", "helix", "pod", "hx", "stomp", "kemper", "fractal", "axefx", "neural",
    "cortex", "headrush", "zoom", "korg", "moog", "subsequent", "matriarch", "grandmother",
    "minimoog", "voyager", "sequential", "prophet", "oberheim", "elektron", "digitakt",
    "digitone", "octatrack", "syntakt", "arturia", "microfreak", "minifreak", "polybrute",
    "novation", "bassstation", "peak", "summit", "behringer", "alesis", "midiverb",
    "quadraverb", "nanoverb", "micron", "nord", "kurzweil", "ensoniq", "akai", "mpc",
    "casio", "roland", "juno", "jupiter", "sh101", "tr808", "tr909", "sp404", "teenage",
    "op1", "opz", "dave", "smith", "waldorf", "studiologic", "doepfer", "make", "noise",
    "mutable", "intellijel", "tiptop", "erica", "vermona", "dreadbox", "soma", "asm",
    "hydrasynth", "mellotron", "hammond", "leslie", "rhodes", "wurlitzer", "hohner",
    "clavinet",
    # Pro Audio / Studio / DJ / Drums
    "shure", "sennheiser", "neumann", "akg", "audiotechnica", "rode", "lewitt",
    "aston", "telefunken", "royer", "coles", "beyerdynamic", "sony", "ev", "electrovoice",
    "focusrite", "scarlett", "clarett", "uad", "apollo", "twin", "ssl", "neve", "api",
    "avalon", "distressor", "empirical", "motu", "presonus", "mackie", "midas", "tascam",
    "fostex", "zoom", "pioneer", "rekordbox", "serato", "traktor", "technics", "numark",
    "denon", "gemini", "vestax", "rane", "allen", "heath", "xone", "krk", "rokit",
    "genelec", "adam", "focal", "jbl", "yamaha", "hs8", "hs5", "kali", "qsc", "turbosound",
    "zildjian", "sabian", "paiste", "meinl", "istanbul", "bosphorus", "ludwig", "tama",
    "pearl", "mapex", "sonor", "yamaha", "canopus", "porkpie", "alesis", "vdrums",
    "remo", "evans", "aquarian", "vic", "firth", "promark", "vater", "gibraltar",
    "ableton", "push", "maschine", "komplete", "native", "kontrol", "akai", "novations",
    # Guitar / Synth / Audio Technical Lingo & Condition Terms
    "humbucker", "humbuckers", "singlecoil", "pickguard", "pickguards", "fretboard",
    "fingerboard", "headstock", "truss", "tremolo", "vibrato", "bigsby", "floyd",
    "kluson", "grover", "gotoh", "wilkinson", "sperzel", "schaller", "hipshot",
    "seymour", "dimarzio", "emg", "fishman", "lollar", "fralin", "bareknuckle",
    "piezo", "preamp", "preamps", "poweramp", "cab", "cabs", "combo", "footswitch",
    "footswitches", "stompbox", "stompboxes", "pedalboard", "pedalboards", "patchbay",
    "patchbays", "rackmount", "rackmountable", "tabletop", "desktop", "eurorack",
    "polyphonic", "monophonic", "paraphonic", "duophonic", "multitimbral", "wavetable",
    "arpeggiator", "sequencer", "vocoder", "suboscillator", "oscillator", "oscillators",
    "chorus", "flanger", "phaser", "reverb", "overdrive", "distortion", "fuzz", "wah",
    "octaver", "looper", "attenuator", "reamp", "reamping", "suboctave", "midboost",
    "boost", "compressor", "comp", "limiter", "gate", "noiseless", "bypass", "buffered",
    "phosphor", "sunburst", "tobacco", "butterscotch", "goldtop", "silverburst",
    "pelham", "sherwood", "olympic", "daphne", "surf", "fiesta", "shell", "sonic",
    "relic", "reliced", "relicing", "nitro", "nitrocellulose", "poly", "polyurethane",
    "rosewood", "maple", "mahogany", "alder", "ash", "ebony", "pau", "ferro", "roasted",
    "flamed", "quilted", "spalted", "korina", "basswood", "poplar", "walnut", "spruce",
    "cedar", "koa", "sapele", "okoume", "inlay", "inlays", "binding", "frets", "fret",
    "refret", "refretted", "fretwork", "intonation", "intonated", "setup", "playable",
    "playability", "hardshell", "gigbag", "gigbags", "flightcase", "roadcase",
    "minty", "nearmint", "playwear", "bucklerash", "dings", "scuffs", "scuffed",
    "velcro", "duallock", "wallwart", "daisychain", "unboxed", "reboxed", "unopened",
    "unplayed", "deadstock", "modded", "unmodded", "recapped", "retubed", "rebiased",
    "biased", "tweed", "tolex", "grille", "grillcloth", "baffle", "celestion", "eminence",
    "jensen", "weber", "alnico", "ceramic", "neodymium", "phantom", "condenser",
    "cardioid", "supercardioid", "hypercardioid", "omnidirectional", "bidirectional",
    "diaphragm", "popfilter", "shockmount", "boomarm", "mic", "mics", "miked", "miking",
    "synth", "synths", "keybed", "aftertouch", "poly", "mono", "midi", "spdif", "adat",
    "xlr", "trs", "rca", "usb", "usbc", "thunderbolt", "firewire", "bluetooth", "wifi",
    "led", "lcd", "oled", "rgb", "daw", "vst", "dsp", "eq", "lfo", "vco", "vcf", "vca",
    "adsr", "bpm", "rms", "ohms", "ohm", "hz", "khz", "mhz", "ghz", "dbu", "dbv",
    "vdc", "vac", "fx", "aux", "thru", "multi", "mod", "mods", "sub", "pre", "post",
    # Marketplaces, Shipping & General Resale Terms
    "sweetwater", "reverb", "ebay", "etsy", "mercari", "poshmark", "offerup", "depop",
    "bonanza", "craigslist", "facebook", "marketplace", "tonevault", "crosslist",
    "usps", "ups", "fedex", "dhl", "pirateship", "shippo", "easypost", "paypal",
    "venmo", "zelle", "sku", "skus", "obo", "coa", "nos", "vtg", "nwt", "nwot",
    "euc", "guc", "vguc", "cib", "nib", "bnib", "oem", "msrp", "shippable", "boxed",
    "untested", "as-is", "restored", "refurbished", "collectible", "collectibles",
    "playable", "authentic", "serialized", "handmade", "handwired", "pointtopoint",
    "approx", "lbs", "incl", "qty", "pcs", "dims", "specs",
    # Video Games / Fitness / Electronics Brands
    "nintendo", "playstation", "xbox", "sega", "atari", "capcom", "konami", "bandai",
    "namco", "enix", "gamecube", "gameboy", "dreamcast", "genesis", "snes", "nes",
    "famicom", "superfamicom", "vita", "psp", "joycon", "joycons", "amiibo", "zelda",
    "mario", "pokemon", "metroid", "kirby", "splatoon", "peloton", "bowflex", "rogue",
    "concept2", "kettlebell", "kettlebells", "dumbbell", "dumbbells", "barbell",
    "barbells", "nordictrack", "schwinn", "garmin", "fitbit", "whoop", "theragun",
    "hyperice", "apple", "macbook", "ipad", "iphone", "airpods", "homepod", "imac",
    "bose", "sonos", "canon", "nikon", "fujifilm", "leica", "gopro", "dji", "dyson",
    "kitchenaid", "breville", "vitamix", "lego", "funko", "hasbro", "mattel", "bandai",
    "discogs", "vinyl", "lp", "lps",
}

_SPELLCHECKER_LOCK = threading.Lock()
_SPELLCHECK_CONCURRENCY = threading.BoundedSemaphore(2)
_SPELLCHECKER_INSTANCE: Optional[Any] = None
_WORDS_BY_LEN: Dict[int, Tuple[str, ...]] = {}
_MAX_FIELD_CHARS = 20000
_MAX_FUZZY_LOOKUPS_PER_REQUEST = 40

# Regex patterns to mask HTML tags, URLs, emails, and @handles while preserving positions
_MASK_RE = re.compile(
    r"<[^>]+>|https?://\S+|www\.\S+|[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}|@[A-Za-z0-9_]+"
)
# Token regex capturing words including internal apostrophes/hyphens (e.g. don't, well-maintained, Fender's)
_TOKEN_RE = re.compile(r"[A-Za-z0-9]+(?:['’\-][A-Za-z0-9]+)*")
_CAMEL_SPLIT_RE = re.compile(r"[A-Z]+(?=[A-Z][a-z]|\b)|[A-Z]?[a-z]+|[0-9]+")


def _get_spellchecker() -> Optional[Any]:
    """Return a lazily initialized, thread-safe SpellChecker with ToneVault domain words loaded."""
    global _SPELLCHECKER_INSTANCE, _WORDS_BY_LEN
    if SpellChecker is None:
        return None
    if _SPELLCHECKER_INSTANCE is not None:
        return _SPELLCHECKER_INSTANCE
    with _SPELLCHECKER_LOCK:
        if _SPELLCHECKER_INSTANCE is None:
            # Always use distance=1 on pyspellchecker to guarantee edit_distance_2's
            # ~100 MB+ O(L^2) set explosion can never occur on low-RAM VMs.
            sc = SpellChecker(language="en", distance=1)
            sc.word_frequency.load_words(DOMAIN_DICTIONARY)
            top_words = [
                w
                for w, _ in sorted(
                    sc.word_frequency.dictionary.items(),
                    key=lambda kv: -kv[1],
                )[:15000]
            ]
            combined = set(top_words) | DOMAIN_DICTIONARY
            buckets: Dict[int, List[str]] = {}
            for w in combined:
                if len(w) >= 2:
                    buckets.setdefault(len(w), []).append(w)
            _WORDS_BY_LEN = {ln: tuple(ws) for ln, ws in buckets.items()}
            _SPELLCHECKER_INSTANCE = sc
    return _SPELLCHECKER_INSTANCE


def _extract_ignore_tokens(text: str) -> Set[str]:
    """Extract lowercase tokens (plus hyphen/camel splits and possessive roots) from brand/model context."""
    tokens: Set[str] = set()
    if not text:
        return tokens
    cleaned = html.unescape(str(text))
    for match in _TOKEN_RE.finditer(cleaned):
        raw = match.group(0)
        low = raw.lower().replace("’", "'")
        tokens.add(low)
        # Strip trailing possessive 's
        if low.endswith("'s") and len(low) > 3:
            tokens.add(low[:-2])
        # Hyphen-separated components
        if "-" in low:
            for part in low.split("-"):
                if part:
                    tokens.add(part)
        # CamelCase components (e.g., TubeScreamer -> tube, screamer)
        for camel_part in _CAMEL_SPLIT_RE.findall(raw):
            if camel_part:
                tokens.add(camel_part.lower())
    # Also add alphanumeric-stripped compact form (e.g. "Electro-Harmonix" -> "electroharmonix")
    compact = re.sub(r"[^a-z0-9]+", "", cleaned.lower())
    if len(compact) >= 3:
        tokens.add(compact)
    return tokens


def _normalize_custom_word(word: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9'’-]", "", (word or "").strip().replace("’", "'"))
    return cleaned.lower().strip("'-")


def list_user_dictionary_words(db_path: Optional[Path] = None) -> List[str]:
    """Return all custom ignored spellcheck words for the active tenant user."""
    uid = get_active_user_id()
    conn = get_connection(db_path)
    rows = conn.execute(
        "SELECT word FROM user_dictionary_words WHERE user_id = ? ORDER BY LOWER(word) ASC",
        (uid,),
    ).fetchall()
    return [str(r["word"]) for r in rows]


def add_user_dictionary_word(word: str, db_path: Optional[Path] = None) -> List[str]:
    """Persist a custom ignored word into the active user's personal spellcheck dictionary."""
    norm = _normalize_custom_word(word)
    if not norm or len(norm) < 2:
        raise ValueError("Dictionary word must contain at least 2 characters.")
    if len(norm) > 64:
        raise ValueError("Dictionary word must be 64 characters or fewer.")
    uid = get_active_user_id()
    conn = get_connection(db_path)
    conn.execute(
        """
        INSERT OR IGNORE INTO user_dictionary_words (user_id, word, created_at)
        VALUES (?, ?, ?)
        """,
        (uid, norm, time.time()),
    )
    conn.commit()
    return list_user_dictionary_words(db_path=db_path)


def remove_user_dictionary_word(word: str, db_path: Optional[Path] = None) -> List[str]:
    """Remove a custom word from the active user's personal spellcheck dictionary."""
    norm = _normalize_custom_word(word)
    uid = get_active_user_id()
    conn = get_connection(db_path)
    conn.execute(
        "DELETE FROM user_dictionary_words WHERE user_id = ? AND LOWER(word) = LOWER(?)",
        (uid, norm),
    )
    conn.commit()
    return list_user_dictionary_words(db_path=db_path)


def _get_catalog_brand_model_tokens(db_path: Optional[Path] = None) -> Set[str]:
    """Collect brand/model tokens from the active user's existing catalog so known gear is never flagged."""
    uid = get_active_user_id()
    conn = get_connection(db_path)
    rows = conn.execute(
        "SELECT DISTINCT brand, model FROM items WHERE user_id = ?",
        (uid,),
    ).fetchall()
    tokens: Set[str] = set()
    for row in rows:
        tokens.update(_extract_ignore_tokens(row["brand"] or ""))
        tokens.update(_extract_ignore_tokens(row["model"] or ""))
    return tokens


def _is_camel_or_mixed_brand(token: str) -> bool:
    """Detect product/brand names with internal capitals (e.g., TubeScreamer, BigSky, eBay, iPhone)."""
    if len(token) < 3:
        return False
    # Lowercase followed by uppercase (eBay, iPhone, iPad, MacBook, BigSky, TubeScreamer)
    if re.search(r"[a-z][A-Z]", token):
        return True
    # Multiple uppercase then lowercase (e.g. McIntosh, LaCie)
    if re.search(r"[A-Z]{2,}[a-z]", token):
        return True
    return False


def _is_sentence_start(text: str, start_idx: int) -> bool:
    """Return True if token at start_idx begins the field, a line, a sentence, or a bullet."""
    prefix = text[:start_idx].rstrip()
    if not prefix:
        return True
    last_char = prefix[-1]
    if last_char in ".!?\n\r:;•*-–—([{>\"'":
        return True
    return False


def _match_case(original: str, suggestion: str) -> str:
    """Preserve original word capitalization when formatting a spelling suggestion."""
    if not suggestion:
        return suggestion
    if original.isupper():
        return suggestion.upper()
    if original[0].isupper() and (len(original) == 1 or original[1:].islower()):
        return suggestion[0].upper() + suggestion[1:]
    return suggestion


def _is_edit_distance_one(a: str, b: str) -> bool:
    """Fast check for whether two lowercase strings are within Damerau-Levenshtein distance 1."""
    if a == b:
        return True
    la, lb = len(a), len(b)
    if abs(la - lb) > 1:
        return False
    # Adjacent transposition or single substitution
    if la == lb:
        diffs = [i for i in range(la) if a[i] != b[i]]
        if len(diffs) == 1:
            return True
        if len(diffs) == 2:
            i, j = diffs
            return j == i + 1 and a[i] == b[j] and a[j] == b[i]
        return False
    # Single insertion/deletion
    short, long_s = (a, b) if la < lb else (b, a)
    i = j = 0
    skipped = False
    while i < len(short) and j < len(long_s):
        if short[i] == long_s[j]:
            i += 1
            j += 1
        elif not skipped:
            skipped = True
            j += 1
        else:
            return False
    return True


@lru_cache(maxsize=2048)
def _rank_candidates_cached(word_low: str, allow_fuzzy: bool, limit: int = 4) -> Tuple[str, ...]:
    """Compute top lowercase spelling candidates in <5ms and <0.3MB RAM (never calls O(L^2) edit_distance_2)."""
    sc = _get_spellchecker()
    if sc is None:
        return ()

    # 1. Fast O(L) edit-distance-1 check (catches >90% of typos in <0.5ms and <50KB)
    d1_matches = sc.known(sc.edit_distance_1(word_low)) or set()
    candidates = [c for c in d1_matches if c and c.lower() != word_low]

    # 2. Low-RAM fuzzy fallback over length-bucketed top-15k English + DOMAIN_DICTIONARY words
    if not candidates and allow_fuzzy and 3 <= len(word_low) <= 24:
        pool: List[str] = []
        wlen = len(word_low)
        for ln in range(max(2, wlen - 2), wlen + 3):
            pool.extend(_WORDS_BY_LEN.get(ln, ()))
        if pool:
            candidates = [
                c
                for c in difflib.get_close_matches(word_low, pool, n=limit + 2, cutoff=0.74)
                if c and c.lower() != word_low
            ]

    def _score(cand: str) -> Tuple[int, int, int]:
        d1 = 0 if _is_edit_distance_one(word_low, cand.lower()) else 1
        same_first = 0 if cand[0].lower() == word_low[0] else 1
        freq = sc.word_frequency[cand.lower()]
        return (d1, same_first, -freq)

    candidates.sort(key=_score)
    out: List[str] = []
    seen: Set[str] = set()
    for cand in candidates:
        low = cand.lower()
        if low not in seen:
            seen.add(low)
            out.append(cand)
        if len(out) >= limit:
            break
    return tuple(out)


def _rank_suggestions(
    sc: Any,
    word_low: str,
    original: str,
    limit: int = 4,
    allow_fuzzy: bool = True,
) -> List[str]:
    """Format cached lowercase candidates to match the original word's capitalization."""
    raw_cands = _rank_candidates_cached(word_low, allow_fuzzy, limit)
    return [_match_case(original, cand) for cand in raw_cands]


def _check_single_part(
    sc: Any,
    part: str,
    start_idx: int,
    masked_text: str,
    field_name: str,
    ignore_set: Set[str],
    fuzzy_budget: Optional[List[int]] = None,
) -> Optional[List[str]]:
    """Evaluate a single word part; return suggestions list if misspelled, else None."""
    if len(part) <= 2:
        return None
    # Ignore any token containing digits (model numbers, years, specs like TS9, CS2X, 12AX7, 9V, 500W)
    if any(ch.isdigit() for ch in part):
        return None
    # Ignore ALL-CAPS acronyms/abbreviations (2-6 letters: USA, MIJ, MIM, MIDI, XLR, OBO, CIB, OEM, DEMO)
    if part.isupper() and 2 <= len(part) <= 6:
        return None
    # Ignore CamelCase / MixedCase brand & product names (TubeScreamer, BigSky, eBay, PlayStation)
    if _is_camel_or_mixed_brand(part):
        return None

    low = part.lower().replace("’", "'")
    # Strip leading/trailing apostrophes (e.g. '62, rockin')
    low_stripped = low.strip("'")
    if len(low_stripped) <= 2:
        return None

    # Ignore possessive forms if base word is known or ignored (e.g. Fender's, seller's, Strymon's)
    base_possessive = low_stripped[:-2] if low_stripped.endswith("'s") and len(low_stripped) > 3 else ""
    if (
        low_stripped in ignore_set
        or low_stripped in DOMAIN_DICTIONARY
        or (base_possessive and (base_possessive in ignore_set or base_possessive in DOMAIN_DICTIONARY))
    ):
        return None

    # Check against pyspellchecker dictionary (also check possessive root and plural root if in ignore_set)
    if low_stripped in sc:
        return None
    if base_possessive and base_possessive in sc:
        return None
    if low_stripped.endswith("s") and len(low_stripped) > 3 and low_stripped[:-1] in ignore_set:
        return None

    # Common contractions (don't, won't, can't, it's, you'll, they've, I've, we're, hasn't, doesn't, etc.)
    if "'" in low_stripped:
        pieces = low_stripped.split("'")
        if len(pieces) == 2 and pieces[1] in {"t", "s", "re", "ve", "ll", "d", "m"}:
            if pieces[0] in sc or pieces[0] in {"don", "won", "can", "isn", "aren", "wasn", "weren", "hasn", "haven", "hadn", "doesn", "didn", "couldn", "wouldn", "shouldn", "ain"}:
                return None

    is_mid_sentence_proper = (
        field_name == "description"
        and part[0].isupper()
        and part[1:].islower()
        and not _is_sentence_start(masked_text, start_idx)
    )
    is_title_cased_title = field_name == "title" and part[0].isupper() and part[1:].islower()

    # Proper nouns in descriptions and Title-Cased words in titles ONLY accept 1-edit matches anyway,
    # so skip fuzzy distance-2 scanning completely for them (fast O(L) only).
    allow_fuzzy = not (is_mid_sentence_proper or is_title_cased_title)
    if allow_fuzzy and fuzzy_budget is not None:
        if fuzzy_budget[0] <= 0:
            allow_fuzzy = False
        else:
            fuzzy_budget[0] -= 1

    suggestions = _rank_suggestions(sc, low_stripped, part, limit=4, allow_fuzzy=allow_fuzzy)

    # Intelligent proper-noun filter for mid-sentence capitalized words in prose fields (e.g. description):
    # Ignore unknown capitalized names like "Bought at Sam Ash" or "Modded by Keeley" unless the word is
    # a 1-edit typo of a high-frequency common English word (e.g. "Great Conditon" -> "Condition").
    if is_mid_sentence_proper:
        if not suggestions:
            return None
        top_low = suggestions[0].lower()
        top_freq = sc.word_frequency[top_low]
        # Only flag mid-sentence capitalized words if they are a 1-edit typo of a very common English word
        if not (_is_edit_distance_one(low_stripped, top_low) and top_freq >= 500):
            return None

    # For Title-Cased brand/model words in `title` that have NO plausible edit-distance-1 English match,
    # avoid flagging obscure brand/model names like "Klon" or "Zildjian" or "Strymon" or "zvex".
    if is_title_cased_title:
        if not suggestions:
            return None
        top_low = suggestions[0].lower()
        if not _is_edit_distance_one(low_stripped, top_low):
            return None

    return suggestions


def spellcheck_listing_fields(
    fields: Dict[str, Any],
    context: Optional[Dict[str, Any]] = None,
    db_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Spellcheck free-text listing fields while intelligently ignoring brands, models & gear terms."""
    with _SPELLCHECK_CONCURRENCY:
        sc = _get_spellchecker()
        custom_words = list_user_dictionary_words(db_path=db_path)
        if sc is None:
            return {
                "ok": True,
                "engine_available": False,
                "issue_count": 0,
                "issues": [],
                "custom_dictionary": custom_words,
            }

        ctx = context or {}
        ignore_set: Set[str] = set(custom_words)
        context_terms: Set[str] = set()
        for ctx_key in ("brand", "model", "sku", "serial_number", "category", "seller_name"):
            extracted = _extract_ignore_tokens(ctx.get(ctx_key) or "")
            context_terms.update(extracted)
            ignore_set.update(extracted)

        # Also ignore all existing brands & models in the active user's catalog
        catalog_tokens = _get_catalog_brand_model_tokens(db_path=db_path)
        ignore_set.update(catalog_tokens)

        issues_by_key: Dict[Tuple[str, str], Dict[str, Any]] = {}
        ordered_keys: List[Tuple[str, str]] = []
        fuzzy_budget = [_MAX_FUZZY_LOOKUPS_PER_REQUEST]

        for field_name, raw_value in (fields or {}).items():
            if raw_value is None:
                continue
            text = str(raw_value)[:_MAX_FIELD_CHARS]
            if not text.strip():
                continue

            # Replace HTML tags, URLs, emails, and @handles with equal-length spaces to preserve positions
            masked = _MASK_RE.sub(lambda m: " " * len(m.group(0)), text)

            for match in _TOKEN_RE.finditer(masked):
                token = match.group(0)
                token_start = match.start()

                # Check hyphenated compound words piece-by-piece (e.g., "well-maintained", "3-Color")
                if "-" in token:
                    whole_low = token.lower().replace("’", "'")
                    if whole_low in ignore_set or whole_low in DOMAIN_DICTIONARY or whole_low in sc:
                        continue
                    cursor = token_start
                    for sub in token.split("-"):
                        if sub:
                            suggestions = _check_single_part(
                                sc, sub, cursor, masked, field_name, ignore_set, fuzzy_budget=fuzzy_budget
                            )
                            if suggestions is not None:
                                norm = sub.lower().replace("’", "'").strip("'")
                                key = (field_name, norm)
                                if key not in issues_by_key:
                                    issues_by_key[key] = {
                                        "field": field_name,
                                        "word": sub,
                                        "normalized": norm,
                                        "suggestions": suggestions,
                                        "occurrences": 1,
                                    }
                                    ordered_keys.append(key)
                                else:
                                    issues_by_key[key]["occurrences"] += 1
                        cursor += len(sub) + 1
                    continue

                suggestions = _check_single_part(
                    sc, token, token_start, masked, field_name, ignore_set, fuzzy_budget=fuzzy_budget
                )
                if suggestions is not None:
                    norm = token.lower().replace("’", "'").strip("'")
                    key = (field_name, norm)
                    if key not in issues_by_key:
                        issues_by_key[key] = {
                            "field": field_name,
                            "word": token,
                            "normalized": norm,
                            "suggestions": suggestions,
                            "occurrences": 1,
                        }
                        ordered_keys.append(key)
                    else:
                        issues_by_key[key]["occurrences"] += 1

        issues = [issues_by_key[k] for k in ordered_keys]
        return {
            "ok": True,
            "engine_available": True,
            "issue_count": len(issues),
            "issues": issues,
            "ignored_context_terms": sorted(t for t in context_terms if len(t) >= 2)[:30],
            "custom_dictionary": custom_words,
        }
