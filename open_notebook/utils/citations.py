"""Span citations for chat answers built on retrieved passages (F4, ADR-015).

The prompt shows this turn's passages with short labels ``[P1]..[Pn]``
(``label_passages``) and asks the model to answer quote-first::

    <quotes>
    [1] P3 "exact words copied from passage P3"
    </quotes>
    Answer sentence using it [1].

``build_citations`` parses the block, maps each label to its chunk, verifies
the quote against the chunk text (exact after normalization, else fuzzy with
``rapidfuzz``, else searched in the turn's other passages = ``remapped``) and
stores ``verbatim`` = the exact slice of the chunk ``content``. Body markers
``[k]`` are resolved leniently (``resolve_markers``). Nothing here raises for
bad model output: no block means no quotes; unverified quotes are kept and
marked, never dropped.

Offsets: quote ``start``/``end`` index the chunk ``content``; ``body_offset``
is where the answer body (text after ``</quotes>``) starts in the answer.
"""

from __future__ import annotations

import os
import re
import time
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from typing import Dict, List, Literal, Optional, Sequence, Tuple

from loguru import logger
from pydantic import BaseModel, Field
from rapidfuzz import fuzz

from open_notebook.utils.retrieval import RetrievedChunk, label_passages

QuoteStatus = Literal["verified", "fuzzy", "not_found", "unknown_passage"]
Labeled = Sequence[Tuple[str, RetrievedChunk]]

DEFAULT_FUZZY_MIN = 85.0
# Quote lines verified per answer; more are dropped (a looping or crafted
# answer must not cost seconds of CPU). The prompt asks for a few quotes.
MAX_QUOTES = 50


class CitationQuote(BaseModel):
    n: int
    label: Optional[str] = Field(
        None, description="Label of the passage the quote was matched to (P3)"
    )
    ref: str = Field(..., description="Passage reference as written by the model")
    source_id: Optional[str] = None
    chunk_id: Optional[str] = None
    order: Optional[int] = None
    quote: str = Field(..., description="Quote as written by the model")
    verbatim: Optional[str] = Field(
        None, description="Exact matching slice of the chunk content"
    )
    start: Optional[int] = None
    end: Optional[int] = None
    score: float = 0.0
    status: QuoteStatus = "not_found"
    remapped: bool = False


class CitationPassage(BaseModel):
    label: str
    chunk_id: str
    source_id: str
    source_title: Optional[str] = None
    order: Optional[int] = None
    content: str


class MessageCitations(BaseModel):
    version: int = 1
    quotes: List[CitationQuote] = Field(default_factory=list)
    passages: Dict[str, CitationPassage] = Field(default_factory=dict)
    marker_map: Dict[str, int] = Field(default_factory=dict)
    unresolved_markers: List[int] = Field(default_factory=list)
    body_offset: int = 0
    timings_ms: Dict[str, float] = Field(default_factory=dict)


# --- env ---------------------------------------------------------------------


def fuzzy_min() -> float:
    """Minimum rapidfuzz partial-ratio score for a ``fuzzy`` quote match."""
    raw = os.environ.get("OPEN_NOTEBOOK_CITATION_FUZZY_MIN", "").strip()
    if not raw:
        return DEFAULT_FUZZY_MIN
    try:
        value = float(raw)
    except ValueError:
        logger.warning(f"Invalid OPEN_NOTEBOOK_CITATION_FUZZY_MIN={raw!r}, using 85")
        return DEFAULT_FUZZY_MIN
    if not 0 < value <= 100:
        logger.warning(f"Invalid OPEN_NOTEBOOK_CITATION_FUZZY_MIN={raw!r}, using 85")
        return DEFAULT_FUZZY_MIN
    return value


# --- parsing -----------------------------------------------------------------

_BLOCK_OPEN = re.compile(r"<quotes>", re.I)
_BLOCK_CLOSE = re.compile(r"</quotes>", re.I)
P_REF = r"\[?\s*(?:P|passage\s*)\s*\d+\s*\]?"
LEGACY_REF = r"(?:source:)?[A-Za-z0-9_]+(?:#\d+)?"
QUOTE_LINE = re.compile(
    rf'^\s*\[(\d+)\]\s*({P_REF}|{LEGACY_REF})\s*[:\-–]?\s*["“«](.+?)["”»]\s*$',
    re.I,
)
P_NUM = re.compile(r"^\[?\s*(?:P|passage\s*)\s*(\d+)\s*\]?$", re.I)
MARKER = re.compile(r"\[(\d+(?:\s*,\s*\d+)*)\]")
BODY_P_REF = re.compile(r"\[\s*(P\s*\d+(?:\s*,\s*P\s*\d+)*)\s*\]", re.I)

