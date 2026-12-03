"""测绘布点领域服务：跨模块约束 — 布点以项目为前提，坐标数据联动钻孔定位。

成组复测能力（批次/逐点回执/幂等补测）见 app.services.survey_workflow，
并在此处把通用登记接口对 ``points`` 批量载荷的请求分派到工作流引擎。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services.survey_workflow import workflow
from app.store import store


class SurveyPointService(BaseModuleService):
    MODULE = "survey_point"
    ENTITY = "测点档案"
    OPERATION_TERM = "确认测点"
    ACTION_HOLD = None
    LIST_FIELDS = ["测点编号", "所属项目", "坐标X", "坐标Y", "高程", "测点类型", "布设人", "备注说明"]
    REQUIRED_FIELDS = ["测点编号", "所属项目", "坐标X"]
    STATUS_ORDER = ["待布设", "已布设", "已复测", "已废弃"]
    ACTION_RULES = {"确认测点": "已布设", "复测坐标": "已复测", "废弃测点": "已废弃"}
    NEGATIVE_ACTIONS = []

    @staticmethod
    def _is_batch_payload(values: dict[str, Any]) -> bool:
        if values.get("batch_submit") or values.get("成组复测"):
            return True
        for key in ("points", "items", "测点", "测点列表", "point_list", "measurements", "records"):
            candidate = values.get(key)
            if isinstance(candidate, list) and candidate and all(isinstance(it, dict) for it in candidate):
                return True
        return False

    def create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        """通用登记接口兼容成组批量提交：载荷含测点列表时走批次工作流。

        业务规则失败抛 WorkflowError，由全局异常处理器转成 {ok:false, code, message}。
        """
        if isinstance(values, dict) and self._is_batch_payload(values):
            result = workflow.batch_submit(values)
            return result, []
        return super().create_entry(values)

    def _check_cross_constraint(
        self, entry: dict[str, Any], action: str, target: str
    ) -> str | None:
        """确认测点前需所属项目已立项。"""
        if action == "确认测点":
            project_name = entry.get("所属项目", "")
            proj_rows = store.rows("project_register")
            proj = next((r for r in proj_rows if r.get("项目名称") == project_name), None)
            if not proj:
                return f"cross_constraint_survey_point_{project_name}_project_not_found"
            if proj.get("status") == "待立项":
                return f"cross_constraint_survey_point_{project_name}_project_not_approved"
        return None

    def compute_survey_network(self, project_name: str) -> dict[str, Any]:
        """计算测绘点网数据，供看板可视化。"""
        rows = store.rows(self.MODULE)
        points = [
            {"id": r.get("测点编号"), "x": r.get("坐标X"), "y": r.get("坐标Y"),
             "elevation": r.get("高程"), "type": r.get("测点类型"), "status": r.get("status")}
            for r in rows if r.get("所属项目") == project_name
        ]
        return {
            "project": project_name,
            "total_points": len(points),
            "active_points": sum(1 for p in points if p["status"] not in ("已废弃",)),
            "points": points,
        }