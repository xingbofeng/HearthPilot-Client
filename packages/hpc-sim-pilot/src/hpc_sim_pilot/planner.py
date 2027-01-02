"""Decoupled Decision Layer adapter wrapping the bundled `HearthPilot/` engine.

Design invariants
-----------------
1. **Strict decoupling**: This adapter ONLY communicates with the Operation Layer
   through `DecisionEnginePort` / `StrategyPlannerPort` (`ProposedAction`, `SlotRef`,
   `ActionKind`, 0-based mulligan indices). It NEVER imports `click.py`, Quartz,
   or UI coordinates.
2. **Untouched upstream submodule**: `./HearthPilot/` stays pure upstream code
   (optional local patches live in `patches/HearthPilot/`). Upgrading to a new
   HearthPilot checkpoint (`.pt`) or upstream release requires dropping the file
   into `HearthPilot/checkpoints/` (or running `scripts/sync_upstream.py sync-pilot`)
   with ZERO Operation Layer edits.
3. **All edge cases bridged cleanly**:
   - Mulligan PascalCase (`EntityId`/`CardId`/`Cost`), Coin exclusion, Wild fallback
   - Advise 0-based `position` -> Arriver 1-based `SlotRef("board_gap", index=pos+1)`
   - Old God `ACTIVATE_OLD_GOD` (`BE_013t6` alias normalization) & Old God `choose` popup
   - Choose One (`chooseOne=1|2` -> `choice_card_id="#1"|"#2"`)
   - Location targeting hero / board minion / friendly hand card (`hand_slot`)
   - Trade vs Prepare (`TRADE_CARD` vs `PREPARE_CARD` -> `"预备"` postcondition)
   - Assemble 2x2 modal anti-stall Vision OCR fallback via injectable probe
   - Live `winProb` / `neuralWinProb` bridged to concede rules
"""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional

from hpc_operator.perception import config
from hpc_operator.core.adapters.legacy.card_queries import card_name, card_text
from hpc_operator.core.adapters.legacy.recommendation import ordered_board
from hpc_operator.core.domain.recommendation import ActionKind, ProposedAction, SlotRef
from hpc_operator.perception.power_log import find_last_create_game_offset, find_latest_power_log

from .paths import resolve_dotnet_cli, resolve_workspace_roots
from .official_bundle import (
    OFFICIAL_BUNDLE_DISPLAY_NAME,
    OFFICIAL_BUNDLE_SENTINEL,
    inspect_official_bundle,
    is_official_bundle_spec,
)

PROJECT_ROOT, ARRIVER_ROOT, DEFAULT_PILOT_ROOT = resolve_workspace_roots()
_OLD_GOD_ABILITY_ALIASES = {"BE_013t6": "BE_013t3"}
_ASSEMBLE_CARD_IDS = frozenset({
    "BE_004", "BE_044", "BE_045", "BE_087", "BE_114",
    "BE_229", "BE_257", "BE_262", "BE_553", "BE_571",
    "BE_702", "BE_740", "BE_851",
})
_EITHER_SIDE_CARD_IDS = frozenset({
    "CAP_004", "JAIL_442", "JAIL_452", "JAIL_455", "JAIL_461",
})


def _is_assemble_card(card_id: Optional[str]) -> bool:
    cid = str(card_id or "").strip()
    if not cid:
        return False
    if cid in _ASSEMBLE_CARD_IDS:
        return True
    try:
        txt = card_text(cid) or ""
        return "<b>拼装" in txt or "拼装</b>" in txt
    except Exception:
        return False


def _is_either_side_card(card_id: Optional[str]) -> bool:
    cid = str(card_id or "").strip()
    if not cid:
        return False
    if cid in _EITHER_SIDE_CARD_IDS:
        return True
    try:
        txt = card_text(cid) or ""
        return "任意一侧" in txt or "either side" in txt.lower()
    except Exception:
        return False


def ensure_hearthstone_logging(
    pilot_root: str | Path | None = None,
    logs_root: str | Path | None = None,
) -> dict[str, Any]:
    """Ensure Hearthstone's `log.config` ([Power]/[LoadingScreen]/[Decks]) and
    `client.config` (`FileSizeLimit.Int=-1`) are provisioned on macOS & Windows.
    """
    result: dict[str, Any] = {
        "log_config_path": "",
        "log_config_changed": False,
        "client_config_path": "",
        "client_config_changed": False,
    }
    try:
        root = _effective_pilot_root(pilot_root)
        _ensure_pilot_client_on_path(root)
        import hs_config as _pilot_hs_config

        log_cfg, log_changed = _pilot_hs_config.ensure_log_config()
        result["log_config_path"] = str(log_cfg) if log_cfg else ""
        result["log_config_changed"] = bool(log_changed)

        eff_logs = str(logs_root or getattr(config, "HEARTHSTONE_LOG_ROOT", "") or "").strip() or None
        cli_cfg, cli_changed = _pilot_hs_config.ensure_client_config(logs_root=eff_logs, size_limit=-1)
        result["client_config_path"] = str(cli_cfg) if cli_cfg else ""
        result["client_config_changed"] = bool(cli_changed)
    except Exception:
        pass
    return result
_RE_DECK_HEADER = re.compile(r"(?:^|\s)###\s+(.+?)\s*$")
_RE_DECK_CODE = re.compile(r"(?:^|\s)(AAE[A-Za-z0-9+/=]{16,})\s*$")
_RE_BASE_HERO_ID = re.compile(r"^HERO_\d{2}$")
_RE_GS_POWER_LINE = re.compile(
    r"^(.*GameState\.DebugPrint(?:Power|Game)\(\)\s*-\s*)(.+?)\s*$"
)
_RE_RESET_BARE_PLAYER_UPDATING = re.compile(
    r"^FULL_ENTITY\s*-\s*Updating\s+([^\[\s].*?)\s+CardID=(\S*)\s*$"
)
_RE_RESET_BRACKET_UPDATING = re.compile(
    r"^(?:FULL_ENTITY|SHOW_ENTITY|CHANGE_ENTITY)\s*-\s*Updating\s+(?:Entity=)?\[.*?\bid=(\d+)\b.*?\]\s+CardID=(\S*)\s*$"
)
_RE_CHOICE_CARD_REF = re.compile(
    r"GameState\.DebugPrintEntityChoices\(\)\s*-\s*Entities\[\d+\]=\[.*?\bid=(\d+)\b.*?\bcardId=([^\s\]]+)"
)
_HERO_CLASS_BY_DBF: Optional[dict[int, str]] = None
_BASE_HERO_DBF_BY_CLASS_CACHE: Optional[dict[str, int]] = None


def _load_hero_dbf_tables() -> tuple[dict[int, str], dict[str, int]]:
    """Derive hero skin DBF -> class and class -> base HERO_XX DBF dynamically from cards.json."""
    global _HERO_CLASS_BY_DBF, _BASE_HERO_DBF_BY_CLASS_CACHE
    if _HERO_CLASS_BY_DBF is not None and _BASE_HERO_DBF_BY_CLASS_CACHE is not None:
        return _HERO_CLASS_BY_DBF, _BASE_HERO_DBF_BY_CLASS_CACHE
    class_by_dbf: dict[int, str] = {}
    base_by_class: dict[str, int] = {}
    from hpc_operator.paths import resolve_cards_json_path

    cards_file = resolve_cards_json_path()
    if not cards_file.is_file():
        cards_file = ARRIVER_ROOT / "cards.json" if (ARRIVER_ROOT / "cards.json").is_file() else PROJECT_ROOT / "cards.json"
    if cards_file.is_file():
        try:
            raw = json.loads(cards_file.read_text(encoding="utf-8"))
            if isinstance(raw, list):
                for entry in raw:
                    if not isinstance(entry, dict) or entry.get("type") != "HERO" or "dbfId" not in entry:
                        continue
                    cls = str(entry.get("cardClass") or "").upper()
                    if not cls or cls == "NEUTRAL":
                        continue
                    dbf = int(entry["dbfId"])
                    class_by_dbf[dbf] = cls
                    cid = str(entry.get("id") or "")
                    if _RE_BASE_HERO_ID.match(cid):
                        base_by_class[cls] = dbf
        except Exception:
            pass
    _HERO_CLASS_BY_DBF = class_by_dbf
    _BASE_HERO_DBF_BY_CLASS_CACHE = base_by_class
    return class_by_dbf, base_by_class


def _get_hero_class_by_dbf() -> dict[int, str]:
    return _load_hero_dbf_tables()[0]


def _get_base_hero_dbf_by_class() -> dict[str, int]:
    return _load_hero_dbf_tables()[1]


def _read_varint(buf: bytes, idx: int) -> tuple[int, int]:
    shift = 0
    res = 0
    while True:
        b = buf[idx]
        idx += 1
        res |= (b & 0x7F) << shift
        if not (b & 0x80):
            return res, idx
        shift += 7


def _write_varint(val: int) -> bytes:
    out = bytearray()
    while True:
        b = val & 0x7F
        val >>= 7
        if val:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def deckstring_hero_class(deck_code: str) -> str:
    """Return canonical uppercase Hearthstone class (`MAGE`, `WARRIOR`, ...) from a deckstring."""
    code = (deck_code or "").strip()
    if not code:
        return ""
    try:
        raw = base64.b64decode(code)
        i = 0
        z, i = _read_varint(raw, i)
        ver, i = _read_varint(raw, i)
        _fmt, i = _read_varint(raw, i)
        nh, i = _read_varint(raw, i)
        if z == 0 and ver == 1 and nh == 1:
            hero_dbf, _ = _read_varint(raw, i)
            return str(_get_hero_class_by_dbf().get(hero_dbf) or "")
    except Exception:
        return ""
    return ""


def normalize_deckstring_hero(deck_code: str) -> str:
    """Rewrite cosmetic hero skin DBF IDs in deckstrings to base HERO_01..HERO_11 DBF IDs."""
    code = (deck_code or "").strip()
    if not code:
        return ""
    try:
        raw = base64.b64decode(code)
        i = 0
        z, i = _read_varint(raw, i)
        ver, i = _read_varint(raw, i)
        _fmt, i = _read_varint(raw, i)
        nh, i = _read_varint(raw, i)
        if z == 0 and ver == 1 and nh == 1:
            hero_start = i
            hero_dbf, rest_i = _read_varint(raw, i)
            cls = _get_hero_class_by_dbf().get(hero_dbf)
            base_dbf = _get_base_hero_dbf_by_class().get(cls or "")
            if base_dbf and hero_dbf != base_dbf:
                patched = raw[:hero_start] + _write_varint(base_dbf) + raw[rest_i:]
                return base64.b64encode(patched).decode("ascii")
    except Exception:
        return code
    return code


def deckstring_card_counts(deck_code: str) -> dict[int, int]:
    """Decode a Hearthstone deckstring into `{card_dbf_id: count}` (empty on invalid input)."""
    code = (deck_code or "").strip()
    if not code:
        return {}
    try:
        raw = base64.b64decode(code)
        i = 0
        z, i = _read_varint(raw, i)
        ver, i = _read_varint(raw, i)
        _fmt, i = _read_varint(raw, i)
        if z != 0 or ver != 1:
            return {}
        nh, i = _read_varint(raw, i)
        for _ in range(nh):
            _, i = _read_varint(raw, i)
        counts: dict[int, int] = {}
        n1, i = _read_varint(raw, i)
        for _ in range(n1):
            dbf, i = _read_varint(raw, i)
            counts[dbf] = counts.get(dbf, 0) + 1
        n2, i = _read_varint(raw, i)
        for _ in range(n2):
            dbf, i = _read_varint(raw, i)
            counts[dbf] = counts.get(dbf, 0) + 2
        nn, i = _read_varint(raw, i)
        for _ in range(nn):
            dbf, i = _read_varint(raw, i)
            cnt, i = _read_varint(raw, i)
            counts[dbf] = counts.get(dbf, 0) + cnt
        return counts
    except Exception:
        return {}


def match_live_deck_archetype(
    live_name: str,
    live_code: str,
    decks: dict[str, str],
) -> str:
    """Match a live queued Hearthstone deck (name + deckstring) to the closest catalog archetype."""
    clean_live_name = str(live_name or "").strip()
    live_class = deckstring_hero_class(live_code)
    same_class_decks: dict[str, str] = {}
    for name, code in (decks or {}).items():
        if not live_class or deckstring_hero_class(code) == live_class:
            same_class_decks[name] = code

    if clean_live_name:
        if clean_live_name in same_class_decks:
            return clean_live_name
        hits = [name for name in same_class_decks if name and name in clean_live_name]
        if hits:
            maximal = [h for h in hits if not any(other != h and h in other for other in hits)]
            if len(maximal) == 1:
                return maximal[0]

    live_counts = deckstring_card_counts(live_code)
    if live_counts and same_class_decks:
        best_name = ""
        best_overlap = 0
        for name, ref_code in same_class_decks.items():
            ref_counts = deckstring_card_counts(ref_code)
            if not ref_counts:
                continue
            overlap = sum(
                min(cnt, ref_counts[dbf]) for dbf, cnt in live_counts.items() if dbf in ref_counts
            )
            if overlap > best_overlap:
                best_overlap = overlap
                best_name = name
        if best_name and best_overlap >= 12:
            return best_name

    return clean_live_name or (next(iter(same_class_decks), "") if same_class_decks else "")


def parse_decks_log_file(decks_log_path: str | Path | None) -> tuple[dict[str, str], str]:
    """Parse Hearthstone `Decks.log` -> `(deck_codes_by_name, last_queued_deck_name)`."""
    if not decks_log_path:
        return {}, ""
    p = Path(decks_log_path)
    if not p.is_file():
        return {}, ""
    codes: dict[str, str] = {}
    last_queued = ""
    pending_finding = False
    cur_header = ""
    try:
        text = p.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return {}, ""
    for line in text.splitlines():
        low = line.lower()
        if "finding game with deck" in low:
            pending_finding = True
            cur_header = ""
            continue
        if "deck contents received" in low:
            pending_finding = False
            cur_header = ""
            continue
        m_hdr = _RE_DECK_HEADER.search(line)
        if m_hdr:
            name = m_hdr.group(1).strip()
            if name:
                cur_header = name
                if pending_finding:
                    last_queued = name
                    pending_finding = False
            continue
        m_code = _RE_DECK_CODE.search(line)
        if m_code and cur_header:
            codes[cur_header] = normalize_deckstring_hero(m_code.group(1).strip())
    return codes, last_queued


def _find_latest_decks_log() -> Optional[Path]:
    log_root = str(getattr(config, "HEARTHSTONE_LOG_ROOT", "") or "").strip()
    if not log_root:
        try:
            log_root = str((config.load_config() or {}).get("log_root") or "").strip()
        except Exception:
            log_root = ""
    if not log_root:
        return None
    power = find_latest_power_log(log_root)
    if power is not None:
        cand = Path(power).resolve().parent / "Decks.log"
        if cand.is_file():
            return cand
    try:
        root = Path(log_root).expanduser()
        if not root.is_dir():
            return None
        direct = root / "Decks.log"
        if direct.is_file():
            return direct
        matches = sorted(root.glob("Hearthstone_*/Decks.log"))
    except OSError:
        return None
    return matches[-1] if matches else None


