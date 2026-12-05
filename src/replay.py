from __future__ import annotations


class ReplayGuard:
    """
    Защита от replay на уровне приложения.
    - повтор в текущей сессии: тот же message_id → False
    - повтор из завершённой сессии: session_id в _completed → False
    - переиспользование session_id → ValueError
    """

    def __init__(self) -> None:
        self._seen: dict[bytes, set[bytes]] = {}
        self._completed: set[bytes] = set()

    def start_session(self, session_id: bytes) -> None:
        if session_id in self._completed:
            raise ValueError("session_id was already completed")
        if session_id in self._seen:
            raise ValueError("session_id is already active")
        self._seen[session_id] = set()

    def check_message(self, session_id: bytes, message_id: bytes) -> bool:
        if session_id in self._completed:
            return False
        seen = self._seen.get(session_id)
        if seen is None:
            return False
        if message_id in seen:
            return False
        seen.add(message_id)
        return True

    def complete_session(self, session_id: bytes) -> None:
        self._seen.pop(session_id, None)
        self._completed.add(session_id)

    def is_completed(self, session_id: bytes) -> bool:
        return session_id in self._completed