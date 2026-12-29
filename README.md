<div align="center">
  <img src="frontend/public/logo.png" alt="HearthPilot-Client Logo" width="112" height="112" />
  <h1>HearthPilot-Client</h1>
  <p><strong>基于上游 <a href="https://github.com/AmazingAmbudance/HearthPilot">HearthPilot</a> 构建的第三方非官方 AI 模型训练、评测与对局复盘客户端 —— 面向 PyTorch 强化学习训练、全通道轨迹采样、错题复盘与 Electron 架构交流</strong></p>
  <p><strong>简体中文</strong> · <a href="README_EN.md">English</a></p>
  <p>
    <a href="https://github.com/xingbofeng/HearthPilot-Client/releases/latest"><img src="https://img.shields.io/github/v/release/xingbofeng/HearthPilot-Client?display_name=tag&label=Latest%20Release&color=16a34a" alt="Latest Release" /></a>
    <a href="LICENSE"><img src="https://img.shields.io/badge/License-AGPL--3.0%20%2F%20MIT%20SDK-blue.svg" alt="License: AGPL-3.0 / MIT SDK" /></a>
    <img src="https://img.shields.io/badge/Focus-Python%20%7C%20PyTorch%20%7C%20Game%20AI%20Research-16a34a" alt="Python | PyTorch | Game AI Research" />
    <img src="https://img.shields.io/badge/Platform-macOS%20arm64%20%26%20Windows%20x64-0f172a" alt="Platform: macOS arm64 & Windows x64" />
    <img src="https://img.shields.io/badge/Desktop-Electron%2034%20%2B%20Portless%20IPC-2563eb" alt="Electron 34 + Portless RPC" />
    <img src="https://img.shields.io/badge/Engine-HearthPilot%20%2B%20FasterStone%20%2B%20Open%20SDK-ea580c" alt="HearthPilot + FasterStone + Open SDK" />
  </p>
  <p>
    <a href="https://github.com/xingbofeng/HearthPilot-Client/releases/latest"><strong>⬇️ 下载正式版（Stable · Latest）</strong></a>
    &nbsp;·&nbsp;
    <a href="https://github.com/xingbofeng/HearthPilot-Client/releases"><strong>🧪 体验预览版（Pre-release / Beta）</strong></a>
  </p>
</div>

---