_PILOT_DYNAMIC_MODULES = (
    "train_autostone",
    "eval_autostone",
    "autostone_gpu_server",
    "decision_client",
    "power_log_parser",
    "hs_config",
    "profiles",
)


def evict_pilot_module_cache(pilot_root: str | Path | None = None) -> None:
    """Clear cached Python modules loaded from a previous HearthPilot directory.

    Ensures switching between built-in `vendor/HearthPilot` and a custom modded
    fork directory never mixes incompatible `AutoConfig` / client definitions.
    """
    for mod_name in _PILOT_DYNAMIC_MODULES:
        sys.modules.pop(mod_name, None)
    if pilot_root:
        root = Path(pilot_root).expanduser().resolve()
        for sub in (root / "client", root / "exp"):
            s = str(sub)
            if sub.is_dir():
                if s in sys.path:
                    sys.path.remove(s)
                sys.path.insert(0, s)


def _ensure_pilot_client_on_path(pilot_root: Path) -> None:
    client_dir = str((pilot_root / "client").resolve())
    if sys.path and sys.path[0] == client_dir:
        return
    if client_dir in sys.path:
        sys.path.remove(client_dir)
    sys.path.insert(0, client_dir)


def _resolve_dotnet(configured: str = "") -> Optional[str]:
    if configured and Path(configured).expanduser().is_file():
        return str(Path(configured).expanduser().resolve())
    binary = "dotnet.exe" if sys.platform == "win32" else "dotnet"
    candidates: list[Path] = []
    if env_root := os.environ.get("DOTNET_ROOT"):
        candidates.append(Path(env_root) / binary)
    candidates.append(Path.home() / ".dotnet" / binary)
    if sys.platform != "win32":
        try:
            import pwd

            pw_home = Path(pwd.getpwuid(os.getuid()).pw_dir)
            if pw_home != Path.home():
                candidates.append(pw_home / ".dotnet" / binary)
        except Exception:
            pass
    candidates.extend([
        Path("/usr/local/share/dotnet/dotnet"),
        Path("/opt/homebrew/bin/dotnet"),
    ])
    for cand in candidates:
        try:
            if cand.is_file():
                return str(cand.resolve())
        except OSError:
            continue
    return shutil.which("dotnet")


def list_checkpoints(pilot_root: str | Path | None = None) -> list[Path]:
    """Return installed `.pt` checkpoints sorted newest-mtime first."""
    root = Path(pilot_root).expanduser() if pilot_root else _effective_pilot_root()
    ckpt_dir = root / "checkpoints"
    if not ckpt_dir.is_dir():
        return []
    files = [p for p in ckpt_dir.glob("*.pt") if p.is_file()]
    files.sort(key=lambda p: (p.stat().st_mtime, p.name), reverse=True)
    return files


def _effective_pilot_root(explicit: str | Path | None = None) -> Path:
    if explicit:
        return Path(explicit).expanduser().resolve()
    cfg = config.hearthpilot_settings()
    raw = str(cfg.get("pilot_root") or "").strip()
    if raw:
        p = Path(raw).expanduser()
        return p.resolve() if p.is_absolute() else (PROJECT_ROOT / p).resolve()
    return DEFAULT_PILOT_ROOT.resolve()


def resolve_hearthpilot_paths(
    *,
    pilot_root: str | Path | None = None,
    checkpoint: str | Path | None = None,
    deck_file: str | Path | None = None,
    dotnet_bin: str | None = None,
) -> dict[str, Any]:
    """Resolve all bundled HearthPilot artifacts with env / ui_config overrides."""
    cfg = config.hearthpilot_settings()
    root = _effective_pilot_root(pilot_root)
    exp_dir = root / "exp"
    client_dir = root / "client"
    worker_dll = exp_dir / "bin" / "Release" / "net10.0" / "Experiment.dll"
    runtime = os.getenv("HPC_RUNTIME")
    bundled = bool(runtime and root == DEFAULT_PILOT_ROOT.resolve())
    if bundled:
        worker_dll = Path(runtime) / "experiment" / "Experiment.dll"
    bridge_py = exp_dir / "autostone_advisor_bridge.py"

    raw_ckpt = str(checkpoint or cfg.get("checkpoint") or "").strip()
    bundle_info = inspect_official_bundle(PROJECT_ROOT, root, verify_sha256=False)
    bundle_requested = (not raw_ckpt) or is_official_bundle_spec(raw_ckpt)
    model_mode = "checkpoint"
    bundle_work_root: Optional[Path] = None
    bundle_tokenizer: Optional[Path] = None
    ckpt_path: Optional[Path] = None

    if bundle_requested and bundle_info["ready"]:
        model_mode = "ensemble"
        bundle_work_root = Path(bundle_info["work_root"]).resolve()
        bundle_tokenizer = (
            Path(bundle_info["tokenizer_path"]).resolve()
            if bundle_info.get("tokenizer_path")
            else None
        )
        ckpt_path = Path(bundle_info["base_checkpoint_path"]).resolve()
    elif raw_ckpt and not is_official_bundle_spec(raw_ckpt):
        cand = Path(raw_ckpt).expanduser()
        if not cand.is_absolute():
            for base in (root / "checkpoints", root, PROJECT_ROOT):
                trial = (base / cand).resolve()
                if trial.is_file():
                    cand = trial
                    break
            else:
                cand = (root / cand).resolve()
        ckpt_path = cand
    else:
        found = list_checkpoints(root)
        if found:
            ckpt_path = found[0]
        elif bundle_info["supported"]:
            model_mode = "ensemble"
            ckpt_path = None
        else:
            default_found = list_checkpoints(DEFAULT_PILOT_ROOT) if root != DEFAULT_PILOT_ROOT.resolve() else []
            ckpt_path = default_found[0] if default_found else None

    raw_decks = str(deck_file or cfg.get("deck_file") or "").strip()
    if raw_decks:
        dp = Path(raw_decks).expanduser()
        decks_path = dp.resolve() if dp.is_absolute() else (exp_dir / dp).resolve()
    else:
        decks_path = (exp_dir / "standard-decks-v3722.json").resolve()
        if not decks_path.is_file():
            candidates = sorted(exp_dir.glob("standard-decks*.json"), reverse=True)
            if candidates:
                decks_path = candidates[0].resolve()

    if bundled:
        dotnet = resolve_dotnet_cli()
    else:
        dotnet = _resolve_dotnet(str(dotnet_bin or cfg.get("dotnet_bin") or "")) or resolve_dotnet_cli()

    return {
        "pilot_root": root,
        "client_dir": client_dir,
        "exp_dir": exp_dir,
        "bridge_py": bridge_py,
        "worker_dll": worker_dll,
        "checkpoint": ckpt_path,
        "decks_file": decks_path,
        "dotnet_bin": dotnet,
        "device": str(cfg.get("device") or "auto"),
        "ev_rerank_top": int(cfg.get("ev_rerank_top", 4)),
        "ev_prior_lambda": float(cfg.get("ev_prior_lambda", 0.002)),
        "model_mode": model_mode,
        "bundle_work_root": bundle_work_root,
        "bundle_tokenizer": bundle_tokenizer,
        "official_bundle_supported": bool(bundle_info["supported"]),
        "official_bundle_ready": bool(bundle_info["ready"]),
    }


def probe_hearthpilot_environment(pilot_root: str | Path | None = None) -> dict[str, Any]:
    """Read-only environment readiness probe used by selfcheck / hsctl / web_ui."""
    paths = resolve_hearthpilot_paths(pilot_root=pilot_root)
    missing: list[str] = []
    if not paths["bridge_py"].is_file():
        missing.append(f"桥接脚本缺失 ({paths['bridge_py']})")
    if not paths["worker_dll"].is_file():
        missing.append(f".NET Worker 缺失 ({paths['worker_dll']})")
    if not paths["checkpoint"] or not Path(paths["checkpoint"]).is_file():
        if paths.get("official_bundle_supported") and not paths.get("official_bundle_ready"):
            missing.append("官方冠军集成权重尚未下载（请在「模型管理」或「切换模型」中一键下载）")
        else:
            missing.append(f"模型权重缺失 ({paths['checkpoint']})")
    if not paths["decks_file"].is_file():
        missing.append(f"卡组词表缺失 ({paths['decks_file']})")
    if not paths["dotnet_bin"]:
        missing.append("未找到 .NET 10 runtime (dotnet)")

    torch_device = "unavailable"
    try:
        from .hardware import probe_torch_runtime_subprocess

        tinfo = probe_torch_runtime_subprocess()
        if not tinfo.get("torch_ok"):
            missing.append("PyTorch 未安装")
        elif tinfo.get("cuda_ok"):
            torch_device = "cuda"
        elif tinfo.get("mps_ok"):
            torch_device = "mps"
        else:
            torch_device = "cpu"
    except Exception:
        missing.append("PyTorch 未安装")

    ready = not missing
    is_ensemble = paths.get("model_mode") == "ensemble"
    ckpt_name = (
        OFFICIAL_BUNDLE_DISPLAY_NAME
        if is_ensemble
        else (Path(paths["checkpoint"]).name if paths["checkpoint"] else "无")
    )
    dotnet_name = Path(paths["dotnet_bin"]).name if paths.get("dotnet_bin") else "未安装"
    is_custom_root = Path(paths["pilot_root"]).resolve() != DEFAULT_PILOT_ROOT.resolve()
    engine_label = (
        f"自定义引擎就绪（{Path(paths['pilot_root']).name} · 权重 {ckpt_name} · 设备 {torch_device} · .NET {dotnet_name}）"
        if is_custom_root
        else f"内置就绪（权重 {ckpt_name} · 设备 {torch_device} · .NET {dotnet_name}）"
    )
    summary = engine_label if ready else "；".join(missing)
    hint = (
        ""
        if ready
        else "请在界面「模型管理」或「切换模型」中一键下载官方权重，或运行 `uv run python scripts/env_bootstrap.py` 检查环境。"
    )
    return {
        "ready": ready,
        "summary": summary,
        "hint": hint,
        "device": torch_device,
        "checkpoint": OFFICIAL_BUNDLE_SENTINEL if is_ensemble else (str(paths["checkpoint"]) if paths["checkpoint"] else ""),
        "checkpoints": [p.name for p in list_checkpoints(paths["pilot_root"])],
        "model_mode": paths.get("model_mode", "checkpoint"),
        "official_bundle_supported": bool(paths.get("official_bundle_supported")),
        "official_bundle_ready": bool(paths.get("official_bundle_ready")),
        "worker_dll": str(paths["worker_dll"]),
        "dotnet_bin": paths["dotnet_bin"] or "",
        "pilot_root": str(paths["pilot_root"]),
        "is_custom_pilot_root": is_custom_root,
    }


