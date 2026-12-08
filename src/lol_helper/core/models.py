from __future__ import annotations

from enum import Enum
from typing import Any

from pydantic import BaseModel, Field


class GameModeType(str, Enum):
    CLASSIC = "CLASSIC"
    HEXTECH_ARAM = "HEXTECH_ARAM"
    UNKNOWN = "UNKNOWN"


class GamePhase(str, Enum):
    NONE = "None"
    LOBBY = "Lobby"
    CHAMP_SELECT = "ChampSelect"
    IN_PROGRESS = "InProgress"
    END_OF_GAME = "EndOfGame"


class Rarity(str, Enum):
    SILVER = "silver"
    GOLD = "gold"
    PRISMATIC = "prismatic"


class ChampionInfo(BaseModel):
    id: str
    key: str = ""
    name: str
    title: str = ""
    tags: list[str] = Field(default_factory=list)
    icon_url: str = ""
    games: int = 0
    win_rate: float = 0.5


class ItemInfo(BaseModel):
    id: str
    name: str
    gold_total: int = 0
    description: str = ""
    tags: list[str] = Field(default_factory=list)
    icon_url: str = ""
    is_boots: bool = False


class AugmentInfo(BaseModel):
    id: str
    name: str
    api_name: str = ""
    rarity: Rarity = Rarity.SILVER
    description: str = ""
    icon_url: str = ""
    display_tags: list[str] = Field(default_factory=list)
    mechanism_tags: list[str] = Field(default_factory=list)


class HeroAugmentStat(BaseModel):
    augment_id: str
    games: int = 0
    wins: int = 0
    win_rate: float = 0.5
    low_sample: bool = False


class CoreBuild(BaseModel):
    items: list[str] = Field(default_factory=list)
    games: int = 0
    wins: int = 0
    win_rate: float = 0.5
    pick_rate: float = 0.0


class AugmentItemLift(BaseModel):
    item_id: str
    name: str
    games: int = 0
    wins: int = 0
    win_rate: float = 0.5
    delta_win_rate: float = 0.0


class SynergyRule(BaseModel):
    id: str
    name: str
    description: str
    required_tags: list[str] = Field(default_factory=list)
    required_augment_names: list[str] = Field(default_factory=list)
    bonus_score: float = 8.0
    archetype: str = ""
    is_fun: bool = False


class FunBuildSpec(BaseModel):
    id: str
    title: str
    subtitle: str
    archetype: str
    champion_tags: list[str] = Field(default_factory=list)
    champion_names: list[str] = Field(default_factory=list)
    key_augment_names: list[str] = Field(default_factory=list)
    key_tags: list[str] = Field(default_factory=list)
    recommended_items: list[str] = Field(default_factory=list)
    playstyle_tip: str = ""
    fun_rating: int = 5


class LiveGameSnapshot(BaseModel):
    phase: GamePhase = GamePhase.NONE
    mode: GameModeType = GameModeType.UNKNOWN
    raw_game_mode: str = ""
    champion_id: str | None = None
    champion_name: str = ""
    bench_champion_ids: list[str] = Field(default_factory=list)
    ally_champion_ids: list[str] = Field(default_factory=list)
    enemy_champion_ids: list[str] = Field(default_factory=list)
    owned_item_ids: list[str] = Field(default_factory=list)
    selected_augment_ids: list[str] = Field(default_factory=list)
    target_fun_build_id: str | None = None
    level: int = 3
    game_time: float = 0.0
    source: str = "idle"


class ItemAdvice(BaseModel):
    item_id: str
    name: str
    icon_url: str = ""
    reason: str = ""
    win_rate: float | None = None
    already_owned: bool = False


class AugmentRecommendation(BaseModel):
    augment_id: str
    name: str
    rarity: Rarity
    icon_url: str = ""
    description: str = ""
    slot_index: int | None = None
    is_best: bool = False
    total_score: float
    base_score: float
    synergy_bonus: float
    archetype_bonus: float
    counter_bonus: float
    smoothed_win_rate: float
    raw_win_rate: float
    games: int
    tier: str
    mechanism_tags: list[str] = Field(default_factory=list)
    badges: list[str] = Field(default_factory=list)
    reasons: list[str] = Field(default_factory=list)
    triggered_combos: list[str] = Field(default_factory=list)
    item_shifts: list[ItemAdvice] = Field(default_factory=list)


class OfferEvaluation(BaseModel):
    champion_id: str
    champion_name: str
    round_index: int
    candidates: list[AugmentRecommendation]
    best_pick_id: str | None = None
    should_reroll: bool = False
    reroll_reason: str = ""
    tier_benchmark_score: float = 0.0


class AugmentBadgeRef(BaseModel):
    augment_id: str = ""
    name: str
    rarity: Rarity = Rarity.SILVER
    icon_url: str = ""
    owned: bool = False


class FunBuildMatch(BaseModel):
    id: str
    title: str
    subtitle: str
    archetype: str
    match_score: float
    matched_augments: list[str] = Field(default_factory=list)
    missing_augments: list[str] = Field(default_factory=list)
    key_augments: list[AugmentBadgeRef] = Field(default_factory=list)
    recommended_items: list[ItemAdvice] = Field(default_factory=list)
    playstyle_tip: str = ""
    fun_rating: int = 5


class BenchHeroAdvice(BaseModel):
    champion_id: str
    name: str
    icon_url: str = ""
    win_rate: float = 0.5
    games: int = 0
    tier: str = "B"
    is_current: bool = False


class NextBuildPlan(BaseModel):
    champion_id: str
    champion_name: str
    champion_icon_url: str = ""
    selected_augments: list[AugmentInfo] = Field(default_factory=list)
    locked_archetype: str = "常规强势流"
    target_fun_build_id: str | None = None
    playstyle_summary: list[str] = Field(default_factory=list)
    next_items: list[ItemAdvice] = Field(default_factory=list)
    core_builds: list[dict[str, Any]] = Field(default_factory=list)
    counter_tips: list[str] = Field(default_factory=list)
    fun_builds: list[FunBuildMatch] = Field(default_factory=list)
    bench_ranking: list[BenchHeroAdvice] = Field(default_factory=list)
    wishlist_by_rarity: dict[str, list[AugmentRecommendation]] = Field(
        default_factory=dict
    )
    top_augments_by_rarity: dict[str, list[AugmentRecommendation]] = Field(
        default_factory=dict
    )
