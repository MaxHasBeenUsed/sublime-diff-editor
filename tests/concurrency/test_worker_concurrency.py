"""Layer 3 real-thread concurrency stress tests for st4.worker.DiffWorkerPool."""

import threading
import time
from typing import Dict, List, Tuple

from plugin.core.diff_engine.cancel import CancelToken
from plugin.core.diff_engine.pipeline import compute_diff
from plugin.core.diff_engine.types import DiffOptions, DiffResult
from plugin.st4.worker import DiffWorkerPool


def _empty_result(left_lines: int = 1, right_lines: int = 1) -> DiffResult:
    return DiffResult(
        hunks=(),
        moved_blocks=(),
        left_line_count=left_lines,
        right_line_count=right_lines,
        left_trailing_newline=True,
        right_trailing_newline=True,
    )


def _wait_for_pool_threads_exit(timeout: float = 1.0) -> List[threading.Thread]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        alive = [t for t in threading.enumerate() if t.name.startswith("sublime-diff-editor")]
        if not alive:
            return []
        time.sleep(0.01)
    return [t for t in threading.enumerate() if t.name.startswith("sublime-diff-editor")]


def test_single_session_rapid_burst_latest_wins_and_cancels_superseded() -> None:
    lock = threading.Lock()
    committed: List[int] = []
    errors: List[Tuple[str, int, BaseException]] = []
    gen1_started = threading.Event()
    release_gen1 = threading.Event()
    final_done = threading.Event()

    def on_error(sid: str, gen: int, exc: BaseException) -> None:
        with lock:
            errors.append((sid, gen, exc))

    pool_with_err = DiffWorkerPool(max_workers=2, on_error=on_error)

    tokens: Dict[int, CancelToken] = {}
    total_gens = 20

    try:

        def job_gen1(token: CancelToken) -> DiffResult:
            gen1_started.set()
            release_gen1.wait(timeout=1.5)
            token.check()
            return _empty_result(1, 1)

        def make_job(gen: int):
            def _job(token: CancelToken) -> DiffResult:
                token.check()
                return _empty_result(gen, gen)

            return _job

        def on_complete(gen: int, res: DiffResult) -> None:
            with lock:
                committed.append(gen)
            if gen == total_gens:
                final_done.set()

        t1 = CancelToken(generation=1)
        tokens[1] = t1
        pool_with_err.submit("sess-a", 1, t1, job_gen1, on_complete)
        assert gen1_started.wait(timeout=1.0), "gen 1 did not start on worker thread"

        for gen in range(2, total_gens + 1):
            tok = CancelToken(generation=gen)
            tokens[gen] = tok
            pool_with_err.submit("sess-a", gen, tok, make_job(gen), on_complete)

        # Gen 1 (active) and pending gens 2..19 must all be cancelled immediately.
        for gen in range(1, total_gens):
            assert tokens[gen].is_cancelled(), f"expected generation {gen} to be cancelled"
        assert not tokens[total_gens].is_cancelled()

        release_gen1.set()
        assert final_done.wait(timeout=1.5), "final generation did not complete"

        with lock:
            assert errors == []
            assert committed == [total_gens]

        # Wait briefly for worker loop to release active slot bookkeeping.
        deadline = time.monotonic() + 0.5
        while time.monotonic() < deadline:
            if pool_with_err.pending_count() == 0 and pool_with_err.active_count() == 0:
                break
            time.sleep(0.005)
        assert pool_with_err.pending_count() == 0
        assert pool_with_err.active_count() == 0
    finally:
        release_gen1.set()
        pool_with_err.shutdown(wait=True)


def test_multi_session_rapid_bursts_with_real_compute_diff() -> None:
    lock = threading.Lock()
    committed: Dict[str, List[int]] = {}
    errors: List[Tuple[str, int, BaseException]] = []
    marshaled_count = 0

    def marshal(cb) -> None:
        nonlocal marshaled_count
        with lock:
            marshaled_count += 1
        cb()

    def on_error(sid: str, gen: int, exc: BaseException) -> None:
        with lock:
            errors.append((sid, gen, exc))

    pool = DiffWorkerPool(max_workers=2, marshal_callback=marshal, on_error=on_error)
    sessions = [f"session-{idx}" for idx in range(6)]
    gens_per_session = 15
    done_events = {sid: threading.Event() for sid in sessions}
    opts = DiffOptions(show_moves=True, max_computation_time_ms=1000)

    try:
        for gen in range(1, gens_per_session + 1):
            for sid in sessions:
                left = "\n".join(f"{sid} line {i}" for i in range(40)) + "\n"
                right = (
                    "\n".join(
                        f"{sid} line {i}" if i % 7 != gen % 7 else f"{sid} edited {gen} {i}"
                        for i in range(40)
                    )
                    + "\n"
                )
                tok = CancelToken(generation=gen)

                def _make_job(l_text: str, r_text: str):
                    def _run(token: CancelToken) -> DiffResult:
                        return compute_diff(l_text, r_text, options=opts, cancel_token=token)

                    return _run

                def _make_complete(session_id: str):
                    def _done(completed_gen: int, res: DiffResult) -> None:
                        assert not res.cancelled
                        with lock:
                            committed.setdefault(session_id, []).append(completed_gen)
                        if completed_gen == gens_per_session:
                            done_events[session_id].set()

                    return _done

                pool.submit(sid, gen, tok, _make_job(left, right), _make_complete(sid))

        for sid in sessions:
            assert done_events[sid].wait(timeout=2.0), f"{sid} never committed final generation"

        with lock:
            assert errors == []
            assert marshaled_count > 0
            for sid in sessions:
                gens = committed.get(sid, [])
                assert gens, f"no committed generations for {sid}"
                assert gens == sorted(gens), f"out-of-order commit for {sid}: {gens}"
                assert len(gens) == len(set(gens)), f"duplicate commit for {sid}: {gens}"
                assert gens[-1] == gens_per_session
    finally:
        pool.shutdown(wait=True)


