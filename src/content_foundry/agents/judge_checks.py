"""Deterministic rubric checks + heuristics for the Judge (Ch. 9.3a, 9.4)."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

from ..models import DataBrief, Script
from ..safeguards.grounding import extract_stats

GENERIC_PHRASES = (
    "network more",
    "update your resume",
    "work hard",
    "stay positive",
    "be yourself",
    "follow your passion",
    "just apply",
    "believe in yourself",
    "hustle",
    "think outside the box",
)
_CAP_TERM_RE = re.compile(r"\b[A-Z][a-zA-Z]{2,}\b")
_STEP_CUE_RE = re.compile(r"\b(step|first|second|third|next|then|start by|do this|try|use)\b", re.I)
_NONOBVIOUS_RE = re.compile(
    r"\b(counterintuitive|surprising|actually|contrary|reframe|hidden|overlooked|myth)\b", re.I
)
_ENGAGE_RE = re.compile(
    r"\b(you|your|imagine|picture|here'?s|but|because|so|why|secret|mistake|nobody|"
    r"everyone|everybody|truth|actually|really|what if)\b",
    re.I,
)
_WIT_RE = re.compile(
    r"\b(like|imagine|basically|literally|honestly|apparently|meanwhile|turns out|"
    r"plot twist|spoiler|newsflash|surprise|as if|picture this)\b",
    re.I,
)


def all_text(script: Script) -> str:
    return script.hook + " " + " ".join(s.narration for s in script.scenes)


def generic_hits(script: Script) -> int:
    text = all_text(script).lower()
    return sum(text.count(phrase) for phrase in GENERIC_PHRASES)


def specificity_score(script: Script) -> float:
    text = all_text(script)
    stats = _stat_count(text)
    proper = len(_CAP_TERM_RE.findall(text))
    raw = 2.0 + 1.3 * stats + 0.12 * proper - 1.0 * generic_hits(script)
    return _clamp(raw)


def specificity_why(script: Script) -> str:
    text = all_text(script)
    stats = _stat_count(text)
    proper = len(_CAP_TERM_RE.findall(text))
    hits = generic_hits(script)
    parts: list[str] = []
    if stats == 0:
        parts.append("no specific numbers or statistics found")
    else:
        parts.append(f"{stats} statistic(s) found")
    if hits > 0:
        parts.append(
            f"{hits} generic-phrase hit(s) — avoid phrases like 'network more' or 'work hard'"
        )
    if proper < 3:
        parts.append("few named roles, tools, or companies cited")
    return "; ".join(parts) or "specificity looks adequate."


def hook_score(script: Script) -> float:
    hook = script.hook or (script.scenes[0].narration if script.scenes else "")
    words = len(hook.split())
    score = 4.0
    if _stat_count(hook):
        score += 4.0
    if words <= 25:
        score += 2.0
    elif words <= 40:
        score += 1.0
    return _clamp(score)


def hook_why(script: Script) -> str:
    hook = script.hook or (script.scenes[0].narration if script.scenes else "")
    words = len(hook.split())
    parts: list[str] = []
    if not _stat_count(hook):
        parts.append("no specific number or statistic in the hook — open with a concrete figure")
    if words > 40:
        parts.append(f"hook is {words} words, which is too long (aim for ≤25)")
    return "; ".join(parts) or "hook looks good."


def _shingles(text: str, n: int = 3) -> set[tuple[str, ...]]:
    tokens = re.findall(r"[a-z0-9]+", text.lower())
    if len(tokens) < n:
        return {tuple(tokens)} if tokens else set()
    return {tuple(tokens[i : i + n]) for i in range(len(tokens) - n + 1)}


def _jaccard(a: set, b: set) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def hook_similarity(hook: str, recent_hooks: Sequence[str]) -> float:
    target = _shingles(hook)
    return max((_jaccard(target, _shingles(h)) for h in recent_hooks), default=0.0)


def duplicate_scene_pairs(
    script: Script, *, threshold: float = 0.5
) -> list[tuple[int, int, float]]:
    """Pairs of scenes whose narration is near-duplicate (3-gram Jaccard >= threshold). Recycling the
    same sentences/facts across scenes reads as lazy padding and drives viewer churn, so it is caught
    deterministically. Returns (scene_a, scene_b, similarity), 1-based for human-readable feedback."""
    shings = [_shingles(sc.narration) for sc in script.scenes]
    out: list[tuple[int, int, float]] = []
    for a in range(len(shings)):
        for b in range(a + 1, len(shings)):
            sim = _jaccard(shings[a], shings[b])
            if sim >= threshold:
                out.append((a + 1, b + 1, round(sim, 2)))
    return out


# An explicit "stay to the end" promise. Kept tight (forward-looking phrases only) so ordinary prose
# and warm sign-offs ("see you in the next one") are never mistaken for a retention tease.
_END_TEASE_RE = re.compile(
    r"\bstick around\b"
    r"|\bstay (?:till|until|to|tuned till|tuned until) the end\b"
    r"|\bby the end of (?:this|the) (?:video|one)\b"
    r"|\bat the (?:very )?end of (?:this|the) (?:video|one)\b"
    r"|\bkeep watching\b|\bwait for it\b|\bsave the best for last\b"
    r"|\blater in (?:this|the) (?:video|one)\b"
    r"|\b(?:i'?ll|i will|we'?ll|we will) (?:show|reveal|tell|give|share) you [^.!?]{0,60}"
    r"(?:by the end|at the end|later)\b",
    re.I,
)
# Words too generic to prove a promised payoff was actually delivered.
_LOOP_STOP = frozenset(
    {
        "video",
        "this",
        "that",
        "your",
        "you",
        "the",
        "and",
        "with",
        "from",
        "what",
        "when",
        "will",
        "would",
        "could",
        "should",
        "about",
        "there",
        "here",
        "them",
        "they",
        "then",
        "than",
        "into",
        "just",
        "going",
        "really",
        "thing",
        "things",
        "most",
        "more",
        "some",
        "show",
        "reveal",
        "tell",
        "give",
        "share",
        "later",
        "stay",
        "around",
        "watch",
        "watching",
        "keep",
        "till",
        "until",
    }
)


def _loop_salient(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z]{4,}", (text or "").lower()) if w not in _LOOP_STOP}


def open_loop_report(script: Script) -> tuple[bool, str]:
    """Guardrail against a bait-and-switch retention hook. Returns ``(ok, note)``.

    - When the script DECLARES an ``open_loop`` payoff, its concrete words MUST resurface in the final
      two scenes / CTA (i.e. the promise is actually delivered), else it is a hard fail.
    - When ``open_loop`` is empty but the narration still teases an end-of-video payoff ('stick around',
      'by the end of this video'), that dangling promise is the same trap, so it also fails.
    A script that neither teases nor declares a loop passes (the common, correct case)."""
    promise = (getattr(script, "open_loop", "") or "").strip()
    if promise:
        ordered = sorted(script.scenes, key=lambda sc: sc.index)
        tail = " ".join(sc.narration for sc in ordered[-2:]) + " " + (script.cta or "")
        want = _loop_salient(promise)
        if want and not (want & _loop_salient(tail)):
            return False, (
                "OPEN LOOP — HARD FAIL (bait-and-switch): the script promises a payoff "
                f'(open_loop: "{promise[:80]}") but it is never delivered in the final scenes. '
                "Pay it off clearly and specifically at the end, or drop the promise entirely."
            )
        return True, ""
    if _END_TEASE_RE.search(all_text(script)):
        return False, (
            "OPEN LOOP — HARD FAIL: the narration teases an end-of-video payoff (e.g. 'stick around', "
            "'by the end of this video') but nothing specific is set up to deliver it. Either DELIVER a "
            "concrete payoff at the end and put it in the open_loop field, or remove the tease."
        )
    return True, ""


@dataclass(frozen=True)
class BioRole:
    """One parsed role/employer clause from ``creator_bio``."""

    raw: str
    full_role: str
    core_role: str
    employer: str
    is_past: bool


_BIO_SPLIT_RE = re.compile(
    r"(?:[,;|]+|\s+\band\b\s+(?=(?:previously|formerly|prior|ex-)\b)"
    r"|\s+(?=(?:previously|formerly|prior\s+to\s+that)\b))",
    re.I,
)
_PAST_ROLE_MARKER_RE = re.compile(
    r"\b(?:previously|formerly|prior(?:\s+to\s+that)?|former|used\s+to)\b|^ex-",
    re.I,
)
_RANK_PREFIX_RE = re.compile(
    r"^(?:senior|sr\.?|junior|jr\.?|staff|principal|lead|chief|distinguished|associate)\s+",
    re.I,
)
_CREDENTIAL_ROLE_NOUN_RE = r"(?:scientist|engineer|researcher|architect|developer|manager|director|\bas\b|\bsde\d*\b|\bmle\b)"
_CREDENTIAL_DISCLAIMER_RE = re.compile(
    r"\b(?:"
    r"i\s+am\s+not\s+(?:at|working\s+at|employed\s+at|affiliated\s+with)\b"
    r"|i'?m\s+not\s+(?:at|working\s+at|employed\s+at|affiliated\s+with)\b"
    r"|i\s+no\s+longer\s+work\s+(?:at|for)\b"
    r"|i\s+don'?t\s+work\s+(?:at|for)\b[^.!?]{0,35}\banymore\b"
    r"|not\s+currently\s+(?:at|working\s+at|employed\s+at)\b"
    r"|disclaimer\s*:\s*i\s+(?:used\s+to|previously|formerly|don'?t|do\s+not)\b"
    r")",
    re.I,
)
_ROBOTIC_CREDENTIAL_OPENER_RE = re.compile(
    r"^\s*(?:"
    r"as\s+someone\s+who\s+(?:has\s+)?(?:spent|worked|been|served|sat)\b"
    r"|speaking\s+(?:as\s+(?:a|an)|from\s+my\s+(?:experience|background))\b"
    r"|with\s+my\s+background\s+as\b"
    r"|hi,?\s+i\s+(?:am|was)\s+(?:a|an)\b"
    r"|as\s+(?:a|an)\s+(?:senior\s+|sr\.?\s+|staff\s+|principal\s+|lead\s+|chief\s+|applied\s+|former\s+|ex-)*"
    r"(?:[\w-]+\s+){0,4}" + _CREDENTIAL_ROLE_NOUN_RE + r"\s+(?:at|with|for)\b"
    r")",
    re.I,
)
_MULTI_ROLE_CHAIN_RE = re.compile(
    r"\b(?:"
    r"and\s+(?:previously|formerly)\s+(?:as\s+|at\s+|a\s+|an\s+)"
    r"|,\s*(?:previously|formerly)\s+(?:as\s+|at\s+|a\s+|an\s+)?[\w\s-]{2,45}\b(?:at|for|with)\b"
    r"|currently\s+(?:[\w-]+\s+){1,7}\band\s+(?:previously|formerly)\b"
    r")",
    re.I,
)
_FIRST_PERSON_PRONOUN_RE = re.compile(r"\b(?:i|i'm|i've|i'd|my|me)\b", re.I)
_FIRST_PERSON_TENURE_RE = re.compile(
    r"\b(?:"
    r"(?:during|in|throughout|from)\s+my\s+(?:time|years|tenure|days|stint|role|work|career)\s+(?:at|as|in|with)\b"
    r"|(?:when|while|back\s+when)\s+i\s+(?:was|worked|spent|served)\s+(?:at|as|a|an|in|with|for)\b"
    r"|i\s+(?:spent|worked)\s+(?:[\w-]+\s+){0,4}?(?:years\s+|time\s+)?(?:as\s+(?:a|an)\s+[\w\s-]{2,35}|at\s+[A-Z][\w.&-]+)"
    r"|(?:i\s+was|i\s+am|i'?m)\s+(?:currently\s+|previously\s+|formerly\s+)?(?:a|an)\s+"
    r"(?:[\w-]+\s+){0,4}" + _CREDENTIAL_ROLE_NOUN_RE + r"\b"
    r"|having\s+(?:worked|spent|been|served)\s+(?:years\s+)?(?:as\s+(?:a|an)|at)\b"
    r")",
    re.I,
)


def _strip_role_rank(role: str) -> str:
    cleaned = " ".join((role or "").split()).strip(" ,;:-")
    prev = None
    while cleaned and cleaned != prev:
        prev = cleaned
        cleaned = _RANK_PREFIX_RE.sub("", cleaned).strip()
    return cleaned or " ".join((role or "").split()).strip(" ,;:-")


def parse_creator_bio(bio: str) -> list[BioRole]:
    """Parse ``creator_bio`` into ordered :class:`BioRole` records (current vs ``previously`` roles)."""
    raw_bio = " ".join((bio or "").split()).strip()
    if not raw_bio:
        return []
    chunks = [c.strip() for c in _BIO_SPLIT_RE.split(raw_bio) if c and c.strip()]
    roles: list[BioRole] = []
    seen_past = False
    for chunk in chunks:
        is_past = seen_past or bool(_PAST_ROLE_MARKER_RE.search(chunk))
        if is_past:
            seen_past = True
        body = re.sub(
            r"^(?:and\s+)?(?:currently|now|presently|previously|formerly|prior\s+to\s+that|prior)\b[\s,:;-]*",
            "",
            chunk,
            flags=re.I,
        ).strip()
        body = re.sub(r"^(?:as\s+)?(?:a|an)\s+", "", body, flags=re.I).strip()

        m_ex = re.match(r"^ex-([A-Za-z][\w.&-]+)\s+(.+)$", body, flags=re.I)
        m_at_only = re.match(
            r"^(?:at|@|with|for)\s+([A-Za-z][\w.&-]*(?:\s+[A-Z][\w.&-]*){0,3})$",
            body,
            flags=re.I,
        )
        m_role_at = re.match(
            r"^(.+?)\s+(?:at|@|with|for)\s+([A-Za-z][\w.&-]*(?:\s+[A-Z][\w.&-]*){0,3})$",
            body,
            flags=re.I,
        )
        if m_ex:
            is_past = True
            seen_past = True
            employer = m_ex.group(1).strip()
            full_role = m_ex.group(2).strip()
        elif m_at_only:
            employer = m_at_only.group(1).strip()
            full_role = roles[-1].core_role if roles else ""
        elif m_role_at:
            full_role = re.sub(
                r"^(?:as\s+)?(?:a|an)\s+", "", m_role_at.group(1).strip(), flags=re.I
            ).strip()
            employer = m_role_at.group(2).strip()
        else:
            full_role = body
            employer = ""

        core_role = _strip_role_rank(full_role)
        if not core_role and roles:
            core_role = roles[-1].core_role
            full_role = full_role or core_role
        roles.append(
            BioRole(
                raw=chunk,
                full_role=full_role,
                core_role=core_role,
                employer=employer,
                is_past=is_past,
            )
        )
    return roles


def credential_employers_in_sentence(sentence: str, bio: str = "") -> set[str]:
    """Bio employers referenced in ``sentence`` specifically as the narrator's OWN background/insider work.

    Third-person industry analysis ('Amazon poured $50B...', 'Amazon engineers use Claude...') returns
    an empty set so company-topic videos are never misclassified as personal credential recitals.
    """
    sent = " ".join((sentence or "").split()).strip()
    if not sent or not _FIRST_PERSON_PRONOUN_RE.search(sent):
        return set()
    roles = parse_creator_bio(bio)
    employers = [r.employer for r in roles if r.employer]
    if not employers:
        return set()

    matched: set[str] = set()
    for emp in employers:
        ep = re.escape(emp)
        bound_pat = re.compile(
            rf"(?:"
            rf"\b(?:during|in|throughout|from)\s+my\s+(?:time|years|tenure|days|stint|role|work|career)"
            rf"(?:\s+[\w-]+){{0,6}}\s+(?:at|for|with|as)\s+{ep}\b"
            rf"|\b(?:during|in)\s+my\s+{ep}\s+(?:days|years|tenure|time)\b"
            rf"|\b(?:when|while|back\s+when)\s+i\s+(?:was|worked|spent|served)"
            rf"(?:\s+[\w-]+){{0,7}}\s+(?:at|for|with)\s+{ep}\b"
            rf"|\b(?:when|while)\s+i\s+was\s+at\s+{ep}\b"
            rf"|\bi\s+(?:worked|was|am|spent(?:\s+[\w-]+){{0,5}})\s+(?:at|for|with)\s+{ep}\b"
            rf"|\b(?:as\s+(?:a|an)\s+|previously\s+(?:as\s+)?(?:a\s+|an\s+)?|formerly\s+(?:as\s+)?(?:a\s+|an\s+)?)"
            rf"(?:[\w-]+\s+){{0,5}}?(?:at|with|for)\s+{ep}\b"
            rf"|\b(?:not\s+(?:at|working\s+at)|no\s+longer\s+work\s+(?:at|for)|don'?t\s+work\s+(?:at|for))\s+{ep}\b"
            rf"|\bi\s+(?:personally\s+|once\s+|have\s+|had\s+|routinely\s+|often\s+)?"
            rf"(?:reviewed|built|shipped|debugged|trained|ran|managed|led|interviewed|hired|watched|saw|sat\s+in)"
            rf"(?:\s+[\w-]+){{0,5}}\s+at\s+{ep}\b"
            rf"|\bat\s+{ep}\s*,?\s+i\s+(?:personally\s+|once\s+|have\s+|had\s+|routinely\s+|often\s+)?"
            rf"(?:reviewed|built|shipped|debugged|trained|ran|managed|led|interviewed|hired|watched|saw|worked|spent|sat)\b"
            rf"|\b{ep}\s*,?\s+where\s+i\s+(?:worked|spent|was|watched|saw|reviewed|built)\b"
            rf")",
            re.I,
        )
        if bound_pat.search(sent):
            matched.add(emp.lower())
    return matched


def is_credential_sentence(sentence: str, bio: str = "") -> bool:
    """True when ``sentence`` states or references the narrator's personal career credentials/tenure."""
    sent = " ".join((sentence or "").split()).strip()
    if not sent:
        return False
    if _CREDENTIAL_DISCLAIMER_RE.search(sent):
        return True
    has_fp = bool(
        _FIRST_PERSON_PRONOUN_RE.search(sent)
        or re.search(r"\b(?:speaking\s+as|having\s+(?:worked|spent|been))\b", sent, re.I)
    )
    if not has_fp:
        return False
    if _ROBOTIC_CREDENTIAL_OPENER_RE.search(sent):
        return True
    if _MULTI_ROLE_CHAIN_RE.search(sent):
        return True
    if _FIRST_PERSON_TENURE_RE.search(sent):
        return True
    return bool(credential_employers_in_sentence(sent, bio))


