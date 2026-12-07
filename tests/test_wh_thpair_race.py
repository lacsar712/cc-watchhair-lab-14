# -*- coding: utf-8 -*-
"""争用红测：同机芯双会话抢升档，只许一路。

两路并发抢同一机芯（bal_no）的升档：一路进，一路拒；
拒因可查，账实仍平，采样对不得重复落账。
"""
from __future__ import annotations

import threading

import pytest

BAL = "BAL-RACE-01"


@pytest.fixture()
def seat(tmp_path, monkeypatch):
    monkeypatch.setenv("WATCHHAIR_DATA", str(tmp_path))
    import db
    monkeypatch.setattr(db, "DATA", tmp_path)
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "watchhair.sqlite3")
    from seed import seed_data
    seed_data()
    from services import positions_svc
    item = positions_svc.create_item(
        {"pos_no": "POS-RACE-01", "bal_no": BAL, "pos_delta": 3.1, "status": "未稳"},
        "tester",
    )
    return positions_svc, item


def _run_pair(fn_a, fn_b):
    """双会话齐发：栅栏对齐起跑，各自独立连接。"""
    barrier = threading.Barrier(2)
    results: list[tuple[str, object]] = []
    lock = threading.Lock()

    def wrap(name, fn):
        def go():
            barrier.wait(timeout=10)
            try:
                out = fn()
                tag = "ok"
            except Exception as exc:  # noqa: BLE001 - 红测要接住一切拒因
                out = exc
                tag = "err"
            with lock:
                results.append((tag, out))
        t = threading.Thread(target=go, name=name, daemon=True)
        t.start()
        return t

    ta = wrap("session-A", fn_a)
    tb = wrap("session-B", fn_b)
    ta.join(timeout=30)
    tb.join(timeout=30)
    assert len(results) == 2, "两路会话都须落槌"
    return results


def test_dual_session_intent_race_single_path(seat):
    """同机芯双会话抢升档意图：只一路在途。"""
    positions_svc, item = seat
    results = _run_pair(
        lambda: positions_svc.upgrade_intent(item["id"], "正式", {"temp_c": 23.0, "rh_pct": 40.0}, "sessA"),
        lambda: positions_svc.upgrade_intent(item["id"], "正式", {"temp_c": 23.1, "rh_pct": 40.1}, "sessB"),
    )
    oks = [r for tag, r in results if tag == "ok"]
    errs = [r for tag, r in results if tag == "err"]
    assert len(oks) == 1, f"同机芯双升档只许一路，实际 {len(oks)} 路: {results}"
    assert len(errs) == 1 and isinstance(errs[0], ValueError), "败者须拿到明确拒因"
    pending = [i for i in positions_svc.list_intents() if i["bal_no"] == BAL and i["state"] == "待升正"]
    assert len(pending) == 1, "在途凭证只许一张"


def test_dual_session_atomic_upgrade_race_single_path(seat):
    """同机芯双会话抢原子升档：只一路进正式，采样对只落一笔。"""
    positions_svc, item = seat
    results = _run_pair(
        lambda: positions_svc.upgrade(item["id"], "正式", {"temp_c": 23.0, "rh_pct": 40.0}, "sessA"),
        lambda: positions_svc.upgrade(item["id"], "正式", {"temp_c": 23.1, "rh_pct": 40.1}, "sessB"),
    )
    oks = [r for tag, r in results if tag == "ok"]
    errs = [r for tag, r in results if tag == "err"]
    assert len(oks) == 1, f"同机芯双升档只许一路，实际 {len(oks)} 路: {results}"
    assert len(errs) == 1 and isinstance(errs[0], ValueError), "败者须拿到明确拒因"
    assert positions_svc.get_item(item["id"])["status"] == "正式"
    samples = positions_svc.list_th_samples(BAL)
    assert len(samples) == 1, "争用后采样对只许落一笔"
    rec = positions_svc.reconcile_thpairs()
    assert rec["ok"], f"争用后账实仍须平: {rec}"


def test_intent_then_atomic_upgrade_no_double_sample(seat):
    """一证一原子混抢同一记录：正式只进一回，采样对不重复。"""
    positions_svc, item = seat
    voucher = positions_svc.upgrade_intent(item["id"], "正式", {"temp_c": 22.5, "rh_pct": 39.0}, "sessA")
    results = _run_pair(
        lambda: positions_svc.promote_intent(voucher["id"], "sessA"),
        lambda: positions_svc.upgrade(item["id"], "正式", {"temp_c": 22.6, "rh_pct": 39.1}, "sessB"),
    )
    oks = [r for tag, r in results if tag == "ok"]
    assert len(oks) == 1, f"升正与原子升档混抢只许一路: {results}"
    assert positions_svc.get_item(item["id"])["status"] == "正式"
    assert len(positions_svc.list_th_samples(BAL)) == 1
