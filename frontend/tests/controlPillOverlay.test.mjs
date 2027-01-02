import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { createRequire } from 'node:module';

const require = createRequire(import.meta.url);
const {
  computeControlPillBounds,
  normalizeElectronAccelerator,
} = require('../../desktop/control-pill-overlay.cjs');

const repoRoot = path.resolve(import.meta.dirname, '..', '..');

test('computeControlPillBounds defaults to top-center clearing menu bar workArea', () => {
  const workArea = { x: 0, y: 38, width: 1512, height: 944 };
  const bounds = computeControlPillBounds(workArea, { width: 420, height: 48 }, null);
  assert.equal(bounds.width, 420);
  assert.equal(bounds.height, 48);
  assert.equal(bounds.x, Math.round((1512 - 420) / 2));
  assert.equal(bounds.y, 38 + 8);
});

test('computeControlPillBounds clamps saved positions inside multi-monitor workArea', () => {
  const workArea = { x: 1920, y: 0, width: 2560, height: 1400 };
  const clampedRight = computeControlPillBounds(workArea, { width: 400, height: 48 }, { x: 9999, y: 9999 });
  assert.equal(clampedRight.x, 1920 + 2560 - 400 - 8);
  assert.equal(clampedRight.y, 1400 - 48 - 8);

  const clampedLeft = computeControlPillBounds(workArea, { width: 400, height: 48 }, { x: -500, y: -50 });
  assert.equal(clampedLeft.x, 1920 + 8);
  assert.equal(clampedLeft.y, 4);
});

test('normalizeElectronAccelerator maps cross-platform modifier aliases cleanly', () => {
  assert.equal(normalizeElectronAccelerator('Alt+R'), 'Alt+R');
  assert.equal(normalizeElectronAccelerator('Option + r'), 'Alt+R');
  assert.equal(normalizeElectronAccelerator('Cmd+Shift+r'), 'Command+Shift+R');
  assert.equal(normalizeElectronAccelerator('Ctrl+Space'), 'Control+Space');
  assert.equal(normalizeElectronAccelerator(''), '');
});

test('ControlPillOverlay and MatchOverlay wire handoff controls and accessibility safely', () => {
  const pillSrc = fs.readFileSync(
    path.join(repoRoot, 'frontend/src/components/ControlPillOverlay.tsx'),
    'utf8',
  );
  const pillCss = fs.readFileSync(
    path.join(repoRoot, 'frontend/src/components/controlPillOverlay.css'),
    'utf8',
  );
  const matchSrc = fs.readFileSync(
    path.join(repoRoot, 'frontend/src/components/MatchOverlay.tsx'),
    'utf8',
  );
  const humanSrc = fs.readFileSync(
    path.join(repoRoot, 'frontend/src/components/HumanizationPanel.tsx'),
    'utf8',
  );

  // Pill renders clear states (AI 评测中 / 手动接管中 / 已锁定手动 / 烧绳提醒 / 对方回合) with one-click lock/unlock
  assert.match(pillSrc, /st === 'ai_executing'/);
  assert.match(pillSrc, /st === 'user_yield'/);
  assert.match(pillSrc, /st === 'manual_locked'/);
  assert.match(pillSrc, /st === 'rope_alert'/);
  assert.match(pillSrc, /AI 评测中/);
  assert.match(pillSrc, /手动接管中/);
  assert.match(pillSrc, /已锁定手动/);
  assert.match(pillSrc, /解锁继续/);
  assert.match(pillSrc, /继续评测/);
  assert.match(pillSrc, /sendHandoff\('lock'\)/);
  assert.match(pillSrc, /sendHandoff\('unlock'\)/);
  assert.match(pillSrc, /aria-pressed/);
  assert.doesNotMatch(pillSrc, /turn_locked/);
  assert.doesNotMatch(pillSrc, /锁本回合/);
  assert.match(pillSrc, /cp-drag-handle/);
  assert.match(pillSrc, /setPointerCapture/);
  assert.match(pillCss, /prefers-reduced-motion: no-preference/);
  assert.match(pillCss, /-webkit-user-select: none/);

  // MatchOverlay exposes control bar with synced one-click lock/unlock and measures all buttons for click-through hit-testing
  assert.match(matchSrc, /HudControlBar/);
  assert.match(matchSrc, /AI 评测中/);
  assert.match(matchSrc, /手动接管中/);
  assert.match(matchSrc, /已锁定手动/);
  assert.match(matchSrc, /解锁继续/);
  assert.match(matchSrc, /继续评测/);
  assert.match(matchSrc, /trigger\('lock'\)/);
  assert.match(matchSrc, /trigger\('unlock'\)/);
  assert.doesNotMatch(matchSrc, /turn_locked/);
  assert.doesNotMatch(matchSrc, /锁本回合/);
  assert.match(matchSrc, /querySelectorAll\('button'\)/);
  assert.match(matchSrc, /controlHandoff/);

  // Settings UI includes user-priority section (enabled by default, no Beta tag, no lock toggle) and avoids non-compliant wording
  assert.match(humanSrc, /用户优先与防抢鼠礼让/);
  assert.match(humanSrc, /enabled:\s*true/);
  assert.doesNotMatch(humanSrc, />\s*Beta\s*</);
  assert.doesNotMatch(humanSrc, /lock_on_manual_play/);
  assert.match(humanSrc, /saveUserPriority/);
  assert.match(humanSrc, /ParaDesk/);
  assert.doesNotMatch(humanSrc, /挂机/);
  assert.doesNotMatch(pillSrc, /挂机/);

  // Electron build manifest includes control-pill-overlay.cjs for packaged macOS & Windows apps
  const desktopPkg = JSON.parse(
    fs.readFileSync(path.join(repoRoot, 'desktop/package.json'), 'utf8'),
  );
  assert.ok(
    Array.isArray(desktopPkg.build?.files) &&
      desktopPkg.build.files.includes('control-pill-overlay.cjs'),
    'desktop/package.json build.files must include control-pill-overlay.cjs',
  );
});
