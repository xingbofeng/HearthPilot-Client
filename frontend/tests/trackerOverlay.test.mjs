import test from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';

const require = createRequire(import.meta.url);
const { bindTrackerOverlay, computeTrackerOverlayLayout } = require('../../desktop/tracker-overlay.cjs');

test('computeTrackerOverlayLayout places left/right panels inside macOS fullscreen margins', () => {
  const layout = computeTrackerOverlayLayout(
    { x: 0, y: 0, width: 1512, height: 982 },
    null,
    [],
    { win32: false, compact: false, scale: 1.0 }
  );
  assert.ok(layout);
  assert.equal(layout.x, 0);
  assert.equal(layout.width, 1512);
  assert.ok(layout.leftPanel.left >= 0 && layout.leftPanel.left < 40);
  assert.ok(layout.rightPanel.left + layout.rightPanel.width <= 1512);
  assert.equal(layout.discover.centers3.length, 3);
  assert.ok(layout.discover.centers3[0] < layout.discover.centers3[1]);
  assert.ok(layout.discover.centers3[1] < layout.discover.centers3[2]);
  assert.equal(layout.mulligan.centers4.length, 4);
});

test('computeTrackerOverlayLayout docks outside Windows windowed frame when space permits', () => {
  const client = { x: 400, y: 120, width: 1120, height: 630 };
  const frame = { x: 392, y: 90, width: 1136, height: 668 };
  const displays = [{ workArea: { x: 0, y: 0, width: 1920, height: 1040 } }];
  const layout = computeTrackerOverlayLayout(client, frame, displays, { win32: true, scale: 1.0 });
  assert.ok(layout);
  // Window expands outward to cover both outer docks
  assert.ok(layout.x < frame.x);
  assert.ok(layout.x + layout.width > frame.x + frame.width);
  // Discover slot centers remain accurately anchored to the game client center!
  const expectedMid = (client.x - layout.x) + client.width / 2;
  assert.ok(Math.abs(layout.discover.centers3[1] - expectedMid) <= 2);
});

test('computeTrackerOverlayLayout shifts left panel down when AI overlay occupies top-left', () => {
  const base = computeTrackerOverlayLayout(
    { x: 0, y: 0, width: 1440, height: 900 },
    null,
    [],
    { win32: false, aiOverlayOnLeft: false }
  );
  const shifted = computeTrackerOverlayLayout(
    { x: 0, y: 0, width: 1440, height: 900 },
    null,
    [],
    { win32: false, aiOverlayOnLeft: true }
  );
  assert.ok(shifted.leftPanel.top > base.leftPanel.top + 150);
  assert.equal(shifted.rightPanel.top, base.rightPanel.top);
});

test('computeTrackerOverlayLayout shifts right panel down when AI overlay docks right and never covers 4:3 stage / End Turn ROI', () => {
  // Full 1920x1080 client: 4:3 playable stage spans x = [240, 1680], End Turn button ROI is [1380, 1600]
  const layout = computeTrackerOverlayLayout(
    { x: 0, y: 0, width: 1920, height: 1080 },
    null,
    [],
    { win32: false, aiOverlayOnRight: true }
  );
  assert.ok(layout);
  // Left panel stays inside [0, 236], Right panel stays inside [1684, 1920] -> 0 overlap with [240, 1680] or End Turn [1380, 1600]!
  assert.ok(layout.leftPanel.left + layout.leftPanel.width <= 240);
  assert.ok(layout.rightPanel.left >= 1680);
  assert.ok(layout.rightPanel.top > 200);
});

