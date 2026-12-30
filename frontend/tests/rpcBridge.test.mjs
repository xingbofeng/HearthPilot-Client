import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import test from 'node:test';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';

const require = createRequire(import.meta.url);
const __dirname = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(__dirname, '..', '..');
const { RpcBridge } = require(path.join(REPO_ROOT, 'desktop', 'rpc-bridge.cjs'));

function findVenvPython(root) {
  const candidates = process.platform === 'win32'
    ? [path.join(root, '.venv', 'Scripts', 'python.exe')]
    : [path.join(root, '.venv', 'bin', 'python'), path.join(root, '.venv', 'bin', 'python3')];
  for (const cand of candidates) {
    if (fs.existsSync(cand)) return cand;
  }
  return null;
}

test('RpcBridge spawns portless Python rpc_server.py and handles concurrent NDJSON calls', async (t) => {
  const py = findVenvPython(REPO_ROOT);
  if (!py) {
    t.skip('No .venv Python found');
    return;
  }
  const tmpHome = fs.mkdtempSync(path.join(os.tmpdir(), 'hpc-rpc-bridge-'));
  const bridge = new RpcBridge();
  try {
    const info = await bridge.start({
      projectRoot: REPO_ROOT,
      cmd: py,
      args: [path.join(REPO_ROOT, 'desktop', 'engine', 'rpc_server.py'), '--no-autostart'],
      env: {
        ...process.env,
        HPC_HOME: tmpHome,
        HPC_PROJECT_ROOT: REPO_ROOT,
        PYTHONUTF8: '1',
      },
      timeoutMs: 20000,
    });
    assert.equal(info.ready, true);
    assert.equal(bridge.isRunning(), true);
    assert.ok(info.pid > 0);

    const [verRes, pluginsRes, statusRes] = await Promise.all([
      bridge.request({ method: 'GET', path: '/api/version' }),
      bridge.request({ method: 'GET', path: '/api/plugins' }),
      bridge.request({ method: 'GET', path: '/api/status' }),
    ]);

    assert.equal(verRes.status, 200);
    assert.ok(verRes.data && verRes.data.version);

    assert.equal(pluginsRes.status, 200);
    assert.ok(Array.isArray(pluginsRes.data.builtin_rules));
    assert.ok(pluginsRes.data.builtin_rules.some((r) => r.key === 'rule:tempo'));
    assert.equal('mcp_hosting' in pluginsRes.data, false);

    assert.equal(statusRes.status, 200);
    assert.equal(statusRes.data.hotkey_label, 'Ctrl+Q');
  } finally {
    await bridge.stop({ timeoutMs: 4000 });
    fs.rmSync(tmpHome, { recursive: true, force: true });
  }
});

test('RpcBridge.stop immediately rejects pending in-flight requests with RPC_STOPPED instead of timing out', async () => {
  const bridge = new RpcBridge();
  // Simulate a running bridge with a slow in-flight request (long 30s timeout)
  const fakeChild = {
    pid: 0,
    exitCode: 0,
    stdin: {
      destroyed: false,
      writableEnded: false,
      writableFinished: false,
      writable: true,
      write(_chunk, _enc, cb) {
        if (cb) cb(null);
      },
      end() {
        this.writableEnded = true;
      },
    },
    once() {},
  };
  bridge.proc = fakeChild;
  bridge.ready = true;

  const inflight = bridge.request({ method: 'GET', path: '/api/status', timeoutMs: 30000 });
  const t0 = Date.now();
  await bridge.stop({ reason: '桌面引擎正在热重载', timeoutMs: 500 });
  await assert.rejects(inflight, (err) => {
    assert.equal(err.code, 'RPC_STOPPED');
    assert.match(err.message, /热重载/);
    return true;
  });
  assert.ok(Date.now() - t0 < 2000, 'stop() must reject pending RPCs promptly instead of waiting for request timeout');
});
