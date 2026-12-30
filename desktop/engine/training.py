"""HearthPilot training, paired evaluation, deck preview, and model repository endpoints."""

from __future__ import annotations

import base64
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Literal, Optional

from . import state


def get_training_svc():
    from hpc_sim_pilot.training_service import get_training_service

    return get_training_service(project_root=state.REPO_ROOT, log_sink=state.log)


def training_is_busy_safe() -> bool:
    try:
        return bool(get_training_svc().is_busy())
    except Exception:
        return False


def training_brief_safe() -> Optional[dict[str, Any]]:
    try:
        svc = get_training_svc()
        st = svc.training_status(include_logs=False)
        status_str = str(st.get("status") or "idle")
        if status_str not in ("running", "paused") and not svc.is_busy():
            return None
        return {
            "status": status_str,
            "model_name": str(st.get("model_name") or ""),
            "round": int(st.get("round") or 0),
            "total_rounds": int(st.get("total_rounds") or 0),
            "percent": round(float(st.get("percent") or 0.0), 1),
            "stage_label": str(st.get("stage_label") or ""),
        }
    except Exception:
        return None


def active_inference_model_brief() -> Optional[dict[str, Any]]:
    try:
        m = get_training_svc().active_inference_model()
        if not m:
            return None
        return {
            "id": m["id"],
            "display_name": m["display_name"],
            "source": m["source"],
            "source_label": m["source_label"],
            "filename": m["filename"],
            "location_display": m["location_display"],
        }
    except Exception:
        return None


def api_training_overview() -> dict[str, Any]:
    return get_training_svc().full_overview()


def api_training_cuda_status() -> dict[str, Any]:
    return get_training_svc().cuda_upgrade_status()


def api_training_cuda_install(body: Optional[dict[str, Any]] = None) -> tuple[dict[str, Any], int]:
    mirror = str((body or {}).get("mirror") or "tuna")
    return get_training_svc().start_cuda_upgrade(mirror=mirror)


def api_training_jobs() -> dict[str, Any]:
    return {"ok": True, "jobs": get_training_svc().list_training_jobs()}


def api_update_job_list_record(
    kind: Literal["training", "evaluation"], job_id: str, *, name: str | None = None
) -> tuple[dict[str, Any], int]:
    try:
        get_training_svc().update_job_list_record(kind, job_id, name=name)
        return {"ok": True}, 200
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}, 400
    except RuntimeError as exc:
        return {"ok": False, "error": str(exc)}, 409
    except OSError as exc:
        return {"ok": False, "error": f"任务记录更新失败：{exc}"}, 500


def api_training_status(*, include_logs: bool = True) -> dict[str, Any]:
    svc = get_training_svc()
    return {
        "ok": True,
        "training": svc.training_status(include_logs=include_logs),
        "models": svc.list_models(),
        "active_inference_model": svc.active_inference_model(),
        "official_bundle": svc.official_bundle_status(),
    }


def api_training_logs(seq: int, client_stream: str) -> dict[str, Any]:
    return get_training_svc().training_log_tail(seq, client_stream)


def api_training_job_logs(run_id: str, limit: int = 300) -> tuple[dict[str, Any], int]:
    try:
        return get_training_svc().get_training_job_logs(run_id, limit=limit), 200
    except (OSError, ValueError) as exc:
        return {"ok": False, "error": str(exc)}, 400


def api_training_learning_curve(model_id: str) -> tuple[dict[str, Any], int]:
    try:
        curve = get_training_svc().learning_curve(model_id)
        return {"ok": True, "curve": curve}, 200
    except (OSError, ValueError) as exc:
        return {"ok": False, "error": str(exc)}, 400


