"""Human-in-the-loop approval queue with payload integrity verification.

Lifecycle::

    pending --approve--> approved --consume_for_execution--> executed
       |                    |
       |                    +--(approval older than TTL)--> expired
       +--reject--> rejected
       +--(user edits draft)--> superseded   (also from approved: edit revokes approval)
       +--(payload changed unexpectedly)--> invalidated   (also from approved)

Guarantees:

* An approval binds to one exact payload: the SHA-256 of the action type plus
  its canonical JSON. Approving requires the hash the user was shown.
* Before approval and again before execution, the stored snapshot is checked
  against its hash *and* against the current source record (e.g. the draft).
  Any difference invalidates the request permanently; fail closed.
* Only Origin.USER may approve or reject, enforced here as well as in the
  policy engine (defence in depth).
* Execution consumes an approval exactly once, and only within ``approval_ttl``
  of the decision: yesterday's "yes" does not authorise a send next week.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Mapping, NoReturn

from avite.core.commands import Origin
from avite.errors import (
    ApprovalIntegrityError,
    ApprovalStateError,
    NotAllowedError,
    NotFoundError,
    PermissionDeniedError,
)
from avite.memory.models import ApprovalRequest, ApprovalStatus
from avite.memory.repositories import ApprovalRepository
from avite.security.audit import AuditLog

# Given the stored payload, return the *current* payload of its source record,
# or None if the source no longer exists.
PayloadResolver = Callable[[Mapping[str, Any]], Mapping[str, Any] | None]


def canonical_json(payload: Mapping[str, Any]) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def payload_hash(action_type: str, payload_json: str) -> str:
    return hashlib.sha256(f"{action_type}\n{payload_json}".encode("utf-8")).hexdigest()


DEFAULT_APPROVAL_TTL = timedelta(hours=24)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class ApprovalService:
    def __init__(
        self,
        repo: ApprovalRepository,
        audit: AuditLog,
        *,
        approval_ttl: timedelta = DEFAULT_APPROVAL_TTL,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        self.repo = repo
        self.audit = audit
        self.approval_ttl = approval_ttl
        self._clock = clock
        self._resolvers: dict[str, PayloadResolver] = {}

    # -- registration -----------------------------------------------------
    def register_action(self, action_type: str, resolver: PayloadResolver) -> None:
        self._resolvers[action_type] = resolver

    # -- queries -------------------------------------------------------------
    def get(self, request_id: int) -> ApprovalRequest:
        req = self.repo.get(request_id)
        if req is None:
            raise NotFoundError(f"Approval request #{request_id} does not exist.")
        return req

    def pending(self) -> list[ApprovalRequest]:
        return self.repo.list([ApprovalStatus.PENDING])

    def all(self) -> list[ApprovalRequest]:
        return self.repo.list()

    @staticmethod
    def payload_of(req: ApprovalRequest) -> dict[str, Any]:
        return json.loads(req.payload_json)

    # -- commands ------------------------------------------------------------
    def submit(self, action_type: str, payload: Mapping[str, Any], origin: Origin) -> ApprovalRequest:
        if action_type not in self._resolvers:
            raise NotAllowedError(f"'{action_type}' is not a recognised approvable action.")
        body = canonical_json(payload)
        req = self.repo.insert(action_type, body, payload_hash(action_type, body), str(origin))
        self.audit.record(
            "approval.submitted", origin=origin, outcome="ok",
            details={"request_id": req.id, "action_type": action_type, "payload_hash": req.payload_hash},
        )
        return req

    def verify(self, request_id: int) -> ApprovalRequest:
        """Check a pending request is intact. Invalidates it and raises if not."""
        req = self.get(request_id)
        if req.status is not ApprovalStatus.PENDING:
            raise ApprovalStateError(f"Request #{request_id} is {req.status}, not pending.")
        self._check_integrity(req)
        return req

    def approve(self, request_id: int, *, expected_hash: str, origin: Origin) -> ApprovalRequest:
        self._require_user(origin, "approve")
        req = self.verify(request_id)
        if req.payload_hash != expected_hash:
            raise ApprovalIntegrityError(
                f"Request #{request_id} differs from the version you reviewed. Review it again."
            )
        if not self.repo.transition(
            request_id, from_status=ApprovalStatus.PENDING, to_status=ApprovalStatus.APPROVED,
            actor=str(origin), expected_hash=expected_hash,
        ):
            raise ApprovalStateError(f"Request #{request_id} changed while it was being approved.")
        self.audit.record(
            "approval.approved", origin=origin, outcome="ok",
            details={"request_id": request_id, "payload_hash": expected_hash},
        )
        return self.get(request_id)

    def reject(self, request_id: int, *, origin: Origin, reason: str | None = None) -> ApprovalRequest:
        self._require_user(origin, "reject")
        req = self.get(request_id)
        if req.status is not ApprovalStatus.PENDING:
            raise ApprovalStateError(f"Request #{request_id} is {req.status}, not pending.")
        if not self.repo.transition(
            request_id, from_status=ApprovalStatus.PENDING, to_status=ApprovalStatus.REJECTED,
            actor=str(origin), reason=reason,
        ):
            raise ApprovalStateError(f"Request #{request_id} changed while it was being rejected.")
        self.audit.record("approval.rejected", origin=origin, outcome="ok", details={"request_id": request_id})
        return self.get(request_id)

    def supersede(
        self, request_id: int, new_payload: Mapping[str, Any], *, origin: Origin, apply_change: Callable[[], None]
    ) -> ApprovalRequest:
        """Replace a pending or approved request after an intentional edit.

        ``apply_change`` performs the edit to the source record. Everything runs
        in one transaction: the old request must be intact *before* the edit,
        then the source is changed, a new pending request is created for
        ``new_payload``, and the old one becomes 'superseded'. An approval is
        never carried over to edited content.
        """
        req = self.get(request_id)
        if req.status not in (ApprovalStatus.PENDING, ApprovalStatus.APPROVED):
            raise ApprovalStateError(f"Request #{request_id} is {req.status}; only pending or approved requests can be edited.")
        self._check_integrity(req)
        body = canonical_json(new_payload)
        if body == req.payload_json:
            raise ApprovalStateError("Nothing changed: the edited content is identical.")
        with self.repo.db.transaction():
            apply_change()
            new = self.repo.insert(req.action_type, body, payload_hash(req.action_type, body), str(origin), replaces_id=req.id)
            if self._current_source_json(new) != body:
                raise ApprovalIntegrityError("The edited source does not match the new request payload.")
            if not self.repo.transition(
                req.id, from_status=req.status, to_status=ApprovalStatus.SUPERSEDED, actor=str(origin),
                reason=f"edited; replaced by #{new.id}", expected_hash=req.payload_hash,
            ):
                raise ApprovalStateError(f"Request #{request_id} changed while it was being edited.")
            self.audit.record(
                "approval.superseded", origin=origin, outcome="ok",
                details={"request_id": req.id, "replaced_by": new.id, "previous_status": req.status,
                         "payload_hash": new.payload_hash},
            )
        return new

    def consume_for_execution(
        self, request_id: int, action_type: str, payload: Mapping[str, Any]
    ) -> ApprovalRequest:
        """The only gate an executor may pass through before an external action.

        Succeeds once, only for an approved request whose payload is
        byte-identical to what was approved and whose source is unchanged.
        No executor exists in Phase 1; this is the contract Phase 3 senders use.
        """
        req = self.get(request_id)
        if req.status is not ApprovalStatus.APPROVED:
            raise ApprovalStateError(f"Request #{request_id} is {req.status}; only approved requests can execute.")
        if self._approval_age(req) > self.approval_ttl:
            self.repo.transition(
                req.id, from_status=ApprovalStatus.APPROVED, to_status=ApprovalStatus.EXPIRED,
                actor="system", reason=f"approved more than {self.approval_ttl} before execution",
            )
            self.audit.record("approval.expired", origin=Origin.SYSTEM, outcome="blocked",
                              details={"request_id": req.id})
            raise ApprovalStateError(f"The approval for request #{req.id} has expired. Review and approve it again.")
        if req.action_type != action_type:
            self._invalidate(req, f"executor requested '{action_type}' but '{req.action_type}' was approved")
        if canonical_json(payload) != req.payload_json:
            self._invalidate(req, "payload presented for execution differs from the approved payload")
        self._check_integrity(req)
        if not self.repo.transition(
            request_id, from_status=ApprovalStatus.APPROVED, to_status=ApprovalStatus.EXECUTED,
            actor="executor", expected_hash=req.payload_hash,
        ):
            raise ApprovalStateError(f"Request #{request_id} was already consumed.")
        self.audit.record(
            "approval.consumed", origin=Origin.SYSTEM, outcome="ok",
            details={"request_id": request_id, "payload_hash": req.payload_hash},
        )
        return self.get(request_id)

    # -- internals -----------------------------------------------------------
    def _approval_age(self, req: ApprovalRequest) -> timedelta:
        try:
            decided = datetime.fromisoformat(req.decided_at or "")
        except ValueError:
            return timedelta.max  # unknown approval time: treat as expired (fail closed)
        return self._clock() - decided

    def _current_source_json(self, req: ApprovalRequest) -> str | None:
        """Canonical JSON of the current source payload for ``req``."""
        current = self._resolvers[req.action_type](json.loads(req.payload_json))
        return canonical_json(current) if current is not None else None

    @staticmethod
    def _require_user(origin: Origin, verb: str) -> None:
        if origin is not Origin.USER:
            raise PermissionDeniedError(f"Only the user can {verb} requests (origin was '{origin}').")

    def _check_integrity(self, req: ApprovalRequest) -> None:
        if payload_hash(req.action_type, req.payload_json) != req.payload_hash:
            self._invalidate(req, "stored payload does not match its recorded hash")
        resolver = self._resolvers.get(req.action_type)
        if resolver is None:
            self._invalidate(req, f"no handler is registered for action '{req.action_type}'")
        try:
            stored = json.loads(req.payload_json)
        except ValueError:
            self._invalidate(req, "stored payload is not valid JSON")
        if not isinstance(stored, dict):
            self._invalidate(req, "stored payload is not a JSON object")
        try:
            current = resolver(stored)
        except (KeyError, TypeError, ValueError):
            self._invalidate(req, "stored payload does not reference a valid source record")
        if current is None:
            self._invalidate(req, "the source record no longer exists")
        if canonical_json(current) != req.payload_json:
            self._invalidate(req, "the source record was modified after the request was created")

    def _invalidate(self, req: ApprovalRequest, reason: str) -> NoReturn:
        self.repo.transition(
            req.id, from_status=req.status, to_status=ApprovalStatus.INVALIDATED, actor="integrity-check", reason=reason
        )
        self.audit.record(
            "approval.invalidated", origin=Origin.SYSTEM, outcome="blocked",
            details={"request_id": req.id, "reason": reason, "previous_status": req.status},
        )
        raise ApprovalIntegrityError(f"Request #{req.id} was invalidated: {reason}. Create a new draft.")
