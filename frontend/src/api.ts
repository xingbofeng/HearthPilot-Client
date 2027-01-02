import type {
  ArenaConfig,
  ArenaPublicStatsInfo,
  ArenaStatusResponse,
  AutoSurrenderConfig,
  ConcedeConfig,
  ControlHandoffSnapshot,
  ControlPillPayload,
  DecodedDeckDetail,
  DeckValidationResponse,
  DelaysConfig,
  EnvStatusResponse,
  EvaluationJobStatus,
  EvaluationJobSummary,
  ExternalPluginItem,
  HearthPilotEndpointInfo,
  HumanLikeConfig,
  UserPriorityConfig,
  LiveDeckPreflightResult,
  LogEntry,
  LogPage,
  MacPermissionsState,
  ManagedModelItem,
  PairedEvaluationReport,
  PluginsOverviewResponse,
  RankStopConfig,
  RegionsPreviewResponse,
  ResidentConfig,
  SampleBenchmarkRunResponse,
  SampleMatchDetail,
  SampleMatchSummary,
  SamplesListResponse,
  SampleStorageStats,
  SampleTrainingHandoff,
  SelfCheckResult,
  StatusSnapshot,
  ThemeMode,
  TrackerArenaHighWinsResponse,
  TrackerConfig,
  TrackerDashboardResponse,
  TrackerOverlayPayload,
  TrackerStandardMetaDecksResponse,
  TrackerStateResponse,
  TrainingCudaUpgradeStatus,
  TrainingJobStatus,
  TrainingJobSummary,
  TrainingLearningCurve,
  TrainingLogLine,
  OfficialBundleStatus,
  TrainingOverviewResponse,
  TrainingPlanRecommendation,
} from './types';
import type { OverlayData } from './matchView';

declare global {
  interface Window {
    __HS_BACKEND_URL__?: string;
    hsDesktop?: {
      isElectron: boolean;
      updateOverlay?: (data: OverlayData | null) => void;
      onOverlay?: (receive: (data: OverlayData) => void) => () => void;
      overlayLayout?: (
        height: number,
        interactiveRects: DOMRectInit | DOMRectInit[] | null,
        viewportWidth: number
      ) => void;
      updateControlPill?: (data: ControlPillPayload | null) => void;
      onControlPill?: (receive: (data: ControlPillPayload | null) => void) => () => void;
      controlPillLayout?: (width: number, height: number) => void;
      controlPillMove?: (dx: number, dy: number) => void;
      controlPillCommit?: () => void;
      controlPillResetPos?: () => Promise<{ ok: boolean }>;
      resetControlPillPos?: () => Promise<{ ok: boolean }>;
      syncControlHotkey?: (payload: { enabled: boolean; hotkey: string }) => Promise<{
        ok: boolean;
        registered?: boolean;
        accelerator?: string;
      }>;
      onControlHandoffTriggered?: (callback: () => void) => () => void;
      controlHandoff?: (payload: {
        action: 'return_to_ai' | 'yield' | 'lock' | 'unlock' | 'toggle_lock' | 'toggle' | 'ignore_rope';
        source?: string;
        reason?: string;
      }) => Promise<ApiResult & { control_handoff?: ControlHandoffSnapshot }>;
      openExternalUrl?: (url: string) => Promise<{ ok: boolean }>;
      updateTrackerOverlay?: (data: TrackerOverlayPayload | null) => void;
      onTrackerOverlay?: (receive: (data: TrackerOverlayPayload | null) => void) => () => void;
      onTrackerCursor?: (receive: (pt: { x: number; y: number } | null) => void) => () => void;
      trackerDragRects?: (rects: DOMRectInit[]) => void;
      trackerCommitOffset?: (payload: Record<string, { x: number; y: number }>) => void;
      trackerSecretExclude?: (payload: { card_id?: string; reset?: boolean }) => Promise<{
        ok: boolean;
        card_id?: string;
        excluded?: boolean;
      }>;
      onTrackerOffsetCommitted?: (
        callback: (payload: Record<string, { x: number; y: number }>) => void
      ) => () => void;
      platform: string;
      softwareRenderActive?: boolean;
      initialAlwaysRunAsAdmin?: boolean;
      backendUrl?: string;
      initialThemeMode?: ThemeMode | null;
      initialAgreementVersion?: string | null;
      acceptUserAgreement?: (version: string) => Promise<{
        ok: boolean;
        userAgreementVersion?: string;
      }>;
      quitApp?: () => Promise<{ ok: boolean }>;
      notifyThemeChanged?: (isDark: boolean) => void;
      saveThemeMode?: (mode: ThemeMode, isDark: boolean) => void;
      getUiPreferences?: () => Promise<{
        ok: boolean;
        alwaysRunAsAdmin: boolean;
        isAdmin: boolean;
        softwareRenderActive?: boolean;
        userAgreementVersion?: string;
      }>;
      setAlwaysRunAsAdmin?: (enabled: boolean) => Promise<{
        ok: boolean;
        alwaysRunAsAdmin: boolean;
        isAdmin: boolean;
      }>;
      onUiPreferencesChanged?: (
        callback: (prefs: { alwaysRunAsAdmin?: boolean }) => void
      ) => () => void;
      rpcInvoke?: (req: {
        method?: string;
        path: string;
        body?: unknown;
        timeoutMs?: number;
      }) => Promise<unknown>;
      getPathForFile?: (file: File) => string;
      pickDirectory?: (title?: string, defaultPath?: string) => Promise<string>;
      pickFile?: (title?: string, defaultPath?: string, extensions?: string[]) => Promise<string>;
      openPath?: (targetPath: string) => Promise<{ ok: boolean; path?: string; error?: string }>;
      exportModel?: (
        modelId: string,
        kind: 'weight' | 'backup'
      ) => Promise<{ ok: boolean; canceled?: boolean; savedPath?: string; message?: string; error?: string }>;
      exportSamplesZip?: (
        matchIds: string[]
      ) => Promise<{
        ok: boolean;
        canceled?: boolean;
        savedPath?: string;
        match_count?: number;
        redactions?: number;
        redaction_clean?: boolean;
        message?: string;
        error?: string;
      }>;
      probeEnv?: () => Promise<EnvStatusResponse>;
      installEnv?: (mirror: string, boxOnly?: boolean) => Promise<{
        ok: boolean;
        ready: boolean;
        status?: EnvStatusResponse;
        error?: string | null;
      }>;
      enterCockpit?: (destination?: 'training') => Promise<{ ok: boolean }>;
      openEnvWizard?: () => Promise<{ ok: boolean }>;
      checkMacPermissions?: () => Promise<MacPermissionsState>;
      requestMacPermission?: (kind: 'accessibility' | 'screen' | 'all') => Promise<{
        ok: boolean;
        accessibility: boolean;
        screen: boolean;
      }>;
      relaunchApp?: () => Promise<{ ok: boolean }>;
      relaunchAsAdmin?: () => Promise<{ ok: boolean; error?: string }>;
      retryLoadUi?: () => Promise<{ ok: boolean }>;
      relaunchSoftwareRender?: (enableSoftware: boolean) => Promise<{ ok: boolean }>;
      openLogsDir?: () => Promise<{ ok: boolean }>;
      forceStopBackend?: () => Promise<{
        ok: boolean;
        restarted?: boolean;
        error?: string;
      }>;
      onEnvLog?: (callback: (line: string) => void) => () => void;
    };
  }
}