def scrub_credential_clauses(text: str, bio: str = "") -> str:
    """Strip first-person career/credential clauses from ``text`` while preserving the technical claim.

    Used exclusively by downstream visual consumers (B-roll search, AI image director, and motion-
    graphics prop generation) so spoken credentials NEVER drive or leak onto visual slides.
    """
    raw = " ".join((text or "").split()).strip()
    if not raw:
        return ""
    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", raw) if s.strip()]
    cleaned_sentences: list[str] = []
    roles = parse_creator_bio(bio)
    emp_alts = "|".join(re.escape(r.employer) for r in roles if r.employer)

    for sent in sentences:
        if not is_credential_sentence(sent, bio):
            cleaned_sentences.append(sent)
            continue

        cur = sent
        cur = re.sub(
            r"^(?:"
            r"(?:during|in|throughout|from)\s+my\s+[^,]{3,95}"
            r"|(?:when|while|back\s+when)\s+i\s+(?:was|worked|spent|served)\s+[^,]{3,95}"
            r"|as\s+someone\s+who\s+[^,]{3,140}"
            r"|as\s+(?:a|an)\s+[^,]{3,95}"
            r"|speaking\s+(?:as|from)\s+[^,]{3,95}"
            r"|having\s+(?:worked|spent|been|served)\s+[^,]{3,95}"
            r"|with\s+my\s+background\s+[^,]{3,95}"
            r"|i\s+am\s+not\s+at\s+[^,]{2,60}"
            r"|i\s+no\s+longer\s+work\s+at\s+[^,]{2,60}"
            r"),\s*",
            "",
            cur,
            flags=re.I,
        ).strip()

        cur = re.sub(
            r"\s*\bas\s+(?:a|an)\s+(?:senior\s+|sr\.?\s+|staff\s+|principal\s+|lead\s+|chief\s+|applied\s+)*"
            r"(?:[\w-]+\s+){0,4}" + _CREDENTIAL_ROLE_NOUN_RE + r"\s+(?:at|with|for)\s+[A-Z][\w.&-]*"
            r"(?:\s+and\s+(?:previously|formerly)\s+[^,.;!?]{3,70})?\s*,?",
            " ",
            cur,
            flags=re.I,
        )
        if emp_alts:
            cur = re.sub(
                rf"\s*\b(?:at|for|with)\s+(?:{emp_alts})\s+as\s+(?:a\s+|an\s+)?[\w\s-]{{2,35}}?(?=[,.;!?]|$)",
                "",
                cur,
                flags=re.I,
            )
            cur = re.sub(
                rf"\s*\b(?:at)\s+(?:{emp_alts})\b(?=\s+(?:watching|seeing|reviewing|told\b))",
                "",
                cur,
                flags=re.I,
            )

        cur = " ".join(cur.split()).strip(" ,;:-")
        if not cur or len(cur.split()) < 4 or is_credential_sentence(cur, bio):
            continue
        if cur[0].islower():
            cur = cur[0].upper() + cur[1:]
        if cur[-1] not in ".!?":
            cur += "."
        cleaned_sentences.append(cur)

    return " ".join(cleaned_sentences).strip()


