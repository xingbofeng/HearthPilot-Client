import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  getCardPortraitUrls,
  getCardRenderUrls,
  resolveHeroArtCardId,
  resolveHeroPowerArtCardId,
} from '../utils/hearthstoneArt';
import {
  computeSettledStepBoard,
  computeTopDownBattlefieldLayout,
  formatPlayerRoundLong,
  isOpponentStep,
  resolveTopDownCombatArc,
  toPlayerRound,
  type DyingMinionGhost,
  type Point2DPct,
  type TopDownCombatArc,
} from '../utils/replayTrajectory';
import type {
  SampleBoardMinion,
  SampleHandCard,
  SampleMatchDetail,
  SampleStepRecord,
} from '../types';

export type ReplayCameraView = '3d' | '2d';

export interface ReplaySandtable3DProps {
  detail: SampleMatchDetail;
  step: SampleStepRecord;
  nextStep?: SampleStepRecord;
  cameraView?: ReplayCameraView;
  resetSignal: number;
}

interface HoveredCardInfo {
  cardId: string;
  nameZh: string;
  posSide: 'left' | 'right';
}

interface VfxParticle {
  x: number;
  y: number;
  vx: number;
  vy: number;
  size: number;
  elapsedMs: number;
  durationMs: number;
  color: string;
  gravity: number;
  drag: number;
}

interface VfxShockwave {
  x: number;
  y: number;
  startR: number;
  maxR: number;
  elapsedMs: number;
  durationMs: number;
  color: string;
  lineWidth: number;
}

interface VfxSlash {
  x: number;
  y: number;
  angle: number;
  len: number;
  elapsedMs: number;
  durationMs: number;
  color: string;
}

interface DamageSplatState {
  xPct: number;
  yPct: number;
  amount: number;
  key: number;
}

interface TurnBannerState {
  kind: 'end' | 'start';
  title: string;
  subtitle: string;
  key: number;
}

function MultiFallbackImg({
  urls,
  alt,
  className,
  fallbackText,
}: {
  urls: string[];
  alt: string;
  className?: string;
  fallbackText?: string;
}) {
  const [idx, setIdx] = useState(0);
  const urlKey = urls[0] || '';
  useEffect(() => setIdx(0), [urlKey]);
  const src = idx < urls.length ? urls[idx] : '';
  if (!src) {
    return (
      <div className="hs-bf-art-fallback">
        <span>{(fallbackText || alt || '?').slice(0, 4)}</span>
      </div>
    );
  }
  return (
    <img
      src={src}
      alt={alt}
      className={className}
      draggable={false}
      onError={() => setIdx((i) => i + 1)}
    />
  );
}

function HsStatBadge({
  kind,
  value,
  state = 'normal',
  className = '',
}: {
  kind: 'atk' | 'hp' | 'armor' | 'mana';
  value: number | string;
  state?: 'normal' | 'damaged' | 'buffed';
  className?: string;
}) {
  return (
    <div className={`hs-bf-gem is-${kind} state-${state} ${className}`}>
      {kind === 'hp' && (
        <svg viewBox="0 0 40 48" className="hs-bf-gem-svg" aria-hidden="true">
          <defs>
            <radialGradient id="hsBloodGrad" cx="35%" cy="35%" r="70%">
              <stop offset="0%" stopColor="#fca5a5" />
              <stop offset="45%" stopColor="#dc2626" />
              <stop offset="100%" stopColor="#7f1d1d" />
            </radialGradient>
          </defs>
          <path
            d="M20 2 C28 14, 38 24, 38 33 C38 42, 30 46, 20 46 C10 46, 2 42, 2 33 C2 24, 12 14, 20 2 Z"
            fill="url(#hsBloodGrad)"
            stroke="#fecaca"
            strokeWidth="2.2"
          />
        </svg>
      )}
      {kind === 'atk' && (
        <svg viewBox="0 0 44 44" className="hs-bf-gem-svg" aria-hidden="true">
          <defs>
            <radialGradient id="hsAtkGrad" cx="35%" cy="32%" r="68%">
              <stop offset="0%" stopColor="#fef08a" />
              <stop offset="52%" stopColor="#d97706" />
              <stop offset="100%" stopColor="#78350f" />
            </radialGradient>
          </defs>
          <path
            d="M8 36 L4 40 M14 30 L6 38 M34 6 L38 10 L18 30 L14 26 Z"
            stroke="#fde68a"
            strokeWidth="2"
            fill="#f59e0b"
          />
          <circle cx="22" cy="23" r="17" fill="url(#hsAtkGrad)" stroke="#fef3c7" strokeWidth="2.3" />
        </svg>
      )}
      {kind === 'armor' && (
        <svg viewBox="0 0 42 46" className="hs-bf-gem-svg" aria-hidden="true">
          <defs>
            <linearGradient id="hsArmorGrad" x1="0" y1="0" x2="1" y2="1">
              <stop offset="0%" stopColor="#f8fafc" />
              <stop offset="50%" stopColor="#94a3b8" />
              <stop offset="100%" stopColor="#334155" />
            </linearGradient>
          </defs>
          <path
            d="M21 3 L38 9 L35 26 C33 35, 27 41, 21 44 C15 41, 9 35, 7 26 L4 9 Z"
            fill="url(#hsArmorGrad)"
            stroke="#e2e8f0"
            strokeWidth="2.3"
          />
        </svg>
      )}
      {kind === 'mana' && (
        <svg viewBox="0 0 42 44" className="hs-bf-gem-svg" aria-hidden="true">
          <defs>
            <radialGradient id="hsManaGrad" cx="35%" cy="30%" r="70%">
              <stop offset="0%" stopColor="#7dd3fc" />
              <stop offset="55%" stopColor="#0284c7" />
              <stop offset="100%" stopColor="#1e3a8a" />
            </radialGradient>
          </defs>
          <polygon
            points="21,2 38,12 38,32 21,42 4,32 4,12"
            fill="url(#hsManaGrad)"
            stroke="#bae6fd"
            strokeWidth="2.4"
          />
        </svg>
      )}
      <span className="hs-bf-gem-num">{value}</span>
    </div>
  );
}

function DamageStarburst({ splat }: { splat: DamageSplatState | null }) {
  if (!splat) return null;
  return (
    <div
      key={splat.key}
      className="hs-bf-dmg-splat"
      style={{ left: `${splat.xPct}%`, top: `${splat.yPct}%` }}
    >
      <svg viewBox="0 0 120 120" className="hs-bf-dmg-svg" aria-hidden="true">
        <defs>
          <radialGradient id="hsDmgStarGrad" cx="50%" cy="48%" r="54%">
            <stop offset="0%" stopColor="#ef4444" />
            <stop offset="68%" stopColor="#b91c1c" />
            <stop offset="100%" stopColor="#450a0a" />
          </radialGradient>
        </defs>
        <polygon
          points="60,4 73,25 98,14 91,39 116,48 96,65 112,88 86,87 82,114 60,96 38,114 34,87 8,88 24,65 4,48 29,39 22,14 47,25"
          fill="url(#hsDmgStarGrad)"
          stroke="#fde047"
          strokeWidth="4.5"
          strokeLinejoin="round"
        />
      </svg>
      <span className="hs-bf-dmg-num">-{splat.amount}</span>
    </div>
  );
}

function buildStableMinionKeys(list: SampleBoardMinion[], prefix: string): string[] {
  const occ = new Map<string, number>();
  return list.map((m) => {
    if (m.entity_id != null) return `${prefix}-ent-${m.entity_id}`;
    const n = (occ.get(m.card_id) || 0) + 1;
    occ.set(m.card_id, n);
    return `${prefix}-cid-${m.card_id}-${n}`;
  });
}

