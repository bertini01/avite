"""Personal memory: facts and preferences the user asks Avite to remember."""

from __future__ import annotations

from avite.errors import NotFoundError
from avite.memory.models import Memory
from avite.memory.repositories import MemoryRepository
from avite.security.validation import MAX_MEMORY_LEN, validate_text


class PersonalMemory:
    def __init__(self, repo: MemoryRepository) -> None:
        self.repo = repo

    def remember(self, content: str) -> tuple[Memory, bool]:
        """Store ``content``. Returns (memory, created); exact duplicates are not stored twice."""
        content = " ".join(validate_text(content, "Memory", max_len=MAX_MEMORY_LEN).split())
        existing = self.repo.find_exact(content)
        if existing is not None:
            return existing, False
        return self.repo.add(content), True

    def recall(self, query: str | None = None) -> list[Memory]:
        return self.repo.list(query=query.strip() if query else None)

    def forget(self, memory_id: int) -> None:
        if not self.repo.delete(memory_id):
            raise NotFoundError(f"Memory #{memory_id} does not exist.")
