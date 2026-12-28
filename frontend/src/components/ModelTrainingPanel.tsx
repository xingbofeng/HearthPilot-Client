import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Alert,
  App as AntdApp,
  Button,
  Checkbox,
  Col,
  Collapse,
  Divider,
  Dropdown,
  Empty,
  Input,
  InputNumber,
  Modal,
  Popconfirm,
  Progress,
  Row,
  Segmented,
  Select,
  Space,
  Switch,
  Tag,
  Tooltip,
  Typography,
} from 'antd';
import type { MenuProps } from 'antd';
import {
  ArrowLeft,
  ArrowsLeftRight,
  Brain,
  ChartBar,
  CheckCircle,
  Clock,
  Copy,
  Cpu,
  Cube,
  DownloadSimple,
  DotsThreeVertical,
  Eye,
  FloppyDisk,
  FolderOpen,
  Lightning,
  Pause,
  PencilSimple,
  Play,
  Plus,
  Sliders,
  Sparkle,
  Stop,
  Sword,
  TerminalWindow,
  Trash,
  UploadSimple,
  Warning,
} from '@phosphor-icons/react';
import dayjs from 'dayjs';
import { api } from '../api';
import { useLogTail } from '../useLogTail';
import { DeckCardRowItem } from './DeckCardRowItem';
import { CudaInstallProgress } from './CudaInstallProgress';
import { useListPagination } from './ListPagination';
import { EvaluationReportDetails, TrainingLearningCurvePanel } from './EvaluationInsights';
import { EvaluationJobsListView, TrainingJobsListView } from './TrainingTaskLists';
import { SampleLibraryPanel } from './SampleLibraryPanel';
import { OfficialWeightsCard } from './OfficialWeightsCard';
import type {
  BuiltinDeckItem,
  DecodedDeckDetail,
  DeckValidationResponse,
  EvaluationJobStatus,
  EvaluationJobSummary,
  ManagedModelItem,
  OfficialBundleStatus,
  PairedEvaluationReport,
  SampleTrainingHandoff,
  TrainingEnvironmentOverview,
  TrainingCudaUpgradeStatus,
  TrainingJobStatus,
  TrainingJobSummary,
  TrainingLogLine,
  TrainingCurveRound,
  TrainingLearningCurve,
  TrainingOverviewResponse,
  TrainingPlanRecommendation,
} from '../types';

const { Text, Title } = Typography;

export type TrainingSubTab = 'train' | 'eval' | 'models' | 'samples';

interface ModelTrainingPanelProps {
  subTab: TrainingSubTab;
  onChangeSubTab: (tab: TrainingSubTab) => void;
  onRefreshStatus: () => Promise<void>;
  onRefreshPilot: () => Promise<void>;
  pendingSampleHandoff?: SampleTrainingHandoff | null;
  onConsumePendingSampleHandoff?: () => void;
}

const DRAFT_STORAGE_KEY = 'hs_mac_pilot_training_draft_v1';
const IMPORT_TRIGGER_VALUE = '__IMPORT_NEW_WEIGHT__';
const ALL_BUILTIN_VALUE = '__ALL_POOL__';
const ALLOWED_GAMES_PER_ROUND = [2, 4, 8, 16, 24, 32];
const VISIBLE_TRAINING_LOGS = 300;

const SAMPLE_CUSTOM_DECK = `### 打脸法 (示例)
AAECAf0EAsv+BtuXB6yIB9uXB4KYB+6NBw2xoAbCvgaBvwaFvwbw5QaG5ga05gab5gbX8wbHhwf0kQfOmAcAAA==`;

interface PersistedTrainingDraft {
  budgetMinutes: number;
  mode: 'online' | 'offline';
  rolloutDir: string;
  manualPlan: boolean;
  gamesPerRound: number;
  rounds: number;
  startModelId: string;
  customModelName: string;
  deckSource: 'builtin' | 'custom';
  builtinTarget: string;
  customDeckName: string;
  customDeckCode: string;
  opponentMode: 'auto' | 'builtin' | 'paste';
  opponentBuiltinNames: string[];
  opponentPasteCodes: string;
}

function loadSavedDraft(): Partial<PersistedTrainingDraft> {
  if (typeof window === 'undefined') return {};
  try {
    const raw = sessionStorage.getItem(DRAFT_STORAGE_KEY);
    if (!raw) return {};
    const parsed = JSON.parse(raw);
    return parsed && typeof parsed === 'object' ? (parsed as Partial<PersistedTrainingDraft>) : {};
  } catch {
    return {};
  }
}

function formatDurationHuman(sec: number): string {
  if (!sec || sec <= 0) return '00:00';
  const total = Math.max(0, Math.floor(sec));
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  if (h > 0) {
    return `${h}小时${String(m).padStart(2, '0')}分`;
  }
  return `${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`;
}

function sourceTagColor(source: string): string {
  if (source === 'official') return 'processing';
  if (source === 'trained') return 'success';
  if (source === 'restored') return 'cyan';
  if (source === 'portable') return 'magenta';
  if (source === 'imported') return 'purple';
  return 'default';
}

function logTagColor(tag: string): string {
  switch (tag) {
    case '错误':
      return '#ef4444';
    case '停止':
      return '#f59e0b';
    case '完成':
    case '保存':
      return 'var(--hs-emerald)';
    case '训练':
    case '模拟':
    case '读取':
      return 'var(--hs-accent)';
    default:
      return 'var(--hs-text-secondary)';
  }
}

