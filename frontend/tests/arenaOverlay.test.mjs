import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import test from 'node:test';
import * as views from '../src/matchView.ts';

const desktop = createRequire(import.meta.url)('../../desktop/match-overlay.cjs');
const window = { x: 120, y: 80, width: 1280, height: 800 };
const cards = [
  { slot: 2, name_zh: '血沼迅猛龙', base_winrate: null, final_score: 45, chosen: false },
  { slot: 0, name_zh: '小精灵', base_winrate: 48.1, final_score: 49, chosen: false },
  { slot: 1, name_zh: '火球术', base_winrate: 56.4, final_score: 65, chosen: true },
];
const arena = { running: true, draft_overlay: { phase: 'CARD_PICK', window, cards } };
const ladder = {
  running: true, in_game: true, strategy: { key: 'rule:tempo' },
  match: { id: 'ladder', window },
};

test('draft overlay maps each score to the left, middle and right slots', () => {
  const view = views.overlayView?.({ arena }, []);
  assert.equal(view?.kind, 'arena');
  assert.deepEqual(view.cards.map(card => [card.slot, card.base_winrate, card.chosen]), [
    [0, 48.1, false], [1, 56.4, true], [2, null, false],
  ]);
});

test('draft overlay preserves per-source scores alongside weighted total score', () => {
  const multiCards = [
    {
      slot: 0,
      name_zh: '火球术',
      base_winrate: 56.4,
      final_score: 82.4,
      chosen: true,
      source_scores: [
        { key: 'firestone', label: 'Firestone', short_label: '火石', score: 83.8, win_rate: 58.2, weight: 0.65, active: true },
        { key: 'hsreplay', label: 'HSReplay', short_label: 'HSR', score: 79.9, win_rate: 55.9, weight: 0.35, active: true },
      ],
    },
    {
      slot: 1,
      name_zh: '小精灵',
      base_winrate: 48.1,
      final_score: 49.0,
      chosen: false,
      source_scores: [
        { key: 'firestone', label: 'Firestone', short_label: '火石', score: 49.5, win_rate: 50.1, weight: 0.65, active: true },
        { key: 'hsreplay', label: 'HSReplay', short_label: 'HSR', score: 48.0, win_rate: 47.6, weight: 0.35, active: true },
      ],
    },
  ];
  const view = views.overlayView?.({
    arena: {
      running: true,
      draft_source: 'fusion',
      auto_battle: true,
      draft_overlay: { phase: 'CARD_PICK', window, cards: multiCards },
    },
  }, []);
  assert.equal(view?.kind, 'arena');
  assert.equal(view.dockRight, false);
  assert.equal(view.cards[0].final_score, 82.4);
  assert.deepEqual(
    view.cards[0].source_scores?.map((s) => [s.key, s.short_label, s.score, s.active]),
    [['firestone', '火石', 83.8, true], ['hsreplay', 'HSR', 79.9, true]],
  );
});

test('draft overlay is hidden without a foreground game or a confirmed draft', () => {
  assert.equal(views.overlayView?.({ arena: { ...arena, draft_overlay: null } }, []), null);
  assert.equal(views.overlayView?.({ arena: { ...arena, draft_overlay: { ...arena.draft_overlay, window: null } } }, []), null);
});

test('the regular match still uses its existing overlay during ladder play', () => {
  assert.equal(views.overlayView?.(ladder, [])?.id, 'ladder');
});

test('arena overlay follows the client on a non-16:9 window with aligned HdtArenaHelper slot centers', () => {
  const bounds = desktop.arenaOverlayLayout?.(window, 'CARD_PICK');
  assert.equal(bounds?.x, 120);
  assert.equal(bounds.width, 1280);
  assert.ok(bounds.y > window.y + Math.round(window.height * 0.45));
  assert.ok(bounds.y < window.y + Math.round(window.height * 0.65));
  assert.equal(bounds.maxHeight, 880 - bounds.y);
  assert.equal(bounds.slotCenters?.length, 3);
  assert.ok(bounds.slotCenters[0] < bounds.slotCenters[1] && bounds.slotCenters[1] < bounds.slotCenters[2]);
  assert.ok(bounds.plaqueWidth >= 128 && bounds.plaqueWidth <= 184);
});

