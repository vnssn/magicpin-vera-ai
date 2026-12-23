"""In-memory, versioned storage for the four Vera context scopes.

The judge pushes contexts one at a time and expects the latest version to win.
This module deliberately keeps everything in memory: the challenge runs for a
single test window and the plan forbids adding a database.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import Any, Optional

VALID_SCOPES = ("category", "merchant", "customer", "trigger")


class InvalidContext(ValueError):
    """Raised when a context push cannot be stored."""


@dataclass
class StoredContext:
    scope: str
    context_id: str
    version: int
    payload: dict[str, Any]
    delivered_at: Optional[str] = None


class ContextStore:
    """Thread-safe dictionary of ``(scope, context_id) -> StoredContext``."""

    def __init__(self) -> None:
        self._items: dict[tuple[str, str], StoredContext] = {}
        self._lock = threading.RLock()

    # ------------------------------------------------------------------
    # Writing
    # ------------------------------------------------------------------
    def push(
        self,
        scope: str,
        context_id: str,
        version: int,
        payload: dict[str, Any],
        delivered_at: Optional[str] = None,
    ) -> tuple[bool, Optional[int]]:
        """Store a context.

        Returns ``(True, None)`` when stored and ``(False, current_version)``
        when the incoming version is stale.  The caller turns the latter into
        HTTP 409, matching the testing brief and API examples.
        """

        if scope not in VALID_SCOPES:
            raise InvalidContext(f"invalid scope: {scope!r}")
        if not isinstance(context_id, str) or not context_id.strip():
            raise InvalidContext("context_id must be a non-empty string")
        if not isinstance(version, int) or isinstance(version, bool) or version < 1:
            raise InvalidContext("version must be a positive integer")
        if not isinstance(payload, dict):
            raise InvalidContext("payload must be a JSON object")

        key = (scope, context_id.strip())
        with self._lock:
            current = self._items.get(key)
            if current is not None and current.version >= version:
                return False, current.version
            self._items[key] = StoredContext(
                scope=scope,
                context_id=key[1],
                version=version,
                payload=payload,
                delivered_at=delivered_at,
            )
            return True, None

    # ------------------------------------------------------------------
    # Reading
    # ------------------------------------------------------------------
    def get(self, scope: str, context_id: str) -> Optional[dict[str, Any]]:
        if not context_id:
            return None
        with self._lock:
            item = self._items.get((scope, str(context_id).strip()))
            return item.payload if item else None

    def get_stored(self, scope: str, context_id: str) -> Optional[StoredContext]:
        with self._lock:
            return self._items.get((scope, str(context_id).strip()))

    def _find_by_field(self, scope: str, field_name: str, value: Any) -> Optional[dict[str, Any]]:
        """Look up by the ID inside the payload.

        The judge is allowed to use a transport ``context_id`` that differs from
        the payload's own ID (the plan explicitly calls this out), so a linear
        scan is the safe fallback.
        """

        if value in (None, ""):
            return None
        with self._lock:
            direct = self.get(scope, str(value))
            if direct is not None:
                return direct
            for (item_scope, _), item in self._items.items():
                if item_scope != scope:
                    continue
                if item.payload.get(field_name) == value:
                    return item.payload
        return None

    def find_merchant(self, merchant_id: str) -> Optional[dict[str, Any]]:
        return self._find_by_field("merchant", "merchant_id", merchant_id)

    def find_category(self, slug: str) -> Optional[dict[str, Any]]:
        return self._find_by_field("category", "slug", slug)

    def find_customer(self, customer_id: str) -> Optional[dict[str, Any]]:
        return self._find_by_field("customer", "customer_id", customer_id)

    def find_trigger(self, trigger_id: str) -> Optional[dict[str, Any]]:
        return self._find_by_field("trigger", "id", trigger_id)

    def counts(self) -> dict[str, int]:
        result = {scope: 0 for scope in VALID_SCOPES}
        with self._lock:
            for scope, _ in self._items:
                result[scope] = result.get(scope, 0) + 1
        return result

    def count(self, scope: str) -> int:
        return self.counts().get(scope, 0)

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
    def clear(self) -> None:
        with self._lock:
            self._items.clear()

    def all_payloads(self, scope: str) -> list[dict[str, Any]]:
        with self._lock:
            return [item.payload for (s, _), item in self._items.items() if s == scope]


# Shared process-wide store used by the FastAPI app.
store = ContextStore()
