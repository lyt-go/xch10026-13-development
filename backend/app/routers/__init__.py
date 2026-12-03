"""业务路由汇总：成组复测专用路由优先注册，通用资源路由兜底。

ROUTERS 保持“路由模块”列表约定，每个模块暴露 ``router``（APIRouter）。
专用模块必须排在通用 resource 之前，避免 /api/survey-batches 等单段路径
被通用 /{module} 分派抢先匹配。
"""
from __future__ import annotations

from app.routers import resource, survey_workflow

ROUTERS = [survey_workflow, resource]
