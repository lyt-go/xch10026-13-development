"""成组复测 / 端点组 / 剖面版本资格 专用路由。

路径同时提供主命名与若干别名，便于不同调用方（工作台、场景脚本）接入；
所有业务失败沿用仓库约定返回 HTTP 200 + ``{ok: false, code, message, ...}``，
资源不存在才返回 404（由引擎 WorkflowError 统一转成业务响应）。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Header, Request
from fastapi.responses import JSONResponse

from app.services.survey_workflow import WorkflowError, workflow

router = APIRouter(prefix="/api", tags=["成组复测工作流"])


def workflow_error_handler(_request: Request, exc: WorkflowError) -> JSONResponse:
    # 同时提供嵌套 details 与顶层诊断字段，方便不同调用方按 either 方式读取。
    content: dict[str, Any] = {
        "ok": False,
        "code": exc.code,
        "message": exc.message,
        "details": exc.details,
    }
    for key, value in exc.details.items():
        content.setdefault(key, value)
    return JSONResponse(status_code=200, content=content)


# ---------------------------------------------------------------------------
# 测绘批次与逐点回执
# ---------------------------------------------------------------------------

@router.post("/survey-batches")
@router.post("/survey-batch")
@router.post("/survey_point/batch")
@router.post("/survey_point/batch-submit")
def submit_survey_batch(
    payload: dict[str, Any] = Body(default_factory=dict),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> dict[str, Any]:
    """批量提交成组复测测点（P1/P2/P3…），返回批次与逐点回执。"""
    return workflow.batch_submit(payload, idempotency_key=idempotency_key)


@router.get("/survey-batches")
@router.get("/survey-batch")
@router.get("/survey_point/batches")
def list_survey_batches(
    project: str | None = None,
    point_code: str | None = None,
    status: str | None = None,
) -> dict[str, Any]:
    """测绘列表：保存批次与逐点回执。"""
    return workflow.list_batches(project=project, point_code=point_code, status=status)


@router.get("/survey-batches/{batch_no}")
@router.get("/survey-batch/{batch_no}")
def get_survey_batch(batch_no: str) -> dict[str, Any]:
    return workflow.get_batch(batch_no)


@router.post("/survey-batches/{batch_no}/resubmit")
@router.post("/survey-batches/{batch_no}/points/{point_code}/resubmit")
@router.post("/survey-batch/{batch_no}/resubmit")
def resubmit_batch_point(
    batch_no: str,
    payload: dict[str, Any] = Body(default_factory=dict),
    point_code: str | None = None,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> dict[str, Any]:
    """在原批次只重新提交一个缺项测点（如补齐后的 P3），幂等不重复写入。"""
    code = point_code or payload.get("point_code") or payload.get("code") or ""
    return workflow.resubmit_point(batch_no, str(code), payload, idempotency_key=idempotency_key)


@router.post("/survey-batches/{batch_no}/approve-group")
@router.post("/survey-batch/{batch_no}/approve-group")
def approve_batch_group(batch_no: str, payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    """同一次 P1、P2 改组核定：由批次已验收端点生成新整套端点组。"""
    return workflow.approve_batch_group(batch_no, payload)


@router.get("/survey-receipts")
def list_survey_receipts(
    batch_no: str | None = None,
    point_code: str | None = None,
    project: str | None = None,
    status: str | None = None,
) -> dict[str, Any]:
    return workflow.list_receipts(batch_no=batch_no, point_code=point_code,
                                  project=project, status=status)


@router.get("/survey-receipts/{receipt_no}")
def get_survey_receipt(receipt_no: str) -> dict[str, Any]:
    return workflow.get_receipt(receipt_no)


# ---------------------------------------------------------------------------
# 受理端点组（接件 / 坐标套组）
# ---------------------------------------------------------------------------

@router.post("/endpoint-groups")
@router.post("/endpoint-group")
def register_endpoint_group(payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    """登记一个实际受理的端点组（原接件或新改组），计算并保存整套距离。"""
    return workflow.register_group(payload)


@router.get("/endpoint-groups")
@router.get("/endpoint-group")
def list_endpoint_groups(project: str | None = None) -> dict[str, Any]:
    return workflow.list_groups(project=project)


@router.get("/endpoint-groups/{group_no}")
@router.get("/endpoint-group/{group_no}")
def get_endpoint_group(group_no: str) -> dict[str, Any]:
    return workflow.get_group(group_no)


@router.post("/endpoint-groups/{group_no}/verify")
@router.post("/endpoint-group/{group_no}/verify")
def verify_endpoint_group(group_no: str, payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    """整套端点坐标与距离核对（28 米整套已核对的状态入口）。"""
    return workflow.verify_group(group_no, by=payload.get("by"))


@router.post("/endpoint-groups/{group_no}/deliver")
def mark_group_delivered(group_no: str, payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    """记录端点组（或指定端点）在测绘端的正式交付。"""
    return workflow.mark_group_delivered(group_no, codes=payload.get("point_codes") or payload.get("codes"))


@router.post("/endpoint-groups/{group_no}/endpoints/{point_code}/deliver")
def mark_endpoint_delivered(group_no: str, point_code: str) -> dict[str, Any]:
    """只让组内某个端点生效/交付（构造“新组只生效 P2”一类状态）。"""
    return workflow.mark_group_delivered(group_no, codes=[point_code])


# ---------------------------------------------------------------------------
# 剖面详情关联、版本采用、确认、改图核对、提交与审核
# ---------------------------------------------------------------------------

@router.post("/profile-sections")
def create_profile_workflow(payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    """登记剖面并可直接关联实际受理的端点组。"""
    return workflow.create_profile(payload)


@router.get("/profile-sections/{profile_ref}")
@router.get("/profile_section/{profile_id}/workflow-detail")
def get_profile_workflow(profile_ref: str) -> dict[str, Any]:
    """剖面详情：关联的实际受理端点组、确认、核对、审核快照。"""
    return workflow.profile_detail(profile_ref)


@router.post("/profile-sections/{profile_ref}/link-group")
@router.post("/profile_section/{profile_id}/link-group")
def link_profile_group(profile_ref: str, payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    return workflow.link_group(profile_ref, payload)


@router.post("/profile-sections/{profile_ref}/adopt")
@router.post("/profile-sections/{profile_ref}/adopt-version")
@router.post("/profile_section/{profile_id}/adopt-version")
def adopt_profile_version(profile_ref: str, payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    """剖面编辑从原接件提交采用新版端点组。"""
    return workflow.adopt_version(profile_ref, payload)


@router.post("/profile-sections/{profile_ref}/confirm-endpoint")
@router.post("/profile_section/{profile_id}/confirm-endpoint")
def confirm_profile_endpoint(profile_ref: str, payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    """记录剖面侧收到的单点端点确认（可只确认一个端点以模拟确认丢失）。"""
    return workflow.confirm_endpoint(profile_ref, payload)


@router.post("/profile-sections/{profile_ref}/drawing-distance")
@router.post("/profile_section/{profile_id}/drawing-distance")
def update_profile_drawing_distance(profile_ref: str, payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    """修正图上距离（改图）；改后旧核对结果作废。"""
    return workflow.update_drawing_distance(profile_ref, payload)


@router.post("/profile-sections/{profile_ref}/recheck-distance")
@router.post("/profile_section/{profile_id}/recheck-distance")
def recheck_profile_distance(profile_ref: str, payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    """改图后重新核对距离；通过后该组才具备审核资格。"""
    return workflow.recheck_distance(profile_ref, payload)


@router.post("/profile-sections/{profile_ref}/submit")
@router.post("/profile_section/{profile_id}/submit-version")
def submit_profile_version(profile_ref: str, payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    """提交接口：按该图的版本资格办理（旧组禁用于新剖面、混版拦截）。"""
    return workflow.submit_profile(profile_ref, payload)


@router.post("/profile-sections/{profile_ref}/review")
@router.post("/profile-sections/{profile_ref}/approve")
@router.post("/profile_section/{profile_id}/review")
@router.post("/profile_section/{profile_id}/approve")
def review_profile(profile_ref: str, payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    """审核接口：找回同组两点或明确缺同组确认；按版本资格批准并保存坐标/距离快照。"""
    return workflow.review_profile(profile_ref, payload)
