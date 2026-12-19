"""Stock B-roll clients: Pexels + Pixabay, aggregated by MultiBrollClient (Ch. 11.5).

Disabled gracefully (NullBrollClient) when no key is set; each scene then falls back to generation.
"""

from __future__ import annotations

import random
import re
from itertools import zip_longest
from typing import Protocol, runtime_checkable


def _download_bytes(url: str) -> bytes:
    import httpx

    resp = httpx.get(url, timeout=60, follow_redirects=True)
    resp.raise_for_status()
    return resp.content


def _interleave(pools: list[list[str]]) -> list[str]:
    """Round-robin merge several result pools (de-duplicated), so no single source dominates and
    each scene draws from a varied mix."""
    out: list[str] = []
    seen: set[str] = set()
    for row in zip_longest(*pools):
        for url in row:
            if url and url not in seen:
                seen.add(url)
                out.append(url)
    return out


# Front-biased page picker: repeated searches for the same keyword pull DIFFERENT clips (much more
# variety across videos) while still usually hitting the most-relevant first page. A source that
# runs out of pages just errors and is skipped by MultiBrollClient / the visuals layer.
_PAGE_WEIGHTS = (6, 3, 1)  # ~60% page 1, ~30% page 2, ~10% page 3


def _pick_page(rng: random.Random, *, base: int = 1) -> int:
    """Return a front-biased 1-indexed page number (pages 1..3) for Pexels/Pixabay."""
    pages = list(range(base, base + len(_PAGE_WEIGHTS)))
    return rng.choices(pages, weights=list(_PAGE_WEIGHTS), k=1)[0]


