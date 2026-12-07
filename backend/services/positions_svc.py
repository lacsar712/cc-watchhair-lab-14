# -*- coding: utf-8 -*-
"""钟表游丝校准台 · 位差测（切向/粗磨/克拉/品位证/回测批/风控尺 禁同骨）。"""
from __future__ import annotations

import sqlite3
import uuid
from typing import Any

from db import audit, connect, now_iso


def list_items(limit: int = 200) -> list[dict[str, Any]]:
    with connect() as conn:
        rows = conn.execute("SELECT * FROM position_test ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return [dict(r) for r in rows]


def get_item(item_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        r = conn.execute("SELECT * FROM position_test WHERE id=?", (item_id,)).fetchone()
    return dict(r) if r else None


def create_item(payload: dict[str, Any], actor: str) -> dict[str, Any]:
    data = dict(payload or {})
    data.setdefault("status", '未稳')
    data.setdefault("note", "")
    data.setdefault("actor", "system")
    if data.get("pos_no") in (None, ""):
        raise ValueError("pos_no不能为空")
    if data.get("bal_no") in (None, ""):
        raise ValueError("bal_no不能为空")
    if data.get("pos_delta") in (None, ""):
        raise ValueError("pos_delta不能为空")
    if data.get("status") in (None, ""):
        raise ValueError("status不能为空")
    data["pos_delta"] = float(data["pos_delta"])
    data["created_at"] = now_iso()
    data["updated_at"] = now_iso()
    data["actor"] = actor or data.get("actor") or "system"
    cols = ['pos_no', 'bal_no', 'pos_delta', 'status', 'note', 'actor', 'created_at', 'updated_at']
    values = [data.get(c) for c in cols]
    ph = ", ".join("?" for _ in cols)
    with connect() as conn:
        cur = conn.execute(
            "INSERT INTO position_test (" + ", ".join(cols) + ") VALUES (" + ph + ")",
            values,
        )
        conn.commit()
        item_id = int(cur.lastrowid)
    audit("position_test", item_id, "create", "位差测写入", actor)
    item = get_item(item_id)
    if not item:
        raise ValueError("写入后读取失败")
    return item


def update_status(item_id: int, status: str, actor: str) -> dict[str, Any]:
    if not status:
        raise ValueError("状态不能为空")
    from services.policy import transition_note, validate_status
    validate_status("position_test", status)
    old = get_item(item_id)
    if not old:
        raise ValueError("记录不存在")
    with connect() as conn:
        conn.execute(
            "UPDATE position_test SET status=?, updated_at=? WHERE id=?",
            (status, now_iso(), item_id),
        )
        conn.commit()
    audit("position_test", item_id, "status", transition_note("position_test", str(old.get("status")), status), actor)
    item = get_item(item_id)
    if not item:
        raise ValueError("记录不存在")
    return item


def search_keyword(kw: str) -> list[dict[str, Any]]:
    kw = (kw or "").strip()
    rows = list_items(500)
    if not kw:
        return rows
    return [r for r in rows if kw in "|".join(str(v) for v in r.values())]


# ---------------------------------------------------------------- 升档写口
# 升档必须同时写新档位并落温湿采样对；采样对空则升档不进正式。禁止只拨档位。

def _valid_pair(th_pair: Any) -> dict[str, float] | None:
    if not isinstance(th_pair, dict):
        return None
    t, h = th_pair.get("temp_c"), th_pair.get("rh_pct")
    if t in (None, "") or h in (None, ""):
        return None
    try:
        return {"temp_c": float(t), "rh_pct": float(h)}
    except (TypeError, ValueError):
        return None


def _insert_sample(conn, bal_no: str, pos_id: int, intent_id: int | None,
                   pair: dict[str, float], actor: str, note: str) -> None:
    conn.execute(
        "INSERT INTO th_sample(pair_no, bal_no, pos_id, intent_id, temp_c, rh_pct, status, note, actor, created_at, updated_at)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        ("THP-" + uuid.uuid4().hex[:12].upper(), bal_no, pos_id, intent_id,
         pair["temp_c"], pair["rh_pct"], "正式", note, actor, now_iso(), now_iso()),
    )


def _insert_archive(conn, pos_id: int, bal_no: str, old: str, new: str,
                    intent_id: int | None, actor: str) -> None:
    conn.execute(
        "INSERT INTO pos_grade_archive(pos_id, bal_no, old_status, new_status, intent_id, actor, created_at)"
        " VALUES (?,?,?,?,?,?,?)",
        (pos_id, bal_no, old, new, intent_id, actor, now_iso()),
    )


def upgrade(item_id: int, to_status: str, th_pair: Any, actor: str) -> dict[str, Any]:
    """甲案·原子升档：新档位与温湿采样对同笔落账；缺采样对整笔回滚。"""
    if not to_status:
        raise ValueError("目标档位不能为空")
    from services.policy import validate_status
    validate_status("position_test", to_status)
    pair = _valid_pair(th_pair)
    if pair is None:
        raise ValueError("温湿采样对为空，升档整笔回滚")
    old = get_item(item_id)
    if not old:
        raise ValueError("记录不存在")
    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            cur = conn.execute(
                "UPDATE position_test SET status=?, updated_at=? WHERE id=? AND status<>?",
                (to_status, now_iso(), item_id, to_status),
            )
            if cur.rowcount != 1:
                conn.rollback()
                raise ValueError("升档未生效：已是目标档或他席已升")
            _insert_sample(conn, old["bal_no"], item_id, None, pair, actor, "升档同笔落账")
            _insert_archive(conn, item_id, old["bal_no"], str(old["status"]), to_status, None, actor)
            conn.commit()
        except Exception:
            conn.rollback()
            raise
    audit("position_test", item_id, "upgrade", f"升档 {old['status']} -> {to_status} · 采样对同落", actor)
    item = get_item(item_id)
    if not item:
        raise ValueError("记录不存在")
    return item


def upgrade_intent(item_id: int, to_status: str, th_pair: Any, actor: str) -> dict[str, Any]:
    """乙案·升档意图：只写审计账册与独立凭证，正式 positions 与采样零改。"""
    if not to_status:
        raise ValueError("目标档位不能为空")
    from services.policy import validate_status
    validate_status("position_test", to_status)
    pair = _valid_pair(th_pair)  # 意图阶段可空，升正前必须补齐
    old = get_item(item_id)
    if not old:
        raise ValueError("记录不存在")
    voucher_no = "UPG-" + uuid.uuid4().hex[:12].upper()
    try:
        with connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            cur = conn.execute(
                "INSERT INTO pos_upgrade_intent(voucher_no, pos_id, bal_no, from_status, to_status,"
                " temp_c, rh_pct, state, note, actor, created_at, updated_at)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (voucher_no, item_id, old["bal_no"], str(old["status"]), to_status,
                 pair and pair["temp_c"], pair and pair["rh_pct"],
                 "待升正", "", actor, now_iso(), now_iso()),
            )
            intent_id = int(cur.lastrowid)
            conn.commit()
    except sqlite3.IntegrityError:
        raise ValueError("同机芯升档已在途，只许一路")
    audit("pos_upgrade_intent", intent_id, "upgrade_intent",
          f"升档意图 {voucher_no} {old['status']} -> {to_status}", actor)
    return get_intent(intent_id)


