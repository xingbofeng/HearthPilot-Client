import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Alert,
  App as AntdApp,
  Button,
  Input,
  Modal,
  Popconfirm,
  Segmented,
  Space,
  Switch,
  Tag,
  Tooltip,
  Typography,
} from 'antd';
import {
  ArrowsClockwise,
  ChartBar,
  Check,
  CheckCircle,
  Circle,
  Copy,
  Crown,
  Database,
  Eye,
  MagnifyingGlass,
  Play,
  Robot,
  Sparkle,
  Stack,
  Stop,
  Sword,
  TerminalWindow,
  Ticket,
  Timer,
  Trophy,
  Warning,
} from '@phosphor-icons/react';
import { api, detectHostPlatform, forceStopAutomation } from '../api';
import {
  HS_CLASSES,
  type ArenaConfig,
  type ArenaDraftSource,
  type ArenaMode,
  type ArenaStatusResponse,
  type LogEntry,
  type StatusSnapshot,
} from '../types';
import {
  arenaDraftSourceShortLabel,
  evaluateArenaBoxPreflight,
  readGameClientStatus,
  type ArenaLaunchIntent,
} from '../utils/arenaLaunch';

const { Text } = Typography;

interface ArenaCockpitPanelProps {
  connected?: boolean;
  status: StatusSnapshot;
  logs: LogEntry[];
  playerName?: string;
  savedPlayerName?: string;
  onOpenAccountModal?: () => void;
  onUsingBoxChange?: (usingBox: boolean) => void;
  onRefreshStatus: () => Promise<void>;
  onClearLocalLogs: () => void;
}

const MANA_BINS = ['0', '1', '2', '3', '4', '5', '6', '7+'] as const;

const PHASE_LABELS: Record<string, string> = {
  HERO_PICK: '三选一 · 选择英雄',
  LEGENDARY_PACKAGE_PICK: '首抓 · 传说组合包 (1+3)',
  CARD_PICK: '常规轮次 · 卡牌三选一',
  REDRAFT_PICK: '地下战败 · 5 抓补牌',
  REDRAFT_CUT: '地下战败 · 35 剔 5 编辑套牌',
  READY_UP: '套牌就绪 · 准备开战',
};

const DRAFT_MODE_LABELS: Record<string, string> = {
  DRAFTING: '选牌中',
  ACTIVE_DRAFT_DECK: '套牌已就绪',
  REDRAFTING: '战败补牌',
  IN_REWARDS: '奖励结算',
  NO_ACTIVE_DRAFT: '暂无进行中轮次',
};

function classColor(code: string): string {
  const found = HS_CLASSES.find((c) => c.code === code.toUpperCase());
  return found?.color || '#3b82f6';
}

let _cachedArenaStatus: ArenaStatusResponse | null = null;
let _inflightArenaStatus: Promise<ArenaStatusResponse | null> | null = null;

export async function prefetchArenaStatus(): Promise<ArenaStatusResponse | null> {
  if (_inflightArenaStatus) return _inflightArenaStatus;
  _inflightArenaStatus = api
    .getArenaStatus()
    .then((res) => {
      if (res?.ok) {
        _cachedArenaStatus = res;
        return res;
      }
      return null;
    })
    .catch(() => null)
    .finally(() => {
      _inflightArenaStatus = null;
    });
  return _inflightArenaStatus;
}

