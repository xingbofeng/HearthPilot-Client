import React, { useEffect, useLayoutEffect, useMemo, useRef, useState, type CSSProperties } from 'react';
import { Fire, ShieldCheck, Sparkle, Warning } from '@phosphor-icons/react';
import { getCardPortraitUrls, getCardRenderUrls, getCardTileUrls } from '../utils/hearthstoneArt';
import type {
  TrackerCardRow,
  TrackerLethalSnapshot,
  TrackerOpponentHandSlot,
  TrackerOpponentLethalThreat,
  TrackerOrderedDeckCard,
  TrackerOverlayPayload,
  TrackerRelatedCard,
  TrackerSecretCandidate,
  TrackerTutorPool,
} from '../types';
import './trackerOverlay.css';

const MANA_BINS = ['0', '1', '2', '3', '4', '5', '6', '7+'] as const;

const CLASS_ACCENT: Record<string, string> = {
  DEATHKNIGHT: '#38bdf8',
  DEMONHUNTER: '#34d399',
  DRUID: '#f59e0b',
  HUNTER: '#4ade80',
  MAGE: '#60a5fa',
  PALADIN: '#facc15',
  PRIEST: '#e2e8f0',
  ROGUE: '#fbbf24',
  SHAMAN: '#3b82f6',
  WARLOCK: '#a855f7',
  WARRIOR: '#ef4444',
  NEUTRAL: '#94a3b8',
};

function formatTimer(sec: number): string {
  const s = Math.max(0, Math.floor(sec));
  const m = Math.floor(s / 60);
  const r = s % 60;
  return `${m}:${String(r).padStart(2, '0')}`;
}

const TRIBE_ZH_KEYWORDS: Record<string, string> = {
  BEAST: '野兽',
  DEMON: '恶魔',
  DRAGON: '龙',
  ELEMENTAL: '元素',
  MECHANICAL: '机械',
  MECH: '机械',
  MURLOC: '鱼人',
  NAGA: '纳迦',
  PIRATE: '海盗',
  QUILBOAR: '野猪人',
  TOTEM: '图腾',
  UNDEAD: '亡灵',
  DRAENEI: '德莱尼',
};

const SCHOOL_ZH_KEYWORDS: Record<string, string> = {
  ARCANE: '奥术',
  FIRE: '火焰',
  FROST: '冰霜',
  NATURE: '自然',
  HOLY: '神圣',
  SHADOW: '暗影',
  FEL: '邪能',
};

function cardsHaveSynergy(anchor: TrackerCardRow, other: TrackerCardRow): boolean {
  if (anchor.card_id === other.card_id || other.drawn_out || other.count <= 0) return false;
  const aRaces = new Set(anchor.races || []);
  const bRaces = new Set(other.races || []);
  const aTxt = anchor.text_hint || '';
  const bTxt = other.text_hint || '';
  const aMechs = new Set(anchor.mechanics || []);
  const bMechs = new Set(other.mechanics || []);

  for (const [raceKey, zh] of Object.entries(TRIBE_ZH_KEYWORDS)) {
    if ((aRaces.has(raceKey) || aRaces.has('ALL')) && (bRaces.has(raceKey) || bTxt.includes(zh))) return true;
    if ((bRaces.has(raceKey) || bRaces.has('ALL')) && aTxt.includes(zh)) return true;
  }
  if (anchor.spell_school && SCHOOL_ZH_KEYWORDS[anchor.spell_school]) {
    const szh = SCHOOL_ZH_KEYWORDS[anchor.spell_school];
    if (other.spell_school === anchor.spell_school || bTxt.includes(szh) || bTxt.includes('派系')) return true;
  }
  if (other.spell_school && SCHOOL_ZH_KEYWORDS[other.spell_school]) {
    const szh = SCHOOL_ZH_KEYWORDS[other.spell_school];
    if (aTxt.includes(szh) || aTxt.includes('派系')) return true;
  }
  if ((anchor.has_deathrattle && bTxt.includes('亡语')) || (other.has_deathrattle && aTxt.includes('亡语'))) {
    return true;
  }
  if ((aMechs.has('SECRET') && bTxt.includes('奥秘')) || (bMechs.has('SECRET') && aTxt.includes('奥秘'))) {
    return true;
  }
  if ((anchor.card_type === 'WEAPON' && bTxt.includes('武器')) || (other.card_type === 'WEAPON' && aTxt.includes('武器'))) {
    return true;
  }
  if ((aMechs.has('SPELLPOWER') && other.card_type === 'SPELL' && bTxt.includes('伤害')) ||
      (bMechs.has('SPELLPOWER') && anchor.card_type === 'SPELL' && aTxt.includes('伤害'))) {
    return true;
  }
  return false;
}

function CardTileRow({
  card,
  side,
  hoverEnabled,
  synergyHighlighted,
  onHover,
}: {
  card: TrackerCardRow;
  side: 'left' | 'right';
  hoverEnabled: boolean;
  synergyHighlighted?: boolean;
  onHover: (
    info: {
      cardId: string;
      nameZh: string;
      side: 'left' | 'right';
      top: number;
      relatedCards?: TrackerRelatedCard[];
    } | null,
  ) => void;
}) {
  const tileUrls = getCardTileUrls(card.card_id);
  const [tileIdx, setTileIdx] = useState(0);
  const rowRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    setTileIdx(0);
  }, [card.card_id]);

  const tileUrl = tileIdx < tileUrls.length ? tileUrls[tileIdx] : '';
  const isLeg = card.rarity === 'LEGENDARY';
  const accent = CLASS_ACCENT[card.card_class || 'NEUTRAL'] || '#94a3b8';

  return (
    <div
      ref={rowRef}
      className="tk-card-row"
      data-drawn={card.drawn_out ? 'true' : undefined}
      data-predicted={card.predicted_unseen ? 'true' : undefined}
      data-synergy={synergyHighlighted ? 'true' : undefined}
      data-hazard={card.is_hazard ? 'true' : undefined}
      data-interactive={hoverEnabled ? 'true' : undefined}
      data-hover-card-id={hoverEnabled ? card.card_id : undefined}
      data-hover-card-name={hoverEnabled ? card.name_zh : undefined}
      data-hover-card-side={hoverEnabled ? side : undefined}
      style={{ '--tk-class-accent': accent } as CSSProperties}
      onMouseEnter={
        hoverEnabled
          ? () => {
              const rect = rowRef.current?.getBoundingClientRect();
              onHover({
                cardId: card.card_id,
                nameZh: card.name_zh,
                side,
                top: rect ? rect.top : 120,
                relatedCards: card.related_cards,
              });
            }
          : undefined
      }
      onMouseLeave={hoverEnabled ? () => onHover(null) : undefined}
    >
      {tileUrl && (
        <img
          src={tileUrl}
          alt=""
          className="tk-card-tile"
          onError={() => setTileIdx((i) => i + 1)}
        />
      )}
      <span className="tk-card-fade" aria-hidden />
      <span className="tk-card-cost">{card.cost}</span>
      <span className="tk-card-name" title={card.name_zh}>{card.name_zh}</span>
      {card.is_hazard && (
        <span className="tk-pill tk-pill-red">{side === 'left' ? '牌库·雷' : '雷'}</span>
      )}
      {!card.is_hazard && card.created_in_deck && (
        <span className="tk-pill tk-pill-cyan">{side === 'left' ? '牌库·洗入' : '+洗入'}</span>
      )}
      {card.created && <span className="tk-pill tk-pill-purple">衍</span>}
      {card.predicted_unseen ? (
        <span className="tk-card-qty is-pred">?{card.count > 1 ? `×${card.count}` : ''}</span>
      ) : card.drawn_out ? (
        <span className="tk-card-qty is-zero">0</span>
      ) : card.created_in_deck ? (
        <span className="tk-card-qty">{card.count}</span>
      ) : isLeg && card.count <= 1 ? (
        <span className="tk-card-qty is-leg">★</span>
      ) : card.count > 1 ? (
        <span className="tk-card-qty">{card.count}</span>
      ) : null}
    </div>
  );
}

function useCardArtSrc(cardId: string): string | null {
  const urls = useMemo(
    () => (cardId ? [...getCardRenderUrls(cardId), ...getCardPortraitUrls(cardId)] : []),
    [cardId],
  );
  const [src, setSrc] = useState<string | null>(() => urls[0] || null);

  useEffect(() => {
    if (!cardId || urls.length === 0) {
      setSrc(null);
      return;
    }
    let cancelled = false;
    const tryLoad = (idx: number) => {
      if (cancelled || idx >= urls.length) return;
      const candidate = urls[idx];
      const probe = new Image();
      probe.onload = () => {
        if (!cancelled) setSrc(candidate);
      };
      probe.onerror = () => {
        if (!cancelled) tryLoad(idx + 1);
      };
      probe.src = candidate;
    };
    tryLoad(0);
    return () => {
      cancelled = true;
    };
  }, [cardId, urls]);

  return src;
}

function RelatedCardThumb({ item }: { item: TrackerRelatedCard }) {
  const src = useCardArtSrc(item.card_id);
  const isSpent = item.status === 'taken' || item.status === 'used';
  return (
    <div className={`tk-rel-thumb status-${item.status}`} data-spent={isSpent ? 'true' : undefined}>
      {src ? (
        <img src={src} alt={item.name_zh} />
      ) : (
        <div className="tk-rel-fallback">
          <b>{item.cost}</b> {item.name_zh}
        </div>
      )}
      <span className={`tk-rel-badge status-${item.status}`}>
        {item.status_label} · {item.name_zh}
      </span>
    </div>
  );
}

