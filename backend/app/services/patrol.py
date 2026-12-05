"""日常巡查领域服务：字段、状态和动作来自业务配置，数据处理骨架由基类复用。

日常巡查发现裂缝时要生成一份裂缝草稿（转办），检测员随后到裂缝记录里补测。
转办凭据落在巡查记录上：
- 巡查转办编号：一份巡查只对应一份有效转办，重复提交沿用原编号；
- 巡查裂缝编号：实际生成的裂缝记录编号，回执的转办对象以此为准；
- 转办状态：待补测 / 补测完成；
- 转办来源：巡查生成 / 人工原件接续 / 巡查补测派发；
- 确认人：确认裂缝结果的人，手工原件保留原登记人。
"""
from __future__ import annotations

from app.services import transfer
from app.services.base import BaseModuleService
from app.store import store


class PatrolService(BaseModuleService):
    # 巡查转办与裂缝草稿必须同事务落库，避免巡查成功而草稿丢失。
    RELATED_MODULES = ("crack",)

    def _create_entry(self, values):
        # 同一巡查编号重复提交（如应答丢失后重试）沿用原记录与原转办，
        # 不新增巡查，也不新增第二份裂缝草稿。
        patrol_no = str(values.get("巡查编号") or "").strip()
        existing = next(
            (row for row in store.rows(self.MODULE)
             if patrol_no and row.get("巡查编号") == patrol_no),
            None,
        )
        if existing is not None:
            # 应答丢失后的重试不覆盖已落账内容；仅在原记录缺转办对象时补建。
            an = str(values.get("发现异常") or existing.get("发现异常") or "")
            if an and "裂缝" in an and not existing.get("巡查裂缝编号"):
                transfer.ensure_transfer(existing)
            return existing, []
        return super()._create_entry(values)

    def after_create(self, entry, values=None):
        an = str(entry.get("发现异常", "") or "")
        if an and "裂缝" in an:
            transfer.ensure_transfer(entry)

    def create_message(self, entry):
        crack_code = entry.get("巡查裂缝编号")
        if not crack_code:
            return f"{self.ENTITY}已登记"
        return (
            f"{self.ENTITY}已登记，已转办裂缝草稿 {crack_code}"
            f"（巡查转办 {entry.get('巡查转办编号')}）"
        )

    def _run_action(self, entry_id, action, values=None):
        if transfer.is_continue_action(action):
            patrol = transfer.find_patrol(entry_id)
            if patrol is None:
                return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
            return transfer.continue_transfer(patrol, values or {})
        return super()._run_action(entry_id, action, values)

    def action_message(self, entry, action):
        if transfer.is_continue_action(action):
            return (
                f"{self.ENTITY}已补测接续，实际对象 {entry.get('巡查裂缝编号')}"
                f"（巡查转办 {entry.get('巡查转办编号')}，来源 {entry.get('转办来源')}）"
            )
        if action == "巡查确认":
            crack_code = entry.get("巡查裂缝编号")
            if crack_code:
                state = entry.get("转办状态") or transfer.TRANSFER_PENDING
                return (
                    f"{self.ENTITY}已确认，裂缝 {crack_code} {state}"
                    f"（巡查转办 {entry.get('巡查转办编号')}）"
                )
        return super().action_message(entry, action)

    MODULE = "patrol"
    ENTITY = "巡查"
    OPERATION_TERM = "巡查确认"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "巡查编号", "巡查路线", "巡查日期", "发现异常", "负责人", "附注",
        "巡查转办编号", "巡查裂缝编号", "转办状态", "转办来源", "确认人",
    ]
    REQUIRED_FIELDS = ["巡查编号", "巡查路线", "巡查日期"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {
        "巡查确认": "已确认",
        "提交确认": "待确认",
        "撤回记录": "已撤回",
        "补测接续": "已确认",
    }
    NEGATIVE_ACTIONS = ["撤回记录"]