ParsedQuote = Tuple[int, str, str]


def split_answer(text: str) -> Tuple[List[ParsedQuote], str, int]:
    """Split an answer into (quotes [(n, ref, quote)], body, body_offset).

    ``body`` is ``text[body_offset:]`` (after CRLF -> LF). Without a
    ``<quotes>`` block the whole text is the body. An unclosed block
    (cut-off answer) keeps the quote lines right after ``<quotes>`` and
    treats the rest as body. Malformed quote lines are skipped.
    """
    text = text.replace("\r\n", "\n")
    m_open = _BLOCK_OPEN.search(text)
    if not m_open:
        return [], text, 0
    m_close = _BLOCK_CLOSE.search(text, m_open.end())
    quotes: List[ParsedQuote] = []
    if m_close:
        for line in text[m_open.end() : m_close.start()].splitlines():
            qm = QUOTE_LINE.match(line)
            if qm:
                quotes.append((int(qm.group(1)), qm.group(2).strip(), qm.group(3)))
        offset = m_close.end()
        return quotes, text[offset:], offset
    pos = m_open.end()
    for line in text[pos:].splitlines(keepends=True):
        qm = QUOTE_LINE.match(line.rstrip("\n"))
        if qm:
            quotes.append((int(qm.group(1)), qm.group(2).strip(), qm.group(3)))
        elif line.strip():
            break
        pos += len(line)
    return quotes, text[pos:], pos


def ref_label(ref: str) -> Optional[str]:
    """``P3`` / ``p3`` / ``[P3]`` / ``P 3`` / ``passage 3`` -> ``"P3"``."""
    m = P_NUM.match(ref.strip())
    return f"P{int(m.group(1))}" if m else None


def resolve_ref(ref: str, labeled: Labeled) -> List[Tuple[str, RetrievedChunk]]:
    """Passages a quote reference points at in this turn (``[]`` = unknown).

    Labels first; then legacy ``source:x#33`` / ``x#33`` (source + order) and
    bare ``source:x`` (every passage of that source).
    """
    label = ref_label(ref)
    if label:
        return [(lb, c) for lb, c in labeled if lb == label]
    sid, _, order = ref.strip().partition("#")
    if not sid.startswith("source:"):
        sid = f"source:{sid}"
    if order:
        return [
            (lb, c)
            for lb, c in labeled
            if str(c.source_id) == sid and str(c.order) == order
        ]
    return [(lb, c) for lb, c in labeled if str(c.source_id) == sid]


def body_passage_refs(body: str) -> List[str]:
    """Labels written in the body as ``[P3]`` / ``[P3, P5]``."""
    out: List[str] = []
    for m in BODY_P_REF.finditer(body):
        for part in re.split(r"\s*,\s*", m.group(1)):
            label = ref_label(part)
            if label and label not in out:
                out.append(label)
    return out


def resolve_markers(
    body: str, quotes: Sequence[CitationQuote]
) -> Tuple[Dict[str, int], List[int]]:
    """Lenient body-marker rule (mirrored in frontend ``cited-answer.ts``).

    For each ``[k]`` (also ``[k][m]`` and ``[k, m]``): ``k`` is a quote ``n``
    -> ``n``; else the first quote (lowest ``n``) whose written ref is label
    ``Pk`` -> its ``n`` (the model wrote the label number as marker); else
    unresolved. Returns (``{str(k): n}``, unresolved ks in order).
    """
    ns = {q.n for q in quotes}
    by_label: Dict[int, int] = {}
    for q in sorted(quotes, key=lambda x: x.n):
        label = ref_label(q.ref)
        if label:
            by_label.setdefault(int(label[1:]), q.n)
    marker_map: Dict[str, int] = {}
    unresolved: List[int] = []
    for m in MARKER.finditer(body):
        for k in (int(x) for x in re.split(r"\s*,\s*", m.group(1))):
            if k in ns:
                marker_map[str(k)] = k
            elif k in by_label:
                marker_map[str(k)] = by_label[k]
            elif k not in unresolved:
                unresolved.append(k)
    return marker_map, unresolved


# --- normalization + verification -------------------------------------------

_CHAR_MAP = {
    "“": '"',
    "”": '"',
    "„": '"',
    "«": '"',
    "»": '"',
    "‘": "'",
    "’": "'",
    "‚": "'",
    "–": "-",
    "—": "-",
    "‐": "-",
    "‑": "-",
    "−": "-",
}


