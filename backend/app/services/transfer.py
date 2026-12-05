"""巡查 → 裂缝转办：一份巡查只产生一份有效补测，重复提交沿用原转办。

纯领域辅助，不持有服务实例，避免 patrol / crack / 路由之间循环导入。
所有写函数都必须在包含 `patrol` 与 `crack` 的同一 `store.edit` 事务内调用。
"""
from __future__ import annotations

from typing import Any

from app.store import store

CRACK_DRAFT_SOURCE = "巡查生成"
MANUAL_SOURCE = "人工登记"
MANUAL_SOURCE_ALIASES = {MANUAL_SOURCE, "手工登记", "人工原件", "历史人工登记"}
TRANSFER_PENDING = "待补测"
TRANSFER_DONE = "补测完成"
TRANSFER_REPLACED = "已替换"

_CONTINUE_ACTIONS = {
    "补测接续",
    "补测接续确认",
    "转办补录",
    "转办补录接续",
    "接续补测",
    "巡查接续",
}

GENERATED_SOURCES = {CRACK_DRAFT_SOURCE, "巡查补测派发", "巡查生成（已替换）"}


def is_continue_action(action: str) -> bool:
    return action in _CONTINUE_ACTIONS


def next_id(rows: list[dict[str, Any]]) -> int:
    return max((int(row.get("id", 0)) for row in rows), default=0) + 1


def next_crack_code(rows: list[dict[str, Any]]) -> str:
    """生成未被占用的裂缝编号；避开种子数据的 CRAC-000x。"""
    used = {str(row.get("裂缝编号", "")) for row in rows}
    number = len(rows) + 1
    while f"CR-{number}" in used:
        number += 1
    return f"CR-{number}"


def transfer_no(patrol: dict[str, Any]) -> str:
    return (
        str(patrol.get("巡查转办编号") or "")
        or str(patrol.get("巡查编号") or "")
        or f"PC-{patrol.get('id', '')}"
    )


def find_patrol(identifier: Any = None) -> dict[str, Any] | None:
    """按巡查主键 / 巡查编号 / 巡查转办编号找回巡查单。"""
    if identifier in (None, ""):
        return None
    text = str(identifier)
    for row in store.rows("patrol"):
        if text == str(row.get("id")) or text == str(row.get("巡查编号", "")):
            return row
    for row in store.rows("patrol"):
        if text == str(row.get("巡查转办编号", "")):
            return row
    return None


def find_crack(identifier: Any = None) -> dict[str, Any] | None:
    if identifier in (None, ""):
        return None
    text = str(identifier)
    for row in store.rows("crack"):
        if text == str(row.get("id")) or text == str(row.get("裂缝编号", "")):
            return row
    return None


def crack_source(crack: dict[str, Any]) -> str:
    """历史人工登记记录可能没有来源字段，按人工登记兼容。"""
    return str(crack.get("转办来源") or MANUAL_SOURCE)


def _linked_crack(patrol: dict[str, Any]) -> dict[str, Any] | None:
    rows = store.rows("crack")
    code = patrol.get("巡查裂缝编号")
    if code:
        for row in rows:
            if row.get("裂缝编号") == code:
                return row
    tno = patrol.get("巡查转办编号")
    if tno:
        for row in rows:
            if row.get("巡查转办编号") == tno and row.get("转办状态") != TRANSFER_REPLACED:
                return row
    return None


def _sync_patrol_pending(patrol: dict[str, Any]) -> None:
    patrol["pending"] = patrol.get("转办状态") != TRANSFER_DONE