def _longest_shared_run(bio: str, text: str) -> int:
    """Length of the longest run of CONSECUTIVE words appearing in both strings."""
    a = re.findall(r"[a-z0-9]+", (bio or "").lower())
    b = re.findall(r"[a-z0-9]+", (text or "").lower())
    if not a or not b:
        return 0
    best = 0
    prev = [0] * (len(b) + 1)
    for i in range(1, len(a) + 1):
        cur = [0] * (len(b) + 1)
        for j in range(1, len(b) + 1):
            if a[i - 1] == b[j - 1]:
                cur[j] = prev[j - 1] + 1
                best = max(best, cur[j])
        prev = cur
    return best


def credential_recital_report(
    script: Script,
    bio: str,
    *,
    max_run: int = 6,
    is_short: bool = False,
    min_opening_sec: float = 30.0,
) -> tuple[bool, str]:
    """Deterministic guardrail for personal credentials in narration. Returns ``(ok, note)``.

    Enforces four invariants whenever ``creator_bio`` is configured:
      1. Never quote ``creator_bio`` verbatim (``_longest_shared_run <= max_run``) or chain multiple
         roles/employers ('currently X at A and previously Y at B') in the same script.
      2. Never use robotic CV openers ('As a <role> at <employer>...', 'As someone who spent years...')
         or awkward status disclaimers ('I am not at <employer>', 'I no longer work at <employer>').
      3. Keep it rare and short: at most ONE credential sentence across the entire script.
      4. Place it AFTER the opening hook window: never in ``hook`` or ``scenes[0]`` (and past ~30s of
         spoken words on full-length long-form scripts).
    """
    bio = (bio or "").strip()
    if not bio:
        return True, ""
    full_txt = all_text(script)
    run = _longest_shared_run(bio, full_txt)
    if run > max_run:
        return False, (
            "CREDENTIAL RECITAL -- HARD FAIL: the narration quotes the presenter's configured "
            f"background almost word for word ({run} consecutive words of it). That reads as a CV being "
            "recited, not a person explaining how they know something. Do NOT open a sentence with the "
            "credential ('As a <role> at <employer>, I can tell you that...'). Name ONE role, in your "
            "own words, placed AFTER the first 30 seconds (Scene 1 or later) -- and only where it earns "
            "that specific claim."
        )

    ordered_scenes = sorted(script.scenes, key=lambda sc: sc.index)
    total_scene_words = sum(len((sc.narration or "").split()) for sc in ordered_scenes)

    hook_sents = [s.strip() for s in re.split(r"(?<=[.!?])\s+", script.hook or "") if s.strip()]
    for hs in hook_sents:
        if is_credential_sentence(hs, bio):
            return False, (
                "CREDENTIAL TOO EARLY -- HARD FAIL: personal credentials appear in the opening hook. "
                "Never put credentials in the hook or Scene 0 (the first 30 seconds). Move ONE short "
                "past-tense insider clause ('during my time at <Employer> as <Role>,' or 'when I was "
                "at <Employer> as <Role>,') to Scene 1 or later."
            )

    cred_hits: list[tuple[int, int, str, set[str]]] = []
    cited_employers: set[str] = set()
    cum_words = 0

    for pos, sc in enumerate(ordered_scenes):
        sents = [s.strip() for s in re.split(r"(?<=[.!?])\s+", sc.narration or "") if s.strip()]
        for sent in sents:
            if _CREDENTIAL_DISCLAIMER_RE.search(sent):
                return False, (
                    "CREDENTIAL DISCLAIMER -- HARD FAIL: never use negative status disclaimers like "
                    "'I am not at <Employer>' or 'I no longer work at <Employer>'. Use short, natural "
                    "past-tense phrasing instead ('during my time at <Employer> as <Role>,' or 'when I "
                    "was at <Employer> as <Role>,')."
                )
            if is_credential_sentence(sent, bio):
                emps = credential_employers_in_sentence(sent, bio)
                if _MULTI_ROLE_CHAIN_RE.search(sent) or len(emps) > 1:
                    return False, (
                        "CREDENTIAL RECITAL -- HARD FAIL: the narration cites multiple roles/employers "
                        "from the presenter's background in one sentence. Name ONE role only (prefer "
                        "the prior hands-on role by default unless the video is specifically about the "
                        "current employer), keep it short ('during my time at <Employer> as <Role>,'), "
                        "and never recite both current and previous employers."
                    )
                if _ROBOTIC_CREDENTIAL_OPENER_RE.search(sent):
                    return False, (
                        "CREDENTIAL RECITAL -- HARD FAIL: do NOT open a sentence with a CV recital "
                        "('As a <role> at <employer>...', 'As someone who spent years...', 'Speaking "
                        "as...'). Use a short, natural clause ('during my time at <Employer> as "
                        "<Role>,' or 'when I was at <Employer> as <Role>,') attached to a concrete "
                        "claim in Scene 1 or later."
                    )
                cited_employers |= emps
                cred_hits.append((pos, cum_words, sent, emps))
            cum_words += len(sent.split())

    if len(cited_employers) > 1:
        return False, (
            "CREDENTIAL RECITAL -- HARD FAIL: the script mentions multiple employers from the "
            "presenter's background across the video. Pick ONE role for the entire video based on "
            "context (preferring the prior role by default) and keep it to one short mention."
        )

    if len(cred_hits) > 1:
        return False, (
            f"CREDENTIAL OVERUSE -- HARD FAIL: personal credentials appear {len(cred_hits)} times in "
            "the script. Mention ONE role at most ONCE in the entire video (in Scene 1 or later), kept "
            "short and subordinate to the technical point."
        )

    if cred_hits:
        pos0, words_before, _, _ = cred_hits[0]
        if len(ordered_scenes) >= 2 and pos0 == 0:
            return False, (
                "CREDENTIAL TOO EARLY -- HARD FAIL: personal credentials appear in Scene 0 (inside the "
                "initial 30-second retention window), which causes severe early viewer drop-off. Keep "
                "Scene 0 100% focused on the hook and problem stakes; move the short single-role "
                "credential clause to Scene 1 or later."
            )
        min_words_floor = int(round(max(0.0, min_opening_sec) * 2.4))
        if not is_short and total_scene_words >= 200 and words_before < min_words_floor:
            est_sec = int(round(words_before / 2.4))
            return False, (
                f"CREDENTIAL TOO EARLY -- HARD FAIL: personal credentials appear ~{est_sec}s into the "
                f"script ({words_before} spoken words before it; need >={min_words_floor} words / ~30s). "
                "Move the short credential clause deeper into Scene 1 or Scene 2+ so the first 30 "
                "seconds stay 100% on the topic."
            )

    return True, ""


