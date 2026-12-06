from __future__ import annotations

import re
from typing import Callable

from lol_helper.core.models import AugmentInfo

# 统一机制标签词表（同时兼容规则提取与未来 LLM 增量打标）
MECHANISM_KEYWORDS: dict[str, tuple[str, ...]] = {
    "技能暴击": (
        "珠光护手",
        "JeweledGauntlet",
        "Vulnerability",
        "易损",
        "技能可以暴击",
        "暴击几率",
        "暴击",
        "Crit",
    ),
    "攻击特效": (
        "特效",
        "OnHit",
        "TwiceThrice",
        "秘术冲拳",
        "MysticPunch",
        "灵巧",
        "范式",
        "台风",
        "Typhoon",
        "DualWield",
        "双刀流",
        "幻影",
        "攻速",
        "AttackSpeed",
        "TapDancer",
        "踢踏舞",
        "LightningStrikes",
        "闪电打击",
        "扇巴掌",
    ),
    "无限急速": (
        "尤里卡",
        "Eureka",
        "技能急速",
        "AbilityHaste",
        "Haste",
        "面包与",
        "BreadAnd",
        "刷新",
        "冷却",
        "Cooldown",
        "加速",
        "循环",
        "Recursion",
        "法力",
        "心灵",
        "MindToMatter",
        "溢流",
        "Overflow",
    ),
    "大招质变": (
        "终极",
        "Ultimate",
        "大招",
        "你摸不到",
        "CantTouchThis",
        "终极唤醒",
        "终极革新",
        "回归基本功",
        "BackToBasics",
    ),
    "灼烧DOT": (
        "炼狱",
        "InfernalConduit",
        "灼烧",
        "燃烧",
        "Burn",
        "火",
        "魔法飞弹",
        "MagicMissile",
        "灵魂虹吸",
        "持续伤害",
        "DOT",
    ),
    "护盾治疗": (
        "护盾",
        "治疗",
        "Shield",
        "Heal",
        "急救",
        "圣杯",
        "神圣",
        "喂呜喂呜",
        "Windspeaker",
        "AllForYou",
        "全为你好",
        "护阵",
        "吸血",
        "Omnivamp",
        "全能吸血",
    ),
    "坦度血量": (
        "歌利亚",
        "Goliath",
        "泰坦",
        "心之钢",
        "SteelYourHeart",
        "最大生命",
        "生命值",
        "Health",
        "护甲",
        "魔抗",
        "坦克",
        "巨人",
        "TankEngine",
        "巨像",
        "Colossus",
        "勇气",
        "坚毅",
        "不屈",
        "体型",
    ),
    "机动射程": (
        "瞄准镜",
        "Scoped",
        "射程",
        "攻击距离",
        "移速",
        "MoveSpeed",
        "冲刺",
        "Dash",
        "位移",
        "闪现",
        "Flash",
        "雪球",
        "Snowball",
        "飞雷神",
        "闪烁",
        "灵动",
        "闪避",
    ),
    "爆发斩杀": (
        "利刃华尔兹",
        "BladeWaltz",
        "斩杀",
        "Execute",
        "处决",
        "收集者",
        "玻璃大炮",
        "GlassCannon",
        "俯冲轰炸",
        "DiveBomber",
        "爆炸",
        "穿透",
        "穿甲",
        "法穿",
        "增伤",
        "GiantSlayer",
        "巨人杀手",
    ),
    "召唤控制": (
        "控制",
        "定身",
        "眩晕",
        "魅惑",
        "击飞",
        "减速",
        "禁锢",
        "冰川",
        "Glacial",
        "地震",
        "Earthwake",
        "召唤",
        "Minion",
        "炮台",
        "激光",
        "轨道",
        "Orbital",
    ),
    "属性转化": (
        "物理转魔法",
        "魔法转物理",
        "ADAPt",
        "EscAPADe",
        "转化",
        "法强转",
        "攻击力转",
        "双修",
        "全属性",
        "OmniSoul",
        "全能龙魂",
        "属性锻造",
        "铁砧",
    ),
    "装备联动": (
        "尖端发明家",
        "ApexInventor",
        "装备急速",
        "任务",
        "Quest",
        "帽",
        "无尽",
        "心之钢",
        "棱彩蛋",
        "金币",
        "赏金",
    ),
}

DISPLAY_TAG_MAP: dict[str, str] = {
    "kDamage": "输出强化",
    "kSpeed": "机动攻速",
    "kResilience": "坦度生存",
    "kAlly": "护盾治疗",
    "kUtility": "功能机制",
    "kQuest": "装备联动",
    "kQuestline": "装备联动",
}


def strip_html(text: str) -> str:
    if not text:
        return ""
    cleaned = re.sub(r"<[^>]+>", "", text)
    cleaned = re.sub(r"\s+", " ", cleaned)
    return cleaned.strip()


def infer_mechanism_tags(aug: AugmentInfo) -> list[str]:
    """纯程序确定性提取海克斯机制标签（0 成本、毫秒级，作为默认兜底）。"""
    haystack = " ".join(
        [
            aug.name or "",
            aug.api_name or "",
            strip_html(aug.description or ""),
        ]
    )
    tags: list[str] = []

    for tag, keywords in MECHANISM_KEYWORDS.items():
        if any(kw.lower() in haystack.lower() for kw in keywords):
            tags.append(tag)

    for dtag in aug.display_tags:
        mapped = DISPLAY_TAG_MAP.get(dtag)
        if mapped and mapped not in tags:
            tags.append(mapped)

    if not tags:
        tags.append("通用强化")
    return tags


def incremental_tag_diff(
    augments: dict[str, AugmentInfo],
    existing_tags: dict[str, list[str]],
    llm_tagger: Callable[[list[AugmentInfo]], dict[str, list[str]]] | None = None,
) -> tuple[dict[str, list[str]], list[str]]:
    """增量打标流水线：
    - 已有标签的海克斯直接复用（零开销）；
    - 仅对大版本新增的海克斯执行增量打标（优先可选 LLM 翻译官，默认用确定性规则）。
    返回: (更新后的全量标签字典, 本次新增打标的 augment_id 列表)
    """
    updated = dict(existing_tags)
    new_items = [aug for aug_id, aug in augments.items() if aug_id not in updated]

    if not new_items:
        return updated, []

    llm_result: dict[str, list[str]] = {}
    if llm_tagger is not None:
        llm_result = llm_tagger(new_items) or {}

    newly_tagged_ids: list[str] = []
    for aug in new_items:
        tags = llm_result.get(aug.id) or infer_mechanism_tags(aug)
        updated[aug.id] = tags
        newly_tagged_ids.append(aug.id)

    return updated, newly_tagged_ids
