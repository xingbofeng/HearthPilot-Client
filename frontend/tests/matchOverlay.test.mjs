import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import test from 'node:test';
import { matchView } from '../src/matchView.ts';

const { windowsOverlayLayout } = createRequire(import.meta.url)('../../desktop/match-overlay.cjs');

const status = {
  running: true, in_game: true, strategy: { key: 'hearthpilot:克苏恩瞎' },
  match: { id: 'current', turn: 15, our_turn: true, window: { x: 0, y: 0, width: 1512, height: 949 } },
};
const log = (msg) => ({ level: 'INFO', t: '14:06:20', msg, match_id: 'current' });
const route = '[策略推荐] T15 整回合路线（胜率 41.3% · 230ms）：1. 打出「盛宴之角」 → 2. 迅猛龙 → 德雷阿佳丝 ｜ 当前执行：打出8号位盛宴之角';

test('a dispatched click needs game confirmation and a retry is a separate attempt', () => {
  const logs = [log(route), log('[执行] 打出8号位法术「盛宴之角」'), log('执行结果：已执行手牌：盛宴之角')];
  assert.equal(matchView(status, logs).operations[0].result, '待确认');
  logs.push(log('动作 2s 未确认，重新执行（第 1 次）'), logs[1]);
  assert.deepEqual(matchView(status, logs).operations.map(x => x.result), ['未确认', '执行中']);
  logs.push(log('[操作确认] 打出8号位盛宴之角'));
  assert.deepEqual(matchView(status, logs).operations.map(x => x.result), ['未确认', '成功']);
});

test('discard old matches, keep arrows inside targets and suppress suggestions on opponent turn', () => {
  const logs = [
    { ...log('[执行] 已过期'), match_id: 'old' },
    log(route),
    log('[推荐] 打出8号位盛宴之角 最佳评分 41.30'),
  ];
  const view = matchView(status, logs);
  assert.equal(view.operations.length, 0);
  assert.deepEqual(view.plan.steps, ['打出「盛宴之角」', '迅猛龙 → 德雷阿佳丝']);
  assert.equal(view.plan.winProb, 41.3);
  const opponent = { ...status, match: { ...status.match, our_turn: false } };
  assert.deepEqual(matchView(opponent, logs).plan.steps, []);
});

test('read-only choices come from live advice even with an empty log buffer', () => {
  const recommendation = '[策略推荐] T15 发现/技能选择（胜率 41.2% · 141ms）：选 2号位「盛宴之角」 ｜ 备选：3号位';
  const advisor = { ...status, running: false, advising: true, match: { ...status.match, recommendation } };
  const view = matchView(advisor, [log('[执行] 旧动作')]);
  assert.deepEqual(view.plan.steps, ['选 2号位「盛宴之角」']);
  assert.equal(view.operations.length, 0);
  assert.equal(view.automatic, false);
  assert.equal(matchView({ ...advisor, in_game: false }, []), null);
});

test('box DOM and OCR modes populate overlay recommendations, deck labels, win rate, and stay docked left like macOS', () => {
  const boxDomStatus = {
    ...status,
    strategy: { key: 'hsbox' },
    box_dom: { enabled: true },
    box_context: { connected: true, win_rate: 57.75 },
    concede_detect: { enabled: false, threshold: 20, rounds: 3, rate: null, streak: 0, checked_turn: null, triggered: false },
  };
  const boxLogs = [
    log('[推荐] 打出2号位随从「机械跃迁者」'),
    log('[执行] 打出2号位随从「机械跃迁者」'),
    log('执行结果：已执行手牌：机械跃迁者'),
  ];
  const domView = matchView(boxDomStatus, boxLogs);
  assert.equal(domView.deck, '盒子 DOM');
  assert.equal(domView.dockRight, false);
  assert.deepEqual(domView.plan.steps, ['打出2号位随从「机械跃迁者」']);
  assert.equal(domView.plan.winProb, 57.75);
  assert.equal(domView.operations.length, 1);
  assert.equal(domView.operations[0].result, '成功');

  const opponentDomView = matchView(
    { ...boxDomStatus, match: { ...boxDomStatus.match, our_turn: false } },
    boxLogs,
  );
  assert.deepEqual(opponentDomView.plan.steps, []);
  assert.equal(opponentDomView.plan.winProb, 57.75);

  const boxOcrStatus = {
    ...boxDomStatus,
    box_dom: { enabled: false },
    box_context: { connected: false, win_rate: null },
    concede_detect: { enabled: true, threshold: 20, rounds: 3, rate: 43.2, streak: 0, checked_turn: 15, triggered: false },
  };
  const ocrView = matchView(boxOcrStatus, [log('[推荐] 原文：结束回合')]);
  assert.equal(ocrView.deck, '盒子 OCR');
  assert.equal(ocrView.dockRight, false);
  assert.deepEqual(ocrView.plan.steps, ['结束回合']);
  assert.equal(ocrView.plan.winProb, 43.2);
});

