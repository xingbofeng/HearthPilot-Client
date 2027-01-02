const path = require('path');

const WINDOW_GAP = 8;
const SIDE_WIDTH = 204;
const COMPACT_WIDTH = 174;

function arenaOverlayLayout(client, phase, options = {}) {
  if (client.width < 480 || client.height < 300) return null;
  // Hearthstone letterboxes vertically to 16:9 on taller 16:10 displays (e.g. MacBook Retina),
  // and anchors the 3-choice draft tray inside the centered 4:3 stage of that active viewport.
  const contentH = Math.min(client.height, Math.round((client.width * 9) / 16));
  const contentTop = Math.round((client.height - contentH) * 0.5);
  const stageW = contentH * (4 / 3);
  const stageLeft = (client.width - stageW) * 0.5;

  const isHero = phase === 'HERO_PICK';
  const isLegendary = phase === 'LEGENDARY_PACKAGE_PICK';
  // On Windows, NetEase HSBox renders its own `强度 | 选择率` plaque right underneath the 3 cards
  // (y≈55%..62%). Placing our 3 score plaques in the open band ABOVE the cards avoids all overlap.
  const aboveCards = Boolean(options.aboveCards);
  const proportion = aboveCards
    ? (isHero ? 0.115 : isLegendary ? 0.08 : 0.085)
    : (isHero ? 0.525 : isLegendary ? 0.555 : 0.54);
  const offset = Math.min(
    Math.round(contentTop + contentH * proportion),
    client.height - 96,
  );

  // Calibrated to live macOS 16:10 and Windows 16:9 Hearthstone draft trays:
  // Hero portraits sit slightly wider apart than the 3 cards.
  const ratios = isHero ? [0.168, 0.382, 0.596] : [0.186, 0.384, 0.582];
  const slotCenters = ratios.map((r) => Math.round(stageLeft + stageW * r));
  const plaqueWidth = Math.round(Math.min(184, Math.max(128, stageW * 0.182)));

  return {
    x: client.x,
    y: client.y + offset,
    width: client.width,
    maxHeight: client.height - offset,
    slotCenters,
    plaqueWidth,
  };
}

function windowsOverlayLayout(client, frame, gameDisplay, displays, dockRight) {
  const bottom = rect => rect.y + rect.height;
  const right = rect => rect.x + rect.width;
  const gameScreen = gameDisplay.bounds;
  const fullscreen = [
    client.x - gameScreen.x,
    client.y - gameScreen.y,
    right(client) - right(gameScreen),
    bottom(client) - bottom(gameScreen),
  ].every(distance => Math.abs(distance) <= 2);

  if (!fullscreen) {
    // Match macOS layout: when `dockRight` is false (HearthPilot / LLM / Coding Agent / Rules),
    // anchor the AI overlay strictly on the LEFT (outside-left preferred, falling back to inside
    // top-left rather than jumping right) so the RIGHT outer edge stays exclusively dedicated to
    // the Player Deck Tracker with zero two-column clutter. Only prefer right when `dockRight`
    // is explicitly requested (e.g. NetEase HSBox mode).
    const sideOrder = dockRight ? ['right', 'left'] : ['left'];
    for (const side of sideOrder) {
      for (const width of [SIDE_WIDTH, COMPACT_WIDTH]) {
        const compact = width === COMPACT_WIDTH;
        const minHeight = compact ? 116 : 240;
        const adjacentX = side === 'right' ? right(frame) + WINDOW_GAP : frame.x - width - WINDOW_GAP;
        let nearest = null;
        for (const { workArea } of displays) {
          const leftEdge = workArea.x + WINDOW_GAP;
          const rightEdge = right(workArea) - WINDOW_GAP;
          const topEdge = workArea.y + WINDOW_GAP;
          const bottomEdge = bottom(workArea) - WINDOW_GAP;
          if (client.y >= bottomEdge || bottom(client) <= topEdge || bottomEdge - topEdge < minHeight) continue;
          const x = side === 'right' ? Math.max(adjacentX, leftEdge) : Math.min(adjacentX, rightEdge - width);
          if (x < leftEdge || x + width > rightEdge) continue;
          // Ensure an outer-docked panel truly stays outside the game frame on its intended side
          if (side === 'left' && x + width > frame.x - WINDOW_GAP + 1) continue;
          if (side === 'right' && x < right(frame) + WINDOW_GAP - 1) continue;
          const y = Math.max(topEdge, Math.min(client.y + WINDOW_GAP, bottomEdge - minHeight));
          if (!nearest || Math.abs(x - adjacentX) < Math.abs(nearest.x - adjacentX)) {
            nearest = { x, y, width, maxHeight: bottomEdge - y, compact };
          }
        }
        if (nearest) return nearest;
      }
    }
  }

  const visibleScreen = fullscreen ? gameScreen : gameDisplay.workArea;
  const left = Math.max(client.x, visibleScreen.x) + WINDOW_GAP;
  const rightEdge = Math.min(right(client), right(visibleScreen)) - WINDOW_GAP;
  const y = Math.max(client.y, visibleScreen.y) + WINDOW_GAP;
  const maxHeight = Math.min(bottom(client), bottom(visibleScreen)) - y - WINDOW_GAP;
  if (rightEdge - left < COMPACT_WIDTH || maxHeight < 80) return null;
  return { x: dockRight ? rightEdge - COMPACT_WIDTH : left, y, width: COMPACT_WIDTH, maxHeight, compact: true };
}

