/**
 * Portless Electron <-> Python JSON-RPC stdio bridge.
 *
 * Zero localhost ports are bound: requests and responses travel strictly as
 * UTF-8 NDJSON frames over child.stdin / child.stdout while child.stderr is
 * continuously drained into a bounded diagnostic ring buffer.
 */

const { spawn } = require('child_process');

const IS_WIN = process.platform === 'win32';

class RpcBridge {
  constructor() {
    this.proc = null;
    this.projectRoot = null;
    this.pid = 0;
    this.groupPid = 0;
    this.isProcessGroup = false;
    this.versionInfo = null;
    this.ready = false;
    this.stderrBuf = '';
    this._stdoutRemainder = '';
    this._nextId = 1;
    this._pending = new Map();
    this._startPromise = null;
    this._onUnexpectedExit = null;
  }

  isRunning() {
    return Boolean(this.proc && this.ready && this.proc.exitCode === null);
  }

  _failPendingAll(reason, code = '') {
    for (const [, entry] of this._pending.entries()) {
      clearTimeout(entry.timer);
      const err = new Error(reason);
      if (code) err.code = code;
      entry.reject(err);
    }
    this._pending.clear();
  }

  async start({ projectRoot, cmd, args, env, timeoutMs = 25000, onUnexpectedExit = null }) {
    if (this.isRunning() && this.projectRoot === projectRoot) {
      return this.getInfo();
    }
    if (this._startPromise) {
      return this._startPromise;
    }
    this._onUnexpectedExit = onUnexpectedExit;
    this._startPromise = new Promise((resolve, reject) => {
      let settled = false;
      this.stderrBuf = '';
      this._stdoutRemainder = '';
      this.ready = false;
      this.projectRoot = projectRoot;

      const child = spawn(cmd, args, {
        cwd: projectRoot,
        env,
        windowsHide: true,
        detached: !IS_WIN,
        stdio: ['pipe', 'pipe', 'pipe'],
      });
      this.proc = child;
      this.pid = child.pid || 0;
      this.groupPid = child.pid || 0;
      this.isProcessGroup = !IS_WIN && this.groupPid > 1;

      const timer = setTimeout(() => {
        if (settled) return;
        settled = true;
        reject(
          new Error(
            `启动无端口 Python 桌面引擎超时。\n命令: ${cmd} ${args.join(' ')}\n${this.stderrBuf}`
          )
        );
      }, timeoutMs);

      const handleLine = (line) => {
        const trimmed = line.trim();
        if (!trimmed) return;
        let msg;
        try {
          msg = JSON.parse(trimmed);
        } catch {
          return;
        }
        if (msg && msg.type === 'ready') {
          this.ready = true;
          this.pid = Number(msg.pid) || this.pid;
          this.versionInfo = msg.version || null;
          if (!settled) {
            settled = true;
            clearTimeout(timer);
            resolve(this.getInfo());
          }
          return;
        }
        if (msg && msg.id != null) {
          const entry = this._pending.get(msg.id);
          if (entry) {
            this._pending.delete(msg.id);
            clearTimeout(entry.timer);
            entry.resolve({
              ok: Boolean(msg.ok),
              status: Number(msg.status || 200),
              data: msg.data,
            });
          }
        }
      };

      if (child.stdin) {
        child.stdin.on('error', (err) => {
          this.ready = false;
          const code = err && err.code ? err.code : '';
          if (code === 'EPIPE' || code === 'ERR_STREAM_WRITE_AFTER_END' || code === 'ERR_STREAM_DESTROYED') {
            return;
          }
          this.stderrBuf += `\n[rpc-bridge stdin error] ${err && err.message ? err.message : String(err)}`;
        });
      }

      child.stdout.setEncoding('utf8');
      child.stdout.on('data', (chunk) => {
        this._stdoutRemainder += chunk;
        let idx;
        while ((idx = this._stdoutRemainder.indexOf('\n')) !== -1) {
          const line = this._stdoutRemainder.slice(0, idx);
          this._stdoutRemainder = this._stdoutRemainder.slice(idx + 1);
          handleLine(line);
        }
      });

      child.stderr.setEncoding('utf8');
      child.stderr.on('data', (chunk) => {
        this.stderrBuf += chunk;
        if (this.stderrBuf.length > 16000) {
          this.stderrBuf = this.stderrBuf.slice(-16000);
        }
      });

      child.on('error', (err) => {
        this.ready = false;
        if (this.proc === child) this.proc = null;
        this._failPendingAll(`桌面引擎启动失败: ${err.message}`, 'RPC_START_FAILED');
        if (!settled) {
          settled = true;
          clearTimeout(timer);
          reject(new Error(`无法启动 Python 桌面引擎: ${err.message}\n命令: ${cmd} ${args.join(' ')}`));
        }
      });

      child.on('exit', (code, sig) => {
        this.ready = false;
        if (this.proc === child) this.proc = null;
        const tail = this.stderrBuf ? `\n${this.stderrBuf.slice(-2000)}` : '';
        this._failPendingAll(`桌面引擎已退出 (code=${code}, signal=${sig || 'none'})${tail}`, 'RPC_EXITED');
        if (!settled) {
          settled = true;
          clearTimeout(timer);
          reject(
            new Error(
              `桌面引擎提前退出 (code=${code})。\n命令: ${cmd} ${args.join(' ')}\n${this.stderrBuf}`
            )
          );
        } else if (this._onUnexpectedExit) {
          this._onUnexpectedExit(code, this.stderrBuf);
        }
      });
    }).finally(() => {
      this._startPromise = null;
    });

    return this._startPromise;
  }

