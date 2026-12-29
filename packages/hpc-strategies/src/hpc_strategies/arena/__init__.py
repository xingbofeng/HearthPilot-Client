"""Public Arena statistics feed and drafting strategy engines."""

from .firestone_feed import (
    DEFAULT_FIRESTONE_BASE_URL,
    FirestoneArenaStatsFeed,
    default_firestone_arena_feed,
    parse_firestone_arena_payload,
)
from .hsreplay_feed import (
    ARENA_CLASSES,
    CLASS_ZH_LABELS,
    DEFAULT_HSREPLAY_ARENA_URL,
    DEFAULT_HSREPLAY_PACKAGES_URL,
    ArenaStatsSnapshot,
    CardArenaStat,
    ClassArenaTier,
    HsReplayArenaStatsFeed,
    default_arena_stats_feed,
    parse_hsreplay_arena_payload,
)
from .hsbox_draft import (
    HsBoxActiveOffer,
    HsBoxAiDraftRec,
    HsBoxArenaDomClient,
    HsBoxArenaDraftStrategy,
    HsBoxCardRec,
    HsBoxHeroStat,
)
from .ingame_discover import explain_draft_synergies, score_ingame_discover
from .mulligan_advisor import advise_deck_mulligan, classify_hero_power_threat
from .scorer import PublicArenaDraftStrategy
from .threat_watch import predict_arena_next_turn_threats

__all__ = [
    "ARENA_CLASSES",
    "CLASS_ZH_LABELS",
    "DEFAULT_FIRESTONE_BASE_URL",
    "DEFAULT_HSREPLAY_ARENA_URL",
    "DEFAULT_HSREPLAY_PACKAGES_URL",
    "ArenaStatsSnapshot",
    "CardArenaStat",
    "ClassArenaTier",
    "FirestoneArenaStatsFeed",
    "HsBoxActiveOffer",
    "HsBoxAiDraftRec",
    "HsBoxArenaDomClient",
    "HsBoxArenaDraftStrategy",
    "HsBoxCardRec",
    "HsBoxHeroStat",
    "HsReplayArenaStatsFeed",
    "PublicArenaDraftStrategy",
    "advise_deck_mulligan",
    "classify_hero_power_threat",
    "default_arena_stats_feed",
    "default_firestone_arena_feed",
    "explain_draft_synergies",
    "parse_firestone_arena_payload",
    "parse_hsreplay_arena_payload",
    "predict_arena_next_turn_threats",
    "score_ingame_discover",
]