_UNITS_DIGITS = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
    "eight": 8, "nine": 9,
}  # fmt: skip
_TEENS = {
    "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15,
    "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19,
}  # fmt: skip
_TENS = {
    "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70,
    "eighty": 80, "ninety": 90,
}  # fmt: skip
_NUMBER_WORDS = {**_UNITS_DIGITS, **_TEENS, **_TENS}
_SCALES = {
    "hundred": 100,
    "thousand": 1_000,
    "million": 1_000_000,
    "billion": 1_000_000_000,
    "trillion": 1_000_000_000_000,
}
_NUM_WORD_PAT = "|".join(sorted({*_NUMBER_WORDS, *_SCALES, "point"}, key=len, reverse=True))
# Spelled-out figures of >= 20, decimals ("one point one"), or scaled/unit claims ("eight billion",
# "five percent", "ten times") — used alongside STAT_RE when the writer spells numbers out for TTS.
_SPELLED_STAT_RE = re.compile(
    r"\b(?:"
    r"(?:"
    + "|".join(_TENS)
    + r")(?:[\s-]+(?:"
    + "|".join(_UNITS_DIGITS)
    + r"))?(?:[\s-]+point[\s-]+(?:"
    + _NUM_WORD_PAT
    + r"))*"
    r"|(?:"
    + "|".join({**_UNITS_DIGITS, **_TEENS})
    + r")[\s-]+point[\s-]+(?:"
    + _NUM_WORD_PAT
    + r")(?:[\s-]+(?:"
    + _NUM_WORD_PAT
    + r"))*"
    r"|(?:"
    + _NUM_WORD_PAT
    + r")(?:[\s-]+(?:"
    + _NUM_WORD_PAT
    + r"))*[\s-]+(?:hundred|thousand|million|billion|trillion|percent|dollars?|ms|milliseconds?|times|fold)\b"
    r")\b",
    re.I,
)


