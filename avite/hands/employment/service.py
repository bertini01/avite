from __future__ import annotations

import hashlib
import io
import json
import math
import os
import re
import tempfile
import uuid
import xml.etree.ElementTree as ET
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Iterable
from urllib.parse import urlsplit

from avite.errors import ValidationError
from avite.hands.employment.models import (
    CriterionEvidence, DiscoveryOutcome, Evaluation, OpportunityListing, OpportunityRecord,
)
from avite.hands.employment.sources import EmploymentSource, EmploymentSourceError, TECHNICAL_CATEGORIES
from avite.memory.database import Database

MAX_DOCUMENT_BYTES = 25 * 1024 * 1024
MAX_DOCUMENT_TEXT_CHARS = 200_000
MAX_MATCHING_DOCUMENT_TEXT_CHARS = 1_000_000
MAX_PROFILE_ENTRY_CHARS = 500
MAX_NOTE_CHARS = 1000

PROFILE_FIELDS = frozenset({
    "verified_qualification", "demonstrated_skill", "self_reported_skill", "project_experience",
    "employment_experience", "education", "availability", "work_preference",
})
DOCUMENT_CATEGORIES = frozenset({
    "cv", "academic_certificate", "professional_certificate", "project", "other",
})
APPLICATION_STATUSES = frozenset({
    "not_started", "preparing", "submitted", "interviewing", "rejected", "offer", "withdrawn",
})
FILTER_KEYS = frozenset({
    "home_country", "paid_only", "include_internships", "avoid_fixed_full_time",
    "university_schedule", "technical_priority",
})
SKILL_TERMS = (
    "python", "javascript", "typescript", "java", "c++", "c#", "go", "rust", "sql", "react",
    "node.js", "html", "css", "django", "flask", "fastapi", "postgresql", "mongodb", "aws",
    "azure", "gcp", "linux", "git", "docker", "kubernetes", "machine learning", "data analysis",
    "cybersecurity", "networking", "cloud computing", "api development",
)
_FIXED_SCHEDULE = re.compile(
    r"\b(?:fixed schedule|fixed hours|0?8:00\s*(?:to|-)\s*17:00|8\s*(?:am|:00)?\s*(?:to|-)\s*5\s*(?:pm|:00)?|"
    r"9\s*(?:am|:00)?\s*(?:to|-)\s*5\s*(?:pm|:00)?|business hours|standard office hours)\b",
    re.I,
)
_GENERIC_FIXED_SCHEDULE = re.compile(
    r"\b(?:tired of|traditional jobs|many jobs|other jobs)\b.{0,120}\bfixed schedule\b",
    re.I,
)
_FLEXIBLE_SCHEDULE = re.compile(
    r"\b(?:flexible hours|flexible schedule|async(?:hronous)?[- ]first|"
    r"work(?:ing)? async(?:hronously)?|async(?:hronous)? work(?:ing)?|set your own hours|"
    r"choose your own hours|work on your own schedule|pick your (?:own )?schedule|"
    r"you make your (?:own )?schedule|choose available shifts|accommodate(?:s|d)? (?:your )?"
    r"(?:university|classes|studies)|work around (?:your )?(?:classes|studies))\b",
    re.I,
)
_UNPAID = re.compile(
    r"\b(?:unpaid|no compensation|expenses only)\b|"
    r"\bvolunteer\s+(?:position|role|opportunity|internship)\b|"
    r"\b(?:position|role|opportunity)\s+is\s+volunteer\b",
    re.I,
)
_PAID_EXPLICIT = re.compile(
    r"\b(?:paid position|paid role|paid contract|paid opportunity|hourly wage|salary provided|"
    r"competitive salary|base compensation|salary and equity|"
    r"competitive compensation|compensation package)\b",
    re.I,
)
_PAID_AMOUNT = re.compile(
    r"(?:[$€£]\s?\d[\d,]*(?:\.\d+)?[kKmM]?|\b(?:USD|EUR|GBP|RWF|CAD|AUD)\s?"
    r"\d[\d,]*(?:\.\d+)?[kKmM]?\b|\b\d[\d,]*(?:\.\d+)?[kKmM]?\s?(?:USD|EUR|GBP|RWF|CAD|AUD)\b)",
    re.I,
)
_SALARY_RANGE = re.compile(
    r"(?:[$€£]\s?)?\d[\d,]*(?:\.\d+)?[kKmM]?\s*(?:-|–|—|\bto\b)\s*(?:[$€£]\s?)?"
    r"\d[\d,]*(?:\.\d+)?[kKmM]?",
    re.I,
)
_DOC_REQUIREMENTS = {
    "CV/resume": re.compile(r"\b(?:cv|resume|résumé|curriculum vitae)\b", re.I),
    "portfolio": re.compile(r"\bportfolio\b", re.I),
    "certificate": re.compile(r"\b(?:certificate|certification)\b", re.I),
    "cover letter": re.compile(r"\bcover letter\b", re.I),
    "references": re.compile(r"\breferences?\b", re.I),
}
_REQUIRED_LANGUAGE = re.compile(
    r"\b(?:required|must (?:include|attach|submit|provide)|please (?:include|attach|submit))\b", re.I,
)
_SCAM_TERMS = re.compile(
    r"\b(?:pay (?:a )?(?:fee|deposit)|payment to apply|buy (?:your )?(?:equipment|laptop)|"
    r"gift cards?|cryptocurrency|crypto payment)\b",
    re.I,
)
_KNOWN_RESTRICTED_LOCATIONS = re.compile(
    r"\b(?:united states|u\.?s\.?a?\.?|usa|canada|europe|european union|uk|united kingdom|"
    r"australia|new zealand|india|singapore|japan|brazil|philippines|latam|latin america|"
    r"apac|asia pacific|north america|belgium|finland|france|germany|spain|italy|netherlands|"
    r"switzerland|denmark|sweden|norway|poland|austria|ireland|portugal|estonia|greece|"
    r"czechia|romania|hungary|south korea|south africa|morocco|rwanda)\b",
    re.I,
)
_LOCATION_RESTRICTION = re.compile(
    r"\b(?:only|exclusively|limited to|restricted to|based in|located in|residents?|"
    r"applicants? in|candidates? in|must live in|hire in|hiring in|within)\b",
    re.I,
)
_TIMEZONE_REQUIREMENT = re.compile(
    r"\b(?:time\s*zone|working hours|business hours|overlap|shift coverage)\b",
    re.I,
)
_CANDIDATE_LOCATION_SCOPE = re.compile(
    r"\b(?:based in|located in|residents?|applicants? in|candidates? in|must live in|within)\b",
    re.I,
)
_DESCRIPTION_LOCATION_SCOPE = re.compile(
    r"\b(?:remote(?:\s+(?:role|position))?(?:\s+in)?|based in|located in|resident(?:s)? in|"
    r"applicants? in|candidates? in|must live in|hiring ranges?:\s*(?:remote\s+)?|"
    r"(?:hire|hiring|recruit|recruiting|employ)\s+in)\s*$",
    re.I,
)
_WORLDWIDE = re.compile(r"\b(?:worldwide|global|anywhere)\b", re.I)
_EXPLICIT_GLOBAL_HIRING = re.compile(
    r"\b(?:we\s+)?(?:hire|recruit|employ)\s+(?:candidates?\s+)?globally\b|"
    r"\b(?:accept|consider|welcome)\s+(?:applicants?|candidates?)\s+from\s+(?:any|all)\s+countries\b",
    re.I,
)
_AFRICA = re.compile(r"\bafrica(?:n countries)?\b", re.I)
_EMEA = re.compile(r"\b(?:emea|europe,?\s+middle east(?:\s+and\s+africa)?)\b", re.I)
_AFRICA_FRIENDLY = re.compile(r"\bafrica[\s-]*friendly\b|\bfriendly[\s-]*to\s+africa\b", re.I)
_AFRICA_CANDIDATE_SCOPE = re.compile(
    r"\b(?:hire|hiring|recruit|recruiting|employ|work with|accept|consider|welcome)\b.{0,400}"
    r"\bafrica(?:n countries)?\b|"
    r"\bafrica(?:n countries)?\b.{0,400}\b(?:applicants?|candidates?|developers?|employees?|talent)\b",
    re.I,
)
_SELECTED_COUNTRIES = re.compile(
    r"\b(?:selected|specific|eligible|supported|approved)\s+(?:countries|locations|markets)\b|"
    r"\bcountry restrictions?\b",
    re.I,
)
_EXCLUDES_HOME = re.compile(
    r"\b(?:except|excluding|not available in|cannot hire in|can't hire in)\b[^.;\n]{0,120}",
    re.I,
)


def _location_exclusion_matches(text: str, home_country: str) -> list[re.Match[str]]:
    exclusions = list(_EXCLUDES_HOME.finditer(text))
    target = re.escape(home_country)
    if home_country.casefold() == "rwanda":
        target = rf"(?:{target}|africa(?:n countries)?|emea|europe,?\s+middle east(?:\s+and\s+africa)?)"
    explicit = re.compile(
        rf"\b(?:do not|don't|does not|doesn't|cannot|can't|will not|won't)\s+"
        rf"(?:hire|recruit|employ|accept|consider)\b[^.;\n]{{0,120}}\b{target}\b|"
        rf"\b{target}\b[^.;\n]{{0,120}}\b(?:is\s+)?"
        r"(?:not\s+(?:eligible|accepted|supported|available|permitted)|ineligible|unavailable|excluded)\b|"
        rf"\bnot\s+(?:eligible|accepted|supported|available|permitted)\s+"
        rf"(?:to\s+(?:apply|work|be employed)\s+)?(?:in|from|for)\s+{target}\b|"
        rf"\bno\s+(?:applicants?|candidates?|employees?)\s+(?:from|in)\s+{target}\b",
        re.I,
    )
    exclusions.extend(explicit.finditer(text))
    return sorted(exclusions, key=lambda match: match.start())


def _explicit_description_location(description: str, home_country: str) -> tuple[str | None, str]:
    excluded = _location_exclusion_matches(description, home_country)
    if excluded:
        return "ineligible", excluded[0].group(0)

    home = home_country.casefold()
    scoped_decisions: list[tuple[str, str]] = []
    for match in _KNOWN_RESTRICTED_LOCATIONS.finditer(description):
        prefix = description[max(0, match.start() - 80):match.start()]
        if not _DESCRIPTION_LOCATION_SCOPE.search(prefix):
            continue
        location = match.group(0)
        if location.casefold() == home:
            scoped_decisions.append(("eligible", location))
        elif home == "rwanda" and (_AFRICA.fullmatch(location) or _EMEA.fullmatch(location)):
            scoped_decisions.append(("unclear", location))
        else:
            scoped_decisions.append(("ineligible", location))

    decisions = {decision for decision, _ in scoped_decisions}
    if "eligible" in decisions and "ineligible" in decisions:
        return "unclear", ", ".join(dict.fromkeys(location for _, location in scoped_decisions))
    if "ineligible" in decisions:
        return "ineligible", next(location for decision, location in scoped_decisions if decision == "ineligible")
    if "eligible" in decisions:
        return "eligible", next(location for decision, location in scoped_decisions if decision == "eligible")
    if "unclear" in decisions:
        return "unclear", next(location for decision, location in scoped_decisions if decision == "unclear")
    return None, ""


def _role_families(text: str) -> set[str]:
    return {family for family, pattern in _ROLE_FAMILIES.items() if pattern.search(text)}


def _year_count(match: re.Match[str]) -> int:
    return int(next(group for group in match.groups() if group is not None))


_YEARS_REQUIREMENT = re.compile(
    r"\b(\d{1,2})\+?\s+years?(?:\s+of)?(?:\s+[a-z-]+){0,4}\s+experience\b|"
    r"\b(\d{1,2})\+?\s+years?\s*[,)]\s*(?:expert|proficient)\b",
    re.I,
)
_EDUCATION_REQUIREMENT = re.compile(r"\b(?:bachelor|bsc|ba|degree|diploma|master|ph\.?d)\b", re.I)
_COMMISSION_ONLY = re.compile(r"\bcommission[\s-]*only\b|\bonly\s+commission\b", re.I)
_COMPENSATION_CONTEXT = re.compile(r"\b(?:salary|compensation|pay|wage|rate)\b", re.I)
_WORK_AUTHORIZATION = re.compile(
    r"\b(?:authorized|authorised|authorization|authorisation|right) to work\b|"
    r"\b(?:visa|work permit|sponsorship)\b.{0,60}\b(?:required|available|not available|provided|eligible)\b|"
    r"\b(?:must|required to)\b.{0,60}\b(?:legally work|work authorization|work authorisation)\b|"
    r"\b(?:citizen|permanent resident)\s+(?:of|in)\b.{0,40}\b(?:required|must)\b|"
    r"\b(?:required|must be)\b.{0,40}\b(?:citizen|permanent resident)\b",
    re.I,
)
_REQUIRED_SKILL_CONTEXT = re.compile(
    r"\b(?:required|must[- ]have|must be proficient|proficien(?:t|cy) in|"
    r"strong (?:knowledge|experience) (?:of|with)|experience with|expertise in)\b",
    re.I,
)
_PREFERRED_SKILL_CONTEXT = re.compile(
    r"\b(?:preferred|preferably|nice to have|bonus|ideally|desirable|a plus)\b",
    re.I,
)
_LANGUAGE_REQUIREMENT = re.compile(
    r"\b(?:english|french|spanish|portuguese|swahili|arabic|german|japanese|korean)\b"
    r".{0,35}\b(?:required|mandatory|fluent|proficient|native|must speak)\b|"
    r"\b(?:required|mandatory|fluent|proficient|native|must speak)\b.{0,35}"
    r"\b(?:english|french|spanish|portuguese|swahili|arabic|german|japanese|korean)\b",
    re.I,
)
_WORK_TYPE_TERMS = {
    "full_time": re.compile(r"\bfull[- _]time\b", re.I),
    "part_time": re.compile(r"\bpart[- _]time\b", re.I),
    "contract": re.compile(r"\bcontract(?:or)?\b", re.I),
    "freelance": re.compile(r"\bfreelance\b", re.I),
    "internship": re.compile(r"\bintern(?:ship)?\b", re.I),
}
_WORK_TYPE_CONTEXT = re.compile(
    r"\b(?:role|position|job|opportunity|employment|work|contract|internship|freelance)\b", re.I,
)
_TECHNICAL_TITLE = re.compile(
    r"\b(?:software|developer|engineer|programmer|devops|data scientist|data engineer|"
    r"data analyst|it support|service desk|systems administrator|security analyst|"
    r"cybersecurity|qa engineer|quality assurance engineer|machine learning engineer)\b",
    re.I,
)
_ROLE_FAMILIES = {
    "data": re.compile(r"\bdata (?:engineer|scientist|analyst)\b", re.I),
    "web": re.compile(r"\b(?:react|frontend|front-end|full[- ]stack)\b", re.I),
    "devops": re.compile(r"\b(?:devops|site reliability|platform engineer)\b", re.I),
    "security": re.compile(r"\b(?:security|cybersecurity)\b", re.I),
    "support": re.compile(r"\b(?:customer support|technical support|service desk)\b", re.I),
    "design": re.compile(r"\b(?:ux|ui|product design|graphic design)\b", re.I),
}