def api_training_plan(body: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    body = body or {}
    plan = get_training_svc().recommend_plan(
        budget_minutes=int(body.get("budget_minutes") or 30),
        mode=str(body.get("mode") or "online"),
        manual=bool(body.get("manual")),
        manual_games_per_round=int(body.get("games_per_round") or 16),
        manual_rounds=int(body.get("rounds") or 3),
        opponent_count=int(body.get("opponent_count") or 0),
    )
    return {"ok": True, "plan": plan}


def api_training_deck_validate(body: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    from hpc_sim_pilot.deck_utils import validate_decks

    body = body or {}
    return validate_decks(
        str(body.get("code") or ""),
        custom_name=str(body.get("name") or ""),
        allow_multiple=bool(body.get("allow_multiple")),
    )


def api_training_deck_preview(body: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    from collections import Counter
    from hpc_operator.perception.card_catalog import default_catalog
    from hpc_operator.perception.tracker.archetype import CLASS_ZH_MAP
    from hpc_sim_pilot.deck_utils import preview_builtin_or_custom_deck

    body = body or {}
    raw_cids = body.get("card_ids")
    if isinstance(raw_cids, list) and raw_cids and not str(body.get("code") or "").strip():
        cat = default_catalog()
        db = cat.raw_cards_dict() if cat is not None else {}
        counts = Counter(str(c).strip() for c in raw_cids if str(c).strip())
        rows = []
        hcls = str(body.get("hero_class") or "").strip().upper()
        for cid, cnt in counts.items():
            meta = db.get(cid) or {}
            cc = str(meta.get("cardClass") or "NEUTRAL").upper()
            if not hcls and cc != "NEUTRAL":
                hcls = cc
            rows.append({
                "id": cid,
                "dbf_id": int(meta.get("dbfId") or 0),
                "name": str(meta.get("name") or cid),
                "cost": int(meta.get("cost") or 0),
                "count": int(cnt),
                "rarity": str(meta.get("rarity") or "COMMON").upper(),
                "type": str(meta.get("type") or "MINION").upper(),
                "card_class": cc,
            })
        rows.sort(key=lambda r: (r["cost"], r["name"]))
        return {
            "ok": True,
            "deck": {
                "ok": True,
                "name": str(body.get("name") or "已选套牌"),
                "code": "",
                "hero_class": hcls or "NEUTRAL",
                "hero_class_zh": CLASS_ZH_MAP.get(hcls, hcls or "竞技场"),
                "format_code": 0,
                "format_zh": "竞技场",
                "total_cards": sum(counts.values()),
                "unique_cards": len(rows),
                "cards": rows,
                "sideboards": [],
            },
        }
    try:
        deck = preview_builtin_or_custom_deck(
            deck_name=str(body.get("name") or ""),
            deck_code=str(body.get("code") or ""),
        )
        return {"ok": True, "deck": deck}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def api_training_start(body: Optional[dict[str, Any]] = None) -> tuple[dict[str, Any], int]:
    try:
        status = get_training_svc().start_training(body or {})
        state.ensure_macos_awake()
        return {"ok": True, "training": status}, 200
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}, 400
    except RuntimeError as exc:
        return {"ok": False, "error": str(exc)}, 409
    except Exception as exc:
        return {"ok": False, "error": f"启动训练失败：{exc}"}, 500


def api_training_pause(body: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    del body
    return {"ok": True, "training": get_training_svc().pause_training()}


def api_training_resume(body: Optional[dict[str, Any]] = None) -> tuple[dict[str, Any], int]:
    try:
        status = get_training_svc().resume_training(body or {})
        state.ensure_macos_awake()
        return {"ok": True, "training": status}, 200
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}, 400
    except RuntimeError as exc:
        return {"ok": False, "error": str(exc)}, 409
    except Exception as exc:
        return {"ok": False, "error": f"恢复训练失败：{exc}"}, 500


def api_training_stop(body: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    del body
    return {"ok": True, "training": get_training_svc().stop_training()}


def api_evaluation_status() -> dict[str, Any]:
    svc = get_training_svc()
    return {"ok": True, "evaluation": svc.evaluation_status(), "models": svc.list_models()}


def api_evaluation_jobs() -> dict[str, Any]:
    return {"ok": True, "jobs": get_training_svc().list_evaluation_jobs()}


def api_evaluation_report(eval_id: str) -> tuple[dict[str, Any], int]:
    try:
        return get_training_svc().get_evaluation_report(eval_id), 200
    except (OSError, ValueError) as exc:
        return {"ok": False, "error": str(exc)}, 400


def api_evaluation_start(body: Optional[dict[str, Any]] = None) -> tuple[dict[str, Any], int]:
    try:
        status = get_training_svc().start_evaluation(body or {})
        state.ensure_macos_awake()
        return {"ok": True, "evaluation": status}, 200
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}, 400
    except RuntimeError as exc:
        return {"ok": False, "error": str(exc)}, 409
    except Exception as exc:
        return {"ok": False, "error": f"启动评测失败：{exc}"}, 500


def api_evaluation_curve_batch(body: Optional[dict[str, Any]] = None) -> tuple[dict[str, Any], int]:
    try:
        status = get_training_svc().start_curve_batch(body or {})
        state.ensure_macos_awake()
        return {"ok": True, "evaluation": status}, 200
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}, 400
    except RuntimeError as exc:
        return {"ok": False, "error": str(exc)}, 409
    except Exception as exc:
        return {"ok": False, "error": f"启动曲线采样评测失败：{exc}"}, 500


def api_evaluation_stop(body: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    del body
    return {"ok": True, "evaluation": get_training_svc().stop_evaluation()}


def api_models_list() -> dict[str, Any]:
    svc = get_training_svc()
    return {
        "ok": True,
        "models": svc.list_models(),
        "active_inference_model": svc.active_inference_model(),
        "official_bundle": svc.official_bundle_status(),
    }


def api_models_official_status() -> dict[str, Any]:
    return get_training_svc().official_bundle_status()


def api_models_official_download(body: Optional[dict[str, Any]] = None) -> tuple[dict[str, Any], int]:
    body = body or {}
    mirror = str(body.get("mirror") or "tuna")
    auto_activate = bool(body.get("auto_activate", False)) and state.CTRL.advisor is None

    def _invalidate_cache() -> None:
        state.LIVE_SERVICES_CACHE["pilot_ts"] = 0.0
        state.LIVE_SERVICES_CACHE["ts"] = 0.0

    return get_training_svc().start_official_bundle_download(
        mirror=mirror,
        auto_activate=auto_activate,
        on_activated=_invalidate_cache,
    )


def api_models_official_cancel() -> dict[str, Any]:
    return get_training_svc().cancel_official_bundle_download()


def api_models_rename(body: Optional[dict[str, Any]] = None) -> tuple[dict[str, Any], int]:
    body = body or {}
    try:
        svc = get_training_svc()
        updated = svc.rename_model(str(body.get("model_id") or ""), str(body.get("name") or ""))
        return {"ok": True, "model": updated, "models": svc.list_models()}, 200
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}, 400


def api_models_delete(model_id: str) -> tuple[dict[str, Any], int]:
    try:
        return get_training_svc().delete_model(model_id), 200
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}, 400
    except RuntimeError as exc:
        return {"ok": False, "error": str(exc)}, 409
    except OSError as exc:
        return {"ok": False, "error": f"删除模型失败：{exc}"}, 500