def _stat_count(text: str) -> int:
    """Count statistical claims in ``text`` across both digits (``74.2%``) and TTS-spelled words
    (``seventy-four point two percent``, ``fifty-eight billion dollars``)."""
    return len(extract_stats(text)) + len(_SPELLED_STAT_RE.findall(text or ""))


# Units worth policing: a quantity the operator attached to one of these is a CLAIM, not prose.
# Bare years and decades are deliberately excluded -- "the 1970s" is legitimately paraphrased as
# "the seventies", and flagging that would be noise. Every surface form is listed explicitly rather
# than stripped to a stem, because stemming "times" gives "time" and silently raises KeyError.
_UNITS = {
    "percent": "percent", "%": "percent",
    "millisecond": "ms", "milliseconds": "ms", "ms": "ms",
    "x": "times", "time": "times", "times": "times", "fold": "times",
    "dollar": "dollars", "dollars": "dollars",
}  # fmt: skip
_FRACTION_TO_TIMES = {
    "half": 2.0,
    "third": 3.0,
    "quarter": 4.0,
    "fifth": 5.0,
    "tenth": 10.0,
    "hundredth": 100.0,
}
_FRACTION_COST_RE = re.compile(
    r"\bone[\s-]+("
    + "|".join(_FRACTION_TO_TIMES)
    + r")\s+the\s+(?:cost|price|time|size|latency|speed|memory)\b",
    re.I,
)
_META_DIRECTIVE_RE = re.compile(
    r"\b(?:never\s+speak|do\s+not\s+say|don'?t\s+say|such\s+as|phrases?\s+like|e\.g\.)\b[^.!?\n)]*",
    re.I,
)
_HARDWARE_DIM_RE = re.compile(
    r"\b\d+\s*x\s*(?:h100|h200|b200|a100|l40s?|mi300x?|trn\d\w*|v\d+e?|gpu|gpus|node|nodes|tpu|tpus)\b",
    re.I,
)
_CURRENCY_SYM_RE = re.compile(
    r"\$\s*(\d[\d,]*(?:\.\d+)?)\s*(k|thousand|m|million|b|billion|t|trillion)?\b",
    re.I,
)
# Number expression (digits OR full compound spelled-out number with scales and decimals) + unit.
_NUM_EXPR = (
    r"(?:\d[\d,]*(?:\.\d+)?(?:[\s-]*(?:thousand|million|billion|trillion))?"
    r"|(?:" + _NUM_WORD_PAT + r")(?:[\s-]+(?:and[\s-]+)?(?:" + _NUM_WORD_PAT + r"))*)"
)
# The unit may end in "%" or "x", which are not word characters, so a trailing \b would never match.
_QUANTITY_RE = re.compile(
    r"(?<![a-z0-9.-])(" + _NUM_EXPR + r")[\s-]*"
    r"(percent|%|milliseconds|millisecond|ms|times|time|fold|dollars|dollar|x)(?![a-z])",
    re.I,
)


