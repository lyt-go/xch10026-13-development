"""剖面图编绘领域服务：跨模块约束 — 编绘依赖地层数据，提交前检查剖面连通性。

成组复测的端点组版本资格、距离核对与审核快照由 app.services.survey_workflow
承载；当剖面已纳入成组复测工作流（关联端点组或动作参数携带组引用）时，
通用动作「提交剖面 / 审核通过」分派到该引擎，否则保持原有通用状态流转。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services.survey_workflow import WorkflowError, workflow
from app.store import store


class ProfileSectionService(BaseModuleService):
    MODULE = "profile_section"
    ENTITY = "剖面资料"
    OPERATION_TERM = "开始编绘"
    ACTION_HOLD = None
    LIST_FIELDS = ["剖面编号", "所属项目", "剖面起点", "剖面终点", "水平比例尺", "垂直比例尺", "编绘人", "备注说明"]
    REQUIRED_FIELDS = ["剖面编号", "所属项目", "剖面起点"]
    STATUS_ORDER = ["待编绘", "编绘中", "已提交", "已审核"]
    ACTION_RULES = {"开始编绘": "编绘中", "提交剖面": "已提交", "审核通过": "已审核"}
    NEGATIVE_ACTIONS = []

    def _in_workflow(self, entry_id: int, params: dict[str, Any]) -> bool:
        if params.get("group_no") or params.get("endpoint_refs") or params.get("adopt_new"):
            return True
        try:
            rows = store.rows("survey_workflow")
            doc = (rows[0] if rows else {}).get("doc", {})
            state = doc.get("profiles", {}).get(str(entry_id))
            return bool(state and (state.get("linked_group_no") or state.get("adoption")))
        except Exception:  # 工作流状态缺失时回退通用流程
            return False

    def run_action(
        self, entry_id: int, action: str, params: dict[str, Any] | None = None
    ) -> tuple[dict[str, Any] | None, str]:
        params = params or {}
        if action in ("提交剖面", "审核通过") and self._in_workflow(entry_id, params):
            if action == "审核通过":
                result = workflow.review_profile(
                    entry_id, {**params, "decision": params.get("decision") or "approve"}
                )
                row = (result.get("profile") or {}).get("row") or store.find(self.MODULE, entry_id)
                return row, result["message"]
            result = workflow.submit_profile(entry_id, params)
            return store.find(self.MODULE, entry_id), result["message"]
        return super().run_action(entry_id, action, params)

    def _check_cross_constraint(
        self, entry: dict[str, Any], action: str, target: str
    ) -> str | None:
        """开始编绘前需确保有地层数据可用。"""
        if action == "开始编绘":
            stratum_rows = store.rows("stratum_layer")
            if not stratum_rows:
                return f"cross_constraint_profile_no_stratum_data"
        if action == "提交剖面":
            bh_rows = store.rows("borehole_record")
            if not any(r.get("status") == "已终孔" for r in bh_rows):
                return f"cross_constraint_profile_no_finalized_borehole"
        return None

    def get_profile_strata_data(self, profile_section_id: int) -> dict[str, Any]:
        """获取剖面关联的地层数据，用于可视化。"""
        entry = self.get_entry(profile_section_id)
        if not entry:
            return {"error": f"剖面 {profile_section_id} 不存在"}
        start = entry.get("剖面起点", "")
        end = entry.get("剖面终点", "")
        # 获取所有已划分的地层数据
        stratum_rows = store.rows("stratum_layer")
        borehole_rows = store.rows("borehole_record")
        profile_data = []
        for bh in borehole_rows:
            bh_id = bh.get("钻孔编号", "")
            strata = [
                {
                    "depth": r.get("层底深度", ""),
                    "soil": r.get("岩土名称", ""),
                    "color": r.get("颜色描述", ""),
                    "inclusions": r.get("包含物", ""),
                    "status": r.get("status", ""),
                }
                for r in stratum_rows if r.get("所属钻孔") == bh_id
            ]
            if strata:
                profile_data.append({
                    "borehole_id": bh_id,
                    "elevation": bh.get("孔口标高", ""),
                    "depth": bh.get("钻孔深度", ""),
                    "strata": strata,
                })
        return {
            "profile_section": entry,
            "start": start,
            "end": end,
            "boreholes_count": len(profile_data),
            "borehole_data": profile_data,
        }