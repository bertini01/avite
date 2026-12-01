from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class CriterionEvidence:
    criterion: str
    decision: str
    source_field: str
    evidence: str
    confidence: str
    explanation: str
    missing_information: str = ""


@dataclass(frozen=True)
class OpportunityListing:
    source_id: str
    external_id: str
    title: str
    company: str
    category: str
    work_type: str
    location: str
    salary: str
    description: str
    source_url: str
    application_url: str | None
    published_at: str
    tags: tuple[str, ...] = ()
    expires_at: str = ""
    seniority: str = ""


@dataclass(frozen=True)
class Evaluation:
    eligibility: str
    criteria: dict[str, str]
    score: int
    reasons: tuple[str, ...] = ()
    profile_matches: tuple[str, ...] = ()
    document_hints: tuple[str, ...] = ()
    missing_skills: tuple[str, ...] = ()
    unclear_requirements: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    provenance: tuple[str, ...] = ()
    application_requirement_hints: tuple[str, ...] = ()
    evaluated_at: str = ""
    suitability: str = "unassessed"
    criterion_evidence: tuple[CriterionEvidence, ...] = ()


@dataclass(frozen=True)
class OpportunityRecord:
    id: int
    source_id: str
    external_id: str
    title: str
    company: str
    category: str
    work_type: str
    location: str
    salary: str
    description: str
    source_url: str
    application_url: str | None
    published_at: str
    disposition: str
    application_status: str
    notes: str
    deadline: str | None
    duplicate_of: int | None
    last_seen_at: str
    availability_status: str = "unknown"
    availability_verified_at: str | None = None
    evaluation_stale: bool = False
    evaluation: Evaluation | None = None
    expires_at: str = ""
    seniority: str = ""


@dataclass(frozen=True)
class DiscoveryOutcome:
    records: tuple[OpportunityRecord, ...] = ()
    errors: tuple[str, ...] = ()
    fetched_count: int = 0
    used_cache: bool = False
    source_names: tuple[str, ...] = field(default_factory=tuple)
