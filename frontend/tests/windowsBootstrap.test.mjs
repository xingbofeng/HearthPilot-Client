import test from 'node:test';
import assert from 'node:assert/strict';
import path from 'node:path';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';

const require = createRequire(import.meta.url);
const {
  isWindowsStorePythonAlias,
  findWindowsUv,
  findRealWindowsPython,
  buildWindowsEnvProbeFallback,
  buildWindowsBootstrapPsCommand,
  buildWindowsBootstrapPsArgs,
} = require('../../desktop/windows-bootstrap.cjs');

test('isWindowsStorePythonAlias detects WindowsApps python stubs regardless of slashes or case', () => {
  assert.equal(
    isWindowsStorePythonAlias('C:\\Users\\Alice\\AppData\\Local\\Microsoft\\WindowsApps\\python.exe'),
    true
  );
  assert.equal(
    isWindowsStorePythonAlias('c:/users/alice/appdata/local/microsoft/windowsapps/python3.exe'),
    true
  );
  assert.equal(
    isWindowsStorePythonAlias('C:\\Users\\Alice\\AppData\\Local\\Programs\\Python\\Python312\\python.exe'),
    false
  );
  assert.equal(
    isWindowsStorePythonAlias('D:\\HearthPilot-Client\\.venv\\Scripts\\python.exe'),
    false
  );
});

test('findRealWindowsPython skips WindowsApps stubs in PATH and picks real Python', () => {
  const storeStub = 'C:\\Users\\Alice\\AppData\\Local\\Microsoft\\WindowsApps\\python.exe';
  const realPy = 'D:\\Python312\\python.exe';
  const existing = new Set([storeStub.toLowerCase(), realPy.toLowerCase()]);
  const existsSync = (p) => existing.has(String(p).toLowerCase());

  const env = {
    LOCALAPPDATA: 'C:\\Users\\Alice\\AppData\\Local',
    ProgramFiles: 'C:\\Program Files',
    Path: 'C:\\Users\\Alice\\AppData\\Local\\Microsoft\\WindowsApps;D:\\Python312',
  };

  assert.equal(
    findRealWindowsPython({ projectRoot: 'C:\\App\\runtime', env, existsSync, pathMod: path.win32 }),
    realPy
  );

  // When only the WindowsApps stub exists, return null (never return the 9009 stub!)
  const onlyStore = new Set([storeStub.toLowerCase()]);
  assert.equal(
    findRealWindowsPython({
      projectRoot: 'C:\\App\\runtime',
      env,
      existsSync: (p) => onlyStore.has(String(p).toLowerCase()),
      pathMod: path.win32,
    }),
    null
  );

  // When no venv or system Python exists, fall back to installed bundled HearthPilot-Client Python
  const bundledPy = 'C:\\Program Files\\HearthPilot-Client\\resources\\runtime\\python\\python.exe';
  const withBundled = new Set([storeStub.toLowerCase(), bundledPy.toLowerCase()]);
  assert.equal(
    findRealWindowsPython({
      projectRoot: 'C:\\App\\runtime',
      env,
      existsSync: (p) => withBundled.has(String(p).toLowerCase()),
      pathMod: path.win32,
    }),
    bundledPy
  );
});

test('findWindowsUv discovers uv in .local/bin, .cargo/bin, WinGet Links, and PATH', () => {
  const wingetUv = 'C:\\Users\\Alice\\AppData\\Local\\Microsoft\\WinGet\\Links\\uv.exe';
  const existing = new Set([wingetUv.toLowerCase()]);
  const found = findWindowsUv({
    homeDir: 'C:\\Users\\Alice',
    env: { LOCALAPPDATA: 'C:\\Users\\Alice\\AppData\\Local', Path: '' },
    existsSync: (p) => existing.has(String(p).toLowerCase()),
    pathMod: path.win32,
  });
  assert.equal(found, wingetUv);
});

test('buildWindowsEnvProbeFallback reports pending components cleanly on a virgin Windows PC', () => {
  const res = buildWindowsEnvProbeFallback({
    projectRoot: 'C:\\Users\\Alice\\AppData\\Roaming\\hearthpilot-client-desktop\\runtime-workspace',
    homeDir: 'C:\\Users\\Alice',
    env: { LOCALAPPDATA: 'C:\\Users\\Alice\\AppData\\Local', ProgramFiles: 'C:\\Program Files', Path: '' },
    existsSync: () => false,
    readdirSync: () => [],
    pathMod: path.win32,
  });
  assert.equal(res.ok, true);
  assert.equal(res.ready, false);
  assert.equal(res.pilot_ready, false);
  assert.ok(res.components.length >= 4);
  assert.equal(res.components[0].key, 'uv');
  assert.equal(res.components[0].ready, false);
});

