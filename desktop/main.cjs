const {
  app,
  BrowserWindow,
  desktopCapturer,
  globalShortcut,
  Menu,
  Tray,
  dialog,
  ipcMain,
  nativeImage,
  nativeTheme,
  session,
  shell,
  systemPreferences,
} = require('electron');
const path = require('path');
const fs = require('fs');
const os = require('os');
const crypto = require('crypto');
const { spawn, execFileSync } = require('child_process');
const { bundledRuntime, startupView } = require('./bundled-runtime.cjs');
const {
  resolveDevServerUrl,
  resolveDevSourceRoot,
  isDevPythonWatchEnabled,
  collectDevForwardArgs,
  applyDevPythonEnv,
  createPythonReloader,
} = require('./dev-mode.cjs');
const { RpcBridge } = require('./rpc-bridge.cjs');
const {
  shouldDisableHardwareAcceleration,
  recordCrashAndDecideFallback,
  buildFallbackDiagnosticHtml,
} = require('./render-guard.cjs');
const { bindMatchOverlay } = require('./match-overlay.cjs');
const { bindTrackerOverlay } = require('./tracker-overlay.cjs');
const {
  bindControlPillOverlay,
  normalizeElectronAccelerator,
} = require('./control-pill-overlay.cjs');
const { createMacTrayController } = require('./mac-tray.cjs');
const {
  isWindowsStorePythonAlias,
  findWindowsUv,
  findRealWindowsPython,
  buildWindowsEnvProbeFallback,
  buildWindowsBootstrapPsArgs,
  coordinateWindowsStartupElevation,
} = require('./windows-bootstrap.cjs');

const IS_MAC = process.platform === 'darwin';
const IS_WIN = process.platform === 'win32';

// macOS 27 起「辅助功能」被拆成 Accessibility（仅 Apple 特批辅助技术，用户不能手动添加）
// 与「系统与应用保护覆盖（System & App Protection Override）」；旧 Privacy_Accessibility URL
// 在 27.3 上会跳到没有 +/- 的功能页，用户找不到自己的 App。
// 注意：这些常量必须放在模块顶层 —— IPC handler（collectMacPermissionState / hs:request-mac-permission
// 等）也在模块顶层调用它们，放在 createMainWindow() 函数作用域里会导致 ReferenceError。
const macOSProductVersion = (() => {
  if (!IS_MAC) return '';
  try {
    return String(execFileSync('/usr/bin/sw_vers', ['-productVersion'], { encoding: 'utf8' })).trim();
  } catch {
    return '';
  }
})();
const macOSMajorVersion = (() => {
  const major = parseInt(macOSProductVersion.split('.')[0], 10);
  return Number.isFinite(major) ? major : 0;
})();
const MACOS27_PRIVACY_URL = 'x-apple.systempreferences:com.apple.settings.PrivacySecurity.extension';
const macAccessibilitySettingsUrl = () => (
  macOSMajorVersion >= 27
    ? MACOS27_PRIVACY_URL
    : 'x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility'
);
const macScreenSettingsUrl = () => (
  'x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture'
);

if (IS_WIN) {
  app.setAppUserModelId('com.hearthpilot.client');
}

function isWindowsAdmin() {
  if (!IS_WIN) return true;
  try {
    execFileSync('net', ['session'], { windowsHide: true, stdio: 'ignore' });
    return true;
  } catch {
    return false;
  }
}

function relaunchElevatedWindows() {
  if (!IS_WIN) return false;
  const portableExe = process.env.PORTABLE_EXECUTABLE_FILE;
  const targetExe = portableExe && fs.existsSync(portableExe) ? portableExe : process.execPath;
  const passArgs = [];
  if (!app.isPackaged && !portableExe) {
    for (const a of process.argv.slice(1)) {
      if (a && a !== '--elevated-retry' && a !== '--no-elevate') passArgs.push(a);
    }
  } else {
    passArgs.push(...collectDevForwardArgs(process.env, process.argv));
  }
  passArgs.push('--elevated-retry');
  const psQuote = (s) => {
    const str = String(s);
    const wrapped = /\s/.test(str) ? `"${str.replace(/"/g, '\\"')}"` : str;
    return `'${wrapped.replace(/'/g, "''")}'`;
  };
  const argListExpr = `@(${passArgs.map(psQuote).join(', ')})`;
  const psCmd = `Start-Process -FilePath ${psQuote(targetExe)} -ArgumentList ${argListExpr} -Verb RunAs`;
  try {
    execFileSync('powershell.exe', ['-NoProfile', '-WindowStyle', 'Hidden', '-Command', psCmd], {
      windowsHide: true,
      stdio: 'ignore',
    });
    return true;
  } catch {
    return false;
  }
}

function maybeElevateWindowsOnStartup() {
  if (!IS_WIN) return false;
  if (
    process.env.HEARTHPILOT_CLIENT_NO_ELEVATE === '1' ||
    process.argv.includes('--no-elevate') ||
    process.argv.includes('--elevated-retry')
  ) {
    return false;
  }
  if (isWindowsAdmin()) return false;
  return relaunchElevatedWindows();
}

const rpcBridge = new RpcBridge();
let mainWindow = null;
let pendingSplashWindow = null;
let appTray = null;
let macTrayCtrl = null;
let controlPillCtrl = null;
let activeControlShortcut = '';
let activeProjectRoot = null;
let isQuitting = false;
let shutdownInProgress = false;
let envProbeInFlight = null;
let envInstallInFlight = false;
let lastEnvProbeResult = null;
let forceResetPromise = null;
let softwareRenderActive = false;
let gpuFallbackRelaunching = false;
const DEV_SERVER_URL = resolveDevServerUrl(process.env, process.argv);
const DEV_SOURCE_ROOT = resolveDevSourceRoot(process.env, process.argv);
const DEV_WATCH_PY = Boolean(DEV_SOURCE_ROOT && isDevPythonWatchEnabled(process.env, process.argv));
let pythonDevReloader = null;
let devReloadInFlight = null;

function readJsonSafe(filePath) {
  try {
    if (!fs.existsSync(filePath)) return null;
    return JSON.parse(fs.readFileSync(filePath, 'utf8'));
  } catch {
    return null;
  }
}

function writeUiPreferencesPatch(patch) {
  try {
    const p = path.join(app.getPath('userData'), 'ui-preferences.json');
    fs.mkdirSync(path.dirname(p), { recursive: true });
    const prev = readJsonSafe(p) || {};
    const next = { ...prev, ...(patch || {}) };
    fs.writeFileSync(p, JSON.stringify(next, null, 2), 'utf8');
    return next;
  } catch {
    return null;
  }
}

// Configure software rendering BEFORE app.whenReady() if persisted or requested via CLI/env
try {
  const bootPrefs = readJsonSafe(path.join(app.getPath('userData'), 'ui-preferences.json'));
  if (shouldDisableHardwareAcceleration({ argv: process.argv, env: process.env, prefs: bootPrefs })) {
    softwareRenderActive = true;
    app.disableHardwareAcceleration();
    app.commandLine.appendSwitch('disable-gpu');
  }
} catch {
  // ignore early boot preference errors
}

function isPidAlive(pid) {
  const num = Number(pid);
  if (!Number.isInteger(num) || num <= 1) return false;
  try {
    process.kill(num, 0);
    return true;
  } catch (err) {
    return Boolean(err && err.code === 'EPERM');
  }
}

function resolveRpcScriptRel(projectRoot) {
  if (fs.existsSync(path.join(projectRoot, 'desktop', 'engine', 'rpc_server.py'))) {
    return path.join('desktop', 'engine', 'rpc_server.py');
  }
  return path.join('engine', 'rpc_server.py');
}

function resolvePilotDirRel(projectRoot) {
  const vendorRel = path.join('packages', 'hpc-sim-pilot', 'vendor', 'HearthPilot');
  if (fs.existsSync(path.join(projectRoot, vendorRel))) return vendorRel;
  if (fs.existsSync(path.join(projectRoot, 'HearthPilot'))) return 'HearthPilot';
  if (fs.existsSync(path.join(projectRoot, 'hearthpilot'))) return 'hearthpilot';
  return vendorRel;
}

function isValidProjectRoot(dir) {
  if (!dir || typeof dir !== 'string') return false;
  try {
    return (
      fs.existsSync(path.join(dir, 'desktop', 'engine', 'rpc_server.py')) ||
      fs.existsSync(path.join(dir, 'engine', 'rpc_server.py'))
    );
  } catch {
    return false;
  }
}

function resolveBootstrapScriptRel(projectRoot) {
  return fs.existsSync(path.join(projectRoot, 'scripts', 'env_bootstrap.py'))
    ? path.join('scripts', 'env_bootstrap.py')
    : 'env_bootstrap.py';
}

function getUserLocatorPath() {
  return path.join(app.getPath('userData'), 'backend-locator.json');
}

function getUiPreferencesPath() {
  return path.join(app.getPath('userData'), 'ui-preferences.json');
}

function readAlwaysRunAsAdminPref() {
  const prefs = readJsonSafe(getUiPreferencesPath());
  return Boolean(prefs && prefs.alwaysRunAsAdmin === true);
}

function readAcceptedUserAgreementVersion() {
  const prefs = readJsonSafe(getUiPreferencesPath());
  const ver = prefs && typeof prefs.userAgreementVersion === 'string'
    ? prefs.userAgreementVersion.trim()
    : '';
  return ver;
}

function persistUserAgreementVersion(version) {
  const clean = String(version || '').trim();
  if (!clean) return '';
  const patch = {
    userAgreementVersion: clean,
    userAgreementAcceptedAt: new Date().toISOString(),
  };
  try {
    const prefsPath = getUiPreferencesPath();
    const prev = readJsonSafe(prefsPath) || {};
    writeJsonAtomicSync(prefsPath, { ...prev, ...patch });
  } catch {
    writeUiPreferencesPatch(patch);
  }
  return clean;
}

function setAlwaysRunAsAdminPref(enabled) {
  const nextVal = Boolean(enabled);
  try {
    const prefsPath = getUiPreferencesPath();
    const prev = readJsonSafe(prefsPath) || {};
    writeJsonAtomicSync(prefsPath, { ...prev, alwaysRunAsAdmin: nextVal });
  } catch {
    writeUiPreferencesPatch({ alwaysRunAsAdmin: nextVal });
  }
  try {
    buildAppMenu();
  } catch {
    // ignore before app is ready
  }
  try {
    refreshWindowsTrayMenu();
  } catch {
    // ignore when tray is not initialized
  }
  if (mainWindow && !mainWindow.isDestroyed()) {
    mainWindow.webContents.send('hs:ui-preferences-changed', {
      alwaysRunAsAdmin: nextVal,
    });
  }
  return nextVal;
}

function readSavedThemeMode(projectRoot) {
  const prefs = readJsonSafe(getUiPreferencesPath());
  if (prefs && ['light', 'dark', 'system'].includes(prefs.themeMode)) {
    return prefs.themeMode;
  }
  if (projectRoot) {
    const cfg = readJsonSafe(path.join(projectRoot, 'ui_config.json'));
    if (cfg && ['light', 'dark', 'system'].includes(cfg.theme_mode)) {
      return cfg.theme_mode;
    }
  }
  return 'dark';
}

function writeJsonAtomicSync(filePath, data) {
  const dir = path.dirname(filePath);
  fs.mkdirSync(dir, { recursive: true });
  const tmpPath = path.join(dir, `.${path.basename(filePath)}.${process.pid}.${Date.now()}.tmp`);
  try {
    fs.writeFileSync(tmpPath, JSON.stringify(data, null, 2), 'utf8');
    fs.renameSync(tmpPath, filePath);
  } finally {
    if (fs.existsSync(tmpPath)) {
      try {
        fs.unlinkSync(tmpPath);
      } catch {
        // ignore
      }
    }
  }
}

