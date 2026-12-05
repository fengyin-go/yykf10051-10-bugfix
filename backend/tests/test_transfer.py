"""巡查 → 裂缝转办回归测试：草稿落库、幂等重试、手工原件接续与补测完成回写。"""
from __future__ import annotations

import uuid

import pytest

from app.services import SERVICES
from app.store import store


def unique_patrol_no(prefix: str = "PC") -> str:
    return f"{prefix}-{uuid.uuid4().hex[:6]}"


def crack_count() -> int:
    return len(store.rows("crack"))


def crack_by_code(code: str):
    return next((row for row in store.rows("crack") if row.get("裂缝编号") == code), None)


def patrol_by_no(no: str):
    return next((row for row in store.rows("patrol") if row.get("巡查编号") == no), None)


@pytest.fixture()
def patrol():
    return SERVICES["patrol"]


@pytest.fixture()
def crack():
    return SERVICES["crack"]


def test_create_with_crack_draft_is_committed(patrol):
    before = crack_count()
    no = unique_patrol_no()
    entry, missing = patrol.create_entry({
        "巡查编号": no,
        "巡查路线": "右轮迹",
        "巡查日期": "2026-12-05",
        "发现异常": "右轮迹出现裂缝",
        "负责人": "张工",
    })
    assert missing == []
    assert crack_count() == before + 1
    code = entry["巡查裂缝编号"]
    assert code
    draft = crack_by_code(code)
    assert draft is not None
    assert draft["status"] == "草稿"
    assert draft["负责人"] == "张工"
    assert draft["巡查转办编号"] == no
    assert code in patrol.create_message(entry)


def test_retry_same_patrol_keeps_single_transfer(patrol):
    before_crack = crack_count()
    before_patrol = len(store.rows("patrol"))
    no = unique_patrol_no()
    values = {
        "巡查编号": no,
        "巡查路线": "右轮迹",
        "巡查日期": "2026-12-05",
        "发现异常": "右轮迹出现裂缝",
        "负责人": "张工",
    }
    first, _ = patrol.create_entry(dict(values))
    second, _ = patrol.create_entry(dict(values))
    assert second["id"] == first["id"]
    assert second["巡查裂缝编号"] == first["巡查裂缝编号"]
    assert crack_count() == before_crack + 1
    assert len(store.rows("patrol")) == before_patrol + 1


def test_legacy_patrol_adopts_manual_original_without_rewriting_it(patrol, crack):
    no = unique_patrol_no()
    with store.edit("patrol"):
        rows = store.rows("patrol")
        rows.append({
            "id": max((int(r["id"]) for r in rows), default=0) + 1,
            "巡查编号": no,
            "巡查路线": "旧路",
            "巡查日期": "2026-11-30",
            "发现异常": "路面裂缝",
            "负责人": "老李",
            "附注": "",
            "status": "已确认",
            "pending": True,
            "abnormal": False,
        })
    legacy = patrol_by_no(no)
    assert not legacy.get("巡查裂缝编号")

    manual_no = f"CR-M-{uuid.uuid4().hex[:6]}"
    manual, missing = crack.create_entry({
        "裂缝编号": manual_no,
        "裂缝类型": "横向裂缝",
        "裂缝长度": "2.5m",
        "裂缝宽度": "3mm",
        "负责人": "王徒弟",
        "附注": "同地点同部位手工原件",
        "登记人": "王徒弟",
    })
    assert missing == []

    result, message = patrol.run_action(
        legacy["id"], "补测接续", {"手工原件编号": manual_no, "确认人": "李工"}
    )
    assert result is not None
    assert result["巡查裂缝编号"] == manual_no
    stored = crack_by_code(manual_no)
    # 原始结果和实际登记人不能被巡查改写。
    assert stored["裂缝类型"] == "横向裂缝"
    assert stored["裂缝长度"] == "2.5m"
    assert stored["负责人"] == "王徒弟"
    assert stored["登记人"] == "王徒弟"
    assert stored["转办来源"] == "人工登记"

    # 重复接续仍然只有这一份有效资格。
    again, _ = patrol.run_action(legacy["id"], "补测接续", {"手工原件编号": manual_no})
    assert again["巡查裂缝编号"] == manual_no
    other_no = f"CR-M-{uuid.uuid4().hex[:6]}"
    other, _ = crack.create_entry({
        "裂缝编号": other_no, "裂缝类型": "纵向裂缝",
        "裂缝长度": "1m", "负责人": "另人", "登记人": "另人",
    })
    rejected, message = patrol.run_action(legacy["id"], "补测接续", {"手工原件编号": other_no})
    assert rejected is None