test('computeTrackerOverlayLayout places panel 8px below live measured tall AI match overlay with zero overlap', () => {
  // Tall 460px AI match overlay on macOS left gutter (y: 8..468)
  const macLayout = computeTrackerOverlayLayout(
    { x: 0, y: 0, width: 1512, height: 982 },
    null,
    [],
    {
      win32: false,
      aiOverlayOnLeft: true,
      aiOverlayBounds: { x: 8, y: 8, width: 232, height: 460 },
    }
  );
  assert.ok(macLayout);
  assert.equal(macLayout.leftPanel.top, 468 + 8);
  assert.equal(macLayout.leftPanel.anchorBottom, true);
  assert.equal(macLayout.leftPanel.bottom, 8);
  assert.equal(macLayout.rightPanel.top, 8);
  assert.equal(macLayout.rightPanel.anchorBottom, false);

  // Windows default layout (matching macOS): AI overlay docks outside-left on top,
  // Opponent Tracker stacks 8px cleanly BELOW AI overlay in a single left column,
  // and Player Deck Tracker owns the full-height single RIGHT outer column!
  const client = { x: 300, y: 100, width: 1120, height: 630 };
  const frame = { x: 292, y: 70, width: 1136, height: 668 };
  const wideDisplays = [{ workArea: { x: 0, y: 0, width: 2560, height: 1400 } }];
  const aiLeftBox = { x: frame.x - 204 - 8, y: 108, width: 204, height: 320 };
  const winMacAligned = computeTrackerOverlayLayout(client, frame, wideDisplays, {
    win32: true,
    aiOverlayOnLeft: true,
    aiOverlayBounds: aiLeftBox,
  });
  assert.ok(winMacAligned);
  assert.equal(winMacAligned.leftDockedOutside, true);
  assert.equal(winMacAligned.rightDockedOutside, true);
  // Left column: AI overlay bottom in tracker coords is (108 + 320) - 100 = 328 -> Opponent Tracker starts at 336!
  assert.equal(winMacAligned.leftPanel.top, 336);
  assert.equal(winMacAligned.leftPanel.anchorBottom, true);
  // Right column: Player Deck Tracker sits flush outside right edge at full height (NEVER a 2nd horizontal column!)
  assert.equal(winMacAligned.rightPanel.top, 8);
  assert.equal(winMacAligned.rightPanel.anchorBottom, false);
  assert.equal(winMacAligned.x + winMacAligned.rightPanel.left, frame.x + frame.width + 8);

  // When AI overlay is explicitly on the right (HSBox dockRight=true), stack vertically below it (never 2 columns!)
  const aiRightBox = { x: frame.x + frame.width + 8, y: 108, width: 204, height: 320 };
  const winRightStacked = computeTrackerOverlayLayout(client, frame, wideDisplays, {
    win32: true,
    aiOverlayOnRight: true,
    aiOverlayBounds: aiRightBox,
  });
  assert.ok(winRightStacked);
  assert.equal(winRightStacked.rightPanel.top, 336);
  assert.equal(winRightStacked.x + winRightStacked.rightPanel.left, frame.x + frame.width + 8);
  assert.equal(winRightStacked.leftPanel.top, 8);
});

test('macOS tracker overlay destroys detached NSPanel on hide and recreates cleanly on Fullscreen Space', () => {
  const handlers = new Map();
  const created = [];
  const mainSender = { id: 'main-wc', on: () => {} };
  const main = {
    webContents: mainSender,
    once: () => {},
    isDestroyed: () => false,
  };

  class FakeBrowserWindow {
    constructor(opts) {
      this.opts = opts;
      this.destroyed = false;
      this.visible = false;
      this.bounds = { x: 0, y: 0, width: 1280, height: 720 };
      this.loadedUrl = '';
      this.loadedFile = '';
      this.sent = [];
      this.webContents = {
        id: `panel-${created.length}`,
        isDestroyed: () => this.destroyed,
        send: (ch, payload) => this.sent.push([ch, payload]),
        on: () => {},
      };
      created.push(this);
    }
    isDestroyed() { return this.destroyed; }
    isVisible() { return this.visible; }
    getBounds() { return { ...this.bounds }; }
    setBounds(b) { this.bounds = { ...b }; }
    getContentBounds() { return { ...this.bounds }; }
    setIgnoreMouseEvents() {}
    setVisibleOnAllWorkspaces() {}
    setAlwaysOnTop() {}
    showInactive() { this.visible = true; }
    moveTop() {}
    hide() { this.visible = false; }
    destroy() { this.destroyed = true; this.visible = false; }
    on() {}
    loadURL(u) { this.loadedUrl = u; return Promise.resolve(); }
    loadFile(f) { this.loadedFile = f; return Promise.resolve(); }
  }

  bindTrackerOverlay(main, () => 'http://127.0.0.1:5173', {
    platform: 'darwin',
    BrowserWindow: FakeBrowserWindow,
    ipcMain: {
      on: (ch, fn) => handlers.set(ch, fn),
      off: () => {},
    },
    screen: {
      getAllDisplays: () => [],
      getCursorScreenPoint: () => ({ x: 0, y: 0 }),
    },
  });

  const payload = {
    window: { x: 0, y: 33, width: 1512, height: 949 },
    snapshot: { in_game: true },
    config: { enabled: true },
  };

  // 1) First update in-game creates NSPanel #1 via dev server URL
  handlers.get('hs:tracker-update')({ sender: mainSender }, payload);
  assert.equal(created.length, 1);
  assert.equal(created[0].opts.type, 'panel');
  assert.equal(created[0].loadedUrl, 'http://127.0.0.1:5173');
  handlers.get('hs:tracker-ready')({ sender: created[0].webContents });
  assert.equal(created[0].isVisible(), true);

  // 2) Switching away from Hearthstone Space sends null -> MUST destroy NSPanel #1 on darwin!
  handlers.get('hs:tracker-update')({ sender: mainSender }, null);
  assert.equal(created[0].isDestroyed(), true);

  // 3) Switching back to Fullscreen Hearthstone creates a fresh Space-attached NSPanel #2!
  handlers.get('hs:tracker-update')({ sender: mainSender }, payload);
  assert.equal(created.length, 2);
  handlers.get('hs:tracker-ready')({ sender: created[1].webContents });
  assert.equal(created[1].isVisible(), true);
});