function darwinSidebarLayout(rect, dockRight = false) {
  const inset = Math.round(Math.min(8, rect.width * 0.006));
  const scale = Math.min(rect.height / 1080, rect.width / 1440);
  const logicalOriginX = (rect.width - 1920 * scale) * 0.5;
  const safeRight = Math.floor(logicalOriginX + 365 * scale) - 6;
  const maxSafeWidth = Math.max(212, safeRight - inset);
  const width = Math.round(Math.min(maxSafeWidth, Math.max(216, Math.min(244, rect.width * 0.16))));
  const x = dockRight
    ? Math.round(rect.x + rect.width - width - inset)
    : Math.round(rect.x) + inset;
  return {
    x,
    y: Math.round(rect.y) + inset,
    width,
    maxHeight: Math.round(rect.height) - 2 * inset,
    compact: false,
  };
}

function arenaSidebarLayout(rect, options = {}) {
  const dockRight = Boolean(options.dockRight);
  const win32 = Boolean(options.win32);
  if (win32) {
    const compact = rect.width < 1180;
    const width = compact ? COMPACT_WIDTH : SIDE_WIDTH;
    const left = dockRight ? Math.max(WINDOW_GAP, rect.width - width - WINDOW_GAP) : WINDOW_GAP;
    return {
      left,
      top: WINDOW_GAP,
      width,
      maxHeight: Math.max(80, rect.height - 2 * WINDOW_GAP),
      compact,
    };
  }
  const side = darwinSidebarLayout(rect, dockRight);
  return {
    left: side.x - Math.round(rect.x),
    top: side.y - Math.round(rect.y),
    width: side.width,
    maxHeight: side.maxHeight,
    compact: false,
  };
}

