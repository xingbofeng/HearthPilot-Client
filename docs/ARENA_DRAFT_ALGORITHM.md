# 竞技场多数据源加权选牌算法说明

> 本文档说明 **HearthPilot-Client** 竞技场选牌引擎（`packages/hpc-strategies/src/hpc_strategies/arena/`）的完整设计、数学公式、开源设计参考、四阶段处理逻辑、离线消融实测结果，以及用于复盘各数据源分歧的多源审计日志格式。

---

## 一、设计目标与开源参考

竞技场选牌同时面临三个核心问题：
1. **数据口径与模式错配**：HSReplay 免费接口仅提供地下竞技场近 4 天数据（冷门卡样本量偏小，且与普通竞技场卡池存在差异），而 Firestone 公开接口区分普通/地下模式、按整个当前补丁汇总，并提供 `outside_bucket`（脱离传说捆绑包后的独立胜率）与 `statsByWins`（6 胜以上高胜选率）；
2. **跨源基线偏移**：Firestone 活跃追踪玩家整体平均胜率比 HSReplay 高约 **+2.2%**，不能直接把两家的原始胜率拿来做加权平均；
3. **单卡胜率 ≠ 套牌最优**：单看单卡裸胜率会导致后期费用曲线畸形、法术过多缺随从、武器/地标拥挤，或抓入缺少种族/奥秘/光环底座的“废牌”。

