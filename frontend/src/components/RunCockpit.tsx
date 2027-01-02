import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import dayjs from 'dayjs';
import {
  Alert,
  App as AntdApp,
  AutoComplete,
  Button,
  Checkbox,
  Divider,
  Input,
  Modal,
  Popconfirm,
  Popover,
  Progress,
  Segmented,
  Select,
  Space,
  Switch,
  Tag,
  Tooltip,
  Typography,
} from 'antd';
import {
  ArrowsClockwise,
  Brain,
  CaretDown,
  Check,
  CheckCircle,
  Circle,
  Copy,
  Crosshair,
  Crown,
  Cube,
  Eye,
  FlagBanner,
  Flame,
  FolderOpen,
  GameController,
  GitBranch,
  Lightning,
  MagnifyingGlass,
  Play,
  Question,
  Robot,
  ShieldWarning,
  Sparkle,
  Stop,
  Sword,
  TerminalWindow,
  Timer,
  Trash,
  Trophy,
  Warning,
} from '@phosphor-icons/react';
import { api, detectHostPlatform, forceStopAutomation } from '../api';
import { AccountLogModal, AccountLogTrigger } from './AccountLogSettings';
import { ArenaCockpitPanel, prefetchArenaStatus } from './ArenaCockpitPanel';
import { DeckCardRowItem } from './DeckCardRowItem';
import { HearthPilotEngineModal } from './HearthPilotEngineModal';
import { OfficialWeightsCard } from './OfficialWeightsCard';
import { parseLatestStrategy, type matchView } from '../matchView';
import {
  buildEnvironmentStatusChips,
  evaluateLadderBoxPreflight,
  readGameClientStatus,
  type LadderDecisionMode,
} from '../utils/arenaLaunch';
import {
  HS_CLASSES,
  inferDeckClass,
  type AgentStatusResponse,
  type DecodedDeckDetail,
  type HearthPilotEndpointInfo,
  type LiveDeckPreflightResult,
  type LiveServiceItem,
  type LogEntry,
  type ManagedModelItem,
  type OfficialBundleStatus,
  type RegionsPreviewResponse,
  type SampleMatchSummary,
  type SampleStorageStats,
  type SampleTrainingHandoff,
  type StatusSnapshot,
} from '../types';

const { Text } = Typography;

interface RunCockpitProps {
  connected?: boolean;
  status: StatusSnapshot;
  logs: LogEntry[];
  view: ReturnType<typeof matchView>;
  pilotInfo: HearthPilotEndpointInfo | null;
  onRefreshStatus: () => Promise<void>;
  onRefreshPilot?: () => Promise<void>;
  onClearLocalLogs: () => void;
  onOpenInitPage?: () => void;
  onOpenModelManager?: () => void;
  onOpenSampleLibrary?: (opts?: {
    matchId?: string;
    quickView?: 'all' | 'hard' | 'starred' | 'benchmark';
  }) => void;
  onTrainWithHandoff?: (handoff: SampleTrainingHandoff) => void;
}

function formatDuration(sec: number): string {
  if (!sec || sec <= 0) return '00:00';
  const m = Math.floor(sec / 60);
  const s = Math.floor(sec % 60);
  return `${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`;
}