export const ArenaCockpitPanel: React.FC<ArenaCockpitPanelProps> = ({
  connected = true,
  status,
  logs,
  playerName: playerNameProp,
  savedPlayerName: savedPlayerNameProp,
  onOpenAccountModal,
  onUsingBoxChange,
  onRefreshStatus,
  onClearLocalLogs,
}) => {
  const { message } = AntdApp.useApp();
  const [arenaData, setArenaData] = useState<ArenaStatusResponse | null>(() => _cachedArenaStatus);
  const [busyAction, setBusyAction] = useState<string | null>(null);
  const [boardTab, setBoardTab] = useState<'draft' | 'tiers'>('draft');
  const [boxModalIntent, setBoxModalIntent] = useState<ArenaLaunchIntent | null>(null);
  const [boxModalSnapshot, setBoxModalSnapshot] = useState<StatusSnapshot | null>(null);
  const [boxLaunchFailedOnce, setBoxLaunchFailedOnce] = useState<boolean>(false);

  const savedPlayerName = savedPlayerNameProp ?? (status.config?.name?.trim() || '');
  const playerName = playerNameProp ?? savedPlayerName;

  const [logCategory, setLogCategory] = useState<'ARENA' | 'ALL' | 'WARN'>('ARENA');
  const [logSearch, setLogSearch] = useState<string>('');
  const [autoScroll, setAutoScroll] = useState<boolean>(true);
  const terminalRef = useRef<HTMLDivElement | null>(null);
  const inflightConfigSaveRef = useRef<Promise<void> | null>(null);
  const warmOcrRequestedRef = useRef<boolean>(false);

  const hostPlatform = useMemo(() => detectHostPlatform(), []);
  const isWin = hostPlatform === 'win32';
  const ladderActive = Boolean(status.running || status.starting || status.advising);

  const fetchArenaStatus = useCallback(async () => {
    if (!connected) return;
    try {
      const shouldWarmOcr = isWin && !ladderActive && !warmOcrRequestedRef.current;
      if (shouldWarmOcr) {
        warmOcrRequestedRef.current = true;
      }
      const res = await api.getArenaStatus(shouldWarmOcr ? { warmOcr: true } : undefined);
      if (res?.ok) {
        _cachedArenaStatus = res;
        setArenaData(res);
      }
    } catch {
      // status polling will retry
    }
  }, [connected, isWin, ladderActive]);

  useEffect(() => {
    let active = true;
    let timer: number | undefined;
    const loop = async () => {
      await fetchArenaStatus();
      if (active) {
        const fast = Boolean(status.arena?.running || status.arena?.starting);
        timer = window.setTimeout(loop, fast ? 750 : 1800);
      }
    };
    void loop();
    return () => {
      active = false;
      window.clearTimeout(timer);
    };
  }, [fetchArenaStatus, status.arena?.running, status.arena?.starting]);

  const cfg: ArenaConfig = arenaData?.config || {
    arena_mode: 'normal',
    draft_source: 'fusion',
    auto_battle: false,
    auto_new_ticket: false,
    auto_buy_ticket_gold: false,
    combat_strategy: 'hsbox',
  };

  const undergroundEnabled = Boolean(arenaData?.capabilities?.underground_enabled ?? false);
  const autoBattleEnabled = Boolean(arenaData?.capabilities?.auto_battle_enabled ?? isWin);
  const hsboxDraftEnabled = Boolean(arenaData?.capabilities?.hsbox_draft_enabled ?? isWin);

  const effectiveArenaMode: ArenaMode = undergroundEnabled ? cfg.arena_mode : 'normal';
  const effectiveDraftSource: ArenaDraftSource = (() => {
    const raw = cfg.draft_source;
    if (raw === 'hsbox') return hsboxDraftEnabled ? 'hsbox' : 'fusion';
    if (raw === 'firestone' || raw === 'hsreplay' || raw === 'fusion') return raw;
    return 'fusion';
  })();
  const canAutoBattle = Boolean(autoBattleEnabled);

  const runner = arenaData?.runner || null;
  const pubStats = arenaData?.public_stats || null;
  const isRunning = Boolean(arenaData?.running || arenaData?.starting || status.arena?.running);
  const isAdvising = Boolean(isRunning && (arenaData?.advising_only || runner?.advising_only));
  const isActiveAuto = Boolean(isRunning && !isAdvising);
  const runningAutoBattle = Boolean(
    isActiveAuto && (runner?.auto_battle ?? status.arena?.auto_battle ?? false)
  );
  const stopAfterGame = Boolean(runner?.stop_after_game ?? status.arena?.stop_after_game);
  const ladderBusy = Boolean(status.running || status.starting || status.advising);
  const hsWindowSize = isWin && connected ? status.hs_window_size : null;
  const hsWindowMismatch = Boolean(
    hsWindowSize && (hsWindowSize.width !== 1920 || hsWindowSize.height !== 1080)
  );
  const usingBoxSource = Boolean(
    isWin && (effectiveDraftSource === 'hsbox' || runningAutoBattle)
  );

  useEffect(() => {
    onUsingBoxChange?.(usingBoxSource);
  }, [usingBoxSource, onUsingBoxChange]);

  const battleNameHint = !canAutoBattle
    ? ''
    : !playerName.trim()
      ? '使用「选牌 + 实测」前需填写并保存战网昵称'
      : playerName.trim() !== savedPlayerName
        ? '请先保存战网昵称'
        : '';

  const handleUpdateConfig = async (patch: Partial<ArenaConfig>) => {
    const optimistic: ArenaConfig = { ...cfg, ...patch };
    setArenaData((prev) => {
      const next = prev ? { ...prev, config: optimistic } : prev;
      if (next) _cachedArenaStatus = next;
      return next;
    });
    const task = (async () => {
      try {
        const res = await api.saveArenaConfig(patch);
        if (!res.ok) {
          message.error(res.error || '保存竞技场配置失败');
        }
        await fetchArenaStatus();
      } catch (err) {
        message.error(err instanceof Error ? err.message : '保存竞技场配置异常');
      }
    })();
    inflightConfigSaveRef.current = task;
    await task;
    if (inflightConfigSaveRef.current === task) {
      inflightConfigSaveRef.current = null;
    }
  };

  const handleRefreshPublicStats = async () => {
    setBusyAction('refresh_stats');
    try {
      const res = await api.refreshArenaStats();
      if (res.ok) {
        message.success(res.message || '已更新公开竞技场胜率库');
      } else {
        message.warning(res.error || '公开胜率接口刷新失败，将继续使用缓存或本地启发式评分');
      }
      await fetchArenaStatus();
    } catch (err) {
      message.error(err instanceof Error ? err.message : '刷新公开数据异常');
    } finally {
      setBusyAction(null);
    }
  };

  const handleRelaunchAsAdmin = async () => {
    if (!window.hsDesktop?.relaunchAsAdmin) {
      message.info('请右键应用图标，选择「以管理员身份运行」。');
      return;
    }
    const res = await window.hsDesktop.relaunchAsAdmin();
    if (!res.ok && res.error) {
      message.warning(res.error);
    }
  };

  const handleAlignWindow = async () => {
    setBusyAction('align_window');
    try {
      const res = await api.alignHearthstoneWindow();
      if (!res.ok) {
        message.error(res.error || '调整炉石窗口尺寸失败');
      } else {
        message.success(res.message || '炉石窗口已调整为 1920×1080');
      }
      await onRefreshStatus();
    } catch (err) {
      message.error(err instanceof Error ? err.message : '调整炉石窗口请求异常');
    } finally {
      setBusyAction(null);
    }
  };

  const executeStartArena = async (intent: ArenaLaunchIntent) => {
    const advisingOnly = intent === 'advisor';
    const autoBattle = intent === 'battle';
    if (autoBattle && !canAutoBattle) return;
    if (autoBattle && battleNameHint) {
      message.warning(battleNameHint);
      onOpenAccountModal?.();
      return;
    }
    setBusyAction(
      intent === 'advisor' ? 'advisor' : intent === 'battle' ? 'start_battle' : 'start_draft'
    );
    try {
      if (inflightConfigSaveRef.current) {
        await inflightConfigSaveRef.current;
      }
      const res = await api.startArena({
        arena_mode: effectiveArenaMode,
        draft_source: effectiveDraftSource,
        auto_battle: autoBattle,
        auto_new_ticket: cfg.auto_new_ticket,
        auto_buy_ticket_gold: Boolean(cfg.auto_new_ticket && cfg.auto_buy_ticket_gold),
        combat_strategy: 'hsbox',
        advising_only: advisingOnly,
      });
      if (!res.ok) {
        if (res.need_elevation && window.hsDesktop?.relaunchAsAdmin) {
          Modal.confirm({
            title: '需要管理员权限适配游戏窗口',
            content:
              res.error ||
              '检测到《炉石传说》正以管理员身份运行，需要以管理员身份重启 HPC 后才能传递交互事件。是否立即重启？',
            okText: '以管理员重启',
            cancelText: '取消',
            onOk: () => void handleRelaunchAsAdmin(),
          });
        } else {
          message.error(res.error || '启动竞技场任务失败');
        }
        return;
      }
      message.success(
        res.message ||
          (advisingOnly
            ? '已开启竞技场只读选牌参考'
            : autoBattle
              ? '已启动竞技场选牌与对局实测'
              : '已启动竞技场仅选牌实测')
      );
      await Promise.all([fetchArenaStatus(), onRefreshStatus()]);
    } catch (err) {
      message.error(err instanceof Error ? err.message : '启动竞技场任务异常');
    } finally {
      setBusyAction(null);
    }
  };

  const handleRequestStartArena = async (intent: ArenaLaunchIntent) => {
    if (intent === 'battle') {
      if (!canAutoBattle) return;
      if (battleNameHint) {
        message.warning(battleNameHint);
        onOpenAccountModal?.();
        return;
      }
    }
    const curClients = readGameClientStatus(status);
    let preflight = evaluateArenaBoxPreflight({
      intent,
      draftSource: effectiveDraftSource,
      isWin,
      boxStatus: status.box_status,
      hsRunning: curClients.hsRunning,
      bnetRunning: curClients.bnetRunning,
    });
    if (!preflight.ready) {
      let latestSnapshot: StatusSnapshot = status;
      try {
        const fresh = await api.getStatus();
        if (fresh) {
          latestSnapshot = fresh;
          const freshClients = readGameClientStatus(fresh);
          preflight = evaluateArenaBoxPreflight({
            intent,
            draftSource: effectiveDraftSource,
            isWin,
            boxStatus: fresh.box_status ?? status.box_status,
            hsRunning: freshClients.hsRunning,
            bnetRunning: freshClients.bnetRunning,
          });
        }
      } catch {
        // Keep current snapshot if live status probe fails
      }
      if (!preflight.ready) {
        setBoxLaunchFailedOnce(false);
        setBoxModalSnapshot(latestSnapshot);
        setBoxModalIntent(intent);
        return;
      }
    }
    await executeStartArena(intent);
  };

  const handleModalLaunchBattlenetOnly = async () => {
    setBusyAction('modal_launch_bnet');
    try {
      const res = await api.launchBattlenet();
      await onRefreshStatus();
      if (!res.ok) {
        message.error(res.error || '拉起战网客户端失败');
      } else {
        message.success(res.message || '已拉起战网客户端');
      }
    } catch (err) {
      message.error(err instanceof Error ? err.message : '拉起战网客户端异常');
    } finally {
      setBusyAction(null);
    }
  };

  const handleModalLaunchBoxAndStart = async () => {
    const targetIntent = boxModalIntent;
    const preflight = activeBoxPreflight;
    if (!targetIntent || !preflight) return;
    const forceRestart = Boolean(preflight.forceRestart || boxLaunchFailedOnce);
    setBusyAction('modal_launch_box');
    try {
      if (preflight.needsHearthstone && !preflight.needsBoxAction) {
        const hsRes = await api.launchHearthstone();
        await onRefreshStatus();
        if (!hsRes.ok) {
          message.error(hsRes.error || '拉起《炉石传说》失败');
          return;
        }
        setBoxModalIntent(null);
        setBoxLaunchFailedOnce(false);
        message.success(hsRes.message || '已通过战网拉起《炉石传说》，待游戏进入主界面后再点开始');
        return;
      }

      if (preflight.needsHearthstone) {
        const hsRes = await api.launchHearthstone();
        if (!hsRes.ok) {
          message.warning(hsRes.error || '拉起《炉石传说》失败，将继续处理炉石盒子');
        }
      }

      if (status.box_dom?.enabled === false) {
        await api.setBoxDom(true);
      }
      const res = await api.launchBox('dom', true, forceRestart);
      await onRefreshStatus();
      if (!res.ok) {
        if (res.need_elevation && window.hsDesktop?.relaunchAsAdmin) {
          setBoxModalIntent(null);
          setBoxLaunchFailedOnce(false);
          Modal.confirm({
            title: '需要管理员权限重启炉石盒子',
            content:
              res.error ||
              '网易炉石盒子当前以管理员权限运行，需要以管理员身份重启 HPC 才能开启 DOM 通道。是否立即以管理员重启？',
            okText: '以管理员重启',
            cancelText: '取消',
            onOk: () => void handleRelaunchAsAdmin(),
          });
        } else {
          setBoxLaunchFailedOnce(true);
          message.error(res.error || '启动炉石盒子失败');
        }
        return;
      }
      let latestSnapshot: StatusSnapshot = status;
      let latestBox = (res as { box_status?: StatusSnapshot['box_status'] }).box_status;
      if (!latestBox?.running || latestBox?.hung || !latestBox?.cdp_ready) {
        try {
          const fresh = await api.getStatus();
          if (fresh) {
            latestSnapshot = fresh;
            latestBox = fresh.box_status ?? latestBox;
          }
        } catch {
          // ignore
        }
      }
      setBoxModalSnapshot(
        latestBox ? { ...latestSnapshot, box_status: latestBox } : latestSnapshot
      );
      if (preflight.needsHearthstone) {
        setBoxModalIntent(null);
        setBoxLaunchFailedOnce(false);
        message.success('已拉起炉石盒子并通过战网拉起《炉石传说》，待游戏进入主界面后再点开始');
        return;
      }
      if (latestBox?.running && !latestBox?.hung) {
        setBoxModalIntent(null);
        setBoxLaunchFailedOnce(false);
        setBusyAction(null);
        await executeStartArena(targetIntent);
        return;
      }
      setBoxLaunchFailedOnce(true);
      message.warning('炉石盒子状态尚未就绪，可点「强杀残留并重试」清理残留进程后重拉。');
    } catch (err) {
      setBoxLaunchFailedOnce(true);
      message.error(err instanceof Error ? err.message : '拉起运行环境异常');
    } finally {
      setBusyAction(null);
    }
  };

  const handleForceRestartBox = async () => {
    setBusyAction('force_restart_box');
    try {
      if (status.box_dom?.enabled === false) {
        await api.setBoxDom(true);
      }
      const res = await api.launchBox('dom', true, true);
      await onRefreshStatus();
      if (!res.ok) {
        if (res.need_elevation && window.hsDesktop?.relaunchAsAdmin) {
          Modal.confirm({
            title: '需要管理员权限强制重启炉石盒子',
            content:
              res.error ||
              '网易炉石盒子当前以管理员权限运行，需要以管理员身份重启 HPC 才能强杀残留并开启 DOM 通道。是否立即以管理员重启？',
            okText: '以管理员重启',
            cancelText: '取消',
            onOk: () => void handleRelaunchAsAdmin(),
          });
        } else {
          message.error(res.error || '强制重启炉石盒子失败');
        }
        return;
      }
      message.success(res.message || '已清理残留并重新拉起网易炉石盒子（DOM 模式）');
    } catch (err) {
      message.error(err instanceof Error ? err.message : '强制重启炉石盒子异常');
    } finally {
      setBusyAction(null);
    }
  };

  const handleStopArena = async (mode: 'now' | 'after_game' | 'cancel_after_game' = 'now') => {
    setBusyAction(`stop_${mode}`);
    try {
      if (mode === 'now') {
        const res = await forceStopAutomation({
          arena: true,
          onEscalate: () => {
            message.warning('检测到引擎正忙，正在强制终止并恢复待机…');
          },
        });
        if (!res.ok) {
          message.error(res.error || '停止竞技场任务失败');
        } else if (res.forced) {
          message.warning(res.message || '已强制重置引擎并停止竞技场任务');
        } else {
          message.info(res.message || '已停止竞技场任务');
        }
      } else {
        const res = await api.stopArena(mode);
        if (!res.ok) {
          message.error(res.error || '更新竞技场停止状态失败');
        } else {
          message.info(res.message || '已更新停止状态');
        }
      }
      await Promise.allSettled([fetchArenaStatus(), onRefreshStatus()]);
    } catch (err) {
      message.error(err instanceof Error ? err.message : '停止竞技场请求异常');
    } finally {
      setBusyAction(null);
    }
  };

  const filteredLogs = useMemo(() => {
    const q = logSearch.trim().toLowerCase();
    return logs.filter((item) => {
      const text = (item.clean || item.msg || item.text || '').trim();
      if (!text || text.startsWith('环境自检')) return false;
      const lvl = (item.eff_level || item.level || 'INFO').toUpperCase();
      if (logCategory === 'ARENA') {
        const isArenaLine =
          text.includes('[竞技场]') ||
          text.includes('[竞技场建议]') ||
          text.includes('[策略推荐]') ||
          text.includes('[执行]') ||
          text.includes('[操作确认]') ||
          text.includes('[推荐]') ||
          text.includes('[盒子') ||
          text.includes('本局算法') ||
          text.includes('换牌') ||
          lvl === 'EXEC' ||
          lvl === 'WARN' ||
          lvl === 'ERROR';
        if (!isArenaLine) return false;
      } else if (logCategory === 'WARN') {
        if (lvl !== 'WARN' && lvl !== 'ERROR') return false;
      }
      if (q && !text.toLowerCase().includes(q)) return false;
      return true;
    });
  }, [logs, logCategory, logSearch]);

  const lastLog = filteredLogs[filteredLogs.length - 1];
  useEffect(() => {
    if (autoScroll && terminalRef.current) {
      terminalRef.current.scrollTop = terminalRef.current.scrollHeight;
    }
  }, [lastLog, filteredLogs.length, autoScroll]);

  const handleCopyLogs = async () => {
    const content = filteredLogs
      .slice(-200)
      .map((l) => `[${l.t || l.time || '--:--:--'}] [${l.level}] ${l.clean || l.msg || l.text || ''}`)
      .join('\n');
    try {
      await navigator.clipboard.writeText(content);
      message.success('已复制最近 200 条日志到剪贴板');
    } catch {
      message.error('复制失败，请手动选中复制');
    }
  };

  const manaCurve = runner?.mana_curve || {};
  const maxCurveCount = Math.max(1, ...MANA_BINS.map((b) => Number(manaCurve[b] || 0)));
  const draftedCount = runner?.drafted_count || 0;
  const lastDecision = runner?.last_decision || null;
  const lastDecisionKey = lastDecision
    ? `${lastDecision.phase}:${lastDecision.evaluations?.map((e) => e.card_id).join(',')}`
    : '';
  useEffect(() => {
    if (lastDecisionKey) {
      setBoardTab('draft');
    }
  }, [lastDecisionKey]);

  const stageLabel = isRunning
    ? runner?.stage_label || status.arena?.stage_label || '运行中'
    : '就绪待机';

  const goldEntryActive = Boolean(cfg.auto_new_ticket && cfg.auto_buy_ticket_gold);
  const draftSourceShortLabel = arenaDraftSourceShortLabel(effectiveDraftSource);
  const arenaSummaryText = useMemo(() => {
    const srcLabelMap: Record<ArenaDraftSource, string> = {
      fusion: '多源加权（火石+HSR）',
      firestone: 'Firestone',
      hsreplay: 'HSReplay',
      hsbox: '网易盒子',
    };
    const srcLabel = srcLabelMap[effectiveDraftSource] || '多源加权';
    const entryLabel = goldEntryActive
      ? '通票 / 金币入场'
      : cfg.auto_new_ticket
        ? '旅店通票入场'
        : '手动入场';
    const parts = [srcLabel];
    if (undergroundEnabled) {
      parts.push(effectiveArenaMode === 'underground' ? '地下竞技场' : '普通竞技场');
    }
    parts.push(entryLabel);
    return parts.join(' · ');
  }, [effectiveDraftSource, undergroundEnabled, effectiveArenaMode, cfg.auto_new_ticket, goldEntryActive]);

  const activeBoxPreflight = useMemo(() => {
    if (!boxModalIntent) return null;
    const snap = status || boxModalSnapshot;
    const clients = readGameClientStatus(snap);
    return evaluateArenaBoxPreflight({
      intent: boxModalIntent,
      draftSource: effectiveDraftSource,
      isWin,
      boxStatus: snap?.box_status ?? boxModalSnapshot?.box_status ?? undefined,
      hsRunning: clients.hsRunning,
      bnetRunning: clients.bnetRunning,
    });
  }, [boxModalIntent, effectiveDraftSource, isWin, status, boxModalSnapshot]);

  const selectDraftSource = (nextSource: ArenaDraftSource) => {
    if (isRunning) return;
    if (nextSource === 'hsbox' && !hsboxDraftEnabled) return;
    if (nextSource === effectiveDraftSource) return;
    void handleUpdateConfig({ draft_source: nextSource, combat_strategy: 'hsbox' });
  };

  const selectArenaMode = (nextMode: ArenaMode) => {
    if (isRunning) return;
    if (nextMode === 'underground' && !undergroundEnabled) return;
    if (nextMode === effectiveArenaMode) return;
    void handleUpdateConfig({ arena_mode: nextMode });
  };

  return (
    <div className="hs-deck-body">
      {/* Left Column: Arena Action Dock + Compact Arena Config */}
      <div className="hs-deck-left">
        <div className="hs-action-dock">
          <div>
            <div
              style={{
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'space-between',
                marginBottom: 8,
              }}
            >
              <span className="hs-eyebrow">
                {isAdvising ? (
                  <>
                    <Eye size={14} weight="fill" style={{ color: 'var(--hs-emerald)' }} />
                    <span style={{ color: 'var(--hs-emerald)' }}>竞技场只读选牌参考运行中</span>
                  </>
                ) : isActiveAuto ? (
                  <>
                    <Robot size={14} weight="fill" style={{ color: 'var(--hs-accent)' }} />
                    <span style={{ color: 'var(--hs-accent)' }}>
                      {runningAutoBattle ? '竞技场选牌与对局实测中' : '竞技场仅选牌实测中'}
                    </span>
                  </>
                ) : (
                  <span>竞技场启动入口</span>
                )}
              </span>
            </div>

            {!isActiveAuto ? (
              <div className="hs-arena-action-stack">
                <button
                  type="button"
                  className="hs-mode-cta is-auto"
                  disabled={
                    !canAutoBattle ||
                    isAdvising ||
                    ladderBusy ||
                    Boolean(busyAction) ||
                    !connected
                  }
                  onClick={() => void handleRequestStartArena('battle')}
                >
                  <span className="hs-mode-icon">
                    <Sword size={16} weight="fill" />
                  </span>
                  <span style={{ minWidth: 0 }}>
                    <span className="hs-mode-title">
                      {busyAction === 'start_battle' ? '启动中…' : '开始选牌 + 实测'}
                    </span>
                    <span className="hs-mode-sub">
                      {canAutoBattle
                        ? `${draftSourceShortLabel} 选牌 · 盒子 DOM 对局实测`
                        : '仅支持 Windows 炉石盒子'}
                    </span>
                  </span>
                </button>

                <div className="hs-mode-btn-row">
                  <button
                    type="button"
                    className="hs-mode-cta is-draft-only"
                    disabled={
                      isAdvising ||
                      ladderBusy ||
                      Boolean(busyAction) ||
                      !connected
                    }
                    onClick={() => void handleRequestStartArena('draft')}
                  >
                    <span className="hs-mode-icon">
                      <Play size={15} weight="fill" />
                    </span>
                    <span style={{ minWidth: 0 }}>
                      <span className="hs-mode-title">
                        {busyAction === 'start_draft' ? '启动中…' : '仅选牌'}
                      </span>
                      <span className="hs-mode-sub">30张停在备战页</span>
                    </span>
                  </button>

                  <button
                    type="button"
                    className={`hs-mode-cta is-hint ${isAdvising ? 'is-active' : ''}`}
                    disabled={
                      ladderBusy ||
                      busyAction === 'start_battle' ||
                      busyAction === 'start_draft' ||
                      busyAction === 'modal_launch_box' ||
                      !connected
                    }
                    onClick={() =>
                      isAdvising
                        ? void handleStopArena('now')
                        : void handleRequestStartArena('advisor')
                    }
                  >
                    <span className="hs-mode-icon">
                      {isAdvising ? (
                        <Stop size={15} weight="fill" />
                      ) : (
                        <Sparkle size={15} weight="fill" />
                      )}
                    </span>
                    <span style={{ minWidth: 0 }}>
                      <span className="hs-mode-title">
                        {busyAction === 'advisor' || busyAction === 'stop_now'
                          ? '切换中…'
                          : isAdvising
                            ? '关闭参考'
                            : '仅参考'}
                      </span>
                      <span className="hs-mode-sub">
                        {isAdvising ? '评分中 · 点击关闭' : '浮窗评分 · 零操作'}
                      </span>
                    </span>
                  </button>
                </div>
              </div>
            ) : (
              <div style={{ display: 'flex', gap: 8 }}>
                <Button
                  danger
                  type="primary"
                  loading={busyAction === 'stop_now'}
                  icon={<Stop size={16} weight="fill" />}
                  onClick={() => void handleStopArena('now')}
                  style={{ flex: 1, height: 42, fontWeight: 700, borderRadius: 10 }}
                >
                  {runningAutoBattle ? '停止选牌 + 实测' : '停止仅选牌'}
                </Button>
                {runningAutoBattle && (
                  <Button
                    type={stopAfterGame ? 'primary' : 'default'}
                    ghost={stopAfterGame}
                    loading={
                      busyAction === 'stop_after_game' || busyAction === 'stop_cancel_after_game'
                    }
                    icon={<Timer size={16} weight="duotone" />}
                    onClick={() =>
                      void handleStopArena(
                        stopAfterGame ? 'cancel_after_game' : 'after_game'
                      )
                    }
                    style={{ height: 42, borderRadius: 10, fontWeight: 600 }}
                  >
                    {stopAfterGame ? '取消本局停止' : '本局后停止'}
                  </Button>
                )}
              </div>
            )}

            {!isActiveAuto && battleNameHint && (
              <Button
                className="hs-start-name-hint"
                type="link"
                size="small"
                onClick={onOpenAccountModal}
              >
                {battleNameHint} →
              </Button>
            )}

            <Tooltip title={`当前配置：${arenaSummaryText}`}>
              <div className="hs-deck-summary-bar" style={{ marginTop: 8 }}>
                <span className="hs-deck-summary-label">当前配置：</span>
                <span className="hs-deck-summary-text">{arenaSummaryText}</span>
              </div>
            </Tooltip>

            {isWin && !ladderActive && arenaData?.ocr?.warming && !arenaData?.ocr?.ready && (
              <div
                style={{
                  marginTop: 6,
                  fontSize: 11.5,
                  color: 'var(--hs-text-muted)',
                  display: 'flex',
                  alignItems: 'center',
                  gap: 6,
                }}
              >
                <Tag bordered={false} color="processing" style={{ margin: 0, fontSize: 11 }}>
                  OCR 预热中
                </Tag>
                <span>首次加载本地 OCR 引擎（约 20~60s），就绪后启动即秒开</span>
              </div>
            )}
          </div>

          {ladderBusy && (
            <Alert
              type="info"
              showIcon
              style={{ borderRadius: 9, padding: '6px 10px' }}
              message="天梯实测或只读参考运行中，请先在「天梯」停止后再启动竞技场。"
            />
          )}
        </div>

        {/* Plan A+C Arena Config Card (Radio Cards + Inline Mode + Explicit Safety Switches) */}
        <div className="hs-bezel hs-deck-config-card">
          <div className="hs-bezel-inner" style={{ display: 'flex', flexDirection: 'column', gap: 11 }}>
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: 6 }}>
              <div className="hs-eyebrow" style={{ marginBottom: 0 }}>
                <Sword size={14} weight="bold" style={{ color: 'var(--hs-accent)' }} />
                <span>{canAutoBattle ? '竞技场选牌与实测配置' : '竞技场选牌配置'}</span>
              </div>
              <Tag bordered={false} color="processing" style={{ margin: 0, fontSize: 11 }}>
                {isWin ? 'Win · 多源选牌 + 盒子实测' : 'macOS · 火石 / HSReplay'}
              </Tag>
            </div>

            {/* 1. 竞技场数据源（2×2 高亮单选卡片 + 附带盒子子面板） */}
            <div>
              <div className="hs-config-step-label">
                <span>1. 竞技场选牌数据源</span>
              </div>
              <div className="hs-radio-card-grid" role="radiogroup" aria-label="竞技场选牌数据源">
                <button
                  type="button"
                  role="radio"
                  aria-checked={effectiveDraftSource === 'fusion'}
                  disabled={isRunning}
                  className={`hs-radio-card${effectiveDraftSource === 'fusion' ? ' is-selected' : ''}`}
                  onClick={() => selectDraftSource('fusion')}
                >
                  <div className="hs-radio-card-top">
                    <span className="hs-radio-card-title">多数据源加权</span>
                    <span className="hs-radio-card-check">
                      {effectiveDraftSource === 'fusion' ? (
                        <CheckCircle size={16} weight="fill" />
                      ) : (
                        <Circle size={16} />
                      )}
                    </span>
                  </div>
                  <span className="hs-radio-card-sub">火石 + HSR（推荐 · 不含盒子）</span>
                </button>

                <button
                  type="button"
                  role="radio"
                  aria-checked={effectiveDraftSource === 'firestone'}
                  disabled={isRunning}
                  className={`hs-radio-card${effectiveDraftSource === 'firestone' ? ' is-selected' : ''}`}
                  onClick={() => selectDraftSource('firestone')}
                >
                  <div className="hs-radio-card-top">
                    <span className="hs-radio-card-title">Firestone 公开数据</span>
                    <span className="hs-radio-card-check">
                      {effectiveDraftSource === 'firestone' ? (
                        <CheckCircle size={16} weight="fill" />
                      ) : (
                        <Circle size={16} />
                      )}
                    </span>
                  </div>
                  <span className="hs-radio-card-sub">区分普通/地下 · 大样本</span>
                </button>

                <button
                  type="button"
                  role="radio"
                  aria-checked={effectiveDraftSource === 'hsreplay'}
                  disabled={isRunning}
                  className={`hs-radio-card${effectiveDraftSource === 'hsreplay' ? ' is-selected' : ''}`}
                  onClick={() => selectDraftSource('hsreplay')}
                >
                  <div className="hs-radio-card-top">
                    <span className="hs-radio-card-title">HSReplay 公开数据</span>
                    <span className="hs-radio-card-check">
                      {effectiveDraftSource === 'hsreplay' ? (
                        <CheckCircle size={16} weight="fill" />
                      ) : (
                        <Circle size={16} />
                      )}
                    </span>
                  </div>
                  <span className="hs-radio-card-sub">单卡 + 1+3 传说包胜率</span>
                </button>

                <button
                  type="button"
                  role="radio"
                  aria-checked={effectiveDraftSource === 'hsbox'}
                  disabled={isRunning || !hsboxDraftEnabled}
                  className={`hs-radio-card${effectiveDraftSource === 'hsbox' ? ' is-selected' : ''}`}
                  onClick={() => selectDraftSource('hsbox')}
                >
                  <div className="hs-radio-card-top">
                    <span className="hs-radio-card-title">网易炉石盒子</span>
                    <span className="hs-radio-card-check">
                      {effectiveDraftSource === 'hsbox' ? (
                        <CheckCircle size={16} weight="fill" />
                      ) : (
                        <Circle size={16} />
                      )}
                    </span>
                  </div>
                  <span className="hs-radio-card-sub">
                    {hsboxDraftEnabled ? '盒子 DOM 选牌推荐' : '仅支持 Windows'}
                  </span>
                </button>
              </div>

              {hsWindowMismatch && hsWindowSize && (
                <Alert
                  showIcon
                  type="warning"
                  style={{ marginTop: 7, borderRadius: 8, padding: '5px 9px' }}
                  message={`炉石窗口 ${hsWindowSize.width}×${hsWindowSize.height}，建议 1920×1080`}
                  action={
                    <Button
                      size="small"
                      loading={busyAction === 'align_window'}
                      disabled={isRunning || Boolean(busyAction)}
                      onClick={() => void handleAlignWindow()}
                    >
                      调整
                    </Button>
                  }
                />
              )}
            </div>

            {/* 竞技场模式（仅在开放地下竞技场时显示） */}
            {undergroundEnabled && (
              <div className="hs-inline-mode-row" role="radiogroup" aria-label="目标竞技场模式">
                <span style={{ fontSize: 12, fontWeight: 600, color: 'var(--hs-text-secondary)' }}>
                  2. 竞技场模式
                </span>
                <Space size={6} wrap>
                  <button
                    type="button"
                    role="radio"
                    aria-checked={effectiveArenaMode === 'normal'}
                    disabled={isRunning}
                    className={`hs-mode-chip${effectiveArenaMode === 'normal' ? ' is-selected' : ''}`}
                    onClick={() => selectArenaMode('normal')}
                  >
                    {effectiveArenaMode === 'normal' && <Check size={12} weight="bold" />}
                    <span>普通竞技场</span>
                  </button>
                  <button
                    type="button"
                    role="radio"
                    aria-checked={effectiveArenaMode === 'underground'}
                    disabled={isRunning}
                    className={`hs-mode-chip${effectiveArenaMode === 'underground' ? ' is-selected' : ''}`}
                    onClick={() => selectArenaMode('underground')}
                  >
                    {effectiveArenaMode === 'underground' && <Check size={12} weight="bold" />}
                    <span>地下竞技场</span>
                  </button>
                </Space>
              </div>
            )}

            {/* 入场衔接与防误触安全开关（直接展开显示） */}
            <div>
              <div className="hs-config-step-label">
                <span>{undergroundEnabled ? '3.' : '2.'} 入场衔接与安全开关</span>
              </div>
              <div className="hs-safety-switch-box">
                <div className={`hs-safety-switch-row${cfg.auto_new_ticket ? ' is-enabled' : ''}`}>
                  <Space size={7} style={{ minWidth: 0 }}>
                    <Ticket size={15} weight="duotone" style={{ color: '#f59e0b', flexShrink: 0 }} />
                    <div style={{ minWidth: 0 }}>
                      <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                        <span style={{ fontSize: 12, fontWeight: 600 }}>使用旅店通票入场</span>
                        <span className={`hs-state-pill${cfg.auto_new_ticket ? ' is-on' : ''}`}>
                          {cfg.auto_new_ticket ? '已开启' : '已关闭'}
                        </span>
                      </div>
                      <div style={{ fontSize: 11, color: 'var(--hs-text-muted)', marginTop: 1 }}>
                        {cfg.auto_new_ticket
                          ? '有通票时消耗入场；0 票安全暂停'
                          : '遇到入场页暂停，防止误扣通票'}
                      </div>
                    </div>
                  </Space>
                  <Switch
                    size="small"
                    disabled={isRunning}
                    checked={cfg.auto_new_ticket}
                    checkedChildren="开"
                    unCheckedChildren="关"
                    onChange={(checked) =>
                      void handleUpdateConfig({
                        auto_new_ticket: checked,
                        ...(checked ? {} : { auto_buy_ticket_gold: false }),
                      })
                    }
                  />
                </div>

                <div className={`hs-safety-switch-row${goldEntryActive ? ' is-enabled' : ''}`}>
                  <Space size={7} style={{ minWidth: 0 }}>
                    <Ticket size={15} weight="duotone" style={{ color: '#eab308', flexShrink: 0 }} />
                    <div style={{ minWidth: 0 }}>
                      <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                        <span style={{ fontSize: 12, fontWeight: 600 }}>使用金币兑换通票</span>
                        <span className={`hs-state-pill${goldEntryActive ? ' is-on' : ''}`}>
                          {goldEntryActive ? '已开启' : '已关闭'}
                        </span>
                      </div>
                      <div style={{ fontSize: 11, color: 'var(--hs-text-muted)', marginTop: 1 }}>
                        {goldEntryActive
                          ? `0 票用 ${effectiveArenaMode === 'underground' ? '300/150' : '150'} 金币购票 · 严禁符文石`
                          : `${effectiveArenaMode === 'underground' ? '300/150' : '150'} 金币购票 · 严禁触碰符文石`}
                      </div>
                    </div>
                  </Space>
                  <Switch
                    size="small"
                    disabled={isRunning}
                    checked={goldEntryActive}
                    checkedChildren="开"
                    unCheckedChildren="关"
                    onChange={(checked) =>
                      void handleUpdateConfig(
                        checked
                          ? { auto_new_ticket: true, auto_buy_ticket_gold: true }
                          : { auto_buy_ticket_gold: false }
                      )
                    }
                  />
                </div>
              </div>
            </div>
          </div>
        </div>
      </div>

      {/* Right Column: Compact Arena KPIs + Tabbed Draft/Tier Board + Permanently Visible Arena Logs */}
      <div className="hs-deck-right">
        {arenaData?.last_error && (
          <Alert
            type="error"
            showIcon
            closable
            style={{ padding: '7px 12px', borderRadius: 10, flexShrink: 0 }}
            message="竞技场最近一次运行提示"
            description={arenaData.last_error}
          />
        )}

        {/* Compact 3-Cell Arena Telemetry Strip */}
        <div className="hs-telemetry-strip is-compact">
          <div className="hs-telemetry-grid">
            {/* Cell 1: Stage & Hero */}
            <div className="hs-telemetry-cell">
              <div
                className="hs-telemetry-badge"
                style={{
                  background: isAdvising
                    ? 'var(--hs-emerald-soft)'
                    : isActiveAuto
                      ? 'var(--hs-accent-soft)'
                      : 'var(--hs-card-elevated)',
                  color: isAdvising
                    ? 'var(--hs-emerald)'
                    : isActiveAuto
                      ? 'var(--hs-accent)'
                      : 'var(--hs-text-muted)',
                  border: '1px solid var(--hs-shell-ring)',
                }}
              >
                {isAdvising ? <Eye size={17} weight="duotone" /> : <Crown size={17} weight="duotone" />}
              </div>
              <div style={{ minWidth: 0, flex: 1 }}>
                <div className="hs-eyebrow">竞技场阶段与职业</div>
                <div className="hs-metric-value" style={{ display: 'flex', alignItems: 'center', gap: 5, flexWrap: 'nowrap' }}>
                  <span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                    {stageLabel}
                  </span>
                  {runner?.hero_class_zh ? (
                    <Tag
                      bordered={false}
                      style={{
                        margin: 0,
                        fontSize: 11,
                        fontWeight: 700,
                        backgroundColor: `${classColor(runner.hero_class)}22`,
                        color: classColor(runner.hero_class),
                        flexShrink: 0,
                      }}
                    >
                      {runner.hero_class_zh}
                    </Tag>
                  ) : undergroundEnabled ? (
                    <Tag
                      bordered={false}
                      color={effectiveArenaMode === 'underground' ? 'purple' : 'processing'}
                      style={{ margin: 0, fontSize: 10.5, flexShrink: 0 }}
                    >
                      {effectiveArenaMode === 'underground' ? '地下' : '普通'}
                    </Tag>
                  ) : null}
                  {isActiveAuto && stopAfterGame && (
                    <Tag bordered={false} color="warning" style={{ margin: 0, fontSize: 10.5, flexShrink: 0 }}>
                      本局后停
                    </Tag>
                  )}
                </div>
                <div className="hs-telemetry-sub">
                  {runner?.stage_note ||
                    (isActiveAuto
                      ? runningAutoBattle
                        ? '选牌 → 备战 → 对局 → 结算'
                        : '选英雄 → 选满 30 张停备战页'
                      : canAutoBattle
                        ? '选牌 + 实测 / 仅选牌 / 仅参考 按需启动'
                        : '仅选牌 / 仅参考 按需启动')}
                </div>
              </div>
            </div>

            {/* Cell 2: Draft Progress & Run Record */}
            <div className="hs-telemetry-cell">
              <div
                className="hs-telemetry-badge"
                style={{
                  background: 'rgba(245, 158, 11, 0.1)',
                  color: '#d97706',
                  border: '1px solid rgba(245, 158, 11, 0.2)',
                }}
              >
                <Trophy size={17} weight="duotone" />
              </div>
              <div style={{ minWidth: 0, flex: 1 }}>
                <div className="hs-eyebrow">{autoBattleEnabled ? '构筑进度与战绩' : '选牌构筑进度'}</div>
                <div className="hs-metric-value">
                  {draftedCount} / 30 张
                  {autoBattleEnabled && (
                    <span
                      style={{
                        fontSize: 12.5,
                        fontWeight: 600,
                        marginLeft: 7,
                        color: 'var(--hs-text-secondary)',
                      }}
                    >
                      {(runner?.arena_wins || runner?.arena_losses)
                        ? `${runner.arena_wins}胜-${runner.arena_losses}负`
                        : `${runner?.matches_won ?? 0}/${runner?.matches_played ?? 0}场`}
                    </span>
                  )}
                </div>
                <div className="hs-telemetry-sub">
                  {autoBattleEnabled
                    ? `已选 ${runner?.picks_made ?? 0} 次 · 实测 ${runner?.matches_played ?? 0} 场`
                    : `已选 ${runner?.picks_made ?? 0} 次 · 满 30 张停备战页`}
                </div>
              </div>
            </div>

            {/* Cell 3: Data Source Status */}
            <div className="hs-telemetry-cell">
              <div
                className="hs-telemetry-badge"
                style={{
                  background:
                    effectiveDraftSource === 'hsbox' || pubStats?.loaded
                      ? 'var(--hs-emerald-soft)'
                      : 'var(--hs-accent-soft)',
                  color:
                    effectiveDraftSource === 'hsbox' || pubStats?.loaded
                      ? 'var(--hs-emerald)'
                      : 'var(--hs-accent)',
                  border: '1px solid var(--hs-shell-ring)',
                }}
              >
                <Database size={17} weight="duotone" />
              </div>
              <div style={{ minWidth: 0, flex: 1 }}>
                <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 4 }}>
                  <div className="hs-eyebrow">
                    {effectiveDraftSource === 'hsbox'
                      ? '炉石盒子数据源'
                      : effectiveDraftSource === 'fusion'
                        ? '多源融合公开库'
                        : effectiveDraftSource === 'firestone'
                          ? 'Firestone 公开库'
                          : 'HSReplay 公开库'}
                  </div>
                  {effectiveDraftSource === 'hsbox' && isWin ? (
                    <Popconfirm
                      title="强制重启网易炉石盒子？"
                      description="将强杀盒子全部残留进程，并以 DOM 模式重新拉起。"
                      okText="强制重启"
                      cancelText="取消"
                      onConfirm={() => void handleForceRestartBox()}
                    >
                      <Tooltip title="盒子卡死、断连或 DOM 通道异常时，强杀残留进程并重新拉起">
                        <Button
                          type="text"
                          size="small"
                          loading={busyAction === 'force_restart_box'}
                          disabled={!connected || isRunning || ladderBusy || Boolean(busyAction)}
                          icon={<ArrowsClockwise size={12.5} />}
                          style={{ height: 18, padding: '0 4px', fontSize: 11 }}
                        >
                          强制重启盒子
                        </Button>
                      </Tooltip>
                    </Popconfirm>
                  ) : (
                    <Tooltip title="立即重新拉取最新 Firestone + HSReplay 竞技场单卡胜率与传说组合包映射">
                      <Button
                        type="text"
                        size="small"
                        loading={busyAction === 'refresh_stats'}
                        icon={<ArrowsClockwise size={12.5} />}
                        onClick={() => void handleRefreshPublicStats()}
                        style={{ height: 18, padding: '0 4px', fontSize: 11 }}
                      >
                        刷新
                      </Button>
                    </Tooltip>
                  )}
                </div>
                <div className="hs-metric-value" style={{ fontSize: 15 }}>
                  {effectiveDraftSource === 'hsbox'
                    ? status.box_status?.running && status.box_status?.cdp_ready
                      ? '盒子 DOM 已就绪'
                      : status.box_status?.running
                        ? '盒子已运行（未开 DOM）'
                        : '炉石盒子未启动'
                    : effectiveDraftSource === 'fusion'
                      ? pubStats?.sources?.firestone?.loaded && pubStats?.sources?.hsreplay?.loaded
                        ? `火石 ${pubStats.sources.firestone.card_count} · HSR ${pubStats.sources.hsreplay.card_count}`
                        : pubStats?.loaded
                          ? `${pubStats.card_count} 卡 · ${pubStats.package_count} 包`
                          : pubStats?.warming
                            ? '拉取双源胜率中…'
                            : '本地启发式就绪'
                      : pubStats?.loaded
                        ? `${pubStats.card_count} 卡${pubStats.package_count ? ` · ${pubStats.package_count} 包` : ''}`
                        : pubStats?.warming
                          ? '拉取公开胜率中…'
                          : '本地启发式就绪'}
                </div>
                <div className="hs-telemetry-sub">
                  {effectiveDraftSource === 'hsbox'
                    ? pubStats?.loaded
                      ? `参考胜率库 ${pubStats.card_count} 卡 · 盒子 DOM`
                      : '直读网易炉石盒子 DOM'
                    : effectiveDraftSource === 'fusion'
                      ? pubStats?.loaded
                        ? `${pubStats.data_window_label || 'Firestone + HSReplay 加权（不含盒子）'}`
                        : '无网时回退本地 cards.json'
                      : pubStats?.loaded
                        ? `${pubStats.data_window_label || (pubStats.source === 'network' ? '实时公开接口' : '本地缓存')}${
                            pubStats.meta_period_id ? ` · 赛季 #${pubStats.meta_period_id}` : ''
                          }`
                        : '无网时回退本地 cards.json'}
                </div>
              </div>
            </div>
          </div>
        </div>

        {/* Compact Tabbed Arena Draft & Mana Curve Board */}
        <div className="hs-bezel hs-deck-monitor-card">
          <div className="hs-bezel-inner">
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8, flexShrink: 0, flexWrap: 'wrap' }}>
              <Space size={6} align="center">
                <div className="hs-eyebrow" style={{ marginBottom: 0 }}>
                  <Sparkle
                    size={14}
                    weight="fill"
                    style={{ color: isAdvising ? 'var(--hs-emerald)' : 'var(--hs-accent)' }}
                  />
                  <span>
                    {boardTab === 'tiers'
                      ? '当期 11 职业公开胜率梯队'
                      : lastDecision
                        ? PHASE_LABELS[lastDecision.phase] || '实时三选一评分'
                        : '选牌看板与法力曲线'}
                  </span>
                </div>
                {boardTab === 'draft' && lastDecision && (
                  <Tag
                    bordered={false}
                    color={lastDecision.degraded ? 'warning' : 'success'}
                    style={{ margin: 0, fontSize: 10.5 }}
                  >
                    {lastDecision.degraded
                      ? '启发式兜底'
                      : lastDecision.provider_id === 'hsbox_dom'
                        ? '网易盒子 DOM'
                        : lastDecision.provider_id === 'firestone_public'
                          ? 'Firestone + 曲线协同'
                          : lastDecision.provider_id === 'arena_fusion'
                            ? '多源加权（火石+HSR）'
                            : 'HSReplay + 曲线协同'}
                  </Tag>
                )}
                {boardTab === 'tiers' && pubStats?.updated_at && (
                  <Text type="secondary" style={{ fontSize: 11 }}>
                    更新于 {pubStats.updated_at.slice(5, 16).replace('T', ' ')}
                  </Text>
                )}
              </Space>

              <Segmented
                size="small"
                value={boardTab}
                onChange={(v) => setBoardTab(v as 'draft' | 'tiers')}
                options={[
                  { label: '选牌与曲线', value: 'draft' },
                  { label: '11 职业梯队', value: 'tiers' },
                ]}
              />
            </div>

            <div className="hs-deck-monitor-scroll" style={{ marginTop: 8 }}>
              {boardTab === 'tiers' ? (
                pubStats?.class_tiers && pubStats.class_tiers.length > 0 ? (
                  <div
                    style={{
                      display: 'grid',
                      gridTemplateColumns: 'repeat(auto-fill, minmax(136px, 1fr))',
                      gap: 6,
                    }}
                  >
                    {pubStats.class_tiers.map((tier) => (
                      <div
                        key={tier.hero_class}
                        style={{
                          padding: '5px 8px',
                          borderRadius: 8,
                          background: 'var(--hs-card-elevated)',
                          border: '1px solid var(--hs-shell-ring)',
                          display: 'flex',
                          alignItems: 'center',
                          justifyContent: 'space-between',
                          fontSize: 12,
                        }}
                      >
                        <Space size={5}>
                          <span
                            style={{
                              width: 7,
                              height: 7,
                              borderRadius: '50%',
                              display: 'inline-block',
                              backgroundColor: classColor(tier.hero_class),
                            }}
                          />
                          <span style={{ fontWeight: 600 }}>
                            #{tier.rank} {tier.name_zh}
                          </span>
                        </Space>
                        <span
                          style={{
                            fontVariantNumeric: 'tabular-nums',
                            fontWeight: 700,
                            color: tier.win_rate >= 50 ? 'var(--hs-emerald)' : 'var(--hs-text-secondary)',
                          }}
                        >
                          {tier.win_rate.toFixed(1)}%
                        </span>
                      </div>
                    ))}
                  </div>
                ) : (
                  <Text type="secondary" style={{ fontSize: 12 }}>
                    公开职业胜率梯队同步中，请稍候或点击上方「刷新」重试。
                  </Text>
                )
              ) : (
                <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                  {/* 3-Slot Horizontal Candidate Grid when active */}
                  {lastDecision && lastDecision.evaluations.length > 0 && (
                    <div className="hs-arena-eval-grid">
                      {lastDecision.evaluations.map((ev) => {
                        const isPick = ev.chosen;
                        const isCut = lastDecision.phase === 'REDRAFT_CUT';
                        return (
                          <div
                            key={`${ev.slot}-${ev.card_id}`}
                            style={{
                              padding: '8px 10px',
                              borderRadius: 10,
                              border: isPick
                                ? `1.5px solid ${isCut ? '#f59e0b' : 'var(--hs-accent)'}`
                                : '1px solid var(--hs-shell-ring)',
                              background: isPick ? 'var(--hs-accent-soft)' : 'var(--hs-card-elevated)',
                              display: 'flex',
                              flexDirection: 'column',
                              gap: 4,
                            }}
                          >
                            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 6 }}>
                              <Space size={5} wrap>
                                <Tag
                                  bordered={false}
                                  color={isPick ? (isCut ? 'warning' : 'processing') : 'default'}
                                  style={{ margin: 0, fontWeight: 700, fontSize: 10.5 }}
                                >
                                  {ev.slot + 1}号
                                </Tag>
                                {ev.cost != null && ev.card_type !== 'HERO' && (
                                  <Tag bordered={false} color="blue" style={{ margin: 0, fontWeight: 700, fontSize: 10.5 }}>
                                    {ev.cost}费
                                  </Tag>
                                )}
                                {isPick && (
                                  <Tag
                                    bordered={false}
                                    color={isCut ? 'error' : 'success'}
                                    style={{ margin: 0, fontWeight: 700, fontSize: 10.5 }}
                                  >
                                    {isCut ? '剔除' : '★ 最优'}
                                  </Tag>
                                )}
                              </Space>
                              <span
                                style={{
                                  fontSize: 15,
                                  fontWeight: 800,
                                  fontVariantNumeric: 'tabular-nums',
                                  color: isPick ? 'var(--hs-accent)' : 'var(--hs-text-primary)',
                                  flexShrink: 0,
                                }}
                              >
                                {ev.final_score.toFixed(1)}
                                <span style={{ fontSize: 10.5, fontWeight: 500, color: 'var(--hs-text-muted)', marginLeft: 2 }}>
                                  分
                                </span>
                              </span>
                            </div>

                            <Text strong style={{ fontSize: 13 }} ellipsis={{ tooltip: ev.name_zh }}>
                              {ev.name_zh}
                            </Text>

                            {Array.isArray(ev.source_scores) && ev.source_scores.length > 0 && (
                              <div style={{ display: 'flex', flexWrap: 'wrap', gap: 4 }}>
                                {ev.source_scores.map((src) => (
                                  <Tag
                                    key={src.key}
                                    bordered={false}
                                    color={
                                      src.key === 'firestone'
                                        ? 'orange'
                                        : src.key === 'hsreplay'
                                          ? 'blue'
                                          : src.key === 'hsbox'
                                            ? 'green'
                                            : 'default'
                                    }
                                    style={{
                                      margin: 0,
                                      fontSize: 10.5,
                                      lineHeight: '17px',
                                      opacity: src.active === false ? 0.72 : 1,
                                    }}
                                  >
                                    {src.short_label}{' '}
                                    <strong>
                                      {src.metric === 'pick_rate'
                                        ? `${src.score.toFixed(1)}%`
                                        : src.score.toFixed(1)}
                                    </strong>
                                    {src.active === false ? ' 参考' : ''}
                                  </Tag>
                                ))}
                              </div>
                            )}

                            <div
                              style={{
                                display: 'flex',
                                flexWrap: 'wrap',
                                gap: '2px 8px',
                                fontSize: 11,
                                color: 'var(--hs-text-secondary)',
                              }}
                            >
                              <span>
                                {ev.win_rate_metric === 'class'
                                  ? '胜率 '
                                  : ev.win_rate_metric === 'deck'
                                    ? '套牌 '
                                    : '抽到 '}
                                <strong>
                                  {ev.base_winrate != null ? `${ev.base_winrate.toFixed(1)}%` : '启发式'}
                                </strong>
                              </span>
                              {ev.curve_delta !== 0 && (
                                <span>
                                  曲线
                                  <strong style={{ color: ev.curve_delta > 0 ? 'var(--hs-emerald)' : '#f59e0b', marginLeft: 2 }}>
                                    {ev.curve_delta > 0 ? `+${ev.curve_delta.toFixed(1)}` : ev.curve_delta.toFixed(1)}
                                  </strong>
                                </span>
                              )}
                              {ev.synergy_delta !== 0 && (
                                <span>
                                  协同
                                  <strong style={{ color: ev.synergy_delta > 0 ? 'var(--hs-emerald)' : '#f59e0b', marginLeft: 2 }}>
                                    {ev.synergy_delta > 0 ? `+${ev.synergy_delta.toFixed(1)}` : ev.synergy_delta.toFixed(1)}
                                  </strong>
                                </span>
                              )}
                            </div>

                            {ev.package_cards && ev.package_cards.length > 0 && (
                              <div style={{ display: 'flex', alignItems: 'center', gap: 4, flexWrap: 'wrap', marginTop: 1 }}>
                                <Stack size={12} style={{ color: 'var(--hs-text-muted)' }} />
                                {ev.package_cards.map((pkg, pIdx) => (
                                  <Tag
                                    key={`${pkg.card_id}-${pIdx}`}
                                    bordered={false}
                                    style={{ margin: 0, fontSize: 10.5, borderRadius: 5 }}
                                  >
                                    {pkg.cost != null ? `${pkg.cost}费 ` : ''}
                                    {pkg.name_zh}
                                  </Tag>
                                ))}
                              </div>
                            )}
                          </div>
                        );
                      })}
                    </div>
                  )}

                  {/* Slim Mana Curve Strip */}
                  <div
                    style={{
                      padding: '8px 11px',
                      borderRadius: 10,
                      background: 'var(--hs-card-elevated)',
                      border: '1px solid var(--hs-shell-ring)',
                    }}
                  >
                    <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 4, gap: 6, flexWrap: 'wrap' }}>
                      <Space size={6}>
                        <ChartBar size={13.5} weight="bold" style={{ color: 'var(--hs-accent)' }} />
                        <Text strong style={{ fontSize: 12 }}>
                          已选套牌法力曲线 ({draftedCount} / 30)
                        </Text>
                      </Space>
                      <Space size={6}>
                        {!isRunning && draftedCount > 0 && (
                          <Tag bordered={false} color="success" style={{ margin: 0, fontSize: 10.5 }}>
                            日志实时同步
                          </Tag>
                        )}
                        {runner?.draft_mode_log && (
                          <Tag bordered={false} style={{ margin: 0, fontSize: 10.5 }}>
                            {DRAFT_MODE_LABELS[runner.draft_mode_log] || runner.draft_mode_log}
                          </Tag>
                        )}
                        {(!runner?.deck_rows || runner.deck_rows.length === 0) && (
                          <Text type="secondary" style={{ fontSize: 11 }}>
                            进入竞技模式后从日志同步
                          </Text>
                        )}
                      </Space>
                    </div>

                    <div
                      style={{
                        display: 'grid',
                        gridTemplateColumns: 'repeat(8, 1fr)',
                        gap: 6,
                        alignItems: 'end',
                        height: 54,
                        paddingTop: 4,
                      }}
                    >
                      {MANA_BINS.map((bin) => {
                        const cnt = Number(manaCurve[bin] || 0);
                        const pct = cnt > 0 ? Math.max(10, Math.round((cnt / maxCurveCount) * 28)) : 3;
                        return (
                          <div
                            key={bin}
                            style={{
                              display: 'flex',
                              flexDirection: 'column',
                              alignItems: 'center',
                              gap: 2,
                            }}
                          >
                            <span style={{ fontSize: 10.5, fontWeight: 700, lineHeight: 1, color: cnt > 0 ? 'var(--hs-text-primary)' : 'var(--hs-text-muted)' }}>
                              {cnt}
                            </span>
                            <div
                              style={{
                                width: '68%',
                                height: pct,
                                borderRadius: 4,
                                background: cnt > 0 ? 'var(--hs-accent)' : 'var(--hs-shell-ring)',
                                transition: 'height 0.2s ease',
                              }}
                            />
                            <span style={{ fontSize: 10.5, lineHeight: 1, color: 'var(--hs-text-muted)' }}>{bin}费</span>
                          </div>
                        );
                      })}
                    </div>

                    {runner?.deck_rows && runner.deck_rows.length > 0 && (
                      <div
                        style={{
                          marginTop: 7,
                          maxHeight: 68,
                          overflowY: 'auto',
                          display: 'flex',
                          flexWrap: 'wrap',
                          gap: 4,
                        }}
                      >
                        {runner.deck_rows.map((row) => (
                          <Tag
                            key={row.card_id}
                            bordered={false}
                            color={row.rarity === 'LEGENDARY' ? 'gold' : 'default'}
                            style={{ margin: 0, fontSize: 11, borderRadius: 5 }}
                          >
                            <span style={{ fontWeight: 700, marginRight: 3 }}>{row.cost}费</span>
                            <span>{row.name_zh}</span>
                            {row.count > 1 && <span style={{ marginLeft: 3, fontWeight: 700 }}>×{row.count}</span>}
                          </Tag>
                        ))}
                      </div>
                    )}
                  </div>
                </div>
              )}
            </div>
          </div>
        </div>

        {/* Permanently Visible Live Arena Execution Terminal */}
        <div className="hs-bezel hs-deck-log-card">
          <div className="hs-bezel-inner">
            <div
              style={{
                display: 'flex',
                flexWrap: 'wrap',
                justifyContent: 'space-between',
                alignItems: 'center',
                gap: 8,
                marginBottom: 8,
                flexShrink: 0,
              }}
            >
              <div className="hs-eyebrow" style={{ marginBottom: 0 }}>
                <TerminalWindow size={14} weight="bold" />
                <span>竞技场执行日志 ({filteredLogs.length})</span>
              </div>

              <Space size={6} wrap>
                <Segmented
                  size="small"
                  value={logCategory}
                  onChange={(v) => setLogCategory(v as typeof logCategory)}
                  options={[
                    { label: '竞技场', value: 'ARENA' },
                    { label: '全部', value: 'ALL' },
                    { label: '告警', value: 'WARN' },
                  ]}
                />
                <Input
                  size="small"
                  allowClear
                  prefix={<MagnifyingGlass size={13} />}
                  placeholder="搜索…"
                  value={logSearch}
                  onChange={(e) => setLogSearch(e.target.value)}
                  style={{ width: 116, borderRadius: 7 }}
                />
                <Tooltip title="跟随滚动到底部">
                  <Switch
                    size="small"
                    checked={autoScroll}
                    onChange={setAutoScroll}
                    checkedChildren="跟随"
                    unCheckedChildren="暂停"
                  />
                </Tooltip>
                <Tooltip title="复制最近日志">
                  <Button size="small" icon={<Copy size={13} />} onClick={() => void handleCopyLogs()} />
                </Tooltip>
                <Button size="small" type="text" onClick={onClearLocalLogs}>
                  清屏
                </Button>
              </Space>
            </div>

            <div className="hs-terminal" ref={terminalRef}>
              {filteredLogs.length === 0 ? (
                <div
                  style={{
                    height: '100%',
                    display: 'flex',
                    alignItems: 'center',
                    justifyContent: 'center',
                    color: 'var(--hs-text-muted)',
                  }}
                >
                  暂无竞技场执行日志
                </div>
              ) : (
                filteredLogs.slice(-450).map((entry, idx) => {
                  const text = entry.clean || entry.msg || entry.text || '';
                  const ts = entry.t || entry.time || entry.ts || '--:--:--';
                  const lvl = (entry.eff_level || entry.level || 'INFO').toUpperCase();
                  const isStrategy =
                    text.includes('[策略推荐]') || text.includes('[竞技场建议]');
                  const isExec = !isStrategy && text.includes('[执行]');
                  const rowCls = isStrategy
                    ? 'is-strategy'
                    : lvl === 'ERROR'
                      ? 'is-error'
                      : lvl === 'WARN'
                        ? 'is-warn'
                        : isExec
                          ? 'is-exec'
                          : '';

                  return (
                    <div key={entry.seq ?? `${idx}-${ts}`} className={`hs-log-row ${rowCls}`}>
                      <span style={{ color: 'var(--hs-text-muted)', flexShrink: 0 }}>{ts}</span>
                      <span
                        style={{
                          flexShrink: 0,
                          minWidth: 38,
                          fontWeight: 600,
                          color:
                            lvl === 'ERROR'
                              ? '#ef4444'
                              : lvl === 'WARN'
                                ? '#f59e0b'
                                : isStrategy
                                  ? 'var(--hs-accent)'
                                  : 'var(--hs-text-secondary)',
                        }}
                      >
                        {isStrategy ? 'PICK' : lvl === 'INFO' ? 'EXEC' : lvl}
                      </span>
                      <span style={{ flex: 1 }}>{text}</span>
                    </div>
                  );
                })
              )}
            </div>
          </div>
        </div>
      </div>

      <Modal
        open={Boolean(boxModalIntent && activeBoxPreflight)}
        centered
        width={456}
        maskClosable={busyAction !== 'modal_launch_box'}
        closable={busyAction !== 'modal_launch_box'}
        onCancel={() => {
          if (busyAction !== 'modal_launch_box') {
            setBoxModalIntent(null);
          }
        }}
        title={
          <Space size={8} align="center">
            <Warning size={18} weight="fill" style={{ color: 'var(--hs-warning)' }} />
            <span>{activeBoxPreflight?.title || '需要先启动网易炉石盒子'}</span>
          </Space>
        }
        footer={
          <Space size={8} wrap style={{ justifyContent: 'flex-end', width: '100%' }}>
            <Button
              disabled={busyAction === 'modal_launch_box' || busyAction === 'modal_launch_bnet'}
              onClick={() => setBoxModalIntent(null)}
            >
              取消
            </Button>
            {activeBoxPreflight?.canLaunchBattlenetOnly && (
              <Button
                loading={busyAction === 'modal_launch_bnet'}
                disabled={busyAction === 'modal_launch_box'}
                onClick={() => void handleModalLaunchBattlenetOnly()}
              >
                仅启动战网
              </Button>
            )}
            {activeBoxPreflight?.canFallbackDraftOnly && (
              <Button
                disabled={busyAction === 'modal_launch_box' || busyAction === 'modal_launch_bnet'}
                onClick={() => {
                  setBoxModalIntent(null);
                  void executeStartArena('draft');
                }}
              >
                改用「仅选牌」
              </Button>
            )}
            <Button
              type="primary"
              icon={<Play size={13.5} weight="fill" />}
              loading={busyAction === 'modal_launch_box'}
              disabled={busyAction === 'modal_launch_bnet'}
              onClick={() => void handleModalLaunchBoxAndStart()}
            >
              {boxLaunchFailedOnce && activeBoxPreflight?.needsBoxAction
                ? '强杀残留并重试'
                : activeBoxPreflight?.primaryActionLabel || '一键启动盒子并开始'}
            </Button>
          </Space>
        }
      >
        <div style={{ fontSize: 13, color: 'var(--hs-text-secondary)', lineHeight: 1.6 }}>
          {activeBoxPreflight?.description}
        </div>
        <div className="hs-box-preflight-status">
          {(activeBoxPreflight?.statusRows || []).map((row) => (
            <div key={row.label} className="hs-box-preflight-row">
              <span>{row.label}</span>
              <Tag bordered={false} color={row.color} style={{ margin: 0, fontSize: 11.5 }}>
                {row.text}
              </Tag>
            </div>
          ))}
        </div>
      </Modal>
    </div>
  );
};
