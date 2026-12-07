# -*- coding: utf-8 -*-
"""乙案红测：升档意图 → 审计账册 + 独立凭证 → 升正。

升档意图写入审计账册并物化独立凭证，正式 positions 与采样零改；
升正后温补改读采样集合，旧档沉入只读归档层。禁止只拨档位。
失败测乙：temps 把无采样升档刷成可温补 —— 本文件钉死该假绿（温补链路）。
"""
from __future__ import annotations

import pytest

BAL = "BAL-BETA-01"


@pytest.fixture()
def seat(tmp_path, monkeypatch):
    monkeypatch.setenv("WATCHHAIR_DATA", str(tmp_path))
    import db
    monkeypatch.setattr(db, "DATA", tmp_path)
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "watchhair.sqlite3")
    from seed import seed_data
    seed_data()
    from services import positions_svc, temps_svc
    item = positions_svc.create_item(
        {"pos_no": "POS-BETA-01", "bal_no": BAL, "pos_delta": 1.8, "status": "未稳"},
        "tester",
    )
    return positions_svc, temps_svc, item


def _th_rows(bal_no: str) -> list[dict]:
    from db import connect
    with connect() as conn:
        rows = conn.execute("SELECT * FROM th_sample WHERE bal_no=?", (bal_no,)).fetchall()
    return [dict(r) for r in rows]


def _audit_for(action: str) -> list[dict]:
    from db import connect
    with connect() as conn:
        rows = conn.execute("SELECT * FROM audit_log WHERE action=?", (action,)).fetchall()
    return [dict(r) for r in rows]


def test_intent_writes_audit_and_voucher_only(seat):
    """意图只落审计账册与独立凭证：正式 positions 与采样零改。"""
    positions_svc, _, item = seat
    voucher = positions_svc.upgrade_intent(item["id"], "正式", None, "tester")
    assert voucher["voucher_no"], "升档意图须物化独立凭证号"
    assert voucher["state"] == "待升正"
    assert _audit_for("upgrade_intent"), "升档意图须写入审计账册"
    after = positions_svc.get_item(item["id"])
    assert after["status"] == "未稳", "意图阶段正式 positions 零改"
    assert _th_rows(BAL) == [], "意图阶段采样零改"


def test_promote_without_thpair_refused(seat):
    """采样对空则升档不进正式：升正被拒，档位不动，意图仍在途。"""
    positions_svc, temps_svc, item = seat
    voucher = positions_svc.upgrade_intent(item["id"], "正式", None, "tester")
    with pytest.raises(ValueError):
        positions_svc.promote_intent(voucher["id"], "tester")
    assert positions_svc.get_item(item["id"])["status"] == "未稳"
    assert positions_svc.get_intent(voucher["id"])["state"] == "待升正"
    assert _th_rows(BAL) == []
    ready = temps_svc.comp_readiness(BAL)
    assert not ready["ok"], "失败测乙：无采样升档不得被刷成可温补"


def test_temps_never_compensable_without_sample(seat):
    """失败测乙：温补读采样集合 —— 有意图无采样，温补灯仍红。"""
    positions_svc, temps_svc, item = seat
    assert not temps_svc.comp_readiness(BAL)["ok"], "无采样对时温补待办不得亮灯"
    positions_svc.upgrade_intent(item["id"], "正式", None, "tester")
    assert not temps_svc.comp_readiness(BAL)["ok"], "只有意图没有采样对，温补仍不得亮灯"


def test_promote_with_thpair_materializes(seat):
    """升正：新档位 + 采样对同拍物化，旧档沉归档层，温补改读采样集合。"""
    positions_svc, temps_svc, item = seat
    voucher = positions_svc.upgrade_intent(
        item["id"], "正式", {"temp_c": 24.0, "rh_pct": 38.5}, "tester"
    )
    out = positions_svc.promote_intent(voucher["id"], "tester")
    assert out["state"] == "已升正"
    assert positions_svc.get_item(item["id"])["status"] == "正式"
    samples = _th_rows(BAL)
    assert len(samples) == 1 and samples[0]["temp_c"] == 24.0 and samples[0]["rh_pct"] == 38.5
    arch = positions_svc.list_archive()
    assert any(
        a["pos_id"] == item["id"] and a["old_status"] == "未稳" and a["new_status"] == "正式"
        for a in arch
    ), "旧档须沉只读归档层"
    ready = temps_svc.comp_readiness(BAL)
    assert ready["ok"] and ready["samples"] == 1, "升正后温补须读采样集合亮灯"
    rec = positions_svc.reconcile_thpairs()
    assert rec["ok"], f"采样对联查账实须平: {rec}"


def test_stage_thpair_then_promote(seat):
    """意图先落、采样对后补：补登采样对后升正放行。"""
    positions_svc, temps_svc, item = seat
    voucher = positions_svc.upgrade_intent(item["id"], "正式", None, "tester")
    with pytest.raises(ValueError):
        positions_svc.promote_intent(voucher["id"], "tester")
    positions_svc.stage_thpair(voucher["id"], {"temp_c": 22.0, "rh_pct": 45.0}, "tester")
    out = positions_svc.promote_intent(voucher["id"], "tester")
    assert out["state"] == "已升正"
    assert positions_svc.get_item(item["id"])["status"] == "正式"
    assert temps_svc.comp_readiness(BAL)["ok"]


def test_double_promote_refused(seat):
    """同一凭证不得升正两回。"""
    positions_svc, _, item = seat
    voucher = positions_svc.upgrade_intent(
        item["id"], "正式", {"temp_c": 24.0, "rh_pct": 38.5}, "tester"
    )
    positions_svc.promote_intent(voucher["id"], "tester")
    with pytest.raises(ValueError):
        positions_svc.promote_intent(voucher["id"], "tester")
    assert len(_th_rows(BAL)) == 1, "重复升正不得重复落采样对"