def normalize_with_map(s: str, drop_spaces: bool = False) -> Tuple[str, List[int]]:
    """Normalize for quote matching; ``idx_map[i]`` is the index in ``s`` of
    normalized char ``i``.

    NFKC (ligatures), curly quotes/dashes -> ASCII, soft hyphens dropped,
    line-break hyphenation (``-`` + newline) joined, whitespace collapsed
    (or dropped with ``drop_spaces``: PDF text often loses spaces between
    words, "Largermodelsoverfit"), lowercase.
    """
    out: List[str] = []
    idx: List[int] = []
    i, n = 0, len(s)
    while i < n:
        ch = s[i]
        if ch == "­":
            i += 1
            continue
        if ch in "-‐" and i + 1 < n:
            j = i + 1
            while j < n and s[j] in " \t":
                j += 1
            if j < n and s[j] == "\n":
                j += 1
                while j < n and s[j].isspace():
                    j += 1
                i = j
                continue
        if ch.isspace():
            if not drop_spaces and out and out[-1] != " ":
                out.append(" ")
                idx.append(i)
            i += 1
            continue
        for c in unicodedata.normalize("NFKC", ch):
            c = _CHAR_MAP.get(c, c)
            for low in c.lower():
                if low.isspace():
                    if not drop_spaces and out and out[-1] != " ":
                        out.append(" ")
                        idx.append(i)
                    continue
                out.append(low)
                idx.append(i)
        i += 1
    while out and out[-1] == " ":
        out.pop()
        idx.pop()
    return "".join(out), idx


@lru_cache(maxsize=512)
def _norm_cached(s: str, drop_spaces: bool) -> Tuple[str, Tuple[int, ...]]:
    """``normalize_with_map`` memoized: each chunk is normalized once, not
    once per quote."""
    norm, idx = normalize_with_map(s, drop_spaces)
    return norm, tuple(idx)


def _quote_core(quote: str) -> str:
    """Longest part of a quote shortened with an ellipsis, quotes stripped."""
    q = quote.strip().strip('"“”').strip()
    parts = [p.strip() for p in re.split(r"\.\.\.|…", q) if p.strip()]
    return max(parts, key=len) if parts else q


@dataclass
class QuoteMatch:
    status: QuoteStatus
    score: float
    start: Optional[int] = None
    end: Optional[int] = None
    verbatim: Optional[str] = None


# Longest cut word completed at the edge of a fuzzy match; more means the
# source text has lost its spaces and there is no word edge to find.
MAX_WORD_SNAP = 20


def _snap_to_words(content: str, start: int, end: int) -> Tuple[int, int]:
    """Widen a fuzzy slice to whole words, plus the sentence's end mark. A
    fuzzy alignment is as long as the quote, so its edges can cut words."""
    a = start
    while a > 0 and content[a].isalnum() and content[a - 1].isalnum():
        a -= 1
    if start - a <= MAX_WORD_SNAP:
        start = a
    b = end
    while b < len(content) and content[b - 1].isalnum() and content[b].isalnum():
        b += 1
    if b - end <= MAX_WORD_SNAP:
        end = b
        if end < len(content) and content[end - 1].isalnum() and content[end] in ".!?":
            end += 1
    return start, end


def verify_quote(quote: str, content: str, min_score: float) -> QuoteMatch:
    """Find ``quote`` in ``content``: exact normalized substring (with
    spaces, then with spaces dropped) -> ``verified``; else best fuzzy
    alignment (spaces dropped) >= ``min_score`` -> ``fuzzy``.
    ``verbatim`` is always ``content[start:end]``."""
    core = _quote_core(quote)
    nq, _ = normalize_with_map(core)
    nc, cmap = _norm_cached(content, False)
    if not nq or not nc:
        return QuoteMatch("not_found", 0.0)
    pos = nc.find(nq)
    status: QuoteStatus = "verified"
    score = 100.0
    if pos >= 0:
        a, b = pos, pos + len(nq)
    else:
        nq, _ = normalize_with_map(core, drop_spaces=True)
        nc, cmap = _norm_cached(content, True)
        pos = nc.find(nq)
        a, b = pos, pos + len(nq)
    if pos < 0:
        if len(nq) > len(nc):
            return QuoteMatch("not_found", 0.0)
        al = fuzz.partial_ratio_alignment(nq, nc)
        if al is None or al.score < min_score:
            return QuoteMatch("not_found", round(al.score if al else 0.0, 1))
        status, score = "fuzzy", float(al.score)
        a, b = al.dest_start, al.dest_end
    if b <= a:
        return QuoteMatch("not_found", 0.0)
    start, end = cmap[a], cmap[b - 1] + 1
    verbatim = content[start:end]
    lead = len(verbatim) - len(verbatim.lstrip())
    trail = len(verbatim) - len(verbatim.rstrip())
    start, end = start + lead, end - trail
    if status == "fuzzy":
        start, end = _snap_to_words(content, start, end)
    return QuoteMatch(status, round(score, 1), start, end, content[start:end])


