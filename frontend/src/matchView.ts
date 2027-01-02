import type { LogEntry, StatusSnapshot } from './types';

export interface Operation {
  time: string;
  action: string;
  result: '执行中' | '待确认' | '成功' | '未确认' | '失败' | '已跳过';
}

function textOf(entry: LogEntry) {
  return (entry.clean || entry.msg || entry.text || '').trim();
}

function timeOf(entry: LogEntry) {
  return entry.t || entry.time || entry.ts || '';
}

export function parseLatestStrategy(
  logs: LogEntry[],
  options?: { allowBoxFallback?: boolean },
) {
  const allowBoxFallback = Boolean(options?.allowBoxFallback);
  const plan = {
    turn: null as number | null,
    winProb: null as number | null,
    lethal: false,
    steps: [] as string[],
    mulliganSummary: '',
    timestamp: '',
  };
  for (let i = logs.length - 1; i >= 0; i--) {
    const line = textOf(logs[i]);
    if (/The last game last for|AI 实测结束|实盘评测停止|自动化结束|正在匹配对手|等待对手操作|对手回合开始/.test(line)) break;
    if (/\[(策略换牌|换牌推荐)\]/.test(line)) {
      plan.mulliganSummary = line.replace(/^.*\[(策略换牌|换牌推荐)\]\s*/, '');
      break;
    }
    const isPilotStrategy = line.includes('[策略推荐]') && !line.includes('[策略推荐][竞技场]');
    const isBoxRecommendation = allowBoxFallback && line.includes('[推荐]') && !isPilotStrategy && !line.includes('[竞技场]');
    if (!isPilotStrategy && !isBoxRecommendation) continue;
    if (isPilotStrategy && /动作实体已失效|等待下一帧重算/.test(line)) continue;
    if (isBoxRecommendation) {
      const prob = line.match(/(?:AI)?(?:预估)?胜率\s*[:：]?\s*([\d.]+)%/);
      const boxBody = line.replace(/^.*?\[推荐\]\s*/, '').replace(/^原文[：:]\s*/, '').trim();
      if (!boxBody) continue;
      plan.winProb = prob ? Number(prob[1]) : null;
      plan.timestamp = timeOf(logs[i]);
      plan.steps = [boxBody];
      break;
    }
    const turn = line.match(/(?:\]\s*T|回合\s*)(\d+)/);
    const prob = line.match(/胜率\s*([\d.]+)%/);
    plan.turn = turn ? Number(turn[1]) : null;
    plan.winProb = prob ? Number(prob[1]) : null;
    plan.timestamp = timeOf(logs[i]);
    plan.lethal = line.includes('斩杀');
    const content = line.replace(/^.*?\[策略推荐\]\s*(?:T\d+\s*)?/, '');
    const body = content.replace(/^[^：:]+[：:]\s*/, '').trim();
    if (content.startsWith('换牌决策')) {
      plan.mulliganSummary = body;
      break;
    }
    const route = body.split(/\s*[|｜]\s*(?:当前执行|当前推荐|备选)/)[0];
    // A target arrow belongs to its action. Only a numbered arrow starts another step.
    plan.steps = route.split(/\s*(?:→|->)\s*(?=\d+\.\s)/)
      .map(step => step.replace(/^\d+\.\s*/, '').trim()).filter(Boolean);
    break;
  }
  return plan;
}

function operationRows(logs: LogEntry[], options?: { isBoxMode?: boolean }) {
  const isBoxMode = Boolean(options?.isBoxMode);
  const rows: Operation[] = [];
  for (const entry of logs) {
    const line = textOf(entry);
    const start = line.match(/\[执行\]\s*(.+)/);
    const last = rows.at(-1);
    const pending = last && (last.result === '执行中' || last.result === '待确认');
    if (start) {
      if (pending) last.result = '未确认';
      const retry = last?.result === '未确认' && last.action.replace(/^重试 · /, '') === start[1];
      rows.push({ time: timeOf(entry), action: (retry ? '重试 · ' : '') + start[1], result: '执行中' });
    } else if (pending) {
      if (line.includes('[操作确认]')) last.result = '成功';
      else if (line.includes('[操作失败]')) last.result = '失败';
      else if (line.includes('拉黑跳过')) last.result = '已跳过';
      else if (line.includes('未确认')) last.result = '未确认';
      else if (line.includes('执行结果：')) {
        if (isBoxMode && /执行结果：已(?:执行|选择|请求|使用|攻击|结束|点击|提交|交易|预备)/.test(line)) {
          last.result = '成功';
        } else {
          last.result = '待确认';
        }
      }
    }
  }
  return rows.slice(-5);
}

