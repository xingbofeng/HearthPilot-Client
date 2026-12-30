const fs = require('fs');
const path = require('path');

const DEV_PYTHON_PACKAGES = ['protocol', 'operator', 'strategies', 'sim-pilot'];

function readCliArg(argv, prefix) {
  if (!Array.isArray(argv)) return '';
  for (const arg of argv) {
    if (typeof arg === 'string' && arg.startsWith(prefix)) {
      return arg.slice(prefix.length).trim();
    }
  }
  return '';
}

function resolveDevServerUrl(env = process.env, argv = process.argv) {
  const raw = readCliArg(argv, '--dev-url=') || String((env && env.HEARTHPILOT_DEV_URL) || '').trim();
  if (!raw) return '';
  try {
    const u = new URL(raw);
    if (u.protocol !== 'http:') return '';
    const host = u.hostname.toLowerCase();
    if (host !== '127.0.0.1' && host !== 'localhost') return '';
    return u.origin;
  } catch {
    return '';
  }
}

function resolveDevSourceRoot(env = process.env, argv = process.argv, existsSync = fs.existsSync) {
  const raw = readCliArg(argv, '--dev-root=') || String((env && env.HEARTHPILOT_DEV_ROOT) || '').trim();
  if (!raw) return '';
  try {
    const resolved = path.resolve(raw);
    const rpcEntry = path.join(resolved, 'desktop', 'engine', 'rpc_server.py');
    if (!existsSync(rpcEntry)) return '';
    return resolved;
  } catch {
    return '';
  }
}

function isDevPythonWatchEnabled(env = process.env, argv = process.argv) {
  const cli = readCliArg(argv, '--dev-watch-py=');
  if (cli) return cli !== '0' && cli.toLowerCase() !== 'false';
  const raw = String((env && env.HEARTHPILOT_DEV_WATCH_PY) || '').trim().toLowerCase();
  if (!raw) return true;
  return raw !== '0' && raw !== 'false';
}

function collectDevForwardArgs(env = process.env, argv = process.argv, existsSync = fs.existsSync) {
  const out = [];
  const devUrl = resolveDevServerUrl(env, argv);
  const devRoot = resolveDevSourceRoot(env, argv, existsSync);
  if (devUrl) out.push(`--dev-url=${devUrl}`);
  if (devRoot) {
    out.push(`--dev-root=${devRoot}`);
    out.push(`--dev-watch-py=${isDevPythonWatchEnabled(env, argv) ? '1' : '0'}`);
  }
  return out;
}

function applyDevPythonEnv(env, devRoot, platform = process.platform) {
  if (!devRoot) return env;
  const p = platform === 'win32' ? path.win32 : path.posix;
  const devEntries = [
    p.join(devRoot, 'desktop'),
    ...DEV_PYTHON_PACKAGES.map((name) => p.join(devRoot, 'packages', `hpc-${name}`, 'src')),
    p.join(devRoot, 'scripts'),
  ];
  const existing = String((env && env.PYTHONPATH) || '')
    .split(p.delimiter)
    .map((s) => s.trim())
    .filter(Boolean);
  const merged = [];
  const seen = new Set();
  for (const item of [...devEntries, ...existing]) {
    const key = platform === 'win32' ? item.toLowerCase() : item;
    if (seen.has(key)) continue;
    seen.add(key);
    merged.push(item);
  }
  return {
    ...env,
    PYTHONPATH: merged.join(p.delimiter),
    PYTHONDONTWRITEBYTECODE: '1',
    HEARTHPILOT_DEV_ROOT: devRoot,
  };
}

function isWatchablePythonChange(filename) {
  if (!filename) return false;
  const norm = String(filename).replace(/\\/g, '/').toLowerCase();
  if (!norm.endsWith('.py')) return false;
  const segments = norm.split('/');
  for (const seg of segments) {
    if (
      seg === '__pycache__' ||
      seg === '.git' ||
      seg === '.venv' ||
      seg === '.pytest_cache' ||
      seg === 'vendor'
    ) {
      return false;
    }
  }
  return true;
}