function CardHoverPreview({
  cardId,
  nameZh,
  side,
  top,
  leftPanelRight,
  rightPanelLeft,
  synergyTotalCopies,
  synergyDraw1Pct,
  relatedCards,
}: {
  cardId: string;
  nameZh: string;
  side: 'left' | 'right';
  top: number;
  leftPanelRight: number;
  rightPanelLeft: number;
  synergyTotalCopies?: number;
  synergyDraw1Pct?: number;
  relatedCards?: TrackerRelatedCard[];
}) {
  const mainSrc = useCardArtSrc(cardId);
  if (!mainSrc) return null;

  const hasSynergy = side === 'right' && (synergyTotalCopies || 0) > 0;
  const relList = (relatedCards || []).slice(0, 4);
  const hasRelated = relList.length > 0;
  const estHeight = Math.max(hasSynergy ? 320 : 290, relList.length >= 3 ? 336 : 290);
  const clampedTop = Math.max(12, Math.min(window.innerHeight - estHeight, top - 70));
  const style: CSSProperties =
    side === 'right'
      ? {
          top: clampedTop,
          right: Math.max(8, window.innerWidth - rightPanelLeft + 10),
          flexDirection: 'row-reverse',
        }
      : {
          top: clampedTop,
          left: Math.min(window.innerWidth - 208, leftPanelRight + 10),
          flexDirection: 'row',
        };

  return (
    <div className="tk-hover-preview-group" style={style}>
      <div className="tk-hover-main-col">
        <img src={mainSrc} alt={nameZh} className="tk-hover-main-img" />
        {hasSynergy && (
          <div className="tk-hover-synergy-badge">
            <Sparkle size={11} weight="fill" />
            <span>
              协同目标剩 <b>{synergyTotalCopies}</b> 张 · 下一抽 <b>{synergyDraw1Pct}%</b>
            </span>
          </div>
        )}
      </div>
      {hasRelated && (
        <div className={`tk-hover-related-grid ${relList.length >= 3 ? 'is-two-col' : 'is-one-col'}`}>
          {relList.map((rc) => (
            <RelatedCardThumb key={rc.card_id} item={rc} />
          ))}
        </div>
      )}
    </div>
  );
}

function OppoHandSlotPopover({
  slot,
  centerX,
  top,
}: {
  slot: TrackerOpponentHandSlot;
  centerX: number;
  top: number;
}) {
  const artCardId = slot.is_coin
    ? 'GAME_005'
    : slot.card_id
      ? slot.card_id
      : slot.created_by_card_id
        ? slot.created_by_card_id
        : '';
  const artSrc = useCardArtSrc(artCardId);
  const costDelta = Number(slot.cost_delta || 0);
  const atkBuff = Number(slot.atk_buff || 0);
  const hpBuff = Number(slot.hp_buff || 0);

  const popW = artSrc ? 196 : 204;
  const clampedLeft = Math.max(12, Math.min(window.innerWidth - popW - 12, Math.round(centerX - popW / 2)));

  return (
    <aside
      className="tk-oppo-slot-popover"
      style={{ top: Math.max(28, top), left: clampedLeft, width: popW }}
      aria-label={`对手第 ${slot.slot} 张手牌详情`}
    >
      <div className="tk-osp-head">
        <strong>#{slot.slot} 号手牌</strong>
        <span>{slot.turn_entered > 0 ? `第 ${slot.turn_entered} 回合入手` : '起手手牌'}</span>
      </div>

      <div className="tk-osp-tags">
        {slot.is_coin && <span className="tk-osp-chip is-amber">幸运币 · 0费</span>}
        {slot.mulligan_kept && <span className="tk-osp-chip is-blue">起手留牌</span>}
        {slot.returned_to_hand && <span className="tk-osp-chip is-cyan">场上回手</span>}
        {slot.created && !slot.is_coin && <span className="tk-osp-chip is-purple">衍生生成</span>}
        {slot.forged && <span className="tk-osp-chip is-amber">已锻造</span>}
        {slot.dredged && <span className="tk-osp-chip is-cyan">探底上手</span>}
        {costDelta < 0 && <span className="tk-osp-chip is-emerald">减 {Math.abs(costDelta)} 费</span>}
        {costDelta > 0 && <span className="tk-osp-chip is-red">加 {costDelta} 费</span>}
        {(atkBuff > 0 || hpBuff > 0) && (
          <span className="tk-osp-chip is-amber">增益 +{atkBuff}/+{hpBuff}</span>
        )}
      </div>

      <div className="tk-osp-caption">
        {slot.is_coin ? (
          <span>
            {slot.created_by_name ? `衍生自「${slot.created_by_name}」` : '后手起始幸运币'}
          </span>
        ) : slot.card_id ? (
          <span>
            明牌：<b>{slot.name_zh}</b>
            {slot.cost != null ? `（${slot.cost}费` : ''}
            {slot.cost != null && slot.base_cost != null && slot.cost !== slot.base_cost
              ? `，原${slot.base_cost}费）`
              : slot.cost != null
                ? '）'
                : ''}
          </span>
        ) : slot.created_by_name ? (
          <span>
            未知衍生牌 · 来源：<b>{slot.created_by_name}</b>
          </span>
        ) : (
          <span>
            {slot.mulligan_kept ? '起手留牌，至今尚未打出' : '牌库自然抽入，尚未暴露卡名'}
          </span>
        )}
      </div>

      {artSrc && (
        <div className="tk-osp-art">
          <img src={artSrc} alt={slot.name_zh || slot.created_by_name || '手牌预览'} />
        </div>
      )}
    </aside>
  );
}

function DefensiveLethalAlert({ threat }: { threat: TrackerOpponentLethalThreat }) {
  if (!threat || threat.danger_level === 'safe') return null;
  const isLethal = threat.danger_level === 'lethal';
  return (
    <div
      className={`tk-def-alert ${isLethal ? 'is-lethal' : 'is-critical'}`}
      aria-label="敌方高危与斩杀预警"
    >
      <div className="tk-def-head">
        <span className="tk-def-title">
          <Warning size={11} weight="fill" />
          {isLethal ? '敌方已知斩杀预警' : `高危血线 · 硬吃剩 ${Math.max(0, threat.net_hp_after)} 血`}
        </span>
        <span className="tk-def-num">
          威胁 <b>{threat.total_threat}</b> / 我 <b>{threat.my_effective_hp}</b>
        </span>
      </div>
      {threat.summary && <div className="tk-def-sub">{threat.summary}</div>}
    </div>
  );
}

function MiniArenaCurve({ curve }: { curve: Record<string, number> }) {
  const counts = MANA_BINS.map((b) => Number(curve?.[b] || 0));
  const maxVal = Math.max(4, ...counts);
  return (
    <div className="tk-mini-curve" aria-label="剩余套牌费用曲线">
      {MANA_BINS.map((bin, idx) => {
        const cnt = counts[idx];
        const pct = cnt > 0 ? Math.max(16, Math.round((cnt / maxVal) * 100)) : 0;
        return (
          <div key={bin} className="tk-curve-col">
            <span className="tk-curve-val">{cnt > 0 ? cnt : ''}</span>
            <div className="tk-curve-track">
              <div className="tk-curve-bar" style={{ height: `${pct}%` }} />
            </div>
            <span className="tk-curve-bin">{bin}</span>
          </div>
        );
      })}
    </div>
  );
}

function SecretProbRow({
  item,
  interactive,
  onToggleManual,
}: {
  item: TrackerSecretCandidate;
  interactive: boolean;
  onToggleManual?: (cardId: string) => void;
}) {
  const pct = Math.max(0, Math.min(100, Number(item.prob_pct || 0)));
  return (
    <div
      className={`tk-secret-bar-row ${interactive ? 'is-clickable' : ''}`}
      data-eliminated={item.eliminated ? 'true' : undefined}
      onClick={interactive && onToggleManual ? () => onToggleManual(item.card_id) : undefined}
      title={
        item.eliminated
          ? `${item.name_zh}（${item.reason}）`
          : `${item.name_zh} · ${item.trigger_hint || '可能'}（概率 ${pct}%）`
      }
    >
      {!item.eliminated && pct > 0 && (
        <span className="tk-secret-fill" style={{ width: `${Math.max(8, pct)}%` }} aria-hidden />
      )}
      <span className="tk-secret-cost">{item.cost}</span>
      <div className="tk-secret-mid">
        <span className="tk-secret-name">{item.name_zh}</span>
        {item.eliminated ? (
          <span className="tk-secret-sub">{item.reason || '已排除'}</span>
        ) : item.trigger_hint ? (
          <span className="tk-secret-sub">{item.trigger_hint}</span>
        ) : null}
      </div>
      {item.eliminated ? (
        <span className="tk-secret-elim">{item.manual_excluded ? '手排✕' : '已排'}</span>
      ) : (
        <strong className="tk-secret-pct">{pct > 0 ? `${pct}%` : '可能'}</strong>
      )}
    </div>
  );
}

