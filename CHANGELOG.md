# 更新日志

本文件记录 **HearthPilot-Client** 各版本的功能新增、问题修复、变更维护与破坏性变更。

> **生成方式与维护规范**
> - 提交信息遵循约定式提交规范（`feat:` / `fix:` / `perf:` / `refactor:` / `docs:` / `test:` / `ci:` / `chore:`；破坏性变更使用 `!:` 或在提交正文中注明 `BREAKING CHANGE:`），描述建议直接使用中文。
> - 每次推送 `v*` 标签触发 [`.github/workflows/release.yml`](.github/workflows/release.yml) 时，CI 会自动运行 `python3 scripts/generate_changelog.py` 从上一个基准标签到当前版本生成纯中文分类发布说明，并附带提交 / Issue 链接与完整对比链接。
> - 本地预览或更新本文件可执行：
>   ```bash
>   # 预览即将发布的版本变更
>   python3 scripts/generate_changelog.py --tag v1.3.1 --to-ref HEAD
>   # 将指定版本写入 CHANGELOG.md（幂等更新）
>   python3 scripts/generate_changelog.py --tag v1.3.1 --to-ref HEAD --update-changelog CHANGELOG.md
>   # 从现有 Git 标签回填历史版本
>   python3 scripts/generate_changelog.py --backfill CHANGELOG.md --since-tag v1.0.0
>   ```

## v1.3.1（2027-01-02）

