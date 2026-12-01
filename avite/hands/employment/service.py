from __future__ import annotations

import hashlib
import io
import json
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
    DiscoveryOutcome, Evaluation, OpportunityListing, OpportunityRecord,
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
_FLEXIBLE_SCHEDULE = re.compile(
    r"\b(?:flexible hours|flexible schedule|async(?:hronous)?|set your own hours|"
    r"choose your own hours|work on your own schedule|accommodate(?:s|d)? (?:your )?"
    r"(?:university|classes|studies)|work around (?:your )?(?:classes|studies))\b",
    re.I,
)
_UNPAID = re.compile(r"\b(?:unpaid|volunteer(?:ing)?|no compensation|expenses only)\b", re.I)
_PAID_EXPLICIT = re.compile(
    r"\b(?:paid position|paid role|paid contract|paid opportunity|hourly wage|salary provided)\b", re.I,
)
_PAID_AMOUNT = re.compile(
    r"(?:[$€£]\s?\d[\d,]*(?:\.\d+)?|\b(?:USD|EUR|GBP|RWF|CAD|AUD)\s?\d[\d,]*(?:\.\d+)?\b"
    r"|\b\d[\d,]*(?:\.\d+)?\s?(?:USD|EUR|GBP|RWF|CAD|AUD)\b)",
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
    r"\b(?:united states|u\.?s\.?a?\.?|canada|europe|european union|uk|united kingdom|"
    r"australia|new zealand|india|singapore|japan)\b",
    re.I,
)
_WORLDWIDE = re.compile(r"\b(?:worldwide|global|anywhere)\b", re.I)
_AFRICA = re.compile(r"\bafrica(?:n countries)?\b", re.I)
_EXCLUDES_HOME = re.compile(r"\b(?:except|excluding|not available in|cannot hire in|can't hire in)\b[^.]{0,80}\b", re.I)
_YEARS_REQUIREMENT = re.compile(r"\b(\d{1,2})\+?\s+years?(?: of)? experience\b", re.I)
_EDUCATION_REQUIREMENT = re.compile(r"\b(?:bachelor|bsc|ba|degree|diploma|master|ph\.?d)\b", re.I)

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
                  never submits an application.

Supported local text extraction: TXT, Markdown and DOCX. Other document types
remain inventoried locally but are not text-extracted. Extracted document text
is used only on this computer and is never sent to discovery services. Text
found in documents is an unverified hint, not a confirmed qualification.

