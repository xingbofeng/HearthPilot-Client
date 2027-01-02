import { useEffect, useLayoutEffect, useRef, useState, type CSSProperties, type ReactNode, type RefObject } from 'react';
import { Button, ConfigProvider, theme } from 'antd';
import {
  Check, CircleNotch, FileText, Lock, LockOpen, Sparkle, Stop, TerminalWindow, Warning,
} from '@phosphor-icons/react';
import { forceStopAutomation } from '../api';
import type { ControlHandoffSnapshot } from '../types';
import type { Operation, OverlayData } from '../matchView';
import './matchOverlay.css';

const compactTime = (t: string) => (t && t.length >= 8 ? t.slice(3, 8) : t);

function HudHeader({ status, idle, children }: { status: string; idle?: boolean; children?: ReactNode }) {
  return (
    <header>
      <img src="./logo.png" width="18" height="18" alt="" />
      <strong>HPC</strong>
      <span className="hud-live" data-idle={idle || undefined}>{status}</span>
      {children}
    </header>
  );
}

function HudMeta({ name, progress, phase }: { name: string; progress?: string | null; phase: string }) {
  return (
    <div className="hud-meta">
      <span>{name}</span>{progress ? <span>·{progress}</span> : null}
      <span>{phase}</span>
    </div>
  );
}

function HudAdvice({ title, text, detail, metric, attention }: {
  title: string;
  text: string;
  detail?: ReactNode;
  metric?: ReactNode;
  attention?: boolean;
}) {
  // Separate structured mulligan advice and respect explicit line breaks.
  const lines = text.split(/\r?\n/)
    .flatMap((part) => (part.includes('｜') || part.includes(' | ') ? part.split(/\s*[｜|]\s*/) : [part]))
    .map((line) => line.trim())
    .filter(Boolean);
  return (
    <section data-attention={attention || undefined}>
      <h2><Sparkle weight="fill" size={14} />{title}{metric}</h2>
      <div className="hud-advice">
        <strong className={text.length > 14 || lines.length > 1 ? 'long' : undefined}>
          {lines.join('\n')}
        </strong>
        {detail && <div className="hud-next">{detail}</div>}
      </div>
    </section>
  );
}

function Result({ value }: { value: Operation['result'] }) {
  const active = value === '执行中' || value === '待确认';
  const Icon = active ? CircleNotch : value === '成功' ? Check : Warning;
  return (
    <span className="hud-result" data-result={value}>
      <Icon size={14} weight={active || value === '成功' ? 'bold' : 'fill'} />
      {value}
    </span>
  );
}

function HudOperations({ rows }: { rows: Operation[] }) {
  return (
    <section>
      <h2><TerminalWindow size={14} />决策与采样流</h2>
      {rows.map(({ time, action, result }, index) => (
        <div key={index} className="hud-row" data-active={result === '执行中'}>
          <time>{compactTime(time)}</time><span>{action}</span><Result value={result} />
        </div>
      ))}
      {!rows.length && <div className="hud-empty">等待首次决策采样</div>}
    </section>
  );
}

function HudEvents({ title, emptyText, rows }: {
  title: string;
  emptyText: string;
  rows: Array<{ time: string; text: string }>;
}) {
  return (
    <section>
      <h2><FileText size={14} />{title}</h2>
      {rows.map(({ time, text }, index) => (
        <div key={index} className="hud-row"><time>{compactTime(time)}</time><span>{text}</span></div>
      ))}
      {!rows.length && <div className="hud-empty">{emptyText}</div>}
    </section>
  );
}

