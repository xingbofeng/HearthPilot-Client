import type { ArenaDraftSource, StatusSnapshot } from '../types';

export type ArenaLaunchIntent = 'battle' | 'draft' | 'advisor';
export type LadderDecisionMode = 'box_dom' | 'box_ocr' | 'hearthpilot' | 'sdk';

export interface BoxPreflightStatusRow {
  label: string;
  ok: boolean;
  text: string;
  color: 'success' | 'warning' | 'processing' | 'error' | 'default';
}

export interface ArenaBoxPreflightInput {
  intent: ArenaLaunchIntent;
  draftSource: ArenaDraftSource;
  isWin: boolean;
  boxStatus?: StatusSnapshot['box_status'];
  hsRunning?: boolean;
  bnetRunning?: boolean;
}

export interface ArenaBoxPreflightResult {
  requiresBox: boolean;
  needsHearthstone: boolean;
  needsBoxAction: boolean;
  hsRunning: boolean;
  bnetRunning: boolean;
  boxRunning: boolean;
  boxHung: boolean;
  cdpReady: boolean;
  ready: boolean;
  forceRestart: boolean;
  canFallbackDraftOnly: boolean;
  canLaunchBattlenetOnly: boolean;
  title: string;
  description: string;
  primaryActionLabel: string;
  statusRows: BoxPreflightStatusRow[];
}

export interface LadderBoxPreflightInput {
  decisionMode: LadderDecisionMode;
  isWin: boolean;
  boxStatus?: StatusSnapshot['box_status'];
  hsRunning?: boolean;
  bnetRunning?: boolean;
}

export interface LadderBoxPreflightResult {
  requiresBox: boolean;
  requiresDom: boolean;
  needsHearthstone: boolean;
  needsBoxAction: boolean;
  hsRunning: boolean;
  bnetRunning: boolean;
  launchMode: 'dom' | 'ocr';
  boxRunning: boolean;
  boxHung: boolean;
  cdpReady: boolean;
  ready: boolean;
  forceRestart: boolean;
  canLaunchBattlenetOnly: boolean;
  title: string;
  description: string;
  primaryActionLabel: string;
  statusRows: BoxPreflightStatusRow[];
}

const DRAFT_SOURCE_LABELS: Record<ArenaDraftSource, string> = {
  fusion: '多数据源加权',
  firestone: 'Firestone 公开数据',
  hsreplay: 'HSReplay 公开数据',
  hsbox: '网易炉石盒子',
};

const DRAFT_SOURCE_SHORT_LABELS: Record<ArenaDraftSource, string> = {
  fusion: '多源加权',
  firestone: 'Firestone',
  hsreplay: 'HSReplay',
  hsbox: '网易盒子',
};

export function arenaDraftSourceLabel(source: ArenaDraftSource): string {
  return DRAFT_SOURCE_LABELS[source] || '多数据源加权';
}

export function arenaDraftSourceShortLabel(source: ArenaDraftSource): string {
  return DRAFT_SOURCE_SHORT_LABELS[source] || '多源加权';
}

export function readGameClientStatus(status?: Partial<StatusSnapshot> | null): {
  hsRunning: boolean;
  bnetRunning: boolean;
} {
  const services = Array.isArray(status?.live_services) ? status.live_services : [];
  const hsSvc = services.find((s) => s.key === 'hearthstone');
  const bnetSvc = services.find((s) => s.key === 'battlenet');
  const hsRunning = hsSvc
    ? Boolean(hsSvc.running)
    : Boolean(status?.liveness?.process && status.liveness.process !== 'stopped');
  const bnetRunning = Boolean(bnetSvc?.running);
  return { hsRunning, bnetRunning };
}

function buildHearthstoneRows(hsRunning: boolean, bnetRunning: boolean): BoxPreflightStatusRow[] {
  return [
    {
      label: '《炉石传说》客户端',
      ok: hsRunning,
      text: hsRunning ? '● 已运行' : '● 未启动',
      color: hsRunning ? 'success' : 'warning',
    },
    {
      label: '战网客户端 (Battle.net)',
      ok: bnetRunning,
      text: bnetRunning ? '● 已运行' : '● 未启动',
      color: bnetRunning ? 'success' : 'default',
    },
  ];
}

