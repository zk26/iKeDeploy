"""驱动修复编排（规格书 §9.6）。

流程：
    设备台账中的异常设备（ProblemCode≠0）
      → 按 §9.5 规则匹配服务端已登记的驱动包
      → 计算覆盖度（异常设备的 hwid 是否被驱动包覆盖）
      → 下发 install_drivers 任务（payload 仅含服务端 pack_id 与本地分发 URL）
      → Agent 下载、pnputil 安装、重新采集，回执逐包结果

安全约束：
- 任务 payload 不接受外部 URL，只允许服务端登记的驱动包（pack_id 反查）
- 同一设备已有排队中的 install_drivers 任务时直接复用，避免重复安装
- 无匹配驱动包时拒绝下发，提示先导入驱动并配置主板映射
"""

import json
import logging

from server.db import db, now_ts
from server.deploy import driver_manager

log = logging.getLogger("ikedeploy.deploy.driver_repair")

REPAIR_TASK_KIND = "install_drivers"


def get_machine(machine_id: str) -> dict | None:
    return db.query_one("SELECT * FROM machines WHERE id = ?", (machine_id,))


def problem_devices(machine: dict) -> list[dict]:
    return json.loads(machine.get("problem_devices_json") or "[]")


def build_repair_plan(machine: dict) -> dict:
    """生成修复计划：匹配驱动包 + 覆盖度分析。"""
    problems = problem_devices(machine)
    problem_hwids = set()
    for device in problems:
        for hwid in device.get("hwids", []) or []:
            problem_hwids.add(str(hwid).upper())

    packs = []
    for item in driver_manager.match_packs(machine):
        pack = driver_manager.get_pack(item["pack_id"])
        if not pack or pack["status"] != "ready":
            continue
        packs.append({
            "pack_id": pack["id"],
            "name": pack["name"],
            "url": f"/api/v1/drivers/{pack['id']}/bundle",
            "reason": item["reason"],
        })

    # 覆盖度：已选包内 hwid 与异常设备 hwid 的交集
    covered = set()
    for pack in packs:
        for row in driver_manager.pack_hwids(pack["pack_id"]):
            hwid = row["hwid"].upper()
            if hwid in problem_hwids:
                covered.add(hwid)

    return {
        "machine_id": machine["id"],
        "hostname": machine.get("hostname") or machine["id"][:12],
        "board_vendor": machine.get("board_vendor") or "",
        "board_product": machine.get("board_product") or "",
        "problem_count": len(problems),
        "problem_devices": problems,
        "packs": packs,
        "covered_hwids": sorted(covered),
        "uncovered_hwids": sorted(problem_hwids - covered),
        "can_repair": bool(packs),
    }


def queue_repair(machine_id: str, force: bool = False) -> dict:
    """下发驱动修复任务（幂等：排队中则复用）。"""
    machine = get_machine(machine_id)
    if not machine:
        raise ValueError("设备不存在")

    existing = db.query_one(
        "SELECT id FROM tasks WHERE machine_id = ? AND kind = ? "
        "AND status IN ('pending', 'dispatched') ORDER BY id DESC",
        (machine_id, REPAIR_TASK_KIND))
    if existing:
        return {"ok": True, "dedup": True, "task_id": existing["id"]}

    plan = build_repair_plan(machine)
    if not force and plan["problem_count"] == 0:
        raise ValueError("该设备当前没有异常设备，无需修复")
    if not plan["packs"]:
        raise ValueError("没有匹配的驱动包，请先导入驱动包并配置主板映射")

    payload = {
        "packs": plan["packs"],
        "problem_devices": [d.get("instance_id", "") for d in plan["problem_devices"]],
    }
    task_id = db.insert(
        "INSERT INTO tasks (machine_id, kind, payload_json, status, created_at) "
        "VALUES (?, ?, ?, 'pending', ?)",
        (machine_id, REPAIR_TASK_KIND,
         json.dumps(payload, ensure_ascii=False), now_ts()))
    db.execute(
        "UPDATE machines SET stage = 'repair_pending', updated_at = ? WHERE id = ?",
        (now_ts(), machine_id))
    db.audit("admin", "driver_repair_queue", target=machine_id,
             detail={"packs": [p["pack_id"] for p in plan["packs"]],
                     "uncovered": len(plan["uncovered_hwids"])})
    log.warning("驱动修复已排队 machine=%s packs=%d", machine_id, len(plan["packs"]))
    return {"ok": True, "task_id": task_id, "plan": plan}


def repair_candidates() -> list[dict]:
    """列出所有存在异常设备、且能匹配到驱动包的机器。"""
    candidates = []
    for machine in db.query("SELECT * FROM machines ORDER BY last_seen DESC"):
        plan = build_repair_plan(machine)
        if plan["problem_count"] == 0:
            continue
        candidates.append({
            "machine_id": plan["machine_id"],
            "hostname": plan["hostname"],
            "board": f"{plan['board_vendor']} {plan['board_product']}".strip(),
            "problem_count": plan["problem_count"],
            "pack_count": len(plan["packs"]),
            "uncovered": len(plan["uncovered_hwids"]),
            "can_repair": plan["can_repair"],
            "stage": machine.get("stage") or "",
        })
    return candidates


def batch_repair(machine_ids: list[str] | None = None) -> dict:
    """批量下发修复任务（仅对能匹配到驱动包的机器）。"""
    if machine_ids:
        targets = machine_ids
    else:
        targets = [c["machine_id"] for c in repair_candidates() if c["can_repair"]]
    queued, skipped = [], []
    for machine_id in targets:
        try:
            result = queue_repair(machine_id)
            queued.append({"machine_id": machine_id, "task_id": result["task_id"]})
        except ValueError as exc:
            skipped.append({"machine_id": machine_id, "reason": str(exc)})
    db.audit("admin", "driver_repair_batch",
             detail={"queued": len(queued), "skipped": len(skipped)})
    return {"ok": True, "queued": queued, "skipped": skipped}


def apply_repair_result(machine_id: str, result: dict) -> None:
    """Agent 回执后更新设备阶段（异常设备清零则回到 online）。"""
    remaining = result.get("remaining_problem_devices")
    if isinstance(remaining, (list, tuple)):
        count = len(remaining)
    elif isinstance(remaining, int):
        count = remaining
    else:
        count = 0
    stage = "driver_problem" if count > 0 else "online"
    db.execute(
        "UPDATE machines SET stage = ?, updated_at = ? WHERE id = ?",
        (stage, now_ts(), machine_id))
    db.audit("agent", "driver_repair_result", target=machine_id,
             detail={"stage": stage, "remaining": count})