function windowsArenaOverlayLayout(client, frame, gameDisplay, displays, dockRight, phase, hasCards = true) {
  const scores = arenaOverlayLayout(client, phase, { aboveCards: true });
  if (!scores) return null;
  // 与天梯保持完全一致：Windows 窗口化下优先把侧边栏停靠在炉石外框外侧（右侧优先，其次左侧），
  // 全屏或外侧放不下时自动回退到窗口内侧。
  const side = windowsOverlayLayout(client, frame, gameDisplay, displays, dockRight);
  if (!side) {
    const fallback = arenaSidebarLayout(client, { win32: true, dockRight });
    return {
      x: client.x,
      y: client.y,
      width: client.width,
      maxHeight: client.height,
      sidebarOnly: false,
      draftOffset: scores.y - client.y,
      draftLayout: {
        top: scores.y - client.y,
        slotCenters: scores.slotCenters,
        plaqueWidth: scores.plaqueWidth,
      },
      sidebar: fallback,
      compact: fallback.compact,
    };
  }
  const isActiveDraftPhase = ['HERO_PICK', 'LEGENDARY_PACKAGE_PICK', 'CARD_PICK', 'REDRAFT_PICK'].includes(phase);
  // Keep overlay window bounds steady across card-to-card transitions during active drafting so
  // Windows DWM never flashes/resizes the sidebar back and forth on every single pick.
  if (!hasCards && !isActiveDraftPhase) {
    return {
      x: side.x,
      y: side.y,
      width: side.width,
      maxHeight: side.maxHeight,
      sidebarOnly: true,
      draftOffset: scores.y - side.y,
      draftLayout: {
        top: scores.y - side.y,
        slotCenters: scores.slotCenters.map((cx) => Math.round(cx + (client.x - side.x))),
        plaqueWidth: scores.plaqueWidth,
      },
      sidebar: {
        left: 0,
        top: 0,
        width: side.width,
        maxHeight: side.maxHeight,
        compact: side.compact,
      },
      compact: side.compact,
    };
  }
  const winX = Math.min(client.x, side.x);
  const winY = Math.min(client.y, side.y);
  const winRight = Math.max(client.x + client.width, side.x + side.width);
  const winBottom = Math.max(client.y + client.height, side.y + side.maxHeight);
  return {
    x: winX,
    y: winY,
    width: Math.round(winRight - winX),
    maxHeight: Math.round(winBottom - winY),
    sidebarOnly: false,
    draftOffset: Math.round(scores.y - winY),
    draftLayout: {
      top: Math.round(scores.y - winY),
      slotCenters: scores.slotCenters.map((cx) => Math.round(cx + (client.x - winX))),
      plaqueWidth: scores.plaqueWidth,
    },
    sidebar: {
      left: Math.round(side.x - winX),
      top: Math.round(side.y - winY),
      width: side.width,
      maxHeight: side.maxHeight,
      compact: side.compact,
    },
    compact: side.compact,
  };
}