function standbyPresentation(
  status: StatusSnapshot,
  fsmState: string,
  automatic: boolean,
): { phase: string; hint: string } {
  if (!automatic) {
    return {
      phase: '备战待命',
      hint: '进入对局后将实时展示打法推荐',
    };
  }
  if (status.starting && !status.running) {
    return {
      phase: '准备中',
      hint: '正在初始化引擎与对局状态…',
    };
  }
  switch (fsmState) {
    case 'Main Menu':
    case 'Wait Main Menu':
      return { phase: '主界面', hint: '正在主界面进入传统对战…' };
    case 'Choosing Hero':
      return { phase: '备战选牌', hint: '正在确认套牌并准备开始匹配…' };
    case 'Match Opponent':
      return { phase: '匹配对手', hint: '正在搜寻对手，请稍候…' };
    case 'Quitting Battle':
      return { phase: '对局结算', hint: '正在结算本局并准备下一场…' };
    case 'Leave HS':
      return { phase: '等待炉石', hint: '等待炉石传说窗口就绪…' };
    case 'Error':
      return { phase: '状态恢复', hint: '正在检测画面并尝试恢复状态…' };
    default:
      return {
        phase: status.match?.state_label || status.state_label || '备战中',
        hint: '正在等待进入对局…',
      };
  }
}

