'use strict';

const path = require('path');
const fs = require('fs');

const CLASS_SHORT_ZH = {
  死亡骑士: '死骑',
  恶魔猎手: '瞎',
  德鲁伊: '德',
  猎人: '猎',
  法师: '法',
  圣骑士: '骑',
  牧师: '牧',
  潜行者: '贼',
  萨满祭司: '萨',
  术士: '术',
  战士: '战',
};

function shortClassZh(name) {
  const s = String(name || '').trim();
  if (!s || s === '未知' || s === '己方' || s === '对方') return '';
  return CLASS_SHORT_ZH[s] || s.slice(0, 2);
}

/**
 * Convert raw Hearthstone half-turn `TAG_TURN` into 1-based player round number.
 */
function toPlayerRound(rawTurn, isMulligan = false) {
  if (isMulligan) return 0;
  const n = Number(rawTurn || 0);
  if (!Number.isFinite(n) || n <= 0) return 0;
  return Math.ceil(n / 2);
}

function truncateMenuText(text, maxLen = 42) {
  const clean = String(text || '').replace(/\s+/g, ' ').trim();
  if (clean.length <= maxLen) return clean;
  return `${clean.slice(0, Math.max(8, maxLen - 1))}…`;
}

function extractEnvironmentSummary(status) {
  if (!status || typeof status !== 'object') {
    return {
      hsUp: false,
      bnetUp: false,
      permsOk: true,
      summaryLine: '运行环境：正在连接本地引擎…',
    };
  }
  const services = Array.isArray(status.live_services) ? status.live_services : [];
  const findSvc = (kw) =>
    services.find((it) => {
      const k = `${it?.key || ''} ${it?.name || ''} ${it?.label || ''}`.toLowerCase();
      return k.includes(kw);
    });
  const hsItem = findSvc('hearthstone') || findSvc('炉石');
  const bnetItem = findSvc('battle') || findSvc('战网');
  const hsUp = hsItem ? Boolean(hsItem.ok ?? hsItem.running ?? hsItem.status === 'ok') : Boolean(status.in_game);
  const bnetUp = bnetItem ? Boolean(bnetItem.ok ?? bnetItem.running ?? bnetItem.status === 'ok') : false;
  const perms = status.permissions || {};
  const permsOk = perms.platform === 'darwin'
    ? Boolean(perms.accessibility && perms.screen)
    : true;

  const parts = [
    hsUp ? '炉石已运行' : '炉石未启动',
    bnetUp ? '战网在线' : null,
    permsOk ? '权限完备' : '待授系统权限',
  ].filter(Boolean);

  return {
    hsUp,
    bnetUp,
    permsOk,
    summaryLine: `运行环境：${parts.join(' · ')}`,
  };
}

function extractLiveRecommendation(overlayData) {
  if (!overlayData || typeof overlayData !== 'object') return null;
  if (overlayData.kind === 'arena') {
    const cards = Array.isArray(overlayData.cards) ? [...overlayData.cards] : [];
    if (cards.length > 0) {
      cards.sort((a, b) => Number(b?.score ?? -999) - Number(a?.score ?? -999));
      const best = cards[0];
      if (best && (best.name || best.card_name)) {
        const sc = typeof best.score === 'number' && Number.isFinite(best.score)
          ? ` (${best.score.toFixed(1)}分)`
          : '';
        return {
          text: `选牌推荐：#${best.slot ?? 1} ${best.name || best.card_name}${sc}`,
          winProb: null,
          lethal: false,
        };
      }
    }
    return null;
  }

  const plan = overlayData.plan;
  if (!plan || typeof plan !== 'object') return null;
  const winProb = typeof plan.winProb === 'number' && Number.isFinite(plan.winProb)
    ? plan.winProb
    : null;
  const lethal = Boolean(plan.lethal);
  if (plan.mulliganSummary) {
    return {
      text: `留牌参考：${truncateMenuText(plan.mulliganSummary, 34)}`,
      winProb,
      lethal: false,
    };
  }
  const firstStep = Array.isArray(plan.steps) && plan.steps.length > 0 ? String(plan.steps[0] || '').trim() : '';
  if (!firstStep && winProb === null && !lethal) return null;
  const wrSuffix = lethal
    ? ' ⚡斩杀'
    : winProb !== null
      ? ` (${winProb.toFixed(1)}%)`
      : '';
  const body = firstStep ? truncateMenuText(firstStep, 30) : '等待局面变化';
  return {
    text: `当拍参考：${body}${wrSuffix}`,
    winProb,
    lethal,
  };
}

