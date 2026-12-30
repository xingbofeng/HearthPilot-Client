import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import test from 'node:test';
import { createRequire } from 'node:module';

const require = createRequire(import.meta.url);
const {
  computeMacTrayPresentation,
  buildMacTrayMenuTemplate,
  loadMacTrayTemplateIcon,
} = require('../../desktop/mac-tray.cjs');

test('macOS menu bar template icon files exist in both @1x (18x18) and @2x (36x36) Retina sizes', () => {
  const desktopDir = path.resolve(import.meta.dirname, '../../desktop');
  const p1x = path.join(desktopDir, 'trayTemplate.png');
  const p2x = path.join(desktopDir, 'trayTemplate@2x.png');
  assert.ok(fs.existsSync(p1x), 'trayTemplate.png missing');
  assert.ok(fs.existsSync(p2x), 'trayTemplate@2x.png missing');

  // PNG IHDR width/height big-endian bytes [16..24]
  const b1 = fs.readFileSync(p1x);
  const b2 = fs.readFileSync(p2x);
  assert.equal(b1.readUInt32BE(16), 18);
  assert.equal(b1.readUInt32BE(20), 18);
  assert.equal(b2.readUInt32BE(16), 36);
  assert.equal(b2.readUInt32BE(20), 36);

  let markedTemplate = false;
  const fakeNativeImage = {
    createFromPath: (p) => {
      assert.equal(p, p1x);
      return {
        isEmpty: () => false,
        setTemplateImage: (flag) => {
          markedTemplate = flag;
        },
      };
    },
  };
  loadMacTrayTemplateIcon(fakeNativeImage, desktopDir);
  assert.equal(markedTemplate, true);
});