test('tracker overlay enables collapse button hit-testing while locked and enforces passthrough during automation', () => {
  const handlers = new Map();
  const created = [];
  let cursorPt = { x: 210, y: 18 };
  const mainSender = { id: 'main-wc', on: () => {} };
  const main = {
    webContents: mainSender,
    once: () => {},
    isDestroyed: () => false,
  };

  class FakeBrowserWindow {
    constructor(opts) {
      this.opts = opts;
      this.destroyed = false;
      this.visible = false;
      this.ignoreCalls = [];
      this.bounds = { x: 0, y: 0, width: 1512, height: 982 };
      this.sent = [];
      this.webContents = {
        id: `panel-${created.length}`,
        isDestroyed: () => this.destroyed,
        send: (ch, payload) => this.sent.push([ch, payload]),
        on: () => {},
      };
      created.push(this);
    }
    isDestroyed() { return this.destroyed; }
    isVisible() { return this.visible; }
    getBounds() { return { ...this.bounds }; }
    setBounds(b) { this.bounds = { ...b }; }
    getContentBounds() { return { ...this.bounds }; }
    setIgnoreMouseEvents(ignore, opts) { this.ignoreCalls.push([ignore, opts]); }
    setVisibleOnAllWorkspaces() {}
    setAlwaysOnTop() {}
    showInactive() { this.visible = true; }
    moveTop() {}
    hide() { this.visible = false; }
    destroy() { this.destroyed = true; this.visible = false; }
    on() {}
    loadURL() { return Promise.resolve(); }
    loadFile() { return Promise.resolve(); }
  }

  bindTrackerOverlay(main, () => 'http://127.0.0.1:5173', {
    platform: 'darwin',
    BrowserWindow: FakeBrowserWindow,
    ipcMain: {
      on: (ch, fn) => handlers.set(ch, fn),
      off: () => {},
    },
    screen: {
      getAllDisplays: () => [],
      getCursorScreenPoint: () => cursorPt,
    },
  });

  const basePayload = {
    window: { x: 0, y: 0, width: 1512, height: 982 },
    snapshot: { in_game: true },
    config: { enabled: true, unlocked: false },
    automationActive: false,
  };
  handlers.get('hs:tracker-update')({ sender: mainSender }, basePayload);
  const win = created[0];
  handlers.get('hs:tracker-ready')({ sender: win.webContents });

  // Register a 20x20 collapse button rect at (200..220, 10..30) even while unlocked=false
  handlers.get('hs:tracker-drag-rects')({ sender: win.webContents }, [
    { left: 200, top: 10, right: 220, bottom: 30, width: 20, height: 20 },
  ]);
  // Cursor is at (210, 18) -> inside collapse button -> interactive!
  assert.equal(win.ignoreCalls.at(-1)[0], false);

  // When automationActive turns true, overlay immediately forces click-through passthrough!
  handlers.get('hs:tracker-update')({ sender: mainSender }, { ...basePayload, automationActive: true });
  assert.equal(win.ignoreCalls.at(-1)[0], true);

  // Cleanup timers on hide
  handlers.get('hs:tracker-update')({ sender: mainSender }, null);
});
