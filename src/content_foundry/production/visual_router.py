"""Deterministic 3-Tier Visual Router, Override Classifier & Anchor Spacing Controller.

Routes every visual beat across a video timeline into one of three tiers:
  1. ``programmatic_graphic`` — Priority 1 override for concrete stats, citations, trends,
     rubrics, comparisons, architectures, code/prompts, Comment Friction, the 0:00-0:08 silent
     feed preview, 0:00-0:30 opening peak beats, and periodic 45-60s mid-video anchors.
  2. ``broll`` — Priority 2 strict literal stock clip clearing ``broll_relevance_threshold``
     (and ultra-specific threshold if inside 0:08-0:30 when generic opening B-roll is banned).
  3. ``ai_image`` — Priority 3 editorial still with dual-channel context, visual exclusion
     history, and forced shot-type rotation.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from typing import Any, Literal

from ..config import MOTION_TEMPLATE_IDS
from .captions import source_only
from .motion_graphics import clamp_words, validate_template_props


def _cred_helpers():
    """Lazy import of credential helpers to avoid a cold circular import with ``agents``."""
    from ..agents.judge_checks import (
        is_credential_sentence,
        parse_creator_bio,
        scrub_credential_clauses,
    )

    return is_credential_sentence, parse_creator_bio, scrub_credential_clauses


VisualTier = Literal["programmatic_graphic", "broll", "ai_image"]

SHOT_TYPE_CYCLE: tuple[str, ...] = (
    "wide_environment",
    "medium_human_action",
    "tight_physical_detail",
)

HOOK_TEMPLATES: tuple[str, ...] = ("big_stat_card", "evidence_card", "split_comparison")

TEMPLATE_FAMILY_OF: dict[str, str] = {
    "split_comparison": "comparison_rubric",
    "rubric_checklist": "comparison_rubric",
    "big_stat_card": "quantitative",
    "animated_chart": "quantitative",
    "evidence_card": "evidence",
    "architecture_flow": "system_logic",
    "code_ide_mockup": "system_logic",
}

_FAKE_SOURCE_TOKENS = frozenset(
    {
        "null",
        "none",
        "n/a",
        "na",
        "unknown",
        "unspecified",
        "creator",
        "research",
        "search",
        "source",
    }
)
_QUESTION_CUE_RE = re.compile(
    r"\b(?:would\s+you|do\s+you|what\s+would|should\s+you|which\s+side|agree\s+or|"
    r"drop\s+your|let\s+me\s+know|in\s+the\s+comments|"
    r"raises\s+an?\s+(?:\w+\s+)?question|question\s+for\s+every|watching\s+right\s+now)\b",
    re.IGNORECASE,
)

_STAT_TOKEN_RE = re.compile(
    r"(?:[+-]?\$?\d+(?:,\d{3})*(?:\.\d+)?\s*(?:%|x\b|ms\b|s\b|sec\b|hrs?\b|weeks?\b|k\b|m\b|b\b|thousand\b|million\b|billion\b))"
    r"|(?:[+-]?\$\d+(?:,\d{3})*(?:\.\d+)?[KMBkmb+]?)"
    r"|(?:<\s*\d+(?:,\d{3})*(?:\.\d+)?\s*%?)",
    re.IGNORECASE,
)
_PLAIN_NUM_RE = re.compile(r"\b\d+(?:,\d{3})*(?:\.\d+)?\b")
_SCALED_NUM_RE = re.compile(
    r"(?<![A-Za-z0-9])([+-]?\d+(?:,\d{3})*(?:\.\d+)?)\s*(k|m|b|thousand|million|billion)?\b",
    re.IGNORECASE,
)
_SPELLED_STAT_RE = re.compile(
    r"\b(?:zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|"
    r"fifteen|twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|hundred|thousand|million|billion)"
    r"(?:[\s-]+(?:one|two|three|four|five|six|seven|eight|nine|ten|hundred|thousand|million|billion))*"
    r"\s+(?:percent|times|fold|milliseconds|seconds|dollars|weeks|workers|employees|people|engineers)\b",
    re.IGNORECASE,
)
_CODE_HINT_RE = re.compile(
    r"(`[^`]+`|\b(?:python|typescript|javascript|golang|rust|sql\s+query|select\s+from|"
    r"code\s+snippet|async\s+def|await\s+|api\s+endpoint|api\s+call|http\s+request|"
    r"prompt\s+template|system\s+prompt|yaml|json\s+schema|regex|dockerfile|kubectl|"
    r"unit\s+test|tests?\s+passed|compiler|ide\b|pull\s+request|git\s+diff|stack\s+trace)\b)",
    re.IGNORECASE,
)
_AFFILIATE_OR_CTA_RE = re.compile(
    r"\b(?:"
    r"links?\s+(?:is\s+|are\s+)?in\s+the\s+description"
    r"|linked\s+in\s+the\s+description"
    r"|book\s+worth\s+reading"
    r"|essential\s+course"
    r"|role[- ]specific\s+courses?"
    r"|mock\s+interview\s+prep"
    r"|drop\s+a\s+like\s+and\s+subscribe"
    r"|subscribe\s+to\s+support"
    r"|thank(?:s|\s+you)\s+for\s+watching"
    r"|see\s+you\s+in\s+the\s+next\s+one"
    r"|fenzo\s+ai|designgurus|tryexponent"
    r")\b",
    re.IGNORECASE,
)
_FIRST_PERSON_OR_PLUG_EXCERPT_RE = re.compile(
    r"\b(?:"
    r"link\s+is\s+in\s+the\s+description|in\s+the\s+description|if\s+you\s+want\s+top\s+tier|"
    r"offers\s+fantastic\s+role|book\s+worth\s+reading|drop\s+a\s+like|subscribe\s+to\s+support|"
    r"thank\s+you\s+for\s+watching|when\s+i\s+was\s+a|i\s+watched\s+leadership"
    r")\b",
    re.IGNORECASE,
)
_TOY_PSEUDOCODE_RE = re.compile(
    r"return\s+['\"][A-Z][A-Z0-9_]{5,}['\"]",
)
_INVALID_BIG_STAT_RE = re.compile(
    r"^(?:n/?a|none|null|tbd|unknown|unspecified|0|0\.0+|0%|1)$",
    re.IGNORECASE,
)
_WORD_NUM_MAP: dict[str, float] = {
    "zero": 0.0,
    "one": 1.0,
    "two": 2.0,
    "three": 3.0,
    "four": 4.0,
    "five": 5.0,
    "six": 6.0,
    "seven": 7.0,
    "eight": 8.0,
    "nine": 9.0,
    "ten": 10.0,
    "eleven": 11.0,
    "twelve": 12.0,
    "十三": 13.0,
    "thirteen": 13.0,
    "fourteen": 14.0,
    "fifteen": 15.0,
    "sixteen": 16.0,
    "seventeen": 17.0,
    "eighteen": 18.0,
    "nineteen": 19.0,
    "twenty": 20.0,
    "thirty": 30.0,
    "forty": 40.0,
    "fifty": 50.0,
    "sixty": 60.0,
    "seventy": 70.0,
    "eighty": 80.0,
    "ninety": 90.0,
}
_WORD_SCALES: dict[str, float] = {
    "hundred": 100.0,
    "thousand": 1_000.0,
    "million": 1_000_000.0,
    "billion": 1_000_000_000.0,
}
_ARCH_HINT_RE = re.compile(
    r"\b(?:architecture|pipeline|two-stage|three-stage|multi-stage|gateway|retrieval|"
    r"ranker|feature\s+store|queue|worker|cache|load\s+balancer|shard|microservice|"
    r"ingestion|orchestrator|circuit\s+breaker|data\s+flow|system\s+design)\b",
    re.IGNORECASE,
)
_RUBRIC_HINT_RE = re.compile(
    r"\b(?:rubric|strong\s+hire|lean\s+hire|no-hire|no\s+hire|downlevel|bar\s+raiser|"
    r"checklist|scorecard|debrief|criteria|pass\s+or\s+fail|red\s+flag|evaluation\s+bar)\b",
    re.IGNORECASE,
)
_COMPARE_HINT_RE = re.compile(
    r"\b(?:versus|vs\.?|compared\s+to|contrast|instead\s+of|rather\s+than|"
    r"while\s+the\s+other|on\s+one\s+hand|before\s+and\s+after|wrong\s+way|right\s+way)\b",
    re.IGNORECASE,
)
_CHART_HINT_RE = re.compile(
    r"\b(?:trend|chart|graph|curve|distribution|percentile|p50|p95|p99|year-over-year|"
    r"yoy|quarter|climbed\s+from|dropped\s+from|fell\s+from|grew\s+from|histogram)\b",
    re.IGNORECASE,
)
_CITATION_HINT_RE = re.compile(
    r"\b(?:report|survey|study|paper|benchmark|research|clearinghouse|taulbee|"
    r"bureau\s+of\s+labor|telemetry|published\s+data|dataset|audit|memo|insiders?\s+noted)\b",
    re.IGNORECASE,
)
_GENERIC_BROLL_BEAT_WORDS = frozenset(
    {
        "office",
        "laptop",
        "computer",
        "desk",
        "screen",
        "monitor",
        "person",
        "people",
        "working",
        "typing",
        "modern",
        "business",
        "corporate",
        "company",
        "tech",
        "technology",
        "team",
        "meeting",
        "room",
        "building",
    }
)


@dataclass
class PlannedBeat:
    global_index: int
    scene_index: int
    shot_index: int
    audio_start: float
    audio_end: float
    audio_duration: float
    viewer_start: float
    viewer_end: float
    viewer_duration: float
    spoken_text: str
    beat_query: str
    scene_narration: str = ""
    on_screen_text: str = ""
    visual_source: str = ""
    source_snippet: str = ""
    is_affiliate_or_cta: bool = False
    is_credential_beat: bool = False
    is_comment_friction: bool = False
    discussion_question: str = ""
    fact_ref: int | None = None
    visual_type: VisualTier = "ai_image"
    override_to_graphic: bool = False
    anchor_reason: str = ""
    preferred_template: str = ""
    template_id: str | None = None
    template_props: dict[str, Any] | None = None
    broll_url: str | None = None
    broll_score: float = 0.0
    shot_type: str = ""
    prompt: str = ""
    visual_meta: dict[str, Any] = field(default_factory=dict)


_CREDENTIAL_SLICE_RE = re.compile(
    r"\b(?:"
    r"(?:during|in|throughout|from)\s+my\s+(?:time|years|tenure|days|stint|role|work|career)\s+(?:at|as|in|with)\b"
    r"|(?:when|while|back\s+when)\s+i\s+(?:was|worked|spent|served)\s+(?:at|as|a|an|in|with|for)\b"
    r"|as\s+someone\s+who\s+(?:has\s+)?(?:spent|worked|been|served)\b"
    r"|previously\s+as\s+(?:a|an)\b"
    r"|i\s+am\s+not\s+at\b|i\s+no\s+longer\s+work\s+(?:at|for)\b"
    r")",
    re.IGNORECASE,
)
_CREDENTIAL_CARD_HEADER_RE = re.compile(
    r"\b(?:"
    r"industry\s+background|career\s+background|engineering\s+background|creator\s+background"
    r"|presenter\s+background|professional\s+background|scientist\s+background|speaker\s+background"
    r"|work\s+history|career\s+history|career\s+timeline|employment\s+history"
    r"|direct\s+engineering\s+experience|my\s+background|my\s+time\s+at|my\s+experience\s+at"
    r"|my\s+career"
    r")\b",
    re.IGNORECASE,
)
_CARD_ROLE_NOUN_RE = re.compile(
    r"\b(?:scientist|engineer|researcher|architect|developer|manager)\b",
    re.IGNORECASE,
)


def is_credential_beat_text(text: str, creator_bio: str = "") -> bool:
    """True when ``text`` (a sentence or timing slice) states the narrator's personal credentials."""
    raw = " ".join((text or "").split()).strip()
    if not raw:
        return False
    if _CREDENTIAL_SLICE_RE.search(raw):
        return True
    is_credential_sentence, _, _ = _cred_helpers()
    sents = [s.strip() for s in re.split(r"(?<=[.!?])\s+", raw) if s.strip()]
    return any(is_credential_sentence(s, creator_bio) for s in (sents or [raw]))