def api_models_activate(body: Optional[dict[str, Any]] = None) -> tuple[dict[str, Any], int]:
    body = body or {}
    if state.CTRL.advisor is not None:
        return {"ok": False, "error": state.CLOSE_ADVISOR_ERROR}, 409
    try:
        res = get_training_svc().activate_inference_model(str(body.get("model_id") or ""))
        state.LIVE_SERVICES_CACHE["pilot_ts"] = 0.0
        state.LIVE_SERVICES_CACHE["ts"] = 0.0
        return res, 200
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}, 400
    except Exception as exc:
        return {"ok": False, "error": str(exc)}, 500


def api_models_revert_official(body: Optional[dict[str, Any]] = None) -> tuple[dict[str, Any], int]:
    del body
    if state.CTRL.advisor is not None:
        return {"ok": False, "error": state.CLOSE_ADVISOR_ERROR}, 409
    try:
        res = get_training_svc().revert_to_official_model()
        state.LIVE_SERVICES_CACHE["pilot_ts"] = 0.0
        state.LIVE_SERVICES_CACHE["ts"] = 0.0
        return res, 200
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}, 400
    except Exception as exc:
        return {"ok": False, "error": str(exc)}, 500


def api_models_import(
    filename: str = "",
    raw_bytes: Optional[bytes] = None,
    custom_name: str = "",
    *,
    file_path: str = "",
    content_base64: str = "",
) -> tuple[dict[str, Any], int]:
    """Import a `.pt` checkpoint or `.zip` run backup from disk path, raw bytes, or base64."""
    try:
        if raw_bytes is None and file_path:
            src = Path(file_path).expanduser()
            if not src.is_file():
                return {"ok": False, "error": f"文件不存在：{file_path}"}, 400
            if src.stat().st_size > 512 * 1024 * 1024:
                return {"ok": False, "error": "上传文件超过 512MB 限制"}, 400
            filename = filename or src.name
            raw_bytes = src.read_bytes()
        elif raw_bytes is None and content_base64:
            raw_bytes = base64.b64decode(content_base64)
        if not raw_bytes:
            return {"ok": False, "error": "导入文件内容为空"}, 400
        res = get_training_svc().import_model_or_backup(
            filename=filename or "imported.pt",
            raw_bytes=raw_bytes,
            custom_name=custom_name,
        )
        return res, 200
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}, 400
    except Exception as exc:
        return {"ok": False, "error": f"导入失败：{exc}"}, 500