def _load_deck_catalog(pilot_root: Path) -> tuple[dict[str, dict[str, Any]], dict[str, str]]:
    """Load named profiles from config.example.json + standard-decks-*.json."""
    profiles: dict[str, dict[str, Any]] = {}
    example_cfg = pilot_root / "client" / "config.example.json"
    if example_cfg.is_file():
        try:
            data = json.loads(example_cfg.read_text(encoding="utf-8"))
            if isinstance(data.get("profiles"), dict):
                for name, p in data["profiles"].items():
                    if isinstance(p, dict):
                        profiles[name] = dict(p)
        except Exception:
            pass
    decks: dict[str, str] = {}
    paths = resolve_hearthpilot_paths(pilot_root=pilot_root)
    if paths["decks_file"].is_file():
        try:
            raw = json.loads(paths["decks_file"].read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                decks = {str(k): str(v) for k, v in raw.items()}
        except Exception:
            pass
    return profiles, decks


def list_strategy_labels(pilot_root: str | Path | None = None) -> dict[str, str]:
    """Return selectable trained HearthPilot decks dynamically from `standard-decks-*.json`."""
    root = _effective_pilot_root(pilot_root)
    profiles, decks = _load_deck_catalog(root)
    labels: dict[str, str] = {}
    for deck_name in decks:
        labels[f"hearthpilot:{deck_name}"] = f"HearthPilot · {deck_name}"
    for name, prof in profiles.items():
        deck_name = str(prof.get("deck_name") or name)
        key = f"hearthpilot:{deck_name}"
        if key not in labels:
            labels[key] = f"HearthPilot · {deck_name}"
    return labels


def list_strategy_deck_codes(pilot_root: str | Path | None = None) -> dict[str, str]:
    """Return `hearthpilot:<deck_name>` -> Hearthstone deckstring (`AAECA...`)."""
    root = _effective_pilot_root(pilot_root)
    profiles, decks = _load_deck_catalog(root)
    codes: dict[str, str] = {}
    for deck_name, code in decks.items():
        if code:
            codes[f"hearthpilot:{deck_name}"] = str(code).strip()
    for name, prof in profiles.items():
        deck_name = str(prof.get("deck_name") or name)
        key = f"hearthpilot:{deck_name}"
        if key not in codes:
            raw_code = str(prof.get("deck_code") or decks.get(deck_name) or "").strip()
            if raw_code:
                codes[key] = raw_code
    return codes


def _safe_card_name(card_id: Optional[str]) -> str:
    if not card_id:
        return ""
    try:
        return card_name(card_id) or str(card_id)
    except Exception:
        return str(card_id)


def _normalize_old_god_ability(ability_id: Optional[str]) -> Optional[str]:
    if not ability_id:
        return None
    text = str(ability_id).strip()
    return _OLD_GOD_ABILITY_ALIASES.get(text, text)


def _extract_win_prob_percent(resp: Optional[dict[str, Any]]) -> Optional[float]:
    if not isinstance(resp, dict):
        return None
    raw = resp.get("winProb")
    if raw is None:
        raw = resp.get("neuralWinProb")
    if raw is None:
        return None
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return None
    if val != val:  # NaN
        return None
    if 0.0 <= val <= 1.0:
        return round(val * 100.0, 2)
    return round(max(0.0, min(100.0, val)), 2)


class HearthPilotPlanner:
    """Native `DecisionEnginePort` backed by the bundled `hearthpilot/` engine.

    Parameters
    ----------
    strategy_key:
        Optional strategy key (e.g. `"hearthpilot"` or `"hearthpilot:克苏恩德"`).
    log_path:
        Optional fixed `Power.log` path (for deterministic offline replay). When
        omitted, dynamically tails `find_latest_power_log(config.HEARTHSTONE_LOG_ROOT)`.
    client:
        Optional pre-built / mock `DecisionClient` for unit testing.
    assemble_detector:
        Optional callback `() -> bool` detecting the 2x2 Assemble modal (defaults
        to `OperationLayer.detect_assemble_panel` on macOS).
    respect_wall_timers:
        True in live gameplay (honors HearthPilot's `PowerTaskList` settle timers);
        False in fast offline log replay.
    """

    def __init__(
        self,
        *,
        strategy_key: Optional[str] = None,
        pilot_root: str | Path | None = None,
        checkpoint: str | Path | None = None,
        device: Optional[str] = None,
        log_path: str | Path | None = None,
        client: Any = None,
        assemble_detector: Optional[Callable[[], bool]] = None,
        assemble_stall_seconds: float = 2.5,
        respect_wall_timers: bool = True,
        report: Callable[[str], None] = print,
        clock: Callable[[], float] = time.monotonic,
        source_mode: str = "auto",
        sample_store: Any = None,
    ) -> None:
        self._strategy_key = (
            strategy_key if strategy_key is not None else config.strategy_setting()
        )
        self._pilot_root_override = pilot_root
        self._checkpoint_override = checkpoint
        self._device_override = device
        self._fixed_log_path = Path(log_path).expanduser().resolve() if log_path else None
        self._injected_client = client
        self._client = client
        self._assemble_detector = assemble_detector
        self._assemble_stall_seconds = max(0.5, float(assemble_stall_seconds))
        self._respect_wall_timers = bool(respect_wall_timers)
        self._report = report
        self._clock = clock
        self._source_mode = str(source_mode or "auto")
        self._sample_store = sample_store

        self._lock = threading.RLock()
        self._client_init_lock = threading.Lock()
        self._client_init_done = threading.Event()
        self._client_init_done.set()
        self._abort_startup = threading.Event()
        self._starting_client: Any = None
        self._client_warming: bool = False
        self._client_last_error: Optional[str] = None
        self._paths = resolve_hearthpilot_paths(
            pilot_root=self._pilot_root_override,
            checkpoint=self._checkpoint_override,
        )
        _ensure_pilot_client_on_path(self._paths["pilot_root"])

        from power_log_parser import PowerLogTracker

        deck_name, deck_cards, deck_code = self._resolve_deck_profile(self._strategy_key)
        self._tracker = PowerLogTracker(
            deck_name=deck_name,
            own_deck_cards=deck_cards,
            deck_code=deck_code,
        )
        self._tailed_path: Optional[Path] = None
        self._tailed_offset: int = 0
        self._decks_log_mtime_ns: int = 0
        self._last_decks_log_path: Optional[Path] = None
        self._active_local_deck_label: str = deck_name
        self._last_win_prob: Optional[float] = None
        self._last_win_prob_turn: Optional[int] = None
        self._no_request_since: Optional[float] = None
        self._last_assemble_probe_at: float = 0.0
        self._assemble_cycle_idx: int = 0
        self._action_seq: int = 0
        self.is_waiting_animation: bool = False
        self._last_logged_plan_sig: Optional[tuple[Any, ...]] = None
        self._in_game_reset_block: bool = False
        self._game_reset_block_depth: int = 0
        self._rewind_stale_cards: Optional[dict[int, str]] = None
        self._timeline_choice_cache: dict[tuple[int, str], tuple[ActionKind, Optional[float]]] = {}
        self._cached_follow_choice: Optional[tuple[int, str, dict[str, Any]]] = None
        self._warmup_started: bool = False
        if self._fixed_log_path is None and self._injected_client is None:
            ensure_hearthstone_logging(self._paths["pilot_root"])

    def _current_live_hero_class(self) -> str:
        """Return our uppercase hero class in the active Power.log match, or '' if unknown."""
        try:
            if not getattr(self._tracker, "in_game", False):
                return ""
            local_pid = getattr(self._tracker, "local_player_id", None)
            if not local_pid:
                return ""
            return str(self._tracker._hero_class_of(local_pid) or "").strip().upper()
        except Exception:
            return ""

    def set_strategy_key(self, strategy_key: str) -> None:
        """Update the configured HearthPilot deck key and realign the live tracker."""
        with self._lock:
            self._strategy_key = str(strategy_key or "").strip()
            self._decks_log_mtime_ns = 0
            deck_name, deck_cards, deck_code = self._resolve_deck_profile(
                self._strategy_key,
                decks_log_path=self._last_decks_log_path,
                allow_cross_class=self._last_decks_log_path is not None,
                expected_hero_class=self._current_live_hero_class(),
            )
            self._tracker.set_deck(deck_name, deck_cards, deck_code)
            self._active_local_deck_label = deck_name

    def _resolve_deck_profile(
        self,
        strategy_key: str,
        *,
        decks_log_path: Optional[Path] = None,
        allow_cross_class: bool = False,
        expected_hero_class: str = "",
    ) -> tuple[str, list[str], str]:
        profiles, decks = _load_deck_catalog(self._paths["pilot_root"])
        deck_name = ""
        if ":" in str(strategy_key or ""):
            deck_name = str(strategy_key).split(":", 1)[1].strip()
        elif str(strategy_key or "").strip() in decks:
            deck_name = str(strategy_key).strip()

        # Support first-class live auto-detection (`hearthpilot:auto`) and custom deckstring (`hearthpilot:custom`)
        if deck_name in ("auto", "custom"):
            hp_cfg = {}
            try:
                hp_cfg = dict(config.hearthpilot_settings() or {})
            except Exception:
                hp_cfg = {}
            if deck_name == "custom":
                raw_custom = normalize_deckstring_hero(str(hp_cfg.get("custom_deck_code") or "").strip())
                custom_lbl = str(hp_cfg.get("custom_deck_name") or "").strip() or "自定义套牌"
                if raw_custom:
                    matched_name = match_live_deck_archetype(custom_lbl, raw_custom, decks) or custom_lbl
                    return matched_name, [], raw_custom
            local_codes, last_queued = parse_decks_log_file(
                decks_log_path or _find_latest_decks_log()
            )
            chosen_name = last_queued if (last_queued and last_queued in local_codes) else (
                list(local_codes.keys())[-1] if local_codes else ""
            )
            if chosen_name and chosen_name in local_codes:
                live_code = local_codes[chosen_name]
                live_class = deckstring_hero_class(live_code)
                exp_class = str(expected_hero_class or "").strip().upper()
                if live_code and (not exp_class or not live_class or live_class == exp_class):
                    matched_name = (
                        match_live_deck_archetype(chosen_name, live_code, decks)
                        or chosen_name
                        or "自定义套牌"
                    )
                    return matched_name, [], live_code
            # No Decks.log entry yet in auto mode -> keep first deck placeholder until match starts
            if deck_name == "auto" and decks:
                first_name = next(iter(decks), "防战")
                return first_name, [], normalize_deckstring_hero(decks.get(first_name, ""))

        if deck_name:
            trained_cards: list[str] = []
            trained_code = ""
            for prof in profiles.values():
                if str(prof.get("deck_name") or "") == deck_name:
                    trained_cards = list(prof.get("own_deck_cards") or ())
                    trained_code = normalize_deckstring_hero(str(prof.get("deck_code") or ""))
                    break
            if not trained_code and deck_name in decks:
                trained_code = normalize_deckstring_hero(decks[deck_name])
            if trained_code or trained_cards:
                # Sync the live 30-card deckstring from Hearthstone's `Decks.log`.
                # - Same hero class: always preserve the selected trained deck label with exact live cards.
                # - Different hero class (when `allow_cross_class=True` during live match sync):
                #   auto-follow the queued deck in `Decks.log` (matching closest catalog archetype by name
                #   or card overlap) so forgetting to switch the UI deck dropdown never feeds a wrong class
                #   into the simulator.
                if decks_log_path is not None or (self._fixed_log_path is None and self._injected_client is None):
                    local_codes, last_queued = parse_decks_log_file(
                        decks_log_path or _find_latest_decks_log()
                    )
                    if last_queued and last_queued in local_codes:
                        live_code = local_codes[last_queued]
                        live_class = deckstring_hero_class(live_code)
                        trained_class = deckstring_hero_class(trained_code)
                        exp_class = str(expected_hero_class or "").strip().upper()
                        if live_code and live_class:
                            if exp_class and live_class != exp_class:
                                pass
                            elif trained_class and live_class == trained_class:
                                return deck_name, [], live_code
                            elif allow_cross_class:
                                matched_name = (
                                    match_live_deck_archetype(last_queued, live_code, decks)
                                    or last_queued
                                    or deck_name
                                )
                                return matched_name, [], live_code
                return deck_name, trained_cards, trained_code

        # Unit test / offline replay fallback ONLY (live runtime requires user selection in Web UI)
        if self._injected_client is not None or self._fixed_log_path is not None:
            first_name = next(iter(decks), "防战")
            return first_name, [], normalize_deckstring_hero(decks.get(first_name, ""))

        raise ValueError("未选择 HearthPilot 训练卡组，请先在 Web 界面中选择并确认本局使用的训练卡组。")

    def _reconcile_tracker_deck_with_live_hero(self) -> None:
        """Guard against a stale pre-game Decks.log mismatch once Power.log reveals our actual hero class."""
        actual_class = self._current_live_hero_class()
        if not actual_class:
            return
        current_class = deckstring_hero_class(getattr(self._tracker, "deck_code", ""))
        if current_class and current_class == actual_class:
            return
        archetype, cards, code = self._resolve_deck_profile(
            self._strategy_key,
            decks_log_path=self._last_decks_log_path,
            allow_cross_class=self._last_decks_log_path is not None,
            expected_hero_class=actual_class,
        )
        if code and deckstring_hero_class(code) == actual_class:
            prev = self._tracker.deck_name
            self._tracker.set_deck(archetype, cards, code)
            self._active_local_deck_label = archetype
            if prev != archetype:
                self._report(f"[HearthPilot] 已按本局英雄职业自动对齐卡组：{archetype}")

    def sync_decks_log(self, decks_log_path: Path) -> None:
        if not decks_log_path.is_file():
            return
        try:
            mtime_ns = decks_log_path.stat().st_mtime_ns
        except OSError:
            return
        self._last_decks_log_path = decks_log_path
        if mtime_ns == self._decks_log_mtime_ns:
            return
        self._decks_log_mtime_ns = mtime_ns
        archetype, cards, code = self._resolve_deck_profile(
            self._strategy_key,
            decks_log_path=decks_log_path,
            allow_cross_class=True,
            expected_hero_class=self._current_live_hero_class(),
        )
        if code and (archetype != self._tracker.deck_name or code != self._tracker.deck_code):
            prev_deck = self._tracker.deck_name
            self._tracker.set_deck(archetype, cards, code)
            self._active_local_deck_label = archetype
            if prev_deck != archetype:
                self._report(
                    f"[HearthPilot] 检测到实盘排入套牌「{archetype}」，已自动跟随其 30 张实盘构筑"
                )
            try:
                from .deck_utils import check_deck_pool_coverage

                cov = check_deck_pool_coverage(code, name=archetype, pilot_root=self._paths["pilot_root"])
                if not cov.get("pool_ok") and cov.get("missing_cards"):
                    miss_names = "、".join(str(m.get("name") or "") for m in cov["missing_cards"][:5])
                    self._report(
                        f"[HearthPilot][缺卡拦截预警] 套牌「{archetype}」含 {cov['missing_unique_count']} 种"
                        f"（{cov['missing_total_count']} 张）FasterStone 未收录卡牌（{miss_names}），"
                        "该局可能无法本地推理，狂野模式请切换至 Windows 盒子参考源或外部 SDK 策略。"
                    )
            except Exception:
                pass

    # --------------------------------------------------------- Lifecycle & Hot Reload
    def _ensure_lifecycle_state(self) -> None:
        if not hasattr(self, "_client_init_lock"):
            self._client_init_lock = threading.Lock()
        if not hasattr(self, "_client_init_done"):
            ev = threading.Event()
            ev.set()
            self._client_init_done = ev
        if not hasattr(self, "_abort_startup"):
            self._abort_startup = threading.Event()
        if not hasattr(self, "_starting_client"):
            self._starting_client = None
        if not hasattr(self, "_client_warming"):
            self._client_warming = False
        if not hasattr(self, "_client_last_error"):
            self._client_last_error = None

    @property
    def is_warming_up(self) -> bool:
        """True while the HearthPilot bridge subprocess is actively cold-loading."""
        return bool(getattr(self, "_client_warming", False))

    def cancel_startup(self) -> None:
        """Abort any in-flight cold startup without blocking on `self._lock`."""
        self._ensure_lifecycle_state()
        self._abort_startup.set()
        starting = self._starting_client
        if starting is not None:
            self._stop_client(starting)

    def _call_ensure_client(self, *, stopped: Optional[Callable[[], bool]] = None):
        if stopped is None:
            return self._ensure_client()
        try:
            return self._ensure_client(stopped=stopped)
        except TypeError:
            return self._ensure_client()

    def _model_display_label(self, paths: dict[str, Any]) -> str:
        if paths.get("model_mode") == "ensemble":
            return f"{OFFICIAL_BUNDLE_DISPLAY_NAME}（8 份权重）"
        ckpt = paths.get("checkpoint")
        return Path(str(ckpt)).name if ckpt else "HearthPilot 模型"

    def _resolve_expected_device(self, paths: dict[str, Any]) -> str:
        requested = str(self._device_override or paths.get("device") or "auto").strip().lower()
        if requested != "auto":
            return requested
        try:
            from .hardware import probe_torch_runtime_subprocess  # noqa: PLC0415

            tinfo = probe_torch_runtime_subprocess()
            if tinfo.get("cuda_ok"):
                return "cuda"
            if tinfo.get("mps_ok"):
                return "mps"
            if tinfo.get("torch_ok"):
                return "cpu"
        except Exception:
            pass
        return "auto"

    def warmup_async(self) -> bool:
        """Pre-start the `.NET 10 + PyTorch` advisor bridge in a background thread.

        Kicks off during menu navigation / matchmaking / mulligan intro so cold startup
        overlaps with game animations instead of blocking `reset_game()` or eating into
        the Mulligan rope timer.
        """
        if self._injected_client is not None or self._fixed_log_path is not None:
            return False
        self._ensure_lifecycle_state()
        with self._lock:
            if self._client is not None or self._warmup_started:
                return False
            ckpt = self._paths.get("checkpoint")
            worker = self._paths.get("worker_dll")
            if not ckpt or not Path(ckpt).is_file() or not worker or not Path(worker).is_file():
                return False
            self._abort_startup.clear()
            self._client_last_error = None
            self._warmup_started = True
            self._client_warming = True
            self._client_init_done.clear()

        def _worker() -> None:
            try:
                self._ensure_client()
            except Exception:
                with self._lock:
                    if self._client is None:
                        self._warmup_started = False
            finally:
                with self._lock:
                    if not self._client_init_lock.locked():
                        self._client_warming = False
                        self._client_init_done.set()

        threading.Thread(target=_worker, name="hearthpilot-warmup", daemon=True).start()
        return True

    def _ensure_client(self, *, stopped: Optional[Callable[[], bool]] = None):
        self._ensure_lifecycle_state()
        # Fast path: client already ready.
        existing = self._client
        if existing is not None:
            return existing

        # Acquire init lock non-blockingly so callers waiting on an in-flight background
        # warmup can wake up promptly when `stopped()` or `cancel_startup()` triggers.
        acquired = self._client_init_lock.acquire(blocking=False)
        if not acquired:
            warned_wait = False
            while not self._client_init_done.wait(timeout=0.2):
                if self._abort_startup.is_set() or (callable(stopped) and stopped()):
                    raise RuntimeError("HearthPilot 推理引擎初始化已取消")
                if not warned_wait:
                    warned_wait = True
                    self._report("[HearthPilot] 推理引擎仍在后台加载中，等待就绪后继续……")
            if self._client is not None:
                return self._client
            if self._abort_startup.is_set() or (callable(stopped) and stopped()):
                raise RuntimeError("HearthPilot 推理引擎初始化已取消")
            if self._client_last_error:
                raise RuntimeError(self._client_last_error)
            self._client_init_lock.acquire()
            acquired = True

        try:
            if self._client is not None:
                return self._client
            if self._abort_startup.is_set() or (callable(stopped) and stopped()):
                raise RuntimeError("HearthPilot 推理引擎初始化已取消")

            self._client_warming = True
            self._client_init_done.clear()
            self._client_last_error = None

            paths = resolve_hearthpilot_paths(
                pilot_root=self._pilot_root_override,
                checkpoint=self._checkpoint_override,
            )
            label = self._model_display_label(paths)
            expected_dev = self._resolve_expected_device(paths)
            self._report(
                f"[HearthPilot] 正在加载推理引擎：{label}（设备：{expected_dev}，首次冷启动可能需要数秒至数十秒）……"
            )
            if paths.get("model_mode") == "ensemble" and expected_dev == "cpu":
                self._report(
                    "[HearthPilot] 提示：当前未检测到 CUDA/MPS 加速，正在使用 CPU 加载官方冠军集成（8 份权重）；"
                    "冷启动与单步推理会慢于单权重模型，如等待偏久可在「模型管理」切换单权重模型。"
                )

            t0 = time.perf_counter()

            def _track_starting(c: Any) -> None:
                self._starting_client = c
                if self._abort_startup.is_set() or (callable(stopped) and stopped()):
                    self._stop_client(c)

            client = self._invoke_start_client(
                paths,
                self._device_override,
                on_client_created=_track_starting,
            )
            elapsed = time.perf_counter() - t0
            if self._abort_startup.is_set() or (callable(stopped) and stopped()):
                self._stop_client(client)
                raise RuntimeError("HearthPilot 推理引擎初始化已取消")

            with self._lock:
                self._paths = paths
                self._client = client
            ready_info = getattr(client, "ready_info", {}) or {}
            actual_dev = str(ready_info.get("device") or expected_dev)
            self._report(f"[HearthPilot] 推理引擎已就绪：{label}（设备：{actual_dev}，耗时 {elapsed:.1f}s）")
            return client
        except Exception as exc:
            self._client_last_error = str(exc)
            if not self._abort_startup.is_set():
                self._report(f"[HearthPilot] 推理引擎加载失败：{exc}")
            raise
        finally:
            self._starting_client = None
            self._client_warming = False
            self._client_init_done.set()
            self._client_init_lock.release()

    def _invoke_start_client(
        self,
        paths: dict[str, Any],
        device_override: str | None = None,
        *,
        on_client_created: Optional[Callable[[Any], None]] = None,
    ):
        """Invoke `self.start_client` while remaining compatible with 2-arg test stubs."""
        fn = self.start_client
        if on_client_created is not None:
            try:
                import inspect as _inspect

                sig = _inspect.signature(fn)
                if "on_client_created" in sig.parameters or any(
                    p.kind == _inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
                ):
                    return fn(paths, device_override, on_client_created=on_client_created)
            except (TypeError, ValueError):
                pass
        return fn(paths, device_override)

    @staticmethod
    def start_client(
        paths: dict[str, Any],
        device_override: str | None = None,
        *,
        on_client_created: Optional[Callable[[Any], None]] = None,
    ):
        _ensure_pilot_client_on_path(paths["pilot_root"])
        from decision_client import DecisionClient

        ckpt = paths["checkpoint"]
        if ckpt is None or not Path(ckpt).is_file():
            raise FileNotFoundError(f"HearthPilot checkpoint missing: {ckpt}")
        worker = paths["worker_dll"]
        if not Path(worker).is_file():
            raise FileNotFoundError(f"HearthPilot Experiment.dll missing: {worker}")
        dotnet = paths["dotnet_bin"]
        if dotnet:
            dotnet_dir = str(Path(dotnet).parent)
            os.environ.setdefault("DOTNET_ROOT", dotnet_dir)
            cur_path = os.environ.get("PATH", "")
            if dotnet_dir not in cur_path.split(os.pathsep):
                os.environ["PATH"] = f"{dotnet_dir}{os.pathsep}{cur_path}"

        device = device_override or paths["device"]
        from ._training_metadata import is_portable_model_path  # noqa: PLC0415

        if paths.get("model_mode") == "ensemble":
            work_root = paths.get("bundle_work_root")
            if not work_root or not Path(work_root).is_dir():
                raise FileNotFoundError(f"HearthPilot official bundle work root missing: {work_root}")
            os.environ["HEARTHPILOT_WORK_ROOT"] = str(Path(work_root).resolve())
            bridge = str((Path(__file__).resolve().parent / "advisor_bridge.py").resolve())
            backend_command = [
                sys.executable,
                bridge,
                "--exp-dir",
                str(paths["exp_dir"]),
                "--v7",
                "--worker",
                str(worker),
                "--decks",
                "{decks}",
                "--device",
                str(device),
                "--ev-rerank-top",
                str(paths["ev_rerank_top"]),
                "--ev-prior-lambda",
                str(paths["ev_prior_lambda"]),
            ]
            tok = paths.get("bundle_tokenizer")
            if tok and Path(tok).is_file():
                backend_command.extend(["--tokenizer", str(Path(tok).resolve())])
        elif is_portable_model_path(ckpt):
            portable_bridge = str((Path(__file__).resolve().parent / "portable_advisor_bridge.py").resolve())
            backend_command = [
                sys.executable,
                portable_bridge,
                "--exp-dir",
                str(paths["exp_dir"]),
                "--ckpt",
                "{model}",
                "--worker",
                str(worker),
                "--decks",
                "{decks}",
                "--device",
                str(device),
                "--ev-rerank-top",
                str(paths["ev_rerank_top"]),
                "--ev-prior-lambda",
                str(paths["ev_prior_lambda"]),
            ]
        else:
            bridge = str((Path(__file__).resolve().parent / "advisor_bridge.py").resolve())
            backend_command = [
                sys.executable,
                bridge,
                "--exp-dir",
                str(paths["exp_dir"]),
                "--ckpt",
                "{model}",
                "--worker",
                str(worker),
                "--decks",
                "{decks}",
                "--device",
                str(device),
                "--ev-rerank-top",
                str(paths["ev_rerank_top"]),
                "--ev-prior-lambda",
                str(paths["ev_prior_lambda"]),
            ]
        # Older CUDA GPUs (pre-Ampere, e.g. GTX 16xx / RTX 20xx) lack native bf16;
        # pass `--no-bf16` (supported upstream) instead of patching HearthPilot.
        if str(device).strip().lower() in ("auto", "cuda"):
            try:
                from .hardware import probe_torch_runtime_subprocess  # noqa: PLC0415

                tinfo = probe_torch_runtime_subprocess()
                if tinfo.get("cuda_ok") and not tinfo.get("bf16_ok"):
                    backend_command.append("--no-bf16")
            except Exception:
                pass
        cfg = {
            "model": str(ckpt),
            "decks": str(paths["decks_file"]),
            "backend_cwd": str(paths["exp_dir"]),
            "backend_command": backend_command,
        }
        client = DecisionClient(cfg, paths["client_dir"])
        if on_client_created is not None:
            on_client_created(client)
        client.start()
        return client

    @staticmethod
    def _stop_client(client) -> None:
        if client is None:
            return
        stopper = getattr(client, "stop", None) or getattr(client, "close", None)
        if callable(stopper):
            try:
                stopper()
            except Exception:
                pass

    def close(self) -> None:
        self.cancel_startup()
        with self._lock:
            self._warmup_started = False
            if self._client is not self._injected_client:
                self._stop_client(self._client)
                self._client = None

    def reload_checkpoint(
        self,
        checkpoint_path: str | Path | None = None,
        *,
        on_ready: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        """Prepare the replacement before changing the live client's checkpoint."""
        self._ensure_lifecycle_state()
        with self._client_init_lock:
            self._abort_startup.clear()
            paths = resolve_hearthpilot_paths(
                pilot_root=self._pilot_root_override, checkpoint=checkpoint_path,
            )
            if self._injected_client is None:
                self._client_warming = True
                self._client_init_done.clear()
                try:
                    candidate = self._invoke_start_client(
                        paths,
                        self._device_override,
                        on_client_created=lambda c: setattr(self, "_starting_client", c),
                    )
                finally:
                    self._starting_client = None
                    self._client_warming = False
                    self._client_init_done.set()
            else:
                candidate = self._injected_client
            if on_ready is not None:
                try:
                    on_ready()
                except Exception:
                    if candidate is not self._injected_client:
                        self._stop_client(candidate)
                    raise
            with self._lock:
                previous = self._client
                self._client = candidate
                self._paths = paths
                self._checkpoint_override = checkpoint_path
                self._warmup_started = True
                info = self.engine_info()
            if previous is not self._injected_client:
                self._stop_client(previous)
            return info

    def reset_game(self) -> None:
        with self._lock:
            self._last_win_prob = None
            self._last_win_prob_turn = None
            self._no_request_since = None
            self._last_assemble_probe_at = 0.0
            self._assemble_cycle_idx = 0
            self._decks_log_mtime_ns = 0
            self.is_waiting_animation = False
            self._last_logged_plan_sig = None
            self._in_game_reset_block = False
            self._game_reset_block_depth = 0
            self._timeline_choice_cache.clear()
            self._cached_follow_choice = None
            self._rewind_stale_cards = None

    def win_prob_percent(self) -> Optional[float]:
        return self._last_win_prob

    def win_prob_for_turn(self, turn: int) -> Optional[float]:
        if self._last_win_prob is None or self._last_win_prob_turn != int(turn):
            return None
        return self._last_win_prob

    def engine_info(self) -> dict[str, Any]:
        ready_info = getattr(self._client, "ready_info", {}) or {}
        is_ensemble = self._paths.get("model_mode") == "ensemble"
        return {
            "engine": "hearthpilot",
            "model_mode": self._paths.get("model_mode", "checkpoint"),
            "strategy_key": self._strategy_key,
            "deck_name": self._tracker.deck_name,
            "checkpoint": OFFICIAL_BUNDLE_SENTINEL if is_ensemble else str(self._paths["checkpoint"]),
            "worker_dll": str(self._paths["worker_dll"]),
            "device": ready_info.get("device") or self._device_override or self._paths["device"],
            "started": self._client is not None,
            "last_win_prob_percent": self._last_win_prob,
            "ready_info": dict(ready_info),
        }

    def _record_sample_step(
        self,
        state: Any,
        *,
        phase: str,
        action_type: str,
        action_text: str,
        plan_line: str = "",
        winrate: Optional[float] = None,
        lethal: bool = False,
        latency_ms: Optional[float] = None,
        candidates: Optional[list[dict[str, Any]]] = None,
        played_card_id: str = "",
        dedup_token: Any = None,
    ) -> None:
        try:
            from hpc_operator.telemetry.sample_library import record_pilot_step

            ckpt_name = Path(str(self._paths.get("checkpoint") or "")).name
            record_pilot_step(
                state=state,
                strategy_key=str(self._strategy_key or "hearthpilot"),
                deck_name=str(getattr(self._tracker, "deck_name", "") or self._active_local_deck_label or ""),
                deck_code=str(getattr(self._tracker, "deck_code", "") or ""),
                model_name=ckpt_name,
                source_mode=self._source_mode,
                phase=phase,
                action_type=action_type,
                action_text=action_text,
                plan_line=plan_line,
                winrate=winrate,
                lethal=lethal,
                latency_ms=latency_ms,
                candidates=candidates,
                played_card_id=played_card_id,
                dedup_token=dedup_token,
                store=self._sample_store,
            )
        except Exception:
            pass

    def _record_sample_anomaly(self, kind: str, detail: str, *, turn: int = 0) -> None:
        try:
            from hpc_operator.telemetry.sample_library import record_live_anomaly

            record_live_anomaly(
                kind,
                detail,
                turn=turn,
                quality_tag="pilot_inference_error",
                source_mode=self._source_mode,
                store=self._sample_store,
            )
        except Exception:
            pass

    # --------------------------------------------------------- Power.log Sync
    @property
    def tracker(self):
        return self._tracker

    def _resolve_bare_updating_entity_id(self, raw_name: str) -> Optional[int]:
        name = str(raw_name or "").strip()
        if not name:
            return None
        if name == "GameEntity":
            return int(self._tracker.game_entity_id or 1)
        bare = name.split("#", 1)[0].strip()
        for known_name, pid in list(self._tracker.player_names.items()):
            if known_name == name or known_name.split("#", 1)[0].strip() == bare:
                peid = self._tracker.players.get(pid)
                if peid is not None:
                    return int(peid)
        return None

    def _feed_tracker_line(self, raw_line: str) -> None:
        """Feed one Power.log line into `PowerLogTracker`, normalizing Rewind `GAME_RESET` dumps."""
        m_gs = _RE_GS_POWER_LINE.match(raw_line.rstrip("\r\n"))
        if m_gs:
            prefix, body = m_gs.group(1), m_gs.group(2).strip()
            if body in ("CREATE_GAME", "RESET_GAME"):
                # Rewind can reuse both entity IDs and choice IDs on the same turn.
                # The replayed PLAY block can start *after* GAME_RESET ends.
                self._rewind_stale_cards = {} if body == "RESET_GAME" else None
                self._timeline_choice_cache.clear()
                self._cached_follow_choice = None
                self._last_logged_plan_sig = None
            if body.startswith("BLOCK_START"):
                if "BlockType=GAME_RESET" in body:
                    self._in_game_reset_block = True
                    self._game_reset_block_depth = 1
                elif self._in_game_reset_block:
                    self._game_reset_block_depth += 1
            elif body == "BLOCK_END" and self._in_game_reset_block:
                self._game_reset_block_depth -= 1
                if self._game_reset_block_depth <= 0:
                    self._in_game_reset_block = False
                    self._game_reset_block_depth = 0
            elif body == "RESET_GAME":
                self._in_game_reset_block = True
                if self._game_reset_block_depth <= 0:
                    self._game_reset_block_depth = 1
                # Purge post-snapshot phantom entities (summoned tokens/weapons/generated cards)
                # and reset player tags before RESET_GAME's FULL_ENTITY - Updating block rebuilds them.
                keep_ids = {int(self._tracker.game_entity_id or 1)}
                keep_ids.update(int(peid) for peid in self._tracker.players.values() if peid)
                for eid in list(self._tracker.entities.keys()):
                    if int(eid) not in keep_ids:
                        self._tracker.entities.pop(eid, None)
                for pid, peid in list(self._tracker.players.items()):
                    pent = self._tracker.entities.get(peid)
                    if pent is not None:
                        pent.tags.clear()
                        pent.tags["PLAYER_ID"] = str(pid)
                self._tracker.pending_choice = None
                self._tracker.options_id = None
                self._tracker.current_entity = None
                return
            elif body.startswith(("FULL_ENTITY", "SHOW_ENTITY", "CHANGE_ENTITY")):
                is_full_entity = body.startswith("FULL_ENTITY")
                m_bare = _RE_RESET_BARE_PLAYER_UPDATING.match(body) if is_full_entity else None
                if m_bare and not m_bare.group(1).startswith("ID="):
                    resolved_eid = self._resolve_bare_updating_entity_id(m_bare.group(1))
                    if resolved_eid is not None:
                        raw_line = f"{prefix}FULL_ENTITY - Updating ID={resolved_eid} CardID={m_bare.group(2)}"
                elif self._in_game_reset_block or self._rewind_stale_cards is not None:
                    m_br = _RE_RESET_BRACKET_UPDATING.match(body)
                    if m_br:
                        eid = int(m_br.group(1))
                        restored = m_br.group(2)
                        old = re.search(r"\bcardId=([^\s\]]+)", body)
                        old_cid = old.group(1) if old else ""
                        is_recycled = bool(restored and old_cid and old_cid != restored)
                        # Pop stale entity state during GAME_RESET, or when a post-BLOCK_END
                        # replayed FULL_ENTITY recycles an entity ID from the undone timeline.
                        if is_full_entity and (self._in_game_reset_block or is_recycled):
                            self._tracker.entities.pop(eid, None)
                        # The bracket describes the old timeline. Only the trailing
                        # CardID describes the restored entity.
                        if self._rewind_stale_cards is not None:
                            if is_recycled:
                                self._rewind_stale_cards[eid] = old_cid
                            elif restored and self._rewind_stale_cards.get(eid) == restored:
                                self._rewind_stale_cards.pop(eid, None)
            elif (
                self._rewind_stale_cards is not None
                and not self._in_game_reset_block
                and body.startswith("TAG_CHANGE ")
                and "tag=TURN " in body
                and (
                    "Entity=GameEntity " in body
                    or f"Entity={int(self._tracker.game_entity_id or 1)} " in body
                )
            ):
                self._rewind_stale_cards = None
        elif self._rewind_stale_cards is not None:
            if (
                "GameState.SendChoices()" in raw_line
                or "GameState.SendOption()" in raw_line
                or (
                    "GameState.DebugPrintEntitiesChosen()" in raw_line
                    and self._tracker.pending_choice is not None
                )
            ):
                self._rewind_stale_cards = None
            elif "GameState.DebugPrintEntityChoices()" in raw_line:
                # The first replayed offer can repeat the stale bracket even after
                # BLOCK_END. Correct it before the parser updates both hand and offer.
                ref = _RE_CHOICE_CARD_REF.search(raw_line)
                if ref and self._rewind_stale_cards.get(int(ref.group(1))) == ref.group(2):
                    entity = self._tracker.entities.get(int(ref.group(1)))
                    if entity and entity.card_id:
                        raw_line = raw_line[:ref.start(2)] + entity.card_id + raw_line[ref.end(2):]

        self._tracker.feed_line(raw_line)

    def feed_lines(self, lines: list[str] | tuple[str, ...]) -> None:
        """Directly feed Power.log lines (for deterministic offline replay & unit tests)."""
        with self._lock:
            for line in lines:
                self._feed_tracker_line(line)
            self._reconcile_tracker_deck_with_live_hero()

    def sync_power_log(self) -> Optional[Path]:
        """Incrementally read any newly appended bytes from the active Power.log."""
        with self._lock:
            if self._fixed_log_path is not None:
                path = self._fixed_log_path
            else:
                path = find_latest_power_log(config.HEARTHSTONE_LOG_ROOT)
            if path is None or not Path(path).is_file():
                return None
            path = Path(path).resolve()
            if self._tailed_path != path:
                self._tracker.reset()
                self._tailed_path = path
                self._tailed_offset = 0
                if self._fixed_log_path is None:
                    # Fast reverse-seek to the latest CREATE_GAME on live large Power.log files
                    # so overnight 100MB+ logs never load into RAM or stall startup.
                    fast_off = find_last_create_game_offset(path)
                    if fast_off is not None and fast_off > 0:
                        self._tailed_offset = fast_off
                    else:
                        try:
                            cur_size = path.stat().st_size
                            if cur_size > 4 * 1024 * 1024:
                                self._tailed_offset = cur_size
                        except OSError:
                            pass
                self._decks_log_mtime_ns = 0
                self._last_win_prob = None
                self._last_win_prob_turn = None
                self._in_game_reset_block = False
                self._game_reset_block_depth = 0
                self._timeline_choice_cache.clear()
                self._rewind_stale_cards = None
            if self._fixed_log_path is None:
                self.sync_decks_log(path.parent / "Decks.log")
            try:
                size = path.stat().st_size
                if size < self._tailed_offset:
                    self._tracker.reset()
                    self._tailed_offset = 0
                    self._rewind_stale_cards = None
                if size == self._tailed_offset:
                    return path
                fed_any = False
                live_tail = self._fixed_log_path is None
                with open(path, "rb") as fh:
                    fh.seek(self._tailed_offset)
                    while True:
                        raw = fh.readline()
                        if not raw:
                            break
                        if live_tail and not raw.endswith(b"\n"):
                            break
                        self._tailed_offset += len(raw)
                        self._feed_tracker_line(raw.decode("utf-8", errors="ignore").rstrip("\r\n"))
                        fed_any = True
                if fed_any:
                    self._reconcile_tracker_deck_with_live_hero()
            except OSError:
                pass
            return path

    # --------------------------------------------------------- Mulligan
    def choose_mulligan(
        self,
        state: Any,
        *,
        stopped: Optional[Callable[[], bool]] = None,
    ) -> list[int]:
        """Return 0-based replaceable starting hand indices (never Coin)."""
        with self._lock:
            if self._fixed_log_path is None and self._injected_client is None:
                self.sync_power_log()
            offer = self._tracker.mulligan_offer
            payload = offer[1] if offer else None
            if payload is None:
                payload = self._synthesize_mulligan_payload(state)
            if payload is None:
                return self._fallback_mulligan(state)
            client = self._client

        t0 = time.perf_counter()
        try:
            if client is None:
                client = self._call_ensure_client(stopped=stopped)
            resp = client.mulligan(payload)
        except Exception as exc:
            print(f"[HearthPilot] 换牌推理异常，回退按费用留牌：{type(exc).__name__}: {exc}")
            return self._fallback_mulligan(state)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        with self._lock:
            if not isinstance(resp, dict) or not resp.get("ok"):
                err = resp.get("error") if isinstance(resp, dict) else "invalid_response"
                print(f"[HearthPilot] 换牌返回未支持（{err}，可能含狂野卡），回退按费用留牌")
                return self._fallback_mulligan(state)

            win_pct = _extract_win_prob_percent(resp)
            if win_pct is not None:
                self._last_win_prob = win_pct

            replace_ids: set[str] = set()
            for item in (resp.get("replace") or ()):
                if isinstance(item, dict):
                    eid = item.get("EntityId") if "EntityId" in item else item.get("entityId")
                    if eid is not None:
                        replace_ids.add(str(eid))
            hand = list(getattr(state, "my_hand_cards", ()) or ())
            selected: list[int] = []
            if replace_ids:
                for idx, card in enumerate(hand):
                    if getattr(card, "is_coin", False):
                        continue
                    if str(getattr(card, "entity_id", "")) in replace_ids:
                        selected.append(idx)
            # Fallback if entity_ids weren't populated in synthetic unit-test state
            if not selected and resp.get("replace"):
                offered = list(payload.get("offered") or ())
                offered_idx_by_eid = {
                    str(c.get("entityId")): i for i, c in enumerate(offered) if isinstance(c, dict)
                }
                for rid in replace_ids:
                    if rid in offered_idx_by_eid:
                        i = offered_idx_by_eid[rid]
                        if 0 <= i < len(hand) and not getattr(hand[i], "is_coin", False):
                            selected.append(i)
            final_selected = sorted(set(selected))
            keep_labels: list[str] = []
            replace_labels: list[str] = []
            for idx, card in enumerate(hand):
                if getattr(card, "is_coin", False) or getattr(card, "card_id", "") == "GAME_005":
                    continue
                cname = getattr(card, "name", None) or _safe_card_name(getattr(card, "card_id", "")) or f"卡牌{idx + 1}"
                label = f"{idx + 1}号位「{cname}」"
                if idx in final_selected:
                    replace_labels.append(label)
                else:
                    keep_labels.append(label)
            win_tag = f"胜率 {win_pct:.1f}% · " if win_pct is not None else ""
            keep_str = "、".join(keep_labels) if keep_labels else "无"
            rep_str = "、".join(replace_labels) if replace_labels else "不换（全留）"
            mull_summary = f"保留 [{keep_str}] ｜ 替换 [{rep_str}]"
            self._report(f"[策略推荐] 换牌决策（{win_tag}{elapsed_ms:.0f}ms）：{mull_summary}")
            self._record_sample_step(
                state,
                phase="MULLIGAN",
                action_type="MULLIGAN",
                action_text=mull_summary,
                winrate=win_pct,
                latency_ms=elapsed_ms,
                dedup_token=("mulligan", getattr(state, "game_generation", 0), tuple(final_selected)),
            )
            return final_selected

    @staticmethod
    def _synthesize_mulligan_payload(state: Any) -> Optional[dict[str, Any]]:
        hand = list(getattr(state, "my_hand_cards", ()) or ())
        if not hand:
            return None
        offered = []
        has_coin = False
        for card in hand:
            if getattr(card, "is_coin", False) or getattr(card, "card_id", "") == "GAME_005":
                has_coin = True
                continue
            eid = getattr(card, "entity_id", 0)
            try:
                eid_int = int(eid)
            except (TypeError, ValueError):
                eid_int = 0
            offered.append({
                "entityId": eid_int,
                "cardId": str(getattr(card, "card_id", "") or ""),
                "cost": int(getattr(card, "current_cost", 0) or 0),
            })
        if not offered:
            return None
        return {
            "type": "mulligan",
            "hasCoin": has_coin,
            "offered": offered,
        }

    @staticmethod
    def _fallback_mulligan(state: Any) -> list[int]:
        """Graceful fallback when Wild cards aren't in Standard 37.2.2 catalog: keep cost <= 3."""
        hand = list(getattr(state, "my_hand_cards", ()) or ())
        out: list[int] = []
        for idx, card in enumerate(hand):
            if getattr(card, "is_coin", False) or getattr(card, "card_id", "") == "GAME_005":
                continue
            cost = int(getattr(card, "current_cost", 0) or 0)
            if cost > 3:
                out.append(idx)
        return out

    # --------------------------------------------------------- Turn Planning
    def _animation_blocking(self) -> bool:
        if not self._respect_wall_timers:
            return False
        now = self._clock()
        if not self._tracker.client_animations_idle():
            return True
        if self._tracker.pending_choice is not None:
            pchoice = self._tracker.pending_choice
            if pchoice.get("type") == "TARGET":
                c_delay = 0.25
            else:
                slow = pchoice.get("source_card_id") == "EDR_102t" or len(pchoice.get("entities") or ()) >= 4
                c_delay = 0.85 if slow else 0.55
            return (self._tracker.choice_wait_remaining(now, settle_delay=c_delay) or 0.0) > 0.0
        turn_wait = self._tracker.turn_start_wait_remaining(now, settle_delay=2.20)
        if turn_wait is None or turn_wait > 0.0:
            return True
        act_wait = self._tracker.action_animation_wait_remaining(now, settle_delay=0.10)
        if act_wait is None or act_wait > 0.0:
            return True
        return False

    def _describe_raw_step(self, step: dict[str, Any]) -> str:
        """Render ANY step in HearthPilot's full multi-step `line` (including future post-draw steps)."""
        kind = str(step.get("type") or "").upper()
        if kind == "END_TURN":
            return "结束回合"
        src_cid = str(step.get("source") or "")
        src_name = _safe_card_name(src_cid) or src_cid or "卡牌"
        tgt_cid = str(step.get("target") or "")
        if tgt_cid == "__ENEMY_HERO__":
            tgt_text = " → 对方英雄"
        elif tgt_cid == "__OWN_HERO__":
            tgt_text = " → 我方英雄"
        elif tgt_cid:
            tgt_text = f" → 「{_safe_card_name(tgt_cid) or tgt_cid}」"
        else:
            tgt_text = ""

        if kind == "PLAY_CARD":
            co = int(step.get("chooseOne") or 0)
            co_text = f"(抉择{co})" if co in (1, 2) else ""
            return f"打出「{src_name}」{co_text}{tgt_text}"
        if kind == "PREPARE_CARD":
            return f"预备「{src_name}」"
        if kind == "TRADE_CARD":
            return f"交易「{src_name}」"
        if kind == "HERO_POWER":
            return f"英雄技能{tgt_text}"
        if kind == "MINION_ATTACK":
            return f"「{src_name}」攻击{tgt_text}"
        if kind == "HERO_ATTACK":
            return f"英雄攻击{tgt_text}"
        if kind in ("USE_LOCATION", "ACTIVATE_LOCATION", "LOCATION"):
            return f"激活地标「{src_name}」{tgt_text}"
        if kind == "CHOOSE":
            picked = tgt_text.lstrip(" → ") if tgt_text else f"「{src_name}」"
            return f"选择{picked}"
        if kind == "LAUNCH_STARSHIP":
            return f"发射星舰「{src_name}」"
        if kind == "ACTIVATE_OLD_GOD":
            ab = _normalize_old_god_ability(step.get("ability"))
            ab_name = _safe_card_name(ab) or ab or "技能"
            return f"发动古神「{src_name}·{ab_name}」{tgt_text}"
        return f"{kind}({src_name}{tgt_text})"

    def _next_action_id(self) -> str:
        self._action_seq += 1
        return f"hp-{self._action_seq}"

    def _detect_assemble_fallback(self, state: Any, revision: int) -> Optional[ProposedAction]:
        if not getattr(state, "is_my_turn", False):
            self._no_request_since = None
            return None
        now = self._clock()
        if self._no_request_since is None:
            self._no_request_since = now
            return None
        if now - self._no_request_since < self._assemble_stall_seconds:
            return None
        if now - self._last_assemble_probe_at < 1.5:
            return None
        self._last_assemble_probe_at = now
        detector = self._assemble_detector
        if detector is None:
            if sys.platform != "darwin":
                return None
            from hpc_operator.core.operation_api import OperationLayer
            detector = OperationLayer.detect_assemble_panel
        try:
            detected = bool(detector())
        except Exception:
            detected = False
        if not detected:
            return None
        turn = int(getattr(state, "game_num_turns_in_play", 0) or 0)
        slot_1based = (self._assemble_cycle_idx % 4) + 1
        self._assemble_cycle_idx += 1
        return ProposedAction(
            action_id=self._next_action_id(),
            frame_id=f"vision-assemble-{slot_1based}",
            created_at=time.time(),
            turn_number=turn,
            log_revision=revision,
            raw_instruction=f"拼装选择 {slot_1based}号位",
            normalized_instruction=f"拼装选择{slot_1based}号位",
            action=ActionKind.ASSEMBLE_CHOICE,
            source=SlotRef("assemble_slot", owner="friendly", index=slot_1based),
            semantic_confidence=0.9,
        )

    def _search_kept_timeline(self, client: Any) -> dict[str, Any]:
        # Simulate dismissing the prompt without changing the live tracker.
        request = self._tracker.build_advise_request()
        return client.advise({**request, "pendingChoice": False})

    def _decide_rewind_timeline(
        self, state: Any, turn: int
    ) -> tuple[ActionKind, Optional[float]]:
        """Evaluate whether to Keep (`TIME_000ta`) or Rewind (`TIME_000tb`) using neural board value + lethal search."""
        choice_id = str(
            getattr(state, "general_choice_id", None)
            or (self._tracker.pending_choice or {}).get("id")
            or "0"
        )
        cache_key = (turn, choice_id)
        if cache_key in self._timeline_choice_cache:
            return self._timeline_choice_cache[cache_key]

        pre_win = self._last_win_prob
        keep_win: Optional[float] = None
        client = self._client
        search = None
        if client is not None:
            try:
                if hasattr(client, "predict_winrate"):
                    resp = client.predict_winrate(self._tracker.build_winrate_request())
                elif hasattr(client, "winrate"):
                    resp = client.winrate(self._tracker.build_winrate_request())
                elif hasattr(client, "request"):
                    resp = client.request(self._tracker.build_winrate_request())
                elif hasattr(client, "advise"):
                    search = self._search_kept_timeline(client)
                    resp = search
                else:
                    resp = None
                if isinstance(resp, dict) and resp.get("ok"):
                    keep_win = _extract_win_prob_percent(resp)
            except Exception:
                keep_win = None

        # A board value can miss a forced win. Search only before undoing,
        # reusing the result for clients that already evaluated via advise().
        should_undo = keep_win is not None and pre_win is not None and (pre_win - keep_win) >= 6.0
        lethal_override = False
        if should_undo and search is None and hasattr(client, "advise"):
            try:
                search = self._search_kept_timeline(client)
            except Exception as exc:
                self._report(f"[HearthPilot] T{turn} 回溯斩杀复核失败，沿用胜率判断：{exc}")
        if should_undo and isinstance(search, dict) and search.get("ok") and search.get("lethal") is True:
            keep_win = 100.0
            should_undo = False
            lethal_override = True

        if should_undo:
            decision = ActionKind.TIMELINE_UNDO
            self._report(
                f"[策略推荐] T{turn} 回溯评估：当前结果胜率 {keep_win:.1f}% 低于出牌预期 {pre_win:.1f}% "
                "→ 选择「回溯时间线」重新结算！"
            )
            eff_win = pre_win
        else:
            decision = ActionKind.TIMELINE_KEEP
            if keep_win is not None:
                self._last_win_prob = keep_win
                self._last_win_prob_turn = turn
                if lethal_override:
                    self._report(
                        f"[策略推荐] T{turn} 回溯复核找到斩杀线（胜率 100.0% 🔥斩杀线）→ 选择「维持时间线」保留结果"
                    )
                else:
                    self._report(
                        f"[策略推荐] T{turn} 回溯评估：当前结果胜率 {keep_win:.1f}% → 选择「维持时间线」保留结果"
                    )
            eff_win = keep_win if keep_win is not None else pre_win

        self._timeline_choice_cache[cache_key] = (decision, eff_win)
        return decision, eff_win

    def plan(
        self,
        state: Any,
        cost: int = 0,
        stopped: Optional[Callable[[], bool]] = None,
    ) -> tuple[list[ProposedAction], Optional[float]]:
        """Compute the next `ProposedAction` list for Arriver's `RecommendationFlow`."""
        del cost
        if stopped is not None and stopped():
            return [], self._last_win_prob

        with self._lock:
            if self._fixed_log_path is None and self._injected_client is None:
                self.sync_power_log()

            revision = int(getattr(state, "log_revision", 0) or 0)
            if self._animation_blocking():
                self.is_waiting_animation = True
                return [], self._last_win_prob

            payload = self._tracker.advisor_request()
            if payload is None or payload.get("type") == "mulligan":
                # Rewind Timeline prompt (TIME_000ta Keep / TIME_000tb Rewind):
                gen_cards = getattr(state, "general_choice_cards", None) or {}
                choice_cnt = getattr(state, "discover_choice_count", None)
                if (
                    choice_cnt == 2
                    and set(gen_cards.values()) == {"TIME_000ta", "TIME_000tb"}
                ):
                    self.is_waiting_animation = False
                    self._no_request_since = None
                    turn = int(getattr(state, "game_num_turns_in_play", 0) or 0)
                    tl_action, tl_win = self._decide_rewind_timeline(state, turn)
                    is_undo = tl_action == ActionKind.TIMELINE_UNDO
                    tl_text = "回溯时间线" if is_undo else "维持时间线"
                    self._record_sample_step(
                        state,
                        phase="TIMELINE",
                        action_type=str(tl_action.value),
                        action_text=tl_text,
                        winrate=tl_win,
                        dedup_token=("timeline", turn, revision, is_undo),
                    )
                    return [
                        ProposedAction(
                            action_id=self._next_action_id(),
                            frame_id="hp-timeline-undo" if is_undo else "hp-timeline-keep",
                            created_at=time.time(),
                            turn_number=turn,
                            log_revision=revision,
                            raw_instruction=tl_text,
                            normalized_instruction="回溯" if is_undo else "维持",
                            action=tl_action,
                            semantic_confidence=1.0,
                        )
                    ], tl_win
                # Cross-platform Power.log Assemble detection when option CardIDs are masked until confirm:
                gen_source = getattr(state, "general_choice_source_card_id", None) or (
                    (self._tracker.pending_choice or {}).get("source_card_id")
                )
                if choice_cnt in (1, 2, 3, 4) and _is_assemble_card(gen_source):
                    self.is_waiting_animation = False
                    self._no_request_since = None
                    turn = int(getattr(state, "game_num_turns_in_play", 0) or 0)
                    slot_1based = (self._assemble_cycle_idx % 4) + 1
                    self._assemble_cycle_idx += 1
                    self._report(
                        f"[策略推荐] T{turn} 拼装面板（来源「{_safe_card_name(gen_source) or gen_source}」）："
                        f"选择 {slot_1based}号位部件并确认"
                    )
                    return [
                        ProposedAction(
                            action_id=self._next_action_id(),
                            frame_id=f"hp-log-assemble-{slot_1based}",
                            created_at=time.time(),
                            turn_number=turn,
                            log_revision=revision,
                            raw_instruction=f"拼装选择 {slot_1based}号位",
                            normalized_instruction=f"拼装选择{slot_1based}号位",
                            action=ActionKind.ASSEMBLE_CHOICE,
                            source=SlotRef("assemble_slot", owner="friendly", index=slot_1based),
                            semantic_confidence=0.95,
                        )
                    ], self._last_win_prob
                assemble = self._detect_assemble_fallback(state, revision)
                if assemble is not None:
                    self.is_waiting_animation = False
                    self._no_request_since = None
                    print("[策略推荐] 视觉检测到 2x2 拼装面板：自动选择 1号位词条并确认")
                    return [assemble], self._last_win_prob
                # When PowerLogTracker is mid-block / mid-task-list / hand re-indexing on our turn,
                # treat as transient client-animation wait rather than "no_local_action" error spam!
                self.is_waiting_animation = bool(
                    self._tracker.in_game and getattr(state, "is_my_turn", False)
                )
                return [], self._last_win_prob

            self.is_waiting_animation = False
            self._no_request_since = None
            req_type = payload.get("type")
            client = self._client

        if client is None:
            if stopped is not None and stopped():
                return [], self._last_win_prob
            try:
                client = self._call_ensure_client(stopped=stopped)
            except RuntimeError:
                if stopped is not None and stopped():
                    return [], self._last_win_prob
                raise

        with self._lock:
            if req_type == "choose":
                return self._plan_choose(client, payload, state, revision)
            if req_type == "advise":
                return self._plan_advise(client, payload, state, revision)
            return [], self._last_win_prob

    def _plan_choose(
        self, client: Any, payload: dict[str, Any], state: Any, revision: int
    ) -> tuple[list[ProposedAction], Optional[float]]:
        t0 = time.perf_counter()
        resp = client.choose(payload)
        choice_type = str(payload.get("choiceType") or (self._tracker.pending_choice or {}).get("type") or "GENERAL")
        if (not isinstance(resp, dict) or not resp.get("ok")) and choice_type == "TARGET":
            resp = self._fallback_hand_target_choice(client, payload)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        if not isinstance(resp, dict) or not resp.get("ok"):
            err = str(resp.get("error") or "未知推理错误") if isinstance(resp, dict) else "推理返回为空"
            turn = int(getattr(state, "game_num_turns_in_play", 0) or 0)
            sig = ("choose_error", turn, err)
            if self._last_logged_plan_sig != sig:
                self._last_logged_plan_sig = sig
                self._report(f"[HearthPilot] T{turn} 选择推理返回异常：{err}")
                self._record_sample_anomaly("pilot_choose_error", err, turn=turn)
            return [], self._last_win_prob
        win_pct = _extract_win_prob_percent(resp)
        if win_pct is not None:
            self._last_win_prob = win_pct
            self._last_win_prob_turn = int(getattr(state, "game_num_turns_in_play", 0) or 0)

        options = list(resp.get("options") or ())
        if not options:
            return [], win_pct or self._last_win_prob
        best = next((o for o in options if isinstance(o, dict) and o.get("recommended")), options[0])
        chosen_eid = best.get("entityId")
        chosen_cid = str(best.get("cardId") or "")
        turn = int(getattr(state, "game_num_turns_in_play", 0) or 0)
        try:
            choice_id = self._tracker.advisor_choice_id(payload) if payload and payload.get("type") else 0
        except (TypeError, KeyError, IndexError):
            choice_id = 0

        choice_cands: list[dict[str, Any]] = []
        for opt in options[:5]:
            if isinstance(opt, dict):
                ocid = str(opt.get("cardId") or "")
                oname = _safe_card_name(ocid) or ocid or str(opt.get("entityId") or "")
                choice_cands.append({
                    "action": f"选择「{oname}」",
                    "winrate": _extract_win_prob_percent(opt),
                    "note": "recommended" if opt is best else "",
                })

        if choice_type == "TARGET":
            target_ref = self._resolve_target_ref(state, chosen_eid, allow_friendly_hand=True)
            if target_ref is None:
                return [], win_pct or self._last_win_prob
            name = _safe_card_name(chosen_cid) or str(chosen_eid)
            sig = ("choose_target", turn, choice_id, str(chosen_eid))
            if self._last_logged_plan_sig != sig:
                self._last_logged_plan_sig = sig
                w_str = f"胜率 {win_pct:.1f}% · " if win_pct is not None else ""
                self._report(f"[策略推荐] T{turn} 目标选择（{w_str}{elapsed_ms:.0f}ms）：锁定 → 「{name}」")
                self._record_sample_step(
                    state,
                    phase="CHOICE",
                    action_type=str(ActionKind.SELECT_TARGET.value),
                    action_text=f"选择目标 {name}",
                    winrate=win_pct,
                    latency_ms=elapsed_ms,
                    candidates=choice_cands,
                    dedup_token=sig,
                )
            action = ProposedAction(
                action_id=self._next_action_id(),
                frame_id=f"hp-choose-{choice_id}",
                created_at=time.time(),
                turn_number=turn,
                log_revision=revision,
                raw_instruction=f"选择目标 {name}",
                normalized_instruction=f"选择目标{name}",
                action=ActionKind.SELECT_TARGET,
                target=target_ref,
                target_name=name,
                target_entity_id=str(chosen_eid) if chosen_eid is not None else None,
                semantic_confidence=1.0,
            )
            return [action], win_pct or self._last_win_prob

        # GENERAL / DISCOVER / OLD GOD SKILL POPUP:
        # `options` from HearthPilot are ranked best-first, NOT UI order!
        # Map chosen_eid back to its 0-based index in `pending_choice["entities"]`
        # (falling back to Arriver's `state.general_choice_entity_ids`).
        ui_index = self._find_choice_ui_index(state, payload, chosen_eid, chosen_cid)
        if ui_index is None:
            return [], win_pct or self._last_win_prob
        choice_source = str(
            payload.get("choiceSource")
            or (self._tracker.pending_choice or {}).get("source_card_id")
            or getattr(state, "general_choice_source_card_id", "")
            or ""
        )
        if _is_assemble_card(choice_source) and 0 <= ui_index < 4:
            slot_1based = ui_index + 1
            src_name = _safe_card_name(choice_source) or choice_source
            sig = ("choose_assemble", turn, choice_id, ui_index, chosen_cid)
            if self._last_logged_plan_sig != sig:
                self._last_logged_plan_sig = sig
                w_str = f"胜率 {win_pct:.1f}% · " if win_pct is not None else ""
                print(
                    f"[策略推荐] T{turn} 拼装选择（{w_str}{elapsed_ms:.0f}ms · 「{src_name}」）："
                    f"选 {slot_1based}号位部件并确认"
                )
                self._record_sample_step(
                    state,
                    phase="CHOICE",
                    action_type=str(ActionKind.ASSEMBLE_CHOICE.value),
                    action_text=f"拼装选择 {slot_1based}号位（{src_name}）",
                    winrate=win_pct,
                    latency_ms=elapsed_ms,
                    candidates=choice_cands,
                    dedup_token=sig,
                )
            return [
                ProposedAction(
                    action_id=self._next_action_id(),
                    frame_id=f"hp-choose-assemble-{choice_id}",
                    created_at=time.time(),
                    turn_number=turn,
                    log_revision=revision,
                    raw_instruction=f"拼装选择 {slot_1based}号位",
                    normalized_instruction=f"拼装选择{slot_1based}号位",
                    action=ActionKind.ASSEMBLE_CHOICE,
                    source=SlotRef("assemble_slot", owner="friendly", index=slot_1based),
                    choice_card_id=chosen_cid or None,
                    entity_id=str(chosen_eid) if chosen_eid is not None else None,
                    semantic_confidence=1.0,
                )
            ], win_pct or self._last_win_prob
        name = _safe_card_name(chosen_cid) or f"{ui_index + 1}号位"
        sig = ("choose_discover", turn, choice_id, ui_index, chosen_cid)
        if self._last_logged_plan_sig != sig:
            self._last_logged_plan_sig = sig
            alts: list[str] = []
            for opt in options:
                if not isinstance(opt, dict) or opt is best:
                    continue
                ocid = str(opt.get("cardId") or "")
                oeid = opt.get("entityId")
                oidx = self._find_choice_ui_index(state, payload, oeid, ocid)
                oname = _safe_card_name(ocid) or ocid
                ow = _extract_win_prob_percent(opt)
                slot_tag = f"{oidx + 1}号位" if oidx is not None else ""
                w_tag = f"({ow:.1f}%)" if ow is not None else ""
                alts.append(f"{slot_tag}「{oname}」{w_tag}")
            w_str = f"胜率 {win_pct:.1f}% · " if win_pct is not None else ""
            alt_str = f" ｜ 备选：{'、'.join(alts[:3])}" if alts else ""
            self._report(f"[策略推荐] T{turn} 发现/技能选择（{w_str}{elapsed_ms:.0f}ms）：选 {ui_index + 1}号位「{name}」{alt_str}")
            self._record_sample_step(
                state,
                phase="CHOICE",
                action_type=str(ActionKind.CHOOSE_DISCOVER.value),
                action_text=f"发现选择 {ui_index + 1}号位 {name}",
                winrate=win_pct,
                latency_ms=elapsed_ms,
                candidates=choice_cands,
                dedup_token=sig,
            )
        action = ProposedAction(
            action_id=self._next_action_id(),
            frame_id=f"hp-choose-{choice_id}",
            created_at=time.time(),
            turn_number=turn,
            log_revision=revision,
            raw_instruction=f"发现选择 {ui_index + 1}号位 {name}",
            normalized_instruction=f"选择{ui_index + 1}号位卡牌",
            action=ActionKind.CHOOSE_DISCOVER,
            source=SlotRef("discover_slot", owner="friendly", index=ui_index + 1),
            choice_name=name,
            choice_card_id=chosen_cid or None,
            entity_id=str(chosen_eid) if chosen_eid is not None else None,
            semantic_confidence=1.0,
        )
        return [action], win_pct or self._last_win_prob

    def _fallback_hand_target_choice(
        self, client: Any, payload: dict[str, Any]
    ) -> dict[str, Any]:
        """Evaluate `ChoiceType=TARGET` hand-card options via neural `winrate` when upstream `choose` rejects non-Character targets."""
        raw_opts = [
            o for o in (payload.get("choiceOptions") or payload.get("options") or ())
            if isinstance(o, dict) and o.get("entityId") is not None
        ]
        if not raw_opts:
            return {"ok": False}
        choice_source = str(payload.get("choiceSource") or "")
        turn = int(payload.get("turn") or 0)

        # 1) Honor lookahead CHOOSE step cached from the immediately preceding `advise` call if available
        cached = self._cached_follow_choice
        if cached is not None:
            c_turn, c_src, c_step = cached
            if (not c_src or c_src == choice_source) and (not c_turn or abs(c_turn - turn) <= 1):
                wanted_eid = c_step.get("targetEntityId") or c_step.get("sourceEntityId")
                wanted_cid = str(c_step.get("target") or c_step.get("source") or "")
                matched = next(
                    (o for o in raw_opts if wanted_eid and str(o.get("entityId")) == str(wanted_eid)),
                    None,
                ) or next(
                    (o for o in raw_opts if wanted_cid and str(o.get("cardId")) == wanted_cid),
                    None,
                )
                if matched is not None:
                    self._cached_follow_choice = None
                    ordered = [matched] + [o for o in raw_opts if o is not matched]
                    return {
                        "ok": True,
                        "type": "choose",
                        "winProb": (self._last_win_prob / 100.0) if self._last_win_prob else 0.5,
                        "options": [
                            {**o, "recommended": idx == 0}
                            for idx, o in enumerate(ordered)
                        ],
                    }

        # 2) Neural post-choice value evaluation via `type="winrate"`
        own_hand = [dict(c) for c in (payload.get("ownHand") or ()) if isinstance(c, dict)]
        req_fn = getattr(client, "request", None) or getattr(client, "winrate", None)
        scored: list[tuple[float, int, dict[str, Any]]] = []
        base_req = {
            k: v
            for k, v in payload.items()
            if k not in ("choiceOptions", "options", "choiceType", "choiceSource", "choiceEffect")
        }
        base_req["type"] = "winrate"
        base_req["pendingChoice"] = False

        for idx, opt in enumerate(raw_opts):
            eid = opt.get("entityId")
            sim_hand = [dict(c) for c in own_hand]
            target_pos = next(
                (i for i, c in enumerate(sim_hand) if str(c.get("entityId")) == str(eid)),
                None,
            )
            if target_pos is not None:
                if choice_source == "CATA_200":
                    # 古神的眼线：将选中的手牌变形成为 0 费幸运币 GAME_005
                    sim_hand[target_pos]["cardId"] = "GAME_005"
                    sim_hand[target_pos]["cardType"] = "SPELL"
                    sim_hand[target_pos]["cost"] = 0
                elif choice_source == "BE_036":
                    # 纯净圣母：选中的牌减 5 费，向两侧递减 (4, 3, 2, 1)
                    for j, hc in enumerate(sim_hand):
                        red = 5 - abs(j - target_pos)
                        if red > 0:
                            hc["cost"] = max(0, int(hc.get("cost") or 0) - red)
                else:
                    sim_hand[target_pos]["cost"] = max(0, int(sim_hand[target_pos].get("cost") or 0) - 1)
            prob = 0.5
            if callable(req_fn) and len(raw_opts) > 1:
                try:
                    w_resp = req_fn({**base_req, "ownHand": sim_hand})
                    if isinstance(w_resp, dict) and w_resp.get("ok"):
                        prob = float(w_resp.get("winProb") or w_resp.get("neuralWinProb") or 0.5)
                except Exception:
                    prob = 0.5
            scored.append((prob, -idx, opt))

        scored.sort(reverse=True)
        top_prob = scored[0][0]
        return {
            "ok": True,
            "type": "choose",
            "winProb": round(top_prob, 4),
            "options": [
                {
                    **item[2],
                    "winProb": round(item[0], 4),
                    "recommended": rank == 0,
                }
                for rank, item in enumerate(scored)
            ],
        }

    def _find_choice_ui_index(
        self,
        state: Any,
        payload: dict[str, Any],
        chosen_eid: Any,
        chosen_cid: str,
    ) -> Optional[int]:
        wanted_eid = str(chosen_eid) if chosen_eid is not None else ""
        # 1) Authoritative UI order from Arriver's state.general_choice_entity_ids
        gen_eids = getattr(state, "general_choice_entity_ids", None) or {}
        if wanted_eid and gen_eids:
            for idx, eid in sorted(gen_eids.items()):
                if str(eid) == wanted_eid:
                    return int(idx)
        # 2) HearthPilot tracker pending_choice["entities"] (original Power.log order)
        pending = self._tracker.pending_choice or {}
        entities = pending.get("entities") or ()
        if wanted_eid and entities:
            for idx, eid in enumerate(entities):
                if str(eid) == wanted_eid:
                    return idx
        # 3) Payload options list order (also original UI order)
        for idx, opt in enumerate(payload.get("options") or ()):
            if isinstance(opt, dict) and wanted_eid and str(opt.get("entityId")) == wanted_eid:
                return idx
        # 4) Fallback match by cardId
        gen_cards = getattr(state, "general_choice_cards", None) or {}
        if chosen_cid and gen_cards:
            norm = _normalize_old_god_ability(chosen_cid)
            for idx, cid in sorted(gen_cards.items()):
                if cid == chosen_cid or _normalize_old_god_ability(cid) == norm:
                    return int(idx)
        return 0 if (gen_eids or entities) else None

    def _plan_advise(
        self, client: Any, payload: dict[str, Any], state: Any, revision: int
    ) -> tuple[list[ProposedAction], Optional[float]]:
        t0 = time.perf_counter()
        resp = client.advise(payload)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        if not isinstance(resp, dict) or not resp.get("ok"):
            err = str(resp.get("error") or "未知推理错误") if isinstance(resp, dict) else "推理返回为空"
            turn = int(getattr(state, "game_num_turns_in_play", 0) or 0)
            sig = ("advise_error", turn, err)
            if self._last_logged_plan_sig != sig:
                self._last_logged_plan_sig = sig
                self._report(f"[HearthPilot] T{turn} 策略推理返回异常：{err}")
                self._record_sample_anomaly("pilot_advise_error", err, turn=turn)
            return [], self._last_win_prob
        win_pct = _extract_win_prob_percent(resp)
        if win_pct is not None:
            self._last_win_prob = win_pct
            self._last_win_prob_turn = int(getattr(state, "game_num_turns_in_play", 0) or 0)

        blocked = set(getattr(state, "blocked_action_keys", ()) or ())
        raw_steps = list(resp.get("line") or resp.get("steps") or ())
        candidates_raw = list(resp.get("candidates") or ())
        # IMPORTANT: Only `raw_steps[0]` is a root-state move! `raw_steps[1:]` are future
        # sequential moves (often ending in `END_TURN`) conditioned on `raw_steps[0]` having
        # executed. If `raw_steps[0]` is blocked or disallowed, fall back to ranked root
        # alternatives in `candidates_raw`, NEVER `raw_steps[1:]`!
        candidate_steps: list[dict[str, Any]] = []
        if raw_steps and isinstance(raw_steps[0], dict):
            candidate_steps.append(raw_steps[0])
        for cand in candidates_raw:
            if isinstance(cand, dict) and isinstance(cand.get("step"), dict):
                step_obj = cand["step"]
                if step_obj not in candidate_steps:
                    candidate_steps.append(step_obj)

        proposed_list: list[ProposedAction] = []
        chosen_step_idx: Optional[int] = None
        for idx, step in enumerate(candidate_steps):
            if not isinstance(step, dict):
                continue
            # Always validate first chosen step against live Power.log DebugPrintOptions
            if (
                not proposed_list
                and getattr(self._tracker, "options_id", None) is not None
                and not self._allows_advice_step(step)
            ):
                continue
            action = self._step_to_proposed_action(step, payload, state, revision)
            if action is None:
                continue
            if self.identity_key(state, action) in blocked:
                continue
            proposed_list.append(action)
            chosen_step_idx = idx
            # Only return the primary planned sequence (plus validated head)
            if idx == 0 and raw_steps:
                if (
                    len(raw_steps) >= 2
                    and isinstance(raw_steps[1], dict)
                    and str(raw_steps[1].get("type") or "").upper() == "CHOOSE"
                ):
                    self._cached_follow_choice = (
                        int(getattr(state, "game_num_turns_in_play", 0) or 0),
                        str(step.get("source") or ""),
                        dict(raw_steps[1]),
                    )
                for follow in raw_steps[1:]:
                    if isinstance(follow, dict):
                        pa = self._step_to_proposed_action(follow, payload, state, revision)
                        if pa is not None:
                            proposed_list.append(pa)
                break
            break

        # Safety net: if every candidate action in `resp` was blacklisted for this
        # turn (e.g. after 3 unconfirmed clicks), fall back to END_TURN rather than
        # spinning in `no_local_action` forever (crucial in rope-less Practice mode).
        if not proposed_list and candidate_steps and getattr(state, "is_my_turn", False):
            end_action = self._step_to_proposed_action(
                {"type": "END_TURN"}, payload, state, revision
            )
            if end_action is not None:
                proposed_list.append(end_action)

        # Emit clean, step-by-step full turn plan log (deduplicated per options state)
        if proposed_list:
            turn = int(getattr(state, "game_num_turns_in_play", 0) or 0)
            try:
                opt_id = self._tracker.advisor_choice_id(payload) if payload and payload.get("type") else 0
            except (TypeError, KeyError, IndexError):
                opt_id = 0
            line_descs: list[str] = []
            if chosen_step_idx == 0 and raw_steps:
                for i, rs in enumerate(raw_steps, start=1):
                    if isinstance(rs, dict):
                        line_descs.append(f"{i}. {self._describe_raw_step(rs)}")
            else:
                for i, pa in enumerate(proposed_list, start=1):
                    line_descs.append(f"{i}. {pa.raw_instruction}")
            plan_text = " → ".join(line_descs)
            sig = ("advise", turn, opt_id, plan_text)
            if self._last_logged_plan_sig != sig:
                self._last_logged_plan_sig = sig
                top_score = 0.0
                if candidates_raw and isinstance(candidates_raw[0], dict):
                    try:
                        top_score = float(candidates_raw[0].get("score") or 0.0)
                    except (TypeError, ValueError):
                        top_score = 0.0
                lethal_tag = " 🔥斩杀线" if (top_score >= 999999 or (win_pct is not None and win_pct >= 99.95)) else ""
                eff_win = win_pct if win_pct is not None else self._last_win_prob
                w_str = f"胜率 {eff_win:.1f}%{lethal_tag} · " if eff_win is not None else ""
                alt_descs: list[str] = []
                for cand in candidates_raw[1:3]:
                    if isinstance(cand, dict) and isinstance(cand.get("step"), dict):
                        cw = _extract_win_prob_percent(cand)
                        cw_tag = f"({cw:.1f}%)" if cw is not None else ""
                        alt_descs.append(f"{self._describe_raw_step(cand['step'])}{cw_tag}")
                alt_str = f" ｜ 备选首步：{' / '.join(alt_descs)}" if alt_descs else ""
                self._report(
                    f"[策略推荐] T{turn} 整回合路线（{w_str}{elapsed_ms:.0f}ms）：{plan_text}"
                    f" ｜ 当前执行：{proposed_list[0].normalized_instruction}{alt_str}"
                )
                sample_cands: list[dict[str, Any]] = []
                for cand in candidates_raw[:5]:
                    if isinstance(cand, dict) and isinstance(cand.get("step"), dict):
                        sample_cands.append({
                            "action": self._describe_raw_step(cand["step"]),
                            "winrate": _extract_win_prob_percent(cand),
                        })
                played_cid = ""
                if chosen_step_idx is not None and 0 <= chosen_step_idx < len(candidate_steps):
                    cstep = candidate_steps[chosen_step_idx]
                    if isinstance(cstep, dict) and str(cstep.get("type") or "").upper() == "PLAY":
                        played_cid = str(cstep.get("cardId") or "")
                self._record_sample_step(
                    state,
                    phase="MAIN_ACTION",
                    action_type=str(proposed_list[0].action.value),
                    action_text=str(proposed_list[0].raw_instruction or proposed_list[0].normalized_instruction),
                    plan_line=plan_text,
                    winrate=eff_win,
                    lethal=bool(lethal_tag),
                    latency_ms=elapsed_ms,
                    candidates=sample_cands,
                    played_card_id=played_cid,
                    dedup_token=sig,
                )

        return proposed_list, win_pct or self._last_win_prob

    def _allows_advice_step(self, step: dict[str, Any]) -> bool:
        """Validate `step` against live `DebugPrintOptions`, fixing upstream Old God target rules."""
        if self._tracker.allows_advice(step):
            return True
        if str(step.get("type") or "") != "ACTIVATE_OLD_GOD":
            return False
        source_id = step.get("sourceEntityId")
        target_id = int(step.get("targetEntityId") or 0)
        ability = _normalize_old_god_ability(step.get("ability"))
        if not source_id or not target_id or not ability:
            return False
        entries = self._tracker.option_entries.get(("POWER", source_id), ())
        if not any(err == "NONE" for err, _ in entries):
            return False
        ent = self._tracker.entities.get(source_id)
        used = self._tracker._old_god_used_abilities(ent) if hasattr(self._tracker, "_old_god_used_abilities") else set()
        raw_ab = str(step.get("ability") or "")
        if ability in used or raw_ab in used:
            return False
        target = self._tracker.entities.get(target_id)
        local_pid = getattr(self._tracker, "local_player_id", None) or (
            ent.itag("CONTROLLER") if ent is not None else None
        )
        if target is None or local_pid not in (1, 2) or target.tag("ZONE") != "PLAY":
            return False
        if any(target.itag(t) for t in ("DORMANT", "UNTOUCHABLE", "TO_BE_DESTROYED")):
            return False
        if hasattr(self._tracker, "_attached_dormant_turns") and self._tracker._attached_dormant_turns(target):
            return False
        ctype = target.tag("CARDTYPE")
        ctrl = target.itag("CONTROLLER")
        if ctype in ("MINION", "HERO") and target.itag("HEALTH", 1) <= target.itag("DAMAGE"):
            return False
        # N'Zoth targeted abilities target ANOTHER friendly minion
        if ability in ("BE_017t4", "BE_017t6"):
            return ctrl == local_pid and ctype == "MINION" and int(target_id) != int(source_id)
        # Yogg-Saron's Madness (10 damage) can target ANY character (including Enemy Hero for lethal!)
        if ability == "BE_009t2":
            if ctype not in ("MINION", "HERO"):
                return False
            if ctrl != local_pid and any(target.itag(t) for t in ("STEALTH", "IMMUNE", "CANT_BE_DAMAGED")):
                return False
            return True
        # C'Thun's Glare targets an enemy minion (Elusive only blocks spells/hero powers, not minion abilities)
        if ability == "BE_013t3":
            return (
                ctrl == (3 - local_pid)
                and ctype == "MINION"
                and not any(target.itag(t) for t in ("STEALTH", "IMMUNE"))
            )
        return False

    def _step_to_proposed_action(
        self,
        step: dict[str, Any],
        payload: dict[str, Any],
        state: Any,
        revision: int,
    ) -> Optional[ProposedAction]:
        kind = str(step.get("type") or "").upper()
        turn = int(getattr(state, "game_num_turns_in_play", 0) or 0)
        opt_id = self._tracker.advisor_choice_id(payload) if payload and payload.get("type") else 0
        frame_id = f"hp-opt-{opt_id}"
        source_eid = step.get("sourceEntityId")
        target_eid = step.get("targetEntityId")
        source_cid = str(step.get("source") or "")
        target_cid = str(step.get("target") or "")
        now = time.time()

        if kind == "END_TURN":
            return ProposedAction(
                action_id=self._next_action_id(),
                frame_id=frame_id,
                created_at=now,
                turn_number=turn,
                log_revision=revision,
                raw_instruction="结束回合",
                normalized_instruction="结束回合",
                action=ActionKind.END_TURN,
                semantic_confidence=1.0,
            )

        if kind in ("PLAY_CARD", "TRADE_CARD", "PREPARE_CARD"):
            hand_idx, hand_card = self._find_hand_card(state, payload, source_eid, source_cid)
            if hand_idx is None:
                return None
            card_id = str(getattr(hand_card, "card_id", None) or source_cid)
            cardtype = str(getattr(hand_card, "cardtype", None) or "").upper() or None
            name = _safe_card_name(card_id) or str(card_id)
            cost = int(getattr(hand_card, "current_cost", 0) or 0)
            src_ref = SlotRef("hand_slot", owner="friendly", index=hand_idx + 1)

            if kind in ("TRADE_CARD", "PREPARE_CARD"):
                verb = "预备" if kind == "PREPARE_CARD" else "交易"
                return ProposedAction(
                    action_id=self._next_action_id(),
                    frame_id=frame_id,
                    created_at=now,
                    turn_number=turn,
                    log_revision=revision,
                    raw_instruction=f"{verb} {hand_idx + 1}号位 {name}",
                    normalized_instruction=f"{verb}{hand_idx + 1}号位卡牌",
                    action=ActionKind.TRADE_CARD,
                    source=src_ref,
                    card_type=cardtype,
                    source_name=name,
                    cost=cost,
                    entity_id=str(getattr(hand_card, "entity_id", source_eid)),
                    semantic_confidence=1.0,
                )

            choose_one = int(step.get("chooseOne") or 0)
            either_side = cardtype == "MINION" and _is_either_side_card(card_id)
            dest_ref = None
            if cardtype in ("MINION", "LOCATION"):
                dest_owner = "enemy" if (either_side and choose_one == 2) else "friendly"
                pos = step.get("position")
                board_len = len(ordered_board(state, dest_owner))
                if pos is not None and int(pos) >= 0:
                    gap_0 = min(board_len, int(pos))
                else:
                    gap_0 = board_len
                dest_ref = SlotRef("board_gap", owner=dest_owner, index=gap_0 + 1)

            target_ref = None
            target_name = None
            if target_eid:
                target_ref = self._resolve_target_ref(
                    state, target_eid, allow_friendly_hand=True
                )
                if target_ref is None:
                    return None
                target_name = _safe_card_name(target_cid) or None

            choice_card_id = (
                None if either_side else (f"#{choose_one}" if choose_one in (1, 2, 3, 4) else None)
            )

            return ProposedAction(
                action_id=self._next_action_id(),
                frame_id=frame_id,
                created_at=now,
                turn_number=turn,
                log_revision=revision,
                raw_instruction=f"打出 {hand_idx + 1}号位 {name}",
                normalized_instruction=f"打出{hand_idx + 1}号位{name}",
                action=ActionKind.PLAY_CARD,
                source=src_ref,
                destination=dest_ref,
                target=target_ref,
                card_type=cardtype,
                source_name=name,
                target_name=target_name,
                cost=cost,
                choice_card_id=choice_card_id,
                entity_id=str(getattr(hand_card, "entity_id", source_eid)),
                target_entity_id=str(target_eid) if target_eid else None,
                semantic_confidence=1.0,
            )

        if kind == "HERO_POWER":
            target_ref = None
            target_name = None
            if target_eid:
                target_ref = self._resolve_target_ref(state, target_eid)
                if target_ref is None:
                    return None
                target_name = _safe_card_name(target_cid) or None
            choose_one = int(step.get("chooseOne") or 0)
            choice_card_id = f"#{choose_one}" if choose_one in (1, 2, 3, 4) else None
            name = _safe_card_name(source_cid) or "英雄技能"
            return ProposedAction(
                action_id=self._next_action_id(),
                frame_id=frame_id,
                created_at=now,
                turn_number=turn,
                log_revision=revision,
                raw_instruction=f"使用英雄技能 {name}",
                normalized_instruction=f"使用英雄技能{name}",
                action=ActionKind.USE_HERO_POWER,
                source=SlotRef("hero_power", owner="friendly", index=1),
                target=target_ref,
                source_name=name if source_cid else None,
                target_name=target_name,
                choice_card_id=choice_card_id,
                entity_id=str(source_eid) if source_eid else None,
                target_entity_id=str(target_eid) if target_eid else None,
                semantic_confidence=1.0,
            )

        if kind == "HERO_ATTACK":
            target_ref = self._resolve_target_ref(state, target_eid)
            if target_ref is None:
                return None
            return ProposedAction(
                action_id=self._next_action_id(),
                frame_id=frame_id,
                created_at=now,
                turn_number=turn,
                log_revision=revision,
                raw_instruction="我方英雄攻击",
                normalized_instruction="我方英雄攻击",
                action=ActionKind.ATTACK,
                source=SlotRef("hero", owner="friendly"),
                target=target_ref,
                target_name=_safe_card_name(target_cid) or None,
                entity_id=str(source_eid) if source_eid else None,
                target_entity_id=str(target_eid) if target_eid else None,
                semantic_confidence=1.0,
            )

        if kind == "MINION_ATTACK":
            board_slot_1 = self._find_board_slot_1based(state, "friendly", source_eid)
            target_ref = self._resolve_target_ref(state, target_eid)
            if board_slot_1 is None or target_ref is None:
                return None
            name = _safe_card_name(source_cid) or f"{board_slot_1}号位随从"
            return ProposedAction(
                action_id=self._next_action_id(),
                frame_id=frame_id,
                created_at=now,
                turn_number=turn,
                log_revision=revision,
                raw_instruction=f"{board_slot_1}号位随从 {name} 攻击",
                normalized_instruction=f"{board_slot_1}号位随从攻击",
                action=ActionKind.ATTACK,
                source=SlotRef("board_slot", owner="friendly", index=board_slot_1),
                target=target_ref,
                source_name=name,
                target_name=_safe_card_name(target_cid) or None,
                entity_id=str(source_eid) if source_eid else None,
                target_entity_id=str(target_eid) if target_eid else None,
                semantic_confidence=1.0,
            )

        if kind in ("USE_LOCATION", "ACTIVATE_LOCATION", "LOCATION"):
            board_slot_1 = self._find_board_slot_1based(state, "friendly", source_eid)
            if board_slot_1 is None:
                return None
            target_ref = None
            if target_eid:
                target_ref = self._resolve_target_ref(
                    state, target_eid, allow_friendly_hand=True
                )
                if target_ref is None:
                    return None
            name = _safe_card_name(source_cid) or f"{board_slot_1}号位地标"
            return ProposedAction(
                action_id=self._next_action_id(),
                frame_id=frame_id,
                created_at=now,
                turn_number=turn,
                log_revision=revision,
                raw_instruction=f"使用 {board_slot_1}号位地标 {name}",
                normalized_instruction=f"使用{board_slot_1}号位地标",
                action=ActionKind.USE_LOCATION,
                source=SlotRef("board_slot", owner="friendly", index=board_slot_1),
                target=target_ref,
                source_name=name,
                target_name=_safe_card_name(target_cid) or None,
                entity_id=str(source_eid) if source_eid else None,
                target_entity_id=str(target_eid) if target_eid else None,
                semantic_confidence=1.0,
            )

        if kind == "ACTIVATE_OLD_GOD":
            board_slot_1 = self._find_board_slot_1based(state, "friendly", source_eid)
            if board_slot_1 is None:
                return None
            ability_id = _normalize_old_god_ability(step.get("ability"))
            if not ability_id:
                return None
            target_ref = None
            if target_eid:
                target_ref = self._resolve_target_ref(state, target_eid)
                if target_ref is None:
                    return None
            ab_name = _safe_card_name(ability_id) or ability_id
            return ProposedAction(
                action_id=self._next_action_id(),
                frame_id=frame_id,
                created_at=now,
                turn_number=turn,
                log_revision=revision,
                raw_instruction=f"发动古神技能 {ab_name}",
                normalized_instruction=f"发动古神技能{ab_name}",
                action=ActionKind.USE_MINION_ABILITY,
                source=SlotRef("board_slot", owner="friendly", index=board_slot_1),
                target=target_ref,
                source_name=_safe_card_name(source_cid) or None,
                choice_name=ab_name,
                choice_card_id=ability_id,
                target_name=_safe_card_name(target_cid) or None,
                entity_id=str(source_eid) if source_eid else None,
                target_entity_id=str(target_eid) if target_eid else None,
                semantic_confidence=1.0,
            )

        if kind == "LAUNCH_STARSHIP":
            board_slot_1 = self._find_board_slot_1based(state, "friendly", source_eid)
            if board_slot_1 is None:
                return None
            return ProposedAction(
                action_id=self._next_action_id(),
                frame_id=frame_id,
                created_at=now,
                turn_number=turn,
                log_revision=revision,
                raw_instruction=f"发射 {board_slot_1}号位星舰",
                normalized_instruction=f"发射{board_slot_1}号位星舰",
                action=ActionKind.LAUNCH_STARSHIP,
                source=SlotRef("board_slot", owner="friendly", index=board_slot_1),
                entity_id=str(source_eid) if source_eid else None,
                semantic_confidence=1.0,
            )

        return None

    # --------------------------------------------------------- Entity Lookup Helpers
    @staticmethod
    def _find_hand_card(
        state: Any, payload: dict[str, Any], source_eid: Any, source_cid: str
    ) -> tuple[Optional[int], Any]:
        hand = list(getattr(state, "my_hand_cards", ()) or ())
        if source_eid is not None:
            wanted = str(source_eid)
            for idx, card in enumerate(hand):
                if str(getattr(card, "entity_id", "")) == wanted:
                    return idx, card
        # Fallback: match payload ownHand zonePosition (1-based)
        for item in (payload.get("ownHand") or ()):
            if isinstance(item, dict) and str(item.get("entityId")) == str(source_eid):
                zpos = int(item.get("zonePosition", 0) or 0)
                if 1 <= zpos <= len(hand):
                    return zpos - 1, hand[zpos - 1]
        if source_cid:
            for idx, card in enumerate(hand):
                if getattr(card, "card_id", None) == source_cid:
                    return idx, card
        return None, None

    @staticmethod
    def _find_board_slot_1based(state: Any, side: str, entity_id: Any) -> Optional[int]:
        if entity_id is None:
            return None
        wanted = str(entity_id)
        try:
            board = ordered_board(state, side)
        except Exception:
            return None
        for idx, entry in enumerate(board):
            if str(getattr(entry.entity, "entity_id", "")) == wanted:
                return idx + 1
        return None

    def _resolve_target_ref(
        self, state: Any, entity_id: Any, *, allow_friendly_hand: bool = False
    ) -> Optional[SlotRef]:
        if entity_id is None:
            return None
        wanted = str(entity_id)
        my_hero = getattr(state, "my_hero", None)
        if my_hero is not None and str(getattr(my_hero, "entity_id", "")) == wanted:
            return SlotRef("hero", owner="friendly")
        oppo_hero = getattr(state, "oppo_hero", None)
        if oppo_hero is not None and str(getattr(oppo_hero, "entity_id", "")) == wanted:
            return SlotRef("hero", owner="enemy")

        enemy_slot = self._find_board_slot_1based(state, "enemy", entity_id)
        if enemy_slot is not None:
            return SlotRef("board_slot", owner="enemy", index=enemy_slot)
        friendly_slot = self._find_board_slot_1based(state, "friendly", entity_id)
        if friendly_slot is not None:
            return SlotRef("board_slot", owner="friendly", index=friendly_slot)

        if allow_friendly_hand:
            for idx, card in enumerate(getattr(state, "my_hand_cards", ()) or ()):
                if str(getattr(card, "entity_id", "")) == wanted:
                    return SlotRef("hand_slot", owner="friendly", index=idx + 1)
        return None

    # --------------------------------------------------------- StrategyPlannerPort Helpers
    def joint_plan(self, state: Any, actions: Any, score: Any, box_action: Any) -> Optional[dict]:
        del state, actions, score, box_action
        return None

    def describe(self, action: ProposedAction) -> str:
        if action is None:
            return ""
        text = str(getattr(action, "raw_instruction", "") or getattr(action, "normalized_instruction", "") or "")
        if action.target_name and action.target_name not in text:
            text += f" → {action.target_name}"
        return text

    @staticmethod
    def _slot_identity(slot: Optional[SlotRef]) -> str:
        if slot is None:
            return ""
        return f"{slot.kind}:{slot.owner or ''}:{slot.index or ''}"

    def identity_key(self, state: Any, action: ProposedAction) -> tuple:
        """Must match `RecommendationFlow._action_identity` tuple schema so
        `state.blocked_action_keys` filters unconfirmed actions on the 1st blacklist hit.
        """
        del state
        if action is None:
            return ()
        source_key = (
            str(action.entity_id)
            if action.entity_id
            else self._slot_identity(action.source)
        )
        target_key = (
            str(action.target_entity_id)
            if action.target_entity_id
            else self._slot_identity(action.target)
        )
        return (
            action.action.value,
            source_key,
            target_key,
            getattr(action, "choice_card_id", None) or "",
        )


__all__ = [
    "HearthPilotPlanner",
    "ensure_hearthstone_logging",
    "list_checkpoints",
    "list_strategy_labels",
    "probe_hearthpilot_environment",
    "resolve_hearthpilot_paths",
]
