import React, { Suspense, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Button, Select, Space, Tag, Tooltip, Typography } from 'antd';
import {
  ArrowCounterClockwise,
  ArrowsClockwise,
  CheckCircle,
  Lightning,
  Pause,
  Play,
  SkipBack,
  SkipForward,
  Warning,
} from '@phosphor-icons/react';
import {
  computeStepTempoScore,
  formatPlayerRoundLong,
  formatPlayerRoundShort,
  formatPlayerRoundTooltip,
  isOpponentStep,
  toPlayerRound,
} from '../utils/replayTrajectory';
import type { SampleMatchDetail, SampleStepRecord } from '../types';

const LazyReplaySandtable3D = React.lazy(() => import('./ReplaySandtable3D'));

const { Text } = Typography;

export interface ReplayBoard2DProps {
  detail: SampleMatchDetail;
  selectedStepIdx: number;
  onSelectStep: (idx: number) => void;
}

function isStepDivergent(s: SampleStepRecord): boolean {
  const rec = s.candidates?.[0]?.action?.trim() || '';
  const act = (s.action_text || '').trim();
  return Boolean(rec && act && rec !== act);
}

function isStepSwingOrBlunder(s: SampleStepRecord): boolean {
  if (typeof s.winrate_delta === 'number' && s.winrate_delta <= -8) return true;
  return isStepDivergent(s);
}

