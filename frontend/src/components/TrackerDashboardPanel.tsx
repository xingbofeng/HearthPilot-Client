import React, { useCallback, useEffect, useMemo, useState } from 'react';
import {
  App as AntdApp,
  Button,
  Empty,
  Input,
  Modal,
  Popconfirm,
  Popover,
  Segmented,
  Select,
  Slider,
  Space,
  Spin,
  Switch,
  Tag,
  Tooltip,
  Typography,
} from 'antd';
import {
  ArrowsClockwise,
  Barbell,
  Check,
  Copy,
  Crown,
  Crosshair,
  Diamond,
  Eye,
  Flame,
  Leaf,
  Lightning,
  LockSimple,
  LockSimpleOpen,
  MagnifyingGlass,
  PlayCircle,
  ShieldChevron,
  Skull,
  Sliders,
  Snowflake,
  Sparkle,
  Stack,
  Sword,
  Trash,
  Trophy,
  type Icon as PhosphorIcon,
} from '@phosphor-icons/react';
import dayjs from 'dayjs';
import { api } from '../api';
import { DeckCardRowItem } from './DeckCardRowItem';
import { getCardRenderUrls, getCardTileUrls } from '../utils/hearthstoneArt';
import type {
  DeckCardRow,
  SampleTrainingHandoff,
  TrackerArenaHighWinRun,
  TrackerConfig,
  TrackerDashboardResponse,
  TrackerStandardMetaDeck,
} from '../types';

const { Text } = Typography;

type SubTab = 'matrix' | 'meta' | 'arena' | 'appearance';

const MODULE_PILLS: Array<{ key: keyof TrackerConfig; label: string; tip: string }> = [
  { key: 'show_player_deck', label: '己方剩牌与概率', tip: '自动绑定 Decks.log / Arena.log 套牌，实时显示剩余牌表、牌库顶底已知顺序、抽牌概率与宇宙灯' },
  { key: 'show_opponent_hand', label: '对手手牌追踪', tip: '在对手手牌下方标注回合龄、留牌、硬币、衍生来源与已知明牌' },
  { key: 'show_secrets', label: '智能猜奥秘 (概率)', tip: '按标准/狂野/当期竞技场池自动排除，结合 Firestone 热度与对手原型输出贝叶斯概率与测奥秘建议' },
  { key: 'show_lethal', label: '场攻与斩杀速算', tip: '精确计算风怒/突袭/武器/法强/硬币/嘲讽破盾与手牌直伤，发现可斩杀时给出推荐出牌步骤' },
  { key: 'show_graveyard', label: '双方坟场与复活池', tip: '悬停查看双方阵亡随从单次复活命中率、爆牌/弃牌记录与已施放法术池' },
  { key: 'show_counters', label: '局内动态计数器', tip: '按卡组自动显隐尸体、星舰、元素连击、法术派系、发掘与灌注等计数器' },
  { key: 'show_arena_discover', label: '局内发现推荐', tip: '天梯与竞技场双模式统一发现 3 选 1 评分、斩杀/保命战术提示与牌库检索池真实概率' },
  { key: 'show_mulligan_advisor', label: '套牌感知换牌', tip: '结合 30 牌低费密度与对手英雄技能解场威胁给出序数级留换建议' },
  { key: 'show_arena_threats', label: '敌方高危预警', tip: '竞技场局内根据对手下回合费用与 Firestone 当期选率预警高危解牌与 AOE' },
];

interface ClassThemeSpec {
  code: string;
  label: string;
  short: string;
  color: string;
  darkColor: string;
  Icon: PhosphorIcon;
}

const CLASS_THEMES: ClassThemeSpec[] = [
  { code: 'DRUID', label: '德鲁伊', short: '德鲁伊', color: '#c26a09', darkColor: '#f59e0b', Icon: Leaf },
  { code: 'SHAMAN', label: '萨满祭司', short: '萨满', color: '#0062cc', darkColor: '#3b82f6', Icon: Lightning },
  { code: 'DEMONHUNTER', label: '恶魔猎手', short: '恶魔猎手', color: '#15803d', darkColor: '#22c55e', Icon: Flame },
  { code: 'WARRIOR', label: '战士', short: '战士', color: '#c2410c', darkColor: '#f97316', Icon: ShieldChevron },
  { code: 'PRIEST', label: '牧师', short: '牧师', color: '#a16207', darkColor: '#eab308', Icon: Sparkle },
  { code: 'MAGE', label: '法师', short: '法师', color: '#0284c7', darkColor: '#38bdf8', Icon: Snowflake },
  { code: 'WARLOCK', label: '术士', short: '术士', color: '#7c3aed', darkColor: '#a78bfa', Icon: Skull },
  { code: 'DEATHKNIGHT', label: '死亡骑士', short: '死骑', color: '#0f766e', darkColor: '#2dd4bf', Icon: Sword },
  { code: 'HUNTER', label: '猎人', short: '猎人', color: '#16a34a', darkColor: '#4ade80', Icon: Crosshair },
  { code: 'PALADIN', label: '圣骑士', short: '圣骑', color: '#b45309', darkColor: '#facc15', Icon: Crown },
  { code: 'ROGUE', label: '潜行者', short: '潜行者', color: '#334155', darkColor: '#94a3b8', Icon: Diamond },
];

const CLASS_THEME_BY_CODE: Record<string, ClassThemeSpec> = Object.fromEntries(
  CLASS_THEMES.map((t) => [t.code, t])
);

function getClassTheme(heroClass?: string): ClassThemeSpec {
  const key = (heroClass || '').toUpperCase();
  return (
    CLASS_THEME_BY_CODE[key] || {
      code: key || 'NEUTRAL',
      label: key || '中立',
      short: key || '中立',
      color: '#2563eb',
      darkColor: '#60a5fa',
      Icon: Sparkle,
    }
  );
}

function classVarsStyle(heroClass?: string): React.CSSProperties {
  const t = getClassTheme(heroClass);
  return {
    '--cls-color': t.color,
    '--cls-dark': t.darkColor,
  } as React.CSSProperties;
}

function MiniCurveSpark({
  curve,
  large = false,
}: {
  curve?: Record<string, number>;
  large?: boolean;
}) {
  const bins = ['0', '1', '2', '3', '4', '5', '6', '7+'];
  const vals = bins.map((b) => Number(curve?.[b] || 0));
  const maxVal = Math.max(4, ...vals);
  return (
    <div className={`hs-tk-spark ${large ? 'is-large' : ''}`} aria-label="套牌法力曲线">
      {vals.map((v, i) => (
        <div key={bins[i]} className="hs-tk-spark-col" title={`${bins[i]}费: ${v}张`}>
          <div className="hs-tk-spark-track">
            <span
              className="hs-tk-spark-bar"
              style={{
                height: `${v === 0 ? 10 : Math.max(18, Math.round((v / maxVal) * 100))}%`,
                opacity: v === 0 ? 0.25 : 0.92,
              }}
            />
          </div>
          {large && <small className="hs-tk-spark-lbl">{bins[i]}</small>}
        </div>
      ))}
    </div>
  );
}

function CoreCardHoverImg({ cardId, nameZh }: { cardId: string; nameZh: string }) {
  const urls = useMemo(() => getCardRenderUrls(cardId), [cardId]);
  const [idx, setIdx] = useState(0);
  const url = idx < urls.length ? urls[idx] : null;
  if (!url) {
    return <div style={{ padding: '8px 12px', fontSize: 12.5, fontWeight: 600 }}>{nameZh}</div>;
  }
  return (
    <img
      src={url}
      alt={nameZh}
      style={{ width: 212, height: 'auto', display: 'block', filter: 'drop-shadow(0 10px 22px rgba(0,0,0,0.45))' }}
      decoding="async"
      referrerPolicy="no-referrer"
      onError={() => setIdx((i) => i + 1)}
    />
  );
}

function CoreCardArtChip({
  card,
}: {
  card: { card_id: string; name_zh: string; cost: number; rarity: string };
}) {
  const tileUrls = useMemo(() => getCardTileUrls(card.card_id), [card.card_id]);
  const [tileIdx, setTileIdx] = useState(0);
  const [loaded, setLoaded] = useState(false);

  useEffect(() => {
    setTileIdx(0);
    setLoaded(false);
  }, [card.card_id]);

  const tileUrl = tileIdx < tileUrls.length ? tileUrls[tileIdx] : null;
  const rar = (card.rarity || '').toUpperCase();
  const isLeg = rar === 'LEGENDARY';
  const isEpic = rar === 'EPIC';

  return (
    <Popover
      trigger="hover"
      placement="top"
      arrow={false}
      mouseEnterDelay={0.14}
      mouseLeaveDelay={0.04}
      styles={{ body: { background: 'transparent', boxShadow: 'none', padding: 0 } }}
      content={<CoreCardHoverImg cardId={card.card_id} nameZh={card.name_zh} />}
    >
      <div className={`hs-meta-core-tile ${isLeg ? 'is-leg' : isEpic ? 'is-epic' : ''}`}>
        {tileUrl && (
          <img
            src={tileUrl}
            alt=""
            aria-hidden="true"
            className={`hs-meta-core-art ${loaded ? 'is-loaded' : ''}`}
            loading="lazy"
            decoding="async"
            referrerPolicy="no-referrer"
            onLoad={() => setLoaded(true)}
            onError={() => {
              setLoaded(false);
              setTileIdx((p) => p + 1);
            }}
          />
        )}
        <div className="hs-meta-core-mask" aria-hidden="true" />
        <span className="hs-meta-core-cost">{card.cost}</span>
        <span className="hs-meta-core-name">{card.name_zh}</span>
        {isLeg ? (
          <span className="hs-meta-core-rar is-leg" title="传说核心">★</span>
        ) : isEpic ? (
          <span className="hs-meta-core-rar is-epic" title="史诗核心">◆</span>
        ) : null}
      </div>
    </Popover>
  );
}

