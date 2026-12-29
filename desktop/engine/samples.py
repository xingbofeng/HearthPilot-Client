"""Sample & Hard-Case Library RPC handlers for the desktop JSON-RPC server."""

from __future__ import annotations

from typing import Any, Optional

from hpc_operator.telemetry.sample_library import (
    ATTRIBUTION_LABELS,
    CHANNEL_LABELS,
    get_sample_library,
    import_power_log_file,
)


def _q_str(query: dict[str, Any], key: str, default: str = "") -> str:
    val = query.get(key)
    if val is None:
        return default
    if isinstance(val, list):
        return str(val[0]) if val else default
    return str(val)


def _q_bool(query: dict[str, Any], key: str) -> bool:
    return _q_str(query, key, "0").strip().lower() in ("1", "true", "yes")


def _q_int(query: dict[str, Any], key: str, default: int) -> int:
    try:
        return int(_q_str(query, key, str(default)) or default)
    except (TypeError, ValueError):
        return default


def api_samples_list(query: Optional[dict[str, Any]] = None) -> tuple[dict[str, Any], int]:
    q = query or {}
    lib = get_sample_library()
    res = lib.query_matches(
        channel=_q_str(q, "channel"),
        result=_q_str(q, "result"),
        my_class=_q_str(q, "my_class"),
        opp_class=_q_str(q, "opp_class"),
        starred_only=_q_bool(q, "starred_only"),
        benchmark_only=_q_bool(q, "benchmark_only"),
        hard_cases_only=_q_bool(q, "hard_cases_only"),
        attribution=_q_str(q, "attribution"),
        card_query=_q_str(q, "card_query"),
        card_role=_q_str(q, "card_role"),
        search=_q_str(q, "search"),
        limit=_q_int(q, "limit", 30),
        offset=_q_int(q, "offset", 0),
    )
    res["attribution_options"] = [
        {"key": k, "label": v} for k, v in ATTRIBUTION_LABELS.items()
    ]
    res["channel_options"] = [
        {"key": k, "label": v} for k, v in CHANNEL_LABELS.items()
    ]
    return res, 200


def api_samples_stats() -> tuple[dict[str, Any], int]:
    lib = get_sample_library()
    return {"ok": True, "stats": lib.storage_stats()}, 200


def api_samples_quota(body: Optional[dict[str, Any]] = None) -> tuple[dict[str, Any], int]:
    payload = body or {}
    lib = get_sample_library()
    max_matches = payload.get("max_unstarred_matches")
    max_mb = payload.get("max_total_mb")
    try:
        m_val = int(max_matches) if max_matches is not None else None
        mb_val = float(max_mb) if max_mb is not None else None
    except (TypeError, ValueError):
        return {"ok": False, "error": "配额参数格式无效。"}, 400
    out = lib.update_quota_settings(max_unstarred_matches=m_val, max_total_mb=mb_val)
    out["stats"] = lib.storage_stats()
    return out, 200


def api_sample_detail(match_id: str, *, max_steps: int = 400) -> tuple[dict[str, Any], int]:
    lib = get_sample_library()
    detail = lib.get_match_detail(match_id, max_steps=max_steps)
    if detail is None:
        return {"ok": False, "error": f"未找到样本记录：{match_id}"}, 404
    return {"ok": True, "sample": detail}, 200


def api_sample_annotate(body: Optional[dict[str, Any]] = None) -> tuple[dict[str, Any], int]:
    payload = body or {}
    mid = str(payload.get("match_id") or "").strip()
    if not mid:
        return {"ok": False, "error": "缺少 match_id"}, 400
    lib = get_sample_library()
    updated = lib.update_match_annotations(
        mid,
        starred=payload.get("starred") if isinstance(payload.get("starred"), bool) else None,
        in_benchmark=(
            payload.get("in_benchmark") if isinstance(payload.get("in_benchmark"), bool) else None
        ),
        attribution=str(payload["attribution"]) if "attribution" in payload and payload["attribution"] is not None else None,
        title=str(payload["title"]) if "title" in payload and payload["title"] is not None else None,
        notes=str(payload["notes"]) if "notes" in payload and payload["notes"] is not None else None,
        my_deck_code=(
            str(payload["my_deck_code"])
            if "my_deck_code" in payload and payload["my_deck_code"] is not None
            else None
        ),
        opp_deck_code=(
            str(payload["opp_deck_code"])
            if "opp_deck_code" in payload and payload["opp_deck_code"] is not None
            else None
        ),
    )
    if updated is None:
        return {"ok": False, "error": f"未找到样本记录：{mid}"}, 404
    return {"ok": True, "sample": updated, "stats": lib.storage_stats()}, 200


