#!/usr/bin/env node
/**
 * One-command local Electron dev launcher:
 * - Starts Vite HMR dev server on http://127.0.0.1:5173 (instant React/CSS hot reload)
 * - Launches Electron pointed at Vite + live repo Python source with auto reload on .py save
 *
 * Works with local `desktop/node_modules/.bin/electron` OR falls back to an installed
 * HearthPilot-Client binary (so Windows machines don't even need `desktop/node_modules`).
 */

import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { execFileSync, spawn } from 'node:child_process';
import { fileURLToPath } from 'node:url';

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const REPO_ROOT = path.resolve(__dirname, '..');
const FRONTEND_DIR = path.join(REPO_ROOT, 'frontend');
const DESKTOP_DIR = path.join(REPO_ROOT, 'desktop');
const PORT = Number(process.env.HEARTHPILOT_DEV_PORT || 5173);
const DEV_URL = `http://127.0.0.1:${PORT}`;
const IS_WIN = process.platform === 'win32';
const RAW_ARGS = process.argv.slice(2);
const WANT_ADMIN = RAW_ARGS.includes('--admin');
const EXTRA_ARGS = RAW_ARGS.filter((a) => a !== '--admin');

function isWindowsClientAlive(exePath = '') {
  if (!IS_WIN) return false;
  const imageName = path.basename(exePath || 'HearthPilot-Client.exe');
  try {
    const out = execFileSync('tasklist', ['/FI', `IMAGENAME eq ${imageName}`, '/NH'], {
      encoding: 'utf8',
      windowsHide: true,
    });
    return out.toLowerCase().includes(imageName.toLowerCase());
  } catch {
    return false;
  }
}

function resolveDevRuntimeWorkspace() {
  if (process.env.HEARTHPILOT_CLIENT_ROOT || process.env.HS_PILOT_ROOT) return '';
  if (EXTRA_ARGS.some((a) => String(a).startsWith('--project-root='))) return '';
  // If the repo root itself already has local user config or a local venv, use repo root directly.
  if (
    fs.existsSync(path.join(REPO_ROOT, 'ui_config.json')) ||
    fs.existsSync(path.join(REPO_ROOT, '.venv'))
  ) {
    return '';
  }
  const appData = process.env.APPDATA || '';
  if (!IS_WIN || !appData) return '';
  const rw = path.join(appData, 'hearthpilot-client-desktop', 'runtime-workspace');
  if (
    fs.existsSync(path.join(rw, 'ui_config.json')) &&
    fs.existsSync(path.join(rw, 'desktop', 'engine', 'rpc_server.py'))
  ) {
    return rw;
  }
  return '';
}

function launchElevatedWindows(exe, args) {
  const psQuote = (s) => {
    const str = String(s);
    const wrapped = /\s/.test(str) ? `"${str.replace(/"/g, '\\"')}"` : str;
    return `'${wrapped.replace(/'/g, "''")}'`;
  };
  const argListExpr = `@(${args.map(psQuote).join(', ')})`;
  const psCmd = `Start-Process -FilePath ${psQuote(exe)} -ArgumentList ${argListExpr} -Verb RunAs`;
  execFileSync('powershell.exe', ['-NoProfile', '-WindowStyle', 'Hidden', '-Command', psCmd], {
    stdio: 'inherit',
  });
}

function probeHttp(url) {
  return new Promise((resolve) => {
    const req = http.get(url, (res) => {
      res.resume();
      resolve(res.statusCode && res.statusCode < 500);
    });
    req.on('error', () => resolve(false));
    req.setTimeout(800, () => {
      req.destroy();
      resolve(false);
    });
  });
}

async function waitForServer(url, timeoutMs = 20000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    if (await probeHttp(url)) return true;
    await new Promise((r) => setTimeout(r, 250));
  }
  return false;
}

function findElectronLaunchSpec() {
  const localBin = IS_WIN
    ? path.join(DESKTOP_DIR, 'node_modules', 'electron', 'dist', 'electron.exe')
    : path.join(DESKTOP_DIR, 'node_modules', '.bin', 'electron');
  if (fs.existsSync(localBin)) {
    return { exe: localBin, baseArgs: [DESKTOP_DIR], mode: 'local-electron' };
  }
  if (IS_WIN) {
    const localAppData = process.env.LOCALAPPDATA || '';
    const programFiles = process.env.ProgramFiles || 'C:\\Program Files';
    const winCandidates = [
      path.join(localAppData, 'Programs', 'HearthPilot-Client', 'HearthPilot-Client.exe'),
      path.join(programFiles, 'HearthPilot-Client', 'HearthPilot-Client.exe'),
    ];
    for (const installedExe of winCandidates) {
      if (installedExe && fs.existsSync(installedExe)) {
        return { exe: installedExe, baseArgs: [], mode: 'installed-shell' };
      }
    }
  } else if (process.platform === 'darwin') {
    const installedApp = '/Applications/HearthPilot-Client.app/Contents/MacOS/HearthPilot-Client';
    if (fs.existsSync(installedApp)) {
      return { exe: installedApp, baseArgs: [], mode: 'installed-shell' };
    }
  }
  return null;
}