def _parse_number_expr(raw: str) -> float | None:
    """Parse a digit string or compound English number phrase (including ``seventy-four point two``
    and ``fifty-eight billion``) into a float."""
    cleaned = raw.strip().lower().replace(",", "")
    # Pure digit or digit + scale word ("50 billion", "20-million")
    m_num = re.fullmatch(r"(\d+(?:\.\d+)?)(?:[\s-]*(thousand|million|billion|trillion))?", cleaned)
    if m_num:
        val = float(m_num.group(1))
        scale = _SCALES.get(m_num.group(2) or "", 1)
        return round(val * scale, 6)

    tokens = [t for t in re.split(r"[\s-]+", cleaned) if t and t != "and"]
    if not tokens:
        return None
    if "point" in tokens:
        p_idx = tokens.index("point")
        left_tokens, right_tokens = tokens[:p_idx], tokens[p_idx + 1 :]
        if not left_tokens or not right_tokens:
            return None
        whole = _parse_int_tokens(left_tokens)
        if whole is None:
            return None
        if len(right_tokens) >= 2 and all(t in _UNITS_DIGITS for t in right_tokens):
            frac_str = "".join(str(_UNITS_DIGITS[t]) for t in right_tokens)
            return round(float(f"{whole}.{frac_str}"), 6)
        frac_val = _parse_int_tokens(right_tokens)
        if frac_val is None:
            return None
        if right_tokens[0] == "zero" and len(right_tokens) > 1:
            return round(float(f"{whole}.0{frac_val}"), 6)
        return round(float(f"{whole}.{int(frac_val)}"), 6)

    res = _parse_int_tokens(tokens)
    return float(res) if res is not None else None


def _parse_int_tokens(tokens: list[str]) -> int | None:
    total = 0
    current = 0
    saw_any = False
    for tok in tokens:
        if tok in _NUMBER_WORDS:
            current += _NUMBER_WORDS[tok]
            saw_any = True
        elif tok == "hundred":
            current = (current or 1) * 100
            saw_any = True
        elif tok in _SCALES:
            total += (current or 1) * _SCALES[tok]
            current = 0
            saw_any = True
        else:
            return None
    return (total + current) if saw_any else None


def _quantities(text: str, *, scrub_meta: bool = False) -> set[tuple[float, str]]:
    """Every ``(value, unit)`` pair stated in ``text``, normalised across digits, currency symbols,
    compound spelled-out words, and decimals."""
    cleaned = _HARDWARE_DIM_RE.sub(" ", text or "")
    if scrub_meta:
        cleaned = _META_DIRECTIVE_RE.sub(" ", cleaned)
    out: set[tuple[float, str]] = set()
    for m in _CURRENCY_SYM_RE.finditer(cleaned):
        val = float(m.group(1).replace(",", ""))
        mag = (m.group(2) or "").lower()
        mult = {
            "k": 1_000.0,
            "thousand": 1_000.0,
            "m": 1_000_000.0,
            "million": 1_000_000.0,
            "b": 1_000_000_000.0,
            "billion": 1_000_000_000.0,
            "t": 1_000_000_000_000.0,
            "trillion": 1_000_000_000_000.0,
        }.get(mag, 1.0)
        out.add((round(val * mult, 6), "dollars"))
    for m in _QUANTITY_RE.finditer(cleaned):
        raw, unit = m.group(1), m.group(2)
        value = _parse_number_expr(raw)
        if value is not None:
            out.add((value, _UNITS[unit.lower()]))
    for m in _FRACTION_COST_RE.finditer(cleaned):
        out.add((_FRACTION_TO_TIMES[m.group(1).lower()], "times"))
    return out


def specified_figures_report(
    script: Script, instructions: str, brief: DataBrief | None = None
) -> tuple[bool, str]:
    """A figure the CREATOR wrote into ``--instructions`` must not come back changed. ``(ok, note)``.

    Run 0025 is the case this exists for: the brief said model code is "ten percent of the job", the
    script said "five percent", and it kept the matching "ninety percent" -- so the video shipped a
    claim that contradicted both the operator's instruction AND itself, and the thumbnail then
    faithfully rendered the wrong number. Coverage checking cannot catch this: the ask WAS covered,
    the topic WAS discussed, only the quantity was silently rewritten.

    When a brief supplies a large benchmark table (many figures sharing one unit like ``%``), a writer
    legitimately cites the key rows without reading every cell aloud, whereas a substituted number
    introduces an *ungrounded* figure in that unit and leaves the original missing. Only flag a
    mismatch when a brief's figure is missing AND either:
      - the brief specified at most 3 figures in that unit (e.g. "10% / 90%"), OR
      - the script stated at least one figure in that unit that is NOT in the brief or DataBrief.
    """
    instructions = (instructions or "").strip()
    if not instructions:
        return True, ""
    wanted = _quantities(instructions, scrub_meta=True)
    if not wanted:
        return True, ""
    present = _quantities(all_text(script))
    brief_grounded: set[tuple[float, str]] = set()
    if brief is not None:
        brief_blob = " ".join(
            f"{kf.statement} {kf.citation.snippet}" for kf in (brief.key_facts or [])
        )
        brief_grounded = _quantities(brief_blob)

    wanted_by_unit: dict[str, set[float]] = {}
    for val, unit in wanted:
        wanted_by_unit.setdefault(unit, set()).add(val)
    present_by_unit: dict[str, set[float]] = {}
    for val, unit in present:
        present_by_unit.setdefault(unit, set()).add(val)
    grounded_by_unit: dict[str, set[float]] = {}
    for val, unit in wanted | brief_grounded:
        grounded_by_unit.setdefault(unit, set()).add(val)

    missing: list[tuple[float, str]] = []
    for unit, w_vals in sorted(wanted_by_unit.items()):
        p_vals = present_by_unit.get(unit)
        if not p_vals:
            continue
        unit_missing = sorted(w_vals - p_vals)
        if not unit_missing:
            continue
        unrecognized = p_vals - grounded_by_unit.get(unit, w_vals)
        # For dense multi-figure briefs (>3 figures of the same unit, e.g. a 22-cell benchmark
        # table or multi-row comparison), omitting secondary rows is summarization, not alteration;
        # only flag when the script introduced an ungrounded value in that unit (a substitution).
        if len(w_vals) > 3 and not unrecognized:
            continue
        for val in unit_missing:
            missing.append((val, unit))

    if not missing:
        return True, ""
    listed = ", ".join(f"{value:g} {unit}" for value, unit in sorted(missing))
    return False, (
        f"CHANGED THE CREATOR'S OWN FIGURES -- HARD FAIL: the brief specifies {listed}, and the "
        "script discusses the same quantity using a DIFFERENT number. These are the creator's "
        "figures, not yours: reproduce each one EXACTLY as written, and check that any related "
        "figures still add up. Never substitute a number that merely sounds similar."
    )


