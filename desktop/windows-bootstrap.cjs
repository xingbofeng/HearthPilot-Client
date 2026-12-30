const fs = require('fs');
const path = require('path');

const PYPI_SIMPLE_BY_MIRROR = {
  tuna: 'https://pypi.tuna.tsinghua.edu.cn/simple/uv/',
  ustc: 'https://pypi.mirrors.ustc.edu.cn/simple/uv/',
  official: 'https://pypi.org/simple/uv/',
};

function isWindowsStorePythonAlias(exePath) {
  if (!exePath) return false;
  const norm = String(exePath).replace(/\//g, '\\').toLowerCase();
  return norm.includes('\\microsoft\\windowsapps\\');
}

function getEnvPathEntries(env = process.env, delimiter = ';') {
  const raw = env.Path || env.PATH || '';
  return String(raw)
    .split(delimiter)
    .map((entry) => entry.trim().replace(/^"+|"+$/g, ''))
    .filter(Boolean);
}

function findWindowsUv({
  homeDir = '',
  env = process.env,
  existsSync = fs.existsSync,
  pathMod = path.win32,
} = {}) {
  const localAppData = env.LOCALAPPDATA || '';
  const appData = env.APPDATA || '';
  const candidates = [
    homeDir && pathMod.join(homeDir, '.local', 'bin', 'uv.exe'),
    homeDir && pathMod.join(homeDir, '.cargo', 'bin', 'uv.exe'),
    localAppData && pathMod.join(localAppData, 'Microsoft', 'WinGet', 'Links', 'uv.exe'),
    appData && pathMod.join(appData, 'Python', 'Python312', 'Scripts', 'uv.exe'),
    appData && pathMod.join(appData, 'Python', 'Python311', 'Scripts', 'uv.exe'),
    appData && pathMod.join(appData, 'Python', 'Python313', 'Scripts', 'uv.exe'),
  ].filter(Boolean);

  for (const dir of getEnvPathEntries(env, ';')) {
    candidates.push(pathMod.join(dir, 'uv.exe'));
  }

  const seen = new Set();
  for (const cand of candidates) {
    const key = cand.toLowerCase();
    if (seen.has(key)) continue;
    seen.add(key);
    if (existsSync(cand)) return cand;
  }
  return null;
}

function findRealWindowsPython({
  projectRoot = '',
  env = process.env,
  existsSync = fs.existsSync,
  pathMod = path.win32,
} = {}) {
  const localAppData = env.LOCALAPPDATA || '';
  const programFiles = env.ProgramFiles || env.PROGRAMFILES || 'C:\\Program Files';
  const candidates = [];

  if (projectRoot) {
    candidates.push(
      pathMod.join(projectRoot, '.venv', 'Scripts', 'python.exe'),
      pathMod.join(projectRoot, 'runtime', 'python', 'python.exe'),
      pathMod.join(projectRoot, 'python', 'python.exe')
    );
  }

  for (const ver of ['Python312', 'Python313', 'Python311', 'Python310']) {
    if (localAppData) {
      candidates.push(pathMod.join(localAppData, 'Programs', 'Python', ver, 'python.exe'));
    }
    candidates.push(pathMod.join(programFiles, ver, 'python.exe'));
    candidates.push(`C:\\${ver}\\python.exe`);
  }

  for (const dir of getEnvPathEntries(env, ';')) {
    if (isWindowsStorePythonAlias(pathMod.join(dir, 'python.exe'))) continue;
    candidates.push(pathMod.join(dir, 'python.exe'));
    candidates.push(pathMod.join(dir, 'python3.exe'));
  }

  if (localAppData) {
    candidates.push(
      pathMod.join(localAppData, 'Programs', 'HearthPilot-Client', 'resources', 'runtime', 'python', 'python.exe')
    );
  }
  candidates.push(
    pathMod.join(programFiles, 'HearthPilot-Client', 'resources', 'runtime', 'python', 'python.exe')
  );

  const seen = new Set();
  for (const cand of candidates) {
    if (!cand || isWindowsStorePythonAlias(cand)) continue;
    const key = cand.toLowerCase();
    if (seen.has(key)) continue;
    seen.add(key);
    if (existsSync(cand)) return cand;
  }
  return null;
}

function buildWindowsEnvProbeFallback({
  projectRoot = '',
  homeDir = '',
  env = process.env,
  existsSync = fs.existsSync,
  readdirSync = fs.readdirSync,
  pathMod = path.win32,
} = {}) {
  const uvBin = findWindowsUv({ homeDir, env, existsSync, pathMod });
  const venvPy = projectRoot
    ? [
        pathMod.join(projectRoot, '.venv', 'Scripts', 'python.exe'),
        pathMod.join(projectRoot, 'runtime', 'python', 'python.exe'),
      ].find((p) => existsSync(p)) || null
    : null;
  const dotnetBin = [
    homeDir && pathMod.join(homeDir, '.dotnet', 'dotnet.exe'),
    pathMod.join(env.ProgramFiles || env.PROGRAMFILES || 'C:\\Program Files', 'dotnet', 'dotnet.exe'),
  ]
    .filter(Boolean)
    .find((p) => existsSync(p)) || null;
  const vendorPilot = projectRoot
    ? pathMod.join(projectRoot, 'packages', 'hpc-sim-pilot', 'vendor', 'HearthPilot')
    : '';
  const pilotRoot = projectRoot
    ? (existsSync(vendorPilot)
        ? vendorPilot
        : existsSync(pathMod.join(projectRoot, 'HearthPilot'))
          ? pathMod.join(projectRoot, 'HearthPilot')
          : existsSync(pathMod.join(projectRoot, 'hearthpilot'))
            ? pathMod.join(projectRoot, 'hearthpilot')
            : vendorPilot)
    : '';
  const expDll = pilotRoot
    ? pathMod.join(pilotRoot, 'exp', 'bin', 'Release', 'net10.0', 'Experiment.dll')
    : '';
  const hasSim = Boolean(expDll && existsSync(expDll));
  const ckptDir = pilotRoot ? pathMod.join(pilotRoot, 'checkpoints') : '';
  let hasCkpt = false;
  try {
    if (ckptDir && existsSync(ckptDir)) {
      hasCkpt = readdirSync(ckptDir).some((f) => String(f).endsWith('.pt'));
    }
  } catch {
    hasCkpt = false;
  }

  const components = [
    {
      key: 'uv',
      label: 'uv 包管理器',
      ready: Boolean(uvBin),
      detail: uvBin ? `已就绪 (${uvBin})` : '待下载安装',
    },
    {
      key: 'op_python',
      label: 'Python 3.12 运行时环境 (pyproject.toml)',
      ready: Boolean(venvPy),
      detail: venvPy ? `已就绪 (${venvPy})` : '待下载安装（将配置 Python 3.12 虚拟环境）',
    },
    {
      key: 'dotnet',
      label: 'HearthPilot .NET 10 SDK (>= 10.0.402)',
      ready: Boolean(dotnetBin),
      optional: true,
      detail: dotnetBin ? `已检测到 dotnet (${dotnetBin})` : '待检测与安装',
    },
    {
      key: 'simulator',
      label: 'FasterStone C# 模拟引擎 (Experiment.dll)',
      ready: hasSim,
      optional: true,
      detail: hasSim ? '已编译' : '待编译',
    },
    {
      key: 'checkpoint',
      label: 'HearthPilot 神经网络权重 (.pt)',
      ready: hasCkpt,
      optional: true,
      detail: hasCkpt ? '已就绪' : '待下载',
    },
  ];
  const ready = Boolean(venvPy);
  const pilotReady = Boolean(venvPy && dotnetBin && hasSim && hasCkpt);
  return {
    ok: true,
    ready,
    pilot_ready: pilotReady,
    summary: ready
      ? pilotReady
        ? 'Python 运行时与 HearthPilot 推理层全部依赖已就绪'
        : '基础运行环境已就绪，可按需安装 HearthPilot 离线模拟组件'
      : '未检测到本地 Python 3.12 环境，点击下方按钮将下载 uv、Python 3.12 及所需依赖',
    components,
  };
}

function escapePsSingleQuote(str) {
  return `'${String(str).replace(/'/g, "''")}'`;
}

function buildWindowsBootstrapPsCommand({ scriptArgs, mirror = 'tuna' }) {
  const safeMirror = ['tuna', 'ustc', 'official'].includes(mirror) ? mirror : 'tuna';
  const psArgsArray = `@(${scriptArgs.map((a) => escapePsSingleQuote(a)).join(', ')})`;

  const mirrorOrder =
    safeMirror === 'ustc'
      ? [PYPI_SIMPLE_BY_MIRROR.ustc, PYPI_SIMPLE_BY_MIRROR.tuna, PYPI_SIMPLE_BY_MIRROR.official]
      : safeMirror === 'official'
        ? [PYPI_SIMPLE_BY_MIRROR.official, PYPI_SIMPLE_BY_MIRROR.tuna]
        : [PYPI_SIMPLE_BY_MIRROR.tuna, PYPI_SIMPLE_BY_MIRROR.ustc, PYPI_SIMPLE_BY_MIRROR.official];
  const psMirrorArray = `@(${mirrorOrder.map((u) => escapePsSingleQuote(u)).join(', ')})`;
  const useChinaPythonMirror = safeMirror !== 'official';

  return [
    "$ErrorActionPreference = 'Continue'",
    'try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8; $OutputEncoding = [System.Text.Encoding]::UTF8 } catch {}',
    'try { [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12 } catch {}',
    `$scriptArgs = ${psArgsArray}`,
    `$uvSimpleUrls = ${psMirrorArray}`,
    `$useChinaPyMirror = ${useChinaPythonMirror ? '$true' : '$false'}`,
    'function Test-IsStoreAlias([string]$p) { return [string]::IsNullOrWhiteSpace($p) -or ($p -match "\\\\Microsoft\\\\WindowsApps\\\\") }',
    'function Test-RealPython([string]$exe) {',
    '  if (Test-IsStoreAlias $exe) { return $false }',
    '  if (-not (Test-Path -LiteralPath $exe)) { return $false }',
    '  try {',
    '    $null = & $exe -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" 2>$null',
    '    return ($LASTEXITCODE -eq 0)',
    '  } catch { return $false }',
    '}',
    'function Find-UvBin {',
    '  $cands = @(',
    '    (Join-Path $env:USERPROFILE ".local\\bin\\uv.exe"),',
    '    (Join-Path $env:USERPROFILE ".cargo\\bin\\uv.exe"),',
    '    (Join-Path $env:LOCALAPPDATA "Microsoft\\WinGet\\Links\\uv.exe")',
    '  )',
    '  foreach ($c in $cands) { if ($c -and (Test-Path -LiteralPath $c)) { return $c } }',
    '  $g = Get-Command uv -ErrorAction SilentlyContinue | Select-Object -First 1',
    '  if ($g -and $g.Source -and (Test-Path -LiteralPath $g.Source)) { return $g.Source }',
    '  return $null',
    '}',
    'function Invoke-WithUv([string]$uvExe) {',
    '  $origMirror = $env:UV_PYTHON_INSTALL_MIRROR',
    '  if ($useChinaPyMirror -and -not $origMirror) {',
    '    $env:UV_PYTHON_INSTALL_MIRROR = "https://gh-proxy.com/https://github.com/astral-sh/python-build-standalone/releases/download"',
    '  }',
    '  & $uvExe run --no-project --python 3.12 python @scriptArgs',
    '  $rc = $LASTEXITCODE',
    '  if ($rc -ne 0 -and $useChinaPyMirror -and -not $origMirror) {',
    '    Write-Host "[bootstrap] 镜像拉取 Python 3.12 失败，正在回退官方源重试..."',
    '    Remove-Item Env:UV_PYTHON_INSTALL_MIRROR -ErrorAction SilentlyContinue',
    '    & $uvExe run --no-project --python 3.12 python @scriptArgs',
    '    $rc = $LASTEXITCODE',
    '  }',
    '  return $rc',
    '}',
    'function Install-UvFromPyPiMirror {',
    '  Add-Type -AssemblyName System.IO.Compression.FileSystem -ErrorAction SilentlyContinue',
    '  $destDir = Join-Path $env:USERPROFILE ".local\\bin"',
    '  New-Item -ItemType Directory -Force -Path $destDir | Out-Null',
    '  $whlPath = Join-Path $env:TEMP ("hearthpilot-client-uv-" + [guid]::NewGuid().ToString("N") + ".whl")',
    '  foreach ($simpleUrl in $uvSimpleUrls) {',
    '    try {',
    '      Write-Host "[bootstrap] 正在从镜像索引获取 uv Windows 安装包: $simpleUrl"',
    '      $resp = Invoke-WebRequest -UseBasicParsing -Uri $simpleUrl -TimeoutSec 20',
    '      $whlMatches = [regex]::Matches($resp.Content, \'href=["\'\']([^"\'\']*win_amd64\\.whl[^"\'\']*)["\'\']\', [System.Text.RegularExpressions.RegexOptions]::IgnoreCase)',
    '      if ($whlMatches.Count -eq 0) { continue }',
    '      $rawHref = $whlMatches[$whlMatches.Count - 1].Groups[1].Value',
    '      $expectedSha = $null',
    '      if ($rawHref -match "#sha256=([0-9a-fA-F]{64})") { $expectedSha = $Matches[1].ToLowerInvariant() }',
    '      $cleanHref = ($rawHref -split "#")[0]',
    '      $whlUri = [System.Uri]::new([System.Uri]::new($simpleUrl), $cleanHref).AbsoluteUri',
    '      Write-Host "[bootstrap] 正在下载 uv wheel: $whlUri"',
    '      Invoke-WebRequest -UseBasicParsing -Uri $whlUri -OutFile $whlPath -TimeoutSec 120',
    '      if ($expectedSha) {',
    '        $actualSha = (Get-FileHash -Path $whlPath -Algorithm SHA256).Hash.ToLowerInvariant()',
    '        if ($actualSha -ne $expectedSha) { throw "SHA256 mismatch: $actualSha != $expectedSha" }',
    '      }',
    '      $zip = [System.IO.Compression.ZipFile]::OpenRead($whlPath)',
    '      try {',
    '        $extracted = $false',
    '        foreach ($entry in $zip.Entries) {',
    '          if ($entry.FullName -match "(?i)(?:^|/)scripts/(uv|uvx|uvw)\\.exe$") {',
    '            $target = Join-Path $destDir $entry.Name',
    '            [System.IO.Compression.ZipFileExtensions]::ExtractToFile($entry, $target, $true)',
    '            if ($entry.Name -ieq "uv.exe") { $extracted = $true }',
    '          }',
    '        }',
    '      } finally { $zip.Dispose() }',
    '      if ($extracted -and (Test-Path -LiteralPath (Join-Path $destDir "uv.exe"))) {',
    '        Write-Host "[bootstrap] 已通过镜像源就绪 uv: $(Join-Path $destDir "uv.exe")"',
    '        return (Join-Path $destDir "uv.exe")',
    '      }',
    '    } catch {',
    '      Write-Host "[bootstrap] 当前镜像获取 uv 失败，将切换下一源: $($_.Exception.Message)"',
    '    } finally {',
    '      if (Test-Path -LiteralPath $whlPath) { Remove-Item -LiteralPath $whlPath -Force -ErrorAction SilentlyContinue }',
    '    }',
    '  }',
    '  return $null',
    '}',
    // Step 1: Prefer existing uv
    '$uvBin = Find-UvBin',
    'if ($uvBin) { exit (Invoke-WithUv $uvBin) }',
    // Step 2: Check py launcher for a real Python 3.12 / 3.11 / 3.10
    'foreach ($pyCmd in @(Get-Command py -All -ErrorAction SilentlyContinue)) {',
    '  if (-not $pyCmd.Source -or (Test-IsStoreAlias $pyCmd.Source)) { continue }',
    '  foreach ($verFlag in @("-3.12", "-3.11", "-3.10", "-3")) {',
    '    try {',
    '      $resolved = (& $pyCmd.Source $verFlag -c "import sys; print(sys.executable)" 2>$null | Select-Object -First 1)',
    '      if ($LASTEXITCODE -eq 0 -and (Test-RealPython $resolved)) {',
    '        & $resolved @scriptArgs',
    '        exit $LASTEXITCODE',
    '      }',
    '    } catch {}',
    '  }',
    '}',
    // Step 3: Check PATH python/python3, strictly skipping Windows Store alias (9009) and verifying real Python >= 3.10
    'foreach ($name in @("python", "python3")) {',
    '  foreach ($cand in @(Get-Command $name -All -ErrorAction SilentlyContinue)) {',
    '    if ($cand.Source -and (Test-RealPython $cand.Source)) {',
    '      & $cand.Source @scriptArgs',
    '      exit $LASTEXITCODE',
    '    }',
    '  }',
    '}',
    // Step 4: Clean Windows machine (no real Python, no uv) -> auto-install uv!
    'Write-Host "[bootstrap] 未检测到本地可用 Python 3.10+ 或 uv（已跳过 Windows 商店占位别名），开始安装 uv..."',
    '$uvBin = Install-UvFromPyPiMirror',
    'if (-not $uvBin) {',
    '  Write-Host "[bootstrap] 正在尝试 Astral 官方脚本安装 uv..."',
    '  try { irm https://astral.sh/uv/install.ps1 | iex } catch { Write-Host "[bootstrap] Astral 安装脚本异常: $($_.Exception.Message)" }',
    '  $uvBin = Find-UvBin',
    '}',
    'if (-not $uvBin) {',
    '  $wg = Get-Command winget -ErrorAction SilentlyContinue | Select-Object -First 1',
    '  if ($wg) {',
    '    Write-Host "[bootstrap] 正在尝试通过 winget 安装 uv..."',
    '    try { & $wg.Source install --id astral-sh.uv -e --accept-package-agreements --accept-source-agreements --silent } catch {}',
    '    $uvBin = Find-UvBin',
    '  }',
    '}',
    'if ($uvBin) { exit (Invoke-WithUv $uvBin) }',
    'Write-Error "未能准备 uv 或 Python 3.12，请检查网络连接后重试（也可先安装 Python 3.12 或在终端运行 winget install --id=astral-sh.uv -e）。"',
    'exit 1',
  ].join('\n');
}

function buildWindowsBootstrapPsArgs({ scriptArgs, mirror = 'tuna' }) {
  const psScript = buildWindowsBootstrapPsCommand({ scriptArgs, mirror });
  const encoded = Buffer.from(psScript, 'utf16le').toString('base64');
  return ['-NoProfile', '-ExecutionPolicy', 'Bypass', '-EncodedCommand', encoded];
}

function shouldAutoElevateOnWindowsStartup({
  platform = process.platform,
  argv = process.argv,
  env = process.env,
  prefs = null,
  isAdmin = false,
} = {}) {
  if (platform !== 'win32') return false;
  if (!prefs || prefs.alwaysRunAsAdmin !== true) return false;
  if (Boolean(isAdmin)) return false;
  if (env && env.HEARTHPILOT_CLIENT_NO_ELEVATE === '1') return false;
  if (
    Array.isArray(argv) &&
    (argv.includes('--no-elevate') || argv.includes('--elevated-retry'))
  ) {
    return false;
  }
  return true;
}

function coordinateWindowsStartupElevation({
  platform = process.platform,
  argv = process.argv,
  env = process.env,
  prefs = null,
  checkIsAdmin = () => true,
  requestSingleInstanceLock = () => true,
  releaseSingleInstanceLock = () => {},
  relaunchElevated = () => false,
  waitMs = () => {},
} = {}) {
  const isWin = platform === 'win32';
  let gotLock = Boolean(requestSingleInstanceLock());
  if (!gotLock && isWin && Array.isArray(argv) && argv.includes('--elevated-retry')) {
    const deadline = Date.now() + 4000;
    while (!gotLock && Date.now() < deadline) {
      waitMs(150);
      gotLock = Boolean(requestSingleInstanceLock());
    }
  }
  if (!gotLock) {
    return { action: 'quit-secondary', uacDeclinedFallback: false, isAdmin: false };
  }

  const isAdmin = isWin ? Boolean(checkIsAdmin()) : true;
  if (
    shouldAutoElevateOnWindowsStartup({
      platform,
      argv,
      env,
      prefs,
      isAdmin,
    })
  ) {
    try {
      releaseSingleInstanceLock();
    } catch {
      // ignore
    }
    let elevatedLaunched = false;
    try {
      elevatedLaunched = Boolean(relaunchElevated());
    } catch {
      elevatedLaunched = false;
    }
    if (elevatedLaunched) {
      return { action: 'quit-elevating', uacDeclinedFallback: false, isAdmin: false };
    }
    // User canceled UAC prompt or elevation failed: re-acquire lock and fall back to standard mode
    // so the window still opens and the user can disable `alwaysRunAsAdmin` if desired.
    const reacquired = Boolean(requestSingleInstanceLock());
    if (!reacquired) {
      return { action: 'quit-secondary', uacDeclinedFallback: true, isAdmin: false };
    }
    return { action: 'continue', uacDeclinedFallback: true, isAdmin: false };
  }

  return { action: 'continue', uacDeclinedFallback: false, isAdmin };
}

module.exports = {
  PYPI_SIMPLE_BY_MIRROR,
  isWindowsStorePythonAlias,
  findWindowsUv,
  findRealWindowsPython,
  buildWindowsEnvProbeFallback,
  buildWindowsBootstrapPsCommand,
  buildWindowsBootstrapPsArgs,
  shouldAutoElevateOnWindowsStartup,
  coordinateWindowsStartupElevation,
};