def _best(
    text: str, cands: Sequence[Tuple[str, RetrievedChunk]], min_score: float
) -> Optional[Tuple[QuoteMatch, str, RetrievedChunk]]:
    best: Optional[Tuple[QuoteMatch, str, RetrievedChunk]] = None
    for label, c in cands:
        m = verify_quote(text, c.content or "", min_score)
        if m.status != "not_found" and (best is None or m.score > best[0].score):
            best = (m, label, c)
    return best


def resolve_quotes(
    parsed: Sequence[ParsedQuote], labeled: Labeled, min_score: float
) -> List[CitationQuote]:
    """Map parsed quote lines to this turn's passages and verify them.

    Best match among the referenced passages; else search every other passage
    of the turn (``remapped``). Not found anywhere: ``not_found`` when the ref
    named a known passage (kept on that passage), else ``unknown_passage``.
    Duplicate ``n``: first wins. At most ``MAX_QUOTES`` quotes are kept.
    """
    quotes: List[CitationQuote] = []
    seen: set[int] = set()
    for n, ref, text in parsed:
        if n in seen:
            continue
        if len(quotes) >= MAX_QUOTES:
            logger.warning(f"citations: more than {MAX_QUOTES} quotes, rest dropped")
            break
        seen.add(n)
        q = CitationQuote(n=n, ref=ref, quote=text)
        cands = resolve_ref(ref, labeled)
        best = _best(text, cands, min_score)
        if best is None:
            others = [(lb, c) for lb, c in labeled if all(lb != x for x, _ in cands)]
            best = _best(text, others, min_score)
            q.remapped = best is not None
        if best is not None:
            m, label, c = best
            q.status, q.score = m.status, m.score
            q.start, q.end, q.verbatim = m.start, m.end, m.verbatim
        elif cands:
            label, c = cands[0]
            q.status = "not_found"
        else:
            q.status = "unknown_passage"
            quotes.append(q)
            continue
        q.label, q.chunk_id = label, str(c.id)
        q.source_id, q.order = str(c.source_id), c.order
        quotes.append(q)
    return quotes


# --- orchestration ------------------------------------------------------------


def _ms(t0: float) -> float:
    return round((time.perf_counter() - t0) * 1000, 1)


def build_citations(
    answer: str,
    chunks: Sequence[RetrievedChunk],
    *,
    labeled: Optional[Labeled] = None,
) -> MessageCitations:
    """Parse and verify one answer against this turn's chunks.

    ``labeled`` overrides the default labelling (``label_passages(chunks)``,
    the one the prompt used), e.g. labels in given order for the verify
    endpoint. Sync, CPU-bound (fuzzy match): async callers run it with
    ``asyncio.to_thread``.
    """
    t0 = time.perf_counter()
    pairs = list(labeled) if labeled is not None else label_passages(chunks)
    parsed, body, offset = split_answer(answer)
    t1 = time.perf_counter()
    quotes = resolve_quotes(parsed, pairs, fuzzy_min())
    verify_ms = _ms(t1)
    marker_map, unresolved = resolve_markers(body, quotes)

    by_label = {lb: c for lb, c in pairs}
    wanted = [q.label for q in quotes if q.label] + body_passage_refs(body)
    passages: Dict[str, CitationPassage] = {}
    for label in wanted:
        c = by_label.get(label)
        if c is None or label in passages:
            continue
        passages[label] = CitationPassage(
            label=label,
            chunk_id=str(c.id),
            source_id=str(c.source_id),
            source_title=c.source_title,
            order=c.order,
            content=c.content or "",
        )

    timings = {"verify": verify_ms, "total": _ms(t0)}
    statuses: Dict[str, int] = {}
    for q in quotes:
        statuses[q.status] = statuses.get(q.status, 0) + 1
    lenient = sum(1 for k, n in marker_map.items() if int(k) != n)
    logger.info(
        f"citations quotes={len(quotes)} {statuses} "
        f"remapped={sum(q.remapped for q in quotes)} lenient_markers={lenient} "
        f"unresolved={len(unresolved)} ms={timings['total']}"
    )
    return MessageCitations(
        quotes=quotes,
        passages=passages,
        marker_map=marker_map,
        unresolved_markers=unresolved,
        body_offset=offset,
        timings_ms=timings,
    )