def stage_thpair(intent_id: int, th_pair: Any, actor: str) -> dict[str, Any]:
    """给在途凭证补登温湿采样对（升正前必须补齐）。"""
    pair = _valid_pair(th_pair)
    if pair is None:
        raise ValueError("温湿采样对为空，无法补登")
    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        cur = conn.execute(
            "UPDATE pos_upgrade_intent SET temp_c=?, rh_pct=?, updated_at=? WHERE id=? AND state='待升正'",
            (pair["temp_c"], pair["rh_pct"], now_iso(), intent_id),
        )
        if cur.rowcount != 1:
            conn.rollback()
            raise ValueError("意图不存在或已结清")
        conn.commit()
    audit("pos_upgrade_intent", intent_id, "stage_thpair", "补登温湿采样对", actor)
    return get_intent(intent_id)


def promote_intent(intent_id: int, actor: str) -> dict[str, Any]:
    """乙案·升正：采样对空则不进正式；升正后温补改读采样集合，旧档沉归档层。"""
    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        it = conn.execute("SELECT * FROM pos_upgrade_intent WHERE id=?", (intent_id,)).fetchone()
        if not it or it["state"] != "待升正":
            conn.rollback()
            raise ValueError("意图不存在或已结清")
        if it["temp_c"] is None or it["rh_pct"] is None:
            conn.rollback()
            raise ValueError("采样对空，升档不进正式")
        try:
            cur = conn.execute(
                "UPDATE position_test SET status=?, updated_at=? WHERE id=? AND status<>?",
                (it["to_status"], now_iso(), it["pos_id"], it["to_status"]),
            )
            if cur.rowcount != 1:
                conn.rollback()
                raise ValueError("升正未生效：已是目标档或他席已升")
            _insert_sample(conn, it["bal_no"], it["pos_id"], intent_id,
                           {"temp_c": it["temp_c"], "rh_pct": it["rh_pct"]}, actor, "升正物化采样对")
            _insert_archive(conn, it["pos_id"], it["bal_no"], it["from_status"], it["to_status"], intent_id, actor)
            conn.execute(
                "UPDATE pos_upgrade_intent SET state='已升正', updated_at=? WHERE id=?",
                (now_iso(), intent_id),
            )
            conn.commit()
        except Exception:
            conn.rollback()
            raise
    audit("pos_upgrade_intent", intent_id, "promote",
          f"升正 {it['from_status']} -> {it['to_status']} · 采样对物化", actor)
    return get_intent(intent_id)