export function matchView(status: StatusSnapshot | null, logs: LogEntry[]) {
  const match = status?.match;
  const isStandby = Boolean(match?.standby);
  const isArenaMatch = Boolean(match?.arena);
  const active = Boolean(
    status?.running || status?.starting || status?.advising || (isArenaMatch && status?.arena?.running)
  );
  if (!match || !active || (!status?.in_game && !isStandby)) return null;
  const automatic = isArenaMatch
    ? Boolean(status.arena?.running && !status.arena?.advising_only)
    : Boolean((status.running || status.starting) && !status.advising);
  const effectiveStrategyKey = isArenaMatch
    ? String(match.combat_strategy || status.arena?.combat_strategy || status.strategy?.key || 'rule:midrange')
    : status.strategy.key;
  const isBoxMode = effectiveStrategyKey === 'hsbox';
  const isSdkStrategy = /^(?:rule|ext|http|agent):/.test(effectiveStrategyKey);
  const arenaHero = status.arena?.hero_class_zh ? `竞技场 · ${status.arena.hero_class_zh}` : '竞技场对战';
  const boxModeSuffix = status.box_dom?.enabled === false ? '盒子 OCR' : '盒子 DOM';
  const deckLabel = isArenaMatch
    ? isBoxMode
      ? `${arenaHero} · ${boxModeSuffix}`
      : arenaHero
    : isBoxMode
      ? boxModeSuffix
      : isSdkStrategy && status.strategy?.label
        ? status.strategy.label
            .replace(/^(?:外部策略|内置规则|远程策略|Coding\s*Agent)\s*·\s*/i, '')
            .replace(/\s+v\d[\w.-]*$/, '')
            .trim() || (effectiveStrategyKey.startsWith('agent:') ? '本地 MCP 实时接管' : effectiveStrategyKey)
        : effectiveStrategyKey.startsWith('agent:')
          ? '本地 MCP 实时接管'
          : effectiveStrategyKey.replace(/^hearthpilot:/, '');
  const stopAfterGame = Boolean(
    isArenaMatch ? (match.stop_after_game ?? status.arena?.stop_after_game) : status.stop_after_game
  );

  if (isStandby) {
    const fsmState = match.fsm_state || status.state || '';
    const { phase, hint } = standbyPresentation(status, fsmState, automatic);
    const recentEvents: { time: string; text: string }[] = [];
    for (const entry of logs.slice(-24)) {
      const line = textOf(entry);
      if (!line) continue;
      let text = '';
      if (/开始匹配|已点「开始匹配」/.test(line)) text = '已点击开始匹配';
      else if (/选择套牌界面|进入匹配/.test(line)) text = '已进入选套牌界面';
      else if (/正在进入传统对战|进入传统对战/.test(line)) text = '正在进入传统对战';
      else if (/你赢得了这场对战/.test(line)) text = '上局胜利，准备下一局';
      else if (/你输掉了这场对战/.test(line)) text = '上局结束，准备下一局';
      else if (['WARN', 'ERROR'].includes(entry.eff_level || entry.level)) text = line;
      if (text && recentEvents.at(-1)?.text !== text) recentEvents.push({ time: timeOf(entry), text });
    }
    return {
      id: match.id,
      arena: isArenaMatch,
      stopAfterGame,
      standby: true,
      statusHint: hint,
      automatic,
      deck: deckLabel,
      // Match macOS layout across all modes (including HSBox DOM/OCR): keep HPC HUD on top-left
      // above Opponent Tracker, leaving the full-height right column exclusively for Player Deck.
      dockRight: false,
      turn: null as number | null,
      phase,
      plan: parseLatestStrategy([]),
      operations: [] as Operation[],
      events: recentEvents.slice(-2),
      window: match.window,
      controlHandoff: status.control_handoff ?? null,
    };
  }

  let current: LogEntry[];
  if (isArenaMatch) {
    let startIdx = Math.max(0, logs.length - 160);
    for (let i = logs.length - 1; i >= 0; i--) {
      const line = textOf(logs[i]);
      if (/本局算法[：:]|\[执行\]\[竞技场\]\s*点击「开始」/.test(line)) {
        startIdx = i + 1;
        break;
      }
    }
    current = logs.slice(startIdx).filter((entry) => !textOf(entry).includes('[竞技场]'));
  } else {
    current = logs.filter((entry) => entry.match_id === match.id);
  }
  const opponent = !match.mulligan && match.our_turn === false;
  let plan = parseLatestStrategy(current, { allowBoxFallback: isBoxMode });
  if (!automatic && plan.timestamp && !match.recommendation) plan = parseLatestStrategy([]);
  if (!automatic && match.recommendation) {
    plan = parseLatestStrategy(
      [{ level: 'INFO', t: plan.timestamp, msg: match.recommendation }],
      { allowBoxFallback: isBoxMode },
    );
  }
  const lastPlanWinProb = plan.winProb;
  if (opponent || (match.turn && plan.turn && plan.turn !== match.turn)) plan = parseLatestStrategy([]);
  if (!match.mulligan && plan.winProb == null) {
    const domWinRate =
      isBoxMode && status.box_context?.connected !== false ? status.box_context?.win_rate : null;
    const concedeWinRate = status.concede_detect?.rate;
    const fallbackWinRate =
      typeof domWinRate === 'number' && Number.isFinite(domWinRate) && domWinRate >= 0 && domWinRate <= 100
        ? domWinRate
        : typeof concedeWinRate === 'number' && Number.isFinite(concedeWinRate) && concedeWinRate >= 0 && concedeWinRate <= 100
          ? concedeWinRate
          : typeof lastPlanWinProb === 'number' && Number.isFinite(lastPlanWinProb) && lastPlanWinProb >= 0 && lastPlanWinProb <= 100
            ? lastPlanWinProb
            : null;
    if (fallbackWinRate !== null) {
      plan = { ...plan, winProb: fallbackWinRate };
    }
  }
  const events: { time: string; text: string }[] = [];
  for (const entry of current) {
    const line = textOf(entry);
    if (/\[执行\]|\[操作确认\]|\[操作失败\]|执行结果：|未确认/.test(line)) continue;
    let text = '';
    if (/发现\/技能选择/.test(line)) text = '触发发现或技能选择';
    else if (/等待对手操作|对手回合开始/.test(line)) text = '对手回合开始';
    else if (/轮到己方操作|我方回合开始|我方出牌阶段/.test(line)) text = '我方回合开始';
    else if (/换牌决策|起手换牌|策略换牌/.test(line)) text = '起手换牌';
    else if (/抽到 \d+ 张牌/.test(line)) text = line.split('，')[0];
    else if (['WARN', 'ERROR'].includes(entry.eff_level || entry.level)) text = line;
    if (text && events.at(-1)?.text !== text) events.push({ time: timeOf(entry), text });
  }
  return {
    id: match.id,
    arena: isArenaMatch,
    stopAfterGame,
    standby: false,
    statusHint: '',
    automatic,
    deck: deckLabel,
    // Match macOS layout across all modes (including HSBox DOM/OCR): keep HPC HUD on top-left
    // above Opponent Tracker, leaving the full-height right column exclusively for Player Deck.
    dockRight: false,
    turn: match.turn || plan.turn,
    phase: match.mulligan ? '起手换牌' : opponent ? '对手回合' : '我方回合',
    plan,
    operations: automatic ? operationRows(current, { isBoxMode }) : [],
    events: events.slice(automatic ? -2 : -3),
    window: match.window,
    controlHandoff: status.control_handoff ?? null,
  };
}

