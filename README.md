<div align="center">
<img src="assets/icon.svg" width="96" alt="RoxySparkBot icon">

# RoxySparkBot

**轻量级 Telegram 群互动与活动工具 Bot**

[![License: GPL-3.0](https://img.shields.io/badge/License-GPL--3.0-blue.svg)](LICENSE) ![Python](https://img.shields.io/badge/Python-3776AB) [![Release](https://img.shields.io/github/v/release/kurumiZafkiel12/RoxySparkBot)](https://github.com/kurumiZafkiel12/RoxySparkBot/releases)
</div>

RoxySparkBot 是一个面向小内存 VPS 的 Telegram 群互动工具：发言统计与中文词云、群抽奖、`/q` 一键消息贴纸、每日运势、动漫/漫画/游戏速报，都塞进一个常驻内存可控的进程里。它只做互动与活动，不做群管——不需要删人封人权限，可以和安全群管机器人（如 [RezeGuardBot](https://github.com/kurumiZafkiel12/RezeGuardBot)）在同一个群里各管一摊。（项目名 Roxy 取自《无职转生》的洛琪希。）

技术栈：Python 3.11+ / `aiogram 3.x` / `aiosqlite`（WAL）/ `APScheduler`，图片全部纯 `Pillow` 渲染，无 Chromium 依赖。按 1.9G 小内存 VPS 设计，Docker 部署内置 256MB 内存上限。

## 功能

### 发言统计、词云与趋势图

- 活跃榜按 Telegram 消息发送时间统计群友发言，短回复、图片、贴纸、文件、音频、圆形视频、投票都计入；命令、Bot 消息和群服务消息不计。跨日延迟送达的消息也归入正确日期。
- 词云对正文与媒体说明分词，过滤纯数字与停用词。**仅持久化发言计数与分词聚合词频，不保存聊天原文。**
- `/wc`（别名 `/rank`、`/wordcloud`）：一条图文卡片同时展示圆形词云图、「📈 今日新热」Top 5（对比前 7 天日均增幅，无新热词自动隐藏）与活跃榜 Top 10。内联按钮支持切换「今日 / 近24小时 / 本周 / 本月 / 90天累计」与「📈 趋势图」。
  - **时间衰减口径**：今日与近 24 小时不衰减；周榜半衰期 3 天、月榜半衰期 7 天、90天累计半衰期 30 天（仅影响展示权重，不修改数据库原始计数）。
  - **图面减负与稳定排版**：`max_words=90`、`min_font_size=18`、`relative_scaling=0.6`，布局种子按 `群ID + 日期` 派生（同群当天稳定、跨天不同）；今日优先 `freq ≥ 2`，词量不足时自动放宽到 `≥ 1` 或降级纯活跃榜。
- **趋势图**：纯 Pillow 绘制近 7 天发言柱状图 + 24 小时活跃时段分布；升级前旧记录无分小时数据时如实提示未知，不作估算。
- `/wc_schedule`：群管理员配置每日/每周/间隔定时播报（每日/间隔为今日未衰减词云，每周为 3 天半衰期衰减词云并附徽章公示），重启自动恢复。
- `/wc_stopword`：群管理员动态管理本群自定义停用词（`list` / `add` / `del`）。

### 个人数据卡、签到积分与成就徽章

- `/me`：群内直接查看、私聊选群查看**本人**今日/本周/累计发言、本群排名、连续活跃天数、积分与成就徽章。（为保护隐私并控制小内存 VPS SQLite 体积，不按个人维度存储词频。）
- `/checkin`（`/sign`）：每日签到领积分（基础 +10，连续签到每日 +2，上限加成 +20）；普通发言自动 +1 分（每日上限 20 防刷）。
- `/points`（`/pts`）：查看本群积分榜；管理员可用 `/points on|off` 开关整套积分系统。
- `/badges`：动态成就徽章（初来乍到/渐入佳境/话痨达人/群聊传奇/坚持一周/满月常驻/欧皇降临/锦鲤附体/打卡达人），`/me` 与周报卡片公示；管理员可 `/badges on|off` 开关。

### 群抽奖（可验证公平 + 口令参与）

三种抽奖类型，管理员在私聊向导里配置，不刷屏群聊：

- **常规抽奖 `/lottery`**：配置奖品、中奖人数，支持定时、满员或手动开奖，支持**口令参与**（群内发送指定口令即可自动报名，重复发送静默不刷屏）。
- **指定名单抽奖 `/lottery_roster`**：直接粘贴多个 TG 用户 ID（换行/空格/逗号分隔，或 `ID 备注名`），设置开奖时刻到点自动开奖，私聊与群内均可发起。
- **活跃榜抽奖**：按群内「今日 / 本周 / 本月」活跃榜前 N 名自动拉取名单发起抽奖。
- **参与门槛（可自由叠加）**：本群成员 / 关注指定频道 / 近 N 天在本群发言 ≥ M 条 / 积分门槛与报名消耗（原子扣减）/ 参与口令。
- **可验证公平**：创建新抽奖时生成 32 字节随机种子并公示 `SHA-256(种子)`；开奖时公开完整种子与算法（`票号 = SHA-256(种子:用户ID)`，按票号升序取前 N 名），任何人均可用标准 SHA-256 复算。存量旧抽奖保持兼容，状态与中奖名单同事务提交，长名单分页公布，重启自动恢复。

### `/q` 一键消息贴纸与可选语录库

- 回复一条消息发送 `/q`，生成深色 Telegram 气泡贴纸（透明背景、512px 规格 WebP，2x 超采样渲染）。
- `/q 2` ~ `/q 5` 连续合并多条消息：同人连续发言自动合并气泡，不同人分开显示头像；`/q r` 渲染引用回复预览条；支持嵌入消息附图。
- **可选语录库（默认关闭）**：群管理员执行 `/qarchive on` 显式开启后，`/q` 才会保存语录文本（不含图片文件）并在贴纸下附 👍/👎 评分按钮；支持 `/qtop` 高分榜、`/qrand` 随机语录、`/qforget [ID]` 原作者随时删除本人存档文本。

### 每日运势与 ACG 速报

- `/fortune`：每日运势签，按用户与日期确定性生成，每人每日固定、次日自动刷新，含运势等级、星级、幸运指数、今日宜忌、幸运色与幸运数字。
- `/acg`：动漫（Bangumi 中文每日放送）、漫画（Bangumi 中文漫画榜，Jikan 备用源）、游戏（Epic 本周免费 + Steam 中文特惠）三大分类速报；群组与私聊可独立勾选分类与定时推送档位，重启自动恢复，单源异常不影响其他分类。

### 自检与版本

- `/check`：实时核对 Bot 在本群的消息可见性与隐私模式状态，漏统计时给出明确提示。
- `/version`：查看当前版本；配置创建者后，创建者还能看到更新日志入口与 GitHub 最新版本检测。

## 命令一览

| 命令 | 说明 |
| --- | --- |
| `/wc`（`/rank`、`/wordcloud`） | 词云 + 今日新热 + 活跃榜（今日/近24h/本周/本月/90天累计）+ 趋势图 |
| `/wc_schedule` | 管理员配置词云定时播报 |
| `/wc_stopword` | 管理员管理本群词云停用词 |
| `/me` | 我的发言、排名、连续活跃、积分与徽章（群内/私聊选群） |
| `/checkin`（`/sign`） | 每日签到领积分（连续签到加成） |
| `/points`（`/pts`） | 积分排行榜；管理员 `/points on\|off` 开关 |
| `/badges` | 查看成就徽章说明；管理员 `/badges on\|off` 开关 |
| `/lottery` | 发起常规/口令群抽奖（均带 SHA-256 可验证种子） |
| `/lottery_roster` | 指定 TG ID 名单定时抽奖 |
| `/q`、`/q 2`~`/q 5`、`/q r` | 消息转贴纸（单条/合并/带引用） |
| `/qarchive on\|off` | 管理员开关语录存档（默认关） |
| `/qtop` / `/qrand` | 语录高分榜 / 随机语录 |
| `/qforget [ID]` | 原作者删除本人存档语录文本 |
| `/fortune` | 每日运势 |
| `/acg` | 动漫/漫画/游戏速报与定时推送 |
| `/id`（`/info`） | 查询自己或指定用户的 TG 信息 |
| `/check` | 群可见性与隐私模式自检 |
| `/version` | 当前版本（创建者可见更新日志与新版检测） |

## 重要前置配置（BotFather）

本 Bot 不需要群管理员删人/封人权限，但为了统计全群普通发言，必须在 `@BotFather` 中**关闭 Privacy Mode**：

1. 打开 `@BotFather`，发送 `/mybots` 选择本 Bot；
2. 点击 **Bot Settings -> Group Privacy -> Turn off**；
3. 如果 Bot 已经在群里，把它移出再重新拉回群组即可生效。

不确定是否生效时，在群里发 `/check` 核对。

## 快速部署

### 方式一：一键交互式配置与部署（推荐）

拉取仓库后运行交互式向导，按提示填入 `BOT_TOKEN`、时区，并选择 Docker Compose 或 systemd 后台服务，自动完成配置与启动：

```bash
git clone https://github.com/kurumiZafkiel12/RoxySparkBot.git
cd RoxySparkBot
bash scripts/install.sh
```

在 Windows / macOS 本地仅需交互式生成 `.env` 时，可直接运行 `python scripts/setup_env.py`。

### 方式二：手动 Docker Compose

内置 `mem_limit: 256m` 与中文字体：

```bash
cp .env.example .env
# 编辑 .env 填入 BOT_TOKEN（严禁提交 .env 到 Git 仓库）
docker compose up -d --build
docker compose logs -f
```

### 方式三：Linux VPS + systemd

```bash
python3.11 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
# 编辑 .env 填入 BOT_TOKEN
```

创建 `/etc/systemd/system/roxy-spark-bot.service`：

```ini
[Unit]
Description=RoxySparkBot Telegram Bot
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=/opt/RoxySparkBot
EnvironmentFile=/opt/RoxySparkBot/.env
Environment=MALLOC_ARENA_MAX=2
ExecStart=/opt/RoxySparkBot/.venv/bin/python -m bot.main
Restart=on-failure
RestartSec=5
MemoryMax=256M

[Install]
WantedBy=multi-user.target
```

启停与查看日志（多服务共存时一律使用精准 `systemctl` 命令，禁止泛匹配杀进程）：

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now roxy-spark-bot
sudo systemctl status roxy-spark-bot
sudo systemctl restart roxy-spark-bot
journalctl -u roxy-spark-bot -f
```

## 配置

主要配置在 `.env` 中（参考 `.env.example`）：

- `BOT_TOKEN`：BotFather 颁发的 Bot 令牌，必填。
- 时区：抽奖开奖、词云归档与定时播报按配置时区计算，交互式向导会引导填写。
- `BOT_OWNER_IDS`：Bot 创建者 ID 列表（可选）；配置后创建者可见 `/version` 的更新日志入口与新版检测。
- `DB_PATH`：SQLite 数据库路径（可选），升级脚本按此路径备份。

## 一键安全升级

升级脚本用 `flock` 防止重复执行，通过容器内 SQLite 备份接口按 `DB_PATH` 创建包含 WAL 数据的快照，并记录 `.env` 与快照的 SHA256；备份成功后才检出目标版本并重建，随后核对容器运行状态。

```bash
# 升级到 GitHub main 最新版本
cd /root/RoxySparkBot
bash scripts/upgrade.sh

# 或升级/回滚到指定提交 SHA
bash scripts/upgrade.sh <7~40位提交SHA>
```

## 离线测试与视觉自测

无需配置 `BOT_TOKEN` 即可本地运行：

```bash
# 全部单元测试
pytest -v

# 生成离线视觉样张 sample_wordcloud.png 与 sample_quote.webp
python scripts/render_samples.py

# 离线内存基准压测（jieba + 并发渲染 RSS 占用）
python scripts/bench_memory.py
```

## 更新日志

每个版本的详细变更见 [CHANGELOG.md](CHANGELOG.md) 与 [Releases](https://github.com/kurumiZafkiel12/RoxySparkBot/releases)。

## 许可证

GPL-3.0，见 [LICENSE](LICENSE)。