function persistThemeModeDisk(mode, projectRoot) {
  const norm = ['light', 'dark', 'system'].includes(mode) ? mode : 'dark';
  try {
    const prefsPath = getUiPreferencesPath();
    const prev = readJsonSafe(prefsPath) || {};
    writeJsonAtomicSync(prefsPath, { ...prev, themeMode: norm });
  } catch {
    // ignore
  }
  // When the Python RPC engine is running, POST /api/theme is the sole writer for ui_config.json
  // to avoid cross-process read/write races. Only touch ui_config.json offline before engine boot.
  if (projectRoot && !rpcBridge.isRunning()) {
    const uiCfgPath = path.join(projectRoot, 'ui_config.json');
    try {
      const exists = fs.existsSync(uiCfgPath);
      const existing = readJsonSafe(uiCfgPath);
      if (exists && (!existing || typeof existing !== 'object')) {
        // Refuse to clobber an unreadable/mid-write ui_config.json with an empty object.
      } else {
        const next = existing && typeof existing === 'object' ? { ...existing } : {};
        if (next.theme_mode !== norm) {
          next.theme_mode = norm;
          writeJsonAtomicSync(uiCfgPath, next);
        }
      }
    } catch {
      // ignore
    }
  }
  try {
    nativeTheme.themeSource = norm;
  } catch {
    // ignore
  }
}

function resolveBundledReactIndex(projectRoot) {
  const candidates = [
    path.join(__dirname, 'web-dist', 'index.html'),
    projectRoot ? path.join(projectRoot, 'frontend', 'dist', 'index.html') : '',
    path.resolve(__dirname, '..', 'frontend', 'dist', 'index.html'),
  ];
  for (const c of candidates) {
    if (c && fs.existsSync(c)) return c;
  }
  return path.join(__dirname, 'splash.html');
}

async function loadCockpitView(projectRoot, hash = '') {
  if (!mainWindow || mainWindow.isDestroyed()) return;
  if (DEV_SERVER_URL) {
    const targetUrl = hash ? `${DEV_SERVER_URL}/#${hash}` : DEV_SERVER_URL;
    await mainWindow.loadURL(targetUrl);
    return;
  }
  const indexHtml = resolveBundledReactIndex(projectRoot);
  await mainWindow.loadFile(indexHtml, hash ? { hash } : undefined);
}

async function showMacPermissions() {
  if (!IS_MAC || !mainWindow || mainWindow.isDestroyed()) return;
  await mainWindow.webContents.executeJavaScript(
    "window.dispatchEvent(new Event('hs-open-permissions'));"
  );
}

function migrateLegacyWorkspaceUserData(targetDir, seedPilotRel, seedDir = '') {
  // 1) Migrate legacy v1.2/v1.3 `hslegend-arriver/` or `arriver/` user data up to runtime-workspace root
  for (const legacyName of ['hslegend-arriver', 'arriver']) {
    const legacyDir = path.join(targetDir, legacyName);
    if (!fs.existsSync(legacyDir)) continue;
    for (const userItem of ['ui_config.json', 'ui_config.db', 'ui_config.db-wal', 'ui_config.db-shm', 'ui_templates', 'cumulative_stats.json', 'ui_log_last.txt', 'logs', 'log', 'plugins']) {
      const oldPath = path.join(legacyDir, userItem);
      const newPath = path.join(targetDir, userItem);
      if (fs.existsSync(oldPath) && !fs.existsSync(newPath)) {
        try {
          fs.cpSync(oldPath, newPath, { recursive: true });
        } catch {
          // best-effort user data migration
        }
      }
    }
    try {
      fs.rmSync(legacyDir, { recursive: true, force: true });
    } catch {
      // ignore if temporarily locked
    }
  }

  // 2) Migrate legacy top-level `HearthPilot/checkpoints/*.pt` into `packages/hpc-sim-pilot/vendor/HearthPilot/checkpoints/`
  const newPilotDir = path.join(targetDir, seedPilotRel);
  for (const legacyPilotName of ['HearthPilot', 'hearthpilot']) {
    const oldPilot = path.join(targetDir, legacyPilotName);
    if (!fs.existsSync(oldPilot) || path.resolve(oldPilot) === path.resolve(newPilotDir)) continue;
    const oldCkpt = path.join(oldPilot, 'checkpoints');
    const newCkpt = path.join(newPilotDir, 'checkpoints');
    if (fs.existsSync(oldCkpt)) {
      try {
        fs.mkdirSync(newCkpt, { recursive: true });
        for (const f of fs.readdirSync(oldCkpt)) {
          if (!f.endsWith('.pt')) continue;
          const src = path.join(oldCkpt, f);
          const dst = path.join(newCkpt, f);
          if (!fs.existsSync(dst)) fs.copyFileSync(src, dst);
        }
      } catch {
        // best-effort checkpoint preservation
      }
    }
    try {
      fs.rmSync(oldPilot, { recursive: true, force: true });
    } catch {
      // ignore
    }
  }

  // 3) Migrate checkpoints from any renamed `packages/*-sim-pilot` directory and prune obsolete package dirs
  const targetPkgsDir = path.join(targetDir, 'packages');
  const seedPkgsDir = seedDir ? path.join(seedDir, 'packages') : '';
  if (fs.existsSync(targetPkgsDir) && seedPkgsDir && fs.existsSync(seedPkgsDir)) {
    try {
      const validPkgNames = new Set(fs.readdirSync(seedPkgsDir));
      const newCkpt = path.join(newPilotDir, 'checkpoints');
      for (const entry of fs.readdirSync(targetPkgsDir, { withFileTypes: true })) {
        if (!entry.isDirectory() || validPkgNames.has(entry.name)) continue;
        const staleDir = path.join(targetPkgsDir, entry.name);
        const staleCkpt = path.join(staleDir, 'vendor', 'HearthPilot', 'checkpoints');
        if (fs.existsSync(staleCkpt)) {
          try {
            fs.mkdirSync(newCkpt, { recursive: true });
            for (const f of fs.readdirSync(staleCkpt)) {
              if (!f.endsWith('.pt')) continue;
              const src = path.join(staleCkpt, f);
              const dst = path.join(newCkpt, f);
              if (!fs.existsSync(dst)) fs.copyFileSync(src, dst);
            }
          } catch {
            // best-effort checkpoint preservation
          }
        }
        try {
          fs.rmSync(staleDir, { recursive: true, force: true });
        } catch {
          // ignore if temporarily locked
        }
      }
    } catch {
      // ignore
    }
  }
}

function ensureSeededRuntimeWorkspace(seedDir) {
  if (!isValidProjectRoot(seedDir)) return null;
  const targetDir = path.join(app.getPath('userData'), 'runtime-workspace');
  const markerPath = path.join(targetDir, '.seed-meta.json');
  const currentVersion = String(app.getVersion() || '0.0.0');
  const seedPilotRel = resolvePilotDirRel(seedDir);
  const pilotSrcPath = path.join(seedDir, seedPilotRel, 'exp', 'AutoStoneAdvisor.cs');
  const pilotStamp = (() => {
    try {
      const buf = fs.readFileSync(pilotSrcPath);
      return crypto.createHash('sha256').update(buf).digest('hex').slice(0, 16);
    } catch {
      return '0';
    }
  })();

  const seedStat = (() => {
    try {
      const feIndex = path.join(seedDir, 'frontend', 'dist', 'index.html');
      const feMtime = fs.existsSync(feIndex) ? Math.trunc(fs.statSync(feIndex).mtimeMs) : 0;
      const bootFile = path.join(seedDir, 'scripts', 'env_bootstrap.py');
      const bootStamp = fs.existsSync(bootFile)
        ? `${fs.statSync(bootFile).size}:${Math.trunc(fs.statSync(bootFile).mtimeMs)}`
        : '0';
      const coreStamp = [
        'desktop/engine/rpc_server.py',
        'desktop/engine/agent.py',
        'desktop/engine/arena.py',
        'desktop/engine/automation.py',
        'desktop/engine/resident.py',
        'desktop/engine/samples.py',
        'desktop/engine/settings.py',
        'desktop/engine/state.py',
        'desktop/engine/system.py',
        'desktop/engine/tracker.py',
        'desktop/engine/training.py',
        'desktop/match-overlay.cjs',
        'desktop/tracker-overlay.cjs',
        'desktop/mac-tray.cjs',
        'packages/hpc-operator/src/hpc_operator/actuator/constants/constants.py',
        'packages/hpc-operator/src/hpc_operator/core/adapters/legacy/recommendation.py',
        'packages/hpc-operator/src/hpc_operator/core/adapters/legacy/recommendation_parser.py',
        'packages/hpc-operator/src/hpc_operator/perception/log_op.py',
        'packages/hpc-operator/src/hpc_operator/perception/tracker/__init__.py',
        'packages/hpc-operator/src/hpc_operator/perception/tracker/archetype.py',
        'packages/hpc-operator/src/hpc_operator/perception/tracker/counters.py',
        'packages/hpc-operator/src/hpc_operator/perception/tracker/engine.py',
        'packages/hpc-operator/src/hpc_operator/perception/tracker/lethal.py',
        'packages/hpc-operator/src/hpc_operator/perception/tracker/opponent_hand.py',
        'packages/hpc-operator/src/hpc_operator/perception/tracker/related_cards.py',
        'packages/hpc-operator/src/hpc_operator/perception/tracker/secrets.py',
        'packages/hpc-operator/src/hpc_operator/perception/tracker/stats_store.py',
        'packages/hpc-strategies/src/hpc_strategies/arena/ingame_discover.py',
        'packages/hpc-strategies/src/hpc_strategies/arena/mulligan_advisor.py',
        'packages/hpc-strategies/src/hpc_strategies/arena/threat_watch.py',
        'packages/hpc-operator/src/hpc_operator/telemetry/sample_library/__init__.py',
        'packages/hpc-operator/src/hpc_operator/telemetry/sample_library/store.py',
        'packages/hpc-operator/src/hpc_operator/telemetry/sample_library/importer.py',
        'packages/hpc-operator/src/hpc_operator/telemetry/sample_library/redaction.py',
        'packages/hpc-operator/src/hpc_operator/telemetry/sample_library/snapshot.py',
        'packages/hpc-protocol/src/hpc_protocol/__init__.py',
        'packages/hpc-protocol/src/hpc_protocol/interfaces.py',
        'packages/hpc-protocol/src/hpc_protocol/models.py',
        'packages/hpc-protocol/src/hpc_protocol/arena.py',
        'packages/hpc-operator/src/hpc_operator/actuator/fsm_action.py',
        'packages/hpc-operator/src/hpc_operator/actuator/fsm_runtime/concede.py',
        'packages/hpc-operator/src/hpc_operator/actuator/arena_runner.py',
        'packages/hpc-operator/src/hpc_operator/perception/arena_log.py',
        'packages/hpc-operator/src/hpc_operator/perception/arena_vision.py',
        'packages/hpc-operator/src/hpc_operator/perception/card_catalog.py',
        'packages/hpc-strategies/src/hpc_strategies/__init__.py',
        'packages/hpc-strategies/src/hpc_strategies/arena/firestone_feed.py',
        'packages/hpc-strategies/src/hpc_strategies/arena/hsbox_draft.py',
        'packages/hpc-strategies/src/hpc_strategies/arena/hsreplay_feed.py',
        'packages/hpc-strategies/src/hpc_strategies/arena/scorer.py',
        'packages/hpc-operator/src/hpc_operator/core/adapters/platform/macos.py',
        'packages/hpc-operator/src/hpc_operator/core/application/consumed_actions.py',
        'packages/hpc-operator/src/hpc_operator/core/application/recommendation_flow.py',
        'packages/hpc-operator/src/hpc_operator/perception/config.py',
        'packages/hpc-operator/src/hpc_operator/perception/log_state.py',
        'packages/hpc-operator/src/hpc_operator/perception/observation_adapter.py',
        'packages/hpc-operator/src/hpc_operator/perception/strategy.py',
        'packages/hpc-operator/src/hpc_operator/cli.py',
        'packages/hpc-operator/src/hpc_operator/actuator/flow/mulligan_flow.py',
        'packages/hpc-operator/src/hpc_operator/mcp/__init__.py',
        'packages/hpc-operator/src/hpc_operator/mcp/scaffold.py',
        'packages/hpc-operator/src/hpc_operator/mcp/server.py',
        'packages/hpc-operator/src/hpc_operator/mcp/tools.py',
        'packages/hpc-operator/src/hpc_operator/runtime/agent_broker.py',
        'packages/hpc-operator/src/hpc_operator/runtime/bridge.py',
        'packages/hpc-operator/src/hpc_operator/runtime/local_ipc.py',
        'packages/hpc-operator/src/hpc_operator/runtime/runners.py',
        'packages/hpc-operator/src/hpc_operator/runtime/sdk_host.py',
        'packages/hpc-strategies/src/hpc_strategies/hsbox/box_api/launcher.py',
        'packages/hpc-strategies/src/hpc_strategies/hsbox/box_api/reader.py',
        'packages/hpc-sim-pilot/src/hpc_sim_pilot/_training_metadata.py',
        'packages/hpc-sim-pilot/src/hpc_sim_pilot/advisor.py',
        'packages/hpc-sim-pilot/src/hpc_sim_pilot/custom_pilot.py',
        'packages/hpc-sim-pilot/src/hpc_sim_pilot/hardware.py',
        'packages/hpc-sim-pilot/src/hpc_sim_pilot/planner.py',
        'packages/hpc-sim-pilot/src/hpc_sim_pilot/portable_model.py',
        'packages/hpc-sim-pilot/src/hpc_sim_pilot/portable_advisor_bridge.py',
        'packages/hpc-sim-pilot/src/hpc_sim_pilot/snapshot_provider.py',
        'packages/hpc-sim-pilot/src/hpc_sim_pilot/training_service.py',
        'packages/hpc-sim-pilot/src/hpc_sim_pilot/advisor_bridge.py',
        'packages/hpc-sim-pilot/src/hpc_sim_pilot/official_bundle.py',
        'packages/hpc-sim-pilot/src/hpc_sim_pilot/training_worker.py',
        'packages/hpc-sim-pilot/vendor/HearthPilot/exp/v62/v7_baseline.json',
      ]
        .map((rel) => {
          const p = path.join(seedDir, rel);
          if (!fs.existsSync(p)) return '0';
          const s = fs.statSync(p);
          return `${s.size}:${Math.trunc(s.mtimeMs)}`;
        })
        .join(',');
      return `${currentVersion}:${seedPilotRel}:${feMtime}:${pilotStamp}:${bootStamp}:${coreStamp}`;
    } catch {
      return currentVersion;
    }
  })();

  const existingMeta = readJsonSafe(markerPath);
  const seedHasFrontend = fs.existsSync(path.join(seedDir, 'frontend', 'dist', 'index.html'));
  const targetHasFrontend = fs.existsSync(path.join(targetDir, 'frontend', 'dist', 'index.html'));
  const hasSeedEngine = !app.isPackaged || (
    fs.existsSync(path.join(targetDir, seedPilotRel, 'exp', 'autostone_advisor_bridge.py'))
  );
  if (
    existingMeta &&
    existingMeta.seedStamp === seedStat &&
    hasSeedEngine &&
    isValidProjectRoot(targetDir) &&
    (!seedHasFrontend || targetHasFrontend)
  ) {
    return targetDir;
  }

  try {
    fs.mkdirSync(targetDir, { recursive: true });
    migrateLegacyWorkspaceUserData(targetDir, seedPilotRel, seedDir);

    if (seedHasFrontend) {
      fs.rmSync(path.join(targetDir, 'frontend', 'dist'), { recursive: true, force: true });
    }
    if (!app.isPackaged && existingMeta && existingMeta.pilotStamp && existingMeta.pilotStamp !== pilotStamp) {
      fs.rmSync(path.join(targetDir, seedPilotRel, 'exp', 'bin'), { recursive: true, force: true });
    }

    const rootPreserveNames = new Set([
      '.venv',
      'cache',
      'logs',
      'log',
      'plugins',
      'ui_config.json',
      'ui_config.db',
      'ui_config.db-wal',
      'ui_config.db-shm',
      'ui_templates',
      'cumulative_stats.json',
      'ui_log_last.txt',
      'data',
    ]);
    const recursiveSkipNames = new Set(['bin', 'obj']);
    const copyTreePreservingUserData = (src, dst, depth = 0) => {
      const entries = fs.readdirSync(src, { withFileTypes: true });
      fs.mkdirSync(dst, { recursive: true });
      for (const entry of entries) {
        if (recursiveSkipNames.has(entry.name)) continue;
        if (depth === 0 && rootPreserveNames.has(entry.name)) continue;
        const srcPath = path.join(src, entry.name);
        const dstPath = path.join(dst, entry.name);
        if (entry.isDirectory()) {
          copyTreePreservingUserData(srcPath, dstPath, depth + 1);
        } else if (entry.isFile()) {
          if (entry.name.endsWith('.pt') && fs.existsSync(dstPath)) continue;
          fs.copyFileSync(srcPath, dstPath);
        }
      }
    };
    copyTreePreservingUserData(seedDir, targetDir, 0);
    fs.writeFileSync(
      markerPath,
      JSON.stringify(
        { seedStamp: seedStat, pilotStamp, version: currentVersion, syncedAt: new Date().toISOString() },
        null,
        2
      ),
      'utf8'
    );
    return isValidProjectRoot(targetDir) ? targetDir : null;
  } catch (err) {
    console.error('[HearthPilot-Client] Failed to sync bundled backend workspace:', err);
    if (app.isPackaged) return null;
    return isValidProjectRoot(targetDir) ? targetDir : seedDir;
  }
}

