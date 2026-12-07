# -*- coding: utf-8 -*-
"""甲案红测：升档写口原子性。

升档写口要同时写新档位并落温湿采样对；采样对空则升档不进正式（整笔回滚）。
失败测甲：档位已升而采样对空 —— 本文件钉死该假绿（位差链路）。
"""
from __future__ import annotations

import pytest

BAL = "BAL-ALPHA-01"


@pytest.fixture()
def seat(tmp_path, monkeypatch):
    """夹具：升档无采样对先复现的现场（一宗未稳位差记录）。"""
    monkeypatch.setenv("WATCHHAIR_DATA", str(tmp_path))
    import db
    monkeypatch.setattr(db, "DATA", tmp_path)
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "watchhair.sqlite3")
    from seed import seed_data
    seed_data()
    from services import positions_svc
    item = positions_svc.create_item(
        {"pos_no": "POS-ALPHA-01", "bal_no": BAL, "pos_delta": 2.5, "status": "未稳"},
        "tester",
    )
    return positions_svc, item


def _th_count() -> int:
    from db import connect
    with connect() as conn:
        return conn.execute("SELECT COUNT(*) AS c FROM th_sample").fetchone()["c"]


def _audit_actions() -> list[str]:
    from db import connect
    with connect() as conn:
        rows = conn.execute("SELECT action FROM audit_log").fetchall()
    return [r["action"] for r in rows]


def test_upgrade_without_thpair_rolls_back(seat):
    """失败测甲：缺采样对整笔回滚 —— 不得出现档位已升而采样对空。"""
    positions_svc, item = seat
    with pytest.raises(ValueError):
        positions_svc.upgrade(item["id"], "正式", None, "tester")
    after = positions_svc.get_item(item["id"])
    assert after["status"] == "未稳", "缺采样对时档位不得拨动"
    assert _th_count() == 0, "缺采样对时不得落任何采样行"
    assert "upgrade" not in _audit_actions(), "回滚笔不得写升档审计"


def test_upgrade_with_partial_thpair_rolls_back(seat):
    """采样对缺一半（只有温度无湿度）同样整笔回滚。"""
    positions_svc, item = seat
    with pytest.raises(ValueError):
        positions_svc.upgrade(item["id"], "正式", {"temp_c": 23.5}, "tester")
    after = positions_svc.get_item(item["id"])
    assert after["status"] == "未稳"
    assert _th_count() == 0


def test_upgrade_with_blank_pair_rolls_back(seat):
    """空串采样对视同缺采样对。"""
    positions_svc, item = seat
    with pytest.raises(ValueError):
        positions_svc.upgrade(item["id"], "正式", {"temp_c": "", "rh_pct": ""}, "tester")
    assert positions_svc.get_item(item["id"])["status"] == "未稳"
    assert _th_count() == 0


def test_upgrade_with_thpair_commits_both(seat):
    """采样对齐全：新档位与采样对同笔落账，旧档沉只读归档层，账实平。"""
    positions_svc, item = seat
    out = positions_svc.upgrade(item["id"], "正式", {"temp_c": 23.5, "rh_pct": 41.0}, "tester")
    assert out["status"] == "正式"
    samples = positions_svc.list_th_samples(BAL)
    assert len(samples) == 1, "采样对须随升档同笔落账"
    assert samples[0]["temp_c"] == 23.5 and samples[0]["rh_pct"] == 41.0
    arch = positions_svc.list_archive()
    assert any(a["pos_id"] == item["id"] and a["old_status"] == "未稳" for a in arch), "旧档须沉只读归档层"
    rec = positions_svc.reconcile_thpairs()
    assert rec["ok"], f"采样对联查账实须平: {rec}"


def test_upgrade_list_summary_in_step(seat):
    """位差列表、采样进度同拍：升档后汇总与列表一致反映。"""
    positions_svc, item = seat
    positions_svc.upgrade(item["id"], "正式", {"temp_c": 23.5, "rh_pct": 41.0}, "tester")
    rows = {r["id"]: r for r in positions_svc.list_items()}
    assert rows[item["id"]]["status"] == "正式"
    s = positions_svc.summarize()
    assert s["by_status"].get("正式", 0) >= 1