async function main() {
  const viteBin = path.join(FRONTEND_DIR, 'node_modules', 'vite', 'bin', 'vite.js');
  if (!fs.existsSync(viteBin)) {
    console.error(`[DEV] 未找到 Vite (${viteBin})，请先在 frontend 目录安装依赖。`);
    process.exit(1);
  }
  const spec = findElectronLaunchSpec();
  if (!spec) {
    console.error('[DEV] 未找到本地 Electron，也未找到已安装的 HearthPilot-Client。');
    process.exit(1);
  }

  let viteProc = null;
  const alreadyUp = await probeHttp(DEV_URL);
  if (!alreadyUp) {
    console.log(`[DEV] 启动 Vite HMR (${DEV_URL})...`);
    viteProc = spawn(
      process.execPath,
      [viteBin, '--host', '127.0.0.1', '--port', String(PORT), '--strictPort'],
      { cwd: FRONTEND_DIR, stdio: 'inherit' }
    );
    const ready = await waitForServer(DEV_URL, 25000);
    if (!ready) {
      console.error(`[DEV] Vite 在 25s 内未就绪 (${DEV_URL})。`);
      viteProc.kill();
      process.exit(1);
    }
  } else {
    console.log(`[DEV] 复用已运行的 Vite HMR (${DEV_URL})`);
  }

  const runtimeWorkspace = spec.mode === 'local-electron' ? resolveDevRuntimeWorkspace() : '';
  const devArgs = [
    ...spec.baseArgs,
    `--dev-url=${DEV_URL}`,
    `--dev-root=${REPO_ROOT}`,
    '--dev-watch-py=1',
    ...(runtimeWorkspace ? [`--project-root=${runtimeWorkspace}`] : []),
    ...EXTRA_ARGS,
  ];
  const devEnv = {
    ...process.env,
    HEARTHPILOT_DEV_URL: DEV_URL,
    HEARTHPILOT_DEV_ROOT: REPO_ROOT,
    HEARTHPILOT_DEV_WATCH_PY: '1',
    ...(runtimeWorkspace ? { HEARTHPILOT_CLIENT_ROOT: runtimeWorkspace } : {}),
  };

  console.log(`[DEV] 启动 Electron (${spec.mode}${WANT_ADMIN ? ' · 管理员提权' : ''}): ${spec.exe}`);
  if (runtimeWorkspace) {
    console.log(`[DEV] 复用本机数据目录: ${runtimeWorkspace}（Electron / Vite / Python 源码均实时加载仓库最新代码）`);
  }
  if (spec.mode === 'installed-shell') {
    try {
      const asarPath = path.join(path.dirname(spec.exe), 'resources', 'app.asar');
      const devModePath = path.join(DESKTOP_DIR, 'dev-mode.cjs');
      if (
        fs.existsSync(asarPath) &&
        fs.existsSync(devModePath) &&
        fs.statSync(asarPath).mtimeMs < fs.statSync(devModePath).mtimeMs
      ) {
        console.warn(
          '[DEV] 提示：当前回退到已安装的旧版 app.asar（不含最新 desktop/*.cjs 修复）；在 desktop 目录安装 electron 即可直跑最新主进程源码。'
        );
      }
    } catch {
      // ignore
    }
  }
  console.log('[DEV] 前端改 TSX/CSS 保存即热更（~0.1s）；后端改 .py 保存即热重载引擎（~1s，对局中暂缓重载）');

  const cleanup = () => {
    if (viteProc && !viteProc.killed) {
      try {
        viteProc.kill();
      } catch {
        // ignore
      }
    }
  };
  process.on('SIGINT', () => {
    cleanup();
    process.exit(0);
  });
  process.on('SIGTERM', () => {
    cleanup();
    process.exit(0);
  });

  function watchElevatedClientExit() {
    let sawAlive = false;
    const startedAt = Date.now();
    const poll = setInterval(() => {
      const alive = isWindowsClientAlive(spec.exe);
      if (alive) {
        sawAlive = true;
        return;
      }
      // Give the elevated process up to 20s to appear; once it has appeared and later exits, clean up Vite.
      if (sawAlive || Date.now() - startedAt > 20000) {
        clearInterval(poll);
        console.log('[DEV] 检测到客户端已退出，正在关闭 Vite HMR…');
        cleanup();
        process.exit(0);
      }
    }, 1500);
  }

  if (IS_WIN && WANT_ADMIN) {
    const adminArgs = devArgs.filter((a) => a !== '--no-elevate');
    try {
      launchElevatedWindows(spec.exe, adminArgs);
    } catch (err) {
      console.error('[DEV] UAC 管理员启动已取消或失败:', err && err.message ? err.message : String(err));
      cleanup();
      process.exit(1);
    }
    console.log('[DEV] 已通过 UAC 启动管理员窗口；关闭客户端后本终端会随之退出（也可按 Ctrl+C 提前结束）。');
    watchElevatedClientExit();
    return;
  }

  const appProc = spawn(spec.exe, devArgs, { cwd: REPO_ROOT, env: devEnv, stdio: 'inherit' });

  appProc.on('exit', (code) => {
    // On Windows, either alwaysRunAsAdmin or clicking "管理员重启" inside the window exits the
    // non-elevated wrapper and spawns an elevated instance. Keep Vite alive until that client exits.
    if (IS_WIN) {
      setTimeout(() => {
        if (isWindowsClientAlive(spec.exe)) {
          console.log('[DEV] 检测到管理员权限窗口正在运行，已保持 Vite HMR 常驻（关闭客户端后本终端随之退出）。');
          watchElevatedClientExit();
          return;
        }
        cleanup();
        process.exit(code ?? 0);
      }, 1500);
      return;
    }
    cleanup();
    process.exit(code ?? 0);
  });
}

main().catch((err) => {
  console.error('[DEV] 启动失败:', err);
  process.exit(1);
});