  getInfo() {
    return {
      pid: this.pid,
      groupPid: this.groupPid,
      isProcessGroup: this.isProcessGroup,
      projectRoot: this.projectRoot,
      version: this.versionInfo,
      ready: this.ready,
    };
  }

  request({ method = 'GET', path = '/', query = null, body = null, timeoutMs = 12000 } = {}) {
    const stdin = this.proc && this.proc.stdin;
    if (
      !this.proc ||
      !this.ready ||
      !stdin ||
      stdin.destroyed ||
      stdin.writableEnded ||
      stdin.writableFinished ||
      !stdin.writable
    ) {
      return Promise.reject(new Error('桌面引擎尚未就绪'));
    }
    const id = this._nextId++;
    const frame = JSON.stringify({
      id,
      method: String(method || 'GET').toUpperCase(),
      path: String(path || '/'),
      ...(query ? { query } : {}),
      ...(body != null ? { body } : {}),
    });

    return new Promise((resolve, reject) => {
      const effectiveTimeout = Number(timeoutMs) > 0 ? Number(timeoutMs) : 30000;
      let done = false;
      const failOnce = (err) => {
        if (done) return;
        done = true;
        this._pending.delete(id);
        clearTimeout(timer);
        reject(err);
      };
      const timer = setTimeout(() => {
        failOnce(new Error('后端响应超时（可能已阻塞）'));
      }, effectiveTimeout);

      this._pending.set(id, {
        resolve: (val) => {
          if (done) return;
          done = true;
          clearTimeout(timer);
          resolve(val);
        },
        reject: failOnce,
        timer,
      });
      try {
        stdin.write(frame + '\n', 'utf8', (err) => {
          if (err) {
            this.ready = false;
            failOnce(new Error(`桌面引擎管道已关闭: ${err.message || err.code || 'write_failed'}`));
          }
        });
      } catch (err) {
        this.ready = false;
        failOnce(err);
      }
    });
  }

  async stop({
    forceKillProcessTree,
    hardKillIfStillAlive,
    isPidAlive,
    keepIntent = false,
    timeoutMs = 2000,
    reason = '桌面引擎已停止',
  } = {}) {
    const child = this.proc;
    const targetPid = this.groupPid || this.pid || (child && child.pid) || 0;
    const serverPid = this.pid || targetPid;
    const isGroup = this.isProcessGroup;
    const waitMs = Math.max(500, Number(timeoutMs) || 2000);

    if (this.isRunning()) {
      try {
        await Promise.race([
          this.request({ method: 'POST', path: '/api/cancel', body: { source: 'shutdown' }, timeoutMs: 500 }),
          new Promise((r) => setTimeout(r, 550)),
        ]);
      } catch {
        // ignore
      }
      try {
        await Promise.race([
          this.request({ method: 'POST', path: '/api/serve/stop', body: { keep_intent: keepIntent }, timeoutMs: 800 }),
          new Promise((r) => setTimeout(r, 850)),
        ]);
      } catch {
        // ignore
      }
    }

    this.ready = false;
    this._failPendingAll(reason, 'RPC_STOPPED');
    try {
      if (child && child.stdin && !child.stdin.destroyed && !child.stdin.writableEnded) {
        child.stdin.end();
      }
    } catch {
      // ignore
    }

    if (isPidAlive) {
      const deadline = Date.now() + waitMs;
      while (Date.now() < deadline) {
        const alive = isPidAlive(serverPid) || (targetPid !== serverPid && isPidAlive(targetPid));
        if (!alive) break;
        await new Promise((r) => setTimeout(r, 100));
      }
      if ((isPidAlive(serverPid) || isPidAlive(targetPid)) && forceKillProcessTree) {
        forceKillProcessTree(targetPid || serverPid, isGroup);
        if (serverPid && serverPid !== targetPid) {
          forceKillProcessTree(serverPid, false);
        }
        await new Promise((r) => setTimeout(r, 350));
        if (hardKillIfStillAlive) {
          hardKillIfStillAlive(targetPid || serverPid, isGroup);
          if (serverPid && serverPid !== targetPid) {
            hardKillIfStillAlive(serverPid, false);
          }
        }
      }
    } else if (child && child.exitCode === null) {
      await new Promise((resolve) => {
        let done = false;
        const finish = () => {
          if (done) return;
          done = true;
          clearTimeout(timer);
          resolve();
        };
        const timer = setTimeout(() => {
          try {
            child.kill('SIGTERM');
          } catch {
            // ignore
          }
          setTimeout(() => {
            if (child.exitCode === null) {
              try {
                child.kill('SIGKILL');
              } catch {
                // ignore
              }
            }
            finish();
          }, 300);
        }, waitMs);
        child.once('exit', finish);
        child.once('close', finish);
      });
    }

    this._failPendingAll(reason, 'RPC_STOPPED');
    this.proc = null;
    this.ready = false;
    this.pid = 0;
    this.groupPid = 0;
    this.isProcessGroup = false;
  }
}

module.exports = { RpcBridge };
