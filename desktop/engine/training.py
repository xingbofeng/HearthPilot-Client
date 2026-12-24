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
    from hpc_sim_pilot.deck_utils import preview_builtin_or_custom_deck

    body = body or {}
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