def is_creator_credential_copy(
    props: dict[str, Any] | None, creator_bio: str = ""
) -> tuple[bool, str]:
    """True when ``template_props`` renders a presenter biography, career history, or personal credential.

    Credentials must NEVER be rendered onto programmatic slides under any template.
    """
    if not isinstance(props, dict):
        return False, ""

    fields_to_scan: list[str] = []
    for k in (
        "title",
        "subtitle",
        "label",
        "sublabel",
        "eyebrow",
        "claim",
        "excerpt",
        "left_header",
        "right_header",
        "callout_label",
    ):
        v = str(props.get(k) or "").strip()
        if v:
            fields_to_scan.append(v)
    for item in list(props.get("left_items") or []) + list(props.get("right_items") or []):
        if item:
            fields_to_scan.append(str(item).strip())
    for entry in list(props.get("items") or []):
        if isinstance(entry, dict):
            for subk in ("label", "detail", "status"):
                if entry.get(subk):
                    fields_to_scan.append(str(entry[subk]).strip())
    node_labels: list[str] = []
    for node in list(props.get("nodes") or []):
        if isinstance(node, dict):
            nm = str(node.get("name") or "").strip()
            dt = str(node.get("detail") or "").strip()
            if nm:
                fields_to_scan.append(nm)
                node_labels.append(nm)
            if dt:
                fields_to_scan.append(dt)
                node_labels.append(dt)

    for val in fields_to_scan:
        if _CREDENTIAL_CARD_HEADER_RE.search(val):
            return True, f"creator career/background card copy forbidden: {val!r}"
        if is_credential_beat_text(val, creator_bio):
            return True, f"personal credential clause forbidden on slide: {val!r}"

    _, parse_creator_bio, _ = _cred_helpers()
    roles = parse_creator_bio(creator_bio)
    bio_emps = {r.employer.lower() for r in roles if r.employer and len(r.employer) >= 2}
    if len(bio_emps) >= 2:
        role_tagged_emps: set[str] = set()
        scan_units = [
            *node_labels,
            str(props.get("left_header") or ""),
            str(props.get("right_header") or ""),
        ]
        for unit in scan_units:
            if not unit or not _CARD_ROLE_NOUN_RE.search(unit):
                continue
            low_u = unit.lower()
            for emp in bio_emps:
                if re.search(rf"\b{re.escape(emp)}\b", low_u):
                    role_tagged_emps.add(emp)
        if len(role_tagged_emps) >= 2:
            return (
                True,
                f"multi-employer presenter resume stages forbidden on slide: {sorted(role_tagged_emps)}",
            )

    return False, ""


def is_affiliate_or_cta_beat(text: str, affiliate_mentions: list[str] | None = None) -> bool:
    """True when ``text`` is an injected affiliate/book/course recommendation or outro CTA."""
    low = (text or "").strip().lower()
    if not low:
        return False
    if _AFFILIATE_OR_CTA_RE.search(low):
        return True
    for mention in affiliate_mentions or []:
        m = (mention or "").strip().lower()
        if len(m) >= 4 and re.search(r"\b" + re.escape(m) + r"\b", low):
            return True
    return False


def extract_beat_numbers(text: str) -> list[float]:
    """Extract grounded numeric figures (digits + spelled-out numbers) from ``text``.

    Excludes bare 4-digit calendar years (``1990..2035``) unless attached to ``$``/``%``/``K``/``M``/``B``,
    and excludes bare article ``"one"`` unless attached to ``percent``/``million``/``billion``/``thousand``.
    """
    if not text:
        return []
    clean_txt = re.sub(r"\s*·?\s*Source:.*$", "", text, flags=re.I)
    nums: list[float] = []

    # 1. Digit numbers with optional magnitude suffix
    for m in _SCALED_NUM_RE.finditer(clean_txt):
        raw_n, mag = m.group(1), (m.group(2) or "").lower()
        try:
            val = float(raw_n.replace(",", ""))
        except ValueError:
            continue
        start_i = m.start()
        end_i = m.end()
        has_sym = (start_i > 0 and clean_txt[start_i - 1] == "$") or (
            end_i < len(clean_txt) and clean_txt[end_i : end_i + 1] == "%"
        )
        # Skip bare calendar years like 2025/2026 unless currency/percent/scaled
        if (
            not mag
            and not has_sym
            and 1990 <= val <= 2035
            and "," not in raw_n
            and "." not in raw_n
        ):
            continue
        mult = {
            "k": 1_000.0,
            "thousand": 1_000.0,
            "m": 1_000_000.0,
            "million": 1_000_000.0,
            "b": 1_000_000_000.0,
            "billion": 1_000_000_000.0,
        }.get(mag, 1.0)
        nums.append(val * mult)

    # 2. Spelled-out number phrases ("sixty thousand", "three thousand", "thirty nine", "five percent")
    tokens = re.findall(r"[a-z]+", clean_txt.lower())
    i = 0
    while i < len(tokens):
        w = tokens[i]
        if w not in _WORD_NUM_MAP and w not in _WORD_SCALES:
            i += 1
            continue
        # Avoid bare "twenty twenty six" year sequences (two tens back-to-back)
        if w == "twenty" and i + 1 < len(tokens) and tokens[i + 1] == "twenty":
            i += 3
            continue
        total = 0.0
        current = 0.0
        consumed = 0
        j = i
        while j < len(tokens):
            tok = tokens[j]
            if tok in _WORD_NUM_MAP:
                current += _WORD_NUM_MAP[tok]
                consumed += 1
                j += 1
            elif tok in _WORD_SCALES:
                scale = _WORD_SCALES[tok]
                current = max(1.0, current) * scale
                if scale >= 1_000.0:
                    total += current
                    current = 0.0
                consumed += 1
                j += 1
            else:
                break
        val = total + current
        next_tok = tokens[j] if j < len(tokens) else ""
        # Skip bare "one" ("one off events", "next one") unless paired with a quantitative unit
        if val == 1.0 and consumed == 1 and next_tok not in ("percent", "times", "fold"):
            i = j
            continue
        if consumed > 0 and val > 0.0:
            nums.append(val)
        i = max(i + 1, j)

    # Deduplicate preserving order
    out: list[float] = []
    for v in nums:
        if not any(abs(v - prev) < 1e-6 for prev in out):
            out.append(v)
    return out


def is_valid_big_stat_value(value: Any, allowed_text: str = "") -> bool:
    """True ONLY when ``big_stat_card.value`` is a real grounded figure (not ``N/A``, ``0%``, ``1``, or plain words)."""
    s = " ".join(str(value or "").split()).strip()
    if not s or _INVALID_BIG_STAT_RE.match(s):
        return False
    if not any(ch.isdigit() for ch in s):
        return False
    extracted = extract_beat_numbers(s)
    if not extracted:
        # Handle e.g. "0%" or bare "1"
        raw_digits = _PLAIN_NUM_RE.findall(s)
        if not raw_digits:
            return False
        v0 = float(raw_digits[0].replace(",", ""))
        if v0 == 0.0 or (v0 == 1.0 and "%" not in s and "$" not in s and "x" not in s.lower()):
            return False
        extracted = [v0]
    v = extracted[0]
    if v == 0.0 or (v == 1.0 and "%" not in s and "$" not in s and "x" not in s.lower()):
        return False
    if allowed_text.strip():
        allowed_nums = extract_beat_numbers(allowed_text)
        if not allowed_nums:
            return False
        if not _number_matches_grounded(v, allowed_nums):
            return False
    return True


def _number_matches_grounded(val: float, grounded: list[float]) -> bool:
    """True when ``val`` matches any grounded figure directly or via K/M/B scaling (sign-insensitive for 'fell 31%' -> '-31%')."""
    av = abs(val)
    for g in grounded:
        ag = abs(g)
        for factor in (1.0, 1_000.0, 1_000_000.0, 1_000_000_000.0, 0.001, 1e-6, 1e-9):
            scaled = ag * factor
            tol = max(0.05, scaled * 0.02)
            if abs(av - scaled) <= tol:
                return True
    return False


def beat_supports_big_stat_card(beat: PlannedBeat) -> bool:
    """True when ``beat`` states at least one non-trivial quantitative figure and is not an affiliate/CTA/credential beat."""
    if (
        beat.is_affiliate_or_cta
        or beat.is_credential_beat
        or is_affiliate_or_cta_beat(beat.spoken_text)
        or is_credential_beat_text(beat.spoken_text)
    ):
        return False
    txt = f"{beat.spoken_text} {beat.on_screen_text if beat.shot_index == 0 else ''}".strip()
    nums = extract_beat_numbers(txt)
    if not nums:
        return False
    has_unit = bool(_STAT_TOKEN_RE.search(txt) or _SPELLED_STAT_RE.search(txt))
    return any(abs(v) > 1.0 or has_unit for v in nums if v != 0.0)


def beat_supports_animated_chart(beat: PlannedBeat) -> bool:
    """True ONLY when ``beat`` contains >= 2 distinct, non-boolean grounded numeric values."""
    if (
        beat.is_affiliate_or_cta
        or beat.is_credential_beat
        or is_affiliate_or_cta_beat(beat.spoken_text)
        or is_credential_beat_text(beat.spoken_text)
    ):
        return False
    txt = f"{beat.spoken_text} {beat.on_screen_text if beat.shot_index == 0 else ''}".strip()
    nums = [v for v in extract_beat_numbers(txt) if v >= 0.0]
    distinct: list[float] = []
    for v in nums:
        if not any(abs(v - d) < 1e-6 for d in distinct):
            distinct.append(v)
    if len(distinct) < 2:
        return False
    if set(distinct) <= {0.0, 1.0}:
        return False
    return distinct not in ([1.0, 2.0], [1.0, 2.0, 3.0])


def is_valid_chart_props(props: dict[str, Any] | None, allowed_text: str = "") -> tuple[bool, str]:
    """Validate that ``animated_chart`` plots >= 2 real, non-boolean, grounded numbers."""
    if not isinstance(props, dict):
        return False, "missing chart props"
    series = props.get("series")
    if not isinstance(series, list) or not series:
        return False, "empty chart series"
    vals: list[float] = []
    for s in series:
        if isinstance(s, dict):
            for v in s.get("values") or []:
                try:
                    vals.append(float(v))
                except (TypeError, ValueError):
                    return False, f"non-numeric chart value {v!r}"
    if len(vals) < 2:
        return False, "animated_chart requires >= 2 data points"
    if all(abs(v) < 1e-6 for v in vals):
        return False, "all-zero 0% chart is forbidden"
    if set(vals) <= {0.0, 1.0}:
        return False, f"boolean 1/0 dummy chart is forbidden ({vals})"
    if len({round(v, 4) for v in vals}) < 2:
        return False, f"flat identical-value chart is forbidden ({vals})"
    if vals in ([1.0, 2.0], [1.0, 2.0, 3.0]):
        return False, f"ordinal dummy sequence {vals} is forbidden"
    callout_v = str(props.get("callout_value") or "").strip()
    if callout_v in ("0%", "N/A", "n/a"):
        return False, f"invalid callout_value={callout_v!r}"
    if allowed_text.strip():
        grounded = extract_beat_numbers(allowed_text)
        if len(grounded) < 2:
            return False, "underlying beat has fewer than 2 grounded numbers for animated_chart"
        y_unit = str(props.get("y_unit") or "").strip()
        augmented = list(grounded)
        if "%" in y_unit:
            for g in grounded:
                if 0.0 < g < 100.0:
                    augmented.extend([100.0, round(100.0 - g, 2)])
        for v in vals:
            if not _number_matches_grounded(v, augmented):
                return False, f"invented ungrounded chart value {v:g} not in spoken text"
    return True, ""


def beat_supports_code_ide(beat: PlannedBeat) -> bool:
    """True ONLY when ``beat`` genuinely discusses code, APIs, SQL, algorithms, configs, or an IDE."""
    if (
        beat.is_affiliate_or_cta
        or beat.is_credential_beat
        or is_affiliate_or_cta_beat(beat.spoken_text)
        or is_credential_beat_text(beat.spoken_text)
    ):
        return False
    return bool(_CODE_HINT_RE.search(beat.spoken_text or ""))


def is_valid_code_ide_props(props: dict[str, Any] | None) -> tuple[bool, str]:
    """Reject fake business-prose pseudocode like ``return 'VELOCITY_CRATERS'``."""
    if not isinstance(props, dict):
        return False, "missing code_ide_mockup props"
    lines = props.get("code_lines") or []
    blob = "\n".join(str(x) for x in lines)
    if _TOY_PSEUDOCODE_RE.search(blob):
        return False, "toy business-slogan pseudocode return literal detected"
    return True, ""


def _salient_tokens(text: str) -> set[str]:
    stop = {
        "that",
        "this",
        "with",
        "from",
        "have",
        "your",
        "they",
        "their",
        "into",
        "when",
        "what",
        "were",
        "been",
        "more",
        "most",
        "also",
        "than",
        "while",
        "across",
        "these",
        "those",
        "about",
    }
    return {w.lower() for w in re.findall(r"[a-zA-Z0-9]{4,}", text or "") if w.lower() not in stop}


def is_generic_broll_query(query: str, spoken_text: str = "") -> bool:
    """True when a beat query relies only on generic office/computer set dressing."""
    words = re.findall(r"[a-z]{3,}", (query or "").lower())
    specific = [w for w in words if w not in _GENERIC_BROLL_BEAT_WORDS]
    if not specific:
        return True
    if len(specific) == 1 and spoken_text:
        spoken_words = set(re.findall(r"[a-z]{3,}", spoken_text.lower()))
        if specific[0] not in spoken_words:
            return True
    return False


def is_low_tier_source(source_or_url: str, settings: Any = None) -> bool:
    """True when ``source_or_url`` matches ``low_tier_source_domains`` (e.g. ``amazingworkplaces.co``)."""
    low = (source_or_url or "").strip().lower()
    if not low:
        return False
    domains = list(getattr(settings, "low_tier_source_domains_list", None) or ())
    if not domains:
        domains = ["amazingworkplaces.co"]
    for dom in domains:
        d = dom.strip().lower().removeprefix("www.")
        if not d:
            continue
        if low == d or low.endswith("." + d) or f"://{d}" in low or f".{d}/" in low or d in low:
            return True
    return False