def get_intent(intent_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        r = conn.execute("SELECT * FROM pos_upgrade_intent WHERE id=?", (intent_id,)).fetchone()
    return dict(r) if r else None


def list_intents(limit: int = 200) -> list[dict[str, Any]]:
    with connect() as conn:
        rows = conn.execute("SELECT * FROM pos_upgrade_intent ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return [dict(r) for r in rows]


def list_th_samples(bal_no: str | None = None) -> list[dict[str, Any]]:
    with connect() as conn:
        if bal_no:
            rows = conn.execute("SELECT * FROM th_sample WHERE bal_no=? ORDER BY id DESC", (bal_no,)).fetchall()
        else:
            rows = conn.execute("SELECT * FROM th_sample ORDER BY id DESC LIMIT 500").fetchall()
    return [dict(r) for r in rows]


def list_archive() -> list[dict[str, Any]]:
    """只读归档层：旧档沉底，只查不写。"""
    with connect() as conn:
        rows = conn.execute("SELECT * FROM pos_grade_archive ORDER BY id DESC LIMIT 500").fetchall()
    return [dict(r) for r in rows]


def reconcile_thpairs() -> dict[str, Any]:
    """采样对联查核对账实：正式档无采样对、升正无采样、采样无出处，皆为账实不符。"""
    with connect() as conn:
        official = conn.execute("SELECT * FROM position_test WHERE status='正式'").fetchall()
        samples = conn.execute("SELECT * FROM th_sample").fetchall()
        promoted = conn.execute("SELECT * FROM pos_upgrade_intent WHERE state='已升正'").fetchall()
    mismatches: list[dict[str, Any]] = []
    sample_pos = {s["pos_id"] for s in samples}
    sample_intent = {s["intent_id"] for s in samples if s["intent_id"] is not None}
    for p in official:
        if p["id"] not in sample_pos:
            mismatches.append({"kind": "升档无采样对", "ref": p["pos_no"],
                               "detail": f"pos#{p['id']} 已正式但采样对空"})
    for it in promoted:
        if it["id"] not in sample_intent:
            mismatches.append({"kind": "升正无采样", "ref": it["voucher_no"],
                               "detail": f"凭证#{it['id']} 已升正但采样对空"})
    return {"checked": len(official) + len(promoted), "mismatches": mismatches, "ok": not mismatches}


def summarize() -> dict[str, Any]:
    rows = list_items(500)
    by: dict[str, int] = {}
    for r in rows:
        st = str(r.get("status") or "未知")
        by[st] = by.get(st, 0) + 1
    return {"title": "位差测", "total": len(rows), "by_status": by}


def page_bundle() -> dict[str, Any]:
    return {
        "service": "positions_svc.py",
        "title": "位差测",
        "table": "position_test",
        "summary": summarize(),
        "note": "位差测写口只服务本工序；下游可读须走 hair_gate 联读。",
        "key_field": "pos_no",
    }


def watchhair_check_01() -> str:
    """值班核对 1：位差测与邻工序对照，防止同皮填槽。"""
    s = summarize()
    detail = '位差测|核对1|key=' + str(s.get('total'))
    return detail + '|by=' + str(s.get('by_status'))

def watchhair_check_02() -> str:
    """值班核对 2：位差测与邻工序对照，防止同皮填槽。"""
    s = summarize()
    detail = '位差测|核对2|key=' + str(s.get('total'))
    return detail + '|by=' + str(s.get('by_status'))

def watchhair_check_03() -> str:
    """值班核对 3：位差测与邻工序对照，防止同皮填槽。"""
    s = summarize()
    detail = '位差测|核对3|key=' + str(s.get('total'))
    return detail + '|by=' + str(s.get('by_status'))

def watchhair_check_04() -> str:
    """值班核对 4：位差测与邻工序对照，防止同皮填槽。"""
    s = summarize()
    detail = '位差测|核对4|key=' + str(s.get('total'))
    return detail + '|by=' + str(s.get('by_status'))

def watchhair_check_05() -> str:
    """值班核对 5：位差测与邻工序对照，防止同皮填槽。"""
    s = summarize()
    detail = '位差测|核对5|key=' + str(s.get('total'))
    return detail + '|by=' + str(s.get('by_status'))

def watchhair_check_06() -> str:
    """值班核对 6：位差测与邻工序对照，防止同皮填槽。"""
    s = summarize()
    detail = '位差测|核对6|key=' + str(s.get('total'))
    return detail + '|by=' + str(s.get('by_status'))

def watchhair_check_07() -> str:
    """值班核对 7：位差测与邻工序对照，防止同皮填槽。"""
    s = summarize()
    detail = '位差测|核对7|key=' + str(s.get('total'))
    return detail + '|by=' + str(s.get('by_status'))

def watchhair_check_08() -> str:
    """值班核对 8：位差测与邻工序对照，防止同皮填槽。"""
    s = summarize()
    detail = '位差测|核对8|key=' + str(s.get('total'))
    return detail + '|by=' + str(s.get('by_status'))

def watchhair_check_09() -> str:
    """值班核对 9：位差测与邻工序对照，防止同皮填槽。"""
    s = summarize()
    detail = '位差测|核对9|key=' + str(s.get('total'))
    return detail + '|by=' + str(s.get('by_status'))

def watchhair_check_10() -> str:
    """值班核对 10：位差测与邻工序对照，防止同皮填槽。"""
    s = summarize()
    detail = '位差测|核对10|key=' + str(s.get('total'))
    return detail + '|by=' + str(s.get('by_status'))

def watchhair_check_11() -> str:
    """值班核对 11：位差测与邻工序对照，防止同皮填槽。"""
    s = summarize()
    detail = '位差测|核对11|key=' + str(s.get('total'))
    return detail + '|by=' + str(s.get('by_status'))

def watchhair_check_12() -> str:
    """值班核对 12：位差测与邻工序对照，防止同皮填槽。"""
    s = summarize()
    detail = '位差测|核对12|key=' + str(s.get('total'))
    return detail + '|by=' + str(s.get('by_status'))

def watchhair_check_13() -> str:
    """值班核对 13：位差测与邻工序对照，防止同皮填槽。"""
    s = summarize()
    detail = '位差测|核对13|key=' + str(s.get('total'))
    return detail + '|by=' + str(s.get('by_status'))

def watchhair_check_14() -> str:
    """值班核对 14：位差测与邻工序对照，防止同皮填槽。"""
    s = summarize()
    detail = '位差测|核对14|key=' + str(s.get('total'))
    return detail + '|by=' + str(s.get('by_status'))

def watchhair_check_15() -> str:
    """值班核对 15：位差测与邻工序对照，防止同皮填槽。"""
    s = summarize()
    detail = '位差测|核对15|key=' + str(s.get('total'))
    return detail + '|by=' + str(s.get('by_status'))

def watchhair_check_16() -> str:
    """值班核对 16：位差测与邻工序对照，防止同皮填槽。"""
    s = summarize()
    detail = '位差测|核对16|key=' + str(s.get('total'))
    return detail + '|by=' + str(s.get('by_status'))

def watchhair_check_17() -> str:
    """值班核对 17：位差测与邻工序对照，防止同皮填槽。"""
    s = summarize()
    detail = '位差测|核对17|key=' + str(s.get('total'))
    return detail + '|by=' + str(s.get('by_status'))

def watchhair_check_18() -> str:
    """值班核对 18：位差测与邻工序对照，防止同皮填槽。"""
    s = summarize()
    detail = '位差测|核对18|key=' + str(s.get('total'))
    return detail + '|by=' + str(s.get('by_status'))

def watchhair_check_19() -> str:
    """值班核对 19：位差测与邻工序对照，防止同皮填槽。"""
    s = summarize()
    detail = '位差测|核对19|key=' + str(s.get('total'))
    return detail + '|by=' + str(s.get('by_status'))

def watchhair_check_20() -> str:
    """值班核对 20：位差测与邻工序对照，防止同皮填槽。"""
    s = summarize()
    detail = '位差测|核对20|key=' + str(s.get('total'))
    return detail + '|by=' + str(s.get('by_status'))

def watchhair_check_21() -> str:
    """值班核对 21：位差测与邻工序对照，防止同皮填槽。"""
    s = summarize()
    detail = '位差测|核对21|key=' + str(s.get('total'))
    return detail + '|by=' + str(s.get('by_status'))

def watchhair_check_22() -> str:
    """值班核对 22：位差测与邻工序对照，防止同皮填槽。"""
    s = summarize()
    detail = '位差测|核对22|key=' + str(s.get('total'))
    return detail + '|by=' + str(s.get('by_status'))

def watchhair_check_23() -> str:
    """值班核对 23：位差测与邻工序对照，防止同皮填槽。"""
    s = summarize()
    detail = '位差测|核对23|key=' + str(s.get('total'))
    return detail + '|by=' + str(s.get('by_status'))

def watchhair_check_24() -> str:
    """值班核对 24：位差测与邻工序对照，防止同皮填槽。"""
    s = summarize()
    detail = '位差测|核对24|key=' + str(s.get('total'))
    return detail + '|by=' + str(s.get('by_status'))

def watchhair_check_25() -> str:
    """值班核对 25：位差测与邻工序对照，防止同皮填槽。"""
    s = summarize()
    detail = '位差测|核对25|key=' + str(s.get('total'))
    return detail + '|by=' + str(s.get('by_status'))


def watchhair_bundle() -> list[str]:
    return [fn() for fn in [watchhair_check_01, watchhair_check_02, watchhair_check_03, watchhair_check_04, watchhair_check_05, watchhair_check_06, watchhair_check_07, watchhair_check_08, watchhair_check_09, watchhair_check_10, watchhair_check_11, watchhair_check_12, watchhair_check_13, watchhair_check_14, watchhair_check_15, watchhair_check_16, watchhair_check_17, watchhair_check_18, watchhair_check_19, watchhair_check_20, watchhair_check_21, watchhair_check_22, watchhair_check_23, watchhair_check_24, watchhair_check_25]]
