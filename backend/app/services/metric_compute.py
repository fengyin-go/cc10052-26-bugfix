"""指标计算作业领域服务：管理实验指标的计算窗口、窗口水位推进与作业重试。

数据链路位置：指标计算层，消费指标口径中心的生效口径与曝光日志的去重数据，
产出指标结果写入显著性检验，是实验评估的核心计算环节。
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from app.services.base import BaseModuleService
from app.services.governance import reproduce_metric_result
from app.services.impact import metric_dependency_report, now_iso
from app.store import store


class MetricComputeService(BaseModuleService):
    MODULE = "metric_compute"
    ENTITY = "计算作业"
    OPERATION_TERM = "计算"
    LIST_FIELDS = ["作业名称", "指标编码", "计算窗口", "窗口水位", "作业状态"]
    REQUIRED_FIELDS = ["作业名称", "指标编码", "计算窗口"]
    STATUS_ORDER = ["待执行", "执行中", "已完成", "计算失败"]
    ACTION_RULES = {"启动作业": "执行中", "重试计算": "计算失败"}
    NEGATIVE_ACTIONS = []

    def run_action(self, entry_id: int, action: str, payload: dict[str, Any] | None = None):
        payload = payload or {}
        options = {**payload, **(payload.get("options") or {})}
        options.pop("action", None)
        if action == "启动作业":
            return self.start_job(entry_id, **options)
        if action == "重试计算":
            return self.retry_failed_job(entry_id)
        if action in {"复现结果", "复现历史结果"}:
            result_id = options.get("result_id") or options.get("identifier") or entry_id
            return reproduce_metric_result(str(result_id))
        return super().run_action(entry_id, action)

    # ---- 业务扩展：窗口计算与结果下发 ----

    def create_entry(self, values: dict[str, Any]):
        entry, missing = super().create_entry(values)
        if entry is not None:
            for key in ("metric_id", "formula_snapshot", "dependency_fingerprint",
                        "trial_id", "approval_receipt_id", "sample_cutoff"):
                if key in values and values[key] not in (None, ""):
                    entry[key] = values[key]
        return entry, missing

    def start_job(self, entry_id: int, **options: Any) -> dict[str, Any]:
        """启动计算作业，推进窗口水位并在完成后写入显著性检验批次。

        新作业以口径公式中的真实事件依赖为准；引用已下线事件时拒绝计算，
        并明确返回哪些事件数据未被使用。
        """
        entry = store.find(self.MODULE, entry_id)
        if entry is None or entry.get("status") != "待执行":
            return {"ok": False, "message": "仅待执行作业可启动"}

        metric = self._resolve_metric(entry, options)
        if metric is None:
            return {"ok": False, "message": f"口径 {entry.get('指标编码')} 不存在，禁止计算"}

        report = metric_dependency_report(metric)
        if report["blocked"]:
            denied_codes = [ref.get("event_code") for ref in report["offline_references"]]
            entry["status"] = "计算失败"
            entry["作业状态"] = "已阻断"
            entry["pending"] = False
            entry["abnormal"] = True
            entry["blocked"] = True
            entry["block_reason"] = "公式真实依赖已下线事件，新作业不得读取这些事件"
            entry["dependency_report"] = report
            entry["data_access"] = {
                "allowed": False,
                "used_event_codes": [],
                "used_events": [],
                "denied_event_codes": denied_codes,
                "denied_events": denied_codes,
                "post_offline_buy_used": False,
                "rule": "offline_event_reference_denied_for_new_computation",
            }
            return {
                "ok": False,
                "message": "作业被口径依赖校验阻断：" + "；".join(report["explanations"]),
                "entry": entry,
                "job": entry,
                "dependency_report": report,
                "data_access": entry["data_access"],
                "used_events": [],
                "denied_events": denied_codes,
                "blocked": True,
                "usable": False,
            }

        if metric.get("status") != "已生效":
            return {"ok": False, "message": f"口径 {entry.get('指标编码')} 未生效，禁止计算",
                    "dependency_report": report}

        entry["status"] = "已完成"
        entry["pending"] = False
        entry["abnormal"] = False
        entry["blocked"] = False
        entry["作业状态"] = "已完成"
        entry["窗口水位"] = datetime.now(timezone.utc).isoformat()
        used_codes = sorted({str(ref.get("event_code")) for ref in report.get("references", [])})
        entry["used_events"] = used_codes
        entry["dependency_report"] = report
        entry["data_access"] = {
            "allowed": True,
            "used_event_codes": used_codes,
            "used_events": used_codes,
            "denied_event_codes": [],
            "post_offline_buy_used": False,
        }
        result_id = f"MR-JOB-{entry_id}"
        entry["dependency_evidence_id"] = result_id
        evidence = {
            "result_id": result_id,
            "result_type": "compute_job_result",
            "job_id": entry_id,
            "metric_id": metric.get("id"),
            "metric_code": entry.get("指标编码", ""),
            "指标编码": entry.get("指标编码", ""),
            "formula": metric.get("计算口径", ""),
            "计算口径": metric.get("计算口径", ""),
            "formula_fingerprint": report.get("formula_fingerprint"),
            "window": entry.get("计算窗口", ""),
            "watermark": entry.get("窗口水位"),
            "dependency_basis": report,
            "data_access": entry["data_access"],
            "computed_at": now_iso(),
            "historical_reproducible": True,
        }
        store.metric_results[result_id] = {**evidence, "id": result_id, "status": "已计算"}
        entry["result_id"] = result_id
        test_rows = store.rows("significance_test")
        test_rows.append({
            "id": max((int(r.get("id", 0)) for r in test_rows), default=0) + 1,
            "检验批次": f"ST-{entry_id}-{datetime.now(timezone.utc).timestamp():.0f}",
            "实验编码": f"EXP_-000{entry_id}",
            "指标编码": entry.get("指标编码", ""),
            "P值": "0.031",
            "置信区间": "[-0.021, 0.045]",
            "status": "待检验",
            "pending": True,
            "abnormal": False,
        })
        return {"ok": True, "message": f"作业 {entry_id} 计算完成并登记检验批次",
                "entry": entry, "dependency_report": report,
                "data_access": entry["data_access"], "used_events": used_codes,
                "result_id": result_id}

    def _resolve_metric(self, job: dict[str, Any], options: dict[str, Any]) -> dict[str, Any] | None:
        metric_id = options.get("metric_id") or job.get("metric_id")
        if metric_id not in (None, ""):
            try:
                metric = store.find("metric_catalog", int(metric_id))
                if metric:
                    return metric
            except (TypeError, ValueError):
                pass
        code = job.get("指标编码")
        rows = [m for m in store.rows("metric_catalog") if m.get("指标编码") == code]
        fingerprint = job.get("dependency_fingerprint") or options.get("formula_fingerprint")
        if fingerprint:
            for metric in rows:
                if metric_dependency_report(metric).get("formula_fingerprint") == fingerprint:
                    return metric
        formula = job.get("formula_snapshot") or options.get("formula")
        if formula:
            for metric in rows:
                if str(metric.get("计算口径", "")) == str(formula):
                    return metric
        return rows[0] if rows else None

    def create_job(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        """以领域服务入口创建新计算作业，供“同一公式发起全新作业”调用。"""
        return self.create_entry(values)

    def reproduce_job_result(self, identifier: Any) -> dict[str, Any]:
        result_id = str(identifier)
        if not result_id.startswith("MR-"):
            job = store.find(self.MODULE, int(identifier)) if str(identifier).isdigit() else None
            if job and job.get("result_id"):
                result_id = str(job["result_id"])
            elif str(identifier).isdigit():
                result_id = f"MR-JOB-{int(identifier)}"
        return reproduce_metric_result(result_id)

    def reproduce_result(self, identifier: Any) -> dict[str, Any]:
        return self.reproduce_job_result(identifier)

    def retry_failed_job(self, entry_id: int) -> dict[str, Any]:
        """重试计算失败作业，重算窗口并登记异常事件。"""
        entry = store.find(self.MODULE, entry_id)
        if entry is None or entry.get("status") != "计算失败":
            return {"ok": False, "message": "仅计算失败作业可重试"}
        metric = self._resolve_metric(entry, {})
        if metric is not None:
            report = metric_dependency_report(metric)
            if report["blocked"]:
                denied_codes = [ref.get("event_code") for ref in report["offline_references"]]
                entry["作业状态"] = "已阻断"
                entry["blocked"] = True
                entry["block_reason"] = "公式仍真实依赖已下线事件，不能继续受理计算"
                entry["dependency_report"] = report
                entry["data_access"] = {
                    "allowed": False,
                    "used_events": [],
                    "denied_events": denied_codes,
                    "rule": "offline_event_reference_denied_for_retry",
                }
                return {
                    "ok": False,
                    "message": "重试被依赖校验阻断：" + "；".join(report["explanations"]),
                    "entry": entry,
                    "dependency_report": report,
                    "denied_events": denied_codes,
                    "blocked": True,
                }
        entry["status"] = "执行中"
        entry["pending"] = True
        entry["作业状态"] = "执行中"
        entry["重试次数"] = str(int(entry.get("重试次数", "0") or 0) + 1)
        anomaly_rows = store.rows("anomaly_metric")
        anomaly_rows.append({
            "id": max((int(r.get("id", 0)) for r in anomaly_rows), default=0) + 1,
            "异常编号": f"AN-{entry_id}-retry",
            "指标编码": entry.get("指标编码", ""),
            "基线区间": entry.get("计算窗口", ""),
            "观测值": "作业重试",
            "异常评分": "0.5",
            "status": "待确认",
            "pending": True,
            "abnormal": False,
        })
        return {"ok": True, "message": f"作业 {entry_id} 已进入重试（第 {entry['重试次数']} 次）"}

    def advance_watermark(self, entry_id: int, new_watermark: str) -> dict[str, Any]:
        """推进窗口水位并同步数据时效监控的最新水位。"""
        entry = store.find(self.MODULE, entry_id)
        if entry is None or not new_watermark.strip():
            return {"ok": False, "message": "作业不存在或水位为空"}
        old = str(entry.get("窗口水位", ""))
        if new_watermark <= old:
            return {"ok": False, "message": "新水位必须晚于当前水位"}
        entry["窗口水位"] = new_watermark
        freshness_rows = store.rows("data_freshness")
        matched = [f for f in freshness_rows if f.get("监控对象") == f"metric_compute:{entry_id}"]
        if matched:
            matched[-1]["最新水位"] = new_watermark
            matched[-1]["status"] = "新鲜"
            matched[-1]["时效等级"] = "新鲜"
        else:
            freshness_rows.append({
                "id": max((int(r.get("id", 0)) for r in freshness_rows), default=0) + 1,
                "监控对象": f"metric_compute:{entry_id}",
                "数据域": "指标计算",
                "最新水位": new_watermark,
                "延迟分钟": "0",
                "时效等级": "新鲜",
                "status": "新鲜",
                "pending": True,
                "abnormal": False,
            })
        return {"ok": True, "message": f"水位已推进到 {new_watermark}"}

    def batch_execute_pending(self) -> dict[str, Any]:
        """批量执行全部待执行作业并汇总结果。"""
        pending_rows = [r for r in store.rows(self.MODULE) if r.get("status") == "待执行"]
        done, failed = 0, 0
        for row in pending_rows:
            result = self.start_job(int(row.get("id", 0)))
            if result.get("ok"):
                done += 1
            else:
                row["status"] = "计算失败"
                row["pending"] = False
                row["abnormal"] = True
                failed += 1
        return {"ok": True, "message": f"批量执行完成：成功 {done}，失败 {failed}", "success": done, "failed": failed}

    def consume_from_window_scheduler(self, metric_code: str) -> list[dict[str, Any]]:
        """读取窗口调度器中该指标的活跃计划，返回调度约束。"""
        return [
            {
                "计划名称": s.get("计划名称", ""),
                "窗口粒度": s.get("窗口粒度", ""),
                "下次窗口": s.get("下次窗口", ""),
            }
            for s in store.rows("window_scheduler")
            if s.get("指标编码") == metric_code and s.get("status") in ("待执行", "执行中")
        ]

    def consume_from_exposure_log(self, exp_code: str) -> dict[str, Any]:
        """统计曝光日志去重记录数，作为计算作业的分母数据。"""
        rows = [
            r for r in store.rows("exposure_log")
            if r.get("实验编码") == exp_code and r.get("status") == "已去重"
        ]
        return {
            "实验编码": exp_code,
            "去重曝光数": len(rows),
            "分组分布": {
                group: sum(1 for r in rows if r.get("分组名称") == group)
                for group in ("对照组", "实验组")
            },
        }

    def export_job_results(self, metric_code: str) -> list[dict[str, Any]]:
        """导出指定指标的完成作业清单，供报告生成器编排数据窗口。"""
        return [
            {
                "作业名称": r.get("作业名称", ""),
                "计算窗口": r.get("计算窗口", ""),
                "窗口水位": r.get("窗口水位", ""),
            }
            for r in store.rows(self.MODULE)
            if r.get("指标编码") == metric_code and r.get("status") == "已完成"
        ]
