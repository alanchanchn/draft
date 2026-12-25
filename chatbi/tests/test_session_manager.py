import time
from apps.conversation.session_manager import SessionManager, Turn

def test_create_reserve_update_and_history():
    sm=SessionManager()
    conv=sm.create_session()
    turn=sm.reserve_turn(conv.session_id,"统计项目数")
    assert turn.turn_id==1
    sm.update_turn(conv.session_id,1,sql="SELECT 1",status="completed")
    assert sm.get(conv.session_id).last_turn.sql=="SELECT 1"

def test_turn_id_monotonic_after_trim():
    sm=SessionManager(max_turns=2)
    sid=sm.create_session().session_id
    for q in ["a","b","c"]: sm.reserve_turn(sid,q)
    assert [t.turn_id for t in sm.get(sid).turns]==[2,3]
    assert sm.reserve_turn(sid,"d").turn_id==4

def test_unknown_session_is_not_resurrected():
    sm=SessionManager()
    try: sm.get_or_create("expired-or-invalid")
    except KeyError: pass
    else: assert False

def test_ttl_expiration():
    sm=SessionManager(ttl_seconds=1)
    sid=sm.create_session().session_id
    sm._sessions[sid].updated_at=time.time()-2
    assert sm.get(sid) is None


def test_sync_and_async_session_lock_are_shared():
    import asyncio
    import threading

    sm = SessionManager()
    sid = sm.create_session().session_id

    async def scenario():
        entered = threading.Event()

        async with sm.async_session_lock(sid):
            worker = threading.Thread(
                target=lambda: _acquire_sync_lock(sm, sid, entered),
                daemon=True,
            )
            worker.start()
            await asyncio.sleep(0.05)
            assert not entered.is_set()

        await asyncio.to_thread(worker.join, 1)
        assert entered.is_set()

    asyncio.run(scenario())


def _acquire_sync_lock(manager, session_id, entered):
    with manager.session_lock(session_id):
        entered.set()


def test_ttl_does_not_remove_session_while_session_lock_is_held():
    sm = SessionManager(ttl_seconds=1)
    sid = sm.create_session().session_id
    with sm.session_lock(sid):
        sm._sessions[sid].updated_at = time.time() - 2
        # 触发过期清理时不应删除正在处理的会话。
        with sm._lock:
            sm._gc_locked()
        assert sid in sm._sessions
        assert sid in sm._locks
    # 锁释放后，过期会话才允许被清理。
    assert sm.get(sid) is None


def test_ttl_does_not_remove_session_while_request_waits_for_session_lock():
    import threading

    sm = SessionManager(ttl_seconds=1)
    sid = sm.create_session().session_id
    acquired = threading.Event()

    with sm.session_lock(sid):
        def waiter():
            # 在 session_lock 内部登记后再阻塞于底层锁。
            with sm.session_lock(sid):
                acquired.set()

        worker = threading.Thread(target=waiter, daemon=True)
        worker.start()
        # 等待者登记完成；此时它尚未取得会话锁。
        for _ in range(200):
            with sm._lock:
                users = sm._lock_users.get(sid, 0)
            if users == 2:
                break
            time.sleep(0.005)
        assert users == 2

        sm._sessions[sid].updated_at = time.time() - 2
        with sm._lock:
            sm._gc_locked()
        assert sid in sm._sessions

    worker.join(timeout=1)
    assert acquired.is_set()
    assert sid in sm._sessions




def test_update_turn_enforces_result_data_limit_at_storage_layer():
    manager = SessionManager()
    conv = manager.create_session()
    turn = manager.reserve_turn(conv.session_id, "查询")
    manager.update_turn(
        conv.session_id,
        turn.turn_id,
        result_columns=["name", "count"],
        result_data=[{"name": f"n{i}", "count": i} for i in range(125)],
    )
    stored = manager.get(conv.session_id).last_turn
    assert len(stored.result_data) == 100
    assert stored.result_data[0] == ["n0", 0]
    assert stored.result_data[-1] == ["n99", 99]



def test_sync_session_lock_times_out():
    import pytest

    sm = SessionManager(lock_timeout_seconds=0.03)
    sid = sm.create_session().session_id
    with sm.session_lock(sid):
        with pytest.raises(TimeoutError, match="等待会话锁超时"):
            with sm.session_lock(sid):
                pass


def test_async_session_lock_times_out():
    import asyncio
    import pytest

    sm = SessionManager(lock_timeout_seconds=0.03)
    sid = sm.create_session().session_id

    async def wait_for_lock():
        async with sm.async_session_lock(sid):
            pass

    with sm.session_lock(sid):
        with pytest.raises(TimeoutError, match="等待会话锁超时"):
            asyncio.run(wait_for_lock())


def test_session_lock_does_not_resurrect_expired_session():
    import pytest

    manager = SessionManager(ttl_seconds=1)
    session_id = manager.create_session().session_id
    manager._sessions[session_id].updated_at = time.time() - 2

    with pytest.raises(KeyError, match="会话不存在或已过期"):
        with manager.session_lock(session_id):
            pass

    assert session_id not in manager._sessions


def test_async_session_lock_does_not_resurrect_expired_session():
    import asyncio
    import pytest

    manager = SessionManager(ttl_seconds=1)
    session_id = manager.create_session().session_id
    manager._sessions[session_id].updated_at = time.time() - 2

    async def scenario():
        with pytest.raises(KeyError, match="会话不存在或已过期"):
            async with manager.async_session_lock(session_id):
                pass

    asyncio.run(scenario())
    assert session_id not in manager._sessions


def test_update_turn_rejects_unknown_status():
    import pytest

    manager = SessionManager()
    conv = manager.create_session()
    turn = manager.reserve_turn(conv.session_id, "查询")

    with pytest.raises(ValueError, match="Turn.status"):
        manager.update_turn(conv.session_id, turn.turn_id, status="finished")

    assert manager.get(conv.session_id).last_turn.status == "pending"