function currentArenaLogs(logs: LogEntry[]) {
  let startIdx = 0;
  for (let i = logs.length - 1; i >= 0; i--) {
    const line = textOf(logs[i]);
    if (/\[竞技场\]\s*启动(?:只读选牌助手|选牌与对局实测|选牌实测|自动选牌)/.test(line)) {
      startIdx = i;
      break;
    }
  }
  return logs.slice(startIdx).filter((entry) => textOf(entry).includes('[竞技场]'));
}

function cleanArenaActionText(raw: string) {
  return raw
    .replace(/\s*\(\d+\s*,\s*\d+\)\s*$/, '')
    .replace(/^点击第\s*(\d+)\s*号位「([^」]+)」$/, '选择 #$1「$2」')
    .replace(/^战败编辑套牌（已剔\s*([^）]+)）[：:]\s*尝试移除「([^」]+)」$/, '剔除「$2」($1)')
    .replace(/^主菜单点击/, '点击')
    .replace(/^启动画面点击/, '点击')
    .replace(/^自动点击/, '点击')
    .replace(/^自动使用\s*/, '使用 ')
    .replace(/^本轮竞技场结束，点击/, '点击')
    .trim();
}

function arenaOperationRows(arenaLogs: LogEntry[]): Operation[] {
  const rows: Operation[] = [];
  for (const entry of arenaLogs) {
    const line = textOf(entry);
    const start = line.match(/\[执行\]\[竞技场\]\s*(.+)/);
    const last = rows.at(-1);
    const pending = last && (last.result === '执行中' || last.result === '待确认');
    if (start) {
      const clean = cleanArenaActionText(start[1]);
      const isSequentialSweep = /点击开启.*奖励包|对局结算点击继续/.test(clean);
      if (pending) {
        const prevClean = last.action.replace(/^重试 · /, '');
        last.result = !isSequentialSweep && prevClean === clean ? '未确认' : '成功';
      }
      const retry =
        !isSequentialSweep &&
        last?.result === '未确认' &&
        last.action.replace(/^重试 · /, '') === clean;
      rows.push({
        time: timeOf(entry),
        action: (retry ? '重试 · ' : '') + clean,
        result: '执行中',
      });
    } else if (pending) {
      const level = entry.eff_level || entry.level;
      if (
        ['WARN', 'ERROR'].includes(level) &&
        /未推进|失败|未检测到|安全暂停|安全停止|金币不足|未能确认|上限/.test(line)
      ) {
        last.result = '失败';
      } else if (
        /\[操作确认\]\[竞技场\]|\[策略推荐\]\[竞技场\]|等待手动入场|已进入选牌画面|已完成选牌|对局结束|奖励已结算/.test(line)
      ) {
        last.result = '成功';
      }
    }
  }
  return rows.slice(-4);
}

