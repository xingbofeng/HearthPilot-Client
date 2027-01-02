# -*- coding: utf-8 -*-
"""Regression tests for FasterStone deck card-pool preflight, Decks.log auto-detection, and deckstring model binding."""

from __future__ import annotations

import base64
import json
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
DESKTOP_DIR = REPO_ROOT / "desktop"
if str(DESKTOP_DIR) not in sys.path:
    sys.path.insert(0, str(DESKTOP_DIR))

from hpc_sim_pilot.deck_utils import (
    check_deck_pool_coverage,
    compute_deck_signature,
    list_builtin_decks,
    load_fasterstone_card_pool,
    match_builtin_deck_by_code,
)
from hpc_sim_pilot.training_service import HearthPilotTrainingService


def _encode_varint(val: int) -> bytes:
    out = bytearray()
    while True:
        b = val & 0x7F
        val >>= 7
        if val:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def _build_deckstring(fmt: int, hero_dbf: int, singles: list[int], doubles: list[int]) -> str:
    buf = bytearray()
    buf.extend(_encode_varint(0))
    buf.extend(_encode_varint(1))
    buf.extend(_encode_varint(fmt))
    buf.extend(_encode_varint(1))
    buf.extend(_encode_varint(hero_dbf))
    buf.extend(_encode_varint(len(singles)))
    for d in singles:
        buf.extend(_encode_varint(d))
    buf.extend(_encode_varint(len(doubles)))
    for d in doubles:
        buf.extend(_encode_varint(d))
    buf.extend(_encode_varint(0))  # n-copies
    buf.extend(_encode_varint(0))  # no sideboards
    return base64.b64encode(bytes(buf)).decode("ascii")


def _make_standard_ood_deck_code() -> str:
    """Construct a valid 30-card Standard deck using cards inside FasterStone facts that is NOT in the 52 builtins."""
    builtin = list_builtin_decks()
    assert len(builtin) >= 2
    # Swap 1 card between two built-in decks of the same hero or build from the first built-in's pool + 1 extra neutral
    base_cov = check_deck_pool_coverage(builtin[0]["code"])
    supported_dbfs, _, _ = load_fasterstone_card_pool()
    existing_dbfs = {int(c["dbf_id"]) for c in base_cov["cards"]}
    # Pick a valid collectible standard-like dbf from another builtin deck's cards that is in supported_dbfs
    swap_dbf = None
    for other in builtin[1:]:
        oc = check_deck_pool_coverage(other["code"])
        for card in oc["cards"]:
            d = int(card["dbf_id"])
            if d in supported_dbfs and d not in existing_dbfs and card.get("card_class") == "NEUTRAL":
                swap_dbf = d
                break
        if swap_dbf:
            break
    assert swap_dbf is not None

    singles: list[int] = []
    doubles: list[int] = []
    replaced = False
    for c in base_cov["cards"]:
        d = int(c["dbf_id"])
        cnt = int(c["count"])
        if not replaced and cnt == 1:
            singles.append(swap_dbf)
            replaced = True
        elif not replaced and cnt == 2:
            singles.append(d)
            singles.append(swap_dbf)
            replaced = True
        elif cnt == 1:
            singles.append(d)
        else:
            doubles.append(d)
    assert replaced
    # Find hero dbf for base_cov hero_class
    from hpc_sim_pilot.planner import _get_base_hero_dbf_by_class

    hero_dbf = _get_base_hero_dbf_by_class()[base_cov["hero_class"]]
    return _build_deckstring(2, hero_dbf, singles, doubles)


def _make_wild_missing_deck_code() -> str:
    """Construct a 30-card Wild deck containing cards guaranteed absent from FasterStone's facts JSON."""
    builtin = list_builtin_decks()
    base_cov = check_deck_pool_coverage(builtin[0]["code"])
    supported_dbfs, _, _ = load_fasterstone_card_pool()

    # Pick 2 real collectible cards from cards.json that are NOT in FasterStone facts
    from hpc_sim_pilot.deck_utils import _load_card_catalog

    by_dbf, _ = _load_card_catalog()
    missing_dbfs = [
        dbf
        for dbf, info in sorted(by_dbf.items())
        if dbf not in supported_dbfs and info.get("type") in ("MINION", "SPELL") and info.get("name")
    ][:2]
    assert len(missing_dbfs) == 2

    singles: list[int] = []
    doubles: list[int] = []
    replaced = 0
    for c in base_cov["cards"]:
        d = int(c["dbf_id"])
        cnt = int(c["count"])
        if replaced < 2 and cnt == 2:
            doubles.append(missing_dbfs[replaced])
            replaced += 1
        elif cnt == 1:
            singles.append(d)
        else:
            doubles.append(d)
    while replaced < 2:
        # Replace a single if needed
        if singles:
            singles.pop()
            singles.append(missing_dbfs[replaced])
        replaced += 1

    from hpc_sim_pilot.planner import _get_base_hero_dbf_by_class

    hero_dbf = _get_base_hero_dbf_by_class()[base_cov["hero_class"]]
    return _build_deckstring(1, hero_dbf, singles, doubles)