test('SDK external and rule strategies show friendly deck labels and parse read-only recommendations', () => {
  const sdkStatus = {
    ...status,
    running: false,
    advising: true,
    strategy: {
      key: 'ext:hstf.zhuchude-rule',
      label: '外部策略 · HSTF 主厨德（纯规则搜索） v1.0.0',
    },
    match: {
      ...status.match,
      turn: 8,
      recommendation: '[策略推荐] T8 当前推荐：打出手牌1号随从（始生怪熊） · 规则评分 39.0',
    },
  };
  const view = matchView(sdkStatus, [log('[策略推荐] T8 动作实体已失效，等待下一帧重算：打出手牌1号随从')]);
  assert.equal(view.deck, 'HSTF 主厨德（纯规则搜索）');
  assert.equal(view.automatic, false);
  assert.deepEqual(view.plan.steps, ['打出手牌1号随从（始生怪熊） · 规则评分 39.0']);

  const autoSdkStatus = {
    ...status,
    running: true,
    advising: false,
    strategy: { key: 'rule:tempo', label: '内置规则 · 节奏规则 (Tempo)' },
    match: { ...status.match, turn: 8 },
  };
  const autoView = matchView(autoSdkStatus, [
    log('[策略推荐] T8 当前执行：打出 始生怪熊（预估胜率 87.8%） · 节奏规则 (Tempo): 打出 始生怪熊 (3费)'),
    log('[策略推荐] T8 动作实体已失效，等待下一帧重算：打出手牌1号随从'),
  ]);
  assert.equal(autoView.deck, '节奏规则 (Tempo)');
  assert.equal(autoView.plan.winProb, 87.8);
  assert.deepEqual(autoView.plan.steps, ['打出 始生怪熊（预估胜率 87.8%） · 节奏规则 (Tempo): 打出 始生怪熊 (3费)']);

  const rewindView = matchView(
    {
      ...sdkStatus,
      match: {
        ...sdkStatus.match,
        turn: 6,
        recommendation: '[策略推荐] T6 当前推荐：时间线：回溯（点左侧「回溯」） · 规则评分 -11.5',
      },
    },
    [],
  );
  assert.deepEqual(rewindView.plan.steps, ['时间线：回溯（点左侧「回溯」） · 规则评分 -11.5']);
});

test('standby and matchmaking phases keep overlay visible with friendly hints', () => {
  const matchingStatus = {
    ...status,
    in_game: false,
    state: 'Match Opponent',
    strategy: { key: 'hsbox' },
    box_dom: { enabled: true },
    match: {
      id: 'standby:Match Opponent',
      standby: true,
      fsm_state: 'Match Opponent',
      state_label: '匹配对手',
      window: { x: 0, y: 0, width: 1920, height: 1080 },
    },
  };
  const view = matchView(matchingStatus, [log('进入对战 +3.1s：已点「开始匹配」')]);
  assert.ok(view);
  assert.equal(view.standby, true);
  assert.equal(view.phase, '匹配对手');
  assert.match(view.statusHint, /搜寻对手/);
  assert.equal(view.automatic, true);
  assert.equal(view.events[0].text, '已点击开始匹配');

  const advisorStandby = matchView(
    {
      ...matchingStatus,
      running: false,
      advising: true,
      match: { ...matchingStatus.match, id: 'standby:advising', fsm_state: '' },
    },
    [],
  );
  assert.ok(advisorStandby);
  assert.equal(advisorStandby.standby, true);
  assert.equal(advisorStandby.automatic, false);
  assert.equal(advisorStandby.phase, '备战待命');
});

