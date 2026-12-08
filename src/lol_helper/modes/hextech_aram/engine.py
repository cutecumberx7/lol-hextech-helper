from __future__ import annotations

from collections import Counter
from typing import Any

from rapidfuzz import fuzz, process

from lol_helper.core.models import (
    AugmentBadgeRef,
    AugmentInfo,
    AugmentRecommendation,
    BenchHeroAdvice,
    ChampionInfo,
    FunBuildMatch,
    ItemAdvice,
    NextBuildPlan,
    OfferEvaluation,
    Rarity,
)
from lol_helper.data.updater import DataRepository

GENERIC_TAGS = {"通用强化", "功能机制", "输出强化", "机动攻速", "坦度生存"}
PRIOR_SAMPLE_M = 60.0


def _score_to_tier(score: float) -> str:
    if score >= 82:
        return "S+"
    if score >= 73:
        return "S"
    if score >= 64:
        return "A"
    if score >= 54:
        return "B"
    return "C"


class HextechAramEngine:
    """海克斯大乱斗核心推荐与选后动态推演引擎（纯确定性毫秒级计算）。"""

    def __init__(self, repo: DataRepository) -> None:
        self.repo = repo
        # 统计每个海克斯在多少个英雄上出现过（<=30 个英雄视作“英雄专属/稀缺质变”海克斯）
        self._augment_hero_breadth: dict[str, int] = {}
        for amap in repo.hero_augments.values():
            for aid, st in amap.items():
                if st.games >= 50:
                    self._augment_hero_breadth[aid] = (
                        self._augment_hero_breadth.get(aid, 0) + 1
                    )

    def _get_fun_build(self, fun_build_id: str | None) -> Any | None:
        if not fun_build_id:
            return None
        return next((f for f in self.repo.fun_builds if f.id == fun_build_id), None)

    @staticmethod
    def _hero_matches_fun_build(champ: ChampionInfo, fb: Any) -> tuple[bool, bool]:
        """返回 (是否匹配该英雄, 是否为英雄名精准专属命中)。"""
        hero_aliases = {champ.name, champ.title}
        exact_hit = bool(fb.champion_names and (hero_aliases & set(fb.champion_names)))
        if exact_hit:
            return True, True
        if not fb.champion_tags:
            return False, False
        champ_tags = set(champ.tags)
        # 防止带 Tank 的硬辅（如机器人/牛头）被推到软辅奶盾流
        if fb.id == "fun_enchanter_ring_of_death" and "Tank" in champ_tags:
            return False, False
        return bool(champ_tags & set(fb.champion_tags)), False

    def resolve_augment_by_ocr_text(
        self, text: str, min_score: float = 65.0
    ) -> AugmentInfo | None:
        """供 Phase 2 OCR 调用的中文容错匹配，将识别文本映射到标准海克斯。"""
        cleaned = (text or "").strip()
        if not cleaned or not self.repo.augments:
            return None
        choices = {aid: aug.name for aid, aug in self.repo.augments.items()}
        match = process.extractOne(cleaned, choices, scorer=fuzz.WRatio)
        if not match:
            return None
        _, score, aid = match
        if score >= min_score:
            return self.repo.augments.get(str(aid))
        return None

    def _smoothed_win_rate(
        self, champ: ChampionInfo, games: int, raw_wr: float
    ) -> float:
        mu = champ.win_rate if 0.3 <= champ.win_rate <= 0.7 else 0.5
        return (games * raw_wr + PRIOR_SAMPLE_M * mu) / (games + PRIOR_SAMPLE_M)

    def _analyze_enemies(self, enemy_ids: list[str]) -> dict[str, int]:
        counts = {"tanks": 0, "squishies": 0, "healers": 0, "fighters": 0}
        for eid in enemy_ids:
            ch = self.repo.champions.get(str(eid))
            if not ch:
                continue
            tags = set(ch.tags)
            if "Tank" in tags:
                counts["tanks"] += 1
            if "Fighter" in tags:
                counts["fighters"] += 1
            if tags & {"Mage", "Marksman", "Assassin"} and "Tank" not in tags:
                counts["squishies"] += 1
            if "Support" in tags:
                counts["healers"] += 1
        return counts

    def _detect_locked_archetype(
        self,
        champ: ChampionInfo,
        selected_augs: list[AugmentInfo],
    ) -> tuple[str, list[str]]:
        if not selected_augs:
            default_map = {
                "Mage": "常规法核消耗流",
                "Marksman": "常规射手持续输出流",
                "Tank": "常规前排开团承伤流",
                "Fighter": "常规战士半肉冲阵流",
                "Assassin": "常规刺客切后爆发流",
                "Support": "常规功能护阵流",
            }
            primary_tag = champ.tags[0] if champ.tags else "Mage"
            return default_map.get(primary_tag, "常规强势流"), []

        selected_names = {a.name for a in selected_augs}
        selected_tags = Counter(
            t for a in selected_augs for t in a.mechanism_tags if t not in GENERIC_TAGS
        )

        # 优先根据高辨识度协同规则锁定流派
        best_arch = ""
        best_hits = 0
        matched_rules: list[str] = []
        for rule in self.repo.synergy_rules:
            name_hits = len(selected_names & set(rule.required_augment_names))
            tag_hits = sum(selected_tags.get(t, 0) for t in rule.required_tags)
            score = name_hits * 3 + tag_hits
            if name_hits >= 1 or tag_hits >= 2:
                matched_rules.append(rule.name)
                if score > best_hits:
                    best_hits = score
                    best_arch = rule.archetype

        if best_arch:
            return best_arch, matched_rules

        # 退化为按主导机制标签命名
        if selected_tags:
            top_tag = selected_tags.most_common(1)[0][0]
            return f"{top_tag}特化流", matched_rules
        return "常规强势流", matched_rules

    def _item_advice_for_augment(
        self, champ_id: str, aug_id: str, owned_set: set[str]
    ) -> list[ItemAdvice]:
        lifts = self.repo.hero_augment_items.get(champ_id, {}).get(aug_id, [])
        out: list[ItemAdvice] = []
        for lf in lifts[:3]:
            item_info = self.repo.items.get(lf.item_id)
            delta_pct = lf.delta_win_rate * 100
            reason = (
                f"搭配该海克斯胜率 {lf.win_rate * 100:.1f}%"
                f"（较常规 {delta_pct:+.1f}%）"
            )
            out.append(
                ItemAdvice(
                    item_id=lf.item_id,
                    name=item_info.name if item_info else lf.name,
                    icon_url=item_info.icon_url if item_info else "",
                    reason=reason,
                    win_rate=lf.win_rate,
                    already_owned=lf.item_id in owned_set,
                )
            )
        return out

    def score_augment(
        self,
        champion_id: str,
        augment_id: str,
        selected_augment_ids: list[str] | None = None,
        enemy_champion_ids: list[str] | None = None,
        owned_item_ids: list[str] | None = None,
        target_fun_build_id: str | None = None,
    ) -> AugmentRecommendation | None:
        champ = self.repo.champions.get(str(champion_id))
        aug = self.repo.augments.get(str(augment_id))
        if not champ or not aug:
            return None

        selected_ids = [str(x) for x in (selected_augment_ids or []) if str(x) != aug.id]
        selected_augs = [
            self.repo.augments[sid] for sid in selected_ids if sid in self.repo.augments
        ]
        owned_set = {str(x) for x in (owned_item_ids or [])}
        enemy_profile = self._analyze_enemies(enemy_champion_ids or [])

        # 1. 基础分（贝叶斯平滑胜率 + 场次可信度）
        ha_stat = self.repo.hero_augments.get(champ.id, {}).get(aug.id)
        games = ha_stat.games if ha_stat else 0
        raw_wr = ha_stat.win_rate if ha_stat else champ.win_rate
        smoothed_wr = self._smoothed_win_rate(champ, games, raw_wr)
        mu = champ.win_rate if 0.3 <= champ.win_rate <= 0.7 else 0.5
        delta_wr = smoothed_wr - mu

        # 将胜率差映射到 [25, 92] 的直观分值区间
        base_score = max(25.0, min(92.0, 62.0 + delta_wr * 360.0))
        if games >= 1500 and delta_wr > 0.01:
            base_score += 2.0

        # 2. 协同加分（与已选海克斯的组合规则 + 机制标签重合）
        synergy_bonus = 0.0
        archetype_bonus = 0.0
        triggered_combos: list[str] = []
        reasons: list[str] = []
        badges: list[str] = []

        locked_archetype, _ = self._detect_locked_archetype(champ, selected_augs)
        selected_names = {a.name for a in selected_augs}
        selected_tags = {
            t for a in selected_augs for t in a.mechanism_tags if t not in GENERIC_TAGS
        }
        cand_tags = {t for t in aug.mechanism_tags if t not in GENERIC_TAGS}

        is_fun_hit = False
        for rule in self.repo.synergy_rules:
            cand_in_rule = (
                aug.name in rule.required_augment_names
                or bool(cand_tags & set(rule.required_tags))
            )
            if not cand_in_rule:
                continue

            if selected_augs:
                sel_name_hit = bool(selected_names & set(rule.required_augment_names))
                sel_tag_hit = bool(selected_tags & set(rule.required_tags))
                if sel_name_hit and aug.name in rule.required_augment_names:
                    synergy_bonus += rule.bonus_score
                    triggered_combos.append(rule.name)
                    reasons.append(f"与已选海克斯触发强联动「{rule.name}」")
                    if rule.is_fun:
                        is_fun_hit = True
                elif sel_name_hit or sel_tag_hit:
                    synergy_bonus += rule.bonus_score * 0.55
                    triggered_combos.append(rule.name)
                    reasons.append(f"补强当前「{rule.name}」体系")

                if rule.archetype == locked_archetype:
                    archetype_bonus += 5.0
            else:
                # 第 1 轮：如果是能直接开启高口碑流派的关键起手卡，给予启航加成
                if aug.name in rule.required_augment_names[:3]:
                    archetype_bonus += 4.5
                    reasons.append(f"优质起手卡，可直接开启「{rule.archetype}」")
                    if rule.is_fun:
                        is_fun_hit = True

        # 标签直接重合微调
        shared_tags = selected_tags & cand_tags
        if shared_tags:
            synergy_bonus += min(6.0, 2.5 * len(shared_tags))

        # 限制协同分上限，防止规则叠加失真
        synergy_bonus = min(18.0, synergy_bonus)
        archetype_bonus = min(9.0, archetype_bonus)

        # 3. 敌方阵容对策分
        counter_bonus = 0.0
        frontline = enemy_profile["tanks"] + enemy_profile["fighters"]
        if frontline >= 2 and (
            "灼烧DOT" in cand_tags
            or "攻击特效" in cand_tags
            or aug.name in {"巨人杀手", "炼狱导管", "双刀流"}
        ):
            counter_bonus += 4.0
            reasons.append("敌方前排偏多，持续输出/打坦收益高")
        if enemy_profile["squishies"] >= 3 and (
            "爆发斩杀" in cand_tags or "技能暴击" in cand_tags or "机动射程" in cand_tags
        ):
            counter_bonus += 3.5
            reasons.append("敌方脆皮居多，爆发/射程压制力拉满")
        if enemy_profile["healers"] >= 2 and ("爆发斩杀" in cand_tags or "护盾治疗" in cand_tags):
            counter_bonus += 2.5

        # 4. 趣味整活库匹配 + 玩家主动选定娱乐流派强加权
        target_fb = self._get_fun_build(target_fun_build_id)
        for fb in self.repo.fun_builds:
            champ_fit, _ = self._hero_matches_fun_build(champ, fb)
            if champ_fit and aug.name in fb.key_augment_names:
                is_fun_hit = True
                if f"🎉 整活:{fb.title}" not in badges and len(badges) < 3:
                    badges.append(f"🎉 整活:{fb.title}")

        if target_fb is not None:
            if aug.name in target_fb.key_augment_names:
                archetype_bonus = min(16.0, archetype_bonus + 14.0)
                badges.insert(0, f"🎯 {target_fb.title}核心")
                reasons.insert(0, f"所选整活流派「{target_fb.title}」核心必追卡！")
                is_fun_hit = True
            elif cand_tags & set(target_fb.key_tags):
                archetype_bonus = min(14.0, archetype_bonus + 6.5)
                reasons.append(f"契合所选「{target_fb.title}」机制方向")

        # 5. 英雄专属/稀缺质变技能海克斯高亮（如机器人的咒语裂变、地形专家等）
        breadth = self._augment_hero_breadth.get(aug.id, 999)
        if 0 < breadth <= 30 and games >= 80:
            badges.append("✨ 英雄专属质变")

        # 汇总总分
        if selected_augs or target_fb is not None:
            total_score = (
                base_score * 0.85 + synergy_bonus + archetype_bonus + counter_bonus
            )
        else:
            total_score = base_score + archetype_bonus * 0.7 + counter_bonus

        total_score = round(min(99.9, max(10.0, total_score)), 1)
        tier = _score_to_tier(total_score)

        if delta_wr >= 0.025 and games >= 200:
            reasons.insert(
                0, f"国服高胜率核心（{smoothed_wr * 100:.1f}%，样本 {games:,} 场）"
            )
        elif games >= 200:
            reasons.insert(
                0, f"国服实测胜率 {smoothed_wr * 100:.1f}%（样本 {games:,} 场）"
            )
        else:
            reasons.insert(0, "样本较少，综合英雄定位与机制标签评估")

        if triggered_combos:
            badges.insert(0, "🔥 强力联动")
        if is_fun_hit and not any(b.startswith("🎉") for b in badges):
            badges.append("🎉 快乐整活")

        item_shifts = self._item_advice_for_augment(champ.id, aug.id, owned_set)

        return AugmentRecommendation(
            augment_id=aug.id,
            name=aug.name,
            rarity=aug.rarity,
            icon_url=aug.icon_url,
            description=aug.description,
            total_score=total_score,
            base_score=round(base_score, 1),
            synergy_bonus=round(synergy_bonus, 1),
            archetype_bonus=round(archetype_bonus, 1),
            counter_bonus=round(counter_bonus, 1),
            smoothed_win_rate=round(smoothed_wr, 4),
            raw_win_rate=round(raw_wr, 4),
            games=games,
            tier=tier,
            mechanism_tags=aug.mechanism_tags,
            badges=badges,
            reasons=reasons[:3],
            triggered_combos=list(dict.fromkeys(triggered_combos)),
            item_shifts=item_shifts,
        )

    def _rarity_benchmark(
        self,
        champion_id: str,
        rarity: Rarity,
        selected_augment_ids: list[str],
        enemy_champion_ids: list[str],
        target_fun_build_id: str | None = None,
    ) -> float:
        scores: list[float] = []
        selected_set = set(selected_augment_ids)
        for aid, aug in self.repo.augments.items():
            if aug.rarity != rarity or aid in selected_set:
                continue
            rec = self.score_augment(
                champion_id,
                aid,
                selected_augment_ids,
                enemy_champion_ids,
                target_fun_build_id=target_fun_build_id,
            )
            if rec:
                scores.append(rec.total_score)
        if not scores:
            return 65.0
        scores.sort(reverse=True)
        # 取同品质前 35% 分位作为刷新参考线
        idx = max(0, min(len(scores) - 1, int(len(scores) * 0.35)))
        return round(scores[idx], 1)

    def evaluate_offer(
        self,
        champion_id: str,
        candidate_ids: list[str],
        selected_augment_ids: list[str] | None = None,
        enemy_champion_ids: list[str] | None = None,
        owned_item_ids: list[str] | None = None,
        slot_indices: list[int] | None = None,
        target_fun_build_id: str | None = None,
    ) -> OfferEvaluation:
        """评估当前弹出的 3 选 1 海克斯，给出最优选择、双标签和是否建议刷新。"""
        champ = self.repo.champions.get(str(champion_id))
        champ_name = champ.name if champ else str(champion_id)
        sel_ids = [str(x) for x in (selected_augment_ids or [])]
        enemies = [str(x) for x in (enemy_champion_ids or [])]
        owned = [str(x) for x in (owned_item_ids or [])]

        recs: list[AugmentRecommendation] = []
        for idx, cid in enumerate(candidate_ids):
            rec = self.score_augment(
                champion_id,
                str(cid),
                sel_ids,
                enemies,
                owned,
                target_fun_build_id=target_fun_build_id,
            )
            if rec:
                rec.slot_index = (
                    slot_indices[idx]
                    if slot_indices and idx < len(slot_indices)
                    else idx
                )
                recs.append(rec)

        best_id: str | None = None
        should_reroll = False
        reroll_reason = ""
        benchmark = 65.0

        if recs:
            # 找出最高分卡并标明 is_best，同时保持与游戏画面一致的「左 / 中 / 右」原序！
            best = max(recs, key=lambda r: r.total_score)
            best_id = best.augment_id
            best.is_best = True
            if "🏆 上分最优" not in best.badges:
                best.badges.insert(0, "🏆 上分最优")

            benchmark = self._rarity_benchmark(
                champion_id,
                best.rarity,
                sel_ids,
                enemies,
                target_fun_build_id=target_fun_build_id,
            )
            if best.total_score < benchmark - 2.0 and not best.triggered_combos:
                should_reroll = True
                reroll_reason = (
                    f"三张均偏弱（最高「{best.name}」{best.total_score} 分 < 基准 {benchmark}），"
                    "建议先用免费刷新搏更高上限！"
                )
            else:
                slot_labels = ["左卡", "中卡", "右卡"]
                pos_txt = (
                    slot_labels[best.slot_index]
                    if best.slot_index is not None and best.slot_index < 3
                    else "推荐卡"
                )
                reroll_reason = (
                    f"直接拿【{pos_txt}·{best.name}】({best.tier} 级 / {best.total_score} 分)，"
                    f"稳超同品质基准 ({benchmark})。"
                )

        return OfferEvaluation(
            champion_id=str(champion_id),
            champion_name=champ_name,
            round_index=len(sel_ids) + 1,
            candidates=recs,
            best_pick_id=best_id,
            should_reroll=should_reroll,
            reroll_reason=reroll_reason,
            tier_benchmark_score=benchmark,
        )

    def rank_bench_champions(
        self, current_champion_id: str, bench_ids: list[str]
    ) -> list[BenchHeroAdvice]:
        """选人阶段备选池英雄强度排行：一眼看出备选池里有没有更香的 T0 英雄。"""
        pool_ids = list(dict.fromkeys([str(current_champion_id), *(str(b) for b in bench_ids)]))
        ranked: list[BenchHeroAdvice] = []
        for cid in pool_ids:
            ch = self.repo.champions.get(cid)
            if not ch:
                continue
            wr = ch.win_rate
            if wr >= 0.545:
                tier = "S+"
            elif wr >= 0.525:
                tier = "S"
            elif wr >= 0.50:
                tier = "A"
            elif wr >= 0.475:
                tier = "B"
            else:
                tier = "C"
            ranked.append(
                BenchHeroAdvice(
                    champion_id=ch.id,
                    name=ch.name,
                    icon_url=ch.icon_url,
                    win_rate=round(wr, 4),
                    games=ch.games,
                    tier=tier,
                    is_current=(ch.id == str(current_champion_id)),
                )
            )
        ranked.sort(key=lambda x: (-x.win_rate, -x.games))
        return ranked

    def build_next_plan(
        self,
        champion_id: str,
        selected_augment_ids: list[str] | None = None,
        enemy_champion_ids: list[str] | None = None,
        owned_item_ids: list[str] | None = None,
        bench_champion_ids: list[str] | None = None,
        target_fun_build_id: str | None = None,
    ) -> NextBuildPlan:
        """进阶核心：根据当前英雄 + 已选海克斯 + 可选目标娱乐流派，推演后续怎么玩、怎么出装、以及下一轮追梦清单。"""
        champ = self.repo.champions.get(str(champion_id))
        if not champ:
            return NextBuildPlan(champion_id=str(champion_id), champion_name=str(champion_id))

        sel_ids = [str(x) for x in (selected_augment_ids or [])]
        selected_augs = [
            self.repo.augments[aid] for aid in sel_ids if aid in self.repo.augments
        ]
        enemies = [str(x) for x in (enemy_champion_ids or [])]
        owned_set = {str(x) for x in (owned_item_ids or [])}
        target_fb = self._get_fun_build(target_fun_build_id)

        locked_archetype, matched_rules = self._detect_locked_archetype(
            champ, selected_augs
        )
        if target_fb is not None:
            locked_archetype = f"🎉 {target_fb.title}"

        # 1. 匹配趣味整活流派（英雄精准专属流派大幅优先于通用职业流派）
        selected_names = {a.name for a in selected_augs}
        aug_by_name = {a.name: a for a in self.repo.augments.values()}
        fun_matches: list[FunBuildMatch] = []
        for fb in self.repo.fun_builds:
            fit_ok, is_exact_hero = self._hero_matches_fun_build(champ, fb)
            matched = [n for n in fb.key_augment_names if n in selected_names]
            is_selected_goal = bool(target_fb and fb.id == target_fb.id)
            if not fit_ok and not matched and not is_selected_goal:
                continue
            missing = [n for n in fb.key_augment_names if n not in selected_names][:4]
            key_aug_refs: list[AugmentBadgeRef] = []
            for aname in fb.key_augment_names:
                ainfo = aug_by_name.get(aname)
                key_aug_refs.append(
                    AugmentBadgeRef(
                        augment_id=ainfo.id if ainfo else "",
                        name=aname,
                        rarity=ainfo.rarity if ainfo else Rarity.GOLD,
                        icon_url=ainfo.icon_url if ainfo else "",
                        owned=aname in selected_names,
                    )
                )
            mscore = (
                (120.0 if is_selected_goal else 0.0)
                + (60.0 if is_exact_hero else 18.0 if fit_ok else 0.0)
                + len(matched) * 35.0
                + fb.fun_rating * 2.0
            )
            rec_items = []
            for iid in fb.recommended_items:
                it = self.repo.items.get(iid)
                rec_items.append(
                    ItemAdvice(
                        item_id=iid,
                        name=it.name if it else iid,
                        icon_url=it.icon_url if it else "",
                        reason=f"「{fb.title}」核心装",
                        already_owned=iid in owned_set,
                    )
                )
            fun_matches.append(
                FunBuildMatch(
                    id=fb.id,
                    title=fb.title,
                    subtitle=fb.subtitle,
                    archetype=fb.archetype,
                    match_score=round(mscore, 1),
                    matched_augments=matched,
                    missing_augments=missing,
                    key_augments=key_aug_refs,
                    recommended_items=rec_items,
                    playstyle_tip=fb.playstyle_tip,
                    fun_rating=fb.fun_rating,
                )
            )
        fun_matches.sort(key=lambda x: x.match_score, reverse=True)
        fun_matches = fun_matches[:4]

        # 2. 合成动态后续出装（若用户指定了整活目标，优先该套路核心装；否则实证联动装 -> 核心三件套）
        next_items_map: dict[str, ItemAdvice] = {}
        if target_fb is not None and fun_matches and fun_matches[0].id == target_fb.id:
            for adv in fun_matches[0].recommended_items:
                next_items_map[adv.item_id] = adv

        for aug in selected_augs:
            for adv in self._item_advice_for_augment(champ.id, aug.id, owned_set):
                if adv.item_id not in next_items_map:
                    adv.reason = f"因已选「{aug.name}」：{adv.reason}"
                    next_items_map[adv.item_id] = adv

        if target_fb is None and fun_matches and fun_matches[0].matched_augments:
            for adv in fun_matches[0].recommended_items:
                if adv.item_id not in next_items_map:
                    next_items_map[adv.item_id] = adv

        raw_core_builds = self.repo.core_builds.get(champ.id, [])
        formatted_core_builds: list[dict[str, Any]] = []
        for idx, cb in enumerate(raw_core_builds[:3]):
            cb_items = []
            for iid in cb.items:
                it = self.repo.items.get(iid)
                cb_items.append(
                    {
                        "item_id": iid,
                        "name": it.name if it else iid,
                        "icon_url": it.icon_url if it else "",
                        "already_owned": iid in owned_set,
                    }
                )
                if idx == 0 and iid not in next_items_map:
                    next_items_map[iid] = ItemAdvice(
                        item_id=iid,
                        name=it.name if it else iid,
                        icon_url=it.icon_url if it else "",
                        reason=f"常规高胜率核心三件套（胜率 {cb.win_rate * 100:.1f}%）",
                        win_rate=cb.win_rate,
                        already_owned=iid in owned_set,
                    )
            formatted_core_builds.append(
                {
                    "items": cb_items,
                    "games": cb.games,
                    "win_rate": round(cb.win_rate, 4),
                    "pick_rate": round(cb.pick_rate, 4),
                }
            )

        # 未购买装备排前，已购买排后
        next_items = sorted(
            next_items_map.values(), key=lambda x: (x.already_owned, -(x.win_rate or 0.5))
        )[:6]

        # 3. 敌方阵容对策建议
        enemy_profile = self._analyze_enemies(enemies)
        counter_tips: list[str] = []
        if enemy_profile["tanks"] + enemy_profile["fighters"] >= 2:
            counter_tips.append(
                "敌方前排较多（≥2名坦战）：中期优先补百分比穿透（法穿棒/多米尼克）或灼烧/破败。"
            )
        if enemy_profile["healers"] >= 2:
            counter_tips.append(
                "敌方回复/保护英雄偏多：团战前尽早补 800 块重伤小件（湮灭宝珠/死刑宣告/反甲）。"
            )
        if enemy_profile["squishies"] >= 3:
            counter_tips.append(
                "敌方脆皮占比高：优先穿甲/固定法穿与爆发型海克斯，抓机会先手秒 C。"
            )
        if not counter_tips:
            counter_tips.append("按当前锁定流派正常发育即可，注意观察敌方是否出魔抗/护甲再补穿透。")

        # 4. 生成“这把怎么玩”动态思路摘要
        playstyle_summary: list[str] = []
        if target_fb is not None:
            playstyle_summary.append(
                f"已主动锁定整活方向【{target_fb.title}】：打分与下轮愿望单已全面向该套路倾斜。"
            )
            playstyle_summary.append(target_fb.playstyle_tip)
        elif not selected_augs:
            playstyle_summary.append(
                "当前按国服英雄胜率推荐（可点下方「快乐整活」按钮一键切到娱乐玩法）。"
            )
        else:
            picked_str = " + ".join(a.name for a in selected_augs)
            playstyle_summary.append(
                f"当前已选【{picked_str}】，体系已倾向「{locked_archetype}」。"
            )
            if matched_rules:
                playstyle_summary.append(
                    f"已激活协同方向：{' / '.join(dict.fromkeys(matched_rules))}，后续优先找同体系联动海克斯。"
                )
            if fun_matches and fun_matches[0].matched_augments:
                playstyle_summary.append(fun_matches[0].playstyle_tip)
            else:
                playstyle_summary.append(
                    "结合实证出装推荐，优先补齐核心两件套后再按敌方阵容补穿透或保命装。"
                )

        # 5. 生成下一轮愿望单（按白银/黄金/棱彩分层的条件最优 Top 5）与全局单卡 Top 5
        selected_set = set(sel_ids)
        wishlist_by_rarity: dict[str, list[AugmentRecommendation]] = {
            "prismatic": [],
            "gold": [],
            "silver": [],
        }
        top_by_rarity: dict[str, list[AugmentRecommendation]] = {
            "prismatic": [],
            "gold": [],
            "silver": [],
        }

        for aid, aug in self.repo.augments.items():
            base_rec = self.score_augment(champ.id, aid, [], enemies, list(owned_set))
            if base_rec:
                top_by_rarity[aug.rarity.value].append(base_rec)

            if aid in selected_set:
                continue
            dyn_rec = self.score_augment(
                champ.id,
                aid,
                sel_ids,
                enemies,
                list(owned_set),
                target_fun_build_id=target_fun_build_id,
            )
            if dyn_rec:
                wishlist_by_rarity[aug.rarity.value].append(dyn_rec)

        for rar_key in ("prismatic", "gold", "silver"):
            wishlist_by_rarity[rar_key].sort(key=lambda r: r.total_score, reverse=True)
            wishlist_by_rarity[rar_key] = wishlist_by_rarity[rar_key][:5]
            top_by_rarity[rar_key].sort(key=lambda r: r.total_score, reverse=True)
            top_by_rarity[rar_key] = top_by_rarity[rar_key][:5]

        bench_ranking = (
            self.rank_bench_champions(champ.id, bench_champion_ids)
            if bench_champion_ids
            else []
        )

        return NextBuildPlan(
            champion_id=champ.id,
            champion_name=champ.name,
            champion_icon_url=champ.icon_url,
            selected_augments=selected_augs,
            locked_archetype=locked_archetype,
            target_fun_build_id=target_fun_build_id,
            playstyle_summary=playstyle_summary,
            next_items=next_items,
            core_builds=formatted_core_builds,
            counter_tips=counter_tips,
            fun_builds=fun_matches,
            bench_ranking=bench_ranking,
            wishlist_by_rarity=wishlist_by_rarity,
            top_augments_by_rarity=top_by_rarity,
        )