function ClassFilterRibbon({
  activeClass,
  countsByClass,
  totalCount,
  totalUnit,
  onSelect,
}: {
  activeClass: string;
  countsByClass: Record<string, number>;
  totalCount: number;
  totalUnit: string;
  onSelect: (cls: string) => void;
}) {
  return (
    <div className="hs-meta-class-ribbon" role="tablist" aria-label="11 职业快速筛选">
      <button
        type="button"
        role="tab"
        aria-selected={activeClass === 'ALL'}
        className={`hs-meta-cls-pill is-all ${activeClass === 'ALL' ? 'is-active' : ''}`}
        onClick={() => onSelect('ALL')}
      >
        <span>全部 {totalCount} {totalUnit}</span>
      </button>
      {CLASS_THEMES.map((cls) => {
        const cnt = countsByClass[cls.code] || 0;
        const isActive = activeClass === cls.code;
        const IconComp = cls.Icon;
        return (
          <button
            key={cls.code}
            type="button"
            role="tab"
            aria-selected={isActive}
            style={classVarsStyle(cls.code)}
            className={`hs-meta-cls-pill ${isActive ? 'is-active' : ''} ${cnt === 0 ? 'is-zero' : ''}`}
            onClick={() => onSelect(isActive ? 'ALL' : cls.code)}
          >
            <span className="hs-meta-cls-emblem">
              <IconComp size={12} weight="fill" />
            </span>
            <span className="hs-meta-cls-lbl">{cls.short}</span>
            <span className="hs-meta-cls-cnt">{cnt}</span>
          </button>
        );
      })}
    </div>
  );
}

interface MetaDeckCluster {
  clusterKey: string;
  primary: TrackerStandardMetaDeck;
  variants: TrackerStandardMetaDeck[];
  totalGames: number;
  totalShare: number;
  bestWinrate: number | null;
}

function computeVariantDiff(
  baseCards: DeckCardRow[] | undefined,
  currentCards: DeckCardRow[] | undefined
): { added: Array<{ name: string; delta: number }>; removed: Array<{ name: string; delta: number }> } {
  if (!baseCards?.length || !currentCards?.length) return { added: [], removed: [] };
  const baseMap = new Map<string, { name: string; count: number }>();
  const curMap = new Map<string, { name: string; count: number }>();
  for (const c of baseCards) baseMap.set(c.id, { name: c.name, count: c.count });
  for (const c of currentCards) curMap.set(c.id, { name: c.name, count: c.count });

  const added: Array<{ name: string; delta: number }> = [];
  const removed: Array<{ name: string; delta: number }> = [];

  for (const [cid, cur] of curMap.entries()) {
    const prev = baseMap.get(cid)?.count || 0;
    if (cur.count > prev) added.push({ name: cur.name, delta: cur.count - prev });
  }
  for (const [cid, prev] of baseMap.entries()) {
    const cur = curMap.get(cid)?.count || 0;
    if (prev.count > cur) removed.push({ name: prev.name, delta: prev.count - cur });
  }
  return { added, removed };
}

function computeClusterFlexIds(variants: TrackerStandardMetaDeck[]): Set<string> {
  const flex = new Set<string>();
  if (variants.length <= 1) return flex;
  const allIds = new Set<string>();
  for (const v of variants) {
    for (const c of v.cards_preview || []) allIds.add(c.id);
  }
  for (const cid of allIds) {
    let firstCnt: number | null = null;
    for (const v of variants) {
      const cnt = v.cards_preview?.find((c) => c.id === cid)?.count || 0;
      if (firstCnt === null) firstCnt = cnt;
      else if (cnt !== firstCnt) {
        flex.add(cid);
        break;
      }
    }
  }
  return flex;
}

function matrixCellTone(wr: number | null): 'win' | 'even' | 'loss' | 'empty' {
  if (wr == null) return 'empty';
  if (wr >= 55) return 'win';
  if (wr <= 44.9) return 'loss';
  return 'even';
}

function winrateTone(wr: number | null): 't1' | 't2' | 'even' | 'loss' {
  if (wr == null) return 'even';
  if (wr >= 58) return 't1';
  if (wr >= 54) return 't2';
  if (wr < 50) return 'loss';
  return 'even';
}

type StudioModalState =
  | { open: false }
  | {
      open: true;
      kind: 'meta';
      cluster: MetaDeckCluster;
      variantIdx: number;
    }
  | {
      open: true;
      kind: 'arena_highwin';
      run: TrackerArenaHighWinRun;
    }
  | {
      open: true;
      kind: 'arena_personal';
      run: TrackerDashboardResponse['arena_runs'][number];
      cards: DeckCardRow[];
      loading: boolean;
    };

let _cachedDashboard: TrackerDashboardResponse | null = null;
let _cachedTrackerConfig: TrackerConfig | null = null;
let _cachedHighWins: TrackerArenaHighWinRun[] = [];
let _cachedHighWinsSource = '';
let _cachedMetaDecks: TrackerStandardMetaDeck[] = [];