function createPythonReloader({
  devRoot,
  isBackendBusy,
  reloadBackend,
  onLog = () => {},
  debounceMs = 450,
  watchFn = fs.watch,
  existsSync = fs.existsSync,
}) {
  const watchDirs = [
    path.join(devRoot, 'desktop', 'engine'),
    ...DEV_PYTHON_PACKAGES.map((name) => path.join(devRoot, 'packages', `hpc-${name}`, 'src')),
  ].filter((d) => {
    try {
      return existsSync(d);
    } catch {
      return false;
    }
  });

  const watchers = [];
  let timer = null;
  let reloading = false;
  let queuedFile = '';
  let closed = false;

  async function executeReload(reasonFile, force = false) {
    if (closed) return { ok: false, skipped: 'closed' };
    if (reloading) {
      queuedFile = reasonFile || queuedFile || 'manual';
      return { ok: false, skipped: 'in_progress' };
    }
    if (!force && typeof isBackendBusy === 'function') {
      try {
        if (await isBackendBusy()) {
          onLog(`[DEV] 检测到 Python 修改 (${reasonFile})，任务运行中已暂缓热重载（停止任务后可按 Ctrl+Alt+R 或再保存重载）`);
          return { ok: false, skipped: 'busy' };
        }
      } catch {
        // Ignore status probe error and proceed with reload
      }
    }
    reloading = true;
    try {
      onLog(`[DEV] 正在重载 Python 引擎${reasonFile ? ` (${reasonFile})` : ''}…`);
      await reloadBackend();
      onLog('[DEV] Python 引擎热重载完成');
      return { ok: true };
    } catch (err) {
      onLog(`[DEV] Python 引擎热重载失败: ${err && err.message ? err.message : String(err)}`);
      return { ok: false, error: err };
    } finally {
      reloading = false;
      if (queuedFile && !closed) {
        const nextFile = queuedFile;
        queuedFile = '';
        scheduleReload(nextFile);
      }
    }
  }

  function scheduleReload(fileLabel) {
    if (closed) return;
    if (timer) clearTimeout(timer);
    timer = setTimeout(() => {
      timer = null;
      void executeReload(fileLabel, false);
    }, debounceMs);
  }

  const startedAtMs = Date.now();
  const useRealFsStat = watchFn === fs.watch;
  const fileStamps = new Map();
  const hasRealFileModification = (dir, filename) => {
    if (!useRealFsStat) return true;
    try {
      const fullPath = path.join(dir, String(filename));
      const st = fs.statSync(fullPath);
      const stamp = `${Math.trunc(st.mtimeMs)}:${st.size}`;
      const prev = fileStamps.get(fullPath);
      if (prev === stamp) return false;
      fileStamps.set(fullPath, stamp);
      // On Windows, fs.watch can fire spurious access/scan events on untouched files that
      // have not been modified since watcher startup. Skip if mtime predates watcher boot.
      if (prev === undefined && st.mtimeMs < startedAtMs - 1000) return false;
      return true;
    } catch {
      return true;
    }
  };

  for (const dir of watchDirs) {
    try {
      const watcher = watchFn(dir, { recursive: true }, (_eventType, filename) => {
        if (!isWatchablePythonChange(filename)) return;
        if (!hasRealFileModification(dir, filename)) return;
        scheduleReload(String(filename).replace(/\\/g, '/'));
      });
      if (watcher && typeof watcher.on === 'function') {
        watcher.on('error', () => {});
      }
      watchers.push(watcher);
    } catch (err) {
      onLog(`[DEV] 跳过监听目录 ${dir}: ${err && err.message ? err.message : String(err)}`);
    }
  }

  return {
    watchDirs,
    triggerManualReload: () => executeReload('手动触发', true),
    close() {
      closed = true;
      if (timer) {
        clearTimeout(timer);
        timer = null;
      }
      for (const w of watchers) {
        try {
          w.close();
        } catch {
          // ignore
        }
      }
      watchers.length = 0;
    },
  };
}

module.exports = {
  resolveDevServerUrl,
  resolveDevSourceRoot,
  isDevPythonWatchEnabled,
  collectDevForwardArgs,
  applyDevPythonEnv,
  isWatchablePythonChange,
  createPythonReloader,
};