def api_samples_delete(
    body: Optional[dict[str, Any]] = None,
    query: Optional[dict[str, Any]] = None,
) -> tuple[dict[str, Any], int]:
    payload = body or {}
    q = query or {}
    raw_ids = payload.get("match_ids")
    mids: list[str] = []
    if isinstance(raw_ids, list):
        mids.extend(str(x).strip() for x in raw_ids if str(x).strip())
    single = str(payload.get("match_id") or _q_str(q, "id") or "").strip()
    if single:
        mids.append(single)
    allow_starred = bool(payload.get("allow_starred")) or _q_bool(q, "allow_starred")
    lib = get_sample_library()
    res = lib.delete_matches(mids, allow_starred=allow_starred)
    return res, 200


def api_samples_clear_all(body: Optional[dict[str, Any]] = None) -> tuple[dict[str, Any], int]:
    payload = body or {}
    include_protected = bool(payload.get("include_protected")) or bool(payload.get("allow_starred"))
    lib = get_sample_library()
    res = lib.clear_all_matches(include_protected=include_protected)
    return res, 200


def api_sample_ai_prompt(body: Optional[dict[str, Any]] = None) -> tuple[dict[str, Any], int]:
    payload = body or {}
    mid = str(payload.get("match_id") or "").strip()
    if not mid:
        return {"ok": False, "error": "缺少 match_id"}, 400
    template = str(payload.get("template") or "lethal_and_order").strip()
    focus_raw = payload.get("focus_step_index")
    focus_idx: Optional[int] = None
    if focus_raw is not None and focus_raw != "":
        try:
            focus_idx = int(focus_raw)
        except (TypeError, ValueError):
            focus_idx = None
    lib = get_sample_library()
    res = lib.build_ai_review_prompt(mid, template=template, focus_step_index=focus_idx)
    return res, (200 if res.get("ok") else 404)


def api_samples_import_analysis(body: Optional[dict[str, Any]] = None) -> tuple[dict[str, Any], int]:
    payload = body or {}
    raw_text = str(payload.get("text") or payload.get("analysis_jsonl") or "")
    default_mid = str(payload.get("match_id") or "").strip()
    lib = get_sample_library()
    res = lib.import_analysis_jsonl(raw_text, default_match_id=default_mid)
    return res, (200 if res.get("ok") else 400)


def api_samples_export(body: Optional[dict[str, Any]] = None) -> tuple[dict[str, Any], int]:
    payload = body or {}
    raw_ids = payload.get("match_ids")
    mids: list[str] = []
    if isinstance(raw_ids, list):
        mids.extend(str(x).strip() for x in raw_ids if str(x).strip())
    single = str(payload.get("match_id") or "").strip()
    if single and single not in mids:
        mids.append(single)
    lib = get_sample_library()
    res = lib.export_matches_zip(mids)
    return res, (200 if res.get("ok") else 400)


def api_samples_import_power_log(body: Optional[dict[str, Any]] = None) -> tuple[dict[str, Any], int]:
    payload = body or {}
    file_path = str(payload.get("file_path") or "").strip() or None
    try:
        max_games = max(1, min(60, int(payload.get("max_games") or 15)))
    except (TypeError, ValueError):
        max_games = 15
    evaluate_strategy = str(payload.get("evaluate_strategy") or "").strip()
    res = import_power_log_file(
        log_path=file_path,
        max_games=max_games,
        evaluate_strategy=evaluate_strategy,
    )
    return res, (200 if res.get("ok") else 400)


def api_sample_training_handoff(match_id: str) -> tuple[dict[str, Any], int]:
    lib = get_sample_library()
    res = lib.get_training_handoff(match_id)
    return res, (200 if res.get("ok") else 404)


def api_samples_benchmark_run(body: Optional[dict[str, Any]] = None) -> tuple[dict[str, Any], int]:
    payload = body or {}
    strategy_key = str(payload.get("strategy_key") or payload.get("strategy") or "rule:tempo").strip()
    baseline_key = str(payload.get("baseline") or payload.get("baseline_key") or "").strip()
    raw_ids = payload.get("match_ids")
    mids = [str(x).strip() for x in raw_ids if str(x).strip()] if isinstance(raw_ids, list) else None
    lib = get_sample_library()
    try:
        res = lib.run_benchmark_check(
            strategy_key=strategy_key,
            baseline_key=baseline_key,
            match_ids=mids,
        )
        return res, (200 if res.get("ok") else 400)
    except Exception as exc:
        return {"ok": False, "error_code": "PLUGIN_ERROR", "error": str(exc)}, 400