const monitor = {
  bounds: { x: 0, y: 0, width: 1920, height: 1080 },
  workArea: { x: 0, y: 0, width: 1920, height: 1040 },
};

test('Windows match overlay docks outside-left by default (matching macOS) and outside-right when dockRight is requested', () => {
  // Default AI / LLM / Agent mode (dockRight=false): docks outside-left so right stays dedicated to Player Deck Tracker
  const centeredClient = { x: 260, y: 100, width: 1360, height: 820 };
  const centeredFrame = { x: 252, y: 66, width: 1376, height: 862 };
  assert.deepEqual(windowsOverlayLayout(centeredClient, centeredFrame, monitor, [monitor], false), {
    x: 40, y: 108, width: 204, maxHeight: 924, compact: false,
  });

  // Compact width still fits outside-left when frame.x=192 (192 - 174 - 8 = 10 >= 8)
  const client = { x: 200, y: 100, width: 1400, height: 820 };
  const frame = { x: 192, y: 66, width: 1416, height: 862 };
  assert.deepEqual(windowsOverlayLayout(client, frame, monitor, [monitor], false), {
    x: 10, y: 108, width: 174, maxHeight: 924, compact: true,
  });

  // Explicit dockRight=true (HSBox mode): prefers outside-right
  assert.deepEqual(windowsOverlayLayout(client, frame, monitor, [monitor], true), {
    x: 1616, y: 108, width: 204, maxHeight: 924, compact: false,
  });
});

test('Windows match overlay switches left when the right side has insufficient room', () => {
  const client = { x: 260, y: 100, width: 1520, height: 820 };
  const frame = { x: 252, y: 66, width: 1536, height: 862 };
  assert.deepEqual(windowsOverlayLayout(client, frame, monitor, [monitor], true), {
    x: 40, y: 108, width: 204, maxHeight: 924, compact: false,
  });
});

test('Windows match overlay can still fit outside using the compact width', () => {
  const client = { x: 8, y: 100, width: 1710, height: 820 };
  const frame = { x: 0, y: 66, width: 1726, height: 862 };
  assert.deepEqual(windowsOverlayLayout(client, frame, monitor, [monitor], true), {
    x: 1734, y: 108, width: 174, maxHeight: 924, compact: true,
  });
});

test('Windows match overlay stays inside the game when both sides are too narrow', () => {
  const client = { x: 50, y: 100, width: 1820, height: 820 };
  assert.deepEqual(windowsOverlayLayout(client, client, monitor, [monitor], true), {
    x: 1688, y: 108, width: 174, maxHeight: 804, compact: true,
  });
});

test('Windows match overlay uses the adjacent work area except in fullscreen', () => {
  const rightMonitor = {
    bounds: { x: 1920, y: 0, width: 1280, height: 720 },
    workArea: { x: 1920, y: 40, width: 1280, height: 680 },
  };
  const client = { x: 50, y: 20, width: 1820, height: 980 };
  const displays = [monitor, rightMonitor];
  assert.deepEqual(windowsOverlayLayout(client, client, monitor, displays, true), {
    x: 1928, y: 48, width: 204, maxHeight: 664, compact: false,
  });
  assert.deepEqual(windowsOverlayLayout(monitor.bounds, monitor.bounds, monitor, displays, true), {
    x: 1738, y: 8, width: 174, maxHeight: 1064, compact: true,
  });
});