Imported files and the database are not encrypted. The current database backup
does not include files in this documents folder; keep a separate local backup
of this workspace. See the Avite employment guide for details.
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
            return raw.decode("utf-8-sig", errors="replace")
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
        normalized = location.casefold()
        exclusion = _EXCLUDES_HOME.search(normalized)
        if exclusion and (
            home_country.casefold() in exclusion.group(0)
            or home_country.casefold() == "rwanda" and _AFRICA.search(exclusion.group(0))
        ):
            return "ineligible", f"The location restriction explicitly excludes {home_country}."
        if home_country.casefold() in normalized:
            return "eligible", f"The listing explicitly includes {home_country}."
        if home_country.casefold() == "rwanda" and _AFRICA.search(normalized):
            return "eligible", "The listing explicitly includes applicants living in Africa."
        if _WORLDWIDE.search(normalized):
            return "unclear", "The listing says worldwide, but does not explicitly confirm Rwanda eligibility."
        if _KNOWN_RESTRICTED_LOCATIONS.search(normalized):
            return "ineligible", "The stated location restriction does not include the candidate's country."
        if not location.strip():
            return "unclear", "The listing does not state candidate location eligibility."
        return "unclear", "The stated location does not establish eligibility for the candidate's country."

    def _evaluate(
        self,
        listing: OpportunityListing,
        preferences: dict,
        profile_entries: list[dict],
        documents: list[tuple[str, str]],
        document_warnings: list[str],
    ) -> Evaluation:
        job_text = " ".join((listing.title, listing.category, listing.work_type, listing.location,
                            " ".join(listing.tags), listing.description)).casefold()
        profile_skill_entries = [
            entry for entry in profile_entries
            if entry.get("field") in {"verified_qualification", "demonstrated_skill", "self_reported_skill"}
        ]
        profile_matches = []
        confirmed_terms: set[str] = set()
        for term in SKILL_TERMS:
            matches = [entry for entry in profile_skill_entries if self._has_phrase(entry["text"], term)]
            if matches and self._has_phrase(job_text, term):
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
                        and self._has_phrase(job_text, term):
                    doc_terms.add(term)
                    doc_hints.append(f"{term} ({provenance})")

        missing = tuple(
            f"{term}: mentioned in listing; not found in confirmed profile or selected document text"
            for term in SKILL_TERMS
            if self._has_phrase(job_text, term) and term not in confirmed_terms and term not in doc_terms
        )
        home_country = str(preferences["home_country"])
        criteria = {}
        location_status, location_reason = self._eligibility_location(listing.location, home_country)
        criteria["location"] = location_status

        lower_text = job_text
        compensation_text = " ".join((listing.salary, listing.description, listing.work_type, listing.title))
        unpaid_evidence = bool(_UNPAID.search(compensation_text))
        paid_evidence = bool(_PAID_AMOUNT.search(compensation_text) or _PAID_EXPLICIT.search(compensation_text))
        if unpaid_evidence and paid_evidence:
            compensation_status = "unclear"
        elif unpaid_evidence:
            compensation_status = "unpaid"
        elif paid_evidence:
            compensation_status = "paid"
        else:
            compensation_status = "unclear"
        criteria["compensation"] = compensation_status

        internship = re.search(r"\bintern(?:ship)?\b", job_text, re.I) is not None
        criteria["internships"] = (
            "ineligible" if internship and not preferences["include_internships"] else "eligible"
        )

        fixed_schedule = bool(_FIXED_SCHEDULE.search(lower_text))
        flexible_schedule = bool(_FLEXIBLE_SCHEDULE.search(lower_text))
        if fixed_schedule and preferences["avoid_fixed_full_time"]:
            schedule_status = "unclear" if flexible_schedule else "ineligible"
        elif flexible_schedule:
            schedule_status = "eligible"
        else:
            schedule_status = "unclear"
        criteria["schedule"] = schedule_status

        technical = any(self._has_phrase(job_text, term) for term in SKILL_TERMS) \
            or listing.category.casefold() in TECHNICAL_CATEGORIES
        criteria["technical_role"] = "eligible" if technical else "unclear"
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
        hard_criteria = ["location"]
        if preferences["paid_only"]:
            hard_criteria.append("compensation")
        if not preferences["include_internships"]:
            hard_criteria.append("internships")
        if preferences["avoid_fixed_full_time"] or preferences["university_schedule"]:
            hard_criteria.append("schedule")
        if (
            any(criteria[key] == "ineligible" for key in hard_criteria)
            or preferences["paid_only"] and compensation_status == "unpaid"
        ):
            eligibility = "ineligible"
        elif all(criteria[key] in {"eligible", "paid"} for key in hard_criteria):
            eligibility = "eligible"
        else:
            eligibility = "unclear"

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
        if criteria["internships"] == "ineligible":
            reasons.append("Internships are excluded by the current preference.")
        if doc_hints:
            reasons.append("Some matching terms appear only in unverified document text.")

        score = min(20, len(profile_matches) * 5)
        score += 20 if technical and preferences["technical_priority"] else 0
        score += 20 if location_status == "eligible" else 0
        score += 10 if compensation_status == "paid" else 0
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
        education_words = _EDUCATION_REQUIREMENT.findall(listing.description)
        if education_words:
            confirmed_education = " ".join(
                entry["text"] for entry in profile_entries if entry.get("field") == "education"
            ).casefold()
            for requirement in dict.fromkeys(word.casefold() for word in education_words):
                if requirement not in confirmed_education:
                    unclear.append(f"Listing mentions {requirement}; the confirmed profile does not establish it.")
        years = _YEARS_REQUIREMENT.search(listing.description)
        if years and not any(entry.get("field") == "employment_experience" for entry in profile_entries):
            unclear.append(f"Listing requests {years.group(1)} years of experience; the profile has no confirmed work history.")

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
        )

    @staticmethod
    def _duplicate_key(listing: OpportunityListing) -> str:
        value = "|".join(re.sub(r"\W+", " ", part.casefold()).strip()
                        for part in (listing.company, listing.title, listing.location))
        return hashlib.sha256(value.encode("utf-8")).hexdigest()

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
                    "published_at = ?, last_seen_at = ? WHERE id = ?",
                    (key, listing.title, listing.company, listing.category, listing.work_type, listing.location,
                     listing.salary, listing.description, listing.source_url, listing.application_url,
                    listing.published_at, now, opportunity_id),
                )
                return opportunity_id
            duplicate = self.db.execute(
                "SELECT id FROM employment_opportunities WHERE duplicate_key = ? ORDER BY id LIMIT 1", (key,)
            ).fetchone()
            cursor = self.db.execute(
                "INSERT INTO employment_opportunities "
                "(source, external_id, duplicate_key, duplicate_of, title, company, category, work_type, location, "
                "salary, description, source_url, application_url, published_at, first_seen_at, last_seen_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (listing.source_id, listing.external_id, key, int(duplicate["id"]) if duplicate else None,
                 listing.title, listing.company, listing.category, listing.work_type, listing.location,
                 listing.salary, listing.description, listing.source_url, listing.application_url,
                 listing.published_at, now, now),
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
                "SELECT last_attempt_at FROM employment_source_usage WHERE source = ? "
                "ORDER BY day DESC LIMIT 1",
                (source.source_id,),
            ).fetchone()
            if latest:
                try:
                    last = datetime.fromisoformat(latest["last_attempt_at"])
                except ValueError:
                    last = now
                if now - last < timedelta(seconds=source.min_interval_seconds):
                    return False, f"{source.display_name} was checked recently; cached results are shown."
            self.db.execute(
                "INSERT INTO employment_source_usage (source, day, request_count, last_attempt_at) "
                "VALUES (?, ?, 1, ?) ON CONFLICT(source, day) DO UPDATE SET "
                "request_count = request_count + 1, last_attempt_at = excluded.last_attempt_at",
                (source.source_id, day, now.isoformat(timespec="seconds")),
            )
        return True, ""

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
            ))
        return history

    def _record(self, row) -> OpportunityRecord:
        evaluation_row = self.db.execute(
            "SELECT evaluation_json, score, eligibility, evaluated_at FROM employment_evaluations "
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
            )
        return OpportunityRecord(
            id=int(row["id"]), source_id=row["source"], external_id=row["external_id"],
            title=row["title"], company=row["company"], category=row["category"], work_type=row["work_type"],
            location=row["location"], salary=row["salary"], description=row["description"],
            source_url=row["source_url"], application_url=row["application_url"],
            published_at=row["published_at"], disposition=row["disposition"],
            application_status=row["application_status"], notes=row["notes"], deadline=row["deadline"],
            duplicate_of=int(row["duplicate_of"]) if row["duplicate_of"] is not None else None,
            last_seen_at=row["last_seen_at"],
            availability_status=row["availability_status"],
            availability_verified_at=row["availability_verified_at"],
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
        records = [self._record(row) for row in rows]
        return sorted(
            records,
            key=lambda record: (
                {"eligible": 0, "unclear": 1, "ineligible": 2}.get(
                    record.evaluation.eligibility if record.evaluation else "unclear", 1
                ),
                -(record.evaluation.score if record.evaluation else 0),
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