function readCliProjectRootArg(argv = process.argv) {
  if (!Array.isArray(argv)) return '';
  for (const arg of argv) {
    if (typeof arg === 'string' && arg.startsWith('--project-root=')) {
      return arg.slice('--project-root='.length).trim();
    }
  }
  return '';
}

function resolveInstalledBundledResourcesDir(projectRoot = '') {
  if (app.isPackaged) return process.resourcesPath;
  if (projectRoot) {
    const localVenvPy = IS_WIN
      ? [
          path.join(projectRoot, '.venv', 'Scripts', 'python.exe'),
          path.join(projectRoot, 'runtime', 'python', 'python.exe'),
          path.join(projectRoot, 'python', 'python.exe'),
        ]
      : [
          path.join(projectRoot, '.venv', 'bin', 'python3'),
          path.join(projectRoot, '.venv', 'bin', 'python'),
        ];
    if (localVenvPy.some((p) => fs.existsSync(p))) {
      return null;
    }
  }
  const pyRel = IS_WIN
    ? path.join('runtime', 'python', 'python.exe')
    : path.join('runtime', 'python', 'bin', 'python3.12');
  const candidates = [];
  if (process.env.HEARTHPILOT_BUNDLED_RESOURCES) {
    candidates.push(process.env.HEARTHPILOT_BUNDLED_RESOURCES);
  }
  if (IS_WIN) {
    if (process.env.LOCALAPPDATA) {
      candidates.push(path.join(process.env.LOCALAPPDATA, 'Programs', 'HearthPilot-Client', 'resources'));
    }
    candidates.push(
      path.join(process.env.ProgramFiles || process.env.PROGRAMFILES || 'C:\\Program Files', 'HearthPilot-Client', 'resources')
    );
  } else if (IS_MAC) {
    candidates.push('/Applications/HearthPilot-Client.app/Contents/Resources');
  }
  for (const dir of candidates) {
    if (dir && fs.existsSync(path.join(dir, pyRel))) {
      return dir;
    }
  }
  return null;
}

async function resolveProjectRoot(forcePrompt = false) {
  if (app.isPackaged) {
    return ensureSeededRuntimeWorkspace(path.join(process.resourcesPath, 'backend'));
  }
  if (!forcePrompt) {
    const candidates = [];
    const cliProjectRoot = readCliProjectRootArg(process.argv);
    if (cliProjectRoot) candidates.push(cliProjectRoot);
    if (process.env.HEARTHPILOT_CLIENT_ROOT) candidates.push(process.env.HEARTHPILOT_CLIENT_ROOT);
    if (process.env.HS_PILOT_ROOT) candidates.push(process.env.HS_PILOT_ROOT);

    const userLoc = readJsonSafe(getUserLocatorPath());
    if (userLoc && userLoc.projectRoot) candidates.push(userLoc.projectRoot);

    if (!app.isPackaged) {
      candidates.push(path.resolve(__dirname, '..'));
    }

    for (const c of candidates) {
      if (isValidProjectRoot(c)) return c;
    }

    if (process.resourcesPath) {
      const bundledSeed = path.join(process.resourcesPath, 'backend');
      if (isValidProjectRoot(bundledSeed)) {
        const synced = ensureSeededRuntimeWorkspace(bundledSeed);
        if (synced && isValidProjectRoot(synced)) return synced;
      }
    }

    const fallbackCandidates = [];
    if (process.resourcesPath) {
      fallbackCandidates.push(
        path.resolve(process.resourcesPath, '..', '..'),
        path.resolve(process.resourcesPath, '..')
      );
    }
    if (process.env.PORTABLE_EXECUTABLE_DIR) {
      fallbackCandidates.push(
        process.env.PORTABLE_EXECUTABLE_DIR,
        path.join(process.env.PORTABLE_EXECUTABLE_DIR, 'backend'),
        path.resolve(process.env.PORTABLE_EXECUTABLE_DIR, '..')
      );
    }
    const bundledLoc = readJsonSafe(path.join(__dirname, 'backend-locator.json'));
    if (bundledLoc && bundledLoc.projectRoot) fallbackCandidates.push(bundledLoc.projectRoot);

    fallbackCandidates.push(
      path.resolve(__dirname, '..'),
      path.join(os.homedir(), 'workspace', 'HearthPilot-Client'),
      path.join(os.homedir(), 'HearthPilot-Client'),
      path.join(os.homedir(), 'workspace', 'hs-mac-pilot'),
      path.join(os.homedir(), 'hs-mac-pilot')
    );

    if (IS_WIN) {
      if (process.env.LOCALAPPDATA) {
        fallbackCandidates.push(
          path.join(process.env.LOCALAPPDATA, 'HearthPilot-Client'),
          path.join(process.env.LOCALAPPDATA, 'hs-mac-pilot')
        );
      }
      fallbackCandidates.push(
        'C:\\HearthPilot-Client',
        'D:\\HearthPilot-Client',
        'C:\\hs-mac-pilot',
        'D:\\hs-mac-pilot'
      );
    }

    for (const c of fallbackCandidates) {
      if (isValidProjectRoot(c)) return c;
    }
  }

  const res = await dialog.showOpenDialog({
    title: '定位 HearthPilot-Client 项目根目录（包含 desktop/engine 与 packages）',
    properties: ['openDirectory'],
    message: '请选择包含 desktop/engine/ 与 packages/ 的项目根目录（仅需首次指定一次）',
  });

  if (!res.canceled && res.filePaths && res.filePaths[0]) {
    const chosen = res.filePaths[0];
    if (isValidProjectRoot(chosen)) {
      fs.mkdirSync(path.dirname(getUserLocatorPath()), { recursive: true });
      fs.writeFileSync(getUserLocatorPath(), JSON.stringify({ projectRoot: chosen }, null, 2), 'utf8');
      return chosen;
    }
    await dialog.showErrorBox('目录无效', `所选目录中未找到 desktop/engine/rpc_server.py：\n${chosen}`);
  }
  return null;
}