function useOverlayStop(id: string, automatic: boolean, arena = false) {
  const [stopping, setStopping] = useState(false);
  const [error, setError] = useState('');

  useEffect(() => {
    setStopping(false);
    setError('');
  }, [id, automatic]);

  async function stop() {
    if (stopping) return;
    setStopping(true);
    setError('');
    try {
      const result = await forceStopAutomation({
        arena,
        onEscalate: () => setError('引擎阻塞，正在强制重置…'),
      });
      if (!result.ok) throw new Error(result.error || '停止失败，请重试');
      setError('');
      setStopping(false);
    } catch (err) {
      setError(err instanceof Error ? err.message : '停止失败，请重试');
      setStopping(false);
    }
  }

  return { stopping, error, stop };
}

function useOverlayLayoutSync(
  elementRef: RefObject<HTMLElement | null>,
  dark: boolean,
  deps: readonly unknown[],
) {
  useLayoutEffect(() => {
    const element = elementRef.current;
    if (!element) return;
    document.documentElement.dataset.theme = dark ? 'dark' : 'light';
    const measure = () => {
      const rects = Array.from(element.querySelectorAll('button'))
        .map((btn) => btn.getBoundingClientRect().toJSON())
        .filter((r) => r.width > 0 && r.height > 0);
      window.hsDesktop?.overlayLayout?.(
        Math.max(element.offsetHeight, 80),
        rects.length > 0 ? rects : null,
        window.innerWidth,
      );
    };
    const observer = new ResizeObserver(measure);
    observer.observe(element);
    window.addEventListener('resize', measure);
    measure();
    return () => {
      observer.disconnect();
      window.removeEventListener('resize', measure);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [dark, ...deps]);
}

function HudControlBar({ handoff }: { handoff: ControlHandoffSnapshot }) {
  const [busy, setBusy] = useState(false);
  const trigger = async (action: 'return_to_ai' | 'yield' | 'lock' | 'unlock' | 'ignore_rope') => {
    if (busy) return;
    setBusy(true);
    try {
      await window.hsDesktop?.controlHandoff?.({ action, source: 'match_hud' });
    } finally {
      setBusy(false);
    }
  };
  const st = handoff.state;
  const isLocked = st === 'manual_locked' || Boolean(handoff.manual_locked);
  const isMac = window.hsDesktop?.platform === 'darwin';
  const rawHotkey = handoff.hotkey || 'Alt+R';
  const hotkey = isMac
    ? rawHotkey
        .replace(/\bAlt\b/gi, '⌥')
        .replace(/\bOption\b/gi, '⌥')
        .replace(/\bCommandOrControl\b/gi, '⌘')
        .replace(/\bCommand\b/gi, '⌘')
        .replace(/\bShift\b/gi, '⇧')
        .replace(/\bControl\b/gi, '⌃')
        .replace(/\+/g, '')
    : rawHotkey;
  const badge =
    st === 'ai_executing'
      ? 'AI 评测中 · 动鼠即接管'
      : st === 'manual_locked'
        ? '已锁定手动 · AI 暂不接管'
        : st === 'user_yield'
          ? handoff.imminent_return
            ? `即将继续评测 (${handoff.idle_remaining_seconds.toFixed(1)}s)`
            : `手动接管中 (${handoff.idle_remaining_seconds.toFixed(1)}s)`
          : st === 'rope_alert'
            ? `炉石即将烧绳 (${Math.max(0, Math.ceil(handoff.rope_remaining_seconds ?? 12))}s)`
            : '对方回合 · 光标已归还';
  const sub =
    st === 'manual_locked'
      ? '跨回合持续保持手动，点击解锁或按快捷键恢复评测'
      : st === 'user_yield'
        ? handoff.imminent_return
          ? '移动鼠标或按键即可取消'
          : '空闲后将恢复 AI 评测，也可一键锁定手动'
        : st === 'rope_alert'
          ? isLocked
            ? '已锁定手动，未强抢光标'
            : '保持手动接管，未强抢光标'
          : st === 'ai_executing'
            ? `预计 ${handoff.estimated_return_seconds.toFixed(1)}s 后归还光标与窗口`
            : '';
  return (
    <div className="hud-control-bar" data-state={st} role="status" aria-live="polite">
      <div className="hud-control-badge">
        {st === 'rope_alert' ? (
          <Warning size={12} weight="fill" aria-hidden />
        ) : st === 'manual_locked' ? (
          <Lock size={12} weight="fill" aria-hidden />
        ) : (
          <span className="hud-control-dot" aria-hidden />
        )}
        <span>{badge}</span>
      </div>
      {sub && <div className="hud-control-sub">{sub}</div>}
      <div className="hud-control-actions">
        {st === 'manual_locked' ? (
          <button
            type="button"
            className="hud-ctl-btn hud-ctl-btn--unlock"
            aria-pressed={true}
            disabled={busy}
            onClick={() => void trigger('unlock')}
          >
            <LockOpen size={11.5} weight="bold" aria-hidden />
            <span>解锁继续 ({hotkey})</span>
          </button>
        ) : st === 'ai_executing' ? (
          <>
            <button
              type="button"
              className="hud-ctl-btn hud-ctl-btn--lock"
              aria-pressed={false}
              disabled={busy}
              onClick={() => void trigger('lock')}
            >
              <LockOpen size={11.5} weight="bold" aria-hidden />
              <span>锁定</span>
            </button>
            <button
              type="button"
              className="hud-ctl-btn hud-ctl-btn--ghost"
              disabled={busy}
              onClick={() => void trigger('yield')}
            >
              手动接管 ({hotkey})
            </button>
          </>
        ) : st === 'opponent_idle' ? (
          <button
            type="button"
            className="hud-ctl-btn hud-ctl-btn--lock"
            aria-pressed={false}
            disabled={busy}
            onClick={() => void trigger('lock')}
          >
            <LockOpen size={11.5} weight="bold" aria-hidden />
            <span>锁定手动</span>
          </button>
        ) : (
          <>
            <button
              type="button"
              className={st === 'rope_alert' ? 'hud-ctl-btn hud-ctl-btn--danger' : 'hud-ctl-btn hud-ctl-btn--primary'}
              disabled={busy}
              onClick={() => void trigger(isLocked ? 'unlock' : 'return_to_ai')}
            >
              {isLocked ? `解锁继续 (${hotkey})` : `继续评测 (${hotkey})`}
            </button>
            {st === 'user_yield' && (
              <button
                type="button"
                className="hud-ctl-btn hud-ctl-btn--lock"
                aria-pressed={false}
                disabled={busy}
                onClick={() => void trigger('lock')}
              >
                <LockOpen size={11.5} weight="bold" aria-hidden />
                <span>锁定</span>
              </button>
            )}
            {st === 'rope_alert' && (
              <button
                type="button"
                className="hud-ctl-btn hud-ctl-btn--ghost"
                disabled={busy}
                onClick={() => void trigger('ignore_rope')}
              >
                本回合忽略
              </button>
            )}
          </>
        )}
      </div>
    </div>
  );
}

function MatchPanel({ data }: { data: Extract<OverlayData, { kind: 'match' }> }) {
  const panel = useRef<HTMLElement>(null);
  const { dark, automatic, compact, standby, statusHint, phase, turn, deck, plan, operations, events, controlHandoff } = data;
  const { stopping, error, stop } = useOverlayStop(data.id, automatic, Boolean(data.arena));
  const showControlBar = Boolean(automatic && controlHandoff?.enabled && controlHandoff.state !== 'disabled');

  const [first, ...next] = plan.steps;
  const fallbackAdvice = standby
    ? statusHint || '录制就绪，等待进入对局…'
    : phase === '对手回合'
      ? (automatic ? '等待对手回合结束，轮到我方继续评测采样' : '等待对手回合结束，轮到我方刷新推理参考')
      : phase === '起手换牌'
        ? '正在分析起手手牌并准备换牌…'
        : '等待策略推理…';
  const rawAdvice = first || plan.mulliganSummary || fallbackAdvice;

  useOverlayLayoutSync(panel, dark, [
    automatic,
    compact,
    stopping,
    error,
    showControlBar,
    controlHandoff?.state,
  ]);

  return (
    <ConfigProvider theme={{ algorithm: dark ? theme.darkAlgorithm : theme.defaultAlgorithm }}>
      <aside className="match-hud" data-compact={compact || undefined} ref={panel}>
        <HudHeader status={automatic ? (data.stopAfterGame ? '归档停' : 'REC·评测') : 'REC·只读'}>
          {automatic && (
            <Button danger size="small" loading={stopping} icon={<Stop size={11} weight="fill" />}
              onClick={stop}>
              {stopping ? '停止中' : '停止'}
            </Button>
          )}
        </HudHeader>
        {showControlBar && controlHandoff && <HudControlBar handoff={controlHandoff} />}
        {error && <div role="alert">{error}</div>}
        <HudMeta name={deck} progress={turn ? `T${turn}` : null} phase={phase} />
        <HudAdvice
          title={standby ? '当前状态' : '推荐'}
          text={rawAdvice}
          metric={!standby && <small>胜率 <b>{plan.winProb == null ? '—' : plan.winProb.toFixed(1) + '%'}</b></small>}
          detail={!compact && !standby && next.length > 0 && <><span>后续</span>{next.slice(0, 3).join(' → ')}</>}
        />
        {automatic && !compact && !standby && <HudOperations rows={operations} />}
        {!compact && (!standby || events.length > 0) && (
          <HudEvents
            title={standby ? '备战动态' : '对局日志'}
            emptyText="等待对局事件"
            rows={events}
          />
        )}
      </aside>
    </ConfigProvider>
  );
}

const MANA_CURVE_BINS = ['0', '1', '2', '3', '4', '5', '6', '7+'] as const;

function formatDelta(val: number | undefined | null): string {
  const n = Number(val || 0);
  if (Math.abs(n) < 0.05) return '0.0';
  return n > 0 ? `+${n.toFixed(1)}` : n.toFixed(1);
}

function deltaTone(val: number | undefined | null): 'pos' | 'neg' | 'flat' {
  const n = Number(val || 0);
  if (n >= 0.05) return 'pos';
  if (n <= -0.05) return 'neg';
  return 'flat';
}

function formatGames(games: number | undefined, isCardSampleSum = false): string {
  const n = Number(games || 0);
  if (n <= 0) return '';
  const unit = isCardSampleSum ? '样本' : '局';
  if (n >= 10000) return `${(n / 10000).toFixed(1)}万${unit}`;
  if (n >= 1000) return `${(n / 1000).toFixed(1)}k${unit}`;
  return `${n}${unit}`;
}

function formatSourcePillValue(
  src: { score: number; win_rate?: number | null; metric?: string },
): string {
  if (src.metric === 'pick_rate') {
    return `${src.score.toFixed(1)}%`;
  }
  return src.score.toFixed(1);
}

function sourceToneClass(key: string): string {
  if (key === 'firestone') return 'src-firestone';
  if (key === 'hsreplay') return 'src-hsreplay';
  if (key === 'hsbox') return 'src-hsbox';
  return 'src-other';
}

function HudManaCurve({ curve, total }: { curve: Record<string, number>; total: number }) {
  const counts = MANA_CURVE_BINS.map((bin) => Number(curve?.[bin] || 0));
  const maxVal = Math.max(4, ...counts);
  return (
    <section className="hud-curve-section">
      <h2>
        <span>费用曲线</span>
        <small><b>{total}</b>/30</small>
      </h2>
      <div className="hud-curve-bars" aria-label="当前套牌费用曲线">
        {MANA_CURVE_BINS.map((bin, idx) => {
          const count = counts[idx];
          const pct = count > 0 ? Math.max(14, Math.round((count / maxVal) * 100)) : 0;
          return (
            <div key={bin} className="hud-curve-col">
              <span className="hud-curve-num">{count > 0 ? count : ''}</span>
              <div className="hud-curve-track">
                <div className="hud-curve-fill" style={{ height: `${pct}%` }} />
              </div>
              <span className="hud-curve-bin">{bin}</span>
            </div>
          );
        })}
      </div>
    </section>
  );
}

function ArenaDraftPanel({ data }: { data: Extract<OverlayData, { kind: 'arena' }> }) {
  const sidebarRef = useRef<HTMLElement>(null);
  const { dark, automatic, compact, standby, sidebar, draftLayout } = data;
  const { stopping, error, stop } = useOverlayStop(data.id, automatic, true);

  useOverlayLayoutSync(sidebarRef, dark, [
    automatic,
    compact,
    stopping,
    error,
    sidebar?.left,
    sidebar?.top,
    sidebar?.width,
    data.cards.length > 0,
  ]);

  const isHeroPhase = data.phase === 'HERO_PICK';
  const isLegendaryPhase = data.phase === 'LEGENDARY_PACKAGE_PICK';
  const recommended = data.cards.find((card) => card.chosen);
  const rateLabel = isHeroPhase
    ? '校正胜率'
    : recommended?.win_rate_metric === 'deck'
      ? '套牌胜率'
      : '抽到胜率';
  const runnerUp = [...data.cards]
    .filter((card) => !card.chosen)
    .sort((a, b) => b.final_score - a.final_score)[0];

  const badge = !data.active ? '待机' : automatic ? (data.stopAfterGame ? '本局停' : '实测') : '只读';
  const advice = standby
    ? data.entryRequired
      ? '等待手动入场'
      : data.active
        ? data.statusHint || '正在识别炉石竞技场画面…'
        : data.stopped
          ? '选牌助手已停止'
          : '选牌助手未启用'
    : recommended?.name_zh || '等待下一组选项…';

  const standbyHint = data.entryRequired
    ? data.active
      ? data.statusDetail || '请在炉石手动入场，进入选牌画面后继续。'
      : '请在炉石入场后开启选牌。'
    : !data.active
      ? '在 AI 实测台开启只读助手或选牌实测。'
      : '';

  const sidebarStyle: CSSProperties | undefined = sidebar
    ? {
        left: sidebar.left,
        top: sidebar.top,
        width: sidebar.width,
        maxHeight: sidebar.maxHeight,
      }
    : undefined;

  const hasExactSlots = Boolean(draftLayout?.slotCenters && draftLayout.slotCenters.length === 3);

  return (
    <ConfigProvider theme={{ algorithm: dark ? theme.darkAlgorithm : theme.defaultAlgorithm }}>
      <div className="arena-overlay">
        <aside
          className="match-hud arena-sidebar"
          data-compact={compact || undefined}
          style={sidebarStyle}
          aria-label="竞技场选牌助手"
          ref={sidebarRef}
        >
          <HudHeader status={badge} idle={!data.active}>
            {automatic && (
              <Button danger size="small" loading={stopping} icon={<Stop size={11} weight="fill" />}
                onClick={stop}>
                {stopping ? '停止中' : '停止'}
              </Button>
            )}
          </HudHeader>
          {error && <div role="alert">{error}</div>}
          <HudMeta
            name={data.deck}
            progress={data.draftedCount > 0 ? `${data.draftedCount}/30` : null}
            phase={data.phaseLabel}
          />
          <HudAdvice
            title={standby ? '当前状态' : '推荐'}
            text={advice}
            attention={standby && data.entryRequired}
            metric={!standby && (
              <small>
                {recommended?.source === 'hsbox_dom' && recommended?.base_winrate == null ? (
                  <>盒子推荐 <b>{recommended.final_score.toFixed(1)}%</b></>
                ) : (
                  <>{rateLabel} <b>{recommended?.base_winrate == null ? '—' : `${recommended.base_winrate.toFixed(1)}%`}</b></>
                )}
              </small>
            )}
            detail={!compact && (
              standby
                ? standbyHint || undefined
                : recommended && (
                    <>
                      <span>加权总分</span>
                      {`${recommended.final_score.toFixed(1)} 分`}
                      {Array.isArray(recommended.source_scores) && recommended.source_scores.length > 0
                        ? `（${recommended.source_scores
                            .map((s) => `${s.short_label} ${formatSourcePillValue(s)}`)
                            .join(' / ')}）`
                        : ''}
                      {!isHeroPhase && !isLegendaryPhase && Math.abs(Number(recommended.curve_delta || 0)) >= 0.05
                        ? ` · 曲线 ${formatDelta(recommended.curve_delta)}`
                        : ''}
                      {recommended.synergy_delta && Math.abs(recommended.synergy_delta) >= 0.05
                        ? ` · ${isLegendaryPhase ? '组合' : '协同'} ${formatDelta(recommended.synergy_delta)}`
                        : ''}
                      {runnerUp ? ` · 次选 ${runnerUp.name_zh} (${runnerUp.final_score.toFixed(1)})` : ''}
                    </>
                  )
            )}
          />
          {!compact && !standby && data.draftedCount > 0 && (
            <HudManaCurve curve={data.manaCurve || {}} total={data.draftedCount} />
          )}
          {automatic && !compact && (!standby || data.operations.length > 0) && (
            <HudOperations rows={data.operations} />
          )}
          {!compact && (!standby || data.events.length > 0) && (
            <HudEvents
              title={standby ? '备战动态' : '选牌日志'}
              emptyText="等待选牌事件"
              rows={data.events}
            />
          )}
        </aside>
        {data.cards.length > 0 && (
          <aside
            className={hasExactSlots ? 'arena-draft-hud arena-draft-hud--positioned' : 'arena-draft-hud'}
            aria-label="竞技场选牌评分"
            style={{ top: draftLayout?.top ?? data.draftOffset ?? '54%' }}
          >
            {data.cards.map((card) => {
              const slotStyle: CSSProperties = hasExactSlots
                ? {
                    left: draftLayout!.slotCenters[card.slot] ?? draftLayout!.slotCenters[0],
                    width: draftLayout!.plaqueWidth,
                  }
                : { gridColumn: card.slot + 1 };
              const baseScore = typeof card.base_score === 'number' ? card.base_score : card.final_score;
              const curveDelta = Number(card.curve_delta || 0);
              const synDelta = Number(card.synergy_delta || 0);
              const fitNotes = Array.isArray(card.fit_notes) ? card.fit_notes.filter(Boolean) : [];
              const synPartners = Array.isArray(card.synergy_partners) ? card.synergy_partners : [];
              const pkgCards = Array.isArray(card.package_cards) ? card.package_cards : [];
              const sourceScores = Array.isArray(card.source_scores) ? card.source_scores : [];
              const pkgTitle = isLegendaryPhase && pkgCards.length > 0
                ? `${card.name_zh} +${pkgCards.length}`
                : card.name_zh;
              const gamesText = formatGames(card.sample_games, isHeroPhase);

              return (
                <section
                  key={card.slot}
                  className="arena-plaque"
                  data-chosen={card.chosen || undefined}
                  style={slotStyle}
                  aria-label={card.name_zh + (card.sample_games > 0 ? ` · ${card.sample_games} 局` : '')}
                >
                  <div className="arena-plaque-plate">
                    <span className="plaque-rivet tl" aria-hidden />
                    <span className="plaque-rivet tr" aria-hidden />
                    <span className="plaque-rivet bl" aria-hidden />
                    <span className="plaque-rivet br" aria-hidden />
                    <strong className="arena-plaque-score">{card.final_score.toFixed(1)}</strong>
                    {card.chosen && (
                      <span className="arena-plaque-badge">
                        <Sparkle size={10} weight="fill" aria-hidden />推荐
                      </span>
                    )}
                  </div>
                  <div className="arena-plaque-caption">
                    <div className="arena-plaque-title-row">
                      <span className="arena-plaque-name" title={pkgTitle}>{pkgTitle}</span>
                      <span className="arena-plaque-wr">
                        {card.base_winrate == null
                          ? (card.source === 'hsbox_dom' ? '盒子DOM' : '离线估分')
                          : `${card.base_winrate.toFixed(1)}%`}
                      </span>
                    </div>
                    {sourceScores.length > 0 && (
                      <div className="arena-plaque-sources" aria-label="各数据源评分">
                        {sourceScores.map((src) => (
                          <span
                            key={src.key}
                            className={`plaque-source-pill ${sourceToneClass(src.key)}`}
                            data-active={src.active === false ? 'false' : 'true'}
                            title={
                              `${src.label} ${formatSourcePillValue(src)}` +
                              (src.win_rate != null ? `（胜率 ${src.win_rate.toFixed(1)}%）` : '') +
                              (src.active === false ? ' · 仅作参考，未计入加权' : src.weight ? ` · 权重 ${Math.round(src.weight * 100)}%` : '')
                            }
                          >
                            <span className="plaque-source-tag">{src.short_label}</span>
                            <b>{formatSourcePillValue(src)}</b>
                          </span>
                        ))}
                      </div>
                    )}
                    {isHeroPhase ? (
                      <div className="arena-plaque-deltas">
                        {card.class_rank ? (
                          <span className="plaque-chip tone-gold">第 {card.class_rank}/11 名</span>
                        ) : (
                          <span className="plaque-chip tone-flat">职业先验</span>
                        )}
                        {gamesText && <span className="plaque-chip tone-flat">{gamesText}</span>}
                      </div>
                    ) : (
                      <div className="arena-plaque-deltas">
                        {sourceScores.length === 0 && (
                          <span className="plaque-chip tone-flat">基准 {baseScore.toFixed(1)}</span>
                        )}
                        {!isLegendaryPhase && (
                          <span className={`plaque-chip tone-${deltaTone(curveDelta)}`}>
                            曲线 {formatDelta(curveDelta)}
                          </span>
                        )}
                        {(isLegendaryPhase || Math.abs(synDelta) >= 0.05) && (
                          <span className={`plaque-chip tone-${deltaTone(synDelta)}`}>
                            {isLegendaryPhase ? '组合' : '协同'} {formatDelta(synDelta)}
                          </span>
                        )}
                      </div>
                    )}
                    {isLegendaryPhase && pkgCards.length > 0 && (
                      <div className="arena-plaque-subline">
                        配套：{pkgCards.map((p) => p.name_zh).join(' · ')}
                      </div>
                    )}
                    {!isHeroPhase && !isLegendaryPhase && fitNotes.length > 0 && (
                      <div className="arena-plaque-subline">
                        {fitNotes.slice(0, 2).join(' · ')}
                      </div>
                    )}
                    {!isHeroPhase && !isLegendaryPhase && synPartners.length > 0 && (
                      <div className="arena-plaque-subline">
                        联动：{synPartners.slice(0, 2).map((p) => `${p.name_zh}(${p.reason.replace(/[「」]/g, '')})`).join(' · ')}
                      </div>
                    )}
                  </div>
                </section>
              );
            })}
          </aside>
        )}
      </div>
    </ConfigProvider>
  );
}

export function MatchOverlay() {
  const [data, setData] = useState<OverlayData | null>(null);
  useEffect(() => {
    document.title = 'HPC · 对局';
    return window.hsDesktop?.onOverlay?.(setData);
  }, []);
  if (!data) return null;
  return data.kind === 'arena' ? <ArenaDraftPanel data={data} /> : <MatchPanel key={data.id} data={data} />;
}