export const TrackerDashboardPanel: React.FC<{
  initialConfig?: TrackerConfig | null;
  initialEnabled?: boolean;
  onConfigChanged?: (cfg: TrackerConfig) => void;
  onOpenSampleReplay?: (sampleMatchId?: string) => void;
  onTrainWithHandoff?: (handoff: SampleTrainingHandoff) => void;
}> = ({ initialConfig, initialEnabled, onConfigChanged, onOpenSampleReplay, onTrainWithHandoff }) => {
  const { message } = AntdApp.useApp();
  const [importingReplayKey, setImportingReplayKey] = useState<string | null>(null);
  const [subTab, setSubTab] = useState<SubTab>('matrix');

  // Matrix filters
  const [modeFilter, setModeFilter] = useState<string>('all');
  const [daysFilter, setDaysFilter] = useState<number>(0);
  const [deckFilter, setDeckFilter] = useState<string>('all');
  const [patchOnly, setPatchOnly] = useState<boolean>(false);

  // Standard Meta filters (default to mainstream popularity so top sample decks rank naturally)
  const [metaClassFilter, setMetaClassFilter] = useState<string>('ALL');
  const [metaSortBy, setMetaSortBy] = useState<'games' | 'winrate' | 'dust'>('games');
  const [metaGroupMode, setMetaGroupMode] = useState<'grouped' | 'all'>('grouped');
  const [metaTierFilter, setMetaTierFilter] = useState<'ALL' | 'T1' | 'T2'>('ALL');
  const [metaSearch, setMetaSearch] = useState<string>('');

  // Arena High-Win & Personal Runs filters
  const [arenaClassFilter, setArenaClassFilter] = useState<string>('ALL');
  const [arenaWinFilter, setArenaWinFilter] = useState<'ALL' | '12_0' | '12'>('ALL');
  const [arenaSortBy, setArenaSortBy] = useState<'crown' | 'score' | 'recent'>('crown');
  const [arenaSearch, setArenaSearch] = useState<string>('');

  const [loading, setLoading] = useState<boolean>(() => _cachedDashboard === null);
  const [savingCfg, setSavingCfg] = useState<boolean>(false);
  const [dashboard, setDashboard] = useState<TrackerDashboardResponse | null>(() => _cachedDashboard);
  const [trackerCfg, setTrackerCfg] = useState<TrackerConfig | null>(
    () => _cachedTrackerConfig ?? initialConfig ?? _cachedDashboard?.config ?? null
  );
  const [highWins, setHighWins] = useState<TrackerArenaHighWinRun[]>(() => _cachedHighWins);
  const [highWinsLoading, setHighWinsLoading] = useState<boolean>(false);
  const [highWinsSource, setHighWinsSource] = useState<string>(() => _cachedHighWinsSource);
  const [metaDecks, setMetaDecks] = useState<TrackerStandardMetaDeck[]>(() => _cachedMetaDecks);
  const [metaDecksLoading, setMetaDecksLoading] = useState<boolean>(false);

  // Unified Rich 2-Column 30-Card Studio Modal (zero side occlusion!)
  const [studioModal, setStudioModal] = useState<StudioModalState>({ open: false });

  useEffect(() => {
    if (initialConfig && !trackerCfg) {
      _cachedTrackerConfig = initialConfig;
      setTrackerCfg(initialConfig);
    }
  }, [initialConfig, trackerCfg]);

  const loadDashboard = useCallback(async () => {
    setLoading(true);
    try {
      const res = await api.getTrackerDashboard({
        mode: modeFilter,
        deck: deckFilter,
        days: daysFilter,
        patch: patchOnly,
      });
      if (res?.ok) {
        _cachedDashboard = res;
        setDashboard(res);
        if (res.config) {
          _cachedTrackerConfig = res.config;
          setTrackerCfg(res.config);
        }
      }
    } catch (err) {
      message.error(err instanceof Error ? err.message : '加载记牌器统计失败');
    } finally {
      setLoading(false);
    }
  }, [daysFilter, deckFilter, message, modeFilter, patchOnly]);

  const loadHighWins = useCallback(async (refresh = false) => {
    setHighWinsLoading(true);
    try {
      const res = await api.getTrackerArenaHighWins({
        hero_class: 'ALL',
        limit: 72,
        refresh,
      });
      if (res?.ok) {
        const nextRuns = res.runs || [];
        const nextSource = res.source || '';
        _cachedHighWins = nextRuns;
        _cachedHighWinsSource = nextSource;
        setHighWins(nextRuns);
        setHighWinsSource(nextSource);
      }
    } catch {
      // fail-soft offline
    } finally {
      setHighWinsLoading(false);
    }
  }, []);

  const backendMetaSort = metaSortBy === 'winrate' ? 'winrate' : 'games';
  const loadMetaDecks = useCallback(
    async (refresh = false) => {
      setMetaDecksLoading(true);
      try {
        const res = await api.getTrackerStandardMetaDecks({
          hero_class: 'ALL',
          sort_by: backendMetaSort,
          limit: 96,
          refresh,
        });
        if (res?.ok) {
          const nextDecks = res.decks || [];
          _cachedMetaDecks = nextDecks;
          setMetaDecks(nextDecks);
        }
      } catch {
        // fail-soft offline
      } finally {
        setMetaDecksLoading(false);
      }
    },
    [backendMetaSort]
  );

  useEffect(() => {
    void loadDashboard();
  }, [loadDashboard]);

  useEffect(() => {
    void loadHighWins(false);
  }, [loadHighWins]);

  useEffect(() => {
    void loadMetaDecks(false);
  }, [loadMetaDecks]);

  const cfg = trackerCfg ?? dashboard?.config ?? initialConfig ?? null;
  const resolvedEnabled = cfg ? Boolean(cfg.enabled) : initialEnabled;

  const patchConfig = useCallback(
    async (patch: Partial<TrackerConfig>, toast?: string) => {
      setSavingCfg(true);
      try {
        const res = await api.saveTrackerConfig(patch);
        if (res?.ok && res.config) {
          _cachedTrackerConfig = res.config;
          setTrackerCfg(res.config);
          setDashboard((prev) => {
            const next = prev ? { ...prev, config: res.config, running: res.running } : prev;
            if (next) _cachedDashboard = next;
            return next;
          });
          onConfigChanged?.(res.config);
          if (toast) message.success(toast);
        } else {
          message.error(res?.error || '保存记牌器设置失败');
        }
      } catch (err) {
        message.error(err instanceof Error ? err.message : '保存记牌器设置异常');
      } finally {
        setSavingCfg(false);
      }
    },
    [message, onConfigChanged]
  );

  const handleCopyCode = useCallback(
    async (code: string, label: string) => {
      if (!code) return;
      try {
        await navigator.clipboard.writeText(code);
        message.success(`已复制「${label}」套牌码`);
      } catch {
        message.warning('复制失败，请手动复制套牌码');
      }
    },
    [message]
  );

  const handleSendMetaDeckToTraining = useCallback(
    (info: { heroClass: string; heroClassZh: string; name: string; deckCode: string }) => {
      if (!onTrainWithHandoff || !info.deckCode) return;
      onTrainWithHandoff({
        ok: true,
        match_id: '',
        my_class: info.heroClass,
        my_class_zh: info.heroClassZh,
        my_deck_name: info.name,
        my_deck_code: info.deckCode,
        opp_class: '',
        opp_class_zh: '',
        opp_archetype: '',
        opp_deck_code: '',
        opp_deck_confidence: 0,
        suggested_rounds: 6,
        suggested_games_per_round: 24,
        can_direct_train: true,
      });
    },
    [onTrainWithHandoff]
  );

  const openPersonalRunModal = useCallback(
    async (run: TrackerDashboardResponse['arena_runs'][number]) => {
      if (!run.deck_code && (!run.drafted_cards || run.drafted_cards.length === 0)) {
        message.info('该轮次暂未记录到详细卡牌清单');
        return;
      }
      setStudioModal({
        open: true,
        kind: 'arena_personal',
        run,
        cards: [],
        loading: true,
      });
      try {
        const res = await api.previewDeck(
          run.deck_code
            ? { code: run.deck_code }
            : { name: `${run.hero_class_zh}轮次`, card_ids: run.drafted_cards, hero_class: run.hero_class }
        );
        setStudioModal((prev) =>
          prev.open && prev.kind === 'arena_personal' && prev.run.draft_deck_id === run.draft_deck_id
            ? { ...prev, loading: false, cards: res?.ok && res.deck?.cards ? res.deck.cards : [] }
            : prev
        );
      } catch {
        setStudioModal((prev) =>
          prev.open && prev.kind === 'arena_personal' ? { ...prev, loading: false } : prev
        );
      }
    },
    [message]
  );

  // --- Standard Meta Clustering, Filtering & Class Counts ---
  const { metaClusters, metaClassCounts, totalMetaCount } = useMemo(() => {
    const q = metaSearch.trim().toLowerCase();
    const matchesSearchAndTier = (d: TrackerStandardMetaDeck) => {
      if (metaTierFilter === 'T1' && (d.winrate == null || d.winrate < 58)) return false;
      if (metaTierFilter === 'T2' && (d.winrate == null || d.winrate < 54 || d.winrate >= 58)) return false;
      if (!q) return true;
      if (d.name.toLowerCase().includes(q)) return true;
      if ((d.name_en || '').toLowerCase().includes(q)) return true;
      if (d.hero_class_zh.toLowerCase().includes(q)) return true;
      if (d.notable_cards?.some((c) => c.name_zh.toLowerCase().includes(q))) return true;
      if (d.cards_preview?.some((c) => c.name.toLowerCase().includes(q))) return true;
      return false;
    };

    const preFiltered = metaDecks.filter(matchesSearchAndTier);

    const buildClusters = (list: TrackerStandardMetaDeck[]): MetaDeckCluster[] => {
      if (metaGroupMode === 'all') {
        return list.map((d) => ({
          clusterKey: d.id,
          primary: d,
          variants: [d],
          totalGames: d.games,
          totalShare: d.meta_share || 0,
          bestWinrate: d.winrate,
        }));
      }
      const map = new Map<string, TrackerStandardMetaDeck[]>();
      for (const d of list) {
        const gkey = d.archetype_key || `${d.hero_class}::${d.name}`;
        const arr = map.get(gkey) || [];
        arr.push(d);
        map.set(gkey, arr);
      }
      const clusters: MetaDeckCluster[] = [];
      for (const [gkey, arr] of map.entries()) {
        const sortedVars = [...arr].sort((a, b) => {
          if (metaSortBy === 'winrate') {
            return (b.winrate ?? 0) - (a.winrate ?? 0) || b.games - a.games;
          }
          if (metaSortBy === 'dust') {
            return (a.dust_cost ?? 99999) - (b.dust_cost ?? 99999) || (b.winrate ?? 0) - (a.winrate ?? 0);
          }
          return b.games - a.games || (b.winrate ?? 0) - (a.winrate ?? 0);
        });
        const totalGames = sortedVars.reduce((acc, x) => acc + (x.games || 0), 0);
        const totalShare = Number(
          sortedVars.reduce((acc, x) => acc + (x.meta_share || 0), 0).toFixed(1)
        );
        const wrs = sortedVars.map((x) => x.winrate).filter((w): w is number => w != null);
        const bestWinrate = wrs.length ? Math.max(...wrs) : null;
        clusters.push({
          clusterKey: gkey,
          primary: sortedVars[0],
          variants: sortedVars,
          totalGames,
          totalShare,
          bestWinrate,
        });
      }
      return clusters;
    };

    const allClusters = buildClusters(preFiltered);
    const counts: Record<string, number> = {};
    for (const c of allClusters) {
      counts[c.primary.hero_class] = (counts[c.primary.hero_class] || 0) + 1;
    }

    const classFiltered =
      metaClassFilter === 'ALL'
        ? allClusters
        : allClusters.filter((c) => c.primary.hero_class === metaClassFilter);

    classFiltered.sort((a, b) => {
      if (metaSortBy === 'winrate') {
        return (b.primary.winrate ?? 0) - (a.primary.winrate ?? 0) || b.totalGames - a.totalGames;
      }
      if (metaSortBy === 'dust') {
        return (a.primary.dust_cost ?? 99999) - (b.primary.dust_cost ?? 99999) || b.totalGames - a.totalGames;
      }
      return b.totalGames - a.totalGames || (b.primary.winrate ?? 0) - (a.primary.winrate ?? 0);
    });

    return {
      metaClusters: classFiltered,
      metaClassCounts: counts,
      totalMetaCount: allClusters.length,
    };
  }, [metaClassFilter, metaDecks, metaGroupMode, metaSearch, metaSortBy, metaTierFilter]);

  // --- Arena High-Win Filtering & Class Counts ---
  const { filteredHighWins, arenaClassCounts, totalArenaCount } = useMemo(() => {
    const q = arenaSearch.trim().toLowerCase();
    const base = highWins.filter((r) => {
      if (arenaWinFilter === '12_0' && !(r.wins >= 12 && r.losses === 0)) return false;
      if (arenaWinFilter === '12' && r.wins < 12) return false;
      if (!q) return true;
      if (r.hero_class_zh.toLowerCase().includes(q)) return true;
      if (r.notable_cards?.some((c) => c.name_zh.toLowerCase().includes(q))) return true;
      if (r.cards_preview?.some((c) => c.name.toLowerCase().includes(q))) return true;
      return false;
    });

    const counts: Record<string, number> = {};
    for (const r of base) {
      counts[r.hero_class] = (counts[r.hero_class] || 0) + 1;
    }

    const clsList =
      arenaClassFilter === 'ALL' ? [...base] : base.filter((r) => r.hero_class === arenaClassFilter);

    clsList.sort((a, b) => {
      if (arenaSortBy === 'score') {
        return b.deck_score - a.deck_score || b.wins - a.wins || a.losses - b.losses;
      }
      if (arenaSortBy === 'recent') {
        return (b.created_at || '').localeCompare(a.created_at || '');
      }
      return b.wins - a.wins || a.losses - b.losses || b.deck_score - a.deck_score;
    });

    return {
      filteredHighWins: clsList,
      arenaClassCounts: counts,
      totalArenaCount: base.length,
    };
  }, [arenaClassFilter, arenaSearch, arenaSortBy, arenaWinFilter, highWins]);

  const visibleMatrixClasses = useMemo(() => {
    return dashboard?.matrix_classes || [];
  }, [dashboard?.matrix_classes]);

  const handleOpenMatchReplay = useCallback(
    async (m: TrackerDashboardResponse['recent_matches'][number]) => {
      if (m.sample_match_id) {
        onOpenSampleReplay?.(m.sample_match_id);
        return;
      }
      setImportingReplayKey(m.match_key);
      try {
        const res = await api.resolveTrackerReplay({
          match_key: m.match_key,
          my_class: m.my_class,
          oppo_class: m.oppo_class,
          result: m.result,
          played_at: m.played_at,
          turns: m.turns,
        });
        if (res?.ok && res.sample_match_id) {
          const resolvedId = res.sample_match_id;
          setDashboard((prev) =>
            prev
              ? {
                  ...prev,
                  recent_matches: prev.recent_matches.map((row) =>
                    row.match_key === m.match_key ? { ...row, sample_match_id: resolvedId } : row
                  ),
                }
              : prev
          );
          onOpenSampleReplay?.(resolvedId);
          return;
        }
        message.info(res?.error || '当前炉石日志中未找到该局完整回放步骤，已为你打开样本与复盘库');
        onOpenSampleReplay?.();
      } catch {
        message.warning('解析对局回放超时，已为你打开样本与复盘库');
        onOpenSampleReplay?.();
      } finally {
        setImportingReplayKey(null);
      }
    },
    [message, onOpenSampleReplay]
  );

  // Derived data for the Rich 30-Card Studio Modal
  const modalResolved = useMemo(() => {
    if (!studioModal.open) return null;
    if (studioModal.kind === 'meta') {
      const { cluster, variantIdx } = studioModal;
      const v = cluster.variants[variantIdx] || cluster.variants[0];
      const flexIds = computeClusterFlexIds(cluster.variants);
      const diff =
        variantIdx > 0
          ? computeVariantDiff(cluster.variants[0]?.cards_preview, v?.cards_preview)
          : { added: [], removed: [] };
      return {
        kind: 'meta' as const,
        heroClass: v.hero_class,
        heroClassZh: v.hero_class_zh,
        title: v.name,
        subtitle: v.name_en && v.name_en !== v.name ? v.name_en : '',
        badgeText: v.winrate != null ? `胜率 ${v.winrate.toFixed(1)}%` : 'V7 基准卡组',
        metaText: [
          v.games > 0 ? `${v.games.toLocaleString()} 场` : '',
          (v.dust_cost ?? 0) > 0 ? `✦ ${v.dust_cost!.toLocaleString()} 尘` : '',
          v.v7_matched ? '⚡ V7 模型已匹配' : '',
        ]
          .filter(Boolean)
          .join(' · '),
        deckCode: v.deck_code,
        copyPayload: `### ${v.builtin_name || v.name}\n${v.deck_code}`,
        trainName: v.builtin_name || v.name,
        canTrain: Boolean(onTrainWithHandoff && v.deck_code),
        manaCurve: v.mana_curve,
        composition: v.composition,
        cards: v.cards_preview || [],
        loading: false,
        variants: cluster.variants,
        variantIdx,
        flexIds,
        diff,
      };
    }
    if (studioModal.kind === 'arena_highwin') {
      const r = studioModal.run;
      const isFlawless = r.wins >= 12 && r.losses === 0;
      return {
        kind: 'arena_highwin' as const,
        heroClass: r.hero_class,
        heroClassZh: r.hero_class_zh,
        title: r.notable_cards?.[0]?.name_zh
          ? `${r.hero_class_zh} · ${r.notable_cards[0].name_zh}体系`
          : `${r.hero_class_zh}殿堂高胜构筑`,
        subtitle: isFlawless ? '12-0 无败皇冠' : `${r.wins}-${r.losses} 殿堂高胜`,
        badgeText: `🏆 ${r.wins}-${r.losses}`,
        metaText: [
          r.deck_score > 0 ? `套牌评分 ${r.deck_score.toFixed(1)}` : '',
          (r.dust_cost ?? 0) > 0 ? `✦ ${r.dust_cost!.toLocaleString()} 尘等值` : '',
          r.created_at ? dayjs(r.created_at).format('YYYY-MM-DD') : '',
        ]
          .filter(Boolean)
          .join(' · '),
        deckCode: r.deck_code,
        copyPayload: r.deck_code,
        trainName: '',
        canTrain: false,
        manaCurve: r.mana_curve || {},
        composition: r.composition,
        cards: r.cards_preview || [],
        loading: false,
        variants: [] as TrackerStandardMetaDeck[],
        variantIdx: 0,
        flexIds: new Set<string>(),
        diff: { added: [], removed: [] },
      };
    }
    const pr = studioModal.run;
    return {
      kind: 'arena_personal' as const,
      heroClass: pr.hero_class,
      heroClassZh: pr.hero_class_zh,
      title: `我的竞技场轮次 · ${pr.hero_class_zh}`,
      subtitle: `已选 ${pr.drafted_count} 张`,
      badgeText: `${pr.wins}胜 ${pr.losses}负`,
      metaText: pr.avg_score > 0 ? `选牌均分 ${pr.avg_score.toFixed(1)}` : '',
      deckCode: pr.deck_code || '',
      copyPayload: pr.deck_code || '',
      trainName: '',
      canTrain: false,
      manaCurve: pr.mana_curve,
      composition: undefined,
      cards: studioModal.cards,
      loading: studioModal.loading,
      variants: [] as TrackerStandardMetaDeck[],
      variantIdx: 0,
      flexIds: new Set<string>(),
      diff: { added: [], removed: [] },
    };
  }, [onTrainWithHandoff, studioModal]);

  const kpis = dashboard?.kpis;

  return (
    <div className="hs-tk-dash-root">
      <div className="hs-tk-page-head">
        <div>
          <h1 className="hs-tk-page-title">记牌器与数据</h1>
        </div>
        <Space size={8}>
          <Button
            size="small"
            icon={<ArrowsClockwise size={14} />}
            loading={loading}
            onClick={() => void loadDashboard()}
          >
            刷新数据
          </Button>
        </Space>
      </div>

      {/* Top Independent Pure-Log HUD Control Card */}
      <div className="hs-bezel hs-tk-ctrl-card">
        <div className="hs-tk-ctrl-top">
          <div className="hs-tk-ctrl-left">
            <Text strong style={{ fontSize: 15 }}>
              独立纯日志记牌器 HUD
            </Text>
            <span
              className={`hs-tk-live-pill ${
                resolvedEnabled === undefined ? 'is-off' : resolvedEnabled ? 'is-on' : 'is-off'
              }`}
              style={resolvedEnabled === undefined ? { opacity: 0.6 } : undefined}
            >
              <span className="hs-tk-live-dot" />
              {resolvedEnabled === undefined
                ? '正在同步记牌器状态…'
                : resolvedEnabled
                  ? '纯日志常驻运行中 · 零内存注入'
                  : '未启用 · 点击开关即可独立常驻'}
            </span>
            {resolvedEnabled !== undefined ? (
              <Switch
                checked={resolvedEnabled}
                loading={savingCfg}
                onChange={(checked) =>
                  void patchConfig(
                    { enabled: checked },
                    checked ? '纯日志记牌器 HUD 已开启，进入对局自动显示' : '已关闭记牌器 HUD'
                  )
                }
              />
            ) : (
              <span style={{ display: 'inline-block', width: 44, height: 22 }} aria-hidden="true" />
            )}
          </div>

          <div className="hs-tk-ctrl-right">
            <div className="hs-tk-opacity-box">
              <Text type="secondary" style={{ fontSize: 12, whiteSpace: 'nowrap' }}>
                透明度 {Math.round((cfg?.opacity ?? 0.92) * 100)}%
              </Text>
              <Slider
                min={60}
                max={100}
                value={Math.round((cfg?.opacity ?? 0.92) * 100)}
                style={{ width: 96, margin: '0 4px' }}
                onChangeComplete={(v) => void patchConfig({ opacity: Number(v) / 100 })}
              />
            </div>
            <Button
              size="small"
              type={cfg?.unlocked ? 'primary' : 'default'}
              icon={cfg?.unlocked ? <LockSimpleOpen size={14} /> : <LockSimple size={14} />}
              onClick={() =>
                void patchConfig(
                  { unlocked: !cfg?.unlocked },
                  !cfg?.unlocked ? '已解锁浮窗：可在对局画面拖拽左右面板顶部' : '已锁定浮窗位置'
                )
              }
            >
              {cfg?.unlocked ? '锁定浮窗位置' : '解锁浮窗位置'}
            </Button>
          </div>
        </div>

        <div className="hs-tk-pill-row">
          {MODULE_PILLS.map((item) => {
            const active = cfg ? Boolean(cfg[item.key]) : false;
            return (
              <Tooltip key={item.key} title={item.tip}>
                <button
                  type="button"
                  disabled={!cfg}
                  className={`hs-tk-mod-pill ${active ? 'is-active' : ''}`}
                  style={!cfg ? { opacity: 0.45 } : undefined}
                  onClick={() => cfg && void patchConfig({ [item.key]: !active })}
                >
                  {active && <Check size={12} weight="bold" />}
                  <span>{item.label}</span>
                </button>
              </Tooltip>
            );
          })}
        </div>
      </div>

      {/* Sub-Tabs Bar (Single-Line Clean Layout) */}
      <div className="hs-tk-subbar">
        <Segmented
          value={subTab}
          onChange={(v) => setSubTab(v as SubTab)}
          options={[
            { value: 'matrix', label: '战绩与对阵矩阵' },
            { value: 'meta', label: '天梯标准热门卡组' },
            { value: 'arena', label: '竞技场轮次与高胜库' },
            { value: 'appearance', label: '浮窗外观设置' },
          ]}
        />

        {subTab === 'matrix' && (
          <Space size={8} wrap>
            <Select
              size="small"
              value={modeFilter}
              onChange={setModeFilter}
              style={{ width: 148 }}
              options={[
                { value: 'all', label: '全部模式 (天梯/竞技场)' },
                { value: 'standard', label: '天梯标准' },
                { value: 'wild', label: '天梯狂野' },
                { value: 'arena', label: '竞技场' },
              ]}
            />
            <Select
              size="small"
              value={patchOnly ? -1 : daysFilter}
              onChange={(val) => {
                if (val === -1) {
                  setPatchOnly(true);
                  setDaysFilter(0);
                } else {
                  setPatchOnly(false);
                  setDaysFilter(val);
                }
              }}
              style={{ width: 126 }}
              options={[
                { value: 0, label: '全部时间' },
                {
                  value: -1,
                  label: dashboard?.current_build
                    ? `当前补丁 (${dashboard.current_build})`
                    : '当前补丁',
                },
                { value: 7, label: '近 7 天' },
                { value: 30, label: '近 30 天' },
              ]}
            />
            <Select
              size="small"
              value={deckFilter}
              onChange={setDeckFilter}
              style={{ width: 140 }}
              options={[
                { value: 'all', label: '全部卡组' },
                ...(dashboard?.deck_options || []).map((d) => ({ value: d, label: d })),
              ]}
            />
          </Space>
        )}

        {subTab === 'meta' && (
          <Space size={7} wrap>
            <Segmented
              size="small"
              value={metaGroupMode}
              onChange={(v) => setMetaGroupMode(v as 'grouped' | 'all')}
              options={[
                { value: 'grouped', label: '按流派聚合' },
                { value: 'all', label: '全部构筑' },
              ]}
            />
            <Segmented
              size="small"
              value={metaTierFilter}
              onChange={(v) => setMetaTierFilter(v as 'ALL' | 'T1' | 'T2')}
              options={[
                { value: 'ALL', label: '全部' },
                { value: 'T1', label: 'T1 ≥58%' },
                { value: 'T2', label: 'T2 强势' },
              ]}
            />
            <Select
              size="small"
              value={metaSortBy}
              onChange={(v) => setMetaSortBy(v as 'games' | 'winrate' | 'dust')}
              style={{ width: 126 }}
              options={[
                { value: 'games', label: '按环境热度' },
                { value: 'winrate', label: '按实战胜率' },
                { value: 'dust', label: '按合成尘数' },
              ]}
            />
            <Input
              size="small"
              allowClear
              prefix={<MagnifyingGlass size={13} />}
              placeholder="搜流派或单卡..."
              value={metaSearch}
              onChange={(e) => setMetaSearch(e.target.value)}
              style={{ width: 148 }}
            />
            <Button
              size="small"
              icon={<ArrowsClockwise size={13} />}
              loading={metaDecksLoading}
              onClick={() => void loadMetaDecks(true)}
            >
              刷新
            </Button>
          </Space>
        )}

        {subTab === 'arena' && (
          <Space size={7} wrap>
            <Segmented
              size="small"
              value={arenaWinFilter}
              onChange={(v) => setArenaWinFilter(v as 'ALL' | '12_0' | '12')}
              options={[
                { value: 'ALL', label: '全部高胜' },
                { value: '12_0', label: '🏆 12-0 无败' },
                { value: '12', label: '12 胜殿堂' },
              ]}
            />
            <Select
              size="small"
              value={arenaSortBy}
              onChange={(v) => setArenaSortBy(v as 'crown' | 'score' | 'recent')}
              style={{ width: 124 }}
              options={[
                { value: 'crown', label: '按胜场与评分' },
                { value: 'score', label: '按套牌高分' },
                { value: 'recent', label: '按最新出炉' },
              ]}
            />
            <Input
              size="small"
              allowClear
              prefix={<MagnifyingGlass size={13} />}
              placeholder="搜高胜核心橙卡..."
              value={arenaSearch}
              onChange={(e) => setArenaSearch(e.target.value)}
              style={{ width: 152 }}
            />
            <Button
              size="small"
              icon={<ArrowsClockwise size={13} />}
              loading={highWinsLoading}
              onClick={() => void loadHighWins(true)}
            >
              刷新 12 胜库
            </Button>
          </Space>
        )}
      </div>

      {/* ========================================================================
          TAB 1: Matchup Matrix + KPIs + Quick Arena Preview
          ======================================================================== */}
      {subTab === 'matrix' && (
        <>
          <div className="hs-tk-kpi-grid">
            <div className="hs-bezel hs-tk-kpi-card">
              <span className="hs-tk-kpi-lbl">总记录对局</span>
              <strong className="hs-tk-kpi-val">{kpis?.total_matches ?? 0} 场</strong>
              <span className="hs-tk-kpi-sub">
                天梯 {kpis?.constructed_matches ?? 0} · 竞技场 {kpis?.arena_matches ?? 0}
              </span>
            </div>
            <div className="hs-bezel hs-tk-kpi-card">
              <span className="hs-tk-kpi-lbl">天梯综合胜率</span>
              <strong className="hs-tk-kpi-val is-emerald">
                {kpis?.constructed_win_rate != null ? `${kpis.constructed_win_rate.toFixed(1)}%` : '—'}
              </strong>
              <span className="hs-tk-kpi-sub">
                先手 {kpis?.going_first_win_rate != null ? `${kpis.going_first_win_rate}%` : '—'} · 后手{' '}
                {kpis?.going_second_win_rate != null ? `${kpis.going_second_win_rate}%` : '—'}
              </span>
            </div>
            <div className="hs-bezel hs-tk-kpi-card">
              <span className="hs-tk-kpi-lbl">竞技场平均胜场</span>
              <strong className="hs-tk-kpi-val is-accent">
                {kpis?.arena_avg_wins != null ? `${kpis.arena_avg_wins.toFixed(1)} 胜` : '—'}
              </strong>
              <span className="hs-tk-kpi-sub">
                最高 {kpis?.arena_best_wins ?? 0} 胜 · 共 {kpis?.arena_runs_count ?? 0} 轮
              </span>
            </div>
            <div className="hs-bezel hs-tk-kpi-card">
              <span className="hs-tk-kpi-lbl">已归档复盘样本</span>
              <strong className="hs-tk-kpi-val">{kpis?.archived_samples ?? 0} 局</strong>
              <span className="hs-tk-kpi-sub">含 {kpis?.hard_samples ?? 0} 局胜率骤降错题</span>
            </div>
          </div>

          <div className="hs-tk-main-split">
            <div className="hs-bezel hs-tk-panel-card">
              <div className="hs-tk-card-head">
                <Text strong style={{ fontSize: 14 }}>
                  职业对阵胜率矩阵
                </Text>
                <Text type="secondary" style={{ fontSize: 11.5 }}>
                  按套牌 × 对手职业自动统计
                </Text>
              </div>
              {loading && !dashboard ? (
                <div className="hs-tk-center-pad"><Spin /></div>
              ) : (dashboard?.matrix_rows?.length || 0) === 0 ? (
                <Empty
                  image={Empty.PRESENTED_IMAGE_SIMPLE}
                  description="开启记牌器并完成天梯或竞技场对局后，这里会自动生成职业对阵热力图"
                />
              ) : (
                <div className="hs-tk-matrix-wrap">
                  <table className="hs-tk-matrix">
                    <thead>
                      <tr>
                        <th className="is-row-head">套牌 / 职业</th>
                        {visibleMatrixClasses.map((c) => (
                          <th key={c.code}>{c.label}</th>
                        ))}
                      </tr>
                    </thead>
                    <tbody>
                      {dashboard!.matrix_rows.map((row) => (
                        <tr key={row.row_key}>
                          <td className="is-row-head" title={`${row.row_key} (${row.wins}-${row.losses})`}>
                            <div className="hs-tk-row-name">{row.row_key}</div>
                            <div className="hs-tk-row-sub">
                              {row.win_rate != null ? `${row.win_rate}%` : '—'} ({row.wins}-{row.losses})
                            </div>
                          </td>
                          {visibleMatrixClasses.map((cls) => {
                            const cell = row.vs?.[cls.code];
                            const tone = matrixCellTone(cell?.win_rate ?? null);
                            return (
                              <td key={cls.code}>
                                <div className={`hs-tk-cell tone-${tone}`}>
                                  {cell && cell.total > 0 ? (
                                    <>
                                      <strong>{Math.round(cell.win_rate ?? 0)}%</strong>
                                      <span>{cell.wins}-{cell.losses}</span>
                                    </>
                                  ) : (
                                    <span className="hs-tk-cell-dash">—</span>
                                  )}
                                </div>
                              </td>
                            );
                          })}
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}

              {(dashboard?.recent_matches?.length || 0) > 0 && (
                <div className="hs-tk-recent-block">
                  <div className="hs-tk-subsec-title" style={{ marginTop: 16 }}>
                    <span>近期对局记录 &amp; 对局回放</span>
                    <small>最近 {Math.min(8, dashboard!.recent_matches.length)} 场</small>
                  </div>
                  <div className="hs-tk-recent-list">
                    {dashboard!.recent_matches.slice(0, 8).map((m) => {
                      const isWin = m.result === 'WON';
                      return (
                        <div key={m.match_key} className="hs-tk-recent-row">
                          <div className="hs-tk-recent-left">
                            <Tag
                              bordered={false}
                              color={isWin ? 'success' : 'error'}
                              style={{ margin: 0, minWidth: 38, textAlign: 'center', fontWeight: 700 }}
                            >
                              {isWin ? '胜' : m.result === 'TIED' ? '平' : '负'}
                            </Tag>
                            <span className="hs-tk-recent-title">
                              <strong>{m.deck_name || m.my_class_zh}</strong>
                              <span className="hs-tk-recent-vs">vs</span>
                              <span>{m.oppo_archetype || m.oppo_class_zh}</span>
                            </span>
                          </div>
                          <div className="hs-tk-recent-right">
                            <Text type="secondary" style={{ fontSize: 11.5 }}>
                              {m.going_first === true ? '先手' : m.going_first === false ? '后手' : ''}
                              {m.turns > 0 ? ` · ${m.turns}回合` : ''} · {dayjs.unix(m.played_at).format('MM-DD HH:mm')}
                            </Text>
                            <Button
                              size="small"
                              type={m.sample_match_id ? 'primary' : 'default'}
                              ghost={Boolean(m.sample_match_id)}
                              loading={importingReplayKey === m.match_key}
                              icon={<PlayCircle size={13} weight="fill" />}
                              onClick={() => void handleOpenMatchReplay(m)}
                            >
                              回放
                            </Button>
                          </div>
                        </div>
                      );
                    })}
                  </div>
                </div>
              )}
            </div>

            <div className="hs-bezel hs-tk-panel-card">
              <div className="hs-tk-card-head">
                <Text strong style={{ fontSize: 14 }}>
                  竞技场轮次记录 &amp; 当期 12 胜参考
                </Text>
                <Button type="link" size="small" style={{ padding: 0 }} onClick={() => setSubTab('arena')}>
                  进入高胜库 →
                </Button>
              </div>

              <div className="hs-tk-subsec-title">我的近期轮次</div>
              {(dashboard?.arena_runs?.length || 0) === 0 ? (
                <div className="hs-tk-inline-empty">
                  开启记牌器进入竞技场后，自动同步 Arena.log 轮次与胜场
                </div>
              ) : (
                <div className="hs-tk-runs-list">
                  {dashboard!.arena_runs.slice(0, 3).map((run) => {
                    const cTheme = getClassTheme(run.hero_class);
                    const IconComp = cTheme.Icon;
                    return (
                      <div
                        key={run.draft_deck_id}
                        className="hs-tk-run-row is-themed"
                        style={{ ...classVarsStyle(run.hero_class), cursor: 'pointer' }}
                        onClick={() => void openPersonalRunModal(run)}
                      >
                        <div className="hs-tk-run-left">
                          <span className="hs-meta-cls-emblem">
                            <IconComp size={12} weight="fill" />
                          </span>
                          <strong>
                            {run.hero_class_zh} · {run.wins}胜 {run.losses}负
                          </strong>
                          {run.wins >= 10 ? (
                            <Tag color="gold" bordered={false} style={{ margin: 0, fontSize: 10.5 }}>高胜</Tag>
                          ) : run.wins >= 7 ? (
                            <Tag color="success" bordered={false} style={{ margin: 0, fontSize: 10.5 }}>永动</Tag>
                          ) : null}
                        </div>
                        <div className="hs-tk-run-right">
                          {run.avg_score > 0 && (
                            <Text type="secondary" style={{ fontSize: 11.5 }}>
                              均分 {run.avg_score.toFixed(1)}
                            </Text>
                          )}
                          <MiniCurveSpark curve={run.mana_curve} />
                        </div>
                      </div>
                    );
                  })}
                </div>
              )}

              <div className="hs-tk-subsec-title" style={{ marginTop: 14 }}>
                <span>当期 12 胜殿堂构筑 · Firestone 公开数据</span>
                {highWinsSource && <small>({highWins.length} 套)</small>}
              </div>
              {highWinsLoading && highWins.length === 0 ? (
                <div className="hs-tk-center-pad"><Spin size="small" /></div>
              ) : highWins.length === 0 ? (
                <div className="hs-tk-inline-empty">离线模式下暂未缓存公开高胜数据</div>
              ) : (
                <div className="hs-tk-hw-grid">
                  {highWins.slice(0, 2).map((run) => {
                    const cTheme = getClassTheme(run.hero_class);
                    const IconComp = cTheme.Icon;
                    return (
                      <div
                        key={run.id}
                        className="hs-meta-deck-card is-mini"
                        style={{ ...classVarsStyle(run.hero_class), cursor: 'pointer' }}
                        onClick={() => setStudioModal({ open: true, kind: 'arena_highwin', run })}
                      >
                        <div className="hs-meta-card-top">
                          <span className="hs-meta-tier-badge">
                            <IconComp size={12} weight="fill" />
                            <span>{run.hero_class_zh}</span>
                          </span>
                          <span className="hs-tk-hw-wl">
                            <Trophy size={11} weight="fill" /> {run.wins}-{run.losses}
                          </span>
                        </div>
                        {run.notable_cards?.[0] && <CoreCardArtChip card={run.notable_cards[0]} />}
                        <div className="hs-meta-card-actions" onClick={(e) => e.stopPropagation()}>
                          <Button
                            size="small"
                            icon={<Copy size={12} />}
                            onClick={() => void handleCopyCode(run.deck_code, `${run.hero_class_zh} ${run.wins}胜`)}
                          >
                            复制
                          </Button>
                          <Button
                            size="small"
                            icon={<Eye size={12} />}
                            onClick={() => setStudioModal({ open: true, kind: 'arena_highwin', run })}
                          >
                            牌表弹窗
                          </Button>
                        </div>
                      </div>
                    );
                  })}
                </div>
              )}
            </div>
          </div>
        </>
      )}

      {/* ========================================================================
          TAB 2: Standard Meta Tier Decks (Full-Width 11-Class Grid + Click-to-Modal)
          ======================================================================== */}
      {subTab === 'meta' && (
        <div className="hs-meta-studio-root">
          <ClassFilterRibbon
            activeClass={metaClassFilter}
            countsByClass={metaClassCounts}
            totalCount={totalMetaCount}
            totalUnit={metaGroupMode === 'grouped' ? '流派' : '套'}
            onSelect={setMetaClassFilter}
          />

          {metaDecksLoading && metaDecks.length === 0 ? (
            <div className="hs-bezel hs-tk-panel-card hs-tk-center-pad"><Spin /></div>
          ) : metaClusters.length === 0 ? (
            <div className="hs-bezel hs-tk-panel-card">
              <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="当前筛选条件下暂无匹配的标准热门卡组" />
            </div>
          ) : (
            <div className="hs-meta-cards-grid is-full-width">
              {metaClusters.map((cluster, idx) => {
                const d = cluster.primary;
                const cTheme = getClassTheme(d.hero_class);
                const IconComp = cTheme.Icon;
                const wr = d.winrate;
                const tone = winrateTone(wr);
                const tierLabel =
                  wr == null ? '基准' : wr >= 58 ? 'T1 统治' : wr >= 54 ? 'T2 强势' : 'T3 活跃';
                const formattedClipboard = `### ${d.builtin_name || d.name}\n${d.deck_code}`;

                return (
                  <article
                    key={cluster.clusterKey}
                    style={classVarsStyle(d.hero_class)}
                    className="hs-meta-deck-card"
                    onClick={() =>
                      setStudioModal({
                        open: true,
                        kind: 'meta',
                        cluster,
                        variantIdx: 0,
                      })
                    }
                  >
                    <div className="hs-meta-card-top">
                      <span className="hs-meta-tier-badge">
                        <IconComp size={12} weight="fill" />
                        <span>#{idx + 1} · {tierLabel}</span>
                      </span>
                      <div className="hs-meta-top-tags">
                        {d.v7_matched && (
                          <span className="hs-meta-v7-pill" title={`已匹配内置 V7 模型：${d.builtin_name || d.name}`}>
                            <Lightning size={11} weight="fill" /> V7 已匹配
                          </span>
                        )}
                      </div>
                    </div>

                    <div className="hs-meta-title-block">
                      <div className="hs-meta-title-row">
                        <h3 className="hs-meta-title">{d.name}</h3>
                        {cluster.variants.length > 1 && (
                          <span className="hs-meta-var-count">
                            <Stack size={11} /> {cluster.variants.length} 套变体
                          </span>
                        )}
                      </div>
                      <div className="hs-meta-subtitle">
                        <span>{d.hero_class_zh}</span>
                        {d.name_en && d.name_en !== d.name && (
                          <>
                            <span className="hs-meta-dot">·</span>
                            <span>{d.name_en}</span>
                          </>
                        )}
                      </div>
                    </div>

                    <div className="hs-meta-hero-stats">
                      <div className="hs-meta-stats-left">
                        {wr != null ? (
                          <div className={`hs-meta-wr-big tone-${tone}`}>
                            {wr.toFixed(1)}%
                            <small>胜率</small>
                          </div>
                        ) : (
                          <div className="hs-meta-wr-big tone-even">V7 基准</div>
                        )}
                        <div className="hs-meta-substats">
                          {cluster.totalGames > 0 && (
                            <span>
                              {cluster.totalGames.toLocaleString()} 场
                              {cluster.totalShare > 0 ? ` · 占比 ${cluster.totalShare}%` : ''}
                            </span>
                          )}
                          {(d.dust_cost ?? 0) > 0 && (
                            <span className="hs-meta-dust">
                              ✦ {(d.dust_cost || 0).toLocaleString()} 尘
                            </span>
                          )}
                        </div>
                        {cluster.totalShare > 0 && (
                          <div className="hs-meta-share-track" aria-hidden="true">
                            <span
                              className="hs-meta-share-fill"
                              style={{ width: `${Math.min(100, Math.max(8, cluster.totalShare * 9))}%` }}
                            />
                          </div>
                        )}
                      </div>
                      <MiniCurveSpark curve={d.mana_curve} />
                    </div>

                    <div className="hs-meta-core-list">
                      {(d.notable_cards || []).slice(0, 3).map((c) => (
                        <CoreCardArtChip key={c.card_id} card={c} />
                      ))}
                    </div>

                    <div className="hs-meta-card-actions" onClick={(e) => e.stopPropagation()}>
                      <Button
                        size="small"
                        icon={<Copy size={12} />}
                        onClick={() => void handleCopyCode(formattedClipboard, d.name)}
                      >
                        复制
                      </Button>
                      <Button
                        size="small"
                        icon={<Eye size={12} />}
                        onClick={() =>
                          setStudioModal({
                            open: true,
                            kind: 'meta',
                            cluster,
                            variantIdx: 0,
                          })
                        }
                      >
                        牌表
                      </Button>
                      {onTrainWithHandoff && (
                        <button
                          type="button"
                          className="hs-meta-train-btn"
                          onClick={() =>
                            handleSendMetaDeckToTraining({
                              heroClass: d.hero_class,
                              heroClassZh: d.hero_class_zh,
                              name: d.builtin_name || d.name,
                              deckCode: d.deck_code,
                            })
                          }
                        >
                          <Lightning size={12} weight="fill" />
                          <span>带入训练</span>
                        </button>
                      )}
                    </div>
                  </article>
                );
              })}
            </div>
          )}
        </div>
      )}

      {/* ========================================================================
          TAB 3: Arena Run History + Full-Width 12-Win Hall of Fame Grid (Click-to-Modal)
          ======================================================================== */}
      {subTab === 'arena' && (
        <div className="hs-meta-studio-root">
          <div className="hs-bezel hs-arena-personal-strip">
            <div className="hs-arena-personal-head">
              <Space size={8}>
                <Text strong style={{ fontSize: 13.5 }}>
                  我的竞技场轮次档案 ({dashboard?.arena_runs?.length ?? 0})
                </Text>
                <Text type="secondary" style={{ fontSize: 11.5 }}>
                  自动监听 Arena.log 同步选牌与战绩 · 点击任意轮次弹窗查看完整已选牌表
                </Text>
              </Space>
            </div>
            {(dashboard?.arena_runs?.length || 0) === 0 ? (
              <div className="hs-tk-inline-empty" style={{ padding: '9px 12px' }}>
                暂无本地竞技场轮次记录（进入竞技场选牌或对战后自动建立档案）
              </div>
            ) : (
              <div className="hs-arena-personal-pills">
                {dashboard!.arena_runs.map((run) => {
                  const cTheme = getClassTheme(run.hero_class);
                  const IconComp = cTheme.Icon;
                  return (
                    <div
                      key={run.draft_deck_id}
                      style={classVarsStyle(run.hero_class)}
                      className="hs-arena-personal-chip"
                      onClick={() => void openPersonalRunModal(run)}
                    >
                      <span className="hs-meta-cls-emblem">
                        <IconComp size={12} weight="fill" />
                      </span>
                      <div className="hs-arena-pchip-main">
                        <strong>
                          {run.hero_class_zh} · {run.wins}胜 {run.losses}负
                        </strong>
                        <span>
                          已选 {run.drafted_count} 张
                          {run.avg_score > 0 ? ` · 均分 ${run.avg_score.toFixed(1)}` : ''}
                        </span>
                      </div>
                      <MiniCurveSpark curve={run.mana_curve} />
                      <Button
                        size="small"
                        icon={<Eye size={11} />}
                        onClick={(e) => {
                          e.stopPropagation();
                          void openPersonalRunModal(run);
                        }}
                      >
                        牌表
                      </Button>
                    </div>
                  );
                })}
              </div>
            )}
          </div>

          <ClassFilterRibbon
            activeClass={arenaClassFilter}
            countsByClass={arenaClassCounts}
            totalCount={totalArenaCount}
            totalUnit="套高胜"
            onSelect={setArenaClassFilter}
          />

          {highWinsLoading && highWins.length === 0 ? (
            <div className="hs-bezel hs-tk-panel-card hs-tk-center-pad"><Spin /></div>
          ) : filteredHighWins.length === 0 ? (
            <div className="hs-bezel hs-tk-panel-card">
              <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="当前筛选条件下暂无匹配的当期高胜构筑" />
            </div>
          ) : (
            <div className="hs-meta-cards-grid is-full-width">
              {filteredHighWins.map((run) => {
                const cTheme = getClassTheme(run.hero_class);
                const IconComp = cTheme.Icon;
                const isFlawless = run.wins >= 12 && run.losses === 0;
                const headline =
                  run.notable_cards?.[0]?.name_zh
                    ? `${run.hero_class_zh} · ${run.notable_cards[0].name_zh}体系`
                    : `${run.hero_class_zh}殿堂高胜构筑`;

                return (
                  <article
                    key={run.id}
                    style={classVarsStyle(run.hero_class)}
                    className="hs-meta-deck-card"
                    onClick={() => setStudioModal({ open: true, kind: 'arena_highwin', run })}
                  >
                    <div className="hs-meta-card-top">
                      <span className="hs-meta-tier-badge">
                        <IconComp size={12} weight="fill" />
                        <span>{run.hero_class_zh}</span>
                      </span>
                      <span className={`hs-arena-crown-pill ${isFlawless ? 'is-flawless' : ''}`}>
                        <Trophy size={12} weight="fill" />
                        <span>
                          {run.wins}-{run.losses} {isFlawless ? '无败皇冠' : '殿堂高胜'}
                        </span>
                      </span>
                    </div>

                    <div className="hs-meta-title-block">
                      <div className="hs-meta-title-row">
                        <h3 className="hs-meta-title" title={headline}>{headline}</h3>
                      </div>
                      <div className="hs-meta-subtitle">
                        {run.composition ? (
                          <span>
                            随从 {run.composition.minion} · 法术 {run.composition.spell} · 武器/地标{' '}
                            {run.composition.weapon_location}
                          </span>
                        ) : (
                          <span>竞技场 30 张完整牌表</span>
                        )}
                        {run.created_at && (
                          <>
                            <span className="hs-meta-dot">·</span>
                            <span>{dayjs(run.created_at).format('MM-DD')}</span>
                          </>
                        )}
                      </div>
                    </div>

                    <div className="hs-meta-hero-stats">
                      <div className="hs-meta-stats-left">
                        <div className="hs-meta-wr-big tone-t1">
                          {run.deck_score > 0 ? run.deck_score.toFixed(1) : `${run.wins}胜`}
                          <small>{run.deck_score > 0 ? '套牌分' : '战绩'}</small>
                        </div>
                        <div className="hs-meta-substats">
                          {(run.dust_cost ?? 0) > 0 && (
                            <span className="hs-meta-dust">
                              ✦ {(run.dust_cost || 0).toLocaleString()} 尘等值
                            </span>
                          )}
                        </div>
                      </div>
                      <MiniCurveSpark curve={run.mana_curve} />
                    </div>

                    <div className="hs-meta-core-list">
                      {(run.notable_cards || []).slice(0, 3).map((c) => (
                        <CoreCardArtChip key={c.card_id} card={c} />
                      ))}
                    </div>

                    <div className="hs-meta-card-actions" onClick={(e) => e.stopPropagation()}>
                      <Button
                        size="small"
                        icon={<Copy size={12} />}
                        onClick={() =>
                          void handleCopyCode(run.deck_code, `${run.hero_class_zh} ${run.wins}-${run.losses}`)
                        }
                      >
                        复制套牌码
                      </Button>
                      <button
                        type="button"
                        className="hs-meta-train-btn"
                        onClick={() => setStudioModal({ open: true, kind: 'arena_highwin', run })}
                      >
                        <Eye size={12} weight="bold" />
                        <span>查看 30 张牌表</span>
                      </button>
                    </div>
                  </article>
                );
              })}
            </div>
          )}
        </div>
      )}

      {/* ========================================================================
          TAB 4: Compact Single-Screen HUD Appearance & Data Maintenance
          ======================================================================== */}
      {subTab === 'appearance' && cfg && (
        <div className="hs-bezel hs-tk-compact-settings">
          <div className="hs-tk-cset-toolbar">
            <div className="hs-tk-cset-title">
              <Sliders size={15} />
              <strong>浮窗外观与数据中心</strong>
            </div>

            <div className="hs-tk-cset-sliders">
              <div className="hs-tk-cset-slider-item">
                <span>缩放比例 <b>{Math.round((cfg.scale || 1) * 100)}%</b></span>
                <Slider
                  min={80}
                  max={125}
                  value={Math.round((cfg.scale || 1) * 100)}
                  style={{ width: 112, margin: 0 }}
                  onChangeComplete={(v) => void patchConfig({ scale: Number(v) / 100 })}
                />
              </div>
              <div className="hs-tk-cset-slider-item">
                <span>紧凑窄栏 (13寸屏)</span>
                <Switch
                  size="small"
                  checked={Boolean(cfg.compact)}
                  onChange={(val) => void patchConfig({ compact: val })}
                />
              </div>
            </div>

            <Space size={8} wrap>
              <Button
                size="small"
                onClick={async () => {
                  const res = await api.resetTrackerPositions();
                  if (res?.config) {
                    _cachedTrackerConfig = res.config;
                    setTrackerCfg(res.config);
                    setDashboard((prev) => {
                      const next = prev ? { ...prev, config: res.config } : prev;
                      if (next) _cachedDashboard = next;
                      return next;
                    });
                    onConfigChanged?.(res.config);
                    message.success('已重置左右浮窗至默认停靠位置');
                  }
                }}
              >
                重置默认位置
              </Button>
              <Popconfirm
                title="清空本地记牌器战绩？"
                description="仅清理「记牌器与数据」的对局胜率与轮次统计，不影响「样本与复盘库」。"
                okText="确认清空"
                cancelText="取消"
                onConfirm={async () => {
                  const res = await api.clearTrackerHistory();
                  if (res?.ok) {
                    message.success(`已清理 ${res.deleted_matches} 条对局与 ${res.deleted_runs} 条轮次记录`);
                    void loadDashboard();
                  }
                }}
              >
                <Button size="small" danger icon={<Trash size={13} />}>
                  清空战绩统计
                </Button>
              </Popconfirm>
            </Space>
          </div>

          <div className="hs-tk-cset-bento">
            <section className="hs-tk-cset-group">
              <header className="hs-tk-cset-ghead">战局情报与概率推理</header>
              {(
                [
                  ['show_lethal', '场攻与斩杀速算模块', '实时计算风怒/突袭/法强/硬币与破嘲讽斩杀线，零遮挡牌桌'],
                  ['show_graveyard', '双方坟场与复活池抽屉', '悬停底部坟场条查看复活命中率、爆牌/弃牌与已施放法术'],
                  ['show_archetype', '实时推断对手天梯原型', '对手暴露 ≥2 张特征牌后自动匹配热门流派与置信度'],
                ] as Array<[keyof TrackerConfig, string, string]>
              ).map(([key, title, desc]) => (
                <label key={key} className="hs-tk-cset-tile">
                  <div className="hs-tk-cset-tile-txt">
                    <strong>{title}</strong>
                    <span>{desc}</span>
                  </div>
                  <Switch
                    size="small"
                    checked={Boolean(cfg[key])}
                    onChange={(val) => void patchConfig({ [key]: val })}
                  />
                </label>
              ))}
            </section>

            <section className="hs-tk-cset-group">
              <header className="hs-tk-cset-ghead">牌表呈现与卡图交互</header>
              {(
                [
                  ['show_opponent_deck', '显示对手已出明牌表', '左侧浮窗记录对手本局已暴露卡牌（自动标记额外衍生牌）'],
                  ['show_drawn_cards', '底部保留已抽空灰牌', '牌库剩余 0 张的卡牌置底灰显，关闭后抽空即自动收起'],
                  ['show_hover_preview', '悬停预览高清中文卡图', '不抢占炉石窗口焦点，鼠标悬停卡条弹出官方中文卡面'],
                ] as Array<[keyof TrackerConfig, string, string]>
              ).map(([key, title, desc]) => (
                <label key={key} className="hs-tk-cset-tile">
                  <div className="hs-tk-cset-tile-txt">
                    <strong>{title}</strong>
                    <span>{desc}</span>
                  </div>
                  <Switch
                    size="small"
                    checked={Boolean(cfg[key])}
                    onChange={(val) => void patchConfig({ [key]: val })}
                  />
                </label>
              ))}
            </section>

            <section className="hs-tk-cset-group">
              <header className="hs-tk-cset-ghead">回合计时与复盘联动</header>
              {(
                [
                  ['show_turn_timer', '回合计时与烧绳预警', '自适应 75 秒常规回合 / 45 秒首回合 / 15 秒诺兹多姆倒计时'],
                  ['auto_archive_replay', '手打对局自动归档回放', '纯记牌模式下每局结束自动由 Power.log 生成对局回放样本'],
                ] as Array<[keyof TrackerConfig, string, string]>
              ).map(([key, title, desc]) => (
                <label key={key} className="hs-tk-cset-tile">
                  <div className="hs-tk-cset-tile-txt">
                    <strong>{title}</strong>
                    <span>{desc}</span>
                  </div>
                  <Switch
                    size="small"
                    checked={Boolean(cfg[key])}
                    onChange={(val) => void patchConfig({ [key]: val })}
                  />
                </label>
              ))}
              <div className="hs-tk-cset-note">
                提示：自动化实测运行期间，所有悬停卡图与坟场抽屉会自动锁定鼠标穿透，确保 100% 不干扰操作层与 OCR 识别。
              </div>
            </section>
          </div>
        </div>
      )}

      {/* ========================================================================
          Spacious 2-Column 30-Card Visual Deck Studio Modal (Zero Occlusion!)
          ======================================================================== */}
      <Modal
        open={studioModal.open}
        onCancel={() => setStudioModal({ open: false })}
        centered
        width={760}
        title={null}
        footer={null}
        className="hs-meta-studio-modal"
        styles={{ content: { padding: 0, overflow: 'hidden', borderRadius: 16 } }}
      >
        {modalResolved && (
          <div className="hs-meta-modal-shell" style={classVarsStyle(modalResolved.heroClass)}>
            {/* Class-Themed Header Banner */}
            <div className="hs-meta-modal-banner">
              <div className="hs-meta-modal-title-row">
                <div>
                  <div className="hs-meta-modal-title">
                    <span>{modalResolved.title}</span>
                    {modalResolved.subtitle && (
                      <small className="hs-meta-modal-sub">({modalResolved.subtitle})</small>
                    )}
                  </div>
                  <div className="hs-meta-modal-meta">
                    <span className="hs-meta-modal-highlight">{modalResolved.badgeText}</span>
                    {modalResolved.metaText && <span>{modalResolved.metaText}</span>}
                  </div>
                </div>
              </div>
            </div>

            {/* Variant Switcher & Flex-Card Diff Pills (Standard Meta Multi-Variant) */}
            {modalResolved.variants.length > 1 && (
              <div className="hs-meta-insp-variants">
                <div className="hs-meta-var-tabs">
                  {modalResolved.variants.map((v, vIdx) => {
                    const tag =
                      vIdx === 0
                        ? metaSortBy === 'winrate'
                          ? '高胜版'
                          : '主流版'
                        : `热门构筑 #${vIdx + 1}`;
                    return (
                      <button
                        key={v.id}
                        type="button"
                        className={`hs-meta-var-pill ${modalResolved.variantIdx === vIdx ? 'is-active' : ''}`}
                        onClick={() =>
                          setStudioModal((prev) =>
                            prev.open && prev.kind === 'meta' ? { ...prev, variantIdx: vIdx } : prev
                          )
                        }
                      >
                        变体 #{vIdx + 1} {tag}
                        {v.winrate != null ? ` · ${v.winrate.toFixed(1)}%` : ''}
                        {v.games > 0 ? ` (${v.games.toLocaleString()}场)` : ''}
                      </button>
                    );
                  })}
                </div>

                {modalResolved.variantIdx > 0 &&
                  (modalResolved.diff.added.length > 0 || modalResolved.diff.removed.length > 0) && (
                    <div className="hs-meta-diff-strip">
                      {modalResolved.diff.added.map((a) => (
                        <span key={`+${a.name}`} className="hs-meta-diff-chip is-add">
                          +{a.delta} {a.name}
                        </span>
                      ))}
                      {modalResolved.diff.removed.map((r) => (
                        <span key={`-${r.name}`} className="hs-meta-diff-chip is-rem">
                          -{r.delta} {r.name}
                        </span>
                      ))}
                    </div>
                  )}
              </div>
            )}

            {/* Composition + Class-Colored 8-Bin Mana Curve */}
            <div className="hs-meta-modal-comp">
              <div className="hs-meta-comp-text">
                {modalResolved.composition ? (
                  <span>
                    套牌构成：随从 <b>{modalResolved.composition.minion}</b> · 法术{' '}
                    <b>{modalResolved.composition.spell}</b> · 武器/地标{' '}
                    <b>{modalResolved.composition.weapon_location}</b>
                  </span>
                ) : (
                  <span>套牌构成明细（悬停任意卡条可预览高清中文卡面）</span>
                )}
                {modalResolved.flexIds.size > 0 && (
                  <small className="hs-meta-flex-hint">
                    标注「摇摆位」的 {modalResolved.flexIds.size} 张卡牌为不同热门构筑间的常见微调卡位
                  </small>
                )}
              </div>
              <MiniCurveSpark curve={modalResolved.manaCurve} large />
            </div>

            {/* 2-Column 30-Card Visual Tile Grid (All 30 Cards Fit Cleanly Without Overlap!) */}
            <div className="hs-meta-modal-body">
              {modalResolved.loading ? (
                <div className="hs-tk-center-pad"><Spin /></div>
              ) : modalResolved.cards.length === 0 ? (
                <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无该套牌详细卡牌记录" />
              ) : (
                <div className="hs-meta-modal-cards-grid">
                  {modalResolved.cards.map((card) => (
                    <DeckCardRowItem
                      key={card.id}
                      card={card}
                      badgeText={modalResolved.flexIds.has(card.id) ? '摇摆位' : undefined}
                    />
                  ))}
                </div>
              )}
            </div>

            {/* Modal Footer Actions */}
            <div className="hs-meta-modal-footer">
              <Button onClick={() => setStudioModal({ open: false })}>关闭</Button>
              {modalResolved.deckCode && (
                <Button
                  icon={<Copy size={14} />}
                  onClick={() =>
                    void handleCopyCode(modalResolved.copyPayload, modalResolved.title)
                  }
                >
                  复制套牌码
                </Button>
              )}
              {modalResolved.canTrain && (
                <button
                  type="button"
                  className="hs-meta-train-btn is-lg"
                  style={{ flex: 'none', paddingInline: 16 }}
                  onClick={() => {
                    const info = {
                      heroClass: modalResolved.heroClass,
                      heroClassZh: modalResolved.heroClassZh,
                      name: modalResolved.trainName || modalResolved.title,
                      deckCode: modalResolved.deckCode,
                    };
                    setStudioModal({ open: false });
                    handleSendMetaDeckToTraining(info);
                  }}
                >
                  <Barbell size={15} weight="bold" />
                  <span>一键带入模型训练台</span>
                </button>
              )}
            </div>
          </div>
        )}
      </Modal>
    </div>
  );
};
