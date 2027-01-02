# Changelog

本文件记录 **HearthPilot-Client** 各版本的功能新增、问题修复、工程变更与破坏性变更。

> **生成方式与维护规范**
> - 提交信息遵循 Conventional Commits（`feat:` / `fix:` / `perf:` / `refactor:` / `docs:` / `test:` / `ci:` / `chore:`；破坏性变更使用 `!:` 或在提交正文中注明 `BREAKING CHANGE:`）。
> - 每次推送 `v*` 标签触发 [`.github/workflows/release.yml`](.github/workflows/release.yml) 时，CI 会自动运行 `python3 scripts/generate_changelog.py` 从上一个基准标签到当前版本生成分类 Release Notes，并附带 commit / Issue 链接与完整对比链接。
> - 本地预览或更新本文件可执行：
>   ```bash
>   # 预览即将发布的版本变更
>   python3 scripts/generate_changelog.py --tag v1.3.1 --to-ref HEAD
>   # 将指定版本写入 CHANGELOG.md（幂等更新）
>   python3 scripts/generate_changelog.py --tag v1.3.1 --to-ref HEAD --update-changelog CHANGELOG.md
>   # 从现有 Git 标签回填历史版本
>   python3 scripts/generate_changelog.py --backfill CHANGELOG.md --since-tag v1.0.0
>   ```

## v1.3.1 (2027-01-02)

