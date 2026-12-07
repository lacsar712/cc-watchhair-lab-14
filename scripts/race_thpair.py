# -*- coding: utf-8 -*-
"""温湿采样抢写脚本：同机芯双会话抢升档，验证只许一路、采样对不重复。

用法：
  WATCHHAIR_DATA=$(mktemp -d) PYTHONPATH=backend python scripts/race_thpair.py
退出码 0 = 争用闸有效；非 0 = 账实不符。
"""
from __future__ import annotations

import os
import sys
import tempfile
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

os.environ.setdefault("WATCHHAIR_DATA", tempfile.mkdtemp(prefix="wh-race-"))

import db  # noqa: E402

db.DATA = Path(os.environ["WATCHHAIR_DATA"])
db.DB_PATH = db.DATA / "watchhair.sqlite3"

from seed import seed_data  # noqa: E402
from services import positions_svc, temps_svc  # noqa: E402

BAL = "BAL-RACE-SCRIPT"
ROUNDS = 8


def race_once(round_no: int) -> tuple[int, int]:
    """两轮齐发：一路原子升档、一路意图升正，统计成功者数。"""
    item = positions_svc.create_item(
        {"pos_no": f"POS-RACE-{round_no}", "bal_no": f"{BAL}-{round_no}", "pos_delta": 2.0, "status": "未稳"},
        "race-script",
    )
    voucher = positions_svc.upgrade_intent(item["id"], "正式", {"temp_c": 23.0, "rh_pct": 40.0}, "sessA")
    barrier = threading.Barrier(2)
    wins: list[str] = []
    lock = threading.Lock()

    def run(tag, fn):
        barrier.wait(timeout=10)
        try:
            fn()
            with lock:
                wins.append(tag)
        except ValueError:
            pass

    ta = threading.Thread(target=run, args=("promote", lambda: positions_svc.promote_intent(voucher["id"], "sessA")))
    tb = threading.Thread(target=run, args=("atomic", lambda: positions_svc.upgrade(item["id"], "正式", {"temp_c": 23.1, "rh_pct": 40.1}, "sessB")))
    ta.start(); tb.start(); ta.join(timeout=30); tb.join(timeout=30)
    samples = len(positions_svc.list_th_samples(f"{BAL}-{round_no}"))
    return len(wins), samples


def main() -> int:
    seed_data()
    bad = 0
    for i in range(ROUNDS):
        wins, samples = race_once(i)
        ok = wins == 1 and samples == 1
        print(f"第{i + 1}轮: 升档成功路数={wins} 采样对落账={samples} -> {'OK' if ok else '账实不符'}")
        if not ok:
            bad += 1
    rec = positions_svc.reconcile_thpairs()
    ready = temps_svc.comp_readiness(f"{BAL}-0")
    print(f"联查核对账实: ok={rec['ok']} mismatches={rec['mismatches']}")
    print(f"温补待办抽核 {BAL}-0: ok={ready['ok']} samples={ready['samples']}")
    if bad or not rec["ok"] or not ready["ok"]:
        print("抢写校验失败", file=sys.stderr)
        return 1
    print("抢写校验通过：同机芯双升档只一路，采样对不重复，账实平。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