def ensure_transfer(patrol: dict[str, Any]) -> str:
    """确保这条巡查有一份可接续的裂缝草稿，返回实际裂缝编号。

    幂等：已经生成过（包括已接续手工原件）时只补凭据，不再新增记录。
    """
    linked = _linked_crack(patrol)
    if linked is not None:
        if not patrol.get("巡查转办编号"):
            patrol["巡查转办编号"] = linked.get("巡查转办编号") or transfer_no(patrol)
        patrol["巡查裂缝编号"] = linked.get("裂缝编号", "")
        if not patrol.get("转办来源"):
            patrol["转办来源"] = linked.get("转办来源") or CRACK_DRAFT_SOURCE
        if not patrol.get("转办状态"):
            patrol["转办状态"] = TRANSFER_PENDING
        _sync_patrol_pending(patrol)
        return str(linked.get("裂缝编号", ""))

    rows = store.rows("crack")
    code = next_crack_code(rows)
    rows.append({
        "id": next_id(rows),
        "裂缝编号": code,
        "裂缝类型": "巡查发现",
        "裂缝长度": "",
        "裂缝宽度": "",
        "负责人": patrol.get("负责人", ""),
        "附注": patrol.get("发现异常", ""),
        "status": "草稿",
        "pending": True,
        "abnormal": False,
        "转办来源": CRACK_DRAFT_SOURCE,
        "巡查转办编号": transfer_no(patrol),
        "巡查编号": patrol.get("巡查编号", ""),
        "巡查裂缝编号": code,
        "登记人": patrol.get("负责人", ""),
        "确认人": "",
    })
    patrol["巡查转办编号"] = transfer_no(patrol)
    patrol["巡查裂缝编号"] = code
    patrol["转办来源"] = CRACK_DRAFT_SOURCE
    patrol["转办状态"] = TRANSFER_PENDING
    _sync_patrol_pending(patrol)
    return code


def _replace_generated_draft(patrol: dict[str, Any], keep: dict[str, Any]) -> None:
    """接续手工原件后，同一巡查先前自动生成的草稿/派发不再具补测资格。"""
    old = _linked_crack(patrol)
    if old is None or old is keep:
        return
    if crack_source(old) not in GENERATED_SOURCES or old.get("status") != "草稿":
        return
    old["转办状态"] = TRANSFER_REPLACED
    old["pending"] = False
    old["status"] = "已撤回"
    old["转办来源"] = "巡查生成（已替换）"


def adopt_manual(patrol: dict[str, Any], identifier: Any) -> tuple[dict[str, Any] | None, str]:
    """把已核对同地点同部位的手工裂缝原件接续成这条巡查的补测对象。

    只增加归属与依据，不改写手工原件原有的检测结果和实际登记人。
    """
    source = find_crack(identifier)
    if source is None:
        return None, f"手工原件 {identifier} 不存在"
    if crack_source(source) not in MANUAL_SOURCE_ALIASES:
        return None, f"裂缝 {source.get('裂缝编号')} 不是独立人工登记的原件，不能接续"
    linked_patrol = str(source.get("巡查编号") or "")
    if linked_patrol and linked_patrol != str(patrol.get("巡查编号", "")):
        return None, f"裂缝 {source.get('裂缝编号')} 已归属巡查 {linked_patrol}，不能重复接续"
    current = _linked_crack(patrol)
    if current is not None and current is not source:
        # 自动生成的草稿可以被手工原件替换；已经接续过另一份手工原件则不能。
        if crack_source(current) in MANUAL_SOURCE_ALIASES:
            return None, (
                f"该巡查已接续手工原件 {current.get('裂缝编号')}，"
                f"不能同时取得第二份补测资格"
            )
    tno = transfer_no(patrol)
    basis = (
        str(patrol.get("核对依据") or "")
        or str(patrol.get("接续依据") or "")
        or "同地点同部位"
    )
    # 先按旧凭据找到要替换的自动草稿，再改写归属。
    _replace_generated_draft(patrol, source)
    # 历史人工登记记录可能没有来源字段；补成人工登记，不改写其检测内容。
    if not source.get("转办来源"):
        source["转办来源"] = MANUAL_SOURCE
    if not source.get("登记人"):
        source["登记人"] = source.get("负责人", "")
    source["巡查转办编号"] = tno
    source["巡查编号"] = patrol.get("巡查编号", "")
    source["巡查接续来源"] = "人工原件接续"
    source["接续依据"] = basis
    patrol["巡查转办编号"] = tno
    patrol["巡查裂缝编号"] = source.get("裂缝编号", "")
    patrol["转办来源"] = "人工原件接续"
    patrol["转办状态"] = TRANSFER_PENDING
    patrol["核对依据"] = basis
    patrol["接续手工原件编号"] = source.get("裂缝编号", "")
    patrol["确认人"] = ""
    _sync_patrol_pending(patrol)
    return patrol, f"巡查已补测接续，实际对象 {source.get('裂缝编号')}"


