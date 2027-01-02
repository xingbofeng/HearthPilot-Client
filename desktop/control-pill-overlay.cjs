const path = require('path');

const DEFAULT_WIDTH = 390;
const DEFAULT_HEIGHT = 48;
const MARGIN_X = 8;
const MARGIN_Y = 8;

/**
 * Compute clamped bounds for the floating global control pill.
 * Defaults to top-center of the primary workArea (clearing the macOS notch/menu bar).
 */
function computeControlPillBounds(workArea, size, savedPos = null) {
  const area = workArea || { x: 0, y: 0, width: 1440, height: 900 };
  const width = Math.max(180, Math.min(720, Math.round(Number(size?.width) || DEFAULT_WIDTH)));
  const height = Math.max(36, Math.min(120, Math.round(Number(size?.height) || DEFAULT_HEIGHT)));

  const minX = area.x + MARGIN_X;
  const maxX = Math.max(minX, area.x + area.width - width - MARGIN_X);
  const minY = area.y + 4;
  const maxY = Math.max(minY, area.y + area.height - height - MARGIN_Y);

  let x;
  let y;
  if (
    savedPos &&
    typeof savedPos.x === 'number' &&
    typeof savedPos.y === 'number' &&
    Number.isFinite(savedPos.x) &&
    Number.isFinite(savedPos.y)
  ) {
    x = Math.round(savedPos.x);
    y = Math.round(savedPos.y);
  } else {
    x = area.x + Math.round((area.width - width) / 2);
    y = area.y + MARGIN_Y;
  }

  return {
    x: Math.max(minX, Math.min(maxX, x)),
    y: Math.max(minY, Math.min(maxY, y)),
    width,
    height,
  };
}

/**
 * Normalize a user-configured shortcut string to an Electron globalShortcut accelerator.
 */
function normalizeElectronAccelerator(raw) {
  const text = String(raw || '').trim();
  if (!text) return '';
  const parts = text
    .split('+')
    .map((p) => p.trim())
    .filter(Boolean);
  if (parts.length === 0) return '';
  const mapped = parts.map((part) => {
    const low = part.toLowerCase();
    if (low === 'opt' || low === 'option' || low === '⌥' || low === 'alt') return 'Alt';
    if (low === 'cmd' || low === 'command' || low === '⌘' || low === 'meta') return 'Command';
    if (low === 'ctrl' || low === 'control' || low === '⌃') return 'Control';
    if (low === 'cmdorctrl' || low === 'commandorcontrol') return 'CommandOrControl';
    if (low === 'shift' || low === '⇧') return 'Shift';
    if (low === 'space' || low === ' ') return 'Space';
    if (low === 'esc' || low === 'escape') return 'Escape';
    if (part.length === 1) return part.toUpperCase();
    return part[0].toUpperCase() + part.slice(1);
  });
  return mapped.join('+');
}