def clean_verified_source(source: str | None, settings: Any = None) -> str:
    """Return a clean, non-placeholder, non-low-tier source string, or ``""`` when unverified."""
    txt = " ".join(str(source or "").split()).strip()
    if not txt or txt.lower() in _FAKE_SOURCE_TOKENS:
        return ""
    if is_low_tier_source(txt, settings):
        return ""
    return txt


def beat_supports_evidence_card(beat: PlannedBeat, settings: Any = None) -> bool:
    """``evidence_card`` is reserved strictly for beats backed by a verified external source/quote.

    Never allowed on affiliate/CTA/credential beats or unsourced analytical commentary (prevents self-quoting).
    """
    bio = str(getattr(settings, "creator_bio", "") or "")
    if (
        beat.is_affiliate_or_cta
        or beat.is_credential_beat
        or is_affiliate_or_cta_beat(beat.spoken_text)
        or is_credential_beat_text(beat.spoken_text, bio)
    ):
        return False
    src = clean_verified_source(beat.visual_source, settings)
    if not src:
        return False
    spoken = beat.spoken_text or ""
    if _FIRST_PERSON_OR_PLUG_EXCERPT_RE.search(spoken):
        return False
    has_quote = '"' in spoken or "\u201c" in spoken
    has_cite = bool(_CITATION_HINT_RE.search(spoken))
    has_stat = bool(_STAT_TOKEN_RE.search(spoken) or _SPELLED_STAT_RE.search(spoken))
    if beat.source_snippet.strip():
        overlap = len(_salient_tokens(spoken) & _salient_tokens(beat.source_snippet))
        return bool(has_quote or overlap >= 2 or (has_cite and has_stat))
    return bool(has_quote or has_cite or has_stat)


def is_valid_evidence_card_props(
    props: dict[str, Any] | None, beat: PlannedBeat
) -> tuple[bool, str]:
    """Ensure ``evidence_card`` never quotes creator affiliate plugs, CTAs, or unbacked prose."""
    if not isinstance(props, dict):
        return False, "missing evidence_card props"
    excerpt = str(props.get("excerpt") or "").strip()
    if not excerpt:
        return False, "empty evidence_card excerpt"
    if is_affiliate_or_cta_beat(excerpt) or _FIRST_PERSON_OR_PLUG_EXCERPT_RE.search(excerpt):
        return False, f"self-quoted affiliate/CTA/first-person excerpt forbidden: {excerpt[:60]!r}"
    snippet = (beat.source_snippet or "").strip()
    if snippet:
        ex_toks = _salient_tokens(excerpt)
        sn_toks = _salient_tokens(snippet)
        if ex_toks and sn_toks:
            overlap_ratio = len(ex_toks & sn_toks) / max(1, min(len(ex_toks), 6))
            if overlap_ratio < 0.34 and snippet.lower()[:24] not in excerpt.lower():
                return (
                    False,
                    f"evidence_card excerpt lacks overlap with fetched source snippet ({overlap_ratio:.2f})",
                )
    return True, ""


def disallowed_templates_for_beat(beat: PlannedBeat, settings: Any = None) -> tuple[str, ...]:
    """Return every template_id ineligible for ``beat`` under numeric, code, and source gates."""
    blocked: list[str] = []
    if not beat_supports_evidence_card(beat, settings):
        blocked.append("evidence_card")
    if not beat_supports_animated_chart(beat):
        blocked.append("animated_chart")
    if not beat_supports_big_stat_card(beat):
        blocked.append("big_stat_card")
    if not beat_supports_code_ide(beat):
        blocked.append("code_ide_mockup")
    return tuple(blocked)


def classify_beat_override(beat: PlannedBeat, settings: Any) -> tuple[bool, str]:
    """Return ``(override_to_graphic, preferred_template_id)`` for ``beat``."""
    bio = str(getattr(settings, "creator_bio", "") or "")
    if beat.is_credential_beat or is_credential_beat_text(beat.spoken_text, bio):
        return False, ""
    if beat.is_comment_friction and getattr(settings, "enable_comment_friction_beat", True):
        return True, "rubric_checklist"
    if beat.is_affiliate_or_cta or is_affiliate_or_cta_beat(beat.spoken_text):
        return False, ""

    can_code = beat_supports_code_ide(beat)
    can_chart = beat_supports_animated_chart(beat)
    can_stat = beat_supports_big_stat_card(beat)
    can_ev = beat_supports_evidence_card(beat, settings)

    if can_code:
        return True, "code_ide_mockup"
    if _ARCH_HINT_RE.search(beat.spoken_text):
        return True, "architecture_flow"
    if _RUBRIC_HINT_RE.search(beat.spoken_text):
        return True, "rubric_checklist"
    if _COMPARE_HINT_RE.search(beat.spoken_text):
        return True, "split_comparison"
    if can_chart:
        return True, "animated_chart"
    if can_ev and (beat.shot_index == 0 or _CITATION_HINT_RE.search(beat.spoken_text)):
        return True, "evidence_card"
    if can_stat:
        return True, "big_stat_card"
    return False, ""


def pick_enabled_template(
    preferred: str,
    settings: Any,
    *,
    previous_template: str | None = None,
    allowed_subset: tuple[str, ...] | None = None,
    usage_counts: dict[str, int] | None = None,
    disallowed: tuple[str, ...] = (),
    forbid_family_repeat: bool = True,
) -> str | None:
    """Choose the highest-scoring enabled template honoring ``tpl_<id>_enabled`` and ``tpl_<id>_weight``."""
    enabled_map: dict[str, tuple[float, int]] = getattr(
        settings, "enabled_motion_templates", None
    ) or dict.fromkeys(MOTION_TEMPLATE_IDS, (1.0, 120))
    if not enabled_map:
        return None

    candidates = [
        tid
        for tid in enabled_map
        if (allowed_subset is None or tid in allowed_subset) and tid not in disallowed
    ]
    if not candidates:
        candidates = [tid for tid in enabled_map if tid not in disallowed] or list(
            enabled_map.keys()
        )

    # Hard-forbid immediate repeat of the exact same template whenever another candidate exists.
    if previous_template and len(candidates) > 1:
        non_repeat = [tid for tid in candidates if tid != previous_template]
        if non_repeat:
            candidates = non_repeat

    # Forbid comparison/rubric family ping-pong (split_comparison <-> rubric_checklist) when peers exist.
    prev_family = TEMPLATE_FAMILY_OF.get(previous_template or "", "")
    if (
        forbid_family_repeat
        and prev_family == "comparison_rubric"
        and len(candidates) > 1
        and allowed_subset != ("rubric_checklist",)
    ):
        diff_family = [tid for tid in candidates if TEMPLATE_FAMILY_OF.get(tid) != prev_family]
        if diff_family:
            candidates = diff_family

    # Compatibility fallback ranking per preferred template so disabling one picks a sensible peer.
    fallbacks: dict[str, tuple[str, ...]] = {
        "big_stat_card": (
            "big_stat_card",
            "split_comparison",
            "architecture_flow",
            "rubric_checklist",
            "animated_chart",
        ),
        "evidence_card": (
            "evidence_card",
            "split_comparison",
            "architecture_flow",
            "rubric_checklist",
            "big_stat_card",
        ),
        "split_comparison": (
            "split_comparison",
            "architecture_flow",
            "rubric_checklist",
            "big_stat_card",
            "animated_chart",
        ),
        "rubric_checklist": (
            "rubric_checklist",
            "architecture_flow",
            "split_comparison",
            "big_stat_card",
            "animated_chart",
        ),
        "animated_chart": (
            "animated_chart",
            "big_stat_card",
            "split_comparison",
            "architecture_flow",
            "rubric_checklist",
        ),
        "architecture_flow": (
            "architecture_flow",
            "split_comparison",
            "rubric_checklist",
            "big_stat_card",
        ),
        "code_ide_mockup": (
            "code_ide_mockup",
            "architecture_flow",
            "split_comparison",
            "rubric_checklist",
        ),
    }
    order = fallbacks.get(preferred, MOTION_TEMPLATE_IDS)
    counts = usage_counts or {}

    best_tid: str | None = None
    best_score = -1.0
    for tid in candidates:
        weight, _ = enabled_map[tid]
        if tid == preferred:
            affinity = 2.4
        elif tid in order:
            affinity = max(0.8, 1.7 - 0.25 * order.index(tid))
        else:
            affinity = 0.75
        diversity_bonus = 1.0 / (1.0 + 0.22 * counts.get(tid, 0))
        score = weight * affinity * diversity_bonus
        if score > best_score:
            best_score = score
            best_tid = tid
    return best_tid


def _nearest_complete_sentence(scene_narration: str, spoken_slice: str) -> str:
    """Resolve a word-sliced window back to the complete sentence(s) in ``scene_narration``."""
    slice_clean = " ".join((spoken_slice or "").split()).strip()
    full = " ".join((scene_narration or "").split()).strip()
    if not full or not slice_clean:
        return slice_clean or full
    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", full) if s.strip()]
    if not sentences:
        return slice_clean
    if slice_clean.lower() in full.lower():
        containing = [
            s
            for s in sentences
            if slice_clean.lower() in s.lower() or s.lower() in slice_clean.lower()
        ]
        if containing:
            return " ".join(containing)
    slice_words = {w.lower() for w in re.findall(r"[a-zA-Z0-9%$]+", slice_clean) if len(w) >= 3}
    if not slice_words:
        return sentences[0]
    scored = [
        (
            len(slice_words & {w.lower() for w in re.findall(r"[a-zA-Z0-9%$]+", s) if len(w) >= 3}),
            idx,
            s,
        )
        for idx, s in enumerate(sentences)
    ]
    best_overlap = max(ov for ov, _, _ in scored)
    if best_overlap >= 2:
        matched = [
            s for ov, _, s in sorted(scored, key=lambda x: x[1]) if ov >= max(2, best_overlap - 1)
        ]
        if 1 <= len(matched) <= 2:
            return " ".join(matched)
    return max(scored, key=lambda x: x[0])[2]


_DANGLING_CARD_TAIL_RE = re.compile(
    r"(?<![A-Za-z0-9./_-])(?:"
    r"a|an|the|to|of|in|on|at|by|for|with|from|into|as|and|or|but|if|when|while|whereas|yet|"
    r"that|which|who|whom|whose|is|are|was|were|be|been|being|have|has|had|do|does|did|"
    r"will|would|can|could|should|must|may|might|not|no|very|more|most|than|about|across|"
    r"through|during|without|before|after|between|among|under|over|toward|towards|upon|"
    r"gave|expected|know|prepping|act|eligible|requires|pulling|allowing|forcing|making|"
    r"begging|totally|involuntary|explicitly|strictly|completely|drastically|zero"
    r")$",
    re.IGNORECASE,
)
_LEADING_FILLER_RE = re.compile(
    r"^(?:and|but|so|yet|meanwhile|however|similarly|instead|in\s+reality|at\s+the\s+end\s+of\s+the\s+day|"
    r"this\s+brings\s+us\s+to|do\s+not\s+confuse|never\s+make\s+the\s+mistake\s+of|look\s+at)\b[\s,:;-]*",
    re.IGNORECASE,
)
_TITLE_STOPWORDS = frozenset(
    {
        "the",
        "and",
        "for",
        "with",
        "from",
        "that",
        "this",
        "these",
        "those",
        "into",
        "your",
        "their",
        "they",
        "them",
        "when",
        "while",
        "where",
        "what",
        "which",
        "have",
        "has",
        "been",
        "were",
        "will",
        "would",
        "could",
        "should",
        "about",
        "across",
        "after",
        "before",
        "under",
        "over",
        "between",
        "through",
        "because",
        "instead",
        "rather",
        "than",
        "very",
        "more",
        "most",
        "also",
        "even",
        "just",
        "only",
        "every",
        "such",
        "some",
        "many",
        "much",
        "make",
        "made",
        "makes",
        "making",
        "take",
        "takes",
        "taking",
        "find",
        "open",
        "here",
        "there",
        "actually",
        "completely",
        "explicitly",
        "directly",
        "roughly",
        "quietly",
        "strictly",
        "broadly",
        "clearly",
        "simply",
        "entirely",
        "totally",
    }
)
_TEMPLATE_UI_BOILERPLATE = frozenset(
    {
        "signal",
        "checklist",
        "verified",
        "common",
        "assumption",
        "actual",
        "mechanism",
        "stage",
        "step",
        "phase",
        "primary",
        "evidence",
        "report",
        "metric",
        "critical",
        "key",
        "factors",
        "factor",
        "decision",
        "contrast",
        "execution",
        "pipeline",
        "runtime",
        "comment",
        "friction",
        "call",
        "agree",
        "disagree",
        "status",
        "baseline",
        "target",
        "measured",
        "trajectory",
        "magnitude",
        "comparison",
        "shielded",
        "exposed",
        "risk",
        "valid",
        "pass",
        "fail",
        "record",
        "brief",
        "operational",
        "core",
        "system",
        "outcome",
        "driver",
        "impact",
    }
)