> [!CAUTION]
> **重要声明 · 项目定位、代码溯源与免责声明 / Legal & Research Notice（请务必阅读）**
>
> 1. **纯技术学习与模型评测定位**：本项目定位为上游开源神经搜索引擎 [`HearthPilot`](https://github.com/AmazingAmbudance/HearthPilot) 的**第三方开源模型训练与评测客户端（Evaluation & Training Client）**，由作者纯粹出于学习 **人工智能（AI）、机器学习（PyTorch 深度学习 / 强化学习与神经搜索）、Python 工程化，以及 Electron 跨平台桌面应用开发技术** 的个人兴趣而构建，仅用于技术学习与开源研究交流。
> 2. **实盘评测探针、全通道复盘采样与操作层代码溯源（重点标注）**：
>    - **实盘评测执行器的复盘与验证属性**：客户端保留的评测执行器与只读状态机探针，纯粹服务于**AI 模型实盘评测、全过程盘面轨迹旁路录制（`.jsonl.zst`）与赛后错题深度复盘**，用于定位估值网络失误、量化模型泛化能力并把薄弱对局闭环送回离线模拟器定向加练；
>    - **外部盒子适配器的参考基线与训练数据属性**：Windows 端可选接入的网易炉石盒子（DOM / OCR）适配器，仅用于**采集参考教师轨迹作为模仿学习/行为克隆样本，并在「样本与错题库」中与自训模型开展逐回合盘面对照复盘**；
>    - **操作层代码来源**：作者本人的学习与代码实践聚焦在离线模拟器封装（`hpc-sim-pilot`）、本地模型训练与同种子配对评测工作台、便携计算图导出（`.pt2`）、MIT 开放策略评测协议（`hpc-protocol`）以及 Electron 无端口桌面框架。**仓库中的操作层与交互适配代码（`packages/hpc-operator/` 及相关外部适配器模块）完全基于前人开源项目 [`hslegend-arriver`](https://gitee.com/donaldyip/hslegend-arriver)、`HSArriver-Moyu` 与 `AutoHS` 搬运整合，作者本人未自行生产或原创任何游戏操作层代码**，仅保留用于模型评测验证、只读日志状态机解析与离线回放测试（`scripts/replay_pilot.py`）。
> 3. **永久免费 · 绝不接受任何金钱、付费或赞赏（重点标注）**：本项目永久完全免费开源，**作者不接受任何形式的金钱、付费定制、赞赏/打赏、赞助、付费交流群或商业合作**。任何以本项目名义收费、售卖或提供代练服务的渠道均与作者无关，属假冒行为，请谨防受骗。
> 4. **严禁违规与商业用途**：本项目不修改、不注入、不破解任何客户端内存或网络协议。**严禁将本项目用于任何商业用途、收费服务、工作室批量运行，或任何违反《炉石传说》及暴雪战网 / 网易用户协议（EULA）与第三方软件许可条款的行为。** 本项目不鼓励、不支持、也不维护任何面向线上排位对局的违规使用方式。
> 5. **首次启动必签承诺协议与纯本地零遥测**：客户端首次启动会展示强制性的**《科研学习与非商业用途用户承诺协议》**（`ComplianceAgreementGate`），用户须逐项勾选全部 3 项合规承诺后方可进入工作台（拒绝即退出）。本软件所有训练、复盘与样本录制均 100% 本地离线存储，无任何数据上报或遥测；批量导出 `.zip` 样本包、AI 复盘 Prompt 及诊断日志均经过强制隐私脱敏（自动剥离战网号、昵称、本机路径与敏感环境变量）。
> 6. **风险自担与权利人联系**：使用者如违背本声明将代码用于非学习研究场景，须自行承担全部法律与账号风险，作者及贡献者不承担任何直接或间接责任。如相关权利人认为本仓库任何内容存在不妥，请通过 GitHub Issues 联系，本人将在确认后第一时间配合修改或下架相关模块。如您不认同本声明，请立即停止下载、克隆、编译或阅读本项目，并删除本地副本。

---

## 项目简介

**HearthPilot-Client**（简称 `HPC`）是围绕上游开源项目 **[`HearthPilot`](https://github.com/AmazingAmbudance/HearthPilot)** 构建的**第三方非官方 AI 模型训练、评测与对局复盘客户端（Training, Evaluation & Replay Client）**（独立个人学习项目，与 `HearthPilot` 官方仓库无隶属关系），支持 **macOS Apple Silicon（`arm64`）** 与 **Windows 10 / 11（`x64`）**，为 `HearthPilot` 提供从**「全通道轨迹采样与对局复盘 → 错题基准沉淀 → 离线自博弈定向训练 → 同种子镜像配对评测」**的一体化图形研究工作台。

核心评测与学习研究方向：

- **离线博弈仿真与本地模型训练中心（PyTorch / ExIt / Gumbel · 官方冠军集成引擎）**：基于开源高速离线模拟器 `FasterStone` 与最新上游 [`HearthPilot`](https://github.com/AmazingAmbudance/HearthPilot)，默认以官方 **8 模型异构文本 Transformer + AutoStoneNet 冠军集成** 为基准推理模型（支持界面一键按需下载、全量 SHA-256 校验并在客户端升级后自动保留，不膨胀安装包体积）；同时提供可视化的在线自博弈与离线轨迹训练流程，支持识别本机计算后端（Apple Silicon `Metal MPS` / Windows NVIDIA `cu132` / `cu128` / `cu124` / `CPU`）、按时间预算规划轮次、30 张卡组码校验与卡面预览、断点暂停与恢复、以及 `.zip` 训练状态归档。
- **全通道零内存驻留「样本与错题库」、真实俯视炉石牌桌打击感回放与 AI 辅助复盘闭环**：对 `HearthPilot`（实测与只读悬浮窗）、炉石盒子（DOM 直读与视觉 OCR）、自定义 SDK / 内置规则策略、纯记牌手打对局及离线 `Power.log` 历史回放进行统一流式旁路录制（单步直写磁盘 + `.jsonl.zst` 压缩封包 + SQLite WAL 索引 + 局数/容量双阈值自动滚动淘汰，运行时内存零膨胀）；支持 **16:9 锁定俯视炉石牌桌逐拍实战回放（亮/暗双主题原版棋盘槽位对齐、哥特拱门英雄框、八角嘲讽盾与金色圣盾罩随从棋子、右侧结束回合铭牌、右下 10 水晶槽、官方中文扇形手牌，以及随从蓄力冲撞、受击硬直震屏、火星冲击波、锯齿爆血星芒、手牌重拍扬尘与法术彗星全套 60fps 打击特效 + 实盘 vs AI 首选双瞄准箭头）** 与经典三栏文本快照切换、胜率骤降（`ΔV`）定位、**批量勾选严格脱敏导出 `.zip`**、零 API 一键生成本地 Claude Code / Codex 深度复盘 Prompt、实战错题基准集（Hard-Case Benchmark）回归检验，以及**自动推断对手 30 张原型卡组并一键带入 `FasterStone` 定向自博弈加练**。
- **独立纯日志双侧记牌器 HUD 与战绩环境看板（零内存注入 · 全屏防遮挡穿透）**：完全基于 `Power.log` / `Decks.log` / `Arena.log` 被动增量解析（零内存读取、零客户端注入，跨 macOS Apple Silicon 全屏空间与 Windows 双平台一致运行，且在评测执行期间强制约束于 `4:3` 牌桌安全外侧并开启硬件级点击穿透）：
  - **己方牌库与探底牌序**：自动绑定当前天梯或竞技场套牌，实时计算超几何抽牌概率、宇宙牌无重复激活灯，并追踪**探底（Dredge）/ 波涛形塑 / 芬利 / 沉底与置顶的「牌库顶 / 牌库底」已知牌序**；
  - **对手手牌、原型推断与贝叶斯智能猜奥秘**：追踪对手每张手牌入手回合、起手留牌、硬币、锻造与衍生来源；基于 IDF 权重实时推断对手天梯流派；内建覆盖 20 类触发事件、证人守卫与先进先出异牌推理的**智能猜奥秘引擎**（融合 Firestone 环境热度与对手原型输出后验概率条及低损测奥秘建议）；
  - **精确场攻、两层斩杀速算与双方坟场复活池**：实时计算风怒、突袭破嘲讽、武器覆盖/翻倍、法强、手牌动态减费与硬币补费下的**绕墙 vs 破墙双策略最优斩杀线与出牌步骤**；严格区分**阵亡随从复活池（单次复活概率 `%` + 亡语/复生/种族筛选）**、**爆牌与弃牌记录**及**已施放法术派系池**；
  - **天梯与竞技场统一局内发现、套牌感知换牌与战绩矩阵**：支持局内发现三选一评分（含斩杀补齐/保命危机战术修正与牌库检索池 `Tutor Pool` 真实命中率）、30 牌低费密度感知的起手留换建议与竞技场下回合高危解牌预警；配套 **「记牌器与数据」** 顶层看板，提供 11×11 职业对阵胜率热力图、**天梯标准热门环境卡组榜（一键复制或直通训练台微调）**、个人竞技场轮次档案与 Firestone 10–12 胜高胜构筑参考库。
- **同种子镜像配对评测与端到端实测验证**：在离线侧严格隔离随机发牌种子，支持 52 套标准卡组池抽样评测与指定单卡组定向评测，在相同随机种子下先后手镜像对弈（40–500 局），输出胜率净变化（`pp`）、McNemar `p` 值、先/后手分项指标与学习曲线；在客户端实测侧，借助只读决策浮窗与实盘评测执行通道验证不同权重（`.pt` / `.pt2`）与外部策略在真实环境中的决策质量、定位规则边界偏差并自动归档复盘轨迹。
- **首次启动合规承诺门禁与强隐私脱敏**：首次启动客户端须阅读并逐项勾选科研学习、严禁商用与风险自担 3 项承诺协议方可进入；全流程纯本地离线运行，无任何遥测上报，导出复盘样本与诊断包自动剥离战网号、昵称与本机路径。
- **参考策略轨迹采样与基线对照（可选外部盒子适配器）**：在 Windows 端可选接入网易炉石盒子通道，用于**旁路采集参考决策轨迹以反哺模型训练（离线轨迹学习 / 行为克隆教师信号）**，并在统一复盘与评测界面下作为对照基线评估自训模型的决策差距。
- **模型工程化与零源码便携推理包（`.pt2`）**：内置 PyTorch 2 `torch.export` 导出与数值一致性校验工具（`scripts/export_portable_model.py`），支持将修改过 Python 网络层的实验模型导出为脱离源码的便携计算图（`.pt2`）；同时支持隔离导入社区 `HearthPilot` 实验分支（`.zip` / Git 仓库），保留内置官方基座互不覆盖。
- **竞技场实验工作台（多数据源加权选牌算法与评测浮窗）**：参考 [`Firestone`](https://github.com/Zero-to-Heroes/firestone)、[`HdtArenaHelper`](https://github.com/dokson/HdtArenaHelper) 与 [`Arena-Tracker`](https://github.com/supertriodo/Arena-Tracker) 的架构思路，实现了支持四源切换的竞技场评分引擎——默认 **多数据源加权** 仅融合 **Firestone（普通/地下独立池、孤立去偏、6+ 胜选率）+ HSReplay（含 1+3 传说包整包实测胜率）**（严格不含盒子），并完整结合 **留一法经验贝叶斯收缩、稳健 MAD Logistic 标准化、23 维 L2 岭回归兜底、分职业法力曲线、五类双向协同与职业供给衰减废牌模型**；提供像素级对齐选牌槽位的跨平台评测浮窗（两帧稳定后再推送消除跳分，同步展示加权总分与各数据源分项分）、三方分歧审计日志、进行中选牌「继续」断点恢复与双层防重复购票硬锁（严禁触碰符文石），以及 Windows 端可选的外部适配器对照评测与轨迹采样（详见 [《竞技场多数据源加权选牌算法说明》](docs/ARENA_DRAFT_ALGORITHM.md)）。
- **MIT 开放策略评测协议（`hpc-protocol v1.1`）与本地无端口 Coding Agent (MCP) 联动**：面向算法学习者与 AI Agent 开发者，定义覆盖 13 类标准动作、权威 `DebugPrintOptions()` 合法动作集与状态指纹校验的 `Protocol v1.1` 契约，并提供轻量级模板仓 [`packages/hpc-strategy-template`](packages/hpc-strategy-template)（含纯规则模板与零依赖 OpenAI/DeepSeek/Ollama `llm_strategy_example.py`）；同时内置零网络端口监听的 `hpc mcp` 标准 stdio MCP 服务（11 个工具），支持 Codex、Claude Code、Cursor、Antigravity 等外部 Coding Agent 一站式检索脱敏错题样本、脚手架生成策略、运行 `FasterStone` 同种子镜像评测，或通过 `agent:interactive` 步进通道开展实时回合级博弈实验。
- **跨平台桌面工程与无端口 IPC 架构**：展示 Electron 34 + React 18 + Ant Design 5 与 Python 3.12 / `.NET 10` 混合运行时集成的最佳实践——桌面壳与后端通过标准输入输出（stdio NDJSON JSON-RPC）通信，不监听任何本地网络端口；内建 `render-guard.cjs` 渲染进程崩溃诊断与软件渲染回退，以及基于 Python 内置 `sqlite3` 的原子并发配置持久化。
- **只读日志解析与离线回放研究（搬运重构自上游 `hslegend-arriver`）**：保留并重构了源于社区开源项目的 `Power.log` / `Decks.log` 增量状态机解析器与只读辅助视图，可用于离线对局日志回放（`scripts/replay_pilot.py`）、复杂规则状态追踪研究（如发现、抉择、时间线重置 `RESET_GAME` 等事件解析）及跨平台视口几何学习。

---

## 核心界面预览

> **独立纯日志双侧记牌器 HUD（全屏实机效果 · 零内存注入 · 4:3 牌桌外侧防遮挡）**
> 自动识别天梯与竞技场套牌、宇宙生效灯、超几何抽牌概率、费用曲线、元素连击/黑暗之赐等局内动态计数器、对手手牌入手回合（`T1·留`）、竞技场下回合高危解牌预警、双方场攻与坟场复活池统计：

![独立纯日志双侧记牌器 HUD 实机效果](docs/images/tracker-hud-ingame.jpg)

<table>
  <tr>
    <td width="50%">
      <strong>实测与录制台 · Coding Agent (MCP) 单选独占接管 &amp; 大模型 API</strong><br />
      <sub>与 HearthPilot / 炉石盒子并列切换；自动检测 Codex / Claude Code / Cursor / Antigravity，单选卡片独占绑定，一键写入本机运行时配置并复制开打口令</sub><br /><br />
      <img src="docs/images/mcp-agent-cockpit.png" alt="MCP / Coding Agent 单选接管与实测录制台" width="100%" />
    </td>
    <td width="50%">
      <strong>样本与复盘库 · 16:9 锁定俯视炉石牌桌实战回放</strong><br />
      <sub>原版棋盘槽位对齐、60fps 打击特效、场攻斩杀提示、回合动作流与单步快照，一键脱敏导出或带入 FasterStone 定向加练</sub><br /><br />
      <img src="docs/images/replay-battlefield.png" alt="俯视炉石牌桌实战回放" width="100%" />
    </td>
  </tr>
  <tr>
    <td width="50%">
      <strong>记牌器与数据 · 天梯标准热门环境卡组（11 职业视觉卡片）</strong><br />
      <sub>融合 Firestone 公开环境榜与 V7 基准映射，展示核心单卡原画、费用曲线与尘耗，支持 30 卡弹窗详情、复制代码与一键带入训练台微调</sub><br /><br />
      <img src="docs/images/tracker-meta-decks.png" alt="天梯标准热门环境卡组" width="100%" />
    </td>
    <td width="50%">
      <strong>记牌器与数据 · 纯日志 HUD 总控、胜率矩阵与一键回放</strong><br />
      <sub>零内存注入纯日志双侧 HUD，统计 11 职业对阵热力图、竞技场 12 胜高胜构筑参考，近期对局自动关联样本库并一键直达回放</sub><br /><br />
      <img src="docs/images/tracker-dashboard.png" alt="记牌器数据面板与对阵胜率矩阵" width="100%" />
    </td>
  </tr>
</table>

<details>
<summary>查看更多界面截图：同种子镜像配对评测报告与便携模型管理</summary>
<br />
<table>
  <tr>
    <td width="50%">
      <strong>同种子镜像配对评测报告（52 套标准卡组池）</strong><br /><br />
      <img src="docs/images/eval-pool-vs-deck.png" alt="同种子镜像配对评测" width="100%" />
    </td>
    <td width="50%">
      <strong>模型管理与零源码便携计算图（.pt2）</strong><br /><br />
      <img src="docs/images/model-manager-portable.png" alt="便携模型管理" width="100%" />
    </td>
  </tr>
</table>
</details>

---

## 平台支持与实验环境

| 操作系统与硬件架构 | 支持状态 | 说明 |
| :--- | :--- | :--- |
| **macOS · Apple Silicon（M1 / M2 / M3 / M4，`arm64`）** | **✅ 完整支持** | 推荐 macOS 14+；支持 `PyTorch Metal MPS` GPU 加速训练与离线评测，无须授予游戏窗口操作权限即可点击 **「仅使用模型训练」** 进入离线训练与评测工作台。 |
| **macOS · Intel（`x86_64`）** | **⚠️ 未适配** | 缺少 Apple Silicon `MPS` 加速支持，建议使用 Apple Silicon Mac 或 Windows 平台进行源码学习与实验。 |
| **Windows 10 / 11（`x64`）** | **✅ 完整支持** | 默认以标准用户权限（`asInvoker`）启动；支持 CPU 离线仿真及 NVIDIA CUDA 按需隔离安装（支持 GTX 16 / RTX 20–50 系列驱动匹配与张量预检）。 |

---

## 快速开始（桌面端体验与源码学习）

### 0. 下载预编译桌面发行版（正式版 / 预览版）

安装包均内置独立 Python 3.12、PyTorch、`.NET 10` FasterStone 离线模拟器与官方基线权重，下载即可启动研究工作台：

| 发布通道 | 下载入口 | 包含安装包与说明 |
| :--- | :--- | :--- |
| **正式版（Stable · Latest）** | 👉 **[下载最新正式版](https://github.com/xingbofeng/HearthPilot-Client/releases/latest)** | 推荐日常学习与实验使用，包含 Windows 安装版/便携版与 macOS Apple Silicon DMG/ZIP。 |
| **预览版（Pre-release / Beta）** | 👉 **[查看全部版本与预览版](https://github.com/xingbofeng/HearthPilot-Client/releases)** | 抢先体验最新实验特性（如竞技场新评分模型与前沿修复），以 GitHub Releases 顶部 `Pre-release` 标签为准。 |

各平台文件说明：

- **Windows 10 / 11（`x64`）**：下载 `HearthPilot-Client-Setup-*-win-x64.exe`（标准安装包）或 `HearthPilot-Client-Portable-*-win-x64.exe`（绿色便携版，默认以标准用户权限 `asInvoker` 启动免 UAC 弹窗）。
- **macOS Apple Silicon（`arm64`）**：下载 `HearthPilot-Client-*-arm64.dmg`（或 `HearthPilot-Client-*-arm64-mac.zip`），将 `HearthPilot-Client.app` 拖入 `/Applications` 启动；Ad-Hoc 签名版首次打开如遇系统隔离提示，在终端执行一次 `xattr -cr /Applications/HearthPilot-Client.app` 即可。

### 1. 源码环境准备

前置依赖：[uv](https://docs.astral.sh/uv/)（托管 Python 3.12）、`.NET 10 SDK (>= 10.0.402)`、Node.js 22+、`pnpm 8+`。

```bash
# 1. 克隆仓库并初始化 HearthPilot 子模块
git clone --recursive https://github.com/xingbofeng/HearthPilot-Client.git
cd HearthPilot-Client
make submodule-init

# 2. 准备 Python 依赖、编译 FasterStone 离线模拟器并获取官方基线权重
uv run --no-project --python 3.12 scripts/env_bootstrap.py --mirror official

# 3. 安装前端与桌面端依赖
pnpm --dir frontend install --frozen-lockfile
pnpm --dir desktop install --frozen-lockfile

# 4a. 本地热更新开发模式（推荐，无需每次重新打包）
#     - 前端：Vite HMR（http://127.0.0.1:5173），保存 TSX/CSS 约 0.1s 热更新
#     - 后端：直读仓库 Python 源码并监听 .py 变更，空闲时约 1s 热重载引擎（运行中暂缓，亦可按 Ctrl+Alt+R 或在托盘菜单手动重载）
#     - 若未安装 desktop/node_modules，脚本会优先复用本机已安装的 HearthPilot-Client 外壳与内置 Python 运行时
# Windows（双击或命令行运行；非管理员终端会请求 UAC 提权，预览可传 --no-elevate）：
.\start.bat
# macOS：
./start.sh
# （跨平台也可直接运行：node scripts/dev-desktop.mjs 或 pnpm --dir desktop run dev）

# 4b. 或构建静态前端并以常规模式启动桌面端
pnpm --dir desktop run build:web
pnpm --dir desktop start
```

### 2. 离线回放、模拟器评测与测试验证

无需启动任何游戏客户端，即可在命令行直接开展 AI 推理回放、策略对抗基准评测与单元测试：

```bash
# 使用真实标准对局 Power.log 夹具验证离线状态机解析与策略推理链路
uv run python scripts/replay_pilot.py

# 使用 MIT 策略模板在真实 FasterStone 离线模拟器中运行同种子配对评测
uv run python packages/hpc-strategy-template/eval_sim.py --deck1 打脸法 --deck2 艾雅贼 --seeds 10

# 运行全套 Python 回归测试 + 前端/桌面端单测 + 前端构建校验
make test

# 运行本地环境与依赖诊断
uv run python -m hpc_operator.guardian.selfcheck
```

### 3. 本地模型训练、样本复盘与配对评测（桌面工作台）

首次启动桌面端需先勾选**《科研学习与非商业用途用户承诺协议》**（macOS 随后可直接点击 **「仅使用模型训练」** 跳过系统辅助功能授权），进入主工作台后：

- **离线自博弈与轨迹训练（「模型训练与评测」）**：支持在线自博弈（ExIt / Gumbel）与离线轨迹数据训练，支持自定义 30 张卡组码、断点暂停/继续、每轮显存回收与里程碑权重保存。
- **严格配对评测**：选择基线模型（如官方 `R12a`）与实验模型，按全卡组池或指定单卡组在同随机种子下镜像对弈，生成胜率变化（`pp`）、McNemar 显著性检验 `p` 值与学习曲线报告。
- **样本与复盘库（顶层导航 · 俯视炉石牌桌实战回放与定向加练闭环）**：在首页 **「实测与录制台」** 可实时查看旁路录制状态条与近期轨迹，并直达顶层 **「样本与复盘库」** 查看全通道录制的对局轨迹或流式导入历史 `Power.log`，支持 **锁定俯视炉石牌桌打击回放** 与三栏盘面快照切换、批量勾选导出严格脱敏的 `.zip` 样本包、一键复制本地 AI Agent 复盘 Prompt，以及将薄弱对局双方卡组一键带入「模型训练与评测」开展定向自博弈加练。
- **记牌器与数据（顶层导航 · 独立纯日志 HUD 与热门环境榜）**：无需启动任何 AI 推理模型即可常驻开启纯日志双侧透明记牌器 HUD（支持单屏紧凑三列外观与模块开关，开启手打自动归档后每局结束自动生成对局回放样本并关联至近期战绩）；在看板内可按模式/周期/套牌查看 11 职业对阵胜率矩阵与近期对局一键 **「回放」**，浏览 **Firestone 天梯标准热门卡组榜**（11 职业视觉卡片 + 30 张卡表大图弹窗与摇摆位对比、一键复制代码或直接带入训练台微调）以及竞技场当期 10–12 胜高胜构筑库。
- **自定义模型与 `HearthPilot` 实验分支**：支持导入微调 `.pt` 权重、零源码便携 `.pt2` 推理包，或隔离导入社区 C#/Python 实验分支（独立存放于 `data/custom_pilots/`，随时切回内置基座）。完整技术说明请参阅：

👉 **[《自定义模型与 HearthPilot 实验分支接入指南》](docs/CUSTOM_MODELS.md)**

### 4. 竞技场实验工作台（多数据源加权选牌与浮窗对照）

在桌面端 **「实测与录制台 → 竞技场」** 中可以开展竞技场选牌评分算法与跨平台浮窗几何实验：

- **多数据源加权评分引擎（`hpc_strategies.arena`）**：支持在 **多数据源加权（默认，仅融合 Firestone + HSReplay，严格不含盒子）**、**Firestone 公开数据**、**HSReplay 公开数据** 与 **网易炉石盒子（仅 Windows）** 四种数据源间一键切换；底层先在各源内独立执行重印合并、留一法经验贝叶斯收缩、稳健 MAD Logistic 标准化与 23 维岭回归离线兜底，再按样本饱和度与模式先验权重融合（叠加 Firestone 孤立去偏与 6+ 胜选率微调），最后统一施加分职业 7 档曲线、随从比例护栏、武器/地标拥挤惩罚、五类双向协同、结构性废牌惩罚与 1+3 传说包整包胜率评分。完整数学公式、消融数据与审计日志说明请参阅：

👉 **[《竞技场多数据源加权选牌算法说明》](docs/ARENA_DRAFT_ALGORITHM.md)**

- **跨平台低延迟选牌浮窗与分歧审计**：通过增量解析 `Arena.log` 同步已选套牌与费用曲线，macOS 与 Windows 均可在英雄三选一、首抓传说包和常规选牌阶段查看只读评分浮窗；两帧稳定性确认后再推送评分（避免翻牌动画期跳分与重复点击），并支持未完成轮次识别「继续」断点恢复；每抓可用的来源评分与分歧自动记录在 `logs/arena_draft_*.jsonl`。
- **Windows 外部适配器对照与防误扣护栏**：支持独立配置选牌源与对局对照采样（例如以多数据源加权评估选牌、以网易炉石盒子 DOM 作为参考策略基线采集轨迹数据）。旅店通票与金币入场选项默认关闭，内置进行中轮次防重复购票硬锁，且严禁触碰符文石支付。

### 5. 编写自己的研究策略（开放 SDK · MIT 协议 v1.1）

如果你想脱离 `HearthPilot` / PyTorch / `.NET`，单纯用 Python 规则算法、树搜索、强化学习服务或 LLM API 做卡牌博弈实验，可基于 MIT 协议的模板仓快速起步：

1. 拷贝 [`packages/hpc-strategy-template`](packages/hpc-strategy-template)（内含纯规则示例 `strategy.py` 与零第三方依赖的 OpenAI / DeepSeek / Ollama 兼容大模型示例 `llm_strategy_example.py`），编辑 `hpc.toml` 与 `StrategyProvider.decide(obs: GameObservation) -> DecisionTrace`：
   ```toml
   [strategy]
   id = "my.research-policy"
   name = "我的实验策略"
   version = "0.1.0"
   protocol_version = "1.1"
   entrypoint = "strategy:MyStrategy"
   transport = "subprocess"
   modes = ["advise", "actuate"]
   timeout_ms = 4000
   ```
2. 直接在离线模拟器中评测胜率与决策耗时：
   ```bash
   uv run python packages/hpc-strategy-template/eval_sim.py --deck1 打脸法 --deck2 艾雅贼 --seeds 10
   ```
3. 也可在桌面工作台 **「实测与录制台 → 切换引擎 → 管理外部策略」** 中以本地目录 / `.zip`（UTF-8 JSON-Lines 子进程隔离）或远程 HTTP 接口挂载，直接使用内置 **「单帧试跑沙盒（Dry-Run Playground）」** 检验样本库盘面输出，或在弹窗内一键发起 **`FasterStone` 同种子先后手镜像评测**。

### 6. Coding Agent 联动与本地无端口 MCP 服务（`hpc mcp` · Protocol v1.1）

项目内置了零网络端口监听的标准 MCP（Model Context Protocol，stdio JSON-RPC 2.0，自动兼容 JSON-Lines 与 `Content-Length` 帧格式）服务 `hpc mcp`：

- **双模无端口架构与隐私护栏**：当桌面客户端正在运行时，`hpc mcp` 自动通过当前操作系统用户私有的 `0600` Unix Domain Socket（macOS）或 Named Pipe（Windows）连接运行中引擎；当桌面客户端未启动时，自动回退直连本地 SQLite WAL 样本复盘库与 `FasterStone` 离线模拟器。全程**不监听任何 TCP 端口**，且所有出站盘面与日志均强制经过 `SampleRedactor` 隐私脱敏（剥离战网号、昵称、本机路径与敏感环境变量）。
- **三种启动方式**：
  1. **源码开发环境（推荐用 `.venv` Python 直启，免锁零冷启开销）**：
     ```bash
     # 方式 A：直接使用工作区虚拟环境 Python（推荐挂载到 Coding Agent）
     /path/to/HearthPilot-Client/.venv/bin/python -m hpc_operator.cli mcp

     # 方式 B：通过 uv 启动（同样支持 hpc mcp 入口）
     uv run --project /path/to/HearthPilot-Client python -m hpc_operator.cli mcp
     ```
  2. **预编译桌面发行版（无需源码环境，直接复用安装包内置 Python 3.12）**：
     ```bash
     # macOS Apple Silicon
     /Applications/HearthPilot-Client.app/Contents/Resources/runtime/python/bin/python3 -m hpc_operator.cli mcp

     # Windows x64（替换为实际安装或解压目录）
     C:\Path\To\HearthPilot-Client\resources\runtime\python\python.exe -m hpc_operator.cli mcp
     ```
  3. **桌面端主面板一键自动写入与单选独占接管（推荐，零手工改文件）**：在主界面 **「1. 评测推理源」** 直接点选与「网易炉石盒子」「HearthPilot」并列的 **「MCP / Agent」** 卡片：
     - **MCP 客户端单选独占接管**：自动检测本机已安装的 **Codex / Claude Code / Cursor / Antigravity**，在 macOS 安装版、Windows 安装版及便携版上均自动生成本机内置 Python 运行时的完整绝对路径与环境变量（挪动安装目录后自动提示「路径待更新」并一键刷新）；卡片采用**单选独占绑定**（写入专属 `HPC_MCP_CLIENT_ID`，底层通道拒绝非当前选定客户端误连并返回 `CLIENT_NOT_SELECTED`，样本库同步记录如 `MCP · Claude Code` / `MCP · Codex` 的具体归因），点击卡片即可随时切换并复制对应 **「开打口令」**；
     - **大模型 API / SDK**：无需编写代码，直接自行填写 `Base URL`、`Model` 与 `API Key`（密钥本地 `0600` 权限隔离保存）即可一键启用 OpenAI 兼容接口极速推理。

- **主流 Coding Agent 接入配置**：
  - **OpenAI Codex CLI**（执行一次即可写入 `~/.codex/config.toml`）：
    ```bash
    codex mcp add hearthpilot-client \
      --env HPC_PROJECT_ROOT=/path/to/HearthPilot-Client \
      --env PYTHONUTF8=1 \
      -- /path/to/HearthPilot-Client/.venv/bin/python -m hpc_operator.cli mcp
    ```
    对应的 `~/.codex/config.toml` 配置段如下：
    ```toml
    [mcp_servers.hearthpilot-client]
    command = "/path/to/HearthPilot-Client/.venv/bin/python"
    args = ["-m", "hpc_operator.cli", "mcp"]

    [mcp_servers.hearthpilot-client.env]
    HPC_PROJECT_ROOT = "/path/to/HearthPilot-Client"
    PYTHONUTF8 = "1"
    ```
  - **Claude Code**：
    ```bash
    claude mcp add hearthpilot-client \
      -e HPC_PROJECT_ROOT="/path/to/HearthPilot-Client" \
      -e PYTHONUTF8=1 \
      -- "/path/to/HearthPilot-Client/.venv/bin/python" -m hpc_operator.cli mcp
    ```
  - **Cursor / Antigravity / 通用 `mcpServers` JSON**：
    ```json
    {
      "mcpServers": {
        "hearthpilot-client": {
          "command": "/path/to/HearthPilot-Client/.venv/bin/python",
          "args": ["-m", "hpc_operator.cli", "mcp"],
          "env": {
            "HPC_PROJECT_ROOT": "/path/to/HearthPilot-Client",
            "PYTHONUTF8": "1"
          }
        }
      }
    }
    ```

- **11 个内置 MCP 工具与双闭环工作流**：
  1. **工作流 A —— 离线错题诊断、策略研发与模拟器配对评测（无需启动游戏客户端）**：
     - 状态与卡库查询：`hpc_status`（检查运行时、FasterStone、样本库与在线开关状态）、`hpc_cards_lookup`（按中文名 / `card_id` / `dbf_id` 检索权威卡牌属性、费用与效果文本）；
     - 错题检索与盘面深挖：`hpc_samples_list`、`hpc_sample_inspect`（读取脱敏单步 `GameObservation`、胜率骤降 `ΔV` 与候选合法动作）；
     - 脚手架生成与沙盒试跑：`hpc_strategy_scaffold`（一键生成 `rule` 规则策略或 `llm` 大模型策略包）、`hpc_strategy_dry_run`（在真实历史样本帧上试跑策略并校验合法性）；
     - 基准回归与热挂载：`hpc_benchmark_hard_cases`（在错题基准集上对比新策略与 `HearthPilot` / 规则基线的一致率）、`hpc_sim_eval_paired`（调用 `FasterStone` 执行同种子先后手镜像对战）、`hpc_desktop_sync_plugin`（热重载同步至桌面客户端策略列表）。
  2. **工作流 B —— 在线步进评测与实时推理操控（`agent:interactive`）**：
     - 在桌面端 **「管理外部策略 → Coding Agent (MCP)」** 中手动开启 **「允许本地 MCP Agent 步进接入」** 安全门禁（默认关闭），将当前引擎切换为 **`Coding Agent · 本地 MCP 步进操控`（`agent:interactive`）** 并启动只读决策浮窗或实盘评测；
     - Coding Agent 循环调用 `hpc_live_wait_turn`（阻塞等待至我方换牌 / 主回合 / 发现 / 2x2 拼装 / 古神技能 / 时间线回溯决策点，返回 `DebugPrintOptions()` 权威 `legal_actions` 与绑定当前 `state_fingerprint` 的一次性 `decision_token`）与 `hpc_live_submit_action`（提交 `action_id` 或结构化 `GameAction`）；
     - **严格确定性契约（零静默替打兜底）**：若盘面在 Agent 思考期间已推进，提交旧令牌会立即以 `STALE_REVISION` 零点击拒绝；Agent 超时或未响应时客户端**绝不静默切回内置规则或替打**，仅原样等待下一次 `hpc_live_wait_turn` 或用户在游戏内/按 `Ctrl+Q` 中断（立即唤醒并返回 `ABORTED`）。

---

## 系统架构与模块边界

![HearthPilot-Client 系统架构](assets/architecture.zh-CN.png)

系统自上而下分为职责清晰隔离的四层，各包具备明确的开源协议与上游来源边界：

1. **桌面研究壳层与跨语言运行时（`desktop/` + `frontend/`）**：Electron 34 宿主 + React 18 / Ant Design 5 界面，通过无端口 stdio JSON-RPC 与 `desktop/engine/` 通信，内置渲染崩溃诊断（`render-guard.cjs`）与 SQLite 事务配置存储（运行时打包细节见 [CONTEXT.md](CONTEXT.md)）。
2. **离线仿真与神经训练层（`packages/hpc-sim-pilot/`）**：封装纯净上游 `vendor/HearthPilot` 子模块、`.NET 10` FasterStone 模拟宿主（`HpcSimHost`）、自博弈训练与配对评测服务、零源码便携 `.pt2` 模型导出器，以及自定义实验分支隔离管理。
3. **开放研究协议与非神经策略示例（`packages/hpc-protocol/` + `packages/hpc-strategies/`）**：
   - `hpc-protocol`（MIT）：定义与具体模型解耦的 `GameObservation` / `GameAction` / `DecisionTrace` / `StrategyProvider` 数据契约与 `.jsonl.zst` 轨迹录制格式；
   - `hpc-strategies`（GPL-3.0）：提供纯 Python 启发式规则基准策略（`rule:tempo` / `rule:aggro` / `rule:control` / `rule:midrange`）、竞技场统计评分模块（`hpc_strategies.arena`，含 Bayesian 收缩与 L2 岭回归拟合），以及迁移自上游开源项目 `hslegend-arriver` 的历史外部信息源适配代码（仅作工程结构与协议封装参考）。
4. **日志状态机与操作适配层（`packages/hpc-operator/`，搬运重构自上游 `hslegend-arriver` / `AutoHS`）**：零 PyTorch / 零 `.NET` 依赖，负责 `Power.log` / `Decks.log` / `Arena.log` 增量解析、卡牌元数据索引、标准化 `GameObservation` 转换、外部插件子进程桥接与跨平台窗口几何适配，主要支撑离线日志回放与只读决策分析研究。

---

## 目录结构

```text
HearthPilot-Client/
├── README.md / README_EN.md           # 中英文项目文档与合规声明
├── CONTEXT.md                         # 跨平台桌面运行时打包与构建技术说明
├── UPSTREAM.json                      # 上游开源基线提交锁与 hslegend-arriver 迁移路径映射
├── .gitmodules                        # HearthPilot Git Submodule 声明
├── Makefile                           # 本地测试、构建与上游同步常用命令入口
├── LICENSE                            # AGPL-3.0 整体开源协议
├── pyproject.toml / uv.lock           # uv Workspace（Python 3.12）统一依赖配置
├── assets/                            # 图标与系统架构图
├── docs/                              # 专题文档（CUSTOM_MODELS.md / ARENA_DRAFT_ALGORITHM.md）
├── patches/HearthPilot/               # 针对 HearthPilot submodule 的有序 *.patch 补丁队列
│
├── desktop/                           # 桌面宿主与无端口模块化后端
│   ├── main.cjs / preload.cjs         #   Electron 主进程、安全 IPC 与原生文件选择器
│   ├── rpc-bridge.cjs                 #   无端口 stdio NDJSON JSON-RPC 桥接层
│   ├── bundled-runtime.cjs            #   独立 Python / .NET 10 / 模拟器运行时路径探测
│   ├── render-guard.cjs               #   渲染进程崩溃诊断与软件渲染回退
│   ├── match-overlay.cjs              #   跨平台只读决策提示浮窗
│   ├── tracker-overlay.cjs            #   跨平台纯日志双侧记牌器透明 HUD（4:3 安全外侧防遮挡与点击穿透）
│   └── engine/                        #   无端口 Python 桌面服务模块
│       ├── rpc_server.py              #     stdio NDJSON 请求路由
│       ├── tracker.py                 #     独立纯日志记牌器后台服务、战绩矩阵与热门环境卡组接口
│       ├── samples.py                 #     样本与复盘库查询、离线导入、AI Prompt 与脱敏导出接口
│       ├── training.py                #     模型训练、同种子配对评测与模型管理接口
│       ├── arena.py                   #     竞技场选牌评分、只读选牌助手与实验状态接口
│       ├── plugins.py                 #     开放 SDK 外部策略挂载与热重载接口
│       ├── agent.py                   #     本地无端口 IPC 宿主、步进门禁、单帧沙盒与模拟器配对评测接口
│       ├── settings.py / state.py     #     配置管理、状态快照与日志流接口
│       └── ...                        #     其余迁移自上游 hslegend-arriver 的历史会话适配模块
│
├── frontend/                          # 前端工作台（React 18 + TypeScript + Ant Design 5）
│   ├── src/components/                #   合规协议门禁、实测与录制台、样本与复盘库、模型训练与只读浮窗界面
│   └── tests/                         #   前端、协议门禁、样本库与 Electron 桥接层单元测试
│
├── packages/                          # 5 个解耦工作区核心包（uv workspace）
│   ├── hpc-protocol/               #   [MIT] 开放策略协议 v1.1（13 类动作、状态指纹、权威合法动作与错误码契约）
│   ├── hpc-strategy-template/      #   [MIT] 第三方研究策略模板（含纯规则示例、零依赖 LLM 策略示例与离线评测脚本）
│   ├── hpc-sim-pilot/              #   [AGPL-3.0] HearthPilot 桥接、.pt2 导出、训练与配对评测引擎
│   │   ├── dotnet/                    #     HpcSimHost（.NET 10 离线模拟宿主）
│   │   └── vendor/HearthPilot/        #     [Git Submodule] 上游 AmazingAmbudance/HearthPilot
│   ├── hpc-operator/               #   [GPL-3.0] 日志解析、纯日志记牌器、样本复盘库、无端口 MCP 服务（mcp/）与步进协调器
│   └── hpc-strategies/             #   [GPL-3.0] 纯 Python 启发式基准、竞技场统计评分与迁移适配器代码
│
├── scripts/                           # 实验、模型导出、构建与上游同步工具
│   ├── replay_pilot.py                #   基于真实 Power.log 夹具的离线回放推理验证脚本
│   ├── export_portable_model.py       #   PyTorch 2 torch.export 零源码 .pt2 便携包导出脚本
│   ├── cuda_runtime.py                #   Windows 按需隔离 CUDA（cu132/cu128/cu124）校验安装脚本
│   ├── build_runtime.py / smoke_runtime.py / env_bootstrap.py
│   └── apply_patches.py / sync_upstream.py / update_pilot.py / export_sdk_repos.py
│
└── tests/                             # 离线回放与回归测试套件
    ├── fixtures/                      #   离线 Power.log 状态机测试夹具
    ├── test_sample_library.py         #   零内存样本复盘库、脱敏导出、离线导入与定向加练测试
    ├── test_training_center.py        #   本地训练、配对评测、断点恢复与模型管理测试
    ├── test_portable_model.py         #   .pt2 便携计算图导出/加载与动态维度回归测试
    ├── test_custom_pilot_manager.py   #   自定义实验分支导入、XML 补齐与隔离切换测试
    ├── test_arena_draft.py / test_arena_safety.py # 竞技场评分模型、选牌状态机与安全闸门回归测试
    ├── test_deck_tracker_and_arena_ingame.py # 纯日志记牌器、猜奥秘、斩杀速算、环境卡组与回放自愈关联测试
    ├── test_battle_flow_bugfixes.py   # 实战选牌/发现/盒子 DOM 僵尸兽二次选择等边界回归测试
    ├── test_agent_protocol_and_mcp.py # Protocol v1.1 权威动作枚举、AgentTurnBroker、单选独占 MCP 与 11 工具测试
    ├── test_sdk_integration_and_packaging.py # 无端口 stdio RPC 与外部插件生命周期测试
    └── test_macos_port_and_pilot.py / test_bundled_runtime.py / test_upstream_tooling.py ...
```

---

## 常用开发与上游同步命令

```bash
# 启动本地热更新开发模式（Vite HMR + Python 源码监听热重载，免重新打包）
.\start.bat                           # Windows（双击或终端运行，支持 --no-elevate）
./start.sh                            # macOS

# 运行全部 Python 回归测试 + 前端/桌面端单测 + 前端构建检查
make test

# 检查 HearthPilot 与 hslegend-arriver 双上游更新状态
make upstream-check

# 同步 HearthPilot 子模块并重放有序补丁队列
make sync-pilot

# 预演 / 合并上游 hslegend-arriver 变更（依据 UPSTREAM.json path_map）
make sync-arriver-dry
make sync-arriver

# 切换本地实验权重文件
uv run python scripts/update_pilot.py status
uv run python scripts/update_pilot.py use /path/to/checkpoint.pt
```

---

## 问题反馈与技术交流

欢迎通过 [GitHub Issues](https://github.com/xingbofeng/HearthPilot-Client/issues/new/choose) 交流 Python 工程实践、PyTorch 模型训练、离线模拟评测与桌面端开发问题。提交环境或构建类问题时，请附上操作系统版本、复现步骤以及通过应用内 **「采样窗口与系统 → 导出诊断日志 (.zip)」** 生成的脱敏日志。

---

## 上游项目溯源与致谢

本项目站在多个优秀开源项目的肩膀上构建，以下清晰列出各模块的原始代码来源：

| 上游开源项目 | 仓库链接 | 参考基线 | 在本项目中的代码来源与研究参考 |
| :--- | :--- | :--- | :--- |
| **HearthPilot** | [AmazingAmbudance/HearthPilot](https://github.com/AmazingAmbudance/HearthPilot) | Commit `68d106f` · Release `V7` | 核心离线神经搜索与训练基座（`.NET 10` 搜索服务、`AutoStoneNet` / 8 模型冠军集成架构与状态编码） |
| **HSLegendArriver（Arriver）** | [donaldyip/hslegend-arriver（Gitee）](https://gitee.com/donaldyip/hslegend-arriver) | Tag `v2026.12.14` · Commit `f55b499` | **操作层与外部适配层主要搬运来源**，提供日志解析状态机、状态校验与历史适配代码框架 |
| **HSArriver-Moyu** | [tomoe1-1/HSArriver-Moyu](https://github.com/tomoe1-1/HSArriver-Moyu) | Tag `v2026.11.10` · Commit `4a8ced1` | 复杂卡牌事件解析（古神 / 拼装 / 发现 / `RESET_GAME` 回溯）与日志状态确认参考 |
| **AutoHS** | [learnerLj/AutoHS](https://github.com/learnerLj/AutoHS)<br/>[Yiyuan-Dong/AutoHS](https://github.com/Yiyuan-Dong/AutoHS) | Commit `3becbf3` | 早期状态机设计脉络与 macOS 平台底层窗口/坐标适配参考 |
| **HdtArenaHelper** | [dokson/HdtArenaHelper](https://github.com/dokson/HdtArenaHelper) | GitHub Main | 竞技场选牌加权评分思路（Bayesian 胜率收缩、曲线与协同加权、传说组合包评估）与选牌浮窗槽位布局参考 |
| **FasterStone / SoloStone** | [KeyStarr/SoloStone](https://github.com/KeyStarr/SoloStone) | Commit `8f58654` | 高速写时复制（CoW）离线规则仿真引擎基线 |
| **SabberStone & HearthDb** | [HearthSim/SabberStone](https://github.com/HearthSim/SabberStone)<br/>[HearthSim/HearthDb](https://github.com/HearthSim/HearthDb) | Commit `1db6e27` | C# 离线模拟核心实体/任务模型与卡牌数据库基础 |

衷心感谢 **AmazingAmbudance**、**Donald-Yip**、**tomoe1-1**、**Yiyuan-Dong**、**learnerLj**、**dokson**、**KeyStarr** 及 **HearthSim 社区** 全体贡献者的开源分享。

> **商标与版权说明**：*Hearthstone*（《炉石传说》）与 *Blizzard*（暴雪）相关名称、图标及商标均归 Blizzard Entertainment, Inc. 或其各自权利人所有；本项目独立于 Blizzard Entertainment 与网易公司，未获其背书或授权。

---

## 开源协议

本项目采用分层开源协议，严格遵守全部上游 Copyleft 兼容性要求：

- **开放研究协议与策略模板（`packages/hpc-protocol/`、`packages/hpc-strategy-template/`）**：遵循 **MIT License**；
- **迁移自上游的日志解析与适配层（`packages/hpc-operator/`、`packages/hpc-strategies/`）**：遵循 **GNU General Public License v3.0 (`GPL-3.0`)**；
- **离线仿真与神经训练层（`packages/hpc-sim-pilot/` / `HearthPilot` / `FasterStone`）**：遵循 **GNU Affero General Public License v3.0 (`AGPL-3.0`)**；
- 依据 `GPL-3.0` 与 `AGPL-3.0` 第 13 条组合兼容条款，本项目整体以 **[GNU Affero General Public License v3.0 (AGPL-3.0)](LICENSE)** 协议开源，完整保留各上游项目的原始版权声明与许可证文件。
