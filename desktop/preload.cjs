const { contextBridge, ipcRenderer, webUtils } = require('electron');

const themeArg = (process.argv || []).find((a) => a.startsWith('--hs-theme-mode='));
const initialThemeMode = themeArg ? themeArg.slice('--hs-theme-mode='.length) : '';
const agreementArg = (process.argv || []).find((a) => a.startsWith('--hs-agreement-version='));
const initialAgreementVersion = agreementArg ? agreementArg.slice('--hs-agreement-version='.length) : '';
const softwareRenderActive = (process.argv || []).includes('--hs-software-render=1');
const initialAlwaysRunAsAdmin = (process.argv || []).includes('--hs-always-admin=1');

const isOverlay = process.argv.includes('--hs-match-overlay');
const isTrackerOverlay = process.argv.includes('--hs-tracker-overlay');
const isControlPillOverlay = process.argv.includes('--hs-control-pill-overlay');
if (process.platform === 'win32' && !isOverlay && !isTrackerOverlay && !isControlPillOverlay && location.pathname.endsWith('/splash.html')) {
  const observer = new PerformanceObserver((list) => {
    if (!list.getEntriesByName('first-contentful-paint').length) return;
    observer.disconnect();
    ipcRenderer.send('hs:splash-painted');
  });
  observer.observe({ type: 'paint', buffered: true });
}

