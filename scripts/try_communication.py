"""Manual quality check of email composition and message assistance on the real model.

Usage: py scripts/try_communication.py [--no-memory-check]
Uses a temporary database; prints every suggestion for human review. Nothing is sent.
"""

from __future__ import annotations

import argparse
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from avite.config import Settings  # noqa: E402
from avite.intelligence.composer import EmailComposer  # noqa: E402
from avite.intelligence.message_assistant import MessageAssistant, render  # noqa: E402
from avite.intelligence.model_manager import ModelError, ModelManager  # noqa: E402
from avite.intelligence.model_registry import get_model  # noqa: E402
from avite.memory.contacts import ContactBook  # noqa: E402
from avite.memory.database import Database  # noqa: E402
from avite.memory.personal import PersonalMemory  # noqa: E402
from avite.memory.repositories import ContactRepository, MemoryRepository  # noqa: E402

EMAILS = [
    ("send an email to john@example.com saying I'll be late for the 3 o'clock meeting", "john@example.com"),
    ("write to hr@company.rw asking about the status of my application", "hr@company.rw"),
    ("email jane.doe@uni.ac.rw to thank her for the reference letter", "jane.doe@uni.ac.rw"),
    ("email sam@example.org to confirm the date we agreed on", "sam@example.org"),
]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--no-memory-check", action="store_true")
    parser.add_argument("--messages-only", action="store_true")
    args = parser.parse_args()
    settings = Settings.load()
    manager = ModelManager(get_model("qwen2.5-1.5b"), settings.models_dir, idle_unload_seconds=0,
                           memory_check="warn" if args.no_memory_check else True)
    with tempfile.TemporaryDirectory() as tmp:
        db = Database(Path(tmp) / "t.db")
        memory = PersonalMemory(MemoryRepository(db))
        memory.remember("I prefer concise professional email drafts")
        book = ContactBook(ContactRepository(db), memory)
        teammate = book.add("Sam", relationship="colleague", tone="warm, sincere, short")  # fictional
        book.note("Sam", "Sam is travelling this week")
        recruiter = book.add("Grace", relationship="recruiter")

        composer = EmailComposer(manager)
        for request, to in ([] if args.messages_only else EMAILS):
            t = time.perf_counter()
            try:
                r = composer.compose(request, to, ["I prefer concise professional email drafts"])
                print(f"\n=== EMAIL {time.perf_counter() - t:.1f}s [{r.kind}] {request}")
                print(f"Subject: {r.subject}\n{r.body}" if r.kind == "draft" else r.question)
                for note in r.notes:
                    print(f"  note: {note}")
            except ModelError as exc:
                print(f"\n=== EMAIL {time.perf_counter() - t:.1f}s [error] {request}\n{exc}")

        assistant = MessageAssistant(manager, memory)
        cases = [
            ("reply", teammate, "I waited for your update on the report yesterday. I know you're busy but it left "
                                "me a bit stuck.", "say sorry, I was in meetings all day, I haven't forgotten, "
                                                   "and I'll send it this afternoon"),
            ("reply", recruiter, "Hi Robin, thanks for applying for the Backend Engineer role. Are you available "
                                 "for a 30-minute call on Thursday or Friday?", "give me three options, I'm free Friday"),
            ("explain", teammate, "ok. whatever you think is best I guess", ""),
        ]
        for task, contact, message, instruction in cases:
            t = time.perf_counter()
            try:
                s = (assistant.reply(message, contact, instruction) if task == "reply"
                     else assistant.explain(message, contact))
                print(f"\n=== {task.upper()} {contact.name} ({contact.relationship}) {time.perf_counter() - t:.1f}s"
                      f"  instruction: {instruction or '-'}")
                print(render(s, source="typed"))
            except ModelError as exc:
                print(f"\n=== {task.upper()} {contact.name} {time.perf_counter() - t:.1f}s error: {exc}")
        manager.close()
        db.close()


if __name__ == "__main__":
    main()