export function evaluateArenaBoxPreflight({
  intent,
  draftSource,
  isWin,
  boxStatus,
  hsRunning = true,
  bnetRunning = false,
}: ArenaBoxPreflightInput): ArenaBoxPreflightResult {
  const boxRunning = Boolean(boxStatus?.running);
  const boxHung = Boolean(boxRunning && boxStatus?.hung);
  const cdpReady = Boolean(boxStatus?.cdp_ready);
  const requiresBox = Boolean(isWin && (intent === 'battle' || draftSource === 'hsbox'));
  const needsHearthstone = !hsRunning;
  const needsBoxAction = Boolean(requiresBox && (!boxRunning || boxHung || !cdpReady));
  const ready = !needsHearthstone && !needsBoxAction;
  const forceRestart = boxHung;
  const canFallbackDraftOnly =
    !needsHearthstone && needsBoxAction && intent === 'battle' && draftSource !== 'hsbox';
  const canLaunchBattlenetOnly = needsHearthstone && !bnetRunning;
  const sourceLabel = arenaDraftSourceLabel(draftSource);

  const boxRows: BoxPreflightStatusRow[] = [
    {
      label: '网易炉石盒子进程',
      ok: boxRunning && !boxHung,
      text: boxHung ? '● 窗口无响应（卡死）' : boxRunning ? '● 已运行' : '● 未启动',
      color: boxHung ? 'error' : boxRunning ? 'success' : 'warning',
    },
    {
      label: '盒子 DOM 通道',
      ok: cdpReady && !boxHung,
      text: boxHung ? '● 需清理重连' : cdpReady ? '● 已就绪' : '● 未就绪',
      color: boxHung ? 'warning' : cdpReady ? 'success' : 'default',
    },
  ];

  if (needsHearthstone && !needsBoxAction) {
    return {
      requiresBox,
      needsHearthstone: true,
      needsBoxAction: false,
      hsRunning: false,
      bnetRunning,
      boxRunning,
      boxHung,
      cdpReady,
      ready: false,
      forceRestart: false,
      canFallbackDraftOnly: false,
      canLaunchBattlenetOnly,
      title: '需要先启动《炉石传说》',
      description: '检测到《炉石传说》客户端尚未运行，请先通过战网启动炉石，待进入游戏界面后再开始。',
      primaryActionLabel: '启动炉石',
      statusRows: buildHearthstoneRows(false, bnetRunning),
    };
  }

  if (needsHearthstone && needsBoxAction) {
    return {
      requiresBox,
      needsHearthstone: true,
      needsBoxAction: true,
      hsRunning: false,
      bnetRunning,
      boxRunning,
      boxHung,
      cdpReady,
      ready: false,
      forceRestart,
      canFallbackDraftOnly: false,
      canLaunchBattlenetOnly,
      title: '启动前环境未就绪',
      description:
        intent === 'battle' && draftSource !== 'hsbox'
          ? `当前选牌源为「${sourceLabel}」，需先启动《炉石传说》并就绪网易炉石盒子 DOM 通道以衔接对局评测。`
          : '检测到《炉石传说》与网易炉石盒子 DOM 通道尚未就绪，可点击下方按钮一并拉起。',
      primaryActionLabel: boxHung ? '强杀盒子残留并启动炉石' : '一键启动炉石与盒子',
      statusRows: [...buildHearthstoneRows(false, bnetRunning), ...boxRows],
    };
  }

  const title = boxHung
    ? '检测到网易炉石盒子无响应'
    : boxRunning
      ? '需要开启炉石盒子 DOM 通道'
      : '需要先启动网易炉石盒子';

  let description = '';
  if (boxHung) {
    description =
      '检测到网易炉石盒子窗口已卡死无响应，将先强制结束旧进程并清理 CEF 残留子进程，再以 DOM 模式重新拉起。';
  } else if (intent === 'battle') {
    description =
      draftSource === 'hsbox'
        ? '当前使用网易炉石盒子进行选牌与对局实测，需要先启动盒子并连接 DOM 通道。'
        : `当前选牌源为「${sourceLabel}」，选满 30 张后将由网易炉石盒子 DOM 衔接对局评测。`;
  } else if (intent === 'advisor') {
    description = '当前参考源为「网易炉石盒子」，需要先启动盒子并连接 DOM 通道以读取选牌推荐。';
  } else {
    description = '当前选牌源为「网易炉石盒子」，需要先启动盒子并连接 DOM 通道。';
  }

  const primaryActionLabel = boxHung
    ? '强杀残留并重启开始'
    : boxRunning
      ? '重启盒子开启 DOM 并开始'
      : '一键启动盒子并开始';

  return {
    requiresBox,
    needsHearthstone: false,
    needsBoxAction,
    hsRunning,
    bnetRunning,
    boxRunning,
    boxHung,
    cdpReady,
    ready,
    forceRestart,
    canFallbackDraftOnly,
    canLaunchBattlenetOnly: false,
    title,
    description,
    primaryActionLabel,
    statusRows: boxRows,
  };
}