/**
 * Compute macOS Menu Bar title, tooltip, mode, and human-readable telemetry summary lines.
 *
 * `prefs.macTrayTitleMode`:
 *   - `'smart'` (default): concise status/score when active (`3-1 · T5`, `选牌 14/30`, `训练 45%`), empty `''` when idle
 *   - `'always'`: keep compact session/total record visible even when idle
 *   - `'icon_only'`: never render text next to the menu bar template icon
 */
function computeMacTrayPresentation(status, overlayData = null, prefs = {}) {
  const titleMode = ['smart', 'always', 'icon_only'].includes(prefs?.macTrayTitleMode)
    ? prefs.macTrayTitleMode
    : 'smart';

  if (!status || typeof status !== 'object') {
    return {
      mode: 'connecting',
      busy: false,
      title: '',
      tooltip: 'HearthPilot-Client · 正在启动引擎',
      headline: '○ 正在连接本地桌面引擎…',
      strategyLine: '',
      matchLine: '',
      recLine: '',
      recordLine: '',
      env: extractEnvironmentSummary(null),
    };
  }

  const games = Math.max(0, Number(status.games || 0));
  const wins = Math.max(0, Number(status.wins || 0));
  const losses = Math.max(0, games - wins);
  const winRate = typeof status.win_rate === 'number' ? status.win_rate : (games > 0 ? (wins * 100) / games : 0);
  const totalGames = Math.max(0, Number(status.total_games || 0));
  const totalWins = Math.max(0, Number(status.total_wins || 0));

  const arena = status.arena && typeof status.arena === 'object' ? status.arena : {};
  const arenaBusy = Boolean(arena.running || arena.starting);
  const tracker = status.tracker && typeof status.tracker === 'object' ? status.tracker : {};
  const trainBrief = status.training_brief && typeof status.training_brief === 'object'
    ? status.training_brief
    : null;
  const trainingActive = Boolean(
    status.training_running || (trainBrief && ['running', 'paused'].includes(trainBrief.status))
  );

  const match = status.match && typeof status.match === 'object' ? status.match : null;
  const isMulligan = Boolean(match?.mulligan);
  const rawTurn = Number(match?.turn || overlayData?.turn || 0);
  const playerRound = (status.in_game && (rawTurn > 0 || isMulligan))
    ? toPlayerRound(rawTurn, isMulligan)
    : (tracker.in_game ? Math.max(0, Number(tracker.turn || 0)) : 0);

  const rec = extractLiveRecommendation(overlayData);
  const env = extractEnvironmentSummary(status);

  const stratLabel = String(status.strategy?.label || status.strategy?.key || '').trim();
  const modelName = String(status.active_inference_model?.display_name || '').trim();
  const strategyLine = stratLabel
    ? `当前策略：${truncateMenuText(stratLabel, 34)}${modelName && !stratLabel.includes(modelName) ? ` (${truncateMenuText(modelName, 16)})` : ''}`
    : (modelName ? `推理模型：${truncateMenuText(modelName, 34)}` : '');

  const recordLine = games > 0
    ? `战绩统计：本轮 ${wins} 胜 ${losses} 负 (${winRate.toFixed(1)}%)${totalGames > games ? ` · 累计 ${totalWins}/${totalGames}` : ''}`
    : (totalGames > 0 ? `累计记录：${totalWins} 胜 / ${totalGames} 局 (${Number(status.total_win_rate || 0).toFixed(1)}%)` : '战绩统计：本轮尚无已完结对局');

  const matchupPair = (tracker.my_class_zh && tracker.opp_class_zh && tracker.in_game)
    ? `${tracker.my_class_zh} vs ${tracker.opp_class_zh}`
    : '';
  const roundLabel = isMulligan
    ? '起手留牌'
    : playerRound > 0
      ? `${match?.our_turn === false ? '对手' : '我方'}第 ${playerRound} 回合`
      : '';
  const matchLine = (status.in_game || tracker.in_game)
    ? `当前牌局：${[roundLabel || '对局进行中', matchupPair].filter(Boolean).join(' · ')}`
    : '';

  let mode = 'idle';
  let busy = false;
  let smartTitle = '';
  let headline = '○ 待机就绪';

  if (status.running || status.starting) {
    mode = 'ladder_eval';
    busy = true;
    const scoreTag = games > 0 ? `${wins}-${losses}` : '评测';
    const stopFlag = status.stop_after_game ? '⏹' : '';
    if (status.starting && !status.running) {
      smartTitle = '评测启动…';
      headline = '● 天梯实景评测正在启动…';
    } else if (status.in_game) {
      const turnTag = isMulligan ? '留牌' : playerRound > 0 ? `T${playerRound}` : '对战';
      smartTitle = `${scoreTag} · ${turnTag}${stopFlag}`;
      headline = `● 天梯实景评测运行中${status.stop_after_game ? '（本局后停止）' : ''}`;
    } else {
      const stLbl = truncateMenuText(status.state_label || '运行中', 6);
      smartTitle = `${scoreTag} · ${stLbl}${stopFlag}`;
      headline = `● 天梯实景评测 · ${status.state_label || '运行中'}`;
    }
  } else if (arenaBusy) {
    mode = 'arena';
    busy = true;
    const stage = String(arena.stage || '');
    const drafted = Math.max(0, Number(arena.drafted_count || 0));
    const aWins = Math.max(0, Number(arena.arena_wins ?? arena.matches_won ?? 0));
    const aLosses = Math.max(0, Number(arena.arena_losses ?? Math.max(0, Number(arena.matches_played || 0) - aWins)));
    if (['card_pick', 'redraft_pick', 'redraft_cut'].includes(stage)) {
      smartTitle = `选牌 ${drafted}/30`;
      headline = `● 竞技场${arena.advising_only ? '选牌助手' : '选牌实测'} (${drafted}/30)${arena.hero_class_zh ? ` · ${arena.hero_class_zh}` : ''}`;
    } else if (stage === 'hero_pick') {
      smartTitle = '竞技场·选职业';
      headline = '● 竞技场正在选择英雄职业';
    } else if (stage === 'legendary_pick') {
      smartTitle = '竞技场·传说包';
      headline = '● 竞技场正在选择传说组合包';
    } else if (stage === 'battling') {
      const turnTag = isMulligan ? '留牌' : playerRound > 0 ? `T${playerRound}` : '对战';
      smartTitle = `${aWins}-${aLosses} · ${turnTag}`;
      headline = `● 竞技场对局实测中 (${aWins}胜 ${aLosses}负)`;
    } else {
      smartTitle = `竞技场 · ${truncateMenuText(arena.stage_label || '运行中', 5)}`;
      headline = `● 竞技场运行中 · ${arena.stage_label || '准备中'}`;
    }
  } else if (status.advising) {
    mode = 'advisor';
    busy = true;
    if (rec?.lethal) {
      smartTitle = 'AI建议 ⚡斩杀';
    } else if (typeof rec?.winProb === 'number') {
      smartTitle = `AI建议 ${Math.round(rec.winProb)}%`;
    } else if (status.in_game) {
      smartTitle = isMulligan ? 'AI建议 · 留牌' : playerRound > 0 ? `AI建议 · T${playerRound}` : 'AI建议 · 局内';
    } else {
      smartTitle = 'AI建议';
    }
    headline = `● 只读 AI 建议浮窗已开启${status.in_game ? '' : '（等待进入对局）'}`;
  } else if (trainingActive) {
    mode = 'training';
    busy = true;
    const pct = Math.max(0, Math.min(100, Math.round(Number(trainBrief?.percent || 0))));
    const isPaused = trainBrief?.status === 'paused';
    smartTitle = isPaused ? `训练暂停 ${pct}%` : `训练 ${pct}%`;
    const roundPart = trainBrief?.total_rounds > 0
      ? ` · 轮次 ${trainBrief.round}/${trainBrief.total_rounds}`
      : '';
    headline = `● 模型自博弈${isPaused ? '训练已暂停' : '训练进行中'} (${pct}%${roundPart})`;
  } else if (status.phase === 'waiting') {
    mode = 'scheduled';
    busy = true;
    smartTitle = '定时待命';
    headline = `● 定时评测待命中${status.schedule_start ? `（${status.schedule_start} 启动）` : ''}`;
  } else if (tracker.running && tracker.in_game) {
    mode = 'tracker_ingame';
    busy = false;
    const myS = shortClassZh(tracker.my_class_zh);
    const oppS = shortClassZh(tracker.opp_class_zh);
    if (myS && oppS) {
      smartTitle = `记牌 ${myS}v${oppS}`;
    } else if (playerRound > 0) {
      smartTitle = `记牌 · T${playerRound}`;
    } else {
      smartTitle = '记牌中';
    }
    headline = `● 实时记牌器追踪中${tracker.mode_label ? `（${tracker.mode_label}）` : ''}`;
  } else if (tracker.enabled) {
    mode = 'tracker_standby';
    busy = false;
    smartTitle = '';
    headline = '○ 待机就绪（实时记牌器后台监听中）';
  }

  let title = '';
  if (titleMode === 'icon_only') {
    title = '';
  } else if (titleMode === 'always') {
    title = smartTitle || (games > 0 ? `${wins}-${losses}` : totalGames > 0 ? `${totalWins}/${totalGames}` : '待机');
  } else {
    title = smartTitle;
  }

  const tooltipParts = ['HearthPilot-Client', headline.replace(/^[●○]\s*/, '')];
  if (matchLine) tooltipParts.push(matchLine);
  if (rec?.text) tooltipParts.push(rec.text);

  return {
    mode,
    busy,
    title,
    tooltip: tooltipParts.join('\n'),
    headline,
    strategyLine,
    matchLine,
    recLine: rec?.text || '',
    recordLine,
    env,
  };
}

