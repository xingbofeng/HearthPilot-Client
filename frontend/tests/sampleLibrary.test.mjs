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

test('Sample & Hard-Case Library stdio RPC roundtrip: offline import, detail, AI prompt, handoff & redacted zip export', async (t) => {
  const py = findVenvPython(REPO_ROOT);
  if (!py) {
    t.skip('No .venv Python found');
    return;
  }
  const fixtureLog = path.join(REPO_ROOT, 'tests', 'fixtures', 'standard_cthun_druid_match.power.log');
  const tmpHome = fs.mkdtempSync(path.join(os.tmpdir(), 'hpc-samples-rpc-'));
  const tmpLib = path.join(tmpHome, 'sample_library');
  const bridge = new RpcBridge();

  try {
    const info = await bridge.start({
      projectRoot: REPO_ROOT,
      cmd: py,
      args: [path.join(REPO_ROOT, 'desktop', 'engine', 'rpc_server.py'), '--no-autostart'],
      env: {
        ...process.env,
        HPC_HOME: tmpHome,
        HPC_SAMPLE_LIBRARY_DIR: tmpLib,
        HPC_PROJECT_ROOT: REPO_ROOT,
        PYTHONUTF8: '1',
      },
      timeoutMs: 20000,
    });
    assert.equal(info.ready, true);

    // 1. Initial stats
    const statsRes = await bridge.request({ method: 'GET', path: '/api/samples/stats' });
    assert.equal(statsRes.status, 200);
    assert.equal(statsRes.data.ok, true);
    assert.equal(statsRes.data.stats.total_matches, 0);

    // 2. Import Power.log fixture
    const impRes = await bridge.request({
      method: 'POST',
      path: '/api/samples/import_power_log',
      body: { file_path: fixtureLog, max_games: 3 },
      timeoutMs: 20000,
    });
    assert.equal(impRes.status, 200);
    assert.equal(impRes.data.ok, true);
    assert.ok(impRes.data.imported_count >= 1);
    const matchId = impRes.data.imported_match_ids[0];
    assert.ok(matchId);

    // 3. Query list & detail
    const listRes = await bridge.request({ method: 'GET', path: '/api/samples' });
    assert.equal(listRes.status, 200);
    assert.ok(listRes.data.total >= 1);

    const detailRes = await bridge.request({
      method: 'GET',
      path: `/api/samples/detail?id=${encodeURIComponent(matchId)}`,
    });
    assert.equal(detailRes.status, 200);
    assert.equal(detailRes.data.sample.match_id, matchId);
    assert.ok(Array.isArray(detailRes.data.sample.steps));
    assert.ok(detailRes.data.sample.steps.length >= 1);

    // 4. Build redacted AI prompt & training handoff
    const promptRes = await bridge.request({
      method: 'POST',
      path: '/api/samples/ai_prompt',
      body: { match_id: matchId, template: 'lethal_and_order' },
    });
    assert.equal(promptRes.status, 200);
    assert.equal(promptRes.data.ok, true);
    assert.ok(promptRes.data.prompt.includes(matchId));

    const handoffRes = await bridge.request({
      method: 'GET',
      path: `/api/samples/handoff?id=${encodeURIComponent(matchId)}`,
    });
    assert.equal(handoffRes.status, 200);
    assert.equal(handoffRes.data.ok, true);

    // 5. Batch export redacted .zip
    const exportRes = await bridge.request({
      method: 'POST',
      path: '/api/samples/export',
      body: { match_ids: [matchId] },
    });
    assert.equal(exportRes.status, 200);
    assert.equal(exportRes.data.ok, true);
    assert.equal(exportRes.data.redaction_clean, true);
    assert.ok(fs.existsSync(exportRes.data.path));
  } finally {
    await bridge.stop({ timeoutMs: 4000 });
    fs.rmSync(tmpHome, { recursive: true, force: true });
  }
});