# Subjects stock sites pad generic queries with even when they are unrelated to the video — a moon
# time-lapse for "busy office", a lipstick close-up for "person smiling". A clip is dropped when its
# OWN tags/slug name one of these AND the query never asked for it, so a clip whose subject the query
# really did request (an astronomy video that queries "moon") is still kept. Deliberately EXCLUDES
# tech-ambiguous words (cloud, star, tree, network, data) so genuine B-roll is never filtered.
_OFF_TOPIC_SUBJECTS = frozenset(
    {
        # celestial / sky scenery
        "moon",
        "lunar",
        "galaxy",
        "galaxies",
        "planet",
        "planets",
        "nebula",
        "cosmos",
        "cosmic",
        "universe",
        "aurora",
        "eclipse",
        "meteor",
        "comet",
        "sunset",
        "sunrise",
        "twilight",
        "dusk",
        # beauty / cosmetics
        "lipstick",
        "makeup",
        "mascara",
        "eyeshadow",
        "eyeliner",
        "cosmetic",
        "cosmetics",
        "skincare",
        "manicure",
        "pedicure",
        "perfume",
        "salon",
        "spa",
        "lipgloss",
        # animals / wildlife
        "cat",
        "cats",
        "kitten",
        "dog",
        "dogs",
        "puppy",
        "pet",
        "pets",
        "wildlife",
        "bird",
        "birds",
        "horse",
        "cow",
        "sheep",
        "goat",
        "insect",
        "insects",
        "butterfly",
        "bee",
        "spider",
        "fish",
        "dolphin",
        "whale",
        "lion",
        "tiger",
        "elephant",
        "monkey",
        "deer",
        "rabbit",
        # nature / travel scenery
        "flower",
        "flowers",
        "floral",
        "blossom",
        "waterfall",
        "beach",
        "ocean",
        "sea",
        "seascape",
        "seaside",
        "mountain",
        "mountains",
        "jungle",
        "forest",
        "meadow",
        "sunflower",
        "tulip",
        "rose",
        "coral",
        "safari",
        "vineyard",
        # food / drink
        "pizza",
        "burger",
        "cake",
        "dessert",
        "cupcake",
        "cocktail",
        "smoothie",
        "sushi",
        "pancake",
        "wine",
        "beer",
        "champagne",
        # romance / celebration clichés
        "wedding",
        "bride",
        "groom",
        "kiss",
        "kissing",
        "romantic",
        "romance",
        "honeymoon",
        "fireworks",
        "confetti",
        "balloon",
        "balloons",
        "cupid",
        "engagement",
        "engaged",
        "proposal",
        "flirt",
        "flirting",
        "cuddle",
        "cuddling",
        "hug",
        "hugging",
        "sweetheart",
        "affection",
        # love / valentine / holidays / greetings (stock "greeting-card" padding)
        "valentine",
        "valentines",
        "love",
        "heart",
        "hearts",
        "dating",
        "couple",
        "couples",
        "girlfriend",
        "boyfriend",
        "christmas",
        "xmas",
        "santa",
        "halloween",
        "easter",
        "thanksgiving",
        "holiday",
        "holidays",
        "festive",
        "festival",
        "birthday",
        "party",
        "celebration",
        "celebrate",
        "anniversary",
        "gift",
        "gifts",
        "present",
        "greeting",
        "greetings",
        # lifestyle / people fluff
        "yoga",
        "meditation",
        "baby",
        "babies",
        "toddler",
        "newborn",
        "fashion",
        "dance",
        "dancing",
        "concert",
        "nightclub",
        "disco",
        "karaoke",
        # medical / anatomy / biology — the classic "diagram"/"chart"/"model"/"scan" mismatch (a stock
        # anatomy diagram padded in for "whiteboard diagram"). Safe for a medical niche: a clip is only
        # dropped when the QUERY itself never used the term (see _off_topic). Tech-ambiguous words
        # (cell, virus, dna, molecule) are deliberately EXCLUDED.
        "anatomy",
        "anatomical",
        "intestine",
        "intestines",
        "intestinal",
        "digestive",
        "gastrointestinal",
        "colon",
        "bowel",
        "stomach",
        "liver",
        "kidney",
        "kidneys",
        "pancreas",
        "bladder",
        "artery",
        "arteries",
        "cardiovascular",
        "respiratory",
        "lung",
        "lungs",
        "skeleton",
        "skeletal",
        "vertebrae",
        "ribcage",
        "pelvis",
        "cranium",
        "esophagus",
        "abdomen",
        "organs",
        "surgery",
        "surgical",
        "surgeon",
        "medical",
        "medicine",
        "clinic",
        "clinical",
        "patient",
        "disease",
        "diagnosis",
        "dental",
        "dentist",
        "tooth",
        "teeth",
        "stethoscope",
        "syringe",
        "vaccine",
        "vaccination",
        "ultrasound",
        "pathology",
        "prescription",
        "pharmacy",
        "biology",
        "biological",
        "bacteria",
        "bacterial",
        "microscope",
        "microscopic",
        "embryo",
        "fetus",
        "hormone",
        # civil construction / heavy industrial / traffic / aviation — classic literal-noun traps on
        # abstract tech words ("infrastructure" -> angle grinder cutting steel rebar, "platform" ->
        # concrete construction site, "gauge" -> highway CCTV / car speedometer, "runway" -> airport).
        "construction",
        "welding",
        "welder",
        "grinder",
        "grinding",
        "rebar",
        "cement",
        "concrete",
        "excavator",
        "bulldozer",
        "crane",
        "scaffold",
        "scaffolding",
        "hardhat",
        "masonry",
        "bricklayer",
        "sawmill",
        "smelting",
        "foundry",
        "oilrig",
        "refinery",
        "sparks",
        "blowtorch",
        "jackhammer",
        "forklift",
        "traffic",
        "highway",
        "freeway",
        "motorway",
        "cctv",
        "surveillance",
        "speedometer",
        "odometer",
        "tachometer",
        "tarmac",
        "airfield",
        "airplane",
        "aircraft",
        "aviation",
        "greenscreen",
        "chromakey",
        "chroma",
        "cartoon",
    }
)


def _off_topic(query: str, meta) -> bool:
    """True when a clip's own tags/slug name a known off-topic stock subject (moon, lipstick, cat,
    sunset…) that the query never asked for — so an unrelated clip the API padded results with is
    dropped, while a clip whose subject the query DID request is kept. No metadata => never off-topic
    (we only drop on positive evidence)."""
    if isinstance(meta, list | tuple):
        meta = " ".join(str(m) for m in meta)
    meta_words = set(re.findall(r"[a-z]+", str(meta).lower()))
    stray = meta_words & _OFF_TOPIC_SUBJECTS
    if not stray:
        return False
    query_words = set(re.findall(r"[a-z]+", (query or "").lower()))
    return bool(stray - query_words)


_SLUG_STOP = frozenset(
    {"http", "https", "www", "com", "pexels", "video", "videos", "photo", "photos"}
)


