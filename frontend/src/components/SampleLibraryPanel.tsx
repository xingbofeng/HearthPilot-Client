import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Alert,
  App as AntdApp,
  Button,
  Checkbox,
  Empty,
  Input,
  InputNumber,
  Modal,
  Popconfirm,
  Segmented,
  Select,
  Space,
  Spin,
  Switch,
  Tag,
  Tooltip,
  Typography,
} from 'antd';
import {
  ArrowLeft,
  ArrowsClockwise,
  Brain,
  BookmarkSimple,
  CheckSquare,
  Copy,
  DownloadSimple,
  FileArrowUp,
  Funnel,
  Lightning,
  MagnifyingGlass,
  ShieldCheck,
  Sliders,
  Sparkle,
  Star,
  Sword,
  Trash,
  Warning,
} from '@phosphor-icons/react';
import dayjs from 'dayjs';
import { api } from '../api';
import { ReplayBoard2D } from './ReplayBoard2D';
import {
  formatPlayerRoundLong,
  formatPlayerRoundShort,
  formatPlayerRoundTooltip,
  toPlayerRoundCount,
} from '../utils/replayTrajectory';
import { HS_CLASSES } from '../types';
import type {
  SampleBenchmarkRunResponse,
  SampleBoardMinion,
  SampleHandCard,
  SampleMatchDetail,
  SampleMatchSummary,
  SampleStepRecord,
  SampleStorageStats,
  SampleTrainingHandoff,
} from '../types';

const { Text } = Typography;
const { TextArea } = Input;

export interface SampleLibraryPanelProps {
  onTrainWithHandoff: (handoff: SampleTrainingHandoff) => void;
  initialMatchId?: string | null;
  onConsumeInitialMatchId?: () => void;
  initialQuickView?: 'all' | 'hard' | 'starred' | 'benchmark' | null;
  onConsumeInitialQuickView?: () => void;
}

const CHANNEL_BADGES: Record<string, { label: string; color: string }> = {
  hearthpilot: { label: 'HearthPilot', color: 'processing' },
  hsbox: { label: '炉石盒子参考', color: 'warning' },
  sdk: { label: '自定义 / 规则', color: 'purple' },
  offline_import: { label: '离线回放导入', color: 'default' },
};

const RESULT_BADGES: Record<string, { label: string; color: string }> = {
  WON: { label: '胜局', color: 'success' },
  LOST: { label: '负局', color: 'error' },
  CONCEDED: { label: '早停/投降', color: 'warning' },
  INCOMPLETE: { label: '未完结', color: 'default' },
  UNKNOWN: { label: '未知', color: 'default' },
};

const ATTRIBUTION_OPTIONS = [
  { value: '', label: '未归因' },
  { value: 'strategy_value', label: '策略估值 / 搜索预算不足' },
  { value: 'simulator_rule', label: 'FasterStone 模拟器规则偏差' },
  { value: 'log_parser', label: 'Power.log 状态机解析偏差' },
  { value: 'box_ocr_dom', label: '外部参考源推荐 / 识别偏差' },
];

const PROMPT_TEMPLATES = [
  { value: 'lethal_and_order', label: '错失斩杀与出牌/攻击顺序深度复盘' },
  { value: 'winrate_drop', label: '胜率骤降（ΔV）关键回合策略估值归因' },
  { value: 'simulator_or_parser', label: 'FasterStone 模拟器规则 vs 日志解析排查' },
  { value: 'model_comparison', label: '宏观对局路线评估与定向自博弈加练建议' },
  { value: 'github_issue', label: '生成完全脱敏的 GitHub Issue 反馈草稿' },
];

const PHASE_LABELS: Record<string, string> = {
  MULLIGAN: '起手留牌',
  MAIN_ACTION: '回合行动',
  CHOICE: '发现/抉择',
  TIMELINE: '时间线回溯',
  REWIND: '时间线回溯',
};