_SERIOUS_TONE_RE = re.compile(
    r"\b(?:"
    r"editorial\s+tone"
    r"|analytical\s+tone"
    r"|serious\s+tone"
    r"|sober\s+tone"
    r"|no\s+(?:jokes?|humou?r|witticism|comedy|fluff)"
    r"|zero\s+(?:hype|jokes?|humou?r|comedy|fluff)"
    r"|(?:calm|measured|clinical|matter-of-fact)(?:,\s*\w+){0,3}\s+(?:[\w-]+\s+){0,2}tone"
    r")\b",
    re.IGNORECASE,
)


def serious_tone_requested(instructions: str) -> bool:
    """True when the creator's ``--instructions`` explicitly ask for a serious/editorial/no-jokes
    delivery, so the Judge does not reject the draft on ``wittiness_min`` for lacking comedy."""
    return bool(_SERIOUS_TONE_RE.search(instructions or ""))


_NO_FILLER_ENDING_RE = re.compile(
    r"\b(?:without|no|zero|skip|avoid|ban|drop)\s+(?:generic\s+)?like[- ]and[- ]subscribe"
    r"|\bgeneric\s+like[- ]and[- ]subscribe[^\n.]*(?:filler|clich[eé]s?)\b",
    re.IGNORECASE,
)


def custom_ending_requested(instructions: str) -> bool:
    """True when ``--instructions`` explicitly forbid generic like-and-subscribe outro filler."""
    return bool(_NO_FILLER_ENDING_RE.search(instructions or ""))


def detect_shell_expanded_dollars(text: str) -> str | None:
    """Detect PowerShell/bash double-quote ``$`` variable stripping (e.g. ``$50 billion`` ->
    ``  billion``, ``$0.03`` -> ``.03``, ``$1/$3`` -> `` / ``) and return a short warning string."""
    t = text or ""
    if not t:
        return None
    hits: list[str] = []
    if re.search(r"  +(?:billion|million|trillion|per\s+million|license\s+moat)\b", t, re.I):
        hits.append("missing '$<number>' before billion/million/per million")
    if re.search(r"(?:[(/\s])(?:\.\d{2})\b", t) and re.search(
        r"\b(?:cached|input|output|surcharge|pricing|priced)\b", t, re.I
    ):
        hits.append("bare '.XX' cent decimals where '$0.XX' was stripped")
    if re.search(r"\bIts  +[A-Z]", t):
        hits.append("double-space gap in title where '$<amount>' was stripped")
    return "; ".join(hits) if hits else None


PROMPT_META_LEAK_RE = re.compile(
    r"\b(?:"
    r"comment\s+friction(?:\s+beat)?"
    r"|friction\s+beat"
    r"|open[- ]loops?"
    r"|micro[- ]loops?"
    r"|retention\s+(?:hooks?|pulses?|beats?|loops?|tricks?)"
    r"|pattern\s+interrupts?"
    r"|curiosity\s+gaps?"
    r"|b[- ]roll(?:\s+keywords?)?"
    r"|call[- ]to[- ]actions?"
    r"|cta\s+beats?"
    r"|on[- ]screen\s+(?:text|captions?|graphics?)"
    r"|(?:visual|scene|audio|sfx)\s+cues?"
    r"|(?:video|script|structural|narrative|scene)\s+templates?"
    r"|template\s+beats?"
    r"|fact_ref|visual_source|editor_note|is_comment_friction|discussion_question"
    r")\b",
    re.IGNORECASE,
)


def find_prompt_meta_leaks(text: str) -> list[str]:
    """Return deduplicated internal prompt/pipeline meta-terms spoken in ``text``."""
    seen: dict[str, None] = {}
    for m in PROMPT_META_LEAK_RE.finditer(text or ""):
        hit = " ".join(m.group(0).lower().split())
        seen.setdefault(hit, None)
    return list(seen)


def prompt_meta_leak_report(script: Script) -> tuple[bool, str]:
    """Hard gate blocking internal prompt/pipeline meta-language in spoken narration/hook/CTA."""
    spoken_blob = " ".join(
        [script.hook or "", *(s.narration or "" for s in script.scenes), script.cta or ""]
    )
    leaks = find_prompt_meta_leaks(spoken_blob)
    if not leaks:
        return True, ""
    listed = ", ".join(repr(x) for x in leaks[:6])
    return False, (
        f"PROMPT META-LANGUAGE LEAK -- HARD FAIL: the spoken script says internal pipeline terms "
        f"out loud ({listed}). Never name structural mechanics ('comment friction', 'open loop', "
        "'retention hook', 'b-roll', 'call to action', 'script template') in narration; rewrite "
        "each flagged sentence in natural viewer-facing English."
    )


def redundancy_report(script: Script, *, threshold: float = 0.5) -> tuple[bool, str]:
    """(is_ok, detail): flag scripts that repeat whole scenes near-verbatim, with a specific note
    naming the offending scene pairs so the rewrite fixes exactly them."""
    dupes = duplicate_scene_pairs(script, threshold=threshold)
    if not dupes:
        return True, "every scene is distinct."
    listed = ", ".join(
        f"scenes {a} & {b} (~{int(sim * 100)}% identical)" for a, b, sim in dupes[:8]
    )
    return False, (
        "REPEATED SCENES (lazy padding that drives viewers away): "
        f"{listed}. Rewrite each flagged scene to make a genuinely DIFFERENT point in fresh words; "
        "state each fact or statistic at most ONCE in the whole script, and never reuse a sentence."
    )