def dispatch_new(patrol: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
    """不使用手工原件时，由巡查形成一份有独立来源的派发草稿。"""
    current = _linked_crack(patrol)
    if current is not None:
        # 已经接续过手工原件，不能再另做派发取得第二份资格；
        # 原有的自动草稿由 ensure_transfer 沿用，也不新增记录。
        if crack_source(current) in MANUAL_SOURCE_ALIASES:
            return None, (
                f"该巡查已接续手工原件 {current.get('裂缝编号')}，"
                f"不能同时另做巡查派发"
            )
        if not patrol.get("巡查裂缝编号"):
            patrol["巡查裂缝编号"] = current.get("裂缝编号", "")
        _sync_patrol_pending(patrol)
        return patrol, (
            f"巡查已补测接续，沿用实际对象 {current.get('裂缝编号')}"
            f"（巡查转办 {patrol.get('巡查转办编号')}）"
        )
    code = ensure_transfer(patrol)
    patrol["转办来源"] = "巡查补测派发"
    for row in store.rows("crack"):
        if row.get("裂缝编号") == code:
            row["转办来源"] = "巡查补测派发"
            row["派发编号"] = code
            break
    return patrol, f"巡查已补测接续，实际对象 {code}"


def continue_transfer(
    patrol: dict[str, Any], values: dict[str, Any]
) -> tuple[dict[str, Any] | None, str]:
    if patrol.get("转办状态") == TRANSFER_DONE:
        return None, "该巡查的补测已确认完成，不能重复接续"
    manual = (
        values.get("手工原件编号")
        or values.get("手工裂缝编号")
        or values.get("原件编号")
        or values.get("manual_crack_id")
        or values.get("manual_id")
        or ""
    )
    if str(manual).strip():
        return adopt_manual(patrol, str(manual).strip())
    return dispatch_new(patrol)


def confirm_from_crack(
    crack: dict[str, Any], values: dict[str, Any]
) -> tuple[dict[str, Any] | None, str]:
    """裂缝完成现场确认后回写巡查；未与巡查同号转办关联的手工记录不受影响。"""
    patrol_no = str(crack.get("巡查编号") or "")
    tno = str(crack.get("巡查转办编号") or "")
    if not patrol_no and not tno:
        return None, ""
    patrol = None
    for row in store.rows("patrol"):
        if patrol_no and row.get("巡查编号") == patrol_no:
            patrol = row
            break
        if tno and row.get("巡查转办编号") == tno:
            patrol = row
            break
    if patrol is None:
        return None, ""
    if patrol_no and str(patrol.get("巡查编号", "")) != patrol_no:
        return None, ""
    if tno and str(patrol.get("巡查转办编号", "")) != tno:
        return None, ""
    if str(crack.get("裂缝编号") or "") != str(patrol.get("巡查裂缝编号") or ""):
        return None, ""
    confirmer = (
        str(values.get("确认人") or "")
        or str(crack.get("确认人") or "")
        or str(crack.get("负责人") or "")
        or str(patrol.get("负责人") or "")
    )
    crack["确认人"] = confirmer
    patrol["转办状态"] = TRANSFER_DONE
    patrol["确认人"] = confirmer
    patrol["补测完成裂缝编号"] = crack.get("裂缝编号", "")
    patrol["补测依据"] = patrol.get("核对依据") or crack.get("接续依据") or crack.get("附注", "")
    patrol["pending"] = False
    patrol["abnormal"] = False
    return patrol, (
        f"巡查 {patrol.get('巡查编号')} 补测完成"
        f"（裂缝 {crack.get('裂缝编号')}，确认人 {confirmer}）"
    )