function buildMacTrayMenuTemplate(ctx) {
  const {
    status,
    overlayData,
    prefs,
    mainWindowVisible,
    isDevMode,
    actions,
  } = ctx;

  const pres = computeMacTrayPresentation(status, overlayData, prefs);
  const arena = status?.arena || {};
  const arenaBusy = Boolean(arena.running || arena.starting);
  const ladderRunning = Boolean(status?.running || status?.starting);
  const advising = Boolean(status?.advising);
  const anyControlBusy = Boolean(ladderRunning || arenaBusy || advising || status?.phase === 'waiting');
  const tracker = status?.tracker || {};
  const hotkeyLabel = status?.hotkey_label || 'Ctrl+Q';
  const titleMode = ['smart', 'always', 'icon_only'].includes(prefs?.macTrayTitleMode)
    ? prefs.macTrayTitleMode
    : 'smart';
  const closeToTray = prefs?.macCloseToTray !== false;

  const items = [
    { label: pres.headline, enabled: false },
    ...(pres.strategyLine ? [{ label: pres.strategyLine, enabled: false }] : []),
    ...(pres.matchLine ? [{ label: pres.matchLine, enabled: false }] : []),
    ...(pres.recLine ? [{ label: pres.recLine, enabled: false }] : []),
    ...(pres.recordLine ? [{ label: pres.recordLine, enabled: false }] : []),
    { label: pres.env.summaryLine, enabled: false },
    { type: 'separator' },
  ];

  // Quick Task Controls
  if (anyControlBusy) {
    items.push({
      label: `⏹ 紧急停止当前任务 (${hotkeyLabel})`,
      click: () => actions.emergencyStop(),
    });
    if (status?.running) {
      const stopAfter = Boolean(status.stop_after_game);
      items.push({
        label: '打完本局后自动停止',
        type: 'checkbox',
        checked: stopAfter,
        click: () => actions.toggleStopAfterGame(!stopAfter, 'ladder'),
      });
    } else if (arena.running && arena.auto_battle) {
      const stopAfter = Boolean(arena.stop_after_game);
      items.push({
        label: '打完本局竞技场后停止',
        type: 'checkbox',
        checked: stopAfter,
        click: () => actions.toggleStopAfterGame(!stopAfter, 'arena'),
      });
    }
  } else {
    items.push(
      {
        label: '▶ 开启只读 AI 建议浮窗',
        click: () => actions.startAdvisor(),
      },
      {
        label: '▶ 启动天梯实景评测',
        click: () => actions.startLadderEval(),
      },
    );
  }

  if (status?.training_running || status?.training_brief?.status === 'running') {
    items.push({
      label: '⏸ 暂停后台自博弈训练',
      click: () => actions.pauseTraining(),
    });
  } else if (status?.training_brief?.status === 'paused') {
    items.push({
      label: '▶ 继续后台自博弈训练',
      click: () => actions.resumeTraining(),
    });
  }

  items.push(
    { type: 'separator' },
    {
      label: '启用实时记牌器浮窗',
      type: 'checkbox',
      checked: Boolean(tracker.enabled),
      click: (mi) => actions.toggleTrackerEnabled(Boolean(mi.checked)),
    },
    ...(tracker.enabled
      ? [
          {
            label: '解锁记牌器浮窗拖拽位置',
            type: 'checkbox',
            checked: Boolean(tracker.unlocked),
            click: (mi) => actions.toggleTrackerUnlocked(Boolean(mi.checked)),
          },
        ]
      : []),
    { type: 'separator' },
    {
      label: mainWindowVisible ? '置顶显示主工作台' : '打开主工作台',
      click: () => actions.showMainWindow(),
    },
    ...(mainWindowVisible
      ? [
          {
            label: '隐藏主窗口到菜单栏',
            click: () => actions.hideMainWindow(),
          },
        ]
      : []),
    {
      label: '快速跳转页面',
      submenu: [
        { label: '实景评测工作台', click: () => actions.navigateTab('cockpit') },
        { label: '记牌器与环境数据', click: () => actions.navigateTab('tracker') },
        { label: '样本与牌桌回放库', click: () => actions.navigateTab('samples') },
        { label: '模型自博弈训练中心', click: () => actions.navigateTab('training') },
        { type: 'separator' },
        { label: '早停规则配置', click: () => actions.navigateTab('surrender') },
        { label: '系统与日志设置', click: () => actions.navigateTab('system') },
        { label: '关于项目', click: () => actions.navigateTab('about') },
      ],
    },
    { type: 'separator' },
    ...(!pres.env.hsUp
      ? [
          {
            label: '启动《炉石传说》客户端',
            click: () => actions.launchHearthstone(),
          },
        ]
      : []),
    {
      label: '菜单栏显示偏好',
      submenu: [
        {
          label: '智能动态（运行时显示进度，待机仅图标）',
          type: 'radio',
          checked: titleMode === 'smart',
          click: () => actions.setTitleMode('smart'),
        },
        {
          label: '常驻简短战绩',
          type: 'radio',
          checked: titleMode === 'always',
          click: () => actions.setTitleMode('always'),
        },
        {
          label: '仅显示星舵图标',
          type: 'radio',
          checked: titleMode === 'icon_only',
          click: () => actions.setTitleMode('icon_only'),
        },
        { type: 'separator' },
        {
          label: '关闭主窗口时驻留菜单栏',
          type: 'checkbox',
          checked: closeToTray,
          click: (mi) => actions.setCloseToTray(Boolean(mi.checked)),
        },
      ],
    },
    {
      label: '打开运行日志目录',
      click: () => actions.openLogsDir(),
    },
    ...(isDevMode
      ? [
          {
            label: '重载 Python 引擎 (Dev)',
            click: () => actions.reloadDevPython(),
          },
        ]
      : []),
    { type: 'separator' },
    {
      label: '退出 HearthPilot-Client',
      accelerator: 'Command+Q',
      click: () => actions.quitApp(),
    },
  );

  return { presentation: pres, template: items };
}

