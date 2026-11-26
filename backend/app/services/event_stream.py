"""事件接入领域服务：管理业务埋点事件的定义、验证、下线与上报量接入。

数据链路位置：数据接入层，是实验评估数据流入平台的第一入口，负责把已验证事件
的上报数据写入曝光日志与指标口径，形成后续计算可用的原始事件数据。
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from app.services.base import BaseModuleService
from app.services.governance import settle_trial_billing
from app.services.impact import (
    build_impact_items,
    diff_impact_lists,
    extract_event_references,
    now_iso,
    public_receipt,
)
from app.store import store


class EventStreamService(BaseModuleService):
    MODULE = "event_stream"
    ENTITY = "事件定义"
    OPERATION_TERM = "接入"
    LIST_FIELDS = ["事件编码", "事件名称", "属性字段", "来源应用", "上报协议"]
    REQUIRED_FIELDS = ["事件编码", "事件名称", "属性字段"]
    STATUS_ORDER = ["待验证", "已验证", "已下线"]
    ACTION_RULES = {"验证事件": "已验证", "下线事件": "已下线"}
    NEGATIVE_ACTIONS = ["下线事件"]

    def run_action(self, entry_id: int, action: str, payload: dict[str, Any] | None = None):
        """把页面动作分派到真实领域逻辑，同时保留通用状态流转兜底。"""
        payload = payload or {}
        options = {**payload, **(payload.get("options") or {})}
        options.pop("action", None)

        if action == "验证事件":
            return self.verify_event(entry_id)
        if action in {"下线事件", "下线确认", "确认下线"}:
            wants_preview = (
                options.get("stage") == "preview"
                or options.get("preview") is True
                or (
                    action == "下线确认"
                    and options.get("stage") != "submit"
                    and options.get("confirmed") is not True
                )
            )
            if wants_preview:
                return self.preview_offline(entry_id, **options)
            return self.offline_event(entry_id, **options)
        if action in {"查看影响", "查看受影响指标", "影响清单", "下线预览"}:
            receipt = self.get_event_receipt(entry_id)
            if receipt:
                return {"ok": True, "receipt": receipt, "impact_receipt": receipt,
                        "items": receipt.get("items", []), "affected_metrics": receipt.get("items", []),
                        "message": "已找到该事件的口径影响回执"}
            return self.preview_offline(entry_id, **options)
        if action in {"处理试算出账", "正式采用试算", "终止试算", "正式采用", "终止"}:
            decision = options.get("decision") or (
                "adopt" if action in {"正式采用试算", "正式采用"} else
                "terminate" if action in {"终止试算", "终止"} else None
            )
            return settle_trial_billing(decision=decision, **options)
        return super().run_action(entry_id, action)

    # ---- 业务扩展：事件接入与日志投递 ----

    def verify_event(self, entry_id: int) -> dict[str, Any]:
        """验证事件定义的属性字段完整性，通过后写入曝光日志接入队列。"""
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return {"ok": False, "message": f"{self.ENTITY} {entry_id} 不存在"}
        props = str(entry.get("属性字段", ""))
        if not props.strip():
            return {"ok": False, "message": "属性字段为空，无法验证"}
        exposure_rows = store.rows("exposure_log")
        batch_id = f"evt-{entry_id}-{datetime.now(timezone.utc).timestamp():.0f}"
        exposure_rows.append({
            "id": max((int(r.get("id", 0)) for r in exposure_rows), default=0) + 1,
            "日志批次": batch_id,
            "实验编码": entry.get("来源应用", ""),
            "用户标识": f"evt-user-{entry_id}",
            "分组名称": "事件接入组",
            "曝光时间": datetime.now(timezone.utc).isoformat(),
            "status": "已接收",
            "pending": True,
            "abnormal": False,
        })
        entry["status"] = "已验证"
        entry["pending"] = False
        return {"ok": True, "message": f"事件 {entry_id} 已验证并投递日志批次 {batch_id}"}

    def _find_event(self, identifier: Any) -> dict[str, Any] | None:
        """同时支持主键 ID 与事件短编码，便于领域测试按编码调用。"""
        try:
            event = store.find(self.MODULE, int(identifier))
            if event:
                return event
        except (TypeError, ValueError):
            pass
        code = str(identifier or "").strip()
        if not code:
            return None
        exact = next((e for e in store.rows(self.MODULE) if str(e.get("事件编码", "")) == code), None)
        if exact:
            return exact
        return next((e for e in store.rows(self.MODULE)
                     if str(e.get("事件编码", "")).casefold() == code.casefold()), None)

    def preview_offline(self, entry_id: Any, **_options: Any) -> dict[str, Any]:
        """生成下线确认清单；只包含公式中的完整事件引用。"""
        entry = self._find_event(entry_id)
        if entry is None:
            return {"ok": False, "message": "事件不存在"}
        items = build_impact_items(entry)
        entry_pk = int(entry["id"])
        preview_id = f"OFP-{entry_pk}-{uuid4().hex[:10]}"
        preview = {
            "preview_id": preview_id,
            "event_id": entry_pk,
            "event_code": entry.get("事件编码", ""),
            "created_at": now_iso(),
            "items": items,
            "metric_ids": [item["metric_id"] for item in items],
            "metric_codes": [item["metric_code"] for item in items],
        }
        store.offline_previews[preview_id] = preview
        return {
            "ok": True,
            "confirmation_required": True,
            "preview_id": preview_id,
            "offline_confirmation": preview,
            "items": items,
            "affected_metrics": items,
            "实际引用": items,
            "total": len(items),
            "message": f"下线确认：{entry.get('事件编码')} 在 {len(items)} 条口径公式中被实际引用",
        }

    def get_impact_receipt(self, receipt_id: str) -> dict[str, Any] | None:
        receipt = store.offline_receipts.get(str(receipt_id))
        return public_receipt(receipt) if receipt else None

    def get_event_receipt(self, entry_id: int) -> dict[str, Any] | None:
        for receipt in store.offline_receipts.values():
            if receipt.get("event_id") == entry_id:
                return public_receipt(receipt)
        entry = store.find(self.MODULE, entry_id)
        receipt_id = (entry or {}).get("offline_receipt_id")
        return self.get_impact_receipt(str(receipt_id)) if receipt_id else None

    def list_impact_receipts(self, event_code: str | None = None) -> list[dict[str, Any]]:
        receipts = list(store.offline_receipts.values())
        if event_code:
            receipts = [r for r in receipts if r.get("event_code") == event_code]
        return [public_receipt(r) for r in receipts]

    def offline_event(self, entry_id: Any, **options: Any) -> dict[str, Any]:
        """下线事件，按真实公式引用生成幂等、可追查的口径影响回执。"""
        entry = self._find_event(entry_id)
        if entry is None:
            return {"ok": False, "message": "事件不存在"}
        entry_pk = int(entry["id"])

        current_items = build_impact_items(entry)
        existing = self.get_event_receipt(entry_pk)
        idempotency_key = options.get("idempotency_key") or options.get("幂等键")
        if idempotency_key:
            keyed = next((r for r in store.offline_receipts.values()
                          if r.get("idempotency_key") == idempotency_key), None)
            if keyed is not None:
                existing = public_receipt(keyed)
        same_impact = existing is not None and self._same_impact_items(
            existing.get("items", []), current_items
        )
        if entry.get("status") == "已下线" and existing is not None and same_impact:
            # 重试时仍可回报本次页面清单与已存回执的差异，但绝不重复执行下线。
            client_preview = self._client_preview_items(options)
            diff = diff_impact_lists(client_preview, existing.get("items", [])) if client_preview else existing.get("diff")
            return self._receipt_result(
                entry, existing, idempotent=True,
                message="事件已下线，返回原口径影响回执；未累积重复影响",
                diff=diff,
            )

        previous_items = self._resolve_previous_items(options)
        diff = diff_impact_lists(previous_items, current_items) if previous_items else {
            "stale": False, "only_in_previous": [], "only_in_submission": [],
            "changed": [], "unchanged": [],
        }

        offline_at = entry.get("offline_at") or now_iso()
        entry["status"] = "已下线"
        entry["pending"] = False
        entry["abnormal"] = True
        entry["offline_at"] = offline_at
        entry["下线次数"] = int(entry.get("下线次数", 0) or 0) + 1

        receipt_id = str(
            options.get("receipt_id") or options.get("impact_receipt_id")
            or options.get("回执编号") or f"OIR-E{entry_pk}"
        )
        deprecated_count = 0
        api_offline_count = 0
        for item in current_items:
            metric = store.find("metric_catalog", int(item["metric_id"]))
            if metric is None:
                continue
            metric["下线残留"] = "是"
            metric["offline_residual"] = True
            metric["impact_receipt_id"] = receipt_id
            metric["下线影响回执"] = receipt_id
            offline_codes = list(metric.get("下线事件编码列表") or metric.get("offline_event_codes") or [])
            if entry.get("事件编码") not in offline_codes:
                offline_codes.append(entry.get("事件编码", ""))
            metric["下线事件编码列表"] = offline_codes
            metric["offline_event_codes"] = offline_codes
            metric["依赖下线事件"] = offline_codes
            metric["下线事件"] = "、".join(str(code) for code in offline_codes if code)
            metric["affected_by_event"] = entry.get("事件编码", "")
            metric["公式依赖位置"] = [ref.get("location") for ref in item.get("references", [])]
            metric["实际依赖"] = item.get("references", [])
            metric["formula_references"] = item.get("references", [])
            metric["口径可用性"] = "禁止新计算"
            metric["usable_for_new_compute"] = False
            if metric.get("status") != "已废弃":
                metric["pre_offline_status"] = metric.get("status")
                metric["status"] = "已废弃"
                metric["pending"] = False
                metric["offline_deprecated_at"] = offline_at
                deprecated_count += 1
                api_rows = [
                    api for api in store.rows("metric_api")
                    if api.get("指标编码") == metric.get("指标编码") and api.get("status") == "已上线"
                ]
                for api in api_rows:
                    api["status"] = "已下线"
                    api["pending"] = False
                    api["offline_by_receipt"] = receipt_id
                    api_offline_count += 1
                item["impact_status"] = "已联动废弃"
            else:
                item["impact_status"] = "此前已废弃，仅补登回执关联"
            item["metric_status"] = metric.get("status")
            item["status"] = metric.get("status")

        receipt = {
            "receipt_id": receipt_id,
            "id": receipt_id,
            "type": "metric_formula_impact_receipt",
            "回执类型": "口径影响回执",
            "event_id": entry_pk,
            "event_code": entry.get("事件编码", ""),
            "事件编码": entry.get("事件编码", ""),
            "event_name": entry.get("事件名称", ""),
            "offline_at": offline_at,
            "submitted_at": now_iso(),
            "idempotency_key": idempotency_key,
            "preview_id": options.get("preview_id") or options.get("confirmation_id"),
            "catalog_path": f"/metric_catalog?receipt_id={receipt_id}",
            "trace_url": f"/metric_catalog?receipt_id={receipt_id}",
            "追查入口": f"指标口径中心：?receipt_id={receipt_id}",
            "items": current_items,
            "affected_metrics": current_items,
            "impacted_metrics": current_items,
            "metrics": current_items,
            "metric_codes": [item["metric_code"] for item in current_items],
            "affected_codes": [item["metric_code"] for item in current_items],
            "affected_metric_codes": [item["metric_code"] for item in current_items],
            "deprecated_count": deprecated_count,
            "api_offline_count": api_offline_count,
            "diff": diff,
            "差异": diff,
            "status": "已提交",
        }
        store.offline_receipts[receipt_id] = receipt
        entry["offline_receipt_id"] = receipt_id
        entry["下线影响回执"] = receipt_id
        from app.services.impact import audit
        audit("event_offline", {
            "event_id": entry_pk, "event_code": entry.get("事件编码"),
            "receipt_id": receipt_id, "affected": len(current_items),
            "deprecated": deprecated_count,
        })
        return self._receipt_result(
            entry, receipt, idempotent=False,
            message=(f"事件已下线，回执 {receipt_id} 关联 {len(current_items)} 条真实公式引用，"
                     f"联动废弃 {deprecated_count} 条口径"),
        )

    def confirm_offline(self, entry_id: int, **options: Any) -> dict[str, Any]:
        """语义别名：提交下线确认。"""
        return self.offline_event(entry_id, **options)

    def preview_offline_impact(self, entry_id: int, **options: Any) -> dict[str, Any]:
        return self.preview_offline(entry_id, **options)

    def process_trial_billing(self, identifier: Any = None, **options: Any) -> dict[str, Any]:
        """处理试算出账：结论必须是正式采用或终止。"""
        return settle_trial_billing(identifier, **options)

    def handle_trial_billing(self, identifier: Any = None, **options: Any) -> dict[str, Any]:
        return settle_trial_billing(identifier, **options)

    settle_trial_billing = process_trial_billing

    @staticmethod
    def _same_impact_items(old: list[dict[str, Any]], new: list[dict[str, Any]]) -> bool:
        def signature(items: list[dict[str, Any]]) -> list[tuple[Any, ...]]:
            return sorted(
                (
                    item.get("metric_id"),
                    item.get("metric_code") or item.get("指标编码"),
                    item.get("formula_fingerprint"),
                    tuple((ref.get("start"), ref.get("end")) for ref in item.get("references", [])),
                )
                for item in items
            )
        return signature(old) == signature(new)

    def _resolve_previous_items(self, options: dict[str, Any]) -> list[dict[str, Any]]:
        # 页面显式持有的旧清单优先于服务端预览，这样才能追查“页面旧 vs 提交时新”。
        for key in ("page_items", "known_items", "stale_items", "previous_items", "old_items",
                    "expected_items", "expected", "old_list", "before_items", "page_metrics",
                    "page_list", "stale", "previous", "before", "旧清单", "旧列表"):
            if options.get(key):
                return options[key]
        preview_id = options.get("preview_id") or options.get("confirmation_id")
        if preview_id and preview_id in store.offline_previews:
            return store.offline_previews[preview_id].get("items", [])
        ids = options.get("known_metric_ids") or options.get("stale_metric_ids")
        codes = options.get("known_metric_codes") or options.get("stale_metric_codes")
        if isinstance(ids, (str, int)):
            ids = [ids]
        if isinstance(codes, str):
            codes = [codes]
        items: list[dict[str, Any]] = []
        if ids:
            items.extend({"metric_id": value} for value in ids)
        if codes:
            items.extend({"metric_code": value} for value in codes)
        return items

    def _client_preview_items(self, options: dict[str, Any]) -> list[dict[str, Any]]:
        return self._resolve_previous_items(options)

    def _receipt_result(self, entry: dict[str, Any], receipt: dict[str, Any], *,
                        idempotent: bool, message: str, diff: dict[str, Any] | None = None) -> dict[str, Any]:
        receipt_copy = public_receipt(receipt)
        if diff is not None:
            receipt_copy["diff"] = diff
            receipt_copy["差异"] = diff
        return {
            "ok": True,
            "idempotent": idempotent,
            "receipt_id": receipt_copy.get("receipt_id"),
            "impact_receipt_id": receipt_copy.get("receipt_id"),
            "回执编号": receipt_copy.get("receipt_id"),
            "message": message,
            "entry": entry,
            "receipt": receipt_copy,
            "impact_receipt": receipt_copy,
            "offline_receipt": receipt_copy,
            "口径影响回执": receipt_copy,
            "回执": receipt_copy,
            "data": receipt_copy,
            "diff": (diff or receipt_copy.get("diff")),
            "items": receipt_copy.get("items", []),
            "metrics": receipt_copy.get("items", []),
            "affected_metrics": receipt_copy.get("items", []),
            "impacted_metrics": receipt_copy.get("items", []),
            "affected_codes": receipt_copy.get("metric_codes", []),
            "affected_metric_codes": receipt_copy.get("metric_codes", []),
        }

    def ingest_today_volume(self, entry_id: int, volume: int) -> dict[str, Any]:
        """记录事件今日上报量并推送到数据时效监控。"""
        entry = store.find(self.MODULE, entry_id)
        if entry is None or volume < 0:
            return {"ok": False, "message": "事件不存在或上报量为负"}
        entry["今日上报量"] = str(volume)
        freshness_rows = store.rows("data_freshness")
        freshness_rows.append({
            "id": max((int(r.get("id", 0)) for r in freshness_rows), default=0) + 1,
            "监控对象": f"event_stream:{entry.get('事件编码', entry_id)}",
            "数据域": "事件接入",
            "最新水位": datetime.now(timezone.utc).isoformat(),
            "延迟分钟": "0",
            "时效等级": "新鲜",
            "status": "新鲜",
            "pending": True,
            "abnormal": False,
        })
        return {"ok": True, "message": f"今日上报量 {volume} 已记录并刷新时效监控"}

    def produce_to_metric_catalog(self, entry_id: int) -> dict[str, Any]:
        """把已验证事件注册为指标口径中心的候选指标定义。"""
        entry = store.find(self.MODULE, entry_id)
        if entry is None or entry.get("status") != "已验证":
            return {"ok": False, "message": "仅已验证事件可注册指标口径"}
        catalog_rows = store.rows("metric_catalog")
        metric_code = f"M-{entry.get('事件编码', entry_id)}"
        if any(m.get("指标编码") == metric_code for m in catalog_rows):
            return {"ok": False, "message": f"指标口径 {metric_code} 已存在"}
        catalog_rows.append({
            "id": max((int(m.get("id", 0)) for m in catalog_rows), default=0) + 1,
            "指标编码": metric_code,
            "指标名称": f"{entry.get('事件名称', '事件')}转化率",
            "计算口径": f"count({entry.get('事件编码', '')})/曝光量",
            "聚合窗口": "日窗口",
            "口径版本": "v1",
            "status": "草稿",
            "pending": True,
            "abnormal": False,
        })
        return {"ok": True, "message": f"指标口径 {metric_code} 已创建为草稿"}

    def consume_from_metric_catalog(self, entry_id: int) -> list[dict[str, Any]]:
        """读取引用当前事件的全部生效指标口径，返回依赖清单。"""
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return []
        event_code = str(entry.get("事件编码", ""))
        dependencies = []
        for metric in store.rows("metric_catalog"):
            refs = extract_event_references(metric.get("计算口径", ""), event_code)
            if refs and metric.get("status") == "已生效":
                dependencies.append({
                    "指标编码": metric.get("指标编码", ""),
                    "计算口径": metric.get("计算口径", ""),
                    "口径版本": metric.get("口径版本", ""),
                    "实际引用": refs,
                    "references": refs,
                })
        return dependencies

    def match_formula_event_reference(self, formula: str, event_code: str | None = None) -> list[dict[str, Any]]:
        """返回公式中完整事件引用位置；供页面明细和测试直接核查。"""
        return extract_event_references(formula, event_code)

    def is_actual_dependency(self, metric: dict[str, Any], event_code: str) -> bool:
        """判断指标公式是否真实引用指定事件，而不是前缀或备注相同。"""
        return bool(extract_event_references(metric.get("计算口径", ""), event_code))

    def batch_verify(self, only_pending: bool = True) -> dict[str, Any]:
        """批量验证待验证事件并逐条投递曝光日志。"""
        rows = [r for r in store.rows(self.MODULE) if r.get("status") == "待验证"] if only_pending else list(store.rows(self.MODULE))
        done = 0
        for row in rows:
            if str(row.get("属性字段", "")).strip():
                result = self.verify_event(int(row.get("id", 0)))
                if result.get("ok"):
                    done += 1
        return {"ok": True, "message": f"批量验证完成 {done} 条", "total": len(rows), "verified": done}

    def export_verified_events(self) -> list[dict[str, Any]]:
        """导出全部已验证事件清单供指标查询服务上线接口使用。"""
        return [
            {
                "事件编码": r.get("事件编码", ""),
                "事件名称": r.get("事件名称", ""),
                "上报协议": r.get("上报协议", ""),
                "今日上报量": r.get("今日上报量", "0"),
            }
            for r in store.rows(self.MODULE) if r.get("status") == "已验证"
        ]
