"""Research R3: evidence extraction and comparison over stored sources (no network).

Rules enforced in code:
* A quotation is stored only as the ORIGINAL characters of the stored document, with
  offsets, and only if ``document[start:end] == quote``. A model-suggested quote is
  accepted only if it can be located in the passage (whitespace differences tolerated,
  original text stored); otherwise it is rejected and counted.
* Classifications: supports / contradicts / context / insufficient / unrelated. Model
  classifications are 'provisional' until the user confirms or changes them. Without a
  model, relevant passages are recorded as 'context' (relation unknown), never forced
  into support or contradiction.
* Comparison is deterministic: identical or syndicated text counts as ONE source group,
  differing figures and years are flagged (with dates, because scope and time may
  explain them), definitions are shown side by side, and no numeric confidence is
  invented. Source quality is a separate list of facts.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from dataclasses import dataclass, field
from datetime import date
from typing import Protocol, Sequence
from urllib.parse import urlsplit

from avite.errors import AviteError, NotFoundError, ValidationError
from avite.memory.database import Database, utc_now

CLASSES = ("supports", "contradicts", "context", "insufficient", "unrelated")
MAX_PASSAGE = 500
MAX_PASSAGES_PER_SOURCE = 3
MAX_SOURCES = 20
MIN_KEYWORD_HITS = 1


def sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# -- passages and quotation verification -------------------------------------------------------
@dataclass(frozen=True)
class Passage:
    start: int
    end: int
    text: str


_SENTENCE = re.compile(r"[^\n.!?]+(?:[.!?]+[\"')\]]*|$)")


def passages(document: str, max_chars: int = MAX_PASSAGE) -> list[Passage]:
    """Sentences (with exact offsets), short ones merged with their neighbour within a line."""
    out: list[Passage] = []
    for m in _SENTENCE.finditer(document):
        start, end = m.start(), m.end()
        while start < end and document[start].isspace():
            start += 1
        while end > start and document[end - 1].isspace():
            end -= 1
        if end - start < 3:
            continue
        prev = out[-1] if out else None
        if (prev and end - prev.start <= max_chars and "\n" not in document[prev.end:start]
                and (prev.end - prev.start < 60 or end - start < 60)):
            out[-1] = Passage(prev.start, end, document[prev.start:end])
        elif end - start <= max_chars:
            out.append(Passage(start, end, document[start:end]))
        else:  # very long run-on text: cut at word boundaries
            pos = start
            while pos < end:
                cut = min(end, pos + max_chars)
                if cut < end:
                    space = document.rfind(" ", pos, cut)
                    cut = space if space > pos else cut
                out.append(Passage(pos, cut, document[pos:cut]))
                pos = cut + 1 if cut < end and document[cut] == " " else cut
    return out


# A bibliography entry describes another document (its authors, title, publication and retrieval dates),
# not the world. Its dates are publication or access dates, so year and scope checks cannot judge it,
# and the 1.5B model read such lines as support (R3 validation, 2026-11-28: C55, C57). The cited work
# can be added as its own source. Structural signals only; no claim-specific wording.
_REFERENCE_HEADINGS = frozenset({
    "references", "citations", "notes and references", "references and notes", "bibliography", "works cited",
    "general and cited references", "cited references", "further reading", "external links", "literature cited",
    "footnotes and references", "sources",
})
_CITATION_META = re.compile(r"\bRetrieved (?:\d|[A-Z][a-z]+ \d)|\bArchived from the original\b|\bISBN\b|\bdoi(?::|\.org/)"
                            r"|\bPMID\b|https?://\S+\s*$", re.I)
_ENTRY_START = re.compile(r"^(?:↑|\^|[-*•●]|\d{1,3}[.)]?\s|(?:\d{1,3} )+)")


def reference_spans(document: str) -> list[tuple[int, int]]:
    """Character ranges that are reference lists or single citation entries.

    A) A section whose heading is a reference heading. Wikipedia headings are followed by an
       "[edit]" line, which also marks where the next section starts. A heading recognised only by
       its title (other sites) ends at the first long prose line that neither starts like a list
       entry nor carries citation metadata.
    B) Outside such sections, a line starting with the backlink arrow "↑" that carries citation
       metadata (Retrieved ..., Archived from the original, ISBN, doi, PMID). Arrow lines without
       metadata (explanatory notes) are kept.
    """
    lines = document.split("\n")
    offsets, pos = [], 0
    for line in lines:
        offsets.append(pos)
        pos += len(line) + 1
    spans: list[tuple[int, int]] = []
    region: int | None = None  # start offset of an open reference region
    title_only = False
    for i, line in enumerate(lines):
        text = line.strip()
        following = next((x.strip() for x in lines[i + 1:i + 3] if x.strip()), "")
        edit_heading = following == "[edit]" and 0 < len(text) <= 60 and text != "[edit]"
        named = text.lower() in _REFERENCE_HEADINGS
        if edit_heading or named:
            if region is not None and (edit_heading or not named):
                spans.append((region, offsets[i]))
                region = None
            if named and region is None:
                region, title_only = offsets[i], not edit_heading
            continue
        if region is not None:
            if title_only and len(text) >= 200 and not _CITATION_META.search(text) and not _ENTRY_START.match(text):
                spans.append((region, offsets[i]))  # prose again: the reference list has ended
                region = None
            continue
        if text.startswith("↑") and _CITATION_META.search(text):
            spans.append((offsets[i], offsets[i] + len(line)))
    if region is not None:
        spans.append((region, len(document)))
    return spans


def evidence_passages(document: str) -> list[Passage]:
    """Passages that may serve as evidence: all passages except reference lists and citation entries."""
    spans = reference_spans(document)
    return [p for p in passages(document) if not any(s <= p.start and p.end <= e for s, e in spans)]


def verify_quote(document: str, quote: str, start: int, end: int) -> bool:
    return 0 <= start < end <= len(document) and document[start:end] == quote


def locate(document: str, quote: str, within: Passage) -> tuple[int, int] | None:
    """Find ``quote`` inside the passage. Exact match first; otherwise match ignoring
    whitespace differences and map back to the ORIGINAL offsets. None if not found."""
    quote = quote.strip().strip('"“”')
    if len(quote) < 8:
        return None
    segment = document[within.start:within.end]
    i = segment.find(quote)
    if i >= 0:
        return within.start + i, within.start + i + len(quote)
    norm_chars, index = [], []
    prev_space = False
    for pos, ch in enumerate(segment):
        if ch.isspace():
            if prev_space:
                continue
            ch, prev_space = " ", True
        else:
            prev_space = False
        norm_chars.append(ch)
        index.append(pos)
    norm_segment = "".join(norm_chars)
    norm_quote = " ".join(quote.split())
    j = norm_segment.find(norm_quote)
    if j < 0:
        return None
    return within.start + index[j], within.start + index[j + len(norm_quote) - 1] + 1


# -- ranking -------------------------------------------------------------------------------------
_WORD = re.compile(r"[a-z0-9]+")
_STOP = set("the a an of in on to and or for is are was were be by with as at from that this it its than "
            "there their have has had not no do does did more most less which who what when how".split())


def terms(text: str) -> set[str]:
    return {w[:6] for w in _WORD.findall(text.lower()) if w not in _STOP and len(w) > 2}


class Embedder(Protocol):
    def embed(self, texts: list[str]) -> list[list[float]]: ...


def rank_passages(claim: str, items: Sequence[Passage], embedder: Embedder | None = None,
                  limit: int = MAX_PASSAGES_PER_SOURCE) -> list[tuple[Passage, float]]:
    claim_terms = terms(claim)
    trend_claim = claim_direction(claim) is not None
    pre = []
    for p in items:
        hits = len(claim_terms & terms(p.text))
        if hits >= MIN_KEYWORD_HITS:
            # A claim about a change ("fell", "rose") is settled by passages that state a change:
            # explicit figure comparisons first, then trend words (live WHO run, 2026-11-28).
            bonus = (2 if numeric_trends(p.text) else 1 if (_UP.search(p.text) or _DOWN.search(p.text)) else 0)                 if trend_claim else 0
            pre.append((p, hits + bonus))
    pre.sort(key=lambda x: -x[1])
    pre = pre[:60]  # bounded work per source on this hardware
    if not pre:
        return []
    denom = max(len(claim_terms), 1)
    keyword = [(p, min(hits / denom, 1.0)) for p, hits in pre[:limit] if hits / denom >= 0.34]  # precision first
    if embedder is not None:
        try:
            vectors = embedder.embed([claim] + [p.text for p, _ in pre])
            q = vectors[0]
            scored = [(p, sum(a * b for a, b in zip(q, v))) for (p, _), v in zip(pre, vectors[1:])]
            semantic = sorted([x for x in scored if x[1] >= 0.30], key=lambda x: -x[1])[:limit]
            # Hybrid (live run 2026-11-28: semantic ranking alone dropped the decisive passage
            # "610 000 in 2024 compared to 598 000 in 2023", which keyword ranking had found).
            chosen = {id(p): (p, sc) for p, sc in semantic}
            for p, sc in keyword[:2]:
                chosen.setdefault(id(p), (p, sc))
            return list(chosen.values())[:limit + 2]
        except Exception:
            pass  # degrade to keyword ranking
    return keyword


# -- classification ----------------------------------------------------------------------------------
@dataclass
class Judgement:
    relation: str
    quote: str | None = None
    reason: str | None = None


class Classifier(Protocol):
    method: str

    def judge(self, claim: str, passage: str) -> Judgement | None: ...


# -- deterministic checks on model judgements -----------------------------------------------------------
# Measured 2026-11-27 (scripts/evidence_eval.py): qwen2.5-1.5b labelled contradicting passages
# ("only 41%", "without a bank account", "introduced in 2008") as SUPPORTS; supports precision 0.44.
# These checks can only DOWNGRADE a judgement to 'insufficient' (with the reason); they never
# upgrade anything and never invent a contradiction.
_NEGATION = re.compile(r"\b(not|no|without|never|none|neither|nor|cannot|isn't|aren't|wasn't|weren't|doesn't|don't|didn't)\b|n't\b", re.I)
_MAJORITY = re.compile(r"\b(most|majority|more than half|nearly all|almost all)\b", re.I)
_PERCENT = re.compile(r"(\d+(?:\.\d+)?)\s*(?:%|percent|per cent)", re.I)
_COMMON_START = set("most many some the a an all few no it this there these those mobile malaria in on at by for of "
                    "more less every each several".split())


def _entities(claim: str) -> set[str]:
    words = re.findall(r"[A-Za-z][\w'-]*", claim)
    out = set()
    for i, w in enumerate(words):
        if not w[0].isupper():
            continue
        if i == 0 and w.lower() in _COMMON_START:
            continue
        out.add(w.lower())
    return out


_DOWN = re.compile(r"\b(fell|fall|falls|fallen|declin\w*|decreas\w*|dropp?\w*|reduc\w*|lower\w*|shrank|shrunk|"
                   r"down)\b", re.I)
_UP = re.compile(r"\b(rose|rise|rises|risen|increas\w*|grew|grow\w*|growth|higher|climb\w*|surg\w*|up)\b", re.I)
_NUM = r"(\d{1,3}(?:[ ,\u00a0]\d{3})+|\d+(?:\.\d+)?)\s*(million|billion|thousand)?"
_COMPARED = re.compile(_NUM + r"\s+in\s+((?:19|20)\d\d)\s+(?:compared (?:to|with)|versus|vs\.?|up from|down from)\s+"
                       + _NUM + r"\s+in\s+((?:19|20)\d\d)", re.I)
_FROM_TO = re.compile(r"from\s+" + _NUM + r"\s+in\s+((?:19|20)\d\d)\s+to\s+" + _NUM + r"\s+in\s+((?:19|20)\d\d)", re.I)
_SCALE = {None: 1, "": 1, "thousand": 1e3, "million": 1e6, "billion": 1e9}


def claim_direction(claim: str) -> str | None:
    down, up = bool(_DOWN.search(claim)), bool(_UP.search(claim))
    return "down" if down and not up else "up" if up and not down else None


def _number(text: str, scale: str | None) -> float:
    return float(re.sub(r"[ ,\u00a0]", "", text)) * _SCALE[(scale or "").lower()]


def numeric_trends(passage: str) -> list[tuple[str, float, str, float]]:
    """(earlier year, value, later year, value) pairs stated explicitly in the passage."""
    out = []
    for m in _COMPARED.finditer(passage):
        a = (m.group(3), _number(m.group(1), m.group(2)))
        b = (m.group(6), _number(m.group(4), m.group(5)))
        out.append((*min(a, b), *max(a, b)))
    for m in _FROM_TO.finditer(passage):
        a = (m.group(3), _number(m.group(1), m.group(2)))
        b = (m.group(6), _number(m.group(4), m.group(5)))
        out.append((*min(a, b), *max(a, b)))
    return [(y1, v1, y2, v2) for y1, v1, y2, v2 in out if y1 != y2]


def rule_relation(claim: str, passage: str) -> tuple[str, str] | None:
    """A deterministic relation when the passage states an explicit numeric change and the
    claim states a direction (fell/rose). None when there is nothing unambiguous to compare."""
    direction = claim_direction(claim)
    if direction is None or any(e not in passage.lower() for e in _entities(claim)):
        return None
    trends = numeric_trends(passage)
    if not trends:
        return None
    y1, v1, y2, v2 = trends[0]
    if v1 == v2:
        return None
    actual = "up" if v2 > v1 else "down"
    change = f"the passage's figures went {'up' if actual == 'up' else 'down'} from {v1:,.0f} ({y1}) to {v2:,.0f} ({y2})"
    return ("supports", change) if actual == direction else ("contradicts", change)


def check_judgement(claim: str, passage: str, relation: str) -> tuple[str, str | None]:
    """Validate a model relation against simple, explainable text facts."""
    if relation not in ("supports", "contradicts"):
        return relation, None
    lower = passage.lower()
    missing = [e for e in _entities(claim) if e not in lower]
    if missing:
        return "insufficient", f"downgraded from {relation}: the passage does not mention {', '.join(sorted(missing))} (scope may differ)"
    if relation != "supports":
        return relation, None
    claim_years, passage_years = set(_YEAR.findall(claim)), set(_YEAR.findall(passage))
    if claim_years and passage_years and not claim_years & passage_years:
        return "insufficient", (f"downgraded from supports: the passage gives {', '.join(sorted(passage_years))}, "
                                f"not {', '.join(sorted(claim_years))} (possible contradiction)")
    if _MAJORITY.search(claim):
        values = [float(v) for v in _PERCENT.findall(passage)]
        if values and max(values) < 50:
            return "insufficient", f"downgraded from supports: {max(values):g}% is not a majority (possible contradiction)"
    if _NEGATION.search(passage) and not _NEGATION.search(claim):
        return "insufficient", "downgraded from supports: the passage contains a negation; check its meaning"
    direction = claim_direction(claim)
    if direction is not None:
        opposite = _UP if direction == "down" else _DOWN
        same = _DOWN if direction == "down" else _UP
        if opposite.search(passage) and not same.search(passage):
            return "insufficient", (f"downgraded from supports: the claim says it went {direction}, the passage describes "
                                    "the opposite movement (possible contradiction)")
        if not same.search(passage) and not numeric_trends(passage):
            return "insufficient", "downgraded from supports: the passage gives a level, not a change over time"
    return relation, None


# -- storage --------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Claim:
    id: int
    text: str
    origin: str
    created_at: str


@dataclass(frozen=True)
class Evidence:
    id: int
    claim_id: int
    source_id: int
    quote: str
    start: int
    end: int
    quote_sha256: str
    doc_sha256: str
    classification: str
    classified_by: str
    status: str
    method: str
    rationale: str | None
    relevance: float | None
    created_at: str


class EvidenceStore:
    def __init__(self, db: Database) -> None:
        self.db = db

    def add_claim(self, text: str, origin: str = "user") -> Claim:
        text = " ".join(text.split())
        if not 3 <= len(text) <= 500:
            raise ValidationError("A claim must be 3-500 characters.")
        now = utc_now()
        with self.db.transaction():
            cur = self.db.execute("INSERT INTO research_claims (text, origin, created_at) VALUES (?, ?, ?)",
                                  (text, origin, now))
        return Claim(int(cur.lastrowid), text, origin, now)

    def claim(self, claim_id: int) -> Claim:
        row = self.db.execute("SELECT * FROM research_claims WHERE id = ?", (claim_id,)).fetchone()
        if row is None:
            raise NotFoundError(f"Claim #{claim_id} does not exist.")
        return Claim(row["id"], row["text"], row["origin"], row["created_at"])

    def claims(self) -> list[tuple[Claim, int]]:
        rows = self.db.execute(
            "SELECT c.*, (SELECT COUNT(*) FROM research_evidence e WHERE e.claim_id = c.id AND e.status != 'rejected')"
            " AS n FROM research_claims c ORDER BY c.id").fetchall()
        return [(Claim(r["id"], r["text"], r["origin"], r["created_at"]), r["n"]) for r in rows]

    def add(self, claim_id: int, source_id: int, document: str, start: int, end: int, classification: str,
            classified_by: str, method: str, rationale: str | None, relevance: float | None) -> Evidence | None:
        quote = document[start:end]
        if classification not in CLASSES or not verify_quote(document, quote, start, end):
            raise ValidationError("Evidence must be an exact, verifiable quotation.")
        now = utc_now()
        status = "confirmed" if classified_by == "user" else "provisional"
        try:
            with self.db.transaction():
                cur = self.db.execute(
                    "INSERT INTO research_evidence (claim_id, source_id, quote, start_offset, end_offset, quote_sha256,"
                    " doc_sha256, classification, classified_by, status, method, rationale, relevance, created_at,"
                    " updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (claim_id, source_id, quote, start, end, sha(quote), sha(document), classification, classified_by,
                     status, method, (rationale or "")[:300] or None, relevance, now, now))
        except sqlite3.IntegrityError:
            return None  # the same quotation for the same claim and source is already recorded
        return self.get(int(cur.lastrowid))

    def get(self, evidence_id: int) -> Evidence:
        row = self.db.execute("SELECT * FROM research_evidence WHERE id = ?", (evidence_id,)).fetchone()
        if row is None:
            raise NotFoundError(f"Evidence #{evidence_id} does not exist.")
        return _evidence(row)

    def for_claim(self, claim_id: int, include_rejected: bool = False) -> list[Evidence]:
        sql = "SELECT * FROM research_evidence WHERE claim_id = ?" + ("" if include_rejected else " AND status != 'rejected'")
        return [_evidence(r) for r in self.db.execute(sql + " ORDER BY id", (claim_id,))]

    def set_classification(self, evidence_id: int, classification: str) -> Evidence:
        if classification not in CLASSES:
            raise ValidationError(f"Use one of: {', '.join(CLASSES)}.")
        self.get(evidence_id)
        with self.db.transaction():
            self.db.execute("UPDATE research_evidence SET classification = ?, classified_by = 'user', status = 'confirmed',"
                            " updated_at = ? WHERE id = ?", (classification, utc_now(), evidence_id))
        return self.get(evidence_id)

    def reject(self, evidence_id: int) -> Evidence:
        self.get(evidence_id)
        with self.db.transaction():
            self.db.execute("UPDATE research_evidence SET status = 'rejected', updated_at = ? WHERE id = ?",
                            (utc_now(), evidence_id))
        return self.get(evidence_id)


def _evidence(r) -> Evidence:
    return Evidence(r["id"], r["claim_id"], r["source_id"], r["quote"], r["start_offset"], r["end_offset"],
                    r["quote_sha256"], r["doc_sha256"], r["classification"], r["classified_by"], r["status"],
                    r["method"], r["rationale"], r["relevance"], r["created_at"])


# -- extraction ----------------------------------------------------------------------------------------
@dataclass
class ExtractionReport:
    claim: Claim
    sources_examined: int = 0
    sources_without_evidence: list[int] = field(default_factory=list)
    added: list[Evidence] = field(default_factory=list)
    already_recorded: int = 0
    model_quotes_rejected: int = 0
    model_failures: int = 0  # the model answered, but the answer was unusable
    model_unavailable: str | None = None  # the model could not be used at all (reason shown to the user)


class EvidenceExtractor:
    def __init__(self, store: EvidenceStore, library, *, embedder: Embedder | None = None,
                 classifier: Classifier | None = None) -> None:
        self.store = store
        self.library = library
        self.embedder = embedder
        self.classifier = classifier

    def extract(self, claim_id: int, source_ids: Sequence[int] | None = None) -> ExtractionReport:
        claim = self.store.claim(claim_id)
        sources = [self.library.get(i) for i in source_ids] if source_ids else \
            [s for s in self.library.list() if s.status == "ok"]
        sources = [s for s in sources if s.status == "ok"][:MAX_SOURCES]
        report = ExtractionReport(claim)
        for source in sources:
            doc = self.library.document(source.id)
            if doc is None or not doc.text:
                continue
            report.sources_examined += 1
            found = 0
            for passage, score in rank_passages(claim.text, evidence_passages(doc.text), self.embedder):
                start, end = passage.start, passage.end
                relation, by, method, reason = "context", "rule", self._method(), "relevant passage; relation not judged"
                numeric = rule_relation(claim.text, passage.text)
                if self.classifier is not None and report.model_unavailable is None:
                    try:
                        j = self.classifier.judge(claim.text, passage.text)
                    except AviteError as exc:  # e.g. model file missing, not enough RAM: stop asking it
                        report.model_unavailable = str(exc)
                        j = None
                    except Exception as exc:  # a defect in the model path: report it, keep the evidence
                        report.model_unavailable = f"{type(exc).__name__}: {exc}"
                        j = None
                    if report.model_unavailable is not None:
                        pass  # recorded below as 'context' (relation not judged)
                    elif j is None or j.relation not in CLASSES:
                        report.model_failures += 1
                    else:
                        relation, note = check_judgement(claim.text, passage.text, j.relation)
                        by, reason = "model", f"[{note}] {j.reason or ''}".strip() if note else j.reason
                        if j.quote:
                            span = locate(doc.text, j.quote, passage)
                            if span is None:
                                report.model_quotes_rejected += 1  # not in the text: never stored as a quote
                            else:
                                start, end = span
                if numeric is not None:  # explicit figures decide; the model's view does not override arithmetic
                    relation, by = numeric
                    by, reason = "rule", f"computed from stated figures: {numeric[1]}"
                    start, end = passage.start, passage.end
                if relation == "unrelated":
                    continue
                ev = self.store.add(claim.id, source.id, doc.text, start, end, relation, by, method, reason, round(score, 3))
                if ev is None:
                    report.already_recorded += 1
                else:
                    report.added.append(ev)
                    found += 1
            if not found:
                report.sources_without_evidence.append(source.id)
        return report

    def _method(self) -> str:
        parts = ["passages", "minilm" if self.embedder is not None else "keywords"]
        if self.classifier is not None:
            parts.append(self.classifier.method)
        return "+".join(parts)


# -- comparison -------------------------------------------------------------------------------------------
_FIGURE = re.compile(r"(\d{1,3}(?:[,\s]\d{3})+|\d+(?:\.\d+)?)\s*(%|percent|per cent|million|billion|thousand)", re.I)
_YEAR = re.compile(r"\b(19[5-9]\d|20[0-4]\d)\b")
_DEFINITION = re.compile(r"\b(is defined as|refers to|is a term for|means that|is the term for|defined as)\b", re.I)
_UNIT = {"%": "%", "percent": "%", "per cent": "%", "million": "million", "billion": "billion", "thousand": "thousand"}


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


def independent_groups(evidence: Sequence[Evidence], source_hash: dict[int, str | None]) -> dict[int, int]:
    """Map source id -> group id. Same document hash, or the same quotation text appearing in
    two sources (syndicated or copied content), puts sources in one group."""
    parent = {e.source_id: e.source_id for e in evidence}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a, b):
        parent[find(a)] = find(b)

    by_hash: dict[str, int] = {}
    by_quote: dict[str, int] = {}
    for e in evidence:
        h = source_hash.get(e.source_id)
        if h:
            if h in by_hash:
                union(e.source_id, by_hash[h])
            by_hash.setdefault(h, e.source_id)
        key = _norm(e.quote)
        if len(key) >= 40:
            if key in by_quote:
                union(e.source_id, by_quote[key])
            by_quote.setdefault(key, e.source_id)
    return {s: find(s) for s in parent}


@dataclass
class Comparison:
    status: str
    groups: dict[str, int]  # classification -> number of independent source groups
    figure_conflicts: list[str]
    year_differences: list[str]
    definitions: list[str]
    duplicates: list[str]
    notes: list[str]


def compare(evidence: Sequence[Evidence], source_info: dict[int, dict]) -> Comparison:
    active = [e for e in evidence if e.status != "rejected" and e.classification != "unrelated"]
    groups = independent_groups(active, {sid: info.get("sha") for sid, info in source_info.items()})
    counts = {c: len({groups[e.source_id] for e in active if e.classification == c}) for c in CLASSES[:4]}
    sup, con = counts["supports"], counts["contradicts"]
    if sup and con:
        status = f"Contested: {sup} independent source group(s) support it, {con} contradict it."
    elif sup:
        status = f"Supported by {sup} independent source group(s)" + (" (a single source: weak)." if sup == 1 else ".")
    elif con:
        status = f"Contradicted by {con} independent source group(s)" + (" (a single source: weak)." if con == 1 else ".")
    else:
        status = "Insufficient evidence: no stored passage clearly supports or contradicts the claim."
    notes = []
    if any(e.status == "provisional" and e.classified_by == "model" for e in active):
        notes.append("Some classifications are model suggestions (provisional) until you confirm them with 'research mark'.")
    if any(e.classified_by == "rule" for e in active):
        notes.append("Passages marked 'context' were found relevant, but whether they support the claim was not judged.")

    figures: dict[str, list[tuple[str, Evidence]]] = {}
    for e in active:
        for value, unit in _FIGURE.findall(e.quote):
            figures.setdefault(_UNIT[unit.lower()], []).append((value.replace(",", "").replace(" ", ""), e))
    conflicts = []
    for unit, items in figures.items():
        by_group: dict[int, set[str]] = {}
        for value, e in items:
            by_group.setdefault(groups[e.source_id], set()).add(value)
        values = {v for vs in by_group.values() for v in vs}
        if len(values) > 1 and len(by_group) > 1:
            listing = "; ".join(f"{v}{'' if unit == '%' else ' '}{unit} (source #{e.source_id}"
                                f"{', ' + source_info[e.source_id]['date'] if source_info[e.source_id].get('date') else ''})"
                                for v, e in items)
            conflicts.append(f"Different figures: {listing}. Check whether they measure the same thing, place and time.")
    years: dict[int, set[str]] = {}
    for e in active:
        ys = set(_YEAR.findall(e.quote))
        if ys:
            years.setdefault(groups[e.source_id], set()).update(ys)
    year_notes = []
    if len(years) > 1 and len({frozenset(v) for v in years.values()}) > 1:
        year_notes.append("Sources refer to different years (" + ", ".join(sorted({y for v in years.values() for y in v}))
                          + "); differences may reflect change over time rather than disagreement.")
    definitions = [f"source #{e.source_id}: \"{e.quote[:160]}\"" for e in active if _DEFINITION.search(e.quote)]
    if len({groups[e.source_id] for e in active if _DEFINITION.search(e.quote)}) < 2:
        definitions = []  # only worth showing when more than one source defines the term
    dup_notes = []
    for group in set(groups.values()):
        members = sorted(s for s, g in groups.items() if g == group)
        if len(members) > 1:
            dup_notes.append(f"Sources {', '.join('#' + str(m) for m in members)} share the same text: counted once.")
    return Comparison(status, counts, conflicts, year_notes, definitions, dup_notes, notes)


# -- source quality (facts, not scores) ----------------------------------------------------------------------
def source_profile(source, discovery_rows: Sequence[dict], document) -> list[str]:
    host = (urlsplit(source.final_url or source.url).hostname or "").lower()
    providers = {d["provider"] for d in discovery_rows}
    ids = [d["identifier"] for d in discovery_rows if d.get("identifier")]
    if host.endswith("wikipedia.org"):
        kind = "encyclopedia article (tertiary source, collaboratively edited)"
    elif host.endswith("arxiv.org") or "arxiv" in providers:
        kind = "preprint (may not be peer-reviewed)"
    elif any(i.startswith("doi:") for i in ids):
        kind = "scholarly record with a DOI (peer review not verified by Avite)"
    elif host.endswith("stackoverflow.com"):
        kind = "community Q&A"
    elif host.endswith("github.com"):
        kind = "software project page"
    elif host.endswith("ycombinator.com"):
        kind = "discussion forum"
    elif host.endswith((".gov", ".int")) or ".gov." in host or host.endswith(".gov.rw"):
        kind = "government or intergovernmental site"
    else:
        kind = "web page (type unknown)"
    facts = [kind]
    dated = next((d for d in discovery_rows if d.get("published")), None)
    published = (dated["published"] if dated else None) or (document.published if document else None)
    if published:
        kind_of_date = dated["date_kind"] if dated and dated.get("date_kind") else "published"
        facts.append(f"{kind_of_date}: {published}" + _age(published))
    else:
        facts.append("no publication date found")
    authors = []
    for d in discovery_rows:
        authors += json.loads(d.get("authors") or "[]")
    if not authors and document and document.author:
        authors = [document.author]
    facts.append("authors: " + (", ".join(authors[:3]) + (" et al." if len(authors) > 3 else "") if authors
                                else "no author information"))
    facts.append(f"retrieved: {source.retrieved_at[:10]}")
    return facts


def _age(value: str) -> str:
    try:
        year = int(value[:4])
    except ValueError:
        return ""
    years = date.today().year - year
    return f" ({years} year{'s' if years != 1 else ''} old)" if years >= 1 else ""