def api_models_prepare_export(body: Optional[dict[str, Any]] = None) -> tuple[dict[str, Any], int]:
    """Prepare a model weight (.pt) or full run backup (.zip) on disk for Electron Save Dialog."""
    body = body or {}
    model_id = str(body.get("model_id") or body.get("id") or "").strip()
    kind = str(body.get("kind") or "weight").strip().lower()
    if not model_id:
        return {"ok": False, "error": "缺少 model_id"}, 400
    try:
        svc = get_training_svc()
        if kind == "backup":
            file_path, dl_name = svc.build_run_backup_zip(model_id)
        else:
            file_path, dl_name = svc.export_weight_file(model_id)
        return {"ok": True, "path": str(Path(file_path).resolve()), "filename": dl_name}, 200
    except Exception as exc:
        return {"ok": False, "error": str(exc)}, 400


def api_models_reveal(body: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    body = body or {}
    model = get_training_svc().get_model(str(body.get("model_id") or ""))
    if model is None:
        return {"ok": False, "error": "未找到指定的模型"}
    target = Path(model["checkpoint_path"])
    if not target.exists():
        return {"ok": False, "error": "磁盘上的模型文件不存在"}
    try:
        if sys.platform == "darwin":
            subprocess.Popen(["open", "-R", str(target)], close_fds=True)
        elif os.name == "nt":
            subprocess.Popen(["explorer.exe", f"/select,{target}"], close_fds=True)
        else:
            subprocess.Popen(["xdg-open", str(target.parent)], close_fds=True)
        return {"ok": True, "message": "已在系统文件管理器中定位模型文件"}
    except Exception as exc:
        return {"ok": False, "error": f"打开所在目录失败：{exc}"}


def api_models_bind_deck(body: Optional[dict[str, Any]] = None) -> tuple[dict[str, Any], int]:
    body = body or {}
    try:
        res = get_training_svc().bind_model_to_deck(
            str(body.get("model_id") or ""),
            str(body.get("deck_code") or ""),
            deck_name=str(body.get("deck_name") or ""),
            auto_switch=bool(body.get("auto_switch", True)),
        )
        return res, 200
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}, 400
    except Exception as exc:
        return {"ok": False, "error": f"绑定套牌失败：{exc}"}, 500


def api_models_unbind_deck(body: Optional[dict[str, Any]] = None) -> tuple[dict[str, Any], int]:
    body = body or {}
    try:
        res = get_training_svc().unbind_model_deck(str(body.get("model_id") or ""))
        return res, 200
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}, 400
    except Exception as exc:
        return {"ok": False, "error": f"解除绑定失败：{exc}"}, 500


