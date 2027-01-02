import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import test from 'node:test';
import {
  arenaDraftSourceLabel,
  arenaDraftSourceShortLabel,
  buildEnvironmentStatusChips,
  evaluateArenaBoxPreflight,
  evaluateLadderBoxPreflight,
} from '../src/utils/arenaLaunch.ts';

test('Windows battle launch with Firestone prompts box modal when box is stopped', () => {
  const res = evaluateArenaBoxPreflight({
    intent: 'battle',
    draftSource: 'firestone',
    isWin: true,
    boxStatus: { running: false, cdp_ready: false },
  });
  assert.equal(res.requiresBox, true);
  assert.equal(res.ready, false);
  assert.equal(res.canFallbackDraftOnly, true);
  assert.equal(res.title, '需要先启动网易炉石盒子');
  assert.match(res.description, /Firestone/);
  assert.match(res.description, /网易炉石盒子 DOM/);
  assert.equal(res.primaryActionLabel, '一键启动盒子并开始');
  assert.equal(res.statusRows.length, 2);
});

test('Windows battle launch prompts DOM restart when box runs without CDP', () => {
  const res = evaluateArenaBoxPreflight({
    intent: 'battle',
    draftSource: 'fusion',
    isWin: true,
    boxStatus: { running: true, cdp_ready: false },
  });
  assert.equal(res.requiresBox, true);
  assert.equal(res.boxRunning, true);
  assert.equal(res.cdpReady, false);
  assert.equal(res.ready, false);
  assert.equal(res.canFallbackDraftOnly, true);
  assert.equal(res.title, '需要开启炉石盒子 DOM 通道');
  assert.equal(res.primaryActionLabel, '重启盒子开启 DOM 并开始');
});

test('Windows battle launch passes preflight immediately when box and DOM are ready', () => {
  const res = evaluateArenaBoxPreflight({
    intent: 'battle',
    draftSource: 'firestone',
    isWin: true,
    boxStatus: { running: true, cdp_ready: true },
  });
  assert.equal(res.requiresBox, true);
  assert.equal(res.ready, true);
});

test('Windows draft-only and advisor with Firestone never require HSBox', () => {
  for (const intent of ['draft', 'advisor']) {
    const res = evaluateArenaBoxPreflight({
      intent,
      draftSource: 'firestone',
      isWin: true,
      boxStatus: { running: false, cdp_ready: false },
    });
    assert.equal(res.requiresBox, false);
    assert.equal(res.ready, true);
  }
});

test('Windows hsbox draft source requires box even for draft-only without draft-only fallback', () => {
  const res = evaluateArenaBoxPreflight({
    intent: 'draft',
    draftSource: 'hsbox',
    isWin: true,
    boxStatus: { running: false, cdp_ready: false },
  });
  assert.equal(res.requiresBox, true);
  assert.equal(res.ready, false);
  assert.equal(res.canFallbackDraftOnly, false);
});

test('macOS launches never require Windows HSBox', () => {
  const res = evaluateArenaBoxPreflight({
    intent: 'draft',
    draftSource: 'fusion',
    isWin: false,
    boxStatus: { running: false, cdp_ready: false },
  });
  assert.equal(res.requiresBox, false);
  assert.equal(res.ready, true);
});

test('Ladder DOM mode requires both box running and CDP ready', () => {
  const stopped = evaluateLadderBoxPreflight({
    decisionMode: 'box_dom',
    isWin: true,
    boxStatus: { running: false, cdp_ready: false },
  });
  assert.equal(stopped.requiresBox, true);
  assert.equal(stopped.requiresDom, true);
  assert.equal(stopped.launchMode, 'dom');
  assert.equal(stopped.ready, false);
  assert.equal(stopped.title, '需要先启动网易炉石盒子');
  assert.equal(stopped.statusRows[1].label, '盒子 DOM 通道');

  const noCdp = evaluateLadderBoxPreflight({
    decisionMode: 'box_dom',
    isWin: true,
    boxStatus: { running: true, cdp_ready: false },
  });
  assert.equal(noCdp.ready, false);
  assert.equal(noCdp.title, '需要开启炉石盒子 DOM 通道');
  assert.equal(noCdp.primaryActionLabel, '重启盒子开启 DOM 并开始');

  const ok = evaluateLadderBoxPreflight({
    decisionMode: 'box_dom',
    isWin: true,
    boxStatus: { running: true, cdp_ready: true },
  });
  assert.equal(ok.ready, true);
});

