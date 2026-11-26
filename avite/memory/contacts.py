"""Contacts: who the user talks to, how, and what context Avite may keep.

* ``relationship`` and ``tone`` shape reply suggestions for that person.
* Notes are memories in the 'contact' category attached to one contact; they are
  only ever used for that contact (never mixed into another conversation).
* ``retain_context`` = no: Avite will not suggest keeping anything about this
  person. Notes the user adds explicitly are still kept (the user decided).
* Deleting a contact deletes its notes (cascade).
"""

from __future__ import annotations

from dataclasses import dataclass

from avite.errors import NotFoundError, ValidationError
from avite.memory.models import Contact, Memory, MemoryCategory
from avite.memory.personal import PersonalMemory
from avite.memory.repositories import ContactRepository
from avite.security.validation import validate_text

RELATIONSHIPS = ("partner", "family", "friend", "colleague", "recruiter", "university", "other")
RELATIONSHIP_ALIASES = {
    "girlfriend": "partner", "boyfriend": "partner", "wife": "partner", "husband": "partner",
    "fiancee": "partner", "fiance": "partner", "spouse": "partner",
    "mother": "family", "father": "family", "mom": "family", "dad": "family", "sister": "family",
    "brother": "family", "cousin": "family", "work": "colleague", "coworker": "colleague",
    "manager": "colleague", "boss": "colleague", "lecturer": "university", "professor": "university",
    "classmate": "university", "hr": "recruiter",
}


def parse_relationship(value: str) -> str:
    v = value.strip().lower()
    v = RELATIONSHIP_ALIASES.get(v, v)
    if v not in RELATIONSHIPS:
        raise ValidationError(f"Relationship must be one of: {', '.join(RELATIONSHIPS)} (or e.g. girlfriend, mother).")
    return v


def _yes_no(value: str) -> bool:
    v = value.strip().lower()
    if v in {"yes", "y", "true", "on", "1"}:
        return True
    if v in {"no", "n", "false", "off", "0"}:
        return False
    raise ValidationError("Use yes or no.")


@dataclass(frozen=True)
class ContactProfile:
    contact: Contact
    notes: list[Memory]


class ContactBook:
    def __init__(self, repo: ContactRepository, memory: PersonalMemory) -> None:
        self.repo = repo
        self.memory = memory

    def add(self, name: str, *, relationship: str = "other", tone: str = "", language: str = "",
            retain_context: str | bool = True) -> Contact:
        name = " ".join(validate_text(name, "Name", max_len=80).split())
        if "|" in name or ":" in name:
            raise ValidationError("A contact name cannot contain '|' or ':'.")
        if self.repo.by_name(name):
            raise ValidationError(f"A contact named '{name}' already exists. Use 'contact set {name} | ...'.")
        return self.repo.add(
            name, relationship=parse_relationship(relationship),
            tone=validate_text(tone, "Tone", max_len=200) if tone.strip() else "",
            language=validate_text(language, "Language", max_len=40) if language.strip() else "",
            retain_context=retain_context if isinstance(retain_context, bool) else _yes_no(retain_context),
        )

    def get(self, name: str) -> Contact:
        contact = self.repo.by_name(name)
        if contact is None:
            raise NotFoundError(f"No contact named '{name}'. Add one with 'contact add {name} | relationship: ...'.")
        return contact

    def list(self) -> list[Contact]:
        return self.repo.list()

    def set(self, name: str, field: str, value: str) -> Contact:
        contact = self.get(name)
        field = field.strip().lower()
        if field == "relationship":
            self.repo.update(contact.id, "relationship", parse_relationship(value))
        elif field == "tone":
            self.repo.update(contact.id, "tone", validate_text(value, "Tone", max_len=200) if value.strip() else "")
        elif field == "language":
            self.repo.update(contact.id, "language", validate_text(value, "Language", max_len=40) if value.strip() else "")
        elif field in {"retain", "retain_context", "keep context"}:
            self.repo.update(contact.id, "retain_context", int(_yes_no(value)))
        else:
            raise ValidationError("You can set relationship, tone, language or retain.")
        return self.repo.get(contact.id)

    def note(self, name: str, text: str):
        contact = self.get(name)
        return self.memory.remember(text, category=MemoryCategory.CONTACT, contact_id=contact.id,
                                    source_ref=f"contact:{contact.id}")

    def profile(self, name: str) -> ContactProfile:
        contact = self.get(name)
        notes = self.memory.repo.list(contact_id=contact.id, any_contact=False, now=self.memory._now())
        return ContactProfile(contact, notes)

    def forget(self, name: str) -> Contact:
        contact = self.get(name)
        self.repo.delete(contact.id)
        return contact
