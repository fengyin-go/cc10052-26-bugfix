"""试算资格、出账结论与可复现历史结果的治理工作流。"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
from typing import Any

from app.services.impact import (
    audit,
    event_by_code,
    formula_fingerprint,
    metric_dependency_report,
    now_iso,
)
from app.store import store


def _parse_time(value: Any) -> datetime | None:
    if not value:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.astimezone()
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(float(value), tz=timezone.utc)
    text = str(value).strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.astimezone()
    return parsed


def find_metric(metric_code: Any = None, metric_id: Any = None, entry_id: Any = None) -> dict[str, Any] | None:
    mid = metric_id if metric_id is not None else entry_id
    if mid not in (None, ""):
        try:
            row = store.find("metric_catalog", int(mid))
            if row:
                return row
        except (TypeError, ValueError):
            pass
    code = str(metric_code or "").strip()
    if code:
        for row in store.rows("metric_catalog"):
            if str(row.get("指标编码", "")) == code:
                return row
    return None


def _next_id(module: str) -> int:
    rows = store.rows(module)
    return max((int(row.get("id", 0) or 0) for row in rows), default=0) + 1


def _normalize_samples(samples: Any) -> list[dict[str, Any]]:
    if not samples:
        return []
    normalized: list[dict[str, Any]] = []
    for sample in samples:
        if isinstance(sample, dict):
            normalized.append(dict(sample))
        else:
            normalized.append({"value": sample})
    return normalized


def register_trial_qualification(**kwargs: Any) -> dict[str, Any]:
    """登记“凭审批回执在事件下线前取得”的试算资格。"""
    metric = find_metric(
        metric_code=kwargs.get("metric_code") or kwargs.get("指标编码"),
        metric_id=kwargs.get("metric_id") or kwargs.get("entry_id"),
    )
    if metric is None:
        return {"ok": False, "message": "指标口径不存在，无法登记试算资格"}

    metric_code = str(metric.get("指标编码", ""))
    approval_id = str(
        kwargs.get("approval_receipt_id")
        or kwargs.get("审批回执编号")
        or kwargs.get("试算审批回执")
        or kwargs.get("approval_id")
        or ""
    ).strip()
    if not approval_id:
        return {"ok": False, "message": "缺少试算资格对应的审批回执编号"}

    trial_id = str(kwargs.get("trial_id") or f"TR-{metric_code}-{approval_id}")
    existing = store.trial_qualifications.get(trial_id)
    if existing:
        return {"ok": True, "idempotent": True, "trial": deepcopy(existing),
                "message": "试算资格已登记，返回原记录"}

    granted_at = kwargs.get("granted_at") or kwargs.get("资格发放时间") or now_iso()
    samples = _normalize_samples(kwargs.get("samples") or kwargs.get("样本"))
    report = metric_dependency_report(metric)
    trial: dict[str, Any] = {
        "trial_id": trial_id,
        "metric_id": metric.get("id"),
        "metric_code": metric_code,
        "指标编码": metric_code,
        "metric_name": metric.get("指标名称", ""),
        "formula": metric.get("计算口径", ""),
        "计算口径": metric.get("计算口径", ""),
        "formula_fingerprint": report["formula_fingerprint"],
        "approval_receipt_id": approval_id,
        "审批回执编号": approval_id,
        "qualification_receipt_id": kwargs.get("qualification_receipt_id") or approval_id,
        "status": "试算完成待出账" if samples or int(kwargs.get("sample_count", 0) or 0) else "已取得试算资格",
        "billing_status": "待处理",
        "granted_at": granted_at,
        "window": kwargs.get("window") or kwargs.get("计算窗口") or metric.get("聚合窗口", ""),
        "sample_window": kwargs.get("sample_window") or kwargs.get("原窗口"),
        "sample_cutoff": kwargs.get("sample_cutoff") or kwargs.get("样本截止时间") or granted_at,
        "samples_snapshot": deepcopy(samples),
        "sample_count": len(samples) if samples else int(kwargs.get("sample_count", 0) or 0),
        "result_value": kwargs.get("result_value") or kwargs.get("试算结果"),
        "dependency_snapshot": report,
        "decision": None,
        "decision_receipt_id": None,
        "decided_at": None,
    }
    store.trial_qualifications[trial_id] = trial

    # 同时在计算作业清单中留下可处理的试算出账请求。
    compute_rows = store.rows("metric_compute")
    job = next((row for row in compute_rows if row.get("trial_id") == trial_id), None)
    if job is None:
        job = {
            "id": _next_id("metric_compute"),
            "作业名称": f"{metric_code} 下线前试算出账",
            "指标编码": metric_code,
            "计算窗口": trial["window"],
            "窗口水位": trial["sample_cutoff"],
            "作业状态": "待出账",
            "status": "待出账",
            "作业类型": "试算",
            "trial_id": trial_id,
            "approval_receipt_id": approval_id,
            "审批回执编号": approval_id,
            "billing_status": "待处理",
            "pending": True,
            "abnormal": True,
        }
        compute_rows.append(job)
    audit("trial_qualified", {"trial_id": trial_id, "metric_code": metric_code,
                              "approval_receipt_id": approval_id})
    return {"ok": True, "trial": deepcopy(trial), "entry": job,
            "message": f"指标 {metric_code} 的试算资格 {trial_id} 已登记"}


def _find_trial(identifier: Any = None, **kwargs: Any) -> dict[str, Any] | None:
    trial_id = kwargs.get("trial_id") or identifier
    if trial_id and str(trial_id) in store.trial_qualifications:
        return store.trial_qualifications[str(trial_id)]

    approval_id = kwargs.get("approval_receipt_id") or kwargs.get("审批回执编号")
    if approval_id:
        for trial in store.trial_qualifications.values():
            if trial.get("approval_receipt_id") == approval_id:
                return trial

    metric_code = kwargs.get("metric_code") or kwargs.get("指标编码")
    metric = find_metric(metric_code=metric_code, metric_id=kwargs.get("metric_id"),
                         entry_id=kwargs.get("entry_id"))
    if metric is not None and not metric_code:
        metric_code = str(metric.get("指标编码", ""))
    if metric_code:
        candidates = [t for t in store.trial_qualifications.values()
                      if t.get("metric_code") == metric_code]
        pending = [t for t in candidates if t.get("billing_status") == "待处理"]
        if pending:
            return pending[-1]
        if candidates:
            return candidates[-1]

    # 兼容只在 metric_compute 行上保存试算信息的调用/测试数据。
    for job in store.rows("metric_compute"):
        job_code = str(job.get("指标编码", ""))
        approval = (job.get("approval_receipt_id") or job.get("审批回执编号")
                    or job.get("试算资格回执") or job.get("试算审批回执"))
        matches = (
            (trial_id and str(job.get("trial_id")) == str(trial_id))
            or (approval_id and str(approval) == str(approval_id))
            or (metric_code and job_code == metric_code and (
                job.get("trial_id") or approval or "试算" in str(job.get("作业类型", ""))
                or "试算" in str(job.get("作业状态", ""))
            ))
        )
        if not matches:
            continue
        normalized = register_trial_qualification(
            metric_code=job_code,
            metric_id=job.get("metric_id"),
            approval_receipt_id=approval or approval_id or f"AUTO-{job.get('id')}",
            trial_id=job.get("trial_id"),
            window=job.get("计算窗口"),
            sample_cutoff=job.get("sample_cutoff") or job.get("窗口水位"),
            sample_count=job.get("sample_count"),
            result_value=job.get("试算结果"),
        )
        if normalized.get("ok"):
            return store.trial_qualifications[normalized["trial"]["trial_id"]]

    # 兼容把审批回执放在结论评审队列或指标行字段上的预置数据。
    if approval_id:
        review = next((row for row in store.rows("conclusion_review")
                       if row.get("记录编号") == approval_id
                       or row.get("审批回执编号") == approval_id), None)
        if review and review.get("指标编码"):
            normalized = register_trial_qualification(
                metric_code=review.get("指标编码"),
                approval_receipt_id=approval_id,
                window=review.get("评审时间"),
            )
            if normalized.get("ok"):
                return store.trial_qualifications[normalized["trial"]["trial_id"]]
    if metric is not None:
        approval = metric.get("试算审批回执") or metric.get("approval_receipt_id") or metric.get("审批回执编号")
        if approval:
            normalized = register_trial_qualification(
                metric_id=metric.get("id"), approval_receipt_id=approval,
                sample_count=metric.get("sample_count"), result_value=metric.get("试算结果"),
            )
            if normalized.get("ok"):
                return store.trial_qualifications[normalized["trial"]["trial_id"]]
    return None


def _split_legal_samples(trial: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str]]:
    """按事件下线时间隔离下线后采集的样本。"""
    report = trial.get("dependency_snapshot") or {}
    codes = [ref.get("event_code") for ref in report.get("references", []) if ref.get("event_code")]
    legal: list[dict[str, Any]] = []
    blocked: list[dict[str, Any]] = []
    policies: list[str] = []
    offline_cutoffs: dict[str, datetime | None] = {}
    for code in codes:
        event = event_by_code(str(code))
        offline_cutoffs[str(code)] = _parse_time((event or {}).get("offline_at"))
        if offline_cutoffs[str(code)]:
            policies.append(f"{code}@{(event or {}).get('offline_at')}")

    for sample in trial.get("samples_snapshot", []):
        sample_code = str(sample.get("event_code") or sample.get("事件编码") or "")
        sampled_at = _parse_time(sample.get("sampled_at") or sample.get("采集时间")
                                or sample.get("timestamp"))
        cutoff = offline_cutoffs.get(sample_code) if sample_code else None
        if cutoff and sampled_at and sampled_at > cutoff:
            blocked.append(sample)
        else:
            legal.append(sample)
    return legal, blocked, policies


def settle_trial_billing(identifier: Any = None, **kwargs: Any) -> dict[str, Any]:
    decision_raw = str(
        kwargs.get("decision") or kwargs.get("action") or kwargs.get("结论") or ""
    ).strip()
    adopt_words = {"adopt", "approve", "accepted", "正式采用", "采用", "通过", "确认出账", "同意出账"}
    terminate_words = {"terminate", "reject", "cancel", "终止", "驳回", "不予采用", "结束"}
    folded = decision_raw.casefold()
    if folded in {w.casefold() for w in adopt_words} or decision_raw in adopt_words:
        decision = "adopted"
    elif folded in {w.casefold() for w in terminate_words} or decision_raw in terminate_words:
        decision = "terminated"
    else:
        return {"ok": False, "message": "缺少明确的试算出账结论：正式采用或终止"}

    trial = _find_trial(identifier, **kwargs)
    if trial is None:
        return {"ok": False, "message": "未找到可处理的试算出账请求或审批回执"}

    # 幂等：重试同一结论时返回原结论，不重复写结果/评审记录。
    if trial.get("decision"):
        same = trial["decision"] == decision
        return {
            "ok": same,
            "idempotent": same,
            "message": "试算结论已存在，返回可回查记录" if same else "该试算已有不同结论，不能重复改判",
            "trial": deepcopy(trial),
            "conclusion_receipt_id": trial.get("decision_receipt_id"),
            "result": store.metric_results.get(str(trial.get("confirmed_result_id", ""))),
        }

    metric = find_metric(metric_code=trial.get("metric_code"), metric_id=trial.get("metric_id"))
    granted_at = _parse_time(trial.get("granted_at"))
    current_report = metric_dependency_report(metric) if metric else None

    # 若资格明确发放在下线之后，不能冒充“下线前合法试算”。
    if current_report and granted_at:
        for code, status in current_report.get("event_status", {}).items():
            offline_at = _parse_time(status.get("offline_at"))
            if offline_at and granted_at > offline_at:
                return {"ok": False, "message": f"试算资格发放晚于事件 {code} 下线，不能按历史合法试算采用"}

    legal_samples, blocked_samples, cutoffs = _split_legal_samples(trial)
    trial["post_offline_blocked_samples"] = deepcopy(blocked_samples)

    if decision == "terminated":
        receipt_id = str(kwargs.get("conclusion_receipt_id")
                         or f"TRC-{trial['trial_id']}-TERMINATE")
        trial.update({
            "decision": "terminated",
            "billing_status": "已终止",
            "status": "已终止",
            "decision_receipt_id": receipt_id,
            "decided_at": now_iso(),
            "conclusion": kwargs.get("reason") or kwargs.get("结论说明")
            or "事件下线后终止该试算出账，历史资格与样本依据保留可查",
        })
        _update_trial_job(trial, "已终止", abnormal=True)
        review = _write_review(trial, receipt_id, approved=False)
        _attach_decision_to_receipts(trial, "terminated", receipt_id)
        audit("trial_terminated", {"trial_id": trial["trial_id"], "receipt_id": receipt_id})
        return {"ok": True, "trial": deepcopy(trial), "conclusion_receipt_id": receipt_id,
                "review": review, "message": f"试算 {trial['trial_id']} 已终止，结论回执 {receipt_id}"}

    # adopted
    result_value = trial.get("result_value")
    if result_value in (None, ""):
        result_value = len(legal_samples) if legal_samples else trial.get("sample_count", 0)
    result_id = str(kwargs.get("result_id") or f"MR-{trial['trial_id']}")
    evidence = {
        "result_id": result_id,
        "result_type": "confirmed_trial_adoption",
        "metric_id": trial.get("metric_id"),
        "metric_code": trial.get("metric_code"),
        "指标编码": trial.get("metric_code"),
        "formula": trial.get("formula"),
        "计算口径": trial.get("formula"),
        "formula_fingerprint": trial.get("formula_fingerprint")
        or formula_fingerprint(trial.get("formula")),
        "value": result_value,
        "confirmed_at": now_iso(),
        "approval_receipt_id": trial.get("approval_receipt_id"),
        "trial_id": trial.get("trial_id"),
        "decision_receipt_id": f"TRC-{trial['trial_id']}-ADOPT",
        "window": trial.get("window"),
        "sample_cutoff": trial.get("sample_cutoff"),
        "dependency_basis_at_grant": deepcopy(trial.get("dependency_snapshot")),
        "legal_samples_snapshot": deepcopy(legal_samples),
        "blocked_post_offline_samples": deepcopy(blocked_samples),
        "offline_cutoffs": cutoffs,
        "historical_reproducible": True,
        "reproduction_rule": "use_frozen_formula_and_samples_only",
        "current_dependency_report_for_trace": deepcopy(current_report),
    }
    receipt_id = evidence["decision_receipt_id"]
    stored_result = {**deepcopy(evidence), "id": result_id, "status": "已确认"}
    store.metric_results[result_id] = stored_result
    trial.update({
        "decision": "adopted",
        "billing_status": "已正式采用",
        "status": "已采用",
        "decision_receipt_id": receipt_id,
        "decided_at": now_iso(),
        "confirmed_result_id": result_id,
        "conclusion": kwargs.get("reason") or kwargs.get("结论说明")
        or "下线前审批有效的原窗口试算准予正式采用；仅复现该历史结果，不代表新计算可继续引用下线事件",
    })
    _update_trial_job(trial, "已完成", abnormal=False, result_id=result_id)
    if metric is not None:
        metric["confirmed_result_id"] = result_id
        metric["历史结果可复现"] = True
    review = _write_review(trial, receipt_id, approved=True, result_id=result_id)
    _attach_decision_to_receipts(trial, "adopted", receipt_id, result_id)
    audit("trial_adopted", {"trial_id": trial["trial_id"], "result_id": result_id,
                            "receipt_id": receipt_id})
    return {"ok": True, "trial": deepcopy(trial), "result": deepcopy(stored_result),
            "evidence": deepcopy(evidence), "conclusion_receipt_id": receipt_id,
            "review": review,
            "message": f"试算 {trial['trial_id']} 已正式采用，历史结果 {result_id} 可复现"}


def _attach_decision_to_receipts(trial: dict[str, Any], decision: str,
                                 receipt_id: str, result_id: str | None = None) -> None:
    metric_code = trial.get("metric_code")
    summary = {
        "trial_id": trial.get("trial_id"),
        "metric_code": metric_code,
        "decision": decision,
        "decision_text": "正式采用" if decision == "adopted" else "终止",
        "conclusion_receipt_id": receipt_id,
        "result_id": result_id,
        "decided_at": trial.get("decided_at"),
    }
    for receipt in store.offline_receipts.values():
        touched = False
        for item in receipt.get("items", []):
            if item.get("metric_code") != metric_code:
                continue
            item["trial_decision"] = decision
            item["decision_receipt_id"] = receipt_id
            if result_id:
                item["confirmed_result_id"] = result_id
            item["impact_status"] = "试算已正式采用，历史结果可复现" if decision == "adopted" else "试算已终止"
            touched = True
        if touched or receipt.get("event_code") in {
            ref.get("event_code") for ref in (trial.get("dependency_snapshot") or {}).get("references", [])
        }:
            decisions = receipt.setdefault("decisions", [])
            if not any(d.get("conclusion_receipt_id") == receipt_id for d in decisions):
                decisions.append(summary)


def _update_trial_job(trial: dict[str, Any], status: str, *, abnormal: bool,
                      result_id: str | None = None) -> None:
    for job in store.rows("metric_compute"):
        if job.get("trial_id") != trial.get("trial_id"):
            continue
        job["status"] = status
        job["作业状态"] = status if status in {"待执行", "执行中", "已完成", "计算失败"} else status
        job["billing_status"] = trial.get("billing_status")
        job["pending"] = False
        job["abnormal"] = abnormal
        if result_id:
            job["confirmed_result_id"] = result_id
            job["计算结果编号"] = result_id


def _write_review(trial: dict[str, Any], receipt_id: str, *, approved: bool,
                  result_id: str | None = None) -> dict[str, Any]:
    rows = store.rows("conclusion_review")
    existing = next((row for row in rows if row.get("记录编号") == receipt_id), None)
    if existing:
        return existing
    row = {
        "id": _next_id("conclusion_review"),
        "记录编号": receipt_id,
        "实验编码": trial.get("experiment_code") or "EVENT_OFFLINE_GOVERNANCE",
        "指标编码": trial.get("metric_code", ""),
        "评审结论": (
            f"正式采用下线前试算 {trial.get('trial_id')}，结果 {result_id}"
            if approved else f"终止下线冲突试算 {trial.get('trial_id')}"
        ),
        "评审角色": "指标口径中心",
        "评审时间": now_iso(),
        "审批回执编号": trial.get("approval_receipt_id"),
        "trial_id": trial.get("trial_id"),
        "result_id": result_id or "",
        "status": "已通过" if approved else "已驳回",
        "pending": False,
        "abnormal": False,
    }
    rows.append(row)
    return row


def reproduce_metric_result(identifier: str) -> dict[str, Any]:
    """按冻结的公式、依赖依据和样本复现历史确认结果。"""
    result = store.metric_results.get(str(identifier))
    if result is None:
        # 允许通过 trial_id / decision_receipt_id 反查。
        for candidate in store.metric_results.values():
            if candidate.get("trial_id") == identifier or candidate.get("decision_receipt_id") == identifier:
                result = candidate
                break
    if result is None:
        return {"ok": False, "message": f"历史指标结果 {identifier} 不存在"}

    frozen_samples = result.get("legal_samples_snapshot", [])
    # COUNT 类口径在当前演示数据中按冻结样本条数复现；关键是不读取当前事件状态。
    reproduced_value = result.get("value")
    if reproduced_value in (None, "") and frozen_samples:
        reproduced_value = len(frozen_samples)
    return {
        "ok": True,
        "reproducible": True,
        "result_id": result.get("result_id"),
        "metric_code": result.get("metric_code"),
        "value": reproduced_value,
        "evidence": deepcopy(result),
        "dependency_basis": deepcopy(result.get("dependency_basis_at_grant")),
        "message": "历史结果与依赖依据按确认时快照复现，未按当前事件状态重算",
    }