test('Ladder OCR mode only checks box process running and never requires CDP/DOM', () => {
  const stopped = evaluateLadderBoxPreflight({
    decisionMode: 'box_ocr',
    isWin: true,
    boxStatus: { running: false, cdp_ready: false },
  });
  assert.equal(stopped.requiresBox, true);
  assert.equal(stopped.requiresDom, false);
  assert.equal(stopped.launchMode, 'ocr');
  assert.equal(stopped.ready, false);
  assert.match(stopped.title, /OCR/);
  assert.match(stopped.description, /无需连接 DOM/);
  assert.match(stopped.statusRows[1].text, /免 DOM 通道/);

  const runningWithoutCdp = evaluateLadderBoxPreflight({
    decisionMode: 'box_ocr',
    isWin: true,
    boxStatus: { running: true, cdp_ready: false },
  });
  assert.equal(runningWithoutCdp.requiresBox, true);
  assert.equal(runningWithoutCdp.ready, true);
});

test('Ladder HearthPilot and SDK modes never require HSBox', () => {
  for (const decisionMode of ['hearthpilot', 'sdk']) {
    const res = evaluateLadderBoxPreflight({
      decisionMode,
      isWin: true,
      boxStatus: { running: false, cdp_ready: false },
    });
    assert.equal(res.requiresBox, false);
    assert.equal(res.ready, true);
  }
});

test('draft source label helpers map all 4 sources', () => {
  assert.equal(arenaDraftSourceLabel('firestone'), 'Firestone 公开数据');
  assert.equal(arenaDraftSourceShortLabel('fusion'), '多源加权');
  assert.equal(arenaDraftSourceShortLabel('hsbox'), '网易盒子');
});