export function evaluateLadderBoxPreflight({
  decisionMode,
  isWin,
  boxStatus,
  hsRunning = true,
  bnetRunning = false,
}: LadderBoxPreflightInput): LadderBoxPreflightResult {
  const boxRunning = Boolean(boxStatus?.running);
  const boxHung = Boolean(boxRunning && boxStatus?.hung);
  const cdpReady = Boolean(boxStatus?.cdp_ready);
  const isBoxMode = decisionMode === 'box_dom' || decisionMode === 'box_ocr';
  const requiresBox = Boolean(isWin && isBoxMode);
  const requiresDom = decisionMode === 'box_dom';
  const launchMode: 'dom' | 'ocr' = requiresDom ? 'dom' : 'ocr';
  const needsHearthstone = !hsRunning;
  const needsBoxAction = Boolean(
    requiresBox && (!boxRunning || boxHung || (requiresDom && !cdpReady))
  );
  const ready = !needsHearthstone && !needsBoxAction;
  const canLaunchBattlenetOnly = needsHearthstone && !bnetRunning;

  if (ready) {
    return {
      requiresBox,
      requiresDom,
      needsHearthstone: false,
      needsBoxAction: false,
      hsRunning,
      bnetRunning,
      launchMode,
      boxRunning,
      boxHung,
      cdpReady,
      ready: true,
      forceRestart: false,
      canLaunchBattlenetOnly: false,
      title: '',
      description: '',
      primaryActionLabel: '',
      statusRows: [],
    };
  }

  if (needsHearthstone && !needsBoxAction) {
    return {
      requiresBox,
      requiresDom,
      needsHearthstone: true,
      needsBoxAction: false,
      hsRunning: false,
      bnetRunning,
      launchMode,
      boxRunning,
      boxHung,
      cdpReady,
      ready: false,
      forceRestart: false,
      canLaunchBattlenetOnly,
      title: '需要先启动《炉石传说》',
      description: '检测到《炉石传说》客户端尚未运行，请先通过战网启动炉石，待进入游戏界面后再开始评测。',
      primaryActionLabel: '启动炉石',
      statusRows: buildHearthstoneRows(false, bnetRunning),
    };
  }

  const boxRows: BoxPreflightStatusRow[] = requiresDom
    ? [
        {
          label: '网易炉石盒子进程',
          ok: boxRunning && !boxHung,
          text: boxHung ? '● 窗口无响应（卡死）' : boxRunning ? '● 已运行' : '● 未启动',
          color: boxHung ? 'error' : boxRunning ? 'success' : 'warning',
        },
        {
          label: '盒子 DOM 通道',
          ok: cdpReady && !boxHung,
          text: boxHung ? '● 需清理重连' : cdpReady ? '● 已就绪' : '● 未监听',
          color: boxHung ? 'warning' : cdpReady ? 'success' : 'default',
        },
      ]
    : [
        {
          label: '网易炉石盒子进程',
          ok: boxRunning && !boxHung,
          text: boxHung ? '● 窗口无响应（卡死）' : boxRunning ? '● 已运行' : '● 未启动',
          color: boxHung ? 'error' : boxRunning ? 'success' : 'warning',
        },
        {
          label: '识别方式',
          ok: true,
          text: '● 画面 OCR（免 DOM 通道）',
          color: 'processing',
        },
      ];

  if (needsHearthstone && needsBoxAction) {
    return {
      requiresBox: true,
      requiresDom,
      needsHearthstone: true,
      needsBoxAction: true,
      hsRunning: false,
      bnetRunning,
      launchMode,
      boxRunning,
      boxHung,
      cdpReady,
      ready: false,
      forceRestart: boxHung,
      canLaunchBattlenetOnly,
      title: '启动前环境未就绪',
      description: requiresDom
        ? '当前为「网易炉石盒子 · DOM 直读」模式，检测到《炉石传说》与盒子 DOM 通道尚未就绪，可点击下方按钮一并拉起。'
        : '当前为「网易炉石盒子 · OCR 面板识别」模式，检测到《炉石传说》与炉石盒子尚未就绪，可点击下方按钮一并拉起。',
      primaryActionLabel: boxHung ? '强杀盒子残留并启动炉石' : '一键启动炉石与盒子',
      statusRows: [...buildHearthstoneRows(false, bnetRunning), ...boxRows],
    };
  }

  if (requiresDom) {
    return {
      requiresBox: true,
      requiresDom: true,
      needsHearthstone: false,
      needsBoxAction: true,
      hsRunning,
      bnetRunning,
      launchMode: 'dom',
      boxRunning,
      boxHung,
      cdpReady,
      ready: false,
      forceRestart: boxHung,
      canLaunchBattlenetOnly: false,
      title: boxHung
        ? '检测到网易炉石盒子无响应'
        : boxRunning
          ? '需要开启炉石盒子 DOM 通道'
          : '需要先启动网易炉石盒子',
      description: boxHung
        ? '检测到网易炉石盒子窗口已卡死无响应，将先强制结束旧进程并清理 CEF 残留子进程，再以 DOM 模式重新拉起。'
        : boxRunning
          ? '当前为「网易炉石盒子 · DOM 直读」模式，检测到盒子正在运行但 DOM 通道尚未监听，需以 DOM 模式重启盒子后再开始。'
          : '当前为「网易炉石盒子 · DOM 直读」模式，需要先以 DOM 模式启动盒子并连接通道后才能开始评测。',
      primaryActionLabel: boxHung
        ? '强杀残留并重启开始'
        : boxRunning
          ? '重启盒子开启 DOM 并开始'
          : '一键启动盒子并开始',
      statusRows: boxRows,
    };
  }

  // OCR mode: only requires the HSBox process to be running and responsive (no CDP/DOM port needed)
  return {
    requiresBox: true,
    requiresDom: false,
    needsHearthstone: false,
    needsBoxAction: true,
    hsRunning,
    bnetRunning,
    launchMode: 'ocr',
    boxRunning,
    boxHung,
    cdpReady,
    ready: false,
    forceRestart: boxHung,
    canLaunchBattlenetOnly: false,
    title: boxHung ? '检测到网易炉石盒子无响应（OCR 模式）' : '需要先启动网易炉石盒子（OCR 模式）',
    description: boxHung
      ? '检测到网易炉石盒子窗口已卡死无响应，将先强制结束旧进程并清理 CEF 残留子进程，再按 OCR 模式重新拉起。'
      : '当前为「网易炉石盒子 · OCR 面板识别」模式，仅需普通启动炉石盒子并打开推荐面板，无需连接 DOM 通道。',
    primaryActionLabel: boxHung ? '强杀残留并重启开始' : '一键启动盒子并开始',
    statusRows: boxRows,
  };
}