test('macOS match overlay recreates and re-attaches cleanly after hide so closing once never kills it', async () => {
  const { fileURLToPath } = await import('node:url');
  const req = createRequire(import.meta.url);
  const path = await import('node:path');
  const fs = await import('node:fs');
  const vm = await import('node:vm');

  const overlaySrc = fs.readFileSync(
    fileURLToPath(new URL('../../desktop/match-overlay.cjs', import.meta.url)),
    'utf8',
  );

  const ipcHandlers = new Map();
  const createdWindows = [];

  class FakeBrowserWindow {
    constructor(opts) {
      this.opts = opts;
      this.destroyed = false;
      this.visible = false;
      this.bounds = { x: 0, y: 0, width: 370, height: 500 };
      this.calls = [];
      this.listeners = new Map();
      this.webContents = {
        sent: [],
        destroyed: false,
        isDestroyed: () => this.destroyed,
        on: () => {},
        send: (ch, payload) => this.webContents.sent.push([ch, payload]),
      };
      createdWindows.push(this);
    }
    isDestroyed() { return this.destroyed; }
    isVisible() { return this.visible; }
    getBounds() { return { ...this.bounds }; }
    getContentBounds() { return { ...this.bounds }; }
    setBounds(b) { this.bounds = { ...b }; this.calls.push(['setBounds', b]); }
    setIgnoreMouseEvents(...args) { this.calls.push(['setIgnoreMouseEvents', ...args]); }
    setAlwaysOnTop(...args) { this.calls.push(['setAlwaysOnTop', ...args]); }
    setVisibleOnAllWorkspaces(...args) { this.calls.push(['setVisibleOnAllWorkspaces', ...args]); }
    showInactive() { this.visible = true; this.calls.push(['showInactive']); }
    moveTop() { this.calls.push(['moveTop']); }
    hide() { this.visible = false; this.calls.push(['hide']); }
    destroy() {
      this.destroyed = true;
      this.visible = false;
      this.calls.push(['destroy']);
      const onClosed = this.listeners.get('closed') || [];
      for (const fn of onClosed) fn();
    }
    on(ev, fn) {
      const list = this.listeners.get(ev) || [];
      list.push(fn);
      this.listeners.set(ev, list);
    }
    loadFile() { return Promise.resolve(); }
  }

  const fakeElectron = {
    BrowserWindow: FakeBrowserWindow,
    ipcMain: {
      on: (ch, fn) => ipcHandlers.set(ch, fn),
      off: (ch) => ipcHandlers.delete(ch),
    },
    screen: {
      getCursorScreenPoint: () => ({ x: 500, y: 500 }),
      screenToDipRect: (_d, r) => r,
    },
  };

  const mainListeners = new Map();
  const mainWin = {
    webContents: { id: 'main', on: () => {} },
    once: (ev, fn) => mainListeners.set(ev, fn),
  };

  const mod = { exports: {} };
  const fakeProcess = { ...process, platform: 'darwin' };
  const fn = vm.runInNewContext(
    `(function(require, module, exports, __dirname, process) { ${overlaySrc}\n })`,
    { setTimeout, clearTimeout, setInterval, clearInterval, console },
  );
  fn(
    (name) => (name === 'electron' ? fakeElectron : req(name)),
    mod,
    mod.exports,
    path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../../desktop'),
    fakeProcess,
  );

  mod.exports.bindMatchOverlay(mainWin, () => '/tmp/index.html');
  const sampleData = {
    id: 'm1',
    automatic: true,
    window: { x: 0, y: 33, width: 1512, height: 949 },
  };

  // 1) Show first time
  ipcHandlers.get('hs:match-update')({ sender: mainWin.webContents }, sampleData);
  assert.equal(createdWindows.length, 1);
  const w1 = createdWindows[0];
  ipcHandlers.get('hs:match-ready')({ sender: w1.webContents });
  ipcHandlers.get('hs:match-layout')({ sender: w1.webContents }, 320, { left: 100, top: 10, right: 160, bottom: 34 });
  assert.equal(w1.isVisible(), true);

  // 2) Close/hide once (e.g. 关闭 AI 提示 / Ctrl+Q)
  ipcHandlers.get('hs:match-update')({ sender: mainWin.webContents }, null);
  assert.equal(w1.isDestroyed(), true);

  // 3) Re-enable overlay -> MUST create fresh macOS panel and show on Fullscreen Space!
  ipcHandlers.get('hs:match-update')({ sender: mainWin.webContents }, { ...sampleData, id: 'm2' });
  assert.equal(createdWindows.length, 2);
  const w2 = createdWindows[1];
  ipcHandlers.get('hs:match-ready')({ sender: w2.webContents });
  ipcHandlers.get('hs:match-layout')({ sender: w2.webContents }, 320, { left: 100, top: 10, right: 160, bottom: 34 });
  assert.equal(w2.isVisible(), true);
  assert.ok(w2.calls.some(([c, v, o]) => c === 'setVisibleOnAllWorkspaces' && v === true && o?.visibleOnFullScreen === true));
  assert.ok(w2.calls.some(([c]) => c === 'moveTop'));

  // Clean up timers
  mainListeners.get('closed')?.();
});
