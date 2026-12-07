# -*- coding: utf-8 -*-
"""五页链路自检：位差测 → 温度补偿 → 等时性测 → 摆轮装校 → 走时走字。

用法：WATCHHAIR_DATA=$(mktemp -d) PYTHONPATH=backend python scripts/five_page_flow.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
os.environ.setdefault("WATCHHAIR_DATA", tempfile.mkdtemp(prefix="wh-flow-"))

import db  # noqa: E402

db.DATA = Path(os.environ["WATCHHAIR_DATA"])
db.DB_PATH = db.DATA / "watchhair.sqlite3"

from http_core import boot, handle  # noqa: E402


def main() -> int:
    boot()
    st, b, *_ = handle("POST", "/api/login", {"username": "dispatcher", "password": "watchhair"}, {}, {})
    tok = json.loads(b)["token"]
    ck = {"watchhair_session": tok}

    def GET(p):
        s, bb, *_ = handle("GET", p, None, ck, {})
        return s, json.loads(bb)

    def POST(p, body):
        s, bb, *_ = handle("POST", p, body, ck, {})
        return s, json.loads(bb)

    # 1 位差测：写入 + 升档
    st, r = POST("/api/positions", {"pos_no": "POS-FLOW-1", "bal_no": "BAL-FLOW-1", "pos_delta": 2.2, "status": "未稳"})
    pid = r["item"]["id"]
    print("1 位差测 写入", st, r["item"]["status"])
    st, r = POST(f"/api/positions/{pid}/upgrade", {"status": "正式"})
    assert st == 400 and (GET("/api/positions")[1]["items"][0]["status"] == "未稳")
    print("2 升档缺采样对被拒:", st, r["error"])
    st, r = POST(f"/api/positions/{pid}/upgrade", {"status": "正式", "th_pair": {"temp_c": 23.4, "rh_pct": 40.2}})
    assert r["item"]["status"] == "正式"
    print("3 原子升档（档位+采样对同笔）:", st, r["item"]["status"])

    # 2 温度补偿：读采样集合
    st, r = GET("/api/temps/comp-readiness?bal_no=BAL-FLOW-1")
    assert r["ok"]
    print("4 温度补偿 待办读采样集合:", r["ok"], r["detail"])
    st, r = POST("/api/temps", {"temp_no": "TEMP-FLOW-1", "bal_no": "BAL-FLOW-1", "comp_ppm": 0.4, "status": "未齐"})
    print("5 温度补偿 写入", st, r["item"]["status"])

    # 3 等时性测 / 4 摆轮装校 / 5 走时走字
    st, r = POST("/api/isochrons", {"iso_no": "ISO-FLOW-1", "bal_no": "BAL-FLOW-1", "delta_s": 1.1, "status": "未测"})
    print("6 等时性测 写入", st, r["item"]["status"])
    st, r = POST("/api/balances", {"bal_no": "BAL-FLOW-2", "hair_no": "HAIR-FLOW-1", "amp_deg": 280.0, "status": "待校"})
    print("7 摆轮装校 写入", st, r["item"]["status"])
    st, r = POST("/api/rates", {"rate_no": "RATE-FLOW-1", "bal_no": "BAL-FLOW-1", "spd_s": 3.0, "status": "待走"})
    print("8 走时走字 写入", st, r["item"]["status"])
    for slug in ["positions", "temps", "isochrons", "balances", "rates"]:
        st, r = GET(f"/api/{slug}/summary")
        print(f"9 页[{slug}] 汇总 total={r['total']}")

    # 乙案经 HTTP：意图 -> 无采样升正被拒 -> 补采样 -> 升正
    st, r = POST("/api/positions", {"pos_no": "POS-FLOW-2", "bal_no": "BAL-FLOW-2", "pos_delta": 1.9, "status": "未稳"})
    pid2 = r["item"]["id"]
    st, r = POST(f"/api/positions/{pid2}/upgrade-intent", {"status": "正式"})
    vid = r["item"]["id"]
    print("10 升档意图凭证:", r["item"]["voucher_no"], r["item"]["state"])
    st, r = POST(f"/api/positions/intents/{vid}/promote", {})
    assert st == 400
    print("11 无采样升正被拒:", st, r["error"])
    st, r = POST(f"/api/positions/intents/{vid}/thpair", {"th_pair": {"temp_c": 22.8, "rh_pct": 39.5}})
    st, r = POST(f"/api/positions/intents/{vid}/promote", {})
    assert r["item"]["state"] == "已升正"
    print("12 补采样后升正:", st, r["item"]["state"])
    st, r = GET("/api/temps/comp-readiness?bal_no=BAL-FLOW-2")
    assert r["ok"]
    print("13 温补改读采样集合:", r["ok"])
    st, r = GET("/api/positions/th-reconcile")
    assert r["ok"], r
    print("14 采样对联查账实:", r["ok"], r["mismatches"])
    st, r = GET("/api/positions/archive")
    print("15 归档层旧档痕:", len(r["items"]), "条")
    st, r = GET("/api/gate/board")
    print("16 检定闸 board:", st, r["title"])
    print("五页链路全通")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
