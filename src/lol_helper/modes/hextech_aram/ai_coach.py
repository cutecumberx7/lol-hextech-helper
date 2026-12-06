from __future__ import annotations

import os
from typing import Any

import httpx

from lol_helper.core.models import NextBuildPlan


class OptionalAiCoach:
    """可选异步 AI 实战教练（兼容 DeepSeek / Gemini / 通义千问 / Ollama 等 OpenAI 格式接口）。

    未配置 LOL_AI_API_KEY 时自动优雅降级为本地规则点评，零费用、可完全离线运行。
    """

    def __init__(self) -> None:
        self.api_key = os.getenv("LOL_AI_API_KEY", "").strip()
        self.base_url = os.getenv(
            "LOL_AI_BASE_URL", "https://api.deepseek.com/v1"
        ).rstrip("/")
        self.model = os.getenv("LOL_AI_MODEL", "deepseek-chat")

    @property
    def configured(self) -> bool:
        return bool(self.api_key)

    def _fallback_advice(self, plan: NextBuildPlan, enemy_names: list[str]) -> dict[str, Any]:
        picked = " + ".join(a.name for a in plan.selected_augments) or "尚未选择海克斯"
        top_pris = "、".join(
            r.name for r in (plan.wishlist_by_rarity.get("prismatic") or [])[:2]
        )
        top_gold = "、".join(
            r.name for r in (plan.wishlist_by_rarity.get("gold") or [])[:2]
        )
        next_eq = " → ".join(it.name for it in plan.next_items[:3]) or "按常规核心三件套发育"
        enemy_note = f"（对面含：{'、'.join(enemy_names)}）" if enemy_names else ""
        lines = [
            f"核心定位：{plan.champion_name} 当前走「{plan.locked_archetype}」（已选：{picked}）{enemy_note}。",
            f"出装节奏：优先补齐 {next_eq}，{plan.counter_tips[0] if plan.counter_tips else '视对面抗性补穿透'}。",
            f"下轮追梦：棱彩重点盯「{top_pris or '高胜率核心'}」，黄金重点盯「{top_gold or '机制互补卡'}」。",
        ]
        return {
            "source": "local_rules",
            "configured": False,
            "advice": "\n".join(lines),
            "hint": "配置环境变量 LOL_AI_API_KEY 后可切换为大模型定制化实战点评",
        }

    async def generate_advice(
        self, plan: NextBuildPlan, enemy_names: list[str] | None = None
    ) -> dict[str, Any]:
        enemies = enemy_names or []
        if not self.configured:
            return self._fallback_advice(plan, enemies)

        picked = [a.name for a in plan.selected_augments]
        next_eq = [it.name for it in plan.next_items[:4]]
        wish_p = [r.name for r in (plan.wishlist_by_rarity.get("prismatic") or [])[:3]]
        wish_g = [r.name for r in (plan.wishlist_by_rarity.get("gold") or [])[:3]]

        prompt = (
            "你是资深《英雄联盟》国服海克斯大乱斗玩家兼教练。请基于以下对局状态，"
            "用极简、接地气的中文输出3条实战建议（每条不超过35字）："
            "1) 这把的核心爽点/赢法；2) 团战站位与出装细节；3) 下一轮最该博什么海克斯。\n"
            f"己方英雄：{plan.champion_name}\n"
            f"锁定流派：{plan.locked_archetype}\n"
            f"已选海克斯：{picked or '暂无'}\n"
            f"敌方英雄：{enemies or '未知'}\n"
            f"推荐后续出装：{next_eq}\n"
            f"下轮棱彩愿望单：{wish_p}；黄金愿望单：{wish_g}"
        )

        try:
            async with httpx.AsyncClient(timeout=12.0) as client:
                resp = await client.post(
                    f"{self.base_url}/chat/completions",
                    headers={"Authorization": f"Bearer {self.api_key}"},
                    json={
                        "model": self.model,
                        "messages": [{"role": "user", "content": prompt}],
                        "temperature": 0.6,
                        "max_tokens": 220,
                    },
                )
                resp.raise_for_status()
                content = resp.json()["choices"][0]["message"]["content"].strip()
                return {
                    "source": f"llm:{self.model}",
                    "configured": True,
                    "advice": content,
                }
        except Exception as exc:
            fb = self._fallback_advice(plan, enemies)
            fb["hint"] = f"远端 AI 接口调用失败，已自动回退本地规则点评 ({exc})"
            return fb