export type EnvChipState = 'ok' | 'warn' | 'error' | 'off';

export interface EnvStatusChipItem {
  key: 'hearthstone' | 'battlenet' | 'hsbox';
  chipLabel: string;
  fullLabel: string;
  state: EnvChipState;
  detail: string;
}

export interface EnvStatusSummaryInput {
  connected: boolean;
  isWin: boolean;
  cockpitMode: 'ladder' | 'arena';
  decisionMode: LadderDecisionMode;
  status: StatusSnapshot;
  hsProcessAlive: boolean;
}

export function buildEnvironmentStatusChips({
  connected,
  isWin,
  cockpitMode,
  decisionMode,
  status,
  hsProcessAlive,
}: EnvStatusSummaryInput): EnvStatusChipItem[] {
  const services = Array.isArray(status.live_services) ? status.live_services : [];
  const hsSvc = services.find((s) => s.key === 'hearthstone');
  const bnetSvc = services.find((s) => s.key === 'battlenet');

  const hsRunning = connected && (hsSvc ? Boolean(hsSvc.running) : hsProcessAlive);
  const hsWin = isWin && connected ? status.hs_window_size : null;
  const hsDetail = !connected
    ? '本地后端未连接'
    : hsRunning
      ? hsWin
        ? `运行中（${hsWin.width}×${hsWin.height}）`
        : hsSvc?.detail || '《炉石传说》运行中'
      : hsSvc?.detail || '《炉石传说》未启动';

  const bnetRunning = connected && Boolean(bnetSvc?.running);
  const bnetDetail = !connected
    ? '本地后端未连接'
    : bnetRunning
      ? bnetSvc?.detail || '战网客户端运行中'
      : bnetSvc?.detail || '战网客户端未启动';

  const chips: EnvStatusChipItem[] = [
    {
      key: 'hearthstone',
      chipLabel: '炉石',
      fullLabel: '《炉石传说》客户端',
      state: hsRunning ? 'ok' : 'off',
      detail: hsDetail,
    },
    {
      key: 'battlenet',
      chipLabel: '战网',
      fullLabel: '战网客户端 (Battle.net)',
      state: bnetRunning ? 'ok' : 'off',
      detail: bnetDetail,
    },
  ];

  if (isWin) {
    const boxRunning = connected && Boolean(status.box_status?.running);
    const boxHung = connected && boxRunning && Boolean(status.box_status?.hung);
    const cdpReady = connected && Boolean(status.box_status?.cdp_ready);
    const expectDom = cockpitMode === 'arena' || decisionMode !== 'box_ocr';

    let boxState: EnvChipState = 'off';
    let boxChipLabel = '盒子';
    let boxDetail = !connected ? '本地后端未连接' : '未启动（点击开始时检测并引导）';

    if (boxRunning) {
      if (boxHung) {
        boxState = 'error';
        boxChipLabel = '盒子无响应';
        boxDetail = '窗口已卡死无响应（点击开始将强杀残留并重启，也可点右侧退出盒子）';
      } else if (!expectDom) {
        boxState = 'ok';
        boxChipLabel = '盒子 OCR';
        boxDetail = '运行中（OCR 面板识别 · 免 DOM 通道）';
      } else if (cdpReady) {
        boxState = 'ok';
        boxChipLabel = '盒子 DOM';
        boxDetail = '运行中（DOM 通道已就绪）';
      } else {
        boxState = 'warn';
        boxChipLabel = '盒子(无DOM)';
        boxDetail = '运行中，但 DOM 通道未监听（点击开始时检测并引导）';
      }
    }

    chips.push({
      key: 'hsbox',
      chipLabel: boxChipLabel,
      fullLabel: '网易炉石盒子',
      state: boxState,
      detail: boxDetail,
    });
  }

  return chips;
}