def strip_dangling_tail(text: str) -> str:
    """Trim trailing function words / prepositions / auxiliaries so card copy never ends mid-phrase."""
    cleaned = " ".join((text or "").split()).strip().rstrip(",;:-")
    for _ in range(4):
        stripped = cleaned.rstrip(" .,;:!?\"'")
        m = _DANGLING_CARD_TAIL_RE.search(stripped)
        if not m:
            break
        prefix = stripped[: m.start()].rstrip(" ,;:-")
        if len(prefix.split()) < 2:
            break
        cleaned = prefix
    return cleaned


def clean_complete_clause(text: str, max_chars: int = 110) -> str:
    """Fit ``text`` inside ``max_chars`` on a clean clause boundary without ``...`` or dangling tails."""
    raw = " ".join((text or "").split()).strip()
    raw = _LEADING_FILLER_RE.sub("", raw).strip() or raw
    if raw and raw[0].islower():
        raw = raw[0].upper() + raw[1:]
    if len(raw) <= max_chars:
        trimmed = strip_dangling_tail(raw)
        return trimmed if len(trimmed.split()) >= 2 else raw[:max_chars].strip()

    # Protect decimals/thousands commas while splitting on real sentence/clause boundaries.
    comma_safe = re.sub(r"(?<=\d),(?=\d)", "\x00COM\x00", raw)
    clauses = [
        c.replace("\x00COM\x00", ",").strip()
        for c in re.split(r"[.;:]|,\s+", comma_safe)
        if len(c.strip().split()) >= 3
    ]
    for cl in clauses:
        if len(cl) <= max_chars:
            trimmed = strip_dangling_tail(cl)
            if len(trimmed.split()) >= 3:
                return trimmed

    cut = raw[:max_chars].rsplit(" ", 1)[0] if " " in raw[:max_chars] else raw[:max_chars]
    trimmed = strip_dangling_tail(cut)
    return trimmed if len(trimmed.split()) >= 2 else cut.rstrip(" ,;:-")


_DATE_HEADLINE_RE = re.compile(
    r"^(?:on\s+|in\s+)?(?:january|february|march|april|may|june|july|august|september|"
    r"october|november|december|jan|feb|mar|apr|jun|jul|aug|sep|sept|oct|nov|dec)\b",
    re.IGNORECASE,
)


def extract_clean_headline(
    sentence: str,
    *,
    fallback: str = "KEY MECHANISM",
    max_words: int = 5,
    max_chars: int = 52,
) -> str:
    """Derive a self-contained uppercase topic headline from ``sentence`` (never a blind N-word prefix)."""
    fb = strip_dangling_tail(re.sub(r"\s*·?\s*Source:.*$", "", fallback or "", flags=re.I).strip())
    sent = " ".join((sentence or "").split()).strip()
    if not sent:
        return (fb or "KEY MECHANISM")[:max_chars].upper()

    # 1. Explicit colon label ("The AI CapEx Paradox: ..." or "... driver: the AI CapEx Paradox.")
    colon_parts = [p.strip(" .,;:!?\"'") for p in sent.split(":") if p.strip()]
    if len(colon_parts) == 2:
        shorter = min(colon_parts, key=lambda p: len(p.split()))
        cleaned_col = _LEADING_FILLER_RE.sub("", shorter).strip()
        cleaned_col = re.sub(r"^(?:the|a|an)\s+", "", cleaned_col, flags=re.I).strip()
        cleaned_col = strip_dangling_tail(cleaned_col)
        if 2 <= len(cleaned_col.split()) <= max_words + 1 and len(cleaned_col) <= max_chars:
            return cleaned_col.upper()

    # 2. Explicit named concept ("called the Adverse Selection Trap", "as a tactical canary...")
    named_m = re.search(
        r"\b(?:called|termed|dubbed|known\s+as)\s+(?:the\s+|an?\s+)?([A-Z][A-Za-z0-9-]*(?:\s+[A-Z][A-Za-z0-9-]*){1,4})",
        sent,
    )
    if named_m:
        cand = strip_dangling_tail(named_m.group(1))
        if 2 <= len(cand.split()) <= max_words + 1:
            return cand[:max_chars].upper()

    # 3. Multi-word Title-Case domain phrase inside the sentence ("Voluntary Exit Offer", "Rule-of-70")
    tc_matches = re.findall(
        r"\b([A-Z][A-Za-z0-9-]*(?:\s+(?:of|and|vs\.?|versus|for|in)?\s*[A-Z0-9][A-Za-z0-9-]*){1,3})\b",
        sent,
    )
    for m_txt in tc_matches:
        cand = strip_dangling_tail(m_txt)
        if (
            2 <= len(cand.split()) <= max_words
            and not _DATE_HEADLINE_RE.search(cand)
            and cand.lower() not in {"big tech", "united states", "wall street"}
        ):
            return cand[:max_chars].upper()

    # 4. Contiguous noun-phrase or salient concept pair in order (protecting comma numbers like 100,000)
    tokens = re.findall(
        r"\$?\d{1,3}(?:,\d{3})+(?:\.\d+)?[%KMBkmb]?|\$?\d+(?:\.\d+)?[%KMBkmb]?|[A-Za-z][A-Za-z0-9-]{1,}",
        sent,
    )
    pronoun_or_verb = {
        "you",
        "we",
        "our",
        "his",
        "her",
        "its",
        "who",
        "whom",
        "whose",
        "reality",
        "raises",
        "gave",
        "gives",
        "give",
        "shows",
        "show",
        "means",
        "mean",
        "remains",
        "remain",
        "budgeted",
        "rolled",
        "executed",
        "posted",
        "targeted",
        "watching",
        "prepping",
        "evaluating",
        "checking",
        "navigating",
        "waiting",
    }
    salient: list[str] = []
    for tok in tokens:
        low = tok.lower().strip("-")
        if len(low) < 2 and not any(ch.isdigit() for ch in tok):
            continue
        if (
            low in _TITLE_STOPWORDS
            or low in pronoun_or_verb
            or _DANGLING_CARD_TAIL_RE.fullmatch(low)
        ):
            continue
        if low.endswith(("ing", "ed", "ly")) and len(salient) >= 2:
            continue
        if low not in {w.lower() for w in salient}:
            salient.append(tok)
        if len(salient) >= min(3, max_words):
            break
    if len(salient) >= 2:
        joined = strip_dangling_tail(" ".join(salient))
        if len(joined.split()) >= 2:
            return joined[:max_chars].upper()
    return (fb or "KEY MECHANISM")[:max_chars].upper()


def is_valid_graphic_copy(
    template_id: str,
    props: dict[str, Any] | None,
    beat: PlannedBeat,
    *,
    video_title: str = "",
    creator_bio: str = "",
) -> tuple[bool, str]:
    """Deterministic post-LLM & pre-render gate ensuring zero truncated fragments, zero raw slice
    prefixes, zero echoed video-title subtitles, zero creator credentials, and strict topical overlap."""
    if not isinstance(props, dict):
        return False, "missing template_props"

    cred_hit, cred_reason = is_creator_credential_copy(props, creator_bio)
    if cred_hit:
        return False, cred_reason

    title_txt = str(props.get("title") or props.get("label") or "").strip()
    body_fields: list[tuple[str, str]] = []
    if title_txt:
        cleaned_t = title_txt.rstrip(" .,;:!?\"'")
        if title_txt.endswith("..."):
            return False, f"truncated ellipsis in title: {title_txt!r}"
        if _DANGLING_CARD_TAIL_RE.search(cleaned_t):
            return False, f"dangling fragment in title: {title_txt!r}"
        # Reject raw >=4-word verbatim prefix of the timing slice used as an uppercase headline.
        norm_t = " ".join(re.findall(r"[a-z0-9]+", title_txt.lower()))
        norm_slice = " ".join(re.findall(r"[a-z0-9]+", (beat.spoken_text or "").lower()))
        if (
            len(norm_t.split()) >= 4
            and norm_slice.startswith(norm_t)
            and len(norm_slice.split()) > len(norm_t.split()) + 1
        ):
            return False, f"raw spoken_text prefix copied as title: {title_txt!r}"

    for key in ("sublabel", "claim", "excerpt"):
        val = str(props.get(key) or "").strip()
        if val:
            body_fields.append((key, val))
    for item in list(props.get("left_items") or []) + list(props.get("right_items") or []):
        s_item = str(item or "").strip()
        if s_item:
            body_fields.append(("item", s_item))
    for entry in list(props.get("items") or []):
        if isinstance(entry, dict):
            lbl = str(entry.get("label") or "").strip()
            det = str(entry.get("detail") or "").strip()
            if lbl:
                body_fields.append(("item.label", lbl))
            if det:
                body_fields.append(("item.detail", det))
    for node in list(props.get("nodes") or []):
        if isinstance(node, dict):
            nm = str(node.get("name") or "").strip()
            dt = str(node.get("detail") or "").strip()
            if nm:
                body_fields.append(("node.name", nm))
            if dt:
                body_fields.append(("node.detail", dt))

    for key, val in body_fields:
        if val.endswith("...") and key != "excerpt":
            return False, f"truncated ellipsis in {key}: {val!r}"
        cleaned_v = val.rstrip(" .,;:!?\"'")
        if _DANGLING_CARD_TAIL_RE.search(cleaned_v):
            return False, f"dangling fragment in {key}: {val!r}"

    sub = str(props.get("subtitle") or "").strip()
    if sub:
        if sub.endswith("...") or _DANGLING_CARD_TAIL_RE.search(sub.rstrip(" .,;:!?\"'")):
            return False, f"dangling/truncated subtitle: {sub!r}"
        if video_title and len(video_title) >= 20 and video_title.lower()[:24] in sub.lower():
            return False, f"video_title echoed as subtitle: {sub!r}"

    # Topical grounding: card copy (title + headers + body) must share salient 5-char stems
    # with beat/scene narration so off-topic wrong-fact cards are deterministically blocked!
    context_blob = (
        f"{beat.spoken_text or ''} {beat.scene_narration or ''} {beat.source_snippet or ''}".strip()
    )
    if context_blob and body_fields and template_id != "code_ide_mockup":
        ctx_stems = {w[:5] for w in re.findall(r"[a-z]{4,}", context_blob.lower())}
        hdr_blob = f"{props.get('left_header') or ''} {props.get('right_header') or ''}"
        body_words = {
            w
            for w in re.findall(
                r"[a-z]{4,}", f"{hdr_blob} {' '.join(v for _, v in body_fields)}".lower()
            )
            if w not in _TEMPLATE_UI_BOILERPLATE
        }
        title_words = {
            w
            for w in re.findall(r"[a-z]{4,}", title_txt.lower())
            if w not in _TEMPLATE_UI_BOILERPLATE
        }
        body_stems = {w[:5] for w in body_words}
        all_stems = body_stems | {w[:5] for w in title_words}
        if len(body_stems) >= 8 and ctx_stems:
            body_ov = len(body_stems & ctx_stems) / len(body_stems)
            if body_ov < 0.18:
                return False, f"off-topic card copy (body stem overlap={body_ov:.2f})"
        elif len(all_stems) >= 4 and ctx_stems and not (all_stems & ctx_stems):
            return False, "off-topic card copy (zero stem overlap with beat/scene)"

    return True, ""