test('computeMacTrayPresentation covers idle, ladder eval, advisor, arena draft, training, and tracker modes', () => {
  // 1) Idle in smart mode -> empty title (zero notch clutter), clean headline
  const idle = computeMacTrayPresentation(
    {
      running: false,
      starting: false,
      advising: false,
      in_game: false,
      games: 4,
      wins: 3,
      win_rate: 75,
      total_games: 20,
      total_wins: 14,
      total_win_rate: 70,
      strategy: { key: 'hearthpilot:邪DK', label: 'HearthPilot · 邪DK' },
      live_services: [{ key: 'hearthstone', ok: true }, { key: 'battlenet', ok: true }],
      permissions: { platform: 'darwin', accessibility: true, screen: true },
    },
    null,
    { macTrayTitleMode: 'smart' },
  );
  assert.equal(idle.mode, 'idle');
  assert.equal(idle.title, '');
  assert.match(idle.recordLine, /3 胜 1 负 \(75\.0%\)/);
  assert.match(idle.env.summaryLine, /炉石已运行.*战网在线.*权限完备/);

  // Always mode shows compact score when idle; icon_only hides title even when active
  const idleAlways = computeMacTrayPresentation(
    { running: false, games: 4, wins: 3 },
    null,
    { macTrayTitleMode: 'always' },
  );
  assert.equal(idleAlways.title, '3-1');

  // 2) Ladder evaluation on raw TAG_TURN=9 (player round 5) with stop-after-game armed
  const ladder = computeMacTrayPresentation(
    {
      running: true,
      in_game: true,
      games: 4,
      wins: 3,
      stop_after_game: true,
      match: { turn: 9, our_turn: true, mulligan: false },
      tracker: { in_game: true, my_class_zh: '死亡骑士', opp_class_zh: '圣骑士' },
    },
    {
      kind: 'match',
      plan: { winProb: 61.4, lethal: false, steps: ['打出 重生的翼手龙 -> 矛心哨卫'] },
    },
    { macTrayTitleMode: 'smart' },
  );
  assert.equal(ladder.mode, 'ladder_eval');
  assert.equal(ladder.title, '3-1 · T5⏹');
  assert.match(ladder.matchLine, /我方第 5 回合 · 死亡骑士 vs 圣骑士/);
  assert.match(ladder.recLine, /打出 重生的翼手龙.*61\.4%/);

  assert.equal(
    computeMacTrayPresentation(
      { running: true, in_game: true, games: 2, wins: 1, match: { turn: 5 } },
      null,
      { macTrayTitleMode: 'icon_only' },
    ).title,
    '',
  );

  // 3) Arena draft 14/30 with top card score
  const arenaDraft = computeMacTrayPresentation(
    {
      running: false,
      arena: { running: true, stage: 'card_pick', drafted_count: 14, hero_class_zh: '法师' },
    },
    {
      kind: 'arena',
      cards: [
        { slot: 1, name: '寒冰箭', score: 71.2 },
        { slot: 2, name: '烈焰风暴', score: 84.6 },
      ],
    },
  );
  assert.equal(arenaDraft.mode, 'arena');
  assert.equal(arenaDraft.title, '选牌 14/30');
  assert.match(arenaDraft.recLine, /#2 烈焰风暴 \(84\.6分\)/);

  // 4) Read-only AI advisor with lethal alert
  const advisor = computeMacTrayPresentation(
    { running: false, advising: true, in_game: true, match: { turn: 11 } },
    { kind: 'match', plan: { winProb: 99.9, lethal: true, steps: ['火球术 -> 敌方英雄'] } },
  );
  assert.equal(advisor.mode, 'advisor');
  assert.equal(advisor.title, 'AI建议 ⚡斩杀');

  // 5) Background self-play model training
  const training = computeMacTrayPresentation({
    running: false,
    training_running: true,
    training_brief: { status: 'running', percent: 46.2, round: 9, total_rounds: 20 },
  });
  assert.equal(training.mode, 'training');
  assert.equal(training.title, '训练 46%');
  assert.match(training.headline, /46% · 轮次 9\/20/);

  // 6) Standalone Deck Tracker in manual match
  const trackerOnly = computeMacTrayPresentation({
    running: false,
    tracker: {
      enabled: true,
      running: true,
      in_game: true,
      turn: 4,
      my_class_zh: '死亡骑士',
      opp_class_zh: '潜行者',
      mode_label: '标准天梯',
    },
  });
  assert.equal(trackerOnly.mode, 'tracker_ingame');
  assert.equal(trackerOnly.title, '记牌 死骑v贼');
});

test('buildMacTrayMenuTemplate exposes emergency stop, stop-after-game, tracker toggles, and navigation', () => {
  const calls = [];
  const noopActions = new Proxy(
    {},
    {
      get: (_t, prop) => (...args) => calls.push([prop, ...args]),
    },
  );

  // Active ladder match menu
  const activeMenu = buildMacTrayMenuTemplate({
    status: {
      running: true,
      in_game: true,
      stop_after_game: false,
      hotkey_label: 'Ctrl+Q',
      tracker: { enabled: true, unlocked: false, in_game: true },
      live_services: [{ key: 'hearthstone', ok: true }],
    },
    overlayData: null,
    prefs: { macTrayTitleMode: 'smart', macCloseToTray: true },
    mainWindowVisible: true,
    isDevMode: false,
    actions: noopActions,
  });

  const labels = activeMenu.template.map((i) => i.label).filter(Boolean);
  assert.ok(labels.some((l) => l.includes('紧急停止当前任务 (Ctrl+Q)')));
  assert.ok(labels.includes('打完本局后自动停止'));
  assert.ok(labels.includes('启用实时记牌器浮窗'));
  assert.ok(labels.includes('解锁记牌器浮窗拖拽位置'));
  assert.ok(labels.includes('隐藏主窗口到菜单栏'));
  assert.ok(!labels.includes('启动《炉石传说》客户端'));

  // Idle with Hearthstone stopped -> exposes launch Hearthstone + quick advisor/eval starters
  const idleMenu = buildMacTrayMenuTemplate({
    status: {
      running: false,
      advising: false,
      tracker: { enabled: false },
      live_services: [{ key: 'hearthstone', ok: false }],
    },
    overlayData: null,
    prefs: {},
    mainWindowVisible: false,
    isDevMode: true,
    actions: noopActions,
  });
  const idleLabels = idleMenu.template.map((i) => i.label).filter(Boolean);
  assert.ok(idleLabels.includes('▶ 开启只读 AI 建议浮窗'));
  assert.ok(idleLabels.includes('▶ 启动天梯实景评测'));
  assert.ok(idleLabels.includes('启动《炉石传说》客户端'));
  assert.ok(idleLabels.includes('重载 Python 引擎 (Dev)'));
});