### ✨ 新增功能（Added）
- **input,hud**: restore persistent one-click manual lock on control pill and match HUD ([`dc13f5c`](https://github.com/xingbofeng/HearthPilot-Client/commit/dc13f5c062a81b0258fac0d584ca261975d808d0))
- **release**: add categorized changelog generator and wire release workflow ([#50](https://github.com/xingbofeng/HearthPilot-Client/issues/50)) ([`34be3e9`](https://github.com/xingbofeng/HearthPilot-Client/commit/34be3e95456501b4037c89282f7fe225173b6be5))
- **input,hud**: add user-priority mouse yield, floating control pill, and instant handoff ([`cd617b5`](https://github.com/xingbofeng/HearthPilot-Client/commit/cd617b5c9089bf9c4a6be71ef9559a6d89bc79ad))

### 🐛 问题修复（Fixed）
- **tests**: compare restored torch threads against effective pre-call count ([`b6c73e1`](https://github.com/xingbofeng/HearthPilot-Client/commit/b6c73e140560c89e72abe3c276565d479063b345))
- **pilot,hsbox,ui**: cache V622 card table, guard torch probe & Decks.log preflight, harden HSBox force-restart ([`b472672`](https://github.com/xingbofeng/HearthPilot-Client/commit/b472672a167b089ea60e39b4b9922de177ce8bd9))
- **input**: pair user-priority active lifecycle inside worker try/finally ([`f0e7603`](https://github.com/xingbofeng/HearthPilot-Client/commit/f0e760308a0e1924d42eb4a3ee5304138f319d6d))
- **ui,hsbox**: restore force-restart HSBox action in ladder and arena cockpits ([`c38c458`](https://github.com/xingbofeng/HearthPilot-Client/commit/c38c458966547f4939eda798767ff919cf42211a))
- **pilot,resident**: unblock champion ensemble cold startup and lift CPU thread cap ([#51](https://github.com/xingbofeng/HearthPilot-Client/issues/51)) ([`00604e6`](https://github.com/xingbofeng/HearthPilot-Client/commit/00604e6accbfbe38b64006535111fc6f7794507c))
- **input,hud**: simplify user-priority to countdown-only, prevent pill bounce, and align copy ([`3ab1180`](https://github.com/xingbofeng/HearthPilot-Client/commit/3ab1180003893d8f83b119a7549605609829b3a8))

**Full Changelog**: [`v1.3.0...v1.3.1`](https://github.com/xingbofeng/HearthPilot-Client/compare/v1.3.0...v1.3.1)

## v1.3.0 (2026-12-30)

### ✨ 新增功能（Added）
- **windows,hud,replay,llm**: unify macOS-aligned overlay layout, opponent replay animations, HUD mulligan, one-click cold Battle.net launch & Windows stability fixes ([`742bd96`](https://github.com/xingbofeng/HearthPilot-Client/commit/742bd962eb0a60ded9b012a6ad6c0876603f53e0))
- **llm-config**: redesign single-column API form with auto model list and connectivity probe ([`5b17cc6`](https://github.com/xingbofeng/HearthPilot-Client/commit/5b17cc60434afabf4e5baa4db3fc5c6bf2d3df73))
- **tracker,desktop,sdk**: inject shuffled bombs/plagues into both deck piles, fix Arena deck binding, add macOS tray and SDK host updates ([`464365f`](https://github.com/xingbofeng/HearthPilot-Client/commit/464365f1f721e02feb0a826f97b8e070424ee53b))
- **tracker,replay,mcp**: add pure-log Deck Tracker HUD, battlefield replay, exclusive MCP takeover, and update bilingual README showcase ([`40bfb00`](https://github.com/xingbofeng/HearthPilot-Client/commit/40bfb009adb7b62b6a78169c55c89b93e615be61))

### 🐛 问题修复（Fixed）
- **tests**: import engine.agent via desktop sys.path for CI ([`f01ddec`](https://github.com/xingbofeng/HearthPilot-Client/commit/f01ddec6c6bceb353dacea09e4839d9b6cd3d0f2))
- **macos**: launch Hearthstone directly via Battle.net --exec=launch WTCG ([`276fb64`](https://github.com/xingbofeng/HearthPilot-Client/commit/276fb641d66cca4c8e976b94794e30e6130c88d0))

**Full Changelog**: [`v1.2.2...v1.3.0`](https://github.com/xingbofeng/HearthPilot-Client/compare/v1.2.2...v1.3.0)

## v1.2.2 (2026-12-28)

### ✨ 新增功能（Added）
- **decks,training**: add live deck preflight, deckstring model binding, auto-eval bind, and cockpit deck preview ([`c8658f6`](https://github.com/xingbofeng/HearthPilot-Client/commit/c8658f68a2013727cbc688714eeb20d7088db618))

### 🐛 问题修复（Fixed）
- **arena**: prevent drafting duplicates after picking Highlander cards ([`eb400c4`](https://github.com/xingbofeng/HearthPilot-Client/commit/eb400c4e187fb1d5450779ef4568d94d11e0ef0b))
- **operator**: prioritize rewind choices and bound action retries ([`bb29b91`](https://github.com/xingbofeng/HearthPilot-Client/commit/bb29b91a0dac821489024ec1e43953580531580c))

**Full Changelog**: [`v1.2.1...v1.2.2`](https://github.com/xingbofeng/HearthPilot-Client/compare/v1.2.1...v1.2.2)

## v1.2.1 (2026-12-27)

### 🐛 问题修复（Fixed）
- **operator,hsbox,samples**: fix disconnect relaunch, HSBox self-healing, Prepare option overwrite, and add clear-all recordings button ([`b937bde`](https://github.com/xingbofeng/HearthPilot-Client/commit/b937bde6d23e051b0f0236628fffd82098731b77))
- resolve issues [#41](https://github.com/xingbofeng/HearthPilot-Client/issues/41)-[#45](https://github.com/xingbofeng/HearthPilot-Client/issues/45) and Windows CI Path(None) failure ([`e7ecc89`](https://github.com/xingbofeng/HearthPilot-Client/commit/e7ecc89e7e0d3cb41773defeca01d26dbb08c0e5))

### 🔧 变更与维护（Changed）
- rename issue-numbered test files and functions to descriptive names ([`d3cf80b`](https://github.com/xingbofeng/HearthPilot-Client/commit/d3cf80b97899a126d5b0fa4dd27d4d78de8251aa))
- **ui,copy**: align Arena and operator labels with evaluation terminology ([`f3ef31f`](https://github.com/xingbofeng/HearthPilot-Client/commit/f3ef31f98cb1385702675691ebcc3b61c861c10b))

**Full Changelog**: [`v1.2.0...v1.2.1`](https://github.com/xingbofeng/HearthPilot-Client/compare/v1.2.0...v1.2.1)

## v1.2.0 (2026-12-24)

### ✨ 新增功能（Added）
- **arena,ui,dev,pilot**: unified preflight modals, HSBox hung recovery, local dev mode, and CI/bridge fixes ([`f99c65c`](https://github.com/xingbofeng/HearthPilot-Client/commit/f99c65c2e05052ba52b26b2f00438dfdb635a033))
- **pilot**: upgrade HearthPilot engine to official champion ensemble with MPS-safe bridge ([`f5a99f5`](https://github.com/xingbofeng/HearthPilot-Client/commit/f5a99f56baebd5552fe86b8fad897fbd32d39cf3))

### 🐛 问题修复（Fixed）
- **ci,hsbox**: fix smoke_runtime simulator key and macOS hung-box unit tests ([`3011228`](https://github.com/xingbofeng/HearthPilot-Client/commit/30112283df318eee326039f8b25a1bd9eca82e15))
- **ci**: pin HearthPilot V6 checkpoint download URL against upstream V7 release ([`b64325d`](https://github.com/xingbofeng/HearthPilot-Client/commit/b64325df89b9acab77a9a12dc99a056658341fdd))

**Full Changelog**: [`v1.1.0...v1.2.0`](https://github.com/xingbofeng/HearthPilot-Client/compare/v1.1.0...v1.2.0)

## v1.1.0 (2026-12-24)

### ✨ 新增功能（Added）
- **v1.1.0**: sample & hard-case library, compliance agreement gate, and Arena draft stability fixes ([`3c51fce`](https://github.com/xingbofeng/HearthPilot-Client/commit/3c51fcecb9eec8ddc3bf3dd598e11cd1f5b7ea68))
- **arena,operator,ui**: add Firestone+HSReplay multi-source Arena fusion, low-latency overlay, audit logs, and resilience fixes ([`c040ad2`](https://github.com/xingbofeng/HearthPilot-Client/commit/c040ad248d40909df47f08774ffa951b4ccad93a))

### 🐛 问题修复（Fixed）
- **operator,arena,ui**: single-drag Windows Prepare with deck retreat, zone_pos exec logs, and Arena lazy OCR pre-warm ([`e57ae6b`](https://github.com/xingbofeng/HearthPilot-Client/commit/e57ae6bf6cfeb92ce8314bda3df4e69c640896de))

### 🔧 变更与维护（Changed）
- **arena**: widen overlay dwell assertion margin against CI CPU jitter ([`ca2a243`](https://github.com/xingbofeng/HearthPilot-Client/commit/ca2a243dc939cfee31351e1617a1c00f1b7febbe))
- **macos**: use macos-latest arm64 runner to avoid macos-15 queue exhaustion ([`240dad4`](https://github.com/xingbofeng/HearthPilot-Client/commit/240dad4682cf84cda399cac905f56f1418b52f2e))

**Full Changelog**: [`v1.0.0...v1.1.0`](https://github.com/xingbofeng/HearthPilot-Client/compare/v1.0.0...v1.1.0)

## v1.0.0 (2026-12-23)

### 🐛 问题修复（Fixed）
- **operator,docs**: prevent consecutive discover deadlock in Box DOM mode and align evaluation-client positioning ([`6c338e8`](https://github.com/xingbofeng/HearthPilot-Client/commit/6c338e860477c36ac79d31f89c73e3b80564eaf6))
