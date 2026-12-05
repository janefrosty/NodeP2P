import pytest

from src.replay import ReplayGuard


def test_replay_in_current_session_rejected():
    guard = ReplayGuard()
    sid = b"\x00" * 16
    guard.start_session(sid)

    mid = b"\x01" * 16
    assert guard.check_message(sid, mid) is True
    # повтор того же (session_id, message_id) в текущей сессии
    assert guard.check_message(sid, mid) is False


def test_replay_from_completed_session_rejected():
    guard = ReplayGuard()
    sid = b"\x00" * 16
    guard.start_session(sid)
    mid = b"\x01" * 16
    assert guard.check_message(sid, mid) is True

    guard.complete_session(sid)
    assert guard.is_completed(sid)
    # повтор кадра из завершённой сессии
    assert guard.check_message(sid, mid) is False


def test_session_id_reuse_rejected():
    guard = ReplayGuard()
    sid = b"\x00" * 16
    guard.start_session(sid)
    guard.complete_session(sid)
    with pytest.raises(ValueError):
        guard.start_session(sid)


def test_active_session_id_reuse_rejected():
    guard = ReplayGuard()
    sid = b"\x00" * 16
    guard.start_session(sid)
    with pytest.raises(ValueError):
        guard.start_session(sid)


def test_new_session_id_works():
    guard = ReplayGuard()
    sid1 = b"\x00" * 16
    sid2 = b"\x01" * 16
    guard.start_session(sid1)
    guard.complete_session(sid1)
    guard.start_session(sid2)
    assert guard.check_message(sid2, b"\x02" * 16) is True