function buildBackendEnv(projectRoot = '') {
  const home = os.homedir();
  const extraPaths = IS_WIN
    ? [
        path.join(home, '.dotnet'),
        process.env.ProgramFiles ? path.join(process.env.ProgramFiles, 'dotnet') : 'C:\\Program Files\\dotnet',
        path.join(home, '.local', 'bin'),
        path.join(home, '.cargo', 'bin'),
        process.env.LOCALAPPDATA ? path.join(process.env.LOCALAPPDATA, 'Microsoft', 'WinGet', 'Links') : null,
      ].filter(Boolean)
    : [
        path.join(home, '.dotnet'),
        path.join(home, '.local', 'bin'),
        '/opt/homebrew/bin',
        '/opt/homebrew/sbin',
        '/usr/local/bin',
        '/usr/bin',
        '/bin',
        '/usr/sbin',
        '/sbin',
      ];

  const pathKey = Object.keys(process.env).find((k) => k.toLowerCase() === 'path') || 'PATH';
  const currentPath = process.env[pathKey] ? process.env[pathKey].split(path.delimiter) : [];
  const mergedPath = Array.from(new Set([...extraPaths, ...currentPath])).join(path.delimiter);

  const userDotnet = path.join(home, '.dotnet');
  const winSysDotnet = process.env.ProgramFiles
    ? path.join(process.env.ProgramFiles, 'dotnet')
    : 'C:\\Program Files\\dotnet';
  const defaultDotnetRoot = fs.existsSync(userDotnet)
    ? userDotnet
    : IS_WIN && fs.existsSync(winSysDotnet)
      ? winSysDotnet
      : process.env.DOTNET_ROOT || '';

  const env = {
    ...process.env,
    [pathKey]: mergedPath,
    DOTNET_ROOT: defaultDotnetRoot,
    HEARTHPILOT_CLIENT_PARENT_PID: String(process.pid),
    HEARTHPILOT_CLIENT_NO_STDOUT_ECHO: '1',
    ...(projectRoot ? { HPC_PROJECT_ROOT: projectRoot, HPC_HOME: projectRoot } : {}),
    PYTHONUNBUFFERED: '1',
    PYTHONIOENCODING: 'utf-8',
    PYTHONUTF8: '1',
  };
  const bundledResDir = app.isPackaged
    ? process.resourcesPath
    : resolveInstalledBundledResourcesDir(projectRoot);
  const baseEnv = bundledResDir ? bundledRuntime(bundledResDir, projectRoot, env).env : env;
  return DEV_SOURCE_ROOT ? applyDevPythonEnv(baseEnv, DEV_SOURCE_ROOT) : baseEnv;
}

function resolvePythonCommand(projectRoot) {
  const rpcRel = DEV_SOURCE_ROOT
    ? path.join(DEV_SOURCE_ROOT, 'desktop', 'engine', 'rpc_server.py')
    : resolveRpcScriptRel(projectRoot);
  const bundledResDir = app.isPackaged
    ? process.resourcesPath
    : resolveInstalledBundledResourcesDir(projectRoot);
  if (bundledResDir) {
    const { cmd } = bundledRuntime(bundledResDir, projectRoot, process.env);
    return { cmd, args: [rpcRel] };
  }
  if (IS_WIN) {
    const env = buildBackendEnv(projectRoot);
    const winCandidates = [
      path.join(projectRoot, '.venv', 'Scripts', 'python.exe'),
      path.join(projectRoot, 'runtime', 'python', 'python.exe'),
      path.join(projectRoot, 'python', 'python.exe'),
    ];
    for (const pyExe of winCandidates) {
      if (fs.existsSync(pyExe)) return { cmd: pyExe, args: [rpcRel] };
    }
    const uvExe = findWindowsUv({ homeDir: os.homedir(), env });
    if (uvExe) return { cmd: uvExe, args: ['run', '--no-sync', 'python', rpcRel] };
    const realPy = findRealWindowsPython({ projectRoot, env });
    if (realPy) return { cmd: realPy, args: [rpcRel] };
    return { cmd: 'python', args: [rpcRel] };
  }

  const venvPy3 = path.join(projectRoot, '.venv', 'bin', 'python3');
  if (fs.existsSync(venvPy3)) return { cmd: venvPy3, args: [rpcRel] };
  const venvPy = path.join(projectRoot, '.venv', 'bin', 'python');
  if (fs.existsSync(venvPy)) return { cmd: venvPy, args: [rpcRel] };
  const uvPaths = [
    path.join(os.homedir(), '.local', 'bin', 'uv'),
    '/opt/homebrew/bin/uv',
    '/usr/local/bin/uv',
  ];
  for (const uvBin of uvPaths) {
    if (fs.existsSync(uvBin)) return { cmd: uvBin, args: ['run', '--no-sync', 'python', rpcRel] };
  }
  return { cmd: 'python3', args: [rpcRel] };
}

function findExecutableInCandidates(candidates) {
  for (const p of candidates) {
    if (p && fs.existsSync(p)) return p;
  }
  return null;
}

function forceKillProcessTree(targetPid, isProcessGroup = false) {
  const pid = Number(targetPid);
  if (!Number.isInteger(pid) || pid <= 1) return;
  if (IS_WIN) {
    try {
      execFileSync('taskkill', ['/PID', String(pid), '/T', '/F'], {
        windowsHide: true,
        stdio: 'ignore',
      });
    } catch {
      // already exited
    }
    return;
  }
  if (isProcessGroup) {
    try {
      process.kill(-pid, 'SIGTERM');
    } catch {
      // fallback
    }
  }
  try {
    process.kill(pid, 'SIGTERM');
  } catch {
    // already exited
  }
}

function hardKillIfStillAlive(targetPid, isProcessGroup = false) {
  const pid = Number(targetPid);
  if (!Number.isInteger(pid) || pid <= 1 || IS_WIN) return;
  if (!isPidAlive(pid)) return;
  if (isProcessGroup) {
    try {
      process.kill(-pid, 'SIGKILL');
    } catch {
      // ignore
    }
  }
  try {
    process.kill(pid, 'SIGKILL');
  } catch {
    // ignore
  }
}

function probeRuntimeEnvNode(projectRoot) {
  if (envProbeInFlight) return envProbeInFlight;
  envProbeInFlight = new Promise((resolve) => {
    const env = buildBackendEnv(projectRoot);
    let pyCmd = null;
    if (app.isPackaged) {
      pyCmd = resolvePythonCommand(projectRoot).cmd;
    } else if (IS_WIN) {
      pyCmd = findRealWindowsPython({ projectRoot, env });
      if (!pyCmd) {
        const fallback = buildWindowsEnvProbeFallback({
          projectRoot,
          homeDir: os.homedir(),
          env,
        });
        lastEnvProbeResult = fallback;
        resolve(fallback);
        return;
      }
    } else {
      const pyCandidates = [
        path.join(projectRoot, '.venv', 'bin', 'python3'),
        '/opt/homebrew/bin/python3',
        '/usr/bin/python3',
        'python3',
      ];
      pyCmd = pyCandidates.find((c) => !c.includes(path.sep) || fs.existsSync(c)) || 'python3';
    }
    const bootRel = resolveBootstrapScriptRel(projectRoot);
    const child = spawn(pyCmd, [bootRel, '--probe-json'], {
      cwd: projectRoot,
      env,
      windowsHide: true,
    });
    let settled = false;
    let out = '';
    const finish = (result) => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      if (result && result.ok) lastEnvProbeResult = result;
      resolve(result);
    };
    const timer = setTimeout(() => {
      try {
        forceKillProcessTree(child.pid, false);
      } catch {
        // ignore
      }
      finish({
        ok: true,
        ready: false,
        summary: '环境检测超时，请点击「重新检测状态」重试',
        components: lastEnvProbeResult?.components || [],
      });
    }, 15000);
    child.stdout.on('data', (d) => {
      out += d.toString('utf8');
    });
    if (child.stderr) child.stderr.resume();
    child.on('error', () => {
      finish({
        ok: true,
        ready: false,
        summary: '无法启动 Python 解释器，请检查桌面引擎日志',
        components: [],
      });
    });
    child.on('close', (code) => {
      if (code === 0 && out.trim()) {
        try {
          return finish(JSON.parse(out.trim()));
        } catch {
          // fallback
        }
      }
      finish({
        ok: true,
        ready: false,
        summary: '无法读取运行组件状态，请检查桌面引擎日志',
        components: [],
      });
    });
  }).finally(() => {
    envProbeInFlight = null;
  });
  return envProbeInFlight;
}

function runEnvInstallNode(projectRoot, mirror, emitLine, boxOnly = false) {
  return new Promise((resolve) => {
    const env = buildBackendEnv(projectRoot);
    const safeMirror = ['tuna', 'ustc', 'official'].includes(mirror) ? mirror : 'tuna';
    const bootRel = resolveBootstrapScriptRel(projectRoot);
    const scriptArgs = [bootRel, '--mirror', safeMirror, '--force-sync'];
    if (IS_WIN && boxOnly) scriptArgs.push('--box-only');

    const home = os.homedir();
    const uvCandidate = IS_WIN
      ? findWindowsUv({ homeDir: home, env })
      : findExecutableInCandidates([
          path.join(home, '.local', 'bin', 'uv'),
          path.join(home, '.cargo', 'bin', 'uv'),
          '/opt/homebrew/bin/uv',
          '/usr/local/bin/uv',
        ]);
    const venvPy = findExecutableInCandidates(
      IS_WIN
        ? [path.join(projectRoot, '.venv', 'Scripts', 'python.exe')]
        : [path.join(projectRoot, '.venv', 'bin', 'python3')]
    );
    const sysPy = IS_WIN
      ? findRealWindowsPython({ projectRoot: '', env })
      : findExecutableInCandidates(['/opt/homebrew/bin/python3', '/usr/local/bin/python3', '/usr/bin/python3']);

    let cmd;
    let args;
    if (venvPy) {
      cmd = venvPy;
      args = scriptArgs;
    } else if (IS_WIN && uvCandidate) {
      cmd = 'powershell';
      args = buildWindowsBootstrapPsArgs({ scriptArgs, mirror: safeMirror });
    } else if (sysPy && !isWindowsStorePythonAlias(sysPy)) {
      cmd = sysPy;
      args = scriptArgs;
    } else if (uvCandidate) {
      cmd = uvCandidate;
      args = ['run', '--no-project', '--python', '3.12', 'python', ...scriptArgs];
    } else if (IS_WIN) {
      cmd = 'powershell';
      args = buildWindowsBootstrapPsArgs({ scriptArgs, mirror: safeMirror });
    } else {
      cmd = '/bin/sh';
      args = [
        '-c',
        `if command -v python3 >/dev/null 2>&1; then python3 ${bootRel} --mirror ${safeMirror} --force-sync; else curl -LsSf https://astral.sh/uv/install.sh | sh && "$HOME/.local/bin/uv" run --python 3.12 python ${bootRel} --mirror ${safeMirror} --force-sync; fi`,
      ];
    }

    const child = spawn(cmd, args, { cwd: projectRoot, env, windowsHide: true });
    const pushLines = (chunk) => {
      const text = chunk.toString('utf8');
      for (const line of text.split(/\r?\n/)) {
        if (line.trim()) emitLine(line);
      }
    };
    child.stdout.on('data', pushLines);
    child.stderr.on('data', pushLines);
    child.on('error', (err) => resolve({ ok: false, ready: false, error: err.message }));
    child.on('close', async (code) => {
      const st = await probeRuntimeEnvNode(projectRoot);
      const ready = Boolean(IS_WIN && !boxOnly ? st?.pilot_ready : st?.ready);
      resolve({
        ok: code === 0 && ready,
        ready,
        status: st,
        error: code === 0 ? null : `安装脚本退出码 ${code}`,
      });
    });
  });
}

async function ensureBackendRunning(projectRoot) {
  if (rpcBridge.isRunning() && rpcBridge.projectRoot === projectRoot) {
    return rpcBridge.getInfo();
  }
  const { cmd, args } = resolvePythonCommand(projectRoot);
  return rpcBridge.start({
    projectRoot,
    cmd,
    args,
    env: buildBackendEnv(projectRoot),
    timeoutMs: app.isPackaged ? 90000 : 25000,
    onUnexpectedExit: (code, stderrBuf) => {
      if (!isQuitting && code && code !== 0) {
        console.error('[HearthPilot-Client] Desktop RPC engine exited unexpectedly:', code, stderrBuf);
      }
    },
  });
}