def build_deterministic_template_props(
    template_id: str,
    beat: PlannedBeat,
    *,
    settings: Any = None,
    video_title: str = "",
) -> dict[str, Any]:
    """Synthesize complete, grammatical, zero-fragment ``template_props`` from ``beat``'s full sentence."""
    max_chars = 120
    if settings is not None and hasattr(settings, "template_spec"):
        _, _, max_chars = settings.template_spec(template_id)

    _, _, scrub_credential_clauses = _cred_helpers()
    creator_bio = str(getattr(settings, "creator_bio", "") or "")
    scrubbed_spoken = scrub_credential_clauses(beat.spoken_text, creator_bio) or beat.spoken_text
    scrubbed_scene = (
        scrub_credential_clauses(beat.scene_narration, creator_bio) or beat.scene_narration
    )
    raw_slice = " ".join(scrubbed_spoken.split()).strip()
    full_sent = _nearest_complete_sentence(scrubbed_scene, raw_slice) or raw_slice
    line = full_sent
    clean_callout = re.sub(r"\s*·?\s*Source:.*$", "", beat.on_screen_text or "", flags=re.I).strip()
    src = (
        ""
        if (
            beat.is_affiliate_or_cta
            or beat.is_credential_beat
            or is_affiliate_or_cta_beat(line)
            or is_credential_beat_text(line, creator_bio)
        )
        else clean_verified_source(beat.visual_source, settings)
    )

    beat_headline = (
        strip_dangling_tail(clean_callout).upper()
        if (beat.shot_index == 0 and clean_callout)
        else extract_clean_headline(
            full_sent, fallback=clean_callout or video_title or "KEY MECHANISM"
        )
    )

    callout_for_nums = clean_callout if beat.shot_index == 0 else ""
    stats = _STAT_TOKEN_RE.findall(f"{line} {callout_for_nums}")
    grounded_nums = extract_beat_numbers(f"{line} {callout_for_nums}")
    nums = grounded_nums[:5]

    if template_id == "big_stat_card":
        if stats and is_valid_big_stat_value(stats[0].strip()):
            val = stats[0].strip()
        elif nums:
            n0 = nums[0]
            if "%" in line or "percent" in line.lower():
                val = f"{n0:g}%"
            elif "$" in line or "dollar" in line.lower():
                val = f"${int(n0):,}" if n0 >= 1000 else f"${n0:g}"
            elif n0 >= 1000 and n0 == int(n0):
                val = f"{int(n0):,}"
            else:
                val = f"{n0:g}"
        else:
            val = "3.2x"
        label = (
            beat_headline
            if beat_headline and beat_headline.lower() != val.lower()
            else extract_clean_headline(line, fallback="KEY METRIC")
        )
        sub_txt = clean_complete_clause(line, min(max_chars, 96))
        sublabel = sub_txt if label.lower() not in sub_txt.lower()[:28] else ""
        trend = "Measured Impact" if (stats or nums) else ""
        return validate_template_props(
            "big_stat_card",
            {
                "eyebrow": "CRITICAL SIGNAL" if beat.viewer_start < 8.0 else "VERIFIED METRIC",
                "value": val,
                "label": label,
                "sublabel": sublabel,
                "trend": trend,
                "source": src,
            },
            max_chars=max_chars,
        )

    if template_id == "evidence_card":
        pub = (src or clean_callout or "VERIFIED SOURCE BRIEF").upper()
        excerpt_body = clean_complete_clause(
            (beat.source_snippet or "").strip() or line or clean_callout or video_title,
            max_chars,
        )
        return validate_template_props(
            "evidence_card",
            {
                "publication": pub,
                "date_header": "PRIMARY RECORD",
                "excerpt": excerpt_body,
                "highlight_phrase": stats[0] if stats else clean_complete_clause(excerpt_body, 44),
                "source": src,
            },
            max_chars=max_chars,
        )

    if template_id == "split_comparison":
        parts = re.split(
            r"\b(?:versus|vs\.?|instead of|rather than|compared to|while|but|whereas)\b",
            line,
            maxsplit=1,
            flags=re.IGNORECASE,
        )
        item_cap = min(max_chars, 88)
        if len(parts) == 2 and len(parts[0].split()) >= 3 and len(parts[1].split()) >= 3:
            left_txt = clean_complete_clause(parts[0], item_cap)
            right_txt = clean_complete_clause(parts[1], item_cap)
        else:
            comma_safe_l = re.sub(r"(?<=\d),(?=\d)", "\x00COM\x00", line)
            clauses = [
                clean_complete_clause(c.replace("\x00COM\x00", ","), item_cap)
                for c in re.split(r"[.;:]|,\s+", comma_safe_l)
                if len(c.strip().split()) >= 3
            ]
            left_txt = clauses[0] if clauses else clean_complete_clause(line, item_cap)
            right_txt = (
                clauses[1]
                if len(clauses) > 1
                else clean_complete_clause(
                    clean_callout or "Structural mechanism alignment", item_cap
                )
            )
        return validate_template_props(
            "split_comparison",
            {
                "title": beat_headline,
                "left_header": "SURFACE VIEW",
                "right_header": "CORE MECHANISM",
                "left_items": [left_txt],
                "right_items": [right_txt],
                "source": src,
            },
            max_chars=max_chars,
        )

    if template_id == "rubric_checklist":
        if beat.is_comment_friction or beat.discussion_question:
            return validate_template_props(
                "rubric_checklist",
                {
                    "variant": "discussion_prompt",
                    "eyebrow": "COMMENT FRICTION // DROP YOUR TAKE",
                    "claim": clean_complete_clause(line, min(max_chars, 108)),
                    "question": beat.discussion_question or "Agree or hard disagree?",
                    "options": ["Agree", "Disagree"],
                    "source": src,
                },
                max_chars=max_chars,
            )
        raw_clauses = [
            c.strip()
            for c in re.split(r"[.;:]|,\s+(?:and|but|while|whereas|because)\s+", line)
            if len(c.strip().split()) >= 3
        ]
        if len(raw_clauses) < 2 and beat.scene_narration:
            sc_sents = [
                s.strip() for s in re.split(r"(?<=[.!?])\s+", beat.scene_narration) if s.strip()
            ]
            for s_cand in sc_sents:
                if s_cand != line and len(s_cand.split()) >= 4:
                    raw_clauses.append(s_cand)
                    if len(raw_clauses) >= 2:
                        break
        items = []
        for cl in raw_clauses[:3]:
            neg = bool(
                re.search(
                    r"\b(fail|reject|downlevel|mistake|never|wrong|miss|trap|slow|cut|risk|exposed|false)\b",
                    cl,
                    re.I,
                )
            )
            lbl = clean_complete_clause(cl, min(max_chars, 78))
            det_h = extract_clean_headline(cl, fallback="KEY FACTOR", max_words=4).title()
            items.append(
                {
                    "label": lbl,
                    "detail": det_h if det_h.lower() not in lbl.lower() else "Operational takeaway",
                    "status": "AT RISK" if neg else "VERIFIED",
                    "polarity": "negative" if neg else "positive",
                }
            )
        if len(items) == 1:
            first_neg = items[0]["polarity"] == "negative"
            alt_lbl = (
                clean_complete_clause(clean_callout, 68)
                if clean_callout and clean_callout.lower() not in items[0]["label"].lower()
                else "Direct operational impact on engineering teams"
            )
            items.append(
                {
                    "label": alt_lbl,
                    "detail": "Structural baseline",
                    "status": "VERIFIED" if first_neg else "AT RISK",
                    "polarity": "positive" if first_neg else "negative",
                }
            )
        return validate_template_props(
            "rubric_checklist",
            {
                "variant": "checklist",
                "eyebrow": "SIGNAL CHECKLIST",
                "title": beat_headline,
                "items": items,
                "source": src,
            },
            max_chars=max_chars,
        )

    if template_id == "animated_chart":
        unit = (
            "%"
            if ("%" in line or "percent" in line.lower())
            else ("ms" if (" ms" in line.lower() or "ms " in line.lower()) else "")
        )
        if len(nums) >= 2:
            bar_items = [
                {
                    "label": f"Metric {i + 1}",
                    "value": v,
                    "highlight": i == len(nums[:5]) - 1,
                }
                for i, v in enumerate(nums[:5])
            ]
            c_type = "line" if _CHART_HINT_RE.search(line) else "bar"
            if c_type == "line":
                props: dict[str, Any] = {
                    "chart_type": "line",
                    "title": beat_headline or clean_callout or "MEASURED TRAJECTORY",
                    "x_labels": [f"T{i + 1}" for i in range(len(nums[:5]))],
                    "series": [{"name": "Measured", "values": nums[:5]}],
                    "y_unit": unit,
                    "callout_label": "Latest",
                    "callout_value": stats[-1] if stats else f"{nums[-1]:g}{unit}",
                    "source": src,
                }
            else:
                props = {
                    "chart_type": "bar",
                    "title": beat_headline or clean_callout or "MAGNITUDE COMPARISON",
                    "items": bar_items,
                    "y_unit": unit,
                    "callout_label": "Key Figure",
                    "callout_value": stats[0] if stats else f"{nums[0]:g}{unit}",
                    "source": src,
                }
        elif len(nums) == 1 and unit == "%" and 0 < nums[0] < 100:
            v0 = nums[0]
            props = {
                "chart_type": "bar",
                "title": beat_headline or clean_callout or "SHARE BREAKDOWN",
                "items": [
                    {"label": "Cited Share", "value": v0, "highlight": True},
                    {"label": "Remainder", "value": round(100.0 - v0, 1), "highlight": False},
                ],
                "y_unit": "%",
                "callout_label": "Cited",
                "callout_value": f"{v0:g}%",
                "source": src,
            }
        else:
            v0 = nums[0] if nums and nums[0] >= 2.0 else 60.0
            props = {
                "chart_type": "bar",
                "title": beat_headline or clean_callout or "BENCHMARK DELTA",
                "items": [
                    {
                        "label": "Baseline",
                        "value": max(2.0, round(v0 * 0.45, 1)),
                        "highlight": False,
                    },
                    {"label": "Target", "value": max(5.0, v0), "highlight": True},
                ],
                "y_unit": unit,
                "callout_label": "Signal",
                "callout_value": stats[0] if stats else f"{v0:g}{unit}",
                "source": src,
            }
        return validate_template_props("animated_chart", props, max_chars=max_chars)

    if template_id == "architecture_flow":
        raw_parts = [
            p.strip(" ,;:-")
            for p in re.split(
                r"\b(?:then|into|before|after|which feeds|and finally|while|leading to)\b|->|;\s+",
                line,
                flags=re.I,
            )
            if len(p.strip().split()) >= 3
        ]
        if len(raw_parts) < 3 and beat.scene_narration:
            sc_sents = [
                s.strip() for s in re.split(r"(?<=[.!?])\s+", beat.scene_narration) if s.strip()
            ]
            if len(sc_sents) >= 3:
                # Center the 3-node sequence around the active sentence in scene_narration.
                cur_i = next((k for k, s in enumerate(sc_sents) if s in line or line in s), 0)
                lo = max(0, min(cur_i, len(sc_sents) - 3))
                raw_parts = sc_sents[lo : lo + 3]
        if len(raw_parts) < 3:
            clauses = [
                c.strip() for c in re.split(r"[.;:]|,\s+", line) if len(c.strip().split()) >= 3
            ]
            raw_parts = [
                clauses[0] if clauses else (clean_callout or "Initial Trigger"),
                clauses[1] if len(clauses) > 1 else clean_complete_clause(line, 68),
                clauses[2] if len(clauses) > 2 else "Downstream Structural Impact",
            ]
        nodes = []
        for i, part in enumerate(raw_parts[:5]):
            n_name = extract_clean_headline(
                part, fallback=f"STAGE {i + 1}", max_words=3, max_chars=28
            ).title()
            n_det = clean_complete_clause(part, min(max_chars, 74))
            nodes.append(
                {
                    "tag": f"STAGE {i + 1}",
                    "name": n_name,
                    "detail": n_det,
                    "highlight": i == min(len(raw_parts), 5) - 1,
                }
            )
        sub_source = (
            clean_callout
            if clean_callout and clean_callout.upper() != beat_headline
            else "Structural mechanism breakdown"
        )
        return validate_template_props(
            "architecture_flow",
            {
                "title": beat_headline,
                "subtitle": clean_complete_clause(sub_source, min(max_chars, 68)),
                "nodes": nodes,
                "source": src,
            },
            max_chars=max_chars,
        )

    # code_ide_mockup
    ident_words = [
        w
        for w in re.findall(r"[a-zA-Z_][a-zA-Z0-9_]{2,}", line)
        if w.lower() not in {"the", "and", "that", "this", "with", "from", "your", "when", "into"}
    ]
    fn_name = (ident_words[0].lower() if ident_words else "evaluate") + "_step"
    arg_name = ident_words[1].lower() if len(ident_words) > 1 else "payload"
    stat_lit = stats[0] if stats else "0.85"
    code_lines = [
        f"# {clean_complete_clause(clean_callout or line, 62)}",
        f"def {fn_name}({arg_name}: Context) -> Decision:",
        f"    signal = measure_production_trace({arg_name})",
        f"    if not signal.meets_bar():  # target: {stat_lit}",
        "        return Decision.reject(reason=signal.bottleneck)",
        "    return Decision.commit(signal)",
    ]
    return validate_template_props(
        "code_ide_mockup",
        {
            "filename": f"{fn_name}.py",
            "language": "python",
            "code_lines": code_lines,
            "highlight_lines": [3, 4],
            "side_panel_title": "RUNTIME CHECK",
            "side_panel_items": [clean_complete_clause(line, 52), f"Signal: {stat_lit}"],
            "status_text": "CHECKS VERIFIED",
            "status_tone": "pass",
            "source": src,
        },
        max_chars=max_chars,
    )