function loadMacTrayTemplateIcon(nativeImage, baseDir) {
  const icon1x = path.join(baseDir, 'trayTemplate.png');
  if (fs.existsSync(icon1x)) {
    const img = nativeImage.createFromPath(icon1x);
    if (!img.isEmpty()) {
      img.setTemplateImage(true);
      return img;
    }
  }
  const fallbackLogo = path.join(baseDir, 'logo.png');
  const fallback = nativeImage.createFromPath(fallbackLogo).resize({ width: 18, height: 18 });
  return fallback;
}

function createMacTrayController(deps) {
  const {
    Tray,
    Menu,
    nativeImage,
    baseDir,
    rpcBridge,
    getMainWindow,
    isWindowSplash,
    showMainWindow,
    hideMainWindow,
    navigateTab,
    readPrefs,
    writePrefsPatch,
    openLogsDir,
    reloadDevPython,
    isDevMode,
    quitApp,
  } = deps;

  let tray = null;
  let latestStatus = null;
  let latestOverlay = null;
  let lastStatusAt = 0;
  let pollTimer = null;
  let lastAppliedTitle = null;
  let lastAppliedTooltip = null;
  let menuRefreshTimer = null;

  const currentPrefs = () => readPrefs() || {};

  const isMainVisible = () => {
    const win = getMainWindow();
    if (!win || win.isDestroyed() || isWindowSplash(win)) return false;
    return Boolean(win.isVisible() && !win.isMinimized());
  };

  const requestRpcSafe = async (method, apiPath, body = null, timeoutMs = 2500) => {
    if (!rpcBridge || !rpcBridge.isRunning()) return null;
    try {
      const resp = await rpcBridge.request({ method, path: apiPath, body, timeoutMs });
      return resp ? resp.data : null;
    } catch {
      return null;
    }
  };

  const pullFreshStatusNow = async () => {
    const data = await requestRpcSafe('GET', '/api/status', null, 1800);
    if (data && typeof data === 'object' && typeof data.running === 'boolean') {
      ingestStatusSnapshot(data);
    }
  };

  const actions = {
    emergencyStop: async () => {
      if (latestStatus?.arena?.running || latestStatus?.arena?.starting) {
        await requestRpcSafe('POST', '/api/arena/stop', { mode: 'immediate' }, 1800);
      }
      if (latestStatus?.advising) {
        await requestRpcSafe('POST', '/api/advisor', { enabled: false }, 1800);
      }
      await requestRpcSafe('POST', '/api/cancel', { source: 'mac_tray' }, 1800);
      await pullFreshStatusNow();
    },
    toggleStopAfterGame: async (enable, domain) => {
      if (domain === 'arena') {
        await requestRpcSafe(
          'POST',
          '/api/arena/stop',
          { mode: enable ? 'after_game' : 'cancel_after_game' },
          1800,
        );
      } else {
        await requestRpcSafe(
          'POST',
          '/api/stop',
          { mode: enable ? 'after_game' : 'cancel_after_game' },
          1800,
        );
      }
      await pullFreshStatusNow();
    },
    startAdvisor: async () => {
      const res = await requestRpcSafe('POST', '/api/advisor', { enabled: true }, 3000);
      if (!res || res.ok === false) {
        navigateTab('cockpit');
      }
      await pullFreshStatusNow();
    },
    startLadderEval: async () => {
      const res = await requestRpcSafe('POST', '/api/start', {}, 3500);
      if (!res || res.ok === false) {
        navigateTab('cockpit');
      }
      await pullFreshStatusNow();
    },
    pauseTraining: async () => {
      await requestRpcSafe('POST', '/api/training/pause', {}, 2500);
      await pullFreshStatusNow();
    },
    resumeTraining: async () => {
      await requestRpcSafe('POST', '/api/training/resume', {}, 2500);
      await pullFreshStatusNow();
    },
    toggleTrackerEnabled: async (enabled) => {
      await requestRpcSafe('POST', '/api/tracker/config', { enabled }, 2000);
      await pullFreshStatusNow();
    },
    toggleTrackerUnlocked: async (unlocked) => {
      await requestRpcSafe('POST', '/api/tracker/config', { unlocked }, 2000);
      await pullFreshStatusNow();
    },
    launchHearthstone: async () => {
      await requestRpcSafe('POST', '/api/hearthstone/launch', {}, 4000);
      setTimeout(() => { void pullFreshStatusNow(); }, 1500);
    },
    showMainWindow: () => showMainWindow(),
    hideMainWindow: () => hideMainWindow(),
    navigateTab: (tab) => navigateTab(tab),
    setTitleMode: (mode) => {
      writePrefsPatch({ macTrayTitleMode: mode });
      renderNow();
    },
    setCloseToTray: (enabled) => {
      writePrefsPatch({ macCloseToTray: Boolean(enabled) });
      renderNow();
    },
    openLogsDir: () => openLogsDir(),
    reloadDevPython: () => reloadDevPython(),
    quitApp: () => quitApp(),
  };

  function renderNow() {
    if (!tray || tray.isDestroyed()) return;
    const { presentation, template } = buildMacTrayMenuTemplate({
      status: latestStatus,
      overlayData: latestOverlay,
      prefs: currentPrefs(),
      mainWindowVisible: isMainVisible(),
      isDevMode: Boolean(isDevMode),
      actions,
    });

    const formattedTitle = presentation.title ? ` ${presentation.title}` : '';
    if (formattedTitle !== lastAppliedTitle) {
      lastAppliedTitle = formattedTitle;
      try {
        tray.setTitle(formattedTitle, { fontType: 'monospacedDigit' });
      } catch {
        tray.setTitle(formattedTitle);
      }
    }
    if (presentation.tooltip !== lastAppliedTooltip) {
      lastAppliedTooltip = presentation.tooltip;
      tray.setToolTip(presentation.tooltip);
    }
    tray.setContextMenu(Menu.buildFromTemplate(template));
  }

  function scheduleRender() {
    if (menuRefreshTimer) return;
    menuRefreshTimer = setTimeout(() => {
      menuRefreshTimer = null;
      renderNow();
    }, 120);
  }

  function ingestStatusSnapshot(snap) {
    if (!snap || typeof snap !== 'object') return;
    latestStatus = snap;
    lastStatusAt = Date.now();
    if (!snap.in_game && !snap.arena?.running) {
      latestOverlay = null;
    }
    scheduleRender();
  }

  function ingestOverlayPayload(data) {
    latestOverlay = data && typeof data === 'object' ? data : null;
    scheduleRender();
  }

  function start() {
    if (tray && !tray.isDestroyed()) return tray;
    const img = loadMacTrayTemplateIcon(nativeImage, baseDir);
    tray = new Tray(img);
    renderNow();

    // Background fallback poll when main window is hidden/minimized (renderer timers throttled)
    pollTimer = setInterval(() => {
      if (!tray || tray.isDestroyed()) return;
      const staleMs = Date.now() - lastStatusAt;
      if (!isMainVisible() || staleMs >= 2600) {
        void pullFreshStatusNow();
      }
    }, 2500);
    if (typeof pollTimer.unref === 'function') {
      pollTimer.unref();
    }
    void pullFreshStatusNow();
    return tray;
  }

  function destroy() {
    if (pollTimer) {
      clearInterval(pollTimer);
      pollTimer = null;
    }
    if (menuRefreshTimer) {
      clearTimeout(menuRefreshTimer);
      menuRefreshTimer = null;
    }
    if (tray && !tray.isDestroyed()) {
      try {
        tray.destroy();
      } catch {
        // ignore
      }
    }
    tray = null;
  }

  return {
    start,
    destroy,
    renderNow,
    ingestStatusSnapshot,
    ingestOverlayPayload,
    shouldCloseToTray: () => {
      const prefs = currentPrefs();
      return prefs.macCloseToTray !== false;
    },
  };
}

module.exports = {
  toPlayerRound,
  shortClassZh,
  computeMacTrayPresentation,
  buildMacTrayMenuTemplate,
  loadMacTrayTemplateIcon,
  createMacTrayController,
};
