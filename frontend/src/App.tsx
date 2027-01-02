import React, { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { flushSync } from 'react-dom';
import {
  App as AntdApp,
  Button,
  ConfigProvider,
  Segmented,
  Space,
  Spin,
  Tag,
  Tooltip,
  theme as antdTheme,
} from 'antd';
import zhCN from 'antd/locale/zh_CN';
import dayjs from 'dayjs';
import 'dayjs/locale/zh-cn';
import {
  Brain,
  CalendarCheck,
  Cards,
  Compass,
  Desktop,
  FolderOpen,
  GithubLogo,
  HandPointing,
  Info,
  Moon,
  Prohibit,
  ShieldWarning,
  Star,
  Sun,
} from '@phosphor-icons/react';
import { api, detectHostPlatform, forceStopAutomation } from './api';
import { overlayView } from './matchView';
import { useLogTail } from './useLogTail';
import type {
  HearthPilotEndpointInfo,
  SampleTrainingHandoff,
  StatusSnapshot,
  ThemeMode,
} from './types';
import { RunCockpit } from './components/RunCockpit';
import { TrackerDashboardPanel } from './components/TrackerDashboardPanel';
import { SampleLibraryPanel } from './components/SampleLibraryPanel';
import { ModelTrainingPanel, type TrainingSubTab } from './components/ModelTrainingPanel';
import { SurrenderPanel } from './components/SurrenderPanel';
import { HumanizationPanel } from './components/HumanizationPanel';
import { ScheduleSystemPanel } from './components/ScheduleSystemPanel';
import { AboutPanel, GITHUB_REPO_URL } from './components/AboutPanel';
import { ComplianceAgreementGate } from './components/ComplianceAgreementGate';
import { InitializationPage } from './components/InitializationPage';
import {
  USER_AGREEMENT_STORAGE_KEY,
  USER_AGREEMENT_VERSION,
  isUserAgreementAccepted,
} from './userAgreement';

dayjs.locale('zh-cn');

type NavTab = 'cockpit' | 'tracker' | 'samples' | 'training' | 'surrender' | 'human' | 'system' | 'about';

const THEME_STORAGE_KEY = 'hs_mac_pilot_theme_mode';
const THEME_COOLDOWN_MS = 1000;

function isDarkMode(mode: ThemeMode) {
  if (mode !== 'system') return mode === 'dark';
  return typeof window === 'undefined' || !window.matchMedia || window.matchMedia('(prefers-color-scheme: dark)').matches;
}

function InnerShell({
  themeMode,
  setThemeMode,
  resolvedDark,
  onSyncServerTheme,
}: {
  themeMode: ThemeMode;
  setThemeMode: (m: ThemeMode, fromMenu?: boolean) => void;
  resolvedDark: boolean;
  onSyncServerTheme: (m: ThemeMode | null | undefined) => void;
}) {
  const { message } = AntdApp.useApp();
  const trainingLaunch = window.location.hash.includes('training=1');
  const [activeTab, setActiveTab] = useState<NavTab>(trainingLaunch ? 'training' : 'cockpit');
  const [trainingSubTab, setTrainingSubTab] = useState<TrainingSubTab>('train');
  const [pendingOpenSampleId, setPendingOpenSampleId] = useState<string | null>(null);
  const [pendingSampleQuickView, setPendingSampleQuickView] = useState<
    'all' | 'hard' | 'starred' | 'benchmark' | null
  >(null);
  const [pendingSampleHandoff, setPendingSampleHandoff] = useState<SampleTrainingHandoff | null>(null);
  const [status, setStatus] = useState<StatusSnapshot | null>(null);
  const [pilotInfo, setPilotInfo] = useState<HearthPilotEndpointInfo | null>(null);
  const [connected, setConnected] = useState<boolean>(true);
  const [showInitPage, setShowInitPage] = useState(() =>
    detectHostPlatform() === 'darwin' && window.location.hash.includes('permissions=1')
  );
  const [agreementAccepted, setAgreementAccepted] = useState<boolean>(() => {
    let localVer: string | null = null;
    try {
      localVer = localStorage.getItem(USER_AGREEMENT_STORAGE_KEY);
    } catch {
      localVer = null;
    }
    return isUserAgreementAccepted({
      localVersion: localVer,
      desktopVersion: window.hsDesktop?.initialAgreementVersion ?? null,
    });
  });

  useEffect(() => {
    if (agreementAccepted) return;
    let active = true;
    void window.hsDesktop
      ?.getUiPreferences?.()
      .then((prefs) => {
        if (!active || !prefs?.ok) return;
        if (isUserAgreementAccepted({ desktopVersion: prefs.userAgreementVersion })) {
          try {
            localStorage.setItem(USER_AGREEMENT_STORAGE_KEY, USER_AGREEMENT_VERSION);
          } catch {
            // ignore storage access errors
          }
          setAgreementAccepted(true);
        }
      })
      .catch(() => {});
    return () => {
      active = false;
    };
  }, [agreementAccepted]);

  const handleAcceptAgreement = useCallback(async () => {
    try {
      localStorage.setItem(USER_AGREEMENT_STORAGE_KEY, USER_AGREEMENT_VERSION);
    } catch {
      // ignore storage access errors
    }
    await window.hsDesktop?.acceptUserAgreement?.(USER_AGREEMENT_VERSION).catch(() => {});
    setAgreementAccepted(true);
  }, []);

  const followingMatch = Boolean(
    status?.running ||
      status?.advising ||
      status?.arena?.running ||
      status?.arena?.starting ||
      status?.phase === 'waiting'
  );
  const { lines: logs, clear: clearLogs } = useLogTail(
    api.getLogs, followingMatch || (activeTab === 'cockpit' && agreementAccepted && !showInitPage), followingMatch ? 500 : 1000, 700,
  );
  const statusRequest = useRef(0);
  const serverThemeSyncedRef = useRef<boolean>(false);

  const isElectron = useMemo(() => {
    if (typeof window === 'undefined') return false;
    return Boolean(window.hsDesktop?.isElectron || navigator.userAgent.includes('Electron'));
  }, []);

  const hostPlatform = useMemo(() => detectHostPlatform(), []);
  const stopShortcutLabel = useMemo(
    () => status?.hotkey_label || 'Ctrl+Q',
    [status?.hotkey_label]
  );
  const themeShortcutLabel = 'Ctrl+Shift+L';
  const topbarPlatformClass = !isElectron
    ? ''
    : hostPlatform === 'win32'
      ? 'is-electron-win'
      : 'is-electron-mac';

  const statusFailCountRef = useRef(0);
  const statusPollMsRef = useRef(1000);
  const fetchStatus = useCallback(async () => {
    const request = ++statusRequest.current;
    try {
      const snap = await api.getStatus();
      if (request !== statusRequest.current) return;
      if (typeof snap?.server_time !== 'string' || typeof snap.running !== 'boolean') {
        statusFailCountRef.current += 1;
        if (statusFailCountRef.current >= 3) setConnected(false);
        return;
      }
      const arenaSnap = snap.arena;
      const arenaDraftPhase = arenaSnap?.draft_overlay?.phase || '';
      const arenaStage = arenaSnap?.stage || '';
      const isArenaDraftingNow = Boolean(
        arenaSnap?.running &&
          (
            ['HERO_PICK', 'LEGENDARY_PACKAGE_PICK', 'CARD_PICK', 'REDRAFT_PICK', 'REDRAFT_CUT'].includes(arenaDraftPhase) ||
            ['hero_pick', 'legendary_pick', 'card_pick', 'redraft_pick', 'redraft_cut'].includes(arenaStage)
          )
      );
      statusPollMsRef.current = isArenaDraftingNow ? 200 : 1000;
      statusFailCountRef.current = 0;
      setStatus(snap);
      setConnected(true);
      if (!serverThemeSyncedRef.current) {
        serverThemeSyncedRef.current = true;
        onSyncServerTheme(snap.theme_mode);
      }
    } catch {
      if (request === statusRequest.current) {
        statusFailCountRef.current += 1;
        if (statusFailCountRef.current >= 3) setConnected(false);
      }
    }
  }, [onSyncServerTheme]);

  const fetchPilot = useCallback(async () => {
    try {
      const info = await api.getHearthPilot();
      setPilotInfo(info);
    } catch {
      // optional on startup
    }
  }, []);

  useEffect(() => {
    let active = true;
    let timer: number | undefined;
    const pollStatus = async () => {
      await fetchStatus();
      if (active) timer = window.setTimeout(pollStatus, statusPollMsRef.current);
    };

    void pollStatus();
    void fetchPilot();

    return () => {
      active = false;
      window.clearTimeout(timer);
    };
  }, [fetchStatus, fetchPilot]);

  const handleEmergencyCancel = useCallback(async () => {
    try {
      const res = await forceStopAutomation({
        includeCancel: true,
        onEscalate: () => {
          message.warning('检测到引擎卡死，正在强制终止并重启后台服务…');
        },
      });
      if (res.ok) {
        message.warning(res.message || '已触发全局急停，所有 AI 实测与计划任务已中止');
        await fetchStatus();
      } else {
        message.error(res.error || '急停请求失败');
      }
    } catch (err) {
      message.error(err instanceof Error ? err.message : '急停异常');
    }
  }, [fetchStatus, message]);

  useEffect(() => {
    const onMenuCancel = () => {
      void handleEmergencyCancel();
    };
    const onOpenSetup = () => {
      if (!agreementAccepted) return;
      setShowInitPage(true);
    };
    const onKeyDown = (e: KeyboardEvent) => {
      if (isElectron) return;
      if (e.ctrlKey && !e.metaKey && !e.altKey) {
        const key = e.key.toLowerCase();
        if (!e.shiftKey && key === 'q') {
          e.preventDefault();
          void handleEmergencyCancel();
        } else if (e.shiftKey && key === 'l') {
          e.preventDefault();
          window.dispatchEvent(new Event('hs-toggle-theme'));
        }
      }
    };
    window.addEventListener('hs-emergency-cancel', onMenuCancel);
    window.addEventListener('hs-open-permissions', onOpenSetup);
    window.addEventListener('keydown', onKeyDown);
    return () => {
      window.removeEventListener('hs-emergency-cancel', onMenuCancel);
      window.removeEventListener('hs-open-permissions', onOpenSetup);
      window.removeEventListener('keydown', onKeyDown);
    };
  }, [agreementAccepted, handleEmergencyCancel, isElectron]);

  const finishSetup = useCallback((trainingOnly: boolean) => {
    if (window.location.hash.includes('permissions=1')) {
      window.history.replaceState(null, '', window.location.href.split('#')[0]);
    }
    if (trainingOnly) setActiveTab('training');
    setShowInitPage(false);
    void fetchStatus();
    void fetchPilot();
  }, [fetchStatus, fetchPilot]);

  useEffect(() => {
    const onNavigateTab = (e: Event) => {
      if (!agreementAccepted) return;
      const target = (e as CustomEvent<string>).detail;
      if (
        target === 'cockpit' ||
        target === 'tracker' ||
        target === 'samples' ||
        target === 'training' ||
        target === 'surrender' ||
        target === 'human' ||
        target === 'system' ||
        target === 'about'
      ) {
        setShowInitPage(false);
        setActiveTab(target);
      }
    };
    window.addEventListener('hs-navigate-tab', onNavigateTab);
    return () => window.removeEventListener('hs-navigate-tab', onNavigateTab);
  }, [agreementAccepted]);

  const isRunning = Boolean(status?.running || status?.starting);
  const isInitializing = status === null;
  const isReconnecting = !isInitializing && !connected;
  const isArenaActive = Boolean(status?.arena?.running || status?.arena?.starting);
  const automationActive = Boolean(
    isRunning || (isArenaActive && !status?.arena?.advising_only)
  );
  const userPriorityEnabled = Boolean(status?.user_priority?.enabled);
  const userPriorityPillEnabled = status?.user_priority?.pill_enabled !== false;
  const userPriorityHotkey = status?.user_priority?.hotkey || 'Alt+R';
  const [liveControlHandoff, setLiveControlHandoff] = useState<
    StatusSnapshot['control_handoff'] | null
  >(null);

  // Sync Electron global shortcut for instant handoff/lock whenever config or connection changes
  useEffect(() => {
    if (!connected || !agreementAccepted || showInitPage) {
      void window.hsDesktop?.syncControlHotkey?.({ enabled: false, hotkey: userPriorityHotkey });
      return;
    }
    void window.hsDesktop?.syncControlHotkey?.({
      enabled: userPriorityEnabled,
      hotkey: userPriorityHotkey,
    });
  }, [agreementAccepted, connected, showInitPage, userPriorityEnabled, userPriorityHotkey]);

  // Smooth fast-tick polling for countdown ring & instant handoff status while user-priority is active
  useEffect(() => {
    if (!connected || !agreementAccepted || showInitPage || !userPriorityEnabled || !automationActive) {
      setLiveControlHandoff(null);
      window.hsDesktop?.updateControlPill?.(null);
      return;
    }
    let alive = true;
    let timer: number | undefined;
    const pollControl = async () => {
      try {
        const res = await api.getControlStatus();
        if (!alive) return;
        if (res?.ok && res.control_handoff) {
          setLiveControlHandoff(res.control_handoff);
        }
      } catch {
        // ignore transient poll errors
      }
      if (alive) {
        timer = window.setTimeout(pollControl, 260);
      }
    };
    void pollControl();
    const unsubTrigger = window.hsDesktop?.onControlHandoffTriggered?.(() => {
      if (timer) window.clearTimeout(timer);
      void pollControl();
    });
    return () => {
      alive = false;
      if (timer) window.clearTimeout(timer);
      unsubTrigger?.();
    };
  }, [agreementAccepted, automationActive, connected, showInitPage, userPriorityEnabled]);

  const effectiveControlHandoff = liveControlHandoff ?? status?.control_handoff ?? null;

  const view = useMemo(() => overlayView(status, logs), [status, logs]);
  useEffect(() => {
    const visible = connected && agreementAccepted && !showInitPage && view?.window;
    if (!visible || !view) {
      window.hsDesktop?.updateOverlay?.(null);
      return;
    }
    const payload =
      view.kind === 'match'
        ? { ...view, controlHandoff: effectiveControlHandoff, dark: resolvedDark }
        : { ...view, dark: resolvedDark };
    window.hsDesktop?.updateOverlay?.(payload);
  }, [agreementAccepted, connected, effectiveControlHandoff, showInitPage, view, resolvedDark]);

  // Sync top-center global floating control pill across all apps/spaces
  useEffect(() => {
    const visible = Boolean(
      connected &&
        agreementAccepted &&
        !showInitPage &&
        automationActive &&
        userPriorityEnabled &&
        userPriorityPillEnabled &&
        effectiveControlHandoff?.enabled &&
        effectiveControlHandoff.state !== 'disabled'
    );
    if (!visible || !effectiveControlHandoff) {
      window.hsDesktop?.updateControlPill?.(null);
      return;
    }
    window.hsDesktop?.updateControlPill?.({
      visible: true,
      dark: resolvedDark,
      handoff: effectiveControlHandoff,
      turn: status?.match?.turn ?? null,
      deck: view?.deck ?? '',
    });
  }, [
    agreementAccepted,
    automationActive,
    connected,
    effectiveControlHandoff,
    resolvedDark,
    showInitPage,
    status?.match?.turn,
    userPriorityEnabled,
    userPriorityPillEnabled,
    view?.deck,
  ]);

  // Independent Pure-Log Deck Tracker HUD overlay sync
  const trackerEnabled = Boolean(status?.tracker?.enabled);
  const trackerInGame = Boolean(status?.tracker?.in_game);
  const aiOverlayOnLeft = Boolean(view?.window && !view.dockRight);
  const aiOverlayOnRight = Boolean(view?.window && view.dockRight);
  useEffect(() => {
    if (!agreementAccepted || showInitPage || !trackerEnabled) {
      window.hsDesktop?.updateTrackerOverlay?.(null);
      return;
    }
    let alive = true;
    let timer: number | undefined;
    let consecutiveFailures = 0;
    const syncTracker = async () => {
      try {
        const res = await api.getTrackerState();
        if (!alive) return;
        consecutiveFailures = 0;
        if (res?.ok && res.config?.enabled && res.snapshot?.in_game && res.window) {
          window.hsDesktop?.updateTrackerOverlay?.({
            config: res.config,
            snapshot: res.snapshot,
            window: res.window,
            cursor: res.cursor || null,
            aiOverlayOnLeft,
            aiOverlayOnRight,
            automationActive: Boolean(automationActive || res.automation_running),
            boxOcrActive: Boolean(res.box_ocr_active),
          });
        } else {
          window.hsDesktop?.updateTrackerOverlay?.(null);
        }
      } catch {
        consecutiveFailures += 1;
        if (alive && consecutiveFailures >= 3) {
          window.hsDesktop?.updateTrackerOverlay?.(null);
        }
      }
      if (alive) {
        timer = window.setTimeout(syncTracker, trackerInGame ? 380 : 1200);
      }
    };
    void syncTracker();
    return () => {
      alive = false;
      window.clearTimeout(timer);
    };
  }, [agreementAccepted, aiOverlayOnLeft, aiOverlayOnRight, automationActive, showInitPage, trackerEnabled, trackerInGame]);

  useEffect(() => {
    const unsub = window.hsDesktop?.onTrackerOffsetCommitted?.((patch) => {
      if (patch && typeof patch === 'object') {
        void api.saveTrackerConfig(patch).catch(() => {});
      }
    });
    return () => {
      unsub?.();
    };
  }, []);

  return (
    <div
      style={{
        height: '100dvh',
        display: 'flex',
        flexDirection: 'column',
        overflow: 'hidden',
      }}
    >
      {/* Native Cross-Platform Topbar (macOS hiddenInset traffic lights / Windows 11 titleBarOverlay) */}
      <header className={`hs-topbar ${topbarPlatformClass}`}>
        {/* Brand + Status Pill */}
        <div style={{ display: 'flex', alignItems: 'center', gap: 11 }}>
          <img
            src="./logo.png"
            alt="HearthPilot-Client"
            style={{
              width: 34,
              height: 34,
              borderRadius: 9,
              objectFit: 'cover',
              boxShadow: resolvedDark
                ? '0 4px 14px -2px rgba(15, 23, 42, 0.75), 0 0 0 1px rgba(245, 214, 150, 0.26)'
                : '0 4px 12px -2px rgba(15, 23, 42, 0.25), 0 0 0 1px rgba(15, 23, 42, 0.12)',
            }}
          />
          <div>
            <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
              <span style={{ fontWeight: 800, fontSize: 15.5, letterSpacing: '-0.01em' }}>
                HearthPilot-Client
              </span>
              <Tag
                bordered={false}
                color={
                  !agreementAccepted || showInitPage || isInitializing
                    ? 'processing'
                    : isReconnecting
                      ? 'error'
                      : isRunning || status?.advising || isArenaActive
                        ? 'success'
                        : status?.phase === 'waiting'
                          ? 'processing'
                          : 'default'
                }
                style={{
                  margin: 0,
                  borderRadius: 999,
                  fontSize: 11.5,
                  fontWeight: 600,
                  display: 'inline-flex',
                  alignItems: 'center',
                  gap: 6,
                }}
              >
                <span
                  className={`hs-status-dot ${isRunning || isArenaActive ? 'pulsing' : ''}`}
                  style={{
                    backgroundColor: !agreementAccepted || showInitPage || isInitializing
                      ? '#3b82f6'
                      : isReconnecting
                        ? '#ef4444'
                        : isRunning || status?.advising || isArenaActive
                          ? '#10b981'
                          : status?.phase === 'waiting'
                            ? '#3b82f6'
                            : '#94a3b8',
                  }}
                />
                {!agreementAccepted
                  ? '用户协议'
                  : showInitPage
                    ? '系统授权'
                    : !status
                    ? '正在初始化…'
                    : isReconnecting
                      ? '正在重新连接…'
                      : status.advising
                        ? '只读录制中'
                        : isArenaActive
                          ? status.arena?.advising_only
                            ? '竞技场 · 只读选牌'
                            : `竞技场 · ${status.arena?.stage_label || '运行中'}`
                          : isRunning
                            ? `评测录制中 · ${status.state_label || '对局'}`
                            : status.phase === 'waiting'
                              ? '采样预约中'
                              : '就绪待机'}
              </Tag>
            </div>
          </div>
        </div>

        {/* Right: Light / Dark / System Theme Switcher + Global Emergency Stop */}
        <Space size={10} className="hs-no-drag">

          {/* Keep the theme indicator at its final position in the view transition snapshot. */}
          <ConfigProvider theme={{ token: { motion: false } }}>
            <Segmented
              size="small"
              className="hs-theme-picker"
              value={themeMode}
              onChange={(v) => setThemeMode(v as ThemeMode)}
              options={[
                {
                  value: 'light',
                  label: (
                    <Tooltip title={`亮色模式（切换 ${themeShortcutLabel}）`}>
                      <span style={{ display: 'inline-flex', alignItems: 'center', padding: '2px 3px' }}>
                        <Sun data-mode="light" size={15} weight={themeMode === 'light' ? 'fill' : 'regular'} />
                      </span>
                    </Tooltip>
                  ),
                },
                {
                  value: 'dark',
                  label: (
                    <Tooltip title={`暗色模式（切换 ${themeShortcutLabel}）`}>
                      <span style={{ display: 'inline-flex', alignItems: 'center', padding: '2px 3px' }}>
                        <Moon data-mode="dark" size={15} weight={themeMode === 'dark' ? 'fill' : 'regular'} />
                      </span>
                    </Tooltip>
                  ),
                },
                {
                  value: 'system',
                  label: (
                    <Tooltip title="跟随系统外观">
                      <span style={{ display: 'inline-flex', alignItems: 'center', padding: '2px 3px' }}>
                        <Desktop data-mode="system" size={15} weight={themeMode === 'system' ? 'fill' : 'regular'} />
                      </span>
                    </Tooltip>
                  ),
                },
              ]}
            />
          </ConfigProvider>

          <Tooltip title={`立即中止一切实测交互、后台线程与定时计划（快捷键 ${stopShortcutLabel}）`}>
            <Button
              danger
              size="small"
              icon={<Prohibit size={14} weight="bold" />}
              onClick={handleEmergencyCancel}
              style={{ fontWeight: 600, borderRadius: 8 }}
            >
              急停
            </Button>
          </Tooltip>

          <Tooltip title="AI 模型训练 · 实盘评测 · 对局复盘开源客户端（永久免费，不接受任何付费或赞赏），欢迎前往 GitHub 点亮 Star">
            <Button
              size="small"
              icon={<GithubLogo size={14} weight="fill" />}
              onClick={() => window.open(GITHUB_REPO_URL, '_blank', 'noopener,noreferrer')}
              style={{ fontWeight: 600, borderRadius: 8, display: 'inline-flex', alignItems: 'center', gap: 4 }}
            >
              <Star size={13} weight="fill" style={{ color: '#f59e0b' }} />
              <span>Star</span>
            </Button>
          </Tooltip>
        </Space>
      </header>

      {/* Body Shell: Left Sidebar Navigation + Scrollable Main Content Viewport */}
      <div className="hs-body-shell">
        {agreementAccepted && !showInitPage && (
          <aside className="hs-sidebar" aria-label="主导航">
            <div className="hs-sidebar-section">
              <button
                type="button"
                className={`hs-sidebar-item ${activeTab === 'cockpit' ? 'is-active' : ''}`}
                onClick={() => setActiveTab('cockpit')}
              >
                <Compass size={17} weight={activeTab === 'cockpit' ? 'fill' : 'regular'} />
                <span className="hs-sidebar-item-label">实测与录制台</span>
              </button>
              <button
                type="button"
                className={`hs-sidebar-item ${activeTab === 'tracker' ? 'is-active' : ''}`}
                onClick={() => setActiveTab('tracker')}
              >
                <Cards size={17} weight={activeTab === 'tracker' ? 'fill' : 'regular'} />
                <span className="hs-sidebar-item-label">记牌器与数据</span>
              </button>
              <button
                type="button"
                className={`hs-sidebar-item ${activeTab === 'samples' ? 'is-active' : ''}`}
                onClick={() => setActiveTab('samples')}
              >
                <FolderOpen size={17} weight={activeTab === 'samples' ? 'fill' : 'regular'} />
                <span className="hs-sidebar-item-label">样本与复盘库</span>
              </button>
              <button
                type="button"
                className={`hs-sidebar-item ${activeTab === 'training' ? 'is-active' : ''}`}
                onClick={() => setActiveTab('training')}
              >
                <Brain size={17} weight={activeTab === 'training' ? 'fill' : 'regular'} />
                <span className="hs-sidebar-item-label">模型训练与评测</span>
                {status?.training_running && (
                  <span
                    className="hs-status-dot pulsing"
                    style={{ backgroundColor: 'var(--hs-accent)' }}
                  />
                )}
              </button>
              <button
                type="button"
                className={`hs-sidebar-item ${activeTab === 'surrender' ? 'is-active' : ''}`}
                onClick={() => setActiveTab('surrender')}
              >
                <ShieldWarning size={17} weight={activeTab === 'surrender' ? 'fill' : 'regular'} />
                <span className="hs-sidebar-item-label">评测规则与守护</span>
              </button>
              <button
                type="button"
                className={`hs-sidebar-item ${activeTab === 'human' ? 'is-active' : ''}`}
                onClick={() => setActiveTab('human')}
              >
                <HandPointing size={17} weight={activeTab === 'human' ? 'fill' : 'regular'} />
                <span className="hs-sidebar-item-label">同步延时与节拍</span>
              </button>
              <button
                type="button"
                className={`hs-sidebar-item ${activeTab === 'system' ? 'is-active' : ''}`}
                onClick={() => setActiveTab('system')}
              >
                <CalendarCheck size={17} weight={activeTab === 'system' ? 'fill' : 'regular'} />
                <span className="hs-sidebar-item-label">采样窗口与系统</span>
              </button>
            </div>

            <div className="hs-sidebar-footer">
              <button
                type="button"
                className={`hs-sidebar-item ${activeTab === 'about' ? 'is-active' : ''}`}
                onClick={() => setActiveTab('about')}
              >
                <Info size={17} weight={activeTab === 'about' ? 'fill' : 'regular'} />
                <span className="hs-sidebar-item-label">关于</span>
              </button>
            </div>
          </aside>
        )}

        <div
          className={`hs-main-scroll${
            activeTab === 'cockpit' && agreementAccepted && !showInitPage && status ? ' is-cockpit-viewport' : ''
          }`}
        >
          <main className="hs-main-container" style={{ width: '100%' }}>
            {!agreementAccepted ? (
              <ComplianceAgreementGate onAccept={handleAcceptAgreement} />
            ) : showInitPage ? (
              <InitializationPage
                onComplete={finishSetup}
              />
            ) : (
              <>
                {activeTab === 'cockpit' && (status ? (
                  <RunCockpit
                    connected={connected}
                    status={status}
                    logs={logs}
                    view={view?.kind === 'match' ? view : null}
                    pilotInfo={pilotInfo}
                    onRefreshStatus={fetchStatus}
                    onRefreshPilot={fetchPilot}
                    onClearLocalLogs={clearLogs}
                    onOpenInitPage={hostPlatform === 'darwin' ? () => setShowInitPage(true) : undefined}
                    onOpenModelManager={() => {
                      setTrainingSubTab('models');
                      setActiveTab('training');
                    }}
                    onOpenSampleLibrary={(opts) => {
                      if (opts?.matchId) {
                        setPendingOpenSampleId(opts.matchId);
                      }
                      if (opts?.quickView) {
                        setPendingSampleQuickView(opts.quickView);
                      }
                      setActiveTab('samples');
                    }}
                    onTrainWithHandoff={(handoff) => {
                      setPendingSampleHandoff(handoff);
                      setTrainingSubTab('train');
                      setActiveTab('training');
                    }}
                  />
                ) : (
                  <div className="hs-cockpit-loading" role="status">
                    <Spin size="small" />
                    <span>正在启动本地服务，请稍候…</span>
                  </div>
                ))}
                {activeTab === 'tracker' && (
                  <TrackerDashboardPanel
                    initialConfig={status?.tracker?.config}
                    initialEnabled={status?.tracker?.enabled}
                    onConfigChanged={() => void fetchStatus()}
                    onOpenSampleReplay={(matchId) => {
                      if (matchId) setPendingOpenSampleId(matchId);
                      setActiveTab('samples');
                    }}
                    onTrainWithHandoff={(handoff) => {
                      setPendingSampleHandoff(handoff);
                      setTrainingSubTab('train');
                      setActiveTab('training');
                    }}
                  />
                )}
                {activeTab === 'samples' && (
                  <SampleLibraryPanel
                    initialMatchId={pendingOpenSampleId}
                    onConsumeInitialMatchId={() => setPendingOpenSampleId(null)}
                    initialQuickView={pendingSampleQuickView}
                    onConsumeInitialQuickView={() => setPendingSampleQuickView(null)}
                    onTrainWithHandoff={(handoff) => {
                      setPendingSampleHandoff(handoff);
                      setTrainingSubTab('train');
                      setActiveTab('training');
                    }}
                  />
                )}
                {activeTab === 'training' && (
                  <ModelTrainingPanel
                    subTab={trainingSubTab}
                    onChangeSubTab={setTrainingSubTab}
                    onRefreshStatus={fetchStatus}
                    onRefreshPilot={fetchPilot}
                    pendingSampleHandoff={pendingSampleHandoff}
                    onConsumePendingSampleHandoff={() => setPendingSampleHandoff(null)}
                  />
                )}
                {activeTab === 'surrender' && (status ? (
                  <SurrenderPanel status={status} onRefreshStatus={fetchStatus} />
                ) : <Spin />)}
                {activeTab === 'human' && (status ? (
                  <HumanizationPanel status={status} onRefreshStatus={fetchStatus} />
                ) : <Spin />)}
                {activeTab === 'system' && (
                  <ScheduleSystemPanel
                    status={status}
                    onRefreshStatus={fetchStatus}
                  />
                )}
                {activeTab === 'about' && <AboutPanel />}
              </>
            )}
          </main>
        </div>
      </div>
    </div>
  );
}

function readInitialThemeMode(): { mode: ThemeMode; hadLocal: boolean } {
  if (typeof window === 'undefined') return { mode: 'dark', hadLocal: false };
  try {
    const saved = localStorage.getItem(THEME_STORAGE_KEY);
    if (saved === 'light' || saved === 'dark' || saved === 'system') {
      return { mode: saved, hadLocal: true };
    }
  } catch {
    // ignore storage access errors
  }
  const desktopInitial = window.hsDesktop?.initialThemeMode;
  if (desktopInitial === 'light' || desktopInitial === 'dark' || desktopInitial === 'system') {
    try {
      localStorage.setItem(THEME_STORAGE_KEY, desktopInitial);
    } catch {
      // ignore
    }
    return { mode: desktopInitial, hadLocal: true };
  }
  return { mode: 'dark', hadLocal: false };
}

export const App: React.FC = () => {
  const initialThemeRef = useRef<{ mode: ThemeMode; hadLocal: boolean } | null>(null);
  if (!initialThemeRef.current) {
    initialThemeRef.current = readInitialThemeMode();
  }
  const [themeMode, setThemeModeState] = useState<ThemeMode>(initialThemeRef.current.mode);
  const userTouchedThemeRef = useRef<boolean>(false);

  // Only the displayed palette waits for the view transition snapshot.
  const [resolvedDark, setResolvedDark] = useState(() => isDarkMode(themeMode));

  const activeTransition = useRef<ViewTransition | null>(null);
  const themeCooldownUntil = useRef(0);
  const systemReveal = useRef<{ origin: DOMRect; expires: number } | null>(null);
  const clearTransition = useCallback(() => {
    activeTransition.current = null;
    const root = document.documentElement;
    root.classList.remove('hs-theme-reveal');
    root.style.removeProperty('--hs-reveal-origin');
    root.style.removeProperty('--hs-reveal-radius');
  }, []);

  const cancelTransition = useCallback(() => {
    if (!activeTransition.current) return;
    activeTransition.current.skipTransition();
    clearTransition();
  }, [clearTransition]);

  const changeAppearance = useCallback((dark: boolean, origin?: DOMRect) => {
    cancelTransition();
    if (!document.startViewTransition || window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
      flushSync(() => setResolvedDark(dark));
      return;
    }

    const root = document.documentElement;
    if (origin) {
      const x = origin.left + origin.width / 2;
      const y = origin.top + origin.height / 2;
      const radius = Math.hypot(Math.max(x, innerWidth - x), Math.max(y, innerHeight - y));
      root.style.setProperty('--hs-reveal-origin', `${x}px ${y}px`);
      root.style.setProperty('--hs-reveal-radius', `${radius}px`);
    }
    root.classList.toggle('hs-theme-reveal', Boolean(origin));
    const transition = document.startViewTransition(() => {
      // A skipped transition can still invoke its update callback.
      if (activeTransition.current === transition) flushSync(() => setResolvedDark(dark));
    });
    activeTransition.current = transition;
    void transition.ready.catch((error: unknown) => {
      if (error instanceof DOMException && error.name === 'AbortError' && activeTransition.current !== transition) {
        return;
      }
      console.error('主题过渡准备失败', error);
    });
    void transition.finished
      .catch((error: unknown) => console.error('主题更新失败', error))
      .finally(() => {
        if (activeTransition.current === transition) clearTransition();
      });
  }, [cancelTransition, clearTransition]);

  useLayoutEffect(() => {
    if (themeMode !== 'system' || !window.matchMedia) return;
    const mq = window.matchMedia('(prefers-color-scheme: dark)');
    const handler = (e: MediaQueryListEvent) => {
      const pending = systemReveal.current;
      systemReveal.current = null;
      const origin = pending && performance.now() < pending.expires ? pending.origin : undefined;
      changeAppearance(e.matches, origin);
    };
    mq.addEventListener('change', handler);
    return () => mq.removeEventListener('change', handler);
  }, [themeMode, changeAppearance]);

  const persistThemeEverywhere = useCallback(
    (next: ThemeMode, nextDark: boolean, syncServer = true) => {
      try {
        localStorage.setItem(THEME_STORAGE_KEY, next);
      } catch {
        // ignore
      }
      window.hsDesktop?.saveThemeMode?.(next, nextDark);
      window.hsDesktop?.notifyThemeChanged?.(nextDark);
      if (syncServer) {
        void api.saveThemeMode(next).catch(() => {
          // Engine unavailable. Electron already persisted to ui-preferences.json & ui_config.json
        });
      }
    },
    []
  );

  const setThemeMode = useCallback(
    (next: ThemeMode, fromMenu = false) => {
      const now = performance.now();
      if (next === themeMode || now < themeCooldownUntil.current) return;
      themeCooldownUntil.current = now + THEME_COOLDOWN_MS;

      userTouchedThemeRef.current = true;
      systemReveal.current = null;
      const picker = document.querySelector('.hs-theme-picker');
      const target = fromMenu ? picker : picker?.querySelector(`[data-mode="${next}"]`);
      const origin = target?.getBoundingClientRect();
      const nextDark = isDarkMode(next);
      setThemeModeState(next);
      if (nextDark === resolvedDark) {
        cancelTransition();
        // Electron reports the forced palette until nativeTheme switches back to system.
        if (next === 'system' && window.hsDesktop?.isElectron && origin) {
          systemReveal.current = { origin, expires: performance.now() + 1000 };
        }
      } else {
        changeAppearance(nextDark, origin);
      }
      persistThemeEverywhere(next, nextDark);
    },
    [cancelTransition, changeAppearance, persistThemeEverywhere, resolvedDark, themeMode]
  );

  const handleSyncServerTheme = useCallback(
    (serverMode: ThemeMode | null | undefined) => {
      if (userTouchedThemeRef.current) return;
      if (serverMode === 'light' || serverMode === 'dark' || serverMode === 'system') {
        if (!initialThemeRef.current?.hadLocal || serverMode !== themeMode) {
          // If user never had localStorage on this origin (e.g. port change or new build), restore from ui_config.json!
          if (!initialThemeRef.current?.hadLocal) {
            const dark = isDarkMode(serverMode);
            setThemeModeState(serverMode);
            setResolvedDark(dark);
            persistThemeEverywhere(serverMode, dark, false);
          } else {
            // Local/Electron preference exists -> push it to ui_config.json so disk & browser stay 100% unified
            void api.saveThemeMode(themeMode).catch(() => {});
          }
        }
      } else {
        // Seed ui_config.json with current active themeMode on first connect
        void api.saveThemeMode(themeMode).catch(() => {});
      }
    },
    [persistThemeEverywhere, themeMode]
  );

  useLayoutEffect(() => {
    const root = document.documentElement;
    root.classList.add('hs-theme-updating');
    root.dataset.theme = resolvedDark ? 'dark' : 'light';
    // Commit the palette before restoring component hover and focus transitions.
    void root.offsetWidth;
    root.classList.remove('hs-theme-updating');
    window.hsDesktop?.notifyThemeChanged?.(resolvedDark);
  }, [resolvedDark]);

  // Allow Electron native menu shortcut to toggle Light/Dark mode seamlessly
  useLayoutEffect(() => {
    const onMenuToggle = () => {
      setThemeMode(isDarkMode(themeMode) ? 'light' : 'dark', true);
    };
    window.addEventListener('hs-toggle-theme', onMenuToggle);
    return () => window.removeEventListener('hs-toggle-theme', onMenuToggle);
  }, [themeMode, setThemeMode]);

  return (
    <ConfigProvider
      locale={zhCN}
      theme={{
        algorithm: resolvedDark ? antdTheme.darkAlgorithm : antdTheme.defaultAlgorithm,
        token: {
          colorPrimary: resolvedDark ? '#3b82f6' : '#2563eb',
          colorInfo: resolvedDark ? '#3b82f6' : '#2563eb',
          colorBgBase: resolvedDark ? '#090d14' : '#f3f5f9',
          colorBgContainer: resolvedDark ? '#111622' : '#ffffff',
          colorBgElevated: resolvedDark ? '#171e2e' : '#ffffff',
          borderRadius: 10,
          fontFamily:
            "'Plus Jakarta Sans', 'Geist', 'PingFang SC', 'Hiragino Sans GB', -apple-system, BlinkMacSystemFont, sans-serif",
        },
        components: {
          Segmented: {
            trackBg: resolvedDark ? 'rgba(255, 255, 255, 0.05)' : 'rgba(15, 23, 42, 0.055)',
            itemSelectedBg: resolvedDark ? '#1e293b' : '#ffffff',
          },
          Select: {
            controlHeightLG: 44,
          },
        },
      }}
    >
      <AntdApp>
        <InnerShell
          themeMode={themeMode}
          setThemeMode={setThemeMode}
          resolvedDark={resolvedDark}
          onSyncServerTheme={handleSyncServerTheme}
        />
      </AntdApp>
    </ConfigProvider>
  );
};

export default App;