def _slug_words(url: str) -> str:
    """Pexels clips carry a descriptive page slug ('.../video/woman-applying-lipstick-123/'); flatten
    it to its DESCRIPTIVE words (dropping the domain boilerplate) for the relevance check. Other
    providers pass their tags directly."""
    words = re.findall(r"[a-z]+", (url or "").lower())
    return " ".join(w for w in words if w not in _SLUG_STOP)


# Words too generic to PROVE a clip shows what a beat asked for: almost every stock clip is tagged
# with a person, a body part, or a framing word, so a match on ONLY one of these is not evidence. The
# concrete subject/action words in a beat (office, chart, laptop, server, handshake, whiteboard) are
# what must match — see _clip_ok's high-confidence gate.
_GENERIC_SUBJECTS = frozenset(
    {
        "person",
        "people",
        "man",
        "woman",
        "men",
        "women",
        "guy",
        "girl",
        "boy",
        "kid",
        "child",
        "human",
        "adult",
        "someone",
        "somebody",
        "worker",
        "professional",
        "team",
        "group",
        "crowd",
        "everyone",
        "hand",
        "hands",
        "finger",
        "fingers",
        "arm",
        "arms",
        "face",
        "head",
        "body",
        "closeup",
        "close",
        "shot",
        "footage",
        "video",
        "clip",
        "background",
        "view",
        "scene",
        "angle",
        "indoor",
        "indoors",
        "outdoor",
        "outdoors",
        "camera",
        "looking",
        "using",
        "working",
        "sitting",
        "standing",
        "walking",
        "talking",
        "holding",
    }
)

# Set dressing a stock library tags almost EVERY clip in a tech/office niche with. Matching one of
# these says nothing about whether the clip shows what the beat actually asked for — "tech" and
# "meeting" are on everything, "debrief" is on nothing — so counting them as evidence lets two pieces
# of scenery outvote the one word that carries the shot. Excluded from a beat's SPECIFIC words so the
# decision rests on its discriminating terms (whiteboard, algorithm, resume, debrief, python).
_STOCK_FILLER = frozenset(
    {
        "office",
        "computer",
        "laptop",
        "screen",
        "monitor",
        "desk",
        "room",
        "table",
        "chair",
        "meeting",
        "business",
        "corporate",
        "company",
        "workplace",
        "colleague",
        "employee",
        "staff",
        "tech",
        "technology",
        "digital",
        "modern",
        "professional",
        "indoor",
        "indoors",
        "building",
    }
)

# Ceiling on how many of a beat's specific words a clip must echo. TWO is deliberate: a stock clip
# carries only a handful of broad tags, so demanding three distinct hits is unreachable for almost
# every beat and starves the video of motion (it took run 0021 from ~22 clips down to 6). Precision
# comes from _STOCK_FILLER making those hits MEAN something, not from raising this number.
_MAX_REQUIRED_MATCHES = 2