function arenaEventRows(arenaLogs: LogEntry[], standby: boolean, automatic: boolean) {
  const events: { time: string; text: string }[] = [];
  for (const entry of arenaLogs) {
    const line = textOf(entry);
    if (!line || line.includes('[执行][竞技场]') || line.includes('[操作确认][竞技场]')) continue;
    let text = '';
    const statsMatch = line.match(/公开竞技场胜率库已就绪[：:]\s*(\d+)\s*张当期卡牌、(\d+)\s*组传说组合包/);
    const multiStatsMatch = line.match(/多源公开数据已就绪[：:]\s*([^\r\n]+)/);
    const recMatch = line.match(
      /\[(?:策略推荐\]\[竞技场|竞技场建议)\]\s*(\S+)\s*第\s*(\d+)\s*抓.*→\s*推荐「([^」]+)」/,
    );
    const matchEnd = line.match(/\[竞技场\]\s*(?:第\s*\d+\s*局)?对局结束（([^）]+)）/);
    if (statsMatch) {
      text = `胜率库就绪（${statsMatch[1]}卡/${statsMatch[2]}包）`;
    } else if (multiStatsMatch) {
      text = `胜率库就绪（${multiStatsMatch[1].replace(/[。.]$/, '')}）`;
    } else if (/已自动降级为本地/.test(line)) {
      text = '已切换离线启发式评分';
    } else if (/等待手动入场/.test(line)) {
      text = '等待手动入场';
    } else if (/已进入选牌画面/.test(line)) {
      text = '已进入选牌画面';
    } else if (recMatch) {
      const [, recPhase, pickNo, chosenName] = recMatch;
      if (recPhase === 'HERO_PICK') text = `英雄推荐：${chosenName}`;
      else if (recPhase === 'LEGENDARY_PACKAGE_PICK') text = `首抓传说包：${chosenName}`;
      else if (recPhase === 'REDRAFT_PICK') text = `补牌第 ${pickNo} 抓：${chosenName}`;
      else if (recPhase === 'REDRAFT_CUT') text = `建议剔除：${chosenName}`;
      else text = `第 ${pickNo} 抓推荐：${chosenName}`;
    } else if (/已完成选牌/.test(line)) {
      text = '已完成 30/30 选牌';
    } else if (matchEnd) {
      text = `对局结束：${matchEnd[1]}`;
    } else if (['WARN', 'ERROR'].includes(entry.eff_level || entry.level)) {
      text = line.replace(/^.*?\[竞技场\]\s*/, '').trim();
    }
    if (text && events.at(-1)?.text !== text) {
      events.push({ time: timeOf(entry), text });
    }
  }
  return events.slice(standby ? -2 : automatic ? -2 : -3);
}

const ARENA_DRAFT_PHASE_LABELS: Record<string, string> = {
  HERO_PICK: '选择英雄',
  LEGENDARY_PACKAGE_PICK: '传说组合包',
  CARD_PICK: '三选一',
  REDRAFT_PICK: '战败补牌',
  REDRAFT_CUT: '编辑套牌',
};

function arenaPhasePresentation(
  arena: NonNullable<StatusSnapshot['arena']>,
  draftPhase: string,
  active: boolean,
  automatic: boolean,
  entryRequired: boolean,
): { standby: boolean; phaseLabel: string; statusHint: string } {
  if (!active) {
    return {
      standby: true,
      phaseLabel: entryRequired ? '待入场' : '备战待命',
      statusHint: entryRequired ? '等待手动入场' : '',
    };
  }
  if (entryRequired) {
    return {
      standby: true,
      phaseLabel: '待入场',
      statusHint: '等待手动入场',
    };
  }
  if (draftPhase === 'TICKET_ENTRY') {
    return {
      standby: true,
      phaseLabel: '通票入场',
      statusHint: automatic ? '正在检查旅店通票与金币入场…' : '等待进入竞技场选牌画面…',
    };
  }
  if (draftPhase === 'READY_UP') {
    return {
      standby: true,
      phaseLabel: '备战就绪',
      statusHint: arena.stop_after_game
        ? '已预约本局后停止，即将停在备战页'
        : arena.auto_battle
          ? '套牌就绪，准备点击「开始」进入对局…'
          : '30/30 选牌完成，停在备战页',
    };
  }
  if (draftPhase === 'MATCHING') {
    return {
      standby: true,
      phaseLabel: '匹配对手',
      statusHint: '正在搜寻竞技场对手，请稍候…',
    };
  }
  if (draftPhase === 'POST_GAME') {
    return {
      standby: true,
      phaseLabel: '对局结算',
      statusHint: arena.stop_after_game
        ? '本局已结束，结算后将优雅停止…'
        : '正在结算本局并准备下一场…',
    };
  }
  if (draftPhase === 'REWARDS') {
    return {
      standby: true,
      phaseLabel: '领取奖励',
      statusHint: '本轮竞技场结束，正在结算奖励…',
    };
  }
  if (draftPhase === 'ENTERING') {
    if (arena.starting && !arena.running) {
      return { standby: true, phaseLabel: '准备中', statusHint: '正在初始化公开胜率库与选牌状态…' };
    }
    switch (arena.stage) {
      case 'launching_hs':
        return { standby: true, phaseLabel: '等待炉石', statusHint: '等待炉石加载进入主界面…' };
      case 'main_menu':
        return { standby: true, phaseLabel: '主界面', statusHint: '正在主界面进入竞技模式…' };
      case 'mode_select':
        return { standby: true, phaseLabel: '选择模式', statusHint: '正在确认竞技场模式…' };
      case 'resume_draft':
        return { standby: true, phaseLabel: '恢复选牌', statusHint: '检测到进行中的竞技场轮次，正在点击「继续」恢复选牌…' };
      default:
        return {
          standby: true,
          phaseLabel: automatic ? '备战中' : '备战待命',
          statusHint: automatic ? '正在识别炉石竞技场画面…' : '进入选牌画面后将实时展示评分',
        };
    }
  }
  return {
    standby: false,
    phaseLabel: ARENA_DRAFT_PHASE_LABELS[draftPhase] ?? '三选一',
    statusHint: '',
  };
}