async function stopManagedBackend(keepIntent = false, reason = '桌面引擎已停止') {
  await rpcBridge.stop({
    forceKillProcessTree,
    hardKillIfStillAlive,
    isPidAlive,
    keepIntent,
    reason,
  });
}

async function isManagedBackendBusy() {
  if (!rpcBridge.isRunning()) return false;
  try {
    const resp = await rpcBridge.request({ method: 'GET', path: '/api/status', timeoutMs: 3000 });
    const st = resp && resp.data;
    const arenaBusy = Boolean(st && st.arena && (st.arena.running || st.arena.starting));
    return Boolean(
      st &&
        (st.running || st.starting || st.advising || st.in_game || arenaBusy || st.training_running)
    );
  } catch {
    // Never treat a timeout/IPC hiccup on a running backend as idle — reloading would kill an active match.
    return true;
  }
}

async function waitForDevReloadIfActive(maxWaitMs = 15000) {
  const pending = devReloadInFlight;
  if (!pending || isQuitting) return false;
  try {
    await Promise.race([
      pending.catch(() => {}),
      new Promise((r) => setTimeout(r, maxWaitMs)),
    ]);
  } catch {
    // ignore
  }
  return true;
}

async function reloadDevPythonBackend() {
  if (devReloadInFlight) return devReloadInFlight;
  const root = activeProjectRoot || (await resolveProjectRoot(false));
  if (!root) return;
  const task = (async () => {
    await stopManagedBackend(false, '桌面引擎正在热重载');
    await ensureBackendRunning(root);
  })();
  devReloadInFlight = task;
  try {
    await task;
  } finally {
    if (devReloadInFlight === task) {
      devReloadInFlight = null;
    }
  }
}

function startDevPythonWatcherIfEnabled() {
  if (!DEV_SOURCE_ROOT || !DEV_WATCH_PY || pythonDevReloader) return;
  pythonDevReloader = createPythonReloader({
    devRoot: DEV_SOURCE_ROOT,
    isBackendBusy: isManagedBackendBusy,
    reloadBackend: reloadDevPythonBackend,
    onLog: (line) => console.log(line),
  });
  console.log(
    `[DEV] Python 热重载监听已开启（${pythonDevReloader.watchDirs.length} 个源码目录，保存 .py 即重载引擎）`
  );
}

function getWinTitleBarOverlay(isDark) {
  return {
    color: '#00000000',
    symbolColor: isDark ? '#e2e8f0' : '#0f172a',
    height: 55,
  };
}

function configureAboutPanel() {
  try {
    app.setAboutPanelOptions({
      applicationName: 'HearthPilot-Client',
      applicationVersion: `v${app.getVersion()}`,
      version: IS_MAC ? 'macOS Apple Silicon (arm64)' : 'Windows (x64)',
      copyright: 'AGPL-3.0 · 仅限 AI / 机器学习 / Electron 学习交流 · 永久免费不接受任何付费或赞赏',
      credits:
        '围绕上游开源项目 HearthPilot 构建的第三方非官方桌面学习客户端（简称 HPC），作者纯粹出于学习 AI、机器学习（PyTorch）、Python 与 Electron 桌面技术的目的构建本项目。操作层代码完全基于前人开源项目（HSLegendArriver / HSArriver-Moyu / AutoHS）搬运整合，作者本人未自行生产操作层代码。本项目永久免费，绝不接受任何金钱、付费或赞赏。',
      website: 'https://github.com/xingbofeng/HearthPilot-Client',
    });
  } catch {
    // ignore
  }
}

function buildAppMenu() {
  configureAboutPanel();
  const brandLabel = 'HearthPilot-Client';
  const fileManagerLabel = IS_MAC ? '在 Finder 中打开项目目录' : '在文件资源管理器中打开项目目录';

  const appOrFileSubmenu = [
    ...(IS_MAC ? [{ role: 'about', label: `关于 ${brandLabel}` }, { type: 'separator' }] : []),
    {
      label: '紧急停止一切动作',
      accelerator: 'Ctrl+Q',
      click: async () => {
        if (mainWindow && !mainWindow.isDestroyed()) {
          mainWindow.webContents.executeJavaScript("window.dispatchEvent(new Event('hs-emergency-cancel'));");
        } else if (rpcBridge.isRunning()) {
          await rpcBridge.request({ method: 'POST', path: '/api/cancel', body: { source: 'hotkey' }, timeoutMs: 900 }).catch(() => {});
        }
      },
    },
    { type: 'separator' },
    {
      label: '重新连接桌面引擎',
      accelerator: 'Ctrl+Shift+R',
      click: async () => {
        if (!mainWindow) return;
        const root = activeProjectRoot || (await resolveProjectRoot(false));
        if (!root) return;
        await stopManagedBackend(true);
        await ensureBackendRunning(root);
        await loadCockpitView(root);
      },
    },
    {
      label: 'macOS 系统授权…',
      visible: IS_MAC,
      click: showMacPermissions,
    },
    {
      label: '定位策略与操作层目录…',
      visible: !app.isPackaged,
      click: async () => {
        const root = await resolveProjectRoot(true);
        if (root && mainWindow) {
          activeProjectRoot = root;
          await stopManagedBackend(true);
          await ensureBackendRunning(root);
          await loadCockpitView(root);
        }
      },
    },
    {
      label: fileManagerLabel,
      click: () => {
        if (activeProjectRoot) shell.openPath(activeProjectRoot);
      },
    },
    ...(IS_WIN
      ? [
          { type: 'separator' },
          {
            label: '始终以管理员身份启动',
            type: 'checkbox',
            checked: readAlwaysRunAsAdminPref(),
            click: (menuItem) => {
              setAlwaysRunAsAdminPref(Boolean(menuItem.checked));
            },
          },
          ...(!isWindowsAdmin()
            ? [
                {
                  label: '立即以管理员身份重启…',
                  click: () => {
                    void relaunchCurrentInstanceAsAdmin();
                  },
                },
              ]
            : []),
        ]
      : []),
    { type: 'separator' },
    ...(IS_MAC
      ? [
          { role: 'hide', label: `隐藏 ${brandLabel}` },
          { role: 'hideOthers', label: '隐藏其他' },
          { role: 'unhide', label: '全部显示' },
          { type: 'separator' },
        ]
      : []),
    { role: 'quit', label: `退出 ${brandLabel}` },
  ];

  const template = [
    { label: IS_MAC ? brandLabel : '文件', submenu: appOrFileSubmenu },
    {
      label: '编辑',
      submenu: [
        { role: 'undo', label: '撤销' },
        { role: 'redo', label: '重做' },
        { type: 'separator' },
        { role: 'cut', label: '剪切' },
        { role: 'copy', label: '拷贝' },
        { role: 'paste', label: '粘贴' },
        { role: 'selectAll', label: '全选' },
      ],
    },
    {
      label: '视图',
      submenu: [
        {
          label: '切换亮色 / 暗色主题',
          accelerator: 'Ctrl+Shift+L',
          click: () => {
            if (mainWindow && !mainWindow.isDestroyed()) {
              mainWindow.webContents.executeJavaScript("window.dispatchEvent(new Event('hs-toggle-theme'));");
            }
          },
        },
        {
          label: '兼容渲染模式（禁用硬件加速）',
          type: 'checkbox',
          checked: softwareRenderActive,
          click: () => {
            void triggerSoftwareRenderRelaunch(!softwareRenderActive);
          },
        },
        { type: 'separator' },
        ...(DEV_SOURCE_ROOT
          ? [
              {
                label: '重载 Python 引擎 (Dev)',
                accelerator: 'Ctrl+Alt+R',
                click: () => {
                  if (pythonDevReloader) void pythonDevReloader.triggerManualReload();
                  else void reloadDevPythonBackend();
                },
              },
              { type: 'separator' },
            ]
          : []),
        { role: 'reload', label: '刷新界面' },
        { role: 'forceReload', label: '强制刷新界面' },
        { role: 'resetZoom', label: '实际大小' },
        { role: 'zoomIn', label: '放大' },
        { role: 'zoomOut', label: '缩小' },
        { type: 'separator' },
        { role: 'togglefullscreen', label: '进入全屏幕' },
        { role: 'toggleDevTools', label: '开发者工具' },
      ],
    },
    {
      label: '窗口',
      submenu: [
        { role: 'minimize', label: '最小化' },
        ...(IS_MAC
          ? [{ role: 'zoom', label: '缩放' }, { type: 'separator' }, { role: 'front', label: '前置全部窗口' }]
          : [{ role: 'close', label: '关闭窗口' }]),
      ],
    },
    ...(!IS_MAC
      ? [
          {
            label: '帮助',
            submenu: [
              {
                label: `关于 ${brandLabel}`,
                click: () => {
                  dialog.showMessageBox(mainWindow || undefined, {
                    type: 'info',
                    title: `关于 ${brandLabel}`,
                    message: `${brandLabel} v${app.getVersion()}`,
                    detail:
                      '围绕上游开源项目 HearthPilot 构建的第三方非官方 AI 模型训练、评测与对局复盘客户端（简称 HPC，无端口原生 IPC 架构），作者纯粹出于学习 AI、机器学习（PyTorch）、Python 与 Electron 桌面技术的目的构建。\n\n' +
                      '• 训练与复盘闭环：内置 .NET 10 FasterStone 离线模拟器、HearthPilot 神经搜索、全通道零内存膨胀样本与错题库及 MIT 开放策略协议\n' +
                      '• 实测探针定位：实盘执行与外部参考通道仅用于采集对局轨迹、赛后错题复盘及反哺模型定向训练，操作层代码搬运整合自前人开源项目（HSLegendArriver / HSArriver-Moyu / AutoHS）\n' +
                      '• 严正声明：本项目永久免费开源，绝不接受任何金钱、付费、赞赏/打赏或商业合作\n' +
                      '• 协议：AGPL-3.0 · 仓库：https://github.com/xingbofeng/HearthPilot-Client',
                  });
                },
              },
            ],
          },
        ]
      : []),
  ];
  Menu.setApplicationMenu(Menu.buildFromTemplate(template));
}