test('legendary package scores sit right below the legendary cards inside the client window', () => {
  const hero = desktop.arenaOverlayLayout?.(window, 'HERO_PICK');
  const standard = desktop.arenaOverlayLayout?.(window, 'CARD_PICK');
  const legendary = desktop.arenaOverlayLayout?.(window, 'LEGENDARY_PACKAGE_PICK');
  assert.ok(hero?.y < standard?.y);
  assert.ok(legendary?.y > standard?.y);
  assert.ok(legendary.y + legendary.maxHeight <= window.y + window.height);
});

test('idle Arena draft shows the sidebar without scores', () => {
  const view = views.overlayView({
    arena: { running: false, drafted_count: 9, draft_overlay: { phase: 'CARD_PICK', window, cards } },
  }, []);
  assert.equal(view?.kind, 'arena');
  assert.equal(view.active, false);
  assert.equal(view.draftedCount, 9);
  assert.deepEqual(view.cards, []);
});

test('Ctrl+Q leaves a restart hint when the game remains on the draft', () => {
  const view = views.overlayView({ arena: { ...arena, running: false, stopped_reason: 'user_cancel' } }, []);
  assert.equal(view?.stopped, true);
  assert.equal(view.active, false);
  assert.deepEqual(view.cards, []);
});

test('a running draft keeps the sidebar while the next cards are turning over', () => {
  const view = views.overlayView({
    arena: { ...arena, draft_overlay: { phase: 'CARD_PICK', window, cards: [] } },
  }, []);
  assert.equal(view?.kind, 'arena');
  assert.equal(view.active, true);
  assert.deepEqual(view.cards, []);
});

test('an active ladder match takes precedence over an idle Arena hint', () => {
  const view = views.overlayView({ ...ladder, arena: { ...arena, running: false } }, []);
  assert.equal(view?.kind, 'match');
});

test('ticket gate shows an in-game entry hint and suppresses old draft scores', () => {
  const view = views.overlayView({
    arena: { ...arena, running: false, stopped_reason: 'awaiting_ticket_confirm',
      draft_overlay: { phase: 'TICKET_ENTRY', window, cards } },
  }, []);
  assert.equal(view?.entryRequired, true);
  assert.deepEqual(view.cards, []);
});

test('manual ticket waiting has an entry hint while the session and Ctrl+Q remain active', () => {
  const view = views.overlayView({
    arena: { ...arena, stage: 'awaiting_manual_entry',
      draft_overlay: { phase: 'TICKET_ENTRY', window, cards } },
  }, []);
  assert.equal(view?.active, true);
  assert.equal(view.entryRequired, true);
  assert.equal(view.hotkey, 'Ctrl+Q');
  assert.deepEqual(view.cards, []);
});

test('arena sidebar margins and width match ladder darwinSidebarLayout pixel-for-pixel', () => {
  for (const rect of [
    { x: 120, y: 80, width: 1280, height: 800 },
    { x: 0, y: 0, width: 1512, height: 982 },
    { x: 40, y: 30, width: 1024, height: 768 },
  ]) {
    const ladderRect = desktop.darwinSidebarLayout(rect, false);
    const arenaSide = desktop.arenaSidebarLayout(rect, { win32: false, dockRight: false });
    assert.equal(rect.x + arenaSide.left, ladderRect.x);
    assert.equal(rect.y + arenaSide.top, ladderRect.y);
    assert.equal(arenaSide.width, ladderRect.width);
    assert.equal(arenaSide.maxHeight, ladderRect.maxHeight);
  }
});