def test_submit_and_submit_task_marshal_results_and_errors_cleanly() -> None:
    lock = threading.Lock()
    events: List[Tuple[str, object]] = []
    task_ok_done = threading.Event()
    task_err_done = threading.Event()
    diff_err_done = threading.Event()
    diff_recovery_done = threading.Event()

    def marshal(cb) -> None:
        cb()

    def on_diff_error(sid: str, gen: int, exc: BaseException) -> None:
        with lock:
            events.append(("diff_error", (sid, gen, str(exc))))
        diff_err_done.set()

    pool = DiffWorkerPool(max_workers=2, marshal_callback=marshal, on_error=on_diff_error)
    try:
        # 1. Failing diff job marshals error without poisoning the session slot.
        def failing_job(token: CancelToken) -> DiffResult:
            raise RuntimeError("diff boom")

        pool.submit("s-err", 1, CancelToken(generation=1), failing_job, lambda g, r: None)
        assert diff_err_done.wait(timeout=1.0)

        def recovery_job(token: CancelToken) -> DiffResult:
            return _empty_result(3, 3)

        def on_recovery(gen: int, res: DiffResult) -> None:
            with lock:
                events.append(("diff_ok", (gen, res.left_line_count)))
            diff_recovery_done.set()

        pool.submit("s-err", 2, CancelToken(generation=2), recovery_job, on_recovery)
        assert diff_recovery_done.wait(timeout=1.0)

        # 2. Auxiliary submit_task success path.
        def on_task_ok(value: object) -> None:
            with lock:
                events.append(("task_ok", value))
            task_ok_done.set()

        assert pool.submit_task(lambda: 42, on_complete=on_task_ok)
        assert task_ok_done.wait(timeout=1.0)

        # 3. Auxiliary submit_task error path.
        def bad_task() -> None:
            raise ValueError("task boom")

        def on_task_err(exc: BaseException) -> None:
            with lock:
                events.append(("task_err", (type(exc).__name__, str(exc))))
            task_err_done.set()

        assert pool.submit_task(bad_task, on_error=on_task_err)
        assert task_err_done.wait(timeout=1.0)

        with lock:
            assert ("diff_error", ("s-err", 1, "diff boom")) in events
            assert ("diff_ok", (2, 3)) in events
            assert ("task_ok", 42) in events
            assert ("task_err", ("ValueError", "task boom")) in events
    finally:
        pool.shutdown(wait=True)


def test_cancel_session_and_cancel_all_suppress_delivery() -> None:
    pool = DiffWorkerPool(max_workers=2)
    lock = threading.Lock()
    committed: List[Tuple[str, int]] = []
    started = threading.Event()
    gate = threading.Event()

    try:

        def blocking_job(token: CancelToken) -> DiffResult:
            started.set()
            gate.wait(timeout=1.0)
            token.check()
            return _empty_result()

        t1 = CancelToken(generation=1)
        t2 = CancelToken(generation=2)
        t3 = CancelToken(generation=1)
        pool.submit("s1", 1, t1, blocking_job, lambda g, r: committed.append(("s1", g)))
        assert started.wait(timeout=1.0)
        pool.submit(
            "s1",
            2,
            t2,
            lambda tok: _empty_result(),
            lambda g, r: committed.append(("s1", g)),
        )
        pool.cancel_session("s1")
        assert t1.is_cancelled()
        assert t2.is_cancelled()

        pool.submit("s2", 1, t3, blocking_job, lambda g, r: committed.append(("s2", g)))
        pool.cancel_all()
        assert t3.is_cancelled()

        gate.set()
        time.sleep(0.05)
        with lock:
            assert committed == []
    finally:
        gate.set()
        pool.shutdown(wait=True)


def test_shutdown_without_wait_cancels_jobs_and_leaves_no_hanging_threads() -> None:
    pool = DiffWorkerPool(max_workers=2)
    started = threading.Event()
    token_seen_cancelled = threading.Event()
    late_committed: List[int] = []

    def cooperative_job(token: CancelToken) -> DiffResult:
        started.set()
        # Wait cooperatively on the token event so shutdown unblocks immediately.
        if token.event.wait(timeout=2.0):
            token_seen_cancelled.set()
        token.check()
        return _empty_result()

    active_tok = CancelToken(generation=1)
    pending_tok = CancelToken(generation=2)
    pool.submit("s-shut", 1, active_tok, cooperative_job, lambda g, r: late_committed.append(g))
    assert started.wait(timeout=1.0)
    pool.submit(
        "s-shut",
        2,
        pending_tok,
        lambda t: _empty_result(),
        lambda g, r: late_committed.append(g),
    )

    t0 = time.monotonic()
    pool.shutdown(wait=False)
    elapsed = time.monotonic() - t0

    assert elapsed < 0.5
    assert pool.is_shutdown
    assert active_tok.is_cancelled()
    assert pending_tok.is_cancelled()
    assert token_seen_cancelled.wait(timeout=1.0)

    post_tok = CancelToken(generation=3)
    pool.submit(
        "s-shut",
        3,
        post_tok,
        lambda t: _empty_result(),
        lambda g, r: late_committed.append(g),
    )
    assert post_tok.is_cancelled()
    assert pool.submit_task(lambda: 1) is False

    leftover = _wait_for_pool_threads_exit(timeout=1.0)
    assert leftover == [], f"hanging pool threads after shutdown: {[t.name for t in leftover]}"
    assert late_committed == []