async function createMainWindow() {
  const projectRoot = await resolveProjectRoot(false);
  if (!projectRoot) {
    if (app.isPackaged) dialog.showErrorBox('无法准备桌面引擎', '请检查安装包是否完整、用户目录是否可写，以及磁盘剩余空间。');
    isQuitting = true;
    app.quit();
    return;
  }
  activeProjectRoot = projectRoot;

  const savedThemeMode = readSavedThemeMode(projectRoot);
  try {
    nativeTheme.themeSource = savedThemeMode;
  } catch {
    // ignore
  }
  const initialDark =
    savedThemeMode === 'dark'
      ? true
      : savedThemeMode === 'light'
        ? false
        : nativeTheme.shouldUseDarkColors;

  const platformChromeOpts = IS_MAC
    ? { titleBarStyle: 'hiddenInset', trafficLightPosition: { x: 18, y: 20 } }
    : IS_WIN
      ? { titleBarStyle: 'hidden', autoHideMenuBar: true, titleBarOverlay: getWinTitleBarOverlay(initialDark) }
      : { autoHideMenuBar: true };

  mainWindow = new BrowserWindow({
    width: 1380,
    height: 880,
    minWidth: 1020,
    minHeight: 700,
    title: 'HearthPilot-Client',
    icon: path.join(__dirname, 'logo.png'),
    skipTaskbar: false,
    backgroundColor: initialDark ? '#090c12' : '#f4f6fa',
    show: false,
    ...platformChromeOpts,
    webPreferences: {
      preload: path.join(__dirname, 'preload.cjs'),
      contextIsolation: true,
      nodeIntegration: false,
      backgroundThrottling: false,
      additionalArguments: [
        `--hs-theme-mode=${savedThemeMode}`,
        ...(readAcceptedUserAgreementVersion()
          ? [`--hs-agreement-version=${readAcceptedUserAgreementVersion()}`]
          : []),
        ...(app.isPackaged ? ['--hs-bundled'] : []),
        ...(softwareRenderActive ? ['--hs-software-render=1'] : []),
        ...(readAlwaysRunAsAdminPref() ? ['--hs-always-admin=1'] : []),
      ],
    },
  });

  let trackerOverlayCtrl = null;
  const matchOverlayCtrl = bindMatchOverlay(
    mainWindow,
    () => DEV_SERVER_URL || resolveBundledReactIndex(activeProjectRoot),
    {
      onBoundsChange: () => {
        trackerOverlayCtrl?.refreshLayout?.();
      },
    },
  );
  trackerOverlayCtrl = bindTrackerOverlay(
    mainWindow,
    () => DEV_SERVER_URL || resolveBundledReactIndex(activeProjectRoot),
    {
      getMatchOverlayBounds: () => matchOverlayCtrl?.getActiveSidebarBounds?.() || null,
    },
  );
  controlPillCtrl = bindControlPillOverlay(
    mainWindow,
    () => DEV_SERVER_URL || resolveBundledReactIndex(activeProjectRoot),
    {
      readSavedPos: () => {
        const prefs = readJsonSafe(getUiPreferencesPath());
        return prefs && prefs.controlPillPos && typeof prefs.controlPillPos === 'object'
          ? prefs.controlPillPos
          : null;
      },
      onSavePos: (pos) => {
        writeUiPreferencesPatch({ controlPillPos: pos || null });
      },
    },
  );

  const win = mainWindow;
  const contents = win.webContents;
  if (IS_WIN) pendingSplashWindow = win;
  let opacityTimer;
  const visibilityGuardTimer = setTimeout(revealMainWindow, 5000);

  function clearStartupWait() {
    clearTimeout(visibilityGuardTimer);
    clearTimeout(opacityTimer);
    win.removeListener('ready-to-show', onReady);
    contents.removeListener('ipc-message', onSplashPaint);
    if (pendingSplashWindow === win) pendingSplashWindow = null;
  }

  function revealMainWindow() {
    clearStartupWait();
    if (win.isDestroyed() || win !== mainWindow) return;
    if (opacityTimer) {
      win.setOpacity(1);
      win.setIgnoreMouseEvents(false);
      opacityTimer = undefined;
      if (!win.isVisible()) return;
    }
    if (IS_WIN) win.setSkipTaskbar(false);
    win.show();
  }

  function onSplashPaint(_event, channel) {
    if (channel === 'hs:splash-painted') revealMainWindow();
  }

  function onReady() {
    if (!IS_WIN) return revealMainWindow();
    // Let Chromium paint without exposing the blank window or taking focus.
    clearTimeout(visibilityGuardTimer);
    opacityTimer = setTimeout(revealMainWindow, 1000);
    win.setIgnoreMouseEvents(true);
    win.setOpacity(0);
    win.showInactive();
  }

  if (IS_WIN) contents.on('ipc-message', onSplashPaint);
  win.once('ready-to-show', onReady);
  win.once('closed', clearStartupWait);

  const showFallbackDiagnostic = (title, summary, detail) => {
    if (mainWindow !== win || win.isDestroyed()) return;
    try {
      if (pendingSplashWindow === win) revealMainWindow();
      if (!win.isVisible()) win.show();
      const html = buildFallbackDiagnosticHtml({
        title,
        summary,
        detail,
        isDark: initialDark,
        softwareRenderActive,
      });
      void mainWindow.loadURL(`data:text/html;charset=utf-8,${encodeURIComponent(html)}`);
    } catch {
      // ignore
    }
  };

  mainWindow.webContents.on('did-fail-load', (_event, errorCode, errorDescription, validatedURL, isMainFrame) => {
    if (!isMainFrame || errorCode === -3) return;
    console.warn('[HearthPilot-Client] Main frame failed to load:', { errorCode, errorDescription, validatedURL });
    showFallbackDiagnostic(
      '主界面加载失败',
      'Electron 窗口未能加载本地界面资源。若刚解压或被安全软件拦截，请确认安装包已完整解压并将目录加入安全中心排除项。',
      `错误码: ${errorCode} (${errorDescription || 'unknown'})\n目标地址: ${validatedURL || '(empty)'}`
    );
  });

  mainWindow.webContents.on('render-process-gone', (_event, details) => {
    const reason = String(details?.reason || 'crashed');
    if (reason === 'clean-exit' || isQuitting) return;
    console.warn('[HearthPilot-Client] Renderer process gone:', details);
    const prefs = readJsonSafe(getUiPreferencesPath()) || {};
    const decision = recordCrashAndDecideFallback(prefs, { type: 'Renderer', reason });
    writeUiPreferencesPatch(decision.nextPrefs);
    if (decision.shouldFallbackToSoftware && !softwareRenderActive) {
      void triggerSoftwareRenderRelaunch(true);
      return;
    }
    showFallbackDiagnostic(
      '界面渲染进程异常退出',
      '渲染进程发生意外崩溃（常见于显卡驱动、远程桌面或游戏叠加层冲突）。点击下方按钮重试或切换兼容软件渲染模式。',
      `退出原因: ${reason}\n退出码: ${details?.exitCode ?? 'unknown'}\n近 5 分钟崩溃次数: ${decision.crashCountInWindow}`
    );
  });

  mainWindow.webContents.setWindowOpenHandler(({ url }) => {
    if (/^https?:\/\//i.test(String(url || ''))) {
      shell.openExternal(url).catch(() => {});
    }
    return { action: 'deny' };
  });

  mainWindow.on('show', () => {
    macTrayCtrl?.renderNow?.();
  });
  mainWindow.on('hide', () => {
    macTrayCtrl?.renderNow?.();
  });

  mainWindow.on('close', (e) => {
    if ((!IS_MAC && !IS_WIN) || isQuitting) return;
    if (IS_MAC && macTrayCtrl && macTrayCtrl.shouldCloseToTray() && mainWindow && !mainWindow.isDestroyed()) {
      e.preventDefault();
      mainWindow.hide();
      return;
    }
    e.preventDefault();
    (async () => {
      let busy = false;
      if (rpcBridge.isRunning()) {
        try {
          const resp = await rpcBridge.request({ method: 'GET', path: '/api/status', timeoutMs: 450 });
          const st = resp && resp.data;
          const arenaBusy = Boolean(st && st.arena && (st.arena.running || st.arena.starting));
          busy = Boolean(st && (st.running || st.advising || arenaBusy || st.phase === 'waiting' || st.training_running));
        } catch {
          busy = false;
        }
      }
      if (busy && mainWindow && !mainWindow.isDestroyed()) {
        mainWindow.hide();
        if (IS_WIN && appTray && !appTray.isDestroyed()) {
          try {
            appTray.displayBalloon({
              title: 'HearthPilot-Client',
              content: '任务正在后台继续运行，点击右下角托盘图标可随时恢复主窗口。',
            });
          } catch {
            // ignore
          }
        }
      } else {
        isQuitting = true;
        app.quit();
      }
    })();
  });

  mainWindow.on('closed', () => {
    mainWindow = null;
  });

  const checkMacPermissionsSync = () => {
    if (!IS_MAC) return { accessibility: true, screen: true };
    let accessibility = false;
    let screen = false;
    try {
      accessibility = Boolean(systemPreferences.isTrustedAccessibilityClient(false));
    } catch {
      accessibility = false;
    }
    try {
      screen = systemPreferences.getMediaAccessStatus('screen') === 'granted';
    } catch {
      screen = false;
    }
    return { accessibility, screen };
  };

  const view = process.env.HEARTHPILOT_CLIENT_SKIP_PERM_GATE === '1'
    ? '' : startupView(process.platform, checkMacPermissionsSync());
  await mainWindow.loadFile(path.join(__dirname, 'splash.html'));
  try {
    await ensureBackendRunning(projectRoot);
    startDevPythonWatcherIfEnabled();
    await loadCockpitView(projectRoot, view);
  } catch (err) {
    showFallbackDiagnostic(
      '桌面引擎启动失败',
      app.isPackaged
        ? '请重试。若问题持续，请检查安装包是否完整，或使用完整版覆盖安装。'
        : '请在项目根目录执行 uv sync，并检查开发环境。',
      err instanceof Error ? err.message : String(err)
    );
  }
}

// ---------------------------------------------------------------- IPC Handlers
ipcMain.on('hs:match-update', (_event, data) => {
  macTrayCtrl?.ingestOverlayPayload?.(data);
});

ipcMain.handle('hs:rpc', async (_event, req) => {
  const method = String(req?.method || 'GET').toUpperCase();
  const reqOpts = {
    method,
    path: req?.path || '/',
    query: req?.query || null,
    body: req?.body ?? null,
    timeoutMs: req?.timeoutMs || 12000,
  };
  const reqPath = String(req?.path || '').split('?')[0];
  const syncTray = (resp) => {
    if (reqPath === '/api/status' && resp && resp.data && typeof resp.data.running === 'boolean') {
      macTrayCtrl?.ingestStatusSnapshot?.(resp.data);
    }
    return resp?.data;
  };
  if (devReloadInFlight) {
    await waitForDevReloadIfActive();
  }
  if (!rpcBridge.isRunning()) {
    throw new Error('桌面引擎尚未启动，请重新连接');
  }
  try {
    const resp = await rpcBridge.request(reqOpts);
    return syncTray(resp);
  } catch (err) {
    // If a dev hot-reload interrupted an idempotent GET poll mid-flight, wait for the
    // new Python engine to come up and transparently replay once without error spam.
    if (devReloadInFlight && method === 'GET' && !isQuitting) {
      await waitForDevReloadIfActive();
      if (rpcBridge.isRunning()) {
        const retryResp = await rpcBridge.request(reqOpts);
        return syncTray(retryResp);
      }
    }
    throw err;
  }
});

ipcMain.handle('hs:pick-directory', async (_event, title, defaultPath) => {
  const opts = {
    title: title || '选择目录',
    properties: ['openDirectory'],
  };
  const candidate = String(defaultPath || '').trim();
  if (candidate) {
    try {
      const resolved = path.resolve(candidate);
      if (fs.existsSync(resolved)) {
        opts.defaultPath = fs.statSync(resolved).isDirectory()
          ? resolved
          : path.dirname(resolved);
      }
    } catch {
      // ignore invalid defaultPath
    }
  }
  const res = await dialog.showOpenDialog(mainWindow || undefined, opts);
  if (res.canceled || !res.filePaths || !res.filePaths[0]) return '';
  return res.filePaths[0];
});

ipcMain.handle('hs:pick-file', async (_event, title, defaultPath, extensions) => {
  const opts = {
    title: title || '选择文件',
    properties: ['openFile'],
  };
  if (Array.isArray(extensions) && extensions.length > 0) {
    opts.filters = [
      { name: '日志文件', extensions: extensions.map((e) => String(e).replace(/^\./, '')) },
      { name: '所有文件', extensions: ['*'] },
    ];
  }
  const candidate = String(defaultPath || '').trim();
  if (candidate) {
    try {
      const resolved = path.resolve(candidate);
      if (fs.existsSync(resolved)) {
        opts.defaultPath = resolved;
      }
    } catch {
      // ignore invalid defaultPath
    }
  }
  const res = await dialog.showOpenDialog(mainWindow || undefined, opts);
  if (res.canceled || !res.filePaths || !res.filePaths[0]) return '';
  return res.filePaths[0];
});

ipcMain.handle('hs:open-path', async (_event, targetPath) => {
  const raw = String(targetPath || '').trim();
  if (!raw) return { ok: false, error: '目录路径为空' };
  try {
    const resolved = path.resolve(raw);
    if (!fs.existsSync(resolved)) {
      return { ok: false, error: `目录不存在：${resolved}` };
    }
    const dir = fs.statSync(resolved).isDirectory() ? resolved : path.dirname(resolved);
    const errMsg = await shell.openPath(dir);
    if (errMsg) return { ok: false, error: errMsg };
    return { ok: true, path: dir };
  } catch (err) {
    return { ok: false, error: err instanceof Error ? err.message : String(err) };
  }
});