export const RunCockpit: React.FC<RunCockpitProps> = ({
  connected = true,
  status,
  logs,
  view,
  pilotInfo,
  onRefreshStatus,
  onRefreshPilot,
  onClearLocalLogs,
  onOpenInitPage,
  onOpenModelManager,
  onOpenSampleLibrary,
  onTrainWithHandoff,
}) => {
  const { message } = AntdApp.useApp();
  const [cockpitMode, setCockpitMode] = useState<'ladder' | 'arena'>(() => {
    if (status?.arena?.running || status?.arena?.starting) return 'arena';
    try {
      const saved = sessionStorage.getItem('hs_cockpit_mode_tab');
      if (saved === 'arena' || saved === 'ladder') return saved;
    } catch {
      // ignore
    }
    return 'ladder';
  });
  const handleSelectCockpitMode = (next: 'ladder' | 'arena') => {
    setCockpitMode(next);
    try {
      sessionStorage.setItem('hs_cockpit_mode_tab', next);
    } catch {
      // ignore
    }
  };

  useEffect(() => {
    if (connected) {
      void prefetchArenaStatus();
    }
  }, [connected]);
  const [classFilter, setClassFilter] = useState<string>('ALL');
  const serverKey = status?.strategy?.key || '';
  const pilotSelected = serverKey.startsWith('hearthpilot:');
  const [selectedDeck, setSelectedDeck] = useState(pilotSelected ? serverKey : '');
  const [busyAction, setBusyAction] = useState<string | null>(null);
  const savedPlayerName = status.config?.name?.trim() || '';
  const [playerNameDraft, setPlayerNameDraft] = useState<string | null>(null);
  const playerName = playerNameDraft ?? savedPlayerName;
  const [accountModalOpen, setAccountModalOpen] = useState<boolean>(false);
  const [accountFocusNonce, setAccountFocusNonce] = useState<number>(0);
  const openAccountModal = () => {
    setAccountModalOpen(true);
    setAccountFocusNonce((n) => n + 1);
  };
  const startNameHint = !playerName.trim()
    ? '请先填写并保存战网昵称'
    : playerName.trim() !== savedPlayerName
      ? '请先保存战网昵称'
      : '';
  const advising = Boolean(status?.advising);
  const [copiedDeckCode, setCopiedDeckCode] = useState<boolean>(false);

  const [logCategory, setLogCategory] = useState<'ALL' | 'STRATEGY' | 'EXEC' | 'WARN'>('ALL');
  const [terminalView, setTerminalView] = useState<'logs' | 'recent'>('logs');
  const [recentSamples, setRecentSamples] = useState<SampleMatchSummary[]>([]);
  const [sampleStats, setSampleStats] = useState<SampleStorageStats | null>(null);
  const [loadingRecentSamples, setLoadingRecentSamples] = useState<boolean>(false);
  const [clearingRecentSamples, setClearingRecentSamples] = useState<boolean>(false);
  const [copyingPromptId, setCopyingPromptId] = useState<string | null>(null);
  const [handoffLoadingId, setHandoffLoadingId] = useState<string | null>(null);

  const fetchRecentSamples = useCallback(async () => {
    if (!connected) return;
    setLoadingRecentSamples(true);
    try {
      const res = await api.listSamples({ limit: 6, offset: 0 });
      if (res.ok) {
        setRecentSamples(res.items || []);
        if (res.stats) setSampleStats(res.stats);
      }
    } catch {
      // non-fatal sidebar telemetry
    } finally {
      setLoadingRecentSamples(false);
    }
  }, [connected]);

  useEffect(() => {
    void fetchRecentSamples();
  }, [fetchRecentSamples, status?.total_games, status?.games]);

  const handleClearAllRecentSamples = async () => {
    setClearingRecentSamples(true);
    try {
      const res = await api.clearAllSamples(true);
      if (!res.ok) {
        message.error(res.error || '清理全部录制记录失败');
        return;
      }
      message.success(`已清理全部 ${res.deleted || 0} 局录制记录`);
      setRecentSamples([]);
      if (res.stats) setSampleStats(res.stats);
      await fetchRecentSamples();
    } catch (err) {
      message.error(err instanceof Error ? err.message : '清理录制记录异常');
    } finally {
      setClearingRecentSamples(false);
    }
  };

  const handleQuickCopySamplePrompt = async (matchId: string) => {
    setCopyingPromptId(matchId);
    try {
      const res = await api.buildSampleAiPrompt({
        match_id: matchId,
        template: 'lethal_and_order',
      });
      if (!res.ok || !res.prompt) {
        message.error(res.error || '生成脱敏复盘 Prompt 失败');
        return;
      }
      await navigator.clipboard.writeText(res.prompt);
      message.success(
        `已复制脱敏复盘 Prompt（已清洗 ${res.redaction_hits ?? 0} 处），可直接粘贴给本地 AI 复盘`
      );
    } catch (err) {
      message.error(err instanceof Error ? err.message : '复制复盘 Prompt 异常');
    } finally {
      setCopyingPromptId(null);
    }
  };

  const handleQuickTrainSample = async (matchId: string) => {
    if (!onTrainWithHandoff) {
      onOpenSampleLibrary?.({ matchId });
      return;
    }
    setHandoffLoadingId(matchId);
    try {
      const handoff = await api.getSampleTrainingHandoff(matchId);
      if (!handoff.ok) {
        message.error(handoff.error || '提取对局定向加练卡组失败');
        return;
      }
      onTrainWithHandoff(handoff);
    } catch (err) {
      message.error(err instanceof Error ? err.message : '提取对局定向加练异常');
    } finally {
      setHandoffLoadingId(null);
    }
  };
  const [logSearch, setLogSearch] = useState<string>('');
  const [autoScroll, setAutoScroll] = useState<boolean>(true);
  const terminalRef = useRef<HTMLDivElement | null>(null);

  const hostPlatform = useMemo(() => detectHostPlatform(), []);
  const isMac = hostPlatform === 'darwin';
  const isWin = hostPlatform === 'win32';
  const [arenaUsingBox, setArenaUsingBox] = useState<boolean>(isWin);
  const supportsWinAdminPref =
    isWin && typeof window !== 'undefined' && Boolean(window.hsDesktop?.setAlwaysRunAsAdmin);
  const [alwaysRunAsAdmin, setAlwaysRunAsAdmin] = useState<boolean>(() =>
    Boolean(typeof window !== 'undefined' && window.hsDesktop?.initialAlwaysRunAsAdmin)
  );
  const stopHotkeyTag = status?.hotkey_label || 'Ctrl+Q';
  const stopHotkeySpaced = stopHotkeyTag.replace('+', ' + ');
  const supportsBox = Boolean(
    !isMac && status?.strategy_options?.some((item) => item.key === 'hsbox')
  );
  const LIVE_AGENT_KEY = 'agent:interactive';
  const CUSTOM_LLM_KEY = 'ext:custom.llm-api';
  const isExternalSdkKey = (k: string) =>
    k === LIVE_AGENT_KEY ||
    k.startsWith('agent:') ||
    k.startsWith('ext:') ||
    k.startsWith('http:') ||
    k.startsWith('rule:');
  const sdkServerSelected = isExternalSdkKey(serverKey);
  const [decisionMode, setDecisionMode] = useState<'box_ocr' | 'box_dom' | 'hearthpilot' | 'sdk'>(
    sdkServerSelected
      ? 'sdk'
      : isMac || pilotSelected
      ? 'hearthpilot'
      : serverKey === 'hsbox' && status?.box_dom?.enabled === false
      ? 'box_ocr'
      : 'box_dom'
  );
  const [selectedSdkKey, setSelectedSdkKey] = useState<string>(
    sdkServerSelected ? serverKey : LIVE_AGENT_KEY
  );
  const [agentSubMode, setAgentSubMode] = useState<'mcp' | 'llm'>(() =>
    sdkServerSelected && serverKey !== LIVE_AGENT_KEY && !serverKey.startsWith('agent:')
      ? 'llm'
      : 'mcp'
  );
  const [agentStatus, setAgentStatus] = useState<AgentStatusResponse | null>(null);
  const [mcpInstallBusyId, setMcpInstallBusyId] = useState<string | null>(null);
  const [llmName, setLlmName] = useState<string>('');
  const [llmApiBase, setLlmApiBase] = useState<string>('');
  const [llmModel, setLlmModel] = useState<string>('');
  const [llmApiKey, setLlmApiKey] = useState<string>('');
  const [llmDisableThinking, setLlmDisableThinking] = useState<boolean>(true);
  const [llmSaving, setLlmSaving] = useState<boolean>(false);
  const [llmModels, setLlmModels] = useState<Array<{ id: string; name?: string; context_length?: number | null }>>([]);
  const [llmModelsLoading, setLlmModelsLoading] = useState<boolean>(false);
  const [llmTesting, setLlmTesting] = useState<boolean>(false);
  const [llmProbeNotice, setLlmProbeNotice] = useState<{
    kind: 'ok' | 'err';
    text: string;
  } | null>(null);
  const llmModelsReqIdRef = useRef<number>(0);
  const llmAutoFetchedKeyRef = useRef<string>('');
  const llmHydratedRef = useRef<boolean>(false);
  const [regionModalOpen, setRegionModalOpen] = useState(false);
  const [regionLoading, setRegionLoading] = useState(false);
  const [regionPreview, setRegionPreview] = useState<RegionsPreviewResponse | null>(null);
  const [modelModalOpen, setModelModalOpen] = useState(false);
  const [modelListLoading, setModelListLoading] = useState(false);
  const [availableModels, setAvailableModels] = useState<ManagedModelItem[]>([]);
  const [officialBundle, setOfficialBundle] = useState<OfficialBundleStatus | null>(null);
  const [pickedModelId, setPickedModelId] = useState<string>('');
  const [switchingModelBusy, setSwitchingModelBusy] = useState<'apply' | 'revert' | null>(null);
  const [engineModalOpen, setEngineModalOpen] = useState(false);
  const [boxModalMode, setBoxModalMode] = useState<LadderDecisionMode | null>(null);
  const [boxModalSnapshot, setBoxModalSnapshot] = useState<StatusSnapshot | null>(null);
  const [boxLaunchFailedOnce, setBoxLaunchFailedOnce] = useState<boolean>(false);
  const boxSelected = supportsBox && (decisionMode === 'box_ocr' || decisionMode === 'box_dom');
  const boxOcrSelected = boxSelected && decisionMode === 'box_ocr';
  const boxWindowSize = isWin && boxSelected && connected ? status.hs_window_size : null;
  const boxWindowMismatch = boxWindowSize && (boxWindowSize.width !== 1920 || boxWindowSize.height !== 1080);
  const sdkSelected = decisionMode === 'sdk';

  const [deckMatchMode, setDeckMatchMode] = useState<'auto' | 'builtin' | 'custom'>(() => {
    const cfgMode = String(pilotInfo?.config?.deck_match_mode || '').toLowerCase();
    if (cfgMode === 'auto' || cfgMode === 'builtin' || cfgMode === 'custom') return cfgMode;
    if (serverKey === 'hearthpilot:custom') return 'custom';
    if (serverKey.startsWith('hearthpilot:') && serverKey !== 'hearthpilot:auto') return 'builtin';
    return 'auto';
  });
  const [livePreflight, setLivePreflight] = useState<LiveDeckPreflightResult | null>(null);
  const [loadingPreflight, setLoadingPreflight] = useState<boolean>(false);
  const [pasteDeckModalOpen, setPasteDeckModalOpen] = useState<boolean>(false);
  const [pasteDeckInput, setPasteDeckInput] = useState<string>('');
  const [pasteDeckNameInput, setPasteDeckNameInput] = useState<string>('');
  const [savingDeckMode, setSavingDeckMode] = useState<boolean>(false);
  const [deckPreviewModalOpen, setDeckPreviewModalOpen] = useState<boolean>(false);
  const [deckPreviewLoading, setDeckPreviewLoading] = useState<boolean>(false);
  const [deckPreviewData, setDeckPreviewData] = useState<DecodedDeckDetail | null>(null);

  const openLiveDeckPreview = async (opts: { name?: string; code?: string }) => {
    const cleanCode = (opts.code || '').trim();
    const cleanName = (opts.name || '').trim();
    if (!cleanCode && !cleanName) {
      message.warning('当前暂无可预览的套牌代码');
      return;
    }
    setDeckPreviewModalOpen(true);
    setDeckPreviewLoading(true);
    setDeckPreviewData(null);
    try {
      const res = await api.previewDeck({ name: cleanName || undefined, code: cleanCode || undefined });
      if (res.ok && res.deck) {
        setDeckPreviewData(res.deck);
      } else {
        message.error(res.error || '加载套牌卡牌明细失败');
        setDeckPreviewModalOpen(false);
      }
    } catch (err) {
      message.error(err instanceof Error ? err.message : '加载套牌明细异常');
      setDeckPreviewModalOpen(false);
    } finally {
      setDeckPreviewLoading(false);
    }
  };

  const startStrategy = boxSelected
    ? 'hsbox'
    : sdkSelected
      ? selectedSdkKey
      : deckMatchMode === 'auto'
        ? livePreflight?.builtin_strategy_key || 'hearthpilot:auto'
        : deckMatchMode === 'custom'
          ? 'hearthpilot:custom'
          : selectedDeck;

  const refreshLivePreflight = useCallback(
    async (opts?: { mode?: 'auto' | 'builtin' | 'custom'; deckCode?: string; strategy?: string }) => {
      if (boxSelected || sdkSelected) return;
      setLoadingPreflight(true);
      try {
        const res = await api.preflightLiveDeck({
          mode: opts?.mode ?? deckMatchMode,
          deck_code: opts?.deckCode,
          strategy: opts?.strategy ?? (deckMatchMode === 'builtin' ? selectedDeck : ''),
        });
        setLivePreflight(res);
      } catch {
        // non-blocking
      } finally {
        setLoadingPreflight(false);
      }
    },
    [boxSelected, sdkSelected, deckMatchMode, selectedDeck]
  );

  useEffect(() => {
    const cfgMode = String(pilotInfo?.config?.deck_match_mode || '').toLowerCase();
    if (cfgMode === 'auto' || cfgMode === 'builtin' || cfgMode === 'custom') {
      setDeckMatchMode(cfgMode);
    }
  }, [pilotInfo?.config?.deck_match_mode]);

  const isCockpitRunning = Boolean(status?.running || status?.starting);

  useEffect(() => {
    if (boxSelected || sdkSelected) return;
    void refreshLivePreflight();
    if (isCockpitRunning) return;
    const timer = window.setInterval(() => {
      void refreshLivePreflight();
    }, 8000);
    return () => window.clearInterval(timer);
  }, [boxSelected, sdkSelected, isCockpitRunning, refreshLivePreflight]);

  const handleChangeDeckMatchMode = async (nextMode: 'auto' | 'builtin' | 'custom') => {
    if (advising || isCockpitRunning) return;
    setDeckMatchMode(nextMode);
    if (nextMode === 'custom' && !pilotInfo?.config?.custom_deck_code && livePreflight?.source !== 'custom') {
      setPasteDeckInput(livePreflight?.deck_code ? `### ${livePreflight.deck_name}\n${livePreflight.deck_code}` : '');
      setPasteDeckNameInput(livePreflight?.deck_name || '');
      setPasteDeckModalOpen(true);
      return;
    }
    setSavingDeckMode(true);
    try {
      const res = await api.saveLiveDeckMode({
        mode: nextMode,
        strategy: nextMode === 'builtin' ? selectedDeck : undefined,
      });
      if (res.ok && res.preflight) {
        setLivePreflight(res.preflight);
      }
      await onRefreshStatus();
      if (onRefreshPilot) await onRefreshPilot();
    } catch (err) {
      message.error(err instanceof Error ? err.message : '切换套牌识别模式失败');
    } finally {
      setSavingDeckMode(false);
    }
  };

  const handleSavePastedLiveDeck = async () => {
    const code = pasteDeckInput.trim();
    if (!code) {
      message.warning('请先粘贴 30 张炉石套牌码');
      return;
    }
    setSavingDeckMode(true);
    try {
      const res = await api.saveLiveDeckMode({
        mode: 'custom',
        deck_code: code,
        deck_name: pasteDeckNameInput.trim(),
      });
      if (!res.ok) {
        message.error(res.error || '保存自定义套牌码失败');
        return;
      }
      setDeckMatchMode('custom');
      if (res.preflight) setLivePreflight(res.preflight);
      setPasteDeckModalOpen(false);
      if (res.preflight?.status === 'missing_cards') {
        message.warning(res.preflight.message || '检测到缺失卡牌');
      } else if (res.preflight?.status === 'invalid_code') {
        message.error(res.preflight.error || '套牌码解析失败');
      } else {
        message.success(`已绑定实盘自定义套牌：${res.preflight?.deck_name || '自定义套牌'}`);
      }
      await onRefreshStatus();
      if (onRefreshPilot) await onRefreshPilot();
    } catch (err) {
      message.error(err instanceof Error ? err.message : '保存套牌码异常');
    } finally {
      setSavingDeckMode(false);
    }
  };

  const handleQuickFinetuneCurrentDeck = () => {
    if (!onTrainWithHandoff || !livePreflight?.deck_code) return;
    onTrainWithHandoff({
      ok: true,
      match_id: '',
      my_deck_name: livePreflight.deck_name || `${livePreflight.hero_class_zh || '标准'}自定义套牌`,
      my_deck_code: livePreflight.deck_code,
      my_class: livePreflight.hero_class || '',
      my_class_zh: livePreflight.hero_class_zh || '',
      opp_class: '',
      opp_class_zh: '',
      opp_deck_code: '',
      opp_archetype: '',
      opp_deck_confidence: 0,
      suggested_rounds: 3,
      suggested_games_per_round: 16,
      can_direct_train: true,
    });
  };

  const refreshAgentStatus = useCallback(async (forceHydrateLlm = false) => {
    try {
      const res = await api.getAgentStatus();
      if (!res?.ok) return;
      setAgentStatus(res);
      if (res.custom_llm && (!llmHydratedRef.current || forceHydrateLlm)) {
        llmHydratedRef.current = true;
        setLlmName(res.custom_llm.name || '');
        setLlmApiBase(res.custom_llm.api_base || '');
        setLlmModel(res.custom_llm.model || '');
        setLlmDisableThinking(res.custom_llm.disable_thinking ?? true);
      }
    } catch {
      // non-fatal
    }
  }, []);

  useEffect(() => {
    if (!connected || !sdkSelected) return;
    void refreshAgentStatus(false);
    if (!isCockpitRunning && !advising) return;
    const timer = window.setInterval(() => {
      void refreshAgentStatus(false);
    }, 2500);
    return () => window.clearInterval(timer);
  }, [connected, sdkSelected, isCockpitRunning, advising, refreshAgentStatus]);

  useEffect(() => {
    if (!isMac && serverKey === 'hsbox') {
      setDecisionMode(status?.box_dom?.enabled === false ? 'box_ocr' : 'box_dom');
    } else if (isExternalSdkKey(serverKey)) {
      setSelectedSdkKey(serverKey);
      setAgentSubMode(
        serverKey === LIVE_AGENT_KEY || serverKey.startsWith('agent:') ? 'mcp' : 'llm'
      );
      setDecisionMode('sdk');
    } else if (serverKey.startsWith('hearthpilot:')) {
      setSelectedDeck(serverKey);
      setDecisionMode('hearthpilot');
    } else if (isMac) {
      setDecisionMode('hearthpilot');
    }
  }, [isMac, serverKey, status?.box_dom?.enabled]);

  const strategyOptions = useMemo(() => {
    return (status?.strategy_options || []).filter((o) => o.key.startsWith('hearthpilot:'));
  }, [status?.strategy_options]);

  const sdkStrategyOptions = useMemo(() => {
    return (status?.strategy_options || []).filter((o) => isExternalSdkKey(o.key));
  }, [status?.strategy_options]);

  const nonMcpSdkOptions = useMemo(() => {
    return sdkStrategyOptions.filter(
      (o) =>
        o.key !== LIVE_AGENT_KEY &&
        !o.key.startsWith('agent:') &&
        !o.key.startsWith('rule:')
    );
  }, [sdkStrategyOptions]);

  const currentSdkOption = useMemo(() => {
    return sdkStrategyOptions.find((o) => o.key === selectedSdkKey) || null;
  }, [sdkStrategyOptions, selectedSdkKey]);

  const filteredDecks = useMemo(() => {
    if (classFilter === 'ALL') return strategyOptions;
    return strategyOptions.filter((opt) => inferDeckClass(opt.key).code === classFilter);
  }, [strategyOptions, classFilter]);

  const currentDeckOption = useMemo(() => {
    return strategyOptions.find((o) => o.key === selectedDeck) || null;
  }, [strategyOptions, selectedDeck]);

  const currentDeckCleanName = useMemo(() => {
    if (sdkSelected) {
      if (agentSubMode === 'mcp' || selectedSdkKey === LIVE_AGENT_KEY) {
        return agentStatus?.active_mcp_client_name
          ? `${agentStatus.active_mcp_client_name} 实时接管`
          : 'MCP 实时接管';
      }
      return (
        currentSdkOption?.label?.replace(/^(?:外部策略|远程策略|内置规则)\s*·\s*/, '') ||
        selectedSdkKey ||
        '大模型 API 策略'
      );
    }
    if (!boxSelected && (deckMatchMode === 'auto' || deckMatchMode === 'custom')) {
      if (deckMatchMode === 'auto' && livePreflight?.source === 'decks_log' && livePreflight.decks_log_has_queued === false) {
        return '实时识别（开局同步）';
      }
      if (livePreflight?.deck_name) {
        return deckMatchMode === 'auto'
          ? `实时识别 · ${livePreflight.deck_name}`
          : `${livePreflight.deck_name}（自定义）`;
      }
      return deckMatchMode === 'auto' ? '实时识别 Decks.log' : '自定义套牌';
    }
    if (!currentDeckOption) return '未选择套牌';
    return currentDeckOption.label.replace(/^HearthPilot\s*·\s*/, '').trim();
  }, [
    sdkSelected,
    agentSubMode,
    agentStatus?.active_mcp_client_name,
    currentSdkOption,
    selectedSdkKey,
    boxSelected,
    deckMatchMode,
    livePreflight,
    currentDeckOption,
  ]);

  const handleSelectDeck = async (nextKey: string) => {
    if (advising) return;
    try {
      const res = await api.saveStrategy(nextKey);
      if (!res.ok) {
        message.error(res.error || '切换策略套牌失败');
      } else {
        if (nextKey === 'hsbox') {
          setDecisionMode(status?.box_dom?.enabled === false ? 'box_ocr' : 'box_dom');
        } else if (isExternalSdkKey(nextKey)) {
          setDecisionMode('sdk');
          setSelectedSdkKey(nextKey);
          setAgentSubMode(
            nextKey === LIVE_AGENT_KEY || nextKey.startsWith('agent:') ? 'mcp' : 'llm'
          );
        } else {
          setDecisionMode('hearthpilot');
          setSelectedDeck(nextKey);
          setCopiedDeckCode(false);
        }
        await onRefreshStatus();
      }
    } catch (err) {
      message.error(err instanceof Error ? err.message : '切换套牌异常');
    }
  };

  const handleSelectDecisionMode = async (nextMode: 'box_ocr' | 'box_dom' | 'hearthpilot' | 'sdk') => {
    if (isRunning || advising || busyAction) return;
    if (isMac && (nextMode === 'box_ocr' || nextMode === 'box_dom')) return;
    setBusyAction('switch_mode');
    try {
      if (nextMode === 'box_ocr' || nextMode === 'box_dom') {
        const domEnabled = nextMode === 'box_dom';
        const resDom = await api.setBoxDom(domEnabled);
        if (!resDom.ok) {
          message.error(resDom.error || '切换盒子读取模式失败');
          return;
        }
        const resStrat = await api.saveStrategy('hsbox');
        if (!resStrat.ok) {
          message.error(resStrat.error || '切换到盒子模式失败');
          return;
        }
        setDecisionMode(nextMode);
        message.success(
          domEnabled ? '已切换至「盒子 DOM」模式' : '已切换至「盒子 OCR」模式'
        );
        await onRefreshStatus();
      } else if (nextMode === 'sdk') {
        void refreshAgentStatus(false);
        const wantMcp = agentSubMode === 'mcp';
        const targetSdk = wantMcp
          ? LIVE_AGENT_KEY
          : (selectedSdkKey &&
            selectedSdkKey !== LIVE_AGENT_KEY &&
            nonMcpSdkOptions.some((o) => o.key === selectedSdkKey)
              ? selectedSdkKey
              : '') ||
            nonMcpSdkOptions[0]?.key ||
            '';
        if (!targetSdk) {
          // User switched directly to LLM API mode before configuring an endpoint: open the inline form cleanly
          setSelectedSdkKey('');
          setDecisionMode('sdk');
          return;
        }
        const res = await api.saveStrategy(targetSdk);
        if (!res.ok) {
          message.error(res.error || '切换到 MCP / Agent 模式失败');
          return;
        }
        setSelectedSdkKey(targetSdk);
        setDecisionMode('sdk');
        message.success(
          wantMcp ? '已切换至「MCP 客户端接管」模式' : '已切换至「大模型 API / SDK」模式'
        );
        await onRefreshStatus();
      } else {
        setDecisionMode('hearthpilot');
        const targetDeck = selectedDeck || strategyOptions[0]?.key || '';
        if (targetDeck) {
          const res = await api.saveStrategy(targetDeck);
          if (!res.ok) {
            message.error(res.error || '切换到 HearthPilot 模式失败');
            return;
          }
          setSelectedDeck(targetDeck);
          await onRefreshStatus();
        }
        message.success('已切换至「HearthPilot」模式');
      }
    } catch (err) {
      message.error(err instanceof Error ? err.message : '切换模式异常');
    } finally {
      setBusyAction(null);
    }
  };

  const handleSwitchAgentSubMode = async (nextSub: 'mcp' | 'llm') => {
    if (isRunning || advising || busyAction) return;
    setAgentSubMode(nextSub);
    if (nextSub === 'mcp') {
      await handleSelectDeck(LIVE_AGENT_KEY);
      void refreshAgentStatus(false);
      return;
    }
    const candidate =
      (agentStatus?.custom_llm?.configured ? CUSTOM_LLM_KEY : '') ||
      (selectedSdkKey &&
      selectedSdkKey !== LIVE_AGENT_KEY &&
      nonMcpSdkOptions.some((o) => o.key === selectedSdkKey)
        ? selectedSdkKey
        : '') ||
      nonMcpSdkOptions[0]?.key ||
      '';
    if (candidate) {
      await handleSelectDeck(candidate);
    } else {
      setDecisionMode('sdk');
      setSelectedSdkKey('');
    }
  };

  const handleInstallMcpClient = async (
    clientId: string,
    action: 'install' | 'remove' | 'select' = 'install'
  ) => {
    setMcpInstallBusyId(`${clientId}:${action}`);
    try {
      const res = await api.installMcpClient({ client_id: clientId, action });
      if (!res.ok) {
        message.error(res.error || '更新 MCP 客户端配置失败');
        return;
      }
      setAgentStatus(res);
      message.success(res.message || 'MCP 配置已更新');
      await onRefreshStatus();
    } catch (err) {
      message.error(err instanceof Error ? err.message : '写入 MCP 配置异常');
    } finally {
      setMcpInstallBusyId(null);
    }
  };

  const handleFetchCustomLlmModels = useCallback(
    async (opts?: { silent?: boolean; baseOverride?: string; keyOverride?: string }) => {
      const cleanBase = (opts?.baseOverride ?? llmApiBase).replace(/\u00a0/g, ' ').trim();
      const cleanKey = (opts?.keyOverride ?? llmApiKey).replace(/\u00a0/g, ' ').trim();
      if (!/^https?:\/\/[^/\s]+/i.test(cleanBase)) {
        if (!opts?.silent) {
          message.warning('请先填写有效的请求地址（以 http:// 或 https:// 开头）');
        }
        return;
      }
      const reqId = ++llmModelsReqIdRef.current;
      setLlmModelsLoading(true);
      if (!opts?.silent) {
        setLlmProbeNotice(null);
      }
      try {
        const res = await api.fetchCustomLlmModels({
          api_base: cleanBase,
          api_key: cleanKey || undefined,
        });
        if (reqId !== llmModelsReqIdRef.current) return;
        if (res.ok && Array.isArray(res.models)) {
          setLlmModels(res.models);
          if (!opts?.silent) {
            setLlmProbeNotice({
              kind: 'ok',
              text:
                res.models.length > 0
                  ? `已获取 ${res.models.length} 个可用模型（${res.latency_ms ?? 0} ms），可直接在下方搜索选择`
                  : `接口已连通（${res.latency_ms ?? 0} ms），但未返回模型列表，可手动输入模型 ID`,
            });
          }
        } else if (!opts?.silent) {
          setLlmProbeNotice({
            kind: 'err',
            text: res.error || '拉取模型列表失败',
          });
        }
      } catch (err) {
        if (reqId !== llmModelsReqIdRef.current) return;
        if (!opts?.silent) {
          setLlmProbeNotice({
            kind: 'err',
            text: err instanceof Error ? err.message : '拉取模型列表异常',
          });
        }
      } finally {
        if (reqId === llmModelsReqIdRef.current) {
          setLlmModelsLoading(false);
        }
      }
    },
    [llmApiBase, llmApiKey, message],
  );

  // Auto-fetch model list whenever valid Base URL + API Key (or saved key / localhost) are ready in LLM sub-mode
  useEffect(() => {
    if (decisionMode !== 'sdk' || agentSubMode !== 'llm') return;
    const cleanBase = llmApiBase.replace(/\u00a0/g, ' ').trim();
    if (!/^https?:\/\/[^/\s]+/i.test(cleanBase)) return;
    const isLocal = /^https?:\/\/(127\.0\.0\.1|localhost|\[::1\])(?::\d+)?(?:\/|$)/i.test(cleanBase);
    const hasKey = Boolean(llmApiKey.trim() || agentStatus?.custom_llm?.has_api_key);
    if (!isLocal && !hasKey) return;
    const fetchKey = `${cleanBase}::${llmApiKey.trim() ? 'custom' : 'saved'}`;
    if (llmAutoFetchedKeyRef.current === fetchKey) return;
    const timer = window.setTimeout(() => {
      llmAutoFetchedKeyRef.current = fetchKey;
      void handleFetchCustomLlmModels({ silent: true, baseOverride: cleanBase });
    }, 650);
    return () => window.clearTimeout(timer);
  }, [
    decisionMode,
    agentSubMode,
    llmApiBase,
    llmApiKey,
    agentStatus?.custom_llm?.has_api_key,
    handleFetchCustomLlmModels,
  ]);

  const handleTestCustomLlm = async () => {
    const cleanBase = llmApiBase.replace(/\u00a0/g, ' ').trim();
    if (!/^https?:\/\/[^/\s]+/i.test(cleanBase)) {
      message.warning('请先填写有效的请求地址（例如 https://.../v1）');
      return;
    }
    setLlmTesting(true);
    setLlmProbeNotice(null);
    try {
      const res = await api.testCustomLlmConfig({
        api_base: cleanBase,
        api_key: llmApiKey.trim() || undefined,
        model: llmModel.trim() || undefined,
        disable_thinking: llmDisableThinking,
      });
      if (res.ok) {
        if (Array.isArray(res.models) && res.models.length > 0) {
          setLlmModels(res.models);
        }
        setLlmProbeNotice({
          kind: 'ok',
          text: res.message || `连通成功 · ${res.latency_ms ?? 0} ms`,
        });
      } else {
        setLlmProbeNotice({
          kind: 'err',
          text: res.error || '连通性测试失败',
        });
      }
    } catch (err) {
      setLlmProbeNotice({
        kind: 'err',
        text: err instanceof Error ? err.message : '连通性测试异常',
      });
    } finally {
      setLlmTesting(false);
    }
  };

  const llmModelSelectOptions = useMemo(() => {
    const q = llmModel.trim().toLowerCase();
    return llmModels
      .filter((m) => {
        if (!q) return true;
        return (
          m.id.toLowerCase().includes(q) ||
          (m.name ? m.name.toLowerCase().includes(q) : false)
        );
      })
      .slice(0, 120)
      .map((m) => {
        const ctxTxt =
          typeof m.context_length === 'number' && m.context_length > 0
            ? m.context_length >= 1000
              ? `${Math.round(m.context_length / 1000)}K`
              : String(m.context_length)
            : '';
        return {
          value: m.id,
          label: (
            <div className="hs-llm-model-opt">
              <span className="hs-llm-model-opt-id">{m.id}</span>
              {(m.name || ctxTxt) && (
                <span className="hs-llm-model-opt-meta">
                  {[m.name, ctxTxt].filter(Boolean).join(' · ')}
                </span>
              )}
            </div>
          ),
        };
      });
  }, [llmModels, llmModel]);

  const handleSaveCustomLlm = async () => {
    if (!llmApiBase.trim()) {
      message.warning('请填写接口 Base URL');
      return;
    }
    if (!llmModel.trim()) {
      message.warning('请填写模型 ID（Model）');
      return;
    }
    setLlmSaving(true);
    try {
      const res = await api.saveCustomLlmConfig({
        name: llmName.trim() || undefined,
        api_base: llmApiBase.trim(),
        model: llmModel.trim(),
        api_key: llmApiKey.trim() || undefined,
        disable_thinking: llmDisableThinking,
        activate: true,
      });
      if (!res.ok) {
        message.error(res.error || '保存大模型 API 配置失败');
        return;
      }
      setLlmApiKey('');
      setSelectedSdkKey(res.plugin_key || CUSTOM_LLM_KEY);
      setAgentSubMode('llm');
      setDecisionMode('sdk');
      message.success(res.message || '大模型 API 配置已保存并启用');
      await Promise.all([onRefreshStatus(), refreshAgentStatus(true)]);
    } catch (err) {
      message.error(err instanceof Error ? err.message : '保存大模型 API 异常');
    } finally {
      setLlmSaving(false);
    }
  };

  const handleQuitBox = async () => {
    setBusyAction('quit_box');
    try {
      const result = await api.quitBox();
      if (result.ok) message.success(result.message || '炉石盒子已退出');
      else message.error(result.error || '退出炉石盒子失败');
      await onRefreshStatus();
    } catch (error) {
      message.error(error instanceof Error ? error.message : '退出炉石盒子失败');
    } finally {
      setBusyAction(null);
    }
  };

  const handleForceRestartBox = async (modeOverride?: 'dom' | 'ocr') => {
    const targetMode: 'dom' | 'ocr' =
      modeOverride ||
      (cockpitMode === 'arena'
        ? 'dom'
        : decisionMode === 'box_ocr' || (!boxSelected && status?.box_dom?.enabled === false)
          ? 'ocr'
          : 'dom');
    setBusyAction('force_restart_box');
    try {
      const wantDom = targetMode === 'dom';
      if (Boolean(status?.box_dom?.enabled) !== wantDom) {
        await api.setBoxDom(wantDom);
      }
      const res = await api.launchBox(targetMode, true, true);
      await onRefreshStatus();
      if (!res.ok) {
        if (res.need_elevation && window.hsDesktop?.relaunchAsAdmin) {
          Modal.confirm({
            title: '需要管理员权限强制重启炉石盒子',
            content:
              res.error ||
              '网易炉石盒子（HSAng.exe）需要管理员权限清理残留并重启。是否现在以管理员身份重启 HPC？',
            okText: '以管理员重启',
            cancelText: '暂不提权',
            onOk: () => handleRelaunchAsAdmin(),
          });
        } else {
          message.error(res.error || '强制重启炉石盒子失败');
        }
        return;
      }
      message.success(
        res.message ||
          `已清理残留并重新拉起炉石盒子（${wantDom ? 'DOM 直读' : 'OCR 识别'}）`
      );
    } catch (err) {
      message.error(err instanceof Error ? err.message : '强制重启炉石盒子异常');
    } finally {
      setBusyAction(null);
    }
  };

  const handleLaunchBattlenet = async () => {
    setBusyAction('launch_battlenet');
    try {
      const res = await api.launchBattlenet();
      if (!res.ok) {
        message.error(res.error || '拉起战网客户端失败');
      } else {
        message.success(res.message || '已拉起战网客户端');
      }
      await onRefreshStatus();
    } catch (err) {
      message.error(err instanceof Error ? err.message : '拉起战网客户端异常');
    } finally {
      setBusyAction(null);
    }
  };

  const handleLaunchHearthstone = async () => {
    setBusyAction('launch_hs');
    try {
      const res = await api.launchHearthstone();
      if (!res.ok) {
        message.error(res.error || '拉起《炉石传说》失败');
      } else {
        message.success(res.message || '已通过战网拉起《炉石传说》');
      }
      await onRefreshStatus();
    } catch (err) {
      message.error(err instanceof Error ? err.message : '拉起《炉石传说》异常');
    } finally {
      setBusyAction(null);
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

  useEffect(() => {
    if (!supportsWinAdminPref) return;
    let cancelled = false;
    void window.hsDesktop
      ?.getUiPreferences?.()
      .then((res) => {
        if (!cancelled && res?.ok && typeof res.alwaysRunAsAdmin === 'boolean') {
          setAlwaysRunAsAdmin(res.alwaysRunAsAdmin);
        }
      })
      .catch(() => {});
    const unsub = window.hsDesktop?.onUiPreferencesChanged?.((prefs) => {
      if (typeof prefs?.alwaysRunAsAdmin === 'boolean') {
        setAlwaysRunAsAdmin(prefs.alwaysRunAsAdmin);
      }
    });
    return () => {
      cancelled = true;
      unsub?.();
    };
  }, [supportsWinAdminPref]);

  const handleToggleAlwaysRunAsAdmin = async (checked: boolean) => {
    if (!window.hsDesktop?.setAlwaysRunAsAdmin) return;
    try {
      const res = await window.hsDesktop.setAlwaysRunAsAdmin(checked);
      if (res?.ok) {
        setAlwaysRunAsAdmin(res.alwaysRunAsAdmin);
        message.success(
          res.alwaysRunAsAdmin
            ? '已开启「始终以管理员身份启动」（可在计划与系统或托盘菜单随时关闭）'
            : '已关闭「始终以管理员身份启动」'
        );
      }
    } catch (err) {
      message.error(err instanceof Error ? err.message : '保存启动权限设置失败');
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

  const handleSelectClassFilter = (nextClassCode: string) => {
    if (advising) return;
    setClassFilter(nextClassCode);
    if (nextClassCode !== 'ALL') {
      const classDecks = strategyOptions.filter(
        (opt) => inferDeckClass(opt.key).code === nextClassCode
      );
      if (classDecks.length > 0 && !classDecks.some((opt) => opt.key === selectedDeck)) {
        void handleSelectDeck(classDecks[0].key);
      }
    }
  };

  const handleCopyDeckCode = async () => {
    const code = currentDeckOption?.deck_code?.trim();
    if (!code) {
      message.warning('当前套牌暂无卡组代码');
      return;
    }
    const formatted = `### ${currentDeckCleanName}\n${code}`;
    try {
      await navigator.clipboard.writeText(formatted);
      setCopiedDeckCode(true);
      message.success(`已复制《${currentDeckCleanName}》卡组代码，可直接在炉石「我的收藏 → 新建套牌」导入`);
      window.setTimeout(() => setCopiedDeckCode(false), 2000);
    } catch {
      message.error('复制失败，请手动选中代码复制');
    }
  };

  const runLadderStart = async () => {
    setBusyAction('start');
    try {
      const res = await api.start(startStrategy);
      if (!res.ok) {
        if (res.need_elevation && window.hsDesktop?.relaunchAsAdmin) {
          Modal.confirm({
            title: '需要按需申请管理员权限',
            content:
              res.error ||
              '检测到《炉石传说》正以管理员身份运行，需要以管理员权限重启 HPC 后才能执行交互适配。是否立即提权重启？',
            okText: '以管理员重启',
            cancelText: '取消',
            onOk: () => handleRelaunchAsAdmin(),
          });
        } else {
          message.error(res.error || '启动 AI 实测失败');
        }
      } else {
        message.success(res.message || `已启动 AI 实测：${currentDeckCleanName}`);
        await onRefreshStatus();
      }
    } catch (err) {
      message.error(err instanceof Error ? err.message : '启动请求异常');
    } finally {
      setBusyAction(null);
    }
  };

  const executeStart = async () => {
    if (startNameHint) {
      message.warning(startNameHint);
      openAccountModal();
      return;
    }
    if (!boxSelected && !sdkSelected && !selectedDeck.startsWith('hearthpilot:')) {
      message.warning('请先从列表中选择一套训练卡组');
      return;
    }
    if (sdkSelected && !selectedSdkKey) {
      message.warning(
        agentSubMode === 'llm'
          ? '请先填写 Base URL、Model 与 API Key 并点击「保存并启用」'
          : '请先选择 MCP 或外部策略'
      );
      return;
    }
    const curClients = readGameClientStatus(status);
    let preflight = evaluateLadderBoxPreflight({
      decisionMode,
      isWin,
      boxStatus: status?.box_status,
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
          preflight = evaluateLadderBoxPreflight({
            decisionMode,
            isWin,
            boxStatus: fresh.box_status ?? status?.box_status,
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
        setBoxModalMode(decisionMode);
        return;
      }
    }
    await runLadderStart();
  };

  const activeLadderBoxPreflight = useMemo(() => {
    if (!boxModalMode) return null;
    const snap = status || boxModalSnapshot;
    const clients = readGameClientStatus(snap);
    return evaluateLadderBoxPreflight({
      decisionMode: boxModalMode,
      isWin,
      boxStatus: snap?.box_status ?? boxModalSnapshot?.box_status ?? undefined,
      hsRunning: clients.hsRunning,
      bnetRunning: clients.bnetRunning,
    });
  }, [boxModalMode, isWin, status, boxModalSnapshot]);

  const handleLadderModalLaunchBoxAndStart = async () => {
    const targetMode = boxModalMode;
    const preflight = activeLadderBoxPreflight;
    if (!targetMode || !preflight) return;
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
        setBoxModalMode(null);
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

      const wantDom = preflight.launchMode === 'dom';
      if (Boolean(status?.box_dom?.enabled) !== wantDom) {
        await api.setBoxDom(wantDom);
      }
      const res = await api.launchBox(preflight.launchMode, true, forceRestart);
      await onRefreshStatus();
      if (!res.ok) {
        if (res.need_elevation && window.hsDesktop?.relaunchAsAdmin) {
          setBoxModalMode(null);
          setBoxLaunchFailedOnce(false);
          Modal.confirm({
            title: '需要管理员权限启动炉石盒子',
            content:
              res.error ||
              '网易炉石盒子（HSAng.exe）需要管理员权限启动或重启。是否现在以管理员身份重启 HPC？',
            okText: '以管理员重启',
            cancelText: '暂不提权',
            onOk: () => handleRelaunchAsAdmin(),
          });
        } else {
          setBoxLaunchFailedOnce(true);
          message.error(res.error || '启动炉石盒子失败');
        }
        return;
      }
      let latestSnapshot: StatusSnapshot = status;
      let latestBox = (res as { box_status?: StatusSnapshot['box_status'] }).box_status;
      if (!latestBox?.running || latestBox?.hung || (wantDom && !latestBox?.cdp_ready)) {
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
        setBoxModalMode(null);
        setBoxLaunchFailedOnce(false);
        message.success('已拉起炉石盒子并通过战网拉起《炉石传说》，待游戏进入主界面后再点开始');
        return;
      }
      if (latestBox?.running && !latestBox?.hung) {
        setBoxModalMode(null);
        setBoxLaunchFailedOnce(false);
        setBusyAction(null);
        await runLadderStart();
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

  const handleCalibrateBox = async () => {
    try {
      const res = await api.calibrateBox();
      if (!res.ok) message.error(res.error || '无法打开校准窗口');
      else message.success(res.message || '校准窗口已启动，拖框对齐后按 S 保存');
    } catch (err) {
      message.error(err instanceof Error ? err.message : '无法打开校准窗口');
    }
  };

  const handleCheckRegions = async () => {
    setRegionModalOpen(true);
    setRegionLoading(true);
    try {
      const res = await api.fetchRegions();
      setRegionPreview(res);
      if (!res.ok && res.error) {
        message.error(res.error);
      }
    } catch (err) {
      const msg = err instanceof Error ? err.message : '区域校验截图失败';
      setRegionPreview({ ok: false, error: msg });
      message.error(msg);
    } finally {
      setRegionLoading(false);
    }
  };

  const openSwitchModelModal = async () => {
    setModelModalOpen(true);
    setModelListLoading(true);
    try {
      const res = await api.listModels();
      if (res.ok) {
        setAvailableModels(res.models || []);
        if (res.official_bundle) setOfficialBundle(res.official_bundle);
        const activeId =
          res.active_inference_model?.id ||
          status?.active_inference_model?.id ||
          res.models?.[0]?.id ||
          '';
        setPickedModelId(activeId);
      }
    } catch (err) {
      message.error(err instanceof Error ? err.message : '加载模型列表失败');
    } finally {
      setModelListLoading(false);
    }
  };

  const handleApplyPickedModel = async () => {
    if (!pickedModelId) return;
    setSwitchingModelBusy('apply');
    try {
      const res = await api.activateModel(pickedModelId);
      if (!res.ok) {
        message.error(res.error || '切换推理模型失败');
        return;
      }
      if (res.synced_strategy) {
        setSelectedDeck(res.synced_strategy);
        setClassFilter('ALL');
        setCopiedDeckCode(false);
      }
      const deckSuffix = res.synced_deck_name ? `，并同步联动套牌「${res.synced_deck_name}」` : '';
      message.success(`已切换当前推理模型为「${res.active_model?.display_name || ''}」${deckSuffix}`);
      setModelModalOpen(false);
      await onRefreshStatus();
      await onRefreshPilot?.();
    } catch (err) {
      message.error(err instanceof Error ? err.message : '切换模型异常');
    } finally {
      setSwitchingModelBusy(null);
    }
  };

  const customEngines = pilotInfo?.custom_engines || [];
  const activeCustomEngine = useMemo(
    () => customEngines.find((e) => e.is_active) || null,
    [customEngines]
  );
  const isCustomEngineActive = Boolean(pilotInfo?.environment?.is_custom_pilot_root);
  const activeEnginePath =
    activeCustomEngine?.root_path ||
    pilotInfo?.config?.pilot_root ||
    pilotInfo?.environment?.pilot_root ||
    '';
  const activeEngineDisplayName = useMemo(() => {
    if (activeCustomEngine?.name) return activeCustomEngine.name;
    if (isCustomEngineActive && activeEnginePath) {
      const normalized = activeEnginePath.replace(/[\\/]+$/, '');
      const parts = normalized.split(/[\\/]/);
      return parts[parts.length - 1] || '自定义实验引擎';
    }
    return '内置官方 HearthPilot';
  }, [activeCustomEngine, isCustomEngineActive, activeEnginePath]);

  const openSwitchEngineModal = () => {
    setEngineModalOpen(true);
    void onRefreshPilot?.();
  };

  const handleOpenPath = async (dirPath: string) => {
    if (!dirPath || !window.hsDesktop?.openPath) return;
    const res = await window.hsDesktop.openPath(dirPath);
    if (!res.ok) {
      message.error(res.error || '打开目录失败');
    }
  };

  const handleRevertOfficialFromModal = async () => {
    setSwitchingModelBusy('revert');
    try {
      const res = await api.revertToOfficialModel();
      if (!res.ok) {
        message.error(res.error || '切回官方权重失败');
        return;
      }
      message.success(`已切回官方推荐权重：${res.active_model?.display_name || ''}`);
      setModelModalOpen(false);
      await onRefreshStatus();
      await onRefreshPilot?.();
    } catch (err) {
      message.error(err instanceof Error ? err.message : '切回官方权重异常');
    } finally {
      setSwitchingModelBusy(null);
    }
  };

  const toggleAdvisor = async () => {
    const advisorStrategy = sdkSelected ? selectedSdkKey : selectedDeck;
    if (
      !advising &&
      (!advisorStrategy || (!sdkSelected && !advisorStrategy.startsWith('hearthpilot:')))
    ) {
      message.warning(
        sdkSelected ? '请先选择一套开放 SDK / 外部策略' : '请先从列表中选择一套训练卡组'
      );
      return;
    }
    setBusyAction('advisor');
    try {
      const result = await api.setAdvisor(!advising, advisorStrategy);
      if (!result.ok) {
        message.error(result.error || '只读推理参考切换失败');
        return;
      }
      message.success(
        result.message || (!advising ? '已开启只读推理参考浮窗，程序不触碰鼠标' : '已关闭只读推理参考')
      );
      await onRefreshStatus();
    } catch (err) {
      message.error(err instanceof Error ? err.message : '只读推理参考切换失败');
    } finally {
      setBusyAction(null);
    }
  };

  const handleStop = async (mode: 'now' | 'after_game' | 'cancel_after_game') => {
    setBusyAction(`stop_${mode}`);
    try {
      if (mode === 'after_game' || mode === 'cancel_after_game') {
        const res = await api.stop(mode);
        if (!res.ok) {
          message.error(res.error || (mode === 'cancel_after_game' ? '取消本局后停止失败' : '停止请求失败'));
        } else {
          message.info(
            res.message ||
              (mode === 'cancel_after_game' ? '已取消本局后停止，AI 实测将继续运行' : '已设置本局结束后停止')
          );
          await onRefreshStatus();
        }
        return;
      }
      const res = await forceStopAutomation({
        onEscalate: () => {
          message.warning('实测线程响应超时，正在强制终止并重启后端引擎…');
        },
      });
      if (!res.ok) {
        message.error(res.error || '停止请求失败');
      } else if (res.forced) {
        message.success(res.message);
        await onRefreshStatus();
      } else {
        message.info(res.message || '已停止 AI 实测');
        await onRefreshStatus();
      }
    } catch (err) {
      message.error(err instanceof Error ? err.message : '停止请求异常');
    } finally {
      setBusyAction(null);
    }
  };

  const handleConcedeNow = async () => {
    setBusyAction('concede');
    try {
      const res = await api.concedeNow();
      if (!res.ok) {
        message.error(res.error || '结束当局执行失败');
      } else {
        message.success(res.message || '已发送结束当局指令');
        await onRefreshStatus();
      }
    } catch (err) {
      message.error(err instanceof Error ? err.message : '结束当局指令异常');
    } finally {
      setBusyAction(null);
    }
  };

  const handleEnterBattle = async () => {
    setBusyAction('enter');
    try {
      const res = await api.enterBattle('standard');
      if (!res.ok) {
        message.error(res.error || '进入传统对战失败');
      } else {
        message.success(res.message || '正在引导进入传统对战界面');
      }
    } catch (err) {
      message.error(err instanceof Error ? err.message : '操作异常');
    } finally {
      setBusyAction(null);
    }
  };

  const handleRestartHS = async () => {
    setBusyAction('restart_hs');
    try {
      const res = await api.restartHearthstone();
      if (!res.ok) {
        message.error(res.error || '重启炉石失败');
      } else {
        message.info(res.message || '已触发炉石客户端重启流程');
      }
    } catch (err) {
      message.error(err instanceof Error ? err.message : '重启异常');
    } finally {
      setBusyAction(null);
    }
  };

  const plan = view?.plan ?? parseLatestStrategy([]);

  const filteredLogs = useMemo(() => {
    const q = logSearch.trim().toLowerCase();
    return logs.filter((item) => {
      const text = (item.clean || item.msg || item.text || '').trim();
      if (!text || text.startsWith('环境自检')) return false;
      const lvl = (item.eff_level || item.level || 'INFO').toUpperCase();
      if (logCategory === 'STRATEGY') {
        if (!text.includes('[策略推荐]') && !text.includes('[策略换牌]')) return false;
      } else if (logCategory === 'EXEC') {
        if (
          !text.includes('[执行]') &&
          !text.includes('[操作确认]') &&
          !text.includes('[操作失败]') &&
          !text.includes('执行结果：') &&
          !text.includes('[推荐]') &&
          !text.includes('推荐动作') &&
          !text.includes('执行成功') &&
          !text.includes('回合结束')
        ) {
          return false;
        }
      } else if (logCategory === 'WARN') {
        if (lvl !== 'WARN' && lvl !== 'ERROR') return false;
      }
      if (q && !text.toLowerCase().includes(q)) return false;
      return true;
    });
  }, [logs, logCategory, logSearch]);

  const lastFilteredLog = filteredLogs[filteredLogs.length - 1];
  useEffect(() => {
    if (autoScroll && terminalRef.current) {
      terminalRef.current.scrollTop = terminalRef.current.scrollHeight;
    }
  }, [lastFilteredLog, filteredLogs.length, autoScroll]);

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

  const isRunning = Boolean(status?.running || status?.starting);
  const isActiveMatch = Boolean(view && !view.standby);
  const stageDisplayLabel = advising
    ? view?.phase || '等待对局'
    : isRunning
      ? status?.state_label || '运行中'
      : status?.phase === 'waiting'
        ? '定时待命'
        : '就绪待机';

  const liveWinProb = !isActiveMatch
    ? null
    : !advising && status?.concede_detect?.rate != null
      ? Number(status.concede_detect.rate)
      : plan.winProb != null
        ? plan.winProb
        : null;

  const hsProcessAlive = status?.liveness?.process
    ? status.liveness.process !== 'stopped'
    : Boolean(isRunning && status?.state && status.state !== 'Leave Hearth Stone');

  const envStatusChips = useMemo(
    () =>
      buildEnvironmentStatusChips({
        connected,
        isWin,
        cockpitMode,
        decisionMode,
        status,
        hsProcessAlive,
      }),
    [connected, isWin, cockpitMode, decisionMode, status, hsProcessAlive]
  );

  // Additional non-env services (excluding Hearthstone / Battle.net / HSBox which are always expanded in the top bar)
  const unstartedServices = useMemo<LiveServiceItem[]>(() => {
    if (!connected) {
      return [
        {
          key: 'backend',
          label: '本地控制后端',
          running: false,
          detail: '本地后台服务未启动或正在重连',
        },
      ];
    }
    const expandedKeys = new Set(['hearthstone', 'battlenet', 'hsbox']);
    const list: LiveServiceItem[] = [];
    if (Array.isArray(status.live_services)) {
      for (const svc of status.live_services) {
        if (expandedKeys.has(svc.key)) continue;
        if ((sdkSelected || boxSelected || cockpitMode === 'arena') && svc.key === 'hearthpilot') continue;
        if (!svc.running) {
          list.push(svc);
        }
      }
    } else if (
      !sdkSelected &&
      !boxSelected &&
      cockpitMode !== 'arena' &&
      pilotInfo &&
      !pilotInfo.environment?.ready
    ) {
      list.push({
        key: 'hearthpilot',
        label: 'HearthPilot 推理引擎',
        running: false,
        detail: '推理引擎未就绪',
      });
    }
    if (hostPlatform === 'darwin' && status.permissions) {
      if (!status.permissions.accessibility) {
        list.push({
          key: 'perm_ax',
          label: 'macOS 辅助功能权限',
          running: false,
          detail: '未授权辅助功能',
        });
      }
      if (!status.permissions.screen) {
        list.push({
          key: 'perm_screen',
          label: 'macOS 屏幕录制权限',
          running: false,
          detail: '未授权屏幕录制',
        });
      }
    }
    return list;
  }, [connected, status, pilotInfo, hostPlatform, sdkSelected, boxSelected, cockpitMode]);

  const arenaRunning = Boolean(status?.arena?.running || status?.arena?.starting);
  const activeUsesBox = cockpitMode === 'arena' ? arenaUsingBox : boxSelected;
  const winNeedsElevation = Boolean(
    isWin && status && status.is_admin === false && (status.hs_elevated === true || activeUsesBox)
  );
  const winStandardPrivilege = Boolean(
    isWin && status && status.is_admin === false && !winNeedsElevation
  );

  const elevationPopoverContent = (
    <div style={{ maxWidth: 320, display: 'flex', flexDirection: 'column', gap: 10 }}>
      <Text strong style={{ fontSize: 12.5 }}>
        {winNeedsElevation
          ? status.hs_elevated === true
            ? '检测到《炉石传说》正以管理员身份运行'
            : '盒子模式建议按需提权以兼容炉石盒子悬浮层'
          : '当前以标准权限运行（启动免 UAC 弹窗）'}
      </Text>
      <Text type="secondary" style={{ fontSize: 12, lineHeight: 1.55 }}>
        {winNeedsElevation
          ? status.hs_elevated === true
            ? '受 Windows UIPI 保护限制，标准权限无法向管理员权限游戏窗口传递鼠标交互，请按需提权后启动。'
            : '网易炉石盒子（HSAng.exe）以管理员权限运行，其悬浮层可能拦截标准权限交互事件；以管理员重启即可正常调试。'
          : '常规训练、离线评测、只读参考及标准权限下的 HearthPilot AI 实测均可直接使用；使用管理员客户端或盒子时可按需提权。'}
      </Text>
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 10 }}>
        {supportsWinAdminPref ? (
          <Checkbox
            checked={alwaysRunAsAdmin}
            onChange={(e) => void handleToggleAlwaysRunAsAdmin(e.target.checked)}
            style={{ fontSize: 12 }}
          >
            始终以管理员启动
          </Checkbox>
        ) : (
          <span />
        )}
        <Button
          size="small"
          type={winNeedsElevation ? 'primary' : 'default'}
          onClick={() => void handleRelaunchAsAdmin()}
        >
          {winNeedsElevation ? '以管理员重启' : '切换管理员权限'}
        </Button>
      </div>
    </div>
  );

  const envStatusPopoverContent = (
    <div style={{ width: 320, display: 'flex', flexDirection: 'column', gap: 8 }}>
      <Text strong style={{ fontSize: 12.5 }}>
        实时环境状态
      </Text>
      <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
        {envStatusChips.map((chip) => (
          <div
            key={chip.key}
            style={{
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'space-between',
              gap: 8,
              padding: '6px 9px',
              borderRadius: 8,
              background: 'var(--hs-card-elevated)',
              border: '1px solid var(--hs-shell-ring)',
            }}
          >
            <div style={{ minWidth: 0 }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
                <span
                  className="hs-deck-pill-dot"
                  style={{
                    backgroundColor:
                      chip.state === 'ok'
                        ? '#10b981'
                        : chip.state === 'error'
                          ? '#ef4444'
                          : chip.state === 'warn'
                            ? '#f59e0b'
                            : '#94a3b8',
                  }}
                />
                <Text strong style={{ fontSize: 12 }}>
                  {chip.fullLabel}
                </Text>
              </div>
              <Text type="secondary" style={{ fontSize: 11.5, display: 'block', marginTop: 2 }}>
                {chip.detail}
              </Text>
            </div>
            {chip.key === 'hearthstone' && chip.state === 'off' && (
              <Button
                size="small"
                type="primary"
                loading={busyAction === 'launch_hs'}
                disabled={!connected || Boolean(busyAction)}
                onClick={() => void handleLaunchHearthstone()}
              >
                启动炉石
              </Button>
            )}
            {chip.key === 'hearthstone' && isWin && chip.state === 'ok' && (
              <Button
                size="small"
                loading={busyAction === 'align_window'}
                disabled={!connected || isRunning || arenaRunning || advising || Boolean(busyAction)}
                onClick={() => void handleAlignWindow()}
              >
                对齐 1080p
              </Button>
            )}
            {chip.key === 'battlenet' && chip.state === 'off' && (
              <Button
                size="small"
                type="primary"
                loading={busyAction === 'launch_battlenet'}
                disabled={!connected || Boolean(busyAction)}
                onClick={() => void handleLaunchBattlenet()}
              >
                启动战网
              </Button>
            )}
            {chip.key === 'hsbox' && isWin && (
              <Space size={6}>
                <Popconfirm
                  title="强制重启网易炉石盒子？"
                  description="将强杀炉石盒子全部残留进程，并按当前模式重新拉起。"
                  okText="强制重启"
                  cancelText="取消"
                  onConfirm={() => void handleForceRestartBox()}
                >
                  <Button
                    size="small"
                    icon={<ArrowsClockwise size={12.5} />}
                    loading={busyAction === 'force_restart_box'}
                    disabled={!connected || isRunning || arenaRunning || advising || Boolean(busyAction)}
                  >
                    强制重启盒子
                  </Button>
                </Popconfirm>
                {status?.box_status?.running && (
                  <Popconfirm
                    title="完全退出炉石盒子？"
                    description="会结束炉石盒子并清理残留进程，下次启动评测时将检测引导拉起。"
                    okText="退出盒子"
                    cancelText="取消"
                    okButtonProps={{ danger: true }}
                    onConfirm={handleQuitBox}
                  >
                    <Button
                      size="small"
                      danger
                      loading={busyAction === 'quit_box'}
                      disabled={!connected || isRunning || arenaRunning || advising || Boolean(busyAction)}
                    >
                      退出盒子
                    </Button>
                  </Popconfirm>
                )}
              </Space>
            )}
          </div>
        ))}
      </div>
    </div>
  );

  const servicePopoverContent = (
    <div style={{ maxWidth: 320, display: 'flex', flexDirection: 'column', gap: 8 }}>
      <Text strong style={{ fontSize: 12.5 }}>
        实时检测 · {unstartedServices.length} 项服务未启动
      </Text>
      <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
        {unstartedServices.map((svc) => (
          <div
            key={svc.key}
            style={{
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'space-between',
              gap: 8,
              padding: '5px 8px',
              borderRadius: 7,
              background: 'var(--hs-card-elevated)',
              border: '1px solid var(--hs-shell-ring)',
            }}
          >
            <Tag bordered={false} color="warning" style={{ margin: 0, fontWeight: 600, fontSize: 11.5 }}>
              {svc.label}
            </Tag>
            {svc.detail && (
              <Text type="secondary" style={{ fontSize: 11.5 }}>
                {svc.detail}
              </Text>
            )}
          </div>
        ))}
      </div>
      {unstartedServices.some((s) => s.key.startsWith('perm_')) && onOpenInitPage && (
        <Button size="small" type="primary" ghost onClick={onOpenInitPage} style={{ alignSelf: 'flex-end' }}>
          检查系统授权
        </Button>
      )}
    </div>
  );

  const ladderSummaryText = useMemo(() => {
    const modeLabel = boxSelected
      ? boxOcrSelected
        ? '盒子 OCR'
        : '盒子 DOM'
      : sdkSelected
        ? `${agentSubMode === 'mcp' ? 'MCP' : 'SDK'} · ${currentDeckCleanName}`
        : `HearthPilot · ${currentDeckCleanName}`;
    const rhythmLabel = status?.human_like?.enabled ? '平滑节拍' : '标准直驱';
    const concedeLabel = status?.concede?.enabled
      ? `早停 <${status.concede.threshold}%`
      : '早停关';
    return `${modeLabel} → ${rhythmLabel} → ${concedeLabel}`;
  }, [boxSelected, boxOcrSelected, sdkSelected, agentSubMode, currentDeckCleanName, status?.human_like?.enabled, status?.concede?.enabled, status?.concede?.threshold]);

  return (
    <div className="hs-deck-root">
      {/* Compact Unified Cockpit Top Bar */}
      <div className="hs-deck-header">
        <Segmented
          className="hs-mode-segmented"
          size="middle"
          value={cockpitMode}
          onChange={(v) => handleSelectCockpitMode(v as 'ladder' | 'arena')}
          options={[
            {
              value: 'ladder',
              label: (
                <Space size={6} style={{ padding: '1px 5px' }}>
                  <Sword size={14} weight={cockpitMode === 'ladder' ? 'fill' : 'duotone'} />
                  <span style={{ fontWeight: 700 }}>天梯</span>
                  {(isRunning || advising) && (
                    <Tag bordered={false} color="success" style={{ margin: 0, fontSize: 10.5, lineHeight: '16px' }}>
                      {advising ? '只读中' : '运行中'}
                    </Tag>
                  )}
                </Space>
              ),
            },
            {
              value: 'arena',
              label: (
                <Space size={6} style={{ padding: '1px 5px' }}>
                  <Crown size={14} weight={cockpitMode === 'arena' ? 'fill' : 'duotone'} />
                  <span style={{ fontWeight: 700 }}>竞技场</span>
                  {arenaRunning && (
                    <Tag bordered={false} color="success" style={{ margin: 0, fontSize: 10.5, lineHeight: '16px' }}>
                      {status?.arena?.advising_only ? '选牌助手' : '运行中'}
                    </Tag>
                  )}
                </Space>
              ),
            },
          ]}
        />

        <div className="hs-deck-header-tools">
          <Popover placement="bottomRight" content={envStatusPopoverContent}>
            <button type="button" className="hs-deck-pill hs-env-status-pill" aria-label="实时环境状态">
              {envStatusChips.map((chip, idx) => (
                <React.Fragment key={chip.key}>
                  {idx > 0 && <span className="hs-env-sep" />}
                  <span
                    className={`hs-env-chip${
                      chip.state === 'off'
                        ? ' is-off'
                        : chip.state === 'error'
                          ? ' is-error'
                          : chip.state === 'warn'
                            ? ' is-warn'
                            : ''
                    }`}
                  >
                    <span
                      className="hs-deck-pill-dot"
                      style={{
                        backgroundColor:
                          chip.state === 'ok'
                            ? '#10b981'
                            : chip.state === 'error'
                              ? '#ef4444'
                              : chip.state === 'warn'
                                ? '#f59e0b'
                                : '#94a3b8',
                      }}
                    />
                    <span>{chip.chipLabel}</span>
                  </span>
                </React.Fragment>
              ))}
            </button>
          </Popover>

          {unstartedServices.length > 0 && (
            <Popover placement="bottomRight" content={servicePopoverContent}>
              <button
                type="button"
                className="hs-deck-pill is-warning"
                onClick={
                  unstartedServices.some((s) => s.key.startsWith('perm_')) && onOpenInitPage
                    ? onOpenInitPage
                    : undefined
                }
              >
                <Warning size={14} weight="fill" style={{ flexShrink: 0 }} />
                <span className="hs-deck-pill-text">
                  {unstartedServices.length === 1
                    ? `未启动：${unstartedServices[0].label}`
                    : `${unstartedServices.length} 项服务未启动`}
                </span>
              </button>
            </Popover>
          )}

          {winNeedsElevation && (
            <Popover placement="bottomRight" content={elevationPopoverContent}>
              <button
                type="button"
                className="hs-deck-pill is-warning"
                onClick={() => void handleRelaunchAsAdmin()}
              >
                <ShieldWarning size={14} weight="fill" style={{ flexShrink: 0 }} />
                <span>管理员重启</span>
              </button>
            </Popover>
          )}

          {winStandardPrivilege && (
            <Popover placement="bottomRight" content={elevationPopoverContent}>
              <button type="button" className="hs-deck-pill is-subtle">
                <ShieldWarning size={13.5} weight="duotone" style={{ flexShrink: 0 }} />
                <span>标准权限</span>
              </button>
            </Popover>
          )}

          <AccountLogTrigger
            savedPlayerName={savedPlayerName}
            playerName={playerName}
            logRoot={status.config?.log_root}
            onClick={openAccountModal}
          />
        </div>
      </div>

      {cockpitMode === 'arena' ? (
        <ArenaCockpitPanel
          connected={connected}
          status={status}
          logs={logs}
          playerName={playerName}
          savedPlayerName={savedPlayerName}
          onOpenAccountModal={openAccountModal}
          onUsingBoxChange={setArenaUsingBox}
          onRefreshStatus={onRefreshStatus}
          onClearLocalLogs={onClearLocalLogs}
        />
      ) : (
        <div className="hs-deck-body">
          {/* Left Column: Action Dock + Core Decision Config */}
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
                    {advising ? (
                      <>
                        <Eye size={14} weight="fill" style={{ color: 'var(--hs-emerald)' }} />
                        <span style={{ color: 'var(--hs-emerald)' }}>只读推理与轨迹录制中</span>
                      </>
                    ) : isRunning ? (
                      <>
                        <Robot size={14} weight="fill" style={{ color: 'var(--hs-accent)' }} />
                        <span style={{ color: 'var(--hs-accent)' }}>端到端评测与录制中</span>
                      </>
                    ) : (
                      <span>选择评测与轨迹录制模式</span>
                    )}
                  </span>
                  {status?.schedule_start && (
                    <Tag color="processing" bordered={false} style={{ margin: 0, borderRadius: 999, fontSize: 11 }}>
                      采样窗 {status.schedule_start.slice(11, 16)}
                    </Tag>
                  )}
                </div>

                {!isRunning ? (
                  <div className="hs-mode-btn-row">
                    {!boxSelected && (
                      <button
                        type="button"
                        className={`hs-mode-cta is-hint ${advising ? 'is-active' : ''}`}
                        disabled={(!(sdkSelected ? selectedSdkKey : selectedDeck) && !advising) || arenaRunning || busyAction === 'start' || !connected}
                        onClick={() => void toggleAdvisor()}
                      >
                        <span className="hs-mode-icon">
                          {advising ? <Stop size={16} weight="fill" /> : <Sparkle size={16} weight="fill" />}
                        </span>
                        <span style={{ minWidth: 0 }}>
                          <span className="hs-mode-title">
                            {busyAction === 'advisor'
                              ? '切换中…'
                              : advising
                                ? '停止只读录制'
                                : '只读推理与录制'}
                          </span>
                          <span className="hs-mode-sub">
                            {arenaRunning ? '竞技场评测运行中' : advising ? '浮窗录制中 · 点击停止' : '浮窗参考 · 零交互落盘'}
                          </span>
                        </span>
                      </button>
                    )}

                    <button
                      type="button"
                      className="hs-mode-cta is-auto"
                      disabled={Boolean(startNameHint) || !startStrategy || advising || arenaRunning || Boolean(busyAction) || !connected}
                      aria-describedby={startNameHint ? 'cockpit-start-name-hint' : undefined}
                      onClick={() => void executeStart()}
                    >
                      <span className="hs-mode-icon">
                        <Play size={16} weight="fill" />
                      </span>
                      <span style={{ minWidth: 0 }}>
                        <span className="hs-mode-title">
                          {busyAction === 'start' ? '启动中…' : '开始实景评测'}
                        </span>
                        <span className="hs-mode-sub">
                          {arenaRunning ? '竞技场评测运行中' : '决策验证 · 同步旁路录盘'}
                        </span>
                      </span>
                    </button>
                  </div>
                ) : (
                  <div style={{ display: 'flex', gap: 8 }}>
                    <Button
                      danger
                      type="primary"
                      loading={busyAction === 'stop_now'}
                      icon={<Stop size={16} weight="fill" />}
                      onClick={() => handleStop('now')}
                      style={{ flex: 1, height: 42, fontWeight: 700, borderRadius: 10 }}
                    >
                      停止实景评测
                    </Button>
                    <Button
                      type={status?.stop_after_game ? 'primary' : 'default'}
                      ghost={status?.stop_after_game}
                      loading={busyAction === 'stop_after_game' || busyAction === 'stop_cancel_after_game'}
                      icon={<Timer size={16} weight="duotone" />}
                      onClick={() => handleStop(status?.stop_after_game ? 'cancel_after_game' : 'after_game')}
                      style={{ height: 42, borderRadius: 10, fontWeight: 600 }}
                    >
                      {status?.stop_after_game ? '取消归档后停' : '本局归档后停'}
                    </Button>
                  </div>
                )}

                {!isRunning && startNameHint && (
                  <Button
                    id="cockpit-start-name-hint"
                    className="hs-start-name-hint"
                    type="link"
                    size="small"
                    onClick={openAccountModal}
                  >
                    {startNameHint} →
                  </Button>
                )}

                {!advising && (
                  <Tooltip title={`当前生效：${ladderSummaryText}`}>
                    <div className="hs-deck-summary-bar" style={{ marginTop: 8 }}>
                      <span className="hs-deck-summary-label">当前生效：</span>
                      <span className="hs-deck-summary-text">{ladderSummaryText}</span>
                    </div>
                  </Tooltip>
                )}

                {/* Live Sample Recording & Hard-Case Strip */}
                <div className="hs-rec-strip">
                  <div className="hs-rec-strip-left">
                    <span
                      className={`hs-status-dot ${
                        sampleStats?.active_recording || isRunning || advising ? 'pulsing' : ''
                      }`}
                      style={{
                        backgroundColor:
                          sampleStats?.active_recording || isRunning || advising
                            ? 'var(--hs-emerald)'
                            : 'var(--hs-text-muted)',
                      }}
                    />
                    <span className="hs-rec-strip-label">
                      {sampleStats?.active_recording || isRunning || advising
                        ? '旁路轨迹录制中'
                        : '轨迹录制就绪'}
                    </span>
                    <span className="hs-rec-strip-meta">
                      已收录 {sampleStats?.total_matches ?? 0} 局
                    </span>
                  </div>
                  <Space size={4}>
                    {(sampleStats?.hard_case_matches ?? 0) > 0 && onOpenSampleLibrary && (
                      <button
                        type="button"
                        className="hs-rec-pill is-warn"
                        onClick={() => onOpenSampleLibrary({ quickView: 'hard' })}
                      >
                        错题 {sampleStats?.hard_case_matches}
                      </button>
                    )}
                    {onOpenSampleLibrary && (
                      <button
                        type="button"
                        className="hs-rec-pill"
                        onClick={() => onOpenSampleLibrary({ quickView: 'all' })}
                      >
                        复盘库 →
                      </button>
                    )}
                  </Space>
                </div>
              </div>

              {advising ? (
                <div
                  style={{
                    padding: '7px 10px',
                    borderRadius: 9,
                    background: 'var(--hs-emerald-soft)',
                    border: '1px solid var(--hs-emerald-border)',
                    fontSize: 11.5,
                    color: 'var(--hs-text-secondary)',
                    display: 'flex',
                    alignItems: 'center',
                    gap: 7,
                  }}
                >
                  <Eye size={14} weight="duotone" style={{ color: 'var(--hs-emerald)', flexShrink: 0 }} />
                  <span>只读录制已就绪：对局时左上角展示推理浮窗，零交互保存整局盘面供复盘。</span>
                </div>
              ) : (
                <div className="hs-utility-strip">
                  <Tooltip title="仅拉起炉石并定位至「传统对战 → 选择套牌」后停住，不会启动实景评测">
                    <Button
                      size="small"
                      loading={busyAction === 'enter' || Boolean(status?.enter_battle?.running)}
                      disabled={isRunning || arenaRunning || Boolean(status?.restart_hs?.running)}
                      icon={<GameController size={13.5} weight="duotone" />}
                      onClick={handleEnterBattle}
                      style={{ borderRadius: 8 }}
                    >
                      {status?.enter_battle?.running ? '定位准备页中…' : '定位对局准备页'}
                    </Button>
                  </Tooltip>
                  <Popconfirm
                    title="确认重启炉石传说客户端？"
                    description="会关闭炉石并清空日志后重新拉起至主界面，重启后保持待机，不会启动实景评测。"
                    okText="重启炉石"
                    cancelText="取消"
                    onConfirm={handleRestartHS}
                  >
                    <Tooltip title="重启炉石并回到主界面待机，不会启动实景评测">
                      <Button
                        size="small"
                        loading={busyAction === 'restart_hs' || Boolean(status?.restart_hs?.running)}
                        disabled={arenaRunning || Boolean(status?.enter_battle?.running)}
                        icon={<ArrowsClockwise size={13.5} />}
                        style={{ borderRadius: 8 }}
                      >
                        {status?.restart_hs?.running ? '重启炉石中…' : '重启炉石'}
                      </Button>
                    </Tooltip>
                  </Popconfirm>
                  <Popconfirm
                    title="确认中止当前对局采样？"
                    okText="确认中止"
                    okButtonProps={{ danger: true }}
                    cancelText="取消"
                    onConfirm={handleConcedeNow}
                  >
                    <Button
                      size="small"
                      loading={busyAction === 'concede'}
                      disabled={arenaRunning}
                      icon={<FlagBanner size={13.5} weight="duotone" />}
                      style={{ borderRadius: 8 }}
                    >
                      中止本局采样
                    </Button>
                  </Popconfirm>
                </div>
              )}

              {!advising && !isRunning && (status?.enter_battle?.running || status?.restart_hs?.running) && (
                <Alert
                  type="info"
                  showIcon
                  style={{ borderRadius: 9, padding: '6px 10px' }}
                  message={
                    status?.restart_hs?.running
                      ? '正在重启炉石客户端（回主界面待机）'
                      : '正在引导进入传统对战（到选牌页停住）'
                  }
                  action={
                    <Button
                      size="small"
                      danger
                      onClick={async () => {
                        try {
                          const res = await api.cancelAll();
                          message.info(res.message || '已取消当前引导操作');
                          await onRefreshStatus();
                        } catch (err) {
                          message.error(err instanceof Error ? err.message : '取消失败');
                        }
                      }}
                    >
                      取消
                    </Button>
                  }
                />
              )}
            </div>

            <div className="hs-bezel hs-deck-config-card">
              <div className="hs-bezel-inner" style={{ display: 'flex', flexDirection: 'column', gap: 11 }}>
                <div
                  style={{
                    display: 'flex',
                    alignItems: 'center',
                    justifyContent: 'space-between',
                    gap: 8,
                    flexWrap: 'wrap',
                  }}
                >
                  <div className="hs-eyebrow" style={{ marginBottom: 0 }}>
                    <Brain size={14} weight="bold" style={{ color: 'var(--hs-accent)' }} />
                    <span>评测策略与推理引擎配置</span>
                  </div>
                  <Tag bordered={false} color="processing" style={{ margin: 0, fontSize: 11 }}>
                    {isMac ? 'macOS · HearthPilot / MCP' : 'Win · 盒子 / HearthPilot / MCP'}
                  </Tag>
                </div>

                {/* 1. 决策模式（三卡并列：网易炉石盒子 / HearthPilot / MCP & Agent） */}
                <div>
                  <div className="hs-config-step-label">
                    <span>1. 评测推理源</span>
                  </div>
                  <div className="hs-radio-card-grid is-cols-3" role="radiogroup" aria-label="决策模式">
                    <button
                      type="button"
                      role="radio"
                      aria-checked={boxSelected}
                      disabled={isMac || isRunning || advising || Boolean(busyAction)}
                      className={`hs-radio-card${boxSelected ? ' is-selected' : ''}`}
                      onClick={() => {
                        if (!boxSelected) {
                          void handleSelectDecisionMode(
                            status?.box_dom?.enabled === false ? 'box_ocr' : 'box_dom'
                          );
                        }
                      }}
                    >
                      <div className="hs-radio-card-top">
                        <span className="hs-radio-card-title">网易炉石盒子</span>
                        <span className="hs-radio-card-check">
                          {boxSelected ? (
                            <CheckCircle size={16} weight="fill" />
                          ) : (
                            <Circle size={16} />
                          )}
                        </span>
                      </div>
                      <span className="hs-radio-card-sub">
                        {isMac
                          ? '仅支持 Windows'
                          : boxOcrSelected
                            ? '教师参考 · OCR 采集'
                            : '教师参考 · DOM 直读'}
                      </span>
                    </button>

                    <button
                      type="button"
                      role="radio"
                      aria-checked={!boxSelected && !sdkSelected}
                      disabled={isRunning || advising || Boolean(busyAction)}
                      className={`hs-radio-card${!boxSelected && !sdkSelected ? ' is-selected' : ''}`}
                      onClick={() => {
                        if (boxSelected || sdkSelected) {
                          void handleSelectDecisionMode('hearthpilot');
                        }
                      }}
                    >
                      <div className="hs-radio-card-top">
                        <span className="hs-radio-card-title">HearthPilot</span>
                        <span className="hs-radio-card-check">
                          {!boxSelected && !sdkSelected ? (
                            <CheckCircle size={16} weight="fill" />
                          ) : (
                            <Circle size={16} />
                          )}
                        </span>
                      </div>
                      <span className="hs-radio-card-sub">
                        内置 {strategyOptions.length || 52} 套模型 · 支持只读
                      </span>
                    </button>

                    <button
                      type="button"
                      role="radio"
                      aria-checked={sdkSelected}
                      disabled={isRunning || advising || Boolean(busyAction)}
                      className={`hs-radio-card${sdkSelected ? ' is-selected' : ''}`}
                      onClick={() => {
                        if (!sdkSelected) {
                          void handleSelectDecisionMode('sdk');
                        }
                      }}
                    >
                      <div className="hs-radio-card-top">
                        <span className="hs-radio-card-title">MCP / Agent</span>
                        <span className="hs-radio-card-check">
                          {sdkSelected ? (
                            <CheckCircle size={16} weight="fill" />
                          ) : (
                            <Circle size={16} />
                          )}
                        </span>
                      </div>
                      <span className="hs-radio-card-sub">
                        {sdkSelected && agentSubMode === 'llm'
                          ? '大模型 API / SDK 策略'
                          : 'Coding Agent 一键接入'}
                      </span>
                    </button>
                  </div>

                  {sdkSelected ? (
                    <div className="hs-radio-subpanel" style={{ gap: 8 }}>
                      <div
                        style={{
                          display: 'flex',
                          alignItems: 'center',
                          justifyContent: 'space-between',
                          flexWrap: 'wrap',
                          gap: 6,
                        }}
                        role="radiogroup"
                        aria-label="MCP 与外部策略子模式"
                      >
                        <Space size={6} wrap>
                          <button
                            type="button"
                            role="radio"
                            aria-checked={agentSubMode === 'mcp'}
                            disabled={isRunning || advising || Boolean(busyAction)}
                            className={`hs-mode-chip${agentSubMode === 'mcp' ? ' is-selected' : ''}`}
                            onClick={() => {
                              if (agentSubMode !== 'mcp') {
                                void handleSwitchAgentSubMode('mcp');
                              }
                            }}
                          >
                            {agentSubMode === 'mcp' && <Check size={12} weight="bold" />}
                            <span>MCP 客户端接管</span>
                          </button>
                          <button
                            type="button"
                            role="radio"
                            aria-checked={agentSubMode === 'llm'}
                            disabled={isRunning || advising || Boolean(busyAction)}
                            className={`hs-mode-chip${agentSubMode === 'llm' ? ' is-selected' : ''}`}
                            onClick={() => {
                              if (agentSubMode !== 'llm') {
                                void handleSwitchAgentSubMode('llm');
                              }
                            }}
                          >
                            {agentSubMode === 'llm' && <Check size={12} weight="bold" />}
                            <span>大模型 API / SDK</span>
                          </button>
                        </Space>
                      </div>

                      {agentSubMode === 'mcp' ? (
                        <div style={{ display: 'flex', flexDirection: 'column', gap: 7 }}>
                          {(() => {
                            const mcpList = agentStatus?.mcp_clients || [
                              { id: 'codex', name: 'Codex', detected: false, configured: false, needs_update: false, selected: false, config_path: '' },
                              { id: 'claude_code', name: 'Claude Code', detected: false, configured: false, needs_update: false, selected: false, config_path: '' },
                              { id: 'cursor', name: 'Cursor', detected: false, configured: false, needs_update: false, selected: false, config_path: '' },
                              { id: 'antigravity', name: 'Antigravity', detected: false, configured: false, needs_update: false, selected: false, config_path: '' },
                            ];
                            const selectedClient =
                              mcpList.find((c) => c.selected) ||
                              mcpList.find((c) => c.configured && !c.needs_update) ||
                              null;
                            const activeMcpName =
                              agentStatus?.active_mcp_client_name || selectedClient?.name || '';

                            return (
                              <>
                                <div
                                  style={{
                                    display: 'flex',
                                    alignItems: 'center',
                                    justifyContent: 'space-between',
                                    flexWrap: 'wrap',
                                    gap: 6,
                                  }}
                                >
                                  <Space size={6} wrap>
                                    <Tag
                                      bordered={false}
                                      color={
                                        agentStatus?.broker?.decision_pending
                                          ? 'warning'
                                          : activeMcpName
                                            ? 'processing'
                                            : 'default'
                                      }
                                      style={{ margin: 0, fontSize: 11, fontWeight: 600 }}
                                    >
                                      {agentStatus?.broker?.decision_pending
                                        ? `● ${activeMcpName || 'Agent'} 思考中 (T${agentStatus.broker.turn || '?'})`
                                        : activeMcpName
                                          ? isRunning || advising
                                            ? `● ${activeMcpName} 独占接管中`
                                            : `● 当前选用：${activeMcpName}`
                                          : '● 请在下方选定 1 个接管客户端'}
                                    </Tag>
                                    <Text type="secondary" style={{ fontSize: 11.5 }}>
                                      {activeMcpName
                                        ? selectedClient?.id === 'claude_code' || selectedClient?.id === 'codex'
                                          ? `点上方「开始实景评测」将在后台同步拉起 ${activeMcpName} 接管`
                                          : `点击开始后将开打口令粘贴至 ${activeMcpName} 对话框即可接管`
                                        : '点击下方任意客户端一键配置并设为当前接管端'}
                                    </Text>
                                  </Space>
                                  <Space size={5} wrap>
                                    <Button
                                      size="small"
                                      type="primary"
                                      ghost
                                      icon={<Copy size={12.5} />}
                                      onClick={async () => {
                                        const promptTxt =
                                          agentStatus?.mcp_snippets?.play_prompt_zh ||
                                          '请通过 hearthpilot-client MCP 接管当前《炉石传说》对局：持续循环调用 hpc_live_wait_turn(timeout_sec=45) 获取盘面与合法动作菜单（遇 WAIT_TIMEOUT 继续等待），再用 hpc_live_submit_action 提交最优动作（reason 用简短中文），直到收到 MATCH_ENDED 或 match_ended 为 true。';
                                        try {
                                          await navigator.clipboard.writeText(promptTxt);
                                          message.success(
                                            activeMcpName
                                              ? `已复制开打口令，粘贴到「${activeMcpName}」即可开打`
                                              : '已复制开打口令，粘贴到已选定的 MCP 客户端即可开打'
                                          );
                                        } catch {
                                          message.error('复制失败，请检查剪贴板权限');
                                        }
                                      }}
                                    >
                                      {activeMcpName ? `复制 ${activeMcpName} 开打口令` : '复制开打口令'}
                                    </Button>
                                    {agentStatus?.mcp_snippets?.mcp_servers_json && (
                                      <Tooltip title="复制标准 mcpServers JSON，用于其他任意支持 MCP 的客户端">
                                        <Button
                                          size="small"
                                          icon={<Copy size={12} />}
                                          onClick={async () => {
                                            try {
                                              await navigator.clipboard.writeText(
                                                agentStatus.mcp_snippets.mcp_servers_json
                                              );
                                              message.success('已复制通用 mcpServers JSON 配置');
                                            } catch {
                                              message.error('复制失败');
                                            }
                                          }}
                                        >
                                          通用 JSON
                                        </Button>
                                      </Tooltip>
                                    )}
                                  </Space>
                                </div>

                                <div className="hs-mcp-client-grid" role="radiogroup" aria-label="选定当前接管 MCP 客户端">
                                  {mcpList.map((cl) => {
                                    const ready = cl.configured && !cl.needs_update;
                                    const isSelected = Boolean(
                                      ready && (selectedClient ? selectedClient.id === cl.id : cl.selected)
                                    );
                                    const isSelectingThis = mcpInstallBusyId === `${cl.id}:select`;
                                    const statusCls = isSelected
                                      ? ' is-selected'
                                      : cl.needs_update
                                        ? ' is-warn'
                                        : ready
                                          ? ' is-standby'
                                          : '';
                                    const statusLabel = isSelectingThis
                                      ? '正在切换...'
                                      : isSelected
                                        ? '当前接管客户端'
                                        : cl.needs_update
                                          ? '路径待更新'
                                          : ready
                                            ? '已配置 · 点击选用'
                                            : cl.detected
                                              ? '已检测 · 待配置'
                                              : '未检测到';
                                    const cardCls = [
                                      'hs-mcp-client-card',
                                      isSelected ? 'is-selected' : '',
                                      ready && !isSelected ? 'is-standby' : '',
                                    ]
                                      .filter(Boolean)
                                      .join(' ');

                                    return (
                                      <div
                                        key={cl.id}
                                        role="radio"
                                        tabIndex={ready ? 0 : -1}
                                        aria-checked={isSelected}
                                        className={cardCls}
                                        onClick={() => {
                                          if (mcpInstallBusyId) return;
                                          if (ready && !isSelected) {
                                            void handleInstallMcpClient(cl.id, 'select');
                                          }
                                        }}
                                        onKeyDown={(e) => {
                                          if ((e.key === 'Enter' || e.key === ' ') && ready && !isSelected && !mcpInstallBusyId) {
                                            e.preventDefault();
                                            void handleInstallMcpClient(cl.id, 'select');
                                          }
                                        }}
                                      >
                                        <div className="hs-mcp-client-meta">
                                          <div className="hs-mcp-client-title-row">
                                            <span
                                              className={`hs-mcp-radio-dot${isSelected ? ' is-checked' : ''}`}
                                              aria-hidden="true"
                                            >
                                              {isSelected ? '✓' : ''}
                                            </span>
                                            <span className="hs-mcp-client-name" title={cl.name}>
                                              {cl.name}
                                            </span>
                                          </div>
                                          <span className={`hs-mcp-client-status${statusCls}`}>
                                            {statusLabel}
                                          </span>
                                        </div>
                                        <div
                                          className="hs-mcp-client-action"
                                          onClick={(e) => e.stopPropagation()}
                                        >
                                          {ready ? (
                                            <Popconfirm
                                              title={`从 ${cl.name} 移除 MCP 配置？`}
                                              okText="移除"
                                              cancelText="取消"
                                              onConfirm={() => void handleInstallMcpClient(cl.id, 'remove')}
                                            >
                                              <Button
                                                size="small"
                                                type="text"
                                                loading={mcpInstallBusyId === `${cl.id}:remove`}
                                                style={{ fontSize: 11.5, paddingInline: 6 }}
                                              >
                                                移除
                                              </Button>
                                            </Popconfirm>
                                          ) : (
                                            <Button
                                              size="small"
                                              type={cl.needs_update || cl.detected ? 'primary' : 'default'}
                                              ghost={cl.detected && !cl.needs_update}
                                              loading={mcpInstallBusyId === `${cl.id}:install`}
                                              onClick={() => void handleInstallMcpClient(cl.id, 'install')}
                                              style={{ fontSize: 11.5, paddingInline: 8 }}
                                            >
                                              {cl.needs_update ? '一键更新' : '一键配置'}
                                            </Button>
                                          )}
                                        </div>
                                      </div>
                                    );
                                  })}
                                </div>
                              </>
                            );
                          })()}
                        </div>
                      ) : (
                        <div className="hs-llm-panel">
                          {(() => {
                            const otherExternalOptions = nonMcpSdkOptions.filter(
                              (o) => o.key !== CUSTOM_LLM_KEY
                            );
                            const customLlmConfigured = Boolean(agentStatus?.custom_llm?.configured);
                            const customLlmOptionLabel = customLlmConfigured
                              ? `大模型 API · ${
                                  agentStatus?.custom_llm?.name ||
                                  agentStatus?.custom_llm?.model ||
                                  '自定义 OpenAI 兼容接口'
                                }`
                              : '自定义 OpenAI 兼容大模型 API（表单配置）';
                            const combinedSdkSelectOptions = [
                              { value: CUSTOM_LLM_KEY, label: customLlmOptionLabel },
                              ...otherExternalOptions.map((o) => ({
                                value: o.key,
                                label: o.label,
                              })),
                            ];
                            const isCustomFormSelected =
                              selectedSdkKey === '' ||
                              selectedSdkKey === CUSTOM_LLM_KEY ||
                              !otherExternalOptions.some((o) => o.key === selectedSdkKey);
                            const activeExternalOpt = otherExternalOptions.find(
                              (o) => o.key === selectedSdkKey
                            );

                            return (
                              <>
                                {otherExternalOptions.length > 0 && (
                                  <div className="hs-llm-field">
                                    <div className="hs-llm-field-head">
                                      <label className="hs-llm-field-label" htmlFor="hs-llm-source">
                                        策略来源
                                      </label>
                                      <span className="hs-llm-field-hint">
                                        {isCustomFormSelected ? '在线接口表单' : '已挂载外部插件'}
                                      </span>
                                    </div>
                                    <Select
                                      id="hs-llm-source"
                                      size="middle"
                                      style={{ width: '100%' }}
                                      disabled={isRunning || advising}
                                      value={isCustomFormSelected ? CUSTOM_LLM_KEY : selectedSdkKey}
                                      options={combinedSdkSelectOptions}
                                      onChange={(k) => {
                                        if (k === CUSTOM_LLM_KEY) {
                                          setSelectedSdkKey(CUSTOM_LLM_KEY);
                                          if (customLlmConfigured) {
                                            void handleSelectDeck(CUSTOM_LLM_KEY);
                                          }
                                        } else {
                                          void handleSelectDeck(k);
                                        }
                                      }}
                                    />
                                  </div>
                                )}

                                {!isCustomFormSelected && activeExternalOpt && (
                                  <div
                                    style={{
                                      display: 'flex',
                                      alignItems: 'center',
                                      justifyContent: 'space-between',
                                      gap: 10,
                                      padding: '8px 10px',
                                      borderRadius: 8,
                                      background: 'var(--hs-card-bg)',
                                      border: '1px solid var(--hs-shell-ring)',
                                    }}
                                  >
                                    <div style={{ minWidth: 0 }}>
                                      <div
                                        style={{
                                          fontSize: 12.5,
                                          fontWeight: 600,
                                          color: 'var(--hs-text-primary)',
                                          overflow: 'hidden',
                                          textOverflow: 'ellipsis',
                                          whiteSpace: 'nowrap',
                                        }}
                                        title={activeExternalOpt.label}
                                      >
                                        {activeExternalOpt.label}
                                      </div>
                                      <div style={{ fontSize: 11.5, color: 'var(--hs-text-muted)', marginTop: 2 }}>
                                        当前生效插件：{activeExternalOpt.key}
                                      </div>
                                    </div>
                                    <Button
                                      size="small"
                                      disabled={isRunning || advising}
                                      onClick={() => setSelectedSdkKey(CUSTOM_LLM_KEY)}
                                    >
                                      配置自定义 API
                                    </Button>
                                  </div>
                                )}

                                {isCustomFormSelected && (
                            <form
                              className="hs-llm-form"
                              onSubmit={(e) => {
                                e.preventDefault();
                                void handleSaveCustomLlm();
                              }}
                            >
                              {/* Row 1: Configuration Display Name */}
                              <div className="hs-llm-field">
                                <div className="hs-llm-field-head">
                                  <label className="hs-llm-field-label" htmlFor="hs-llm-name">
                                    配置名称
                                  </label>
                                  <span className="hs-llm-field-hint">
                                    用于策略列表与复盘标识
                                  </span>
                                </div>
                                <Input
                                  id="hs-llm-name"
                                  name="llm_name"
                                  className="hs-llm-input"
                                  disabled={isRunning || advising}
                                  placeholder="例如：腾讯 TokenHub / DeepSeek 极速"
                                  value={llmName}
                                  onChange={(e) => setLlmName(e.target.value)}
                                />
                              </div>

                              {/* Row 2: API Key */}
                              <div className="hs-llm-field">
                                <div className="hs-llm-field-head">
                                  <label className="hs-llm-field-label" htmlFor="hs-llm-apikey">
                                    API Key
                                    {!/^https?:\/\/(127\.0\.0\.1|localhost|\[::1\])(?::\d+)?(?:\/|$)/i.test(
                                      llmApiBase.trim()
                                    ) && <span className="hs-llm-req" aria-hidden="true">*</span>}
                                  </label>
                                  <div className="hs-llm-field-actions">
                                    {agentStatus?.custom_llm?.has_api_key && !llmApiKey && (
                                      <span className="hs-llm-saved-badge">
                                        已保存 ({agentStatus.custom_llm.api_key_masked})
                                      </span>
                                    )}
                                    {llmApiKey && (
                                      <button
                                        type="button"
                                        className="hs-llm-inline-action"
                                        onClick={async () => {
                                          try {
                                            await navigator.clipboard.writeText(llmApiKey);
                                            message.success('已复制当前输入的 API Key');
                                          } catch {
                                            message.error('复制失败，请检查剪贴板权限');
                                          }
                                        }}
                                      >
                                        <Copy size={13} />
                                        <span>复制</span>
                                      </button>
                                    )}
                                  </div>
                                </div>
                                <Input.Password
                                  id="hs-llm-apikey"
                                  name="llm_api_key"
                                  className="hs-llm-input"
                                  disabled={isRunning || advising}
                                  autoComplete="off"
                                  spellCheck={false}
                                  placeholder={
                                    agentStatus?.custom_llm?.has_api_key
                                      ? '已保存密钥，留空沿用原密钥，或粘贴新密钥替换'
                                      : '请输入 sk-...（本地 Ollama / vLLM 可留空）'
                                  }
                                  value={llmApiKey}
                                  onChange={(e) => {
                                    setLlmApiKey(e.target.value);
                                    if (llmProbeNotice) setLlmProbeNotice(null);
                                  }}
                                />
                              </div>

                              {/* Row 3: Base URL + Live Connectivity & Speed Probe */}
                              <div className="hs-llm-field">
                                <div className="hs-llm-field-head">
                                  <label className="hs-llm-field-label" htmlFor="hs-llm-base">
                                    请求地址
                                    <span className="hs-llm-req" aria-hidden="true">*</span>
                                    <Tooltip title="OpenAI 兼容接口根地址（通常以 /v1 结尾），将按标准路径拼接 /models 与 /chat/completions">
                                      <span className="hs-llm-help-icon" tabIndex={0}>
                                        <Question size={13} />
                                      </span>
                                    </Tooltip>
                                  </label>
                                  <button
                                    type="button"
                                    className="hs-llm-inline-action"
                                    disabled={isRunning || advising || llmTesting}
                                    onClick={() => void handleTestCustomLlm()}
                                  >
                                    <Lightning size={13} weight="bold" />
                                    <span>{llmTesting ? '测速中…' : '连通与测速'}</span>
                                  </button>
                                </div>
                                <Input
                                  id="hs-llm-base"
                                  name="llm_api_base"
                                  type="url"
                                  className="hs-llm-input"
                                  disabled={isRunning || advising}
                                  autoCorrect="off"
                                  autoCapitalize="none"
                                  spellCheck={false}
                                  placeholder="https://api.openai.com/v1"
                                  value={llmApiBase}
                                  onChange={(e) => {
                                    setLlmApiBase(e.target.value);
                                    if (llmProbeNotice) setLlmProbeNotice(null);
                                  }}
                                />
                              </div>

                              {/* Row 4: Model Combobox with Auto-Fetched Dropdown */}
                              <div className="hs-llm-field">
                                <div className="hs-llm-field-head">
                                  <label className="hs-llm-field-label" htmlFor="hs-llm-model">
                                    模型选择
                                    <span className="hs-llm-req" aria-hidden="true">*</span>
                                    {llmModels.length > 0 && (
                                      <span className="hs-llm-count-badge">
                                        {llmModels.length} 个可用
                                      </span>
                                    )}
                                  </label>
                                  <button
                                    type="button"
                                    className="hs-llm-inline-action"
                                    disabled={isRunning || advising || llmModelsLoading}
                                    onClick={() => void handleFetchCustomLlmModels({ silent: false })}
                                  >
                                    <ArrowsClockwise
                                      size={13}
                                      className={llmModelsLoading ? 'hs-spin-icon' : ''}
                                    />
                                    <span>{llmModelsLoading ? '拉取中…' : '获取模型列表'}</span>
                                  </button>
                                </div>
                                <AutoComplete
                                  id="hs-llm-model"
                                  className="hs-llm-model-select"
                                  style={{ width: '100%' }}
                                  disabled={isRunning || advising}
                                  value={llmModel}
                                  options={llmModelSelectOptions}
                                  onChange={(val) => {
                                    setLlmModel(val);
                                    if (llmProbeNotice) setLlmProbeNotice(null);
                                  }}
                                  onFocus={() => {
                                    if (
                                      llmModels.length === 0 &&
                                      !llmModelsLoading &&
                                      /^https?:\/\/[^/\s]+/i.test(llmApiBase.trim())
                                    ) {
                                      void handleFetchCustomLlmModels({ silent: true });
                                    }
                                  }}
                                  popupMatchSelectWidth
                                  listHeight={240}
                                  notFoundContent={
                                    llmModelsLoading
                                      ? '正在拉取模型列表…'
                                      : llmModels.length > 0
                                        ? '无匹配项，可直接按回车使用自定义模型 ID'
                                        : '填写请求地址与密钥后将即时拉取，也可直接输入模型 ID'
                                  }
                                >
                                  <Input
                                    className="hs-llm-input"
                                    autoCorrect="off"
                                    autoCapitalize="none"
                                    spellCheck={false}
                                    allowClear
                                    suffix={
                                      <CaretDown
                                        size={13}
                                        style={{ color: 'var(--hs-text-muted)', pointerEvents: 'none' }}
                                      />
                                    }
                                    placeholder={
                                      llmModels.length > 0
                                        ? '下拉选择或输入关键字搜索模型（支持自定义 ID）'
                                        : '下拉选择模型或直接输入模型 / 服务 ID'
                                    }
                                  />
                                </AutoComplete>
                              </div>

                              {/* Inline Live Connectivity / Fetch Feedback */}
                              {llmProbeNotice && (
                                <div
                                  role="status"
                                  aria-live="polite"
                                  className={`hs-llm-probe-banner ${
                                    llmProbeNotice.kind === 'ok' ? 'is-ok' : 'is-err'
                                  }`}
                                >
                                  {llmProbeNotice.kind === 'ok' ? (
                                    <CheckCircle size={14} weight="fill" style={{ flexShrink: 0 }} />
                                  ) : (
                                    <Warning size={14} weight="fill" style={{ flexShrink: 0 }} />
                                  )}
                                  <span>{llmProbeNotice.text}</span>
                                </div>
                              )}

                              {/* Footer: Low-Latency Toggle & Submit */}
                              <div className="hs-llm-footer">
                                <Checkbox
                                  disabled={isRunning || advising}
                                  checked={llmDisableThinking}
                                  onChange={(e) => setLlmDisableThinking(e.target.checked)}
                                  style={{ fontSize: 12 }}
                                >
                                  <span style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}>
                                    <span>关闭思考链（极速直出）</span>
                                    <Tooltip title="请求时附带 thinking: disabled 以压低单步思考耗时；若模型不支持将兼容重发">
                                      <Question size={13} style={{ color: 'var(--hs-text-muted)' }} />
                                    </Tooltip>
                                  </span>
                                </Checkbox>
                                <Button
                                  htmlType="submit"
                                  type="primary"
                                  disabled={isRunning || advising}
                                  loading={llmSaving}
                                  style={{ borderRadius: 7, fontWeight: 600 }}
                                >
                                  {agentStatus?.custom_llm?.configured && selectedSdkKey === CUSTOM_LLM_KEY
                                    ? '更新配置'
                                    : '保存并启用'}
                                </Button>
                              </div>
                            </form>
                                )}
                              </>
                            );
                          })()}
                        </div>
                      )}
                    </div>
                  ) : boxSelected ? (
                    <div className="hs-radio-subpanel">
                      <div
                        style={{
                          display: 'flex',
                          alignItems: 'center',
                          justifyContent: 'space-between',
                          flexWrap: 'wrap',
                          gap: 6,
                        }}
                        role="radiogroup"
                        aria-label="盒子读取方式"
                      >
                        <span style={{ fontSize: 11.5, fontWeight: 600, color: 'var(--hs-text-secondary)' }}>
                          读取方式
                        </span>
                        <Space size={6} wrap>
                          <button
                            type="button"
                            role="radio"
                            aria-checked={decisionMode === 'box_dom'}
                            disabled={isMac || isRunning || advising || Boolean(busyAction)}
                            className={`hs-mode-chip${decisionMode === 'box_dom' ? ' is-selected' : ''}`}
                            onClick={() => {
                              if (decisionMode !== 'box_dom') {
                                void handleSelectDecisionMode('box_dom');
                              }
                            }}
                          >
                            {decisionMode === 'box_dom' && <Check size={12} weight="bold" />}
                            <span>DOM 直读（推荐）</span>
                          </button>
                          <button
                            type="button"
                            role="radio"
                            aria-checked={decisionMode === 'box_ocr'}
                            disabled={isMac || isRunning || advising || Boolean(busyAction)}
                            className={`hs-mode-chip${decisionMode === 'box_ocr' ? ' is-selected' : ''}`}
                            onClick={() => {
                              if (decisionMode !== 'box_ocr') {
                                void handleSelectDecisionMode('box_ocr');
                              }
                            }}
                          >
                            {decisionMode === 'box_ocr' && <Check size={12} weight="bold" />}
                            <span>OCR 面板识别</span>
                          </button>
                        </Space>
                      </div>

                      <Space wrap size={6}>
                        {boxOcrSelected && (
                          <>
                            <Button
                              size="small"
                              disabled={isRunning || advising || Boolean(busyAction)}
                              onClick={() => void handleCalibrateBox()}
                            >
                              校准区域
                            </Button>
                            <Button
                              size="small"
                              icon={<Crosshair size={12.5} />}
                              loading={regionLoading}
                              disabled={Boolean(busyAction)}
                              onClick={() => void handleCheckRegions()}
                            >
                              校验区域
                            </Button>
                          </>
                        )}
                        <Popconfirm
                          title="强制重启网易炉石盒子？"
                          description={`将强杀盒子全部残留进程，并按「${boxOcrSelected ? 'OCR 面板识别' : 'DOM 直读'}」模式重新拉起。`}
                          okText="强制重启"
                          cancelText="取消"
                          onConfirm={() => void handleForceRestartBox(boxOcrSelected ? 'ocr' : 'dom')}
                        >
                          <Tooltip title="盒子卡死、断连或无法读取推荐时，可一键强杀残留并重新拉起">
                            <Button
                              size="small"
                              icon={<ArrowsClockwise size={12.5} />}
                              loading={busyAction === 'force_restart_box'}
                              disabled={!connected || isRunning || arenaRunning || advising || Boolean(busyAction)}
                            >
                              强制重启盒子
                            </Button>
                          </Tooltip>
                        </Popconfirm>
                      </Space>

                      {boxWindowMismatch && (
                        <Alert
                          className="hs-box-window-warning"
                          showIcon
                          type="warning"
                          style={{ borderRadius: 8, padding: '5px 9px' }}
                          message={`炉石窗口 ${boxWindowSize.width}×${boxWindowSize.height}，建议 1920×1080`}
                          action={
                            <Button
                              size="small"
                              loading={busyAction === 'align_window'}
                              disabled={isRunning || advising || Boolean(busyAction)}
                              onClick={() => void handleAlignWindow()}
                            >
                              调整
                            </Button>
                          }
                        />
                      )}
                    </div>
                  ) : (
                    <fieldset
                      disabled={advising}
                      className="hs-radio-subpanel"
                      style={{ margin: '7px 0 0', minWidth: 0, gap: 8 }}
                    >
                      <div>
                        <div className="hs-config-step-label">
                          <span>2. 推理引擎与模型权重</span>
                        </div>
                        <div className="hs-inference-bar">
                          <Space size={6} wrap style={{ minWidth: 0 }}>
                            <GitBranch size={14} weight="duotone" style={{ color: 'var(--hs-accent)' }} />
                            <Text strong style={{ fontSize: 12.5 }}>
                              {activeEngineDisplayName}
                            </Text>
                            <Tag
                              bordered={false}
                              color={isCustomEngineActive ? 'purple' : 'blue'}
                              style={{ margin: 0, fontSize: 10.5 }}
                            >
                              {isCustomEngineActive ? '自定义引擎' : '内置引擎'}
                            </Tag>
                          </Space>
                          <Space size={5}>
                            {window.hsDesktop?.openPath && activeEnginePath && (
                              <Tooltip title={`打开目录：${activeEnginePath}`}>
                                <Button
                                  size="small"
                                  icon={<FolderOpen size={12.5} />}
                                  onClick={() => void handleOpenPath(activeEnginePath)}
                                  style={{ borderRadius: 7 }}
                                />
                              </Tooltip>
                            )}
                            <Button
                              size="small"
                              disabled={isRunning || Boolean(busyAction)}
                              onClick={openSwitchEngineModal}
                              style={{ borderRadius: 7, fontWeight: 600, fontSize: 11.5 }}
                            >
                              切换引擎
                            </Button>
                          </Space>
                        </div>

                        <div className="hs-inference-bar" style={{ marginBottom: 0 }}>
                          <Space size={6} wrap style={{ minWidth: 0 }}>
                            <Cube size={14} weight="duotone" style={{ color: 'var(--hs-accent)' }} />
                            <Text strong style={{ fontSize: 12.5 }}>
                              {livePreflight?.status === 'bound_custom' && livePreflight.bound_model
                                ? livePreflight.bound_model.display_name
                                : status?.active_inference_model?.display_name ||
                                  pilotInfo?.config?.checkpoint ||
                                  '官方 HearthPilot 集成'}
                            </Text>
                            {livePreflight?.status === 'bound_custom' && livePreflight.bound_model ? (
                              <Tag bordered={false} color="success" style={{ margin: 0, fontSize: 10.5 }}>
                                套牌专属
                              </Tag>
                            ) : (
                              <Tag
                                bordered={false}
                                color={
                                  status?.active_inference_model?.source === 'official' ||
                                  !status?.active_inference_model
                                    ? 'processing'
                                    : 'success'
                                }
                                style={{ margin: 0, fontSize: 10.5 }}
                              >
                                {status?.active_inference_model?.source_label || '官方模型'}
                              </Tag>
                            )}
                          </Space>
                          <Button
                            size="small"
                            disabled={Boolean(busyAction)}
                            onClick={() => void openSwitchModelModal()}
                            style={{ borderRadius: 7, fontWeight: 600, fontSize: 11.5 }}
                          >
                            切换模型
                          </Button>
                        </div>
                      </div>

                      <div>
                        <div className="hs-config-step-label">
                          <span>3. 训练套牌与开局同步</span>
                          <Segmented
                            size="small"
                            disabled={advising || isRunning || savingDeckMode}
                            value={deckMatchMode}
                            onChange={(v) => void handleChangeDeckMatchMode(v as 'auto' | 'builtin' | 'custom')}
                            options={[
                              { label: '实时识别', value: 'auto' },
                              { label: '内置 52 套', value: 'builtin' },
                              { label: '自定义', value: 'custom' },
                            ]}
                          />
                        </div>

                        {deckMatchMode !== 'builtin' ? (
                          <div
                            style={{
                              padding: '10px 12px',
                              borderRadius: 10,
                              background:
                                livePreflight?.status === 'missing_cards'
                                  ? 'rgba(220, 38, 38, 0.06)'
                                  : livePreflight?.status === 'ood_standard'
                                    ? 'rgba(217, 119, 6, 0.06)'
                                    : livePreflight?.status === 'bound_custom' || livePreflight?.status === 'builtin_matched'
                                      ? 'var(--hs-emerald-soft)'
                                      : 'var(--hs-card-elevated)',
                              border: `1px solid ${
                                livePreflight?.status === 'missing_cards'
                                  ? 'rgba(220, 38, 38, 0.28)'
                                  : livePreflight?.status === 'ood_standard'
                                    ? 'rgba(217, 119, 6, 0.28)'
                                    : livePreflight?.status === 'bound_custom' || livePreflight?.status === 'builtin_matched'
                                      ? 'var(--hs-emerald-border)'
                                      : 'var(--hs-shell-ring)'
                              }`,
                              display: 'flex',
                              flexDirection: 'column',
                              gap: 6,
                            }}
                          >
                            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 6, flexWrap: 'wrap' }}>
                              <Text
                                strong
                                style={{
                                  fontSize: 12.5,
                                  cursor: livePreflight?.deck_code ? 'pointer' : 'default',
                                }}
                                onClick={() => {
                                  if (livePreflight?.deck_code) {
                                    void openLiveDeckPreview({
                                      name: livePreflight.deck_name,
                                      code: livePreflight.deck_code,
                                    });
                                  }
                                }}
                              >
                                {livePreflight?.deck_name
                                  ? `${livePreflight.source === 'decks_log' ? 'Decks.log 实时识别' : '自定义套牌'} · ${
                                      livePreflight.format_zh ? livePreflight.format_zh.replace('模式', '') + ' · ' : ''
                                    }${livePreflight.deck_name}`
                                  : deckMatchMode === 'auto'
                                    ? 'Decks.log 实时识别就绪'
                                    : '未粘贴自定义套牌码'}
                              </Text>
                              {livePreflight?.deck_code ? (
                                livePreflight.pool_ok ? (
                                  <Tag bordered={false} color="success" style={{ margin: 0, fontSize: 10.5 }}>
                                    {livePreflight.supported_cards}/{livePreflight.total_cards} 卡池通过 ✓
                                  </Tag>
                                ) : (
                                  <Tag bordered={false} color="error" style={{ margin: 0, fontSize: 10.5 }}>
                                    缺 {livePreflight.missing_unique_count} 种（{livePreflight.missing_total_count} 张）卡
                                  </Tag>
                                )
                              ) : deckMatchMode === 'auto' && livePreflight?.decks_log_available ? (
                                <Tag bordered={false} color="processing" style={{ margin: 0, fontSize: 10.5 }}>
                                  开局同步 · {livePreflight.decks_log_count} 套收藏
                                </Tag>
                              ) : null}
                            </div>

                            {livePreflight?.deck_code ? (
                              <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8 }}>
                                <Text
                                  code
                                  style={{
                                    fontSize: 11,
                                    maxWidth: 155,
                                    overflow: 'hidden',
                                    textOverflow: 'ellipsis',
                                    whiteSpace: 'nowrap',
                                    margin: 0,
                                  }}
                                >
                                  {livePreflight.deck_code}
                                </Text>
                                <Space size={6}>
                                  <Button
                                    size="small"
                                    type="link"
                                    icon={<Eye size={12.5} />}
                                    style={{ padding: 0, height: 'auto', fontSize: 11.5 }}
                                    onClick={() =>
                                      void openLiveDeckPreview({
                                        name: livePreflight.deck_name,
                                        code: livePreflight.deck_code,
                                      })
                                    }
                                  >
                                    看卡表
                                  </Button>
                                  <Button
                                    size="small"
                                    type="link"
                                    loading={loadingPreflight}
                                    style={{ padding: 0, height: 'auto', fontSize: 11.5 }}
                                    onClick={() => void refreshLivePreflight()}
                                  >
                                    刷新
                                  </Button>
                                  <Button
                                    size="small"
                                    type="link"
                                    style={{ padding: 0, height: 'auto', fontSize: 11.5 }}
                                    onClick={() => {
                                      setPasteDeckInput(
                                        livePreflight.deck_code
                                          ? `### ${livePreflight.deck_name}\n${livePreflight.deck_code}`
                                          : ''
                                      );
                                      setPasteDeckNameInput(livePreflight.deck_name || '');
                                      setPasteDeckModalOpen(true);
                                    }}
                                  >
                                    粘贴套牌码
                                  </Button>
                                </Space>
                              </div>
                            ) : (
                              <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8 }}>
                                <Text type="secondary" style={{ fontSize: 11.5 }}>
                                  {livePreflight?.message || '进入对局从 Decks.log 同步读取，也可直接粘贴套牌码'}
                                </Text>
                                <Space size={6} style={{ flexShrink: 0 }}>
                                  {deckMatchMode === 'auto' && (
                                    <Button
                                      size="small"
                                      type="link"
                                      loading={loadingPreflight}
                                      style={{ padding: 0, height: 'auto', fontSize: 11.5 }}
                                      onClick={() => void refreshLivePreflight()}
                                    >
                                      刷新
                                    </Button>
                                  )}
                                  <Button
                                    size="small"
                                    type="link"
                                    style={{ padding: 0, height: 'auto', fontSize: 11.5 }}
                                    onClick={() => {
                                      setPasteDeckInput('');
                                      setPasteDeckNameInput('');
                                      setPasteDeckModalOpen(true);
                                    }}
                                  >
                                    粘贴套牌码
                                  </Button>
                                </Space>
                              </div>
                            )}

                            {livePreflight?.status === 'bound_custom' && livePreflight.bound_model && (
                              <Text style={{ fontSize: 11.5, color: 'var(--hs-emerald)' }}>
                                已绑定专属模型「{livePreflight.bound_model.display_name}」（开局同步切换）
                              </Text>
                            )}
                            {livePreflight?.status === 'builtin_matched' && (
                              <Text type="secondary" style={{ fontSize: 11.5 }}>
                                精确匹配内置套牌「{livePreflight.builtin_deck_name}」（开局同步生效）
                              </Text>
                            )}
                            {livePreflight?.status === 'ood_standard' && (
                              <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8 }}>
                                <Text style={{ fontSize: 11.5, color: 'var(--hs-warning)' }}>
                                  标准新套牌（不在 52 套内），可先微调专属模型
                                </Text>
                                {onTrainWithHandoff && (
                                  <Button
                                    size="small"
                                    type="primary"
                                    style={{ height: 22, fontSize: 11, paddingInline: 8, borderRadius: 6 }}
                                    onClick={handleQuickFinetuneCurrentDeck}
                                  >
                                    一键去微调 →
                                  </Button>
                                )}
                              </div>
                            )}
                          </div>
                        ) : (
                          <>
                        <div className="hs-class-chips">
                          <button
                            type="button"
                            disabled={advising}
                            className={`hs-class-chip ${classFilter === 'ALL' ? 'active' : ''}`}
                            onClick={() => handleSelectClassFilter('ALL')}
                          >
                            全部 ({strategyOptions.length})
                          </button>
                          {HS_CLASSES.map((cls) => {
                            const count = strategyOptions.filter(
                              (o) => inferDeckClass(o.key).code === cls.code
                            ).length;
                            if (count === 0) return null;
                            return (
                              <button
                                key={cls.code}
                                type="button"
                                disabled={advising}
                                className={`hs-class-chip ${classFilter === cls.code ? 'active' : ''}`}
                                onClick={() => handleSelectClassFilter(cls.code)}
                              >
                                <span className="hs-class-dot" style={{ backgroundColor: cls.color }} />
                                <span>{cls.name}</span>
                                <span style={{ opacity: 0.65, fontSize: 10.5 }}>{count}</span>
                              </button>
                            );
                          })}
                        </div>

                        {classFilter !== 'ALL' && filteredDecks.length > 0 && (
                          <div className="hs-class-chips">
                            {filteredDecks.map((opt) => {
                              const clean = opt.label.replace(/^HearthPilot\s*·\s*/, '').trim();
                              const isSel = selectedDeck === opt.key;
                              return (
                                <button
                                  key={opt.key}
                                  type="button"
                                  disabled={advising}
                                  className={`hs-class-chip ${isSel ? 'active' : ''}`}
                                  onClick={() => handleSelectDeck(opt.key)}
                                >
                                  {clean}
                                </button>
                              );
                            })}
                          </div>
                        )}

                        <Select
                          disabled={advising}
                          showSearch
                          size="middle"
                          style={{ width: '100%' }}
                          placeholder="搜索或选择游戏内正在使用的训练卡组"
                          value={currentDeckOption ? selectedDeck : undefined}
                          onChange={handleSelectDeck}
                          optionFilterProp="label"
                          filterOption={(input, option) =>
                            String(option?.searchText || '')
                              .toLowerCase()
                              .includes(input.toLowerCase())
                          }
                          options={filteredDecks.map((opt) => {
                            const cls = inferDeckClass(opt.key);
                            const clean = opt.label.replace(/^HearthPilot\s*·\s*/, '').trim();
                            return {
                              value: opt.key,
                              searchText: `${clean} ${cls.name} ${opt.key}`,
                              label: (
                                <Space size={7}>
                                  <Tag
                                    bordered={false}
                                    style={{
                                      margin: 0,
                                      backgroundColor: `${cls.color}1c`,
                                      color: cls.color,
                                      fontWeight: 600,
                                      fontSize: 11.5,
                                    }}
                                  >
                                    {cls.name}
                                  </Tag>
                                  <span style={{ fontWeight: 600 }}>{clean}</span>
                                </Space>
                              ),
                            };
                          })}
                        />

                        {currentDeckOption?.deck_code && (
                          <div className="hs-deck-code-bar">
                            <Tag
                              bordered={false}
                              color="processing"
                              style={{ margin: 0, fontWeight: 600, fontSize: 11, borderRadius: 6, flexShrink: 0 }}
                            >
                              卡组代码
                            </Tag>
                            <Text
                              style={{
                                flex: 1,
                                minWidth: 0,
                                fontFamily: 'var(--hs-font-mono)',
                                fontSize: 11.5,
                                color: 'var(--hs-text-secondary)',
                                userSelect: 'all',
                              }}
                              ellipsis={{ tooltip: currentDeckOption.deck_code }}
                            >
                              {currentDeckOption.deck_code}
                            </Text>
                            <Button
                              size="small"
                              icon={<Eye size={13} />}
                              onClick={() =>
                                void openLiveDeckPreview({
                                  name: currentDeckCleanName,
                                  code: currentDeckOption.deck_code,
                                })
                              }
                              style={{ flexShrink: 0, borderRadius: 7, fontWeight: 600, fontSize: 11.5 }}
                            >
                              看卡表
                            </Button>
                            <Button
                              size="small"
                              type={copiedDeckCode ? 'primary' : 'default'}
                              ghost={copiedDeckCode}
                              icon={
                                copiedDeckCode ? (
                                  <CheckCircle size={13} weight="fill" />
                                ) : (
                                  <Copy size={13} />
                                )
                              }
                              onClick={() => void handleCopyDeckCode()}
                              style={{ flexShrink: 0, borderRadius: 7, fontWeight: 600, fontSize: 11.5 }}
                            >
                              {copiedDeckCode ? '已复制' : '复制'}
                            </Button>
                          </div>
                        )}
                          </>
                        )}
                      </div>
                    </fieldset>
                  )}
                </div>
              </div>
            </div>
          </div>

          {/* Right Column: Compact KPIs + Live Strategy + Permanently Visible Live Log Terminal */}
          <div className="hs-deck-right">
            {status?.last_error && (
              <Alert
                type="error"
                showIcon
                closable
                style={{ padding: '7px 12px', borderRadius: 10, flexShrink: 0 }}
                message="最近一次运行提示"
                description={status.last_error}
              />
            )}

            <div className="hs-telemetry-strip is-compact">
              <div className="hs-telemetry-grid">
                <div className="hs-telemetry-cell">
                  <div
                    className="hs-telemetry-badge"
                    style={{
                      background: advising
                        ? 'var(--hs-emerald-soft)'
                        : isRunning
                          ? 'var(--hs-accent-soft)'
                          : 'var(--hs-card-elevated)',
                      color: advising
                        ? 'var(--hs-emerald)'
                        : isRunning
                          ? 'var(--hs-accent)'
                          : 'var(--hs-text-muted)',
                      border: '1px solid var(--hs-shell-ring)',
                    }}
                  >
                    {advising ? <Eye size={17} weight="duotone" /> : <Crosshair size={17} weight="duotone" />}
                  </div>
                  <div style={{ minWidth: 0, flex: 1 }}>
                    <div className="hs-eyebrow">当前阶段与用时</div>
                    <div className="hs-metric-value" style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
                      <span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                        {stageDisplayLabel}
                      </span>
                      {isActiveMatch && (
                        <Tag color={advising ? 'success' : 'processing'} bordered={false} style={{ margin: 0, fontSize: 11 }}>
                          T{view?.turn ?? '-'}
                        </Tag>
                      )}
                    </div>
                    <div className="hs-telemetry-sub">
                      用时 <Text code style={{ fontSize: 11 }}>{formatDuration(isActiveMatch ? (status?.game_elapsed_sec || 0) : 0)}</Text>
                      {advising ? ' · 只读参考' : status?.human_like?.enabled ? ' · 平滑节拍' : ' · 标准直驱'}
                    </div>
                  </div>
                </div>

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
                    <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 4 }}>
                      <div className="hs-eyebrow">评测采样与胜率</div>
                      {(status?.total_games ?? 0) > 0 && (
                        <Popconfirm
                          title="清零实测统计？"
                          description="将重置跨停机累计的胜场、总场数与胜率，不影响历史日志。"
                          okText="清零"
                          cancelText="取消"
                          onConfirm={async () => {
                            try {
                              const res = await api.resetCumulativeStats();
                              if (res.ok) {
                                message.success('实测统计已清零');
                                await onRefreshStatus();
                              } else {
                                message.error(res.error || '清零失败');
                              }
                            } catch (err) {
                              message.error(err instanceof Error ? err.message : '清零请求失败');
                            }
                          }}
                        >
                          <Button
                            type="text"
                            size="small"
                            style={{
                              padding: '0 4px',
                              height: 18,
                              fontSize: 11,
                              color: 'var(--hs-text-muted)',
                            }}
                          >
                            清零
                          </Button>
                        </Popconfirm>
                      )}
                    </div>
                    <div className="hs-metric-value">
                      {status?.total_wins ?? status?.wins ?? 0} 胜 / {status?.total_games ?? status?.games ?? 0} 场
                      <span
                        style={{
                          fontSize: 13,
                          fontWeight: 600,
                          marginLeft: 6,
                          color:
                            (status?.total_win_rate ?? status?.win_rate ?? 0) >= 50
                              ? 'var(--hs-emerald)'
                              : 'var(--hs-text-muted)',
                        }}
                      >
                        {(status?.total_games ?? status?.games ?? 0)
                          ? `${status?.total_games != null ? status.total_win_rate : status?.win_rate}%`
                          : '--'}
                      </span>
                    </div>
                    <div className="hs-telemetry-sub">
                      本次 {status?.wins ?? 0}/{status?.games ?? 0}
                      {status?.games ? ` (${status.win_rate}%)` : ''} · 归档 {sampleStats?.total_matches ?? 0} 局 · 早停 {status?.total_concede_count ?? status?.concede_count ?? 0} 场
                    </div>
                  </div>
                </div>

                <div className="hs-telemetry-cell">
                  <div
                    className="hs-telemetry-badge"
                    style={{
                      background: 'var(--hs-accent-soft)',
                      color: 'var(--hs-accent)',
                      border: '1px solid var(--hs-shell-ring)',
                    }}
                  >
                    <Brain size={17} weight="duotone" />
                  </div>
                  <div style={{ minWidth: 0, flex: 1 }}>
                    <div className="hs-eyebrow">AI 实时局面胜率</div>
                    <div className="hs-metric-value" style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
                      <span>{liveWinProb != null ? `${liveWinProb.toFixed(1)}%` : '--'}</span>
                      {isActiveMatch && plan.lethal && (
                        <Tag color="error" bordered={false} style={{ margin: 0, fontWeight: 700, fontSize: 11 }}>
                          <Flame size={11} weight="fill" style={{ marginRight: 2 }} />
                          斩杀线
                        </Tag>
                      )}
                    </div>
                    <div className="hs-telemetry-sub">
                      {status?.concede?.enabled
                        ? `低胜率早停 < ${status.concede.threshold}%（${status.concede_detect?.streak ?? 0}/${status.concede.rounds}）`
                        : 'AI 低胜率早停未开启'}
                    </div>
                  </div>
                </div>
              </div>
            </div>

            {/* Compact Live Strategy Route Panel */}
            <div className="hs-bezel hs-deck-monitor-card">
              <div className="hs-bezel-inner">
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8, flexShrink: 0 }}>
                  <div className="hs-eyebrow">
                    <Sparkle
                      size={14}
                      weight="fill"
                      style={{ color: advising ? 'var(--hs-emerald)' : 'var(--hs-accent)' }}
                    />
                    <span>
                      {boxSelected
                        ? '炉石盒子实时推荐'
                        : sdkSelected
                          ? agentSubMode === 'mcp'
                            ? 'MCP Agent 实时步进决策'
                            : '大模型 / 外部策略实时决策'
                          : 'HearthPilot 实时策略决策链'}
                    </span>
                  </div>
                  <Space size={8} align="center">
                    {isActiveMatch && liveWinProb != null && (
                      <div style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}>
                        <Text type="secondary" style={{ fontSize: 11.5 }}>
                          {plan.turn ? `T${plan.turn} 胜率` : '胜率'}
                        </Text>
                        <div style={{ width: 72 }}>
                          <Progress
                            percent={Number(liveWinProb.toFixed(1))}
                            showInfo={false}
                            strokeColor={
                              plan.lethal
                                ? '#ef4444'
                                : advising
                                  ? '#10b981'
                                  : liveWinProb >= 50
                                    ? '#2563eb'
                                    : '#f59e0b'
                            }
                            size="small"
                          />
                        </div>
                        <Text strong style={{ fontSize: 12, fontVariantNumeric: 'tabular-nums' }}>
                          {liveWinProb.toFixed(1)}%
                        </Text>
                      </div>
                    )}
                    {advising && (
                      <Tag bordered={false} color="success" style={{ margin: 0, fontSize: 11, borderRadius: 6 }}>
                        只读浮窗
                      </Tag>
                    )}
                    {isActiveMatch && plan.timestamp && (
                      <Text type="secondary" style={{ fontSize: 11, fontFamily: 'var(--hs-font-mono)' }}>
                        {plan.timestamp}
                      </Text>
                    )}
                  </Space>
                </div>

                <div className="hs-deck-monitor-scroll">
                  {isActiveMatch && plan.mulliganSummary && (
                    <div
                      style={{
                        marginTop: 8,
                        padding: '6px 10px',
                        borderRadius: 8,
                        background: 'var(--hs-card-elevated)',
                        border: '1px solid var(--hs-shell-ring)',
                        fontSize: 12,
                      }}
                    >
                      <Text type="secondary">起手换牌建议：</Text>
                      <Text strong>{plan.mulliganSummary}</Text>
                    </div>
                  )}

                  {!boxSelected && !sdkSelected && livePreflight?.status === 'ood_standard' && (
                    <div
                      style={{
                        display: 'flex',
                        alignItems: 'center',
                        justifyContent: 'space-between',
                        gap: 10,
                        padding: '9px 12px',
                        borderRadius: 10,
                        marginBottom: 8,
                        background: 'rgba(217, 119, 6, 0.08)',
                        border: '1px solid rgba(217, 119, 6, 0.28)',
                      }}
                    >
                      <Space size={8} style={{ minWidth: 0 }}>
                        <Warning size={16} weight="fill" style={{ color: 'var(--hs-warning)', flexShrink: 0 }} />
                        <Text style={{ fontSize: 12 }}>
                          <Text strong>分布外提示：</Text>
                          标准新套牌「{livePreflight.deck_name}」不在内置 52 套内（0 缺卡），通用模型决策可能下降
                        </Text>
                      </Space>
                      {onTrainWithHandoff && (
                        <Button
                          size="small"
                          type="primary"
                          style={{ borderRadius: 7, fontSize: 11.5, flexShrink: 0 }}
                          onClick={handleQuickFinetuneCurrentDeck}
                        >
                          一键去微调 →
                        </Button>
                      )}
                    </div>
                  )}
                  {!boxSelected && !sdkSelected && livePreflight?.status === 'missing_cards' && (
                    <div
                      style={{
                        display: 'flex',
                        flexDirection: 'column',
                        gap: 6,
                        padding: '9px 12px',
                        borderRadius: 10,
                        marginBottom: 8,
                        background: 'rgba(220, 38, 38, 0.07)',
                        border: '1px solid rgba(220, 38, 38, 0.28)',
                      }}
                    >
                      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8 }}>
                        <Space size={8}>
                          <ShieldWarning size={16} weight="fill" style={{ color: 'var(--hs-danger)', flexShrink: 0 }} />
                          <Text style={{ fontSize: 12, color: 'var(--hs-danger)' }} strong>
                            缺卡拦截：检测到 {livePreflight.missing_unique_count} 种（{livePreflight.missing_total_count} 张）卡不在模拟卡池，已阻止空转
                          </Text>
                        </Space>
                        <Text type="secondary" style={{ fontSize: 11, flexShrink: 0 }}>
                          请改用盒子源 / SDK
                        </Text>
                      </div>
                      <Space size={4} wrap>
                        {(livePreflight.missing_cards || []).slice(0, 5).map((mc) => (
                          <Tag key={`${mc.id}-${mc.dbf_id}`} bordered={false} color="error" style={{ margin: 0, fontSize: 11 }}>
                            {mc.name}{mc.count > 1 ? ` ×${mc.count}` : ''}
                          </Tag>
                        ))}
                        {(livePreflight.missing_cards || []).length > 5 && (
                          <Tag bordered={false} style={{ margin: 0, fontSize: 11 }}>
                            +{(livePreflight.missing_cards || []).length - 5} 种
                          </Tag>
                        )}
                      </Space>
                    </div>
                  )}

                  {isActiveMatch && plan.steps.length > 0 ? (
                    <div className="hs-route-chain is-compact">
                      {plan.steps.map((step, idx) => {
                        const isCurrent = idx === 0;
                        return (
                          <div
                            key={`${idx}-${step}`}
                            className={`hs-route-step ${isCurrent ? 'current' : ''} ${advising ? 'is-hint-mode' : ''}`}
                          >
                            <span className="hs-step-index">{idx + 1}</span>
                            <span style={{ flex: 1 }}>{step}</span>
                            {isCurrent && (
                              <Tag
                                color={advising ? 'success' : 'processing'}
                                bordered={false}
                                style={{ margin: 0, fontSize: 10.5, borderRadius: 6 }}
                              >
                                {advising ? '当前推荐' : '当前执行'}
                              </Tag>
                            )}
                          </div>
                        );
                      })}
                    </div>
                  ) : (
                    <div className="hs-strategy-idle-bar">
                      <div style={{ display: 'flex', alignItems: 'center', gap: 10, minWidth: 0, flex: 1 }}>
                        <div
                          className="hs-strategy-idle-icon"
                          style={
                            advising
                              ? { background: 'var(--hs-emerald-soft)', color: 'var(--hs-emerald)' }
                              : undefined
                          }
                        >
                          {advising ? <Eye size={17} weight="duotone" /> : <Sparkle size={17} weight="duotone" />}
                        </div>
                        <div style={{ minWidth: 0 }}>
                          <Text strong style={{ fontSize: 13, display: 'block', lineHeight: 1.3 }}>
                            {advising ? '已开启只读推理与轨迹录制，等待进入对局' : '等待进入我方出牌回合'}
                          </Text>
                          <Text type="secondary" style={{ fontSize: 11.5 }}>
                            {advising
                              ? '开局后将在左上角展示推理浮窗，并逐回合旁路归档盘面快照供赛后复盘。'
                              : boxSelected
                                ? '接入教师参考源后，此处将实时同步参考决策链路并录制对比轨迹。'
                                : '在左侧选好评测推理源与卡组后，点击「只读推理与录制」或「开始实景评测」即可观测。'}
                          </Text>
                        </div>
                      </div>
                      {!advising && (
                        <Space size={6} wrap>
                          <Tooltip title="实盘评测模型决策并旁路流式归档每步盘面至「样本与错题库」，供赛后复盘与定向加练。">
                            <Tag bordered={false} color="processing" style={{ margin: 0, fontSize: 11 }}>
                              AI 实测 · 旁路采样复盘
                            </Tag>
                          </Tooltip>
                          {!boxSelected && (
                            <Tooltip title="完全不触碰鼠标，仅在左上角浮窗展示推理建议，同时旁路保存整局轨迹用于复盘对比。">
                              <Tag bordered={false} color="success" style={{ margin: 0, fontSize: 11 }}>
                                只读旁路 · 零交互采样
                              </Tag>
                            </Tooltip>
                          )}
                        </Space>
                      )}
                    </div>
                  )}
                </div>
              </div>
            </div>

            {/* Live Execution Terminal + Recent Recorded Samples Quick Replay */}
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
                  <Segmented
                    size="small"
                    value={terminalView}
                    onChange={(v) => {
                      const next = v as 'logs' | 'recent';
                      setTerminalView(next);
                      if (next === 'recent') void fetchRecentSamples();
                    }}
                    options={[
                      {
                        value: 'logs',
                        label: (
                          <Space size={5}>
                            <TerminalWindow size={13} weight="bold" />
                            <span>实时推理日志 ({filteredLogs.length})</span>
                          </Space>
                        ),
                      },
                      {
                        value: 'recent',
                        label: (
                          <Space size={5}>
                            <FolderOpen size={13} weight="bold" />
                            <span>近期录制轨迹 ({sampleStats?.total_matches ?? recentSamples.length})</span>
                          </Space>
                        ),
                      },
                    ]}
                  />

                  <Space size={6} wrap>
                    {terminalView === 'logs' ? (
                      <>
                        <Segmented
                          size="small"
                          value={logCategory}
                          onChange={(v) => setLogCategory(v as typeof logCategory)}
                          options={[
                            { label: '全部', value: 'ALL' },
                            { label: '策略', value: 'STRATEGY' },
                            { label: '执行', value: 'EXEC' },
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
                          style={{ width: 110, borderRadius: 7 }}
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
                          <Button size="small" icon={<Copy size={13} />} onClick={handleCopyLogs} />
                        </Tooltip>
                        <Button size="small" type="text" onClick={onClearLocalLogs}>
                          清屏
                        </Button>
                      </>
                    ) : (
                      <>
                        <Button
                          size="small"
                          icon={<ArrowsClockwise size={13} />}
                          loading={loadingRecentSamples}
                          onClick={() => void fetchRecentSamples()}
                        >
                          刷新
                        </Button>
                        <Popconfirm
                          title={`确认清理全部 ${sampleStats?.total_matches ?? recentSamples.length} 局录制记录？`}
                          description="会同步删除本地已归档的对局轨迹文件，不可恢复。"
                          okText="确认清理"
                          cancelText="取消"
                          okButtonProps={{ danger: true }}
                          disabled={(sampleStats?.total_matches ?? recentSamples.length) === 0}
                          onConfirm={() => void handleClearAllRecentSamples()}
                        >
                          <Button
                            size="small"
                            danger
                            icon={<Trash size={13} />}
                            disabled={(sampleStats?.total_matches ?? recentSamples.length) === 0}
                            loading={clearingRecentSamples}
                          >
                            清理全部记录
                          </Button>
                        </Popconfirm>
                        {onOpenSampleLibrary && (
                          <Button
                            size="small"
                            type="primary"
                            ghost
                            onClick={() => onOpenSampleLibrary({ quickView: 'all' })}
                          >
                            打开完整样本与复盘库 →
                          </Button>
                        )}
                      </>
                    )}
                  </Space>
                </div>

                {terminalView === 'recent' ? (
                  <div className="hs-terminal hs-recent-samples-list">
                    {recentSamples.length === 0 ? (
                      <div className="hs-recent-samples-empty">
                        <FolderOpen size={22} weight="duotone" style={{ opacity: 0.6 }} />
                        <span>尚无已归档对局轨迹：开启「只读推理与录制」或「实景评测」后，每局结束同步落盘于此。</span>
                        {onOpenSampleLibrary && (
                          <Button
                            size="small"
                            type="primary"
                            ghost
                            onClick={() => onOpenSampleLibrary({ quickView: 'all' })}
                          >
                            前往样本库导入历史 Power.log
                          </Button>
                        )}
                      </div>
                    ) : (
                      recentSamples.map((item) => {
                        const resMeta =
                          item.result === 'WON'
                            ? { label: '胜局', color: 'success' as const }
                            : item.result === 'LOST'
                              ? { label: '负局', color: 'error' as const }
                              : item.result === 'CONCEDED'
                                ? { label: '早停', color: 'warning' as const }
                                : { label: '未完结', color: 'default' as const };
                        const severeDrop = item.max_winrate_drop >= 20;
                        return (
                          <div key={item.match_id} className="hs-recent-sample-row">
                            <div className="hs-recent-sample-main">
                              <div className="hs-recent-sample-head">
                                <Tag bordered={false} color={resMeta.color} style={{ margin: 0, fontWeight: 700, fontSize: 11 }}>
                                  {resMeta.label}
                                </Tag>
                                <span className="hs-recent-sample-matchup">
                                  {item.my_class_zh}
                                  {item.my_deck_name ? `(${item.my_deck_name})` : ''}
                                  {' vs '}
                                  {item.opp_class_zh}
                                  {item.opp_archetype ? `(${item.opp_archetype})` : ''}
                                </span>
                                {item.max_winrate_drop > 0 && (
                                  <span
                                    style={{
                                      fontSize: 11,
                                      fontWeight: severeDrop ? 700 : 500,
                                      color: severeDrop ? 'var(--hs-danger)' : 'var(--hs-warning)',
                                    }}
                                  >
                                    ΔV -{item.max_winrate_drop.toFixed(1)}% (T{item.max_drop_turn})
                                  </span>
                                )}
                              </div>
                              <div className="hs-recent-sample-sub">
                                <span>{dayjs.unix(item.created_at).format('MM-DD HH:mm')}</span>
                                <span>·</span>
                                <span>{item.channel_label || item.channel}</span>
                                <span>·</span>
                                <span>{item.turns} 回合 / {item.steps_count} 步</span>
                              </div>
                            </div>
                            <Space size={4} style={{ flexShrink: 0 }}>
                              {onOpenSampleLibrary && (
                                <Button
                                  size="small"
                                  onClick={() => onOpenSampleLibrary({ matchId: item.match_id })}
                                >
                                  回放盘面
                                </Button>
                              )}
                              <Tooltip title="一键复制严格脱敏后的本地 AI 复盘 Prompt">
                                <Button
                                  size="small"
                                  icon={<Copy size={12} />}
                                  loading={copyingPromptId === item.match_id}
                                  onClick={() => void handleQuickCopySamplePrompt(item.match_id)}
                                >
                                  Prompt
                                </Button>
                              </Tooltip>
                              <Tooltip title="提取双方套牌并带入 FasterStone 定向自博弈加练">
                                <Button
                                  size="small"
                                  type="primary"
                                  ghost
                                  icon={<Brain size={12} />}
                                  loading={handoffLoadingId === item.match_id}
                                  onClick={() => void handleQuickTrainSample(item.match_id)}
                                >
                                  加练
                                </Button>
                              </Tooltip>
                            </Space>
                          </div>
                        );
                      })
                    )}
                  </div>
                ) : (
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
                        暂无匹配的日志记录
                      </div>
                    ) : (
                      filteredLogs.slice(-450).map((entry, idx) => {
                        const text = entry.clean || entry.msg || entry.text || '';
                        const ts = entry.t || entry.time || entry.ts || '--:--:--';
                        const lvl = (entry.eff_level || entry.level || 'INFO').toUpperCase();
                        const isStrategy = text.includes('[策略推荐]') || text.includes('[策略换牌]');
                        const isExec =
                          !isStrategy &&
                          (text.includes('[执行]') ||
                            text.includes('[操作确认]') ||
                            text.includes('[操作失败]') ||
                            text.includes('执行结果：') ||
                            text.includes('执行成功') ||
                            text.includes('推荐动作：'));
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
                              {isStrategy ? 'AI' : lvl === 'INFO' ? 'EXEC' : lvl}
                            </span>
                            <span style={{ flex: 1 }}>{text}</span>
                          </div>
                        );
                      })
                    )}
                  </div>
                )}
              </div>
            </div>
          </div>
        </div>
      )}

      {/* Sleek Permanently-Visible Bottom Compliance & Emergency Stop Footer */}
      <div className="hs-deck-footer">
        <Tooltip
          title={
            cockpitMode === 'arena'
              ? '作者出于学习 AI、机器学习与 Electron 技术构建本项目；操作层搬运自前人开源项目（hslegend-arriver / AutoHS，未自行生产）；视觉日志双通道感知 (Arena.log + OCR)；永久免费开源，绝不接受任何金钱、付费或赞赏。'
              : '作者出于学习 AI、机器学习与 Electron 技术构建本项目；操作层搬运自前人开源项目（hslegend-arriver / AutoHS，未自行生产）；策略层参考 HearthPilot .NET + PyTorch；永久免费开源，绝不接受任何金钱、付费或赞赏。'
          }
        >
          <span className="hs-deck-footer-notice">
            <ShieldWarning size={13.5} weight="fill" style={{ color: '#f59e0b', flexShrink: 0 }} />
            <span>
              <strong style={{ color: 'var(--hs-text-secondary)' }}>技术学习声明：</strong>
              纯个人学习 AI / 机器学习 / Electron · 操作层搬运自前人开源项目（未自行生产）· 永久免费开源，
              <strong style={{ color: 'var(--hs-text-secondary)' }}>绝不接受任何金钱、付费或赞赏</strong>
            </span>
          </span>
        </Tooltip>
        <span className="hs-deck-footer-hotkey">
          <ShieldWarning size={13} />
          <span>随时按 {stopHotkeySpaced} 立即中止</span>
        </span>
      </div>

      <AccountLogModal
        open={accountModalOpen}
        focusBattleTagNonce={accountFocusNonce}
        config={status.config}
        playerName={playerName}
        onPlayerNameChange={setPlayerNameDraft}
        onRefreshStatus={onRefreshStatus}
        onClose={() => setAccountModalOpen(false)}
      />

      <Modal
        open={boxOcrSelected && regionModalOpen}
        onCancel={() => setRegionModalOpen(false)}
        title="盒子 OCR 框选区域校验检测"
        width={920}
        footer={[
          boxWindowMismatch && (
            <Button
              key="align"
              loading={busyAction === 'align_window'}
              disabled={isRunning || advising || Boolean(busyAction)}
              onClick={() => void handleAlignWindow()}
            >
              调整为 1920×1080
            </Button>
          ),
          <Button key="calib" disabled={isRunning || advising} onClick={() => void handleCalibrateBox()}>
            打开校准窗口
          </Button>,
          <Button key="refresh" type="primary" loading={regionLoading} onClick={() => void handleCheckRegions()}>
            重新截图校验
          </Button>,
        ]}
      >
        {regionLoading && !regionPreview ? (
          <div style={{ padding: 24, textAlign: 'center' }}>
            <Text type="secondary">正在截取当前炉石与盒子画面并执行框选区域校验……</Text>
          </div>
        ) : regionPreview?.error ? (
          <Alert type="error" showIcon message="区域校验失败" description={regionPreview.error} />
        ) : regionPreview ? (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
            <Alert
              type={regionPreview.ok ? 'success' : 'warning'}
              showIcon
              message={
                regionPreview.ok
                  ? '区域几何校验通过（请结合下方标注图确认绿框准确框住盒子推荐面板）'
                  : '区域校验发现待修复项，请查看下方说明，或打开校准窗口调整框选范围后按 S 保存。'
              }
            />
            {regionPreview.checks && regionPreview.checks.length > 0 && (
              <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
                {regionPreview.checks.map((item) => (
                  <div
                    key={item.key}
                    style={{
                      display: 'flex',
                      alignItems: 'flex-start',
                      justifyContent: 'space-between',
                      gap: 10,
                      padding: '6px 10px',
                      borderRadius: 8,
                      background: 'var(--hs-card-elevated)',
                      border: '1px solid var(--hs-shell-ring)',
                    }}
                  >
                    <div style={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
                      <Text strong style={{ fontSize: 12.5 }}>{item.label}</Text>
                      <Text style={{ fontSize: 12 }}>{item.detail}</Text>
                      {item.hint && item.status !== 'ok' && (
                        <Text type="secondary" style={{ fontSize: 11.5 }}>{item.hint}</Text>
                      )}
                    </div>
                    <Tag
                      bordered={false}
                      color={item.status === 'ok' ? 'success' : item.status === 'fail' ? 'error' : 'warning'}
                      style={{ margin: 0, flexShrink: 0 }}
                    >
                      {item.status === 'ok' ? '通过' : item.status === 'fail' ? '异常' : '提示'}
                    </Tag>
                  </div>
                ))}
              </div>
            )}
            {regionPreview.image && (
              <div
                style={{
                  borderRadius: 10,
                  overflow: 'hidden',
                  border: '1px solid var(--hs-shell-ring)',
                  background: '#0b0e14',
                }}
              >
                <img
                  src={regionPreview.image}
                  alt="盒子 OCR 区域校验标注图"
                  style={{ width: '100%', display: 'block' }}
                />
              </div>
            )}
          </div>
        ) : null}
      </Modal>

      <Modal
        open={modelModalOpen}
        onCancel={() => setModelModalOpen(false)}
        title="切换 HearthPilot 推理模型"
        width={520}
        footer={[
          onOpenModelManager ? (
            <Button
              key="manage"
              type="link"
              style={{ float: 'left', paddingLeft: 0 }}
              onClick={() => {
                setModelModalOpen(false);
                onOpenModelManager();
              }}
            >
              前往模型管理 →
            </Button>
          ) : null,
          <Button
            key="official"
            loading={switchingModelBusy === 'revert'}
            disabled={switchingModelBusy === 'apply'}
            onClick={() => void handleRevertOfficialFromModal()}
          >
            切回官方权重
          </Button>,
          <Button
            key="apply"
            type="primary"
            loading={switchingModelBusy === 'apply'}
            disabled={!pickedModelId || switchingModelBusy === 'revert'}
            onClick={() => void handleApplyPickedModel()}
          >
            应用模型
          </Button>,
        ]}
      >
        <div style={{ display: 'flex', flexDirection: 'column', gap: 12, marginTop: 8 }}>
          <Text type="secondary" style={{ fontSize: 12.5 }}>
            选择用于策略推理与只读推理参考浮窗的模型权重（切换后立即生效并热重载推理引擎）：
          </Text>
          <Select
            size="large"
            loading={modelListLoading}
            style={{ width: '100%' }}
            value={pickedModelId || undefined}
            onChange={setPickedModelId}
            options={availableModels.map((m) => ({
              value: m.id,
              label: (
                <Space size={8}>
                  <span style={{ fontWeight: 600 }}>{m.display_name}</span>
                  <Tag
                    bordered={false}
                    color={m.source === 'official' ? 'processing' : 'success'}
                    style={{ margin: 0, fontSize: 11 }}
                  >
                    {m.source_label}
                  </Tag>
                  {m.is_active_inference && (
                    <Tag bordered={false} color="cyan" style={{ margin: 0, fontSize: 11 }}>
                      当前使用
                    </Tag>
                  )}
                </Space>
              ),
            }))}
          />
          <OfficialWeightsCard
            bundle={officialBundle}
            compact
            disabled={advising}
            onStatusChange={setOfficialBundle}
            onUpdated={async () => {
              const res = await api.listModels();
              if (res.ok) {
                setAvailableModels(res.models || []);
                if (res.official_bundle) setOfficialBundle(res.official_bundle);
                if (res.active_inference_model?.id) {
                  setPickedModelId(res.active_inference_model.id);
                }
              }
              await onRefreshStatus();
              await onRefreshPilot?.();
            }}
          />
        </div>
      </Modal>

      <HearthPilotEngineModal
        open={engineModalOpen}
        pilotInfo={pilotInfo}
        activeEnginePath={activeEnginePath}
        onClose={() => setEngineModalOpen(false)}
        onEngineChange={async (syncedStrategy) => {
          if (syncedStrategy) {
            setSelectedDeck(syncedStrategy);
            setClassFilter('ALL');
            setCopiedDeckCode(false);
          }
          await Promise.all([onRefreshPilot?.(), onRefreshStatus()]);
        }}
      />

      <Modal
        open={Boolean(boxModalMode && activeLadderBoxPreflight)}
        centered
        width={456}
        maskClosable={busyAction !== 'modal_launch_box'}
        closable={busyAction !== 'modal_launch_box'}
        onCancel={() => {
          if (busyAction !== 'modal_launch_box') {
            setBoxModalMode(null);
          }
        }}
        title={
          <Space size={8} align="center">
            <Warning size={18} weight="fill" style={{ color: 'var(--hs-warning)' }} />
            <span>{activeLadderBoxPreflight?.title || '需要先启动网易炉石盒子'}</span>
          </Space>
        }
        footer={
          <Space size={8} wrap style={{ justifyContent: 'flex-end', width: '100%' }}>
            <Button
              disabled={busyAction === 'modal_launch_box' || busyAction === 'launch_battlenet'}
              onClick={() => setBoxModalMode(null)}
            >
              取消
            </Button>
            {activeLadderBoxPreflight?.canLaunchBattlenetOnly && (
              <Button
                loading={busyAction === 'launch_battlenet'}
                disabled={busyAction === 'modal_launch_box'}
                onClick={() => void handleLaunchBattlenet()}
              >
                仅启动战网
              </Button>
            )}
            <Button
              type="primary"
              icon={<Play size={13.5} weight="fill" />}
              loading={busyAction === 'modal_launch_box'}
              disabled={busyAction === 'launch_battlenet'}
              onClick={() => void handleLadderModalLaunchBoxAndStart()}
            >
              {boxLaunchFailedOnce && activeLadderBoxPreflight?.needsBoxAction
                ? '强杀残留并重试'
                : activeLadderBoxPreflight?.primaryActionLabel || '一键启动盒子并开始'}
            </Button>
          </Space>
        }
      >
        <div style={{ fontSize: 13, color: 'var(--hs-text-secondary)', lineHeight: 1.6 }}>
          {activeLadderBoxPreflight?.description}
        </div>
        <div className="hs-box-preflight-status">
          {(activeLadderBoxPreflight?.statusRows || []).map((row) => (
            <div key={row.label} className="hs-box-preflight-row">
              <span>{row.label}</span>
              <Tag bordered={false} color={row.color} style={{ margin: 0, fontSize: 11.5 }}>
                {row.text}
              </Tag>
            </div>
          ))}
        </div>
      </Modal>

      <Modal
        open={pasteDeckModalOpen}
        title="粘贴实盘自定义套牌码"
        okText="保存并校验卡池"
        cancelText="取消"
        confirmLoading={savingDeckMode}
        onCancel={() => setPasteDeckModalOpen(false)}
        onOk={() => void handleSavePastedLiveDeck()}
        width={520}
      >
        <Space direction="vertical" size={10} style={{ width: '100%' }}>
          <Text type="secondary" style={{ fontSize: 12 }}>
            从《炉石传说》或 HSReplay 复制套牌码粘贴到下方，系统将校验 FasterStone 30/30 卡池覆盖率，并在已存在专属微调模型时同步绑定。
          </Text>
          <Input
            placeholder="套牌名称（留空则按 ### 标题或职业识别）"
            value={pasteDeckNameInput}
            onChange={(e) => setPasteDeckNameInput(e.target.value)}
          />
          <Input.TextArea
            rows={4}
            placeholder="### 标准邪恶 DK&#10;AAECAfHhBA..."
            value={pasteDeckInput}
            onChange={(e) => setPasteDeckInput(e.target.value)}
            style={{ fontFamily: 'var(--hs-font-mono)', fontSize: 12 }}
          />
        </Space>
      </Modal>

      <Modal
        open={deckPreviewModalOpen}
        onCancel={() => setDeckPreviewModalOpen(false)}
        title={
          deckPreviewData ? (
            <Space size={8} wrap>
              <span>套牌明细 · {deckPreviewData.name}</span>
              <Tag bordered={false} color="processing" style={{ margin: 0 }}>
                {deckPreviewData.hero_class_zh}
              </Tag>
              <Tag bordered={false} style={{ margin: 0 }}>
                {deckPreviewData.format_zh}
              </Tag>
              <Tag bordered={false} color="success" style={{ margin: 0 }}>
                {deckPreviewData.total_cards} 张 ({deckPreviewData.unique_cards} 种)
              </Tag>
            </Space>
          ) : (
            '套牌卡牌明细'
          )
        }
        width={560}
        footer={
          deckPreviewData
            ? [
                <Button
                  key="copy"
                  icon={<Copy size={14} />}
                  onClick={async () => {
                    try {
                      await navigator.clipboard.writeText(
                        `### ${deckPreviewData.name}\n${deckPreviewData.code}`
                      );
                      message.success('已复制套牌代码');
                    } catch {
                      message.error('复制失败');
                    }
                  }}
                >
                  复制套牌码
                </Button>,
                <Button key="close" type="primary" onClick={() => setDeckPreviewModalOpen(false)}>
                  关闭
                </Button>,
              ]
            : null
        }
      >
        {deckPreviewLoading ? (
          <div style={{ padding: 28, textAlign: 'center' }}>
            <Text type="secondary">正在解析套牌卡牌列表…</Text>
          </div>
        ) : deckPreviewData ? (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
            <div className="hs-card-list-scroll">
              {deckPreviewData.cards.map((card) => (
                <DeckCardRowItem key={`${card.dbf_id}-${card.id}`} card={card} />
              ))}

              {deckPreviewData.sideboards && deckPreviewData.sideboards.length > 0 && (
                <>
                  <Divider plain style={{ margin: '8px 0 4px', fontSize: 12 }}>
                    奇利亚斯模块 / 乐队经理副牌
                  </Divider>
                  {deckPreviewData.sideboards.map((sb) => (
                    <DeckCardRowItem
                      key={`sb-${sb.dbf_id}-${sb.owner_id}`}
                      card={sb}
                      isSideboard
                    />
                  ))}
                </>
              )}
            </div>
            <Text type="secondary" style={{ fontSize: 11.5, textAlign: 'right' }}>
              鼠标悬停任意卡牌可预览完整中文卡面
            </Text>
          </div>
        ) : null}
      </Modal>
    </div>
  );
};