test('arena sidebar populates header meta, operation rows and draft event rows like ladder', () => {
  const logs = [
    { level: 'SYS', t: '20:51:04', msg: '[竞技场] 启动自动选牌（模式：普通竞技场，选牌源：HSReplay 公开数据，选完开打：否（仅选完30张））' },
    { level: 'SYS', t: '20:51:04', msg: '[竞技场] 公开竞技场胜率库已就绪：1182 张当期卡牌、127 组传说组合包（cache）。' },
    { level: 'INFO', t: '20:51:05', msg: '[执行][竞技场] 主菜单点击「竞技模式」 (961, 484)' },
    { level: 'INFO', t: '20:51:12', msg: '[策略推荐][竞技场] CARD_PICK 第 4 抓： [1]小精灵(49.0) | ★[2]火球术(65.0) | [3]血沼迅猛龙(45.0) → 推荐「火球术」（高胜率解牌）' },
    { level: 'INFO', t: '20:51:13', msg: '[执行][竞技场] 点击第 2 号位「火球术」(845, 460)' },
  ];
  const view = views.overlayView({
    arena: {
      ...arena,
      arena_mode: 'normal',
      hero_class_zh: '法师',
      drafted_count: 3,
      advising_only: false,
    },
  }, logs);
  assert.equal(view?.kind, 'arena');
  assert.equal(view.automatic, true);
  assert.equal(view.standby, false);
  assert.equal(view.deck, '竞技场 · 法师');
  assert.equal(view.phaseLabel, '三选一');
  assert.equal(view.draftedCount, 3);
  assert.deepEqual(view.operations, [
    { time: '20:51:05', action: '点击「竞技模式」', result: '成功' },
    { time: '20:51:13', action: '选择 #2「火球术」', result: '执行中' },
  ]);
  assert.deepEqual(view.events, [
    { time: '20:51:04', text: '胜率库就绪（1182卡/127包）' },
    { time: '20:51:12', text: '第 4 抓推荐：火球术' },
  ]);
});

test('arena sidebar confirms clicking 竞技模式 when entering awaiting_manual_entry', () => {
  const logs = [
    { level: 'SYS', t: '01:25:48', msg: '[竞技场] 启动自动选牌（模式：普通竞技场）' },
    { level: 'INFO', t: '01:25:49', msg: '[执行][竞技场] 启动画面点击「点击开始」(948, 877)' },
    { level: 'INFO', t: '01:25:51', msg: '[操作确认][竞技场] 已通过启动画面' },
    { level: 'INFO', t: '01:25:51', msg: '[执行][竞技场] 主菜单点击「竞技模式」(961, 484)' },
    { level: 'INFO', t: '01:25:54', msg: '[操作确认][竞技场] 已进入竞技场界面' },
    { level: 'SYS', t: '01:25:54', msg: '[竞技场] 等待手动入场。确认进入选牌画面后自动继续，Ctrl+Q 可停止等待。' },
  ];
  const view = views.overlayView({
    arena: {
      ...arena,
      running: true,
      stage: 'awaiting_manual_entry',
      advising_only: false,
      draft_overlay: { phase: 'TICKET_ENTRY', window, cards: [] },
    },
  }, logs);
  assert.equal(view?.kind, 'arena');
  assert.equal(view.phaseLabel, '待入场');
  assert.deepEqual(view.operations, [
    { time: '01:25:49', action: '点击「点击开始」', result: '成功' },
    { time: '01:25:51', action: '点击「竞技模式」', result: '成功' },
  ]);
});

test('arena post-draft phases (READY_UP / MATCHING / POST_GAME / REWARDS) keep sidebar visible with stopAfterGame', () => {
  for (const [phase, expectedLabel] of [
    ['READY_UP', '备战就绪'],
    ['MATCHING', '匹配对手'],
    ['POST_GAME', '对局结算'],
    ['REWARDS', '领取奖励'],
  ]) {
    const view = views.overlayView({
      arena: {
        ...arena,
        running: true,
        advising_only: false,
        stop_after_game: phase === 'POST_GAME',
        draft_overlay: { phase, window, cards: [] },
      },
    }, []);
    assert.equal(view?.kind, 'arena');
    assert.equal(view.phaseLabel, expectedLabel);
    assert.equal(view.stopAfterGame, phase === 'POST_GAME');
  }
});