ipcMain.handle('hs:export-model', async (_event, modelId, kind) => {
  if (!rpcBridge.isRunning()) {
    return { ok: false, error: '桌面引擎尚未就绪' };
  }
  try {
    const prep = await rpcBridge.request({
      method: 'POST',
      path: '/api/models/prepare_export',
      body: { model_id: modelId, kind: kind === 'backup' ? 'backup' : 'weight' },
      timeoutMs: 60000,
    });
    const info = prep?.data;
    if (!info || !info.ok || !info.path) {
      return { ok: false, error: info?.error || '准备导出文件失败' };
    }
    const saveRes = await dialog.showSaveDialog(mainWindow || undefined, {
      title: kind === 'backup' ? '保存训练完整备份 (.zip)' : '导出模型权重 (.pt)',
      defaultPath: info.filename || path.basename(info.path),
    });
    if (saveRes.canceled || !saveRes.filePath) {
      return { ok: false, canceled: true };
    }
    await fs.promises.copyFile(info.path, saveRes.filePath);
    return { ok: true, savedPath: saveRes.filePath, message: `已保存至 ${saveRes.filePath}` };
  } catch (err) {
    return { ok: false, error: err instanceof Error ? err.message : String(err) };
  }
});

ipcMain.handle('hs:export-samples-zip', async (_event, matchIds) => {
  if (!rpcBridge.isRunning()) {
    return { ok: false, error: '桌面引擎尚未就绪' };
  }
  try {
    const ids = Array.isArray(matchIds) ? matchIds.map((x) => String(x || '').trim()).filter(Boolean) : [];
    if (!ids.length) {
      return { ok: false, error: '请至少勾选 1 局样本后再导出' };
    }
    const prep = await rpcBridge.request({
      method: 'POST',
      path: '/api/samples/export',
      body: { match_ids: ids },
      timeoutMs: 90000,
    });
    const info = prep?.data;
    if (!info || !info.ok || !info.path) {
      return { ok: false, error: info?.error || '生成脱敏样本包失败' };
    }
    const saveRes = await dialog.showSaveDialog(mainWindow || undefined, {
      title: `导出脱敏对局样本包（共 ${info.match_count || ids.length} 局）`,
      defaultPath: info.filename || path.basename(info.path),
      filters: [{ name: 'ZIP 压缩包', extensions: ['zip'] }],
    });
    if (saveRes.canceled || !saveRes.filePath) {
      try {
        await fs.promises.unlink(info.path);
      } catch {
        // ignore temp zip cleanup error
      }
      return { ok: false, canceled: true };
    }
    await fs.promises.copyFile(info.path, saveRes.filePath);
    try {
      await fs.promises.unlink(info.path);
    } catch {
      // clean temporary export zip after user copy so exports_dir never bloats
    }
    return {
      ok: true,
      savedPath: saveRes.filePath,
      match_count: info.match_count,
      redactions: info.redactions,
      redaction_clean: info.redaction_clean,
      message: `已导出 ${info.match_count} 局脱敏样本包至 ${saveRes.filePath}`,
    };
  } catch (err) {
    return { ok: false, error: err instanceof Error ? err.message : String(err) };
  }
});

ipcMain.handle('hs:env-probe', async () => {
  const root = activeProjectRoot || (await resolveProjectRoot(false));
  if (!root) return { ok: false, ready: false, summary: '未找到项目根目录', components: [] };
  if (envInstallInFlight && lastEnvProbeResult) {
    return { ...lastEnvProbeResult, installer: { running: true } };
  }
  return probeRuntimeEnvNode(root);
});

ipcMain.handle('hs:env-install', async (_event, mirror, boxOnly) => {
  if (app.isPackaged) return { ok: false, ready: false, error: '内置运行环境由安装包提供' };
  const root = activeProjectRoot || (await resolveProjectRoot(false));
  if (!root) return { ok: false, ready: false, error: '未找到项目根目录' };
  if (envInstallInFlight) return { ok: false, ready: false, error: '环境安装任务正在进行中，请稍候' };
  envInstallInFlight = true;
  try {
    return await runEnvInstallNode(
      root,
      String(mirror || 'tuna'),
      (line) => {
        if (mainWindow && !mainWindow.isDestroyed()) {
          mainWindow.webContents.send('hs:env-log', line);
        }
      },
      boxOnly === true
    );
  } finally {
    envInstallInFlight = false;
  }
});

ipcMain.handle('hs:open-env-wizard', async () => {
  await showMacPermissions();
  return { ok: IS_MAC };
});

// Electron 的 systemPreferences 判定与引擎侧 CGPreflight（真正发点击/截图的进程）在 macOS 27 上
// 可能不一致：27.3 实测屏幕录制开关已是 ON，重启后 getMediaAccessStatus('screen') 仍非 granted，
// 而后端 CGPreflightScreenCaptureAccess 已放行。两边取并集，任一判定已授权即视为已授权。
async function collectMacPermissionState() {
  const state = {
    platform: process.platform,
    accessibility: true,
    screen: true,
    macosVersion: '',
  };
  if (!IS_MAC) return state;
  state.macosVersion = macOSProductVersion;
  let accessibility = false;
  let screen = false;
  try {
    accessibility = Boolean(systemPreferences.isTrustedAccessibilityClient(false));
  } catch {
    accessibility = false;
  }
  try {
    screen = systemPreferences.getMediaAccessStatus('screen') === 'granted';
  } catch {
    screen = false;
  }
  try {
    if (rpcBridge.isRunning()) {
      const resp = await rpcBridge.request({ method: 'GET', path: '/api/macos/permissions', timeoutMs: 800 });
      const perms = resp && resp.ok && resp.data && resp.data.permissions;
      if (perms) {
        accessibility = accessibility || Boolean(perms.accessibility);
        screen = screen || Boolean(perms.screen);
      }
    }
  } catch {
    // 引擎尚未就绪时退回 Electron 自身判定
  }
  state.accessibility = accessibility;
  state.screen = screen;
  return state;
}

ipcMain.handle('hs:check-mac-permissions', async () => collectMacPermissionState());

ipcMain.handle('hs:request-mac-permission', async (_event, kind) => {
  if (!IS_MAC) return { ok: true, accessibility: true, screen: true };
  const target = String(kind || 'all');
  if (target === 'accessibility' || target === 'all') {
    try {
      systemPreferences.isTrustedAccessibilityClient(true);
    } catch {
      // ignore
    }
    try {
      await shell.openExternal(macAccessibilitySettingsUrl());
    } catch {
      // ignore
    }
  }
  if (target === 'screen' || target === 'all') {
    try {
      await desktopCapturer.getSources({ types: ['screen'], thumbnailSize: { width: 1, height: 1 } });
    } catch {
      // ignore
    }
    try {
      await shell.openExternal(macScreenSettingsUrl());
    } catch {
      // ignore
    }
  }
  return { ok: true, ...(await collectMacPermissionState()) };
});

async function triggerSoftwareRenderRelaunch(enableSoftware) {
  if (gpuFallbackRelaunching) return { ok: true };
  gpuFallbackRelaunching = true;
  writeUiPreferencesPatch({
    disableHardwareAcceleration: Boolean(enableSoftware),
    recentRenderCrashes: [],
  });
  const baseArgs = process.argv
    .slice(1)
    .filter((a) => a !== '--disable-gpu' && a !== '--software-render');
  if (enableSoftware) baseArgs.push('--disable-gpu');
  isQuitting = true;
  await stopManagedBackend(false).catch(() => {});
  app.relaunch({ args: baseArgs });
  app.exit(0);
  return { ok: true };
}

ipcMain.handle('hs:relaunch-app', async () => {
  isQuitting = true;
  await stopManagedBackend(false).catch(() => {});
  app.relaunch();
  app.exit(0);
  return { ok: true };
});

ipcMain.handle('hs:quit-app', async () => {
  isQuitting = true;
  await stopManagedBackend(false).catch(() => {});
  app.quit();
  setTimeout(() => app.exit(0), 600);
  return { ok: true };
});

ipcMain.handle('hs:accept-user-agreement', async (_event, version) => {
  const saved = persistUserAgreementVersion(version);
  return { ok: Boolean(saved), userAgreementVersion: saved };
});

ipcMain.handle('hs:retry-load-ui', async () => {
  const root = activeProjectRoot || (await resolveProjectRoot(false));
  if (!root || !mainWindow || mainWindow.isDestroyed()) return { ok: false };
  try {
    await ensureBackendRunning(root);
    await loadCockpitView(root);
    return { ok: true };
  } catch (err) {
    console.warn('[HearthPilot-Client] Retry load UI failed:', err);
    return { ok: false };
  }
});

ipcMain.handle('hs:relaunch-software-render', async (_event, enableSoftware) => {
  return triggerSoftwareRenderRelaunch(Boolean(enableSoftware));
});

ipcMain.handle('hs:open-logs-dir', async () => {
  const root = activeProjectRoot || path.join(app.getPath('userData'), 'runtime-workspace');
  const logsDir = path.join(root, 'logs');
  try {
    await shell.openPath(fs.existsSync(logsDir) ? logsDir : root);
    return { ok: true };
  } catch {
    return { ok: false };
  }
});

async function relaunchCurrentInstanceAsAdmin() {
  if (!IS_WIN || isWindowsAdmin()) return { ok: true };
  // Release single-instance lock BEFORE spawning the elevated instance so it doesn't
  // see our lock and immediately quit before we finish stopping the backend.
  try {
    app.releaseSingleInstanceLock();
  } catch {
    // ignore
  }
  const launched = relaunchElevatedWindows();
  if (!launched) {
    try {
      app.requestSingleInstanceLock();
    } catch {
      // ignore
    }
    return { ok: false, error: '已取消管理员授权，或未能弹出系统 UAC 提权窗口。' };
  }
  isQuitting = true;
  await stopManagedBackend().catch(() => {});
  app.exit(0);
  return { ok: true };
}

ipcMain.handle('hs:get-ui-preferences', async () => ({
  ok: true,
  alwaysRunAsAdmin: readAlwaysRunAsAdminPref(),
  isAdmin: isWindowsAdmin(),
  softwareRenderActive,
  userAgreementVersion: readAcceptedUserAgreementVersion(),
}));

ipcMain.handle('hs:set-always-run-as-admin', async (_event, enabled) => {
  const val = setAlwaysRunAsAdminPref(Boolean(enabled));
  return {
    ok: true,
    alwaysRunAsAdmin: val,
    isAdmin: isWindowsAdmin(),
  };
});

ipcMain.handle('hs:relaunch-as-admin', async () => relaunchCurrentInstanceAsAdmin());

ipcMain.handle('hs:force-stop-backend', async () => {
  if (forceResetPromise) return forceResetPromise;
  forceResetPromise = (async () => {
    const root = activeProjectRoot || (await resolveProjectRoot(false));
    await stopManagedBackend(false);
    if (!root) return { ok: false, error: '未找到项目根目录，无法重启引擎' };
    try {
      await ensureBackendRunning(root);
      return { ok: true, restarted: true };
    } catch (err) {
      return { ok: false, error: err instanceof Error ? err.message : String(err) };
    }
  })().finally(() => {
    forceResetPromise = null;
  });
  return forceResetPromise;
});

ipcMain.handle('hs:enter-cockpit', async (_event, destination) => {
  if (!mainWindow || mainWindow.isDestroyed()) return { ok: false };
  const root = activeProjectRoot || (await resolveProjectRoot(false));
  if (!root) return { ok: false };
  await mainWindow.loadFile(path.join(__dirname, 'splash.html'));
  try {
    await ensureBackendRunning(root);
    if (mainWindow && !mainWindow.isDestroyed()) {
      await loadCockpitView(root, destination === 'training' ? 'training=1' : '');
    }
    return { ok: true };
  } catch (err) {
    dialog.showErrorBox('桌面引擎启动失败', err instanceof Error ? err.message : String(err));
    await loadCockpitView(root);
    return { ok: false };
  }
});