function DockedLethalSection({ lethal }: { lethal: TrackerLethalSnapshot }) {
  if (lethal.is_lethal) {
    return (
      <section className="tk-lethal-card is-lethal" aria-label="斩杀提示">
        <div className="tk-lethal-head">
          <span className="tk-lethal-pill">
            <Fire size={12} weight="fill" /> 确认可斩杀 · 100%
          </span>
          <span className="tk-lethal-sum">
            总伤 <b>{lethal.max_total_damage}</b> ≥ 敌 <b>{lethal.enemy_effective_hp}</b>
          </span>
        </div>
        <div className="tk-lethal-chips">
          <span>场攻 <b>{lethal.my_board_attack}</b></span>
          <span>
            手牌 <b>{lethal.hand_burst}</b>
            {lethal.spell_power > 0 ? `(法+${lethal.spell_power})` : ''}
          </span>
          {lethal.hero_power_burst > 0 && (
            <span>技能 <b>{lethal.hero_power_burst}</b></span>
          )}
        </div>
        {lethal.enemy_taunt_count > 0 && lethal.enemy_taunts_summary && (
          <div className="tk-lethal-taunt">
            <Warning size={10} weight="fill" /> 需先破嘲讽：{lethal.enemy_taunts_summary}
          </div>
        )}
        {lethal.steps.length > 0 && (
          <ol className="tk-lethal-steps">
            {lethal.steps.slice(0, 3).map((st, idx) => (
              <li key={idx}>{st}</li>
            ))}
          </ol>
        )}
      </section>
    );
  }

  // Calm compact 1-line summary during our turn when non-lethal
  if (!lethal.is_my_turn || (lethal.max_total_damage <= 0 && lethal.my_board_attack <= 0)) {
    return null;
  }

  return (
    <div className="tk-lethal-card is-calm" aria-label="伤害与斩杀速算">
      <div className="tk-lethal-calm-top">
        <span>
          直伤速算 <b>{lethal.max_total_damage}</b> / {lethal.enemy_effective_hp}血甲
        </span>
        <span className="tk-lethal-gap">
          {lethal.enemy_immune ? '敌方免疫' : `差 ${lethal.missing_damage} 点`}
        </span>
      </div>
      {(lethal.hand_burst > 0 || lethal.hero_power_burst > 0 || lethal.spell_power > 0) && (
        <div className="tk-lethal-calm-sub">
          场攻 {lethal.my_board_attack} + 手牌/技能 {lethal.hand_burst + lethal.hero_power_burst}
          {lethal.spell_power > 0 ? ` · 法强+${lethal.spell_power}` : ''}
          {lethal.enemy_taunt_count > 0 ? ` · ${lethal.enemy_taunt_count}嘲讽` : ''}
        </div>
      )}
    </div>
  );
}

function OrderedDeckZones({
  zone,
  cards,
  hoverEnabled,
  onHover,
}: {
  zone: 'top' | 'bottom';
  cards?: TrackerOrderedDeckCard[];
  hoverEnabled: boolean;
  onHover: (info: { cardId: string; nameZh: string; side: 'left' | 'right'; top: number } | null) => void;
}) {
  if (!cards || cards.length === 0) return null;
  const isTop = zone === 'top';
  return (
    <div className={`tk-order-zone is-${zone}`} aria-label={isTop ? '牌库顶已知牌序' : '牌库底已知牌序'}>
      <div className="tk-order-head">
        <span>{isTop ? '▲ 牌库顶已知 (探底/置顶)' : '▼ 牌库底已知 (探底/沉底)'}</span>
        <small>{cards.length}张</small>
      </div>
      {cards.map((c, idx) => (
        <div
          key={`${zone}-${c.card_id}-${idx}`}
          className="tk-order-row"
          data-interactive={hoverEnabled ? 'true' : undefined}
          data-hover-card-id={hoverEnabled ? c.card_id : undefined}
          data-hover-card-name={hoverEnabled ? c.name_zh : undefined}
          data-hover-card-side={hoverEnabled ? 'right' : undefined}
          onMouseEnter={
            hoverEnabled
              ? (e) => {
                  const rect = e.currentTarget.getBoundingClientRect();
                  onHover({
                    cardId: c.card_id,
                    nameZh: c.name_zh,
                    side: 'right',
                    top: rect.top,
                  });
                }
              : undefined
          }
          onMouseLeave={hoverEnabled ? () => onHover(null) : undefined}
        >
          <span className="tk-order-pos">{isTop ? `顶${idx + 1}` : `底${cards.length - idx}`}</span>
          <span className="tk-card-cost is-mini">{c.cost}</span>
          <span className="tk-order-name">{c.name_zh}</span>
        </div>
      ))}
    </div>
  );
}

type GraveyardFilter = 'all' | 'dr' | 'rb' | 'race';

function GraveyardPopover({
  side,
  graveyard,
  interactive,
  drawerRef,
  onSwitchSide,
  leftPanelRight,
  rightPanelLeft,
  panelBottom,
}: {
  side: 'left' | 'right';
  graveyard: TrackerOverlayPayload['snapshot']['graveyard'];
  interactive: boolean;
  drawerRef?: React.RefObject<HTMLElement>;
  onSwitchSide?: (next: 'left' | 'right') => void;
  leftPanelRight: number;
  rightPanelLeft: number;
  panelBottom: number;
}) {
  const [kwFilter, setKwFilter] = useState<GraveyardFilter>('all');

  const minions = side === 'right' ? graveyard.my_minions : graveyard.oppo_minions;
  const minionTotal = side === 'right' ? graveyard.my_minion_total : graveyard.oppo_minion_total;
  const spells = (side === 'right' ? graveyard.my_spells : graveyard.oppo_spells) || [];
  const spellsTotal = side === 'right' ? graveyard.my_spells_total : graveyard.oppo_spells_total;
  const losses = (side === 'right' ? graveyard.my_burned_discarded : graveyard.oppo_burned_discarded) || [];

  const filteredMinions = minions.filter((m) => {
    if (kwFilter === 'dr') return Boolean(m.has_deathrattle);
    if (kwFilter === 'rb') return Boolean(m.has_reborn);
    if (kwFilter === 'race') return Boolean((m.races_zh?.length || m.races?.length || 0) > 0);
    return true;
  });
  const filteredPoolTotal = filteredMinions.reduce((acc, m) => acc + Number(m.count || 0), 0);

  const drawerW = 252;
  const style: CSSProperties =
    side === 'right'
      ? {
          left: Math.max(8, rightPanelLeft - drawerW - 8),
          bottom: Math.max(8, window.innerHeight - panelBottom),
          width: drawerW,
        }
      : {
          left: Math.min(window.innerWidth - drawerW - 8, leftPanelRight + 8),
          bottom: Math.max(8, window.innerHeight - panelBottom),
          width: drawerW,
        };

  const title = side === 'right' ? '我方坟场与复活池' : '对手坟场与复活池';

  return (
    <aside
      ref={drawerRef}
      className={`tk-gy-drawer ${interactive ? 'is-interactive' : ''}`}
      style={style}
      aria-label={title}
    >
      <div className="tk-gy-head">
        <strong>{title}</strong>
        {interactive && onSwitchSide ? (
          <div className="tk-gy-side-tabs">
            <button
              type="button"
              className={side === 'right' ? 'is-active' : ''}
              onClick={() => onSwitchSide('right')}
            >
              我方
            </button>
            <button
              type="button"
              className={side === 'left' ? 'is-active' : ''}
              onClick={() => onSwitchSide('left')}
            >
              对手
            </button>
          </div>
        ) : (
          <span>{minionTotal}随从 · {spellsTotal}法术</span>
        )}
      </div>

      {interactive && minionTotal > 0 && (
        <div className="tk-gy-filters">
          {(
            [
              ['all', '全部'],
              ['dr', '亡语'],
              ['rb', '复生'],
              ['race', '种族'],
            ] as Array<[GraveyardFilter, string]>
          ).map(([k, lbl]) => (
            <button
              key={k}
              type="button"
              className={`tk-gy-fchip ${kwFilter === k ? 'is-active' : ''}`}
              onClick={() => setKwFilter(k)}
            >
              {lbl}
            </button>
          ))}
        </div>
      )}

      {/* Section 1: Resurrect Pool with exact probabilities */}
      <div className="tk-gy-sec">
        <div className="tk-gy-sec-lbl">
          <span>{kwFilter === 'all' ? '阵亡随从 / 单次复活率' : '筛选复活池 / 条件命中率'}</span>
          {filteredPoolTotal > 0 && <small>共 {filteredPoolTotal} 只</small>}
        </div>
        {filteredMinions.length > 0 ? (
          <div className="tk-gy-list">
            {filteredMinions.slice(0, 7).map((m) => {
              const pct =
                kwFilter === 'all'
                  ? m.resurrect_pct
                  : filteredPoolTotal > 0
                    ? (100 * m.count) / filteredPoolTotal
                    : 0;
              return (
                <div key={m.card_id} className="tk-gy-row">
                  <span className="tk-card-cost is-mini">{m.cost}</span>
                  <span className="tk-gy-name">{m.name_zh}</span>
                  {m.has_deathrattle && <span className="tk-gy-kw is-dr">亡</span>}
                  {m.has_reborn && <span className="tk-gy-kw is-rb">生</span>}
                  {kwFilter === 'race' && m.races_zh?.[0] && (
                    <span className="tk-gy-school">{m.races_zh[0]}</span>
                  )}
                  {m.count > 1 && <span className="tk-gy-cnt">×{m.count}</span>}
                  {pct != null && (
                    <span className="tk-gy-pct">{pct.toFixed(pct % 1 === 0 ? 0 : 1)}%</span>
                  )}
                </div>
              );
            })}
          </div>
        ) : (
          <div className="tk-gy-empty">
            {minionTotal > 0 ? '该筛选条件下暂无阵亡随从' : '本局暂无阵亡随从'}
          </div>
        )}
      </div>

      {/* Section 2: Burned & Discarded Cards */}
      {losses.length > 0 && (
        <div className="tk-gy-sec">
          <div className="tk-gy-sec-lbl">
            <span>爆牌与弃牌记录</span>
            <small>{losses.length} 张</small>
          </div>
          <div className="tk-gy-list">
            {losses.slice(0, 5).map((item) => (
              <div key={`${item.entity_id}-${item.kind}`} className="tk-gy-row">
                <span className="tk-card-cost is-mini">{item.cost}</span>
                <span className="tk-gy-name">{item.name_zh}</span>
                <span className={`tk-gy-loss-tag is-${item.kind}`}>
                  {item.kind_zh}·T{item.turn}
                </span>
              </div>
            ))}
          </div>
        </div>
      )}

      {/* Section 3: Cast Spells Pool */}
      {spells.length > 0 && (
        <div className="tk-gy-sec">
          <div className="tk-gy-sec-lbl">
            <span>已施放法术池</span>
            <small>{spellsTotal} 次</small>
          </div>
          <div className="tk-gy-list">
            {spells.slice(0, 5).map((sp) => (
              <div key={sp.card_id} className="tk-gy-row">
                <span className="tk-card-cost is-mini">{sp.cost}</span>
                <span className="tk-gy-name">{sp.name_zh}</span>
                {sp.spell_school_zh && <span className="tk-gy-school">{sp.spell_school_zh}</span>}
                {sp.count > 1 && <span className="tk-gy-cnt">×{sp.count}</span>}
              </div>
            ))}
          </div>
        </div>
      )}
    </aside>
  );
}

