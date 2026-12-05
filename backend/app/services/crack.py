"""裂缝记录领域服务：字段、状态和动作来自业务配置，数据处理骨架由基类复用。

裂缝端承担补测：由巡查转办生成的草稿或接续的手工原件在这里完成现场确认，
确认后回写巡查的待处理清单（转办状态、确认人、补测依据）。
"""
from __future__ import annotations

from app.services import transfer
from app.services.base import BaseModuleService

_CONFIRM_ACTIONS = {"裂缝确认", "现场确认", "补测确认"}


class CrackService(BaseModuleService):
    # 确认裂缝结果时要同时回写巡查，必须同事务提交。
    RELATED_MODULES = ("patrol",)

    def _run_action(self, entry_id, action, values=None):
        values = values or {}
        entry, message = super()._run_action(entry_id, action, values)
        if entry is None:
            return entry, message
        if action in _CONFIRM_ACTIONS:
            patrol, note = transfer.confirm_from_crack(entry, values)
            if patrol is not None and note:
                message = f"{message}；{note}"
        return entry, message

    def after_action(self, entry, action, values=None):
        # 补测时检测员把现场实测值带在动作里，只覆盖本模块登记字段。
        for field, value in (values or {}).items():
            if field in self.LIST_FIELDS and value not in (None, ""):
                entry[field] = value

    MODULE = "crack"
    ENTITY = "裂缝"
    OPERATION_TERM = "裂缝确认"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "裂缝编号", "裂缝类型", "裂缝长度", "裂缝宽度", "负责人", "附注",
        "巡查转办编号", "巡查编号", "转办来源", "确认人",
    ]
    REQUIRED_FIELDS = ["裂缝编号", "裂缝类型", "裂缝长度"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"裂缝确认": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]
