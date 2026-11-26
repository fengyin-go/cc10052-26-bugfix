"""面向下线影响回执、试算治理和历史复现的语义化接口。

通用资源动作仍可使用；这些路径给页面和调用方提供可直接追查的固定入口。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.services.event_stream import EventStreamService
from app.services.governance import (
    register_trial_qualification,
    reproduce_metric_result,
    settle_trial_billing,
)
from app.services.metric_catalog import MetricCatalogService

router = APIRouter(prefix="/api", tags=["口径影响治理"])
events = EventStreamService()
metrics = MetricCatalogService()


class TrialQualificationPayload(BaseModel):
    values: dict[str, Any] = Field(default_factory=dict)


class TrialSettlementPayload(BaseModel):
    trial_id: str | None = None
    decision: str | None = None
    values: dict[str, Any] = Field(default_factory=dict)

    def options(self) -> dict[str, Any]:
        return {**self.values, "trial_id": self.trial_id, "decision": self.decision}


@router.get("/receipts/{receipt_id}")
@router.get("/impact-receipts/{receipt_id}")
@router.get("/offline-receipts/{receipt_id}")
def get_receipt(receipt_id: str) -> dict[str, Any]:
    receipt = events.get_impact_receipt(receipt_id)
    if receipt is None:
        raise HTTPException(status_code=404, detail=f"口径影响回执 {receipt_id} 不存在")
    return receipt


@router.get("/event_stream/receipts/list")
def list_receipts(event_code: str | None = None) -> dict[str, Any]:
    items = events.list_impact_receipts(event_code)
    return {"items": items, "total": len(items)}


@router.get("/event_stream/{entry_id}/impact")
@router.get("/event_stream/{entry_id}/affected")
@router.get("/event_stream/{entry_id}/affected-metrics")
@router.get("/event_stream/{entry_id}/offline-preview")
@router.get("/events/{entry_id}/offline-preview")
def offline_preview(entry_id: int) -> dict[str, Any]:
    result = events.preview_offline(entry_id)
    if not result.get("ok"):
        raise HTTPException(status_code=404, detail=result.get("message"))
    return result


@router.post("/event_stream/{entry_id}/offline")
@router.post("/event_stream/{entry_id}/offline-confirm")
def offline_confirm(entry_id: int, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    result = events.offline_event(entry_id, **(payload or {}))
    if not result.get("ok"):
        raise HTTPException(status_code=404, detail=result.get("message"))
    return result


@router.get("/metric_catalog/{entry_id}/dependency-check")
@router.get("/metric_catalog/{entry_id}/detail")
@router.get("/metric_catalog/{entry_id}/dependencies")
def dependency_check(entry_id: int) -> dict[str, Any]:
    result = metrics.check_metric_usable(entry_id)
    if not result.get("ok"):
        raise HTTPException(status_code=404, detail=result.get("message"))
    return result


@router.post("/trials/qualify")
def qualify_trial(payload: TrialQualificationPayload) -> dict[str, Any]:
    result = register_trial_qualification(**payload.values)
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("message"))
    return result


@router.post("/trials/settle")
@router.post("/trials/decision")
@router.post("/trial-billing/settle")
def settle_trial(payload: TrialSettlementPayload) -> dict[str, Any]:
    options = {k: v for k, v in payload.options().items() if v is not None}
    result = settle_trial_billing(**options)
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("message"))
    return result


@router.get("/metric-results/{result_id}/reproduce")
def reproduce_result(result_id: str) -> dict[str, Any]:
    result = reproduce_metric_result(result_id)
    if not result.get("ok"):
        raise HTTPException(status_code=404, detail=result.get("message"))
    return result