test('live Arena combat with HSBox DOM routes to match overlay, docks left like macOS, shows box winrate, and ignores draft logs', () => {
  const logs = [
    { level: 'INFO', t: '11:00:01', msg: '[策略推荐][竞技场] CARD_PICK 第 30 抓：★[1]火球术(65.0) → 推荐「火球术」' },
    { level: 'INFO', t: '11:00:10', msg: '[执行][竞技场] 点击「开始」进入第 1 局竞技场匹配 (1050, 885)' },
    { level: 'SYS', t: '11:00:32', msg: '[SYS] 本局算法：炉石盒子' },
    { level: 'INFO', t: '11:00:45', msg: '[推荐] 打出 2 号位随从' },
    { level: 'EXEC', t: '11:00:46', msg: '[执行] 打出 2 号位随从' },
  ];
  const view = views.overlayView({
    running: false,
    in_game: true,
    strategy: { key: 'hearthpilot:zhuchude', label: '主厨德' },
    box_dom: { enabled: true },
    concede_detect: { enabled: false, threshold: 10, rounds: 3, rate: 64.2, streak: 0, checked_turn: 3, triggered: false },
    arena: {
      running: true,
      stage: 'battling',
      hero_class_zh: '法师',
      combat_strategy: 'hsbox',
      stop_after_game: true,
      advising_only: false,
      draft_overlay: null,
    },
    match: {
      id: 'arena:3',
      arena: true,
      mulligan: false,
      turn: 3,
      our_turn: true,
      combat_strategy: 'hsbox',
      stop_after_game: true,
      window,
    },
  }, logs);
  assert.equal(view?.kind, 'match');
  assert.equal(view.arena, true);
  assert.equal(view.stopAfterGame, true);
  assert.equal(view.dockRight, false);
  assert.equal(view.deck, '竞技场 · 法师 · 盒子 DOM');
  assert.equal(view.plan.winProb, 64.2);
  assert.deepEqual(view.plan.steps, ['打出 2 号位随从']);
  assert.deepEqual(view.operations, [{ time: '11:00:46', action: '打出 2 号位随从', result: '执行中' }]);
});

test('Windows Arena overlay places sidebar outside Hearthstone frame matching ladder, while keeping card plaques aligned inside client', () => {
  const monitor = {
    bounds: { x: 0, y: 0, width: 2560, height: 1440 },
    workArea: { x: 0, y: 0, width: 2560, height: 1400 },
  };
  const client = { x: 600, y: 300, width: 1280, height: 720 };
  const frame = { x: 592, y: 266, width: 1296, height: 762 };
  const ladderSide = desktop.windowsOverlayLayout(client, frame, monitor, [monitor], true);
  assert.equal(ladderSide.x, 1896); // right(frame) + 8, completely outside Hearthstone

  // 1) Standby / entering (no cards): overlay window shrinks strictly to outside sidebar, zero overlap over Hearthstone
  const standbyLayout = desktop.windowsArenaOverlayLayout(client, frame, monitor, [monitor], true, 'ENTERING', false);
  assert.equal(standbyLayout.sidebarOnly, true);
  assert.equal(standbyLayout.x, ladderSide.x);
  assert.equal(standbyLayout.y, ladderSide.y);
  assert.equal(standbyLayout.width, ladderSide.width);
  assert.equal(standbyLayout.sidebar.left, 0);
  assert.equal(standbyLayout.sidebar.top, 0);

  // 2) Active 3-card draft (with cards): sidebar stays at exact same outside screen coord, plaques float ABOVE cards to avoid HSBox overlap
  const draftLayout = desktop.windowsArenaOverlayLayout(client, frame, monitor, [monitor], true, 'CARD_PICK', true);
  const rawScores = desktop.arenaOverlayLayout(client, 'CARD_PICK', { aboveCards: true });
  assert.equal(draftLayout.sidebarOnly, false);
  assert.equal(draftLayout.x + draftLayout.sidebar.left, ladderSide.x);
  assert.equal(draftLayout.y + draftLayout.sidebar.top, ladderSide.y);
  assert.equal(draftLayout.sidebar.width, ladderSide.width);
  assert.ok(rawScores.y < client.y + Math.round(client.height * 0.2), 'Windows draft plaques must sit above the 3 cards');
  assert.deepEqual(
    draftLayout.draftLayout.slotCenters.map((cx) => draftLayout.x + cx),
    rawScores.slotCenters.map((cx) => client.x + cx),
  );
  assert.equal(draftLayout.y + draftLayout.draftLayout.top, rawScores.y);

  // 2b) Between picks during active CARD_PICK (cards temporarily empty): window bounds stay steady (no resize flicker!)
  const transitionLayout = desktop.windowsArenaOverlayLayout(client, frame, monitor, [monitor], true, 'CARD_PICK', false);
  assert.equal(transitionLayout.sidebarOnly, false);
  assert.equal(transitionLayout.x, draftLayout.x);
  assert.equal(transitionLayout.width, draftLayout.width);

  // 3) Window near right edge -> sidebar moves outside LEFT of frame, plaques STILL align inside client!
  const rightEdgeClient = { x: 1200, y: 300, width: 1280, height: 720 };
  const rightEdgeFrame = { x: 1192, y: 266, width: 1296, height: 762 };
  const leftSide = desktop.windowsOverlayLayout(rightEdgeClient, rightEdgeFrame, monitor, [monitor], true);
  assert.ok(leftSide.x + leftSide.width <= rightEdgeFrame.x);
  const leftDraft = desktop.windowsArenaOverlayLayout(rightEdgeClient, rightEdgeFrame, monitor, [monitor], true, 'CARD_PICK', true);
  const rightScores = desktop.arenaOverlayLayout(rightEdgeClient, 'CARD_PICK', { aboveCards: true });
  assert.equal(leftDraft.x + leftDraft.sidebar.left, leftSide.x);
  assert.deepEqual(
    leftDraft.draftLayout.slotCenters.map((cx) => leftDraft.x + cx),
    rightScores.slotCenters.map((cx) => rightEdgeClient.x + cx),
  );
});