本引擎在工程实现上参考了社区开源项目的成熟思路：
- **[`Zero-to-Heroes/firestone`](https://github.com/Zero-to-Heroes/firestone)**（GPL-3.0）：区分 `arena` / `arena-underground` 的静态统计源结构、时段自动回退（`last-patch` → `past-7` → `past-3`）、脱离传说包孤立胜率与高胜选率；
- **[`dokson/HdtArenaHelper`](https://github.com/dokson/HdtArenaHelper)** 与 **[`supertriodo/Arena-Tracker`](https://github.com/supertriodo/Arena-Tracker)**：在强统计底座之上叠加**有界（bounded）的曲线与协同修正**，既改善套牌结构又避免小配合反超真炸弹。

### 四种可选数据源与隔离原则

| 选牌源标识 | 界面名称 | 参与打分的数据源 | 适用场景 |
| :--- | :--- | :--- | :--- |
| **`fusion`（默认）** | **多数据源加权** | **仅融合 Firestone + HSReplay**（严格不含网易盒子） | 跨平台推荐默认，兼顾普通/地下模式匹配、样本量稳健性与 1+3 传说包整包胜率 |
| `firestone` | Firestone 公开数据 | 仅 Firestone（+ 全套曲线/协同/废牌适配；首抓借用 1+3 伴生卡名单） | 偏重当前补丁全时段与普通/地下独立卡池 |
| `hsreplay` | HSReplay 公开数据 | 仅 HSReplay（+ 1+3 整包胜率 + 全套曲线/协同/废牌适配） | 偏重近 4 天前沿 Meta 波动 |
| `hsbox`（仅 Windows） | 网易炉石盒子 | 仅网易盒子 DOM 选牌推荐（附缓存火石/HSR 参考分，不参与加权） | Windows 对照实验 |

> **关键隔离红线**：**多数据源加权（`fusion`）绝不把网易炉石盒子混入权重计算。** 在 Windows 端即使同时打开了炉石盒子，盒子 DOM 仅在 `fusion`/`firestone`/`hsreplay` 模式下用于精确 3 卡 ID 识别与**只读审计对照记录**，完全不进入打分公式。

---

## 二、整体三层漏斗架构

对于常规选牌（`CARD_PICK` / `REDRAFT_PICK`），每张候选卡的最终综合评分由三层流水线依次生成：

$$\text{FinalScore} = \mathrm{clip}_{[1.0,\;99.5]}\!\Big(\text{BaseScore}_{\text{multi}} + \Delta_{\text{curve}} + \Delta_{\text{synergy + dead}}\Big)$$

```mermaid
flowchart TD
    A["候选卡牌 + 当前已选牌库 + 职业/模式"] --> B1["Firestone 公开源<br/>普通/地下独立池 · 12h 缓存"]
    A --> B2["HSReplay 公开源<br/>单卡 + 1+3 整包 · 24h 缓存"]
    B1 --> C1["第一层：单源独立标准化<br/>重印合并 → LOO 经验贝叶斯收缩 → 稳健 MAD Logistic(0-100) + 岭回归兜底"]
    B2 --> C2["第一层：单源独立标准化<br/>重印合并 → LOO 经验贝叶斯收缩 → 稳健 MAD Logistic(0-100) + 岭回归兜底"]
    C1 --> D["第二层：双源可靠度融合与微观纠偏<br/>孤立去偏 (±2.0) + 样本饱和×模式先验权重 + 6+胜选率微调 (±1.5)"]
    C2 --> D
    D --> E["第三层：套牌适配引擎（三源完全一致）<br/>分职业7档曲线 + 随从占比护栏 + 武器地标拥挤 + 5类双向配合 (合封 ±4.0)<br/>+ 独立结构性废牌/任务惩罚 (职业供给单向衰减)"]
    E --> F["最终综合评分 (1.0 ~ 99.5) + 各源明细 + 浮窗展示 & 审计落盘"]
```

---

## 三、第一层：单源内部统计底座（`score_single_card_base`）

实现位置：[`scorer.py`](../packages/hpc-strategies/src/hpc_strategies/arena/scorer.py) · [`hsreplay_feed.py`](../packages/hpc-strategies/src/hpc_strategies/arena/hsreplay_feed.py) · [`firestone_feed.py`](../packages/hpc-strategies/src/hpc_strategies/arena/firestone_feed.py)

无论是 Firestone 还是 HSReplay，都会**各自独立**走完以下四步：

### 3.1 重印卡合并（Reprint Deduplication）
炉石同一张牌常在核心、怀旧、扩展包中拥有多个 `card_id`。引擎按 `(规范化中文名, 职业集合, 卡牌类型, 费用)` 建立重印映射，并通过显式 `source_card_ids` 去重后按场次加权合并，避免同卡拆成多个小样本或被重复累加。

### 3.2 留一法（LOO）跨职业先验 + 连续经验贝叶斯收缩
避免直接拿“全职业汇总胜率”当先验造成当前职业样本被自己重复计数：
1. **跨职业先验**：聚合除当前职业以外的其余 10 个职业样本（记总有效样本量 $n_{\text{other}}$、加权胜率 $w_{\text{other}}$；若某条记录仅含套牌胜率回退而非真实抽到胜率，有效样本量先打 `0.5` 折），以伪样本数 $k_{\text{all}} = 60$ 向卡池全局均值 $\mu_{\text{global}}$ 收缩：
   $$w_{\text{prior}} = \frac{n_{\text{other}} \cdot w_{\text{other}} + 60 \cdot \mu_{\text{global}}}{n_{\text{other}} + 60}$$
2. **当前职业后验收缩**：先验强度随跨职业证据平滑过渡 $k_{\text{cls}} = 60 + 30 \cdot \frac{n_{\text{other}}}{n_{\text{other}} + 60} \in [60, 90]$，得到统一连续后验（彻底消除传统“满 10 场跳变”的分数断崖）：
   $$w_{\text{shrunk}} = \frac{n_{\text{cls}} \cdot w_{\text{cls}} + k_{\text{cls}} \cdot w_{\text{prior}}}{n_{\text{cls}} + k_{\text{cls}}}$$
   （纯职业卡无跨职业样本时，直接以 $k_{\text{all}} = 60$ 向 $\mu_{\text{global}}$ 收缩一次。）

### 3.3 稳健 MAD 标准化与 Logistic 映射
分别使用**各自数据源自身**的卡池中位数 $\mu_{\text{med}}$ 与稳健标准差 $\sigma_{\text{MAD}} = \max(1.5,\; 1.4826 \cdot \mathrm{median}(|w_i - \mu_{\text{med}}|))$ 计算 $z$-score，再经正态 CDF 近似 Logistic 曲线映射到 $(0, 100)$：

$$z = \frac{w_{\text{shrunk}} - \mu_{\text{med}}}{\sigma_{\text{MAD}}}, \qquad S_{\text{emp}} = \frac{100}{1 + e^{-1.702 \cdot z}}$$

- $+1\sigma \approx 84.6$ 分，$0\sigma = 50.0$ 分，$-1\sigma \approx 15.4$ 分；
- **消除基线漂移**：因为两家各自减去自己的 $\mu_{\text{med}}$ 并除以自己的 $\sigma_{\text{MAD}}$，Firestone 整体偏高的 +2.2% 胜率基线在融合前即被完全归一化。

### 3.4 衰减式 23 维 L2 岭回归离线兜底（Ridge Backstop）
由 `packages/hpc-strategies/src/hpc_strategies/arena/fit_ridge.py`（正则强度 $\alpha = 300$）在真实抽到胜率上拟合出 23 维卡牌元数据特征权重（费用、攻血、身材/费、是否中立/随从/法术/武器/种族、战吼/发现/吸血/嘲讽、AOE/直伤/消灭/过牌/衍生物/减费/持续效果/随机/召唤）。
- 当某张卡完全无统计（新卡或离线）时，输出收缩后的元数据评分（`shrink = 0.35`，范围 `[20, 80]`）；
- 随着实测有效样本 $N_{\text{eff}} = n_{\text{cls}} + n_{\text{other}}$ 增长，离线先验按 $\frac{60}{N_{\text{eff}} + 60}$ 平滑衰减至零。

---

## 四、第二层：双源可靠度融合与微观纠偏（`_score_single_card_multi`）

在拿到 Firestone 标准分 $S_{\text{FS}}$ 与 HSReplay 标准分 $S_{\text{HSR}}$ 后，按以下三步合成 `BaseScore`：

### 4.1 Firestone 孤立去偏（`outside_bucket` Debias）
部分普通卡被绑定进强/弱传说 1+3 组合包，导致其全局胜率被传说主卡污染。Firestone 单独统计了卡牌**脱离捆绑包单抓**时的胜率 $w_{\text{out}}$：
- 当脱离包样本 $n_{\text{out}} \ge 100$ 且 $|w_{\text{out}} - w_{\text{deck}}| \ge 0.8\%$ 时：
  $$\Delta_{\text{ob}} = \mathrm{clip}_{[-2.0,\;+2.0]}\!\big(0.6 \cdot (w_{\text{out}} - w_{\text{deck}})\big), \qquad S_{\text{FS}}^{\text{adj}} = \mathrm{clip}_{[2.0,\;98.5]}\!\big(S_{\text{FS}} + \Delta_{\text{ob}}\big)$$
- 触发超过 `±0.4` 分时在浮窗和日志标注 `孤立去偏`。

### 4.2 样本量饱和 × 模式先验权重融合
$$w_s^{\text{eff}} = p_s(\text{mode}) \cdot \frac{n_s}{n_s + K_{\text{eff}}}, \qquad w_s = \frac{w_s^{\text{eff}}}{w_{\text{FS}}^{\text{eff}} + w_{\text{HSR}}^{\text{eff}}}, \qquad K_{\text{eff}} = 250$$

模式先验权重 $p_s(\text{mode})$：
- **地下竞技场（`underground`）**：两家均来自地下卡池，先验 **`(Firestone 0.60, HSReplay 0.40)`**；
- **普通竞技场（`normal`）**：Firestone 为精确普通卡池，HSReplay 免费源仅提供地下卡池，先验 **`(Firestone 0.85, HSReplay 0.15)`**；
- 若单卡在其中一源样本极少（如 HSR 仅 40 场而火石有 3,000 场），饱和项 $\frac{n}{n+250}$ 会自动把主导权交给高样本源；单源缺失时自动无缝退化为另一源 `1.0`。

### 4.3 高胜选率平局微调（`statsByWins` 6+ 胜选率）
当 Firestone 在 6 胜以上轮次观测到该卡出现 $\ge 50$ 次时，以其高胜选率 $r_{6+}$ 相对本职业中位数 $\tilde{r}_{6+}$ 的偏离做有界微调，并按火石融合权重折算：

$$\Delta_{\text{hw}} = \mathrm{clip}_{[-1.5,\;+1.5]}\!\left(\frac{r_{6+} - \tilde{r}_{6+}}{20}\right), \qquad \text{BaseScore} = \mathrm{clip}_{[2.0,\;98.5]}\!\big(w_{\text{FS}} S_{\text{FS}}^{\text{adj}} + w_{\text{HSR}} S_{\text{HSR}} + w_{\text{FS}} \Delta_{\text{hw}}\big)$$

---

## 五、第三层：套牌适配引擎（`compute_deck_fit_breakdown`）

无论选择 **`fusion`、`firestone` 还是 `hsreplay`**，都会完全一致地执行以下 7 项套牌构筑逻辑（基于本地 `cards.json` 中文卡牌文本与元数据）：

1. **分职业节奏型 7 档随从费用曲线**（第 4 抓起生效）
   - 将 11 职业按节奏模型分为三组目标分布（7 档：`0-1, 2, 3, 4, 5, 6, 7+` 费）：
     - **快攻/节奏型**（猎人、恶魔猎手、潜行者）：期望随从 `19.5~20.0` 张，高配 1–3 费（12%/26%/22%），压低 7+ 费（4%）；
     - **控制/法术型**（法师、牧师、战士、术士）：期望随从 `17.5~18.0` 张，放宽 5–7+ 费比例（16%/11%/9%）；
     - **中速默认型**（死亡骑士、圣骑士、德鲁伊、萨满）：期望随从 `19.0` 张（8%/22%/20%/18%/15%/10%/7%）。
   - 按 30 张全套剩余空间 $\text{room} = \text{target}_{\text{full}} - \text{actual}$ 与选牌进度 $\text{progress} = \frac{\text{drafted}}{30}$ 单调计算加减分，单向封顶 **`[+2.8, -3.0]`**。
2. **平滑法术/随从比例护栏**（第 10 抓起生效）
   - 若已选随从占比低于职业下限（快攻 `48~50%`、中速 `46%`、控制 `42~44%`），平滑鼓励 $\le 5$ 费随从（最多 `+1.8`）、轻罚法术（最多 `-1.8`）。
3. **武器与地标拥挤惩罚**
   - 已有 $\ge 2$ 把武器时扣 `-0.9 × (count - 1)`（封顶 `-2.2`）；已有 $\ge 2$ 张地标时扣 `-0.45 × (count - 1)`（封顶 `-1.0`）。
4. **五类双向协同加分**
   - **12 种族**（龙/机械/元素/野兽/恶魔/海盗/鱼人/亡灵/纳迦/图腾/野猪人/德莱尼，含中文词法防误判如排除 `迅猛龙/暴龙/变色龙/龙鹰`）、**7 法术派系**（封顶 `+1.5`）、**奥秘**（封顶 `+1.5`）、**骑士光环**（封顶 `+1.5`）、**法伤 ↔ 伤害法术**；
   - **双向计算**：抓回报牌看牌库里已有底座，抓底座牌也看牌库里已有回报牌；通过条件句与衍生句白/黑名单区分“依赖牌库”与“自己生成”。
5. **柔和联合封顶 `[-4.0, +4.0]`**
   - 曲线分 + 协同分（含武器/地标拥挤）联合钳制在 `[-4.0, +4.0]`（约 `0.115σ`），确保只在牌力接近时修曲线、凑配合，绝不为小配合放弃高胜率炸弹。
6. **独立结构性废牌 & 任务惩罚（不受 ±4 软上限约束）**
   - **任务 / 支线任务**：随选牌进度线性扣分（任务最高 `-6.0`，支线任务 `-3.0`）；
   - **缺底座废牌惩罚**：若卡牌强依赖某特定种族/奥秘/光环且已选牌库中 **0 张真正底座**（`Race.ALL` 融合怪**不会**解除惩罚！），最高扣 **`-7.0`**；
   - **独立身材/词条豁免**：若该卡本身身材达标（`atk + hp - (2*cost + 1) > -4`）或拥有无条件基础效果，惩罚降为 `0.25×`（标 `有基础效果`）；
   - **职业卡池供给单向衰减**：利用当前数据源统计出的本职业该种族/分类自然出现率（Firestone 侧已对齐 `decksWithCardOutsideBucket` 口径），估算剩余抓次期望能抓到的底座数 $E_{\text{future}}$，按 $\mathrm{clip}_{[0.25,\;1.0]}(1 - E_{\text{future}} / 2.0)$ 衰减惩罚——前期好抓的种族少扣，后期仍缺底座则扣满。

---

## 六、四大竞技场阶段处理

| 阶段 | 代码路径 | 算法逻辑 |
| :--- | :--- | :--- |
| **1. 选英雄 (`HERO_PICK`)** | `_decide_hero` | 融合 Firestone 与 HSReplay 的职业校正胜率 0–100 评分并重算 11 职业排名；离线回退先验表。 |
| **2. 首抓 1+3 传说包 (`LEGENDARY_PACKAGE_PICK`)** | `_decide_legendary_package` | 展开主传说 + 3 张必带伴生卡（即使单选 Firestone 也会借用伴生卡名单），逐一计算 4 张卡的融合分与组内互配分，先按 `BestCardTilt`（$\text{mean} + 0.35 \times (\max - \text{mean})$）突出核心炸弹；在 `fusion`（权重 `0.45`）与 `hsreplay`（权重 `0.55`）下再与 HSReplay `card_packages/free/` **整包实测胜率**标准化分融合。 |
| **3. 常规选牌 / 战败补牌 (`CARD_PICK` / `REDRAFT_PICK`)** | `_decide_card_pick` | 执行完整三层漏斗评分，输出加权总分、各源分项分与曲线/协同/去偏/废牌理由标签。 |
| **4. 地下战败 35 踢 5 (`REDRAFT_CUT`)** | `_decide_redraft_cut` | 对当前套牌中每一张卡计算“将其移除后相对其余 34 张的边际贡献分（双源基础分 + 曲线/协同边际）”，全局升序挑出边际分最低的 5 张建议剔除。 |

---

## 七、实盘离线消融基准（2,760 组真实三选一）

基于真实当期 Firestone（地下 1,485 卡 / 普通 1,288 卡）与 HSReplay（1,180 卡 / 127 传说包）数据，在 11 个职业上构造 2,760 组三选一抽样对照（评估指标为命中合并后验最优卡的 **Top-1 命中率** 与 **平均胜率遗憾 Regret (pp)**）：

| 测试分组 | 样本量 | 仅 HSReplay | 仅 Firestone | **多数据源加权 (`fusion`)** |
| :--- | :---: | :---: | :---: | :---: |
| **地下竞技场**（两源分歧率 29.5%） | 1,100 抓 | 77.3% / 0.411 pp | 91.0% / 0.081 pp | **92.6% / 0.052 pp**（p90 遗憾 0.000 pp） |
| **普通竞技场**（模式匹配测试） | 1,000 抓 | 69.2% / 0.591 pp | 93.4% / 0.050 pp | **93.9% / 0.045 pp**（遗憾下降 92%） |
| **HSReplay 低样本卡（<300 场）** | 660 抓 | 62.1% / 0.850 pp | 85.8% / 0.162 pp | **86.7% / 0.145 pp**（遗憾下降 83%） |

在地下模式两源出现分歧的抓次中，双源融合在 **64.5%** 的分歧上胜过 HSReplay、在 **17.9%** 的分歧上胜过 Firestone，实现了稳定超越任一单源的帕累托改进。

---

## 八、浮窗刷新同步与多源对照审计日志

### 8.1 浮窗低延迟刷新与点击前驻留
- 前端状态轮询（[`frontend/src/App.tsx`](../frontend/src/App.tsx)）在竞技场选牌阶段自动从 `1000 ms` 提速至 **`200 ms`**，非选牌阶段自动恢复 `1000 ms`；
- 选牌实测执行器（[`arena_runner.py`](../packages/hpc-operator/src/hpc_operator/actuator/arena_runner.py)）对每手新出现的 3 张牌执行 **`min_overlay_dwell_sec = 0.90s`** 最小可见驻留守卫（可被 `Ctrl+Q` 即时打断），确保上方浮窗先清晰刷新出总分与各源分项后再触发点击。

### 8.2 三方评分对照日志（火石 / HSReplay / 网易盒子）
每次竞技场会话（含选牌实测与只读选牌助手）都会同时产出两类记录：
1. **运行日志摘要**：每一抓列出全部 3 张候选卡的总分与各源缩写（`火` = Firestone、`H` = HSReplay、`盒` = 网易盒子只读对照），若盒子与我方推荐不同或火石与 HSR 存在分歧，行尾直接标注 `[分歧: 盒子推#3...]`；
2. **结构化 JSONL 审计文件**：自动保存至运行时工作区 `logs/arena_draft_<YYYYMMDD_HHMMSS>.jsonl`（只读助手为 `arena_draft_advise_<stamp>.jsonl`），每行一抓，包含：
   - `phase` / `arena_mode` / `draft_source` / `provider_id` / `hero_class` / `pick_index`
   - `source_picks`：`{"ours": 0, "firestone": 0, "hsreplay": 0, "hsbox": 2, "hsbox_ai": 2}`
   - `disagreements`：`["hsbox!=ours"]` 或 `["firestone!=hsreplay"]`
   - `candidates`：3 张候选卡各自的 `final_score`、`base_score`、`curve_delta`、`synergy_delta`、`fit_notes`、`package_names_zh`，以及 `sources.firestone` / `sources.hsreplay` / `sources.hsbox` 完整明细字段。