export const ReplaySandtable3D: React.FC<ReplaySandtable3DProps> = ({
  detail,
  step,
  nextStep,
  resetSignal,
}) => {
  const [isDark, setIsDark] = useState<boolean>(
    () =>
      typeof document !== 'undefined' &&
      document.documentElement.getAttribute('data-theme') === 'dark',
  );
  const [hoveredCard, setHoveredCard] = useState<HoveredCardInfo | null>(null);
  const [isSettled, setIsSettled] = useState<boolean>(false);
  const [boardParting, setBoardParting] = useState<boolean>(false);
  const [activeDying, setActiveDying] = useState<DyingMinionGhost[]>([]);
  const [damageSplat, setDamageSplat] = useState<DamageSplatState | null>(null);
  const [endTurnPhase, setEndTurnPhase] = useState<'idle' | 'pressing' | 'flipped'>('idle');
  const [turnWaveKey, setTurnWaveKey] = useState<number>(0);
  const [turnBanner, setTurnBanner] = useState<TurnBannerState | null>(null);
  const [manaRefillPulse, setManaRefillPulse] = useState(false);
  const [flyingGhost, setFlyingGhost] = useState<{
    cardId: string;
    nameZh: string;
    from: Point2DPct;
    to: Point2DPct;
    key: number;
  } | null>(null);

  const stageRef = useRef<HTMLDivElement | null>(null);
  const shakeWrapRef = useRef<HTMLDivElement | null>(null);
  const vfxCanvasRef = useRef<HTMLCanvasElement | null>(null);
  const entityDomRefs = useRef<Map<string, HTMLDivElement>>(new Map());
  const prevTurnRef = useRef<number | null>(null);
  const prevSideRef = useRef<'me' | 'opponent' | null>(null);
  const prevMatchIdRef = useRef<string>('');

  const setEntityRef = useCallback(
    (key: string) => (el: HTMLDivElement | null) => {
      if (el) entityDomRefs.current.set(key, el);
      else entityDomRefs.current.delete(key);
    },
    [],
  );

  useEffect(() => {
    if (typeof document === 'undefined') return;
    const sync = () =>
      setIsDark(document.documentElement.getAttribute('data-theme') === 'dark');
    sync();
    const mo = new MutationObserver(sync);
    mo.observe(document.documentElement, {
      attributes: true,
      attributeFilter: ['data-theme'],
    });
    return () => mo.disconnect();
  }, []);

  const preMe = step.board?.me;
  const preOpp = step.board?.opponent;
  const preLayout = useMemo(
    () => computeTopDownBattlefieldLayout(preMe, preOpp),
    [preMe, preOpp],
  );

  const isOppStep = isOpponentStep(step);
  const recommendedText = isOppStep ? '' : step.candidates?.[0]?.action || '';
  const actualText = step.action_text || '';
  const hasDivergence = Boolean(
    !isOppStep && recommendedText && actualText && recommendedText.trim() !== actualText.trim(),
  );

  const rawActualArc = useMemo(
    () =>
      resolveTopDownCombatArc(actualText, preMe, preOpp, preLayout, step.action_type, {
        actor: isOppStep ? 'opponent' : 'me',
        cardId: step.extra?.card_id,
        cardType: step.extra?.card_type,
      }),
    [
      actualText,
      isOppStep,
      preLayout,
      preMe,
      preOpp,
      step.action_type,
      step.extra?.card_id,
      step.extra?.card_type,
    ],
  );

  const settled = useMemo(
    () => computeSettledStepBoard(step, nextStep, rawActualArc, preLayout),
    [nextStep, preLayout, rawActualArc, step],
  );

  // Aim minion summon flight directly into the exact post-parting slot where the new minion spawns!
  const actualArc: TopDownCombatArc | null = useMemo(() => {
    if (!rawActualArc) return null;
    if (rawActualArc.kind === 'slam' && settled.exactSlamPoint) {
      return { ...rawActualArc, to: settled.exactSlamPoint };
    }
    return rawActualArc;
  }, [rawActualArc, settled.exactSlamPoint]);

  const aiArc: TopDownCombatArc | null = useMemo(
    () =>
      hasDivergence
        ? resolveTopDownCombatArc(recommendedText, preMe, preOpp, preLayout)
        : null,
    [hasDivergence, preLayout, preMe, preOpp, recommendedText],
  );

  // ==========================================================================
  // Deliberate Hearthstone Combat, Minion-Spawn, Death-Shatter & End-Turn Engine
  // ==========================================================================
  useEffect(() => {
    const stageEl = stageRef.current;
    const shakeEl = shakeWrapRef.current;
    const canvas = vfxCanvasRef.current;
    if (!stageEl || !shakeEl || !canvas) return;

    // Purge any orphaned imperative flying-card DOM nodes left across HMR or interrupted slams
    stageEl
      .querySelectorAll('.hs-bf-flying-card:not([data-react-flying="1"])')
      .forEach((orphan) => orphan.remove());

    let disposed = false;
    let rafId = 0;
    let lastFrameMs = performance.now();
    const timers: number[] = [];

    const sameMatch = prevMatchIdRef.current === detail.match_id;
    const prevTurn = sameMatch ? prevTurnRef.current : null;
    const prevSide = sameMatch ? prevSideRef.current : null;
    const curRound = toPlayerRound(step.turn, step.phase);
    const curSide: 'me' | 'opponent' = isOppStep ? 'opponent' : 'me';
    prevMatchIdRef.current = detail.match_id;
    prevTurnRef.current = curRound;
    prevSideRef.current = curSide;
    const turnChanged =
      prevTurn !== null &&
      curRound > 0 &&
      (curRound !== prevTurn || (prevSide !== null && prevSide !== curSide));

    // Start step in pre-impact stage (card lifts out of hand immediately if card play!)
    setIsSettled(!actualArc || actualArc.kind === 'end_turn');
    setBoardParting(false);
    setActiveDying([]);
    setDamageSplat(null);
    setFlyingGhost(null);
    setManaRefillPulse(false);

    if (actualArc?.kind !== 'end_turn') {
      setEndTurnPhase(isOppStep ? 'flipped' : 'idle');
    }

    if (turnChanged && actualArc?.kind !== 'end_turn') {
      setTurnBanner({
        kind: isOppStep ? 'end' : 'start',
        title: isOppStep ? '对手回合' : formatPlayerRoundLong(step.turn, step.phase),
        subtitle: isOppStep
          ? `${formatPlayerRoundLong(step.turn, step.phase)} · 敌方行动中`
          : `法力水晶充能 ${preMe?.mana ?? 0}/${preMe?.max_mana ?? 0} · 我方行动`,
        key: Date.now(),
      });
      setManaRefillPulse(!isOppStep);
      timers.push(
        window.setTimeout(() => {
          if (!disposed) {
            setTurnBanner(null);
            setManaRefillPulse(false);
          }
        }, 1250),
      );
    } else if (actualArc?.kind !== 'end_turn') {
      setTurnBanner(null);
    }

    if (!actualArc) {
      return () => {
        disposed = true;
        setFlyingGhost(null);
        timers.forEach((t) => window.clearTimeout(t));
      };
    }

    const particles: VfxParticle[] = [];
    const waves: VfxShockwave[] = [];
    const slashes: VfxSlash[] = [];
    let shakeAmp = 0;
    let shakeRemainMs = 0;
    let shakeTotalMs = 1;

    let projectile: {
      sx: number;
      sy: number;
      tx: number;
      ty: number;
      startMs: number;
      durMs: number;
      color: string;
      trailAccumMs: number;
    } | null = null;

    let chargeRing: {
      x: number;
      y: number;
      startMs: number;
      durMs: number;
      color: string;
    } | null = null;

    const syncCanvasSize = () => {
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      const rect = stageEl.getBoundingClientRect();
      const w = Math.max(320, rect.width);
      const h = Math.max(180, rect.height);
      if (
        canvas.width !== Math.round(w * dpr) ||
        canvas.height !== Math.round(h * dpr)
      ) {
        canvas.width = Math.round(w * dpr);
        canvas.height = Math.round(h * dpr);
      }
      return { w, h, dpr };
    };

    const pctToPx = (p: Point2DPct, w: number, h: number) => ({
      x: (p.x / 100) * w,
      y: (p.y / 100) * h,
    });

    const triggerScreenShake = (ampPx: number, durationMs = 440) => {
      shakeAmp = ampPx;
      shakeRemainMs = durationMs;
      shakeTotalMs = durationMs;
    };

    const commitBoardSettlement = () => {
      if (disposed) return;
      setIsSettled(true);
      setFlyingGhost(null);
      if (settled.dyingMinions.length > 0) {
        setActiveDying(settled.dyingMinions);
        timers.push(
          window.setTimeout(() => {
            if (!disposed) setActiveDying([]);
          }, 680),
        );
      }
    };

    const spawnImpactExplosion = (
      px: number,
      py: number,
      palette: string[],
      count: number,
      maxRadius: number,
      addSlash: boolean,
    ) => {
      waves.push({
        x: px,
        y: py,
        startR: 10,
        maxR: maxRadius,
        elapsedMs: 0,
        durationMs: 760,
        color: palette[0],
        lineWidth: 6,
      });
      waves.push({
        x: px,
        y: py,
        startR: 5,
        maxR: maxRadius * 0.72,
        elapsedMs: 0,
        durationMs: 580,
        color: palette[1] || '#ffffff',
        lineWidth: 3.5,
      });
      if (addSlash) {
        slashes.push({
          x: px,
          y: py,
          angle: -Math.PI / 4,
          len: maxRadius * 1.05,
          elapsedMs: 0,
          durationMs: 480,
          color: '#fef08a',
        });
        slashes.push({
          x: px,
          y: py,
          angle: Math.PI / 5,
          len: maxRadius * 0.82,
          elapsedMs: 0,
          durationMs: 420,
          color: '#fca5a5',
        });
      }
      for (let i = 0; i < count; i++) {
        const ang = (Math.PI * 2 * i) / count + (Math.random() - 0.5) * 0.36;
        const spd = 110 + Math.random() * 260;
        particles.push({
          x: px,
          y: py,
          vx: Math.cos(ang) * spd,
          vy: Math.sin(ang) * spd - 45,
          size: 3.0 + Math.random() * 4.6,
          elapsedMs: 0,
          durationMs: 680 + Math.random() * 420,
          color: palette[i % palette.length],
          gravity: 260,
          drag: 2.4,
        });
      }
    };

    const triggerTargetJolt = (targetKey?: string, dxPx = 0, dyPx = -12) => {
      if (!targetKey) return;
      const el = entityDomRefs.current.get(targetKey);
      if (!el) return;
      const norm = Math.hypot(dxPx, dyPx) || 1;
      const jx = (dxPx / norm) * 16;
      const jy = (dyPx / norm) * 16;
      el.animate(
        [
          { transform: 'translate(-50%, -50%) scale(1)', filter: 'brightness(1)' },
          {
            transform: `translate(calc(-50% + ${jx.toFixed(1)}px), calc(-50% + ${jy.toFixed(1)}px)) scale(0.9)`,
            filter: 'brightness(2.4) saturate(1.4)',
            offset: 0.16,
          },
          {
            transform: `translate(calc(-50% + ${(jx * 0.85).toFixed(1)}px), calc(-50% + ${(jy * 0.85).toFixed(1)}px)) scale(0.93)`,
            filter: 'brightness(1.85)',
            offset: 0.34,
          },
          {
            transform: `translate(calc(-50% - ${(jx * 0.38).toFixed(1)}px), calc(-50% - ${(jy * 0.38).toFixed(1)}px)) scale(1.06)`,
            filter: 'brightness(1.2)',
            offset: 0.66,
          },
          { transform: 'translate(-50%, -50%) scale(1)', filter: 'brightness(1)' },
        ],
        { duration: 640, easing: 'cubic-bezier(0.22, 1, 0.36, 1)' },
      );
    };

    const startLoop = () => {
      if (!rafId && !disposed) {
        lastFrameMs = performance.now();
        rafId = window.requestAnimationFrame(stepVfxFrame);
      }
    };

    const stepVfxFrame = (now: number) => {
      rafId = 0;
      if (disposed) return;
      const dtMs = Math.min(40, Math.max(1, now - lastFrameMs));
      const dtSec = dtMs / 1000;
      lastFrameMs = now;

      const { w, h, dpr } = syncCanvasSize();
      const ctx = canvas.getContext('2d');
      if (!ctx) return;

      ctx.save();
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.clearRect(0, 0, w, h);

      if (shakeRemainMs > 0) {
        shakeRemainMs = Math.max(0, shakeRemainMs - dtMs);
        const decay = Math.pow(shakeRemainMs / shakeTotalMs, 1.45);
        const curAmp = shakeAmp * decay;
        const osc = Math.sin(now * 0.055);
        const sx = (Math.random() - 0.5) * 1.4 * curAmp + osc * curAmp * 0.55;
        const sy = (Math.random() - 0.5) * 1.4 * curAmp - osc * curAmp * 0.45;
        shakeEl.style.transform = `translate3d(${sx.toFixed(1)}px, ${sy.toFixed(1)}px, 0)`;
      } else {
        shakeEl.style.transform = 'translate3d(0, 0, 0)';
      }

      if (chargeRing) {
        const p = Math.min(1, (now - chargeRing.startMs) / chargeRing.durMs);
        const r = 46 * (1 - p * 0.55);
        ctx.save();
        ctx.globalAlpha = Math.sin(p * Math.PI) * 0.85;
        ctx.strokeStyle = chargeRing.color;
        ctx.lineWidth = 4;
        ctx.beginPath();
        ctx.arc(chargeRing.x, chargeRing.y, r, 0, Math.PI * 2);
        ctx.stroke();
        ctx.restore();
        if (p >= 1) chargeRing = null;
      }

      if (projectile) {
        const t = Math.min(1, (now - projectile.startMs) / projectile.durMs);
        const ease = t < 0.5 ? 2 * t * t : 1 - Math.pow(-2 * t + 2, 2) / 2;
        const midX = (projectile.sx + projectile.tx) * 0.5;
        const midY = Math.min(projectile.sy, projectile.ty) - 56;
        const inv = 1 - ease;
        const cx =
          inv * inv * projectile.sx +
          2 * inv * ease * midX +
          ease * ease * projectile.tx;
        const cy =
          inv * inv * projectile.sy +
          2 * inv * ease * midY +
          ease * ease * projectile.ty;

        projectile.trailAccumMs += dtMs;
        while (projectile.trailAccumMs >= 14) {
          projectile.trailAccumMs -= 14;
          particles.push({
            x: cx + (Math.random() - 0.5) * 12,
            y: cy + (Math.random() - 0.5) * 12,
            vx: (Math.random() - 0.5) * 65,
            vy: (Math.random() - 0.5) * 65,
            size: 3.8 + Math.random() * 4.2,
            elapsedMs: 0,
            durationMs: 360,
            color: projectile.color,
            gravity: 30,
            drag: 2.0,
          });
        }

        const orbGrad = ctx.createRadialGradient(cx, cy, 3, cx, cy, 26);
        orbGrad.addColorStop(0, '#ffffff');
        orbGrad.addColorStop(0.42, projectile.color);
        orbGrad.addColorStop(1, 'rgba(56, 189, 248, 0)');
        ctx.fillStyle = orbGrad;
        ctx.beginPath();
        ctx.arc(cx, cy, 26, 0, Math.PI * 2);
        ctx.fill();

        if (t >= 1) {
          const hitX = projectile.tx;
          const hitY = projectile.ty;
          projectile = null;
          triggerScreenShake(9.5, 440);
          spawnImpactExplosion(
            hitX,
            hitY,
            ['#38bdf8', '#fde047', '#c084fc', '#ffffff'],
            36,
            86,
            false,
          );
          triggerTargetJolt(
            actualArc.targetEntityKey,
            hitX - pctToPx(actualArc.from, w, h).x,
            hitY - pctToPx(actualArc.from, w, h).y,
          );
          commitBoardSettlement();
          if (actualArc.damage) {
            setDamageSplat({
              xPct: actualArc.to.x,
              yPct: actualArc.to.y,
              amount: actualArc.damage,
              key: Date.now(),
            });
          }
        }
      }

      for (let i = waves.length - 1; i >= 0; i--) {
        const sw = waves[i];
        sw.elapsedMs += dtMs;
        const p = Math.min(1, sw.elapsedMs / sw.durationMs);
        const curR = sw.startR + (sw.maxR - sw.startR) * (1 - Math.pow(1 - p, 3));
        ctx.save();
        ctx.globalAlpha = Math.max(0, Math.pow(1 - p, 1.3));
        ctx.strokeStyle = sw.color;
        ctx.lineWidth = sw.lineWidth * (1 - p * 0.55);
        ctx.beginPath();
        ctx.arc(sw.x, sw.y, curR, 0, Math.PI * 2);
        ctx.stroke();
        ctx.restore();
        if (sw.elapsedMs >= sw.durationMs) waves.splice(i, 1);
      }

      for (let i = slashes.length - 1; i >= 0; i--) {
        const sl = slashes[i];
        sl.elapsedMs += dtMs;
        const p = Math.min(1, sl.elapsedMs / sl.durationMs);
        ctx.save();
        ctx.translate(sl.x, sl.y);
        ctx.rotate(sl.angle);
        ctx.globalAlpha = Math.max(0, 1 - p);
        ctx.fillStyle = sl.color;
        ctx.beginPath();
        ctx.ellipse(
          0,
          0,
          sl.len * (0.55 + p * 0.5),
          6.2 * (1 - p * 0.72),
          0,
          0,
          Math.PI * 2,
        );
        ctx.fill();
        ctx.restore();
        if (sl.elapsedMs >= sl.durationMs) slashes.splice(i, 1);
      }

      for (let i = particles.length - 1; i >= 0; i--) {
        const pt = particles[i];
        pt.elapsedMs += dtMs;
        const damp = Math.exp(-pt.drag * dtSec);
        pt.vx *= damp;
        pt.vy = pt.vy * damp + pt.gravity * dtSec;
        pt.x += pt.vx * dtSec;
        pt.y += pt.vy * dtSec;
        const alpha = Math.max(0, 1 - pt.elapsedMs / pt.durationMs);
        ctx.save();
        ctx.globalAlpha = alpha;
        ctx.fillStyle = pt.color;
        ctx.shadowColor = pt.color;
        ctx.shadowBlur = 9;
        ctx.beginPath();
        ctx.arc(pt.x, pt.y, pt.size * (0.35 + alpha * 0.65), 0, Math.PI * 2);
        ctx.fill();
        ctx.restore();
        if (pt.elapsedMs >= pt.durationMs) particles.splice(i, 1);
      }

      ctx.restore();

      if (
        chargeRing ||
        projectile ||
        waves.length > 0 ||
        slashes.length > 0 ||
        particles.length > 0 ||
        shakeRemainMs > 0
      ) {
        rafId = window.requestAnimationFrame(stepVfxFrame);
      }
    };

    const { w, h } = syncCanvasSize();
    const fromPx = pctToPx(actualArc.from, w, h);
    const toPx = pctToPx(actualArc.to, w, h);
    const dx = toPx.x - fromPx.x;
    const dy = toPx.y - fromPx.y;

    // 1. ATTACK: Wind-Up -> Lunge -> Hit-Stop Impact (settles HP, Divine Shield pop & Skull Death!)
    if (actualArc.kind === 'attack') {
      const attackerEl = actualArc.sourceEntityKey
        ? entityDomRefs.current.get(actualArc.sourceEntityKey)
        : null;
      const dist = Math.hypot(dx, dy) || 1;
      const windX = (-dx / dist) * 24;
      const windY = (-dy / dist) * 24;
      const strikeX = dx * 0.78;
      const strikeY = dy * 0.78;

      chargeRing = {
        x: fromPx.x,
        y: fromPx.y,
        startMs: performance.now(),
        durMs: 360,
        color: '#fde047',
      };
      startLoop();

      if (attackerEl) {
        attackerEl.style.zIndex = '48';
        const anim = attackerEl.animate(
          [
            {
              transform: 'translate(-50%, -50%) scale(1) rotate(0deg)',
              filter: 'drop-shadow(0 7px 11px rgba(0,0,0,0.55))',
            },
            {
              transform: `translate(calc(-50% + ${windX.toFixed(1)}px), calc(-50% + ${windY.toFixed(1)}px)) scale(1.28) rotate(-5deg)`,
              filter:
                'drop-shadow(0 22px 24px rgba(0,0,0,0.78)) brightness(1.15)',
              offset: 0.3,
            },
            {
              transform: `translate(calc(-50% + ${strikeX.toFixed(1)}px), calc(-50% + ${strikeY.toFixed(1)}px)) scale(1.32) rotate(3deg)`,
              filter:
                'drop-shadow(0 10px 16px rgba(0,0,0,0.7)) brightness(1.28)',
              offset: 0.44,
            },
            {
              transform: `translate(calc(-50% + ${(strikeX * 0.95).toFixed(1)}px), calc(-50% + ${(strikeY * 0.95).toFixed(1)}px)) scale(1.26) rotate(1deg)`,
              filter: 'drop-shadow(0 12px 18px rgba(0,0,0,0.7)) brightness(1.12)',
              offset: 0.58,
            },
            {
              transform: `translate(calc(-50% + ${(windX * 0.22).toFixed(1)}px), calc(-50% + ${(windY * 0.22).toFixed(1)}px)) scale(0.97) rotate(0deg)`,
              offset: 0.84,
            },
            {
              transform: 'translate(-50%, -50%) scale(1) rotate(0deg)',
              filter: 'drop-shadow(0 7px 11px rgba(0,0,0,0.55))',
            },
          ],
          { duration: 1220, easing: 'cubic-bezier(0.25, 0.9, 0.32, 1)' },
        );
        anim.onfinish = () => {
          attackerEl.style.zIndex = '';
        };
      }

      timers.push(
        window.setTimeout(() => {
          if (disposed) return;
          const dmg = actualArc.damage ?? 2;
          triggerScreenShake(Math.min(16, 7 + dmg * 1.5), 480);
          spawnImpactExplosion(
            toPx.x,
            toPx.y,
            ['#fde047', '#f97316', '#ef4444', '#ffffff'],
            42,
            92,
            true,
          );
          triggerTargetJolt(actualArc.targetEntityKey, dx, dy);
          commitBoardSettlement();
          setDamageSplat({
            xPct: actualArc.to.x,
            yPct: actualArc.to.y,
            amount: dmg,
            key: Date.now(),
          });
          startLoop();
        }, 535),
      );
    }
    // 2. MINION SLAM / WEAPON EQUIP: Card leaves hand -> Minions slide open -> 640ms Slam spawns REAL Minion/Weapon!
    else if (actualArc.kind === 'slam' || actualArc.kind === 'weapon') {
      const fallbackCid =
        actualArc.cardId ||
        (actualArc.handIndex !== undefined
          ? preMe?.hand?.[actualArc.handIndex]?.card_id
          : '') ||
        '';
      setFlyingGhost({
        cardId: fallbackCid,
        nameZh: actualArc.label,
        from: actualArc.from,
        to: actualArc.to,
        key: Date.now(),
      });

      if (actualArc.kind === 'slam') {
        timers.push(
          window.setTimeout(() => {
            if (!disposed) setBoardParting(true);
          }, 170),
        );
      }

      // Exact slam moment (640ms): flying card lands & immediately transforms into the real board minion / weapon!
      timers.push(
        window.setTimeout(() => {
          if (disposed) return;
          commitBoardSettlement();
          triggerScreenShake(actualArc.kind === 'weapon' ? 9.5 : 8.5, 420);
          spawnImpactExplosion(
            toPx.x,
            toPx.y,
            actualArc.kind === 'weapon'
              ? ['#fde047', '#fb923c', '#e2e8f0']
              : ['#fcd34d', '#d97706', '#fef3c7'],
            34,
            82,
            false,
          );
          if (actualArc.kind === 'weapon') {
            triggerTargetJolt(
              actualArc.actor === 'opponent' ? 'opp-weapon' : 'my-weapon',
              0,
              actualArc.actor === 'opponent' ? -12 : 12,
            );
          }
          startLoop();
        }, 640),
      );
    }
    // 3. SPELL / HERO POWER: Charge -> Curved Comet -> Detonation & Board Settlement (summons Ghoul / buffs / kills!)
    else if (actualArc.kind === 'spell' || actualArc.kind === 'power') {
      const orbColor = actualArc.kind === 'power' ? '#f59e0b' : '#38bdf8';
      chargeRing = {
        x: fromPx.x,
        y: fromPx.y,
        startMs: performance.now(),
        durMs: 260,
        color: orbColor,
      };
      startLoop();

      timers.push(
        window.setTimeout(() => {
          if (disposed) return;
          projectile = {
            sx: fromPx.x,
            sy: fromPx.y,
            tx: toPx.x,
            ty: toPx.y,
            startMs: performance.now(),
            durMs: 480,
            color: orbColor,
            trailAccumMs: 0,
          };
          startLoop();
        }, 250),
      );
    }
    // 4. END TURN: Mechanical Lever Press -> 180° Drum Flip -> Battle-Line Wave + Turn Banner
    else if (actualArc.kind === 'end_turn') {
      const oppEnding = actualArc.actor === 'opponent';
      setEndTurnPhase('pressing');
      chargeRing = {
        x: toPx.x,
        y: toPx.y,
        startMs: performance.now(),
        durMs: 260,
        color: oppEnding ? '#38bdf8' : '#fde047',
      };
      startLoop();

      timers.push(
        window.setTimeout(() => {
          if (disposed) return;
          setEndTurnPhase(oppEnding ? 'idle' : 'flipped');
          setTurnWaveKey(Date.now());
          setTurnBanner({
            kind: oppEnding ? 'start' : 'end',
            title: oppEnding ? '对手回合结束' : '回合结束',
            subtitle: oppEnding
              ? `${formatPlayerRoundLong(step.turn, step.phase)}对手行动完毕 · 轮到我方回合`
              : `${formatPlayerRoundLong(step.turn, step.phase)}行动完毕 · 移交对手回合`,
            key: Date.now(),
          });
          triggerScreenShake(6.5, 380);
          spawnImpactExplosion(
            toPx.x,
            toPx.y,
            oppEnding
              ? ['#38bdf8', '#fde047', '#34d399', '#ffffff']
              : ['#fde047', '#34d399', '#f59e0b', '#ffffff'],
            32,
            78,
            false,
          );
          startLoop();
        }, 260),
      );

      timers.push(
        window.setTimeout(() => {
          if (!disposed) setTurnBanner(null);
        }, 1650),
      );
    }

    return () => {
      disposed = true;
      if (rafId) window.cancelAnimationFrame(rafId);
      timers.forEach((t) => window.clearTimeout(t));
      setFlyingGhost(null);
      shakeEl.style.transform = 'translate3d(0, 0, 0)';
    };
  }, [
    actualArc,
    detail.match_id,
    isOppStep,
    preMe?.hand,
    preMe?.mana,
    preMe?.max_mana,
    resetSignal,
    settled.dyingMinions,
    step.phase,
    step.step_index,
    step.turn,
  ]);

  // Select active board state (`isSettled` shows true post-action minions/weapons/HP; pre-impact already removes lifted card from hand!)
  const isCardLiftingFromHand =
    !isSettled &&
    actualArc?.actor !== 'opponent' &&
    actualArc?.handIndex !== undefined &&
    (actualArc.kind === 'slam' ||
      actualArc.kind === 'weapon' ||
      actualArc.kind === 'spell');

  const isCardLiftingFromOppHand =
    !isSettled &&
    actualArc?.actor === 'opponent' &&
    actualArc?.oppHandIndex !== undefined &&
    (actualArc.kind === 'slam' ||
      actualArc.kind === 'weapon' ||
      actualArc.kind === 'spell');

  const displayMe = isSettled ? settled.settledMe : preMe;
  const displayOpp = isSettled ? settled.settledOpp : preOpp;
  const displayMyBoard = displayMe?.board || [];
  const displayOppBoard = displayOpp?.board || [];

  // Smoothly remove the card from bottom hand the instant it launches into the air!
  const displayMyHand: SampleHandCard[] = useMemo(() => {
    if (isSettled) return settled.settledMe?.hand || [];
    const rawHand = preMe?.hand || [];
    if (isCardLiftingFromHand && actualArc?.handIndex !== undefined) {
      return rawHand.filter((_, i) => i !== actualArc.handIndex);
    }
    return rawHand;
  }, [actualArc?.handIndex, isCardLiftingFromHand, isSettled, preMe?.hand, settled.settledMe?.hand]);

  const displayLayout = useMemo(() => {
    if (isSettled) return settled.settledLayout;
    // When `boardParting` activates at 170ms during `slam`, shift existing minions aside to open the landing gap!
    const base = computeTopDownBattlefieldLayout(
      { ...(preMe || ({} as any)), hand: displayMyHand },
      preOpp,
    );
    if (boardParting && actualArc?.kind === 'slam') {
      if (actualArc.actor === 'opponent' && settled.settledOpp) {
        const preList = preOpp?.board || [];
        const postList = settled.settledOpp.board || [];
        if (postList.length > preList.length) {
          const partedPos: Point2DPct[] = [];
          let postCursor = 0;
          for (let i = 0; i < preList.length; i++) {
            while (
              postCursor < postList.length &&
              settled.spawnedOppIndices.has(postCursor)
            ) {
              postCursor++;
            }
            partedPos.push(
              settled.settledLayout.oppMinions[postCursor] || base.oppMinions[i],
            );
            postCursor++;
          }
          return { ...base, oppMinions: partedPos };
        }
      } else if (settled.settledMe) {
        const preList = preMe?.board || [];
        const postList = settled.settledMe.board || [];
        if (postList.length > preList.length) {
          const partedPos: Point2DPct[] = [];
          let postCursor = 0;
          for (let i = 0; i < preList.length; i++) {
            while (
              postCursor < postList.length &&
              settled.spawnedMyIndices.has(postCursor)
            ) {
              postCursor++;
            }
            partedPos.push(
              settled.settledLayout.myMinions[postCursor] || base.myMinions[i],
            );
            postCursor++;
          }
          return { ...base, myMinions: partedPos };
        }
      }
    }
    return base;
  }, [
    actualArc?.actor,
    actualArc?.kind,
    boardParting,
    displayMyHand,
    isSettled,
    preMe,
    preOpp,
    settled.settledLayout,
    settled.settledMe,
    settled.settledOpp,
    settled.spawnedMyIndices,
    settled.spawnedOppIndices,
  ]);

  const oppSecretsCount =
    displayOpp?.secrets_count ?? (displayOpp?.secrets?.length || 0);
  const mySecretsCount =
    displayMe?.secrets_count ?? (displayMe?.secrets?.length || 0);

  const oppHeroCid = resolveHeroArtCardId(
    displayOpp?.card_id,
    displayOpp?.hero_class || detail.opp_class,
  );
  const myHeroCid = resolveHeroArtCardId(
    displayMe?.card_id,
    displayMe?.hero_class || detail.my_class,
  );
  const oppPowerCid = resolveHeroPowerArtCardId(
    displayOpp?.hero_power?.card_id,
    displayOpp?.hero_class || detail.opp_class,
  );
  const myPowerCid = resolveHeroPowerArtCardId(
    displayMe?.hero_power?.card_id,
    displayMe?.hero_class || detail.my_class,
  );

  // Spend mana immediately when card lifts from hand!
  const effectiveMana =
    isSettled || isCardLiftingFromHand
      ? settled.settledMe?.mana ?? displayMe?.mana ?? 0
      : displayMe?.mana ?? 0;
  const curMana = Math.max(0, Math.min(10, Number(effectiveMana)));
  const maxMana = Math.max(
    curMana,
    Math.min(10, Number(displayMe?.max_mana ?? 0)),
  );

  const aiDeltaLabel =
    step.candidates?.[0]?.winrate != null && typeof step.winrate === 'number'
      ? `+${Math.max(0, Number(step.candidates[0].winrate) - step.winrate).toFixed(1)}%`
      : 'AI 首选';

  const isTurnEndedState =
    actualArc?.kind === 'end_turn' && endTurnPhase === 'flipped';

  const oppStableKeys = useMemo(
    () => buildStableMinionKeys(displayOppBoard, 'om'),
    [displayOppBoard],
  );
  const myStableKeys = useMemo(
    () => buildStableMinionKeys(displayMyBoard, 'mm'),
    [displayMyBoard],
  );

  const renderSvgArrow = (
    arc: TopDownCombatArc,
    variant: 'actual' | 'warn' | 'ai',
    offsetPx = 0,
    faded = false,
  ) => {
    if (arc.kind === 'end_turn') {
      const ex = arc.to.x * 16;
      const ey = arc.to.y * 9;
      const stroke = variant === 'ai' ? '#10b981' : '#fde047';
      return (
        <g transform={`translate(${ex}, ${ey})`} className="hs-bf-arrow-grp">
          <ellipse
            rx="74"
            ry="38"
            fill="none"
            stroke={stroke}
            strokeWidth="4"
            strokeDasharray="12 8"
            className="hs-bf-marching-path"
          />
        </g>
      );
    }
    const x1 = arc.from.x * 16;
    const y1 = arc.from.y * 9;
    const x2 = arc.to.x * 16;
    const y2 = arc.to.y * 9;
    const mx = (x1 + x2) * 0.5 + offsetPx;
    const my = (y1 + y2) * 0.5 - 38 - Math.abs(offsetPx) * 0.4;
    const stroke =
      variant === 'ai' ? '#10b981' : variant === 'warn' ? '#f97316' : '#ef4444';
    const markerId =
      variant === 'ai'
        ? 'url(#hsBfHeadAi)'
        : variant === 'warn'
          ? 'url(#hsBfHeadWarn)'
          : 'url(#hsBfHeadRed)';

    return (
      <g
        className={`hs-bf-arrow-grp is-${variant}`}
        style={{ opacity: faded ? 0.36 : 1, transition: 'opacity 0.35s ease' }}
      >
        <path
          d={`M ${x1} ${y1} Q ${mx} ${my} ${x2} ${y2}`}
          fill="none"
          stroke="rgba(0,0,0,0.45)"
          strokeWidth="12"
          strokeLinecap="round"
        />
        <path
          d={`M ${x1} ${y1} Q ${mx} ${my} ${x2} ${y2}`}
          fill="none"
          stroke={stroke}
          strokeWidth="7.5"
          strokeDasharray={variant === 'ai' ? '14 10' : '20 11'}
          strokeLinecap="round"
          markerEnd={markerId}
          className="hs-bf-marching-path"
        />
        <g transform={`translate(${x2}, ${y2})`}>
          <circle
            r="26"
            fill="none"
            stroke={stroke}
            strokeWidth="3"
            strokeDasharray="10 7"
            className="hs-bf-reticle-spin"
          />
          <circle r="7" fill={stroke} fillOpacity="0.45" />
        </g>
      </g>
    );
  };

  return (
    <div ref={stageRef} className="hs-bf-viewport">
      <div ref={shakeWrapRef} className="hs-bf-shake-stage">
        {/* 1. Authentic Full-Bleed Top-Down Hearthstone Board Background */}
        <img
          src={isDark ? './assets/hs-board-dark.webp' : './assets/hs-board-light.webp'}
          alt=""
          className="hs-bf-board-img"
          draggable={false}
        />

        {turnWaveKey > 0 && (
          <div key={turnWaveKey} className="hs-bf-turn-wave" aria-hidden="true" />
        )}

        {/* 2. Opponent Top-Edge Fanned Card Backs */}
        <div className="hs-bf-opp-hand-layer">
          {displayLayout.oppHand.map((pos, i) => {
            if (isCardLiftingFromOppHand && actualArc?.oppHandIndex === i) return null;
            return (
              <div
                key={`oh-${i}`}
                className="hs-bf-cardback"
                style={{
                  left: `${pos.x}%`,
                  top: `${pos.y}%`,
                  transform: `translate(-50%, -42%) rotate(${pos.rotDeg}deg)`,
                }}
              >
                <div className="hs-bf-cardback-swirl" />
                <span className="hs-bf-cardback-idx">#{i + 1}</span>
              </div>
            );
          })}
        </div>

        {/* 3. Right-Wall Vertical Deck Spine Slots */}
        <div
          className="hs-bf-deck-slot"
          style={{
            left: `${displayLayout.oppDeck.x}%`,
            top: `${displayLayout.oppDeck.y}%`,
          }}
          title={`对手剩余牌库：${displayOpp?.deck_count ?? '—'} 张`}
        >
          {(displayOpp?.deck_count ?? 1) > 0 && <div className="hs-bf-deck-spine" />}
          <span className="hs-bf-deck-badge">{displayOpp?.deck_count ?? '—'}</span>
        </div>

        <div
          className="hs-bf-deck-slot"
          style={{
            left: `${displayLayout.myDeck.x}%`,
            top: `${displayLayout.myDeck.y}%`,
          }}
          title={`己方剩余牌库：${displayMe?.deck_count ?? '—'} 张`}
        >
          {(displayMe?.deck_count ?? 1) > 0 && <div className="hs-bf-deck-spine" />}
          <span className="hs-bf-deck-badge">{displayMe?.deck_count ?? '—'}</span>
        </div>

        {/* 4. Far-Right 3D 180-Degree Mechanical Flip "结束回合 / 对手回合" Lever */}
        <div
          ref={setEntityRef('end-turn')}
          className={`hs-bf-endturn-wrap phase-${endTurnPhase}`}
          style={{
            left: `${displayLayout.endTurnBtn.x}%`,
            top: `${displayLayout.endTurnBtn.y}%`,
          }}
        >
          <div className="hs-bf-endturn-flipper">
            <div className="hs-bf-endturn-face is-front">
              <span>结束回合</span>
            </div>
            <div className="hs-bf-endturn-face is-back">
              <span>对手回合</span>
            </div>
          </div>
        </div>

        {/* 5. Bottom-Right Built-In Mana Capsule & 10 Faceted Sapphire Mana Crystals */}
        <div
          className={`hs-bf-mana-ratio ${manaRefillPulse ? 'is-pulsing' : ''}`}
          style={{
            left: `${displayLayout.myManaCapsule.x}%`,
            top: `${displayLayout.myManaCapsule.y}%`,
          }}
        >
          {curMana}/{maxMana}
        </div>
        <div className={`hs-bf-mana-crystals ${manaRefillPulse ? 'is-pulsing' : ''}`}>
          {Array.from({ length: Math.min(10, maxMana) }).map((_, i) => {
            const filled = i < curMana;
            return (
              <svg
                key={i}
                viewBox="0 0 24 26"
                className={`hs-bf-crystal ${filled ? 'is-filled' : 'is-spent'}`}
              >
                <polygon
                  points="12,1 22,8 19,24 5,24 2,8"
                  fill={filled ? '#38bdf8' : 'rgba(15, 23, 42, 0.72)'}
                  stroke={filled ? '#e0f2fe' : 'rgba(148, 163, 184, 0.45)'}
                  strokeWidth="2"
                />
                {filled && (
                  <polygon points="12,3 18,9 12,15 6,9" fill="rgba(255,255,255,0.55)" />
                )}
              </svg>
            );
          })}
        </div>

        {/* 6. Opponent Hero Arch, Weapon & Hero Power */}
        <div
          ref={setEntityRef('opp-hero')}
          className="hs-bf-hero is-opp"
          style={{
            left: `${displayLayout.oppHero.x}%`,
            top: `${displayLayout.oppHero.y}%`,
          }}
          onMouseEnter={() =>
            setHoveredCard({
              cardId: oppHeroCid,
              nameZh: detail.opp_archetype || detail.opp_class_zh,
              posSide: 'right',
            })
          }
          onMouseLeave={() => setHoveredCard(null)}
        >
          {oppSecretsCount > 0 && (
            <div className="hs-bf-secrets-crown">
              {Array.from({ length: Math.min(5, oppSecretsCount) }).map((_, si) => (
                <span key={si} className="hs-bf-secret-orb">
                  ?
                </span>
              ))}
            </div>
          )}
          <div className="hs-bf-hero-arch">
            <MultiFallbackImg
              urls={getCardPortraitUrls(oppHeroCid)}
              alt={detail.opp_class_zh}
              className="hs-bf-portrait-img"
            />
            <div className="hs-bf-hero-ribbon">
              {detail.opp_archetype || detail.opp_class_zh}
            </div>
          </div>
          {(displayOpp?.atk ?? 0) > 0 && (
            <HsStatBadge kind="atk" value={displayOpp?.atk ?? 0} className="pos-bl" />
          )}
          {(displayOpp?.armor ?? 0) > 0 && (
            <HsStatBadge
              kind="armor"
              value={displayOpp?.armor ?? 0}
              className="pos-br-upper"
            />
          )}
          <HsStatBadge
            kind="hp"
            value={displayOpp?.hp ?? 30}
            state={(displayOpp?.hp ?? 30) < 30 ? 'damaged' : 'normal'}
            className="pos-br"
          />
        </div>

        {displayOpp?.weapon ? (
          <div
            ref={setEntityRef('opp-weapon')}
            className={`hs-bf-medallion is-weapon ${
              isSettled && actualArc?.kind === 'weapon' && actualArc.actor === 'opponent'
                ? 'is-spawning'
                : ''
            }`}
            style={{
              left: `${displayLayout.oppWeapon.x}%`,
              top: `${displayLayout.oppWeapon.y}%`,
            }}
            onMouseEnter={() =>
              setHoveredCard({
                cardId: displayOpp.weapon!.card_id,
                nameZh: displayOpp.weapon!.name_zh,
                posSide: 'right',
              })
            }
            onMouseLeave={() => setHoveredCard(null)}
          >
            <div className="hs-bf-medallion-disc">
              <MultiFallbackImg
                urls={getCardPortraitUrls(displayOpp.weapon.card_id)}
                alt={displayOpp.weapon.name_zh}
                className="hs-bf-portrait-img"
              />
            </div>
            <HsStatBadge kind="atk" value={displayOpp.weapon.atk} className="pos-bl-sm" />
            <HsStatBadge
              kind="armor"
              value={displayOpp.weapon.durability ?? displayOpp.weapon.hp ?? 1}
              className="pos-br-sm"
            />
          </div>
        ) : (
          <div
            ref={setEntityRef('opp-weapon')}
            className="hs-bf-weapon-socket"
            style={{
              left: `${displayLayout.oppWeapon.x}%`,
              top: `${displayLayout.oppWeapon.y}%`,
            }}
          />
        )}

        <div
          ref={setEntityRef('opp-power')}
          className={`hs-bf-medallion is-power ${
            displayOpp?.hero_power?.exhausted ? 'is-exhausted' : ''
          }`}
          style={{
            left: `${displayLayout.oppPower.x}%`,
            top: `${displayLayout.oppPower.y}%`,
          }}
          onMouseEnter={() =>
            setHoveredCard({
              cardId: oppPowerCid,
              nameZh: displayOpp?.hero_power?.name_zh || '敌方技能',
              posSide: 'left',
            })
          }
          onMouseLeave={() => setHoveredCard(null)}
        >
          <div className="hs-bf-medallion-disc">
            <MultiFallbackImg
              urls={getCardPortraitUrls(oppPowerCid)}
              alt="技能"
              className="hs-bf-portrait-img"
            />
          </div>
          <HsStatBadge
            kind="mana"
            value={displayOpp?.hero_power?.cost ?? 2}
            className="pos-top-sm"
          />
        </div>

        {/* 7. Friendly Hero Arch, Weapon & Hero Power */}
        <div
          ref={setEntityRef('my-hero')}
          className="hs-bf-hero is-my"
          style={{
            left: `${displayLayout.myHero.x}%`,
            top: `${displayLayout.myHero.y}%`,
          }}
          onMouseEnter={() =>
            setHoveredCard({
              cardId: myHeroCid,
              nameZh: detail.my_deck_name || detail.my_class_zh,
              posSide: 'right',
            })
          }
          onMouseLeave={() => setHoveredCard(null)}
        >
          {mySecretsCount > 0 && (
            <div className="hs-bf-secrets-crown">
              {Array.from({ length: Math.min(5, mySecretsCount) }).map((_, si) => (
                <span key={si} className="hs-bf-secret-orb">
                  ?
                </span>
              ))}
            </div>
          )}
          <div className="hs-bf-hero-arch">
            <MultiFallbackImg
              urls={getCardPortraitUrls(myHeroCid)}
              alt={detail.my_class_zh}
              className="hs-bf-portrait-img"
            />
            <div className="hs-bf-hero-ribbon">
              {detail.my_deck_name || detail.my_class_zh}
            </div>
          </div>
          {(displayMe?.atk ?? 0) > 0 && (
            <HsStatBadge kind="atk" value={displayMe?.atk ?? 0} className="pos-bl" />
          )}
          {(displayMe?.armor ?? 0) > 0 && (
            <HsStatBadge
              kind="armor"
              value={displayMe?.armor ?? 0}
              className="pos-br-upper"
            />
          )}
          <HsStatBadge
            kind="hp"
            value={displayMe?.hp ?? 30}
            state={(displayMe?.hp ?? 30) < 30 ? 'damaged' : 'normal'}
            className="pos-br"
          />
        </div>

        {displayMe?.weapon ? (
          <div
            ref={setEntityRef('my-weapon')}
            className={`hs-bf-medallion is-weapon ${
              isSettled && actualArc?.kind === 'weapon' ? 'is-spawning' : ''
            }`}
            style={{
              left: `${displayLayout.myWeapon.x}%`,
              top: `${displayLayout.myWeapon.y}%`,
            }}
            onMouseEnter={() =>
              setHoveredCard({
                cardId: displayMe.weapon!.card_id,
                nameZh: displayMe.weapon!.name_zh,
                posSide: 'right',
              })
            }
            onMouseLeave={() => setHoveredCard(null)}
          >
            <div className="hs-bf-medallion-disc">
              <MultiFallbackImg
                urls={getCardPortraitUrls(displayMe.weapon.card_id)}
                alt={displayMe.weapon.name_zh}
                className="hs-bf-portrait-img"
              />
            </div>
            <HsStatBadge kind="atk" value={displayMe.weapon.atk} className="pos-bl-sm" />
            <HsStatBadge
              kind="armor"
              value={displayMe.weapon.durability ?? displayMe.weapon.hp ?? 1}
              className="pos-br-sm"
            />
          </div>
        ) : (
          <div
            ref={setEntityRef('my-weapon')}
            className="hs-bf-weapon-socket"
            style={{
              left: `${displayLayout.myWeapon.x}%`,
              top: `${displayLayout.myWeapon.y}%`,
            }}
          />
        )}

        <div
          ref={setEntityRef('my-power')}
          className={`hs-bf-medallion is-power ${
            displayMe?.hero_power?.exhausted || isTurnEndedState ? 'is-exhausted' : ''
          }`}
          style={{
            left: `${displayLayout.myPower.x}%`,
            top: `${displayLayout.myPower.y}%`,
          }}
          onMouseEnter={() =>
            setHoveredCard({
              cardId: myPowerCid,
              nameZh: displayMe?.hero_power?.name_zh || '己方技能',
              posSide: 'left',
            })
          }
          onMouseLeave={() => setHoveredCard(null)}
        >
          <div className="hs-bf-medallion-disc">
            <MultiFallbackImg
              urls={getCardPortraitUrls(myPowerCid)}
              alt="技能"
              className="hs-bf-portrait-img"
            />
          </div>
          <HsStatBadge
            kind="mana"
            value={displayMe?.hero_power?.cost ?? 2}
            className="pos-top-sm"
          />
        </div>

        {/* 8. Opponent & Friendly Sculpted 2.5D Oval Hearthstone Minion Tokens */}
        {displayOppBoard.map((m: SampleBoardMinion, i: number) => {
          const pos = displayLayout.oppMinions[i];
          if (!pos) return null;
          const hpState =
            m.max_hp && m.hp < m.max_hp
              ? 'damaged'
              : m.max_hp && m.hp > m.max_hp
                ? 'buffed'
                : 'normal';
          const isOppJustSpawned = isSettled && settled.spawnedOppIndices.has(i);
          return (
            <div
              key={oppStableKeys[i]}
              ref={setEntityRef(`opp-m-${i}`)}
              className={`hs-bf-minion is-opp ${m.taunt ? 'has-taunt' : ''} ${
                isOppJustSpawned ? 'is-spawning' : ''
              } ${m.frozen ? 'is-frozen' : ''} ${m.stealth ? 'is-stealth' : ''} ${
                aiArc?.oppMinionIndex === i ? 'is-ai-target' : ''
              }`}
              style={{ left: `${pos.x}%`, top: `${pos.y}%` }}
              onMouseEnter={() =>
                setHoveredCard({
                  cardId: m.card_id,
                  nameZh: m.name_zh || m.card_id,
                  posSide: pos.x > 50 ? 'left' : 'right',
                })
              }
              onMouseLeave={() => setHoveredCard(null)}
            >
              {m.taunt && <div className="hs-bf-taunt-shield" />}
              <div className={`hs-bf-minion-oval ${m.is_location ? 'is-location' : ''}`}>
                <MultiFallbackImg
                  urls={getCardPortraitUrls(m.card_id)}
                  alt={m.name_zh}
                  className="hs-bf-portrait-img"
                />
              </div>
              <span className="hs-bf-minion-name" title={m.name_zh || m.card_id}>
                {m.name_zh || m.card_id}
              </span>
              {m.divine_shield && <div className="hs-bf-divine-dome" />}
              {(m.poisonous || m.reborn || m.windfury) && (
                <span className="hs-bf-kw-crest">
                  {m.poisonous ? '🧪' : m.reborn ? '↻' : '⚡'}
                </span>
              )}
              {m.is_location ? (
                <HsStatBadge
                  kind="armor"
                  value={m.durability ?? m.hp}
                  className="pos-bc-sm"
                />
              ) : (
                <>
                  <HsStatBadge kind="atk" value={m.atk} className="pos-bl-sm" />
                  <HsStatBadge kind="hp" value={m.hp} state={hpState} className="pos-br-sm" />
                </>
              )}
            </div>
          );
        })}

        {displayMyBoard.map((m: SampleBoardMinion, i: number) => {
          const pos = displayLayout.myMinions[i];
          if (!pos) return null;
          const hpState =
            m.max_hp && m.hp < m.max_hp
              ? 'damaged'
              : m.max_hp && m.hp > m.max_hp
                ? 'buffed'
                : 'normal';
          const isJustSpawned = isSettled && settled.spawnedMyIndices.has(i);
          const showReady = m.can_attack && !m.is_location && !isTurnEndedState;
          return (
            <div
              key={myStableKeys[i]}
              ref={setEntityRef(`my-m-${i}`)}
              className={`hs-bf-minion is-my ${m.taunt ? 'has-taunt' : ''} ${
                showReady ? 'is-ready' : ''
              } ${isJustSpawned ? 'is-spawning' : ''} ${
                m.frozen ? 'is-frozen' : ''
              } ${m.stealth ? 'is-stealth' : ''}`}
              style={{ left: `${pos.x}%`, top: `${pos.y}%` }}
              onMouseEnter={() =>
                setHoveredCard({
                  cardId: m.card_id,
                  nameZh: m.name_zh || m.card_id,
                  posSide: pos.x > 50 ? 'left' : 'right',
                })
              }
              onMouseLeave={() => setHoveredCard(null)}
            >
              {m.taunt && <div className="hs-bf-taunt-shield" />}
              <div className={`hs-bf-minion-oval ${m.is_location ? 'is-location' : ''}`}>
                <MultiFallbackImg
                  urls={getCardPortraitUrls(m.card_id)}
                  alt={m.name_zh}
                  className="hs-bf-portrait-img"
                />
              </div>
              <span className="hs-bf-minion-name" title={m.name_zh || m.card_id}>
                {m.name_zh || m.card_id}
              </span>
              {m.divine_shield && <div className="hs-bf-divine-dome" />}
              {isJustSpawned && !m.can_attack && !m.is_location && (
                <span className="hs-bf-sleep-zzz" aria-hidden="true">
                  zZz
                </span>
              )}
              {(m.poisonous || m.reborn || m.windfury) && (
                <span className="hs-bf-kw-crest">
                  {m.poisonous ? '🧪' : m.reborn ? '↻' : '⚡'}
                </span>
              )}
              {m.is_location ? (
                <HsStatBadge
                  kind="armor"
                  value={m.durability ?? m.hp}
                  className="pos-bc-sm"
                />
              ) : (
                <>
                  <HsStatBadge kind="atk" value={m.atk} className="pos-bl-sm" />
                  <HsStatBadge kind="hp" value={m.hp} state={hpState} className="pos-br-sm" />
                </>
              )}
            </div>
          );
        })}

        {/* Skull Shatter Death Ghosts for Killed Minions */}
        {activeDying.map((dm) => (
          <div
            key={dm.key}
            className="hs-bf-minion is-dying"
            style={{ left: `${dm.pos.x}%`, top: `${dm.pos.y}%` }}
            aria-hidden="true"
          >
            <div className="hs-bf-minion-oval">
              <MultiFallbackImg
                urls={getCardPortraitUrls(dm.minion.card_id)}
                alt={dm.minion.name_zh}
                className="hs-bf-portrait-img"
              />
            </div>
            <span className="hs-bf-death-skull">☠</span>
          </div>
        ))}

        {/* Pre-Slam Landing Ring (disappears once the real minion token lands at 640ms!) */}
        {actualArc?.kind === 'slam' && !isSettled && (
          <div
            className="hs-bf-summon-drop"
            style={{
              left: `${actualArc.to.x}%`,
              top: `${actualArc.to.y}%`,
            }}
          />
        )}

        {/* 9. Hearthstone Red Marching Targeting Arrow & AI Tactical Comparison Arrow */}
        {(actualArc || aiArc) && (
          <svg
            viewBox="0 0 1600 900"
            preserveAspectRatio="none"
            className="hs-bf-arrows-svg"
          >
            <defs>
              <marker
                id="hsBfHeadRed"
                markerWidth="6"
                markerHeight="6"
                refX="4.5"
                refY="3"
                orient="auto"
              >
                <path d="M0,0.4 L5.5,3 L0,5.6 L1.3,3 Z" fill="#ef4444" />
              </marker>
              <marker
                id="hsBfHeadWarn"
                markerWidth="6"
                markerHeight="6"
                refX="4.5"
                refY="3"
                orient="auto"
              >
                <path d="M0,0.4 L5.5,3 L0,5.6 L1.3,3 Z" fill="#f97316" />
              </marker>
              <marker
                id="hsBfHeadAi"
                markerWidth="6"
                markerHeight="6"
                refX="4.5"
                refY="3"
                orient="auto"
              >
                <path d="M0,0.4 L5.5,3 L0,5.6 L1.3,3 Z" fill="#10b981" />
              </marker>
            </defs>
            {actualArc &&
              !(isSettled && actualArc.kind === 'slam' && !hasDivergence) &&
              renderSvgArrow(
                actualArc,
                hasDivergence ? 'warn' : 'actual',
                0,
                isSettled && actualArc.kind !== 'attack',
              )}
            {aiArc && renderSvgArrow(aiArc, 'ai', 54)}
          </svg>
        )}

        {actualArc && actualArc.kind !== 'end_turn' && (
          <div
            className={`hs-bf-callout ${hasDivergence ? 'is-warn' : 'is-actual'}`}
            style={{
              left: `${(actualArc.from.x + actualArc.to.x) * 0.5}%`,
              top: `${Math.max(
                12,
                Math.min(
                  74,
                  actualArc.kind === 'slam'
                    ? 68
                    : (actualArc.from.y + actualArc.to.y) * 0.5 - 5,
                ),
              )}%`,
            }}
          >
            <span>实盘</span>
            <strong>{actualArc.label}</strong>
          </div>
        )}
        {aiArc && (
          <div
            className="hs-bf-callout is-ai"
            style={{
              left: `${Math.min(82, (aiArc.from.x + aiArc.to.x) * 0.5 + 6)}%`,
              top: `${Math.max(10, Math.min(68, (aiArc.from.y + aiArc.to.y) * 0.5 - 12))}%`,
            }}
          >
            <span>AI ({aiDeltaLabel})</span>
            <strong>{aiArc.label}</strong>
          </div>
        )}

        {/* 10. Flying Card Showcase & Slam Ghost (clears cleanly at 640ms as the real minion token spawns!) */}
        {!isSettled && flyingGhost && (
          <div
            key={flyingGhost.key}
            data-react-flying="1"
            className="hs-bf-flying-card"
            onAnimationEnd={() => {
              setIsSettled(true);
              setFlyingGhost(null);
            }}
            style={
              {
                '--from-x': `${flyingGhost.from.x}%`,
                '--from-y': `${flyingGhost.from.y}%`,
                '--to-x': `${flyingGhost.to.x}%`,
                '--to-y': `${flyingGhost.to.y}%`,
              } as React.CSSProperties
            }
          >
            <MultiFallbackImg
              urls={[
                ...getCardRenderUrls(flyingGhost.cardId),
                ...getCardPortraitUrls(flyingGhost.cardId),
              ]}
              alt={flyingGhost.nameZh}
            />
          </div>
        )}

        {/* 11. Hearthstone Turn-End / Turn-Start Ornate Herald Banner */}
        {turnBanner && (
          <div
            key={turnBanner.key}
            className={`hs-bf-turn-banner is-${turnBanner.kind}`}
            aria-hidden="true"
          >
            <div className="hs-bf-turn-banner-title">{turnBanner.title}</div>
            <div className="hs-bf-turn-banner-sub">{turnBanner.subtitle}</div>
          </div>
        )}

        {/* 12. dt-Normalized Particle, Shockwave, Slash & Spell Comet VFX Canvas */}
        <canvas ref={vfxCanvasRef} className="hs-bf-vfx-canvas" />

        {/* 13. Jagged Red-and-Gold Damage Starburst Splat (`-X`) */}
        <DamageStarburst splat={damageSplat} />

        {/* 14. Friendly Bottom-Edge Fanned Official Chinese Full-Render Hand Cards */}
        <div className="hs-bf-my-hand-layer">
          {displayMyHand.map((c: SampleHandCard, i: number) => {
            const pos = displayLayout.myHand[i];
            if (!pos) return null;
            const isAiPick = Boolean(
              aiArc?.cardId && aiArc.cardId === c.card_id,
            );
            return (
              <div
                key={`mh-${c.entity_id ?? `${c.card_id}-${c.slot}-${i}`}`}
                ref={setEntityRef(`hand-${i}`)}
                className={`hs-bf-hand-card ${
                  c.can_use && !isTurnEndedState ? 'is-playable' : ''
                } ${isAiPick ? 'is-ai-pick' : ''}`}
                style={
                  {
                    left: `${pos.x}%`,
                    top: `${pos.y}%`,
                    '--hand-rot': `${pos.rotDeg}deg`,
                    zIndex: 20 + i,
                  } as React.CSSProperties
                }
                onMouseEnter={() =>
                  setHoveredCard({
                    cardId: c.card_id,
                    nameZh: c.name_zh || c.card_id,
                    posSide: 'right',
                  })
                }
                onMouseLeave={() => setHoveredCard(null)}
              >
                <MultiFallbackImg
                  urls={[
                    ...getCardRenderUrls(c.card_id),
                    ...getCardPortraitUrls(c.card_id),
                  ]}
                  alt={c.name_zh || c.card_id}
                  fallbackText={`${c.cost}费 ${c.name_zh || ''}`}
                />
              </div>
            );
          })}
        </div>

        {/* 15. Full High-Res Chinese Card Preview on Hover */}
        {hoveredCard && (
          <div className={`hs-bf-hover-preview is-${hoveredCard.posSide}`}>
            <MultiFallbackImg
              urls={getCardRenderUrls(hoveredCard.cardId)}
              alt={hoveredCard.nameZh}
              fallbackText={hoveredCard.nameZh}
            />
          </div>
        )}
      </div>
    </div>
  );
};

export default ReplaySandtable3D;
