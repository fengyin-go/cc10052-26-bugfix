"""事件引用、影响回执与历史证据的共享领域原语。

这里只认真实公式 token，不使用裸子串匹配，因此 ``buy`` 不会命中
``buy_extra``。所有治理单据都可在进程内追溯；历史结果保存当时的依赖快照，
后续事件下线状态变化不会改写历史结论。
"""
from __future__ import annotations

import hashlib
import re
from copy import deepcopy
from datetime import datetime, timezone
from typing import Any

from app.store import store


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def formula_fingerprint(formula: Any) -> str:
    text = str(formula or "").strip()
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def event_rows() -> list[dict[str, Any]]:
    return store.rows("event_stream")


def event_by_code(event_code: str) -> dict[str, Any] | None:
    target = str(event_code or "").strip()
    if not target:
        return None
    for event in event_rows():
        if str(event.get("事件编码", "")) == target:
            return event
    target_fold = target.casefold()
    for event in event_rows():
        if str(event.get("事件编码", "")).casefold() == target_fold:
            return event
    return None


def is_offline_event(event: dict[str, Any] | None) -> bool:
    if not event:
        return False
    return event.get("status") == "已下线" or bool(event.get("offline_at"))


def _line_column(text: str, position: int) -> tuple[int, int, str]:
    line_start = text.rfind("\n", 0, position) + 1
    line_end = text.find("\n", position)
    if line_end == -1:
        line_end = len(text)
    line_no = text.count("\n", 0, position) + 1
    column = position - line_start + 1
    return line_no, column, text[line_start:line_end]


def extract_event_references(
    formula: Any,
    event_code: str | None = None,
    known_codes: list[str] | tuple[str, ...] | set[str] | None = None,
) -> list[dict[str, Any]]:
    """提取公式中作为完整引用出现的事件编码。

    匹配使用 Unicode 单词边界：``buy`` 后面紧跟 ``_extra`` 时不会匹配。
    若提供已知事件集合，长编码优先并占用区间，从根本上避免同前缀事件重复。
    """
    text = str(formula or "")
    if not text:
        return []

    if event_code:
        codes = [str(event_code)]
    elif known_codes is not None:
        codes = [str(code) for code in known_codes if str(code)]
    else:
        codes = [str(row.get("事件编码", "")) for row in event_rows() if row.get("事件编码")]

    # 长编码优先，保证 buy_extra 先占用它自己的 token。
    codes = sorted(set(codes), key=lambda code: (-len(code), code.casefold(), code))
    occupied: list[tuple[int, int]] = []
    references: list[dict[str, Any]] = []

    for code in codes:
        if not code:
            continue
        pattern = re.compile(rf"(?<!\w){re.escape(code)}(?!\w)", re.IGNORECASE)
        for match in pattern.finditer(text):
            start, end = match.span()
            if any(not (end <= left or start >= right) for left, right in occupied):
                continue
            occupied.append((start, end))
            line, column, snippet = _line_column(text, start)
            references.append({
                "event_code": code,
                "matched_text": match.group(0),
                "start": start,
                "end": end,
                "line": line,
                "column": column,
                "length": end - start,
                "snippet": snippet.strip(),
                "location": f"第{line}行第{column}列",
                "reference": match.group(0),
            })

    references.sort(key=lambda item: (int(item["start"]), str(item["event_code"])))
    return references


def metric_dependency_report(metric: dict[str, Any]) -> dict[str, Any]:
    """根据指标行内的真实公式计算依赖，不读取页面旧清单。"""
    formula = str(metric.get("计算口径", "") or "")
    all_refs = extract_event_references(formula)
    event_status: dict[str, dict[str, Any]] = {}
    offline_refs: list[dict[str, Any]] = []
    online_refs: list[dict[str, Any]] = []

    for ref in all_refs:
        code = str(ref["event_code"])
        event = event_by_code(code)
        offline = is_offline_event(event)
        event_status[code] = {
            "event_code": code,
            "status": (event or {}).get("status", "未登记"),
            "offline": offline,
            "offline_at": (event or {}).get("offline_at"),
        }
        enriched = {**ref, "event_status": event_status[code]["status"], "offline": offline}
        if offline:
            offline_refs.append(enriched)
        else:
            online_refs.append(enriched)

    usable = not offline_refs
    explanations = [
        f"计算口径{ref['location']}的事件引用“{ref['matched_text']}”对应事件已下线，"
        "不能用于新生效口径或新计算作业"
        for ref in offline_refs
    ]
    return {
        "metric_id": metric.get("id"),
        "metric_code": metric.get("指标编码", ""),
        "metric_version": metric.get("口径版本", ""),
        "formula": formula,
        "formula_fingerprint": formula_fingerprint(formula),
        "references": all_refs,
        "online_references": online_refs,
        "offline_references": offline_refs,
        "event_status": event_status,
        "usable_for_new_compute": usable,
        "blocked": not usable,
        "explanations": explanations,
        # 中文别名，方便页面和按中文字段断言的测试直接读取。
        "实际引用": all_refs,
        "下线引用": offline_refs,
        "是否可用于新计算": usable,
        "说明": explanations,
    }