def api_deck_preflight(body: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    body = body or {}
    return get_training_svc().preflight_live_deck(
        mode=str(body.get("mode") or ""),
        deck_code=str(body.get("deck_code") or ""),
        deck_name=str(body.get("deck_name") or ""),
        strategy_key=str(body.get("strategy") or ""),
    )


def api_deck_save_live_mode(body: Optional[dict[str, Any]] = None) -> tuple[dict[str, Any], int]:
    from hpc_operator.perception import config as cfg_mod

    body = body or {}
    mode = str(body.get("mode") or "auto").strip().lower()
    if mode not in ("auto", "builtin", "custom"):
        return {"ok": False, "error": f"不支持的套牌匹配模式：{mode}"}, 400

    deck_code = str(body.get("deck_code") or "").strip()
    deck_name = str(body.get("deck_name") or "").strip()
    patch: dict[str, Any] = {"deck_match_mode": mode}

    if mode == "custom" and deck_code:
        from hpc_sim_pilot.deck_utils import parse_pasted_decks

        parsed = parse_pasted_decks(deck_code, default_name=deck_name)
        if parsed:
            deck_code = str(parsed[0]["code"] or deck_code).strip()
            if not deck_name and parsed[0].get("name") and not str(parsed[0]["name"]).startswith("自定义"):
                deck_name = str(parsed[0]["name"])
        patch["custom_deck_code"] = deck_code
        patch["custom_deck_name"] = deck_name
    elif "deck_code" in body:
        patch["custom_deck_code"] = deck_code
        patch["custom_deck_name"] = deck_name

    cfg_mod.save_hearthpilot_settings(patch)

    # Align strategy key when currently in HearthPilot mode
    cur_strat = cfg_mod.strategy_setting()
    if not cur_strat or cur_strat.startswith("hearthpilot:"):
        target_strat = ""
        if mode == "auto":
            target_strat = "hearthpilot:auto"
        elif mode == "custom":
            target_strat = "hearthpilot:custom"
        elif mode == "builtin":
            req_strat = str(body.get("strategy") or "").strip()
            if req_strat.startswith("hearthpilot:") and req_strat not in ("hearthpilot:auto", "hearthpilot:custom"):
                target_strat = req_strat
        if target_strat:
            try:
                cfg_mod.save_strategy_setting(target_strat)
            except KeyError:
                pass

    preflight = get_training_svc().preflight_live_deck(
        mode=mode,
        deck_code=patch.get("custom_deck_code", ""),
        deck_name=patch.get("custom_deck_name", ""),
    )
    return {
        "ok": True,
        "mode": mode,
        "preflight": preflight,
        "strategy": {"key": cfg_mod.strategy_setting(), "label": cfg_mod.strategy_label()},
    }, 200


def apply_live_deck_preflight_before_start(strategy_key: str) -> tuple[bool, str, str]:
    """Run FasterStone card-pool preflight and deckstring->model auto-switching before starting HearthPilot.

    Returns `(ok, error_or_note, resolved_strategy_key)`.
    """
    from hpc_operator.perception import config as cfg_mod

    sk = str(strategy_key or cfg_mod.strategy_setting() or "").strip()
    if not sk.startswith("hearthpilot:"):
        return True, "", sk

    svc = get_training_svc()
    pf = svc.preflight_live_deck(strategy_key=sk)
    status = str(pf.get("status") or "")

    if status == "missing_cards":
        return False, str(pf.get("message") or "当前套牌包含 FasterStone 未收录卡牌，已拦截启动。"), sk
    if status == "invalid_code":
        return False, str(pf.get("error") or "自定义套牌码无效，请检查后重试。"), sk

    resolved_sk = sk
    if status == "builtin_matched" and pf.get("builtin_strategy_key"):
        bsk = str(pf["builtin_strategy_key"])
        if sk in ("hearthpilot:auto", "hearthpilot:custom") or pf.get("mode") == "auto":
            resolved_sk = bsk
            try:
                cfg_mod.save_strategy_setting(resolved_sk)
            except KeyError:
                pass
            state.log("SYS", f"[套牌预检] 自动匹配内置套牌「{pf.get('builtin_deck_name')}」（30/30 卡池通过）")
    elif status == "bound_custom" and isinstance(pf.get("bound_model"), dict):
        bm = pf["bound_model"]
        bm_id = str(bm.get("id") or "")
        bm_name = str(bm.get("display_name") or bm_id)
        try:
            active = svc.active_inference_model()
            if not active or active.get("id") != bm_id:
                svc.activate_inference_model(bm_id)
                state.LIVE_SERVICES_CACHE["pilot_ts"] = 0.0
                state.LIVE_SERVICES_CACHE["ts"] = 0.0
                state.log(
                    "SYS",
                    f"[自动切模] 套牌「{pf.get('deck_name')}」命中已绑定专属模型「{bm_name}」，已自动切换生效。",
                )
            else:
                state.log(
                    "SYS",
                    f"[套牌预检] 套牌「{pf.get('deck_name')}」已就绪（专属模型：{bm_name} · 30/30 卡池通过）。",
                )
        except Exception as exc:
            state.log("WARN", f"[自动切模] 切换专属模型「{bm_name}」失败，将继续使用当前模型：{exc}")
    elif status == "ood_standard":
        state.log(
            "WARN",
            f"[套牌预检] 当前标准套牌「{pf.get('deck_name')}」不在内置 52 套内（30/30 卡池通过），"
            "通用模型先验可能存在偏差；建议在「模型训练与评测 → 新建训练任务 → 自定义卡组」中一键微调专属模型。",
        )

    return True, "", resolved_sk
