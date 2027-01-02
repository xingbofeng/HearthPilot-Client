import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { DotsSixVertical, Lock, LockOpen, Warning } from '@phosphor-icons/react';
import type { ControlPillPayload } from '../types';
import './controlPillOverlay.css';

function formatHotkeyShort(raw: string, isMac: boolean): string {
  const clean = (raw || 'Alt+R').trim();
  if (!isMac) return clean;
  return clean
    .replace(/\bAlt\b/gi, '⌥')
    .replace(/\bOption\b/gi, '⌥')
    .replace(/\bCommandOrControl\b/gi, '⌘')
    .replace(/\bCommand\b/gi, '⌘')
    .replace(/\bShift\b/gi, '⇧')
    .replace(/\bControl\b/gi, '⌃')
    .replace(/\+/g, '');
}

function CountdownRing({ remaining, total }: { remaining: number; total: number }) {
  const safeTotal = Math.max(0.5, total || 3.0);
  const ratio = Math.max(0, Math.min(1, remaining / safeTotal));
  const radius = 10.5;
  const circumference = 2 * Math.PI * radius;
  const offset = circumference * (1 - ratio);
  return (
    <span className="cp-ring" aria-hidden="true">
      <svg viewBox="0 0 26 26" width="26" height="26">
        <circle className="cp-ring-track" cx="13" cy="13" r={radius} />
        <circle
          className="cp-ring-fill"
          cx="13"
          cy="13"
          r={radius}
          strokeDasharray={circumference}
          strokeDashoffset={offset}
        />
      </svg>
      <span className="cp-ring-num">{remaining.toFixed(1)}</span>
    </span>
  );
}