def test_only_adopted_crack_completes_patrol(patrol, crack):
    no = unique_patrol_no()
    with store.edit("patrol"):
        store.rows("patrol").append({
            "id": max((int(r["id"]) for r in store.rows("patrol")), default=0) + 1,
            "巡查编号": no, "巡查路线": "旧路", "巡查日期": "2026-11-30",
            "发现异常": "路面裂缝", "负责人": "老李", "附注": "",
            "status": "已确认", "pending": True, "abnormal": False,
        })
    legacy = patrol_by_no(no)
    manual_no = f"CR-M-{uuid.uuid4().hex[:6]}"
    crack.create_entry({
        "裂缝编号": manual_no, "裂缝类型": "横向裂缝",
        "裂缝长度": "2.5m", "负责人": "王徒弟", "登记人": "王徒弟",
    })
    patrol.run_action(legacy["id"], "补测接续", {"手工原件编号": manual_no})

    unrelated, _ = crack.create_entry({
        "裂缝编号": f"CR-U-{uuid.uuid4().hex[:6]}",
        "裂缝类型": "龟裂", "裂缝长度": "0.5m",
        "负责人": "无关人", "登记人": "无关人",
    })
    crack.run_action(unrelated["id"], "裂缝确认", {"确认人": "无关人"})
    assert patrol_by_no(no)["转办状态"] == "待补测"

    adopted, message = crack.run_action(
        crack_by_code(manual_no)["id"], "裂缝确认",
        {"确认人": "赵工", "裂缝长度": "2.8m"},
    )
    assert adopted is not None
    assert adopted["确认人"] == "赵工"
    assert adopted["负责人"] == "王徒弟"

    refreshed = patrol_by_no(no)
    assert refreshed["转办状态"] == "补测完成"
    assert refreshed["确认人"] == "赵工"
    assert refreshed["补测完成裂缝编号"] == manual_no
    assert refreshed["转办来源"] == "人工原件接续"
    assert refreshed["pending"] is False


def test_dispatch_then_adopt_keeps_single_active_target(patrol, crack):
    with store.edit("patrol"):
        store.rows("patrol").append({
            "id": max((int(r["id"]) for r in store.rows("patrol")), default=0) + 1,
            "巡查编号": unique_patrol_no(), "巡查路线": "旧路", "巡查日期": "2026-11-30",
            "发现异常": "路面裂缝", "负责人": "老李", "附注": "",
            "status": "已确认", "pending": True, "abnormal": False,
        })
    legacy = store.rows("patrol")[-1]
    before = crack_count()
    result, message = patrol.run_action(legacy["id"], "补测接续", {})
    assert result is not None
    assert crack_count() == before + 1
    dispatched_code = result["巡查裂缝编号"]
    dispatched = crack_by_code(dispatched_code)
    assert dispatched["转办来源"] == "巡查补测派发"
    assert dispatched["派发编号"] == dispatched["裂缝编号"]

    manual_no = f"CR-M-{uuid.uuid4().hex[:6]}"
    crack.create_entry({
        "裂缝编号": manual_no, "裂缝类型": "横向裂缝",
        "裂缝长度": "2.5m", "负责人": "手工王", "登记人": "手工王",
    })
    renewed, message = patrol.run_action(legacy["id"], "补测接续", {"手工原件编号": manual_no})
    assert renewed["巡查裂缝编号"] == manual_no
    # 派发草稿让位，同一巡查只保留一份有效补测资格。
    dispatched = crack_by_code(dispatched_code)
    assert dispatched["转办状态"] == "已替换"
    assert dispatched["status"] == "已撤回"
    assert crack_count() == before + 2