test('arena reward parcel sweep and post-game dismissal rows never falsely show 未确认 / 重试', () => {
  const logs = [
    { level: 'SYS', t: '16:01:15', msg: '[竞技场] 启动选牌与对局实测（模式：普通竞技场）' },
    { level: 'INFO', t: '16:28:03', msg: '[执行][竞技场] 本轮竞技场结束，点击中央宝箱开启奖励 (960, 540)' },
    { level: 'INFO', t: '16:28:06', msg: '[执行][竞技场] 点击开启未翻开的奖励包 (960, 315)' },
    { level: 'INFO', t: '16:28:09', msg: '[执行][竞技场] 点击开启未翻开的奖励包 (640, 710)' },
    { level: 'INFO', t: '16:28:12', msg: '[执行][竞技场] 点击开启左下奖励包 (640, 710)' },
    { level: 'INFO', t: '16:28:15', msg: '[执行][竞技场] 本轮竞技场结束，点击「完成/领取」结束领奖 (933, 495)' },
    { level: 'INFO', t: '16:28:17', msg: '[操作确认][竞技场] 奖励已结算，本轮竞技场已结束' },
  ];
  const view = views.overlayView({
    arena: {
      ...arena,
      running: true,
      stage: 'rewards',
      advising_only: false,
      draft_overlay: { phase: 'REWARDS', window, cards: [] },
    },
  }, logs);
  assert.equal(view?.kind, 'arena');
  assert.ok(view.operations.every((op) => !op.action.startsWith('重试 · ')), `unexpected retry badge: ${JSON.stringify(view.operations)}`);
  assert.ok(view.operations.every((op) => op.result === '成功'), `expected all confirmed: ${JSON.stringify(view.operations)}`);

  // Real duplicate click on a card pick STILL marks 未确认 + 重试 ·
  const retryLogs = [
    { level: 'SYS', t: '16:01:15', msg: '[竞技场] 启动选牌实测（模式：普通竞技场）' },
    { level: 'INFO', t: '16:02:01', msg: '[执行][竞技场] 点击第 2 号位「火球术」(845, 460)' },
    { level: 'INFO', t: '16:02:05', msg: '[执行][竞技场] 点击第 2 号位「火球术」(845, 460)' },
  ];
  const retryView = views.overlayView({
    arena: { ...arena, running: true, advising_only: false },
  }, retryLogs);
  assert.deepEqual(retryView.operations, [
    { time: '16:02:01', action: '选择 #2「火球术」', result: '未确认' },
    { time: '16:02:05', action: '重试 · 选择 #2「火球术」', result: '执行中' },
  ]);
});