function formatBytesHuman(bytes: number): string {
  if (!bytes || bytes <= 0) return '0 KB';
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

const MinionTokenCard: React.FC<{ m: SampleBoardMinion; friendly?: boolean }> = ({ m, friendly }) => {
  const badges: string[] = [];
  if (m.taunt) badges.push('嘲讽');
  if (m.divine_shield) badges.push('圣盾');
  if (m.frozen) badges.push('冻结');
  if (m.reborn) badges.push('复生');
  if (m.poisonous) badges.push('剧毒');
  if (m.stealth) badges.push('潜行');
  if (m.dormant && m.dormant > 0) badges.push(`休眠${m.dormant}`);

  return (
    <div
      className={`hs-sample-minion ${friendly && m.can_attack ? 'can-attack' : ''} ${
        m.taunt ? 'is-taunt' : ''
      }`}
    >
      <div className="hs-sample-minion-top">
        <span className="hs-sample-slot">#{m.slot}</span>
        {m.is_location && <span className="hs-sample-loc-tag">地标</span>}
      </div>
      <div className="hs-sample-minion-name" title={`${m.name_zh || m.card_id} (${m.card_id})`}>
        {m.name_zh || m.card_id || '未知实体'}
      </div>
      {badges.length > 0 && (
        <div className="hs-sample-minion-badges">
          {badges.slice(0, 3).map((b) => (
            <span key={b} className="hs-sample-kw">
              {b}
            </span>
          ))}
        </div>
      )}
      <div className="hs-sample-minion-stats">
        {m.is_location ? (
          <span className="hs-stat-dur">耐久 {m.durability ?? m.hp}</span>
        ) : (
          <>
            <span className="hs-stat-atk">⚔ {m.atk}</span>
            <span className="hs-stat-hp">♥ {m.hp}</span>
          </>
        )}
      </div>
    </div>
  );
};

const HandCardPill: React.FC<{ c: SampleHandCard }> = ({ c }) => (
  <div
    className={`hs-sample-hand-card ${c.can_use ? 'is-playable' : ''} ${c.is_coin ? 'is-coin' : ''}`}
    title={`${c.name_zh || c.card_id} (${c.card_id})`}
  >
    <span className="hs-hand-cost">{c.cost}</span>
    <span className="hs-hand-name">{c.name_zh || c.card_id || `手牌#${c.slot}`}</span>
    <span className="hs-hand-slot">#{c.slot}</span>
  </div>
);

export const SampleLibraryPanel: React.FC<SampleLibraryPanelProps> = ({
  onTrainWithHandoff,
  initialMatchId,
  onConsumeInitialMatchId,
  initialQuickView,
  onConsumeInitialQuickView,
}) => {
  const { message } = AntdApp.useApp();

  // List & filter state
  const [loading, setLoading] = useState<boolean>(true);
  const [items, setItems] = useState<SampleMatchSummary[]>([]);
  const [total, setTotal] = useState<number>(0);
  const [stats, setStats] = useState<SampleStorageStats | null>(null);
  const [page, setPage] = useState<number>(1);
  const pageSize = 20;

  const [quickView, setQuickView] = useState<'all' | 'hard' | 'starred' | 'benchmark'>(
    initialQuickView || 'all'
  );
  const [channelFilter, setChannelFilter] = useState<string>('all');
  const [resultFilter, setResultFilter] = useState<string>('all');
  const [myClassFilter, setMyClassFilter] = useState<string>('all');
  const [attributionFilter, setAttributionFilter] = useState<string>('all');
  const [cardQuery, setCardQuery] = useState<string>('');
  const [searchQuery, setSearchQuery] = useState<string>('');
  const [debouncedCardQuery, setDebouncedCardQuery] = useState<string>('');
  const [debouncedSearchQuery, setDebouncedSearchQuery] = useState<string>('');
  const listReqSeqRef = useRef<number>(0);
  const detailReqSeqRef = useRef<number>(0);

  useEffect(() => {
    const timer = window.setTimeout(() => {
      setDebouncedCardQuery(cardQuery);
      setDebouncedSearchQuery(searchQuery);
    }, 250);
    return () => window.clearTimeout(timer);
  }, [cardQuery, searchQuery]);

  // Batch multi-select state
  const [selectedIds, setSelectedIds] = useState<string[]>([]);
  const [exportingZip, setExportingZip] = useState<boolean>(false);
  const [deletingBatch, setDeletingBatch] = useState<boolean>(false);
  const [clearAllModalOpen, setClearAllModalOpen] = useState<boolean>(false);
  const [clearIncludeProtected, setClearIncludeProtected] = useState<boolean>(false);
  const [clearingAll, setClearingAll] = useState<boolean>(false);

  // Detail inspector state
  const [activeDetail, setActiveDetail] = useState<SampleMatchDetail | null>(null);
  const [loadingDetail, setLoadingDetail] = useState<boolean>(false);
  const [selectedStepIdx, setSelectedStepIdx] = useState<number>(0);
  const [onlyKeySteps, setOnlyKeySteps] = useState<boolean>(false);
  const [detailViewMode, setDetailViewMode] = useState<'replay2d' | 'inspector'>('replay2d');

  // Detail annotation & AI review state
  const [promptTemplate, setPromptTemplate] = useState<string>('lethal_and_order');
  const [copyingPrompt, setCopyingPrompt] = useState<boolean>(false);
  const [lastRedactionHits, setLastRedactionHits] = useState<number | null>(null);
  const [editAttribution, setEditAttribution] = useState<string>('');
  const [editNotes, setEditNotes] = useState<string>('');
  const [savingNotes, setSavingNotes] = useState<boolean>(false);
  const [loadingHandoffId, setLoadingHandoffId] = useState<string | null>(null);

  // Modals: Quota settings, Offline Power.log import, AI analysis.jsonl import, Benchmark runner
  const [quotaModalOpen, setQuotaModalOpen] = useState<boolean>(false);
  const [quotaMaxMatches, setQuotaMaxMatches] = useState<number>(500);
  const [quotaMaxMb, setQuotaMaxMb] = useState<number>(250);
  const [savingQuota, setSavingQuota] = useState<boolean>(false);

  const [importLogModalOpen, setImportLogModalOpen] = useState<boolean>(false);
  const [importLogPath, setImportLogPath] = useState<string>('');
  const [importMaxGames, setImportMaxGames] = useState<number>(15);
  const [importEvalStrategy, setImportEvalStrategy] = useState<string>('');
  const [importingLog, setImportingLog] = useState<boolean>(false);

  const [analysisModalOpen, setAnalysisModalOpen] = useState<boolean>(false);
  const [analysisText, setAnalysisText] = useState<string>('');
  const [importingAnalysis, setImportingAnalysis] = useState<boolean>(false);

  const [benchmarkModalOpen, setBenchmarkModalOpen] = useState<boolean>(false);
  const [benchmarkStrategy, setBenchmarkStrategy] = useState<string>('rule:tempo');
  const [benchmarkBaseline, setBenchmarkBaseline] = useState<string>('');
  const [benchmarkOptions, setBenchmarkOptions] = useState<Array<{ value: string; label: string }>>([
    { value: 'rule:tempo', label: '内置规则 · 节奏中速' },
    { value: 'rule:aggro', label: '内置规则 · 快攻抢血' },
    { value: 'rule:control', label: '内置规则 · 控制解场' },
  ]);
  const [runningBenchmark, setRunningBenchmark] = useState<boolean>(false);
  const [benchmarkResult, setBenchmarkResult] = useState<SampleBenchmarkRunResponse | null>(null);

  const fetchList = useCallback(
    async (targetPage = page) => {
      const reqId = ++listReqSeqRef.current;
      setLoading(true);
      try {
        const res = await api.listSamples({
          channel: channelFilter,
          result: resultFilter,
          my_class: myClassFilter,
          attribution: attributionFilter,
          starred_only: quickView === 'starred',
          benchmark_only: quickView === 'benchmark',
          hard_cases_only: quickView === 'hard',
          card_query: debouncedCardQuery,
          search: debouncedSearchQuery,
          limit: pageSize,
          offset: (targetPage - 1) * pageSize,
        });
        if (reqId !== listReqSeqRef.current) return;
        if (res.ok) {
          const nextItems = res.items || [];
          setItems(nextItems);
          setTotal(res.total || 0);
          if (res.total <= pageSize) {
            const validIds = new Set(nextItems.map((x) => x.match_id));
            setSelectedIds((prev) => {
              const filtered = prev.filter((id) => validIds.has(id));
              return filtered.length === prev.length ? prev : filtered;
            });
          }
          if (res.stats) {
            setStats(res.stats);
            setQuotaMaxMatches(res.stats.max_unstarred_matches);
            setQuotaMaxMb(res.stats.max_total_mb);
          }
        }
      } catch (err) {
        if (reqId !== listReqSeqRef.current) return;
        message.error(err instanceof Error ? err.message : '加载样本列表失败');
      } finally {
        if (reqId === listReqSeqRef.current) {
          setLoading(false);
        }
      }
    },
    [
      page,
      channelFilter,
      resultFilter,
      myClassFilter,
      attributionFilter,
      quickView,
      debouncedCardQuery,
      debouncedSearchQuery,
      message,
    ]
  );

  useEffect(() => {
    void fetchList(page);
  }, [fetchList, page]);

  useEffect(() => {
    if (!initialQuickView) return;
    setQuickView(initialQuickView);
    setPage(1);
    onConsumeInitialQuickView?.();
  }, [initialQuickView, onConsumeInitialQuickView]);

  useEffect(() => {
    if (!initialMatchId) return;
    void openSampleDetail(initialMatchId);
    onConsumeInitialMatchId?.();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [initialMatchId]);

  const openSampleDetail = async (matchId: string) => {
    const reqId = ++detailReqSeqRef.current;
    setLoadingDetail(true);
    try {
      const res = await api.getSampleDetail(matchId, 400);
      if (reqId !== detailReqSeqRef.current) return;
      if (!res.ok || !res.sample) {
        message.error(res.error || '读取对局样本详情失败');
        return;
      }
      const sample = res.sample;
      setActiveDetail(sample);
      setEditAttribution(sample.attribution || '');
      setEditNotes(sample.notes || '');
      setLastRedactionHits(null);
      const dropStep = sample.max_drop_step || 0;
      const defaultIdx =
        dropStep > 0
          ? Math.max(
              0,
              sample.steps.findIndex((s) => s.step_index === dropStep)
            )
          : 0;
      setSelectedStepIdx(defaultIdx >= 0 ? defaultIdx : 0);
    } catch (err) {
      if (reqId !== detailReqSeqRef.current) return;
      message.error(err instanceof Error ? err.message : '读取样本详情异常');
    } finally {
      if (reqId === detailReqSeqRef.current) {
        setLoadingDetail(false);
      }
    }
  };

  const handleToggleAnnotation = async (
    item: SampleMatchSummary,
    patch: { starred?: boolean; in_benchmark?: boolean }
  ) => {
    try {
      const res = await api.annotateSample({
        match_id: item.match_id,
        ...patch,
      });
      if (!res.ok || !res.sample) {
        message.error(res.error || '更新样本标记失败');
        return;
      }
      setItems((prev) => prev.map((x) => (x.match_id === item.match_id ? res.sample! : x)));
      if (res.stats) setStats(res.stats);
      if (activeDetail && activeDetail.match_id === item.match_id) {
        setActiveDetail((prev) => (prev ? { ...prev, ...res.sample! } : prev));
      }
    } catch (err) {
      message.error(err instanceof Error ? err.message : '更新标记异常');
    }
  };

  const handleSaveDetailNotes = async () => {
    if (!activeDetail) return;
    setSavingNotes(true);
    try {
      const res = await api.annotateSample({
        match_id: activeDetail.match_id,
        attribution: editAttribution,
        notes: editNotes,
      });
      if (!res.ok || !res.sample) {
        message.error(res.error || '保存复盘归因失败');
        return;
      }
      setActiveDetail((prev) => (prev ? { ...prev, ...res.sample! } : prev));
      setItems((prev) => prev.map((x) => (x.match_id === activeDetail.match_id ? res.sample! : x)));
      if (res.stats) setStats(res.stats);
      message.success('已保存复盘归因与笔记');
    } catch (err) {
      message.error(err instanceof Error ? err.message : '保存异常');
    } finally {
      setSavingNotes(false);
    }
  };

  const handleExportZip = async (ids: string[]) => {
    if (!ids.length) {
      message.warning('请先勾选至少 1 局需要导出的对局样本');
      return;
    }
    setExportingZip(true);
    try {
      const res = await api.exportSamplesBundle(ids);
      if (res.canceled) return;
      if (!res.ok) {
        message.error(res.error || '导出脱敏样本包失败');
        return;
      }
      if (res.redaction_clean === false) {
        message.error(res.error || '隐私自检发现疑似敏感残留，已中止导出，请检查样本备注与配置');
        return;
      }
      const hitsNote =
        typeof res.redactions === 'number' && res.redactions > 0
          ? `（自动脱敏 ${res.redactions} 处敏感字段 · 隐私自检通过）`
          : '（已执行全量脱敏校验 · 隐私自检通过）';
      message.success(`${res.message || `已导出 ${ids.length} 局脱敏样本包`}${hitsNote}`);
    } catch (err) {
      message.error(err instanceof Error ? err.message : '导出异常');
    } finally {
      setExportingZip(false);
    }
  };

  const handleBatchDelete = async () => {
    if (!selectedIds.length) return;
    setDeletingBatch(true);
    try {
      const res = await api.deleteSamples(selectedIds, false);
      if (!res.ok) {
        message.error(res.error || '批量删除失败');
        return;
      }
      const skipped = res.skipped_protected || 0;
      message.success(
        `已清理 ${res.deleted || 0} 局样本` +
          (skipped > 0 ? `（已自动保护跳过 ${skipped} 局收藏/错题基准样本）` : '')
      );
      setSelectedIds([]);
      if (page === 1) {
        await fetchList(1);
      } else {
        setPage(1);
      }
    } catch (err) {
      message.error(err instanceof Error ? err.message : '删除异常');
    } finally {
      setDeletingBatch(false);
    }
  };

  const handleClearAllSamples = async () => {
    setClearingAll(true);
    try {
      const res = await api.clearAllSamples(clearIncludeProtected);
      if (!res.ok) {
        message.error(res.error || '清理全部录制记录失败');
        return;
      }
      const deleted = res.deleted || 0;
      const skipped = res.skipped_protected || 0;
      message.success(
        `已清理 ${deleted} 局录制记录` +
          (skipped > 0 ? `（保留 ${skipped} 局已收藏/错题基准样本）` : '')
      );
      setClearAllModalOpen(false);
      setClearIncludeProtected(false);
      setSelectedIds([]);
      if (activeDetail) {
        if (clearIncludeProtected || (!activeDetail.starred && !activeDetail.in_benchmark)) {
          setActiveDetail(null);
        }
      }
      if (page === 1) {
        await fetchList(1);
      } else {
        setPage(1);
      }
    } catch (err) {
      message.error(err instanceof Error ? err.message : '清理全部录制记录异常');
    } finally {
      setClearingAll(false);
    }
  };

  const handleCopyAiPrompt = async () => {
    if (!activeDetail) return;
    const currentStep = activeDetail.steps[selectedStepIdx];
    setCopyingPrompt(true);
    try {
      const res = await api.buildSampleAiPrompt({
        match_id: activeDetail.match_id,
        template: promptTemplate,
        focus_step_index: currentStep?.step_index,
      });
      if (!res.ok || !res.prompt) {
        message.error(res.error || '生成脱敏 AI 复盘 Prompt 失败');
        return;
      }
      await navigator.clipboard.writeText(res.prompt);
      setLastRedactionHits(res.redaction_hits ?? 0);
      message.success(
        `已复制脱敏复盘 Prompt（自动拦截脱敏 ${res.redaction_hits ?? 0} 处），可直接粘贴给 Claude Code / Codex`
      );
    } catch (err) {
      message.error(err instanceof Error ? err.message : '复制 Prompt 异常');
    } finally {
      setCopyingPrompt(false);
    }
  };

  const handleTriggerTrainingHandoff = async (matchId: string) => {
    setLoadingHandoffId(matchId);
    try {
      const res = await api.getSampleTrainingHandoff(matchId);
      if (!res.ok) {
        message.error(res.error || '提取对局训练配置失败');
        return;
      }
      onTrainWithHandoff(res);
    } catch (err) {
      message.error(err instanceof Error ? err.message : '提取训练配置异常');
    } finally {
      setLoadingHandoffId(null);
    }
  };

  const handlePickPowerLogFile = async () => {
    if (typeof window !== 'undefined' && typeof window.hsDesktop?.pickFile === 'function') {
      const picked = await window.hsDesktop.pickFile('选择炉石传说 Power.log 文件', importLogPath, [
        'log',
        'txt',
      ]);
      if (picked) setImportLogPath(picked);
    } else {
      message.info('当前处于浏览器预览环境，请直接粘贴本机 Power.log 路径或留空自动扫描配置目录');
    }
  };

  const handleConfirmImportPowerLog = async () => {
    setImportingLog(true);
    try {
      const res = await api.importPowerLogSamples({
        file_path: importLogPath.trim() || undefined,
        max_games: importMaxGames,
        evaluate_strategy: importEvalStrategy || undefined,
      });
      if (!res.ok) {
        message.error(res.error || '离线导入 Power.log 失败');
        return;
      }
      message.success(res.message || `成功导入 ${res.imported_count || 0} 局对局样本`);
      setImportLogModalOpen(false);
      if (page === 1) {
        await fetchList(1);
      } else {
        setPage(1);
      }
    } catch (err) {
      message.error(err instanceof Error ? err.message : '导入 Power.log 异常');
    } finally {
      setImportingLog(false);
    }
  };

  const handleConfirmImportAnalysis = async () => {
    if (!analysisText.trim()) {
      message.warning('请粘贴 AI Agent 输出的 JSON 或 analysis.jsonl 复盘结论');
      return;
    }
    setImportingAnalysis(true);
    try {
      const res = await api.importSampleAnalysis(
        analysisText,
        activeDetail?.match_id || ''
      );
      if (!res.ok) {
        message.error(res.error || '解析复盘结论失败');
        return;
      }
      message.success(res.message || '已成功回填 AI 复盘结论');
      setAnalysisModalOpen(false);
      setAnalysisText('');
      if (activeDetail) {
        await openSampleDetail(activeDetail.match_id);
      }
      await fetchList(page);
    } catch (err) {
      message.error(err instanceof Error ? err.message : '导入复盘结论异常');
    } finally {
      setImportingAnalysis(false);
    }
  };

  const handleSaveQuota = async () => {
    setSavingQuota(true);
    try {
      const res = await api.updateSampleQuota({
        max_unstarred_matches: quotaMaxMatches,
        max_total_mb: quotaMaxMb,
      });
      if (!res.ok) {
        message.error(res.error || '保存滚动配额失败');
        return;
      }
      if (res.stats) setStats(res.stats);
      message.success(
        `已更新样本容量防膨胀阈值（上限 ${res.max_unstarred_matches} 局 / ${res.max_total_mb} MB` +
          (res.evicted ? `，本次自动淘汰 ${res.evicted} 局旧样本` : '') +
          '）'
      );
      if (res.evicted) {
        setSelectedIds([]);
      }
      setQuotaModalOpen(false);
      await fetchList(page);
    } catch (err) {
      message.error(err instanceof Error ? err.message : '保存配额异常');
    } finally {
      setSavingQuota(false);
    }
  };

  const loadBenchmarkStrategyOptions = useCallback(async () => {
    const opts: Array<{ value: string; label: string }> = [
      { value: 'rule:tempo', label: '内置规则 · 节奏中速' },
      { value: 'rule:aggro', label: '内置规则 · 快攻抢血' },
      { value: 'rule:control', label: '内置规则 · 控制解场' },
      { value: 'hearthpilot:active', label: 'HearthPilot · 当前激活模型' },
    ];
    try {
      const [plugRes, modRes] = await Promise.all([
        api.getPlugins().catch(() => null),
        api.listModels().catch(() => null),
      ]);
      if (plugRes?.ok && Array.isArray(plugRes.plugins)) {
        for (const p of plugRes.plugins) {
          opts.push({ value: p.key, label: `外部策略 · ${p.name}` });
        }
      }
      if (modRes?.ok && Array.isArray(modRes.models)) {
        for (const m of modRes.models) {
          opts.push({ value: `hearthpilot:${m.id}`, label: `模型 · ${m.display_name}` });
        }
      }
    } catch {
      // keep default built-ins
    }
    setBenchmarkOptions(opts);
  }, []);

  const handleRunBenchmark = async () => {
    setRunningBenchmark(true);
    try {
      const res = await api.runSampleBenchmark({
        strategy_key: benchmarkStrategy,
        baseline: benchmarkBaseline || undefined,
      });
      if (!res.ok) {
        message.error(res.error || '执行错题基准回归失败');
        return;
      }
      setBenchmarkResult(res);
    } catch (err) {
      message.error(err instanceof Error ? err.message : '执行错题基准回归异常');
    } finally {
      setRunningBenchmark(false);
    }
  };

  const pageItemIds = useMemo(() => items.map((x) => x.match_id), [items]);
  const allPageSelected =
    pageItemIds.length > 0 && pageItemIds.every((id) => selectedIds.includes(id));
  const somePageSelected =
    pageItemIds.some((id) => selectedIds.includes(id)) && !allPageSelected;

  const toggleSelectAllPage = (checked: boolean) => {
    if (checked) {
      setSelectedIds((prev) => Array.from(new Set([...prev, ...pageItemIds])));
    } else {
      setSelectedIds((prev) => prev.filter((id) => !pageItemIds.includes(id)));
    }
  };

  const toggleSelectOne = (matchId: string, checked: boolean) => {
    if (checked) {
      setSelectedIds((prev) => (prev.includes(matchId) ? prev : [...prev, matchId]));
    } else {
      setSelectedIds((prev) => prev.filter((id) => id !== matchId));
    }
  };

  // Filtered steps inside detail inspector
  const visibleSteps = useMemo(() => {
    if (!activeDetail) return [];
    if (!onlyKeySteps) {
      return activeDetail.steps.map((step, rawIdx) => ({ step, rawIdx }));
    }
    return activeDetail.steps
      .map((step, rawIdx) => ({ step, rawIdx }))
      .filter(
        ({ step, rawIdx }) =>
          rawIdx === 0 ||
          rawIdx === activeDetail.steps.length - 1 ||
          step.phase === 'MULLIGAN' ||
          step.phase === 'CHOICE' ||
          step.lethal ||
          (typeof step.winrate_delta === 'number' && Math.abs(step.winrate_delta) >= 8)
      );
  }, [activeDetail, onlyKeySteps]);

  useEffect(() => {
    if (!activeDetail || !visibleSteps.length) return;
    if (!visibleSteps.some((item) => item.rawIdx === selectedStepIdx)) {
      setSelectedStepIdx(visibleSteps[0].rawIdx);
    }
  }, [activeDetail, visibleSteps, selectedStepIdx]);

  const currentStep: SampleStepRecord | null =
    activeDetail && activeDetail.steps[selectedStepIdx]
      ? activeDetail.steps[selectedStepIdx]
      : activeDetail?.steps[0] || null;

  // =========================================================================
  // VIEW A: 3-Column Match Trajectory & Board Snapshot Inspector
  // =========================================================================
  if (activeDetail) {
    const chBadge = CHANNEL_BADGES[activeDetail.channel] || {
      label: activeDetail.channel_label || activeDetail.channel,
      color: 'default',
    };
    const resBadge = RESULT_BADGES[activeDetail.result] || RESULT_BADGES.UNKNOWN;
    const stepsWithWr = activeDetail.steps
      .map((s, idx) => ({
        idx,
        wr: s.winrate,
        turn: s.turn,
        phase: s.phase,
        delta: s.winrate_delta,
      }))
      .filter(
        (p): p is { idx: number; wr: number; turn: number; phase: string; delta: number | null } =>
          typeof p.wr === 'number',
      );

    return (
      <div className="hs-sample-detail-wrap">
        {/* Header Bar */}
        <div className="hs-bezel hs-sample-detail-header">
          <div className="hs-sample-detail-title-row">
            <Space size={10} wrap>
              <Button
                size="small"
                icon={<ArrowLeft size={14} />}
                onClick={() => {
                  detailReqSeqRef.current += 1;
                  setActiveDetail(null);
                }}
              >
                返回样本库
              </Button>
              <Tag bordered={false} color={resBadge.color} style={{ margin: 0, fontWeight: 700 }}>
                {resBadge.label}
              </Tag>
              <Tag bordered={false} color={chBadge.color} style={{ margin: 0 }}>
                {activeDetail.channel_label || chBadge.label}
              </Tag>
              <Text strong style={{ fontSize: 15 }}>
                {activeDetail.my_class_zh}
                {activeDetail.my_deck_name ? `（${activeDetail.my_deck_name}）` : ''}
                {' vs '}
                {activeDetail.opp_class_zh}
                {activeDetail.opp_archetype ? `（推断：${activeDetail.opp_archetype}）` : ''}
              </Text>
              <Text type="secondary" style={{ fontSize: 12 }}>
                {dayjs.unix(activeDetail.created_at).format('MM-DD HH:mm')} ·{' '}
                {toPlayerRoundCount(activeDetail.turns)} 回合 / {activeDetail.steps_count} 决策步
                {activeDetail.going_first !== null
                  ? ` · ${activeDetail.going_first ? '先手' : '后手'}`
                  : ''}
              </Text>
            </Space>

            <Space size={8} wrap>
              <Segmented
                size="small"
                value={detailViewMode}
                onChange={(v) => setDetailViewMode(v as 'replay2d' | 'inspector')}
                options={[
                  { value: 'replay2d', label: '牌桌实战回放' },
                  { value: 'inspector', label: '三栏轨迹详情' },
                ]}
              />
              <Button
                size="small"
                type={activeDetail.starred ? 'primary' : 'default'}
                ghost={activeDetail.starred}
                icon={<Star size={14} weight={activeDetail.starred ? 'fill' : 'regular'} />}
                onClick={() =>
                  void handleToggleAnnotation(activeDetail, { starred: !activeDetail.starred })
                }
              >
                {activeDetail.starred ? '已收藏保护' : '收藏防淘汰'}
              </Button>
              <Button
                size="small"
                type={activeDetail.in_benchmark ? 'primary' : 'default'}
                ghost={activeDetail.in_benchmark}
                icon={
                  <BookmarkSimple
                    size={14}
                    weight={activeDetail.in_benchmark ? 'fill' : 'regular'}
                  />
                }
                onClick={() =>
                  void handleToggleAnnotation(activeDetail, {
                    in_benchmark: !activeDetail.in_benchmark,
                  })
                }
              >
                {activeDetail.in_benchmark ? '已在错题基准集' : '加入错题基准集'}
              </Button>
              <Button
                size="small"
                icon={<DownloadSimple size={14} />}
                loading={exportingZip}
                onClick={() => void handleExportZip([activeDetail.match_id])}
              >
                导出单局脱敏包 (.zip)
              </Button>
              <Button
                type="primary"
                size="small"
                icon={<Brain size={14} weight="fill" />}
                loading={loadingHandoffId === activeDetail.match_id}
                onClick={() => void handleTriggerTrainingHandoff(activeDetail.match_id)}
              >
                带入此对局定向加练
              </Button>
            </Space>
          </div>

          {/* Interactive Winrate Trajectory Sparkline (Inspector Mode only; Replay2D renders its own full timeline) */}
          {detailViewMode === 'inspector' && stepsWithWr.length >= 2 && (
            <div className="hs-sample-sparkline-box">
              <div className="hs-sample-sparkline-meta">
                <Text type="secondary" style={{ fontSize: 11.5 }}>
                  整局胜率估值轨迹（点击曲线节点可直达失误/转折回合）
                </Text>
                <Space size={12}>
                  {activeDetail.max_winrate_drop > 0 && (
                    <Text style={{ fontSize: 11.5, color: '#ef4444', fontWeight: 600 }}>
                      最大胜率滑坡 -{activeDetail.max_winrate_drop.toFixed(1)}%（
                      {formatPlayerRoundShort(activeDetail.max_drop_turn)} · 第{' '}
                      {activeDetail.max_drop_step} 步）
                    </Text>
                  )}
                  <Text type="secondary" style={{ fontSize: 11.5 }}>
                    区间 {activeDetail.min_winrate?.toFixed(1) ?? '--'}% ~{' '}
                    {activeDetail.max_winrate?.toFixed(1) ?? '--'}%
                  </Text>
                </Space>
              </div>
              <svg
                viewBox="0 0 600 58"
                preserveAspectRatio="none"
                className="hs-sample-sparkline-svg"
              >
                <line
                  x1="0"
                  y1="29"
                  x2="600"
                  y2="29"
                  stroke="currentColor"
                  strokeOpacity="0.14"
                  strokeDasharray="4 4"
                />
                <polyline
                  fill="none"
                  stroke="var(--hs-accent)"
                  strokeWidth="2.2"
                  points={stepsWithWr
                    .map((pt, i) => {
                      const x =
                        stepsWithWr.length === 1
                          ? 300
                          : 12 + (i / (stepsWithWr.length - 1)) * 576;
                      const y = 52 - (Math.max(0, Math.min(100, pt.wr)) / 100) * 46;
                      return `${x.toFixed(1)},${y.toFixed(1)}`;
                    })
                    .join(' ')}
                />
                {stepsWithWr.map((pt, i) => {
                  const x =
                    stepsWithWr.length === 1 ? 300 : 12 + (i / (stepsWithWr.length - 1)) * 576;
                  const y = 52 - (Math.max(0, Math.min(100, pt.wr)) / 100) * 46;
                  const isSelected = pt.idx === selectedStepIdx;
                  const isBlunder = typeof pt.delta === 'number' && pt.delta <= -15;
                  return (
                    <circle
                      key={pt.idx}
                      cx={x}
                      cy={y}
                      r={isSelected ? 5.2 : isBlunder ? 4.2 : 2.8}
                      fill={
                        isSelected
                          ? 'var(--hs-emerald)'
                          : isBlunder
                            ? '#ef4444'
                            : 'var(--hs-accent)'
                      }
                      style={{ cursor: 'pointer' }}
                      onClick={() => setSelectedStepIdx(pt.idx)}
                    >
                      <title>
                        {`第 ${pt.idx + 1} 步 (${formatPlayerRoundShort(pt.turn, pt.phase)}) · 胜率 ${pt.wr.toFixed(1)}%${
                          pt.delta ? ` (${pt.delta > 0 ? '+' : ''}${pt.delta.toFixed(1)}%)` : ''
                        }`}
                      </title>
                    </circle>
                  );
                })}
              </svg>
            </div>
          )}
        </div>

        {/* 2D Visual Tabletop Replay Mode OR 3-Column Inspector Body */}
        {detailViewMode === 'replay2d' ? (
          <ReplayBoard2D
            detail={activeDetail}
            selectedStepIdx={selectedStepIdx}
            onSelectStep={setSelectedStepIdx}
          />
        ) : (
        <div className="hs-sample-inspector-grid">
          {/* Column 1: Step Timeline */}
          <div className="hs-bezel hs-sample-col hs-sample-steps-col">
            <div className="hs-sample-col-head">
              <Text strong style={{ fontSize: 13 }}>
                决策步时间线 ({visibleSteps.length}/{activeDetail.steps.length})
              </Text>
              <Space size={6}>
                <Text type="secondary" style={{ fontSize: 11.5 }}>
                  仅关键步
                </Text>
                <Switch size="small" checked={onlyKeySteps} onChange={setOnlyKeySteps} />
              </Space>
            </div>
            <div className="hs-sample-steps-scroll">
              {visibleSteps.map(({ step, rawIdx }) => {
                const active = rawIdx === selectedStepIdx;
                const isDrop =
                  typeof step.winrate_delta === 'number' && step.winrate_delta <= -12;
                return (
                  <div
                    key={step.step_index}
                    className={`hs-sample-step-item ${active ? 'is-active' : ''} ${
                      isDrop ? 'is-drop' : ''
                    }`}
                    onClick={() => setSelectedStepIdx(rawIdx)}
                  >
                    <div className="hs-sample-step-top">
                      <Space size={5}>
                        <Tooltip
                          title={formatPlayerRoundTooltip(step.turn, step.phase)}
                          mouseEnterDelay={0.25}
                        >
                          <span className="hs-step-turn-pill">
                            {formatPlayerRoundShort(step.turn, step.phase)}
                          </span>
                        </Tooltip>
                        <span className="hs-step-phase-lbl">
                          {PHASE_LABELS[step.phase] || step.phase}
                        </span>
                        {step.lethal && <span className="hs-step-lethal">斩杀</span>}
                      </Space>
                      <Space size={4}>
                        {typeof step.winrate === 'number' && (
                          <span className="hs-step-wr">{step.winrate.toFixed(1)}%</span>
                        )}
                        {typeof step.winrate_delta === 'number' && step.winrate_delta !== 0 && (
                          <span
                            className={`hs-step-delta ${
                              step.winrate_delta <= -10
                                ? 'neg-heavy'
                                : step.winrate_delta < 0
                                  ? 'neg'
                                  : 'pos'
                            }`}
                          >
                            {step.winrate_delta > 0 ? '+' : ''}
                            {step.winrate_delta.toFixed(1)}%
                          </span>
                        )}
                      </Space>
                    </div>
                    <div className="hs-sample-step-action">
                      #{step.step_index} {step.action_text || '等待 / 状态观测'}
                    </div>
                  </div>
                );
              })}
            </div>
          </div>

          {/* Column 2: Board Snapshot & Candidates Reconstruction */}
          <div className="hs-bezel hs-sample-col hs-sample-board-col">
            {currentStep ? (
              <>
                <div className="hs-sample-col-head">
                  <Space size={8} wrap>
                    <Tooltip
                      title={formatPlayerRoundTooltip(currentStep.turn, currentStep.phase)}
                      mouseEnterDelay={0.25}
                    >
                      <Tag bordered={false} color="processing" style={{ margin: 0, cursor: 'help' }}>
                        第 {currentStep.step_index} 步 ·{' '}
                        {formatPlayerRoundLong(currentStep.turn, currentStep.phase)}
                      </Tag>
                    </Tooltip>
                    <Text strong style={{ fontSize: 13.5 }}>
                      {currentStep.action_text}
                    </Text>
                  </Space>
                  {typeof currentStep.latency_ms === 'number' && (
                    <Text type="secondary" style={{ fontSize: 11.5 }}>
                      推理耗时 {currentStep.latency_ms.toFixed(0)} ms
                    </Text>
                  )}
                </div>

                <div className="hs-sample-arena-canvas">
                  {/* Opponent Side */}
                  <div className="hs-sample-side is-opponent">
                    <div className="hs-sample-hero-bar">
                      <Space size={8} wrap>
                        <span className="hs-hero-badge opp">
                          对手 · {currentStep.board?.opponent?.hero_class_zh || activeDetail.opp_class_zh}
                        </span>
                        <span className="hs-hero-hp">
                          ♥ {currentStep.board?.opponent?.hp ?? 30}
                          {(currentStep.board?.opponent?.armor || 0) > 0
                            ? ` (+${currentStep.board?.opponent?.armor})`
                            : ''}
                        </span>
                        {currentStep.board?.opponent?.weapon && (
                          <span className="hs-hero-equip">
                            🗡 {currentStep.board.opponent.weapon.name_zh} (
                            {currentStep.board.opponent.weapon.atk}/
                            {currentStep.board.opponent.weapon.durability ??
                              currentStep.board.opponent.weapon.hp ??
                              0}
                            )
                          </span>
                        )}
                      </Space>
                      <Space size={10} style={{ fontSize: 11.5, color: 'var(--hs-text-muted)' }}>
                        <span>手牌 {currentStep.board?.opponent?.hand_count ?? 0}</span>
                        <span>牌库 {currentStep.board?.opponent?.deck_count ?? 0}</span>
                        {((currentStep.board?.opponent?.secrets_count ??
                          currentStep.board?.opponent?.secrets?.length ??
                          0) > 0) && (
                          <span style={{ color: 'var(--hs-warning)' }}>
                            奥秘×
                            {currentStep.board?.opponent?.secrets_count ??
                              currentStep.board?.opponent?.secrets?.length ??
                              0}
                          </span>
                        )}
                      </Space>
                    </div>
                    <div className="hs-sample-minions-row">
                      {(currentStep.board?.opponent?.board || []).length > 0 ? (
                        currentStep.board!.opponent!.board.map((m) => (
                          <MinionTokenCard key={`${m.slot}-${m.entity_id || m.card_id}`} m={m} />
                        ))
                      ) : (
                        <div className="hs-sample-empty-board">对手场面无随从</div>
                      )}
                    </div>
                  </div>

                  {/* Friendly Side */}
                  <div className="hs-sample-side is-friendly">
                    <div className="hs-sample-minions-row">
                      {(currentStep.board?.me?.board || []).length > 0 ? (
                        currentStep.board!.me!.board.map((m) => (
                          <MinionTokenCard
                            key={`${m.slot}-${m.entity_id || m.card_id}`}
                            m={m}
                            friendly
                          />
                        ))
                      ) : (
                        <div className="hs-sample-empty-board">我方场面无随从</div>
                      )}
                    </div>

                    <div className="hs-sample-hero-bar">
                      <Space size={8} wrap>
                        <span className="hs-hero-badge me">
                          我方 · {currentStep.board?.me?.hero_class_zh || activeDetail.my_class_zh}
                        </span>
                        <span className="hs-hero-hp">
                          ♥ {currentStep.board?.me?.hp ?? 30}
                          {(currentStep.board?.me?.armor || 0) > 0
                            ? ` (+${currentStep.board?.me?.armor})`
                            : ''}
                        </span>
                        <span className="hs-hero-mana">
                          ◆ 法力 {currentStep.board?.me?.mana ?? 0}/
                          {currentStep.board?.me?.max_mana ?? 0}
                        </span>
                        {currentStep.board?.me?.weapon && (
                          <span className="hs-hero-equip">
                            🗡 {currentStep.board.me.weapon.name_zh} (
                            {currentStep.board.me.weapon.atk}/
                            {currentStep.board.me.weapon.durability ??
                              currentStep.board.me.weapon.hp ??
                              0}
                            )
                          </span>
                        )}
                      </Space>
                      <Space size={10} style={{ fontSize: 11.5, color: 'var(--hs-text-muted)' }}>
                        <span>手牌 {currentStep.board?.me?.hand_count ?? 0}</span>
                        <span>牌库 {currentStep.board?.me?.deck_count ?? 0}</span>
                      </Space>
                    </div>

                    {/* Friendly Hand */}
                    <div className="hs-sample-hand-strip">
                      {(currentStep.board?.me?.hand || []).length > 0 ? (
                        currentStep.board!.me!.hand!.map((c) => (
                          <HandCardPill key={`${c.slot}-${c.entity_id || c.card_id}`} c={c} />
                        ))
                      ) : (
                        <Text type="secondary" style={{ fontSize: 11.5 }}>
                          无手牌快照
                        </Text>
                      )}
                    </div>

                    {/* Discover / Choice Options if active */}
                    {(currentStep.board?.choices || []).length > 0 && (
                      <div className="hs-sample-choices-bar">
                        <Text strong style={{ fontSize: 11.5 }}>
                          当前抉择/发现面板：
                        </Text>
                        <Space size={6} wrap>
                          {currentStep.board!.choices!.map((ch) => (
                            <Tag key={`${ch.slot}-${ch.card_id}`} color="processing" bordered={false}>
                              #{ch.slot} {ch.name_zh || ch.card_id}
                            </Tag>
                          ))}
                        </Space>
                      </div>
                    )}
                  </div>
                </div>

                {/* Full Turn Plan Line & Candidate Actions Comparison */}
                <div className="hs-sample-candidates-box">
                  {currentStep.plan_line && (
                    <div className="hs-sample-plan-line">
                      <Text type="secondary" style={{ fontSize: 11.5 }}>
                        规划路线 / 推理依据：
                      </Text>{' '}
                      <Text style={{ fontSize: 12 }}>{currentStep.plan_line}</Text>
                    </div>
                  )}
                  {currentStep.raw_instruction &&
                    currentStep.raw_instruction !== currentStep.action_text && (
                      <div className="hs-sample-plan-line">
                        <Text type="secondary" style={{ fontSize: 11.5 }}>
                          原始识别指令：
                        </Text>{' '}
                        <Text code style={{ fontSize: 11.5 }}>
                          {currentStep.raw_instruction}
                        </Text>
                      </div>
                    )}
                  {(currentStep.candidates || []).length > 0 && (
                    <div className="hs-sample-cand-list">
                      <Text strong style={{ fontSize: 12 }}>
                        根节点候选动作估值对比
                      </Text>
                      {currentStep.candidates!.map((cand, idx) => (
                        <div key={`${idx}-${cand.action}`} className="hs-sample-cand-row">
                          <span className="hs-cand-rank">#{idx + 1}</span>
                          <span className="hs-cand-act">{cand.action}</span>
                          {typeof cand.winrate === 'number' && (
                            <span className="hs-cand-wr">{cand.winrate.toFixed(1)}%</span>
                          )}
                        </div>
                      ))}
                    </div>
                  )}
                  {activeDetail.anomalies.length > 0 && (
                    <div className="hs-sample-anomaly-list">
                      <Text strong style={{ fontSize: 12, color: '#d97706' }}>
                        本局运行异常 / 执行阻断记录 ({activeDetail.anomalies.length})
                      </Text>
                      {activeDetail.anomalies.slice(0, 4).map((an, i) => (
                        <div key={i} className="hs-sample-anomaly-item">
                          [{formatPlayerRoundShort(an.turn)}] {an.detail}
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              </>
            ) : (
              <Empty description="暂无步骤快照" />
            )}
          </div>

          {/* Column 3: Zero-API Local AI Agent Handoff, Attribution & Training Closed-Loop */}
          <div className="hs-bezel hs-sample-col hs-sample-ai-col">
            <div className="hs-sample-col-head">
              <Space size={6}>
                <Sparkle size={15} weight="fill" style={{ color: 'var(--hs-accent)' }} />
                <Text strong style={{ fontSize: 13 }}>
                  AI Agent 辅助复盘与训练闭环
                </Text>
              </Space>
              <Tag bordered={false} color="success" style={{ margin: 0, fontSize: 11 }}>
                零 API · 全量脱敏
              </Tag>
            </div>

            <div className="hs-sample-ai-body">
              <div className="hs-sample-ai-section">
                <Text type="secondary" style={{ fontSize: 11.5 }}>
                  1. 选择复盘视角，生成完全脱敏的结构化盘面 Prompt 粘贴给本地 Claude Code / Codex：
                </Text>
                <Select
                  size="small"
                  style={{ width: '100%' }}
                  value={promptTemplate}
                  onChange={setPromptTemplate}
                  options={PROMPT_TEMPLATES}
                />
                <Space style={{ width: '100%' }} direction="vertical" size={6}>
                  <Button
                    type="primary"
                    block
                    icon={<Copy size={14} />}
                    loading={copyingPrompt}
                    onClick={() => void handleCopyAiPrompt()}
                  >
                    一键复制脱敏 AI 复盘 Prompt
                  </Button>
                  <Button
                    size="small"
                    block
                    icon={<FileArrowUp size={13} />}
                    onClick={() => setAnalysisModalOpen(true)}
                  >
                    粘贴导回 AI 复盘结论 (JSON)
                  </Button>
                </Space>
                {lastRedactionHits !== null && (
                  <Text type="secondary" style={{ fontSize: 11 }}>
                    隐私守护：本次导出已自动清洗 {lastRedactionHits} 处昵称/路径/私密卡组名。
                  </Text>
                )}
              </div>

              {activeDetail.analysis && (
                <div className="hs-sample-ai-conclusion">
                  <Text strong style={{ fontSize: 12 }}>
                    已关联 AI 复盘结论
                  </Text>
                  {activeDetail.analysis.root_cause && (
                    <div style={{ fontSize: 12, marginTop: 4 }}>
                      <strong>根因：</strong>
                      {String(activeDetail.analysis.root_cause)}
                    </div>
                  )}
                  {activeDetail.analysis.recommended_play && (
                    <div style={{ fontSize: 12, marginTop: 4 }}>
                      <strong>更优路线：</strong>
                      {String(activeDetail.analysis.recommended_play)}
                    </div>
                  )}
                </div>
              )}

              <div className="hs-sample-ai-section">
                <Text strong style={{ fontSize: 12 }}>
                  2. 问题归因与错题笔记
                </Text>
                <Select
                  size="small"
                  style={{ width: '100%' }}
                  value={editAttribution}
                  onChange={setEditAttribution}
                  options={ATTRIBUTION_OPTIONS}
                />
                <TextArea
                  rows={3}
                  placeholder="记录本局关键失误点、模拟器结算差异或留牌改进思路…"
                  value={editNotes}
                  onChange={(e) => setEditNotes(e.target.value)}
                  style={{ fontSize: 12 }}
                />
                <Button
                  size="small"
                  loading={savingNotes}
                  onClick={() => void handleSaveDetailNotes()}
                >
                  保存归因与笔记
                </Button>
              </div>

              <div className="hs-sample-ai-section hs-sample-train-bridge">
                <Space size={6}>
                  <Sword size={14} weight="duotone" style={{ color: 'var(--hs-emerald)' }} />
                  <Text strong style={{ fontSize: 12.5 }}>
                    3. 定向自博弈加练联动
                  </Text>
                </Space>
                <div style={{ fontSize: 11.5, color: 'var(--hs-text-secondary)' }}>
                  <div>
                    我方套牌：<strong>{activeDetail.my_deck_name || activeDetail.my_class_zh}</strong>
                    {activeDetail.my_deck_code ? '（已提取 30 张卡组码）' : '（将按职业匹配内置卡组）'}
                  </div>
                  <div style={{ marginTop: 3 }}>
                    对手原型：
                    <strong>
                      {activeDetail.opp_archetype || `${activeDetail.opp_class_zh} 未知原型`}
                    </strong>
                    {activeDetail.opp_deck_confidence > 0
                      ? `（匹配度 ${(activeDetail.opp_deck_confidence * 100).toFixed(0)}%）`
                      : ''}
                  </div>
                </div>
                <Button
                  type="primary"
                  size="small"
                  block
                  icon={<Lightning size={13} weight="fill" />}
                  loading={loadingHandoffId === activeDetail.match_id}
                  onClick={() => void handleTriggerTrainingHandoff(activeDetail.match_id)}
                >
                  带入「训练」创建定向加练任务
                </Button>
              </div>
            </div>
          </div>
        </div>
        )}

        {/* AI Conclusion Import Modal also usable from Detail View */}
        <Modal
          open={analysisModalOpen}
          onCancel={() => setAnalysisModalOpen(false)}
          onOk={() => void handleConfirmImportAnalysis()}
          confirmLoading={importingAnalysis}
          title="导入 AI Agent 复盘结论（JSON / analysis.jsonl）"
          okText="导入并关联"
          cancelText="取消"
        >
          <Space direction="vertical" size={10} style={{ width: '100%' }}>
            <Text type="secondary" style={{ fontSize: 12 }}>
              将 Claude Code / Codex 回复末尾的结构化 JSON 代码块（或批量复盘产出的{' '}
              <code>analysis.jsonl</code> 内容）粘贴至下方，系统会自动更新归因标签、错题基准状态与笔记：
            </Text>
            <TextArea
              rows={7}
              value={analysisText}
              onChange={(e) => setAnalysisText(e.target.value)}
              placeholder={`{\n  "match_id": "${activeDetail.match_id}",\n  "attribution": "strategy_value",\n  "add_to_benchmark": true,\n  "root_cause": "T6 错失法术直伤斩杀，优先解场导致丧失先手",\n  "recommended_play": "先打直伤压血线并保留场面频率"\n}`}
              style={{ fontFamily: 'var(--hs-font-mono, monospace)', fontSize: 12 }}
            />
          </Space>
        </Modal>
      </div>
    );
  }

  // =========================================================================
  // VIEW B: Sample & Hard-Case Library Overview, Batch Export & Filter Table
  // =========================================================================
  const quotaPct =
    stats && stats.max_total_mb > 0
      ? Math.min(100, Math.round((stats.total_mb / stats.max_total_mb) * 100))
      : 0;

  return (
    <div className="hs-sample-library-root">
      {/* Top KPI & Memory/Disk Ring-Quota Bar */}
      <div className="hs-bezel hs-sample-kpi-bar">
        <div className="hs-sample-kpi-metrics">
          <div className="hs-sample-kpi-item">
            <span className="hs-kpi-lbl">已归档对局样本</span>
            <span className="hs-kpi-val">{stats?.total_matches ?? 0}</span>
          </div>
          <div className="hs-sample-kpi-item">
            <span className="hs-kpi-lbl">高频错题 / 异常局</span>
            <span className="hs-kpi-val is-warn">{stats?.hard_case_matches ?? 0}</span>
          </div>
          <div className="hs-sample-kpi-item">
            <span className="hs-kpi-lbl">★ 收藏防淘汰</span>
            <span className="hs-kpi-val">{stats?.starred_matches ?? 0}</span>
          </div>
          <div className="hs-sample-kpi-item">
            <span className="hs-kpi-lbl">实战错题基准集</span>
            <span className="hs-kpi-val is-accent">{stats?.benchmark_matches ?? 0}</span>
          </div>
          <div className="hs-sample-kpi-item hs-sample-quota-pill">
            <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
              <ShieldCheck size={14} weight="fill" style={{ color: 'var(--hs-emerald)' }} />
              <span className="hs-kpi-lbl">
                零内存驻留 · 滚动磁盘占用 {stats?.total_mb?.toFixed(1) ?? '0.0'} /{' '}
                {stats?.max_total_mb ?? 250} MB ({quotaPct}%)
              </span>
              {stats?.active_recording && (
                <Tag bordered={false} color="processing" style={{ margin: 0, fontSize: 10.5 }}>
                  旁路流式录制中
                </Tag>
              )}
            </div>
            <Text type="secondary" style={{ fontSize: 11 }}>
              HearthPilot / 炉石盒子(DOM+OCR) / 自定义策略统一旁路落盘，超出{' '}
              {stats?.max_unstarred_matches ?? 500} 局自动淘汰最早非收藏样本
            </Text>
          </div>
        </div>

        <Space size={8} wrap>
          <Button
            size="small"
            icon={<FileArrowUp size={14} />}
            onClick={() => setImportLogModalOpen(true)}
          >
            导入 Power.log 回放
          </Button>
          <Button
            size="small"
            icon={<Sword size={14} />}
            onClick={() => {
              setBenchmarkResult(null);
              void loadBenchmarkStrategyOptions();
              setBenchmarkModalOpen(true);
            }}
          >
            错题基准回归 ({stats?.benchmark_matches ?? 0})
          </Button>
          <Button
            size="small"
            icon={<Sparkle size={14} />}
            onClick={() => setAnalysisModalOpen(true)}
          >
            导入 AI 复盘结论
          </Button>
          <Tooltip title="配置样本库自动滚动淘汰局数与磁盘容量上限">
            <Button
              size="small"
              icon={<Sliders size={14} />}
              onClick={() => setQuotaModalOpen(true)}
            >
              防膨胀配额
            </Button>
          </Tooltip>
          <Button
            size="small"
            icon={<ArrowsClockwise size={14} />}
            loading={loading}
            onClick={() => void fetchList(page)}
          />
        </Space>
      </div>

      {/* Multi-Dimensional Filter Bar */}
      <div className="hs-bezel hs-sample-filter-bar">
        <div className="hs-sample-filter-row">
          <Space size={6} wrap>
            {(
              [
                { key: 'all', label: '全部样本' },
                { key: 'hard', label: '高频错题 (ΔV≥15% / 负局 / 异常)' },
                { key: 'starred', label: '★ 已收藏' },
                { key: 'benchmark', label: '实战错题基准集' },
              ] as const
            ).map((tab) => (
              <button
                key={tab.key}
                type="button"
                className={`hs-mode-chip ${quickView === tab.key ? 'is-selected' : ''}`}
                onClick={() => {
                  setQuickView(tab.key);
                  setPage(1);
                }}
              >
                {tab.label}
              </button>
            ))}
          </Space>

          <Space size={8} wrap>
            <Select
              size="small"
              style={{ width: 148 }}
              value={channelFilter}
              onChange={(v) => {
                setChannelFilter(v);
                setPage(1);
              }}
              options={[
                { value: 'all', label: '全部采集通道' },
                { value: 'hearthpilot', label: 'HearthPilot 神经搜索' },
                { value: 'hsbox', label: '炉石盒子 (DOM/OCR)' },
                { value: 'sdk', label: '自定义 / 内置规则' },
                { value: 'offline_import', label: 'Power.log 离线导入' },
              ]}
            />
            <Select
              size="small"
              style={{ width: 122 }}
              value={resultFilter}
              onChange={(v) => {
                setResultFilter(v);
                setPage(1);
              }}
              options={[
                { value: 'all', label: '全部胜负' },
                { value: 'WON', label: '仅看胜局' },
                { value: 'LOST', label: '仅看负局' },
                { value: 'CONCEDED', label: '早停 / 投降' },
                { value: 'INCOMPLETE', label: '未完结样本' },
              ]}
            />
            <Select
              size="small"
              style={{ width: 124 }}
              value={myClassFilter}
              onChange={(v) => {
                setMyClassFilter(v);
                setPage(1);
              }}
              options={[
                { value: 'all', label: '全部我方职业' },
                ...HS_CLASSES.map((c) => ({ value: c.code, label: c.name })),
              ]}
            />
            <Select
              size="small"
              style={{ width: 168 }}
              value={attributionFilter}
              onChange={(v) => {
                setAttributionFilter(v);
                setPage(1);
              }}
              options={[
                { value: 'all', label: '全部问题归因' },
                ...ATTRIBUTION_OPTIONS.filter((o) => o.value !== ''),
              ]}
            />
            <Input
              size="small"
              allowClear
              style={{ width: 165 }}
              prefix={<Funnel size={12} />}
              placeholder="按卡牌名/ID过滤…"
              value={cardQuery}
              onChange={(e) => {
                setCardQuery(e.target.value);
                setPage(1);
              }}
            />
            <Input
              size="small"
              allowClear
              style={{ width: 175 }}
              prefix={<MagnifyingGlass size={12} />}
              placeholder="搜索卡组/原型/笔记…"
              value={searchQuery}
              onChange={(e) => {
                setSearchQuery(e.target.value);
                setPage(1);
              }}
            />
          </Space>
        </div>

        {/* Batch Multi-Select & Redacted Export Bar */}
        <div className="hs-sample-batch-row">
          <Space size={12} wrap>
            <Checkbox
              checked={allPageSelected}
              indeterminate={somePageSelected}
              onChange={(e) => toggleSelectAllPage(e.target.checked)}
            >
              <Text style={{ fontSize: 12.5 }}>全选本页 ({items.length})</Text>
            </Checkbox>
            {selectedIds.length > 0 && (
              <>
                <Tag bordered={false} color="processing" style={{ margin: 0 }}>
                  已选中 {selectedIds.length} 局样本
                </Tag>
                <Button size="small" type="link" onClick={() => setSelectedIds([])} style={{ padding: 0 }}>
                  清空选择
                </Button>
              </>
            )}
          </Space>

          <Space size={8} wrap>
            <Tooltip title="自动清洗战网昵称(BattleTag)、玩家名、本机路径、私密卡组标题与凭证后打包为 .zip">
              <Button
                type="primary"
                size="small"
                icon={<DownloadSimple size={14} />}
                disabled={selectedIds.length === 0}
                loading={exportingZip}
                onClick={() => void handleExportZip(selectedIds)}
              >
                批量导出脱敏样本包 (.zip)
                {selectedIds.length > 0 ? ` (${selectedIds.length})` : ''}
              </Button>
            </Tooltip>
            <Popconfirm
              title={`确认删除选中的 ${selectedIds.length} 局样本？（已收藏或错题基准样本将自动保留）`}
              okText="确认清理"
              cancelText="取消"
              disabled={selectedIds.length === 0}
              onConfirm={() => void handleBatchDelete()}
            >
              <Button
                size="small"
                danger
                icon={<Trash size={13} />}
                disabled={selectedIds.length === 0}
                loading={deletingBatch}
              >
                批量清理
              </Button>
            </Popconfirm>
            <Button
              size="small"
              danger
              type="primary"
              ghost
              icon={<Trash size={13} />}
              disabled={(stats?.total_matches ?? items.length) === 0}
              loading={clearingAll}
              onClick={() => {
                setClearIncludeProtected(false);
                setClearAllModalOpen(true);
              }}
            >
              清理全部记录
            </Button>
          </Space>
        </div>
      </div>

      {/* Sample Table / Cards List */}
      <div className="hs-bezel hs-sample-list-box">
        <Spin spinning={loading || loadingDetail}>
          {items.length === 0 ? (
            <div style={{ padding: '42px 20px', textAlign: 'center' }}>
              <Empty
                description={
                  <Space direction="vertical" size={6}>
                    <Text>当前筛选条件下暂无对局样本</Text>
                    <Text type="secondary" style={{ fontSize: 12 }}>
                      无论是运行 HearthPilot、炉石盒子参考源、自定义 SDK 策略，还是只读推荐悬浮窗，每局决策轨迹都会自动流式旁路落盘；也可直接点击右上角「导入 Power.log 回放」回溯历史对局。
                    </Text>
                  </Space>
                }
              />
            </div>
          ) : (
            <div className="hs-sample-rows">
              {items.map((item) => {
                const checked = selectedIds.includes(item.match_id);
                const ch = CHANNEL_BADGES[item.channel] || {
                  label: item.channel_label || item.channel,
                  color: 'default',
                };
                const res = RESULT_BADGES[item.result] || RESULT_BADGES.UNKNOWN;
                const severeDrop = item.max_winrate_drop >= 15;

                return (
                  <div
                    key={item.match_id}
                    className={`hs-sample-row ${checked ? 'is-checked' : ''}`}
                  >
                    <div
                      className="hs-sample-row-check"
                      onClick={(e) => e.stopPropagation()}
                    >
                      <Checkbox
                        checked={checked}
                        onChange={(e) => toggleSelectOne(item.match_id, e.target.checked)}
                      />
                      <button
                        type="button"
                        className={`hs-star-btn ${item.starred ? 'is-starred' : ''}`}
                        title={item.starred ? '取消收藏' : '收藏保护（免于自动滚动淘汰）'}
                        onClick={() =>
                          void handleToggleAnnotation(item, { starred: !item.starred })
                        }
                      >
                        <Star size={15} weight={item.starred ? 'fill' : 'regular'} />
                      </button>
                    </div>

                    <div
                      className="hs-sample-row-main"
                      onClick={() => void openSampleDetail(item.match_id)}
                    >
                      <div className="hs-sample-row-line1">
                        <Tag bordered={false} color={res.color} style={{ margin: 0, fontWeight: 700 }}>
                          {res.label}
                        </Tag>
                        <Tag bordered={false} color={ch.color} style={{ margin: 0 }}>
                          {item.channel_label || ch.label}
                        </Tag>
                        {item.source_mode === 'readonly' && (
                          <Tag bordered={false} style={{ margin: 0, fontSize: 11 }}>
                            人工打牌 · 只读旁路
                          </Tag>
                        )}
                        <Text strong style={{ fontSize: 13.5 }}>
                          {item.my_class_zh}
                          {item.my_deck_name ? ` · ${item.my_deck_name}` : ''}
                          <span style={{ opacity: 0.5, margin: '0 6px' }}>vs</span>
                          {item.opp_class_zh}
                          {item.opp_archetype ? ` · ${item.opp_archetype}` : ''}
                        </Text>
                        {item.in_benchmark && (
                          <Tag bordered={false} color="cyan" style={{ margin: 0, fontSize: 11 }}>
                            错题基准
                          </Tag>
                        )}
                        {item.attribution && (
                          <Tag bordered={false} color="geekblue" style={{ margin: 0, fontSize: 11 }}>
                            {item.attribution_label}
                          </Tag>
                        )}
                      </div>

                      <div className="hs-sample-row-line2">
                        <span>{dayjs.unix(item.created_at).format('YYYY-MM-DD HH:mm')}</span>
                        <span>·</span>
                        <span>
                          {toPlayerRoundCount(item.turns)} 回合 / {item.steps_count} 步
                        </span>
                        {item.model_name && (
                          <>
                            <span>·</span>
                            <span>引擎/模型：{item.model_name}</span>
                          </>
                        )}
                        {item.max_winrate_drop > 0 && (
                          <>
                            <span>·</span>
                            <span
                              style={{
                                color: severeDrop ? 'var(--hs-danger)' : 'var(--hs-warning)',
                                fontWeight: severeDrop ? 700 : 500,
                              }}
                            >
                              最大胜率滑坡 -{item.max_winrate_drop.toFixed(1)}% (T
                              {item.max_drop_turn})
                            </span>
                          </>
                        )}
                        {item.anomaly_count > 0 && (
                          <>
                            <span>·</span>
                            <span style={{ color: 'var(--hs-warning)' }}>
                              <Warning size={12} style={{ verticalAlign: -1, marginRight: 2 }} />
                              异常×{item.anomaly_count}
                            </span>
                          </>
                        )}
                        <span>·</span>
                        <span>{formatBytesHuman(item.disk_bytes)}</span>
                      </div>
                    </div>

                    <div className="hs-sample-row-actions">
                      <Button
                        size="small"
                        onClick={() => void openSampleDetail(item.match_id)}
                      >
                        深度复盘
                      </Button>
                      <Tooltip title="提取我方套牌与推断的对手原型卡组，一键带入「训练」开展定向自博弈加练">
                        <Button
                          size="small"
                          type="primary"
                          ghost
                          icon={<Brain size={13} />}
                          loading={loadingHandoffId === item.match_id}
                          onClick={() => void handleTriggerTrainingHandoff(item.match_id)}
                        >
                          定向加练
                        </Button>
                      </Tooltip>
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </Spin>

        {/* Simple Pagination Footer */}
        {total > pageSize && (
          <div className="hs-sample-pagination">
            <Text type="secondary" style={{ fontSize: 12 }}>
              共 {total} 局样本 · 第 {page} / {Math.max(1, Math.ceil(total / pageSize))} 页
            </Text>
            <Space size={8}>
              <Button
                size="small"
                disabled={page <= 1}
                onClick={() => setPage((p) => Math.max(1, p - 1))}
              >
                上一页
              </Button>
              <Button
                size="small"
                disabled={page * pageSize >= total}
                onClick={() => setPage((p) => p + 1)}
              >
                下一页
              </Button>
            </Space>
          </div>
        )}
      </div>

      {/* Modal 1: Quota & Bounded-Disk Settings */}
      <Modal
        open={quotaModalOpen}
        onCancel={() => setQuotaModalOpen(false)}
        onOk={() => void handleSaveQuota()}
        confirmLoading={savingQuota}
        title="样本库防内存/磁盘膨胀配额设置"
        okText="保存并立即执行配额"
        cancelText="取消"
      >
        <Space direction="vertical" size={14} style={{ width: '100%' }}>
          <Text type="secondary" style={{ fontSize: 12.5 }}>
            样本库采用<strong>单步流式磁盘写入 + Zstandard 压缩封包 + SQLite WAL 索引</strong>架构，运行时内存中绝不驻留历史步骤列表。当非收藏样本超过以下任一阈值时，会自动按时间淘汰最早的普通样本（已点亮 ★ 收藏或加入「错题基准集」的样本永久受保护）：
          </Text>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
            <Text>非收藏普通样本保留上限（局）</Text>
            <InputNumber
              min={20}
              max={5000}
              step={50}
              value={quotaMaxMatches}
              onChange={(v) => setQuotaMaxMatches(Number(v || 500))}
            />
          </div>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
            <Text>样本库磁盘总容量上限（MB）</Text>
            <InputNumber
              min={20}
              max={10240}
              step={50}
              value={quotaMaxMb}
              onChange={(v) => setQuotaMaxMb(Number(v || 250))}
            />
          </div>
        </Space>
      </Modal>

      {/* Modal 2: Offline Power.log Streaming Import */}
      <Modal
        open={importLogModalOpen}
        onCancel={() => setImportLogModalOpen(false)}
        onOk={() => void handleConfirmImportPowerLog()}
        confirmLoading={importingLog}
        title="离线导入炉石 Power.log 历史对局回放"
        okText="流式解析并导入"
        cancelText="取消"
      >
        <Space direction="vertical" size={12} style={{ width: '100%' }}>
          <Text type="secondary" style={{ fontSize: 12 }}>
            采用 256 KB 分块流式扫描，即使数百 MB 的 <code>Power.log</code> 也能以极低恒定内存还原每步出牌前盘面快照、推断对手 30 张原型卡组，并按 SHA-1 自动去重：
          </Text>
          <div>
            <Text style={{ fontSize: 12.5 }}>Power.log 文件路径（留空则自动读取客户端已配置的最新炉石日志目录）</Text>
            <Space.Compact style={{ width: '100%', marginTop: 6 }}>
              <Input
                placeholder="留空自动扫描最新 Power.log，或选择任意历史日志文件…"
                value={importLogPath}
                onChange={(e) => setImportLogPath(e.target.value)}
              />
              <Button onClick={() => void handlePickPowerLogFile()}>浏览文件</Button>
            </Space.Compact>
          </div>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
            <Text style={{ fontSize: 12.5 }}>最多提取最近几局对战</Text>
            <InputNumber
              min={1}
              max={60}
              value={importMaxGames}
              onChange={(v) => setImportMaxGames(Number(v || 15))}
            />
          </div>
          <div>
            <Text style={{ fontSize: 12.5 }}>可选：附带本地规则策略同步评分对比</Text>
            <Select
              style={{ width: '100%', marginTop: 6 }}
              value={importEvalStrategy}
              onChange={setImportEvalStrategy}
              options={[
                { value: '', label: '仅还原真实操作轨迹（最快）' },
                { value: 'rule:tempo', label: '附带「内置规则 · 节奏中速」盘面评分对比' },
                { value: 'rule:aggro', label: '附带「内置规则 · 快攻抢血」盘面评分对比' },
                { value: 'rule:control', label: '附带「内置规则 · 控制解场」盘面评分对比' },
              ]}
            />
          </div>
        </Space>
      </Modal>

      {/* Modal 3: Import AI Agent analysis.jsonl */}
      <Modal
        open={analysisModalOpen}
        onCancel={() => setAnalysisModalOpen(false)}
        onOk={() => void handleConfirmImportAnalysis()}
        confirmLoading={importingAnalysis}
        title="批量导入 AI Agent 复盘结论（JSON / analysis.jsonl）"
        okText="导入归因结论"
        cancelText="取消"
      >
        <Space direction="vertical" size={10} style={{ width: '100%' }}>
          <Text type="secondary" style={{ fontSize: 12 }}>
            将脱敏样本包交给本地 Claude Code / Codex 分析后，把其生成的 JSON 或多行{' '}
            <code>analysis.jsonl</code> 粘贴到下方即可自动回填问题归因与错题基准集标记：
          </Text>
          <TextArea
            rows={7}
            value={analysisText}
            onChange={(e) => setAnalysisText(e.target.value)}
            placeholder={`{"match_id": "m_20261223_...", "attribution": "strategy_value", "add_to_benchmark": true, "root_cause": "T7 错失直伤斩杀", "recommended_play": "优先走脸施压"}`}
            style={{ fontFamily: 'var(--hs-font-mono, monospace)', fontSize: 12 }}
          />
        </Space>
      </Modal>

      {/* Modal 4: Hard-Case Benchmark Regression Check */}
      <Modal
        open={benchmarkModalOpen}
        onCancel={() => setBenchmarkModalOpen(false)}
        footer={[
          <Button key="close" onClick={() => setBenchmarkModalOpen(false)}>
            关闭
          </Button>,
          <Button
            key="run"
            type="primary"
            icon={<CheckSquare size={14} />}
            loading={runningBenchmark}
            onClick={() => void handleRunBenchmark()}
          >
            执行错题集回归检验
          </Button>,
        ]}
        width={720}
        title="实战错题基准集（Hard-Case Benchmark）策略回归检验"
      >
        <Space direction="vertical" size={12} style={{ width: '100%' }}>
          <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
            <Text type="secondary" style={{ fontSize: 12 }}>
              提取「实战错题基准集」中每局最大胜率滑坡处的关键盘面快照，交由目标策略或 HearthPilot 模型重新推理，并可选并排对照基线策略：
            </Text>
            <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap', alignItems: 'center' }}>
              <Space size={6}>
                <Text style={{ fontSize: 12 }}>待测策略</Text>
                <Select
                  size="small"
                  style={{ width: 220 }}
                  value={benchmarkStrategy}
                  onChange={setBenchmarkStrategy}
                  options={benchmarkOptions}
                />
              </Space>
              <Space size={6}>
                <Text style={{ fontSize: 12 }} type="secondary">
                  对照基线（可选）
                </Text>
                <Select
                  size="small"
                  allowClear
                  placeholder="不设对照基线"
                  style={{ width: 220 }}
                  value={benchmarkBaseline || undefined}
                  onChange={(val) => setBenchmarkBaseline(val || '')}
                  options={benchmarkOptions}
                />
              </Space>
            </div>
          </div>

          {benchmarkResult && (
            <div className="hs-sample-bench-result">
              <Space size={10} wrap style={{ marginBottom: 8 }}>
                <Tag bordered={false} color="processing">
                  测试错题数：{benchmarkResult.total_cases ?? 0}
                </Tag>
                <Tag bordered={false} color="success">
                  给出新改进路线：{benchmarkResult.changed_count ?? 0} 局
                </Tag>
                <Tag bordered={false}>
                  维持原记录动作：{benchmarkResult.same_count ?? 0} 局
                </Tag>
                {typeof benchmarkResult.same_as_baseline_count === 'number' && (
                  <Tag bordered={false} color="purple">
                    与基线动作一致：{benchmarkResult.same_as_baseline_count}/{benchmarkResult.total_cases ?? 0}
                  </Tag>
                )}
                {typeof benchmarkResult.avg_latency_ms === 'number' && (
                  <Tag bordered={false}>
                    均耗时：{benchmarkResult.avg_latency_ms}ms
                  </Tag>
                )}
              </Space>
              <div className="hs-sample-bench-scroll">
                {(benchmarkResult.cases || []).map((c) => (
                  <div key={c.match_id} className="hs-sample-bench-case">
                    <div style={{ display: 'flex', justifyContent: 'space-between' }}>
                      <Text strong style={{ fontSize: 12.5 }}>
                        {c.matchup} · {formatPlayerRoundShort(c.turn)} (第 {c.step_index} 步)
                      </Text>
                      <Tag
                        bordered={false}
                        color={c.changed_from_blunder ? 'success' : 'default'}
                        style={{ margin: 0, fontSize: 11 }}
                      >
                        {c.changed_from_blunder ? '动作已更新' : '与原记录一致'} ({c.latency_ms}ms)
                      </Tag>
                    </div>
                    <div style={{ fontSize: 12, marginTop: 4 }}>
                      <span style={{ color: 'var(--hs-text-muted)' }}>原记录动作：</span>
                      <span>{c.recorded_action || '无'}</span>
                      <span style={{ margin: '0 8px', opacity: 0.4 }}>→</span>
                      <span style={{ color: 'var(--hs-accent)', fontWeight: 600 }}>
                        待测建议：{c.benchmark_action}
                        {c.benchmark_winrate != null ? ` (${c.benchmark_winrate.toFixed(1)}%)` : ''}
                      </span>
                      {c.baseline_action && (
                        <>
                          <span style={{ margin: '0 8px', opacity: 0.4 }}>｜</span>
                          <span style={{ color: 'var(--hs-text-muted)' }}>
                            基线：{c.baseline_action}
                            {c.baseline_winrate != null ? ` (${c.baseline_winrate.toFixed(1)}%)` : ''}
                          </span>
                        </>
                      )}
                    </div>
                  </div>
                ))}
              </div>
            </div>
          )}
        </Space>
      </Modal>

      {/* Clear All Recorded Matches Modal */}
      <Modal
        title="清理全部录制记录"
        open={clearAllModalOpen}
        onCancel={() => !clearingAll && setClearAllModalOpen(false)}
        okText={clearIncludeProtected ? '彻底清空全部' : '确认清理普通记录'}
        okButtonProps={{ danger: true, loading: clearingAll }}
        cancelText="取消"
        onOk={() => void handleClearAllSamples()}
        destroyOnClose
      >
        <Space direction="vertical" size={12} style={{ width: '100%', paddingTop: 4 }}>
          <Alert
            type="warning"
            showIcon
            message={`当前共归档 ${stats?.total_matches ?? 0} 局录制样本（占用 ${stats?.total_mb?.toFixed(1) ?? '0.0'} MB）`}
            description="清理操作会同步删除本地磁盘上的对局轨迹包（.jsonl.zst）与索引记录，删除后无法恢复。"
          />
          <Checkbox
            checked={clearIncludeProtected}
            onChange={(e) => setClearIncludeProtected(e.target.checked)}
          >
            同时清理已收藏（★ {stats?.starred_matches ?? 0} 局）与错题基准集（{stats?.benchmark_matches ?? 0} 局）样本
          </Checkbox>
        </Space>
      </Modal>
    </div>
  );
};
