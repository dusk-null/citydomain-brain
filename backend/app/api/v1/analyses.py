"""分析任务创建接口。POST /analyses 只创建任务并立即返回，绝不同步执行 GIS 分析。"""

from __future__ import annotations

from fastapi import APIRouter, Request, status

from app.api.deps import container_of
from app.core.responses import ok
from app.schemas.task import AnalysisCreateRequest

router = APIRouter(prefix="/analyses", tags=["analyses"])


@router.post("", status_code=status.HTTP_202_ACCEPTED)
def create_analysis(req: AnalysisCreateRequest, request: Request) -> dict:
    container = container_of(request)
    analysis_config = {name: item.model_dump() for name, item in req.analysis_config.items()}
    task = container.task_service.create_task(
        session_id=req.session_id,
        region_id=req.region.region_id,
        application_type=req.application_type,
        user_prompt=req.user_prompt,
        analysis_config=analysis_config,
        parsed_parameters=req.parsed_parameters,
        data_mode=req.data_mode,
    )
    return ok(
        request,
        {
            "taskId": task.taskId,
            "status": task.status.value,
            "createdAt": task.createdAt,
            "sessionId": task.sessionId,
            "requestedDataMode": task.requestedDataMode.value,
            "progress": None,
        },
    )