function DiscoverTutorPoolStrip({
  tutorPool,
  tacticalNote,
  top,
}: {
  tutorPool?: TrackerTutorPool | null;
  tacticalNote?: string;
  top: number;
}) {
  const hasPool = Boolean(tutorPool && tutorPool.items && tutorPool.items.length > 0);
  if (!hasPool && !tacticalNote) return null;

  return (
    <div className="tk-tutor-band" style={{ top }}>
      <div className="tk-tutor-card">
        {hasPool && tutorPool && (
          <>
            <div className="tk-tutor-title">{tutorPool.label}（剩余 {tutorPool.total_matches} 张匹配）</div>
            <div className="tk-tutor-chips">
              {tutorPool.items.map((it) => (
                <span key={it.card_id} className="tk-tutor-chip">
                  <b>{it.cost}</b> {it.name_zh} <em>{it.prob_pct.toFixed(0)}%</em>
                </span>
              ))}
            </div>
          </>
        )}
        {tacticalNote && (
          <div className="tk-tutor-note">
            <ShieldCheck size={11} weight="fill" /> {tacticalNote}
          </div>
        )}
      </div>
    </div>
  );
}

export function TrackerOverlay() {
  const [data, setData] = useState<TrackerOverlayPayload | null>(null);
  const [hoverCard, setHoverCard] = useState<{
    cardId: string;
    nameZh: string;
    side: 'left' | 'right';
    top: number;
    relatedCards?: TrackerRelatedCard[];
  } | null>(null);
  const [hoverOppoSlot, setHoverOppoSlot] = useState<{ slot: number; centerX: number } | null>(null);
  const [hoverGraveyardSide, setHoverGraveyardSide] = useState<'left' | 'right' | null>(null);
  const [secretSlotView, setSecretSlotView] = useState<number>(0); // 0 = merged, 1..N = specific slot
  const [oppoDeckView, setOppoDeckView] = useState<'seen' | 'predicted'>('seen');
  const [leftCollapsed, setLeftCollapsed] = useState<boolean>(false);
  const [rightCollapsed, setRightCollapsed] = useState<boolean>(false);
  const [liveDrag, setLiveDrag] = useState<{ side: 'left' | 'right'; dx: number; dy: number } | null>(null);

  const leftPanelRef = useRef<HTMLElement>(null);
  const rightPanelRef = useRef<HTMLElement>(null);
  const leftHandleRef = useRef<HTMLDivElement>(null);
  const rightHandleRef = useRef<HTMLDivElement>(null);
  const leftCollapseBtnRef = useRef<HTMLButtonElement>(null);
  const rightCollapseBtnRef = useRef<HTMLButtonElement>(null);
  const oppoToggleRef = useRef<HTMLDivElement>(null);
  const secretInteractiveRef = useRef<HTMLDivElement>(null);
  const graveyardDrawerRef = useRef<HTMLElement>(null);
  const hoverClearTimerRef = useRef<number | null>(null);
  const dragRef = useRef<{
    side: 'left' | 'right';
    startX: number;
    startY: number;
    origX: number;
    origY: number;
    lastDx: number;
    lastDy: number;
  } | null>(null);

  useEffect(() => {
    document.title = 'HPC · 记牌器';
    return window.hsDesktop?.onTrackerOverlay?.(setData);
  }, []);

  const automationActive = Boolean(data?.automationActive);
  // Allow purely visual click-through hover previews even during live evaluation/MCP runs
  // (suppress only when Windows Box OCR is actively sampling screen pixels).
  const hoverPopoversAllowed = Boolean(!data?.boxOcrActive);

  const updateHoverCard = (
    info: {
      cardId: string;
      nameZh: string;
      side: 'left' | 'right';
      top: number;
      relatedCards?: TrackerRelatedCard[];
    } | null,
    immediate = false,
  ) => {
    if (hoverClearTimerRef.current !== null) {
      window.clearTimeout(hoverClearTimerRef.current);
      hoverClearTimerRef.current = null;
    }
    if (info) {
      setHoverGraveyardSide(null);
      setHoverOppoSlot(null);
      setHoverCard(info);
      return;
    }
    if (immediate) {
      setHoverCard(null);
      return;
    }
    // Bridge the 2px CSS gap between adjacent rows so sliding across cards never flashes null
    hoverClearTimerRef.current = window.setTimeout(() => {
      hoverClearTimerRef.current = null;
      setHoverCard(null);
    }, 65);
  };

  useEffect(() => {
    return () => {
      if (hoverClearTimerRef.current !== null) {
        window.clearTimeout(hoverClearTimerRef.current);
      }
    };
  }, []);

  // Reset secret slot view when active secret count drops below selected slot
  useEffect(() => {
    const cnt = data?.snapshot?.opponent?.secrets?.active_count || 0;
    if (secretSlotView > cnt) {
      setSecretSlotView(0);
    }
  }, [data?.snapshot?.opponent?.secrets?.active_count, secretSlotView]);

  // Clear transient hover popups if match ends or hover preview setting is turned off
  useEffect(() => {
    if (!data?.snapshot?.in_game || data?.boxOcrActive) {
      setHoverCard(null);
      setHoverOppoSlot(null);
      setHoverGraveyardSide(null);
      return;
    }
    if (data?.config?.show_hover_preview === false) {
      setHoverCard(null);
    }
    if (data?.config?.show_opponent_hand === false) {
      setHoverOppoSlot(null);
    }
    if (data?.config?.show_graveyard === false) {
      setHoverGraveyardSide(null);
    }
  }, [
    data?.boxOcrActive,
    data?.config?.show_graveyard,
    data?.config?.show_hover_preview,
    data?.config?.show_opponent_hand,
    data?.snapshot?.in_game,
  ]);

  const lookupRelatedCards = React.useCallback(
    (cid: string, side: 'left' | 'right'): TrackerRelatedCard[] | undefined => {
      if (!cid || !data?.snapshot) return undefined;
      if (side === 'right') {
        return data.snapshot.player?.cards?.find((c) => c.card_id === cid)?.related_cards;
      }
      const fromSeen = data.snapshot.opponent?.cards?.find((c) => c.card_id === cid)?.related_cards;
      if (fromSeen && fromSeen.length > 0) return fromSeen;
      return data.snapshot.opponent?.archetype?.predicted_deck?.find((c) => c.card_id === cid)?.related_cards;
    },
    [data?.snapshot],
  );

  // Hit-test an OS-level cursor coordinate (relative to overlay viewport) against cards, hand slots, graveyard & tabs
  const applyViewportCursorPoint = React.useCallback(
    (pt: { x: number; y: number } | null) => {
      if (!pt || !hoverPopoversAllowed) {
        updateHoverCard(null, true);
        setHoverOppoSlot(null);
        if (!data?.config?.unlocked || automationActive) {
          setHoverGraveyardSide(null);
        }
        return;
      }
      const el = document.elementFromPoint(pt.x, pt.y) as HTMLElement | null;
      const oppoSlotEl = el?.closest?.('[data-hover-oppo-slot]') as HTMLElement | null;
      if (oppoSlotEl && data?.config?.show_opponent_hand !== false) {
        const sNum = Number(oppoSlotEl.getAttribute('data-hover-oppo-slot') || '0');
        if (Number.isFinite(sNum) && sNum > 0) {
          const rect = oppoSlotEl.getBoundingClientRect();
          updateHoverCard(null, true);
          setHoverGraveyardSide(null);
          setHoverOppoSlot({ slot: sNum, centerX: Math.round(rect.left + rect.width / 2) });
          return;
        }
      }
      setHoverOppoSlot(null);

      const oppoTab = el?.closest?.('[data-hover-oppo-view]') as HTMLElement | null;
      if (oppoTab) {
        const v = oppoTab.getAttribute('data-hover-oppo-view');
        if (v === 'seen' || v === 'predicted') setOppoDeckView(v);
      }
      const secTab = el?.closest?.('[data-hover-secret-slot]') as HTMLElement | null;
      if (secTab) {
        const s = Number(secTab.getAttribute('data-hover-secret-slot') || '0');
        if (Number.isFinite(s) && s >= 0) setSecretSlotView(s);
      }
      const cardRow = el?.closest?.('[data-hover-card-id]') as HTMLElement | null;
      if (cardRow && data?.config?.show_hover_preview !== false) {
        const cid = cardRow.getAttribute('data-hover-card-id') || '';
        const cname = cardRow.getAttribute('data-hover-card-name') || cid;
        const cside = (cardRow.getAttribute('data-hover-card-side') as 'left' | 'right') || 'right';
        if (cid) {
          const rect = cardRow.getBoundingClientRect();
          updateHoverCard({
            cardId: cid,
            nameZh: cname,
            side: cside,
            top: rect.top,
            relatedCards: lookupRelatedCards(cid, cside),
          });
          return;
        }
      }
      const gyEl = el?.closest?.('[data-hover-gy-side]') as HTMLElement | null;
      if (gyEl && data?.config?.show_graveyard !== false) {
        const gside = (gyEl.getAttribute('data-hover-gy-side') as 'left' | 'right') || 'right';
        updateHoverCard(null, true);
        setHoverGraveyardSide(gside);
        return;
      }
      if (el?.closest?.('.tk-gy-drawer')) {
        updateHoverCard(null, true);
        return;
      }
      updateHoverCard(null);
      if (!data?.config?.unlocked || automationActive) {
        setHoverGraveyardSide(null);
      }
    },
    [
      automationActive,
      data?.config?.show_graveyard,
      data?.config?.show_hover_preview,
      data?.config?.show_opponent_hand,
      data?.config?.unlocked,
      hoverPopoversAllowed,
      lookupRelatedCards,
    ],
  );

  // 1) Fast 55ms Electron main-process `screen.getCursorScreenPoint()` stream (active after Electron restart)
  const hasNativeCursorStreamRef = useRef(false);
  useEffect(() => {
    const unsub = window.hsDesktop?.onTrackerCursor?.((pt) => {
      hasNativeCursorStreamRef.current = true;
      applyViewportCursorPoint(pt);
    });
    return () => {
      unsub?.();
    };
  }, [applyViewportCursorPoint]);

  // 2) Immediate zero-restart fallback from Python Quartz/Win32 cursor point attached to `/api/tracker/state`
  useEffect(() => {
    if (hasNativeCursorStreamRef.current) return;
    if (!data?.cursor || !data?.layout) return;
    const relX = Math.round(data.cursor.x - data.layout.x);
    const relY = Math.round(data.cursor.y - data.layout.y);
    if (relX < 0 || relY < 0 || relX > data.layout.width || relY > data.layout.height) {
      applyViewportCursorPoint(null);
      return;
    }
    applyViewportCursorPoint({ x: relX, y: relY });
  }, [applyViewportCursorPoint, data?.cursor?.x, data?.cursor?.y, data?.layout]);

  // Prevent sticky hover previews / graveyard popovers under macOS `setIgnoreMouseEvents(true, { forward: true })`
  useEffect(() => {
    const activeSide = hoverCard?.side || hoverGraveyardSide;
    if (!activeSide) return;

    const clear = () => {
      setHoverCard(null);
      setHoverGraveyardSide(null);
    };
    const onMouseMove = (ev: MouseEvent) => {
      const panelEl = activeSide === 'left' ? leftPanelRef.current : rightPanelRef.current;
      if (!panelEl) {
        clear();
        return;
      }
      const rect = panelEl.getBoundingClientRect();
      const pad = 6;
      const inPanel =
        ev.clientX >= rect.left - pad &&
        ev.clientX <= rect.right + pad &&
        ev.clientY >= rect.top - pad &&
        ev.clientY <= rect.bottom + pad;
      if (inPanel) return;

      if (hoverGraveyardSide && graveyardDrawerRef.current) {
        const dr = graveyardDrawerRef.current.getBoundingClientRect();
        const bridgePad = 14;
        const inDrawer =
          ev.clientX >= dr.left - bridgePad &&
          ev.clientX <= dr.right + bridgePad &&
          ev.clientY >= dr.top - bridgePad &&
          ev.clientY <= dr.bottom + bridgePad;
        if (inDrawer) return;
      }
      clear();
    };

    window.addEventListener('mousemove', onMouseMove);
    window.addEventListener('blur', clear);
    document.addEventListener('mouseleave', clear);
    return () => {
      window.removeEventListener('mousemove', onMouseMove);
      window.removeEventListener('blur', clear);
      document.removeEventListener('mouseleave', clear);
    };
  }, [hoverCard, hoverGraveyardSide]);

  // Report interactive rects: collapse toggles (whenever !automationActive) + full drag handles when unlocked
  useLayoutEffect(() => {
    if (automationActive) {
      window.hsDesktop?.trackerDragRects?.([]);
      return;
    }
    const sync = () => {
      const rects: DOMRectInit[] = [];
      const targets: Array<HTMLElement | null> = [
        leftCollapseBtnRef.current,
        rightCollapseBtnRef.current,
      ];
      if (data?.config?.unlocked) {
        targets.push(
          leftHandleRef.current,
          rightHandleRef.current,
          oppoToggleRef.current,
          secretInteractiveRef.current,
          graveyardDrawerRef.current,
        );
      }
      for (const el of targets) {
        if (el) {
          const r = el.getBoundingClientRect();
          if (r.width > 0 && r.height > 0) rects.push(r.toJSON());
        }
      }
      window.hsDesktop?.trackerDragRects?.(rects);
    };
    sync();
    const timer = window.setInterval(sync, 400);
    return () => window.clearInterval(timer);
  }, [
    automationActive,
    data?.config?.unlocked,
    data?.layout?.leftPanel?.left,
    data?.layout?.rightPanel?.left,
    data?.snapshot?.opponent?.secrets?.active_count,
    hoverGraveyardSide,
    leftCollapsed,
    rightCollapsed,
  ]);

  const beginDrag = (side: 'left' | 'right') => (e: React.MouseEvent) => {
    if (!data?.config?.unlocked || automationActive) return;
    e.preventDefault();
    const orig = side === 'left' ? data.config.left_offset : data.config.right_offset;
    dragRef.current = {
      side,
      startX: e.screenX,
      startY: e.screenY,
      origX: Number(orig?.x || 0),
      origY: Number(orig?.y || 0),
      lastDx: 0,
      lastDy: 0,
    };
    setLiveDrag({ side, dx: 0, dy: 0 });

    const onMove = (ev: MouseEvent) => {
      const st = dragRef.current;
      if (!st) return;
      const dx = Math.round(ev.screenX - st.startX);
      const dy = Math.round(ev.screenY - st.startY);
      st.lastDx = dx;
      st.lastDy = dy;
      // 60fps local GPU transform only — zero IPC or SQLite/JSON disk writes during mousemove!
      setLiveDrag({ side: st.side, dx, dy });
    };
    const onUp = () => {
      const st = dragRef.current;
      dragRef.current = null;
      setLiveDrag(null);
      window.removeEventListener('mousemove', onMove);
      window.removeEventListener('mouseup', onUp);
      if (st && (st.lastDx !== 0 || st.lastDy !== 0)) {
        window.hsDesktop?.trackerCommitOffset?.({
          [st.side === 'left' ? 'left_offset' : 'right_offset']: {
            x: Math.round(st.origX + st.lastDx),
            y: Math.round(st.origY + st.lastDy),
          },
        });
      }
    };
    window.addEventListener('mousemove', onMove);
    window.addEventListener('mouseup', onUp);
  };

  // Compute Firestone-style hover synergy card set & 1-draw hit % for Right Panel
  const hoverSynergy = useMemo(() => {
    const cards = data?.snapshot?.player?.cards || [];
    const deckSize = Number(data?.snapshot?.player?.deck_size || 0);
    if (!hoverCard || hoverCard.side !== 'right' || cards.length === 0) {
      return { ids: new Set<string>(), totalCopies: 0, draw1Pct: 0 };
    }
    const anchor = cards.find((c) => c.card_id === hoverCard.cardId);
    if (!anchor) return { ids: new Set<string>(), totalCopies: 0, draw1Pct: 0 };
    const ids = new Set<string>();
    let totalCopies = 0;
    for (const c of cards) {
      if (cardsHaveSynergy(anchor, c)) {
        ids.add(c.card_id);
        totalCopies += Number(c.count || 0);
      }
    }
    const draw1Pct =
      deckSize > 0 && totalCopies > 0
        ? Math.min(100, Math.round((1000 * totalCopies) / deckSize) / 10)
        : 0;
    return { ids, totalCopies, draw1Pct };
  }, [data?.snapshot?.player?.cards, data?.snapshot?.player?.deck_size, hoverCard]);

  if (!data || !data.snapshot?.in_game || !data.layout) return null;

  const { config, snapshot, layout } = data;
  const { player, opponent, counters, graveyard, lethal, turn_timer, discover, mulligan, is_arena } = snapshot;
  const opacityStyle: CSSProperties = { opacity: Math.max(0.55, Math.min(1, Number(config.opacity || 0.92))) };
  const unlockedInteractive = Boolean(config.unlocked && !automationActive);

  // Yield inside-client left panel when Windows Box OCR mode is actively reading the left screen ROI
  const suppressLeftForBoxOcr = Boolean(data.boxOcrActive && !layout.leftDockedOutside);

  const visiblePlayerCards = config.show_drawn_cards
    ? player.cards
    : player.cards.filter((c) => !c.drawn_out);

  const predictedDeckRows: TrackerCardRow[] =
    !is_arena && config.show_archetype && (opponent.archetype?.predicted_deck?.length || 0) > 0
      ? opponent.archetype!.predicted_deck!.map((p) => ({
          card_id: p.card_id,
          name_zh: p.name_zh,
          cost: p.cost,
          rarity: p.rarity,
          card_class: p.card_class,
          count: p.remaining_count > 0 ? p.remaining_count : p.expected_count,
          drawn_out: p.remaining_count === 0,
          predicted_unseen: !p.created_in_deck && p.seen_count === 0,
          expected_count: p.expected_count,
          created_in_deck: p.created_in_deck,
          is_hazard: p.is_hazard,
          related_cards: p.related_cards,
        }))
      : [];
  const canTogglePredicted = predictedDeckRows.length > 0;
  const activeOppoCards =
    canTogglePredicted && oppoDeckView === 'predicted' ? predictedDeckRows : opponent.cards;

  const leftDragTransform =
    liveDrag?.side === 'left' ? `translate3d(${liveDrag.dx}px, ${liveDrag.dy}px, 0)` : undefined;
  const rightDragTransform =
    liveDrag?.side === 'right' ? `translate3d(${liveDrag.dx}px, ${liveDrag.dy}px, 0)` : undefined;

  const secretSlots = opponent.secrets?.secrets || [];
  const selectedSecretSlot =
    secretSlotView > 0 ? secretSlots.find((s) => s.slot === secretSlotView) : undefined;
  const activeSecrets = selectedSecretSlot
    ? selectedSecretSlot.candidates
    : opponent.secrets?.merged_candidates || [];
  const activeSecretAdvice = selectedSecretSlot
    ? selectedSecretSlot.test_advice || opponent.secrets?.test_advice || ''
    : opponent.secrets?.test_advice || '';

  const showSecretsBox = Boolean(config.show_secrets && (opponent.secrets?.active_count || 0) > 0 && activeSecrets.length > 0);
  const showThreatsBox = Boolean(config.show_arena_threats && is_arena && (opponent.arena_threats?.length || 0) > 0);
  const showDiscover = Boolean(config.show_arena_discover && discover?.active && (discover.cards?.length || 0) >= 2);
  const showMulligan = Boolean(config.show_mulligan_advisor && mulligan?.active && (mulligan.cards?.length || 0) >= 1);
  const showLethal = Boolean(config.show_lethal !== false && lethal);
  const showGraveyard = Boolean(config.show_graveyard !== false && graveyard);

  const discoverCenters =
    discover?.cards?.length === 2
      ? layout.discover.centers2
      : discover?.cards?.length === 4
        ? layout.discover.centers4
        : layout.discover.centers3;

  const mulliganCards = (mulligan?.cards || []).slice(0, 4);
  const mulliganCenters =
    mulliganCards.length >= 4 ? layout.mulligan.centers4 : layout.mulligan.centers3;

  const timerPct = turn_timer?.limit_sec
    ? Math.max(0, Math.min(100, Math.round((turn_timer.remaining_sec / turn_timer.limit_sec) * 100)))
    : 0;

  const handleToggleSecretManual = (cardId: string) => {
    if (!unlockedInteractive) return;
    void window.hsDesktop?.trackerSecretExclude?.({ card_id: cardId });
  };

  const handleResetSecretManual = () => {
    if (!unlockedInteractive) return;
    void window.hsDesktop?.trackerSecretExclude?.({ reset: true });
  };

  const leftAnchorBottom = Boolean(
    layout.leftPanel.anchorBottom || (data.aiOverlayOnLeft && !layout.leftDockedOutside),
  );
  const rightAnchorBottom = Boolean(
    layout.rightPanel.anchorBottom || (data.aiOverlayOnRight && !layout.rightDockedOutside),
  );
  const leftBottomPx = Math.max(
    8,
    (layout.leftPanel.bottom ?? 8) - Math.round(Number(config.left_offset?.y || 0)),
  );
  const rightBottomPx = Math.max(
    8,
    (layout.rightPanel.bottom ?? 8) - Math.round(Number(config.right_offset?.y || 0)),
  );
  const leftEffectiveMaxH = leftAnchorBottom
    ? layout.leftPanel.aiMeasured
      ? layout.leftPanel.maxHeight
      : Math.max(160, Math.min(layout.leftPanel.maxHeight, Math.round(layout.height * 0.36)))
    : layout.leftPanel.maxHeight;
  const rightEffectiveMaxH = rightAnchorBottom
    ? layout.rightPanel.aiMeasured
      ? layout.rightPanel.maxHeight
      : Math.max(160, Math.min(layout.rightPanel.maxHeight, Math.round(layout.height * 0.36)))
    : layout.rightPanel.maxHeight;

  return (
    <div className="tk-root" data-compact={layout.compact ? 'true' : undefined}>
      {/* TOP CENTER: Opponent Hand Card-Age, Modifier & Origin Badges */}
      {config.show_opponent_hand && (opponent.hand_slots?.length || 0) > 0 && (
        <div
          className="tk-oppo-hand-band"
          onMouseLeave={() => setHoverOppoSlot(null)}
          style={{
            left: layout.oppoHandBand.left,
            top: layout.oppoHandBand.top,
            width: layout.oppoHandBand.width,
            ...opacityStyle,
          }}
        >
          {opponent.hand_slots.map((slot) => {
            const hasBuff = Number(slot.atk_buff || 0) > 0 || Number(slot.hp_buff || 0) > 0;
            const hasDiscount = Number(slot.cost_delta || 0) < 0;
            return (
              <span
                key={slot.entity_id}
                data-interactive={hoverPopoversAllowed ? 'true' : undefined}
                data-hover-oppo-slot={hoverPopoversAllowed ? String(slot.slot) : undefined}
                className={`tk-hand-tag ${
                  slot.is_coin
                    ? 'is-coin'
                    : slot.card_id
                      ? 'is-known'
                      : hasDiscount
                        ? 'is-discounted'
                        : hasBuff
                          ? 'is-buffed'
                          : slot.created
                            ? 'is-created'
                            : slot.mulligan_kept
                              ? 'is-kept'
                              : ''
                }`}
                onMouseEnter={
                  hoverPopoversAllowed
                    ? (ev) => {
                        const rect = ev.currentTarget.getBoundingClientRect();
                        updateHoverCard(null, true);
                        setHoverGraveyardSide(null);
                        setHoverOppoSlot({ slot: slot.slot, centerX: Math.round(rect.left + rect.width / 2) });
                      }
                    : undefined
                }
                onMouseLeave={hoverPopoversAllowed ? () => setHoverOppoSlot(null) : undefined}
              >
                {slot.short_label}
              </span>
            );
          })}
        </div>
      )}

      {/* LEFT PANEL: Opponent Deck, Archetype Prediction, Smart Secret Helper, Arena Threats */}
      {config.show_opponent_deck && !suppressLeftForBoxOcr && (
        <aside
          ref={leftPanelRef}
          className={`tk-panel tk-left ${leftCollapsed ? 'is-collapsed' : ''}`}
          onMouseLeave={() => {
            updateHoverCard(null, true);
            if (hoverGraveyardSide === 'left' && !unlockedInteractive) setHoverGraveyardSide(null);
          }}
          style={{
            left: layout.leftPanel.left,
            ...(leftAnchorBottom ? { bottom: leftBottomPx, top: 'auto' } : { top: layout.leftPanel.top }),
            width: layout.leftPanel.width,
            maxHeight: leftEffectiveMaxH,
            transform: leftDragTransform,
            ...opacityStyle,
          }}
        >
          <div
            ref={leftHandleRef}
            className={`tk-header ${unlockedInteractive ? 'is-draggable' : ''}`}
            onMouseDown={beginDrag('left')}
          >
            <div className="tk-header-main">
              <strong className="tk-title">对手 · {opponent.hero_class_zh}</strong>
              <div className="tk-header-right">
                {leftCollapsed && opponent.lethal_threat?.danger_level === 'lethal' ? (
                  <span className="tk-badge tk-badge-red">⚠ 敌斩杀</span>
                ) : is_arena && opponent.arena_wins != null ? (
                  <span className="tk-badge tk-badge-amber">
                    {opponent.arena_wins}胜 {opponent.arena_losses ?? 0}负
                  </span>
                ) : config.show_archetype && opponent.archetype ? (
                  <span
                    className="tk-badge tk-badge-emerald"
                    title={`已匹配 ${opponent.archetype.matched_cards}/${opponent.archetype.seen_cards} 张特征牌`}
                  >
                    {opponent.archetype.name} · {opponent.archetype.confidence_pct}%
                  </span>
                ) : null}
                {!automationActive && (
                  <button
                    ref={leftCollapseBtnRef}
                    type="button"
                    className="tk-collapse-btn"
                    title={leftCollapsed ? '展开对手记牌面板' : '折叠为迷你胶囊'}
                    onMouseDown={(ev) => ev.stopPropagation()}
                    onClick={() => {
                      updateHoverCard(null, true);
                      setHoverGraveyardSide(null);
                      setLeftCollapsed((v) => !v);
                    }}
                  >
                    {leftCollapsed ? '+' : '−'}
                  </button>
                )}
              </div>
            </div>
            <div className="tk-subline">
              <span className="tk-subline-stats">
                <span>手牌 {opponent.hand_count} · 牌库 {opponent.deck_size}</span>
                {(opponent.coin_count ?? (opponent.has_coin || opponent.hand_slots?.some((s) => s.is_coin) ? 1 : 0)) > 0 && (
                  <span className="tk-coin-pill" title="对手当前手牌持有幸运币">
                    硬币{(opponent.coin_count || 0) > 1 ? `×${opponent.coin_count}` : ''}
                  </span>
                )}
              </span>
              {!leftCollapsed && canTogglePredicted ? (
                <div
                  ref={oppoToggleRef}
                  className="tk-oppo-view-tabs"
                  onMouseDown={(ev) => ev.stopPropagation()}
                >
                  <span
                    className={`tk-oppo-vtab ${oppoDeckView === 'seen' ? 'is-active' : ''}`}
                    data-hover-oppo-view="seen"
                    onMouseEnter={hoverPopoversAllowed ? () => setOppoDeckView('seen') : undefined}
                    onClick={unlockedInteractive ? () => setOppoDeckView('seen') : undefined}
                  >
                    已出({opponent.cards.length})
                  </span>
                  <span
                    className={`tk-oppo-vtab ${oppoDeckView === 'predicted' ? 'is-active' : ''}`}
                    data-hover-oppo-view="predicted"
                    onMouseEnter={hoverPopoversAllowed ? () => setOppoDeckView('predicted') : undefined}
                    onClick={unlockedInteractive ? () => setOppoDeckView('predicted') : undefined}
                  >
                    预测全表
                  </span>
                </div>
              ) : (
                unlockedInteractive && <span className="tk-drag-hint">拖拽移动</span>
              )}
            </div>
          </div>

          {!leftCollapsed && (
            <>
              {(opponent.hazards?.total || 0) > 0 && opponent.hazards && (
                <div className="tk-oppo-hazard-strip">
                  <Fire size={11} weight="fill" />
                  <span>
                    敌牌库埋雷 <b>{opponent.hazards.total}</b> 张
                    {opponent.hazards.summary ? ` (${opponent.hazards.summary})` : ''} · 下抽{' '}
                    <b>{opponent.hazards.draw_1_pct}%</b>
                  </span>
                </div>
              )}

              {/* Arena Next-Turn High-Threat Warning */}
              {showThreatsBox && (
                <section className="tk-section tk-threats-box">
                  <div className="tk-sec-head">
                    <span className="tk-sec-title is-amber">下回合高危预警</span>
                    <small>{opponent.arena_threats[0]?.oppo_next_mana ?? ''}费提防</small>
                  </div>
                  <div className="tk-threat-list">
                    {opponent.arena_threats.slice(0, 3).map((th) => (
                      <div key={th.card_id} className="tk-threat-row">
                        <span className="tk-card-cost is-mini">{th.cost}</span>
                        <span className="tk-threat-name">{th.name_zh}</span>
                        <span className="tk-threat-rate">{th.pick_rate.toFixed(0)}%</span>
                      </div>
                    ))}
                  </div>
                </section>
              )}

              {/* Upgraded Smart Secret Helper (Bayesian Posterior Bars + Slot Tabs + Probe Advice) */}
              {showSecretsBox && (
                <section
                  ref={secretInteractiveRef}
                  className={`tk-section tk-secrets-box ${unlockedInteractive ? 'is-interactive' : ''}`}
                >
                  <div className="tk-sec-head">
                    <span className="tk-sec-title is-pink">
                      智能猜奥秘 · {opponent.secrets.active_count}个活跃
                    </span>
                    <div className="tk-sec-right">
                      <small>{is_arena ? '当期池' : '概率排序'}</small>
                      {unlockedInteractive && opponent.secrets.has_manual_excludes && (
                        <button type="button" className="tk-sec-reset" onClick={handleResetSecretManual}>
                          重置
                        </button>
                      )}
                    </div>
                  </div>

                  {secretSlots.length >= 2 && (
                    <div className="tk-sec-tabs">
                      <span
                        className={`tk-sec-tab ${secretSlotView === 0 ? 'is-active' : ''}`}
                        data-hover-secret-slot="0"
                        onMouseEnter={hoverPopoversAllowed ? () => setSecretSlotView(0) : undefined}
                        onClick={unlockedInteractive ? () => setSecretSlotView(0) : undefined}
                      >
                        合并
                      </span>
                      {secretSlots.map((sl) => (
                        <span
                          key={sl.entity_id}
                          className={`tk-sec-tab ${secretSlotView === sl.slot ? 'is-active' : ''}`}
                          data-hover-secret-slot={String(sl.slot)}
                          onMouseEnter={hoverPopoversAllowed ? () => setSecretSlotView(sl.slot) : undefined}
                          onClick={unlockedInteractive ? () => setSecretSlotView(sl.slot) : undefined}
                        >
                          #{sl.slot}(T{sl.turn_played})
                        </span>
                      ))}
                    </div>
                  )}

                  <div className="tk-secrets-list">
                    {activeSecrets.slice(0, 8).map((sec) => (
                      <SecretProbRow
                        key={sec.card_id}
                        item={sec}
                        interactive={unlockedInteractive}
                        onToggleManual={handleToggleSecretManual}
                      />
                    ))}
                  </div>

                  {activeSecretAdvice && (
                    <div className="tk-sec-advice">{activeSecretAdvice}</div>
                  )}
                </section>
              )}

              {/* Opponent Exposed / Predicted Full 30-Card List */}
              <div className="tk-card-list" onMouseLeave={() => updateHoverCard(null, true)}>
                {activeOppoCards.length > 0 ? (
                  activeOppoCards.map((c, idx) => (
                    <CardTileRow
                      key={`${c.card_id}-${c.created ? 'c' : c.predicted_unseen ? 'p' : 'o'}-${idx}`}
                      card={c}
                      side="left"
                      hoverEnabled={Boolean(config.show_hover_preview !== false && hoverPopoversAllowed)}
                      onHover={(info) => updateHoverCard(info)}
                    />
                  ))
                ) : (
                  <div className="tk-empty">等待对手暴露卡牌…</div>
                )}
              </div>

              {config.show_lethal !== false && opponent.lethal_threat && (
                <DefensiveLethalAlert threat={opponent.lethal_threat} />
              )}

              <footer
                className={`tk-footer ${showGraveyard && hoverPopoversAllowed ? 'is-hoverable' : ''}`}
                data-hover-gy-side={showGraveyard && hoverPopoversAllowed ? 'left' : undefined}
                onMouseEnter={
                  showGraveyard && hoverPopoversAllowed
                    ? () => {
                        updateHoverCard(null, true);
                        setHoverGraveyardSide('left');
                      }
                    : undefined
                }
                onMouseLeave={
                  showGraveyard && hoverPopoversAllowed && !unlockedInteractive
                    ? () => setHoverGraveyardSide((s) => (s === 'left' ? null : s))
                    : undefined
                }
              >
                <span>
                  对手坟场 <b>{graveyard?.oppo_minion_total ?? 0}</b>随 · 法<b>{graveyard?.oppo_spells_total ?? 0}</b>
                  {(graveyard?.oppo_loss_total || 0) > 0 ? ` · 爆/弃${graveyard?.oppo_loss_total}` : ''}
                </span>
                <span>敌方场攻 <b className="tk-atk-red">{player.odds?.oppo_board_attack ?? 0}</b></span>
              </footer>
            </>
          )}
        </aside>
      )}

      {/* RIGHT PANEL: Player Remaining Deck, Docked Lethal Calculator, Odds, Graveyard, Counters, Timer */}
      {config.show_player_deck && (
        <aside
          ref={rightPanelRef}
          className={`tk-panel tk-right ${rightCollapsed ? 'is-collapsed' : ''}`}
          onMouseLeave={() => {
            updateHoverCard(null, true);
            if (hoverGraveyardSide === 'right' && !unlockedInteractive) setHoverGraveyardSide(null);
          }}
          style={{
            left: layout.rightPanel.left,
            ...(rightAnchorBottom ? { bottom: rightBottomPx, top: 'auto' } : { top: layout.rightPanel.top }),
            width: layout.rightPanel.width,
            maxHeight: rightEffectiveMaxH,
            transform: rightDragTransform,
            ...opacityStyle,
          }}
        >
          <div
            ref={rightHandleRef}
            className={`tk-header ${unlockedInteractive ? 'is-draggable' : ''}`}
            onMouseDown={beginDrag('right')}
          >
            <div className="tk-header-main">
              <strong className="tk-title" title={player.deck_name}>{player.deck_name}</strong>
              <div className="tk-header-right">
                {rightCollapsed && showLethal && lethal?.is_lethal ? (
                  <span className="tk-badge tk-badge-red">斩杀!</span>
                ) : player.deck_inferred ? (
                  <span className="tk-badge tk-badge-cyan" title="未检测到 Decks.log，已根据手牌与抽牌自动反推 30 张套牌">
                    自动反推
                  </span>
                ) : player.deck_resolved ? (
                  <span
                    className={`tk-badge ${player.odds?.highlander_active ? 'tk-badge-emerald' : 'tk-badge-muted'}`}
                    title={
                      player.odds?.highlander_active
                        ? '当前牌库无重复卡牌，宇宙牌生效'
                        : `牌库含重复：${(player.odds?.duplicate_names || []).join('、')}`
                    }
                  >
                    {player.odds?.highlander_active ? '● 宇宙生效' : '非宇宙'}
                  </span>
                ) : null}
                {!automationActive && (
                  <button
                    ref={rightCollapseBtnRef}
                    type="button"
                    className="tk-collapse-btn"
                    title={rightCollapsed ? '展开我方记牌面板' : '折叠为迷你胶囊'}
                    onMouseDown={(ev) => ev.stopPropagation()}
                    onClick={() => {
                      updateHoverCard(null, true);
                      setHoverGraveyardSide(null);
                      setRightCollapsed((v) => !v);
                    }}
                  >
                    {rightCollapsed ? '+' : '−'}
                  </button>
                )}
              </div>
            </div>
            <div className="tk-subline">
              <span>{snapshot.mode_label} · 剩 {player.deck_size} 张</span>
              {player.odds?.overdraw_risk ? (
                <span className="tk-overdraw-pill">⚠ 手牌 {player.odds.hand_count}/10 防爆</span>
              ) : hoverSynergy.totalCopies > 0 ? (
                <span className="tk-synergy-pill">
                  <Sparkle size={10} weight="fill" />
                  协同 {hoverSynergy.totalCopies}张 · {hoverSynergy.draw1Pct}%
                </span>
              ) : (
                unlockedInteractive && <span className="tk-drag-hint">拖拽移动</span>
              )}
            </div>
          </div>

          {!rightCollapsed && (
            <>
              {(player.odds?.hazard_count || 0) > 0 && (
                <div className="tk-hazard-strip">
                  <Warning size={11} weight="fill" />
                  <span>
                    牌库埋雷 <b>{player.odds?.hazard_count}</b> 张
                    {player.odds?.hazard_summary ? ` (${player.odds.hazard_summary})` : ''} · 下一抽触发{' '}
                    <b>{player.odds?.hazard_draw_1_pct ?? 0}%</b>
                  </span>
                </div>
              )}

              {is_arena && player.odds?.mana_curve && (
                <MiniArenaCurve curve={player.odds.mana_curve} />
              )}

              {/* Known Top-of-Deck Order (Dredge / Placed on Top) */}
              <OrderedDeckZones
                zone="top"
                cards={player.odds?.top_cards}
                hoverEnabled={Boolean(config.show_hover_preview !== false && hoverPopoversAllowed)}
                onHover={(info) => updateHoverCard(info)}
              />

              <div className="tk-card-list" onMouseLeave={() => updateHoverCard(null, true)}>
                {visiblePlayerCards.length > 0 ? (
                  visiblePlayerCards.map((c, idx) => (
                    <CardTileRow
                      key={`${c.card_id}-${c.created_in_deck ? 'e' : 'b'}-${idx}`}
                      card={c}
                      side="right"
                      hoverEnabled={Boolean(config.show_hover_preview !== false && hoverPopoversAllowed)}
                      synergyHighlighted={hoverSynergy.ids.has(c.card_id)}
                      onHover={(info) => updateHoverCard(info)}
                    />
                  ))
                ) : (
                  <div className="tk-empty">
                    {player.deck_resolved ? '牌库已抽空' : '抽满 2 张牌自动反推套牌 / 绑定 Decks.log'}
                  </div>
                )}
              </div>

              {/* Known Bottom-of-Deck Order (Dredge Unchosen / Waveshaping / Finley / Sunken) */}
              <OrderedDeckZones
                zone="bottom"
                cards={player.odds?.bottom_cards}
                hoverEnabled={Boolean(config.show_hover_preview !== false && hoverPopoversAllowed)}
                onHover={(info) => updateHoverCard(info)}
              />

              {/* Docked Lethal & Burst Calculator (Zero Board / End-Turn Button Obstruction!) */}
              {showLethal && lethal && <DockedLethalSection lethal={lethal} />}

              <footer className="tk-footer tk-odds-footer">
                <div className="tk-odds-row">
                  <span>抽1张 <b>{player.odds?.draw_1_pct ?? 0}%</b></span>
                  <span>抽2张 <b>{player.odds?.draw_2_pct ?? 0}%</b></span>
                  <span>随{player.odds?.minions_left ?? 0}/法{player.odds?.spells_left ?? 0}</span>
                </div>
                <div className="tk-odds-row">
                  <span>我方场攻 <b className="tk-atk-emerald">{player.odds?.my_board_attack ?? 0}</b></span>
                  <span>下回合疲劳 <b>{player.odds?.next_fatigue ?? 0}</b></span>
                </div>
              </footer>

              {/* Graveyard / Resurrect / Burned & Discarded Hover Trigger Bar */}
              {showGraveyard && (
                <div
                  className={`tk-gy-trigger ${hoverPopoversAllowed ? 'is-hoverable' : ''}`}
                  data-hover-gy-side={hoverPopoversAllowed ? 'right' : undefined}
                  onMouseEnter={
                    hoverPopoversAllowed
                      ? () => {
                          setHoverCard(null);
                          setHoverGraveyardSide('right');
                        }
                      : undefined
                  }
                  onMouseLeave={
                    hoverPopoversAllowed && !unlockedInteractive
                      ? () => setHoverGraveyardSide((s) => (s === 'right' ? null : s))
                      : undefined
                  }
                >
                  <span>
                    坟场 · 复活池 <b>{graveyard.my_minion_total}</b> · 法术 <b>{graveyard.my_spells_total}</b>
                  </span>
                  {(graveyard.my_loss_total || 0) > 0 ? (
                    <span className="tk-gy-loss-badge">爆/弃 {graveyard.my_loss_total}</span>
                  ) : (
                    <small>悬停详情</small>
                  )}
                </div>
              )}

              {/* Contextual Dynamic Counters */}
              {config.show_counters && (counters?.length || 0) > 0 && (
                <div className="tk-counters-bar">
                  {counters.map((ct) => (
                    <span key={ct.key} className={`tk-counter-pill tone-${ct.tone}`} title={ct.detail}>
                      <span className="tk-counter-lbl">{ct.label}</span>
                      <b>{ct.value}</b>
                    </span>
                  ))}
                </div>
              )}

              {/* Turn Timer Progress Bar */}
              {config.show_turn_timer && turn_timer?.active && (
                <div className="tk-timer-bar" data-rope={turn_timer.rope_warning ? 'true' : undefined}>
                  <div className="tk-timer-text">
                    <span>{turn_timer.is_my_turn ? '我方回合' : '对手回合'}</span>
                    <b>{formatTimer(turn_timer.remaining_sec)}</b>
                  </div>
                  <div className="tk-timer-track">
                    <div className="tk-timer-fill" style={{ width: `${timerPct}%` }} />
                  </div>
                </div>
              )}
            </>
          )}
        </aside>
      )}

      {/* CENTER: Unified Constructed + Arena In-Game Discover Score Plaques & Tutor Pool */}
      {showDiscover && discover && (
        <>
          <div className="tk-discover-band" style={{ top: layout.discover.top }}>
            {discover.mode_badge && (
              <div className="tk-discover-mode-pill">{discover.mode_badge}</div>
            )}
            {discover.cards.map((card, idx) => {
              const cx = discoverCenters[idx] ?? discoverCenters[0];
              return (
                <div
                  key={`${card.card_id}-${idx}`}
                  className="tk-plaque"
                  data-chosen={card.chosen ? 'true' : undefined}
                  style={{ left: cx, width: layout.discover.plaqueWidth }}
                >
                  <div className="tk-plaque-plate">
                    <span className="tk-rivet tl" />
                    <span className="tk-rivet tr" />
                    <span className="tk-rivet bl" />
                    <span className="tk-rivet br" />
                    <strong className="tk-plaque-score">{card.final_score.toFixed(1)}</strong>
                    {card.chosen && (
                      <span className="tk-plaque-rec">
                        <Sparkle size={10} weight="fill" />推荐
                      </span>
                    )}
                  </div>
                  <div className="tk-plaque-cap">
                    <div className="tk-plaque-meta">
                      <span className="tk-plaque-name">{card.name_zh}</span>
                      {card.base_winrate != null && (
                        <span className="tk-plaque-wr">
                          {card.base_winrate.toFixed(1)}%
                          {card.inclusion_rate != null ? `·${card.inclusion_rate.toFixed(0)}%带` : ''}
                        </span>
                      )}
                    </div>
                    <div className="tk-plaque-facts">
                      {Math.abs(card.synergy_delta || 0) >= 0.1 && (
                        <span className={`tk-fact-chip tone-${card.synergy_delta > 0 ? 'emerald' : 'amber'}`}>
                          协同 {card.synergy_delta > 0 ? '+' : ''}{card.synergy_delta.toFixed(1)}
                        </span>
                      )}
                      {(card.fact_tags || []).slice(0, 3).map((ft, fi) => (
                        <span key={fi} className={`tk-fact-chip tone-${ft.tone}`}>
                          {ft.tone === 'amber' || ft.tone === 'red' ? <Warning size={10} weight="fill" /> : null}
                          {ft.label}
                        </span>
                      ))}
                    </div>
                  </div>
                </div>
              );
            })}
          </div>
          <DiscoverTutorPoolStrip
            tutorPool={discover.tutor_pool}
            tacticalNote={discover.tactical_note}
            top={Math.round(layout.height * 0.74)}
          />
        </>
      )}

      {/* CENTER-BOTTOM: Deck-Aware Mulligan Verdict Badges */}
      {showMulligan && mulligan && (
        <div className="tk-mulligan-band" style={{ top: layout.mulligan.top }}>
          {mulliganCards.map((card, idx) => {
            const cx = mulliganCenters[idx] ?? mulliganCenters[0];
            return (
              <div
                key={`${card.card_id}-${idx}`}
                className={`tk-mull-card tone-${card.tone}`}
                style={{ left: cx, width: layout.mulligan.badgeWidth }}
              >
                <div className="tk-mull-top">
                  <strong className="tk-mull-verdict">{card.verdict_zh}</strong>
                  <span className="tk-mull-name">{card.name_zh}</span>
                </div>
                <div className="tk-mull-reason">{card.reason}</div>
              </div>
            );
          })}
        </div>
      )}

      {/* FLOATING GRAVEYARD / RESURRECT / BURNED & DISCARDED POPOVER (Click-Through Safe!) */}
      {hoverGraveyardSide && showGraveyard && hoverPopoversAllowed && (
        <GraveyardPopover
          side={hoverGraveyardSide}
          graveyard={graveyard}
          interactive={unlockedInteractive}
          drawerRef={graveyardDrawerRef}
          onSwitchSide={unlockedInteractive ? setHoverGraveyardSide : undefined}
          leftPanelRight={layout.leftPanel.left + layout.leftPanel.width}
          rightPanelLeft={layout.rightPanel.left}
          panelBottom={
            hoverGraveyardSide === 'right'
              ? (rightPanelRef.current?.getBoundingClientRect().bottom ?? layout.rightPanel.top + 420)
              : (leftPanelRef.current?.getBoundingClientRect().bottom ?? layout.leftPanel.top + 420)
          }
        />
      )}

      {/* FLOATING OPPONENT HAND SLOT DETAIL POPOVER */}
      {hoverOppoSlot && config.show_opponent_hand && hoverPopoversAllowed && (() => {
        const targetSlot = opponent.hand_slots?.find((s) => s.slot === hoverOppoSlot.slot);
        if (!targetSlot) return null;
        return (
          <OppoHandSlotPopover
            slot={targetSlot}
            centerX={hoverOppoSlot.centerX}
            top={layout.oppoHandBand.top + 28}
          />
        );
      })()}

      {/* FLOATING HOVER CARD ART + RELATED CARDS / SIDEBOARD / TITAN ABILITIES PREVIEW */}
      {hoverCard && config.show_hover_preview !== false && hoverPopoversAllowed && (
        <CardHoverPreview
          cardId={hoverCard.cardId}
          nameZh={hoverCard.nameZh}
          side={hoverCard.side}
          top={hoverCard.top}
          leftPanelRight={layout.leftPanel.left + layout.leftPanel.width}
          rightPanelLeft={layout.rightPanel.left}
          synergyTotalCopies={hoverSynergy.totalCopies}
          synergyDraw1Pct={hoverSynergy.draw1Pct}
          relatedCards={hoverCard.relatedCards}
        />
      )}
    </div>
  );
}
