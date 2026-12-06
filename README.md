# LOL 实时小助手（海克斯大乱斗 + 经典模式预留）

面向国服、单屏友好、**程序与数据分离（支持免打包热更新）** 的《英雄联盟》实时辅助工具。

- **模块一：经典模式（匹配 / 排位）** — 已预留插件路由与空壳模块（`src/lol_helper/modes/classic/`），当前暂不启用。
- **模块二：海克斯大乱斗（ARAM: Mayhem / `KIWI`）** — 当前核心：
  - 选人与开局实时感知（国服 `lockfile` 优先 LCU + `127.0.0.1:2999` Live Client Data API）
  - 三层数据源热更新（Data Dragon + CommunityDragon 简体中文 + `czgreat/aramhex-data` 国服千万级对局统计）
  - 贝叶斯平滑 + 标签协同图谱 + 敌方阵容对策 + 刷新（Reroll）判断
  - **选后动态推演**：选完海克斯后锁定/切换流派、动态更新后续出装（结合真实 `英雄×海克斯→装备` 统计与已买装备）、提前生成**下一轮白银/黄金/棱彩 Top 3 愿望单**
  - **双轨推荐**：同时标记 **🏆 上分最优** 与 **🎉 快乐整活** 流派

---

## 快速开始

### 1. Mac 端开发与调试（本机无需安装游戏）

```bash
cd /Users/lavie/Documents/antigravity/lol-hextech-helper
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"

# 1. 拉取最新官方中文元数据 + 国服海克斯大乱斗统计数据（写入 data_cache/）
lol-helper-sync

# 2. 启动本地服务与实时交互模拟器（浏览器打开 http://127.0.0.1:8765）
lol-helper
```

### 2. Windows 游戏机零污染运行（推荐 `uv`）

Windows 端**不需要安装 Anaconda / PyCharm / 官网 Python**：
1. 安装单文件工具 [uv](https://docs.astral.sh/uv/)；
2. 同步代码到 Windows 后执行：
   ```powershell
   # 首次同步数据并启动助手（自动拉取隔离版 Python 环境）
   uv run lol-helper
   ```
3. 如需在游戏内使用视觉 OCR / 单屏悬浮窗（Phase 2~3），按需安装额外依赖并启动悬浮窗：
   ```powershell
   uv sync --extra vision --extra overlay

   # 终端 1：启动本地数据与推荐引擎后端
   uv run lol-helper

   # 终端 2：启动单屏透明置顶悬浮窗（游戏需设为“无边框模式”）
   uv run lol-helper-overlay
   ```

> **国服安全说明**：本工具严格遵循 **零内存读取、零进程注入、零模拟点击** 原则，仅调用官方本地只读接口（LCU / `2999`）与外部无边框展示。

---

## 目录结构

```text
src/lol_helper/
├── config.py                  # 路径、端口、数据源与热更新配置
├── main.py                    # 入口 CLI（启动热检查 + 路由 + FastAPI 服务）
├── core/
│   ├── models.py              # 核心 Pydantic 模型
│   ├── lcu_client.py          # 国服 lockfile 优先 LCU 读取器
│   ├── live_client.py         # 127.0.0.1:2999 实时对局读取器
│   └── router.py              # 双模式路由器 (CLASSIC / KIWI)
├── data/
│   ├── providers.py           # Data Dragon / CommunityDragon / aramhex-data 适配器
│   ├── tagger.py              # 海克斯机制标签规则提取器 + 可选 LLM 增量打标接口
│   ├── updater.py             # 免打包热更新与 manifest.json SHA-256 校验
│   └── seeds/
│       ├── synergy_rules.json # 强协同组合与流派定义种子
│       └── fun_builds.json    # 热门快乐整活套路种子库
├── modes/
│   ├── base.py                # 模式插件抽象基类
│   ├── classic/plugin.py      # 【模块一】经典模式占位空壳
│   └── hextech_aram/
│       ├── engine.py          # 贝叶斯平滑 + 条件协同 + 选后推演 + 愿望单引擎
│       ├── plugin.py          # 海克斯大乱斗状态管理
│       └── vision/stub.py     # Phase 2 截屏/OCR 预留接口
└── web/
    ├── app.py                 # FastAPI + WebSocket 服务（悬浮窗与副屏共用）
    └── static/index.html      # 实时视图 & 交互模拟器 UI
```