def _distinct_narrative_units(narration: str) -> list[str]:
    """Break ``narration`` into distinct spoken sentences (or major balanced clauses on very long sentences)."""
    full = " ".join((narration or "").split()).strip()
    if not full:
        return []
    raw_sentences = [
        s.strip() for s in re.split(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(\[])", full) if s.strip()
    ]
    if not raw_sentences:
        raw_sentences = [full]
    units: list[str] = []
    for sent in raw_sentences:
        if len(sent.split()) > 34:
            raw_clauses = [
                c.strip()
                for c in re.split(
                    r"(?<=[;:])\s+|,\s+(?=(?:while|but|whereas|yet|instead|allowing|forcing)\b)",
                    sent,
                )
                if c.strip()
            ]
            if len(raw_clauses) >= 2 and all(len(c.split()) >= 9 for c in raw_clauses):
                units.extend(raw_clauses)
                continue
        units.append(sent)
    return units


def _split_unit_at_clause(unit: str) -> tuple[str, str] | None:
    """Split a single narrative unit into two balanced halves at a natural clause boundary,
    never producing tiny <5-word comma stubs."""
    words = (unit or "").split()
    n = len(words)
    if n < 10:
        return None
    mid = n / 2.0
    min_side = max(5, n // 4)
    clause_leads = {
        "while",
        "but",
        "and",
        "because",
        "whereas",
        "without",
        "after",
        "before",
        "instead",
        "meaning",
        "watching",
    }
    punct_cands = [
        k for k in range(min_side, n - min_side + 1) if words[k - 1].endswith((",", ";", ":"))
    ]
    conj_cands = [k for k in range(min_side, n - min_side + 1) if words[k].lower() in clause_leads]
    cands = punct_cands or conj_cands
    cut = min(cands, key=lambda k: abs(k - mid)) if cands else (n // 2)
    return " ".join(words[:cut]), " ".join(words[cut:])


def sentence_aligned_windows(narration: str, count: int, fallback_fn: Any) -> list[str]:
    """Slice ``narration`` into ``count`` windows aligned to sentence/clause boundaries first."""
    if count <= 0:
        return []
    units = _distinct_narrative_units(narration)
    if not units:
        return list(fallback_fn(narration, count))
    if count > len(units):
        expanded = list(units)
        while len(expanded) < count:
            longest_i = max(range(len(expanded)), key=lambda i: len(expanded[i].split()))
            pair = _split_unit_at_clause(expanded[longest_i])
            if pair is None:
                return list(fallback_fn(narration, count))
            expanded[longest_i : longest_i + 1] = [pair[0], pair[1]]
        return expanded
    if count == len(units):
        return units
    total_w = max(1, sum(len(u.split()) for u in units))
    out: list[str] = []
    idx = 0
    for slot in range(count):
        rem_slots = count - slot
        rem_units = len(units) - idx
        if rem_slots == 1 or rem_units <= 1:
            out.append(" ".join(units[idx:]).strip())
            idx = len(units)
            break
        target_w = total_w / count
        bucket: list[str] = []
        cur_w = 0
        while idx < len(units) and (len(units) - idx) >= rem_slots:
            u = units[idx]
            uw = len(u.split())
            if bucket and cur_w + uw > target_w * 1.25:
                break
            bucket.append(u)
            cur_w += uw
            idx += 1
            if (len(units) - idx) < (rem_slots - 1):
                break
        if not bucket and idx < len(units):
            bucket.append(units[idx])
            idx += 1
        out.append(" ".join(bucket).strip())
    while len(out) < count:
        out.append(units[-1])
    return out[:count]


def _pick_comment_friction_shot_index(windows: list[str], discussion_question: str = "") -> int:
    """Return the shot index within a scene whose spoken slice actually asks the friction question."""
    if not windows:
        return 0
    q_words = {
        w.lower()
        for w in re.findall(r"[a-zA-Z]{4,}", discussion_question or "")
        if w.lower() not in {"this", "that", "your", "with", "from", "have", "what", "would"}
    }
    best_j = -1
    best_score = 0.0
    for j, win_text in enumerate(windows):
        txt = win_text or ""
        score = 0.0
        if "?" in txt:
            score += 5.0
        if _QUESTION_CUE_RE.search(txt):
            score += 3.5
        if q_words:
            w_set = {w.lower() for w in re.findall(r"[a-zA-Z]{4,}", txt)}
            score += 1.0 * len(q_words & w_set)
        if score > 0.0 and score >= best_score:
            best_score = score
            best_j = j
    return best_j if best_j >= 0 else (len(windows) - 1 if len(windows) > 1 else 0)


def window_audio_spans(
    windows: list[str],
    spoken_starts: list[float],
    a_start: float,
    a_end: float,
) -> list[tuple[float, float]]:
    """Map ordered spoken ``windows`` onto exact ``(start, end)`` audio spans in ``[a_start, a_end]``.

    Unlike an equal ``1/N`` slice, each boundary cuts on the ``WordTiming.start`` of that window's
    first word (proportional to word count across ``windows``), while window 0 begins at ``a_start``
    so it owns any leading scene/SFX silence. Falls back to word-count-weighted spans when
    ``spoken_starts`` has fewer entries than ``windows``.
    """
    n = len(windows)
    if n <= 0:
        return []
    span = max(0.05 * n, a_end - a_start)
    if n == 1:
        return [(a_start, a_start + span)]
    counts = [max(1, len((w or "").split())) for w in windows]
    total_w = sum(counts) or n

    if len(spoken_starts) >= n and a_end > a_start:
        edges = [a_start]
        cum = 0
        w_len = len(spoken_starts)
        for j in range(1, n):
            cum += counts[j - 1]
            idx = round(cum * w_len / total_w)
            idx = max(j, min(w_len - (n - j), idx))
            edges.append(float(spoken_starts[idx]))
        edges.append(a_end)
        if all(edges[j + 1] - edges[j] > 0.05 for j in range(n)):
            return [(edges[j], edges[j + 1]) for j in range(n)]

    lead = 0.0
    if spoken_starts and float(spoken_starts[0]) > a_start:
        cand_lead = float(spoken_starts[0]) - a_start
        if cand_lead < span - 0.05 * n:
            lead = cand_lead
    speech_span = span - lead
    spans: list[tuple[float, float]] = []
    cur = a_start
    for j, c in enumerate(counts):
        dur = (lead if j == 0 else 0.0) + speech_span * (c / total_w)
        nxt = a_end if j == n - 1 else cur + dur
        spans.append((cur, nxt))
        cur = nxt
    return spans


def _resolve_scene_source_snippet(scene: Any, vis_src: str, brief: Any, research: Any) -> str:
    """Lookup the fetched source snippet backing ``scene`` strictly by URL/domain + topical overlap.

    ``scene.fact_ref`` indexes the orchestrator's ephemeral augmented list (``creator + research +
    filtered_brief``), NOT raw ``data_brief.json[fact_ref]`` on disk — indexing ``brief.key_facts``
    directly without verifying ``source_url`` pulls unrelated search rows onto ``evidence_card`` and
    ``author_motion_graphics_props``.
    """
    src_url = str(getattr(scene, "source_url", None) or "").strip().lower().rstrip("/")
    src_low = (vis_src or "").strip().lower().removeprefix("www.")
    narr_toks = _salient_tokens(getattr(scene, "narration", "") or "")
    candidates: list[tuple[int, str]] = []

    for pt in list(getattr(research, "points", None) or []):
        pt_url = str(getattr(pt, "source_url", "") or "").strip().lower().rstrip("/")
        if (src_url and pt_url == src_url) or (not src_url and src_low and src_low in pt_url):
            parts = [
                str(getattr(pt, "point", "") or "").strip(),
                str(getattr(pt, "evidence", "") or "").strip(),
            ]
            joined = " ".join(p for p in parts if p).strip()
            if joined:
                ov = len(narr_toks & _salient_tokens(joined)) if narr_toks else 2
                candidates.append((ov + (5 if src_url and pt_url == src_url else 0), joined))

    key_facts = list(getattr(brief, "key_facts", None) or [])
    for idx, kf in enumerate(key_facts):
        cit = getattr(kf, "citation", None)
        kf_url = str(getattr(cit, "url", None) or "").strip().lower().rstrip("/")
        kf_src = str(getattr(cit, "source", None) or "").strip().lower()
        snip = str(getattr(cit, "snippet", "") or getattr(kf, "statement", "") or "").strip()
        if not snip:
            continue
        url_match = bool(src_url and kf_url and kf_url == src_url)
        dom_match = bool(not src_url and src_low and (src_low in kf_url or src_low == kf_src))
        ref_match = bool(
            not src_url
            and not src_low
            and isinstance(getattr(scene, "fact_ref", None), int)
            and idx == scene.fact_ref
        )
        if url_match or dom_match or ref_match:
            ov = len(narr_toks & _salient_tokens(snip)) if narr_toks else 2
            if ov >= 1 or not narr_toks:
                candidates.append((ov + (4 if url_match else 0), snip))

    if not candidates:
        return ""
    candidates.sort(key=lambda pair: pair[0], reverse=True)
    return candidates[0][1]


def _beat_earns_source_badge(
    spoken_text: str,
    scene_source: str,
    source_snippet: str,
    *,
    is_plug: bool,
    badges_in_scene: int,
) -> bool:
    """Bind ``SOURCE //`` strictly at the beat level (default empty, never inherited across whole scene)."""
    if not scene_source or is_plug or badges_in_scene >= 2:
        return False
    txt = spoken_text or ""
    if extract_beat_numbers(txt) or _STAT_TOKEN_RE.search(txt) or _SPELLED_STAT_RE.search(txt):
        return True
    if _CITATION_HINT_RE.search(txt) or '"' in txt or "\u201c" in txt:
        return True
    if source_snippet:
        return len(_salient_tokens(txt) & _salient_tokens(source_snippet)) >= 2
    return False


def _merge_pure_credential_windows(windows: list[str], creator_bio: str = "") -> list[str]:
    """Merge any standalone pure-credential sentence window into an adjacent technical window so
    personal credentials are never isolated onto their own visual shot."""
    if len(windows) <= 1:
        return windows
    _, _, scrub_credential_clauses = _cred_helpers()
    merged: list[str] = []
    carry = ""
    for w in windows:
        is_pure_cred = is_credential_beat_text(w, creator_bio) and not scrub_credential_clauses(
            w, creator_bio
        )
        if is_pure_cred:
            if merged:
                merged[-1] = f"{merged[-1]} {w}".strip()
            else:
                carry = f"{carry} {w}".strip() if carry else w
        else:
            merged.append(f"{carry} {w}".strip() if carry else w)
            carry = ""
    if carry:
        if merged:
            merged[-1] = f"{merged[-1]} {carry}".strip()
        else:
            merged.append(carry)
    return merged or windows


def _refine_scene_beat_spans(
    windows: list[str],
    queries: list[str],
    spoken_starts: list[float],
    a_start: float,
    a_end: float,
    *,
    min_viewer_dur: float,
    max_viewer_dur: float,
    speed: float,
    creator_bio: str,
    narration_windows_fn: Any,
) -> list[tuple[str, str, tuple[float, float]]]:
    """Enforce both the ``max_template_duration_sec`` ceiling and ``min_template_duration_sec`` hold
    floor across a scene's planned windows so zero 1-3s micro-cards ever flash past the viewer."""
    _, _, scrub_credential_clauses = _cred_helpers()
    base_spans = window_audio_spans(windows, spoken_starts, a_start, a_end)

    # Pass 1: Split any beat exceeding max_viewer_dur when it has enough words to divide cleanly.
    items: list[tuple[str, str, tuple[float, float]]] = []
    for w, q, (s0, s1) in zip(windows, queries, base_spans, strict=False):
        bd_v = max(0.05, (s1 - s0) / speed)
        sub_count = (
            math.ceil(bd_v / max_viewer_dur)
            if (bd_v > max_viewer_dur + 0.35 and len((w or "").split()) >= 8)
            else 1
        )
        sub_wins = (
            _merge_pure_credential_windows(
                sentence_aligned_windows(w, sub_count, narration_windows_fn),
                creator_bio,
            )
            if sub_count > 1
            else [w]
        )
        win_spoken = [t for t in spoken_starts if s0 <= t < s1]
        sub_spans = (
            window_audio_spans(sub_wins, win_spoken, s0, s1) if len(sub_wins) > 1 else [(s0, s1)]
        )
        for s_i, (sw, sp) in enumerate(zip(sub_wins, sub_spans, strict=False)):
            scrub_sw = scrub_credential_clauses(sw, creator_bio) or sw
            sub_q = q if s_i == 0 else (clamp_words(scrub_sw, 4, 48) or q)
            items.append((sw, sub_q, sp))

    # Pass 2: Merge any beat shorter than min_viewer_dur into its shorter adjacent neighbor
    # (rebalancing into two even halves if merging a <4s micro-beat exceeds max_viewer_dur).
    changed = True
    while changed and len(items) > 1:
        changed = False
        short_cands = [
            ((sp[1] - sp[0]) / speed, idx)
            for idx, (_, _, sp) in enumerate(items)
            if (sp[1] - sp[0]) / speed < min_viewer_dur - 0.05
        ]
        if not short_cands:
            break
        short_cands.sort()
        for v_dur, idx in short_cands:
            neighbors: list[tuple[float, int, str]] = []
            if idx > 0:
                prev_v = (items[idx - 1][2][1] - items[idx - 1][2][0]) / speed
                neighbors.append((prev_v, idx - 1, "prev"))
            if idx + 1 < len(items):
                next_v = (items[idx + 1][2][1] - items[idx + 1][2][0]) / speed
                neighbors.append((next_v, idx + 1, "next"))
            neighbors.sort(key=lambda x: x[0])
            merged_here = False
            for nb_v, nb_idx, side in neighbors:
                lo_i, hi_i = (nb_idx, idx) if side == "prev" else (idx, nb_idx)
                comb_txt = f"{items[lo_i][0]} {items[hi_i][0]}".strip()
                comb_span = (items[lo_i][2][0], items[hi_i][2][1])
                comb_v = v_dur + nb_v
                # Prefer the longer beat's query so a tiny 3-word fragment doesn't overwrite a rich query.
                dom_q = items[nb_idx][1] if nb_v >= v_dur else items[idx][1]
                if comb_v <= max_viewer_dur + 0.20:
                    items[lo_i : hi_i + 1] = [(comb_txt, dom_q, comb_span)]
                    merged_here = True
                    changed = True
                    break
                # Short beat sitting beside a long neighbor: merge and rebalance into 2 even halves!
                if len(comb_txt.split()) >= 10:
                    pair_wins = narration_windows_fn(comb_txt, 2)
                    pair_spoken = [t for t in spoken_starts if comb_span[0] <= t < comb_span[1]]
                    pair_spans = window_audio_spans(
                        pair_wins, pair_spoken, comb_span[0], comb_span[1]
                    )
                    if len(pair_spans) == 2:
                        d0 = (pair_spans[0][1] - pair_spans[0][0]) / speed
                        d1 = (pair_spans[1][1] - pair_spans[1][0]) / speed
                        if min(d0, d1) > v_dur + 0.6 and max(d0, d1) <= max_viewer_dur + 0.25:
                            q0 = items[lo_i][1] or dom_q
                            q1 = items[hi_i][1] or dom_q
                            items[lo_i : hi_i + 1] = [
                                (pair_wins[0], q0, pair_spans[0]),
                                (pair_wins[1], q1, pair_spans[1]),
                            ]
                            merged_here = True
                            changed = True
                            break
            if merged_here:
                break

    return items


def build_planned_beats(
    script: Any,
    voiceover: Any,
    settings: Any,
    *,
    narration_windows_fn: Any,
    cut_pace_fn: Any,
    broll_enabled: bool = True,
    brief: Any = None,
    research: Any = None,
) -> list[PlannedBeat]:
    """Slice ``script.scenes`` into viewer-clock-aligned ``PlannedBeat`` records."""
    _, _, scrub_credential_clauses = _cred_helpers()
    speed = max(0.25, float(getattr(settings, "video_speed", 1.0) or 1.0))
    open_peak = float(getattr(settings, "opening_peak_window_sec", 30.0))
    open_min = float(getattr(settings, "opening_beat_min_sec", 5.0))
    open_max = float(getattr(settings, "opening_beat_max_sec", 8.0))
    open_mid = max(2.5, 0.5 * (open_min + open_max))
    max_tpl_dur = max(2.5, float(getattr(settings, "max_template_duration_sec", 12.5) or 12.5))
    raw_min_tpl = float(getattr(settings, "min_template_duration_sec", 6.0) or 6.0)
    min_tpl_dur = min(max(2.0, raw_min_tpl), max_tpl_dur * 0.62)
    prog_on = bool(getattr(settings, "enable_programmatic_graphics", True))
    is_short = bool(getattr(settings, "is_short", False))

    timing_by_scene = {
        st.scene_index: st for st in (getattr(voiceover, "scene_timings", None) or [])
    }
    word_timings = list(getattr(voiceover, "word_timings", None) or [])
    affiliate_mentions: list[str] = []
    for lk in list(getattr(script, "affiliate_links", None) or []):
        if isinstance(lk, dict):
            for k in ("mention", "label"):
                v = str(lk.get(k) or "").strip()
                if v and v.lower() != "recommended book (amazon)":
                    affiliate_mentions.append(v)

    planned: list[PlannedBeat] = []
    cursor_fallback = 0.0
    g_idx = 0

    creator_bio = str(getattr(settings, "creator_bio", "") or "").strip()
    ordered_scenes = sorted(script.scenes, key=lambda s: s.index)
    last_scene_idx = ordered_scenes[-1].index if ordered_scenes else -1

    for scene in ordered_scenes:
        st = timing_by_scene.get(scene.index)
        if st is not None:
            a_start, a_end = float(st.start), float(st.end)
        else:
            est_dur = max(3.0, len((scene.narration or "").split()) / 2.5)
            a_start, a_end = cursor_fallback, cursor_fallback + est_dur
            cursor_fallback = a_end

        a_dur = max(0.2, a_end - a_start)
        v_start = a_start / speed
        v_end = a_end / speed
        v_dur = max(0.2, v_end - v_start)

        raw_beats = [k.strip() for k in (scene.b_roll_keywords or []) if k and k.strip()]
        clean_scene_narration = scrub_credential_clauses(scene.narration or "", creator_bio) or (
            scene.narration or ""
        )
        units = _distinct_narrative_units(clean_scene_narration)
        hold_floor = math.ceil(v_dur / max_tpl_dur) if (prog_on and not is_short) else 1

        if prog_on and not is_short and v_start < open_peak:
            in_peak = max(0.0, min(v_end, open_peak) - v_start)
            past_peak = max(0.0, v_end - max(v_start, open_peak))
            desired_peak = round(in_peak / max(open_mid, 5.0))
            tail_target = max(min_tpl_dur, min(max_tpl_dur * 0.80, 9.5))
            tail_shots = round(past_peak / tail_target) if past_peak > 2.5 else 0
            unit_cap = max(len(units), hold_floor, 1)
            n_shots = max(hold_floor, min(10, unit_cap, max(1, desired_peak + tail_shots)))
            scene_min_hold = min(open_min, max_tpl_dur * 0.58)
        elif prog_on and not is_short:
            pace = cut_pace_fn(getattr(scene, "cut", None))
            target_beat_v = max(min_tpl_dur, 8.5 * max(0.85, min(pace, 1.25)))
            pace_shots = max(1, round(v_dur / target_beat_v))
            unit_cap = max(len(units), hold_floor, 1)
            n_shots = max(hold_floor, min(12, unit_cap, max(hold_floor, pace_shots)))
            scene_min_hold = min_tpl_dur
        elif broll_enabled and raw_beats:
            pace = cut_pace_fn(getattr(scene, "cut", None))
            pace_cap = max(1, int(a_dur // (2.0 * pace)) or 1)
            n_shots = max(
                1,
                min(max(len(raw_beats), hold_floor, 1), pace_cap, 20),
            )
            scene_min_hold = 0.0
        else:
            n_shots = 1
            scene_min_hold = 0.0

        windows = _merge_pure_credential_windows(
            sentence_aligned_windows(scene.narration or "", n_shots, narration_windows_fn),
            creator_bio,
        )
        n_shots = len(windows)
        padded_queries: list[str] = []
        for j in range(n_shots):
            if j < len(raw_beats):
                padded_queries.append(raw_beats[j])
            elif raw_beats:
                padded_queries.append(raw_beats[j % len(raw_beats)])
            else:
                scrub_w = scrub_credential_clauses(windows[j], creator_bio) or windows[j]
                padded_queries.append(clamp_words(scrub_w, 4, 48))

        spoken_starts = [float(w.start) for w in word_timings if a_start <= w.start < a_end]
        if prog_on and not is_short:
            beat_tuples = _refine_scene_beat_spans(
                windows,
                padded_queries,
                spoken_starts,
                a_start,
                a_end,
                min_viewer_dur=scene_min_hold,
                max_viewer_dur=max_tpl_dur,
                speed=speed,
                creator_bio=creator_bio,
                narration_windows_fn=narration_windows_fn,
            )
        else:
            win_spans = window_audio_spans(windows, spoken_starts, a_start, a_end)
            beat_tuples = list(zip(windows, padded_queries, win_spans, strict=False))

        raw_vsrc = (getattr(scene, "visual_source", None) or "").strip() or source_only(
            scene.on_screen_text or ""
        ).replace("Source:", "").strip()
        vis_src = clean_verified_source(raw_vsrc, settings)
        # Never carry a leftover source badge onto a stat-free final outro scene.
        if (
            scene.index == last_scene_idx
            and len(ordered_scenes) > 1
            and not extract_beat_numbers(scene.narration or "")
        ):
            vis_src = ""
        scene_snippet = _resolve_scene_source_snippet(scene, vis_src, brief, research)
        is_cf = bool(getattr(scene, "is_comment_friction", False))
        disc_q = (getattr(scene, "discussion_question", None) or "").strip()
        final_windows = [bt[0] for bt in beat_tuples]
        cf_shot_idx = _pick_comment_friction_shot_index(final_windows, disc_q) if is_cf else -1

        badges_in_scene = 0
        for shot_counter, (sub_txt, b_query, (cur_a, nxt_a)) in enumerate(beat_tuples):
            actual_da = max(0.05, nxt_a - cur_a)
            beat_is_cred = is_credential_beat_text(sub_txt, creator_bio)
            beat_is_cf = bool(is_cf and shot_counter == cf_shot_idx and not beat_is_cred)
            beat_is_plug = is_affiliate_or_cta_beat(sub_txt, affiliate_mentions)
            scrubbed_sub = scrub_credential_clauses(sub_txt, creator_bio) or sub_txt
            earns_src = _beat_earns_source_badge(
                scrubbed_sub,
                vis_src,
                scene_snippet,
                is_plug=(beat_is_plug or beat_is_cred),
                badges_in_scene=badges_in_scene,
            )
            beat_vsrc = vis_src if earns_src else ""
            if earns_src:
                badges_in_scene += 1
            planned.append(
                PlannedBeat(
                    global_index=g_idx,
                    scene_index=scene.index,
                    shot_index=shot_counter,
                    audio_start=round(cur_a, 4),
                    audio_end=round(nxt_a, 4),
                    audio_duration=round(actual_da, 4),
                    viewer_start=round(cur_a / speed, 4),
                    scene_narration=clean_scene_narration,
                    viewer_end=round(nxt_a / speed, 4),
                    viewer_duration=round(actual_da / speed, 4),
                    spoken_text=sub_txt,
                    beat_query=b_query,
                    on_screen_text=scene.on_screen_text or "",
                    visual_source=beat_vsrc,
                    source_snippet=scene_snippet if beat_vsrc else "",
                    is_affiliate_or_cta=beat_is_plug,
                    is_credential_beat=beat_is_cred,
                    is_comment_friction=beat_is_cf,
                    discussion_question=disc_q if beat_is_cf else "",
                    fact_ref=scene.fact_ref if beat_vsrc else None,
                )
            )
            g_idx += 1

    return planned


def route_visual_storyboard(
    beats: list[PlannedBeat],
    settings: Any,
    *,
    broll_Lookup_fn: Any = None,
    video_title: str = "",
) -> list[PlannedBeat]:
    """Deterministically route ``beats`` across the 3 visual tiers."""
    if not beats:
        return beats

    prog_enabled = bool(getattr(settings, "enable_programmatic_graphics", True)) and bool(
        getattr(settings, "enabled_motion_templates", True)
    )
    silent_win = float(getattr(settings, "silent_preview_window_sec", 8.0))
    open_win = float(getattr(settings, "opening_peak_window_sec", 30.0))
    ban_kb_open = bool(getattr(settings, "ban_ken_burns_in_opening", True))
    ban_gen_broll_open = bool(getattr(settings, "ban_generic_broll_in_opening", True))
    anchor_min = float(getattr(settings, "programmatic_anchor_min_sec", 45.0))
    anchor_max = float(getattr(settings, "programmatic_anchor_max_sec", 60.0))
    min_ratio = float(getattr(settings, "min_programmatic_ratio", 0.20))
    target_ratio = float(getattr(settings, "target_programmatic_ratio", 0.30))
    max_ratio = float(getattr(settings, "max_programmatic_ratio", 0.45))

    _, _, scrub_credential_clauses = _cred_helpers()
    creator_bio = str(getattr(settings, "creator_bio", "") or "").strip()
    # Pass 1: evaluate B-roll candidates & raw override flags per beat.
    for b in beats:
        if not b.is_credential_beat and is_credential_beat_text(b.spoken_text, creator_bio):
            b.is_credential_beat = True
        ov, pref = classify_beat_override(b, settings)
        b.override_to_graphic = ov and prog_enabled and not b.is_credential_beat
        b.preferred_template = "" if b.is_credential_beat else pref
        if broll_Lookup_fn is not None:
            in_opening = prog_enabled and (b.viewer_start < open_win)
            match_spoken = scrub_credential_clauses(b.spoken_text, creator_bio) or b.spoken_text
            if (
                in_opening
                and ban_gen_broll_open
                and is_generic_broll_query(b.beat_query, match_spoken)
            ):
                b.broll_url = None
                b.broll_score = 0.0
            else:
                res = broll_Lookup_fn(b, ultra_strict=(in_opening and not b.is_credential_beat))
                if isinstance(res, tuple):
                    b.broll_url, b.broll_score = res
                else:
                    b.broll_url = res
                    b.broll_score = 0.85 if res else 0.0

    if not prog_enabled:
        for b in beats:
            b.visual_type = "broll" if b.broll_url else "ai_image"
        _assign_shot_types(beats, settings)
        return beats

    n = len(beats)
    locked_graphic: set[int] = set()

    # Pass 2: Hard-lock Silent Inline Preview (0:00-0:08) and Opening Peak Window (0:00-0:30),
    # while NEVER allowing any credential beat to become a slide.
    for idx, b in enumerate(beats):
        if b.is_credential_beat and idx > 0:
            b.visual_type = "broll" if b.broll_url else "ai_image"
            b.anchor_reason = ""
            b.preferred_template = ""
        elif idx == 0 or (b.viewer_start < silent_win and not b.is_credential_beat):
            b.visual_type = "programmatic_graphic"
            b.anchor_reason = "silent_preview"
            if not b.preferred_template or b.preferred_template not in HOOK_TEMPLATES:
                b.preferred_template = (
                    "big_stat_card" if beat_supports_big_stat_card(b) else "split_comparison"
                )
            locked_graphic.add(idx)
        elif b.viewer_start < open_win:
            if b.override_to_graphic:
                b.visual_type = "programmatic_graphic"
                b.anchor_reason = "opening_peak"
            elif b.broll_url:
                b.visual_type = "broll"
            elif ban_kb_open:
                b.visual_type = "programmatic_graphic"
                b.anchor_reason = "opening_peak"
                b.preferred_template = b.preferred_template or "split_comparison"
                locked_graphic.add(idx)
            else:
                b.visual_type = "ai_image"
        else:
            if b.override_to_graphic:
                b.visual_type = "programmatic_graphic"
                b.anchor_reason = "comment_friction" if b.is_comment_friction else "data_override"
                if b.is_comment_friction:
                    locked_graphic.add(idx)
            elif b.broll_url:
                b.visual_type = "broll"
            else:
                b.visual_type = "ai_image"

    # Pass 3: Enforce periodic anchors every 45-60s across the ENTIRE timeline (no 0:31 cliff),
    # strictly skipping personal credential beats.
    def _ensure_periodic_anchors() -> None:
        last_anchor_end = 0.0
        for idx, b in enumerate(beats):
            if b.visual_type == "programmatic_graphic":
                last_anchor_end = b.viewer_end
                continue
            gap = b.viewer_end - last_anchor_end
            if gap >= anchor_min:
                best_i = -1 if (b.is_credential_beat or b.is_affiliate_or_cta) else idx
                for probe_i in range(idx, n):
                    if beats[probe_i].viewer_start - last_anchor_end > anchor_max:
                        break
                    if beats[probe_i].visual_type == "programmatic_graphic":
                        best_i = -1
                        last_anchor_end = beats[probe_i].viewer_end
                        break
                    if beats[probe_i].is_credential_beat or beats[probe_i].is_affiliate_or_cta:
                        continue
                    if beats[probe_i].override_to_graphic or not beats[probe_i].broll_url:
                        best_i = probe_i
                        break
                    if best_i < 0:
                        best_i = probe_i
                if best_i >= 0:
                    target_b = beats[best_i]
                    target_b.visual_type = "programmatic_graphic"
                    target_b.anchor_reason = target_b.anchor_reason or "periodic_anchor"
                    default_anchor_tpl = (
                        "evidence_card"
                        if beat_supports_evidence_card(target_b, settings)
                        else "architecture_flow"
                    )
                    target_b.preferred_template = target_b.preferred_template or default_anchor_tpl
                    locked_graphic.add(best_i)
                    last_anchor_end = target_b.viewer_end

    _ensure_periodic_anchors()

    def _can_demote(cand_idx: int) -> bool:
        if cand_idx in locked_graphic:
            return False
        cb = beats[cand_idx]
        if cb.viewer_start < open_win and ban_kb_open and not cb.broll_url:
            return False
        prev_end = 0.0
        for k, kb in enumerate(beats):
            is_g = (k != cand_idx) and (kb.visual_type == "programmatic_graphic")
            if is_g:
                if kb.viewer_start - prev_end > anchor_max:
                    return False
                prev_end = kb.viewer_end
        total_end = beats[-1].viewer_end
        return total_end - prev_end <= anchor_max

    def _prog_count() -> int:
        return sum(1 for b in beats if b.visual_type == "programmatic_graphic")

    min_count = max(1, math.ceil(min_ratio * n))
    max_count = max(min_count, math.floor(max_ratio * n))
    target_count = max(min_count, min(max_count, round(target_ratio * n)))

    max_consec = max(1, int(getattr(settings, "max_consecutive_graphics", 2) or 2))

    def _would_exceed_streak(cand_idx: int) -> bool:
        if beats[cand_idx].viewer_start < open_win:
            return False
        streak = 1
        left = cand_idx - 1
        while left >= 0 and beats[left].visual_type == "programmatic_graphic":
            streak += 1
            left -= 1
        right = cand_idx + 1
        while right < n and beats[right].visual_type == "programmatic_graphic":
            streak += 1
            right += 1
        return streak > max_consec

    if _prog_count() > max_count:
        demotable = [
            idx
            for idx in range(n - 1, 0, -1)
            if beats[idx].visual_type == "programmatic_graphic" and _can_demote(idx)
        ]
        demotable.sort(
            key=lambda i: (
                0 if beats[i].broll_url else 1,
                0 if beats[i].viewer_start >= open_win else 1,
                -i,
            )
        )
        for idx in demotable:
            if _prog_count() <= max_count:
                break
            if _can_demote(idx):
                beats[idx].visual_type = "broll" if beats[idx].broll_url else "ai_image"
                beats[idx].anchor_reason = ""

    # Break >max_consecutive_graphics back-to-back card streaks after 0:30 so cards alternate
    # with editorial stills / B-roll rather than firing wall-to-wall.
    if n >= 6:
        streak = 0
        for idx, b in enumerate(beats):
            if b.visual_type != "programmatic_graphic":
                streak = 0
                continue
            if b.viewer_start < open_win:
                streak = 1
                continue
            streak += 1
            if streak > max_consec and _prog_count() > min_count and _can_demote(idx):
                b.visual_type = "broll" if b.broll_url else "ai_image"
                b.anchor_reason = ""
                streak = 0

    if _prog_count() < target_count:
        promotable = [
            idx
            for idx, b in enumerate(beats)
            if b.visual_type != "programmatic_graphic"
            and not b.is_affiliate_or_cta
            and not b.is_credential_beat
        ]
        promotable.sort(
            key=lambda i: (
                0 if beats[i].visual_type == "ai_image" else 1,
                0 if beats[i].viewer_start < open_win else 1,
                i,
            )
        )
        for allow_streak in (False, True):
            for idx in promotable:
                if _prog_count() >= target_count:
                    break
                if beats[idx].visual_type == "programmatic_graphic":
                    continue
                if not allow_streak and _would_exceed_streak(idx):
                    continue
                beats[idx].visual_type = "programmatic_graphic"
                beats[idx].anchor_reason = beats[idx].anchor_reason or "ratio_fill"
                beats[idx].preferred_template = beats[idx].preferred_template or "split_comparison"

    # Pass 5: Assign concrete enabled templates + validated props to all programmatic_graphic beats.
    prev_tpl: str | None = None
    usage: dict[str, int] = {}
    for idx, b in enumerate(beats):
        if b.is_credential_beat and idx > 0:
            b.visual_type = "broll" if b.broll_url else "ai_image"
            b.template_id = None
            b.template_props = None
            continue
        if b.visual_type != "programmatic_graphic":
            b.template_id = None
            b.template_props = None
            continue
        disallowed = disallowed_templates_for_beat(b, settings)
        subset = HOOK_TEMPLATES if idx == 0 else None
        if b.is_comment_friction:
            subset = ("rubric_checklist",)
            disallowed = ()
        pref = b.preferred_template or (
            "big_stat_card" if "big_stat_card" not in disallowed else "split_comparison"
        )
        if pref in disallowed:
            pref = (
                "split_comparison"
                if _COMPARE_HINT_RE.search(b.spoken_text or "")
                else "architecture_flow"
            )
        tid = pick_enabled_template(
            pref,
            settings,
            previous_template=prev_tpl,
            allowed_subset=subset,
            usage_counts=usage,
            disallowed=disallowed,
        )
        if tid is None:
            b.visual_type = "broll" if b.broll_url else "ai_image"
            continue
        b.template_id = tid
        b.template_props = build_deterministic_template_props(
            tid, b, settings=settings, video_title=video_title
        )
        usage[tid] = usage.get(tid, 0) + 1
        prev_tpl = tid

    _assign_shot_types(beats, settings)
    return beats


def can_redirect_beat_to_graphic(beats: list[PlannedBeat], cand_idx: int, settings: Any) -> bool:
    """True when promoting ``beats[cand_idx]`` from ``ai_image`` to ``programmatic_graphic``
    respects ``max_programmatic_ratio``, ``max_consecutive_graphics``, and credential/CTA bans."""
    if cand_idx < 0 or cand_idx >= len(beats):
        return False
    b = beats[cand_idx]
    creator_bio = str(getattr(settings, "creator_bio", "") or "").strip()
    if (
        b.is_credential_beat
        or b.is_affiliate_or_cta
        or is_credential_beat_text(b.spoken_text, creator_bio)
        or is_affiliate_or_cta_beat(b.spoken_text)
    ):
        return False
    n = len(beats)
    if n >= 6:
        max_ratio = float(getattr(settings, "max_programmatic_ratio", 0.45))
        max_allowed = max(1, math.floor(max_ratio * n))
        prog_count = sum(1 for x in beats if x.visual_type == "programmatic_graphic")
        if prog_count >= max_allowed:
            return False
        open_win = float(getattr(settings, "opening_peak_window_sec", 30.0))
        max_consec = max(1, int(getattr(settings, "max_consecutive_graphics", 2) or 2))
        if b.viewer_start >= open_win:
            streak = 1
            left = cand_idx - 1
            while left >= 0 and beats[left].visual_type == "programmatic_graphic":
                streak += 1
                left -= 1
            right = cand_idx + 1
            while right < n and beats[right].visual_type == "programmatic_graphic":
                streak += 1
                right += 1
            if streak > max_consec:
                return False
    return True


def _assign_shot_types(beats: list[PlannedBeat], settings: Any) -> None:
    """Rotate camera framing across consecutive AI-image beats."""
    rotate = bool(getattr(settings, "enforce_shot_type_rotation", True))
    ai_counter = 0
    for b in beats:
        if b.visual_type == "ai_image":
            b.shot_type = (
                SHOT_TYPE_CYCLE[ai_counter % len(SHOT_TYPE_CYCLE)] if rotate else "wide_environment"
            )
            ai_counter += 1
        else:
            b.shot_type = ""


def author_motion_graphics_props(
    beats: list[PlannedBeat],
    settings: Any,
    llm_provider: Any,
    *,
    video_title: str = "",
    niche: str = "",
    skip_indices: set[int] | None = None,
) -> int:
    """Populate crisp, complete, executive-grade ``template_props`` via batched LIGHT-tier LLM calls."""
    if llm_provider is None:
        return 0
    _, _, scrub_credential_clauses = _cred_helpers()
    creator_bio = str(getattr(settings, "creator_bio", "") or "").strip()
    skip = skip_indices or set()
    targets = [
        b
        for b in beats
        if b.visual_type == "programmatic_graphic"
        and b.template_id
        and not b.is_credential_beat
        and b.global_index not in skip
    ]
    if not targets:
        return 0

    from ..prompts import load_prompt, render_prompt
    from ..providers.base import extract_json
    from ..providers.tiering import TaskTier, select_model

    model = select_model(settings, TaskTier.LIGHT, fallback=settings.generator_model)
    by_global = {b.global_index: b for b in targets}
    enriched = 0

    batch_size = 14
    for start in range(0, len(targets), batch_size):
        chunk = targets[start : start + batch_size]
        payload = [
            {
                "global_index": b.global_index,
                "template_id": b.template_id,
                "spoken_text": scrub_credential_clauses(b.spoken_text, creator_bio)
                or b.spoken_text,
                "scene_narration": scrub_credential_clauses(b.scene_narration, creator_bio)
                or b.scene_narration,
                "visual_source": "" if b.is_affiliate_or_cta else b.visual_source,
                "source_snippet": "" if b.is_affiliate_or_cta else b.source_snippet,
                "is_comment_friction": b.is_comment_friction,
                "discussion_question": b.discussion_question,
            }
            for b in chunk
        ]
        try:
            system = render_prompt(
                load_prompt("motion_graphics_director.system"),
                title=video_title or "",
                niche=niche or getattr(settings, "target_niche", "") or "",
                beats_json=json.dumps(payload, ensure_ascii=False, indent=2),
            )
            resp = llm_provider.complete(
                "Return ONLY the JSON object for these graphics beats now.",
                system=system,
                temperature=0.35,
                max_tokens=settings.llm_max_tokens,
                model=model,
            )
            try:
                parsed = json.loads(resp.text.strip())
            except json.JSONDecodeError:
                parsed = json.loads(extract_json(resp.text))
            items = parsed.get("graphics") if isinstance(parsed, dict) else parsed
            if not isinstance(items, list):
                continue
            for entry in items:
                if not isinstance(entry, dict):
                    continue
                g_id = entry.get("global_index")
                raw_props = entry.get("props")
                if (
                    not isinstance(g_id, int)
                    or g_id not in by_global
                    or not isinstance(raw_props, dict)
                ):
                    continue
                target_b = by_global[g_id]
                tid = target_b.template_id
                if not tid:
                    continue
                # Preserve mandatory comment-friction variant & question if flagged.
                if target_b.is_comment_friction and tid == "rubric_checklist":
                    raw_props = {
                        **raw_props,
                        "variant": "discussion_prompt",
                        "question": raw_props.get("question") or target_b.discussion_question,
                    }
                # Deterministic provenance lock: `source` may ONLY show a verified beat source,
                # never an LLM-invented report/matrix name on analytical beats.
                verified_src = clean_verified_source(target_b.visual_source, settings)
                raw_props = {**raw_props, "source": verified_src}
                max_c = 120
                if hasattr(settings, "template_spec"):
                    _, _, max_c = settings.template_spec(tid)
                validated = validate_template_props(tid, raw_props, max_chars=max_c)
                ok_copy, _ = is_valid_graphic_copy(
                    tid,
                    validated,
                    target_b,
                    video_title=video_title,
                    creator_bio=creator_bio,
                )
                if ok_copy:
                    target_b.template_props = validated
                    enriched += 1
        except Exception:
            continue

    return enriched
