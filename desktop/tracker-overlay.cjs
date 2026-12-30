const path = require('path');

const PANEL_GAP = 8;
const PANEL_WIDTH_NORMAL = 232;
const PANEL_WIDTH_COMPACT = 196;

/**
 * Compute overlay window bounds and exact sub-region anchor rects for the dual-sided
 * Deck Tracker HUD, opponent hand pill band, Discover 3-slot plaques, and Mulligan badges.
 */
function computeTrackerOverlayLayout(client, frame, displays, options = {}) {
  if (!client || client.width < 480 || client.height < 300) return null;

  const compact = Boolean(options.compact) || client.width < 1180;
  const scale = Math.max(0.8, Math.min(1.25, Number(options.scale) || 1.0));
  const baseW = compact ? PANEL_WIDTH_COMPACT : PANEL_WIDTH_NORMAL;
  const desiredPanelW = Math.round(Math.min(270, Math.max(178, baseW * scale)));

  // Hearthstone renders its 16:9 letterboxed viewport centered vertically, with a 4:3 interactive stage.
  const contentH = Math.min(client.height, Math.round((client.width * 9) / 16));
  const contentTop = Math.round((client.height - contentH) * 0.5);
  const stageW = contentH * (4 / 3);
  const sideGutterW = Math.floor((client.width - stageW) * 0.5) - PANEL_GAP - 4;

  const win32 = Boolean(options.win32);
  const fRect = frame || client;

  let canDockLeft = false;
  let canDockRight = false;
  let outerLeftW = desiredPanelW;
  let outerRightW = desiredPanelW;
  const MIN_OUTER_PANEL_W = 174;
  if (win32 && Array.isArray(displays) && displays.length > 0) {
    for (const { workArea } of displays) {
      if (fRect.y >= workArea.y + workArea.height || fRect.y + fRect.height <= workArea.y) continue;
      const availLeft = Math.floor((fRect.x - PANEL_GAP) - (workArea.x + 4));
      if (availLeft >= MIN_OUTER_PANEL_W) {
        canDockLeft = true;
        outerLeftW = Math.min(desiredPanelW, availLeft);
      }
      const availRight = Math.floor((workArea.x + workArea.width - 4) - (fRect.x + fRect.width + PANEL_GAP));
      if (availRight >= MIN_OUTER_PANEL_W) {
        canDockRight = true;
        outerRightW = Math.min(desiredPanelW, availRight);
      }
    }
  }

  // Clamp inside-client panel width to the outer 16:9 side wood gutter whenever wide enough
  // so panels NEVER intrude into the 4:3 playable board or End Turn button ROI!
  const insideSafeW = sideGutterW >= 178 ? Math.min(desiredPanelW, sideGutterW) : desiredPanelW;
  const leftW = canDockLeft ? outerLeftW : insideSafeW;
  const rightW = canDockRight ? outerRightW : insideSafeW;

  const leftOff = options.leftOffset || { x: 0, y: 0 };
  const rightOff = options.rightOffset || { x: 0, y: 0 };

  const aiBounds =
    options.aiOverlayBounds &&
    Number(options.aiOverlayBounds.width) > 0 &&
    Number(options.aiOverlayBounds.height) > 0
      ? options.aiOverlayBounds
      : null;

  const overlapsHorizontally = (ax, aw, bx, bw) =>
    Math.min(ax + aw, bx + bw) - Math.max(ax, bx) > 20;

  // Match macOS layout on Windows too: Opponent Tracker stacks vertically under the AI Match Overlay
  // on the LEFT outer edge, while Player Deck Tracker keeps a single clean full-height column on the
  // RIGHT outer edge (never creating a two-column horizontal stack on the right).
  const leftPanelAbsX = canDockLeft ? fRect.x - leftW - PANEL_GAP : client.x + PANEL_GAP;
  const rightPanelAbsX = canDockRight
    ? fRect.x + fRect.width + PANEL_GAP
    : client.x + client.width - rightW - PANEL_GAP;

  const absLeftX = Math.round(leftPanelAbsX + (Number(leftOff.x) || 0));
  const absRightX = Math.round(rightPanelAbsX + (Number(rightOff.x) || 0));

  const winX = Math.min(client.x, absLeftX);
  const winRight = Math.max(client.x + client.width, absRightX + rightW);
  const winY = client.y;
  const winHeight = client.height;
  const winWidth = Math.max(client.width, Math.round(winRight - winX));

  const stageLeftRel = (client.x - winX) + (client.width - stageW) * 0.5;

  const discoverTop = Math.round(contentTop + contentH * 0.14);
  const discoverCenters3 = [0.23, 0.50, 0.77].map((r) => Math.round(stageLeftRel + stageW * r));
  const discoverCenters4 = [0.16, 0.39, 0.61, 0.84].map((r) => Math.round(stageLeftRel + stageW * r));
  const discoverCenters2 = [0.35, 0.65].map((r) => Math.round(stageLeftRel + stageW * r));

  const mulliganTop = Math.round(contentTop + contentH * 0.68);
  const mulliganCenters3 = [0.27, 0.50, 0.73].map((r) => Math.round(stageLeftRel + stageW * r));
  const mulliganCenters4 = [0.21, 0.40, 0.60, 0.79].map((r) => Math.round(stageLeftRel + stageW * r));

  const oppoHandBand = {
    left: Math.round(stageLeftRel + stageW * 0.32),
    top: Math.max(4, Math.round(contentTop + contentH * 0.055)),
    width: Math.round(stageW * 0.36),
  };

  // Stack vertically 8px below the AI Match Overlay whenever both occupy the same column
  // (AI top + Opponent Tracker/Graveyard below on LEFT; Player Deck Tracker stays untouched on RIGHT).
  let aiShiftLeft = 0;
  let aiLeftMeasured = false;
  if (aiBounds && overlapsHorizontally(aiBounds.x, aiBounds.width, absLeftX, leftW)) {
    aiShiftLeft = Math.max(0, Math.round(aiBounds.y + aiBounds.height - winY));
    aiLeftMeasured = true;
  } else if (options.aiOverlayOnLeft && !aiBounds) {
    aiShiftLeft = Math.round(contentH * 0.58);
  }

  let aiShiftRight = 0;
  let aiRightMeasured = false;
  if (aiBounds && overlapsHorizontally(aiBounds.x, aiBounds.width, absRightX, rightW)) {
    aiShiftRight = Math.max(0, Math.round(aiBounds.y + aiBounds.height - winY));
    aiRightMeasured = true;
  } else if (options.aiOverlayOnRight && !aiBounds) {
    aiShiftRight = Math.round(contentH * 0.58);
  }

  const minLeftTop = aiShiftLeft > 0 ? aiShiftLeft + PANEL_GAP : 8;
  const minRightTop = aiShiftRight > 0 ? aiShiftRight + PANEL_GAP : 8;
  const leftTop = Math.max(minLeftTop, Math.round(PANEL_GAP + aiShiftLeft + (Number(leftOff.y) || 0)));
  const rightTop = Math.max(minRightTop, Math.round(PANEL_GAP + aiShiftRight + (Number(rightOff.y) || 0)));

  return {
    x: Math.round(winX),
    y: Math.round(winY),
    width: Math.round(winWidth),
    height: Math.round(winHeight),
    compact,
    scale,
    leftDockedOutside: canDockLeft,
    rightDockedOutside: canDockRight,
    leftPanel: {
      left: Math.round(absLeftX - winX),
      top: leftTop,
      bottom: PANEL_GAP,
      anchorBottom: aiShiftLeft > 0,
      aiMeasured: aiLeftMeasured,
      width: leftW,
      maxHeight: Math.max(120, Math.round(winHeight - leftTop - PANEL_GAP)),
    },
    rightPanel: {
      left: Math.round(absRightX - winX),
      top: rightTop,
      bottom: PANEL_GAP,
      anchorBottom: aiShiftRight > 0,
      aiMeasured: aiRightMeasured,
      width: rightW,
      maxHeight: Math.max(120, Math.round(winHeight - rightTop - PANEL_GAP)),
    },
    oppoHandBand,
    discover: {
      top: discoverTop,
      plaqueWidth: Math.round(Math.min(188, Math.max(132, stageW * 0.19))),
      centers2: discoverCenters2,
      centers3: discoverCenters3,
      centers4: discoverCenters4,
    },
    mulligan: {
      top: mulliganTop,
      badgeWidth: Math.round(Math.min(170, Math.max(118, stageW * 0.165))),
      centers3: mulliganCenters3,
      centers4: mulliganCenters4,
    },
  };
}