DEFAULT_PREFERENCES = {
    "home_country": "Rwanda",
    "paid_only": True,
    "include_internships": False,
    "avoid_fixed_full_time": True,
    "university_schedule": True,
    "technical_priority": True,
}
_WORKSPACE_README = """\
Avite employment workspace

profile\\documents\\  Imported local documents. Add CVs, academic certificates,
professional certificates, project/portfolio files, or other job-specific
supporting material. Avite copies imports to unique names and keeps superseded
copies; do not edit the managed copies in place. Import a new version instead.

opportunities\\  Reserved for local opportunity exports and supporting files.
saved\\           Saved opportunity records are stored in avite.db.
applications\\    Application status and notes are stored in avite.db; Avite
                  provides a user-controlled manual handoff and never submits
                  an application automatically.

Supported local text extraction: TXT, Markdown and DOCX. Other document types
remain inventoried locally but are not text-extracted. Extracted document text
is used only on this computer and is never sent to discovery services. Text
found in documents is an unverified hint, not a confirmed qualification.

Imported files and the database are not encrypted. Schema v9 and later
database backups include imported document bytes. Backups made before schema
v9 do not contain document bytes. See the Avite employment guide for details.
"""


class EmploymentService:
    def __init__(
        self,
        db: Database,
        workspace: Path,
        memory_repository,
        sources: Iterable[EmploymentSource],
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.db = db
        self.workspace = Path(workspace)
        self.profile_dir = self.workspace / "profile"
        self.documents_dir = self.profile_dir / "documents"
        self.memory_repository = memory_repository
        self.sources = tuple(sources)
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        for directory in (
            self.documents_dir,
            self.workspace / "opportunities",
            self.workspace / "saved",
            self.workspace / "applications",
        ):
            directory.mkdir(parents=True, exist_ok=True)
        self._backfill_document_contents()
        readme = self.workspace / "README.txt"
        if not readme.exists():
            try:
                readme.write_text(_WORKSPACE_README, encoding="utf-8")
            except FileExistsError:
                pass

    def _backfill_document_contents(self) -> None:
        rows = self.db.execute(
            "SELECT d.id, d.stored_name, d.content_sha256, c.content, c.content_sha256 AS stored_sha256 "
            "FROM employment_documents d LEFT JOIN employment_document_contents c ON c.document_id = d.id "
            "ORDER BY d.id"
        ).fetchall()
        pending = []
        for row in rows:
            if row["content"] is not None:
                content = bytes(row["content"])
                digest = hashlib.sha256(content).hexdigest()
                if digest != row["content_sha256"] or digest != row["stored_sha256"]:
                    raise ValidationError(
                        f"Stored document #{row['id']} failed its content fingerprint check; no data was changed."
                    )
                continue
            path = self._document_path(row["stored_name"])
            try:
                content = path.read_bytes()
            except OSError:
                continue
            digest = hashlib.sha256(content).hexdigest()
            if len(content) <= MAX_DOCUMENT_BYTES and digest == row["content_sha256"]:
                pending.append((content, digest, int(row["id"])))
        if pending:
            with self.db.transaction():
                for content, digest, document_id in pending:
                    self.db.execute(
                        "INSERT INTO employment_document_contents (document_id, content, content_sha256) "
                        "VALUES (?, ?, ?)",
                        (document_id, content, digest),
                    )

    def _document_blob(self, document_id: int, expected_sha256: str) -> bytes | None:
        row = self.db.execute(
            "SELECT content, content_sha256 FROM employment_document_contents WHERE document_id = ?",
            (document_id,),
        ).fetchone()
        if row is None:
            return None
        content = bytes(row["content"])
        digest = hashlib.sha256(content).hexdigest()
        if digest != expected_sha256 or digest != row["content_sha256"]:
            raise ValidationError(
                f"Stored document #{document_id} failed its content fingerprint check; it was not used."
            )
        return content

    def _restore_missing_document_file(self, document_id: int, stored_name: str, expected_sha256: str) -> Path:
        path = self._document_path(stored_name)
        if path.exists():
            return path
        content = self._document_blob(document_id, expected_sha256)
        if content is None:
            return path
        temp_path: Path | None = None
        try:
            fd, temp_name = tempfile.mkstemp(prefix=".restore-", suffix=".tmp", dir=self.documents_dir)
            temp_path = Path(temp_name)
            with os.fdopen(fd, "wb") as target:
                target.write(content)
                target.flush()
                os.fsync(target.fileno())
            try:
                os.link(temp_path, path)
            except FileExistsError:
                pass
            return path
        except OSError as exc:
            raise ValidationError(
                f"Document #{document_id} is safely stored in Avite's database but could not be restored to its folder."
            ) from exc
        finally:
            if temp_path is not None:
                temp_path.unlink(missing_ok=True)

    def _now(self) -> datetime:
        value = self.clock()
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)

    def _timestamp(self) -> str:
        return self._now().isoformat(timespec="seconds")

    @staticmethod
    def _expiry_datetime(value: str) -> datetime | None:
        if not value:
            return None
        try:
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
                return datetime.fromisoformat(value).replace(tzinfo=timezone.utc) + timedelta(days=1)
            expiry = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except (OverflowError, ValueError):
            return None
        if expiry.tzinfo is None:
            return expiry.replace(tzinfo=timezone.utc)
        return expiry.astimezone(timezone.utc)

    def _is_expired(self, value: str) -> bool:
        expiry = self._expiry_datetime(value)
        return expiry is not None and expiry <= self._now()

    @staticmethod
    def _json(value: object) -> str:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))

    def _profile(self) -> dict:
        row = self.db.execute("SELECT data_json FROM employment_profile WHERE id = 1").fetchone()
        if row is None:
            return {"entries": [], "next_id": 1}
        try:
            value = json.loads(row["data_json"])
        except (TypeError, json.JSONDecodeError) as exc:
            raise ValidationError("The local employment profile is unreadable; its data was not changed.") from exc
        if not isinstance(value, dict) or not isinstance(value.get("entries"), list):
            raise ValidationError("The local employment profile has an invalid format; its data was not changed.")
        return value

    def _save_profile(self, profile: dict) -> None:
        current_json = self._json(profile)
        with self.db.transaction():
            row = self.db.execute("SELECT data_json FROM employment_profile WHERE id = 1").fetchone()
            previous_json = row["data_json"] if row else self._json({"entries": [], "next_id": 1})
            if previous_json == current_json:
                return
            self.db.execute(
                "INSERT INTO employment_profile (id, data_json, updated_at) VALUES (1, ?, ?) "
                "ON CONFLICT(id) DO UPDATE SET data_json = excluded.data_json, updated_at = excluded.updated_at",
                (current_json, self._timestamp()),
            )
            self.db.execute(
                "INSERT INTO employment_profile_revisions "
                "(previous_json, current_json, changed_at, changed_by) VALUES (?, ?, ?, 'user')",
                (previous_json, current_json, self._timestamp()),
            )

    def profile_entries(self) -> list[dict]:
        return [entry for entry in self._profile()["entries"] if entry.get("active", True)]

    def add_profile_entry(self, field: str, text: str) -> int:
        if field not in PROFILE_FIELDS:
            raise ValidationError(f"Unknown profile field. Use one of: {', '.join(sorted(PROFILE_FIELDS))}.")
        text = text.strip()
        if not text or len(text) > MAX_PROFILE_ENTRY_CHARS:
            raise ValidationError(f"Profile text must be 1 to {MAX_PROFILE_ENTRY_CHARS} characters.")
        profile = self._profile()
        for entry in profile["entries"]:
            if entry.get("active", True) and entry.get("field") == field and entry.get("text", "").casefold() == text.casefold():
                return int(entry["id"])
        entry_id = int(profile.get("next_id", 1))
        profile["entries"].append({
            "id": entry_id,
            "field": field,
            "text": text,
            "active": True,
            "provenance": "user_confirmed",
            "source_ref": "typed_by_user",
            "confirmed_at": self._timestamp(),
        })
        profile["next_id"] = entry_id + 1
        self._save_profile(profile)
        return entry_id

    def remove_profile_entry(self, entry_id: int) -> None:
        profile = self._profile()
        entry = next((item for item in profile["entries"] if item.get("id") == entry_id), None)
        if entry is None or not entry.get("active", True):
            raise ValidationError(f"Profile entry #{entry_id} was not found.")
        entry["active"] = False
        entry["superseded_at"] = self._timestamp()
        self._save_profile(profile)

    def available_memories(self) -> list:
        now = self._timestamp()
        memories = self.memory_repository.list(include_unconfirmed=False, now=now)
        return [
            memory for memory in memories
            if memory.contact_id is None and memory.source_type.value in {"user_explicit", "user_content"}
        ]

    def add_memory(self, memory_id: int) -> int:
        memory = self.memory_repository.get(memory_id)
        if (
            memory is None
            or memory.status != "confirmed"
            or memory.contact_id is not None
            or memory.source_type.value not in {"user_explicit", "user_content"}
            or (memory.expires_at is not None and memory.expires_at <= self._timestamp())
        ):
            raise ValidationError("Only confirmed, unexpired, user-sourced personal memories can be imported.")
        profile = self._profile()
        existing = next(
            (entry for entry in profile["entries"]
             if entry.get("active", True) and entry.get("source_ref") == f"memory:{memory.id}"),
            None,
        )
        if existing:
            return int(existing["id"])
        entry_id = int(profile.get("next_id", 1))
        profile["entries"].append({
            "id": entry_id,
            "field": "confirmed_fact",
            "text": memory.content,
            "active": True,
            "provenance": "confirmed_memory",
            "source_ref": f"memory:{memory.id}",
            "source_type": memory.source_type.value,
            "category": memory.category.value,
            "confirmed_at": self._timestamp(),
        })
        profile["next_id"] = entry_id + 1
        self._save_profile(profile)
        return entry_id

    def preferences(self) -> tuple[dict, str | None, str | None]:
        row = self.db.execute(
            "SELECT data_json, document_choice, document_choice_fingerprint "
            "FROM employment_preferences WHERE id = 1"
        ).fetchone()
        if row is None:
            return dict(DEFAULT_PREFERENCES), None, None
        try:
            values = json.loads(row["data_json"])
        except (TypeError, json.JSONDecodeError) as exc:
            raise ValidationError("Employment preferences are unreadable; no changes were made.") from exc
        if not isinstance(values, dict):
            raise ValidationError("Employment preferences have an invalid format; no changes were made.")
        return {**DEFAULT_PREFERENCES, **values}, row["document_choice"], row["document_choice_fingerprint"]

    def _save_preferences(
        self,
        values: dict,
        choice: str | None = None,
        choice_fingerprint: str | None = None,
    ) -> None:
        current = self.db.execute(
            "SELECT document_choice, document_choice_fingerprint FROM employment_preferences WHERE id = 1"
        ).fetchone()
        if current is not None and choice is None and choice_fingerprint is None:
            choice = current["document_choice"]
            choice_fingerprint = current["document_choice_fingerprint"]
        with self.db.transaction():
            self.db.execute(
                "INSERT INTO employment_preferences "
                "(id, data_json, document_choice, document_choice_fingerprint, updated_at) "
                "VALUES (1, ?, ?, ?, ?) ON CONFLICT(id) DO UPDATE SET "
                "data_json = excluded.data_json, document_choice = excluded.document_choice, "
                "document_choice_fingerprint = excluded.document_choice_fingerprint, "
                "updated_at = excluded.updated_at",
                (self._json(values), choice, choice_fingerprint, self._timestamp()),
            )

    def set_filter(self, key: str, value: str) -> dict:
        if key not in FILTER_KEYS:
            raise ValidationError(f"Unknown filter. Use one of: {', '.join(sorted(FILTER_KEYS))}.")
        values, choice, fingerprint = self.preferences()
        if key == "home_country":
            country = value.strip()
            if not country or len(country) > 80 or any(ord(char) < 32 for char in country):
                raise ValidationError("Home country must be 1 to 80 printable characters.")
            values[key] = country
        else:
            normalized = value.strip().casefold()
            if normalized not in {"on", "off", "true", "false", "yes", "no"}:
                raise ValidationError("Boolean filters accept on or off.")
            values[key] = normalized in {"on", "true", "yes"}
        self._save_preferences(values, choice, fingerprint)
        return values

    def list_documents(self) -> list[dict]:
        rows = self.db.execute("SELECT * FROM employment_documents ORDER BY id").fetchall()
        results = []
        for row in rows:
            path = self._restore_missing_document_file(
                int(row["id"]), row["stored_name"], row["content_sha256"]
            )
            actual_hash = self._file_hash(path)
            results.append({
                "id": int(row["id"]),
                "file_name": row["file_name"],
                "category": row["category"],
                "file_type": row["file_type"],
                "source_mtime": row["source_mtime"],
                "content_sha256": row["content_sha256"],
                "active": bool(row["active"]),
                "last_used_at": row["last_used_at"],
                "integrity_ok": actual_hash == row["content_sha256"],
            })
        return results

    def add_document(self, category: str, source_path: str | Path) -> tuple[int, bool]:
        if category not in DOCUMENT_CATEGORIES:
            raise ValidationError(f"Document category must be one of: {', '.join(sorted(DOCUMENT_CATEGORIES))}.")
        source = Path(source_path).expanduser()
        try:
            if source.is_symlink() or not source.is_file():
                raise ValidationError("The selected document must be a regular, non-symlink file.")
            source_stat = source.stat()
            if source_stat.st_size == 0:
                raise ValidationError("The selected document is empty; nothing was imported.")
            if source_stat.st_size > MAX_DOCUMENT_BYTES:
                raise ValidationError(f"Documents must be no larger than {MAX_DOCUMENT_BYTES // (1024 * 1024)} MiB.")
            original_name = source.name
            if not original_name or len(original_name) > 240:
                raise ValidationError("The document filename is invalid or too long.")
        except ValidationError:
            raise
        except OSError as exc:
            raise ValidationError("The selected document could not be read. Check its path and permissions.") from exc

        temp_path: Path | None = None
        target_path: Path | None = None
        digest = hashlib.sha256()
        copied = 0
        try:
            fd, temp_name = tempfile.mkstemp(prefix=".import-", suffix=".tmp", dir=self.documents_dir)
            temp_path = Path(temp_name)
            with os.fdopen(fd, "wb") as target, source.open("rb") as original:
                while True:
                    chunk = original.read(1024 * 1024)
                    if not chunk:
                        break
                    copied += len(chunk)
                    if copied > MAX_DOCUMENT_BYTES:
                        raise ValidationError(
                            f"Documents must be no larger than {MAX_DOCUMENT_BYTES // (1024 * 1024)} MiB."
                        )
                    digest.update(chunk)
                    target.write(chunk)
                target.flush()
                os.fsync(target.fileno())
            after = source.stat()
            if copied != source_stat.st_size or after.st_mtime_ns != source_stat.st_mtime_ns:
                raise ValidationError("The source document changed while it was being imported; nothing was saved.")
            fingerprint = digest.hexdigest()
            if source.suffix.lower() == ".docx":
                try:
                    with zipfile.ZipFile(io.BytesIO(temp_path.read_bytes())) as archive:
                        info = archive.getinfo("word/document.xml")
                        if info.file_size > 5_000_000:
                            raise ValidationError("The selected .docx document content is too large to inspect safely.")
                except (OSError, zipfile.BadZipFile, KeyError):
                    raise ValidationError("The selected .docx file is malformed; nothing was imported.") from None
            elif source.suffix.lower() in {".txt", ".md"}:
                content = temp_path.read_bytes()
                if content.startswith((b"%PDF-", b"PK\x03\x04")):
                    raise ValidationError(
                        f"The selected file content does not match its {source.suffix.lower()} extension."
                    )
                try:
                    content.decode("utf-8-sig")
                except UnicodeDecodeError:
                    raise ValidationError(
                        f"The selected file is not valid UTF-8 {source.suffix.lower()} text; nothing was imported."
                    ) from None
            duplicate = self.db.execute(
                "SELECT id FROM employment_documents WHERE content_sha256 = ? AND category = ? "
                "ORDER BY active DESC, id DESC LIMIT 1",
                (fingerprint, category),
            ).fetchone()
            if duplicate:
                temp_path.unlink(missing_ok=True)
                temp_path = None
                return int(duplicate["id"]), False

            safe_name = re.sub(r"[^A-Za-z0-9._ -]", "_", original_name).strip(" .") or "document"
            stored_name = f"{uuid.uuid4().hex[:8]}_{safe_name}"
            target_path = self.documents_dir / stored_name
            temp_path.replace(target_path)
            temp_path = None
            source_mtime = datetime.fromtimestamp(source_stat.st_mtime, timezone.utc).isoformat(timespec="seconds")
            try:
                with self.db.transaction():
                    self.db.execute(
                        "UPDATE employment_documents SET active = 0 WHERE active = 1 AND category = ? "
                        "AND file_name = ? COLLATE NOCASE",
                        (category, original_name),
                    )
                    cursor = self.db.execute(
                        "INSERT INTO employment_documents "
                        "(stored_name, file_name, category, file_type, source_mtime, content_sha256, active, added_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, 1, ?)",
                        (stored_name, original_name, category, source.suffix.lower(), source_mtime, fingerprint,
                         self._timestamp()),
                    )
                    document_id = int(cursor.lastrowid)
                    self.db.execute(
                        "INSERT INTO employment_document_contents (document_id, content, content_sha256) "
                        "VALUES (?, ?, ?)",
                        (document_id, target_path.read_bytes(), fingerprint),
                    )
            except BaseException:
                target_path.unlink(missing_ok=True)
                raise
            return document_id, True
        except ValidationError:
            raise
        except OSError as exc:
            raise ValidationError("The document could not be safely copied into the local employment workspace.") \
                from exc
        finally:
            if temp_path is not None:
                temp_path.unlink(missing_ok=True)

    def _document_path(self, stored_name: str) -> Path:
        if Path(stored_name).name != stored_name or stored_name in {"", ".", ".."}:
            raise ValidationError("An employment document has an invalid stored path; no file was opened.")
        path = self.documents_dir / stored_name
        if path.is_symlink():
            raise ValidationError("A managed employment document is a symbolic link; it was not opened.")
        try:
            if path.resolve().parent != self.documents_dir.resolve():
                raise ValidationError("A managed employment document points outside the employment workspace.")
        except OSError as exc:
            raise ValidationError("A managed employment document could not be inspected.") from exc
        return path

    @staticmethod
    def _file_hash(path: Path) -> str | None:
        try:
            if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_DOCUMENT_BYTES:
                return None
            digest = hashlib.sha256()
            with path.open("rb") as file:
                for chunk in iter(lambda: file.read(1024 * 1024), b""):
                    digest.update(chunk)
            return digest.hexdigest()
        except OSError:
            return None

    def _document_state(self) -> tuple[str, bool]:
        rows = self.db.execute(
            "SELECT id, stored_name, content_sha256 FROM employment_documents WHERE active = 1 ORDER BY id"
        ).fetchall()
        state = []
        integrity_ok = True
        for row in rows:
            path = self._restore_missing_document_file(
                int(row["id"]), row["stored_name"], row["content_sha256"]
            )
            actual_hash = self._file_hash(path)
            if actual_hash != row["content_sha256"]:
                integrity_ok = False
            state.append((int(row["id"]), row["content_sha256"], actual_hash))
        return hashlib.sha256(self._json(state).encode("utf-8")).hexdigest(), integrity_ok

    def choose_documents(self, choice: str) -> None:
        if choice not in {"use_documents", "without_documents"}:
            raise ValidationError("Choose either 'use' or 'none' for document matching.")
        active = self.db.execute("SELECT COUNT(*) FROM employment_documents WHERE active = 1").fetchone()[0]
        fingerprint, integrity_ok = self._document_state()
        if choice == "use_documents" and not active:
            raise ValidationError("No documents are available. Add a document first, or choose 'employment docs none'.")
        if choice == "use_documents" and not integrity_ok:
            raise ValidationError(
                "A managed document changed outside Avite. Import the updated original as a new document before use."
            )
        values = self.preferences()[0]
        self._save_preferences(values, choice, fingerprint)

    def _chosen_documents(self) -> tuple[list[tuple[str, str]], list[str], str]:
        fingerprint, integrity_ok = self._document_state()
        _, choice, chosen_fingerprint = self.preferences()
        if choice is None or chosen_fingerprint != fingerprint:
            raise ValidationError(
                "Before matching, choose how to use documents: "
                "1) `employment docs use` to match with current documents; "
                "2) `employment docs add <type> \"<path>\"` to add updated documents, then choose use; "
                "3) `employment docs none` to continue with the candidate profile only. "
                "Document changes can make earlier evaluations stale."
            )
        if choice == "without_documents":
            return [], [], fingerprint
        if not integrity_ok:
            raise ValidationError(
                "A managed document changed outside Avite. It was not used. Re-import the updated original."
            )
        rows = self.db.execute(
            "SELECT id, stored_name, file_name, content_sha256 FROM employment_documents "
            "WHERE active = 1 ORDER BY id"
        ).fetchall()
        selected: list[tuple[str, str]] = []
        warnings: list[str] = []
        total_chars = 0
        for row in rows:
            path = self._restore_missing_document_file(
                int(row["id"]), row["stored_name"], row["content_sha256"]
            )
            try:
                raw = path.read_bytes()
            except OSError:
                warnings.append(f"Document #{row['id']} could not be read locally.")
                continue
            if hashlib.sha256(raw).hexdigest() != row["content_sha256"]:
                warnings.append(f"Document #{row['id']} changed outside Avite and was not used.")
                continue
            text = self._extract_document_text(path.suffix.lower(), raw)
            if text is None:
                warnings.append(
                    f"Document #{row['id']} ({row['file_name']}) is inventoried but its file type is not text-extracted."
                )
                continue
            remaining = MAX_MATCHING_DOCUMENT_TEXT_CHARS - total_chars
            if remaining <= 0:
                warnings.append("Additional document text was omitted to keep local matching bounded.")
                break
            text = text[:min(MAX_DOCUMENT_TEXT_CHARS, remaining)]
            total_chars += len(text)
            selected.append((text, f"local document #{row['id']} (unverified)"))
            with self.db.transaction():
                self.db.execute(
                    "UPDATE employment_documents SET last_used_at = ? WHERE id = ?",
                    (self._timestamp(), row["id"]),
                )
        return selected, warnings, fingerprint

    @staticmethod
    def _extract_document_text(suffix: str, raw: bytes) -> str | None:
        if suffix in {".txt", ".md"}:
            try:
                return raw.decode("utf-8-sig")
            except UnicodeDecodeError:
                return None
        if suffix == ".docx":
            try:
                with zipfile.ZipFile(io.BytesIO(raw)) as archive:
                    try:
                        info = archive.getinfo("word/document.xml")
                    except KeyError:
                        return None
                    if info.file_size > 5_000_000:
                        return None
                    root = ET.fromstring(archive.read(info))
            except (OSError, ET.ParseError, zipfile.BadZipFile):
                return None
            return " ".join(
                element.text or "" for element in root.iter()
                if element.tag.rsplit("}", 1)[-1] == "t"
            )
        return None

    def _profile_fingerprint(self, preferences: dict) -> str:
        profile = [
            {key: entry.get(key) for key in ("id", "field", "text", "source_ref", "source_type", "category")}
            for entry in self.profile_entries()
        ]
        return hashlib.sha256(self._json({"profile": profile, "preferences": preferences}).encode("utf-8")).hexdigest()

    @staticmethod
    def _has_phrase(text: str, phrase: str) -> bool:
        escaped = re.escape(phrase).replace(r"\ ", r"\s+")
        return re.search(rf"(?<!\w){escaped}(?!\w)", text, re.I) is not None

    @staticmethod
    def _application_requirement_hints(description: str) -> tuple[str, ...]:
        hints = []
        for document, pattern in _DOC_REQUIREMENTS.items():
            for match in pattern.finditer(description):
                context = description[max(0, match.start() - 100):min(len(description), match.end() + 100)]
                if _REQUIRED_LANGUAGE.search(context):
                    hints.append(f"{document} may be required; confirm the exact instruction on the source listing.")
                    break
        return tuple(hints)

    @staticmethod
    def _eligibility_location(location: str, home_country: str) -> tuple[str, str]:
        normalized = " ".join(location.casefold().split())
        exclusions = _location_exclusion_matches(normalized, home_country)
        excluded_text = " ".join(match.group(0) for match in exclusions)
        positive_text = normalized
        for match in exclusions:
            positive_text = positive_text.replace(match.group(0), " ")
        home_pattern = re.compile(rf"(?<!\w){re.escape(home_country.casefold())}(?!\w)")
        excludes_home = bool(home_pattern.search(excluded_text))
        if home_country.casefold() == "rwanda":
            excludes_home = excludes_home or bool(_AFRICA.search(excluded_text)) or bool(_EMEA.search(excluded_text))
        includes_home = bool(home_pattern.search(positive_text))
        includes_africa = home_country.casefold() == "rwanda" and bool(_AFRICA.search(positive_text))
        if excludes_home and (includes_home or includes_africa):
            return "unclear", "The location text contains conflicting inclusion and exclusion statements."
        if excludes_home:
            return "ineligible", f"The location restriction explicitly excludes {home_country}."
        if includes_home:
            return "eligible", f"The listing explicitly includes {home_country}."
        if re.search(r"\bno country restrictions?\b", positive_text):
            return "eligible", "The listing explicitly says there are no candidate-country restrictions."
        if _SELECTED_COUNTRIES.search(positive_text):
            return "unclear", (
                "The listing limits availability to selected countries or locations but does not confirm "
                f"that {home_country} is included."
            )
        if includes_africa:
            if re.search(r"\b(?:across|throughout|all over)\s+africa\b|\bafrica[- ]wide\b", positive_text):
                return "eligible", "The location field explicitly states the opportunity is available across Africa."
            return "unclear", "The Africa-wide label does not explicitly confirm that Rwanda is eligible."
        if home_country.casefold() == "rwanda" and _EMEA.search(positive_text):
            return "unclear", "EMEA includes multiple regions; the listing does not explicitly confirm Rwanda eligibility."
        if re.search(
            r"\b(?:worldwide|global|anywhere)\b.{0,30}\b(?:all countries|any country|no country restrictions)\b",
            positive_text,
        ):
            return "eligible", "The listing explicitly says applicants from any country are accepted."
        if _WORLDWIDE.search(positive_text):
            return "unclear", "Worldwide/Global/Anywhere does not by itself confirm that Rwanda-based applicants are accepted."
        known_region = _KNOWN_RESTRICTED_LOCATIONS.search(positive_text)
        if known_region:
            if _TIMEZONE_REQUIREMENT.search(positive_text) and not _CANDIDATE_LOCATION_SCOPE.search(positive_text):
                return "unclear", (
                    "The listing mentions a region in a schedule/time-zone requirement, which does not establish "
                    "candidate-location eligibility."
                )
            remaining = _KNOWN_RESTRICTED_LOCATIONS.sub(" ", positive_text)
            remaining = re.sub(
                r"\b(?:only|exclusively|limited|restricted|to|based|located|residents?|applicants?|"
                r"candidates?|must|live|hire|hiring|in|from|within|open|available|work|remote|"
                r"timezones?)\b",
                " ",
                remaining,
            )
            if _LOCATION_RESTRICTION.search(positive_text) or not remaining.strip(" \t,;/&|().-"):
                return "ineligible", "The stated location restriction does not include the candidate's country."
            return "unclear", (
                f"The listing mentions {known_region.group(0)}, but it does not establish whether that is a "
                "candidate-location restriction or another requirement."
            )
        if not positive_text.strip():
            return "unclear", "The listing does not state candidate location eligibility."
        return "unclear", "The stated location does not establish eligibility for the candidate's country."

    @staticmethod
    def _confirmed_experience_years(profile_entries: list[dict]) -> int | None:
        year_values = []
        for entry in profile_entries:
            if entry.get("field") != "employment_experience":
                continue
            for match in _YEARS_REQUIREMENT.finditer(entry.get("text", "")):
                year_values.append(_year_count(match))
        return max(year_values) if year_values else None

    def _evaluate(
        self,
        listing: OpportunityListing,
        preferences: dict,
        profile_entries: list[dict],
        documents: list[tuple[str, str]],
        document_warnings: list[str],
    ) -> Evaluation:
        job_text = " ".join((listing.title, listing.category, listing.work_type, listing.location,
                            " ".join(listing.tags), listing.seniority, listing.description)).casefold()
        title_families = _role_families(listing.title)
        opening_families = _role_families(listing.description[:1000])
        role_conflict = bool(title_families and opening_families and title_families.isdisjoint(opening_families))
        role_consistency = (
            "unclear" if role_conflict
            else "consistent" if title_families and opening_families
            else "not_assessed"
        )
        skill_match_text = (
            " ".join((listing.title, listing.category, " ".join(listing.tags))).casefold()
            if role_conflict else job_text
        )
        profile_skill_entries = [
            entry for entry in profile_entries
            if entry.get("field") in {"verified_qualification", "demonstrated_skill", "self_reported_skill"}
        ]
        profile_matches = []
        confirmed_terms: set[str] = set()
        for term in SKILL_TERMS:
            matches = [entry for entry in profile_skill_entries if self._has_phrase(entry["text"], term)]
            if matches and self._has_phrase(skill_match_text, term):
                confirmed_terms.add(term)
                profile_matches.append(
                    f"{term} ({matches[0]['field'].replace('_', ' ')}, profile entry #{matches[0]['id']})"
                )

        doc_terms: set[str] = set()
        doc_hints: list[str] = []
        doc_provenance: list[str] = []
        for document_text, provenance in documents:
            lower = document_text.casefold()
            doc_provenance.append(provenance)
            for term in SKILL_TERMS:
                if term not in confirmed_terms and term not in doc_terms and self._has_phrase(lower, term) \
                        and self._has_phrase(skill_match_text, term):
                    doc_terms.add(term)
                    doc_hints.append(f"{term} ({provenance})")

        home_country = str(preferences["home_country"])
        criteria = {}
        location_status, location_reason = self._eligibility_location(listing.location, home_country)
        description_lower = listing.description.casefold()
        description_location_status, description_location_evidence = _explicit_description_location(
            description_lower, home_country
        )
        description_excludes_home = bool(_location_exclusion_matches(description_lower, home_country))
        global_hiring = bool(_EXPLICIT_GLOBAL_HIRING.search(listing.description))
        home_pattern = re.compile(rf"(?<!\w){re.escape(home_country.casefold())}(?!\w)")
        location_without_exclusions = listing.location.casefold()
        for exclusion in _location_exclusion_matches(location_without_exclusions, home_country):
            location_without_exclusions = location_without_exclusions.replace(exclusion.group(0), " ")
        location_explicitly_includes_home = bool(home_pattern.search(location_without_exclusions))
        if description_excludes_home:
            if location_explicitly_includes_home:
                location_status = "unclear"
                location_reason = "The listing contains conflicting location inclusion and exclusion evidence."
            else:
                location_status = "ineligible"
                location_reason = (
                    f"The listing explicitly excludes {home_country}."
                )
        elif description_location_status == "ineligible":
            if global_hiring or location_status == "eligible":
                location_status = "unclear"
                location_reason = "The listing contains conflicting broad and country-specific location evidence."
            else:
                location_status = "ineligible"
                location_reason = (
                    f"The listing explicitly scopes the role to {description_location_evidence}, not "
                    f"{home_country}."
                )
        elif description_location_status == "eligible":
            if location_status == "ineligible":
                location_status = "unclear"
                location_reason = "The location field conflicts with the description's explicit candidate-location statement."
            else:
                location_status = "eligible"
                location_reason = "The description explicitly scopes the role to the candidate's country."
        elif global_hiring:
            if listing.source_id == "jobicy":
                location_status = "eligible"
                location_reason = "The description explicitly states that the employer hires globally."
            elif location_status == "ineligible":
                location_status = "unclear"
                location_reason = "The location field conflicts with the description's explicit global hiring statement."
            else:
                location_status = "eligible"
                location_reason = "The listing explicitly states that the employer hires globally."
        elif home_country.casefold() == "rwanda" and _AFRICA_CANDIDATE_SCOPE.search(listing.description):
            location_status = "unclear"
            location_reason = (
                "The description mentions hiring or working with people in Africa, but does not confirm "
                "Rwanda specifically."
            )
        elif listing.source_id == "jobicy" and location_status == "ineligible":
            location_status = "unclear"
            location_reason = (
                "The Jobicy jobGeo field identifies the listing's geography but does not by itself establish "
                "an exclusive candidate-residency restriction."
            )
        criteria["location"] = location_status
        work_authorization_match = _WORK_AUTHORIZATION.search(listing.description)
        criteria["work_authorization"] = "unclear" if work_authorization_match else "not_stated"

        lower_text = job_text
        compensation_text = " ".join((listing.salary, listing.description, listing.work_type, listing.title))
        unpaid_evidence = bool(_UNPAID.search(compensation_text))
        commission_only = bool(_COMMISSION_ONLY.search(compensation_text))
        description_salary_amount = any(
            _COMPENSATION_CONTEXT.search(
                listing.description[max(0, match.start() - 100):min(len(listing.description), match.end() + 100)]
            )
            for match in _PAID_AMOUNT.finditer(listing.description)
        )
        description_salary_range = any(
            _COMPENSATION_CONTEXT.search(
                listing.description[max(0, match.start() - 100):min(len(listing.description), match.end() + 100)]
            )
            for match in _SALARY_RANGE.finditer(listing.description)
        )
        salary_amount = bool(_PAID_AMOUNT.search(listing.salary)) or description_salary_amount
        salary_range = bool(_SALARY_RANGE.search(listing.salary)) or description_salary_range
        paid_evidence = salary_amount or bool(_PAID_EXPLICIT.search(compensation_text)) or commission_only
        if unpaid_evidence and paid_evidence:
            compensation_status = "unclear"
            compensation_type = "conflicting_evidence"
        elif unpaid_evidence:
            compensation_status = "unpaid"
            compensation_type = "unpaid"
        elif commission_only:
            compensation_status = "paid"
            compensation_type = "commission_only"
        elif paid_evidence:
            compensation_status = "paid"
            compensation_type = "salary_range" if salary_range else \
                "salary_disclosed" if salary_amount else "paid_without_amount"
        else:
            compensation_status = "unclear"
            compensation_type = "not_disclosed"
        criteria["compensation"] = compensation_status
        criteria["compensation_type"] = compensation_type
        if preferences["paid_only"]:
            criteria["compensation_preference"] = (
                "incompatible" if compensation_status == "unpaid"
                else "compatible" if compensation_status == "paid"
                else "unclear"
            )
        else:
            criteria["compensation_preference"] = "not_specified"
        expiry = self._expiry_datetime(listing.expires_at)
        criteria["availability"] = (
            "unclear" if expiry is None
            else "ineligible" if expiry <= self._now()
            else "eligible"
        )

        internship = re.search(r"\bintern(?:ship)?\b", job_text, re.I) is not None
        criteria["internships"] = (
            "ineligible" if internship and not preferences["include_internships"] else "eligible"
        )
        source_types = {
            label for label, pattern in _WORK_TYPE_TERMS.items() if pattern.search(listing.work_type)
        }
        description_types = set()
        for label, pattern in _WORK_TYPE_TERMS.items():
            for match in pattern.finditer(listing.description):
                context = listing.description[max(0, match.start() - 70):min(len(listing.description), match.end() + 70)]
                if _WORK_TYPE_CONTEXT.search(context):
                    description_types.add(label)
                    break
        all_types = source_types | description_types
        if len(all_types) > 1:
            criteria["employment_type"] = "conflicting_or_multiple"
        elif internship or "internship" in all_types:
            criteria["employment_type"] = "internship"
        elif "part_time" in all_types or "freelance" in all_types:
            criteria["employment_type"] = "part_time_or_contract"
        elif "contract" in all_types:
            criteria["employment_type"] = "contract"
        elif "full_time" in all_types:
            criteria["employment_type"] = "full_time"
        else:
            criteria["employment_type"] = "unclear"

        fixed_schedule = any(
            not re.search(
                r"\b(?:no|not|without)(?:\s+\w+){0,2}\s+$",
                lower_text[max(0, match.start() - 40):match.start()],
            )
            and not _GENERIC_FIXED_SCHEDULE.search(
                lower_text[max(0, match.start() - 180):match.end()]
            )
            for match in _FIXED_SCHEDULE.finditer(lower_text)
        )
        flexible_schedule = bool(_FLEXIBLE_SCHEDULE.search(lower_text))
        if fixed_schedule and preferences["avoid_fixed_full_time"]:
            schedule_status = "unclear" if flexible_schedule else "ineligible"
        elif flexible_schedule:
            schedule_status = "eligible"
        else:
            schedule_status = "unclear"
        criteria["schedule"] = schedule_status

        technical = listing.category.casefold() in TECHNICAL_CATEGORIES or bool(_TECHNICAL_TITLE.search(listing.title))
        criteria["technical_role"] = "unclear" if role_conflict else "eligible" if technical else "ineligible"
        criteria["role_consistency"] = role_consistency
        criteria["employer_identity"] = (
            "identified_unverified" if listing.company and listing.company != "Employer not specified" else "missing"
        )
        application_host = (urlsplit(listing.application_url).hostname or "").casefold() \
            if listing.application_url else ""
        source_host = (urlsplit(listing.source_url).hostname or "").casefold()
        if not application_host:
            criteria["application_destination"] = "source_listing_handoff"
        elif application_host == source_host:
            criteria["application_destination"] = "source_site_link_unverified"
        else:
            criteria["application_destination"] = "external_unverified"
        if location_status == "ineligible" or criteria["availability"] == "ineligible":
            eligibility = "ineligible"
        elif location_status == "unclear" or criteria["work_authorization"] == "unclear":
            eligibility = "unclear"
        else:
            eligibility = "eligible"

        reasons = []
        if profile_matches:
            reasons.extend(f"Confirmed profile evidence matches {item}." for item in profile_matches)
        elif technical:
            reasons.append("Technical listing, but no confirmed profile skill match was found.")
        if location_status == "eligible":
            reasons.append(location_reason)
        elif location_status == "ineligible":
            reasons.append(location_reason)
        else:
            reasons.append(location_reason)
        if criteria["schedule"] == "eligible":
            reasons.append("The listing explicitly describes schedule flexibility or accommodation.")
        elif criteria["schedule"] == "ineligible":
            reasons.append("The listing states a fixed schedule that conflicts with the configured preference.")
        elif criteria["schedule"] == "unclear":
            reasons.append("The listing does not establish compatibility with the university schedule.")
        if criteria["compensation"] == "paid":
            reasons.append("The listing provides explicit pay evidence; independently verify the amount and terms.")
        elif criteria["compensation"] == "unpaid":
            reasons.append("The listing explicitly describes the opportunity as unpaid.")
        else:
            reasons.append("Compensation is not stated clearly.")
        if compensation_type == "commission_only":
            reasons.append("Compensation is commission-only; no guaranteed base pay is established.")
        if criteria["internships"] == "ineligible":
            reasons.append("Internships are excluded by the current preference.")
        if criteria["availability"] == "ineligible":
            reasons.append(f"The source listing's explicit expiry date ({listing.expires_at}) has passed.")
        if doc_hints:
            reasons.append("Some matching terms appear only in unverified document text.")

        score = min(20, len(profile_matches) * 5)
        score += 20 if technical and preferences["technical_priority"] else 0
        score += 20 if location_status == "eligible" else 0
        score += 10 if compensation_status == "paid" and compensation_type != "commission_only" else 0
        score += 15 if schedule_status == "eligible" else 0
        score += min(5, len(doc_hints))
        if re.search(r"\b(?:entry.level|junior|graduate|early.career)\b", lower_text):
            score += 10
        score = min(score, 100)

        unclear = []
        if criteria["schedule"] == "unclear":
            unclear.append("Schedule and weekly hours need confirmation.")
        if criteria["compensation"] == "unclear":
            unclear.append("Compensation amount or paid status needs confirmation.")
        elif criteria["compensation"] == "paid":
            unclear.append("Confirm the compensation amount, currency, and payment terms with the employer.")

        required_skill_mentions: list[tuple[str, str]] = []
        preferred_skill_mentions: list[tuple[str, str]] = []
        ambiguous_skill_mentions: list[tuple[str, str]] = []
        for term in SKILL_TERMS:
            escaped = re.escape(term).replace(r"\ ", r"\s+")
            match = re.search(rf"(?<!\w){escaped}(?!\w)", listing.description, re.I)
            if not match:
                continue
            preceding = list(re.finditer(r"[;.!?\n]", listing.description[:match.start()]))
            following = re.search(r"[;.!?\n]", listing.description[match.end():])
            segment_start = preceding[-1].end() if preceding else 0
            segment_end = match.end() + following.start() if following else len(listing.description)
            segment = listing.description[segment_start:segment_end]
            relative_start = match.start() - segment_start
            markers = [
                ("required", marker) for marker in _REQUIRED_SKILL_CONTEXT.finditer(segment)
            ] + [
                ("preferred", marker) for marker in _PREFERRED_SKILL_CONTEXT.finditer(segment)
            ]

            def marker_distance(marker: re.Match[str]) -> int:
                if marker.start() <= relative_start <= marker.end():
                    return 0
                return min(abs(relative_start - marker.start()), abs(relative_start - marker.end()))

            closest = min(markers, key=lambda item: marker_distance(item[1])) if markers else None
            distance = marker_distance(closest[1]) if closest else 0
            context = listing.description[
                max(0, match.start() - 100):min(len(listing.description), match.end() + 100)
            ]
            if closest and distance > 100:
                closest = None
            if closest and closest[0] == "required":
                required_skill_mentions.append((term, context.strip()))
            elif closest and closest[0] == "preferred":
                preferred_skill_mentions.append((term, context.strip()))
            elif len(markers) > 1 and distance <= 20:
                ambiguous_skill_mentions.append((term, context.strip()))

        if role_conflict:
            criteria["required_skill_alignment"] = "unclear"
            criteria["preferred_skill_alignment"] = "unclear"
            missing = ()
        else:
            required_terms = {term for term, _ in required_skill_mentions}
            preferred_terms = {term for term, _ in preferred_skill_mentions}
            criteria["required_skill_alignment"] = (
                "not_stated" if not required_terms
                else "matched" if required_terms <= confirmed_terms
                else "partially_confirmed" if required_terms & confirmed_terms
                else "unconfirmed"
            )
            criteria["preferred_skill_alignment"] = (
                "not_stated" if not preferred_terms
                else "matched" if preferred_terms & confirmed_terms
                else "unconfirmed"
            )
            missing = tuple(
                f"{term}: not confirmed in the candidate profile"
                + ("; appears only in unverified document text" if term in doc_terms else "")
                for term in sorted(required_terms - confirmed_terms)
            )
        for term, _context in ambiguous_skill_mentions:
            unclear.append(f"{term} is described with both required and preferred wording; verify the requirement.")
        if criteria["required_skill_alignment"] == "unconfirmed" and required_skill_mentions:
            unclear.append("Required skills are not established by confirmed candidate-profile facts.")
        elif criteria["required_skill_alignment"] == "partially_confirmed":
            unclear.append("Some explicitly required skills lack confirmed candidate-profile evidence.")

        education_words = _EDUCATION_REQUIREMENT.findall(listing.description)
        education_required = False
        education_supported = False
        if education_words:
            confirmed_education = " ".join(
                entry["text"] for entry in profile_entries if entry.get("field") == "education"
            ).casefold()
            for requirement in dict.fromkeys(word.casefold() for word in education_words):
                context = listing.description.casefold()
                occurrence = context.find(requirement)
                nearby = context[max(0, occurrence - 80):min(len(context), occurrence + len(requirement) + 80)]
                if _REQUIRED_SKILL_CONTEXT.search(nearby) or re.search(
                    r"\b(?:required|must have|must hold|minimum)\b", nearby
                ):
                    education_required = True
                    if requirement in confirmed_education and not re.search(
                        r"\b(?:studying|pursuing|enrolled|working toward)\b", confirmed_education
                    ):
                        education_supported = True
                    else:
                        unclear.append(
                            f"Listing requires {requirement}; the confirmed education profile does not establish it."
                        )
        criteria["education_suitability"] = (
            "not_stated" if not education_required
            else "supported" if education_supported
            else "unclear"
        )
        language_match = _LANGUAGE_REQUIREMENT.search(listing.description)
        criteria["language_suitability"] = "unclear" if language_match else "not_stated"
        if language_match:
            unclear.append("The listing states a language requirement; the profile has no confirmed language proficiency.")

        years = _YEARS_REQUIREMENT.search(f"{listing.title} {listing.description}")
        confirmed_years = self._confirmed_experience_years(profile_entries)
        experience_status = "eligible"
        if years:
            required_years = _year_count(years)
            if confirmed_years is None:
                experience_status = "unclear"
                unclear.append(
                    f"Listing requests {required_years} years of experience; confirmed employment history does not state years."
                )
            elif confirmed_years < required_years:
                experience_status = "ineligible"
                unclear.append(
                    f"Listing requests {required_years} years of experience; confirmed profile states {confirmed_years}."
                )
        elif re.search(
            r"\b(?:senior|staff|principal|lead|manager)\b",
            f"{listing.title} {listing.seniority}", re.I,
        ):
            experience_status = "unclear"
            if confirmed_years is None:
                unclear.append("The title indicates seniority, but the listing/profile do not establish experience fit.")
            else:
                unclear.append(
                    "The title indicates seniority but gives no experience threshold; the profile alone cannot "
                    "establish fit."
                )
        criteria["experience_suitability"] = experience_status
        if listing.seniority.casefold() in {"any", "all levels"}:
            criteria["seniority_suitability"] = "compatible"
        elif listing.seniority or re.search(
            r"\b(?:senior|staff|principal|lead|manager|junior|entry[- ]level)\b", listing.title, re.I,
        ):
            criteria["seniority_suitability"] = (
                "compatible" if years and experience_status == "eligible"
                else "incompatible" if experience_status == "ineligible"
                else "unclear"
            )
        else:
            criteria["seniority_suitability"] = "not_stated"
        if experience_status == "ineligible":
            reasons.append(unclear[-1])
        elif experience_status == "unclear" and any("experience" in item for item in unclear):
            reasons.append(unclear[-1])
        score = max(0, score - 15) if experience_status == "ineligible" else score

        if work_authorization_match:
            unclear.append(
                "The listing mentions work authorization or visa conditions; the candidate's authorization is not confirmed."
            )
        if role_conflict:
            reasons.append("The opening description refers to a different role family than the listing title; verify the role details.")
            unclear.append("The listing title and opening role description conflict; role-specific skill evidence may be unreliable.")
        if criteria["required_skill_alignment"] == "unconfirmed" and required_skill_mentions:
            reasons.append("Explicitly required skills are not established by confirmed candidate-profile facts.")
        if criteria["language_suitability"] == "unclear":
            reasons.append("A language requirement is stated, but confirmed candidate proficiency is unavailable.")
        if criteria["education_suitability"] == "unclear":
            reasons.append("An education requirement is stated, but the confirmed profile does not establish it.")
        if criteria["seniority_suitability"] == "unclear":
            reasons.append("The listing's seniority level has no confirmed experience threshold to compare.")

        preference_mismatch = any((
            criteria["internships"] == "ineligible",
            criteria["schedule"] == "ineligible",
            criteria["compensation_preference"] == "incompatible",
            experience_status == "ineligible",
            criteria["seniority_suitability"] == "incompatible",
            criteria["technical_role"] == "ineligible",
        ))
        if preference_mismatch:
            suitability = "limited"
        elif role_conflict:
            suitability = "unassessed"
        elif profile_matches and experience_status == "eligible" and criteria["schedule"] == "eligible" \
                and criteria["compensation_preference"] == "compatible" \
                and criteria["required_skill_alignment"] in {"matched", "not_stated"} \
                and role_consistency == "consistent" \
                and criteria["availability"] != "ineligible":
            suitability = "strong"
        elif technical:
            suitability = "potential"
        else:
            suitability = "unassessed"

        requirement_hints = self._application_requirement_hints(listing.description)
        warnings = ["The employer identity and posting authenticity have not been independently verified."]
        if criteria["application_destination"] == "external_unverified":
            warnings.append("The external application destination is separate from the source listing and unverified.")
        elif criteria["application_destination"] == "source_site_link_unverified":
            warnings.append("The application link stays on the source site and is unverified.")
        else:
            warnings.append("Only the source listing destination is available; confirm its application handoff.")
        if criteria["employer_identity"] == "missing":
            warnings.append("The listing does not identify an employer.")
        if _SCAM_TERMS.search(listing.description):
            warnings.append("The listing contains language commonly associated with job-payment scams; verify independently.")
        provenance = tuple(
            f"profile entry #{entry['id']} ({entry.get('source_ref', 'user-confirmed')})"
            for entry in profile_entries if any(f"profile entry #{entry['id']}" in match for match in profile_matches)
        ) + tuple(dict.fromkeys(doc_provenance))
        criterion_evidence = []

        def add_evidence(
            criterion: str,
            decision: str,
            source_field: str,
            evidence_text: str,
            explanation: str,
            confidence: str,
            missing_information: str = "",
        ) -> None:
            criterion_evidence.append(CriterionEvidence(
                criterion=criterion,
                decision=decision,
                source_field=source_field,
                evidence=evidence_text[:300],
                confidence=confidence,
                explanation=explanation,
                missing_information=missing_information,
            ))

        location_field = (
            "candidate_required_location" if listing.source_id == "remotive"
            else "jobGeo" if listing.source_id == "jobicy"
            else "location"
        )
        if description_location_evidence:
            location_field, location_text = "description", description_location_evidence
        else:
            location_text = listing.location
        add_evidence(
            "location", location_status, location_field, location_text, location_reason,
            "high" if location_status in {"eligible", "ineligible"} else "low",
            "The listing does not explicitly establish candidate-country eligibility."
            if location_status == "unclear" else "",
        )
        add_evidence(
            "work_authorization", criteria["work_authorization"], "description",
            work_authorization_match.group(0) if work_authorization_match else "",
            "Authorization terms are stated but not checked against candidate-specific work rights."
            if work_authorization_match else "No work-authorization condition was identified.",
            "medium" if work_authorization_match else "low",
            "Confirm the relevant country and candidate authorization." if work_authorization_match else "",
        )
        pay_match = _UNPAID.search(compensation_text) or _PAID_EXPLICIT.search(compensation_text) \
            or _PAID_AMOUNT.search(listing.salary)
        add_evidence(
            "compensation", compensation_status,
            "salary" if listing.salary else "description",
            listing.salary or (pay_match.group(0) if pay_match else ""),
            "Compensation disclosure is classified separately from candidate eligibility.",
            "high" if compensation_status in {"paid", "unpaid"} else "low",
            "Pay status, amount, or terms need employer confirmation."
            if compensation_status == "unclear" else "",
        )
        schedule_match = _FIXED_SCHEDULE.search(listing.description) or _FLEXIBLE_SCHEDULE.search(listing.description)
        add_evidence(
            "schedule", criteria["schedule"], "description",
            schedule_match.group(0) if schedule_match else "",
            "Schedule fit is a preference/suitability signal, not an eligibility gate.",
            "high" if schedule_match else "low",
            "The listing does not establish working hours or schedule flexibility."
            if criteria["schedule"] == "unclear" else "",
        )
        add_evidence(
            "employment_type", criteria["employment_type"],
            "job_type" if listing.source_id == "remotive" else "jobType" if listing.source_id == "jobicy" else "work_type",
            listing.work_type,
            "Employment arrangement is taken from the source listing.",
            "high" if listing.work_type else "low",
            "Employment type was not stated." if criteria["employment_type"] == "unclear" else "",
        )
        add_evidence(
            "technical_role",
            "relevant" if criteria["technical_role"] == "eligible"
            else "unrelated" if criteria["technical_role"] == "ineligible" else "unclear",
            "title/category", f"{listing.title} — {listing.category}",
            "Technical relevance is not proof of candidate qualification.",
            "medium" if technical else "low",
        )
        experience_match = years.group(0) if years else ""
        add_evidence(
            "experience_suitability", experience_status, "description/title",
            experience_match or listing.seniority or listing.title,
            "Experience is compared only with confirmed employment-history facts.",
            "high" if years else "low",
            "A specific experience threshold or confirmed candidate history is missing."
            if experience_status == "unclear" else "",
        )
        add_evidence(
            "seniority_suitability", criteria["seniority_suitability"],
            "jobLevel" if listing.seniority else "title",
            listing.seniority or listing.title,
            "Provider seniority labels are retained as source evidence, not treated as an experience threshold.",
            "medium" if listing.seniority else "low",
            "A comparable experience threshold is not stated." if criteria["seniority_suitability"] == "unclear" else "",
        )
        for term, context in required_skill_mentions:
            add_evidence(
                f"required_skill:{term}",
                "confirmed" if term in confirmed_terms else "unconfirmed",
                "description", context,
                "Required wording is distinguished from preferred or incidental skill mentions.",
                "medium",
                "No confirmed candidate-profile fact supports this skill." if term not in confirmed_terms else "",
            )
        for term, context in preferred_skill_mentions:
            add_evidence(
                f"preferred_skill:{term}",
                "confirmed" if term in confirmed_terms else "not_confirmed",
                "description", context,
                "Preferred wording is not treated as a hard requirement.",
                "medium",
            )
        for term, context in ambiguous_skill_mentions:
            add_evidence(
                f"skill:{term}", "ambiguous", "description", context,
                "The nearby wording indicates both required and preferred status.",
                "low", "Confirm whether this skill is mandatory.",
            )
        add_evidence(
            "role_consistency", criteria["role_consistency"], "description",
            listing.description[:200],
            "Title and opening role-family language are compared conservatively.",
            "low" if role_consistency != "consistent" else "medium",
            "Verify the role-specific requirements because the title and opening description differ."
            if role_conflict else "",
        )
        add_evidence(
            "language_suitability", criteria["language_suitability"], "description",
            language_match.group(0) if language_match else "",
            "The profile has no language-proficiency field; no proficiency is inferred.",
            "medium" if language_match else "low",
            "Confirm language proficiency if this requirement applies." if language_match else "",
        )
        education_match = _EDUCATION_REQUIREMENT.search(listing.description)
        add_evidence(
            "education_suitability", criteria["education_suitability"], "description",
            education_match.group(0) if education_match and education_required else "",
            "Education requirements are assessed only against confirmed profile entries.",
            "medium" if education_required else "low",
            "The confirmed profile does not establish the stated education requirement."
            if criteria["education_suitability"] == "unclear" else "",
        )
        add_evidence(
            "availability", criteria["availability"], "expiryDate",
            listing.expires_at,
            "Only the provider-supplied expiry date is used; feed age or absence is not treated as closure.",
            "high" if listing.expires_at else "low",
            "No explicit expiry date is supplied." if not listing.expires_at else "",
        )
        return Evaluation(
            eligibility=eligibility,
            criteria=criteria,
            score=score,
            reasons=tuple(dict.fromkeys(reasons)),
            profile_matches=tuple(profile_matches),
            document_hints=tuple(doc_hints),
            missing_skills=missing,
            unclear_requirements=tuple(dict.fromkeys(unclear + document_warnings)),
            warnings=tuple(warnings),
            provenance=tuple(dict.fromkeys(provenance)),
            application_requirement_hints=requirement_hints,
            evaluated_at=self._timestamp(),
            suitability=suitability,
            criterion_evidence=tuple(criterion_evidence),
        )

    @staticmethod
    def _duplicate_key(listing: OpportunityListing) -> str:
        company = re.sub(r"\W+", " ", listing.company.casefold()).strip()
        if company in {"", "employer not specified", "unknown", "not specified", "n a"}:
            value = "|".join((listing.source_id, listing.external_id))
            return hashlib.sha256(value.encode("utf-8")).hexdigest()
        value = "|".join(re.sub(r"\W+", " ", part.casefold()).strip()
                        for part in (listing.company, listing.title, listing.location))
        return hashlib.sha256(value.encode("utf-8")).hexdigest()

    @staticmethod
    def _description_overlap(first: str, second: str) -> float:
        first_words = set(re.findall(r"[a-z0-9]+", first.casefold()))
        second_words = set(re.findall(r"[a-z0-9]+", second.casefold()))
        if min(len(first_words), len(second_words)) < 30:
            return 0.0
        return len(first_words & second_words) / len(first_words | second_words)

    def _possible_duplicate_id(self, listing: OpportunityListing) -> int | None:
        company = re.sub(r"\W+", " ", listing.company.casefold()).strip()
        if company in {"", "employer not specified", "unknown", "not specified", "n a"}:
            return None
        rows = self.db.execute(
            "SELECT id, description FROM employment_opportunities "
            "WHERE lower(company) = lower(?) ORDER BY id",
            (listing.company,),
        ).fetchall()
        for row in rows:
            if self._description_overlap(listing.description, row["description"]) >= 0.9:
                return int(row["id"])
        return None

    def _store_listing(self, listing: OpportunityListing) -> int:
        now = self._timestamp()
        key = self._duplicate_key(listing)
        with self.db.transaction():
            current = self.db.execute(
                "SELECT id FROM employment_opportunities WHERE source = ? AND external_id = ?",
                (listing.source_id, listing.external_id),
            ).fetchone()
            if current:
                opportunity_id = int(current["id"])
                self.db.execute(
                    "UPDATE employment_opportunities SET duplicate_key = ?, title = ?, company = ?, category = ?, "
                    "work_type = ?, location = ?, salary = ?, description = ?, source_url = ?, application_url = ?, "
                    "published_at = ?, expires_at = ?, seniority = ?, last_seen_at = ? WHERE id = ?",
                    (key, listing.title, listing.company, listing.category, listing.work_type, listing.location,
                     listing.salary, listing.description, listing.source_url, listing.application_url,
                    listing.published_at, listing.expires_at, listing.seniority, now, opportunity_id),
                )
                return opportunity_id
            duplicate = self.db.execute(
                "SELECT id FROM employment_opportunities WHERE duplicate_key = ? ORDER BY id LIMIT 1", (key,)
            ).fetchone()
            duplicate_id = int(duplicate["id"]) if duplicate else self._possible_duplicate_id(listing)
            cursor = self.db.execute(
                "INSERT INTO employment_opportunities "
                "(source, external_id, duplicate_key, duplicate_of, title, company, category, work_type, location, "
                "salary, description, source_url, application_url, published_at, expires_at, seniority, "
                "first_seen_at, last_seen_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (listing.source_id, listing.external_id, key, duplicate_id,
                 listing.title, listing.company, listing.category, listing.work_type, listing.location,
                 listing.salary, listing.description, listing.source_url, listing.application_url,
                 listing.published_at, listing.expires_at, listing.seniority, now, now),
            )
            return int(cursor.lastrowid)

    def _add_evaluation(
        self,
        opportunity_id: int,
        evaluation: Evaluation,
        profile_fingerprint: str,
        document_fingerprint: str,
    ) -> None:
        payload = {
            "criteria": evaluation.criteria,
            "suitability": evaluation.suitability,
            "criterion_evidence": [
                {
                    "criterion": item.criterion,
                    "decision": item.decision,
                    "source_field": item.source_field,
                    "evidence": item.evidence,
                    "confidence": item.confidence,
                    "explanation": item.explanation,
                    "missing_information": item.missing_information,
                }
                for item in evaluation.criterion_evidence
            ],
            "reasons": evaluation.reasons,
            "profile_matches": evaluation.profile_matches,
            "document_hints": evaluation.document_hints,
            "missing_skills": evaluation.missing_skills,
            "unclear_requirements": evaluation.unclear_requirements,
            "warnings": evaluation.warnings,
            "provenance": evaluation.provenance,
            "application_requirement_hints": evaluation.application_requirement_hints,
            "evaluated_at": evaluation.evaluated_at,
        }
        with self.db.transaction():
            self.db.execute(
                "INSERT INTO employment_evaluations "
                "(opportunity_id, evaluated_at, profile_fingerprint, document_fingerprint, score, eligibility, "
                "evaluation_json) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (opportunity_id, evaluation.evaluated_at, profile_fingerprint, document_fingerprint,
                 evaluation.score, evaluation.eligibility, self._json(payload)),
            )

    def _evaluate_saved(self, opportunity_id: int) -> Evaluation:
        row = self.db.execute(
            "SELECT * FROM employment_opportunities WHERE id = ?", (opportunity_id,)
        ).fetchone()
        if row is None:
            raise ValidationError(f"Opportunity #{opportunity_id} was not found.")
        documents, warnings, document_fingerprint = self._chosen_documents()
        preferences = self.preferences()[0]
        profile_entries = self.profile_entries()
        listing = OpportunityListing(
            source_id=row["source"], external_id=row["external_id"], title=row["title"], company=row["company"],
            category=row["category"], work_type=row["work_type"], location=row["location"], salary=row["salary"],
            description=row["description"], source_url=row["source_url"], application_url=row["application_url"],
            published_at=row["published_at"],
            expires_at=row["expires_at"],
            seniority=row["seniority"],
        )
        profile_fingerprint = self._profile_fingerprint(preferences)
        evaluation = self._evaluate(
            listing, preferences, profile_entries, documents, warnings,
        )
        self._add_evaluation(opportunity_id, evaluation, profile_fingerprint, document_fingerprint)
        return evaluation

    def _source_attempt(self, source: EmploymentSource) -> tuple[bool, str]:
        now = self._now()
        day = now.date().isoformat()
        with self.db.transaction():
            row = self.db.execute(
                "SELECT request_count FROM employment_source_usage WHERE source = ? AND day = ?",
                (source.source_id, day),
            ).fetchone()
            if row and int(row["request_count"]) >= source.max_requests_per_day:
                return False, f"{source.display_name} daily request limit reached; cached results are shown."
            latest = self.db.execute(
                "SELECT last_attempt_at, retry_after_at FROM employment_source_usage WHERE source = ? "
                "ORDER BY day DESC LIMIT 1",
                (source.source_id,),
            ).fetchone()
            if latest:
                try:
                    retry_after_at = datetime.fromisoformat(latest["retry_after_at"]) \
                        if latest["retry_after_at"] else None
                except ValueError:
                    retry_after_at = now
                if retry_after_at and retry_after_at.tzinfo is None:
                    retry_after_at = retry_after_at.replace(tzinfo=timezone.utc)
                if retry_after_at and now < retry_after_at:
                    return False, (
                        f"{source.display_name} is waiting until {retry_after_at.isoformat()} "
                        "as requested by the provider; cached results are shown."
                    )
                try:
                    last = datetime.fromisoformat(latest["last_attempt_at"])
                except ValueError:
                    last = now
                if last.tzinfo is None:
                    last = last.replace(tzinfo=timezone.utc)
                if now - last < timedelta(seconds=source.min_interval_seconds):
                    return False, f"{source.display_name} was checked recently; cached results are shown."
            self.db.execute(
                "INSERT INTO employment_source_usage (source, day, request_count, last_attempt_at) "
                "VALUES (?, ?, 1, ?) ON CONFLICT(source, day) DO UPDATE SET "
                "request_count = request_count + 1, last_attempt_at = excluded.last_attempt_at",
                (source.source_id, day, now.isoformat()),
            )
        return True, ""

    def _defer_source(self, source_id: str, retry_after: float | None) -> None:
        if retry_after is None or not math.isfinite(retry_after) or retry_after <= 0:
            return
        now = self._now()
        latest_time = datetime.max.replace(tzinfo=timezone.utc)
        max_delay = (latest_time - now).total_seconds()
        retry_at = latest_time if retry_after >= max_delay else now + timedelta(seconds=retry_after)
        with self.db.transaction():
            self.db.execute(
                "UPDATE employment_source_usage SET retry_after_at = ? WHERE source = ? AND day = ?",
                (retry_at.isoformat(), source_id, now.date().isoformat()),
            )

    def discover(self) -> DiscoveryOutcome:
        documents, document_warnings, document_fingerprint = self._chosen_documents()
        preferences = self.preferences()[0]
        profile_entries = self.profile_entries()
        profile_fingerprint = self._profile_fingerprint(preferences)
        errors: list[str] = []
        names: list[str] = []
        fetched_count = 0
        used_cache = False
        for source in self.sources:
            names.append(source.display_name)
            permitted, reason = self._source_attempt(source)
            if not permitted:
                errors.append(reason)
                used_cache = True
                continue
            try:
                listings = source.fetch()
            except EmploymentSourceError as exc:
                self._defer_source(source.source_id, exc.retry_after)
                errors.append(f"{source.display_name}: {exc}")
                continue
            except (OSError, TimeoutError) as exc:
                errors.append(f"{source.display_name}: request failed ({type(exc).__name__}).")
                continue
            fetched_count += len(listings)
            for listing in listings:
                if listing.source_id != source.source_id:
                    errors.append(f"{source.display_name}: ignored a result with an unexpected source identifier.")
                    continue
                opportunity_id = self._store_listing(listing)
                evaluation = self._evaluate(
                    listing, preferences, profile_entries, documents, document_warnings,
                )
                self._add_evaluation(opportunity_id, evaluation, profile_fingerprint, document_fingerprint)
        records = tuple(self.list_opportunities())
        if errors and not fetched_count and records:
            used_cache = True
        return DiscoveryOutcome(
            records=records,
            errors=tuple(errors),
            fetched_count=fetched_count,
            used_cache=used_cache,
            source_names=tuple(names),
        )

    def reevaluate(self, opportunity_id: int) -> OpportunityRecord:
        self._evaluate_saved(opportunity_id)
        record = self.get_opportunity(opportunity_id)
        if record is None:
            raise ValidationError(f"Opportunity #{opportunity_id} was not found.")
        return record

    def verify_availability(self, opportunity_id: int) -> OpportunityRecord:
        record = self.get_opportunity(opportunity_id)
        if record is None:
            raise ValidationError(f"Opportunity #{opportunity_id} was not found.")
        source = next((item for item in self.sources if item.source_id == record.source_id), None)
        checker = getattr(source, "check_status", None) if source is not None else None
        if not callable(checker):
            raise ValidationError(
                f"{record.source_id} has no documented status-check endpoint; verify this listing at its source URL."
            )
        permitted, reason = self._source_attempt(source)
        if not permitted:
            raise ValidationError(reason)
        try:
            status = checker(record.external_id)
        except EmploymentSourceError as exc:
            self._defer_source(source.source_id, exc.retry_after)
            raise ValidationError(f"{source.display_name} could not verify this listing: {exc}") from exc
        if status not in {"active", "closed", "unknown"}:
            raise ValidationError(f"{source.display_name} returned an invalid listing status.")
        checked_at = self._timestamp()
        with self.db.transaction():
            self.db.execute(
                "UPDATE employment_opportunities SET availability_status = ?, availability_verified_at = ? "
                "WHERE id = ?",
                (status, checked_at, opportunity_id),
            )
        refreshed = self.get_opportunity(opportunity_id)
        if refreshed is None:
            raise ValidationError(f"Opportunity #{opportunity_id} was not found after its status check.")
        return refreshed

    def evaluation_history(self, opportunity_id: int) -> list[Evaluation]:
        exists = self.db.execute(
            "SELECT 1 FROM employment_opportunities WHERE id = ?", (opportunity_id,)
        ).fetchone()
        if exists is None:
            raise ValidationError(f"Opportunity #{opportunity_id} was not found.")
        rows = self.db.execute(
            "SELECT evaluation_json, score, eligibility, evaluated_at FROM employment_evaluations "
            "WHERE opportunity_id = ? ORDER BY id",
            (opportunity_id,),
        ).fetchall()
        history = []
        for row in rows:
            try:
                data = json.loads(row["evaluation_json"])
            except (TypeError, json.JSONDecodeError) as exc:
                raise ValidationError("Stored employment evaluation history is unreadable.") from exc
            if not isinstance(data, dict):
                raise ValidationError("Stored employment evaluation history has an invalid format.")

            def text_items(key: str) -> tuple[str, ...]:
                items = data.get(key, [])
                if not isinstance(items, list) or any(not isinstance(item, str) for item in items):
                    raise ValidationError("Stored employment evaluation history has an invalid format.")
                return tuple(items)

            criteria = data.get("criteria", {})
            if not isinstance(criteria, dict) or any(
                not isinstance(key, str) or not isinstance(value, str) for key, value in criteria.items()
            ):
                raise ValidationError("Stored employment evaluation history has an invalid format.")
            criterion_evidence = self._decode_criterion_evidence(data.get("criterion_evidence", []))
            history.append(Evaluation(
                eligibility=row["eligibility"],
                criteria=criteria,
                score=int(row["score"]),
                reasons=text_items("reasons"),
                profile_matches=text_items("profile_matches"),
                document_hints=text_items("document_hints"),
                missing_skills=text_items("missing_skills"),
                unclear_requirements=text_items("unclear_requirements"),
                warnings=text_items("warnings"),
                provenance=text_items("provenance"),
                application_requirement_hints=text_items("application_requirement_hints"),
                evaluated_at=row["evaluated_at"],
                suitability=data.get("suitability", "unassessed"),
                criterion_evidence=criterion_evidence,
            ))
        return history

    @staticmethod
    def _decode_criterion_evidence(raw) -> tuple[CriterionEvidence, ...]:
        if not isinstance(raw, list):
            raise ValidationError("Stored employment criterion evidence has an invalid format.")
        evidence = []
        required_fields = ("criterion", "decision", "source_field", "evidence", "confidence", "explanation")
        for item in raw:
            if not isinstance(item, dict) or any(not isinstance(item.get(key), str) for key in required_fields):
                raise ValidationError("Stored employment criterion evidence has an invalid format.")
            missing = item.get("missing_information", "")
            if not isinstance(missing, str):
                raise ValidationError("Stored employment criterion evidence has an invalid format.")
            evidence.append(CriterionEvidence(
                criterion=item["criterion"],
                decision=item["decision"],
                source_field=item["source_field"],
                evidence=item["evidence"],
                confidence=item["confidence"],
                explanation=item["explanation"],
                missing_information=missing,
            ))
        return tuple(evidence)

    @staticmethod
    def _opportunity_fingerprint(record: OpportunityRecord) -> str:
        contents = (
            record.source_id, record.external_id, record.title, record.company, record.location,
            record.work_type, record.salary, record.description, record.source_url, record.application_url,
            record.expires_at,
            record.seniority,
        )
        return hashlib.sha256(EmploymentService._json(contents).encode("utf-8")).hexdigest()

    @staticmethod
    def _decode_handoff(row) -> dict:
        try:
            data = {
                key: json.loads(row[column])
                for key, column in (
                    ("requirements", "requirements_json"),
                    ("missing_information", "missing_information_json"),
                    ("checklist", "checklist_json"),
                    ("confirmed_facts", "confirmed_facts_json"),
                    ("available_documents", "available_documents_json"),
                    ("selected_documents", "selected_documents_json"),
                )
            }
        except (TypeError, json.JSONDecodeError) as exc:
            raise ValidationError("Stored application handoff is unreadable.") from exc
        if any(not isinstance(data[key], list) for key in data):
            raise ValidationError("Stored application handoff has an invalid format.")
        return {
            "id": int(row["id"]),
            "opportunity_id": int(row["opportunity_id"]),
            "destination_url": row["destination_url"],
            "state": row["state"],
            "revision": int(row["revision"]),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            **data,
        }

    def _handoff_row(self, opportunity_id: int):
        return self.db.execute(
            "SELECT * FROM employment_handoffs WHERE opportunity_id = ?", (opportunity_id,)
        ).fetchone()

    def get_handoff(self, opportunity_id: int) -> dict | None:
        row = self._handoff_row(opportunity_id)
        if row is None:
            return None
        handoff = self._decode_handoff(row)
        record = self.get_opportunity(opportunity_id)
        if record is None:
            raise ValidationError(f"Opportunity #{opportunity_id} was not found.")
        current_profile_fingerprint, current_document_fingerprint = self._current_evaluation_fingerprints()
        handoff["stale"] = (
            row["profile_fingerprint"] != current_profile_fingerprint
            or row["document_fingerprint"] != current_document_fingerprint
            or row["opportunity_fingerprint"] != self._opportunity_fingerprint(record)
        )
        return handoff

    def _snapshot_handoff_history(self, handoff_id: int) -> None:
        row = self.db.execute(
            "SELECT * FROM employment_handoffs WHERE id = ?", (handoff_id,)
        ).fetchone()
        if row is None:
            raise ValidationError("Application handoff was not found.")
        snapshot = {key: row[key] for key in row.keys()}
        self.db.execute(
            "INSERT INTO employment_handoff_history (handoff_id, revision, snapshot_json, created_at) "
            "VALUES (?, ?, ?, ?)",
            (handoff_id, row["revision"], self._json(snapshot), self._timestamp()),
        )

    def prepare_handoff(self, opportunity_id: int) -> dict:
        record = self.get_opportunity(opportunity_id)
        if record is None:
            raise ValidationError(f"Opportunity #{opportunity_id} was not found.")
        if record.disposition not in {"saved", "interesting"}:
            raise ValidationError("Save or mark this opportunity interesting before preparing its handoff.")
        document_fingerprint = self._chosen_documents()[2]
        if record.evaluation is None or record.evaluation_stale:
            record = self.reevaluate(opportunity_id)
        profile_entries = self.profile_entries()
        preferences = self.preferences()[0]
        profile_fingerprint = self._profile_fingerprint(preferences)
        opportunity_fingerprint = self._opportunity_fingerprint(record)
        existing = self._handoff_row(opportunity_id)
        if existing:
            current = self.get_handoff(opportunity_id)
            if not current["stale"]:
                return current
            if current["state"] not in {"prepared", "destination_opened", "failed"}:
                raise ValidationError(
                    "This handoff has a recorded outcome and cannot be refreshed. Its saved history is preserved."
                )
            existing_checklist = current["checklist"]
            checklist = [
                {**item, "complete": False} for item in existing_checklist
            ]
            selected = current["selected_documents"]
            state = "prepared"
            handoff_id = current["id"]
            revision = current["revision"] + 1
            created_at = current["created_at"]
        else:
            checklist = [
                {"step": index, "label": label, "complete": False}
                for index, label in enumerate((
                    "Verify employer identity and that the opportunity is still open.",
                    "Review the original application instructions and exact destination.",
                    "Complete application fields using only confirmed facts; ask about unknown answers.",
                    "Review every declaration, eligibility question and sensitive request yourself.",
                    "Choose and verify required attachments and their filenames.",
                    "Review the exact final form and attachments before submitting independently.",
                    "Record the outcome here after completing the application yourself.",
                ), start=1)
            ]
            selected = []
            state = "prepared"
            handoff_id = None
            revision = 1
            created_at = self._timestamp()
        available_documents = [
            {
                "id": item["id"],
                "file_name": item["file_name"],
                "category": item["category"],
                "file_type": item["file_type"],
                "content_sha256": item["content_sha256"],
                "active": item["active"],
                "integrity_ok": item["integrity_ok"],
            }
            for item in self.list_documents()
        ]
        available_by_id = {item["id"]: item for item in available_documents if item["active"]}
        selected = [
            item for item in selected
            if item.get("id") in available_by_id
            and available_by_id[item["id"]]["integrity_ok"]
            and item.get("content_sha256") == available_by_id[item["id"]]["content_sha256"]
        ]
        requirements = list(
            record.evaluation.application_requirement_hints if record.evaluation else ()
        )
        missing_information = [
            "The employer's application form and exact required fields have not been inspected.",
            "Questions not directly answered by the confirmed profile must remain unanswered until you provide the facts.",
            "Legal declarations, eligibility confirmations and sensitive questions require your direct review and answer.",
        ]
        available_categories = {
            item["category"] for item in available_documents if item["active"] and item["integrity_ok"]
        }
        category_requirements = {
            "CV/resume": ({"cv"}, "CV or resume"),
            "certificate": ({"academic_certificate", "professional_certificate"}, "certificate"),
            "portfolio": ({"project"}, "portfolio or project document"),
        }
        for requirement in requirements:
            for key, (categories, label) in category_requirements.items():
                if key.casefold() in requirement.casefold() and not (categories & available_categories):
                    missing_information.append(
                        f"A {label} may be required, but no matching active document is available locally."
                    )
            if "cover letter" in requirement.casefold():
                missing_information.append(
                    "A cover letter may be required; Avite does not create one. Use CVForge or prepare it yourself."
                )
        confirmed_facts = [
            {
                "id": item["id"],
                "field": item["field"],
                "text": item["text"],
                "provenance": item.get("source_ref", "user-confirmed"),
            }
            for item in profile_entries
        ]
        destination = record.application_url or record.source_url
        now = self._timestamp()
        fields = (
            destination,
            self._json(requirements),
            self._json(missing_information),
            self._json(checklist),
            self._json(confirmed_facts),
            self._json(available_documents),
            self._json(selected),
            state,
            profile_fingerprint,
            document_fingerprint,
            opportunity_fingerprint,
            revision,
            created_at,
            now,
        )
        with self.db.transaction():
            if handoff_id is None:
                cursor = self.db.execute(
                    "INSERT INTO employment_handoffs "
                    "(opportunity_id, destination_url, requirements_json, missing_information_json, checklist_json, "
                    "confirmed_facts_json, available_documents_json, selected_documents_json, state, profile_fingerprint, "
                    "document_fingerprint, opportunity_fingerprint, revision, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (opportunity_id, *fields),
                )
                handoff_id = int(cursor.lastrowid)
            else:
                self.db.execute(
                    "UPDATE employment_handoffs SET destination_url = ?, requirements_json = ?, "
                    "missing_information_json = ?, checklist_json = ?, confirmed_facts_json = ?, "
                    "available_documents_json = ?, selected_documents_json = ?, state = ?, "
                    "profile_fingerprint = ?, document_fingerprint = ?, opportunity_fingerprint = ?, revision = ?, "
                    "created_at = ?, updated_at = ? WHERE id = ?",
                    (*fields, handoff_id),
                )
            self._snapshot_handoff_history(handoff_id)
        result = self.get_handoff(opportunity_id)
        if result is None:
            raise ValidationError("Application handoff could not be loaded after preparation.")
        return result

    def set_handoff_documents(self, opportunity_id: int, document_ids: tuple[int, ...]) -> dict:
        current = self.get_handoff(opportunity_id)
        if current is None:
            raise ValidationError("Prepare an application handoff first.")
        if current["stale"]:
            raise ValidationError("This handoff is stale; refresh it before changing attachment selection.")
        inventory = {item["id"]: item for item in self.list_documents() if item["active"]}
        if len(set(document_ids)) != len(document_ids):
            raise ValidationError("Select each document at most once.")
        missing = [document_id for document_id in document_ids if document_id not in inventory]
        if missing:
            raise ValidationError(f"Active document(s) not found: {', '.join(map(str, missing))}.")
        damaged = [document_id for document_id in document_ids if not inventory[document_id]["integrity_ok"]]
        if damaged:
            raise ValidationError(
                f"Document(s) {', '.join(map(str, damaged))} failed fingerprint verification and cannot be selected."
            )
        if current["state"] in {"submitted", "submission_uncertain", "interviewing", "rejected", "withdrawn"}:
            raise ValidationError("Attachments cannot be changed after an outcome has been recorded.")
        selected = [
            {
                "id": document_id,
                "file_name": inventory[document_id]["file_name"],
                "category": inventory[document_id]["category"],
                "content_sha256": inventory[document_id]["content_sha256"],
            }
            for document_id in document_ids
        ]
        self._update_handoff(opportunity_id, {
            "selected_documents_json": self._json(selected),
            "state": current["state"] if current["state"] != "destination_opened" else "prepared",
        })
        result = self.get_handoff(opportunity_id)
        if result is None:
            raise ValidationError("Application handoff disappeared after updating attachments.")
        return result

    def set_handoff_checklist(self, opportunity_id: int, step: int, complete: bool) -> dict:
        current = self.get_handoff(opportunity_id)
        if current is None:
            raise ValidationError("Prepare an application handoff first.")
        if current["stale"]:
            raise ValidationError("This handoff is stale; refresh it before changing checklist progress.")
        if current["state"] in {"submitted", "submission_uncertain", "interviewing", "rejected", "withdrawn"}:
            raise ValidationError("Checklist progress cannot be changed after an outcome has been recorded.")
        checklist = current["checklist"]
        item = next((entry for entry in checklist if entry["step"] == step), None)
        if item is None:
            raise ValidationError(f"Checklist step must be between 1 and {len(checklist)}.")
        item["complete"] = complete
        self._update_handoff(opportunity_id, {
            "checklist_json": self._json(checklist),
            "state": current["state"],
        })
        result = self.get_handoff(opportunity_id)
        if result is None:
            raise ValidationError("Application handoff disappeared after updating checklist progress.")
        return result

    def _update_handoff(self, opportunity_id: int, fields: dict[str, str]) -> None:
        current = self._handoff_row(opportunity_id)
        if current is None:
            raise ValidationError("Prepare an application handoff first.")
        allowed = {"selected_documents_json", "checklist_json", "state"}
        if set(fields) - allowed:
            raise ValidationError("Unsupported application handoff update.")
        values = {**fields, "revision": int(current["revision"]) + 1, "updated_at": self._timestamp()}
        assignments = ", ".join(f"{key} = ?" for key in values)
        with self.db.transaction():
            self.db.execute(
                f"UPDATE employment_handoffs SET {assignments} WHERE opportunity_id = ?",
                (*values.values(), opportunity_id),
            )
            self._snapshot_handoff_history(int(current["id"]))

    def mark_handoff_opened(self, opportunity_id: int) -> dict:
        current = self.get_handoff(opportunity_id)
        if current is None:
            raise ValidationError("Prepare an application handoff first.")
        if current["stale"]:
            raise ValidationError("This handoff is stale; refresh it before opening its saved destination.")
        if current["state"] in {"submitted", "submission_uncertain", "interviewing", "rejected", "withdrawn"}:
            raise ValidationError("This handoff already has a recorded outcome and cannot be reopened.")
        self._update_handoff(opportunity_id, {
            "state": "destination_opened",
        })
        result = self.get_handoff(opportunity_id)
        if result is None:
            raise ValidationError("Application handoff disappeared after opening its destination.")
        return result

    def record_handoff_outcome(self, opportunity_id: int, outcome: str) -> dict:
        state_map = {
            "submitted": ("submitted", "submitted"),
            "uncertain": ("submission_uncertain", None),
            "failed": ("failed", None),
            "interviewing": ("interviewing", "interviewing"),
            "rejected": ("rejected", "rejected"),
            "withdrawn": ("withdrawn", "withdrawn"),
        }
        if outcome not in state_map:
            raise ValidationError("Outcome must be submitted, uncertain, failed, interviewing, rejected or withdrawn.")
        current = self.get_handoff(opportunity_id)
        if current is None:
            raise ValidationError("Prepare an application handoff first.")
        if current["stale"]:
            raise ValidationError("This handoff is stale; refresh it before recording a manual outcome.")
        terminal_states = {
            "submitted", "submission_uncertain", "interviewing", "rejected", "withdrawn",
        }
        if current["state"] in terminal_states:
            if current["state"] == state:
                return current
            raise ValidationError(
                "This handoff already has a recorded outcome; preserve it and create a new opportunity record if needed."
            )
        if outcome == "submitted" and any(not item["complete"] for item in current["checklist"][:6]):
            raise ValidationError(
                "Mark checklist steps 1-6 complete after your own review before recording a submitted outcome."
            )
        state, application_status = state_map[outcome]
        existing = self._handoff_row(opportunity_id)
        checklist = current["checklist"]
        checklist[-1]["complete"] = True
        values = {
            "state": state,
            "checklist_json": self._json(checklist),
            "revision": int(existing["revision"]) + 1,
            "updated_at": self._timestamp(),
        }
        assignments = ", ".join(f"{key} = ?" for key in values)
        with self.db.transaction():
            self.db.execute(
                f"UPDATE employment_handoffs SET {assignments} WHERE opportunity_id = ?",
                (*values.values(), opportunity_id),
            )
            if application_status is not None:
                self.db.execute(
                    "UPDATE employment_opportunities SET application_status = ? WHERE id = ?",
                    (application_status, opportunity_id),
                )
            self._snapshot_handoff_history(int(existing["id"]))
        result = self.get_handoff(opportunity_id)
        if result is None:
            raise ValidationError("Application handoff disappeared after recording its outcome.")
        return result

    def handoff_history(self, opportunity_id: int) -> list[dict]:
        handoff = self._handoff_row(opportunity_id)
        if handoff is None:
            raise ValidationError("Prepare an application handoff first.")
        rows = self.db.execute(
            "SELECT revision, snapshot_json, created_at FROM employment_handoff_history "
            "WHERE handoff_id = ? ORDER BY revision",
            (handoff["id"],),
        ).fetchall()
        history = []
        for row in rows:
            try:
                snapshot = json.loads(row["snapshot_json"])
            except (TypeError, json.JSONDecodeError) as exc:
                raise ValidationError("Stored application handoff history is unreadable.") from exc
            if not isinstance(snapshot, dict):
                raise ValidationError("Stored application handoff history has an invalid format.")
            history.append({"revision": int(row["revision"]), "created_at": row["created_at"], "snapshot": snapshot})
        return history

    def _current_evaluation_fingerprints(self) -> tuple[str, str]:
        preferences = self.preferences()[0]
        document_fingerprint, _ = self._document_state()
        return self._profile_fingerprint(preferences), document_fingerprint

    def _record(self, row, current_fingerprints: tuple[str, str] | None = None) -> OpportunityRecord:
        evaluation_row = self.db.execute(
            "SELECT evaluation_json, score, eligibility, evaluated_at, profile_fingerprint, document_fingerprint "
            "FROM employment_evaluations "
            "WHERE opportunity_id = ? ORDER BY id DESC LIMIT 1",
            (row["id"],),
        ).fetchone()
        evaluation = None
        if evaluation_row:
            try:
                data = json.loads(evaluation_row["evaluation_json"])
            except (TypeError, json.JSONDecodeError):
                data = {}
            evaluation = Evaluation(
                eligibility=evaluation_row["eligibility"],
                criteria=data.get("criteria", {}),
                score=int(evaluation_row["score"]),
                reasons=tuple(data.get("reasons", ())),
                profile_matches=tuple(data.get("profile_matches", ())),
                document_hints=tuple(data.get("document_hints", ())),
                missing_skills=tuple(data.get("missing_skills", ())),
                unclear_requirements=tuple(data.get("unclear_requirements", ())),
                warnings=tuple(data.get("warnings", ())),
                provenance=tuple(data.get("provenance", ())),
                application_requirement_hints=tuple(data.get("application_requirement_hints", ())),
                evaluated_at=evaluation_row["evaluated_at"],
                suitability=data.get("suitability", "unassessed"),
                criterion_evidence=self._decode_criterion_evidence(data.get("criterion_evidence", [])),
            )
        evaluation_stale = False
        if evaluation_row:
            if current_fingerprints is None:
                current_fingerprints = self._current_evaluation_fingerprints()
            evaluation_stale = (
                evaluation_row["profile_fingerprint"] != current_fingerprints[0]
                or evaluation_row["document_fingerprint"] != current_fingerprints[1]
            )
            if self._is_expired(row["expires_at"]) and (
                evaluation is None or evaluation.criteria.get("availability") != "ineligible"
            ):
                evaluation_stale = True
        availability_status = row["availability_status"]
        availability_verified_at = row["availability_verified_at"]
        if availability_status == "unknown" and self._is_expired(row["expires_at"]):
            availability_status = "closed"
        return OpportunityRecord(
            id=int(row["id"]), source_id=row["source"], external_id=row["external_id"],
            title=row["title"], company=row["company"], category=row["category"], work_type=row["work_type"],
            location=row["location"], salary=row["salary"], description=row["description"],
            source_url=row["source_url"], application_url=row["application_url"],
            published_at=row["published_at"], expires_at=row["expires_at"], disposition=row["disposition"],
            application_status=row["application_status"], notes=row["notes"], deadline=row["deadline"],
            duplicate_of=int(row["duplicate_of"]) if row["duplicate_of"] is not None else None,
            last_seen_at=row["last_seen_at"],
            seniority=row["seniority"],
            availability_status=availability_status,
            availability_verified_at=availability_verified_at,
            evaluation_stale=evaluation_stale,
            evaluation=evaluation,
        )

    def list_opportunities(self, *, saved_only: bool = False) -> list[OpportunityRecord]:
        if saved_only:
            rows = self.db.execute(
                "SELECT * FROM employment_opportunities WHERE disposition IN ('saved', 'interesting') "
                "OR application_status != 'not_started' ORDER BY id DESC"
            ).fetchall()
        else:
            rows = self.db.execute(
                "SELECT * FROM employment_opportunities WHERE disposition != 'dismissed' ORDER BY id DESC"
            ).fetchall()
        current_fingerprints = self._current_evaluation_fingerprints() if rows else None
        records = [self._record(row, current_fingerprints) for row in rows]
        return sorted(
            records,
            key=lambda record: (
                {"eligible": 0, "unclear": 1, "ineligible": 2}.get(
                    record.evaluation.eligibility if record.evaluation else "unclear", 1
                ),
                {"strong": 0, "potential": 1, "limited": 2, "unassessed": 3}.get(
                    record.evaluation.suitability if record.evaluation else "unassessed", 3
                ),
                -len(record.evaluation.profile_matches) if record.evaluation else 0,
                -record.id,
            ),
        )

    def get_opportunity(self, opportunity_id: int) -> OpportunityRecord | None:
        row = self.db.execute("SELECT * FROM employment_opportunities WHERE id = ?", (opportunity_id,)).fetchone()
        return self._record(row) if row else None

    def set_disposition(self, opportunity_id: int, disposition: str) -> None:
        if disposition not in {"saved", "interesting", "dismissed"}:
            raise ValidationError("Disposition must be saved, interesting or dismissed.")
        with self.db.transaction():
            cursor = self.db.execute(
                "UPDATE employment_opportunities SET disposition = ? WHERE id = ?",
                (disposition, opportunity_id),
            )
        if not cursor.rowcount:
            raise ValidationError(f"Opportunity #{opportunity_id} was not found.")

    def set_application_status(self, opportunity_id: int, status: str) -> None:
        if status not in APPLICATION_STATUSES:
            raise ValidationError(f"Status must be one of: {', '.join(sorted(APPLICATION_STATUSES))}.")
        with self.db.transaction():
            cursor = self.db.execute(
                "UPDATE employment_opportunities SET application_status = ? WHERE id = ?",
                (status, opportunity_id),
            )
        if not cursor.rowcount:
            raise ValidationError(f"Opportunity #{opportunity_id} was not found.")

    def set_note(self, opportunity_id: int, note: str) -> None:
        note = note.strip()
        if len(note) > MAX_NOTE_CHARS:
            raise ValidationError(f"Notes must be no longer than {MAX_NOTE_CHARS} characters.")
        with self.db.transaction():
            cursor = self.db.execute(
                "UPDATE employment_opportunities SET notes = ? WHERE id = ?", (note, opportunity_id)
            )
        if not cursor.rowcount:
            raise ValidationError(f"Opportunity #{opportunity_id} was not found.")

    def set_deadline(self, opportunity_id: int, deadline: str) -> None:
        try:
            valid_date = datetime.strptime(deadline, "%Y-%m-%d").date().isoformat()
        except ValueError:
            raise ValidationError("Deadline must use YYYY-MM-DD.") from None
        with self.db.transaction():
            cursor = self.db.execute(
                "UPDATE employment_opportunities SET deadline = ? WHERE id = ?", (valid_date, opportunity_id)
            )
        if not cursor.rowcount:
            raise ValidationError(f"Opportunity #{opportunity_id} was not found.")

    def saved_status(self) -> list[dict]:
        result = []
        for record in self.list_opportunities(saved_only=True):
            result.append({
                "id": record.id,
                "title": record.title,
                "company": record.company,
                "disposition": record.disposition,
                "application_status": record.application_status,
                "deadline": record.deadline,
                "last_seen_at": record.last_seen_at,
                "source_url": record.source_url,
            })
        return result