export function overlayView(status: StatusSnapshot | null, logs: LogEntry[]) {
  const match = matchView(status, logs);
  if (match) return { ...match, kind: 'match' as const };

  const arena = status?.arena;
  const draft = arena?.draft_overlay;
  if (arena && draft?.window) {
    const active = Boolean(arena.running || arena.starting);
    const advising = Boolean(arena.advising_only);
    const automatic = Boolean(active && !advising);
    const entryRequired =
      draft.phase === 'TICKET_ENTRY' &&
      (arena.stage === 'awaiting_manual_entry' || (!arena.running && !arena.starting));
    const stopped = ['user_cancel', 'user_immediate'].includes(arena.stopped_reason ?? '');
    const { standby, phaseLabel, statusHint } = arenaPhasePresentation(
      arena,
      draft.phase,
      active,
      automatic,
      entryRequired,
    );
    const modeLabel =
      arena.arena_mode === 'underground'
        ? '地下竞技场'
        : arena.arena_mode === 'normal'
          ? '普通竞技场'
          : '竞技场';
    const deck = arena.hero_class_zh ? `竞技场 · ${arena.hero_class_zh}` : modeLabel;
    const arenaLogs = active ? currentArenaLogs(logs) : [];
    return {
      kind: 'arena' as const,
      id: 'arena-draft',
      phase: draft.phase,
      phaseLabel,
      standby,
      statusHint,
      statusDetail: (arena.stage_note || '').trim(),
      automatic,
      stopAfterGame: Boolean(arena.stop_after_game),
      deck,
      // Keep Arena HUD consistently on the left side (matching Ladder & macOS) so the right side stays dedicated to Player Deck.
      dockRight: false,
      window: draft.window,
      active,
      entryRequired,
      stopped,
      advising,
      draftedCount: arena.drafted_count ?? 0,
      manaCurve: draft.mana_curve ?? {},
      hotkey: status?.hotkey_label || 'Ctrl+Q',
      operations: automatic ? arenaOperationRows(arenaLogs) : ([] as Operation[]),
      events: active ? arenaEventRows(arenaLogs, standby, automatic) : [],
      cards:
        arena.running && draft.phase !== 'TICKET_ENTRY'
          ? [...draft.cards].sort((a, b) => a.slot - b.slot)
          : [],
    };
  }
  return null;
}

export interface OverlaySidebarRect {
  left: number;
  top: number;
  width: number;
  maxHeight: number;
  compact?: boolean;
}

export interface OverlayDraftLayout {
  top: number;
  slotCenters: number[];
  plaqueWidth: number;
}

export type OverlayData = NonNullable<ReturnType<typeof overlayView>> & {
  dark: boolean;
  compact?: boolean;
  draftOffset?: number;
  draftLayout?: OverlayDraftLayout;
  sidebar?: OverlaySidebarRect;
};