### ✨ 新增功能
- **交互控制、浮窗**：在顶部悬浮控制胶囊与对局 HUD 新增常驻一键「锁定 / 解锁」持久手动模式（[`dc13f5c`](https://github.com/xingbofeng/HearthPilot-Client/commit/dc13f5c062a81b0258fac0d584ca261975d808d0)）
- **发布流程**：新增自动分类更新日志生成器并接入发版工作流 ([#50](https://github.com/xingbofeng/HearthPilot-Client/issues/50))（[`34be3e9`](https://github.com/xingbofeng/HearthPilot-Client/commit/34be3e95456501b4037c89282f7fe225173b6be5)）
- **交互控制、浮窗**：新增用户优先防抢鼠礼让模式、全局悬浮控制胶囊与快捷交回控制权（[`cd617b5`](https://github.com/xingbofeng/HearthPilot-Client/commit/cd617b5c9089bf9c4a6be71ef9559a6d89bc79ad)）

### 🐛 问题修复
- **测试**：校准 PyTorch 线程恢复单测，改用生效前实际线程数断言（[`b6c73e1`](https://github.com/xingbofeng/HearthPilot-Client/commit/b6c73e140560c89e72abe3c276565d479063b345)）
- **推理引擎、炉石盒子、界面**：新增 V622 卡牌特征表二级共享缓存，加固 PyTorch 探测、Decks.log 预检与炉石盒子强制重启（[`b472672`](https://github.com/xingbofeng/HearthPilot-Client/commit/b472672a167b089ea60e39b4b9922de177ce8bd9)）
- **交互控制**：将用户优先模式启停生命周期收口至自动化工作线程 try/finally，修复单测状态泄漏（[`f0e7603`](https://github.com/xingbofeng/HearthPilot-Client/commit/f0e760308a0e1924d42eb4a3ee5304138f319d6d)）
- **界面、炉石盒子**：在天梯与竞技场面板恢复 Windows「强制重启盒子」入口（[`c38c458`](https://github.com/xingbofeng/HearthPilot-Client/commit/c38c458966547f4939eda798767ff919cf42211a)）
- **推理引擎、常驻守护**：解除官方冠军集成模型 CPU 单核硬限并拆分冷启动锁，修复进局无反应与守护误杀 ([#51](https://github.com/xingbofeng/HearthPilot-Client/issues/51))（[`00604e6`](https://github.com/xingbofeng/HearthPilot-Client/commit/00604e6accbfbe38b64006535111fc6f7794507c)）
- **交互控制、浮窗**：精简用户优先礼让为纯空闲倒计时自动恢复，修复胶囊点击弹回主界面并统一文案（[`3ab1180`](https://github.com/xingbofeng/HearthPilot-Client/commit/3ab1180003893d8f83b119a7549605609829b3a8)）

### 🔧 变更与维护
- **更新日志**：更新 v1.3.1 版本的更新日志（[`4769849`](https://github.com/xingbofeng/HearthPilot-Client/commit/4769849fe0d170e0ecd8cca78ba41a7685b3bcc9)）

**完整对比**：[`v1.3.0...v1.3.1`](https://github.com/xingbofeng/HearthPilot-Client/compare/v1.3.0...v1.3.1)

## v1.3.0（2026-12-30）

### ✨ 新增功能
- **Windows、浮窗、牌桌回放、大模型**：统一 Windows 与 macOS 浮窗布局，新增对手回合牌桌回放动画、HUD 换牌提示与一键冷启战网（[`742bd96`](https://github.com/xingbofeng/HearthPilot-Client/commit/742bd962eb0a60ded9b012a6ad6c0876603f53e0)）
- **大模型配置**：重构大模型 API 配置为单列形态，支持自动拉取模型列表与连通性探测（[`5b17cc6`](https://github.com/xingbofeng/HearthPilot-Client/commit/5b17cc60434afabf4e5baa4db3fc5c6bf2d3df73)）
- **记牌器、桌面端、SDK**：支持洗入双方牌库的炸弹/疫病实时追踪，修复竞技场卡组绑定，新增 macOS 菜单栏状态栏与 SDK 宿主更新（[`464365f`](https://github.com/xingbofeng/HearthPilot-Client/commit/464365f1f721e02feb0a826f97b8e070424ee53b)）
- **记牌器、牌桌回放、MCP**：新增纯日志双侧记牌器 HUD、俯视牌桌实战回放与 MCP 单选独占接管，并更新双语说明文档（[`40bfb00`](https://github.com/xingbofeng/HearthPilot-Client/commit/40bfb009adb7b62b6a78169c55c89b93e615be61)）

### 🐛 问题修复
- **测试**：修复 CI 环境下通过 desktop sys.path 导入 engine.agent 的路径问题（[`f01ddec`](https://github.com/xingbofeng/HearthPilot-Client/commit/f01ddec6c6bceb353dacea09e4839d9b6cd3d0f2)）
- **macOS**：macOS 改为通过战网 --exec=launch WTCG 直接启动炉石传说客户端（[`276fb64`](https://github.com/xingbofeng/HearthPilot-Client/commit/276fb641d66cca4c8e976b94794e30e6130c88d0)）

**完整对比**：[`v1.2.2...v1.3.0`](https://github.com/xingbofeng/HearthPilot-Client/compare/v1.2.2...v1.3.0)

## v1.2.2（2026-12-28）

### ✨ 新增功能
- **套牌、模型训练**：新增实盘套牌预检、卡组代码模型绑定、训练完成自动绑定与工作台套牌预览（[`c8658f6`](https://github.com/xingbofeng/HearthPilot-Client/commit/c8658f68a2013727cbc688714eeb20d7088db618)）

### 🐛 问题修复
- **竞技场**：修复竞技场 AI 选入宇宙牌后仍会拿重复单卡的问题（[`eb400c4`](https://github.com/xingbofeng/HearthPilot-Client/commit/eb400c4e187fb1d5450779ef4568d94d11e0ef0b)）
- **操作层**：优化回溯选项优先级并限制动作重试次数（[`bb29b91`](https://github.com/xingbofeng/HearthPilot-Client/commit/bb29b91a0dac821489024ec1e43953580531580c)）

**完整对比**：[`v1.2.1...v1.2.2`](https://github.com/xingbofeng/HearthPilot-Client/compare/v1.2.1...v1.2.2)

## v1.2.1（2026-12-27）

### 🐛 问题修复
- **操作层、炉石盒子、复盘库**：修复断线重拉起、炉石盒子自愈与准备阶段选项覆盖问题，复盘库新增一键清理全部功能（[`b937bde`](https://github.com/xingbofeng/HearthPilot-Client/commit/b937bde6d23e051b0f0236628fffd82098731b77)）
- 修复 [#41](https://github.com/xingbofeng/HearthPilot-Client/issues/41)-[#45](https://github.com/xingbofeng/HearthPilot-Client/issues/45) 问题及 Windows CI 下 Path(None) 异常（[`e7ecc89`](https://github.com/xingbofeng/HearthPilot-Client/commit/e7ecc89e7e0d3cb41773defeca01d26dbb08c0e5)）

### 🔧 变更与维护
- 将按 Issue 编号命名的测试文件与用例重命名为语义化名称（[`d3cf80b`](https://github.com/xingbofeng/HearthPilot-Client/commit/d3cf80b97899a126d5b0fa4dd27d4d78de8251aa)）
- **界面、文案**：统一竞技场与操作层界面文案为评测术语（[`f3ef31f`](https://github.com/xingbofeng/HearthPilot-Client/commit/f3ef31f98cb1385702675691ebcc3b61c861c10b)）

**完整对比**：[`v1.2.0...v1.2.1`](https://github.com/xingbofeng/HearthPilot-Client/compare/v1.2.0...v1.2.1)

## v1.2.0（2026-12-24）

### ✨ 新增功能
- **竞技场、界面、开发模式、推理引擎**：统一启动预检弹窗，新增炉石盒子假死自愈、本地开发模式与 CI/桥接修复（[`f99c65c`](https://github.com/xingbofeng/HearthPilot-Client/commit/f99c65c2e05052ba52b26b2f00438dfdb635a033)）
- **推理引擎**：升级 HearthPilot 推理引擎为官方冠军集成模型，并加入 MPS 安全传输桥接（[`f5a99f5`](https://github.com/xingbofeng/HearthPilot-Client/commit/f5a99f56baebd5552fe86b8fad897fbd32d39cf3)）

### 🐛 问题修复
- **CI、炉石盒子**：修复 smoke_runtime 模拟器键名与 macOS 盒子假死单测（[`3011228`](https://github.com/xingbofeng/HearthPilot-Client/commit/30112283df318eee326039f8b25a1bd9eca82e15)）
- **CI**：固定 HearthPilot V6 权重下载链接，避免受上游 V7 发布影响（[`b64325d`](https://github.com/xingbofeng/HearthPilot-Client/commit/b64325df89b9acab77a9a12dc99a056658341fdd)）

**完整对比**：[`v1.1.0...v1.2.0`](https://github.com/xingbofeng/HearthPilot-Client/compare/v1.1.0...v1.2.0)

## v1.1.0（2026-12-24）

### ✨ 新增功能
- **核心功能**：新增全通道样本与复盘库、首次启动合规承诺弹窗及竞技场选牌稳定性修复（[`3c51fce`](https://github.com/xingbofeng/HearthPilot-Client/commit/3c51fcecb9eec8ddc3bf3dd598e11cd1f5b7ea68)）
- **竞技场、操作层、界面**：新增 Firestone + HSReplay 多源加权竞技场融合评分、低延迟浮窗、审计日志与容错修复（[`c040ad2`](https://github.com/xingbofeng/HearthPilot-Client/commit/c040ad248d40909df47f08774ffa951b4ccad93a)）

### 🐛 问题修复
- **操作层、竞技场、界面**：优化 Windows 准备阶段单次拖拽与退回卡组，补充 zone_pos 执行日志与竞技场延迟预热 OCR（[`e57ae6b`](https://github.com/xingbofeng/HearthPilot-Client/commit/e57ae6bf6cfeb92ce8314bda3df4e69c640896de)）

### 🔧 变更与维护
- **竞技场**：放宽竞技场浮窗停留断言容差以适配 CI CPU 抖动（[`ca2a243`](https://github.com/xingbofeng/HearthPilot-Client/commit/ca2a243dc939cfee31351e1617a1c00f1b7febbe)）
- **macOS**：macOS CI 切换至 macos-latest arm64 运行器以规避 macos-15 队列积压（[`240dad4`](https://github.com/xingbofeng/HearthPilot-Client/commit/240dad4682cf84cda399cac905f56f1418b52f2e)）

**完整对比**：[`v1.0.0...v1.1.0`](https://github.com/xingbofeng/HearthPilot-Client/compare/v1.0.0...v1.1.0)

## v1.0.0（2026-12-23）

### 🐛 问题修复
- **操作层、文档**：修复盒子 DOM 模式下连续发现死锁问题并对齐评测客户端定位说明（[`6c338e8`](https://github.com/xingbofeng/HearthPilot-Client/commit/6c338e860477c36ac79d31f89c73e3b80564eaf6)）