test('buildWindowsBootstrapPsCommand guards against Store alias 9009 and embeds domestic PyPI mirror wheel bootstrap', () => {
  const script = buildWindowsBootstrapPsCommand({
    scriptArgs: ['scripts\\env_bootstrap.py', '--mirror', 'ustc', '--force-sync'],
    mirror: 'ustc',
  });
  assert.match(script, /Test-IsStoreAlias/);
  assert.match(script, /Microsoft\\\\WindowsApps/);
  assert.match(script, /Test-RealPython/);
  assert.match(script, /sys\.version_info >= \(3, 10\)/);
  assert.match(script, /pypi\.mirrors\.ustc\.edu\.cn\/simple\/uv\//);
  assert.match(script, /pypi\.tuna\.tsinghua\.edu\.cn\/simple\/uv\//);
  assert.match(script, /win_amd64\\\.whl/);
  assert.match(script, /UV_PYTHON_INSTALL_MIRROR/);
  assert.match(script, /astral\.sh\/uv\/install\.ps1/);
  assert.match(script, /winget/);
  // Must NOT overwrite PowerShell automatic variable $matches
  assert.doesNotMatch(script, /\$matches\s*=/);

  const psArgs = buildWindowsBootstrapPsArgs({
    scriptArgs: ['scripts\\env_bootstrap.py', '--mirror', 'tuna', '--force-sync'],
    mirror: 'tuna',
  });
  assert.equal(psArgs[0], '-NoProfile');
  assert.equal(psArgs[3], '-EncodedCommand');
  const decoded = Buffer.from(psArgs[4], 'base64').toString('utf16le');
  assert.match(decoded, /scripts\\env_bootstrap\.py/);
  assert.match(decoded, /pypi\.tuna\.tsinghua\.edu\.cn\/simple\/uv\//);
});

test('Windows portable NSIS patch eliminates redundant CopyFiles pass, caches by SHA-512 hash, and stays synced with pnpm-lock.yaml', () => {
  const fs = require('node:fs');
  const crypto = require('node:crypto');
  const desktopDir = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../../desktop');
  const pkg = JSON.parse(fs.readFileSync(path.join(desktopDir, 'package.json'), 'utf8'));
  const patchRel = pkg?.pnpm?.patchedDependencies?.['app-builder-lib@25.1.8'];
  assert.equal(patchRel, 'patches/app-builder-lib@25.1.8.patch');
  assert.equal(pkg?.build?.portable?.requestExecutionLevel, 'user');
  assert.equal(pkg?.build?.portable?.unpackDirName, 'HearthPilot-Client-portable');

  const patchText = fs.readFileSync(path.join(desktopDir, patchRel), 'utf8');
  // 1. Direct 7z extraction without $PLUGINSDIR\7z-out -> CopyFiles double-write
  assert.match(patchText, /\+!define PORTABLE_DIRECT_EXTRACT/);
  assert.match(patchText, /\+!macro extractDirect7za FILE/);
  assert.match(patchText, /\+\s*Nsis7z::ExtractWithDetails "\$\{FILE\}"/);
  assert.match(patchText, /\+\s*Delete "\$\{FILE\}"/);

  // 2. Persistent hash-verified cache under $LOCALAPPDATA with silent warm start & lock fallback
  assert.match(patchText, /\$LOCALAPPDATA\\\$\{UNPACK_DIR_NAME\}/);
  assert.match(patchText, /\$\{APP_64_HASH\}/);
  assert.match(patchText, /\.portable-ready/);
  assert.match(patchText, /SetSilent silent/);
  assert.match(patchText, /\$\{If\} \$keepPortableCache != "1"/);

  // 3. Verify pnpm@8 base32-MD5 patch_hash in desktop/pnpm-lock.yaml matches the patch file byte-for-byte
  const alphabet = 'abcdefghijklmnopqrstuvwxyz234567';
  const digest = crypto.createHash('md5').update(patchText.replace(/\r\n/g, '\n')).digest();
  let bits = 0;
  let val = 0;
  let expectedHash = '';
  for (const byte of digest) {
    val = (val << 8) | byte;
    bits += 8;
    while (bits >= 5) {
      expectedHash += alphabet[(val >>> (bits - 5)) & 31];
      bits -= 5;
    }
  }
  if (bits > 0) {
    expectedHash += alphabet[(val << (5 - bits)) & 31];
  }
  const lockfile = fs.readFileSync(path.join(desktopDir, 'pnpm-lock.yaml'), 'utf8');
  assert.match(lockfile, new RegExp(`hash: ${expectedHash}\\b`));
  const allPatchHashes = [...lockfile.matchAll(/patch_hash=([a-z2-7]+)/g)].map((m) => m[1]);
  assert.equal(allPatchHashes.length, 4);
  for (const h of allPatchHashes) {
    assert.equal(h, expectedHash);
  }
});