function bindControlPillOverlay(main, getOverlayIndexPath, options = {}) {
  const { BrowserWindow, ipcMain, screen } = require('electron');
  let pill = null;
  let ready = false;
  let latest = null;
  let measuredSize = { width: DEFAULT_WIDTH, height: DEFAULT_HEIGHT };
  let savedPos = typeof options.readSavedPos === 'function' ? options.readSavedPos() : null;
  let expiry = null;

  function ensureLevel(win) {
    if (!win || win.isDestroyed()) return;
    if (process.platform === 'darwin') {
      win.setVisibleOnAllWorkspaces(true, {
        visibleOnFullScreen: true,
        skipTransformProcessType: true,
      });
      win.setAlwaysOnTop(true, 'screen-saver', 2);
    } else {
      win.setAlwaysOnTop(true, 'screen-saver');
    }
  }

  function activeWorkArea() {
    if (savedPos && Number.isFinite(savedPos.x) && Number.isFinite(savedPos.y)) {
      try {
        const display = screen.getDisplayNearestPoint({
          x: Math.round(savedPos.x),
          y: Math.round(savedPos.y),
        });
        if (display?.workArea) return display.workArea;
      } catch {
        // fallback to primary display
      }
    }
    return screen.getPrimaryDisplay().workArea;
  }

  function position() {
    if (!pill || pill.isDestroyed() || !ready) return;
    const area = activeWorkArea();
    const bounds = computeControlPillBounds(area, measuredSize, savedPos);
    const cur = pill.getBounds();
    if (
      cur.x !== bounds.x ||
      cur.y !== bounds.y ||
      cur.width !== bounds.width ||
      cur.height !== bounds.height
    ) {
      pill.setBounds(bounds);
    }
    if (!pill.isVisible()) {
      ensureLevel(pill);
      pill.showInactive();
      ensureLevel(pill);
      if (typeof pill.moveTop === 'function') pill.moveTop();
    } else if (process.platform === 'win32') {
      pill.setAlwaysOnTop(true, 'screen-saver');
    }
  }

  function hide() {
    clearTimeout(expiry);
    latest = null;
    if (pill && !pill.isDestroyed()) {
      if (process.platform === 'darwin') {
        const old = pill;
        pill = null;
        ready = false;
        old.destroy();
      } else {
        if (ready && !pill.webContents.isDestroyed()) {
          pill.webContents.send('hs:control-pill-data', null);
        }
        pill.hide();
      }
    }
  }

  function destroy() {
    hide();
    pill?.destroy();
    pill = null;
  }

  function present() {
    if (!pill || pill.isDestroyed() || !ready || !latest) return;
    pill.webContents.send('hs:control-pill-data', latest);
    position();
  }

  function create(targetPathOrUrl) {
    ready = false;
    const area = activeWorkArea();
    const initBounds = computeControlPillBounds(area, measuredSize, savedPos);
    const win = new BrowserWindow({
      title: 'HPC · 控制胶囊',
      x: initBounds.x,
      y: initBounds.y,
      width: initBounds.width,
      height: initBounds.height,
      show: false,
      frame: false,
      transparent: true,
      backgroundColor: '#00000000',
      focusable: false,
      skipTaskbar: true,
      resizable: false,
      acceptFirstMouse: true,
      hasShadow: false,
      maximizable: false,
      minimizable: false,
      fullscreenable: false,
      ...(process.platform === 'darwin' ? { type: 'panel' } : {}),
      webPreferences: {
        preload: path.join(__dirname, 'preload.cjs'),
        additionalArguments: ['--hs-control-pill-overlay'],
        contextIsolation: true,
        nodeIntegration: false,
        backgroundThrottling: false,
      },
    });
    pill = win;
    ensureLevel(win);
    win.on('closed', () => {
      if (pill !== win) return;
      pill = null;
      ready = false;
    });
    win.webContents.on('render-process-gone', () => {
      if (!win.isDestroyed()) win.destroy();
    });
    const loadPromise = /^https?:\/\//i.test(String(targetPathOrUrl || ''))
      ? win.loadURL(targetPathOrUrl)
      : win.loadFile(targetPathOrUrl);
    loadPromise.catch((err) => {
      console.error('控制胶囊浮窗加载失败', err);
      if (!win.isDestroyed()) win.destroy();
    });
  }

  function onUpdate(event, data) {
    if (event.sender !== main.webContents) return;
    const indexPath = getOverlayIndexPath();
    if (!indexPath || !data || !data.visible) {
      if (latest || pill) hide();
      return;
    }
    latest = data;
    clearTimeout(expiry);
    expiry = setTimeout(hide, 35000);
    if (!pill || pill.isDestroyed()) {
      create(indexPath);
    }
    if (ready && pill && !pill.isDestroyed()) {
      present();
    }
  }

  function onReady(event) {
    if (event.sender !== pill?.webContents) return;
    ready = true;
    if (latest) present();
  }

  function onLayout(event, width, height) {
    if (event.sender !== pill?.webContents) return;
    const w = Math.max(180, Math.min(720, Math.round(Number(width) || DEFAULT_WIDTH)));
    const h = Math.max(36, Math.min(120, Math.round(Number(height) || DEFAULT_HEIGHT)));
    if (measuredSize.width !== w || measuredSize.height !== h) {
      const prevW = measuredSize.width;
      measuredSize = { width: w, height: h };
      // Keep centered around previous center when user moved the pill
      if (savedPos && Number.isFinite(savedPos.x)) {
        savedPos = {
          x: Math.round(savedPos.x + (prevW - w) / 2),
          y: savedPos.y,
        };
      }
      position();
    }
  }

  function onMove(event, dx, dy) {
    if (event.sender !== pill?.webContents || !pill || pill.isDestroyed()) return;
    const cur = pill.getBounds();
    const nextRaw = {
      x: cur.x + Math.round(Number(dx) || 0),
      y: cur.y + Math.round(Number(dy) || 0),
    };
    const display = screen.getDisplayNearestPoint({
      x: nextRaw.x + Math.round(cur.width / 2),
      y: nextRaw.y + Math.round(cur.height / 2),
    });
    const clamped = computeControlPillBounds(display.workArea, measuredSize, nextRaw);
    savedPos = { x: clamped.x, y: clamped.y };
    pill.setBounds(clamped);
  }

  function onCommit(event) {
    if (event.sender !== pill?.webContents) return;
    if (savedPos && typeof options.onSavePos === 'function') {
      options.onSavePos(savedPos);
    }
  }

  function resetPosition() {
    savedPos = null;
    if (typeof options.onSavePos === 'function') {
      options.onSavePos(null);
    }
    position();
    return { ok: true };
  }

  ipcMain.on('hs:control-pill-update', onUpdate);
  ipcMain.on('hs:control-pill-ready', onReady);
  ipcMain.on('hs:control-pill-layout', onLayout);
  ipcMain.on('hs:control-pill-move', onMove);
  ipcMain.on('hs:control-pill-commit', onCommit);
  main.webContents.on('did-start-loading', destroy);
  main.webContents.on('render-process-gone', destroy);
  main.once('closed', () => {
    destroy();
    ipcMain.off('hs:control-pill-update', onUpdate);
    ipcMain.off('hs:control-pill-ready', onReady);
    ipcMain.off('hs:control-pill-layout', onLayout);
    ipcMain.off('hs:control-pill-move', onMove);
    ipcMain.off('hs:control-pill-commit', onCommit);
  });

  return {
    resetPosition,
    destroy,
  };
}

module.exports = {
  bindControlPillOverlay,
  computeControlPillBounds,
  normalizeElectronAccelerator,
};