def test_fasterstone_facts_pool_covers_all_builtin_decks_and_detects_missing_wild_cards() -> None:
    dbfs, cids, facts_name = load_fasterstone_card_pool()
    assert len(dbfs) > 5000
    assert len(cids) > 5000
    assert facts_name.endswith(".json")

    builtins = list_builtin_decks()
    assert len(builtins) >= 50
    for item in builtins:
        cov = check_deck_pool_coverage(item["code"], name=item["name"])
        assert cov["pool_ok"] is True, f"Builtin deck {item['name']} unexpectedly missing cards: {cov['missing_cards']}"
        assert cov["missing_unique_count"] == 0
        matched = match_builtin_deck_by_code(item["code"])
        assert matched is not None and matched["name"] == item["name"]

    wild_code = _make_wild_missing_deck_code()
    wild_cov = check_deck_pool_coverage(wild_code, name="测试狂野套牌")
    assert wild_cov["pool_ok"] is False
    assert wild_cov["missing_unique_count"] >= 2
    assert wild_cov["missing_total_count"] >= 2
    assert all(m.get("name") for m in wild_cov["missing_cards"])


def test_deckstring_model_binding_preflight_and_auto_eval_bind_lifecycle(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    svc = HearthPilotTrainingService(project_root=tmp_path)
    run_dir = svc._runs_dir / "custom-dk-run"
    run_dir.mkdir(parents=True)
    ckpt = run_dir / "final.pt"
    ckpt.write_bytes(b"fake-weights")
    model_id = "run:custom-dk-run"
    (run_dir / "run_meta.json").write_text(
        json.dumps(
            {
                "model_id": model_id,
                "display_name": "邪恶DK-微调-v1",
                "source": "trained",
                "primary_deck_label": "标准邪恶 DK",
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    ood_code = _make_standard_ood_deck_code()
    wild_code = _make_wild_missing_deck_code()
    builtin_item = list_builtin_decks()[0]

    # Isolate hearthpilot settings to avoid mutating real user config
    hp_state = {
        "pilot_root": "",
        "checkpoint": "",
        "device": "auto",
        "dotnet_bin": "",
        "ev_rerank_top": 4,
        "ev_prior_lambda": 0.002,
        "deck_file": "",
        "deck_match_mode": "auto",
        "custom_deck_code": "",
        "custom_deck_name": "",
    }
    monkeypatch.setattr("hpc_operator.perception.config.hearthpilot_settings", lambda: dict(hp_state))

    # 1) Preflight Decks.log with builtin deck -> builtin_matched
    decks_log = tmp_path / "Decks.log"
    decks_log.write_text(
        f"D 01:00:00.000 Finding Game With Deck:\n### {builtin_item['name']}\n# {builtin_item['code']}\n",
        encoding="utf-8",
    )
    pf_builtin = svc.preflight_live_deck(mode="auto", decks_log_path=decks_log)
    assert pf_builtin["ok"] is True
    assert pf_builtin["status"] == "builtin_matched"
    assert pf_builtin["builtin_deck_name"] == builtin_item["name"]
    assert pf_builtin["pool_ok"] is True

    # 2) Preflight Decks.log with standard OOD custom deck (before binding) -> ood_standard
    decks_log.write_text(
        f"D 01:01:00.000 Finding Game With Deck:\n### 标准邪恶 DK\n# {ood_code}\n",
        encoding="utf-8",
    )
    pf_ood = svc.preflight_live_deck(mode="auto", decks_log_path=decks_log)
    assert pf_ood["ok"] is True
    assert pf_ood["status"] == "ood_standard"
    assert pf_ood["pool_ok"] is True
    assert pf_ood["bound_model"] is None

    # 3) Binding a Wild missing-cards deck must be rejected
    with pytest.raises(ValueError, match="未收录卡牌"):
        svc.bind_model_to_deck(model_id, wild_code, deck_name="狂野缺卡")

    # 4) Bind custom model to the standard OOD deck -> preflight now resolves to bound_custom!
    bind_res = svc.bind_model_to_deck(model_id, ood_code, deck_name="标准邪恶 DK", auto_switch=True)
    assert bind_res["ok"] is True
    assert bind_res["model"]["bound_deck_name"] == "标准邪恶 DK"
    assert bind_res["model"]["bound_deck_signature"] == compute_deck_signature(ood_code)

    pf_bound = svc.preflight_live_deck(mode="auto", decks_log_path=decks_log)
    assert pf_bound["status"] == "bound_custom"
    assert pf_bound["bound_model"] is not None
    assert pf_bound["bound_model"]["id"] == model_id

    # 5) Unbind -> reverts to ood_standard
    unbind_res = svc.unbind_model_deck(model_id)
    assert unbind_res["ok"] is True
    assert unbind_res["model"]["bound_deck_code"] == ""
    assert svc.resolve_deck_binding(ood_code) is None

    # 6) Simulate post-training auto paired evaluation completion -> threshold met binds automatically!
    svc._pending_auto_bind_eval = {
        "after_model_id": model_id,
        "deck_code": ood_code,
        "deck_name": "标准邪恶 DK",
        "threshold_wr": 52.0,
        "run_dir": str(run_dir),
    }
    svc._handle_eval_event(
        {
            "type": "eval_completed",
            "report": {
                "before_model_id": "official:ensemble",
                "after_model_id": model_id,
                "scope": "deck",
                "valid_games": 20,
                "after_winrate": 57.5,
                "before_winrate": 42.5,
                "delta_pp": 15.0,
            },
        },
        after_model_id=model_id,
    )
    assert svc._train_state["post_bind_phase"] == "bound"
    resolved_after_eval = svc.resolve_deck_binding(ood_code)
    assert resolved_after_eval is not None and resolved_after_eval["id"] == model_id

    # 7) Preflight Wild missing-cards deck -> missing_cards
    pf_wild = svc.preflight_live_deck(mode="custom", deck_code=wild_code, deck_name="狂野测试")
    assert pf_wild["status"] == "missing_cards"
    assert pf_wild["pool_ok"] is False
    assert pf_wild["missing_unique_count"] >= 2


def test_live_start_preflight_blocks_missing_wild_cards_and_rpc_routes_work(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from engine import rpc_server, training as training_api

    svc = HearthPilotTrainingService(project_root=tmp_path)
    monkeypatch.setattr(training_api, "get_training_svc", lambda: svc)

    wild_code = _make_wild_missing_deck_code()
    hp_state = {
        "pilot_root": "",
        "checkpoint": "",
        "device": "auto",
        "dotnet_bin": "",
        "ev_rerank_top": 4,
        "ev_prior_lambda": 0.002,
        "deck_file": "",
        "deck_match_mode": "custom",
        "custom_deck_code": wild_code,
        "custom_deck_name": "狂野缺卡测试",
    }
    monkeypatch.setattr("hpc_operator.perception.config.hearthpilot_settings", lambda: dict(hp_state))

    # RPC POST /api/decks/preflight returns missing_cards
    body, code = rpc_server.dispatch_request(
        "POST",
        "/api/decks/preflight",
        {"mode": "custom", "deck_code": wild_code, "deck_name": "狂野缺卡测试"},
    )
    assert code == 200
    assert body["status"] == "missing_cards"
    assert body["pool_ok"] is False

    # Startup guard MUST fail fast before entering live match loop
    ok, err, _sk = training_api.apply_live_deck_preflight_before_start("hearthpilot:custom")
    assert ok is False
    assert "模拟卡池" in err


def test_preflight_auto_does_not_misreport_startup_dump_last_deck_before_queue(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Before any `Finding Game With Deck` entry, startup collection dump must NOT be treated as active deck."""
    from engine import training as training_api

    svc = HearthPilotTrainingService(project_root=tmp_path)
    monkeypatch.setattr(training_api, "get_training_svc", lambda: svc)

    builtin_item = list_builtin_decks()[0]
    wild_code = _make_wild_missing_deck_code()
    decks_log = tmp_path / "Decks.log"
    decks_log.write_text(
        "I 21:46:31.382 Deck Contents Received:\n"
        f"I 21:46:31.382 ### {builtin_item['name']}\n"
        f"I 21:46:31.382 {builtin_item['code']}\n"
        "I 21:46:31.382 ### 末尾狂野套牌\n"
        f"I 21:46:31.382 {wild_code}\n",
        encoding="utf-8",
    )

    hp_state = {
        "pilot_root": "",
        "checkpoint": "",
        "device": "auto",
        "dotnet_bin": "",
        "ev_rerank_top": 4,
        "ev_prior_lambda": 0.002,
        "deck_file": "",
        "deck_match_mode": "auto",
        "custom_deck_code": "",
        "custom_deck_name": "",
    }
    monkeypatch.setattr("hpc_operator.perception.config.hearthpilot_settings", lambda: dict(hp_state))
    monkeypatch.setattr("hpc_sim_pilot.training_service._find_latest_decks_log", lambda: decks_log)

    pf = svc.preflight_live_deck(mode="auto", decks_log_path=decks_log)
    assert pf["ok"] is True
    assert pf["status"] == "no_deck"
    assert pf["source"] == "none"
    assert pf["deck_name"] == ""
    assert pf["deck_code"] == ""
    assert pf["decks_log_available"] is True
    assert pf["decks_log_count"] == 2
    assert pf["decks_log_has_queued"] is False

    # Even though the last deck in the startup dump is a Wild deck, auto start MUST NOT be blocked
    ok, err, resolved = training_api.apply_live_deck_preflight_before_start("hearthpilot:auto")
    assert ok is True
    assert err == ""
    assert resolved == "hearthpilot:auto"