ipcMain.on('hs:save-theme-mode', (_event, mode, isDark) => {
  persistThemeModeDisk(String(mode || 'dark'), activeProjectRoot || null);
  if (IS_WIN && mainWindow && !mainWindow.isDestroyed() && mainWindow.setTitleBarOverlay) {
    try {
      mainWindow.setTitleBarOverlay(getWinTitleBarOverlay(Boolean(isDark)));
    } catch {
      // ignore
    }
  }
});

ipcMain.on('hs:theme-changed', (_event, isDark) => {
  if (IS_WIN && mainWindow && !mainWindow.isDestroyed() && mainWindow.setTitleBarOverlay) {
    try {
      mainWindow.setTitleBarOverlay(getWinTitleBarOverlay(Boolean(isDark)));
    } catch {
      // ignore
    }
  }
});

function syncControlHandoffShortcut(enabled, rawHotkey) {
  if (activeControlShortcut) {
    try {
      globalShortcut.unregister(activeControlShortcut);
    } catch {
      // ignore
    }
    activeControlShortcut = '';
  }
  if (!enabled) {
    return { ok: true, registered: false, accelerator: '' };
  }
  const acc = normalizeElectronAccelerator(rawHotkey || 'Alt+R');
  if (!acc) {
    return { ok: false, registered: false, accelerator: '' };
  }
  try {
    const ok = globalShortcut.register(acc, () => {
      if (!rpcBridge.isRunning()) return;
      rpcBridge
        .request({
          method: 'POST',
          path: '/api/control/handoff',
          body: { action: 'toggle', source: 'global_hotkey' },
          timeoutMs: 1500,
        })
        .catch(() => {})
        .finally(() => {
          if (mainWindow && !mainWindow.isDestroyed()) {
            mainWindow.webContents.send('hs:control-handoff-triggered');
          }
        });
    });
    if (ok) {
      activeControlShortcut = acc;
      return { ok: true, registered: true, accelerator: acc };
    }
    return { ok: false, registered: false, accelerator: acc };
  } catch {
    return { ok: false, registered: false, accelerator: acc };
  }
}

ipcMain.handle('hs:control-hotkey-sync', (_event, payload) => {
  const enabled = Boolean(payload?.enabled);
  const hotkey = String(payload?.hotkey || 'Alt+R');
  return syncControlHandoffShortcut(enabled, hotkey);
});

ipcMain.handle('hs:control-pill-reset-pos', () => {
  if (controlPillCtrl && typeof controlPillCtrl.resetPosition === 'function') {
    return controlPillCtrl.resetPosition();
  }
  writeUiPreferencesPatch({ controlPillPos: null });
  return { ok: true };
});

ipcMain.handle('hs:open-external-url', async (_event, url) => {
  const text = String(url || '').trim();
  if (!/^https?:\/\//i.test(text)) return { ok: false };
  await shell.openExternal(text);
  return { ok: true };
});

function showAndFocusMainWindow() {
  if (mainWindow && mainWindow === pendingSplashWindow) return;
  if (mainWindow && !mainWindow.isDestroyed()) {
    if (IS_WIN) mainWindow.setSkipTaskbar(false);
    if (mainWindow.isMinimized()) mainWindow.restore();
    mainWindow.show();
    mainWindow.focus();
  }
}

const GITHUB_REPO_URL = 'https://github.com/xingbofeng/HearthPilot-Client';

function triggerTrayEmergencyStop() {
  if (!rpcBridge.isRunning()) return;
  rpcBridge.request({ method: 'POST', path: '/api/cancel', body: { source: 'tray' }, timeoutMs: 1500 }).catch(() => {});
}

function navigateToMainTab(tab) {
  showAndFocusMainWindow();
  if (mainWindow && !mainWindow.isDestroyed()) {
    mainWindow.webContents
      .executeJavaScript(`window.dispatchEvent(new CustomEvent('hs-navigate-tab', { detail: ${JSON.stringify(tab)} }));`)
      .catch(() => {});
  }
}

function refreshWindowsTrayMenu() {
  if (!IS_WIN || !appTray || appTray.isDestroyed()) return;
  const contextMenu = Menu.buildFromTemplate([
    { label: '显示主窗口', click: () => showAndFocusMainWindow() },
    { label: '隐藏到托盘', click: () => { if (mainWindow && !mainWindow.isDestroyed()) mainWindow.hide(); } },
    { type: 'separator' },
    { label: '急停当前任务', click: () => triggerTrayEmergencyStop() },
    ...(DEV_SOURCE_ROOT
      ? [
          {
            label: '🔄 重载 Python 引擎 (Dev)',
            click: () => {
              if (pythonDevReloader) void pythonDevReloader.triggerManualReload();
              else void reloadDevPythonBackend();
            },
          },
        ]
      : []),
    { label: 'AI 实测台', click: () => navigateToMainTab('cockpit') },
    { label: '模型训练中心', click: () => navigateToMainTab('training') },
    { label: '关于 HearthPilot-Client', click: () => navigateToMainTab('about') },
    { type: 'separator' },
    { label: '⭐ 给 HearthPilot-Client 点 Star (GitHub)', click: () => shell.openExternal(GITHUB_REPO_URL).catch(() => {}) },
    {
      label: '打开日志目录',
      click: () => {
        const root = activeProjectRoot || path.join(app.getPath('userData'), 'runtime-workspace');
        const logsDir = path.join(root, 'logs');
        shell.openPath(fs.existsSync(logsDir) ? logsDir : root).catch(() => {});
      },
    },
    {
      label: '始终以管理员身份启动',
      type: 'checkbox',
      checked: readAlwaysRunAsAdminPref(),
      click: (menuItem) => {
        setAlwaysRunAsAdminPref(Boolean(menuItem.checked));
      },
    },
    ...(!isWindowsAdmin()
      ? [
          {
            label: '🛡️ 以管理员身份重启',
            click: () => {
              void relaunchCurrentInstanceAsAdmin();
            },
          },
        ]
      : []),
    { type: 'separator' },
    { label: '退出 HearthPilot-Client', click: () => { isQuitting = true; app.quit(); } },
  ]);
  appTray.setContextMenu(contextMenu);
}

function createMacTray() {
  if (!IS_MAC || macTrayCtrl) return;
  try {
    macTrayCtrl = createMacTrayController({
      Tray,
      Menu,
      nativeImage,
      baseDir: __dirname,
      rpcBridge,
      getMainWindow: () => mainWindow,
      isWindowSplash: (win) => win === pendingSplashWindow,
      showMainWindow: () => showAndFocusMainWindow(),
      hideMainWindow: () => {
        if (mainWindow && !mainWindow.isDestroyed()) mainWindow.hide();
      },
      navigateTab: (tab) => navigateToMainTab(tab),
      readPrefs: () => readJsonSafe(getUiPreferencesPath()) || {},
      writePrefsPatch: (patch) => writeUiPreferencesPatch(patch),
      openLogsDir: () => {
        const root = activeProjectRoot || path.join(app.getPath('userData'), 'runtime-workspace');
        const logsDir = path.join(root, 'logs');
        shell.openPath(fs.existsSync(logsDir) ? logsDir : root).catch(() => {});
      },
      reloadDevPython: () => {
        if (pythonDevReloader) void pythonDevReloader.triggerManualReload();
        else void reloadDevPythonBackend();
      },
      isDevMode: Boolean(DEV_SOURCE_ROOT),
      quitApp: () => {
        isQuitting = true;
        app.quit();
      },
    });
    appTray = macTrayCtrl.start();
  } catch (err) {
    console.warn('[HearthPilot-Client] Failed to create macOS menu bar tray:', err);
  }
}

function createWindowsTray() {
  if (!IS_WIN || appTray) return;
  try {
    const iconPath = path.join(__dirname, 'logo.png');
    const logo = nativeImage.createFromPath(iconPath);
    const { width, height } = logo.getSize();
    // Remove most of the logo's transparent border and keep enough detail for scaled Windows trays.
    const inset = Math.round(Math.min(width, height) * 0.09);
    const trayImg = logo.crop({ x: inset, y: inset, width: width - 2 * inset, height: height - 2 * inset })
      .resize({ width: 32, height: 32 });
    appTray = new Tray(trayImg);
    appTray.setToolTip('HearthPilot-Client');
    refreshWindowsTrayMenu();
    appTray.on('click', () => {
      if (mainWindow && mainWindow === pendingSplashWindow) return;
      if (mainWindow && !mainWindow.isDestroyed()) {
        if (mainWindow.isVisible() && !mainWindow.isMinimized()) mainWindow.focus();
        else showAndFocusMainWindow();
      }
    });
    appTray.on('double-click', () => showAndFocusMainWindow());
  } catch (err) {
    console.warn('[HearthPilot-Client] Failed to create Windows tray icon:', err);
  }
}

// On Windows, default startup uses standard user privilege (asInvoker).
// If the user opted into `alwaysRunAsAdmin` in ui-preferences.json, elevate automatically
// AFTER verifying single-instance lock (and fall back gracefully to standard mode if UAC is declined).
const startupDecision = coordinateWindowsStartupElevation({
  platform: process.platform,
  argv: process.argv,
  env: process.env,
  prefs: readJsonSafe(getUiPreferencesPath()),
  checkIsAdmin: isWindowsAdmin,
  requestSingleInstanceLock: () => app.requestSingleInstanceLock(),
  releaseSingleInstanceLock: () => app.releaseSingleInstanceLock(),
  relaunchElevated: relaunchElevatedWindows,
  waitMs: (ms) => {
    try {
      Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, ms);
    } catch {
      // ignore
    }
  },
});
if (startupDecision.action === 'quit-elevating') {
  isQuitting = true;
  app.exit(0);
} else if (startupDecision.action !== 'continue') {
  app.quit();
} else {
  app.on('second-instance', () => showAndFocusMainWindow());

  app.on('child-process-gone', (_event, details) => {
    const kind = String(details?.type || '');
    const reason = String(details?.reason || '');
    if (kind !== 'GPU' || reason === 'clean-exit' || isQuitting) return;
    console.warn('[HearthPilot-Client] GPU child process gone:', details);
    const prefs = readJsonSafe(getUiPreferencesPath()) || {};
    const decision = recordCrashAndDecideFallback(prefs, { type: 'GPU', reason });
    writeUiPreferencesPatch(decision.nextPrefs);
    if (decision.shouldFallbackToSoftware && !softwareRenderActive) {
      void triggerSoftwareRenderRelaunch(true);
    }
  });

  app.whenReady().then(async () => {
    try {
      session.defaultSession.webRequest.onHeadersReceived(
        { urls: ['https://art.hearthstonejson.com/*'] },
        (details, callback) => {
          const responseHeaders = { ...(details.responseHeaders || {}) };
          responseHeaders['Access-Control-Allow-Origin'] = ['*'];
          callback({ responseHeaders });
        },
      );
    } catch (err) {
      console.warn('[HearthPilot-Client] Failed to install art CORS header hook:', err);
    }
    buildAppMenu();
    createWindowsTray();
    createMacTray();
    await createMainWindow();

    app.on('activate', async () => {
      if (mainWindow && !mainWindow.isDestroyed()) showAndFocusMainWindow();
      else if (BrowserWindow.getAllWindows().length === 0) await createMainWindow();
    });
  });

  app.on('window-all-closed', () => app.quit());

  app.on('before-quit', (e) => {
    isQuitting = true;
    if (activeControlShortcut) {
      try {
        globalShortcut.unregister(activeControlShortcut);
      } catch {
        // ignore
      }
      activeControlShortcut = '';
    }
    if (pythonDevReloader) {
      pythonDevReloader.close();
      pythonDevReloader = null;
    }
    if (macTrayCtrl) {
      macTrayCtrl.destroy();
      macTrayCtrl = null;
      appTray = null;
    }
    if (appTray && !appTray.isDestroyed()) {
      try {
        appTray.destroy();
      } catch {
        // ignore
      }
      appTray = null;
    }
    if (shutdownInProgress) return;
    if (rpcBridge.proc) {
      e.preventDefault();
      shutdownInProgress = true;
      stopManagedBackend(false).finally(() => app.exit(0));
    }
  });
}