function bindTrackerOverlay(main, getOverlayIndexPath, deps) {
  const { BrowserWindow, ipcMain, screen } = (deps && deps.BrowserWindow ? deps : null) || require('electron');
  const hostPlatform = (deps && deps.platform) || process.platform;
  let panel = null;
  let latest = null;
  let ready = false;
  let dragRects = [];
  let pointerTimer = null;
  let cursorTimer = null;
  let lastLayout = null;
  let lastCursorKey = '';
  let wasCursorInPanel = false;
  let interactive = false;
  let expiry = null;

  function ensureOverlayLevel(win) {
    if (!win || win.isDestroyed()) return;
    if (hostPlatform === 'darwin') {
      win.setVisibleOnAllWorkspaces(true, { visibleOnFullScreen: true, skipTransformProcessType: true });
      win.setAlwaysOnTop(true, 'screen-saver', 1);
    } else {
      win.setAlwaysOnTop(true, 'screen-saver');
    }
  }

  function setPassthrough(enable) {
    if (!panel || panel.isDestroyed()) return;
    if (enable) {
      panel.setIgnoreMouseEvents(true, { forward: true });
      interactive = false;
    } else {
      panel.setIgnoreMouseEvents(false);
      interactive = true;
    }
  }

  function hitTestDragHandles() {
    if (!panel || panel.isDestroyed()) return;
    // Never intercept mouse events while automated actuator is actively clicking!
    if (
      latest?.automationActive ||
      !Array.isArray(dragRects) ||
      dragRects.length === 0
    ) {
      if (interactive) setPassthrough(true);
      return;
    }
    const cursor = screen.getCursorScreenPoint();
    const { x: left, y: top } = panel.getContentBounds();
    const x = cursor.x - left;
    const y = cursor.y - top;
    const pad = latest?.config?.unlocked ? 6 : 2;
    const overHandle = dragRects.some(
      (r) =>
        r &&
        x >= r.left - pad &&
        x <= r.right + pad &&
        y >= r.top - pad &&
        y <= r.bottom + pad
    );
    if (interactive !== overHandle) {
      setPassthrough(!overHandle);
    }
  }

  function pollHoverCursor() {
    if (!panel || panel.isDestroyed() || !ready || !lastLayout || !latest) return;
    const hoverDisabled =
      latest?.boxOcrActive ||
      (latest?.config?.show_hover_preview === false && latest?.config?.show_graveyard === false);
    if (hoverDisabled) {
      if (wasCursorInPanel) {
        wasCursorInPanel = false;
        lastCursorKey = '';
        if (!panel.webContents.isDestroyed()) {
          panel.webContents.send('hs:tracker-cursor', null);
        }
      }
      return;
    }
    const cursor = screen.getCursorScreenPoint();
    const { x: left, y: top, height } = panel.getContentBounds();
    const x = Math.round(cursor.x - left);
    const y = Math.round(cursor.y - top);
    const lp = lastLayout.leftPanel;
    const rp = lastLayout.rightPanel;
    const hb = lastLayout.oppoHandBand;
    const pad = 8;
    const drawerReach = y >= height * 0.45 ? 266 : pad;
    const inLeft =
      lp && x >= lp.left - pad && x <= lp.left + lp.width + drawerReach && y >= 0 && y <= height;
    const inRight =
      rp && x >= rp.left - drawerReach && x <= rp.left + rp.width + pad && y >= 0 && y <= height;
    const inOppoHand =
      hb &&
      latest?.config?.show_opponent_hand !== false &&
      x >= hb.left - 24 &&
      x <= hb.left + hb.width + 24 &&
      y >= 0 &&
      y <= hb.top + 48;
    const inPanel = Boolean(inLeft || inRight || inOppoHand);
    if (!inPanel) {
      if (wasCursorInPanel) {
        wasCursorInPanel = false;
        lastCursorKey = '';
        if (!panel.webContents.isDestroyed()) {
          panel.webContents.send('hs:tracker-cursor', null);
        }
      }
      return;
    }
    wasCursorInPanel = true;
    const key = `${x},${y}`;
    if (key === lastCursorKey) return;
    lastCursorKey = key;
    if (!panel.webContents.isDestroyed()) {
      panel.webContents.send('hs:tracker-cursor', { x, y });
    }
  }

  function hide() {
    clearTimeout(expiry);
    clearInterval(pointerTimer);
    clearInterval(cursorTimer);
    pointerTimer = null;
    cursorTimer = null;
    lastLayout = null;
    lastCursorKey = '';
    wasCursorInPanel = false;
    latest = null;
    interactive = false;
    dragRects = [];
    if (panel && !panel.isDestroyed()) {
      panel.setIgnoreMouseEvents(true, { forward: true });
      if (hostPlatform === 'darwin') {
        // macOS NSPanel detached via hide() strands on the Desktop Space and fails to
        // re-attach over Fullscreen Hearthstone on subsequent showInactive().
        // Destroying on hide guarantees a fresh Space-attached panel on next show.
        const old = panel;
        panel = null;
        ready = false;
        old.destroy();
      } else {
        if (ready && !panel.webContents.isDestroyed()) {
          panel.webContents.send('hs:tracker-data', null);
        }
        panel.hide();
      }
    }
  }

  function destroy() {
    hide();
    panel?.destroy();
    panel = null;
  }

  function placement() {
    const game = latest?.window;
    if (!game) return null;
    const rawRect = {
      x: Math.round(Number(game.x) || 0),
      y: Math.round(Number(game.y) || 0),
      width: Math.max(1, Math.round(Number(game.width) || 0)),
      height: Math.max(1, Math.round(Number(game.height) || 0)),
    };
    const win32 = hostPlatform === 'win32';
    const client = win32 ? screen.screenToDipRect(null, rawRect) : rawRect;
    if (!client || client.width < 480 || client.height < 300) return null;
    const frame = game.frame
      ? (win32 ? screen.screenToDipRect(null, game.frame) : game.frame)
      : client;
    const cfg = latest?.config || {};
    const aiOverlayBounds =
      deps && typeof deps.getMatchOverlayBounds === 'function' ? deps.getMatchOverlayBounds() : null;
    return computeTrackerOverlayLayout(client, frame, screen.getAllDisplays(), {
      win32,
      compact: Boolean(cfg.compact),
      scale: Number(cfg.scale) || 1.0,
      leftOffset: cfg.left_offset,
      rightOffset: cfg.right_offset,
      aiOverlayOnLeft: Boolean(latest?.aiOverlayOnLeft),
      aiOverlayOnRight: Boolean(latest?.aiOverlayOnRight),
      aiOverlayBounds,
    });
  }

  function present() {
    const layout = placement();
    if (!layout || !ready || !panel || panel.isDestroyed()) {
      if (!layout && panel?.isVisible()) hide();
      return;
    }
    lastLayout = layout;
    const bounds = {
      x: layout.x,
      y: layout.y,
      width: layout.width,
      height: layout.height,
    };
    const current = panel.getBounds();
    if (Object.keys(bounds).some((k) => current[k] !== bounds[k])) {
      panel.setBounds(bounds);
    }
    panel.webContents.send('hs:tracker-data', { ...latest, layout });
    if (!panel.isVisible()) {
      ensureOverlayLevel(panel);
      panel.showInactive();
      ensureOverlayLevel(panel);
      if (typeof panel.moveTop === 'function') panel.moveTop();
    } else if (hostPlatform === 'win32') {
      panel.setAlwaysOnTop(true, 'screen-saver');
    }

    if (!cursorTimer && typeof screen?.getCursorScreenPoint === 'function') {
      cursorTimer = setInterval(pollHoverCursor, 55);
      cursorTimer.unref?.();
    }

    if (!latest?.automationActive && Array.isArray(dragRects) && dragRects.length > 0) {
      hitTestDragHandles();
      if (!pointerTimer) pointerTimer = setInterval(hitTestDragHandles, 32);
    } else {
      if (pointerTimer) {
        clearInterval(pointerTimer);
        pointerTimer = null;
      }
      if (interactive) setPassthrough(true);
    }
  }

  function create(targetPathOrUrl) {
    ready = false;
    dragRects = [];
    const win = new BrowserWindow({
      title: 'HPC · 记牌器',
      width: 1280,
      height: 720,
      show: false,
      frame: false,
      transparent: true,
      backgroundColor: '#00000000',
      focusable: false,
      skipTaskbar: true,
      resizable: false,
      acceptFirstMouse: true,
      maximizable: false,
      minimizable: false,
      fullscreenable: false,
      ...(hostPlatform === 'darwin' ? { type: 'panel' } : {}),
      webPreferences: {
        preload: path.join(__dirname, 'preload.cjs'),
        additionalArguments: ['--hs-tracker-overlay'],
        contextIsolation: true,
        nodeIntegration: false,
        backgroundThrottling: false,
      },
    });
    panel = win;
    win.setIgnoreMouseEvents(true, { forward: true });
    ensureOverlayLevel(win);
    win.on('closed', () => {
      if (panel !== win) return;
      panel = null;
      hide();
    });
    win.webContents.on('render-process-gone', () => win.destroy());
    const loadPromise = /^https?:\/\//i.test(String(targetPathOrUrl || ''))
      ? win.loadURL(targetPathOrUrl)
      : win.loadFile(targetPathOrUrl);
    loadPromise.catch((err) => {
      console.error('记牌器浮窗加载失败', err);
      if (!win.isDestroyed()) win.destroy();
    });
  }

  function onUpdate(event, data) {
    if (event.sender !== main.webContents) return;
    const indexHtmlPath = getOverlayIndexPath();
    if (!indexHtmlPath || !data?.window || !data?.snapshot?.in_game || !data?.config?.enabled) {
      if (latest || panel) hide();
      return;
    }
    latest = data;
    clearTimeout(expiry);
    expiry = setTimeout(hide, 35000);
    expiry.unref?.();
    if (!panel || panel.isDestroyed()) create(indexHtmlPath);
    if (ready && panel && !panel.isDestroyed()) present();
  }

  function onReady(event) {
    if (event.sender !== panel?.webContents) return;
    ready = true;
    if (latest) present();
  }

  function onDragRects(event, rects) {
    if (event.sender !== panel?.webContents) return;
    dragRects = Array.isArray(rects) ? rects : [];
    if (!latest?.automationActive && dragRects.length > 0) {
      if (!pointerTimer) pointerTimer = setInterval(hitTestDragHandles, 32);
      hitTestDragHandles();
    } else {
      if (pointerTimer) {
        clearInterval(pointerTimer);
        pointerTimer = null;
      }
      if (interactive) setPassthrough(true);
    }
  }

  function onOffsetCommit(event, payload) {
    if (event.sender !== panel?.webContents) return;
    if (main && !main.isDestroyed() && payload && typeof payload === 'object') {
      main.webContents.send('hs:tracker-offset-committed', payload);
    }
  }

  ipcMain.on('hs:tracker-update', onUpdate);
  ipcMain.on('hs:tracker-ready', onReady);
  ipcMain.on('hs:tracker-drag-rects', onDragRects);
  ipcMain.on('hs:tracker-offset-commit', onOffsetCommit);
  main.webContents.on('did-start-loading', destroy);
  main.webContents.on('render-process-gone', destroy);
  main.once('closed', () => {
    destroy();
    ipcMain.off('hs:tracker-update', onUpdate);
    ipcMain.off('hs:tracker-ready', onReady);
    ipcMain.off('hs:tracker-drag-rects', onDragRects);
    ipcMain.off('hs:tracker-offset-commit', onOffsetCommit);
  });

  return {
    refreshLayout: () => {
      if (latest && ready && panel && !panel.isDestroyed()) {
        present();
      }
    },
  };
}

module.exports = {
  bindTrackerOverlay,
  computeTrackerOverlayLayout,
};