def build_impact_items(event: dict[str, Any]) -> list[dict[str, Any]]:
    event_code = str(event.get("事件编码", ""))
    if not event_code:
        return []
    items: list[dict[str, Any]] = []
    for metric in store.rows("metric_catalog"):
        refs = extract_event_references(metric.get("计算口径", ""), event_code)
        if not refs:
            continue
        report = metric_dependency_report(metric)
        metric_code = str(metric.get("指标编码", "") or metric.get("id"))
        fingerprint = report["formula_fingerprint"]
        relation_id = f"IMP-{event_code}-{metric.get('id')}-{fingerprint}"
        item_trials = find_trials_for_metric_code(metric_code)
        items.append({
            "relation_id": relation_id,
            "relation_key": f"{event_code}|{metric.get('id')}|{fingerprint}",
            "event_code": event_code,
            "metric_id": metric.get("id"),
            "metric_code": metric.get("指标编码", ""),
            "指标编码": metric.get("指标编码", ""),
            "metric_name": metric.get("指标名称", ""),
            "指标名称": metric.get("指标名称", ""),
            "metric_version": metric.get("口径版本", ""),
            "口径版本": metric.get("口径版本", ""),
            "formula": metric.get("计算口径", ""),
            "计算口径": metric.get("计算口径", ""),
            "formula_fingerprint": fingerprint,
            "metric_status": metric.get("status", ""),
            "status": metric.get("status", ""),
            "references": refs,
            "实际引用": refs,
            "reference_count": len(refs),
            "引用次数": len(refs),
            "dependency_report": report,
            "依赖依据": report,
            "trial_ids": [trial["trial_id"] for trial in item_trials],
            "trials": item_trials,
        })
    return items


def _item_identity(item: dict[str, Any]) -> str:
    metric_id = item.get("metric_id")
    if metric_id not in (None, ""):
        return f"id:{metric_id}"
    return f"code:{item.get('metric_code') or item.get('指标编码')}"


def normalize_client_items(value: Any) -> list[dict[str, Any]]:
    """把页面旧清单/调用方传入的 ID 或编码统一成可比较的 item。"""
    if not value:
        return []
    if isinstance(value, dict):
        value = [value]
    elif isinstance(value, (str, int)):
        value = [value]
    elif not isinstance(value, (list, tuple, set)):
        return []
    normalized: list[dict[str, Any]] = []
    for raw in value:
        if isinstance(raw, (str, int)):
            text = str(raw)
            normalized.append({
                "metric_id": int(text) if text.isdigit() else None,
                "metric_code": None if text.isdigit() else text,
                "指标编码": None if text.isdigit() else text,
            })
        elif isinstance(raw, dict):
            item = dict(raw)
            if "metric_code" not in item and item.get("指标编码"):
                item["metric_code"] = item["指标编码"]
            if "metric_id" not in item and item.get("id") is not None:
                item["metric_id"] = item.get("id")
            normalized.append(item)
    return normalized