def _required_matches(specific_count: int) -> int:
    """How many of a beat's DISCRIMINATING words a clip's tags/slug must name to count as relevant.

    Two thirds rounded up, capped at ``_MAX_REQUIRED_MATCHES``, and 1 when the beat offers only one
    or two such words.

    The cap matters more than the fraction. ``_search_terms`` trims every beat to 4 words, so almost
    all of them arrive with the same specific-word count and this function has effectively only two
    settings — which is why nudging it from 2 to 3 collapsed a whole run's stock footage. Relevance is
    therefore bought by EXCLUDING set dressing from the input (see ``_STOCK_FILLER``) rather than by
    demanding more hits: matching "debrief" is worth more than matching "tech" and "meeting" together.

    A one- or two-word beat needs a single match because what survives filtering is already the
    discriminating term, and stock tags name SUBJECTS while rarely echoing a beat's verb or mood
    ("developer, code, laptop" for "developer typing").
    """
    if specific_count <= 2:
        return 1
    return min(_MAX_REQUIRED_MATCHES, -(-2 * specific_count // 3))


_VERB_SUFFIXES = ("ing", "ers", "er", "ed")


def _norm(word: str) -> str:
    """Fold a word onto its rough stem so a tag and a spoken word that mean the same thing match.

    Only trims when at least four characters survive, which keeps the common real cases (servers ->
    server, interviewers -> interview, monitoring -> monitor, pipelines -> pipeline) without
    mangling short words into collisions. Plurals follow the actual English rule rather than a blind
    "es" strip: "pipelines" is "pipeline"+s, so taking "es" would leave "pipelin" and MISS the
    singular — only a stem ending in a sibilant really takes "es" (boxes, matches). Deliberately
    crude: an unmatched pair costs one stock clip and falls back to a generated image, whereas an
    over-eager stem would let an unrelated clip pass.
    """
    for suffix in _VERB_SUFFIXES:
        if word.endswith(suffix) and len(word) - len(suffix) >= 4:
            return word[: -len(suffix)]
    if word.endswith("es") and len(word) - 2 >= 4 and word[-3] in "sxzcho":
        return word[:-2]
    if word.endswith("s") and not word.endswith("ss") and len(word) - 1 >= 4:
        return word[:-1]
    return word


def moment_terms(text: str) -> frozenset[str]:
    """The DISCRIMINATING words of the line a shot will actually sit under, stemmed for matching.

    Set dressing and generic subjects are removed for the same reason they are removed from a beat:
    a clip that shares only "laptop" or "office" with the narration has told the viewer nothing.
    """
    return frozenset(
        _norm(w)
        for w in re.findall(r"[a-z]+", (text or "").lower())
        if len(w) >= 3 and w not in _GENERIC_SUBJECTS and w not in _STOCK_FILLER
    )


DEFAULT_BROLL_CLICHES: tuple[str, ...] = (
    "neon",
    "futuristic",
    "cyberpunk",
    "hologram",
    "holographic",
    "stock chart",
    "candlestick",
    "candlesticks",
    "trading chart",
    "crypto chart",
    "data stream",
    "matrix",
    "binary code",
    "glowing tunnel",
    "server tunnel",
    "circuit board",
    "tangled cables",
    "hooded hacker",
    "glowing brain",
    "matrix rain",
    "green screen",
    "greenscreen",
    "chroma key",
    "chromakey",
    "blue screen",
    "bluescreen",
    "alpha channel",
    "subscribe",
    "subscribe button",
    "like button",
    "thumbs up",
    "bell icon",
    "notification bell",
    "social media icon",
    "lower third",
    "end screen",
    "button animation",
    "icon animation",
)

# Polysemous abstract/metaphorical tech nouns whose literal stock-video meaning is completely wrong
# out of context ("infrastructure" -> angle grinder on rebar, "platform" -> concrete construction
# site, "gauge" -> highway CCTV / car speedometer, "runway" -> airport tarmac, "canary" -> bird).
_AMBIGUOUS_MOMENT_WORDS = frozenset(
    {
        "infrastructure",
        "platform",
        "gauge",
        "pipeline",
        "bridge",
        "ladder",
        "cliff",
        "runway",
        "shield",
        "valve",
        "wave",
        "pool",
        "trap",
        "canary",
        "track",
        "model",
        "scale",
        "frame",
        "field",
        "band",
        "tier",
        "level",
        "loop",
        "window",
        "channel",
        "stream",
    }
)
_AMBIGUOUS_MOMENT_STEMS = frozenset(_norm(w) for w in _AMBIGUOUS_MOMENT_WORDS)


def has_broll_cliche(
    query: str,
    meta: object = "",
    ban_phrases: list[str] | tuple[str, ...] | None = None,
) -> bool:
    """True when a stock search query or clip tags/slug hits ``cliche_banlist`` / ``broll_style_banlist``."""
    phrases = (
        DEFAULT_BROLL_CLICHES
        if ban_phrases is None
        else (*DEFAULT_BROLL_CLICHES, *tuple(ban_phrases))
    )
    if not phrases:
        return False
    meta_txt = " ".join(str(m) for m in meta) if isinstance(meta, list | tuple) else str(meta or "")
    combined = f"{query or ''} {meta_txt}".lower()
    combined = re.sub(r"[-_/]+", " ", combined)
    for raw in phrases:
        term = " ".join((raw or "").lower().split())
        if not term:
            continue
        if re.search(r"\b" + re.escape(term) + r"s?\b", combined):
            return True
    return False


def _clip_ok(
    query: str,
    meta,
    vocab: frozenset[str] | set[str],
    moment: frozenset[str] = frozenset(),
    ban_phrases: list[str] | tuple[str, ...] | None = None,
) -> bool:
    """Keep a candidate clip only when it is NOT an off-topic stock subject the query never asked for,
    NOT a banned neon/stock-chart/cyberpunk/chroma-key cliche,
    AND — when we know this video's vocabulary (``vocab``) — its tags/slug (a) actually touch that
    vocabulary, (b) name ENOUGH of THIS beat's SPECIFIC words (see ``_required_matches``), and (c) name
    a concrete unambiguous term from the line it will sit under (``moment``)."""
    if has_broll_cliche(query, meta, ban_phrases):
        return False
    if _off_topic(query, meta):
        return False
    if not vocab:
        return True
    if isinstance(meta, list | tuple):
        meta = " ".join(str(m) for m in meta)
    meta_words = set(re.findall(r"[a-z]+", str(meta).lower()))
    if not meta_words:
        return False
    specific = {
        w
        for w in re.findall(r"[a-z]+", (query or "").lower())
        if len(w) >= 3 and w not in _GENERIC_SUBJECTS and w not in _STOCK_FILLER
    }
    if not specific:
        return False
    if len(meta_words & specific) < _required_matches(len(specific)):
        return False
    if moment:
        stem_meta = {_norm(w) for w in meta_words}
        m_hits = stem_meta & moment
        if not m_hits:
            return False
        # Prevent single-noun literal traps ("infrastructure" -> rebar grinder, "platform" ->
        # concrete pour, "gauge" -> traffic CCTV): when the spoken moment offers concrete non-ambiguous
        # domain words, a lone polysemous metaphor hit is insufficient on its own.
        unambiguous_moment = moment - _AMBIGUOUS_MOMENT_STEMS
        if unambiguous_moment and m_hits <= _AMBIGUOUS_MOMENT_STEMS and len(m_hits) < 2:
            return False
    return bool(meta_words & vocab)


def score_broll_match(
    query: str,
    meta,
    vocab: frozenset[str] | set[str],
    moment: frozenset[str] = frozenset(),
    ban_phrases: list[str] | tuple[str, ...] | None = None,
) -> float:
    """Continuous relevance score in ``[0.0, 1.0]`` for a candidate stock B-roll clip."""
    if not _clip_ok(query, meta, vocab, moment, ban_phrases=ban_phrases):
        return 0.0
    if not vocab:
        return 1.0
    if isinstance(meta, list | tuple):
        meta = " ".join(str(m) for m in meta)
    meta_words = set(re.findall(r"[a-z]+", str(meta).lower()))
    specific = {
        w
        for w in re.findall(r"[a-z]+", (query or "").lower())
        if len(w) >= 3 and w not in _GENERIC_SUBJECTS and w not in _STOCK_FILLER
    }
    stem_meta = {_norm(w) for w in meta_words}
    stem_spec = {_norm(w) for w in specific}
    spec_cov = len(stem_meta & stem_spec) / max(len(stem_spec), 1)
    if moment:
        m_hits = stem_meta & moment
        unambig_hits = len(m_hits - _AMBIGUOUS_MOMENT_STEMS)
        moment_score = min(1.0, 0.68 + 0.16 * unambig_hits + 0.06 * len(m_hits))
    else:
        moment_score = 0.85
    vocab_score = min(1.0, len(meta_words & set(vocab)) / 2.0)
    return round(min(1.0, 0.44 * spec_cov + 0.38 * moment_score + 0.18 * vocab_score), 4)


@runtime_checkable
class BrollClient(Protocol):
    # Read-only on purpose: MultiBrollClient derives `enabled` from its sub-clients, so declaring a
    # settable attribute here would exclude it from the protocol.
    @property
    def enabled(self) -> bool: ...

    def search(self, query: str, *, context: str = "", moment: str = "") -> list[str]:
        """Return candidate downloadable clip URLs for the query (best first; [] if no match).

        ``context`` is an optional bag of words describing the whole video; clips whose tags touch
        nothing in it are dropped. ``moment`` is the narration this shot will actually sit under;
        clips that name nothing it says are dropped too, because a beat is written once per scene
        and cannot tell which of the scene's several claims a clip will land on."""
        ...

    def download(self, url: str) -> bytes: ...


class NullBrollClient:
    """Used when no Pexels key is configured — every scene falls back to generation/card."""

    enabled = False

    def search(self, query: str, *, context: str = "", moment: str = "") -> list[str]:
        return []

    def download(self, url: str) -> bytes:  # pragma: no cover - never called when disabled
        raise RuntimeError("B-roll is disabled")


class PexelsBrollClient:
    enabled = True
    name = "pexels"
    _SEARCH_URL = "https://api.pexels.com/videos/search"

    def __init__(
        self,
        api_key: str,
        pool_size: int = 15,
        *,
        rng: random.Random | None = None,
        min_score: float = 0.0,
        ban_phrases: list[str] | tuple[str, ...] | None = None,
    ) -> None:
        self._api_key = api_key
        self._pool_size = max(1, pool_size)
        self._rng = rng or random.Random()
        self._min_score = max(0.0, float(min_score))
        self._ban_phrases = tuple(ban_phrases) if ban_phrases is not None else None

    def search(self, query: str, *, context: str = "", moment: str = "") -> list[str]:
        import httpx

        if has_broll_cliche(query, "", self._ban_phrases):
            return []
        resp = httpx.get(
            self._SEARCH_URL,
            headers={"Authorization": self._api_key},
            params={
                "query": query,
                "per_page": self._pool_size,
                "page": _pick_page(self._rng),
                "orientation": "landscape",
            },
            timeout=30,
        )
        resp.raise_for_status()
        vocab = set(re.findall(r"[a-z]{3,}", context.lower()))
        spoken = moment_terms(moment)
        scored: list[tuple[float, int, str]] = []
        for idx, video in enumerate(resp.json().get("videos", [])):
            files = sorted(video.get("video_files", []), key=lambda f: f.get("width", 0))
            if not files:
                continue
            meta = _slug_words(video.get("url", ""))
            sc = score_broll_match(query, meta, vocab, spoken, ban_phrases=self._ban_phrases)
            if sc > 0.0 and sc >= self._min_score:
                scored.append((sc, idx, files[-1]["link"]))
        if self._min_score > 0.0:
            scored.sort(key=lambda t: (-t[0], t[1]))
        return [link for _, _, link in scored]

    def download(self, url: str) -> bytes:
        return _download_bytes(url)


class PixabayBrollClient:
    """Free stock video from Pixabay (needs a free API key). A second source so scenes draw from a
    bigger pool and different videos end up looking different."""

    enabled = True
    name = "pixabay"
    _SEARCH_URL = "https://pixabay.com/api/videos/"

    def __init__(
        self,
        api_key: str,
        pool_size: int = 15,
        *,
        rng: random.Random | None = None,
        min_score: float = 0.0,
        ban_phrases: list[str] | tuple[str, ...] | None = None,
    ) -> None:
        self._api_key = api_key
        self._pool_size = min(200, max(3, pool_size))  # Pixabay requires per_page in [3, 200]
        self._rng = rng or random.Random()
        self._min_score = max(0.0, float(min_score))
        self._ban_phrases = tuple(ban_phrases) if ban_phrases is not None else None

    def search(self, query: str, *, context: str = "", moment: str = "") -> list[str]:
        import httpx

        if has_broll_cliche(query, "", self._ban_phrases):
            return []
        resp = httpx.get(
            self._SEARCH_URL,
            params={
                "key": self._api_key,
                "q": query,
                "per_page": self._pool_size,
                "page": _pick_page(self._rng),
            },
            timeout=30,
        )
        resp.raise_for_status()
        vocab = set(re.findall(r"[a-z]{3,}", context.lower()))
        spoken = moment_terms(moment)
        scored: list[tuple[float, int, str]] = []
        for idx, hit in enumerate(resp.json().get("hits", [])):
            renditions = hit.get("videos", {})
            for size in ("large", "medium", "small", "tiny"):
                link = (renditions.get(size) or {}).get("url")
                if link:
                    sc = score_broll_match(
                        query, hit.get("tags", ""), vocab, spoken, ban_phrases=self._ban_phrases
                    )
                    if sc > 0.0 and sc >= self._min_score:
                        scored.append((sc, idx, link))
                    break
        if self._min_score > 0.0:
            scored.sort(key=lambda t: (-t[0], t[1]))
        return [link for _, _, link in scored]

    def download(self, url: str) -> bytes:
        return _download_bytes(url)


class MultiBrollClient:
    """Aggregate several B-roll clients into one bigger, varied pool. Resilient: if one source
    errors (e.g. rate-limited), the others still contribute."""

    def __init__(self, clients: list[BrollClient]) -> None:
        self._clients = [c for c in clients if getattr(c, "enabled", False)]

    @property
    def enabled(self) -> bool:
        return bool(self._clients)

    def search(self, query: str, *, context: str = "", moment: str = "") -> list[str]:
        pools: list[list[str]] = []
        for client in self._clients:
            try:
                pools.append(client.search(query, context=context, moment=moment))
            except Exception:  # one source failing must not sink the scene
                pools.append([])
        return _interleave(pools)

    def download(self, url: str) -> bytes:
        return _download_bytes(url)