export function detectHostPlatform(): 'darwin' | 'win32' | 'other' {
  if (typeof window === 'undefined') return 'darwin';
  const p = window.hsDesktop?.platform;
  if (p === 'win32') return 'win32';
  if (p === 'darwin') return 'darwin';
  const ua = navigator.userAgent || '';
  if (ua.includes('Windows')) return 'win32';
  if (ua.includes('Mac')) return 'darwin';
  return 'other';
}

function baseUrl(): string {
  if (typeof window !== 'undefined') {
    if (window.hsDesktop?.backendUrl) return window.hsDesktop.backendUrl.replace(/\/$/, '');
    if (window.__HS_BACKEND_URL__) return window.__HS_BACKEND_URL__.replace(/\/$/, '');
  }
  return '';
}

function arrayBufferToBase64(buf: ArrayBuffer): string {
  const bytes = new Uint8Array(buf);
  let binary = '';
  const chunk = 0x8000;
  for (let i = 0; i < bytes.length; i += chunk) {
    binary += String.fromCharCode(...bytes.subarray(i, i + chunk));
  }
  return btoa(binary);
}

async function requestJson<T>(path: string, init?: RequestInit, timeoutMs = 12000): Promise<T> {
  // Primary path inside Electron: portless IPC <-> Python JSON-RPC stdio
  if (typeof window !== 'undefined' && typeof window.hsDesktop?.rpcInvoke === 'function') {
    if (init?.signal?.aborted) {
      throw new DOMException('Aborted', 'AbortError');
    }
    const method = (init?.method || 'GET').toUpperCase();
    let parsedBody: unknown = undefined;
    if (typeof init?.body === 'string' && init.body.trim()) {
      try {
        parsedBody = JSON.parse(init.body);
      } catch {
        parsedBody = undefined;
      }
    }
    const rpcPromise = window.hsDesktop.rpcInvoke({
      method,
      path,
      body: parsedBody,
      timeoutMs,
    }) as Promise<T>;

    if (!init?.signal) {
      return rpcPromise;
    }
    return new Promise<T>((resolve, reject) => {
      const onAbort = () => reject(new DOMException('Aborted', 'AbortError'));
      init.signal!.addEventListener('abort', onAbort, { once: true });
      rpcPromise.then(
        (val) => {
          init.signal!.removeEventListener('abort', onAbort);
          resolve(val);
        },
        (err) => {
          init.signal!.removeEventListener('abort', onAbort);
          reject(err);
        }
      );
    });
  }

  // Fallback for standalone browser dev mode
  const base = baseUrl();
  if (!base && typeof window !== 'undefined' && window.location.protocol === 'file:') {
    throw new Error('桌面引擎尚未连接，请重试');
  }
  const controller = new AbortController();
  const timer = timeoutMs > 0 ? window.setTimeout(() => controller.abort(), timeoutMs) : null;
  try {
    const res = await fetch(`${base}${path}`, {
      ...init,
      signal: init?.signal ? AbortSignal.any([init.signal, controller.signal]) : controller.signal,
      headers: {
        'Content-Type': 'application/json',
        ...(init?.headers || {}),
      },
    });
    const text = await res.text();
    let data: unknown;
    try {
      data = text ? JSON.parse(text) : {};
    } catch {
      throw new Error(`接口响应解析失败 (${res.status})`);
    }
    return data as T;
  } catch (err) {
    if (err instanceof DOMException && err.name === 'AbortError') {
      throw new Error('后端响应超时（可能已阻塞）');
    }
    throw err;
  } finally {
    if (timer !== null) window.clearTimeout(timer);
  }
}

export async function forceStopAutomation(options?: {
  includeCancel?: boolean;
  arena?: boolean;
  onEscalate?: () => void;
}): Promise<{ ok: boolean; forced: boolean; message: string; error?: string }> {
  const includeCancel = Boolean(options?.includeCancel);
  const arenaOnly = Boolean(options?.arena);
  let gracefulOk = false;
  let gracefulMsg = '';
  let lastError = '';

  try {
    const res = includeCancel
      ? await api.cancelAll()
      : arenaOnly
        ? await api.stopArena('now')
        : await api.stop('now');
    if (res.ok) {
      gracefulOk = true;
      gracefulMsg = res.message || (includeCancel ? '已触发全局急停' : '正在停止 AI 实测');
    } else {
      lastError = res.error || '';
    }
  } catch (err) {
    lastError = err instanceof Error ? err.message : '停止请求超时';
  }

  if (gracefulOk) {
    const deadline = Date.now() + 3500;
    while (Date.now() < deadline) {
      await new Promise((r) => window.setTimeout(r, 250));
      try {
        const st = await api.getStatus();
        if (!st.running && !st.starting && !st.arena?.running && !st.arena?.starting) {
          return { ok: true, forced: false, message: gracefulMsg };
        }
      } catch {
        break;
      }
    }
  }

  if (!includeCancel) {
    try {
      await api.cancelAll();
      await new Promise((r) => window.setTimeout(r, 700));
      const st = await api.getStatus();
      if (!st.running && !st.starting && !st.arena?.running && !st.arena?.starting) {
        return { ok: true, forced: false, message: gracefulMsg || '已强制中止当前 AI 实测' };
      }
    } catch {
      // escalate below
    }
  }

  if (typeof window !== 'undefined' && window.hsDesktop?.forceStopBackend) {
    options?.onEscalate?.();
    try {
      const reset = await window.hsDesktop.forceStopBackend();
      if (reset.ok) {
        return { ok: true, forced: true, message: '检测到引擎阻塞，已强制终止并重启恢复待机' };
      }
      return { ok: false, forced: true, message: '', error: reset.error || '强制重置引擎失败' };
    } catch (err) {
      return {
        ok: false,
        forced: true,
        message: '',
        error: err instanceof Error ? err.message : '强制重置引擎异常',
      };
    }
  }

  if (gracefulOk) {
    return { ok: false, forced: false, message: '', error: '已发送停止请求，尚未确认任务退出' };
  }
  return { ok: false, forced: false, message: '', error: lastError || '停止失败，请重试' };
}

export interface ApiResult {
  ok: boolean;
  message?: string;
  error?: string;
  [key: string]: unknown;
}

