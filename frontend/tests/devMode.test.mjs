import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import path from 'node:path';
import test from 'node:test';

const require = createRequire(import.meta.url);
const devMode = require('../../desktop/dev-mode.cjs');
const REPO_ROOT = path.resolve(
  path.dirname(new URL(import.meta.url).pathname.replace(/^\/([A-Za-z]:)/, '$1')),
  '../..'
);

test('resolveDevServerUrl accepts only localhost/127.0.0.1 HTTP origins from CLI or env', () => {
  assert.equal(
    devMode.resolveDevServerUrl({ HEARTHPILOT_DEV_URL: 'http://127.0.0.1:5173/' }, []),
    'http://127.0.0.1:5173'
  );
  assert.equal(
    devMode.resolveDevServerUrl({}, ['node', 'app', '--dev-url=http://localhost:5174/foo']),
    'http://localhost:5174'
  );
  assert.equal(devMode.resolveDevServerUrl({ HEARTHPILOT_DEV_URL: 'https://example.com' }, []), '');
  assert.equal(devMode.resolveDevServerUrl({ HEARTHPILOT_DEV_URL: 'file:///tmp/index.html' }, []), '');
});

test('resolveDevSourceRoot validates rpc_server.py and collectDevForwardArgs preserves UAC flags', () => {
  const root = devMode.resolveDevSourceRoot({ HEARTHPILOT_DEV_ROOT: REPO_ROOT }, []);
  assert.equal(root, REPO_ROOT);
  assert.equal(devMode.resolveDevSourceRoot({ HEARTHPILOT_DEV_ROOT: path.join(REPO_ROOT, 'frontend') }, []), '');

  const args = devMode.collectDevForwardArgs(
    {
      HEARTHPILOT_DEV_URL: 'http://127.0.0.1:5173',
      HEARTHPILOT_DEV_ROOT: REPO_ROOT,
      HEARTHPILOT_DEV_WATCH_PY: '1',
    },
    []
  );
  assert.deepEqual(args, [
    '--dev-url=http://127.0.0.1:5173',
    `--dev-root=${REPO_ROOT}`,
    '--dev-watch-py=1',
  ]);
});

test('applyDevPythonEnv prepends live repo source paths ahead of bundled PYTHONPATH without changing HPC_HOME', () => {
  const baseEnv = {
    HPC_HOME: 'C:\\Users\\demo\\runtime-workspace',
    PYTHONPATH: 'C:\\Users\\demo\\runtime-workspace\\desktop',
  };
  const next = devMode.applyDevPythonEnv(baseEnv, 'C:\\repo\\HearthPilot', 'win32');
  assert.equal(next.HPC_HOME, baseEnv.HPC_HOME);
  assert.equal(next.PYTHONDONTWRITEBYTECODE, '1');
  const parts = next.PYTHONPATH.split(';');
  assert.equal(parts[0], 'C:\\repo\\HearthPilot\\desktop');
  assert.ok(parts.includes('C:\\repo\\HearthPilot\\packages\\hpc-operator\\src'));
  assert.ok(parts.includes('C:\\repo\\HearthPilot\\packages\\hpc-strategies\\src'));
  assert.equal(parts[parts.length - 1], 'C:\\Users\\demo\\runtime-workspace\\desktop');
});

test('isWatchablePythonChange filters only live source .py files', () => {
  assert.equal(devMode.isWatchablePythonChange('arena.py'), true);
  assert.equal(devMode.isWatchablePythonChange('actuator\\arena_runner.py'), true);
  assert.equal(devMode.isWatchablePythonChange('__pycache__\\arena.cpython-312.pyc'), false);
  assert.equal(devMode.isWatchablePythonChange('vendor\\HearthPilot\\foo.py'), false);
  assert.equal(devMode.isWatchablePythonChange('ArenaCockpitPanel.tsx'), false);
});

test('createPythonReloader debounces saves, defers while busy, and supports manual reload', async () => {
  const listeners = [];
  let busy = true;
  let reloads = 0;
  const logs = [];

  const reloader = devMode.createPythonReloader({
    devRoot: REPO_ROOT,
    isBackendBusy: async () => busy,
    reloadBackend: async () => {
      reloads += 1;
    },
    onLog: (line) => logs.push(line),
    debounceMs: 20,
    watchFn: (_dir, _opts, cb) => {
      listeners.push(cb);
      return { close() {} };
    },
  });

  try {
    assert.ok(listeners.length >= 2);
    // While busy: save must NOT kill active match
    listeners[0]('change', 'arena.py');
    await new Promise((r) => setTimeout(r, 60));
    assert.equal(reloads, 0);
    assert.ok(logs.some((l) => l.includes('暂缓')));

    // When idle: burst of saves debounces into 1 reload
    busy = false;
    listeners[0]('change', 'arena.py');
    listeners[0]('change', 'settings.py');
    await new Promise((r) => setTimeout(r, 70));
    assert.equal(reloads, 1);

    // Manual trigger works immediately
    await reloader.triggerManualReload();
    assert.equal(reloads, 2);
  } finally {
    reloader.close();
  }
});