test('Arena and Ladder panels remove standalone 启动盒子 buttons and use preflight modals', () => {
  const baseDir = path.dirname(new URL(import.meta.url).pathname.replace(/^\/([A-Za-z]:)/, '$1'));
  const arenaSrc = fs.readFileSync(
    path.resolve(baseDir, '../src/components/ArenaCockpitPanel.tsx'),
    'utf8'
  );
  const ladderSrc = fs.readFileSync(
    path.resolve(baseDir, '../src/components/RunCockpit.tsx'),
    'utf8'
  );

  // Arena checks
  assert.match(arenaSrc, /开始选牌 \+ 实测/);
  assert.match(arenaSrc, /仅选牌/);
  assert.match(arenaSrc, /仅参考/);
  assert.doesNotMatch(arenaSrc, /实测执行范围/);
  assert.doesNotMatch(arenaSrc, /<Collapse\b/);
  assert.match(arenaSrc, /\{undergroundEnabled && \(/);
  assert.match(arenaSrc, /使用旅店通票入场/);
  assert.match(arenaSrc, /使用金币兑换通票/);
  assert.match(arenaSrc, /改用「仅选牌」/);
  assert.doesNotMatch(arenaSrc, />\s*启动盒子\s*</);
  assert.doesNotMatch(arenaSrc, />\s*退出盒子\s*</);
  assert.doesNotMatch(arenaSrc, /● 炉石盒子已运行/);
  assert.match(arenaSrc, /强制重启盒子/);

  // Ladder checks
  assert.match(ladderSrc, /evaluateLadderBoxPreflight/);
  assert.match(ladderSrc, /handleLadderModalLaunchBoxAndStart/);
  assert.match(ladderSrc, /handleForceRestartBox/);
  assert.match(ladderSrc, /强制重启盒子/);
  assert.match(ladderSrc, /buildEnvironmentStatusChips/);
  assert.match(ladderSrc, /hs-env-status-pill/);
  assert.match(ladderSrc, /启动战网/);
  assert.match(ladderSrc, /启动炉石/);
  assert.doesNotMatch(ladderSrc, />\s*启动盒子\s*</);
  assert.doesNotMatch(ladderSrc, /● 炉石盒子已运行/);
  assert.doesNotMatch(ladderSrc, /启动盒子后直读出牌推荐/);

  // Strict compliance wording guard: zero "自动", "挂机", or "对战" action phrasing in cockpit UI & preflight copy
  const launchSrc = fs.readFileSync(
    path.resolve(baseDir, '../src/utils/arenaLaunch.ts'),
    'utf8'
  );
  for (const [label, src] of [
    ['ArenaCockpitPanel.tsx', arenaSrc],
    ['RunCockpit.tsx', ladderSrc],
    ['arenaLaunch.ts', launchSrc],
  ]) {
    assert.doesNotMatch(src, /自动|挂机|选牌\s*\+\s*对战|选牌与对战|开始对战/, `${label} must not contain prohibited wording (自动/挂机/对战)`);
  }
});

test('top bar environment status chips expand Hearthstone, Battle.net, and Windows Box (DOM vs OCR)', () => {
  const baseStatus = {
    live_services: [
      { key: 'hearthstone', label: '《炉石传说》客户端', running: true, detail: '运行中' },
      { key: 'battlenet', label: '战网客户端 (Battle.net)', running: false, detail: '未启动' },
    ],
    hs_window_size: { width: 1920, height: 1080 },
    box_status: { running: true, cdp_ready: false },
  };

  const domChips = buildEnvironmentStatusChips({
    connected: true,
    isWin: true,
    cockpitMode: 'ladder',
    decisionMode: 'box_dom',
    status: baseStatus,
    hsProcessAlive: true,
  });
  assert.deepEqual(
    domChips.map((c) => [c.key, c.chipLabel, c.state]),
    [
      ['hearthstone', '炉石', 'ok'],
      ['battlenet', '战网', 'off'],
      ['hsbox', '盒子(无DOM)', 'warn'],
    ]
  );

  const ocrChips = buildEnvironmentStatusChips({
    connected: true,
    isWin: true,
    cockpitMode: 'ladder',
    decisionMode: 'box_ocr',
    status: baseStatus,
    hsProcessAlive: true,
  });
  assert.deepEqual(
    ocrChips.map((c) => [c.key, c.chipLabel, c.state]),
    [
      ['hearthstone', '炉石', 'ok'],
      ['battlenet', '战网', 'off'],
      ['hsbox', '盒子 OCR', 'ok'],
    ]
  );

  const arenaDomReady = buildEnvironmentStatusChips({
    connected: true,
    isWin: true,
    cockpitMode: 'arena',
    decisionMode: 'box_ocr',
    status: { ...baseStatus, box_status: { running: true, cdp_ready: true } },
    hsProcessAlive: true,
  });
  assert.equal(arenaDomReady[2].chipLabel, '盒子 DOM');
  assert.equal(arenaDomReady[2].state, 'ok');

  const macChips = buildEnvironmentStatusChips({
    connected: true,
    isWin: false,
    cockpitMode: 'arena',
    decisionMode: 'hearthpilot',
    status: baseStatus,
    hsProcessAlive: true,
  });
  assert.deepEqual(
    macChips.map((c) => c.key),
    ['hearthstone', 'battlenet']
  );

  const hungChips = buildEnvironmentStatusChips({
    connected: true,
    isWin: true,
    cockpitMode: 'ladder',
    decisionMode: 'box_ocr',
    status: { ...baseStatus, box_status: { running: true, hung: true, cdp_ready: true } },
    hsProcessAlive: true,
  });
  assert.equal(hungChips[2].chipLabel, '盒子无响应');
  assert.equal(hungChips[2].state, 'error');
});

test('hung HSBox triggers force-restart modal in both Arena and Ladder (DOM & OCR)', () => {
  const hungStatus = { running: true, hung: true, cdp_ready: true };

  const arenaRes = evaluateArenaBoxPreflight({
    intent: 'battle',
    draftSource: 'firestone',
    isWin: true,
    boxStatus: hungStatus,
  });
  assert.equal(arenaRes.ready, false);
  assert.equal(arenaRes.boxHung, true);
  assert.equal(arenaRes.forceRestart, true);
  assert.equal(arenaRes.title, '检测到网易炉石盒子无响应');
  assert.equal(arenaRes.primaryActionLabel, '强杀残留并重启开始');

  for (const decisionMode of ['box_dom', 'box_ocr']) {
    const ladderRes = evaluateLadderBoxPreflight({
      decisionMode,
      isWin: true,
      boxStatus: hungStatus,
    });
    assert.equal(ladderRes.ready, false);
    assert.equal(ladderRes.boxHung, true);
    assert.equal(ladderRes.forceRestart, true);
    assert.equal(ladderRes.primaryActionLabel, '强杀残留并重启开始');
  }
});

test('missing Hearthstone triggers launch modal for both Ladder and Arena (alone or combined with Box)', () => {
  const hsOnlyArena = evaluateArenaBoxPreflight({
    intent: 'draft',
    draftSource: 'firestone',
    isWin: true,
    boxStatus: { running: false, cdp_ready: false },
    hsRunning: false,
    bnetRunning: false,
  });
  assert.equal(hsOnlyArena.ready, false);
  assert.equal(hsOnlyArena.needsHearthstone, true);
  assert.equal(hsOnlyArena.needsBoxAction, false);
  assert.equal(hsOnlyArena.title, '需要先启动《炉石传说》');
  assert.equal(hsOnlyArena.primaryActionLabel, '启动炉石');
  assert.equal(hsOnlyArena.canLaunchBattlenetOnly, true);

  const bothArena = evaluateArenaBoxPreflight({
    intent: 'battle',
    draftSource: 'firestone',
    isWin: true,
    boxStatus: { running: false, cdp_ready: false },
    hsRunning: false,
    bnetRunning: true,
  });
  assert.equal(bothArena.ready, false);
  assert.equal(bothArena.needsHearthstone, true);
  assert.equal(bothArena.needsBoxAction, true);
  assert.equal(bothArena.title, '启动前环境未就绪');
  assert.equal(bothArena.primaryActionLabel, '一键启动炉石与盒子');
  assert.equal(bothArena.canLaunchBattlenetOnly, false);

  const hsOnlyLadder = evaluateLadderBoxPreflight({
    decisionMode: 'hearthpilot',
    isWin: true,
    hsRunning: false,
    bnetRunning: false,
  });
  assert.equal(hsOnlyLadder.ready, false);
  assert.equal(hsOnlyLadder.needsHearthstone, true);
  assert.equal(hsOnlyLadder.needsBoxAction, false);
  assert.equal(hsOnlyLadder.primaryActionLabel, '启动炉石');

  const bothLadderOcr = evaluateLadderBoxPreflight({
    decisionMode: 'box_ocr',
    isWin: true,
    boxStatus: { running: false, cdp_ready: false },
    hsRunning: false,
    bnetRunning: false,
  });
  assert.equal(bothLadderOcr.ready, false);
  assert.equal(bothLadderOcr.needsHearthstone, true);
  assert.equal(bothLadderOcr.needsBoxAction, true);
  assert.equal(bothLadderOcr.primaryActionLabel, '一键启动炉石与盒子');
  assert.match(bothLadderOcr.description, /OCR/);
});