export const ReplayBoard2D: React.FC<ReplayBoard2DProps> = ({
  detail,
  selectedStepIdx,
  onSelectStep,
}) => {
  const [playing, setPlaying] = useState(false);
  const [speed, setSpeed] = useState<number>(1.0);
  const [onlySwingSteps, setOnlySwingSteps] = useState(false);
  const [resetSignal, setResetSignal] = useState(0);

  const activeFeedRowRef = useRef<HTMLDivElement | null>(null);

  const steps = detail.steps || [];
  const safeIdx = Math.max(0, Math.min(steps.length - 1, selectedStepIdx));
  const step: SampleStepRecord | undefined = steps[safeIdx];

  const swingIndices = useMemo(() => {
    const out: number[] = [];
    steps.forEach((s, i) => {
      if (isStepSwingOrBlunder(s)) out.push(i);
    });
    return out;
  }, [steps]);

  const maxDropIdx = useMemo(() => {
    const dropStep = detail.max_drop_step || 0;
    if (dropStep <= 0) return -1;
    return steps.findIndex((s) => s.step_index === dropStep);
  }, [detail.max_drop_step, steps]);

  const navPool = useMemo(() => {
    if (onlySwingSteps && swingIndices.length > 0) return swingIndices;
    return steps.map((_, i) => i);
  }, [onlySwingSteps, steps, swingIndices]);

  const stepPrev = useCallback(() => {
    if (navPool.length === 0) return;
    const prevCandidates = navPool.filter((idx) => idx < safeIdx);
    if (prevCandidates.length > 0) {
      onSelectStep(prevCandidates[prevCandidates.length - 1]);
    }
  }, [navPool, onSelectStep, safeIdx]);

  const stepNext = useCallback(() => {
    if (navPool.length === 0) return;
    const nextCandidate = navPool.find((idx) => idx > safeIdx);
    if (nextCandidate !== undefined) {
      onSelectStep(nextCandidate);
    } else if (playing) {
      setPlaying(false);
    }
  }, [navPool, onSelectStep, playing, safeIdx]);

  // Playback timer (2400ms at 1.0x gives full room for 1.2s combat choreography + clear board read!)
  useEffect(() => {
    if (!playing || navPool.length <= 1) return;
    const ms = Math.max(950, Math.round(2400 / speed));
    const timer = window.setInterval(() => {
      const nextCandidate = navPool.find((idx) => idx > safeIdx);
      if (nextCandidate !== undefined) {
        onSelectStep(nextCandidate);
      } else {
        setPlaying(false);
      }
    }, ms);
    return () => window.clearInterval(timer);
  }, [navPool, onSelectStep, playing, safeIdx, speed]);

  // Keyboard shortcuts: Left / Right step, Space play/pause
  useEffect(() => {
    const onKeyDown = (ev: KeyboardEvent) => {
      const target = ev.target as HTMLElement | null;
      if (
        target &&
        (target.tagName === 'INPUT' ||
          target.tagName === 'TEXTAREA' ||
          target.tagName === 'SELECT' ||
          target.isContentEditable)
      ) {
        return;
      }
      if (ev.key === 'ArrowLeft') {
        ev.preventDefault();
        setPlaying(false);
        stepPrev();
      } else if (ev.key === 'ArrowRight') {
        ev.preventDefault();
        setPlaying(false);
        stepNext();
      } else if (ev.key === ' ') {
        ev.preventDefault();
        setPlaying((p) => !p);
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [stepNext, stepPrev]);

  // Keep active step visible inside the embedded right-hand step stream
  useEffect(() => {
    activeFeedRowRef.current?.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
  }, [safeIdx]);

  const wrPoints = useMemo(() => {
    return steps
      .map((s, idx) => ({
        idx,
        turn: s.turn,
        phase: s.phase,
        wr: typeof s.winrate === 'number' ? s.winrate : null,
        delta: typeof s.winrate_delta === 'number' ? s.winrate_delta : 0,
      }))
      .filter(
        (p): p is { idx: number; turn: number; phase: string; wr: number; delta: number } =>
          p.wr !== null,
      );
  }, [steps]);

  const tempoPoints = useMemo(() => {
    return steps.map((s, idx) => ({
      idx,
      turn: s.turn,
      phase: s.phase,
      ...computeStepTempoScore(s),
    }));
  }, [steps]);

  const turnGroups = useMemo(() => {
    const map = new Map<
      number,
      {
        round: number;
        rawTurn: number;
        label: string;
        longLabel: string;
        firstIdx: number;
        count: number;
        hasBlunder: boolean;
        minDelta: number;
      }
    >();
    steps.forEach((s, idx) => {
      const round = toPlayerRound(s.turn, s.phase);
      const delta = typeof s.winrate_delta === 'number' ? s.winrate_delta : 0;
      const blunder = isStepSwingOrBlunder(s);
      const cur = map.get(round);
      if (!cur) {
        map.set(round, {
          round,
          rawTurn: s.turn || 0,
          label: formatPlayerRoundShort(s.turn, s.phase),
          longLabel: formatPlayerRoundLong(s.turn, s.phase),
          firstIdx: idx,
          count: 1,
          hasBlunder: blunder,
          minDelta: delta,
        });
      } else {
        cur.count += 1;
        if (blunder) cur.hasBlunder = true;
        if (delta < cur.minDelta) cur.minDelta = delta;
      }
    });
    return Array.from(map.values());
  }, [steps]);

  if (!step) {
    return (
      <div style={{ padding: 24, textAlign: 'center', color: 'var(--hs-text-secondary)' }}>
        暂无可回放的步骤快照
      </div>
    );
  }

  const me = step.board?.me;
  const opp = step.board?.opponent;
  const myBoard = me?.board || [];
  const oppBoard = opp?.board || [];
  const myHand = me?.hand || [];
  const oppHandCount = Number(opp?.hand_count || 0);

  const myBoardAtk =
    myBoard.reduce(
      (acc, m) => acc + (m.is_location ? 0 : Math.max(0, Number(m.atk || 0))),
      0,
    ) + Math.max(0, Number(me?.atk || 0));

  const myReadyAtk =
    myBoard.reduce(
      (acc, m) =>
        acc +
        (m.is_location || !m.can_attack ? 0 : Math.max(0, Number(m.atk || 0))),
      0,
    ) + Math.max(0, Number(me?.atk || 0));

  const oppBoardAtk =
    oppBoard.reduce(
      (acc, m) => acc + (m.is_location ? 0 : Math.max(0, Number(m.atk || 0))),
      0,
    ) + Math.max(0, Number(opp?.atk || 0));

  const myEffHp = (me?.hp ?? 30) + (me?.armor ?? 0);
  const oppEffHp = (opp?.hp ?? 30) + (opp?.armor ?? 0);
  const oppHasTaunt = oppBoard.some((m) => Boolean(m.taunt) && !m.is_location);
  const hasBoardLethal = Boolean(
    step.lethal || (oppEffHp > 0 && !oppHasTaunt && myReadyAtk >= oppEffHp),
  );

  const isOppCurrentStep = isOpponentStep(step);
  const recommended = isOppCurrentStep ? '' : step.candidates?.[0]?.action || '';
  const actual = step.action_text || '';
  const hasDivergence = !isOppCurrentStep && isStepDivergent(step);
  const topCandidates = isOppCurrentStep ? [] : (step.candidates || []).slice(0, 3);

  // Scrubber SVG geometry (never empty — renders winrate curve OR board tempo bars!)
  const chartW = 680;
  const chartH = 54;
  const padX = 14;
  const padY = 8;

  const wrXy = (posIdx: number, wr: number) => {
    const x =
      wrPoints.length <= 1
        ? chartW / 2
        : padX + (posIdx / (wrPoints.length - 1)) * (chartW - padX * 2);
    const y =
      chartH -
      padY -
      (Math.max(0, Math.min(100, wr)) / 100) * (chartH - padY * 2);
    return { x, y };
  };

  const wrPoly = wrPoints
    .map((pt, i) => {
      const { x, y } = wrXy(i, pt.wr);
      return `${x.toFixed(1)},${y.toFixed(1)}`;
    })
    .join(' ');

  const wrArea =
    wrPoints.length >= 2
      ? `${wrXy(0, 0).x.toFixed(1)},${(chartH - padY).toFixed(1)} ${wrPoly} ${wrXy(
          wrPoints.length - 1,
          0,
        ).x.toFixed(1)},${(chartH - padY).toFixed(1)}`
      : '';

  const canGoPrev = navPool.some((idx) => idx < safeIdx);
  const canGoNext = navPool.some((idx) => idx > safeIdx);

  const feedRows = onlySwingSteps && swingIndices.length > 0
    ? swingIndices.map((idx) => ({ s: steps[idx], idx }))
    : steps.map((s, idx) => ({ s, idx }));

  return (
    <div className="hs-r2d-root">
      {/* Unified Single-Strip Playback, View Switcher & Interactive Turn Scrubber */}
      <div className="hs-bezel hs-r2d-scrubber-card">
        <div className="hs-r2d-scrubber-left">
          <Space size={6} wrap>
            <Button
              size="small"
              icon={<SkipBack size={13} />}
              disabled={!canGoPrev}
              onClick={() => {
                setPlaying(false);
                stepPrev();
              }}
            >
              上一步
            </Button>
            <Button
              size="small"
              type="primary"
              icon={
                playing ? (
                  <Pause size={13} weight="fill" />
                ) : (
                  <Play size={13} weight="fill" />
                )
              }
              disabled={navPool.length <= 1}
              onClick={() => {
                if (!playing && !canGoNext && navPool.length > 0) {
                  onSelectStep(navPool[0]);
                }
                setPlaying((p) => !p);
              }}
            >
              {playing ? '暂停' : '播放'}
            </Button>
            <Button
              size="small"
              icon={<SkipForward size={13} />}
              disabled={!canGoNext}
              onClick={() => {
                setPlaying(false);
                stepNext();
              }}
            >
              下一步
            </Button>
            <Tooltip title="回到第 1 步并从头自动播放整局回放">
              <Button
                size="small"
                icon={<ArrowCounterClockwise size={13} />}
                disabled={steps.length === 0}
                onClick={() => {
                  const startIdx = navPool.length > 0 ? navPool[0] : 0;
                  onSelectStep(startIdx);
                  setResetSignal((n) => n + 1);
                  setPlaying(navPool.length > 1);
                }}
              >
                重新播放
              </Button>
            </Tooltip>
            <Select
              size="small"
              value={speed}
              onChange={setSpeed}
              style={{ width: 72 }}
              options={[
                { value: 0.5, label: '0.5x' },
                { value: 1.0, label: '1.0x' },
                { value: 1.5, label: '1.5x' },
                { value: 2.0, label: '2.0x' },
              ]}
            />
            {maxDropIdx > 0 && (
              <Tooltip title="一键跳到本局最大胜率波动步">
                <Button
                  size="small"
                  icon={<Warning size={13} />}
                  disabled={safeIdx === maxDropIdx}
                  onClick={() => {
                    setPlaying(false);
                    setOnlySwingSteps(false);
                    onSelectStep(maxDropIdx);
                  }}
                >
                  最大波动步 (#{maxDropIdx + 1})
                </Button>
              </Tooltip>
            )}
            {swingIndices.length > 0 && (
              <Button
                size="small"
                type={onlySwingSteps ? 'primary' : 'default'}
                danger={onlySwingSteps}
                icon={<Lightning size={13} weight="fill" />}
                onClick={() => {
                  const nextVal = !onlySwingSteps;
                  setOnlySwingSteps(nextVal);
                  if (nextVal && !swingIndices.includes(safeIdx)) {
                    const nearest =
                      swingIndices.find((i) => i >= safeIdx) ?? swingIndices[0];
                    onSelectStep(nearest);
                  }
                }}
              >
                仅看失误拐点 ({swingIndices.length})
              </Button>
            )}
          </Space>

          <Space size={6} wrap className="hs-r2d-cam-bar">
            <Tooltip title="重播当前步的冲撞、拍桌或法术轰击动画 (支持 ← / → 方向键步进，Space 播放)">
              <Button
                size="small"
                icon={<ArrowsClockwise size={13} />}
                onClick={() => setResetSignal((n) => n + 1)}
              >
                重播当拍打击
              </Button>
            </Tooltip>
          </Space>
        </div>

        {/* Right / Full-Width Interactive Sparkline / Tempo Track + Turn Capsules */}
        <div className="hs-r2d-track-zone">
          <div className="hs-r2d-mini-chart">
            {wrPoints.length > 0 ? (
              <svg
                viewBox={`0 0 ${chartW} ${chartH}`}
                preserveAspectRatio="none"
                className="hs-r2d-svg"
              >
                <defs>
                  <linearGradient id="hsR3dWrGrad" x1="0" y1="0" x2="0" y2="1">
                    <stop offset="0%" stopColor="var(--hs-accent)" stopOpacity="0.28" />
                    <stop offset="100%" stopColor="var(--hs-accent)" stopOpacity="0.02" />
                  </linearGradient>
                </defs>
                <line
                  x1={padX}
                  y1={chartH / 2}
                  x2={chartW - padX}
                  y2={chartH / 2}
                  stroke="var(--hs-shell-ring)"
                  strokeDasharray="4 4"
                />
                {wrArea && <polygon points={wrArea} fill="url(#hsR3dWrGrad)" />}
                <polyline
                  fill="none"
                  stroke="var(--hs-accent)"
                  strokeWidth="2.2"
                  points={wrPoly}
                />
                {wrPoints.map((pt, i) => {
                  const { x, y } = wrXy(i, pt.wr);
                  const isSel = pt.idx === safeIdx;
                  const isDrop = pt.delta <= -10;
                  return (
                    <g
                      key={pt.idx}
                      style={{ cursor: 'pointer' }}
                      onClick={() => onSelectStep(pt.idx)}
                    >
                      {isSel && (
                        <line
                          x1={x}
                          y1={2}
                          x2={x}
                          y2={chartH - 2}
                          stroke={isDrop ? '#ef4444' : 'var(--hs-accent)'}
                          strokeWidth="1.8"
                        />
                      )}
                      <circle
                        cx={x}
                        cy={y}
                        r={isSel ? 4.8 : isDrop ? 3.8 : 2.5}
                        fill={
                          isDrop
                            ? '#ef4444'
                            : isSel
                              ? 'var(--hs-emerald)'
                              : 'var(--hs-accent)'
                        }
                        stroke="#fff"
                        strokeWidth={isSel ? 1.5 : 0.6}
                      >
                        <title>
                          {`${formatPlayerRoundShort(pt.turn, pt.phase)} · 步 ${pt.idx + 1} · 胜率 ${pt.wr.toFixed(1)}%${
                            pt.delta
                              ? ` (${pt.delta > 0 ? '+' : ''}${pt.delta.toFixed(1)}%)`
                              : ''
                          }`}
                        </title>
                      </circle>
                    </g>
                  );
                })}
              </svg>
            ) : (
              /* Offline Power.log Dual-Side Board Tempo Bars (Zero Blank Whitespace!) */
              <svg
                viewBox={`0 0 ${chartW} ${chartH}`}
                preserveAspectRatio="none"
                className="hs-r2d-svg"
              >
                <line
                  x1={padX}
                  y1={chartH / 2}
                  x2={chartW - padX}
                  y2={chartH / 2}
                  stroke="var(--hs-shell-ring)"
                />
                {tempoPoints.map((tp, i) => {
                  const n = Math.max(1, tempoPoints.length);
                  const stepW = (chartW - padX * 2) / n;
                  const barW = Math.max(4, Math.min(22, stepW * 0.66));
                  const cx = padX + i * stepW + stepW / 2;
                  const midY = chartH / 2;
                  const myH = Math.min(midY - 4, Math.max(3, tp.myPower * 0.85));
                  const oppH = Math.min(midY - 4, Math.max(3, tp.oppPower * 0.85));
                  const isSel = tp.idx === safeIdx;
                  return (
                    <g
                      key={tp.idx}
                      style={{ cursor: 'pointer' }}
                      onClick={() => onSelectStep(tp.idx)}
                    >
                      <rect
                        x={cx - barW / 2}
                        y={midY - myH}
                        width={barW}
                        height={myH}
                        rx={2}
                        fill={isSel ? '#10b981' : 'rgba(16, 185, 129, 0.55)'}
                      />
                      <rect
                        x={cx - barW / 2}
                        y={midY + 1}
                        width={barW}
                        height={oppH}
                        rx={2}
                        fill={isSel ? '#ef4444' : 'rgba(239, 68, 68, 0.48)'}
                      />
                      {isSel && (
                        <line
                          x1={cx}
                          y1={1}
                          x2={cx}
                          y2={chartH - 1}
                          stroke="var(--hs-accent)"
                          strokeWidth="1.6"
                        />
                      )}
                      <title>{`${formatPlayerRoundShort(tp.turn, tp.phase)} · 步 ${tp.idx + 1} · 场面战力 我 ${tp.myPower} : 敌 ${tp.oppPower}`}</title>
                    </g>
                  );
                })}
              </svg>
            )}
          </div>

          <div className="hs-r2d-turn-pills">
            {turnGroups.map((tg) => {
              const isCurrentTurn = tg.round === toPlayerRound(step.turn, step.phase);
              const tipText =
                tg.minDelta <= -8
                  ? `${tg.longLabel}（含胜率波动 ${tg.minDelta.toFixed(1)}% · TAG_TURN=${tg.rawTurn}）`
                  : `跳至${tg.longLabel}（TAG_TURN=${tg.rawTurn}）`;
              return (
                <Tooltip key={tg.round} title={tipText} mouseEnterDelay={0.25}>
                  <button
                    type="button"
                    className={`hs-r2d-turn-pill ${isCurrentTurn ? 'is-active' : ''} ${
                      tg.hasBlunder ? 'is-blunder' : ''
                    }`}
                    onClick={() => onSelectStep(tg.firstIdx)}
                  >
                    {isCurrentTurn
                      ? `${tg.label} · 步 ${safeIdx + 1}/${steps.length}`
                      : tg.label}
                  </button>
                </Tooltip>
              );
            })}
          </div>
        </div>
      </div>

      {/* Main Split Stage: Left 68% Three.js 3D Tactical Sandtable | Right 32% High-Density Inspector */}
      <div className="hs-r2d-workspace">
        <Suspense
          fallback={
            <div className="hs-bf-viewport is-loading">
              <span>正在载入炉石牌桌回放引擎...</span>
            </div>
          }
        >
          <LazyReplaySandtable3D
            detail={detail}
            step={step}
            nextStep={steps[safeIdx + 1]}
            resetSignal={resetSignal}
          />
        </Suspense>

        {/* Right Side: 3-Section High-Density Tactical Inspector */}
        <div className="hs-bezel hs-r2d-diff-col">
          {/* Section 1: Current Step Decision Diff & Top-3 Candidate Bars */}
          <div className="hs-r2d-sec">
            <div className="hs-r2d-sec-head">
              <Text strong style={{ fontSize: 13 }}>
                当拍决策对比
              </Text>
              <Tooltip title={formatPlayerRoundTooltip(step.turn, step.phase)} mouseEnterDelay={0.25}>
                <Text type="secondary" style={{ fontSize: 11.5, cursor: 'help' }}>
                  {formatPlayerRoundLong(step.turn, step.phase)} · 步 {safeIdx + 1}/{steps.length}
                </Text>
              </Tooltip>
            </div>

            <div className={`hs-r2d-box ${hasDivergence ? 'is-warn' : 'is-actual'}`}>
              <div className="hs-r2d-box-top">
                <span className="hs-r2d-box-lbl">
                  {isOppCurrentStep ? '对手回合实盘动作' : '实盘执行'}
                </span>
                {typeof step.winrate === 'number' && (
                  <span className="hs-r2d-box-badge">
                    胜率 {step.winrate.toFixed(1)}%
                    {typeof step.winrate_delta === 'number' &&
                    Math.abs(step.winrate_delta) >= 0.1
                      ? ` (${step.winrate_delta > 0 ? '+' : ''}${step.winrate_delta.toFixed(1)}%)`
                      : ''}
                  </span>
                )}
              </div>
              <div className="hs-r2d-box-val">{actual || '状态观测 / 等待'}</div>
            </div>

            {isOppCurrentStep ? (
              <div className="hs-r2d-offline-tip">
                对手回合行动轨迹（由 Power.log 自动捕获并还原敌方出牌与攻击动画）
              </div>
            ) : recommended ? (
              <div className="hs-r2d-box is-rec">
                <div className="hs-r2d-box-top">
                  <span className="hs-r2d-box-lbl">
                    {hasDivergence ? 'AI 首选最优解' : '✓ 与 AI 首选一致'}
                  </span>
                  {step.candidates?.[0]?.winrate != null && (
                    <span className="hs-r2d-box-badge is-emerald">
                      推演 {Number(step.candidates[0].winrate).toFixed(1)}%
                    </span>
                  )}
                </div>
                <div className="hs-r2d-box-val">{recommended}</div>
              </div>
            ) : (
              <div className="hs-r2d-offline-tip">
                离线日志导入态（无实时 AI 候选打分，可点右上角「带入此对局定向加练」复现推演）
              </div>
            )}

            {topCandidates.length > 1 && (
              <div className="hs-r2d-cand-bars">
                <div className="hs-r2d-sub-lbl">Top-{topCandidates.length} 候选动作评分条</div>
                {topCandidates.map((cand, idx) => {
                  const wr =
                    cand.winrate != null
                      ? Math.max(0, Math.min(100, Number(cand.winrate)))
                      : Math.max(25, 82 - idx * 18);
                  return (
                    <Tooltip key={idx} title={cand.note || cand.action}>
                      <div className="hs-r2d-cand-row">
                        <div className="hs-r2d-cand-meta">
                          <span className="hs-r2d-cand-title">
                            <b>#{idx + 1}</b> {cand.action}
                          </span>
                          {cand.winrate != null && (
                            <span className="hs-r2d-cand-pct">
                              {Number(cand.winrate).toFixed(1)}%
                            </span>
                          )}
                        </div>
                        <div className="hs-r2d-cand-track">
                          <div
                            className={`hs-r2d-cand-fill rank-${idx + 1}`}
                            style={{ width: `${wr.toFixed(1)}%` }}
                          />
                        </div>
                      </div>
                    </Tooltip>
                  );
                })}
              </div>
            )}
          </div>

          {/* Section 2: Embedded Interactive Turn/Step Stream */}
          <div className="hs-r2d-sec hs-r2d-feed-sec">
            <div className="hs-r2d-sec-head">
              <Text strong style={{ fontSize: 12.5 }}>
                本局回合动作流
              </Text>
              <Text type="secondary" style={{ fontSize: 11 }}>
                点击任意步骤秒跳 ({feedRows.length}/{steps.length})
              </Text>
            </div>
            {(detail.quality_tags?.includes('resumed_session') ||
              detail.quality_tags?.includes('backfilled_prefix')) && (
              <div
                style={{
                  fontSize: 11,
                  color: 'var(--hs-text-secondary)',
                  padding: '2px 6px 5px',
                  lineHeight: 1.4,
                }}
              >
                已自动从本局 Power.log 补全/续接前序回合轨迹
              </div>
            )}
            {detail.quality_tags?.includes('mid_game_join') &&
              toPlayerRound(steps[0]?.turn, steps[0]?.phase) >= 2 && (
                <div
                  style={{
                    fontSize: 11,
                    color: '#d97706',
                    padding: '2px 6px 5px',
                    lineHeight: 1.4,
                  }}
                >
                  本局自{formatPlayerRoundLong(steps[0]?.turn, steps[0]?.phase)}
                  中途启动录制（导入对应 Power.log 可还原完整前序回合）
                </div>
              )}
            <div className="hs-r2d-step-feed">
              {feedRows.map(({ s, idx }) => {
                const isActive = idx === safeIdx;
                const isOppRow = isOpponentStep(s);
                const delta = typeof s.winrate_delta === 'number' ? s.winrate_delta : 0;
                const divergent = !isOppRow && isStepDivergent(s);
                const isDrop = !isOppRow && delta <= -10;
                const isBackfilledStep =
                  !isOppRow && detail.channel !== 'offline_import' && s.channel === 'offline_import';
                return (
                  <div
                    key={s.step_index ?? idx}
                    ref={isActive ? activeFeedRowRef : undefined}
                    role="button"
                    tabIndex={0}
                    className={`hs-r2d-feed-row ${isActive ? 'is-active' : ''} ${
                      isDrop ? 'is-drop' : ''
                    }`}
                    style={
                      isOppRow && !isActive
                        ? { background: 'rgba(239, 68, 68, 0.05)' }
                        : undefined
                    }
                    onClick={() => {
                      setPlaying(false);
                      onSelectStep(idx);
                    }}
                    onKeyDown={(ev) => {
                      if (ev.key === 'Enter' || ev.key === ' ') {
                        ev.preventDefault();
                        setPlaying(false);
                        onSelectStep(idx);
                      }
                    }}
                  >
                    <Tooltip title={formatPlayerRoundTooltip(s.turn, s.phase)} mouseEnterDelay={0.3}>
                      <span className="hs-r2d-feed-turn">
                        {formatPlayerRoundShort(s.turn, s.phase)}·步{idx + 1}
                      </span>
                    </Tooltip>
                    <span className="hs-r2d-feed-act" title={s.action_text}>
                      {s.action_text || '局面观测'}
                    </span>
                    <span className="hs-r2d-feed-tag">
                      {isOppRow ? (
                        <span
                          className="tag-neutral"
                          style={{ color: '#dc2626', background: 'rgba(239, 68, 68, 0.12)' }}
                        >
                          敌方
                        </span>
                      ) : isDrop ? (
                        <span className="tag-drop">
                          <Warning size={11} weight="fill" /> {delta.toFixed(1)}%
                        </span>
                      ) : s.candidates?.length ? (
                        divergent ? (
                          <span className="tag-diff">分歧</span>
                        ) : (
                          <span className="tag-ok">
                            <CheckCircle size={11} weight="fill" /> 一致
                          </span>
                        )
                      ) : typeof s.winrate === 'number' ? (
                        <span className="tag-neutral">{s.winrate.toFixed(0)}%</span>
                      ) : isBackfilledStep ? (
                        <span className="tag-neutral">补全</span>
                      ) : null}
                    </span>
                  </div>
                );
              })}
            </div>
          </div>

          {/* Section 3: Compact 2x2 Battlefield Snapshot Metrics */}
          <div className="hs-r2d-metrics-grid">
            <div className="hs-r2d-metric-cell">
              <span>总场攻对比</span>
              <b>
                我 {myBoardAtk} : <em className="is-opp">敌 {oppBoardAtk}</em>
              </b>
            </div>
            <div className="hs-r2d-metric-cell">
              <span>有效血量</span>
              <b>
                我 {myEffHp} : <em className="is-opp">敌 {oppEffHp}</em>
              </b>
            </div>
            <div className="hs-r2d-metric-cell">
              <span>手牌 / 牌库</span>
              <b>
                {myHand.length}/{me?.deck_count ?? '—'} : {oppHandCount}/
                {opp?.deck_count ?? '—'}
              </b>
            </div>
            <div className="hs-r2d-metric-cell">
              <span>斩杀与亮明池</span>
              {hasBoardLethal ? (
                <Tag color="error" bordered={false} style={{ margin: 0, fontWeight: 700 }}>
                  ⚡ 场攻可斩杀
                </Tag>
              ) : (
                <b>
                  已见 {detail.own_seen_cards?.length ?? 0} :{' '}
                  {detail.opp_seen_cards?.length ?? 0} 张
                </b>
              )}
            </div>
          </div>
        </div>
      </div>
    </div>
  );
};