function bindMatchOverlay(main, getOverlayIndexPath, options = {}) {
  const { BrowserWindow, ipcMain, screen } = require('electron');
  let panel = null;
  let latest = null;
  let ready = false;
  let height = 0;
  let interactiveRects = [];
  let pointerTimer = null;
  let interactive = false;
  let expiry = null;
  let activeSidebarBounds = null;

  function notifySidebarBounds(nextBounds) {
    const prev = activeSidebarBounds;
    const changed =
      Boolean(prev) !== Boolean(nextBounds) ||
      (prev &&
        nextBounds &&
        (prev.x !== nextBounds.x ||
          prev.y !== nextBounds.y ||
          prev.width !== nextBounds.width ||
          prev.height !== nextBounds.height ||
          prev.dockRight !== nextBounds.dockRight));
    activeSidebarBounds = nextBounds;
    if (changed && typeof options.onBoundsChange === 'function') {
      options.onBoundsChange(nextBounds);
    }
  }

  // A transparent Electron window still consumes clicks. Only the physical
  // rectangles of interactive buttons (stop + control handoff) should receive them.
  function hitTest() {
    if (!panel || panel.isDestroyed()) return;
    const cursor = screen.getCursorScreenPoint();
    const { x: left, y: top } = panel.getContentBounds();
    const x = cursor.x - left;
    const y = cursor.y - top;
    const pad = 4;
    const overButton = interactiveRects.some(
      (r) =>
        r &&
        x >= r.left - pad &&
        x <= r.right + pad &&
        y >= r.top - pad &&
        y <= r.bottom + pad
    );
    if (interactive !== overButton) {
      if (overButton) {
        panel.setIgnoreMouseEvents(false);
      } else {
        panel.setIgnoreMouseEvents(true, { forward: true });
      }
      interactive = overButton;
    }
  }

  function ensureOverlayLevel(win) {
    if (!win || win.isDestroyed()) return;
    if (process.platform === 'darwin') {
      win.setVisibleOnAllWorkspaces(true, { visibleOnFullScreen: true, skipTransformProcessType: true });
      win.setAlwaysOnTop(true, 'screen-saver', 1);
    } else {
      win.setAlwaysOnTop(true, 'screen-saver');
    }
  }

  function hide() {
    clearTimeout(expiry);
    clearInterval(pointerTimer);
    pointerTimer = null;
    latest = null;
    interactive = false;
    interactiveRects = [];
    notifySidebarBounds(null);
    if (panel && !panel.isDestroyed()) {
      panel.setIgnoreMouseEvents(true, { forward: true });
      if (process.platform === 'darwin') {
        // macOS NSPanel detached via hide() often strands on the Desktop Space and
        // fails to re-attach over Fullscreen Hearthstone on subsequent showInactive().
        // Destroying on hide guarantees a fresh Space-attached panel on next show.
        const old = panel;
        panel = null;
        ready = false;
        height = 0;
        old.destroy();
      } else {
        if (ready && !panel.webContents.isDestroyed()) {
          panel.webContents.send('hs:match-data', null);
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
    const win32 = process.platform === 'win32';
    const rect = win32 ? screen.screenToDipRect(null, rawRect) : rawRect;
    if (!rect || rect.width < 320 || rect.height < 240) return null;
    const dockRight = Boolean(latest?.dockRight);
    if (latest.kind === 'arena') {
      if (win32) {
        const frame = game.frame ? screen.screenToDipRect(null, game.frame) : rect;
        const hasCards = Array.isArray(latest.cards) && latest.cards.length > 0;
        return windowsArenaOverlayLayout(
          rect,
          frame,
          screen.getDisplayMatching(rect),
          screen.getAllDisplays(),
          dockRight,
          latest.phase,
          hasCards,
        );
      }
      const scores = arenaOverlayLayout(rect, latest.phase);
      if (!scores) return null;
      const sidebar = arenaSidebarLayout(rect, { win32: false, dockRight });
      return {
        ...rect,
        maxHeight: rect.height,
        sidebarOnly: false,
        draftOffset: scores.y - rect.y,
        draftLayout: {
          top: scores.y - rect.y,
          slotCenters: scores.slotCenters,
          plaqueWidth: scores.plaqueWidth,
        },
        sidebar,
        compact: sidebar.compact,
      };
    }
    if (win32) {
      const frame = game.frame ? screen.screenToDipRect(null, game.frame) : rect;
      return windowsOverlayLayout(rect, frame, screen.getDisplayMatching(rect), screen.getAllDisplays(), dockRight);
    }
    return darwinSidebarLayout(rect, dockRight);
  }

  function position(layout = placement()) {
    if (!layout || !height || !ready || !panel || panel.isDestroyed()) return;
    const bounds = {
      x: Math.round(layout.x),
      y: Math.round(layout.y),
      width: layout.width,
      height: latest.kind === 'arena' && !layout.sidebarOnly
        ? layout.maxHeight
        : Math.max(80, Math.min(Math.round(height), Math.floor(layout.maxHeight))),
    };
    const current = panel.getBounds();
    if (current.width !== bounds.width) {
      interactiveRects = [];
      if (interactive) {
        panel.setIgnoreMouseEvents(true, { forward: true });
        interactive = false;
      }
    }
    if (Object.keys(bounds).some(key => current[key] !== bounds[key])) panel.setBounds(bounds);
    if (!panel.isVisible()) {
      ensureOverlayLevel(panel);
      panel.showInactive();
      ensureOverlayLevel(panel);
      if (typeof panel.moveTop === 'function') panel.moveTop();
    } else if (process.platform === 'win32') {
      panel.setAlwaysOnTop(true, 'screen-saver');
    }
    const dockRight = Boolean(latest?.dockRight);
    if (latest.kind === 'arena' && layout.sidebar) {
      notifySidebarBounds({
        x: Math.round(bounds.x + layout.sidebar.left),
        y: Math.round(bounds.y + layout.sidebar.top),
        width: Math.round(layout.sidebar.width),
        height: Math.max(80, Math.min(Math.round(height || layout.sidebar.maxHeight), Math.round(layout.sidebar.maxHeight))),
        dockRight,
      });
    } else {
      notifySidebarBounds({
        x: bounds.x,
        y: bounds.y,
        width: bounds.width,
        height: bounds.height,
        dockRight,
      });
    }
    if (interactiveRects.length > 0 && latest.automatic) {
      hitTest();
      if (!pointerTimer) {
        pointerTimer = setInterval(hitTest, 32);
      }
    } else if (pointerTimer) {
      clearInterval(pointerTimer);
      pointerTimer = null;
      if (interactive) {
        panel.setIgnoreMouseEvents(true, { forward: true });
        interactive = false;
      }
    }
  }

  function present() {
    const layout = placement();
    if (!layout) {
      if (panel?.isVisible()) hide();
      return;
    }
    const data = latest.kind === 'arena'
      ? {
          ...latest,
          draftOffset: layout.draftOffset,
          draftLayout: layout.draftLayout,
          sidebar: layout.sidebar,
          compact: layout.compact,
        }
      : process.platform === 'win32' ? { ...latest, compact: layout.compact } : latest;
    panel.webContents.send('hs:match-data', data);
    position(layout);
  }

  function create(targetPathOrUrl) {
    ready = false;
    height = 0;
    interactiveRects = [];
    const win = new BrowserWindow({
      title: 'HPC · 对局',
      width: process.platform === 'win32' ? SIDE_WIDTH : 370,
      height: 500, show: false, frame: false,
      transparent: true, backgroundColor: '#00000000',
      focusable: false, skipTaskbar: true, resizable: false,
      acceptFirstMouse: true,
      maximizable: false, minimizable: false, fullscreenable: false,
      ...(process.platform === 'darwin' ? { type: 'panel' } : {}),
      webPreferences: {
        preload: path.join(__dirname, 'preload.cjs'),
        additionalArguments: ['--hs-match-overlay'],
        contextIsolation: true, nodeIntegration: false, backgroundThrottling: false,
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
    loadPromise.catch(err => {
      console.error('对局浮窗加载失败', err);
      if (!win.isDestroyed()) win.destroy();
    });
  }

  function update(event, data) {
    if (event.sender !== main.webContents) return;
    const indexHtmlPath = getOverlayIndexPath();
    if (!indexHtmlPath || !data?.window) {
      if (latest || panel) hide();
      return;
    }
    if (latest && latest.id !== data.id) {
      interactiveRects = [];
      if (pointerTimer) {
        clearInterval(pointerTimer);
        pointerTimer = null;
      }
      if (interactive && panel && !panel.isDestroyed()) {
        panel.setIgnoreMouseEvents(true, { forward: true });
        interactive = false;
      }
    }
    latest = data;
    clearTimeout(expiry);
    expiry = setTimeout(hide, 35000);
    if (!panel || panel.isDestroyed()) create(indexHtmlPath);
    if (ready && panel && !panel.isDestroyed()) {
      present();
    }
  }

  function onReady(event) {
    if (event.sender !== panel?.webContents) return;
    ready = true;
    if (latest) present();
  }

  function onLayout(event, measuredHeight, buttons, viewportWidth) {
    if (event.sender !== panel?.webContents) return;
    height = measuredHeight;
    if (viewportWidth === panel.getContentBounds().width) {
      interactiveRects = Array.isArray(buttons) ? buttons.filter(Boolean) : buttons ? [buttons] : [];
    } else {
      interactiveRects = [];
    }
    position();
  }

  ipcMain.on('hs:match-update', update);
  ipcMain.on('hs:match-ready', onReady);
  ipcMain.on('hs:match-layout', onLayout);
  main.webContents.on('did-start-loading', destroy);
  main.webContents.on('render-process-gone', destroy);
  main.once('closed', () => {
    destroy();
    ipcMain.off('hs:match-update', update);
    ipcMain.off('hs:match-ready', onReady);
    ipcMain.off('hs:match-layout', onLayout);
  });

  return {
    getActiveSidebarBounds: () => activeSidebarBounds,
  };
}

module.exports = {
  bindMatchOverlay,
  windowsOverlayLayout,
  windowsArenaOverlayLayout,
  arenaOverlayLayout,
  darwinSidebarLayout,
  arenaSidebarLayout,
};