export const api = {
  getStatus: () => requestJson<StatusSnapshot>('/api/status', undefined, 6500),

  resetCumulativeStats: () =>
    requestJson<{
      ok: boolean;
      stats?: {
        total_games: number;
        total_wins: number;
        total_concede_count: number;
        total_win_rate: number;
      };
      error?: string;
    }>('/api/stats/reset', { method: 'POST', body: '{}' }),

  getLogs: (seq: number, streamId: string, signal: AbortSignal) =>
    requestJson<LogPage<LogEntry>>(
      `/api/logs?batch=1&seq=${seq}&stream_id=${encodeURIComponent(streamId)}`,
      { signal },
      2500
    ),

  getSelfCheck: (force = false) =>
    force
      ? requestJson<{ ok: boolean; result: SelfCheckResult }>('/api/selfcheck', { method: 'POST', body: '{}' })
      : requestJson<{ ok: boolean; result: SelfCheckResult }>('/api/selfcheck'),

  getHearthPilot: () => requestJson<HearthPilotEndpointInfo>('/api/hearthpilot'),

  calibrateBox: () =>
    requestJson<ApiResult>('/api/calibrate', {
      method: 'POST',
      body: JSON.stringify({ target: 'recommendation' }),
    }),

  fetchRegions: async (): Promise<RegionsPreviewResponse> => {
    const raw = await requestJson<RegionsPreviewResponse & { result?: RegionsPreviewResponse }>(
      '/api/regions',
      undefined,
      15000
    );
    if (raw && raw.result && typeof raw.result === 'object') {
      return { ...raw.result, ok: Boolean(raw.ok && raw.result.ok), error: raw.error || raw.result.error };
    }
    return raw;
  },

  setBoxDom: (enabled: boolean) =>
    requestJson<ApiResult>('/api/box_dom', { method: 'POST', body: JSON.stringify({ enabled }) }),

  launchBox: (mode: 'dom' | 'ocr', restartIfRunning = true, forceRestart = false) =>
    requestJson<ApiResult>(
      '/api/box/launch',
      {
        method: 'POST',
        body: JSON.stringify({
          mode,
          restart_if_running: restartIfRunning,
          force_restart: forceRestart,
        }),
      },
      // 旧端口恢复、旧进程退出和新实例启动依次最多等待 6、6、25 秒。
      45000
    ),

  quitBox: () => requestJson<ApiResult>('/api/box/quit', { method: 'POST' }),

  launchBattlenet: () => requestJson<ApiResult>('/api/battlenet/launch', { method: 'POST' }, 15000),

  launchHearthstone: () => requestJson<ApiResult>('/api/hearthstone/launch', { method: 'POST' }, 15000),

  alignHearthstoneWindow: (width = 1920, height = 1080) =>
    requestJson<ApiResult>('/api/hs_window/align', { method: 'POST', body: JSON.stringify({ width, height }) }),

  searchCards: async (query: string): Promise<Array<{ id: string; name: string; cost?: number }>> => {
    if (!query.trim()) return [];
    const resp = await requestJson<{
      ok?: boolean;
      items?: Array<{ id?: string; card_id?: string; name: string; cost?: number }>;
      cards?: Array<{ id?: string; card_id?: string; name: string; cost?: number }>;
    }>(`/api/card_search?q=${encodeURIComponent(query.trim())}`);
    const list = resp.items || resp.cards || [];
    return list.map((c) => ({ id: String(c.id || c.card_id || c.name), name: c.name, cost: c.cost }));
  },

  start: (strategy: string) =>
    requestJson<ApiResult>('/api/start', {
      method: 'POST',
      body: JSON.stringify({ strategy, deck_confirmed: true }),
    }),

  setAdvisor: (enabled: boolean, strategy: string) =>
    requestJson<ApiResult>('/api/advisor', { method: 'POST', body: JSON.stringify({ enabled, strategy }) }),

  stop: (mode: 'now' | 'after_game' | 'cancel_after_game') =>
    requestJson<ApiResult>('/api/stop', { method: 'POST', body: JSON.stringify({ mode }) }, 3500),

  cancelAll: () =>
    requestJson<ApiResult>('/api/cancel', { method: 'POST', body: '{}' }, 3000),

  concedeNow: () =>
    requestJson<ApiResult>('/api/concede_now', { method: 'POST', body: '{}' }),

  enterBattle: (mode = 'standard') =>
    requestJson<ApiResult>('/api/enter_battle', { method: 'POST', body: JSON.stringify({ mode }) }),

  restartHearthstone: () =>
    requestJson<ApiResult>('/api/restart_hearthstone', { method: 'POST', body: JSON.stringify({ confirm: true }) }),

  saveStrategy: (strategy: string) =>
    requestJson<ApiResult>('/api/strategy', { method: 'POST', body: JSON.stringify({ strategy, hot: true }) }),

  saveConfig: (name: string, log_root: string) =>
    requestJson<ApiResult>('/api/config', { method: 'POST', body: JSON.stringify({ name, log_root }) }),

  checkLog: (log_root: string) =>
    requestJson<
      ApiResult & {
        exists?: boolean;
        checked?: boolean;
        session?: string | null;
        files?: string[];
        power_log?: string | boolean | null;
        power_log_found?: boolean;
      }
    >(`/api/check_log?path=${encodeURIComponent(log_root)}`),

  saveConcede: (cfg: ConcedeConfig) =>
    requestJson<ApiResult>('/api/concede', { method: 'POST', body: JSON.stringify({ ...cfg, hot: true }) }),

  saveSurrenderRules: (cfg: AutoSurrenderConfig, confirm = false) =>
    requestJson<
      ApiResult & {
        needs_confirm?: boolean;
        hit?: string;
        errors?: Array<{ path?: string; message?: string }>;
      }
    >('/api/surrender_rules', { method: 'POST', body: JSON.stringify({ config: cfg, confirm, hot: true }) }),

  saveHumanLike: (cfg: Partial<HumanLikeConfig>) =>
    requestJson<ApiResult>('/api/human_like', { method: 'POST', body: JSON.stringify({ ...cfg, hot: true }) }),

  saveUserPriority: (cfg: Partial<UserPriorityConfig>) =>
    requestJson<
      ApiResult & {
        user_priority?: UserPriorityConfig;
        control_handoff?: ControlHandoffSnapshot;
      }
    >('/api/user_priority', { method: 'POST', body: JSON.stringify({ ...cfg, hot: true }) }),

  getControlStatus: () =>
    requestJson<
      ApiResult & {
        user_priority?: UserPriorityConfig;
        control_handoff?: ControlHandoffSnapshot;
      }
    >('/api/control/status'),

  controlHandoff: (
    action: 'return_to_ai' | 'yield' | 'lock' | 'unlock' | 'toggle_lock' | 'toggle' | 'ignore_rope',
    source = 'ui',
    reason?: string
  ) =>
    requestJson<ApiResult & { control_handoff?: ControlHandoffSnapshot }>('/api/control/handoff', {
      method: 'POST',
      body: JSON.stringify({ action, source, reason }),
    }),

  saveDelays: (cfg: Partial<DelaysConfig>) =>
    requestJson<ApiResult>('/api/delays', { method: 'POST', body: JSON.stringify({ ...cfg, hot: true }) }),

  saveRankStop: (cfg: Partial<RankStopConfig>) =>
    requestJson<ApiResult>('/api/rank_stop', { method: 'POST', body: JSON.stringify({ ...cfg, hot: true }) }),

  saveResident: (cfg: Partial<ResidentConfig>) =>
    requestJson<ApiResult>('/api/resident', { method: 'POST', body: JSON.stringify({ ...cfg, hot: true }) }),

  saveHearthPilot: (cfg: Record<string, unknown>) =>
    requestJson<ApiResult>('/api/hearthpilot', { method: 'POST', body: JSON.stringify({ ...cfg, hot: true }) }, 60000),

  listCustomPilotEngines: () =>
    requestJson<{
      ok: boolean;
      engines: import('./types').CustomPilotEngineItem[];
      active_pilot_root: string;
    }>('/api/hearthpilot/engines'),

  importCustomPilotZip: async (
    file: File,
    opts: { name?: string; auto_build?: boolean; activate?: boolean } = {}
  ): Promise<{
    ok: boolean;
    message?: string;
    error?: string;
    engine?: import('./types').CustomPilotEngineItem;
    custom_engines?: import('./types').CustomPilotEngineItem[];
    built?: boolean;
    build_warning?: string;
    synced_strategy?: string | null;
    synced_deck_name?: string | null;
  }> => {
    const nativePath = typeof window !== 'undefined' ? window.hsDesktop?.getPathForFile?.(file) || '' : '';
    if (nativePath) {
      return requestJson(
        '/api/hearthpilot/engines/import_zip',
        {
          method: 'POST',
          body: JSON.stringify({
            filename: file.name,
            file_path: nativePath,
            name: (opts.name || '').trim(),
            auto_build: opts.auto_build ?? true,
            activate: opts.activate ?? true,
          }),
        },
        360000
      );
    }
    const buf = await file.arrayBuffer();
    return requestJson(
      '/api/hearthpilot/engines/import_zip',
      {
        method: 'POST',
        body: JSON.stringify({
          filename: file.name,
          content_base64: arrayBufferToBase64(buf),
          name: (opts.name || '').trim(),
          auto_build: opts.auto_build ?? true,
          activate: opts.activate ?? true,
        }),
      },
      360000
    );
  },

  cloneCustomPilotGit: (payload: {
    url: string;
    branch?: string;
    name?: string;
    auto_build?: boolean;
    activate?: boolean;
  }) =>
    requestJson<{
      ok: boolean;
      message?: string;
      error?: string;
      engine?: import('./types').CustomPilotEngineItem;
      custom_engines?: import('./types').CustomPilotEngineItem[];
      built?: boolean;
      build_warning?: string;
      synced_strategy?: string | null;
      synced_deck_name?: string | null;
    }>(
      '/api/hearthpilot/engines/clone_git',
      { method: 'POST', body: JSON.stringify(payload) },
      360000
    ),

  buildCustomPilotEngine: (id: string) =>
    requestJson<{
      ok: boolean;
      message?: string;
      error?: string;
      engine?: import('./types').CustomPilotEngineItem;
      custom_engines?: import('./types').CustomPilotEngineItem[];
    }>(
      '/api/hearthpilot/engines/build',
      { method: 'POST', body: JSON.stringify({ id }) },
      360000
    ),

  activateCustomPilotEngine: (id: string) =>
    requestJson<{
      ok: boolean;
      message?: string;
      error?: string;
      custom_engines?: import('./types').CustomPilotEngineItem[];
      synced_strategy?: string | null;
      synced_deck_name?: string | null;
    }>(
      '/api/hearthpilot/engines/activate',
      { method: 'POST', body: JSON.stringify({ id }) },
      30000
    ),

  deleteCustomPilotEngine: (id: string) =>
    requestJson<{
      ok: boolean;
      message?: string;
      error?: string;
      reverted_to_builtin?: boolean;
      custom_engines?: import('./types').CustomPilotEngineItem[];
    }>(`/api/hearthpilot/engines?id=${encodeURIComponent(id)}`, { method: 'DELETE' }, 30000),

  setSchedule: (start: string, end: string | null, strategy: string) =>
    requestJson<ApiResult>('/api/schedule', {
      method: 'POST',
      body: JSON.stringify({ start, end: end || '', strategy }),
    }),

  cancelSchedule: () =>
    requestJson<ApiResult>('/api/schedule/cancel', { method: 'POST', body: '{}' }),

  requestMacPermissions: (kind: 'accessibility' | 'screen' | 'all' = 'all') =>
    requestJson<ApiResult & { permissions?: MacPermissionsState }>('/api/macos/request_permissions', {
      method: 'POST',
      body: JSON.stringify({ kind }),
    }),

  getEnvStatus: () => requestJson<EnvStatusResponse>('/api/env/status'),

  installEnv: (mirror: string, forceRebuild = false, boxOnly = false) =>
    requestJson<ApiResult & { env?: EnvStatusResponse }>('/api/env/install', {
      method: 'POST',
      body: JSON.stringify({ mirror, force_sync: true, force_rebuild: forceRebuild, box_only: boxOnly }),
    }),

  saveThemeMode: (themeMode: ThemeMode) =>
    requestJson<ApiResult & { theme_mode?: ThemeMode }>('/api/theme', {
      method: 'POST',
      body: JSON.stringify({ theme_mode: themeMode }),
    }),

  // ---------------- HearthPilot Training / Evaluation / Model Repository ----------------
  getTrainingOverview: () =>
    requestJson<TrainingOverviewResponse>('/api/training/overview', undefined, 15000),

  getTrainingCudaStatus: () =>
    requestJson<TrainingCudaUpgradeStatus>('/api/training/cuda/status', undefined, 8000),

  installTrainingCuda: (mirror: 'tuna' | 'ustc' | 'official' = 'tuna') =>
    requestJson<{ ok: boolean; status?: TrainingCudaUpgradeStatus; error?: string }>(
      '/api/training/cuda/install',
      { method: 'POST', body: JSON.stringify({ mirror }) },
      15000
    ),

  getTrainingLearningCurve: (modelId: string) =>
    requestJson<{ ok: boolean; curve?: TrainingLearningCurve; error?: string }>(
      `/api/training/learning-curve?id=${encodeURIComponent(modelId)}`
    ),

  getTrainingStatus: (signal?: AbortSignal) =>
    requestJson<{
      ok: boolean;
      training: TrainingJobStatus;
      models: ManagedModelItem[];
      active_inference_model: ManagedModelItem | null;
    }>('/api/training/status?logs=0', { signal }, 6000),

  getTrainingLogs: (seq: number, streamId: string, signal: AbortSignal) =>
    requestJson<LogPage<TrainingLogLine>>(
      `/api/training/logs?seq=${seq}&stream_id=${encodeURIComponent(streamId)}`,
      { signal },
      2500
    ),

  getTrainingJobs: (signal?: AbortSignal) =>
    requestJson<{ ok: boolean; jobs: TrainingJobSummary[] }>('/api/training/jobs', { signal }, 8000),

  renameJob: (kind: 'training' | 'evaluation', id: string, name: string) =>
    requestJson<ApiResult>(`/api/${kind}/jobs/rename`, {
      method: 'POST',
      body: JSON.stringify({ id, name }),
    }),

  deleteJob: (kind: 'training' | 'evaluation', id: string) =>
    requestJson<ApiResult>(`/api/${kind}/jobs?id=${encodeURIComponent(id)}`, { method: 'DELETE' }),

  getTrainingJobLogs: (runId: string, limit = 300) =>
    requestJson<{ ok: boolean; run_id: string; lines: TrainingLogLine[]; error?: string }>(
      `/api/training/job-logs?run_id=${encodeURIComponent(runId)}&limit=${limit}`,
      undefined,
      8000
    ),

  recommendTrainingPlan: (params: {
    budget_minutes: number;
    mode: 'online' | 'offline';
    manual: boolean;
    games_per_round: number;
    rounds: number;
    opponent_count: number;
  }) =>
    requestJson<{ ok: boolean; plan: TrainingPlanRecommendation }>('/api/training/plan', {
      method: 'POST',
      body: JSON.stringify(params),
    }),

  validateTrainingDecks: (code: string, name = '', allowMultiple = false) =>
    requestJson<DeckValidationResponse>(
      '/api/training/deck/validate',
      { method: 'POST', body: JSON.stringify({ code, name, allow_multiple: allowMultiple }) },
      30000
    ),

  bindModelDeck: (payload: {
    model_id: string;
    deck_code: string;
    deck_name?: string;
    auto_switch?: boolean;
  }) =>
    requestJson<{ ok: boolean; model?: ManagedModelItem; models?: ManagedModelItem[]; error?: string }>(
      '/api/models/bind_deck',
      { method: 'POST', body: JSON.stringify(payload) },
      15000
    ),

  unbindModelDeck: (modelId: string) =>
    requestJson<{ ok: boolean; model?: ManagedModelItem; models?: ManagedModelItem[]; error?: string }>(
      '/api/models/unbind_deck',
      { method: 'POST', body: JSON.stringify({ model_id: modelId }) },
      15000
    ),

  preflightLiveDeck: (payload?: {
    mode?: 'auto' | 'builtin' | 'custom' | '';
    deck_code?: string;
    deck_name?: string;
    strategy?: string;
  }) =>
    requestJson<LiveDeckPreflightResult>(
      '/api/decks/preflight',
      { method: 'POST', body: JSON.stringify(payload || {}) },
      10000
    ),

  saveLiveDeckMode: (payload: {
    mode: 'auto' | 'builtin' | 'custom';
    deck_code?: string;
    deck_name?: string;
    strategy?: string;
  }) =>
    requestJson<{
      ok: boolean;
      mode?: 'auto' | 'builtin' | 'custom';
      preflight?: LiveDeckPreflightResult;
      strategy?: { key: string; label: string };
      error?: string;
    }>('/api/decks/live_mode', { method: 'POST', body: JSON.stringify(payload) }, 10000),

  previewDeck: (params: { name?: string; code?: string; card_ids?: string[]; hero_class?: string }) =>
    requestJson<{ ok: boolean; deck?: DecodedDeckDetail; error?: string }>('/api/training/deck/preview', {
      method: 'POST',
      body: JSON.stringify(params),
    }),

  startTraining: (payload: {
    mode: 'online' | 'offline';
    start_model_id: string;
    budget_minutes: number;
    manual: boolean;
    games_per_round: number;
    rounds: number;
    rollout_dir?: string;
    deck_source: 'builtin' | 'custom';
    builtin_target: string;
    custom_deck_code: string;
    custom_deck_name?: string;
    opponent_mode: 'auto' | 'builtin' | 'paste';
    opponent_builtin_names: string[];
    opponent_paste_codes: string;
    model_name?: string;
    auto_eval_and_bind?: boolean;
    auto_bind_threshold_wr?: number;
    auto_eval_games?: number;
  }) =>
    requestJson<{ ok: boolean; training?: TrainingJobStatus; error?: string }>(
      '/api/training/start',
      { method: 'POST', body: JSON.stringify(payload) },
      25000
    ),

  pauseTraining: () =>
    requestJson<{ ok: boolean; training: TrainingJobStatus }>('/api/training/pause', { method: 'POST', body: '{}' }, 20000),

  resumeTraining: (payload?: { run_id?: string; model_id?: string; extra_minutes?: number }) =>
    requestJson<{ ok: boolean; training?: TrainingJobStatus; error?: string }>(
      '/api/training/resume',
      { method: 'POST', body: JSON.stringify(payload || {}) },
      25000
    ),

  stopTraining: () =>
    requestJson<{ ok: boolean; training: TrainingJobStatus }>('/api/training/stop', { method: 'POST', body: '{}' }, 10000),

  getEvaluationStatus: (signal?: AbortSignal) =>
    requestJson<{ ok: boolean; evaluation: EvaluationJobStatus; models: ManagedModelItem[] }>(
      '/api/evaluation/status',
      { signal },
      6000
    ),

  getEvaluationJobs: (signal?: AbortSignal) =>
    requestJson<{ ok: boolean; jobs: EvaluationJobSummary[] }>('/api/evaluation/jobs', { signal }, 8000),

  getEvaluationReport: (evalId: string) =>
    requestJson<{ ok: boolean; eval_id?: string; report?: PairedEvaluationReport; error?: string }>(
      `/api/evaluation/report?id=${encodeURIComponent(evalId)}`,
      undefined,
      8000
    ),

  startEvaluation: (payload: {
    before_model_id: string;
    after_model_id: string;
    scope: 'run' | 'deck' | 'pool';
    games_per_model: number;
    primary_deck?: string;
    custom_deck_code?: string;
    custom_deck_name?: string;
  }) =>
    requestJson<{ ok: boolean; evaluation?: EvaluationJobStatus; error?: string }>(
      '/api/evaluation/start',
      { method: 'POST', body: JSON.stringify(payload) },
      20000
    ),

  startCurveBatch: (payload: { model_id: string; rounds?: number[] }) =>
    requestJson<{ ok: boolean; evaluation?: EvaluationJobStatus; error?: string }>(
      '/api/evaluation/curve_batch',
      { method: 'POST', body: JSON.stringify(payload) },
      20000
    ),

  stopEvaluation: () =>
    requestJson<{ ok: boolean; evaluation: EvaluationJobStatus }>(
      '/api/evaluation/stop',
      { method: 'POST', body: '{}' },
      10000
    ),

  listModels: () =>
    requestJson<{
      ok: boolean;
      models: ManagedModelItem[];
      active_inference_model: ManagedModelItem | null;
      official_bundle?: OfficialBundleStatus;
    }>('/api/models'),

  getOfficialBundleStatus: () =>
    requestJson<OfficialBundleStatus>('/api/models/official/status'),

  downloadOfficialBundle: (payload?: { mirror?: 'tuna' | 'official' | string; auto_activate?: boolean }) =>
    requestJson<{ ok: boolean; status?: OfficialBundleStatus; error?: string }>(
      '/api/models/official/download',
      { method: 'POST', body: JSON.stringify(payload || {}) },
      20000
    ),

  cancelOfficialBundleDownload: () =>
    requestJson<{ ok: boolean; status?: OfficialBundleStatus; error?: string }>(
      '/api/models/official/cancel',
      { method: 'POST', body: '{}' },
      10000
    ),

  renameModel: (modelId: string, name: string) =>
    requestJson<{
      ok: boolean;
      model?: ManagedModelItem;
      models?: ManagedModelItem[];
      error?: string;
    }>('/api/models/rename', { method: 'POST', body: JSON.stringify({ model_id: modelId, name }) }),

  deleteModel: (modelId: string) =>
    requestJson<{
      ok: boolean;
      models?: ManagedModelItem[];
      training?: TrainingJobStatus;
      official_bundle?: OfficialBundleStatus;
      warning?: string;
      error?: string;
    }>(`/api/models?id=${encodeURIComponent(modelId)}`, { method: 'DELETE' }, 30000),

  activateModel: (modelId: string) =>
    requestJson<{
      ok: boolean;
      active_model?: ManagedModelItem;
      models?: ManagedModelItem[];
      official_bundle?: OfficialBundleStatus;
      synced_strategy?: string | null;
      synced_deck_name?: string | null;
      error?: string;
    }>('/api/models/activate', { method: 'POST', body: JSON.stringify({ model_id: modelId }) }, 240000),

  revertToOfficialModel: () =>
    requestJson<{
      ok: boolean;
      active_model?: ManagedModelItem;
      models?: ManagedModelItem[];
      official_bundle?: OfficialBundleStatus;
      synced_strategy?: string | null;
      synced_deck_name?: string | null;
      error?: string;
    }>('/api/models/revert_official', { method: 'POST', body: '{}' }, 120000),

  revealModelInFinder: (modelId: string) =>
    requestJson<ApiResult>('/api/models/reveal', { method: 'POST', body: JSON.stringify({ model_id: modelId }) }),

  exportDiagnostics: () =>
    requestJson<{
      ok: boolean;
      path?: string;
      dir?: string;
      name?: string;
      message?: string;
      redactions?: number;
      error?: string;
    }>('/api/diagnostics/export', { method: 'POST', body: '{}' }, 30000),

  checkReleaseUpdate: () =>
    requestJson<{
      ok: boolean;
      tag_name?: string;
      release_url?: string;
      draft?: boolean;
      prerelease?: boolean;
      assets?: { name: string }[];
      error?: string;
    }>('/api/release/latest', undefined, 12000),

  importModelFile: async (
    file: File,
    customName = ''
  ): Promise<{
    ok: boolean;
    kind?: 'weight' | 'backup';
    model?: ManagedModelItem;
    models?: ManagedModelItem[];
    message?: string;
    error?: string;
  }> => {
    // Prefer zero-copy native path inside Electron
    const nativePath = typeof window !== 'undefined' ? window.hsDesktop?.getPathForFile?.(file) || '' : '';
    if (nativePath) {
      return requestJson(
        '/api/models/import',
        {
          method: 'POST',
          body: JSON.stringify({
            filename: file.name,
            name: customName.trim(),
            file_path: nativePath,
          }),
        },
        120000
      );
    }
    const buf = await file.arrayBuffer();
    return requestJson(
      '/api/models/import',
      {
        method: 'POST',
        body: JSON.stringify({
          filename: file.name,
          name: customName.trim(),
          content_base64: arrayBufferToBase64(buf),
        }),
      },
      120000
    );
  },

  exportModelFile: async (
    modelId: string,
    kind: 'weight' | 'backup'
  ): Promise<{ ok: boolean; canceled?: boolean; savedPath?: string; message?: string; error?: string }> => {
    if (typeof window !== 'undefined' && typeof window.hsDesktop?.exportModel === 'function') {
      return window.hsDesktop.exportModel(modelId, kind);
    }
    return { ok: false, error: '当前环境不支持本地模型导出，请在桌面客户端中操作。' };
  },

  // ---------------- Open SDK External Strategy Plugins ----------------
  getPlugins: () => requestJson<PluginsOverviewResponse>('/api/plugins'),

  mountLocalPluginDir: (path: string, activate = true) =>
    requestJson<PluginsOverviewResponse>('/api/plugins/mount_dir', {
      method: 'POST',
      body: JSON.stringify({ path, activate }),
    }),

  importPluginZip: async (file: File, activate = true): Promise<PluginsOverviewResponse> => {
    const nativePath = typeof window !== 'undefined' ? window.hsDesktop?.getPathForFile?.(file) || '' : '';
    if (nativePath) {
      return requestJson<PluginsOverviewResponse>(
        '/api/plugins/import_zip',
        { method: 'POST', body: JSON.stringify({ filename: file.name, activate, file_path: nativePath }) },
        60000
      );
    }
    const buf = await file.arrayBuffer();
    return requestJson<PluginsOverviewResponse>(
      '/api/plugins/import_zip',
      {
        method: 'POST',
        body: JSON.stringify({
          filename: file.name,
          activate,
          content_base64: arrayBufferToBase64(buf),
        }),
      },
      60000
    );
  },

  mountRemoteHttpPlugin: (payload: {
    id: string;
    name: string;
    url: string;
    timeout_ms?: number;
    deck_name?: string;
    deck_code?: string;
    activate?: boolean;
  }) =>
    requestJson<PluginsOverviewResponse>('/api/plugins/mount_http', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),

  reloadPlugin: (key: string) =>
    requestJson<ApiResult & { plugin?: ExternalPluginItem }>('/api/plugins/reload', {
      method: 'POST',
      body: JSON.stringify({ key }),
    }),

  removePlugin: (key: string, deleteFiles = true) =>
    requestJson<PluginsOverviewResponse>('/api/plugins/remove', {
      method: 'POST',
      body: JSON.stringify({ key, delete_files: deleteFiles }),
    }),

  // ---------------- Arena Auto-Draft & Auto-Battle ----------------
  getArenaStatus: (opts?: { warmOcr?: boolean }) =>
    requestJson<ArenaStatusResponse>(
      opts?.warmOcr ? '/api/arena/status?warm_ocr=1' : '/api/arena/status',
      undefined,
      8000
    ),

  saveArenaConfig: (cfg: Partial<ArenaConfig>) =>
    requestJson<ApiResult & { config?: ArenaConfig }>('/api/arena/config', {
      method: 'POST',
      body: JSON.stringify(cfg),
    }),

  refreshArenaStats: () =>
    requestJson<ApiResult & { public_stats?: ArenaPublicStatsInfo }>(
      '/api/arena/stats/refresh',
      { method: 'POST', body: '{}' },
      30000
    ),

  startArena: (payload?: Partial<ArenaConfig> & { advising_only?: boolean }) =>
    requestJson<ApiResult & { need_elevation?: boolean; status?: ArenaStatusResponse }>(
      '/api/arena/start',
      { method: 'POST', body: JSON.stringify(payload || {}) },
      15000
    ),

  stopArena: (mode: 'now' | 'after_game' | 'cancel_after_game' = 'now') =>
    requestJson<ApiResult>('/api/arena/stop', { method: 'POST', body: JSON.stringify({ mode }) }, 8000),

  // ---------------- Sample & Hard-Case Library (样本与错题库) ----------------
  listSamples: (params?: {
    channel?: string;
    result?: string;
    my_class?: string;
    opp_class?: string;
    starred_only?: boolean;
    benchmark_only?: boolean;
    hard_cases_only?: boolean;
    attribution?: string;
    card_query?: string;
    card_role?: string;
    search?: string;
    limit?: number;
    offset?: number;
  }) => {
    const qs = new URLSearchParams();
    if (params) {
      if (params.channel && params.channel !== 'all') qs.set('channel', params.channel);
      if (params.result && params.result !== 'all') qs.set('result', params.result);
      if (params.my_class && params.my_class !== 'all') qs.set('my_class', params.my_class);
      if (params.opp_class && params.opp_class !== 'all') qs.set('opp_class', params.opp_class);
      if (params.starred_only) qs.set('starred_only', '1');
      if (params.benchmark_only) qs.set('benchmark_only', '1');
      if (params.hard_cases_only) qs.set('hard_cases_only', '1');
      if (params.attribution && params.attribution !== 'all') qs.set('attribution', params.attribution);
      if (params.card_query?.trim()) qs.set('card_query', params.card_query.trim());
      if (params.card_role && params.card_role !== 'all') qs.set('card_role', params.card_role);
      if (params.search?.trim()) qs.set('search', params.search.trim());
      if (params.limit) qs.set('limit', String(params.limit));
      if (params.offset) qs.set('offset', String(params.offset));
    }
    const suffix = qs.toString() ? `?${qs.toString()}` : '';
    return requestJson<SamplesListResponse>(`/api/samples${suffix}`, undefined, 10000);
  },

  getSampleStats: () =>
    requestJson<{ ok: boolean; stats: SampleStorageStats }>('/api/samples/stats', undefined, 8000),

  getSampleDetail: (matchId: string, maxSteps = 400) =>
    requestJson<{ ok: boolean; sample?: SampleMatchDetail; error?: string }>(
      `/api/samples/detail?id=${encodeURIComponent(matchId)}&max_steps=${maxSteps}`,
      undefined,
      12000
    ),

  annotateSample: (payload: {
    match_id: string;
    starred?: boolean;
    in_benchmark?: boolean;
    attribution?: string;
    title?: string;
    notes?: string;
    my_deck_code?: string;
    opp_deck_code?: string;
  }) =>
    requestJson<{ ok: boolean; sample?: SampleMatchSummary; stats?: SampleStorageStats; error?: string }>(
      '/api/samples/annotate',
      { method: 'POST', body: JSON.stringify(payload) },
      10000
    ),

  deleteSamples: (matchIds: string[], allowStarred = false) =>
    requestJson<{
      ok: boolean;
      deleted?: number;
      skipped_protected?: number;
      stats?: SampleStorageStats;
      error?: string;
    }>(
      '/api/samples/delete',
      { method: 'POST', body: JSON.stringify({ match_ids: matchIds, allow_starred: allowStarred }) },
      15000
    ),

  clearAllSamples: (includeProtected = false) =>
    requestJson<{
      ok: boolean;
      deleted?: number;
      skipped_protected?: number;
      stats?: SampleStorageStats;
      error?: string;
    }>(
      '/api/samples/clear',
      { method: 'POST', body: JSON.stringify({ include_protected: includeProtected }) },
      30000
    ),

  updateSampleQuota: (payload: { max_unstarred_matches?: number; max_total_mb?: number }) =>
    requestJson<{
      ok: boolean;
      max_unstarred_matches?: number;
      max_total_mb?: number;
      evicted?: number;
      stats?: SampleStorageStats;
      error?: string;
    }>('/api/samples/quota', { method: 'POST', body: JSON.stringify(payload) }, 10000),

  buildSampleAiPrompt: (payload: {
    match_id: string;
    template?: string;
    focus_step_index?: number;
  }) =>
    requestJson<{
      ok: boolean;
      match_id?: string;
      template?: string;
      redaction_hits?: number;
      prompt?: string;
      error?: string;
    }>('/api/samples/ai_prompt', { method: 'POST', body: JSON.stringify(payload) }, 15000),

  importSampleAnalysis: (text: string, matchId = '') =>
    requestJson<{ ok: boolean; updated?: number; message?: string; error?: string }>(
      '/api/samples/import_analysis',
      { method: 'POST', body: JSON.stringify({ text, match_id: matchId }) },
      12000
    ),

  exportSamplesBundle: async (matchIds: string[]) => {
    if (typeof window !== 'undefined' && typeof window.hsDesktop?.exportSamplesZip === 'function') {
      return window.hsDesktop.exportSamplesZip(matchIds);
    }
    return requestJson<{
      ok: boolean;
      canceled?: boolean;
      path?: string;
      savedPath?: string;
      filename?: string;
      match_count?: number;
      redactions?: number;
      redaction_clean?: boolean;
      message?: string;
      error?: string;
    }>('/api/samples/export', { method: 'POST', body: JSON.stringify({ match_ids: matchIds }) }, 60000);
  },

  importPowerLogSamples: (payload?: {
    file_path?: string;
    max_games?: number;
    evaluate_strategy?: string;
  }) =>
    requestJson<{
      ok: boolean;
      source_path?: string;
      imported_count?: number;
      deduplicated_count?: number;
      skipped_empty_count?: number;
      imported_match_ids?: string[];
      stats?: SampleStorageStats;
      message?: string;
      error?: string;
    }>('/api/samples/import_power_log', { method: 'POST', body: JSON.stringify(payload || {}) }, 60000),

  getSampleTrainingHandoff: (matchId: string) =>
    requestJson<SampleTrainingHandoff>(
      `/api/samples/handoff?id=${encodeURIComponent(matchId)}`,
      undefined,
      10000
    ),

  runSampleBenchmark: (payload: {
    strategy_key?: string;
    baseline?: string;
    match_ids?: string[];
  }) =>
    requestJson<SampleBenchmarkRunResponse>(
      '/api/samples/benchmark',
      { method: 'POST', body: JSON.stringify(payload) },
      90000
    ),

  getTrackerState: () => requestJson<TrackerStateResponse>('/api/tracker/state', undefined, 5000),

  saveTrackerConfig: (patch: Partial<TrackerConfig>) =>
    requestJson<{ ok: boolean; config: TrackerConfig; running: boolean; error?: string }>(
      '/api/tracker/config',
      { method: 'POST', body: JSON.stringify(patch) },
      8000
    ),

  resetTrackerPositions: () =>
    requestJson<{ ok: boolean; config: TrackerConfig }>(
      '/api/tracker/reset-positions',
      { method: 'POST', body: JSON.stringify({}) },
      6000
    ),

  getTrackerDashboard: (params?: { mode?: string; deck?: string; days?: number; patch?: boolean; build?: number }) => {
    const qs = new URLSearchParams();
    if (params?.mode) qs.set('mode', params.mode);
    if (params?.deck) qs.set('deck', params.deck);
    if (params?.days) qs.set('days', String(params.days));
    if (params?.patch) qs.set('patch', '1');
    if (params?.build) qs.set('build', String(params.build));
    const suffix = qs.toString() ? `?${qs.toString()}` : '';
    return requestJson<TrackerDashboardResponse>(`/api/tracker/dashboard${suffix}`, undefined, 10000);
  },

  getTrackerArenaHighWins: (params?: { hero_class?: string; limit?: number; refresh?: boolean }) => {
    const qs = new URLSearchParams();
    if (params?.hero_class) qs.set('hero_class', params.hero_class);
    if (params?.limit) qs.set('limit', String(params.limit));
    if (params?.refresh) qs.set('refresh', '1');
    const suffix = qs.toString() ? `?${qs.toString()}` : '';
    return requestJson<TrackerArenaHighWinsResponse>(`/api/tracker/arena-high-wins${suffix}`, undefined, 15000);
  },

  getTrackerStandardMetaDecks: (params?: {
    hero_class?: string;
    sort_by?: 'games' | 'winrate' | string;
    limit?: number;
    refresh?: boolean;
  }) => {
    const qs = new URLSearchParams();
    if (params?.hero_class) qs.set('hero_class', params.hero_class);
    if (params?.sort_by) qs.set('sort_by', params.sort_by);
    if (params?.limit) qs.set('limit', String(params.limit));
    if (params?.refresh) qs.set('refresh', '1');
    const suffix = qs.toString() ? `?${qs.toString()}` : '';
    return requestJson<TrackerStandardMetaDecksResponse>(
      `/api/tracker/standard-meta-decks${suffix}`,
      undefined,
      15000
    );
  },

  clearTrackerHistory: () =>
    requestJson<{ ok: boolean; deleted_matches: number; deleted_runs: number }>(
      '/api/tracker/history',
      { method: 'DELETE' },
      8000
    ),

  toggleTrackerSecretExclude: (payload: { card_id?: string; reset?: boolean }) =>
    requestJson<{ ok: boolean; card_id?: string; excluded?: boolean; reset?: boolean; error?: string }>(
      '/api/tracker/secret-exclude',
      { method: 'POST', body: JSON.stringify(payload) },
      6000
    ),

  resolveTrackerReplay: (payload: {
    match_key: string;
    my_class: string;
    oppo_class: string;
    result: string;
    played_at: number;
    turns?: number;
  }) =>
    requestJson<{ ok: boolean; sample_match_id?: string; error?: string }>(
      '/api/tracker/resolve-replay',
      { method: 'POST', body: JSON.stringify(payload) },
      20000
    ),

  getAgentStatus: () =>
    requestJson<import('./types').AgentStatusResponse>('/api/agent/status', undefined, 6000),

  saveAgentConfig: (payload: { live_agent_enabled: boolean; activate_strategy?: boolean }) =>
    requestJson<import('./types').AgentStatusResponse>(
      '/api/agent/config',
      { method: 'POST', body: JSON.stringify(payload) },
      8000
    ),

  installMcpClient: (payload: { client_id: string; action?: 'install' | 'remove' | 'select' }) =>
    requestJson<import('./types').AgentStatusResponse>(
      '/api/agent/install_mcp',
      { method: 'POST', body: JSON.stringify(payload) },
      8000
    ),

  getCustomLlmConfig: () =>
    requestJson<import('./types').CustomLlmConfigResponse>('/api/agent/llm_config', undefined, 6000),

  saveCustomLlmConfig: (payload: {
    name?: string;
    api_base: string;
    model: string;
    api_key?: string;
    clear_api_key?: boolean;
    disable_thinking?: boolean;
    timeout_ms?: number;
    activate?: boolean;
  }) =>
    requestJson<import('./types').CustomLlmConfigResponse>(
      '/api/agent/llm_config',
      { method: 'POST', body: JSON.stringify(payload) },
      10000
    ),

  fetchCustomLlmModels: (payload: { api_base: string; api_key?: string }) =>
    requestJson<import('./types').CustomLlmModelsResponse>(
      '/api/agent/llm_models',
      { method: 'POST', body: JSON.stringify(payload) },
      14000
    ),

  testCustomLlmConfig: (payload: {
    api_base: string;
    api_key?: string;
    model?: string;
    disable_thinking?: boolean;
  }) =>
    requestJson<import('./types').CustomLlmTestResponse>(
      '/api/agent/llm_test',
      { method: 'POST', body: JSON.stringify(payload) },
      20000
    ),

  dryRunPlugin: (payload: {
    strategy: string;
    match_id?: string;
    step_index?: number;
    include_card_text?: boolean;
  }) =>
    requestJson<import('./types').PluginDryRunResponse>(
      '/api/plugins/dry_run',
      { method: 'POST', body: JSON.stringify(payload) },
      30000
    ),

  scaffoldPlugin: (payload: {
    target_dir: string;
    strategy_id: string;
    name?: string;
    template?: 'rule' | 'llm';
    default_deck?: string;
    mount?: boolean;
  }) =>
    requestJson<{
      ok: boolean;
      root_dir?: string;
      manifest_path?: string;
      template?: string;
      plugin?: import('./types').ExternalPluginItem;
      error_code?: string;
      error?: string;
    }>('/api/plugins/scaffold', { method: 'POST', body: JSON.stringify(payload) }, 15000),

  simEvalPlugin: (payload: {
    strategy_a: string;
    strategy_b?: string;
    deck1?: string;
    deck2?: string;
    seeds?: number;
    first_seed?: number;
  }) =>
    requestJson<import('./types').PluginSimEvalResponse>(
      '/api/plugins/sim_eval',
      { method: 'POST', body: JSON.stringify(payload) },
      180000
    ),
};
