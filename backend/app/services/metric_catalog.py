"""指标口径中心领域服务：管理实验指标的计算口径、聚合窗口、版本生效与废弃。

数据链路位置：口径治理层，是指标计算作业的唯一口径来源，负责把生效口径
下发给计算作业与指标查询服务，并阻断对已废弃口径的引用。
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from app.services.base import BaseModuleService
from app.services.governance import (
    register_trial_qualification,
    settle_trial_billing,
)
from app.services.impact import event_by_code, extract_event_references, metric_dependency_report
from app.store import store


class MetricCatalogService(BaseModuleService):
    MODULE = "metric_catalog"
    ENTITY = "指标定义"
    OPERATION_TERM = "聚合"
    LIST_FIELDS = ["指标编码", "指标名称", "计算口径", "聚合窗口", "口径版本"]
    REQUIRED_FIELDS = ["指标编码", "指标名称", "计算口径"]
    STATUS_ORDER = ["草稿", "已生效", "已废弃"]
    ACTION_RULES = {"生效口径": "已生效", "废弃口径": "已废弃"}
    NEGATIVE_ACTIONS = []

    def run_action(self, entry_id: int, action: str, payload: dict[str, Any] | None = None):
        payload = payload or {}
        options = {**payload, **(payload.get("options") or {})}
        options.pop("action", None)
        if action == "生效口径":
            return self.activate_metric(entry_id, **options)
        if action == "废弃口径":
            return self.deprecate_metric(entry_id)
        if action in {"核查可用性", "核查口径", "检查依赖", "依赖核查", "指标明细"}:
            return self.check_metric_usable(entry_id)
        if action in {"确认仍可用", "恢复可用", "恢复口径"}:
            return self.restore_if_usable(entry_id)
        if action in {"登记试算资格", "登记审批回执", "发放试算资格"}:
            return register_trial_qualification(metric_id=entry_id, **options)
        if action in {"处理试算出账", "正式采用试算", "终止试算", "正式采用", "终止"}:
            decision = options.get("decision") or (
                "adopt" if action in {"正式采用试算", "正式采用"} else
                "terminate" if action in {"终止试算", "终止"} else None
            )
            return settle_trial_billing(metric_id=entry_id, decision=decision, **options)
        if action == "新版本口径":
            return self.new_version(entry_id, str(options.get("new_formula") or options.get("计算口径") or ""))
        return super().run_action(entry_id, action)

    # ---- 业务扩展：口径治理与版本下发 ----

    def _find_metric(self, identifier: Any) -> dict[str, Any] | None:
        try:
            row = store.find(self.MODULE, int(identifier))
            if row:
                return row
        except (TypeError, ValueError):
            pass
        code = str(identifier or "").strip()
        if not code:
            return None
        return next((m for m in store.rows(self.MODULE) if str(m.get("指标编码", "")) == code), None)

    def list_entries(self, **kwargs: Any):
        items, total = super().list_entries(**kwargs)
        for entry in items:
            report = metric_dependency_report(entry)
            entry["dependency_report"] = report
            entry["dependencies"] = report
            entry["usable_for_new_compute"] = report["usable_for_new_compute"]
        return items, total

    def get_entry(self, entry_id: int) -> dict[str, Any] | None:
        entry = super().get_entry(entry_id)
        if entry is not None:
            report = metric_dependency_report(entry)
            entry["dependency_report"] = report
            entry["dependencies"] = report
            entry["公式依赖位置"] = [ref.get("location") for ref in report.get("offline_references", [])]
        return entry

    def activate_metric(self, entry_id: int, **options: Any) -> dict[str, Any]:
        """生效指标口径并自动创建指标计算作业。

        生效前以指标行内公式的真实事件引用为准；引用已下线事件的口径不能
        进入新生效状态，也不能借强制参数绕过。
        """
        entry = self._find_metric(entry_id)
        if entry is None:
            return {"ok": False, "message": "口径不存在"}
        report = metric_dependency_report(entry)
        if report["blocked"]:
            entry["pending"] = True
            entry["abnormal"] = True
            entry["口径可用性"] = "阻断生效：" + "；".join(report["explanations"])
            entry["usable_for_new_compute"] = False
            return {
                "ok": False,
                "message": "口径公式真实依赖已下线事件，不能生效或受理新计算："
                + "；".join(report["explanations"]),
                "entry": entry,
                "dependency_report": report,
                "dependencies": report,
                "blocked_references": report["offline_references"],
                "offline_references": report["offline_references"],
                "blocked": True,
                "usable": False,
                "usable_for_new_compute": False,
            }

        if entry.get("status") == "已生效":
            return {"ok": True, "idempotent": True, "entry": entry,
                    "dependency_report": report,
                    "message": f"口径 {entry.get('指标编码')} 已是生效状态，依赖核查通过"}
        reconciled_offline = bool(
            entry.get("offline_residual")
            or entry.get("impact_receipt_id")
            or entry.get("下线影响回执")
            or entry.get("pre_offline_status")
        )
        if entry.get("status") == "已废弃" and not reconciled_offline:
            return {"ok": False, "message": "普通废弃口径需创建新版本后再生效"}
        if entry.get("status") not in ("草稿", "已废弃"):
            return {"ok": False, "message": "仅草稿或经下线核查的口径可生效"}

        entry["status"] = "已生效"
        entry["pending"] = False
        entry["abnormal"] = False
        entry["下线残留"] = "否"
        entry["offline_residual"] = False
        entry["口径可用性"] = "可用于新计算"
        entry["usable_for_new_compute"] = True
        entry["dependency_report"] = report
        compute_rows = store.rows("metric_compute")
        job = {
            "id": max((int(r.get("id", 0)) for r in compute_rows), default=0) + 1,
            "作业名称": f"{entry.get('指标名称', '指标')}日作业",
            "指标编码": entry.get("指标编码", ""),
            "metric_id": entry.get("id"),
            "metric_version": entry.get("口径版本", ""),
            "formula_snapshot": entry.get("计算口径", ""),
            "计算窗口": entry.get("聚合窗口", "日窗口"),
            "窗口水位": datetime.now(timezone.utc).isoformat(),
            "作业状态": "待执行",
            "status": "待执行",
            "pending": True,
            "abnormal": False,
            "dependency_fingerprint": report["formula_fingerprint"],
        }
        compute_rows.append(job)
        return {"ok": True, "message": f"口径 {entry.get('指标编码')} 已生效并创建计算作业",
                "entry": entry, "job": job, "dependency_report": report}

    def check_metric_usable(self, entry_id: int) -> dict[str, Any]:
        """核查公式是否真实依赖下线事件，并给出可追查的位置和回执。"""
        entry = self._find_metric(entry_id)
        if entry is None:
            return {"ok": False, "message": "口径不存在"}
        report = metric_dependency_report(entry)
        entry["公式依赖位置"] = [ref.get("location") for ref in report.get("offline_references", [])]
        entry["下线引用"] = report.get("offline_references", [])
        entry["依赖下线事件"] = [ref.get("event_code") for ref in report.get("offline_references", [])]
        entry["usable_for_new_compute"] = report["usable_for_new_compute"]
        entry["dependency_report"] = report
        receipt_id = entry.get("impact_receipt_id") or entry.get("下线影响回执")
        receipt = store.offline_receipts.get(str(receipt_id)) if receipt_id else None
        trials = [t for t in store.trial_qualifications.values()
                  if t.get("metric_code") == entry.get("指标编码")]
        results = [r for r in store.metric_results.values()
                   if r.get("metric_code") == entry.get("指标编码")]
        payload = {
            "ok": True,
            "entry": entry,
            "dependency_report": report,
            "dependencies": report,
            "blocked": report["blocked"],
            "usable": report["usable_for_new_compute"],
            "usable_for_new_compute": report["usable_for_new_compute"],
            "receipt": receipt,
            "receipt_id": receipt_id,
            "trials": trials,
            "historical_results": results,
            "can_restore": report["usable_for_new_compute"] and entry.get("status") == "已废弃",
            "message": (
                "口径未真实引用下线事件，可用于新计算"
                if report["usable_for_new_compute"]
                else "口径在以下位置真实依赖下线事件，禁止新计算：" + "；".join(report["explanations"])
            ),
        }
        return payload

    def restore_if_usable(self, entry_id: int) -> dict[str, Any]:
        """操作员核查后，仅当当前公式不再真实依赖下线事件时恢复可用。"""
        entry = self._find_metric(entry_id)
        if entry is None:
            return {"ok": False, "message": "口径不存在"}
        report = metric_dependency_report(entry)
        if report["blocked"]:
            return {"ok": False, "entry": entry, "dependency_report": report,
                    "message": "公式仍真实依赖下线事件，不能标记为可用"}
        previous = entry.get("pre_offline_status")
        entry["下线残留"] = "否"
        entry["offline_residual"] = False
        entry["口径可用性"] = "核查后可用于新计算"
        entry["usable_for_new_compute"] = True
        if entry.get("status") == "已废弃":
            entry["status"] = "已生效" if previous in (None, "", "已生效") else previous
        entry["pending"] = entry.get("status") == "草稿"
        return {"ok": True, "entry": entry, "dependency_report": report,
                "message": "核查通过：仅同前缀或备注相同不构成依赖，口径已恢复可用"}

    def deprecate_metric(self, entry_id: int) -> dict[str, Any]:
        """废弃指标口径并联动下线引用该口径的查询接口。"""
        entry = self._find_metric(entry_id)
        if entry is None:
            return {"ok": False, "message": "口径不存在"}
        metric_code = str(entry.get("指标编码", ""))
        entry["status"] = "已废弃"
        entry["pending"] = False
        api_rows = [
            a for a in store.rows("metric_api")
            if a.get("指标编码") == metric_code and a.get("status") == "已上线"
        ]
        for api in api_rows:
            api["status"] = "已下线"
            api["pending"] = False
        return {"ok": True, "message": f"口径已废弃，联动下线 {len(api_rows)} 个查询接口"}

    def new_version(self, entry_id: int, new_formula: str) -> dict[str, Any]:
        """基于当前口径升版本，保留历史版本供追溯。"""
        entry = store.find(self.MODULE, entry_id)
        if entry is None or not new_formula.strip():
            return {"ok": False, "message": "口径不存在或新公式为空"}
        old_version = str(entry.get("口径版本", "v1"))
        version_num = int(old_version.lstrip("v")) if old_version.lstrip("v").isdigit() else 1
        rows = store.rows(self.MODULE)
        rows.append({
            "id": max((int(r.get("id", 0)) for r in rows), default=0) + 1,
            "指标编码": entry.get("指标编码", ""),
            "指标名称": entry.get("指标名称", ""),
            "计算口径": new_formula,
            "聚合窗口": entry.get("聚合窗口", "日窗口"),
            "口径版本": f"v{version_num + 1}",
            "status": "草稿",
            "pending": True,
            "abnormal": False,
        })
        entry["status"] = "已废弃"
        entry["pending"] = False
        return {"ok": True, "message": f"新版本 v{version_num + 1} 已创建，旧版本 {old_version} 归档"}

    def check_dependencies(self, entry_id: int) -> dict[str, Any]:
        return self.check_metric_usable(entry_id)

    def verify_formula_dependencies(self, entry_id: int) -> dict[str, Any]:
        return self.check_metric_usable(entry_id)

    def get_impact_receipt(self, receipt_id: str) -> dict[str, Any] | None:
        return store.offline_receipts.get(str(receipt_id))

    def consume_from_event_stream(self) -> list[dict[str, Any]]:
        """读取事件接入层已验证事件，生成口径候选建议。"""
        suggestions = []
        for evt in store.rows("event_stream"):
            if evt.get("status") != "已验证":
                continue
            code = str(evt.get("事件编码", ""))
            if not code:
                continue
            suggestions.append({
                "建议指标编码": f"M-{code}",
                "建议口径": f"count({code})/曝光量",
                "来源事件": evt.get("事件名称", ""),
            })
        return suggestions

    def produce_to_window_scheduler(self, entry_id: int) -> dict[str, Any]:
        """把生效口径注册到窗口调度器，建立滚动计算计划。"""
        entry = store.find(self.MODULE, entry_id)
        if entry is None or entry.get("status") != "已生效":
            return {"ok": False, "message": "仅生效口径可注册调度"}
        scheduler_rows = store.rows("window_scheduler")
        scheduler_rows.append({
            "id": max((int(r.get("id", 0)) for r in scheduler_rows), default=0) + 1,
            "计划名称": f"{entry.get('指标名称', '指标')}滚动计划",
            "指标编码": entry.get("指标编码", ""),
            "窗口粒度": entry.get("聚合窗口", "日窗口"),
            "下次窗口": datetime.now(timezone.utc).isoformat(),
            "上次状态": "待执行",
            "status": "待执行",
            "pending": True,
            "abnormal": False,
        })
        return {"ok": True, "message": f"调度计划已创建（{entry.get('聚合窗口', '日窗口')}）"}

    def list_effective_metrics(self) -> list[dict[str, Any]]:
        """列出全部生效口径，供指标查询服务上线接口引用。"""
        return [
            {
                "指标编码": r.get("指标编码", ""),
                "指标名称": r.get("指标名称", ""),
                "计算口径": r.get("计算口径", ""),
                "口径版本": r.get("口径版本", ""),
            }
            for r in store.rows(self.MODULE) if r.get("status") == "已生效"
        ]

    def check_formula_usage(self, formula_keyword: str) -> list[dict[str, Any]]:
        """检索公式中完整引用指定事件/ token 的口径。

        这里不使用裸子串，因此检索 ``buy`` 不会把仅引用 ``buy_extra``
        的口径当作依赖；返回结果同时携带真实引用位置。
        """
        keyword = formula_keyword.strip()
        if not keyword:
            return []
        is_event_code = event_by_code(keyword) is not None
        results = []
        for row in store.rows(self.MODULE):
            refs = extract_event_references(row.get("计算口径", ""), keyword)
            if refs:
                results.append({
                    "指标编码": row.get("指标编码", ""),
                    "计算口径": row.get("计算口径", ""),
                    "状态": row.get("status", ""),
                    "status": row.get("status", ""),
                    "match_type": "event_reference",
                    "references": refs,
                    "实际引用": refs,
                })
            elif not is_event_code and keyword in str(row.get("计算口径", "")):
                # 对函数名等非事件关键字保留文本检索；事件短编码不允许裸子串命中。
                results.append({
                    "指标编码": row.get("指标编码", ""),
                    "计算口径": row.get("计算口径", ""),
                    "状态": row.get("status", ""),
                    "status": row.get("status", ""),
                    "match_type": "text_only",
                    "references": [],
                })
        return results