def diff_impact_lists(
    previous: list[dict[str, Any]],
    current: list[dict[str, Any]],
    *,
    previous_source: str = "page",
    current_source: str = "submission",
) -> dict[str, Any]:
    """生成可追查的新旧影响清单差异。"""
    old_items = normalize_client_items(previous)
    current_copy = [dict(item) for item in current]
    matched_current: set[int] = set()

    def find_current(old: dict[str, Any]) -> tuple[int | None, dict[str, Any] | None]:
        old_id = old.get("metric_id")
        old_code = str(old.get("metric_code") or old.get("指标编码") or "").strip()
        for index, new in enumerate(current_copy):
            if index in matched_current:
                continue
            if old_id not in (None, "") and str(new.get("metric_id")) == str(old_id):
                return index, new
            new_code = str(new.get("metric_code") or new.get("指标编码") or "").strip()
            if old_code and new_code and old_code.casefold() == new_code.casefold():
                return index, new
        return None, None

    only_old: list[dict[str, Any]] = []
    only_new: list[dict[str, Any]] = []
    changed: list[dict[str, Any]] = []
    unchanged: list[dict[str, Any]] = []

    for old in old_items:
        index, new = find_current(old)
        old_code = old.get("metric_code") or old.get("指标编码")
        if new is None or index is None:
            formula = old.get("formula") or old.get("计算口径")
            event_code = old.get("event_code")
            if not formula:
                metric_row = None
                try:
                    if old.get("metric_id") not in (None, ""):
                        metric_row = store.find("metric_catalog", int(old["metric_id"]))
                except (TypeError, ValueError):
                    metric_row = None
                if metric_row is None and old_code:
                    metric_row = next(
                        (m for m in store.rows("metric_catalog")
                         if str(m.get("指标编码", "")) == str(old_code)),
                        None,
                    )
                if metric_row is not None:
                    formula = metric_row.get("计算口径")
                    old.setdefault("metric_id", metric_row.get("id"))
            reason = "submission_no_longer_references_event"
            if formula and event_code and not extract_event_references(formula, event_code):
                reason = "not_actual_formula_reference"
            elif formula and not event_code:
                # 差异发生在某个事件的下线提交中；若公式不含任何已下线短编码，
                # 仍可明确归类为前缀/备注导致的旧页面误报。
                offline_codes = [
                    str(e.get("事件编码", "")) for e in event_rows()
                    if is_offline_event(e)
                ]
                if offline_codes and not any(extract_event_references(formula, code) for code in offline_codes):
                    reason = "not_actual_formula_reference"
                else:
                    reason = "metric_not_in_submission_impact_list"
            only_old.append({
                "identity": _item_identity(old),
                "metric_id": old.get("metric_id"),
                "metric_code": old_code,
                "指标编码": old_code,
                "old": old,
                "reason": reason,
                "reason_text": "提交时按公式完整引用匹配未发现该依赖；前缀或备注相同不算依赖",
                "traceable": True,
            })
            continue

        matched_current.add(index)
        old_fp = old.get("formula_fingerprint") or formula_fingerprint(
            old.get("formula") or old.get("计算口径")
        )
        new_fp = new.get("formula_fingerprint") or formula_fingerprint(
            new.get("formula") or new.get("计算口径")
        )
        entry = {"identity": _item_identity(new), "metric_id": new.get("metric_id"),
                 "metric_code": new.get("metric_code"), "指标编码": new.get("metric_code")}
        if old_fp and new_fp and old_fp != new_fp:
            changed.append({**entry, "old_fingerprint": old_fp,
                            "new_fingerprint": new_fp,
                            "reason": "formula_changed", "traceable": True})
        else:
            unchanged.append({**entry, "relation_id": new.get("relation_id"),
                              "traceable": True})

    for index, new in enumerate(current_copy):
        if index not in matched_current:
            only_new.append({
                "identity": _item_identity(new),
                "metric_id": new.get("metric_id"),
                "metric_code": new.get("metric_code"),
                "指标编码": new.get("metric_code"),
                "relation_id": new.get("relation_id"),
                "reason": "added_after_previous_list",
                "reason_text": "旧清单生成后新增或修改出的真实公式引用",
                "traceable": True,
            })

    diff = {
        "stale": bool(only_old or only_new or changed),
        "previous_source": previous_source,
        "current_source": current_source,
        "only_in_previous": only_old,
        "only_in_submission": only_new,
        "changed": changed,
        "unchanged": unchanged,
        # 中文别名。
        "旧清单独有": only_old,
        "提交结果独有": only_new,
        "发生变化": changed,
        "一致项": unchanged,
    }
    return diff


def find_trials_for_metric_code(metric_code: str) -> list[dict[str, Any]]:
    code = str(metric_code or "")
    if not code:
        return []
    trials = [
        deepcopy(trial) for trial in store.trial_qualifications.values()
        if str(trial.get("metric_code", "")) == code
    ]
    # 兼容调用方直接在计算作业行上登记试算审批回执的用法。
    for job in store.rows("metric_compute"):
        if str(job.get("指标编码", "")) != code:
            continue
        looks_like_trial = (
            job.get("trial_id")
            or job.get("试算资格回执")
            or job.get("审批回执编号")
            or job.get("approval_receipt_id")
            or "试算" in str(job.get("作业类型", ""))
            or "试算" in str(job.get("作业状态", ""))
        )
        if not looks_like_trial:
            continue
        trial_id = str(job.get("trial_id") or f"TR-JOB-{job.get('id')}")
        if any(t.get("trial_id") == trial_id for t in trials):
            continue
        trials.append({
            "trial_id": trial_id,
            "metric_code": code,
            "metric_id": job.get("metric_id"),
            "compute_id": job.get("id"),
            "approval_receipt_id": job.get("approval_receipt_id") or job.get("审批回执编号")
            or job.get("试算资格回执"),
            "status": job.get("trial_status") or job.get("billing_status") or job.get("status"),
            "billing_status": job.get("billing_status") or job.get("status"),
            "window": job.get("计算窗口"),
            "sample_cutoff": job.get("sample_cutoff") or job.get("窗口水位"),
            "source": "metric_compute_row",
        })
    return trials


def audit(command: str, payload: dict[str, Any]) -> dict[str, Any]:
    entry = {"at": now_iso(), "command": command, **deepcopy(payload)}
    store.audit_log.append(entry)
    return entry


def public_receipt(receipt: dict[str, Any]) -> dict[str, Any]:
    """返回可 JSON 序列化、可在口径中心追查的回执副本。"""
    return deepcopy(receipt)