def dedupe_scene_indices(script: Script, *, threshold: float = 0.5) -> list[int]:
    """Indices of the scenes to KEEP: walking in order, drop any scene whose narration is a
    near-duplicate (3-gram Jaccard >= threshold) of an already-kept scene. Keeps the FIRST of each
    duplicate cluster, so a generator that padded by recycling scenes is trimmed to its distinct
    ones. Used by the Script Generator to GUARANTEE (in code) the draft the Judge sees has no
    near-verbatim repeats — the same measure `duplicate_scene_pairs` flags."""
    kept: list[int] = []
    kept_shingles: list[set] = []
    for i, scene in enumerate(script.scenes):
        sh = _shingles(scene.narration)
        if any(_jaccard(sh, ks) >= threshold for ks in kept_shingles):
            continue
        kept.append(i)
        kept_shingles.append(sh)
    return kept


@dataclass
class FreshnessResult:
    score: float
    fatigue: bool
    similarity: float


def freshness_and_fatigue(
    template_id: str,
    hook: str,
    recent_template_ids: Sequence[str],
    recent_hooks: Sequence[str],
    *,
    jaccard_threshold: float = 0.6,
) -> FreshnessResult:
    fatigue = bool(recent_template_ids) and recent_template_ids[0] == template_id
    similarity = hook_similarity(hook, recent_hooks)
    if similarity >= jaccard_threshold:
        fatigue = True

    score = 10.0 - 3.0 * recent_template_ids.count(template_id) - 6.0 * similarity
    return FreshnessResult(score=_clamp(score), fatigue=fatigue, similarity=round(similarity, 3))


def freshness_why(
    template_id: str, fresh: FreshnessResult, recent_template_ids: Sequence[str]
) -> str:
    parts: list[str] = []
    count = list(recent_template_ids).count(template_id)
    if count > 0:
        parts.append(f"template '{template_id}' used {count} time(s) recently — vary the structure")
    if fresh.similarity > 0.3:
        parts.append(
            f"hook too similar to a recent one (Jaccard {fresh.similarity:.2f}) — rewrite the opening"
        )
    return "; ".join(parts) or "freshness looks adequate."


def compliance_check(script: Script) -> tuple[float, bool]:
    ok = bool(script.synthetic_disclosure)
    return (10.0 if ok else 0.0), ok


def heuristic_actionability(script: Script) -> float:
    text = all_text(script)
    steps = len(_STEP_CUE_RE.findall(text))
    stats = _stat_count(text)
    raw = 3.0 + 1.0 * min(steps, 4) + 0.6 * min(stats, 5) - 1.5 * generic_hits(script)
    return _clamp(raw)


def heuristic_insight(script: Script) -> float:
    text = all_text(script)
    stats = _stat_count(text)
    nonobvious = len(_NONOBVIOUS_RE.findall(text))
    raw = 2.5 + 0.8 * min(stats, 5) + 1.2 * min(nonobvious, 3) - 2.0 * generic_hits(script)
    return _clamp(raw)


def heuristic_engagement(script: Script) -> float:
    """Crude retention proxy (deterministic fallback): curiosity hooks, direct address, questions."""
    text = all_text(script)
    hooks = len(_ENGAGE_RE.findall(text))
    stats = _stat_count(text)
    questions = text.count("?")
    raw = (
        4.0
        + 0.6 * min(hooks, 5)
        + 0.35 * min(stats, 5)
        + 0.6 * min(questions, 3)
        - 1.5 * generic_hits(script)
    )
    return _clamp(raw)


def heuristic_wittiness(script: Script) -> float:
    """Crude entertainment proxy (deterministic fallback): analogies, asides, playful markers."""
    text = all_text(script)
    wit = len(_WIT_RE.findall(text))
    excls = text.count("!")
    questions = text.count("?")
    raw = (
        4.5
        + 0.9 * min(wit, 4)
        + 0.6 * min(excls, 3)
        + 0.3 * min(questions, 3)
        - 1.5 * generic_hits(script)
    )
    return _clamp(raw)


_ENDING_CTA_RE = re.compile(
    r"\b(subscribe|follow (?:me|along|for)|hit (?:the |that )?(?:like|bell|subscribe|follow)|"
    r"ring the bell|like this video|drop a like|smash (?:the )?like|leave a comment|share this)\b",
    re.I,
)
_ENDING_SIGNOFF_RE = re.compile(
    r"\b(see you|catch you|until next|next (?:one|time|video)|thanks for watching|"
    r"that'?s a wrap|stay tuned|take care|see ya|before you go)\b",
    re.I,
)


def ending_report(script: Script) -> tuple[float, str]:
    """Word-match on the closing narration (last 1-2 scenes). A real ending needs BOTH a
    like/subscribe nudge AND a warm sign-off, so each is worth 5 (both = 10, one = 5, neither = 0).
    Returns (score, a specific note on what is missing) so the Judge tells the Generator EXACTLY
    what to add on a revision instead of looping blindly."""
    scenes = script.scenes
    if not scenes:
        return 0.0, "the script has no scenes to close."
    tail = " ".join(s.narration for s in scenes[-2:])
    cta = bool(_ENDING_CTA_RE.search(tail))
    signoff = bool(_ENDING_SIGNOFF_RE.search(tail))
    if cta and signoff:
        return 10.0, "closes with both a like/subscribe nudge and a sign-off."
    if cta:
        return (
            5.0,
            "has a like/subscribe nudge but NO sign-off — add a warm 'see you in the next one' close.",
        )
    if signoff:
        return 5.0, "has a sign-off but NO like/subscribe nudge — add an explicit 'subscribe' ask."
    return (
        0.0,
        "ends abruptly: NO like/subscribe nudge and NO sign-off — the final scene must add BOTH.",
    )


def ending_parts_present(script: Script) -> tuple[bool, bool]:
    """(has_cta, has_signoff) for the closing narration (last 1-2 scenes) — the two things a strong
    ending needs. Lets the Script Generator deterministically add whichever the model dropped."""
    tail = " ".join(s.narration for s in script.scenes[-2:]) if script.scenes else ""
    return bool(_ENDING_CTA_RE.search(tail)), bool(_ENDING_SIGNOFF_RE.search(tail))


def _clamp(value: float, low: float = 0.0, high: float = 10.0) -> float:
    return round(max(low, min(high, value)), 2)