contextBridge.exposeInMainWorld('hsDesktop', isOverlay ? {
  isElectron: true,
  platform: process.platform,
  softwareRenderActive,
  onOverlay: (receive) => {
    const handler = (_event, data) => receive(data);
    ipcRenderer.on('hs:match-data', handler);
    ipcRenderer.send('hs:match-ready');
    return () => ipcRenderer.removeListener('hs:match-data', handler);
  },
  overlayLayout: (height, interactiveRects, viewportWidth) =>
    ipcRenderer.send('hs:match-layout', height, interactiveRects, viewportWidth),
  forceStopBackend: () => ipcRenderer.invoke('hs:force-stop-backend'),
  controlHandoff: (payload) =>
    ipcRenderer.invoke('hs:rpc', {
      method: 'POST',
      path: '/api/control/handoff',
      body: payload || {},
    }),
} : isControlPillOverlay ? {
  isElectron: true,
  platform: process.platform,
  softwareRenderActive,
  onControlPill: (receive) => {
    const handler = (_event, data) => receive(data);
    ipcRenderer.on('hs:control-pill-data', handler);
    ipcRenderer.send('hs:control-pill-ready');
    return () => ipcRenderer.removeListener('hs:control-pill-data', handler);
  },
  controlPillLayout: (width, height) =>
    ipcRenderer.send('hs:control-pill-layout', width, height),
  controlPillMove: (dx, dy) =>
    ipcRenderer.send('hs:control-pill-move', dx, dy),
  controlPillCommit: () =>
    ipcRenderer.send('hs:control-pill-commit'),
  controlPillResetPos: () => ipcRenderer.invoke('hs:control-pill-reset-pos'),
  controlHandoff: (payload) =>
    ipcRenderer.invoke('hs:rpc', {
      method: 'POST',
      path: '/api/control/handoff',
      body: payload || {},
    }),
} : isTrackerOverlay ? {
  isElectron: true,
  platform: process.platform,
  softwareRenderActive,
  onTrackerOverlay: (receive) => {
    const handler = (_event, data) => receive(data);
    ipcRenderer.on('hs:tracker-data', handler);
    ipcRenderer.send('hs:tracker-ready');
    return () => ipcRenderer.removeListener('hs:tracker-data', handler);
  },
  onTrackerCursor: (receive) => {
    const handler = (_event, pt) => receive(pt);
    ipcRenderer.on('hs:tracker-cursor', handler);
    return () => ipcRenderer.removeListener('hs:tracker-cursor', handler);
  },
  trackerDragRects: (rects) => ipcRenderer.send('hs:tracker-drag-rects', rects),
  trackerCommitOffset: (payload) => ipcRenderer.send('hs:tracker-offset-commit', payload),
  trackerSecretExclude: (payload) =>
    ipcRenderer.invoke('hs:rpc', {
      method: 'POST',
      path: '/api/tracker/secret-exclude',
      body: payload || {},
    }),
} : {
  isElectron: true,
  updateOverlay: (data) => ipcRenderer.send('hs:match-update', data),
  updateTrackerOverlay: (data) => ipcRenderer.send('hs:tracker-update', data),
  updateControlPill: (data) => ipcRenderer.send('hs:control-pill-update', data),
  syncControlHotkey: (payload) => ipcRenderer.invoke('hs:control-hotkey-sync', payload || {}),
  resetControlPillPos: () => ipcRenderer.invoke('hs:control-pill-reset-pos'),
  onControlHandoffTriggered: (callback) => {
    const handler = () => callback();
    ipcRenderer.on('hs:control-handoff-triggered', handler);
    return () => ipcRenderer.removeListener('hs:control-handoff-triggered', handler);
  },
  openExternalUrl: (url) => ipcRenderer.invoke('hs:open-external-url', String(url || '')),
  onTrackerOffsetCommitted: (callback) => {
    const handler = (_event, payload) => callback(payload);
    ipcRenderer.on('hs:tracker-offset-committed', handler);
    return () => ipcRenderer.removeListener('hs:tracker-offset-committed', handler);
  },
  platform: process.platform,
  softwareRenderActive,
  initialAlwaysRunAsAdmin,
  initialThemeMode: ['light', 'dark', 'system'].includes(initialThemeMode)
    ? initialThemeMode
    : null,
  initialAgreementVersion: initialAgreementVersion || null,
  acceptUserAgreement: (version) =>
    ipcRenderer.invoke('hs:accept-user-agreement', String(version || '')),
  quitApp: () => ipcRenderer.invoke('hs:quit-app'),
  notifyThemeChanged: (isDark) => {
    ipcRenderer.send('hs:theme-changed', Boolean(isDark));
  },
  saveThemeMode: (mode, isDark) => {
    ipcRenderer.send('hs:save-theme-mode', String(mode || 'dark'), Boolean(isDark));
  },
  getUiPreferences: () => ipcRenderer.invoke('hs:get-ui-preferences'),
  setAlwaysRunAsAdmin: (enabled) =>
    ipcRenderer.invoke('hs:set-always-run-as-admin', Boolean(enabled)),
  onUiPreferencesChanged: (callback) => {
    const handler = (_event, prefs) => callback(prefs);
    ipcRenderer.on('hs:ui-preferences-changed', handler);
    return () => ipcRenderer.removeListener('hs:ui-preferences-changed', handler);
  },
  rpcInvoke: (req) => ipcRenderer.invoke('hs:rpc', req),
  getPathForFile: (file) => {
    try {
      return webUtils && typeof webUtils.getPathForFile === 'function'
        ? String(webUtils.getPathForFile(file) || '')
        : '';
    } catch {
      return '';
    }
  },
  pickDirectory: (title, defaultPath) =>
    ipcRenderer.invoke('hs:pick-directory', String(title || ''), String(defaultPath || '')),
  pickFile: (title, defaultPath, extensions) =>
    ipcRenderer.invoke('hs:pick-file', String(title || ''), String(defaultPath || ''), Array.isArray(extensions) ? extensions : []),
  openPath: (targetPath) => ipcRenderer.invoke('hs:open-path', String(targetPath || '')),
  exportModel: (modelId, kind) =>
    ipcRenderer.invoke('hs:export-model', String(modelId || ''), String(kind || 'weight')),
  exportSamplesZip: (matchIds) =>
    ipcRenderer.invoke('hs:export-samples-zip', Array.isArray(matchIds) ? matchIds : []),
  probeEnv: () => ipcRenderer.invoke('hs:env-probe'),
  installEnv: process.argv.includes('--hs-bundled') ? undefined : (mirror, boxOnly) => ipcRenderer.invoke('hs:env-install', String(mirror || 'tuna'), boxOnly === true),
  enterCockpit: (destination) => ipcRenderer.invoke('hs:enter-cockpit', destination),
  openEnvWizard: () => ipcRenderer.invoke('hs:open-env-wizard'),
  checkMacPermissions: () => ipcRenderer.invoke('hs:check-mac-permissions'),
  requestMacPermission: (kind) => ipcRenderer.invoke('hs:request-mac-permission', String(kind || 'all')),
  relaunchApp: () => ipcRenderer.invoke('hs:relaunch-app'),
  relaunchAsAdmin: () => ipcRenderer.invoke('hs:relaunch-as-admin'),
  retryLoadUi: () => ipcRenderer.invoke('hs:retry-load-ui'),
  relaunchSoftwareRender: (enableSoftware) => ipcRenderer.invoke('hs:relaunch-software-render', Boolean(enableSoftware)),
  openLogsDir: () => ipcRenderer.invoke('hs:open-logs-dir'),
  forceStopBackend: () => ipcRenderer.invoke('hs:force-stop-backend'),
  onEnvLog: (callback) => {
    const handler = (_event, line) => callback(line);
    ipcRenderer.on('hs:env-log', handler);
    return () => ipcRenderer.removeListener('hs:env-log', handler);
  },
});