export function ControlPillOverlay() {
  const [payload, setPayload] = useState<ControlPillPayload | null>(null);
  const [busyAction, setBusyAction] = useState<string>('');
  const [dragging, setDragging] = useState(false);
  const [announcement, setAnnouncement] = useState('');
  const shellRef = useRef<HTMLDivElement>(null);
  const dragOriginRef = useRef<{ x: number; y: number } | null>(null);
  const isMac = window.hsDesktop?.platform === 'darwin';

  useEffect(() => {
    document.title = 'HPC · 控制胶囊';
    return window.hsDesktop?.onControlPill?.(setPayload);
  }, []);

  useLayoutEffect(() => {
    const el = shellRef.current;
    if (!el || !payload?.visible) return;
    const syncSize = () => {
      const rect = el.getBoundingClientRect();
      const w = Math.ceil(rect.width) + 12;
      const h = Math.ceil(rect.height) + 12;
      window.hsDesktop?.controlPillLayout?.(w, h);
    };
    const ro = new ResizeObserver(syncSize);
    ro.observe(el);
    syncSize();
    return () => ro.disconnect();
  }, [payload]);

  const sendHandoff = useCallback(
    async (action: 'return_to_ai' | 'yield' | 'lock' | 'unlock' | 'toggle_lock' | 'ignore_rope') => {
      if (busyAction) return;
      setBusyAction(action);
      try {
        await window.hsDesktop?.controlHandoff?.({ action, source: 'pill' });
      } finally {
        setBusyAction('');
      }
    },
    [busyAction]
  );

  const onDragPointerDown = useCallback((e: React.PointerEvent<HTMLButtonElement>) => {
    if (e.button !== 0) return;
    e.preventDefault();
    e.currentTarget.setPointerCapture(e.pointerId);
    dragOriginRef.current = { x: e.screenX, y: e.screenY };
    setDragging(true);
  }, []);

  const onDragPointerMove = useCallback((e: React.PointerEvent<HTMLButtonElement>) => {
    const prev = dragOriginRef.current;
    if (!prev || !e.currentTarget.hasPointerCapture(e.pointerId)) return;
    const dx = e.screenX - prev.x;
    const dy = e.screenY - prev.y;
    if (Math.abs(dx) >= 1 || Math.abs(dy) >= 1) {
      dragOriginRef.current = { x: e.screenX, y: e.screenY };
      window.hsDesktop?.controlPillMove?.(dx, dy);
    }
  }, []);

  const finishDrag = useCallback(() => {
    if (!dragOriginRef.current) return;
    dragOriginRef.current = null;
    setDragging(false);
    window.hsDesktop?.controlPillCommit?.();
  }, []);

  const onDragKeyDown = useCallback((e: React.KeyboardEvent<HTMLButtonElement>) => {
    const step = 16;
    if (e.key === 'ArrowLeft') {
      e.preventDefault();
      window.hsDesktop?.controlPillMove?.(-step, 0);
      window.hsDesktop?.controlPillCommit?.();
      setAnnouncement('控制胶囊已向左移动');
    } else if (e.key === 'ArrowRight') {
      e.preventDefault();
      window.hsDesktop?.controlPillMove?.(step, 0);
      window.hsDesktop?.controlPillCommit?.();
      setAnnouncement('控制胶囊已向右移动');
    } else if (e.key === 'ArrowUp') {
      e.preventDefault();
      window.hsDesktop?.controlPillMove?.(0, -step);
      window.hsDesktop?.controlPillCommit?.();
      setAnnouncement('控制胶囊已向上移动');
    } else if (e.key === 'ArrowDown') {
      e.preventDefault();
      window.hsDesktop?.controlPillMove?.(0, step);
      window.hsDesktop?.controlPillCommit?.();
      setAnnouncement('控制胶囊已向下移动');
    }
  }, []);

  if (!payload?.visible || !payload.handoff?.enabled) return null;

  const h = payload.handoff;
  const st = h.state;
  const hk = formatHotkeyShort(h.hotkey, isMac);
  const ropeSec = h.rope_remaining_seconds != null ? Math.max(0, Math.ceil(h.rope_remaining_seconds)) : 12;

  return (
    <div className="cp-stage">
      <div className="cp-sr-only" aria-live="polite">
        {announcement}
      </div>
      <div
        ref={shellRef}
        className="cp-pill"
        data-state={st}
        data-imminent={h.imminent_return ? 'true' : undefined}
        role={st === 'rope_alert' ? 'alert' : 'status'}
        aria-live={st === 'rope_alert' ? 'assertive' : 'polite'}
      >
        <button
          type="button"
          className={`cp-drag-handle${dragging ? ' dragging' : ''}`}
          aria-label="拖动控制胶囊位置（支持方向键微调，双击复位顶部居中）"
          title="拖动移动位置 · 双击回到顶部居中"
          onPointerDown={onDragPointerDown}
          onPointerMove={onDragPointerMove}
          onPointerUp={finishDrag}
          onPointerCancel={finishDrag}
          onLostPointerCapture={finishDrag}
          onKeyDown={onDragKeyDown}
          onDoubleClick={() => void window.hsDesktop?.controlPillResetPos?.()}
        >
          <DotsSixVertical size={13} weight="bold" aria-hidden="true" />
        </button>

        {st === 'ai_executing' && (
          <>
            <span className="cp-dot cp-dot--blue" aria-hidden="true" />
            <span className="cp-text">
              <strong>AI 评测中</strong>
              <span className="cp-sep">·</span>
              <span>预计 {h.estimated_return_seconds.toFixed(1)}s 归还</span>
            </span>
            <span className="cp-hint">动鼠即接管</span>
            <button
              type="button"
              className="cp-btn cp-btn--lock"
              aria-pressed={false}
              aria-label="锁定：持续保持手动控制，直到手动解锁"
              title="一键锁定手动，AI 将暂不接管直到你点击解锁"
              disabled={Boolean(busyAction)}
              onClick={() => void sendHandoff('lock')}
            >
              <LockOpen size={12.5} weight="bold" aria-hidden="true" />
              <span>锁定</span>
            </button>
            <button
              type="button"
              className="cp-btn cp-btn--ghost"
              disabled={Boolean(busyAction)}
              onClick={() => void sendHandoff('yield')}
            >
              手动接管 {hk}
            </button>
            <span className="cp-progress-bar" aria-hidden="true" />
          </>
        )}

        {st === 'user_yield' && (
          <>
            <span className="cp-dot cp-dot--amber" aria-hidden="true" />
            <span className="cp-text">
              <strong>{h.imminent_return ? '即将继续评测' : '手动接管中'}</strong>
              <span className="cp-sep">·</span>
              <span>
                {h.imminent_return
                  ? '动鼠标取消'
                  : `空闲 ${h.idle_remaining_seconds.toFixed(1)}s 后继续`}
              </span>
            </span>
            <CountdownRing
              remaining={h.idle_remaining_seconds}
              total={h.idle_return_seconds}
            />
            <button
              type="button"
              className="cp-btn cp-btn--lock"
              aria-pressed={false}
              aria-label="锁定：停止倒计时并持续保持手动控制"
              title="一键锁定手动，不再倒计时恢复"
              disabled={Boolean(busyAction)}
              onClick={() => void sendHandoff('lock')}
            >
              <LockOpen size={12.5} weight="bold" aria-hidden="true" />
              <span>锁定</span>
            </button>
            <button
              type="button"
              className="cp-btn cp-btn--primary"
              disabled={Boolean(busyAction)}
              onClick={() => void sendHandoff('return_to_ai')}
            >
              继续评测 {hk}
            </button>
          </>
        )}

        {st === 'manual_locked' && (
          <>
            <span className="cp-icon cp-icon--violet" aria-hidden="true">
              <Lock size={13.5} weight="fill" />
            </span>
            <span className="cp-text">
              <strong>已锁定手动</strong>
              <span className="cp-sep">·</span>
              <span>AI 暂不接管</span>
            </span>
            <button
              type="button"
              className="cp-btn cp-btn--unlock"
              aria-pressed={true}
              disabled={Boolean(busyAction)}
              onClick={() => void sendHandoff('unlock')}
            >
              <LockOpen size={12.5} weight="bold" aria-hidden="true" />
              <span>解锁继续 {hk}</span>
            </button>
          </>
        )}

        {st === 'rope_alert' && (
          <>
            <span className="cp-icon cp-icon--red" aria-hidden="true">
              <Warning size={14} weight="fill" />
            </span>
            <span className="cp-text">
              <strong>炉石即将烧绳 ({ropeSec}s)</strong>
              <span className="cp-sep">·</span>
              <span>{h.manual_locked ? '已锁定手动' : '手动接管中'}</span>
            </span>
            <button
              type="button"
              className="cp-btn cp-btn--danger"
              disabled={Boolean(busyAction)}
              onClick={() => void sendHandoff(h.manual_locked ? 'unlock' : 'return_to_ai')}
            >
              {h.manual_locked ? '解锁继续' : '继续评测'}
            </button>
            <button
              type="button"
              className="cp-btn cp-btn--ghost"
              disabled={Boolean(busyAction)}
              onClick={() => void sendHandoff('ignore_rope')}
            >
              本回合忽略
            </button>
          </>
        )}

        {(st === 'opponent_idle' || st === 'disabled') && (
          <>
            <span className="cp-dot cp-dot--emerald" aria-hidden="true" />
            <span className="cp-text cp-text--muted">
              <strong>{payload.turn != null && payload.turn > 0 ? '对方回合' : '备战待命'}</strong>
              <span className="cp-sep">·</span>
              <span>光标已归还</span>
            </span>
            <button
              type="button"
              className="cp-btn cp-btn--lock cp-btn--compact"
              aria-pressed={false}
              aria-label="锁定：持续保持手动控制，切回我方回合也不接管"
              title="提前一键锁定手动，轮到我方回合时 AI 不会接管"
              disabled={Boolean(busyAction)}
              onClick={() => void sendHandoff('lock')}
            >
              <LockOpen size={12} weight="bold" aria-hidden="true" />
              <span>锁定</span>
            </button>
          </>
        )}
      </div>
    </div>
  );
}