export const ModelTrainingPanel: React.FC<ModelTrainingPanelProps> = ({
  subTab,
  onChangeSubTab,
  onRefreshStatus,
  onRefreshPilot,
  pendingSampleHandoff,
  onConsumePendingSampleHandoff,
}) => {
  const { message } = AntdApp.useApp();
  const initialDraft = useMemo(() => loadSavedDraft(), []);

  // Overview data from backend
  const [loadingOverview, setLoadingOverview] = useState<boolean>(true);
  const [envOverview, setEnvOverview] = useState<TrainingEnvironmentOverview | null>(null);
  const hw = envOverview?.hardware;
  const [builtinDecks, setBuiltinDecks] = useState<BuiltinDeckItem[]>([]);
  const [models, setModels] = useState<ManagedModelItem[]>([]);
  const [officialBundle, setOfficialBundle] = useState<OfficialBundleStatus | null>(null);
  const { rows: pageModels, pagination: modelPagination, showIndex: showModelIndex } = useListPagination(models);
  const [trainingJobs, setTrainingJobs] = useState<TrainingJobSummary[]>([]);
  const [evalJobs, setEvalJobs] = useState<EvaluationJobSummary[]>([]);
  const [loadingJobs, setLoadingJobs] = useState<boolean>(true);
  const jobsFetchSeqRef = useRef<number>(0);
  const planRequestKeyRef = useRef<string>('30:online:0:0:0:0');
  const lastResolvedPlanKeyRef = useRef<string>('');
  const [trainView, setTrainView] = useState<'list' | 'detail'>('list');
  const [evalView, setEvalView] = useState<'list' | 'detail'>('list');
  const [sampleTotalCount, setSampleTotalCount] = useState<number>(0);

  useEffect(() => {
    api.getSampleStats().then((res) => {
      if (res.ok && res.stats) setSampleTotalCount(res.stats.total_matches || 0);
    }).catch(() => {});
  }, [subTab]);
  const [selectedEvalReport, setSelectedEvalReport] = useState<PairedEvaluationReport | null>(null);
  const [historyLogModal, setHistoryLogModal] = useState<{
    open: boolean;
    title: string;
    runId: string;
    loading: boolean;
    lines: TrainingLogLine[];
  }>({ open: false, title: '', runId: '', loading: false, lines: [] });
  const [training, setTraining] = useState<TrainingJobStatus | null>(null);
  const [evaluation, setEvaluation] = useState<EvaluationJobStatus | null>(null);

  // ---------------- Tab 1: Training Form State ----------------
  const [budgetMinutes, setBudgetMinutes] = useState<number>(initialDraft.budgetMinutes ?? 30);
  const [mode, setMode] = useState<'online' | 'offline'>(initialDraft.mode ?? 'online');
  const [rolloutDir, setRolloutDir] = useState<string>(initialDraft.rolloutDir ?? '');
  const [manualPlan, setManualPlan] = useState<boolean>(initialDraft.manualPlan ?? false);
  const [gamesPerRound, setGamesPerRound] = useState<number>(initialDraft.gamesPerRound ?? 16);
  const [rounds, setRounds] = useState<number>(initialDraft.rounds ?? 3);
  const [startModelId, setStartModelId] = useState<string>(initialDraft.startModelId ?? '');
  const [customModelName, setCustomModelName] = useState<string>(initialDraft.customModelName ?? '');

  const [deckSource, setDeckSource] = useState<'builtin' | 'custom'>(
    initialDraft.deckSource ?? 'builtin'
  );
  const [builtinTarget, setBuiltinTarget] = useState<string>(
    initialDraft.builtinTarget ?? ALL_BUILTIN_VALUE
  );
  const [customDeckName, setCustomDeckName] = useState<string>(initialDraft.customDeckName ?? '');
  const [customDeckCode, setCustomDeckCode] = useState<string>(initialDraft.customDeckCode ?? '');
  const [autoEvalAndBind, setAutoEvalAndBind] = useState<boolean>(true);
  const [bindDeckModalModel, setBindDeckModalModel] = useState<ManagedModelItem | null>(null);
  const [bindDeckCodeInput, setBindDeckCodeInput] = useState<string>('');
  const [bindDeckNameInput, setBindDeckNameInput] = useState<string>('');
  const [bindingDeckBusy, setBindingDeckBusy] = useState<boolean>(false);
  const [primaryValidation, setPrimaryValidation] = useState<DeckValidationResponse | null>(null);
  const [validatedPrimaryKey, setValidatedPrimaryKey] = useState<string>('');
  const [validatingPrimary, setValidatingPrimary] = useState<boolean>(false);

  const [opponentMode, setOpponentMode] = useState<'auto' | 'builtin' | 'paste'>(
    initialDraft.opponentMode ?? 'auto'
  );
  const [opponentBuiltinNames, setOpponentBuiltinNames] = useState<string[]>(
    initialDraft.opponentBuiltinNames ?? []
  );
  const [opponentPasteCodes, setOpponentPasteCodes] = useState<string>(
    initialDraft.opponentPasteCodes ?? ''
  );
  const [opponentValidation, setOpponentValidation] = useState<DeckValidationResponse | null>(null);
  const [validatedOpponentKey, setValidatedOpponentKey] = useState<string>('');
  const [validatingOpponent, setValidatingOpponent] = useState<boolean>(false);

  const [plan, setPlan] = useState<TrainingPlanRecommendation | null>(null);
  const [startingTrain, setStartingTrain] = useState<boolean>(false);
  const [pausingTrain, setPausingTrain] = useState<boolean>(false);
  const [resumingTrain, setResumingTrain] = useState<boolean>(false);
  const [stoppingTrain, setStoppingTrain] = useState<boolean>(false);
  const [cudaUpgrade, setCudaUpgrade] = useState<TrainingCudaUpgradeStatus | null>(null);
  const [startingCudaUpgrade, setStartingCudaUpgrade] = useState<boolean>(false);

  // Post-training inline rename state
  const [savedRenameText, setSavedRenameText] = useState<string>('');
  const [savingInlineRename, setSavingInlineRename] = useState<boolean>(false);
  const lastSyncedSavedModelRef = useRef<string>('');

  // Training Log controls
  const [autoScrollLogs, setAutoScrollLogs] = useState<boolean>(true);
  const [expandedTerminal, setExpandedTerminal] = useState<boolean>(false);
  const trainTerminalRef = useRef<HTMLDivElement | null>(null);

  // ---------------- Tab 2: Paired Evaluation State ----------------
  const [beforeModelId, setBeforeModelId] = useState<string>('');
  const [afterModelId, setAfterModelId] = useState<string>('');
  const [evalScope, setEvalScope] = useState<'run' | 'deck' | 'pool'>('run');
  const [evalPrimaryDeck, setEvalPrimaryDeck] = useState<string>('');
  const [evalCustomDeckCode, setEvalCustomDeckCode] = useState<string>('');
  const [evalGamesPerModel, setEvalGamesPerModel] = useState<number>(40);
  const [startingEval, setStartingEval] = useState<boolean>(false);
  const [stoppingEval, setStoppingEval] = useState<boolean>(false);
  const [curveRunId, setCurveRunId] = useState('');
  const [storedCurve, setStoredCurve] = useState<TrainingLearningCurve | null>(null);
  const [curveError, setCurveError] = useState('');
  const evaluationSettingsRef = useRef<HTMLDivElement | null>(null);

  // ---------------- Tab 3: Model Management State ----------------
  const [selectedManagedId, setSelectedManagedId] = useState<string>('');
  const [busyModelAction, setBusyModelAction] = useState<string | null>(null);
  const [deleteTarget, setDeleteTarget] = useState<ManagedModelItem | null>(null);
  const [deletingModel, setDeletingModel] = useState(false);

  // Modals: Deck Preview, Import (.pt/.zip), Rename Model
  const [previewModalOpen, setPreviewModalOpen] = useState<boolean>(false);
  const [previewLoading, setPreviewLoading] = useState<boolean>(false);
  const [previewDeckData, setPreviewDeckData] = useState<DecodedDeckDetail | null>(null);

  const [importModalOpen, setImportModalOpen] = useState<boolean>(false);
  const [importTargetRole, setImportTargetRole] = useState<'start_weight' | 'repository'>(
    'repository'
  );
  const [importFile, setImportFile] = useState<File | null>(null);
  const [importCustomName, setImportCustomName] = useState<string>('');
  const [importingBusy, setImportingBusy] = useState<boolean>(false);
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  const [renameModalOpen, setRenameModalOpen] = useState<boolean>(false);
  const [renameTargetModel, setRenameTargetModel] = useState<ManagedModelItem | null>(null);
  const [renameModalValue, setRenameModalValue] = useState<string>('');
  const [renamingBusy, setRenamingBusy] = useState<boolean>(false);

  // Persist draft across InitializationPage trips
  useEffect(() => {
    try {
      const draft: PersistedTrainingDraft = {
        budgetMinutes,
        mode,
        rolloutDir,
        manualPlan,
        gamesPerRound,
        rounds,
        startModelId,
        customModelName,
        deckSource,
        builtinTarget,
        customDeckName,
        customDeckCode,
        opponentMode,
        opponentBuiltinNames,
        opponentPasteCodes,
      };
      sessionStorage.setItem(DRAFT_STORAGE_KEY, JSON.stringify(draft));
    } catch {
      // ignore storage quota errors
    }
  }, [
    budgetMinutes,
    mode,
    rolloutDir,
    manualPlan,
    gamesPerRound,
    rounds,
    startModelId,
    customModelName,
    deckSource,
    builtinTarget,
    customDeckName,
    customDeckCode,
    opponentMode,
    opponentBuiltinNames,
    opponentPasteCodes,
  ]);

  const applyOverview = useCallback((ov: TrainingOverviewResponse, seqAtStart?: number) => {
    setEnvOverview(ov.environment);
    setBuiltinDecks(ov.builtin_decks || []);
    const nextModels = ov.models || [];
    setModels(nextModels);
    if (ov.official_bundle) setOfficialBundle(ov.official_bundle);
    const canApplyOverviewJobs =
      seqAtStart === undefined || jobsFetchSeqRef.current <= seqAtStart;
    if (canApplyOverviewJobs) {
      if (ov.jobs) setTrainingJobs(ov.jobs);
      if (ov.eval_jobs) setEvalJobs(ov.eval_jobs);
      setLoadingJobs(false);
    }
    setTraining(ov.training);
    setEvaluation(ov.evaluation);
    if (ov.default_plan && !lastResolvedPlanKeyRef.current) {
      if (planRequestKeyRef.current === '30:online:0:0:0:0') {
        lastResolvedPlanKeyRef.current = '30:online:0:0:0:0';
        setPlan(ov.default_plan);
        if (ov.default_plan.mode === 'online') {
          setGamesPerRound(ov.default_plan.games_per_round);
          setRounds(ov.default_plan.rounds);
        }
      } else {
        setPlan((prev) => prev || ov.default_plan);
      }
    }
    setCurveRunId((prev) => {
      const runs = nextModels.filter(model => model.has_run_backup);
      if (runs.some(model => model.id === prev)) return prev;
      const comparedRound = [ov.evaluation.after_model_id, ov.evaluation.before_model_id]
        .find(id => id.includes(':round:'));
      const matchingRun = runs.find(model => comparedRound?.startsWith(`${model.id}:round:`));
      return matchingRun?.id || runs.find(model => model.id === ov.training.model_id)?.id || runs[0]?.id || '';
    });

    const recommended =
      nextModels.find((m) => m.recommended) ||
      nextModels.find((m) => m.source === 'official') ||
      nextModels[0];
    const trainableModels = nextModels.filter((m) => m.trainable !== false && !m.is_official_ensemble);
    const recommendedTrainable =
      trainableModels.find((m) => m.recommended) ||
      trainableModels.find((m) => m.source === 'official') ||
      trainableModels[0];
    const evalEligibleModels = nextModels.filter((m) => !m.is_official_ensemble);
    const recommendedEval =
      evalEligibleModels.find((m) => m.recommended) ||
      evalEligibleModels.find((m) => m.source === 'official') ||
      evalEligibleModels[0];

    setStartModelId((prev) => {
      if (prev && trainableModels.some((m) => m.id === prev)) return prev;
      return recommendedTrainable?.id || '';
    });

    setSelectedManagedId((prev) => {
      if (prev && nextModels.some((m) => m.id === prev)) return prev;
      const active = nextModels.find((m) => m.is_active_inference);
      return active?.id || recommended?.id || '';
    });

    setBeforeModelId((prev) => {
      if (ov.evaluation.status === 'running') return ov.evaluation.before_model_id;
      if (prev && (evalEligibleModels.some((m) => m.id === prev) || prev.includes(':round:'))) return prev;
      return recommendedEval?.id || '';
    });

    setAfterModelId((prev) => {
      if (ov.evaluation.status === 'running') return ov.evaluation.after_model_id;
      if (prev && (evalEligibleModels.some((m) => m.id === prev) || prev.includes(':round:'))) return prev;
      const nonOfficial = evalEligibleModels.find((m) => m.source !== 'official');
      return nonOfficial?.id || evalEligibleModels[1]?.id || recommendedEval?.id || '';
    });
    if (ov.evaluation.status === 'running') {
      setEvalGamesPerModel(ov.evaluation.games_per_model);
      setEvalScope(
        ov.evaluation.scope === 'run'
          ? 'run'
          : ov.evaluation.scope === 'deck'
            ? 'deck'
            : 'pool'
      );
    }
  }, []);

  const fetchOverview = useCallback(async () => {
    const seqAtStart = jobsFetchSeqRef.current;
    try {
      const ov = await api.getTrainingOverview();
      if (ov.ok) {
        applyOverview(ov, seqAtStart);
      }
    } catch (err) {
      message.error(err instanceof Error ? err.message : '加载模型训练中心数据失败');
    } finally {
      setLoadingOverview(false);
    }
  }, [applyOverview, message]);

  const refreshJobLists = useCallback(async (signal?: AbortSignal) => {
    const seq = ++jobsFetchSeqRef.current;
    setLoadingJobs(true);
    try {
      const [trJobsRes, evJobsRes] = await Promise.all([
        api.getTrainingJobs(signal),
        api.getEvaluationJobs(signal),
      ]);
      if (!signal?.aborted && seq === jobsFetchSeqRef.current) {
        if (trJobsRes.ok) setTrainingJobs(trJobsRes.jobs || []);
        if (evJobsRes.ok) setEvalJobs(evJobsRes.jobs || []);
      }
    } catch {
      // transient network error
    } finally {
      if (!signal?.aborted && seq === jobsFetchSeqRef.current) setLoadingJobs(false);
    }
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    void refreshJobLists(controller.signal);
    void fetchOverview();
    return () => controller.abort();
  }, [fetchOverview, refreshJobLists]);

  // Poll training or evaluation progress smoothly while running
  const isTrainingRunning = training?.status === 'running';
  const isEvalRunning = evaluation?.status === 'running';
  const trainingLogTail = useLogTail(
    api.getTrainingLogs,
    subTab === 'train' && trainView === 'detail',
    isTrainingRunning ? 500 : 1500,
    VISIBLE_TRAINING_LOGS,
  );
  const visibleTrainingLogs = training?.run_id === trainingLogTail.streamId
    ? trainingLogTail.lines
    : training?.logs || [];
  const lastTrainingLog = visibleTrainingLogs[visibleTrainingLogs.length - 1];

  useEffect(() => {
    const intervalMs = isTrainingRunning || isEvalRunning ? 1200 : 4500;
    const controller = new AbortController();
    let timer: number | undefined;
    const poll = async () => {
      try {
        if (isEvalRunning || subTab === 'eval') {
          const evRes = await api.getEvaluationStatus(controller.signal);
          if (evRes.ok && !controller.signal.aborted) {
            setEvaluation(evRes.evaluation);
            if (evRes.models) setModels(evRes.models);
          }
          if ((isEvalRunning || evalView === 'list') && !controller.signal.aborted) {
            const evJobsRes = await api.getEvaluationJobs(controller.signal);
            if (evJobsRes.ok && !controller.signal.aborted) {
              setEvalJobs(evJobsRes.jobs || []);
            }
          }
        }
        const trRes = await api.getTrainingStatus(controller.signal);
        if (trRes.ok && !controller.signal.aborted) {
          setTraining(trRes.training);
          if (trRes.models) setModels(trRes.models);
        }
        if ((isTrainingRunning || (subTab === 'train' && trainView === 'list')) && !controller.signal.aborted) {
          const trJobsRes = await api.getTrainingJobs(controller.signal);
          if (trJobsRes.ok && !controller.signal.aborted) {
            setTrainingJobs(trJobsRes.jobs || []);
          }
        }
      } catch {
        // transient network hiccup
      } finally {
        if (!controller.signal.aborted) timer = window.setTimeout(poll, intervalMs);
      }
    };
    timer = window.setTimeout(poll, intervalMs);
    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [isTrainingRunning, isEvalRunning, subTab, trainView, evalView]);

  // Sync post-training rename input when a run saves a new model
  useEffect(() => {
    if (!training?.model_id) return;
    if (lastSyncedSavedModelRef.current !== training.model_id) {
      lastSyncedSavedModelRef.current = training.model_id;
      const found = models.find((m) => m.id === training.model_id);
      setSavedRenameText(found?.display_name || training.model_name || '');
    }
  }, [training?.model_id, training?.model_name, models]);

  // Auto-scroll training log terminal
  useEffect(() => {
    if (autoScrollLogs && trainTerminalRef.current) {
      trainTerminalRef.current.scrollTop = trainTerminalRef.current.scrollHeight;
    }
  }, [lastTrainingLog, autoScrollLogs]);

  // Opponent count for dynamic plan estimation
  const hasSpecificPrimaryDeck =
    mode === 'online' &&
    (deckSource === 'custom' || (deckSource === 'builtin' && builtinTarget !== ALL_BUILTIN_VALUE));

  const effectiveOpponentCount = useMemo(() => {
    if (!hasSpecificPrimaryDeck) return 0;
    if (opponentMode === 'builtin') return opponentBuiltinNames.length;
    if (opponentMode === 'paste' && opponentValidation?.ok) {
      return opponentValidation.decks?.length || 0;
    }
    return 0;
  }, [hasSpecificPrimaryDeck, opponentMode, opponentBuiltinNames.length, opponentValidation]);

  const effectiveManualGames = manualPlan ? gamesPerRound : 0;
  const effectiveManualRounds = manualPlan ? rounds : 0;
  const planRequestKey = `${budgetMinutes}:${mode}:${manualPlan ? 1 : 0}:${effectiveManualGames}:${effectiveManualRounds}:${effectiveOpponentCount}`;
  planRequestKeyRef.current = planRequestKey;

  // Recalculate training plan recommendation whenever time budget / manual params / opponent count changes
  useEffect(() => {
    if (loadingOverview) return;
    if (planRequestKey === lastResolvedPlanKeyRef.current) return;
    let cancelled = false;
    const timer = window.setTimeout(async () => {
      try {
        const res = await api.recommendTrainingPlan({
          budget_minutes: budgetMinutes,
          mode,
          manual: manualPlan,
          games_per_round: manualPlan ? effectiveManualGames : 16,
          rounds: manualPlan ? effectiveManualRounds : 3,
          opponent_count: effectiveOpponentCount,
        });
        if (!cancelled && res.ok) {
          lastResolvedPlanKeyRef.current = planRequestKey;
          setPlan(res.plan);
          if (!manualPlan && res.plan.mode === 'online') {
            setGamesPerRound(res.plan.games_per_round);
            setRounds(res.plan.rounds);
          }
        }
      } catch {
        // ignore transient error
      }
    }, 180);
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [
    loadingOverview,
    planRequestKey,
    budgetMinutes,
    mode,
    manualPlan,
    effectiveManualGames,
    effectiveManualRounds,
    effectiveOpponentCount,
  ]);

  // Check custom deck validation freshness
  const currentPrimaryKey = `${customDeckName.trim()}::${customDeckCode.trim()}`;
  const isPrimaryValidatedOk = Boolean(
    primaryValidation?.ok &&
      primaryValidation.decks?.length > 0 &&
      validatedPrimaryKey === currentPrimaryKey
  );

  const currentOpponentKey = opponentPasteCodes.trim();
  const isOpponentValidatedOk = Boolean(
    opponentValidation?.ok &&
      opponentValidation.decks?.length > 0 &&
      validatedOpponentKey === currentOpponentKey
  );

  const handleValidatePrimaryDeck = async (codeOverride?: string, nameOverride?: string) => {
    const codeToCheck = (codeOverride ?? customDeckCode).trim();
    const nameToCheck = (nameOverride ?? customDeckName).trim();
    if (!codeToCheck) {
      message.warning('请先粘贴炉石套牌码');
      return;
    }
    setValidatingPrimary(true);
    try {
      const res = await api.validateTrainingDecks(codeToCheck, nameToCheck, false);
      setPrimaryValidation(res);
      if (res.ok && res.decks?.length > 0) {
        const first = res.decks[0];
        const finalName = nameToCheck || first.name || '';
        if (!nameToCheck && first.name && !first.name.startsWith('自定义套牌')) {
          setCustomDeckName(first.name);
        }
        setValidatedPrimaryKey(`${finalName.trim()}::${codeToCheck}`);
        message.success(`套牌校验通过：${first.name}（${first.hero_class_zh} · ${first.total_cards} 张）`);
      } else {
        setValidatedPrimaryKey('');
        message.error(res.error || '套牌校验未通过');
      }
    } catch (err) {
      message.error(err instanceof Error ? err.message : '套牌校验请求异常');
    } finally {
      setValidatingPrimary(false);
    }
  };

  const handleValidateOpponents = async (rawOverride?: string) => {
    const raw = (rawOverride ?? opponentPasteCodes).trim();
    if (!raw) {
      message.warning('请先粘贴至少一套对手套牌码');
      return;
    }
    setValidatingOpponent(true);
    try {
      const res = await api.validateTrainingDecks(raw, '', true);
      setOpponentValidation(res);
      if (res.ok && res.decks?.length > 0) {
        setValidatedOpponentKey(raw);
        const minG = Math.max(2, res.decks.length * 2);
        if (manualPlan && gamesPerRound < minG) {
          const bumped = ALLOWED_GAMES_PER_ROUND.find((g) => g >= minG) || minG;
          setGamesPerRound(bumped);
        }
        message.success(`已校验通过 ${res.decks.length} 套对手卡组`);
      } else {
        setValidatedOpponentKey('');
        message.error(res.error || '对手套牌校验未通过');
      }
    } catch (err) {
      message.error(err instanceof Error ? err.message : '对手套牌校验异常');
    } finally {
      setValidatingOpponent(false);
    }
  };

  const openDeckPreview = async (opts: {
    deck?: DecodedDeckDetail;
    builtinName?: string;
    code?: string;
  }) => {
    if (opts.deck) {
      setPreviewDeckData(opts.deck);
      setPreviewModalOpen(true);
      return;
    }
    setPreviewModalOpen(true);
    setPreviewLoading(true);
    setPreviewDeckData(null);
    try {
      const res = await api.previewDeck({
        name: opts.builtinName,
        code: opts.code,
      });
      if (res.ok && res.deck) {
        setPreviewDeckData(res.deck);
      } else {
        message.error(res.error || '加载卡组卡牌明细失败');
        setPreviewModalOpen(false);
      }
    } catch (err) {
      message.error(err instanceof Error ? err.message : '加载卡组明细异常');
      setPreviewModalOpen(false);
    } finally {
      setPreviewLoading(false);
    }
  };

  const envReadyForMode =
    mode === 'offline'
      ? Boolean(envOverview?.offline_ready)
      : Boolean(envOverview?.online_ready);

  const startDisabledReason = useMemo(() => {
    if (isTrainingRunning) return '训练正在进行中';
    if (isEvalRunning) return '当前正在执行效果评测，请等待评测完成';
    if (!envReadyForMode) return '训练组件不可用，请检查所选引擎和模型';
    if (mode === 'online') {
      if (deckSource === 'custom' && !isPrimaryValidatedOk) {
        return '请先点击「校验卡组」验证主练自定义套牌';
      }
      if (hasSpecificPrimaryDeck) {
        if (opponentMode === 'builtin' && opponentBuiltinNames.length === 0) {
          return '请至少选择 1 套指定的内置对手卡组';
        }
        if (opponentMode === 'paste' && !isOpponentValidatedOk) {
          return '请先点击「校验对手」验证粘贴的对手套牌码';
        }
      }
    }
    return '';
  }, [
    isTrainingRunning,
    isEvalRunning,
    envReadyForMode,
    mode,
    deckSource,
    isPrimaryValidatedOk,
    hasSpecificPrimaryDeck,
    opponentMode,
    opponentBuiltinNames.length,
    isOpponentValidatedOk,
  ]);

  const handleStartTraining = async () => {
    if (startDisabledReason) {
      message.warning(startDisabledReason);
      return;
    }
    setStartingTrain(true);
    try {
      const res = await api.startTraining({
        mode,
        start_model_id: startModelId,
        budget_minutes: budgetMinutes,
        manual: manualPlan,
        games_per_round: plan?.games_per_round || gamesPerRound,
        rounds: plan?.rounds || rounds,
        rollout_dir: rolloutDir.trim(),
        deck_source: deckSource,
        builtin_target:
          deckSource === 'builtin' && builtinTarget !== ALL_BUILTIN_VALUE ? builtinTarget : '',
        custom_deck_code: deckSource === 'custom' ? customDeckCode.trim() : '',
        custom_deck_name: deckSource === 'custom' ? customDeckName.trim() : '',
        opponent_mode: hasSpecificPrimaryDeck ? opponentMode : 'auto',
        opponent_builtin_names: opponentBuiltinNames,
        opponent_paste_codes: opponentPasteCodes.trim(),
        model_name: customModelName.trim(),
        auto_eval_and_bind: deckSource === 'custom' && autoEvalAndBind,
        auto_bind_threshold_wr: 52.0,
        auto_eval_games: 20,
      });
      if (!res.ok || !res.training) {
        message.error(res.error || '启动训练失败');
        return;
      }
      setTraining(res.training);
      setTrainView('detail');
      message.success(`已开始训练：${res.training.model_name}`);
      void refreshJobLists();
      await onRefreshStatus();
    } catch (err) {
      message.error(err instanceof Error ? err.message : '启动训练请求异常');
    } finally {
      setStartingTrain(false);
    }
  };

  const handlePauseTraining = async () => {
    setPausingTrain(true);
    try {
      const res = await api.pauseTraining();
      if (res.ok && res.training) {
        setTraining(res.training);
        if (res.training.status === 'paused') {
          message.success('训练已暂停并保存断点（优化器与对手池已保留，随时可恢复）');
        } else {
          message.info('已发送暂停指令，将在本轮保存完成后暂停');
        }
        await fetchOverview();
        await onRefreshStatus();
      }
    } catch (err) {
      message.error(err instanceof Error ? err.message : '暂停训练请求失败');
    } finally {
      setPausingTrain(false);
    }
  };

  const handleResumeTraining = async (target?: {
    run_id?: string;
    model_id?: string;
    extra_minutes?: number;
  }) => {
    setResumingTrain(true);
    try {
      const res = await api.resumeTraining(target);
      if (!res.ok || !res.training) {
        message.error(res.error || '恢复训练失败');
        return;
      }
      setTraining(res.training);
      setTrainView('detail');
      if (subTab !== 'train') {
        onChangeSubTab('train');
      }
      message.success(
        `已恢复训练：${res.training.model_name}（从第 ${res.training.completed_rounds + 1} / ${res.training.total_rounds} 轮继续）`
      );
      void refreshJobLists();
      await onRefreshStatus();
    } catch (err) {
      message.error(err instanceof Error ? err.message : '恢复训练请求异常');
    } finally {
      setResumingTrain(false);
    }
  };

  useEffect(() => {
    if (!hw?.cuda_upgrade_recommended) return;
    let cancelled = false;
    void api.getTrainingCudaStatus().then((status) => {
      if (!cancelled) setCudaUpgrade((current) => current ?? status);
    }).catch(() => {});
    return () => { cancelled = true; };
  }, [hw?.cuda_upgrade_recommended]);

  const handleInstallCuda = async () => {
    if (startingCudaUpgrade || cudaUpgrade?.running) return;
    setStartingCudaUpgrade(true);
    try {
      const res = await api.installTrainingCuda('official');
      if (!res.ok) {
        message.error(res.error || '启动 CUDA 安装失败');
        if (res.status) setCudaUpgrade(res.status);
        return;
      }
      if (res.status) setCudaUpgrade(res.status);
      message.info('正在后台下载 CUDA 组件，可继续使用 CPU。');
    } catch (err) {
      message.error(err instanceof Error ? err.message : '请求 CUDA 安装失败');
    } finally {
      setStartingCudaUpgrade(false);
    }
  };

  useEffect(() => {
    if (!cudaUpgrade?.running) return;
    let cancelled = false;
    let timer: number | undefined;
    const poll = async () => {
      try {
        const st = await api.getTrainingCudaStatus();
        if (cancelled) return;
        setCudaUpgrade(st);
        if (!st.running) {
          if (st.succeeded) {
            message.success('CUDA 验证通过，重启应用后生效。');
            await fetchOverview();
            await onRefreshStatus();
          } else if (st.error) {
            message.error(`CUDA 安装失败：${st.error}`);
          }
          return;
        }
      } catch {
        // Retry transient connection failures without overlapping requests.
      }
      if (!cancelled) timer = window.setTimeout(poll, 900);
    };
    timer = window.setTimeout(poll, 600);
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [cudaUpgrade?.running, fetchOverview, message, onRefreshStatus]);

  const handleStopTraining = async () => {
    setStoppingTrain(true);
    try {
      const res = await api.stopTraining();
      if (res.ok) {
        setTraining(res.training);
        message.info('已发送停止训练指令，已完成的轮次权重将被保留');
        await fetchOverview();
        await onRefreshStatus();
      }
    } catch (err) {
      message.error(err instanceof Error ? err.message : '停止训练请求失败');
    } finally {
      setStoppingTrain(false);
    }
  };

  const handleInlineSaveModelName = async () => {
    if (!training?.model_id) return;
    const trimmed = savedRenameText.trim();
    if (!trimmed) {
      message.warning('模型名称不能为空');
      return;
    }
    setSavingInlineRename(true);
    try {
      const res = await api.renameModel(training.model_id, trimmed);
      if (!res.ok) {
        message.error(res.error || '保存模型名称失败');
      } else {
        if (res.models) setModels(res.models);
        setTraining((prev) => (prev ? { ...prev, model_name: trimmed } : prev));
        message.success(`模型名称已更新为「${trimmed}」`);
        await onRefreshStatus();
      }
    } catch (err) {
      message.error(err instanceof Error ? err.message : '重命名异常');
    } finally {
      setSavingInlineRename(false);
    }
  };

  const handleJumpToEvalFromTraining = () => {
    if (!training?.model_id) return;
    if (training.start_model_id && models.some((m) => m.id === training.start_model_id)) {
      setBeforeModelId(training.start_model_id);
    }
    setAfterModelId(training.model_id);
    setCurveRunId(training.model_id);
    setEvalGamesPerModel(40);
    setEvalScope('run');
    setSelectedEvalReport(null);
    setEvalView('detail');
    onChangeSubTab('eval');
  };

  const handleJumpToModelManager = (modelId: string) => {
    if (modelId) {
      setSelectedManagedId(modelId);
      showModelIndex(models.findIndex((model) => model.id === modelId));
    }
    onChangeSubTab('models');
  };

  const handleNewTraining = () => {
    setTrainView('detail');
  };

  const handleReuseTrainingJob = (job: TrainingJobSummary) => {
    setMode(job.mode === 'offline' ? 'offline' : 'online');
    setBudgetMinutes(Math.max(2, job.budget_minutes || 30));
    setManualPlan(true);
    setRounds(Math.max(1, job.total_rounds || 3));
    if (job.games_per_round > 0) {
      setGamesPerRound(job.games_per_round);
    }
    if (job.start_model_id && models.some((m) => m.id === job.start_model_id)) {
      setStartModelId(job.start_model_id);
    }
    if (job.mode === 'offline' && job.rollout_dir) {
      setRolloutDir(job.rollout_dir);
    }
    if (job.deck_source === 'custom' && job.custom_deck_code) {
      setDeckSource('custom');
      setCustomDeckName(job.primary_deck_label || '');
      setCustomDeckCode(job.custom_deck_code);
      setPrimaryValidation(null);
      setValidatedPrimaryKey('');
    } else {
      setDeckSource('builtin');
      setBuiltinTarget(job.builtin_target || ALL_BUILTIN_VALUE);
    }
    const oppMode =
      job.opponent_mode === 'builtin' || job.opponent_mode === 'paste'
        ? job.opponent_mode
        : 'auto';
    setOpponentMode(oppMode);
    setOpponentBuiltinNames(job.opponent_builtin_names || []);
    setOpponentPasteCodes(job.opponent_paste_codes || '');
    setOpponentValidation(null);
    setValidatedOpponentKey('');
    setCustomModelName('');
    setTrainView('detail');
    message.info(`已载入「${job.display_name}」的训练参数，可直接微调后启动`);
  };

  const handleTrainFromSampleHandoff = (handoff: SampleTrainingHandoff) => {
    setMode('online');
    setManualPlan(true);
    setRounds(Math.max(2, handoff.suggested_rounds || 8));
    setGamesPerRound(
      ALLOWED_GAMES_PER_ROUND.includes(handoff.suggested_games_per_round)
        ? handoff.suggested_games_per_round
        : 24
    );

    let pendingPrimaryCode = '';
    let pendingPrimaryLabel = '';
    let pendingOppCode = '';

    const cleanMyName = (handoff.my_deck_name || '').replace(/^推断\s*·\s*/, '').trim();
    const matchedOwn = builtinDecks.find(
      (d) =>
        (handoff.my_deck_code && d.code === handoff.my_deck_code) ||
        (cleanMyName && d.name === cleanMyName)
    );
    if (matchedOwn) {
      setDeckSource('builtin');
      setBuiltinTarget(matchedOwn.name);
    } else if (handoff.my_deck_code) {
      setDeckSource('custom');
      const label = handoff.my_deck_name || `${handoff.my_class_zh || '复盘'}主练套牌`;
      const formattedPrimary = `### ${label}\n${handoff.my_deck_code}`;
      setCustomDeckName(label);
      setCustomDeckCode(formattedPrimary);
      setAutoEvalAndBind(true);
      setPrimaryValidation(null);
      setValidatedPrimaryKey('');
      pendingPrimaryCode = formattedPrimary;
      pendingPrimaryLabel = label;
    } else {
      const byClass = builtinDecks.find((d) => d.hero_class === handoff.my_class);
      setDeckSource('builtin');
      setBuiltinTarget(byClass ? byClass.name : ALL_BUILTIN_VALUE);
    }

    const matchedOpp = builtinDecks.find(
      (d) =>
        (handoff.opp_archetype && d.name === handoff.opp_archetype) ||
        (handoff.opp_deck_code && d.code === handoff.opp_deck_code)
    );
    if (matchedOpp) {
      setOpponentMode('builtin');
      setOpponentBuiltinNames([matchedOpp.name]);
    } else if (handoff.opp_deck_code) {
      setOpponentMode('paste');
      const oppLabel = handoff.opp_archetype || `${handoff.opp_class_zh || '对手'}原型套牌`;
      const formattedOpp = `### ${oppLabel}\n${handoff.opp_deck_code}`;
      setOpponentPasteCodes(formattedOpp);
      setOpponentValidation(null);
      setValidatedOpponentKey('');
      pendingOppCode = formattedOpp;
    } else {
      setOpponentMode('auto');
    }

    const isQuickDeckWizard = !handoff.match_id && Boolean(handoff.my_deck_code);
    const runTitle = isQuickDeckWizard
      ? `${cleanMyName || handoff.my_class_zh || '自定义套牌'}-微调-v1`
      : `${cleanMyName || handoff.my_class_zh || '主卡组'}-针对${
          handoff.opp_archetype || handoff.opp_class_zh || '错题'
        }加练`;
    setCustomModelName(runTitle);
    setTrainView('detail');
    onChangeSubTab('train');
    message.success(
      isQuickDeckWizard
        ? `已带入标准自定义套牌「${cleanMyName || handoff.my_class_zh}」，正在校验卡池并开启训练达标自动绑定…`
        : `已从复盘样本带入对局双方卡组（${cleanMyName || handoff.my_class_zh} vs ${
            handoff.opp_archetype || handoff.opp_class_zh
          }）${pendingPrimaryCode || pendingOppCode ? '，正在自动校验自定义卡组码…' : '，可直接启动定向自博弈加练'}`
    );
    if (pendingPrimaryCode) {
      void handleValidatePrimaryDeck(pendingPrimaryCode, pendingPrimaryLabel);
    }
    if (pendingOppCode) {
      void handleValidateOpponents(pendingOppCode);
    }
  };

  useEffect(() => {
    if (!pendingSampleHandoff) return;
    handleTrainFromSampleHandoff(pendingSampleHandoff);
    onConsumePendingSampleHandoff?.();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [pendingSampleHandoff]);

  const handleEvalFromTrainingJob = (job: TrainingJobSummary) => {
    const baseId =
      (job.start_model_id && models.some((m) => m.id === job.start_model_id)
        ? job.start_model_id
        : '') ||
      models.find((m) => m.recommended)?.id ||
      models[0]?.id ||
      '';
    if (baseId && baseId !== job.model_id) {
      setBeforeModelId(baseId);
    }
    setAfterModelId(job.model_id);
    setCurveRunId(job.model_id);
    setEvalScope('run');
    setEvalGamesPerModel(40);
    setSelectedEvalReport(null);
    setEvalView('detail');
    onChangeSubTab('eval');
  };

  const handleViewTrainingJobLogs = async (job: TrainingJobSummary) => {
    if (job.is_live_run) {
      setTrainView('detail');
      return;
    }
    setHistoryLogModal({
      open: true,
      title: `训练日志 · ${job.display_name}`,
      runId: job.run_id,
      loading: true,
      lines: [],
    });
    try {
      const res = await api.getTrainingJobLogs(job.run_id, 400);
      setHistoryLogModal((prev) => ({
        ...prev,
        loading: false,
        lines: res.ok ? res.lines || [] : [],
      }));
    } catch (err) {
      message.error(err instanceof Error ? err.message : '读取历史训练日志失败');
      setHistoryLogModal((prev) => ({ ...prev, loading: false }));
    }
  };

  const handleNewEvaluation = () => {
    setSelectedEvalReport(null);
    setEvalView('detail');
  };

  const handleOpenEvalJobReport = async (job: EvaluationJobSummary) => {
    if (job.before_model_id) setBeforeModelId(job.before_model_id);
    if (job.after_model_id) {
      setAfterModelId(job.after_model_id);
      const baseRunId = job.after_model_id.includes(':round:')
        ? job.after_model_id.split(':round:')[0]
        : job.after_model_id;
      if (models.some((m) => m.id === baseRunId && m.has_run_backup)) {
        setCurveRunId(baseRunId);
      }
    }
    setEvalScope(
      job.scope === 'run' ? 'run' : job.scope === 'deck' ? 'deck' : 'pool'
    );
    if (job.scope === 'deck' && job.primary_deck_label) {
      setEvalPrimaryDeck(job.primary_deck_label);
    }
    setEvalGamesPerModel(job.games_per_model || 40);

    if (evaluation?.report?.eval_id === job.eval_id) {
      setSelectedEvalReport(evaluation.report);
      setEvalView('detail');
      return;
    }
    try {
      const res = await api.getEvaluationReport(job.eval_id);
      if (res.ok && res.report) {
        setSelectedEvalReport(res.report);
        setEvalView('detail');
      } else {
        message.error(res.error || '无法读取该评测任务的完整报告');
      }
    } catch (err) {
      message.error(err instanceof Error ? err.message : '读取评测报告失败');
    }
  };

  const handleRerunEvalJob = (job: EvaluationJobSummary) => {
    if (job.before_model_id) setBeforeModelId(job.before_model_id);
    if (job.after_model_id) {
      setAfterModelId(job.after_model_id);
      const baseRunId = job.after_model_id.includes(':round:')
        ? job.after_model_id.split(':round:')[0]
        : job.after_model_id;
      if (models.some((m) => m.id === baseRunId && m.has_run_backup)) {
        setCurveRunId(baseRunId);
      }
    }
    setEvalScope(
      job.scope === 'run' ? 'run' : job.scope === 'deck' ? 'deck' : 'pool'
    );
    if (job.scope === 'deck' && job.primary_deck_label) {
      setEvalPrimaryDeck(job.primary_deck_label);
    }
    setEvalGamesPerModel(job.games_per_model || 40);
    setSelectedEvalReport(null);
    setEvalView('detail');
  };

  const handleCopyTrainingLogs = async () => {
    const lines = visibleTrainingLogs
      .map((l) => `[${l.time_str}] [${l.tag}] ${l.message}`)
      .join('\n');
    try {
      await navigator.clipboard.writeText(lines);
      message.success('已复制训练日志到剪贴板');
    } catch {
      message.error('复制训练日志失败');
    }
  };

  // ---------------- Evaluation Actions ----------------
  const curve = storedCurve?.run_model_id === curveRunId ? storedCurve : null;
  const selectedCurveModel = models.find(model => model.id === curveRunId);
  const curveRoundCount = selectedCurveModel?.rounds;
  const evaluationResultId = evaluation?.report?.eval_id;
  const evaluationBatchCompleted = evaluation?.batch?.completed ?? -1;
  useEffect(() => {
    if (subTab !== 'eval' || !curveRunId) return;
    let cancelled = false;
    setCurveError('');
    void api.getTrainingLearningCurve(curveRunId).then(result => {
      if (cancelled) return;
      if (!result.ok || !result.curve) {
        setCurveError(result.error || '读取训练记录失败');
        return;
      }
      setStoredCurve(result.curve);
    }).catch(err => {
      if (!cancelled) setCurveError(err instanceof Error ? err.message : '读取训练记录失败');
    });
    return () => { cancelled = true; };
  }, [subTab, curveRunId, curveRoundCount, evaluationResultId, evaluationBatchCompleted]);

  const evaluationModels = useMemo(() => {
    const eligible = models.filter((m) => !m.is_official_ensemble);
    if (!curve || !selectedCurveModel) return eligible;
    return [
      ...eligible,
      ...curve.rounds.flatMap(row => row.model_id && row.model_id !== curve.run_model_id
        ? [{
            ...selectedCurveModel,
            id: row.model_id,
            display_name: `${selectedCurveModel.display_name} · 第 ${row.round} 轮`,
            source_label: '中间轮次',
            eval_report: row.benchmark,
          }]
        : []),
    ];
  }, [curve, selectedCurveModel, models]);
  const selectedAfterModelForEval = useMemo(
    () => evaluationModels.find((m) => m.id === afterModelId) || null,
    [evaluationModels, afterModelId]
  );
  const beforeModelAvailable = evaluationModels.some((model) => model.id === beforeModelId);

  useEffect(() => {
    if (selectedAfterModelForEval && !selectedAfterModelForEval.has_run_backup && evalScope === 'run') {
      const matched = builtinDecks.find(
        (d) => d.name === selectedAfterModelForEval.primary_deck_label
      );
      if (matched) {
        setEvalScope('deck');
        setEvalPrimaryDeck(matched.name);
      } else {
        setEvalScope('pool');
      }
    }
  }, [selectedAfterModelForEval, evalScope, builtinDecks]);

  const activeEvalReport: PairedEvaluationReport | null = useMemo(() => {
    return (
      [selectedEvalReport, evaluation?.report, selectedAfterModelForEval?.eval_report,
        curve?.rounds.find(row => row.model_id === afterModelId)?.benchmark].find(
        (report) =>
          report?.after_model_id === afterModelId &&
          report.before_model_id === beforeModelId &&
          report.scope === evalScope &&
          (evalScope !== 'deck' ||
            Boolean(evalCustomDeckCode.trim()) ||
            !evalPrimaryDeck ||
            report.primary_deck_label === evalPrimaryDeck) &&
          report.games_per_model === evalGamesPerModel
      ) || null
    );
  }, [selectedEvalReport, evaluation, afterModelId, beforeModelId, evalScope, evalPrimaryDeck, evalCustomDeckCode, evalGamesPerModel, selectedAfterModelForEval, curve]);

  const handleCurveComparison = (round: TrainingCurveRound, deep: boolean) => {
    if (!curve || !round.model_id) return;
    setBeforeModelId(deep ? round.model_id : curve.baseline_id);
    setAfterModelId(deep ? curve.run_model_id : round.model_id);
    setEvalScope(curve.has_matchups ? 'run' : 'pool');
    setEvalGamesPerModel(deep ? 500 : curve.games_per_model);
    evaluationSettingsRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' });
  };

  const handleCurveRunChange = (id: string) => {
    setCurveRunId(id);
    if (![beforeModelId, afterModelId].some(modelId => modelId.includes(':round:'))) return;
    const selected = models.find(model => model.id === id);
    setBeforeModelId(selected?.start_model_id || '');
    setAfterModelId(id);
  };

  const handleStartEvaluation = async () => {
    if (!beforeModelAvailable || !selectedAfterModelForEval) {
      message.warning('请选择本机可用的训练前模型和训练后模型');
      return;
    }
    if (beforeModelId === afterModelId) {
      message.warning('训练前模型与训练后模型不能相同');
      return;
    }
    setStartingEval(true);
    try {
      const res = await api.startEvaluation({
        before_model_id: beforeModelId,
        after_model_id: afterModelId,
        scope: evalScope,
        games_per_model: evalGamesPerModel,
        ...(evalScope === 'deck'
          ? {
              primary_deck: evalCustomDeckCode.trim() ? '' : evalPrimaryDeck,
              custom_deck_code: evalCustomDeckCode.trim(),
            }
          : {}),
      });
      if (!res.ok || !res.evaluation) {
        message.error(res.error || '启动效果评测失败');
        return;
      }
      setSelectedEvalReport(null);
      setEvaluation(res.evaluation);
      setEvalView('detail');
      void refreshJobLists();
      message.success('已启动同种子先后手配对评测');
    } catch (err) {
      message.error(err instanceof Error ? err.message : '启动评测请求异常');
    } finally {
      setStartingEval(false);
    }
  };

  const handleStartCurveBatch = async (modelId: string, targetRounds?: number[]) => {
    setStartingEval(true);
    try {
      const res = await api.startCurveBatch({
        model_id: modelId,
        rounds: targetRounds,
      });
      if (!res.ok || !res.evaluation) {
        message.error(res.error || '启动曲线采样评测失败');
        return;
      }
      setSelectedEvalReport(null);
      setEvaluation(res.evaluation);
      void refreshJobLists();
      const countLabel = res.evaluation.batch?.total ?? targetRounds?.length ?? 1;
      message.success(`已启动一键采样评测（共 ${countLabel} 个轮次节点，完成后生成曲线）`);
    } catch (err) {
      message.error(err instanceof Error ? err.message : '启动曲线采样请求异常');
    } finally {
      setStartingEval(false);
    }
  };

  const handleInspectCurveReport = (report: PairedEvaluationReport) => {
    setBeforeModelId(report.before_model_id);
    setAfterModelId(report.after_model_id);
    setEvalScope(
      report.scope === 'run' ? 'run' : report.scope === 'deck' ? 'deck' : 'pool'
    );
    if (report.scope === 'deck' && report.primary_deck_label) {
      setEvalPrimaryDeck(report.primary_deck_label);
    }
    setEvalGamesPerModel(report.games_per_model);
    setSelectedEvalReport(report);
    setEvaluation((prev) =>
      prev
        ? { ...prev, report }
        : {
            status: 'completed',
            eval_id: report.eval_id,
            before_model_id: report.before_model_id,
            after_model_id: report.after_model_id,
            scope: report.scope,
            games_per_model: report.games_per_model,
            games_done: report.games_per_model * 2,
            games_total: report.games_per_model * 2,
            percent: 100,
            stage_text: '评测完成',
            started_at: null,
            finished_at: null,
            error: '',
            report,
          }
    );
    evaluationSettingsRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' });
  };

  const handleStopEvaluation = async () => {
    setStoppingEval(true);
    try {
      const res = await api.stopEvaluation();
      if (res.ok) {
        setEvaluation(res.evaluation);
        void refreshJobLists();
        message.info('已停止当前评测任务');
      }
    } catch (err) {
      message.error(err instanceof Error ? err.message : '停止评测失败');
    } finally {
      setStoppingEval(false);
    }
  };

  // ---------------- Model Management Actions ----------------
  const selectedManagedModel = useMemo(
    () => models.find((m) => m.id === selectedManagedId) || models[0] || null,
    [models, selectedManagedId]
  );

  const handleDeleteModel = async () => {
    if (!deleteTarget || deletingModel) return;
    const deletedId = deleteTarget.id;
    const belongsToDeleted = (id: string) => id === deletedId || id.startsWith(`${deletedId}:round:`);
    setDeletingModel(true);
    try {
      const res = await api.deleteModel(deletedId);
      if (!res.ok || !res.models) {
        message.error(res.error || '删除模型失败');
        return;
      }
      const remaining = res.models;
      const trainableRemaining = remaining.filter((m) => m.trainable !== false && !m.is_official_ensemble);
      const baseline = trainableRemaining.find(model => model.recommended) || trainableRemaining[0] || remaining[0];
      setModels(remaining);
      if (res.official_bundle) setOfficialBundle(res.official_bundle);
      if (res.training) setTraining(res.training);
      setSelectedManagedId(id => belongsToDeleted(id) ? remaining[0]?.id || '' : id);
      setStartModelId(id => belongsToDeleted(id) ? baseline?.id || '' : id);
      setBeforeModelId(id => belongsToDeleted(id) ? baseline?.id || '' : id);
      setAfterModelId(id => belongsToDeleted(id) ? '' : id);
      setCurveRunId(id => belongsToDeleted(id) ? remaining.find(model => model.has_run_backup)?.id || '' : id);
      setDeleteTarget(null);
      void refreshJobLists();
      if (res.warning) message.warning(res.warning);
      else message.success(`已删除「${deleteTarget.display_name}」`);
      await onRefreshStatus();
      await onRefreshPilot();
    } catch (err) {
      message.error(err instanceof Error ? err.message : '删除模型请求失败');
    } finally {
      setDeletingModel(false);
    }
  };

  const handleActivateInferenceModel = async (modelId: string) => {
    setBusyModelAction(`activate:${modelId}`);
    try {
      const res = await api.activateModel(modelId);
      if (!res.ok) {
        message.error(res.error || '切换推理模型失败');
        return;
      }
      if (res.models) setModels(res.models);
      if (res.official_bundle) setOfficialBundle(res.official_bundle);
      const deckSuffix = res.synced_deck_name ? `（已同步联动套牌「${res.synced_deck_name}」）` : '';
      message.success(`已设为当前推理模型：${res.active_model?.display_name || ''}${deckSuffix}`);
      await onRefreshStatus();
      await onRefreshPilot();
    } catch (err) {
      message.error(err instanceof Error ? err.message : '切换推理模型异常');
    } finally {
      setBusyModelAction(null);
    }
  };

  const handleRevertToOfficial = async () => {
    setBusyModelAction('revert_official');
    try {
      const res = await api.revertToOfficialModel();
      if (!res.ok) {
        message.error(res.error || '切回官方权重失败');
        return;
      }
      if (res.models) setModels(res.models);
      if (res.official_bundle) setOfficialBundle(res.official_bundle);
      message.success(`已切回官方推荐权重：${res.active_model?.display_name || ''}`);
      await onRefreshStatus();
      await onRefreshPilot();
    } catch (err) {
      message.error(err instanceof Error ? err.message : '切回官方权重异常');
    } finally {
      setBusyModelAction(null);
    }
  };

  const handleContinueTrainingFromModel = (modelId: string) => {
    setStartModelId(modelId);
    setTrainView('detail');
    onChangeSubTab('train');
    const target = models.find((m) => m.id === modelId);
    if (target) {
      message.info(`已将起始权重设为「${target.display_name}」`);
    }
  };

  const openImportModal = (role: 'start_weight' | 'repository') => {
    setImportTargetRole(role);
    setImportFile(null);
    setImportCustomName('');
    setImportModalOpen(true);
  };

  const handleConfirmImport = async () => {
    if (!importFile) {
      message.warning('请先选择本地 .pt 权重文件或 .zip 训练备份压缩包');
      return;
    }
    setImportingBusy(true);
    try {
      const res = await api.importModelFile(importFile, importCustomName.trim());
      if (!res.ok || !res.model) {
        message.error(res.error || '导入失败');
        return;
      }
      if (res.models) setModels(res.models);
      if (importTargetRole === 'start_weight') {
        setStartModelId(res.model.id);
      } else {
        setSelectedManagedId(res.model.id);
      }
      message.success(res.message || `已成功导入「${res.model.display_name}」`);
      setImportModalOpen(false);
    } catch (err) {
      message.error(err instanceof Error ? err.message : '导入请求异常');
    } finally {
      setImportingBusy(false);
    }
  };

  const openRenameModal = (model: ManagedModelItem) => {
    setRenameTargetModel(model);
    setRenameModalValue(model.display_name);
    setRenameModalOpen(true);
  };

  const handleConfirmModalRename = async () => {
    if (!renameTargetModel) return;
    const trimmed = renameModalValue.trim();
    if (!trimmed) {
      message.warning('模型名称不能为空');
      return;
    }
    setRenamingBusy(true);
    try {
      const res = await api.renameModel(renameTargetModel.id, trimmed);
      if (!res.ok) {
        message.error(res.error || '修改模型名称失败');
        return;
      }
      if (res.models) setModels(res.models);
      if (training?.model_id === renameTargetModel.id) {
        setSavedRenameText(trimmed);
        setTraining((prev) => (prev ? { ...prev, model_name: trimmed } : prev));
      }
      message.success(`已重命名为「${trimmed}」`);
      setRenameModalOpen(false);
      await onRefreshStatus();
    } catch (err) {
      message.error(err instanceof Error ? err.message : '修改名称异常');
    } finally {
      setRenamingBusy(false);
    }
  };

  const handleExportModel = async (modelId: string, kind: 'weight' | 'backup') => {
    try {
      const res = await api.exportModelFile(modelId, kind);
      if (res.canceled) return;
      if (!res.ok) {
        message.error(res.error || '导出失败');
        return;
      }
      message.success(res.message || '导出成功');
    } catch (err) {
      message.error(err instanceof Error ? err.message : '导出异常');
    }
  };

  // Helpers for UI displays
  const latestTrainedModel = useMemo(
    () => models.find((m) => m.source !== 'official') || null,
    [models]
  );
  const latestMetric = useMemo(() => {
    const hist = training?.metrics_history || [];
    return hist.length > 0 ? hist[hist.length - 1] : null;
  }, [training?.metrics_history]);

  const trainStatusTag = useMemo(() => {
    const st = training?.status || 'idle';
    if (st === 'running' && training?.pause_requested) {
      return { color: 'orange', text: '暂停中…' };
    }
    if (st === 'running') return { color: 'processing', text: '训练中' };
    if (st === 'paused') return { color: 'orange', text: '已暂停' };
    if (st === 'completed') return { color: 'success', text: '已完成' };
    if (st === 'stopped') return { color: 'warning', text: '已停止' };
    if (st === 'failed') return { color: 'error', text: '训练失败' };
    return { color: 'default', text: '准备就绪' };
  }, [training?.status, training?.pause_requested]);

  const stepOneLabel =
    (isTrainingRunning ? training?.mode : mode) === 'offline'
      ? '1. 读取对局记录'
      : '1. 模拟对局';

  return (
    <div>
      {/* Sub-Navigation Bar + Detected Hardware Acceleration Pill (Sticky Top) */}
      <div className="hs-train-subbar">
        <Segmented
          value={subTab}
          onChange={(v) => {
            const next = v as TrainingSubTab;
            if (next === 'train') {
              setTrainView('list');
              void refreshJobLists();
            } else if (next === 'eval') {
              setEvalView('list');
              void refreshJobLists();
            }
            onChangeSubTab(next);
          }}
          options={[
            {
              value: 'train',
              label: (
                <Space size={6} style={{ paddingInline: 6 }}>
                  <Brain size={15} weight={subTab === 'train' ? 'fill' : 'regular'} />
                  <span>训练{trainingJobs.length > 0 ? ` (${trainingJobs.length})` : ''}</span>
                  {isTrainingRunning ? (
                    <span
                      className="hs-status-dot pulsing"
                      style={{ backgroundColor: 'var(--hs-accent)' }}
                    />
                  ) : training?.status === 'paused' ? (
                    <span
                      className="hs-status-dot"
                      style={{ backgroundColor: '#f59e0b' }}
                    />
                  ) : null}
                </Space>
              ),
            },
            {
              value: 'eval',
              label: (
                <Space size={6} style={{ paddingInline: 6 }}>
                  <ChartBar size={15} weight={subTab === 'eval' ? 'fill' : 'regular'} />
                  <span>效果评测{evalJobs.length > 0 ? ` (${evalJobs.length})` : ''}</span>
                  {isEvalRunning && (
                    <span
                      className="hs-status-dot pulsing"
                      style={{ backgroundColor: 'var(--hs-accent)' }}
                    />
                  )}
                </Space>
              ),
            },
            {
              value: 'models',
              label: (
                <Space size={6} style={{ paddingInline: 6 }}>
                  <Cube size={15} weight={subTab === 'models' ? 'fill' : 'regular'} />
                  <span>模型管理 ({models.length})</span>
                </Space>
              ),
            },
            {
              value: 'samples',
              label: (
                <Space size={6} style={{ paddingInline: 6 }}>
                  <FolderOpen size={15} weight={subTab === 'samples' ? 'fill' : 'regular'} />
                  <span>
                    样本与错题库{sampleTotalCount > 0 ? ` (${sampleTotalCount})` : ''}
                  </span>
                </Space>
              ),
            },
          ]}
        />

        <div className="hs-hw-pill">
          <Cpu size={15} weight="duotone" style={{ color: 'var(--hs-accent)' }} />
          <span>{hw?.hardware_label || '检测本机硬件中…'}</span>
          <span style={{ opacity: 0.35 }}>|</span>
          <span
            className="hs-status-dot"
            style={{
              backgroundColor:
                hw?.device === 'mps' || hw?.device === 'cuda' ? 'var(--hs-emerald)' : '#f59e0b',
            }}
          />
          <Text strong style={{ fontSize: 12.5 }}>
            {hw?.device_badge || '加载中'}
          </Text>
        </div>
      </div>

      {envOverview && !envReadyForMode && !cudaUpgrade?.running ? (
        <div className="hs-env-banner is-missing">
          <Space size={10} wrap>
            <Warning size={18} weight="fill" style={{ color: '#f59e0b' }} />
            <Text strong>训练组件不可用</Text>
            <Text type="secondary">请检查{envOverview.missing_labels.join('、')}</Text>
          </Space>
          <Button size="small" loading={loadingOverview} onClick={() => void fetchOverview()}>
            刷新状态
          </Button>
        </div>
      ) : hw?.cuda_upgrade_recommended || cudaUpgrade?.running || cudaUpgrade?.succeeded ? (
        <div className="hs-env-banner is-ready">
          <Space size={10} wrap>
            <Lightning size={18} weight="fill" style={{ color: 'var(--hs-accent)' }} />
            <Text strong>{hw?.nvidia_gpu_name || 'NVIDIA GPU'}</Text>
            {cudaUpgrade?.succeeded ? (
              <Text type="success">CUDA 已就绪，重启应用后生效</Text>
            ) : (
              <Text type={cudaUpgrade?.error ? 'warning' : 'secondary'}>
                {cudaUpgrade?.error || (cudaUpgrade?.running
                  ? '安装期间可继续使用 CPU。'
                  : '当前使用 CPU。可选下载 CUDA 加速组件，需要兼容的 NVIDIA 驱动。')}
              </Text>
            )}
          </Space>
          {!cudaUpgrade?.succeeded && (
            <Button
              type="primary"
              size="small"
              loading={startingCudaUpgrade || Boolean(cudaUpgrade?.running)}
              onClick={() => void handleInstallCuda()}
            >
              {cudaUpgrade?.running ? '正在安装 CUDA 加速…' : cudaUpgrade?.error ? '重试安装' : '安装 CUDA 加速'}
            </Button>
          )}
          {cudaUpgrade?.running && <CudaInstallProgress status={cudaUpgrade} />}
        </div>
      ) : null}

      {/* ==================== SUB-TAB 1: 训练 ==================== */}
      {subTab === 'train' && trainView === 'list' && (
        <TrainingJobsListView
          jobs={trainingJobs}
          loading={loadingJobs}
          isAnyBusy={Boolean(isTrainingRunning || isEvalRunning)}
          pausingTrain={pausingTrain}
          resumingTrain={resumingTrain}
          stoppingTrain={stoppingTrain}
          onRefresh={() => void refreshJobLists()}
          onNewTraining={handleNewTraining}
          onOpenLiveMonitor={() => setTrainView('detail')}
          onPauseTraining={() => void handlePauseTraining()}
          onStopTraining={() => void handleStopTraining()}
          onResumeJob={(job) => void handleResumeTraining({ run_id: job.run_id })}
          onReuseParams={handleReuseTrainingJob}
          onEvalJob={handleEvalFromTrainingJob}
          onInspectModel={handleJumpToModelManager}
          onViewLogs={(job) => void handleViewTrainingJobLogs(job)}
        />
      )}

      {subTab === 'train' && trainView === 'detail' && (
        <div>
          <div className="hs-subview-backbar">
            <Space size={10} wrap>
              <Button
                size="small"
                icon={<ArrowLeft size={14} weight="bold" />}
                onClick={() => {
                  setTrainView('list');
                  void refreshJobLists();
                }}
              >
                返回训练任务列表
              </Button>
              <Text strong style={{ fontSize: 13.5 }}>
                {isTrainingRunning
                  ? `实时训练监控 · ${training?.model_name || '运行中'}`
                  : training?.status === 'paused'
                    ? `新建训练 / 断点续训 · ${training.model_name}`
                    : '新建训练任务'}
              </Text>
            </Space>
            <Text type="secondary" style={{ fontSize: 12 }}>
              共有 {trainingJobs.length} 条历史训练记录
            </Text>
          </div>
          <Row gutter={[16, 16]}>
          {/* Left Column: Training Plan & Deck Configuration */}
          <Col xs={24} lg={11}>
            <div className="hs-bezel" style={{ height: '100%' }}>
              <div
                className="hs-bezel-inner"
                style={{ display: 'flex', flexDirection: 'column', gap: 16 }}
              >
                <div>
                  <div className="hs-eyebrow">
                    <Clock size={14} weight="bold" style={{ color: 'var(--hs-accent)' }} />
                    <span>训练计划</span>
                  </div>
                  <div
                    style={{
                      display: 'flex',
                      alignItems: 'center',
                      justifyContent: 'space-between',
                      gap: 10,
                      marginTop: 8,
                      flexWrap: 'wrap',
                    }}
                  >
                    <Text strong style={{ fontSize: 14 }}>
                      你想训练多久？
                    </Text>
                    <Space size={8}>
                      <InputNumber
                        min={2}
                        max={2880}
                        disabled={isTrainingRunning}
                        value={budgetMinutes}
                        onChange={(v) => setBudgetMinutes(Math.max(2, Math.min(2880, Number(v ?? 30))))}
                        addonAfter="分钟"
                        style={{ width: 138 }}
                      />
                    </Space>
                  </div>

                  {/* Quick Time Budget Presets */}
                  <div className="hs-class-chips" style={{ marginTop: 10, marginBottom: 4 }}>
                    {[
                      { label: '30 分钟', value: 30 },
                      { label: '2 小时', value: 120 },
                      { label: '6 小时', value: 360 },
                      { label: '12 小时', value: 720 },
                    ].map((preset) => (
                      <button
                        key={preset.value}
                        type="button"
                        disabled={isTrainingRunning}
                        className={`hs-class-chip ${budgetMinutes === preset.value ? 'active' : ''}`}
                        onClick={() => {
                          setManualPlan(false);
                          setBudgetMinutes(preset.value);
                        }}
                      >
                        {preset.label}
                      </button>
                    ))}
                  </div>
                  <Text type="secondary" style={{ fontSize: 12 }}>
                    到达目标时间后，保存当前轮再停止（最长支持 2880 分钟持续自博弈）。
                  </Text>
                </div>

                {/* Recommended / Custom Plan Summary Card */}
                <div className="hs-plan-card">
                  <div
                    style={{
                      display: 'flex',
                      alignItems: 'center',
                      justifyContent: 'space-between',
                      marginBottom: 8,
                    }}
                  >
                    <Space size={6}>
                      <Text strong style={{ fontSize: 13.5 }}>
                        {manualPlan ? '自定义计划' : '推荐计划'}
                      </Text>
                      {plan?.calibrated && (
                        <Tag bordered={false} color="cyan" style={{ margin: 0, fontSize: 11 }}>
                          本机实测校准
                        </Tag>
                      )}
                    </Space>
                    <Tag
                      bordered={false}
                      color={plan?.exceeds_budget ? 'warning' : 'processing'}
                      style={{ margin: 0, borderRadius: 999, fontWeight: 600 }}
                    >
                      预计约 {plan?.estimated_minutes ?? budgetMinutes} 分钟
                    </Tag>
                  </div>

                  <div className="hs-plan-row">
                    <span className="hs-plan-label">训练方式</span>
                    <Text strong style={{ fontSize: 13 }}>
                      {mode === 'offline' ? '使用已有模拟对局' : '生成模拟对局'}
                    </Text>
                  </div>

                  <div className="hs-plan-row">
                    <span className="hs-plan-label">
                      <span>起始权重</span>
                      <Tooltip title="决定模型从哪份权重继续学习。日常使用推荐权重即可；想接着上次的结果继续练时，再改成上次保存的模型。">
                        <span className="hs-help-dot">?</span>
                      </Tooltip>
                    </span>
                    <Select
                      size="small"
                      disabled={isTrainingRunning}
                      style={{ minWidth: 210, maxWidth: 265, flex: 1 }}
                      value={startModelId || undefined}
                      onChange={(val) => {
                        if (val === IMPORT_TRIGGER_VALUE) {
                          openImportModal('start_weight');
                          return;
                        }
                        setStartModelId(val);
                      }}
                      options={[
                        ...models.map((m) => ({
                          value: m.id,
                          disabled: m.trainable === false || Boolean(m.is_official_ensemble),
                          label: (
                            <Space size={6}>
                              <span style={{ fontWeight: 600 }}>{m.display_name}</span>
                              {(m.trainable === false || m.is_official_ensemble) ? (
                                <Tag
                                  bordered={false}
                                  color="default"
                                  style={{ margin: 0, fontSize: 10.5, lineHeight: '16px' }}
                                >
                                  仅推理
                                </Tag>
                              ) : m.recommended ? (
                                <Tag
                                  bordered={false}
                                  color="processing"
                                  style={{ margin: 0, fontSize: 10.5, lineHeight: '16px' }}
                                >
                                  推荐
                                </Tag>
                              ) : null}
                            </Space>
                          ),
                        })),
                        {
                          value: IMPORT_TRIGGER_VALUE,
                          label: (
                            <span style={{ color: 'var(--hs-accent)', fontWeight: 600 }}>
                              + 导入外部权重文件 (.pt)…
                            </span>
                          ),
                        },
                      ]}
                    />
                  </div>

                  {mode === 'online' && (
                    <div className="hs-plan-row">
                      <span className="hs-plan-label">
                        <span>每轮局数</span>
                        <Tooltip
                          title={`每轮先由 FasterStone 模拟器并行生成 ${
                            plan?.games_per_round ?? gamesPerRound
                          } 局自博弈（${
                            plan?.seeds_per_round ?? Math.floor(gamesPerRound / 2)
                          } 个随机种子，先后手成对交战），再集中更新一次神经网络。`}
                        >
                          <span className="hs-help-dot">?</span>
                        </Tooltip>
                      </span>
                      <Text strong style={{ fontSize: 13 }}>
                        {plan?.games_per_round ?? gamesPerRound} 局 ·{' '}
                        {plan?.seeds_per_round ?? Math.floor(gamesPerRound / 2)} 个种子
                      </Text>
                    </div>
                  )}

                  <div className="hs-plan-row">
                    <span className="hs-plan-label">
                      <span>训练轮数</span>
                      <Tooltip
                        title={`重复「${
                          mode === 'offline' ? '读取记录' : '模拟对局'
                        } → 更新模型 → 保存权重」的轮次。当前计划 ${
                          plan?.rounds ?? rounds
                        } 轮${
                          mode === 'online'
                            ? `，累计约 ${plan?.total_games ?? gamesPerRound * rounds} 局`
                            : ''
                        }；每完成一轮都会落盘保存最新权重。`}
                      >
                        <span className="hs-help-dot">?</span>
                      </Tooltip>
                    </span>
                    <Text strong style={{ fontSize: 13 }}>
                      {plan?.rounds ?? rounds} 轮
                      {mode === 'online'
                        ? ` · 共 ${plan?.total_games ?? gamesPerRound * rounds} 局`
                        : ''}
                    </Text>
                  </div>

                  {plan?.exceeds_budget && (
                    <Alert
                      type="warning"
                      showIcon
                      style={{ marginTop: 10, borderRadius: 9, fontSize: 12 }}
                      message={`手动轮数预计需 ${plan.estimated_minutes} 分钟，超出设定的 ${budgetMinutes} 分钟；到达目标时间后会在保存当前轮后停止。`}
                    />
                  )}
                </div>

                {/* Collapsible Parameter Adjustments */}
                <Collapse
                  size="small"
                  ghost
                  items={[
                    {
                      key: 'advanced',
                      label: (
                        <Space size={6} style={{ fontSize: 12.5, fontWeight: 600 }}>
                          <Sliders size={14} />
                          <span>查看或调整参数</span>
                        </Space>
                      ),
                      children: (
                        <div
                          style={{
                            display: 'flex',
                            flexDirection: 'column',
                            gap: 12,
                            padding: '6px 2px 2px',
                          }}
                        >
                          <div>
                            <Text type="secondary" style={{ fontSize: 12 }}>
                              训练数据来源
                            </Text>
                            <div style={{ marginTop: 5 }}>
                              <Segmented
                                block
                                size="small"
                                disabled={isTrainingRunning}
                                value={mode}
                                onChange={(v) => setMode(v as 'online' | 'offline')}
                                options={[
                                  { label: '生成模拟对局（推荐）', value: 'online' },
                                  { label: '使用已有模拟对局', value: 'offline' },
                                ]}
                              />
                            </div>
                          </div>

                          {mode === 'offline' && (
                            <div>
                              <Text type="secondary" style={{ fontSize: 12 }}>
                                已有对局记录目录 (.jsonl)
                              </Text>
                              <Input
                                size="small"
                                disabled={isTrainingRunning}
                                style={{ marginTop: 4 }}
                                placeholder="留空默认使用最近一次本地模拟生成的 rollouts 目录"
                                value={rolloutDir}
                                onChange={(e) => setRolloutDir(e.target.value)}
                              />
                            </div>
                          )}

                          <div
                            style={{
                              display: 'flex',
                              alignItems: 'center',
                              justifyContent: 'space-between',
                            }}
                          >
                            <Text style={{ fontSize: 12.5 }}>手动调整局数和轮数</Text>
                            <Switch
                              size="small"
                              disabled={isTrainingRunning}
                              checked={manualPlan}
                              onChange={setManualPlan}
                            />
                          </div>

                          {manualPlan && (
                            <Row gutter={10}>
                              {mode === 'online' && (
                                <Col span={12}>
                                  <Text type="secondary" style={{ fontSize: 12 }}>
                                    每轮模拟几局
                                  </Text>
                                  <Select
                                    size="small"
                                    disabled={isTrainingRunning}
                                    style={{ width: '100%', marginTop: 4 }}
                                    value={gamesPerRound}
                                    onChange={setGamesPerRound}
                                    options={ALLOWED_GAMES_PER_ROUND.map((g) => ({
                                      value: g,
                                      disabled: g < (plan?.min_games_per_round || 2),
                                      label: `${g} 局 (${g / 2} 种子)`,
                                    }))}
                                  />
                                </Col>
                              )}
                              <Col span={mode === 'online' ? 12 : 24}>
                                <Text type="secondary" style={{ fontSize: 12 }}>
                                  训练轮数 (1–1000)
                                </Text>
                                <InputNumber
                                  size="small"
                                  min={1}
                                  max={1000}
                                  disabled={isTrainingRunning}
                                  style={{ width: '100%', marginTop: 4 }}
                                  value={rounds}
                                  onChange={(v) =>
                                    setRounds(Math.max(1, Math.min(1000, Number(v ?? 3))))
                                  }
                                />
                              </Col>
                            </Row>
                          )}

                          <div>
                            <Text type="secondary" style={{ fontSize: 12 }}>
                              模型保存名称（可选，最多 64 字，训练后也可随时改名）
                            </Text>
                            <Input
                              size="small"
                              maxLength={64}
                              disabled={isTrainingRunning}
                              style={{ marginTop: 4 }}
                              placeholder="留空默认按卡组与时间命名"
                              value={customModelName}
                              onChange={(e) => setCustomModelName(e.target.value)}
                            />
                          </div>
                        </div>
                      ),
                    },
                  ]}
                />

                {/* Deck Selection (Online Self-Play Mode) */}
                {mode === 'online' && (
                  <>
                    <Divider style={{ margin: '0' }} />
                    <div>
                      <div
                        style={{
                          display: 'flex',
                          alignItems: 'center',
                          justifyContent: 'space-between',
                          gap: 8,
                          marginBottom: 10,
                        }}
                      >
                        <div className="hs-eyebrow">
                          <Sword size={14} weight="bold" style={{ color: 'var(--hs-accent)' }} />
                          <span>训练卡组</span>
                        </div>
                        <Segmented
                          size="small"
                          disabled={isTrainingRunning}
                          value={deckSource}
                          onChange={(v) => setDeckSource(v as 'builtin' | 'custom')}
                          options={[
                            { label: '内置卡组池', value: 'builtin' },
                            { label: '自定义卡组', value: 'custom' },
                          ]}
                        />
                      </div>

                      {deckSource === 'builtin' ? (
                        <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                          <Select
                            showSearch
                            disabled={isTrainingRunning}
                            style={{ width: '100%' }}
                            value={builtinTarget}
                            onChange={setBuiltinTarget}
                            optionFilterProp="searchLabel"
                            options={[
                              {
                                value: ALL_BUILTIN_VALUE,
                                searchLabel: '全池抽样 52 套标准卡组',
                                label: '全池抽样（推荐 · 52 套内置卡组均衡自博弈）',
                              },
                              ...builtinDecks.map((d) => ({
                                value: d.name,
                                searchLabel: `${d.name} ${d.hero_class_zh}`,
                                label: `固定主练 · ${d.name}（${d.hero_class_zh}）`,
                              })),
                            ]}
                          />
                          <div
                            style={{
                              display: 'flex',
                              alignItems: 'center',
                              justifyContent: 'space-between',
                              flexWrap: 'wrap',
                              gap: 8,
                            }}
                          >
                            <Text type="secondary" style={{ fontSize: 12 }}>
                              {builtinTarget === ALL_BUILTIN_VALUE
                                ? `从内置 ${builtinDecks.length || 52} 套卡组均衡抽样 · 本次计划约 ${
                                    plan?.total_games ?? 0
                                  } 局`
                                : `固定主练《${builtinTarget}》· 本次计划约 ${
                                    plan?.total_games ?? 0
                                  } 局`}
                            </Text>
                            {builtinTarget !== ALL_BUILTIN_VALUE && (
                              <Button
                                size="small"
                                type="link"
                                icon={<Eye size={13} />}
                                style={{ paddingInline: 0 }}
                                onClick={() => void openDeckPreview({ builtinName: builtinTarget })}
                              >
                                查看主练卡组内容
                              </Button>
                            )}
                          </div>
                        </div>
                      ) : (
                        <div style={{ display: 'flex', flexDirection: 'column', gap: 9 }}>
                          <Input
                            disabled={isTrainingRunning}
                            maxLength={48}
                            placeholder="卡组名称（若粘贴带 ### 标题的炉石套牌将智能识别）"
                            value={customDeckName}
                            onChange={(e) => setCustomDeckName(e.target.value)}
                          />
                          <Input.TextArea
                            className="hs-deck-textarea"
                            rows={4}
                            disabled={isTrainingRunning}
                            placeholder="直接粘贴炉石剪贴板完整套牌文本（支持 ### 名称、# 注释行与 AAEC... 套牌码）"
                            value={customDeckCode}
                            onChange={(e) => {
                              setCustomDeckCode(e.target.value);
                            }}
                            style={{ fontFamily: 'var(--hs-font-mono)', fontSize: 12 }}
                          />
                          <div
                            style={{
                              display: 'flex',
                              alignItems: 'center',
                              justifyContent: 'space-between',
                              flexWrap: 'wrap',
                              gap: 8,
                            }}
                          >
                            <Space size={8} wrap>
                              <Button
                                size="small"
                                type={isPrimaryValidatedOk ? 'default' : 'primary'}
                                loading={validatingPrimary}
                                disabled={isTrainingRunning || !customDeckCode.trim()}
                                icon={<CheckCircle size={13} />}
                                onClick={() => void handleValidatePrimaryDeck()}
                              >
                                校验卡组
                              </Button>
                              <Button
                                size="small"
                                disabled={isTrainingRunning}
                                onClick={() => {
                                  setCustomDeckName('');
                                  setCustomDeckCode(SAMPLE_CUSTOM_DECK);
                                  void handleValidatePrimaryDeck(SAMPLE_CUSTOM_DECK, '');
                                }}
                              >
                                填入示例
                              </Button>
                            </Space>

                            {isPrimaryValidatedOk && primaryValidation?.decks?.[0] && (
                              <Button
                                size="small"
                                type="link"
                                icon={<Eye size={13} />}
                                style={{ paddingInline: 0 }}
                                onClick={() =>
                                  void openDeckPreview({ deck: primaryValidation.decks[0] })
                                }
                              >
                                查看卡组内容 ({primaryValidation.decks[0].total_cards} 张)
                              </Button>
                            )}
                          </div>

                          {isPrimaryValidatedOk && primaryValidation?.decks?.[0] ? (
                            <Alert
                              type="success"
                              showIcon
                              style={{ borderRadius: 9, fontSize: 12 }}
                              message={`${primaryValidation.decks[0].name} · ${primaryValidation.decks[0].hero_class_zh} · ${primaryValidation.decks[0].format_zh}（${primaryValidation.decks[0].total_cards} 张卡牌，模拟器校验通过）`}
                            />
                          ) : primaryValidation &&
                            !primaryValidation.ok &&
                            customDeckCode.trim() ? (
                            <Alert
                              type="error"
                              showIcon
                              style={{ borderRadius: 9, fontSize: 12 }}
                              message={primaryValidation.error || '套牌码格式或模拟器兼容性校验未通过'}
                            />
                          ) : (
                            <Text type="secondary" style={{ fontSize: 11.5 }}>
                              修改套牌码后需点击「校验卡组」，确保 FasterStone 模拟引擎支持全部卡牌后再开练。
                            </Text>
                          )}

                          <Checkbox
                            disabled={isTrainingRunning}
                            checked={autoEvalAndBind}
                            onChange={(e) => setAutoEvalAndBind(e.target.checked)}
                            style={{ marginTop: 2 }}
                          >
                            <Text style={{ fontSize: 12 }}>
                              训练后自动配对评测，达标后按套牌码绑定至实盘（开局自动切模）
                            </Text>
                          </Checkbox>
                        </div>
                      )}
                    </div>

                    {/* Opponent Configuration (Shown whenever a specific primary deck is selected) */}
                    {hasSpecificPrimaryDeck && (
                      <div
                        style={{
                          padding: '12px 14px',
                          borderRadius: 12,
                          background: 'var(--hs-card-elevated)',
                          border: '1px solid var(--hs-shell-ring)',
                          display: 'flex',
                          flexDirection: 'column',
                          gap: 9,
                        }}
                      >
                        <div
                          style={{
                            display: 'flex',
                            alignItems: 'center',
                            justifyContent: 'space-between',
                            gap: 8,
                            flexWrap: 'wrap',
                          }}
                        >
                          <Text strong style={{ fontSize: 12.5 }}>
                            陪练对手范围
                          </Text>
                          <Select
                            size="small"
                            disabled={isTrainingRunning}
                            style={{ minWidth: 205 }}
                            value={opponentMode}
                            onChange={(v) =>
                              setOpponentMode(v as 'auto' | 'builtin' | 'paste')
                            }
                            options={[
                              { value: 'auto', label: '从内置卡组池智能匹配（推荐）' },
                              { value: 'builtin', label: '指定内置对手卡组' },
                              { value: 'paste', label: '粘贴对手套牌码' },
                            ]}
                          />
                        </div>

                        {opponentMode === 'auto' && (
                          <Text type="secondary" style={{ fontSize: 12 }}>
                            主练卡组将与内置 52 套主流标准卡组轮流先后手对弈，兼顾专精强度与泛化能力。
                          </Text>
                        )}

                        {opponentMode === 'builtin' && (
                          <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
                            <Select
                              mode="multiple"
                              allowClear
                              disabled={isTrainingRunning}
                              placeholder="选择一个或多个需要重点针对的内置对手卡组"
                              style={{ width: '100%' }}
                              value={opponentBuiltinNames}
                              onChange={setOpponentBuiltinNames}
                              options={builtinDecks.map((d) => ({
                                value: d.name,
                                label: `${d.name} (${d.hero_class_zh})`,
                              }))}
                            />
                            {opponentBuiltinNames.length > 0 && (
                              <Space size={6} wrap>
                                {opponentBuiltinNames.slice(0, 4).map((oppName) => (
                                  <Button
                                    key={oppName}
                                    size="small"
                                    type="dashed"
                                    icon={<Eye size={12} />}
                                    onClick={() => void openDeckPreview({ builtinName: oppName })}
                                  >
                                    预览 {oppName}
                                  </Button>
                                ))}
                              </Space>
                            )}
                          </div>
                        )}

                        {opponentMode === 'paste' && (
                          <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                            <Input.TextArea
                              className="hs-deck-textarea"
                              rows={3}
                              disabled={isTrainingRunning}
                              placeholder="支持一次粘贴 1 套或多套对手套牌码（每套包含 AAEC... 代码即可）"
                              value={opponentPasteCodes}
                              onChange={(e) => setOpponentPasteCodes(e.target.value)}
                              style={{ fontFamily: 'var(--hs-font-mono)', fontSize: 11.5 }}
                            />
                            <div
                              style={{
                                display: 'flex',
                                alignItems: 'center',
                                justifyContent: 'space-between',
                                flexWrap: 'wrap',
                                gap: 8,
                              }}
                            >
                              <Button
                                size="small"
                                type={isOpponentValidatedOk ? 'default' : 'primary'}
                                loading={validatingOpponent}
                                disabled={isTrainingRunning || !opponentPasteCodes.trim()}
                                onClick={() => void handleValidateOpponents()}
                              >
                                校验对手
                              </Button>
                              {isOpponentValidatedOk && opponentValidation?.decks && (
                                <Space size={6} wrap>
                                  {opponentValidation.decks.map((od, i) => (
                                    <Button
                                      key={`${od.code}-${i}`}
                                      size="small"
                                      type="link"
                                      style={{ paddingInline: 2 }}
                                      onClick={() => void openDeckPreview({ deck: od })}
                                    >
                                      查看《{od.name}》
                                    </Button>
                                  ))}
                                </Space>
                              )}
                            </div>
                            {isOpponentValidatedOk && opponentValidation?.decks && (
                              <Alert
                                type="success"
                                showIcon
                                style={{ borderRadius: 8, fontSize: 12 }}
                                message={`已识别 ${opponentValidation.decks.length} 套有效对手卡组（每轮至少模拟 ${
                                  opponentValidation.decks.length * 2
                                } 局以覆盖先后手）`}
                              />
                            )}
                          </div>
                        )}
                      </div>
                    )}
                  </>
                )}

                {/* Primary Start CTA */}
                <div style={{ marginTop: 'auto', paddingTop: 4 }}>
                  <Tooltip title={startDisabledReason || undefined}>
                    <Button
                      type="primary"
                      size="large"
                      block
                      loading={startingTrain}
                      disabled={Boolean(startDisabledReason)}
                      icon={<Play size={17} weight="fill" />}
                      onClick={() => void handleStartTraining()}
                      style={{ height: 46, fontWeight: 700, borderRadius: 12 }}
                    >
                      {isTrainingRunning
                        ? '正在训练中…'
                        : deckSource === 'custom' && autoEvalAndBind
                          ? `一键生成「${
                              customDeckName.trim() ||
                              primaryValidation?.decks?.[0]?.name ||
                              '自定义套牌'
                            }」专属模型 (${hw?.start_button_device || 'MPS'})`
                          : `用 ${hw?.start_button_device || 'MPS'} 开练`}
                    </Button>
                  </Tooltip>

                  {latestTrainedModel && (
                    <div
                      style={{
                        marginTop: 9,
                        display: 'flex',
                        alignItems: 'center',
                        justifyContent: 'space-between',
                        fontSize: 12,
                        color: 'var(--hs-text-muted)',
                      }}
                    >
                      <span>最近保存：{latestTrainedModel.display_name}</span>
                      <Button
                        type="link"
                        size="small"
                        style={{ padding: 0, height: 'auto', fontSize: 12 }}
                        onClick={() => handleJumpToModelManager(latestTrainedModel.id)}
                      >
                        前往模型管理 →
                      </Button>
                    </div>
                  )}
                </div>
              </div>
            </div>
          </Col>

          {/* Right Column: Live Progress, Post-Run Saved Card & Training Terminal */}
          <Col xs={24} lg={13}>
            <div style={{ display: 'flex', flexDirection: 'column', gap: 14, height: '100%' }}>
              {/* Progress Card */}
              <div className="hs-bezel">
                <div className="hs-bezel-inner">
                  <div
                    style={{
                      display: 'flex',
                      alignItems: 'center',
                      justifyContent: 'space-between',
                      gap: 10,
                    }}
                  >
                    <Space size={8}>
                      <div className="hs-eyebrow">
                        <Sparkle size={14} weight="fill" style={{ color: 'var(--hs-accent)' }} />
                        <span>训练进度</span>
                      </div>
                      <Tag
                        bordered={false}
                        color={trainStatusTag.color}
                        style={{ margin: 0, borderRadius: 999, fontWeight: 600 }}
                      >
                        {trainStatusTag.text}
                      </Tag>
                    </Space>

                    {isTrainingRunning && (
                      <Space size={6}>
                        <Tooltip title="保存已完成轮次、优化器与历史对手池断点并释放 GPU/CPU，随时可原任务恢复">
                          <Button
                            size="small"
                            loading={pausingTrain || Boolean(training?.pause_requested)}
                            disabled={stoppingTrain}
                            icon={<Pause size={13} weight="fill" />}
                            style={{ borderRadius: 8, fontWeight: 600 }}
                            onClick={() => void handlePauseTraining()}
                          >
                            {training?.pause_requested ? '暂停中' : '暂停训练'}
                          </Button>
                        </Tooltip>
                        <Popconfirm
                          title="确定停止当前训练？"
                          description="已完成轮次保存的模型权重将被保留，当前未完成轮次将立即中止。"
                          okText="停止训练"
                          okButtonProps={{ danger: true }}
                          cancelText="继续训练"
                          onConfirm={() => void handleStopTraining()}
                        >
                          <Button
                            danger
                            size="small"
                            loading={stoppingTrain}
                            icon={<Stop size={13} weight="fill" />}
                            style={{ borderRadius: 8, fontWeight: 600 }}
                          >
                            停止训练
                          </Button>
                        </Popconfirm>
                      </Space>
                    )}

                    {!isTrainingRunning && training?.can_resume && (
                      <Tooltip title="原任务断点续训：延续原学习率衰减、KL 锚点、历史对手池、优化器状态与同一条曲线">
                        <Button
                          type={training.status === 'paused' ? 'primary' : 'default'}
                          size="small"
                          loading={resumingTrain}
                          disabled={isEvalRunning || startingTrain}
                          icon={<Play size={13} weight="fill" />}
                          style={{ borderRadius: 8, fontWeight: 600 }}
                          onClick={() => void handleResumeTraining({ run_id: training.run_id })}
                        >
                          {training.status === 'paused' ? '恢复训练' : '恢复原任务'}
                        </Button>
                      </Tooltip>
                    )}
                  </div>

                  {/* Round Counter & Progress Bar */}
                  <div
                    style={{
                      display: 'flex',
                      alignItems: 'baseline',
                      justifyContent: 'space-between',
                      marginTop: 12,
                    }}
                  >
                    <div className="hs-metric-value">
                      {training?.completed_rounds ?? 0}{' '}
                      <span
                        style={{
                          fontSize: 15,
                          fontWeight: 600,
                          color: 'var(--hs-text-muted)',
                        }}
                      >
                        / {training?.total_rounds || plan?.rounds || 0} 轮
                      </span>
                    </div>
                    <Text
                      strong
                      style={{
                        fontSize: 16,
                        color: 'var(--hs-accent)',
                        fontVariantNumeric: 'tabular-nums',
                      }}
                    >
                      {training?.percent ?? 0}%
                    </Text>
                  </div>

                  <Progress
                    percent={training?.percent ?? 0}
                    showInfo={false}
                    status={
                      isTrainingRunning
                        ? 'active'
                        : training?.status === 'failed'
                          ? 'exception'
                          : training?.status === 'completed'
                            ? 'success'
                            : 'normal'
                    }
                    style={{ marginTop: 6, marginBottom: 6 }}
                  />

                  <div
                    style={{
                      display: 'flex',
                      alignItems: 'center',
                      justifyContent: 'space-between',
                      flexWrap: 'wrap',
                      gap: 8,
                      fontSize: 12.5,
                    }}
                  >
                    <Text type="secondary">
                      {training?.current_text && training.status !== 'idle'
                        ? training.current_text
                        : '设定训练时长与卡组后点击左侧按钮即可在本地启动自博弈进化'}
                    </Text>
                    {training && training.status !== 'idle' && (
                      <Text
                        type="secondary"
                        style={{ fontFamily: 'var(--hs-font-mono)', fontSize: 12 }}
                      >
                        已耗时 {formatDurationHuman(training.elapsed_sec)} / 预算{' '}
                        {training.budget_minutes} 分钟
                      </Text>
                    )}
                  </div>

                  {/* Stage Progress Pills (4-step when custom auto-eval & bind enabled, else 3-step) */}
                  {(deckSource === 'custom' && autoEvalAndBind) || training?.auto_eval_and_bind ? (
                    <>
                      <div className="hs-stage-steps">
                        {(() => {
                          const postPhase = training?.post_bind_phase || '';
                          const preflightDone =
                            isPrimaryValidatedOk || isTrainingRunning || training?.status === 'completed';
                          const trainDone = training?.status === 'completed';
                          const trainActive = isTrainingRunning;
                          const evalActive = postPhase === 'evaluating';
                          const evalDone = postPhase === 'bound' || postPhase === 'not_met';
                          const bindDone = postPhase === 'bound';
                          const steps4 = [
                            { key: 'preflight', label: '1. 卡池预检', isDone: preflightDone, isActive: false },
                            { key: 'train', label: '2. 自博弈微调', isDone: trainDone, isActive: trainActive },
                            { key: 'eval', label: '3. 配对评测', isDone: evalDone, isActive: evalActive },
                            { key: 'bind', label: '4. 绑定实盘', isDone: bindDone, isActive: false },
                          ];
                          return steps4.map((st) => (
                            <div
                              key={st.key}
                              className={`hs-stage-pill ${
                                st.isActive ? 'is-active' : st.isDone ? 'is-done' : ''
                              }`}
                            >
                              {st.isDone && <CheckCircle size={13} weight="fill" />}
                              <span>{st.label}</span>
                            </div>
                          ));
                        })()}
                      </div>
                      <Text type="secondary" style={{ fontSize: 11.5, display: 'block', marginTop: 6 }}>
                        {training?.post_bind_summary ||
                          '达标阈值：相对起始底座配对胜率 ≥ 52%（40 局），达标后自动按套牌码绑定实盘'}
                      </Text>
                    </>
                  ) : (
                    <div className="hs-stage-steps">
                      {[
                        { idx: 0, label: stepOneLabel },
                        { idx: 1, label: '2. 更新模型' },
                        { idx: 2, label: '3. 保存模型' },
                      ].map((st) => {
                        const curStage = training?.stage ?? -1;
                        const isDone =
                          training?.status === 'completed' ||
                          (isTrainingRunning && curStage > st.idx);
                        const isActive = isTrainingRunning && curStage === st.idx;
                        return (
                          <div
                            key={st.idx}
                            className={`hs-stage-pill ${
                              isActive ? 'is-active' : isDone ? 'is-done' : ''
                            }`}
                          >
                            {isDone && <CheckCircle size={13} weight="fill" />}
                            <span>{st.label}</span>
                            {isActive &&
                              st.idx === 0 &&
                              (training?.games_target ?? 0) > 0 && (
                                <span style={{ fontSize: 11.5 }}>
                                  ({training?.games_done}/{training?.games_target})
                                </span>
                              )}
                          </div>
                        );
                      })}
                    </div>
                  )}

                  {/* Latest Round Loss/Timing Metrics Strip */}
                  {latestMetric && (
                    <div
                      style={{
                        marginTop: 12,
                        padding: '8px 12px',
                        borderRadius: 10,
                        background: 'var(--hs-card-elevated)',
                        border: '1px solid var(--hs-shell-ring)',
                        display: 'flex',
                        flexWrap: 'wrap',
                        gap: 14,
                        fontSize: 12,
                        color: 'var(--hs-text-secondary)',
                      }}
                    >
                      <span>
                        最新第 <strong>{latestMetric.round}</strong> 轮指标：
                      </span>
                      <span>
                        策略损失 <code>{latestMetric.pg_loss.toFixed(4)}</code>
                      </span>
                      <span>
                        价值损失 <code>{latestMetric.vf_loss.toFixed(4)}</code>
                      </span>
                      <span>
                        策略熵 <code>{latestMetric.entropy.toFixed(3)}</code>
                      </span>
                      <span>
                        单轮耗时 <code>{latestMetric.round_seconds.toFixed(1)}s</code>
                      </span>
                    </div>
                  )}

                  {/* Failed Error Banner */}
                  {training?.status === 'failed' && training.error && (
                    <Alert
                      type="error"
                      showIcon
                      style={{ marginTop: 12, borderRadius: 10 }}
                      message="训练执行中断"
                      description={training.error}
                    />
                  )}

                  {/* Post-Training / Paused Saved Model Card */}
                  {training?.saved_checkpoint &&
                    (training.status === 'completed' ||
                      training.status === 'stopped' ||
                      training.status === 'paused') && (
                      <div className="hs-saved-card">
                        <div
                          style={{
                            display: 'flex',
                            alignItems: 'center',
                            justifyContent: 'space-between',
                            flexWrap: 'wrap',
                            gap: 8,
                          }}
                        >
                          <Space size={6}>
                            <CheckCircle
                              size={17}
                              weight="fill"
                              style={{ color: 'var(--hs-emerald)' }}
                            />
                            <Text strong style={{ fontSize: 13.5 }}>
                              模型已保存（完成 {training.completed_rounds} 轮 · 共{' '}
                              {training.total_games} 局）
                            </Text>
                          </Space>
                          <Text
                            code
                            style={{ fontSize: 11.5 }}
                            ellipsis={{ tooltip: training.saved_checkpoint_display }}
                          >
                            {training.saved_checkpoint_display}
                          </Text>
                        </div>

                        <div
                          style={{
                            display: 'flex',
                            gap: 8,
                            marginTop: 10,
                            alignItems: 'center',
                          }}
                        >
                          <Input
                            size="small"
                            maxLength={64}
                            value={savedRenameText}
                            onChange={(e) => setSavedRenameText(e.target.value)}
                            placeholder="输入便于识别的模型名称（最多 64 字）"
                            addonBefore="模型名称"
                          />
                          <Button
                            size="small"
                            icon={<FloppyDisk size={13} />}
                            loading={savingInlineRename}
                            onClick={() => void handleInlineSaveModelName()}
                          >
                            保存名称
                          </Button>
                        </div>

                        <Space size={8} wrap style={{ marginTop: 11 }}>
                          {training.can_resume && (
                            <Button
                              size="small"
                              type="primary"
                              loading={resumingTrain}
                              disabled={isEvalRunning || startingTrain}
                              icon={<Play size={13} weight="fill" />}
                              onClick={() => void handleResumeTraining({ run_id: training.run_id })}
                            >
                              恢复训练
                            </Button>
                          )}
                          <Button
                            size="small"
                            type={training.can_resume ? 'default' : 'primary'}
                            icon={<ChartBar size={13} weight="bold" />}
                            onClick={handleJumpToEvalFromTraining}
                          >
                            评测本次训练
                          </Button>
                          <Button
                            size="small"
                            loading={busyModelAction === `activate:${training.model_id}`}
                            onClick={() => void handleActivateInferenceModel(training.model_id)}
                          >
                            设为推理模型
                          </Button>
                          <Button
                            size="small"
                            icon={<FolderOpen size={13} />}
                            onClick={() => handleJumpToModelManager(training.model_id)}
                          >
                            查看位置与备份
                          </Button>
                        </Space>
                      </div>
                    )}
                </div>
              </div>

              {/* Training Log Terminal Card */}
              <div className="hs-bezel" style={{ flex: 1 }}>
                <div className="hs-bezel-inner">
                  <div
                    style={{
                      display: 'flex',
                      alignItems: 'center',
                      justifyContent: 'space-between',
                      flexWrap: 'wrap',
                      gap: 8,
                      marginBottom: 10,
                    }}
                  >
                    <div className="hs-eyebrow">
                      <TerminalWindow size={15} weight="bold" />
                      <Tooltip title={`界面保留最近 ${VISIBLE_TRAINING_LOGS} 条，本次运行的日志写入 train.log`}>
                        <span>训练日志 ({visibleTrainingLogs.length})</span>
                      </Tooltip>
                    </div>
                    <Space size={6}>
                      <Switch
                        size="small"
                        checked={autoScrollLogs}
                        onChange={setAutoScrollLogs}
                        checkedChildren="跟随"
                        unCheckedChildren="暂停"
                      />
                      <Tooltip title="复制训练日志">
                        <Button
                          size="small"
                          icon={<Copy size={13} />}
                          onClick={() => void handleCopyTrainingLogs()}
                        />
                      </Tooltip>
                      <Button
                        size="small"
                        type="text"
                        onClick={() => setExpandedTerminal((v) => !v)}
                      >
                        {expandedTerminal ? '收起高度' : '展开高度'}
                      </Button>
                    </Space>
                  </div>

                  <div
                    className="hs-terminal"
                    ref={trainTerminalRef}
                    style={{ height: expandedTerminal ? 520 : 320 }}
                  >
                    {visibleTrainingLogs.length === 0 ? (
                      <div
                        style={{
                          height: '100%',
                          display: 'flex',
                          alignItems: 'center',
                          justifyContent: 'center',
                          color: 'var(--hs-text-muted)',
                        }}
                      >
                        开始训练后，此处将实时输出 GPU 推理服务、自博弈模拟进度与每轮损失变化
                      </div>
                    ) : (
                      visibleTrainingLogs.map((line) => (
                        <div key={line.seq} className="hs-log-row">
                          <span style={{ color: 'var(--hs-text-muted)', flexShrink: 0 }}>
                            {line.time_str}
                          </span>
                          <span
                            style={{
                              flexShrink: 0,
                              minWidth: 38,
                              fontWeight: 700,
                              color: logTagColor(line.tag),
                            }}
                          >
                            [{line.tag}]
                          </span>
                          <span style={{ flex: 1 }}>{line.message}</span>
                        </div>
                      ))
                    )}
                  </div>
                </div>
              </div>
            </div>
          </Col>
        </Row>
        </div>
      )}

      {/* ==================== SUB-TAB 2: 效果评测 ==================== */}
      {subTab === 'eval' && evalView === 'list' && (
        <EvaluationJobsListView
          jobs={evalJobs}
          loading={loadingJobs}
          stoppingEval={stoppingEval}
          availableModelIds={new Set(models.map((m) => m.id))}
          onRefresh={() => void refreshJobLists()}
          onNewEvaluation={handleNewEvaluation}
          onOpenLiveEval={() => setEvalView('detail')}
          onStopEval={() => void handleStopEvaluation()}
          onOpenReport={(job) => void handleOpenEvalJobReport(job)}
          onRerunEval={handleRerunEvalJob}
          onInspectModel={handleJumpToModelManager}
        />
      )}

      {subTab === 'eval' && evalView === 'detail' && (
        <div>
          <div className="hs-subview-backbar">
            <Space size={10} wrap>
              <Button
                size="small"
                icon={<ArrowLeft size={14} weight="bold" />}
                onClick={() => {
                  setEvalView('list');
                  void refreshJobLists();
                }}
              >
                返回评测任务列表
              </Button>
              <Text strong style={{ fontSize: 13.5 }}>
                {isEvalRunning
                  ? `实时评测中 · ${evaluation?.percent ?? 0}%`
                  : activeEvalReport
                    ? `评测报告 · ${activeEvalReport.before_model_name} → ${activeEvalReport.after_model_name}`
                    : '新建评测任务'}
              </Text>
            </Space>
            <Space size={8}>
              {activeEvalReport && !isEvalRunning && (
                <Button
                  size="small"
                  type="primary"
                  ghost
                  icon={<Plus size={13} weight="bold" />}
                  onClick={handleNewEvaluation}
                >
                  新建评测任务
                </Button>
              )}
              <Text type="secondary" style={{ fontSize: 12 }}>
                共有 {evalJobs.length} 条评测记录
              </Text>
            </Space>
          </div>
          <Row gutter={[16, 16]}>
          <Col span={24}>
            <TrainingLearningCurvePanel
              runs={models.filter(model => model.has_run_backup)}
              runId={curveRunId}
              curve={curve}
              error={curveError}
              disabled={isTrainingRunning || isEvalRunning || startingEval}
              evalBatch={evaluation?.batch || null}
              startingBatch={startingEval}
              onRunChange={handleCurveRunChange}
              onCompare={handleCurveComparison}
              onStartCurveBatch={(modelId, targetRounds) =>
                void handleStartCurveBatch(modelId, targetRounds)
              }
              onInspectReport={handleInspectCurveReport}
            />
          </Col>
          {/* Left: Paired Evaluation Settings */}
          <Col xs={24} lg={9}>
            <div className="hs-bezel" style={{ height: '100%' }} ref={evaluationSettingsRef}>
              <div
                className="hs-bezel-inner"
                style={{ display: 'flex', flexDirection: 'column', gap: 14 }}
              >
                <div className="hs-eyebrow">
                  <ArrowsLeftRight size={14} weight="bold" style={{ color: 'var(--hs-accent)' }} />
                  <span>配对评测设置（同随机种子先后手互换公平对比）</span>
                </div>

                <div>
                  <Text type="secondary" style={{ fontSize: 12 }}>
                    训练前模型（基线）
                  </Text>
                  <Select
                    style={{ width: '100%', marginTop: 4 }}
                    disabled={isEvalRunning}
                    value={beforeModelId || undefined}
                    onChange={setBeforeModelId}
                    options={[
                      ...(beforeModelId && !beforeModelAvailable
                        ? [{
                            value: beforeModelId,
                            label: `${selectedAfterModelForEval?.eval_report?.before_model_name || '原训练基线'}（本机缺少权重）`,
                            disabled: true,
                          }]
                        : []),
                      ...evaluationModels.map((m) => ({
                        value: m.id,
                        label: `${m.display_name} (${m.source_label})`,
                      })),
                    ]}
                  />
                </div>

                <div>
                  <Text type="secondary" style={{ fontSize: 12 }}>
                    训练后模型（待检验）
                  </Text>
                  <Select
                    style={{ width: '100%', marginTop: 4 }}
                    disabled={isEvalRunning}
                    value={afterModelId || undefined}
                    onChange={setAfterModelId}
                    options={evaluationModels.map((m) => ({
                      value: m.id,
                      label: `${m.display_name} (${m.source_label})`,
                    }))}
                  />
                </div>

                {beforeModelId && beforeModelId === afterModelId && (
                  <Alert
                    type="warning"
                    showIcon
                    style={{ borderRadius: 9, fontSize: 12 }}
                    message="请选择两份不同的模型权重进行对比评测"
                  />
                )}

                <div>
                  <Text type="secondary" style={{ fontSize: 12 }}>
                    评测对局范围
                  </Text>
                  <div style={{ marginTop: 5 }}>
                    <Segmented
                      block
                      disabled={isEvalRunning}
                      value={evalScope}
                      onChange={(v) => {
                        const next = v as 'run' | 'deck' | 'pool';
                        setEvalScope(next);
                        if (next === 'deck' && !evalPrimaryDeck && builtinDecks.length > 0) {
                          const matched = builtinDecks.find(
                            (d) => d.name === selectedAfterModelForEval?.primary_deck_label
                          );
                          setEvalPrimaryDeck(matched?.name || builtinDecks[0].name);
                        }
                      }}
                      options={[
                        {
                          label: '沿用训练卡组',
                          value: 'run',
                          disabled: !selectedAfterModelForEval?.has_run_backup,
                        },
                        {
                          label: '指定单卡组',
                          value: 'deck',
                        },
                        {
                          label: '52 套全池',
                          value: 'pool',
                        },
                      ]}
                    />
                  </div>
                  {evalScope === 'deck' && (
                    <div style={{ marginTop: 8, display: 'flex', flexDirection: 'column', gap: 6 }}>
                      <Select
                        showSearch
                        optionFilterProp="label"
                        style={{ width: '100%' }}
                        disabled={isEvalRunning || Boolean(evalCustomDeckCode.trim())}
                        placeholder="选择要定向评测的单一标准卡组（例如：主厨德）"
                        value={evalPrimaryDeck || undefined}
                        onChange={setEvalPrimaryDeck}
                        options={builtinDecks.map((d) => ({
                          value: d.name,
                          label: `${d.name}${d.hero_class_zh ? ` (${d.hero_class_zh})` : ''}`,
                        }))}
                      />
                      <Input
                        size="small"
                        allowClear
                        disabled={isEvalRunning}
                        placeholder="或粘贴自定义 30 张套牌码（留空则测上方选中的内置卡组）"
                        value={evalCustomDeckCode}
                        onChange={(e) => setEvalCustomDeckCode(e.target.value)}
                      />
                    </div>
                  )}
                  <div
                    style={{
                      marginTop: 8,
                      padding: '9px 12px',
                      borderRadius: 10,
                      background: 'var(--hs-card-elevated)',
                      border: '1px solid var(--hs-shell-ring)',
                      fontSize: 12,
                      color: 'var(--hs-text-secondary)',
                    }}
                  >
                    <div>
                      主测卡组：
                      <strong>
                        {evalScope === 'run' && selectedAfterModelForEval?.primary_deck_label
                          ? selectedAfterModelForEval.primary_deck_label
                          : evalScope === 'deck'
                            ? evalCustomDeckCode.trim()
                              ? '自定义粘贴套牌'
                              : evalPrimaryDeck || '请在上方选择要定向评测的卡组'
                            : '内置 52 套标准卡组抽样'}
                      </strong>
                    </div>
                    <div style={{ marginTop: 3 }}>
                      对手范围：
                      <strong>
                        {evalScope === 'run' && selectedAfterModelForEval?.opponent_label
                          ? selectedAfterModelForEval.opponent_label
                          : evalScope === 'deck'
                            ? `内置 ${builtinDecks.length || 52} 套标准卡组池`
                            : '内置 52 套标准卡组抽样'}
                      </strong>
                    </div>
                  </div>
                </div>

                <div>
                  <Text type="secondary" style={{ fontSize: 12 }}>
                    评测规模（每对随机种子双方先后手各打 1 局，种子与训练集严格隔离）
                  </Text>
                  <Select
                    style={{ width: '100%', marginTop: 4 }}
                    disabled={isEvalRunning}
                    value={evalGamesPerModel}
                    onChange={setEvalGamesPerModel}
                    options={[
                      { value: 4, label: '快速冒烟 · 每模型 4 局（2 对同种子先后手）' },
                      { value: 40, label: '快速评测 · 每模型 40 局（20 对同种子先后手）' },
                      { value: 100, label: '均衡评测 · 每模型 100 局（50 对同种子先后手）' },
                      { value: 250, label: '深入复核 · 每模型 250 局（合计 500 局）' },
                      { value: 400, label: '标准评测 · 每模型 400 局（200 个种子）' },
                      { value: 500, label: '深入复核 · 每模型 500 局（合计 1000 局）' },
                    ]}
                  />
                </div>

                <div style={{ marginTop: 'auto', paddingTop: 6 }}>
                  {!isEvalRunning ? (
                    <Button
                      type="primary"
                      size="large"
                      block
                      loading={startingEval}
                      disabled={
                        !beforeModelAvailable ||
                        !afterModelId ||
                        beforeModelId === afterModelId ||
                        (evalScope === 'deck' && !evalPrimaryDeck && !evalCustomDeckCode.trim()) ||
                        isTrainingRunning ||
                        !envOverview?.online_ready
                      }
                      icon={<Play size={16} weight="fill" />}
                      onClick={() => void handleStartEvaluation()}
                      style={{ height: 44, fontWeight: 700, borderRadius: 11 }}
                    >
                      开始评测
                    </Button>
                  ) : (
                    <Button
                      danger
                      type="primary"
                      size="large"
                      block
                      loading={stoppingEval}
                      icon={<Stop size={16} weight="fill" />}
                      onClick={() => void handleStopEvaluation()}
                      style={{ height: 44, fontWeight: 700, borderRadius: 11 }}
                    >
                      停止评测
                    </Button>
                  )}
                </div>
              </div>
            </div>
          </Col>

          {/* Right: Paired Comparison Report */}
          <Col xs={24} lg={15}>
            <div className="hs-bezel" style={{ height: '100%' }}>
              <div className="hs-bezel-inner">
                <div
                  style={{
                    display: 'flex',
                    alignItems: 'center',
                    justifyContent: 'space-between',
                    marginBottom: 12,
                  }}
                >
                  <div className="hs-eyebrow">
                    <ChartBar size={15} weight="bold" style={{ color: 'var(--hs-accent)' }} />
                    <span>对比结果</span>
                  </div>
                  <Tag
                    bordered={false}
                    color={
                      isEvalRunning
                        ? 'processing'
                        : evaluation?.status === 'failed'
                          ? 'error'
                          : activeEvalReport
                            ? 'success'
                            : 'default'
                    }
                    style={{ margin: 0, borderRadius: 999 }}
                  >
                    {isEvalRunning
                      ? `评测中 ${evaluation?.percent ?? 0}%`
                      : evaluation?.status === 'failed'
                        ? '评测失败'
                        : activeEvalReport
                          ? '报告已就绪'
                          : '等待评测'}
                  </Tag>
                </div>

                {isEvalRunning && evaluation && (
                  <div
                    style={{
                      padding: '14px 16px',
                      borderRadius: 12,
                      background: 'var(--hs-card-elevated)',
                      border: '1px solid var(--hs-shell-ring)',
                      marginBottom: 14,
                    }}
                  >
                    <div
                      style={{
                        display: 'flex',
                        justifyContent: 'space-between',
                        fontSize: 13,
                        marginBottom: 6,
                      }}
                    >
                      <Text strong>{evaluation.stage_text || '正在执行配对模拟对局…'}</Text>
                      <Text type="secondary" style={{ fontFamily: 'var(--hs-font-mono)' }}>
                        {evaluation.games_done} / {evaluation.games_total} 局
                      </Text>
                    </div>
                    <Progress percent={evaluation.percent} status="active" showInfo={false} />
                  </div>
                )}

                {evaluation?.status === 'failed' && evaluation.error && (
                  <Alert
                    type="error"
                    showIcon
                    style={{ marginBottom: 14, borderRadius: 10 }}
                    message="评测执行失败"
                    description={evaluation.error}
                  />
                )}

                {activeEvalReport ? (
                  <div>
                    {/* Verdict Banner */}
                    <Alert
                      showIcon
                      type={
                        activeEvalReport.verdict === 'improved'
                          ? 'success'
                          : activeEvalReport.verdict === 'regressed'
                            ? 'warning'
                            : 'info'
                      }
                      style={{ borderRadius: 12 }}
                      message={
                        <Text strong style={{ fontSize: 14.5 }}>
                          {activeEvalReport.verdict_label}
                        </Text>
                      }
                      description={
                        <div style={{ fontSize: 12.5, marginTop: 2 }}>
                          <div>
                            <strong>{activeEvalReport.before_model_name}</strong> →{' '}
                            <strong>{activeEvalReport.after_model_name}</strong>
                          </div>
                          <div style={{ marginTop: 3, opacity: 0.85 }}>
                            有效配对样本：{activeEvalReport.valid_games} 局 / 模型 ·{' '}
                            {activeEvalReport.scope_label} · 配对检验 p ={' '}
                            {activeEvalReport.mcnemar_p.toFixed(3)} · 耗时{' '}
                            {formatDurationHuman(activeEvalReport.elapsed_sec)}
                          </div>
                        </div>
                      }
                    />

                    {/* 3 Core Winrate KPIs */}
                    <div className="hs-eval-kpis">
                      <div className="hs-eval-kpi-cell">
                        <div className="hs-eyebrow">训练前胜率</div>
                        <div className="hs-metric-value">
                          {activeEvalReport.before_winrate.toFixed(1)}%
                        </div>
                        <Text type="secondary" style={{ fontSize: 12 }}>
                          {activeEvalReport.before_wins} 胜 / {activeEvalReport.valid_games} 局
                        </Text>
                      </div>

                      <div className="hs-eval-kpi-cell">
                        <div className="hs-eyebrow">训练后胜率</div>
                        <div
                          className="hs-metric-value"
                          style={{
                            color:
                              activeEvalReport.delta_pp > 0
                                ? 'var(--hs-emerald)'
                                : 'var(--hs-text-primary)',
                          }}
                        >
                          {activeEvalReport.after_winrate.toFixed(1)}%
                        </div>
                        <Text type="secondary" style={{ fontSize: 12 }}>
                          {activeEvalReport.after_wins} 胜 / {activeEvalReport.valid_games} 局
                        </Text>
                      </div>

                      <div className="hs-eval-kpi-cell">
                        <div className="hs-eyebrow">胜率变化</div>
                        <div
                          className="hs-metric-value"
                          style={{
                            color:
                              activeEvalReport.delta_pp > 0
                                ? 'var(--hs-emerald)'
                                : activeEvalReport.delta_pp < 0
                                  ? '#ef4444'
                                  : 'var(--hs-text-primary)',
                          }}
                        >
                          {activeEvalReport.delta_pp >= 0 ? '+' : ''}
                          {activeEvalReport.delta_pp.toFixed(1)} pp
                        </div>
                        <Text type="secondary" style={{ fontSize: 12 }}>
                          百分点净变化
                        </Text>
                      </div>
                    </div>

                    {/* Collapsible Seat Breakdown & Paired Flips */}
                    <Collapse
                      size="small"
                      ghost
                      style={{ marginTop: 12 }}
                      items={[
                        {
                          key: 'seat-detail',
                          label: (
                            <Text strong style={{ fontSize: 12.5 }}>
                              查看先后手胜率与同种子胜负翻转明细
                            </Text>
                          ),
                          children: (
                            <div
                              className="hs-plan-card"
                              style={{ marginTop: 4, padding: '10px 14px' }}
                            >
                              <div className="hs-plan-row">
                                <span className="hs-plan-label">先手胜率</span>
                                <span>
                                  训练前{' '}
                                  <strong>
                                    {activeEvalReport.first_player.before_winrate.toFixed(1)}%
                                  </strong>{' '}
                                  ({activeEvalReport.first_player.before_wins}/
                                  {activeEvalReport.first_player.before_games}) → 训练后{' '}
                                  <strong>
                                    {activeEvalReport.first_player.after_winrate.toFixed(1)}%
                                  </strong>{' '}
                                  ({activeEvalReport.first_player.after_wins}/
                                  {activeEvalReport.first_player.after_games})
                                </span>
                              </div>
                              <div className="hs-plan-row">
                                <span className="hs-plan-label">后手胜率</span>
                                <span>
                                  训练前{' '}
                                  <strong>
                                    {activeEvalReport.second_player.before_winrate.toFixed(1)}%
                                  </strong>{' '}
                                  ({activeEvalReport.second_player.before_wins}/
                                  {activeEvalReport.second_player.before_games}) → 训练后{' '}
                                  <strong>
                                    {activeEvalReport.second_player.after_winrate.toFixed(1)}%
                                  </strong>{' '}
                                  ({activeEvalReport.second_player.after_wins}/
                                  {activeEvalReport.second_player.after_games})
                                </span>
                              </div>
                              <div className="hs-plan-row">
                                <span className="hs-plan-label">同局面胜负翻转</span>
                                <Space size={8} wrap>
                                  <Tag bordered={false} color="success" style={{ margin: 0 }}>
                                    反败为胜 +{activeEvalReport.flipped_l_to_w} 局
                                  </Tag>
                                  <Tag bordered={false} color="error" style={{ margin: 0 }}>
                                    由胜转负 -{activeEvalReport.flipped_w_to_l} 局
                                  </Tag>
                                  <Text type="secondary" style={{ fontSize: 12 }}>
                                    双赢 {activeEvalReport.both_win} · 双输{' '}
                                    {activeEvalReport.both_lose}
                                  </Text>
                                </Space>
                              </div>
                              <div className="hs-plan-row">
                                <span className="hs-plan-label">平均决策耗时</span>
                                <Text code style={{ fontSize: 12 }}>
                                  {activeEvalReport.avg_decision_ms.toFixed(1)} ms / 步
                                </Text>
                              </div>
                            </div>
                          ),
                        },
                      ]}
                    />

                    <EvaluationReportDetails report={activeEvalReport} />

                    {/* Direct Follow-up Actions */}
                    <Divider style={{ margin: '14px 0 12px' }} />
                    <Space size={10} wrap>
                      <Button
                        type="primary"
                        loading={busyModelAction === `activate:${activeEvalReport.after_model_id}`}
                        disabled={!models.some((m) => m.id === activeEvalReport.after_model_id)}
                        onClick={() =>
                          void handleActivateInferenceModel(activeEvalReport.after_model_id)
                        }
                      >
                        设为推理模型
                      </Button>
                      <Button
                        disabled={!models.some((m) => m.id === activeEvalReport.after_model_id)}
                        onClick={() =>
                          handleContinueTrainingFromModel(activeEvalReport.after_model_id)
                        }
                      >
                        用训练后模型继续训练
                      </Button>
                    </Space>
                  </div>
                ) : (
                  <div style={{ padding: '56px 16px' }}>
                    <Empty
                      description={
                        <span style={{ color: 'var(--hs-text-muted)', fontSize: 13 }}>
                          选择训练前与训练后模型并点击左侧「开始评测」，系统将使用完全相同的随机发牌种子做先后手成对模拟检验
                        </span>
                      }
                    />
                  </div>
                )}
              </div>
            </div>
          </Col>
        </Row>
        </div>
      )}

      {/* ==================== SUB-TAB 3: 模型管理 ==================== */}
      {subTab === 'models' && (
        <div>
          <OfficialWeightsCard
            bundle={officialBundle}
            onStatusChange={setOfficialBundle}
            onUpdated={async () => {
              const res = await api.listModels();
              if (res.ok) {
                setModels(res.models || []);
                if (res.official_bundle) setOfficialBundle(res.official_bundle);
              }
              await onRefreshStatus();
              await onRefreshPilot();
            }}
            onActivateOfficial={async () => {
              await handleActivateInferenceModel('official:ensemble');
            }}
          />
        <Row gutter={[16, 16]}>
          {/* Left: Selectable Model Repository List */}
          <Col xs={24} lg={10}>
            <div className="hs-bezel" style={{ height: '100%' }}>
              <div className="hs-bezel-inner">
                <div
                  style={{
                    display: 'flex',
                    alignItems: 'center',
                    justifyContent: 'space-between',
                    gap: 8,
                    marginBottom: 12,
                    flexWrap: 'wrap',
                  }}
                >
                  <div className="hs-eyebrow">
                    <Cube size={15} weight="bold" style={{ color: 'var(--hs-accent)' }} />
                    <span>本地模型库 ({models.length})</span>
                  </div>
                  <Space size={6}>
                    <Button
                      size="small"
                      type="primary"
                      ghost
                      icon={<UploadSimple size={13} weight="bold" />}
                      onClick={() => openImportModal('repository')}
                    >
                      导入模型或备份
                    </Button>
                  </Space>
                </div>

                <div className="hs-model-list">
                  {pageModels.map((item) => {
                    const selected = selectedManagedModel?.id === item.id;
                    const menu: MenuProps = {
                      items: [
                        ...(item.can_resume
                          ? [
                              {
                                key: 'resume',
                                label: '恢复原任务训练',
                                icon: <Play size={15} />,
                                disabled: isTrainingRunning || isEvalRunning,
                              },
                            ]
                          : []),
                        ...(!item.is_official_ensemble
                          ? [{ key: 'rename', label: '重命名', icon: <PencilSimple size={15} /> }]
                          : []),
                        { key: 'reveal', label: '在文件夹中显示', icon: <FolderOpen size={15} /> },
                        { type: 'divider' },
                        {
                          key: 'delete',
                          label: item.is_active_inference ? '删除（请先切换推理模型）' : '删除模型',
                          icon: <Trash size={15} />,
                          danger: true,
                          disabled: item.is_active_inference,
                        },
                      ],
                      onClick: ({ key, domEvent }) => {
                        domEvent.stopPropagation();
                        setSelectedManagedId(item.id);
                        if (key === 'resume') {
                          void handleResumeTraining({ model_id: item.id, run_id: item.run_id });
                        }
                        if (key === 'rename') openRenameModal(item);
                        if (key === 'delete') setDeleteTarget(item);
                        if (key === 'reveal') {
                          void api.revealModelInFinder(item.id).then(res => {
                            if (!res.ok) message.error(res.error || '无法定位权重文件');
                          }).catch(() => message.error('无法定位权重文件'));
                        }
                      },
                    };
                    return (
                      <Dropdown
                        key={item.id}
                        trigger={['contextMenu']}
                        menu={menu}
                      >
                        <div className={`hs-model-item ${selected ? 'is-selected' : ''}`}>
                          <button
                            type="button"
                            className="hs-model-item-summary"
                            onClick={() => setSelectedManagedId(item.id)}
                            aria-pressed={selected}
                          >
                              <div
                                style={{
                                  display: 'flex',
                                  alignItems: 'center',
                                  justifyContent: 'space-between',
                                  gap: 8,
                                }}
                              >
                                <Text strong style={{ fontSize: 13.5 }} ellipsis>
                                  {item.display_name}
                                </Text>
                                <Space size={4} style={{ flexShrink: 0 }}>
                                  {item.can_resume && item.resume_status === 'paused' && (
                                    <Tag
                                      bordered={false}
                                      color="orange"
                                      style={{ margin: 0, fontSize: 11, fontWeight: 600 }}
                                    >
                                      已暂停
                                    </Tag>
                                  )}
                                  {item.is_active_inference && (
                                    <Tag
                                      bordered={false}
                                      color="success"
                                      style={{ margin: 0, fontSize: 11, fontWeight: 600 }}
                                    >
                                      当前推理模型
                                    </Tag>
                                  )}
                                  <Tag
                                    bordered={false}
                                    color={sourceTagColor(item.source)}
                                    style={{ margin: 0, fontSize: 11 }}
                                  >
                                    {item.source_label}
                                  </Tag>
                                </Space>
                              </div>

                              <div
                                style={{
                                  marginTop: 5,
                                  display: 'flex',
                                  justifyContent: 'space-between',
                                  fontSize: 11.5,
                                  color: 'var(--hs-text-muted)',
                                  gap: 8,
                                }}
                              >
                                <span
                                  style={{
                                    overflow: 'hidden',
                                    textOverflow: 'ellipsis',
                                    whiteSpace: 'nowrap',
                                  }}
                                >
                                  {item.primary_deck_label || item.filename}
                                </span>
                                <span style={{ flexShrink: 0 }}>
                                  {item.size_mb.toFixed(1)} MB ·{' '}
                                  {dayjs.unix(item.created_at).format('MM-DD HH:mm')}
                                </span>
                              </div>
                          </button>
                          <Dropdown menu={menu} trigger={['click']}>
                            <Button
                              className="hs-model-item-menu"
                              type="text"
                              size="small"
                              aria-label={`${item.display_name} 的模型操作`}
                              icon={<DotsThreeVertical size={19} weight="bold" />}
                            />
                          </Dropdown>
                        </div>
                      </Dropdown>
                    );
                  })}
                </div>
                {modelPagination}
              </div>
            </div>
          </Col>

          {/* Right: Selected Model Details & Operations */}
          <Col xs={24} lg={14}>
            <div className="hs-bezel" style={{ height: '100%' }}>
              <div className="hs-bezel-inner">
                {selectedManagedModel ? (
                  <div>
                    <div
                      style={{
                        display: 'flex',
                        alignItems: 'flex-start',
                        justifyContent: 'space-between',
                        flexWrap: 'wrap',
                        gap: 10,
                      }}
                    >
                      <div>
                        <Space size={8} wrap>
                          <Title level={5} style={{ margin: 0 }}>
                            {selectedManagedModel.display_name}
                          </Title>
                          <Tag
                            bordered={false}
                            color={sourceTagColor(selectedManagedModel.source)}
                            style={{ margin: 0 }}
                          >
                            {selectedManagedModel.source_label}
                          </Tag>
                          {selectedManagedModel.recommended && (
                            <Tag bordered={false} color="processing" style={{ margin: 0 }}>
                              官方推荐基座
                            </Tag>
                          )}
                          {selectedManagedModel.is_active_inference && (
                            <Tag bordered={false} color="success" style={{ margin: 0 }}>
                              当前推理模型
                            </Tag>
                          )}
                        </Space>
                      </div>

                      {!selectedManagedModel.is_official_ensemble && (
                        <Button
                          size="small"
                          icon={<PencilSimple size={13} />}
                          onClick={() => openRenameModal(selectedManagedModel)}
                        >
                          修改名称
                        </Button>
                      )}
                    </div>

                    <div className="hs-plan-card" style={{ marginTop: 14 }}>
                      <div className="hs-detail-kv">
                        <Text type="secondary">保存位置</Text>
                        <div
                          style={{
                            display: 'flex',
                            alignItems: 'center',
                            justifyContent: 'space-between',
                            gap: 8,
                            flexWrap: 'wrap',
                          }}
                        >
                          <Text
                            code
                            style={{ fontSize: 12, wordBreak: 'break-all' }}
                          >
                            {selectedManagedModel.location_display}
                          </Text>
                          <Space size={6}>
                            <Button
                              size="small"
                              icon={<Copy size={12} />}
                              onClick={async () => {
                                try {
                                  await navigator.clipboard.writeText(
                                    selectedManagedModel.checkpoint_path
                                  );
                                  message.success('已复制完整文件路径');
                                } catch {
                                  message.error('复制路径失败');
                                }
                              }}
                            >
                              复制路径
                            </Button>
                            <Button
                              size="small"
                              icon={<FolderOpen size={13} />}
                              onClick={() =>
                                void api
                                  .revealModelInFinder(selectedManagedModel.id)
                                  .then((r) => {
                                    if (!r.ok && r.error) message.warning(r.error);
                                  })
                              }
                            >
                              定位文件
                            </Button>
                          </Space>
                        </div>
                      </div>

                      <div className="hs-detail-kv">
                        <Text type="secondary">训练卡组</Text>
                        <Text strong>
                          {selectedManagedModel.primary_deck_label || '通用标准卡组（外部导入权重）'}
                        </Text>
                      </div>

                      <div className="hs-detail-kv">
                        <Text type="secondary">陪练对手</Text>
                        <Text>
                          {selectedManagedModel.opponent_label || '内置标准卡组池'}
                        </Text>
                      </div>

                      <div className="hs-detail-kv">
                        <Text type="secondary">训练记录</Text>
                        <Space size={6} wrap>
                          <Text>
                            {selectedManagedModel.rounds > 0
                              ? selectedManagedModel.can_resume &&
                                (selectedManagedModel.planned_rounds || 0) > selectedManagedModel.rounds
                                ? `已完成 ${selectedManagedModel.rounds} / ${selectedManagedModel.planned_rounds} 轮 · 累计 ${selectedManagedModel.total_games} 局`
                                : `完成 ${selectedManagedModel.rounds} 轮 · 累计 ${selectedManagedModel.total_games} 局`
                              : selectedManagedModel.is_official_ensemble
                                ? '官方冠军异构 8 模型集成（文本 Transformer + AutoStoneNet）'
                              : selectedManagedModel.is_portable
                                ? `便携推理包（免源码自包含${selectedManagedModel.custom_layers?.length ? ` · 含自定义层 ${selectedManagedModel.custom_layers.join(', ')}` : ''}）`
                                : '预训练基座 / 单文件导入'}
                            {' · '}
                            体积 {selectedManagedModel.size_mb.toFixed(1)} MB ·{' '}
                            {dayjs.unix(selectedManagedModel.created_at).format('YYYY-MM-DD HH:mm')}
                          </Text>
                          {selectedManagedModel.can_resume && (
                            <Tag bordered={false} color="orange" style={{ margin: 0 }}>
                              {selectedManagedModel.resume_status === 'paused' ? '已暂停 · 可恢复' : '未完成 · 可恢复'}
                            </Tag>
                          )}
                        </Space>
                      </div>

                      {!selectedManagedModel.is_official_ensemble && (
                        <div className="hs-detail-kv">
                          <Text type="secondary">实盘绑定</Text>
                          {selectedManagedModel.bound_deck_code ? (
                            <Space size={8} wrap>
                              <Tag bordered={false} color="success" style={{ margin: 0 }}>
                                套牌专属 · {selectedManagedModel.bound_deck_name || '自定义套牌'}
                              </Tag>
                              <Text code style={{ fontSize: 11 }}>
                                {selectedManagedModel.bound_deck_code.slice(0, 18)}…
                              </Text>
                              <Button
                                size="small"
                                type="link"
                                danger
                                style={{ padding: 0, height: 'auto', fontSize: 12 }}
                                onClick={async () => {
                                  const res = await api.unbindModelDeck(selectedManagedModel.id);
                                  if (res.ok && res.models) {
                                    setModels(res.models);
                                    message.success('已解除套牌码绑定');
                                  } else {
                                    message.error(res.error || '解除绑定失败');
                                  }
                                }}
                              >
                                解除绑定
                              </Button>
                            </Space>
                          ) : (
                            <Space size={8} wrap>
                              <Text type="secondary" style={{ fontSize: 12.5 }}>
                                未绑定特定套牌码
                              </Text>
                              <Button
                                size="small"
                                type="link"
                                style={{ padding: 0, height: 'auto', fontSize: 12 }}
                                onClick={() => {
                                  setBindDeckModalModel(selectedManagedModel);
                                  setBindDeckCodeInput('');
                                  setBindDeckNameInput(selectedManagedModel.primary_deck_label || '');
                                }}
                              >
                                绑定套牌码 →
                              </Button>
                            </Space>
                          )}
                        </div>
                      )}

                      <div className="hs-detail-kv">
                        <Text type="secondary">评测摘要</Text>
                        {selectedManagedModel.has_saved_eval && selectedManagedModel.eval_report ? (
                          <Space size={8} wrap>
                            <Tag
                              bordered={false}
                              color={
                                selectedManagedModel.eval_report.verdict === 'improved'
                                  ? 'success'
                                  : selectedManagedModel.eval_report.verdict === 'regressed'
                                    ? 'warning'
                                    : 'processing'
                              }
                              style={{ margin: 0 }}
                            >
                              {selectedManagedModel.eval_report.verdict_label}
                            </Tag>
                            <Text style={{ fontSize: 12.5 }}>
                              胜率 {selectedManagedModel.eval_report.after_winrate.toFixed(1)}%（
                              {selectedManagedModel.eval_report.delta_pp >= 0 ? '+' : ''}
                              {selectedManagedModel.eval_report.delta_pp.toFixed(1)} pp ·{' '}
                              {selectedManagedModel.eval_report.valid_games} 局）
                            </Text>
                            <Button
                              size="small"
                              type="link"
                              style={{ padding: 0, height: 'auto' }}
                              onClick={() => {
                                if (selectedManagedModel.eval_report?.before_model_id) {
                                  setBeforeModelId(
                                    selectedManagedModel.eval_report.before_model_id
                                  );
                                }
                                setAfterModelId(selectedManagedModel.id);
                                if (selectedManagedModel.has_run_backup) setCurveRunId(selectedManagedModel.id);
                                setEvalScope(
                                  selectedManagedModel.eval_report?.scope === 'run'
                                    ? 'run'
                                    : selectedManagedModel.eval_report?.scope === 'deck'
                                      ? 'deck'
                                      : 'pool'
                                );
                                if (
                                  selectedManagedModel.eval_report?.scope === 'deck' &&
                                  selectedManagedModel.eval_report?.primary_deck_label
                                ) {
                                  setEvalPrimaryDeck(selectedManagedModel.eval_report.primary_deck_label);
                                }
                                setEvalGamesPerModel(selectedManagedModel.eval_report?.games_per_model || 40);
                                setSelectedEvalReport(selectedManagedModel.eval_report || null);
                                setEvalView('detail');
                                onChangeSubTab('eval');
                              }}
                            >
                              查看评测详情 →
                            </Button>
                          </Space>
                        ) : (
                          <Space size={8}>
                            <Text type="secondary">尚未执行配对评测</Text>
                            {!selectedManagedModel.recommended && (
                              <Button
                                size="small"
                                type="link"
                                style={{ padding: 0, height: 'auto' }}
                                onClick={() => {
                                  const baseId =
                                    selectedManagedModel.start_model_id ||
                                    models.find((m) => m.recommended)?.id ||
                                    models[0]?.id ||
                                    '';
                                  if (baseId && baseId !== selectedManagedModel.id) {
                                    setBeforeModelId(baseId);
                                  }
                                  setAfterModelId(selectedManagedModel.id);
                                  if (selectedManagedModel.has_run_backup) setCurveRunId(selectedManagedModel.id);
                                  const matchedBuiltin = builtinDecks.find(
                                    (d) => d.name === selectedManagedModel.primary_deck_label
                                  );
                                  if (selectedManagedModel.has_run_backup) {
                                    setEvalScope('run');
                                  } else if (matchedBuiltin) {
                                    setEvalScope('deck');
                                    setEvalPrimaryDeck(matchedBuiltin.name);
                                    setEvalCustomDeckCode('');
                                  } else {
                                    setEvalScope('pool');
                                  }
                                  setSelectedEvalReport(null);
                                  setEvalView('detail');
                                  onChangeSubTab('eval');
                                }}
                              >
                                去评测 →
                              </Button>
                            )}
                          </Space>
                        )}
                      </div>
                    </div>

                    {/* Action Buttons */}
                    <Divider style={{ margin: '16px 0 14px' }} />
                    <Space size={9} wrap>
                      {!selectedManagedModel.is_active_inference ? (
                        <Button
                          type="primary"
                          loading={busyModelAction === `activate:${selectedManagedModel.id}`}
                          onClick={() =>
                            void handleActivateInferenceModel(selectedManagedModel.id)
                          }
                        >
                          设为推理模型
                        </Button>
                      ) : selectedManagedModel.source !== 'official' ? (
                        <Button
                          loading={busyModelAction === 'revert_official'}
                          onClick={() => void handleRevertToOfficial()}
                        >
                          切回官方权重
                        </Button>
                      ) : null}

                      {selectedManagedModel.can_resume && (
                        <Tooltip title="从断点原地续跑：保留原学习率衰减、KL 锚点、历史对手池、优化器状态与同一条曲线">
                          <Button
                            icon={<Play size={13} weight="fill" />}
                            loading={resumingTrain}
                            disabled={isTrainingRunning || isEvalRunning}
                            onClick={() =>
                              void handleResumeTraining({
                                model_id: selectedManagedModel.id,
                                run_id: selectedManagedModel.run_id,
                              })
                            }
                          >
                            恢复原任务训练
                          </Button>
                        </Tooltip>
                      )}

                      {selectedManagedModel.is_official_ensemble ? (
                        <Tooltip title="官方冠军集成为冻结的多模型异构集成，用于实盘与只读推理；本地自博弈微调请以单权重 .pt 为起点">
                          <Button icon={<Play size={13} />} disabled>
                            作为起始权重继续训练
                          </Button>
                        </Tooltip>
                      ) : selectedManagedModel.is_portable ? (
                        <Tooltip title="便携推理包（.zip）仅支持推理与配对评测，不支持作为续训起点">
                          <Button icon={<Play size={13} />} disabled>
                            作为起始权重继续训练
                          </Button>
                        </Tooltip>
                      ) : (
                        <Button
                          icon={<Play size={13} />}
                          onClick={() => handleContinueTrainingFromModel(selectedManagedModel.id)}
                        >
                          作为起始权重继续训练
                        </Button>
                      )}

                      {!selectedManagedModel.is_official_ensemble && (
                        <Button
                          icon={<DownloadSimple size={14} />}
                          onClick={() => void handleExportModel(selectedManagedModel.id, 'weight')}
                        >
                          {selectedManagedModel.is_portable ? '导出便携包 (.zip)' : '导出权重 (.pt)'}
                        </Button>
                      )}

                      {selectedManagedModel.has_run_backup && (
                        <Tooltip title="打包导出权重、自定义卡组池、训练配置、日志与评测报告，方便跨设备迁移与完整恢复">
                          <Button
                            icon={<DownloadSimple size={14} />}
                            onClick={() => void handleExportModel(selectedManagedModel.id, 'backup')}
                          >
                            备份整次训练 (.zip)
                          </Button>
                        </Tooltip>
                      )}
                    </Space>
                  </div>
                ) : (
                  <Empty description="暂无可用模型" />
                )}
              </div>
            </div>
          </Col>
        </Row>
        </div>
      )}

      {/* ==================== SUB-TAB 4: 样本与错题库 ==================== */}
      {subTab === 'samples' && (
        <SampleLibraryPanel onTrainWithHandoff={handleTrainFromSampleHandoff} />
      )}

      {/* ==================== MODAL 1: Deck Card-List Preview ==================== */}
      <Modal
        open={previewModalOpen}
        onCancel={() => setPreviewModalOpen(false)}
        title={
          previewDeckData ? (
            <Space size={8} wrap>
              <span>套牌明细 · {previewDeckData.name}</span>
              <Tag bordered={false} color="processing" style={{ margin: 0 }}>
                {previewDeckData.hero_class_zh}
              </Tag>
              <Tag bordered={false} style={{ margin: 0 }}>
                {previewDeckData.format_zh}
              </Tag>
              <Tag bordered={false} color="success" style={{ margin: 0 }}>
                {previewDeckData.total_cards} 张 ({previewDeckData.unique_cards} 种)
              </Tag>
            </Space>
          ) : (
            '套牌卡牌明细'
          )
        }
        width={560}
        footer={
          previewDeckData
            ? [
                <Button
                  key="copy"
                  icon={<Copy size={14} />}
                  onClick={async () => {
                    try {
                      await navigator.clipboard.writeText(
                        `### ${previewDeckData.name}\n${previewDeckData.code}`
                      );
                      message.success('已复制套牌代码');
                    } catch {
                      message.error('复制失败');
                    }
                  }}
                >
                  复制套牌码
                </Button>,
                <Button key="close" type="primary" onClick={() => setPreviewModalOpen(false)}>
                  关闭
                </Button>,
              ]
            : null
        }
      >
        {previewLoading ? (
          <div style={{ padding: 28, textAlign: 'center' }}>
            <Text type="secondary">正在解析套牌卡牌列表…</Text>
          </div>
        ) : previewDeckData ? (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
            <div className="hs-card-list-scroll">
              {previewDeckData.cards.map((card) => (
                <DeckCardRowItem key={`${card.dbf_id}-${card.id}`} card={card} />
              ))}

              {previewDeckData.sideboards && previewDeckData.sideboards.length > 0 && (
                <>
                  <Divider plain style={{ margin: '8px 0 4px', fontSize: 12 }}>
                    奇利亚斯模块 / 乐队经理副牌
                  </Divider>
                  {previewDeckData.sideboards.map((sb) => (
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

      {/* ==================== MODAL 2: Import .pt Weight or .zip Backup ==================== */}
      <Modal
        open={importModalOpen}
        onCancel={() => setImportModalOpen(false)}
        onOk={() => void handleConfirmImport()}
        confirmLoading={importingBusy}
        okText="开始导入"
        cancelText="取消"
        title={
          importTargetRole === 'start_weight'
            ? '导入外部起始权重 (.pt)'
            : '导入模型权重 (.pt)、便携推理包或训练备份 (.zip)'
        }
      >
        <div style={{ display: 'flex', flexDirection: 'column', gap: 12, marginTop: 8 }}>
          <Alert
            type="info"
            showIcon
            style={{ borderRadius: 10, fontSize: 12 }}
            message={
              importTargetRole === 'start_weight'
                ? '导入的 .pt 文件将通过 HearthPilot 网络架构校验，并设为本次训练的起始权重（不会替换当前推理模型）。'
                : '支持单文件权重 (.pt)、便携推理模型包 (.zip，免源码直接推理与评测) 或「备份整次训练」压缩包 (.zip)，导入不会覆盖当前推理模型。'
            }
          />

          <input
            ref={fileInputRef}
            type="file"
            accept={importTargetRole === 'start_weight' ? '.pt' : '.pt,.zip'}
            style={{ display: 'none' }}
            onChange={(e) => {
              const f = e.target.files?.[0] || null;
              setImportFile(f);
              if (f && !importCustomName && !/\.zip$/i.test(f.name)) {
                setImportCustomName(
                  f.name
                    .replace(/\.pt$/i, '')
                    .slice(0, 64)
                );
              }
              e.target.value = '';
            }}
          />

          <div
            style={{
              padding: '18px 16px',
              borderRadius: 12,
              border: '1px dashed var(--hs-shell-ring)',
              background: 'var(--hs-card-elevated)',
              textAlign: 'center',
              cursor: 'pointer',
            }}
            onClick={() => fileInputRef.current?.click()}
          >
            <Plus size={22} style={{ color: 'var(--hs-accent)', marginBottom: 6 }} />
            <div style={{ fontWeight: 600, fontSize: 13 }}>
              {importFile ? importFile.name : '点击选择本地 .pt 或 .zip 文件'}
            </div>
            <Text type="secondary" style={{ fontSize: 12 }}>
              {importFile
                ? `文件大小 ${(importFile.size / (1024 * 1024)).toFixed(2)} MB（点击可重新选择）`
                : '系统将验证张量词表与 AutoStoneNet 网络层兼容性'}
            </Text>
          </div>

          <div>
            <Text type="secondary" style={{ fontSize: 12 }}>
              显示名称（可选，最多 64 字）
            </Text>
            <Input
              maxLength={64}
              showCount
              style={{ marginTop: 4 }}
              placeholder="留空则默认使用备份内名称或文件名"
              value={importCustomName}
              onChange={(e) => setImportCustomName(e.target.value)}
            />
          </div>
        </div>
      </Modal>

      {/* ==================== MODAL 3: Rename Model ==================== */}
      <Modal
        open={renameModalOpen}
        onCancel={() => setRenameModalOpen(false)}
        onOk={() => void handleConfirmModalRename()}
        confirmLoading={renamingBusy}
        okText="保存名称"
        cancelText="取消"
        title="修改模型显示名称"
      >
        <div style={{ marginTop: 10 }}>
          <Text type="secondary" style={{ fontSize: 12 }}>
            新名称将同步更新至模型管理、起始权重下拉框、效果评测及 AI 实测台（最多 64 个字符）：
          </Text>
          <Input
            maxLength={64}
            showCount
            style={{ marginTop: 8 }}
            value={renameModalValue}
            onChange={(e) => setRenameModalValue(e.target.value)}
            onPressEnter={() => void handleConfirmModalRename()}
          />
        </div>
      </Modal>
      <Modal
        open={deleteTarget !== null}
        title={deleteTarget ? `删除「${deleteTarget.display_name}」？` : '删除模型'}
        okText="永久删除"
        okButtonProps={{ danger: true }}
        confirmLoading={deletingModel}
        cancelText="取消"
        cancelButtonProps={{ disabled: deletingModel }}
        closable={!deletingModel}
        maskClosable={!deletingModel}
        keyboard={!deletingModel}
        onCancel={() => { if (!deletingModel) setDeleteTarget(null); }}
        onOk={() => void handleDeleteModel()}
      >
        {deleteTarget?.has_run_backup
          ? '将删除模型权重、中间轮次和本次训练归档。'
          : '将从本机模型库中永久删除这份权重。'}
      </Modal>

      {/* ==================== MODAL 4: Historical Training Log Viewer ==================== */}
      <Modal
        open={historyLogModal.open}
        onCancel={() => setHistoryLogModal((prev) => ({ ...prev, open: false }))}
        footer={
          <Space>
            <Button
              size="small"
              icon={<Copy size={13} />}
              disabled={historyLogModal.lines.length === 0}
              onClick={async () => {
                const text = historyLogModal.lines
                  .map((l) => `[${l.time_str}] [${l.tag}] ${l.message}`)
                  .join('\n');
                try {
                  await navigator.clipboard.writeText(text);
                  message.success('已复制历史训练日志到剪贴板');
                } catch {
                  message.error('复制失败');
                }
              }}
            >
              复制全部
            </Button>
            <Button
              type="primary"
              size="small"
              onClick={() => setHistoryLogModal((prev) => ({ ...prev, open: false }))}
            >
              关闭
            </Button>
          </Space>
        }
        width={760}
        title={
          <Space size={8}>
            <TerminalWindow size={16} weight="bold" style={{ color: 'var(--hs-accent)' }} />
            <span>{historyLogModal.title || '历史训练日志'}</span>
          </Space>
        }
      >
        <div className="hs-terminal" style={{ height: 420, marginTop: 8 }}>
          {historyLogModal.loading ? (
            <div
              style={{
                height: '100%',
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'center',
                color: 'var(--hs-text-muted)',
              }}
            >
              正在读取训练日志…
            </div>
          ) : historyLogModal.lines.length === 0 ? (
            <div
              style={{
                height: '100%',
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'center',
                color: 'var(--hs-text-muted)',
              }}
            >
              该训练任务暂无可展示的日志内容
            </div>
          ) : (
            historyLogModal.lines.map((line) => (
              <div key={line.seq} className="hs-log-row">
                <span style={{ color: 'var(--hs-text-muted)', flexShrink: 0 }}>
                  {line.time_str}
                </span>
                <span
                  style={{
                    flexShrink: 0,
                    minWidth: 38,
                    fontWeight: 700,
                    color: logTagColor(line.tag),
                  }}
                >
                  [{line.tag}]
                </span>
                <span style={{ flex: 1 }}>{line.message}</span>
              </div>
            ))
          )}
        </div>
      </Modal>

      <Modal
        open={Boolean(bindDeckModalModel)}
        title={`将模型「${bindDeckModalModel?.display_name || ''}」绑定至套牌码`}
        okText="确认绑定"
        cancelText="取消"
        confirmLoading={bindingDeckBusy}
        onCancel={() => setBindDeckModalModel(null)}
        onOk={async () => {
          if (!bindDeckModalModel) return;
          const code = bindDeckCodeInput.trim();
          if (!code) {
            message.warning('请粘贴 30 张炉石套牌码');
            return;
          }
          setBindingDeckBusy(true);
          try {
            const res = await api.bindModelDeck({
              model_id: bindDeckModalModel.id,
              deck_code: code,
              deck_name: bindDeckNameInput.trim(),
              auto_switch: true,
            });
            if (!res.ok) {
              message.error(res.error || '绑定套牌失败');
              return;
            }
            if (res.models) setModels(res.models);
            setBindDeckModalModel(null);
            message.success('已绑定套牌码，实盘开局检测到同套牌将自动切换此模型');
          } catch (err) {
            message.error(err instanceof Error ? err.message : '绑定异常');
          } finally {
            setBindingDeckBusy(false);
          }
        }}
        width={520}
      >
        <Space direction="vertical" size={10} style={{ width: '100%' }}>
          <Text type="secondary" style={{ fontSize: 12 }}>
            绑定后，在「实测与录制台」开启自动识别时，只要炉石开局使用同一套 30 张构筑（兼容不同英雄皮肤），系统将自动切换到该专属模型。
          </Text>
          <Input
            placeholder="套牌显示名（如：标准邪恶 DK）"
            value={bindDeckNameInput}
            onChange={(e) => setBindDeckNameInput(e.target.value)}
          />
          <Input.TextArea
            rows={4}
            placeholder="### 标准邪恶 DK&#10;AAECAfHhBA..."
            value={bindDeckCodeInput}
            onChange={(e) => setBindDeckCodeInput(e.target.value)}
            style={{ fontFamily: 'var(--hs-font-mono)', fontSize: 12 }}
          />
        </Space>
      </Modal>
    </div>
  );
};
