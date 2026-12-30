import type {
  SampleBoardMinion,
  SampleBoardSide,
  SampleHandCard,
  SampleStepRecord,
} from '../types';

export type Vec3Tuple = [number, number, number];

/** Normalized [0..100] percentage point on the locked 16:9 Hearthstone top-down battlefield. */
export interface Point2DPct {
  x: number;
  y: number;
}

export interface TopDownBattlefieldLayout {
  oppHero: Point2DPct;
  oppWeapon: Point2DPct;
  oppPower: Point2DPct;
  oppDeck: Point2DPct;
  oppHand: Array<Point2DPct & { rotDeg: number }>;
  oppMinions: Point2DPct[];
  oppSummonSlot: Point2DPct;
  myMinions: Point2DPct[];
  mySummonSlot: Point2DPct;
  myHero: Point2DPct;
  myWeapon: Point2DPct;
  myPower: Point2DPct;
  myDeck: Point2DPct;
  myManaCapsule: Point2DPct;
  endTurnBtn: Point2DPct;
  centerArena: Point2DPct;
  myHand: Array<Point2DPct & { rotDeg: number }>;
}

export interface TopDownCombatArc {
  kind: 'attack' | 'slam' | 'spell' | 'weapon' | 'power' | 'end_turn';
  actor?: 'me' | 'opponent';
  label: string;
  from: Point2DPct;
  to: Point2DPct;
  sourceEntityKey?: string;
  targetEntityKey?: string;
  handIndex?: number;
  oppHandIndex?: number;
  myMinionIndex?: number;
  oppMinionIndex?: number;
  damage?: number;
  cardId?: string;
}

export interface StepCombatMeta {
  actor?: 'me' | 'opponent';
  cardId?: string;
  cardType?: string;
}

export function isOpponentStep(
  step?: Pick<
    SampleStepRecord,
    'phase' | 'channel' | 'action_type' | 'action_text' | 'extra' | 'board'
  > | null,
): boolean {
  if (!step) return false;
  if (step.phase === 'OPP_ACTION' || step.channel === 'opponent') return true;
  if (step.extra?.actor === 'opponent') return true;
  if (String(step.action_type || '').toUpperCase().startsWith('OPP_')) return true;
  if (String(step.action_text || '').trim().startsWith('对手')) return true;
  if (step.board && step.board.is_my_turn === false && step.phase !== 'MULLIGAN') return true;
  return false;
}

/**
 * Calibrated sub-pixel percentage coordinates matching `hs-board-light.webp` & `hs-board-dark.webp`
 * (1600x900 canonical Blizzard Hearthstone 16:9 top-down battlefield geometry).
 */
export function computeTopDownBattlefieldLayout(
  me?: SampleBoardSide,
  opp?: SampleBoardSide,
): TopDownBattlefieldLayout {
  const oppBoard = opp?.board || [];
  const myBoard = me?.board || [];
  const myHand = me?.hand || [];
  const oppHandCount = Math.min(10, Math.max(0, Number(opp?.hand_count || 0)));

  const buildLane = (count: number, yPct: number): Point2DPct[] => {
    if (count <= 0) return [];
    const stepX = Math.min(7.8, 49.0 / Math.max(1, count));
    const centerX = 48.2;
    const startX = centerX - ((count - 1) * stepX) / 2;
    return Array.from({ length: count }, (_, i) => ({
      x: Number((startX + i * stepX).toFixed(2)),
      y: yPct,
    }));
  };

  const oppMinions = buildLane(oppBoard.length, 35.6);
  const myMinions = buildLane(myBoard.length, 56.2);

  let oppSummonX = 48.2;
  if (oppBoard.length > 0 && oppMinions.length > 0) {
    const stepX = Math.min(7.5, 49.0 / Math.max(2, oppBoard.length + 1));
    oppSummonX = Math.min(71.5, oppMinions[oppMinions.length - 1].x + stepX * 0.92);
  }

  let summonX = 48.2;
  if (myBoard.length > 0 && myMinions.length > 0) {
    const stepX = Math.min(7.5, 49.0 / Math.max(2, myBoard.length + 1));
    summonX = Math.min(71.5, myMinions[myMinions.length - 1].x + stepX * 0.92);
  }

  // Opponent hand peeking down from top edge (centered above opponent hero arch)
  const oppHand = Array.from({ length: oppHandCount }, (_, i) => {
    const t = oppHandCount <= 1 ? 0 : i / (oppHandCount - 1) - 0.5;
    const span = Math.min(20, Math.max(4, (oppHandCount - 1) * 2.7));
    return {
      x: Number((49.3 + t * span).toFixed(2)),
      y: Number((2.2 + Math.abs(t) * 1.8).toFixed(2)),
      rotDeg: Number((-t * 18).toFixed(1)),
    };
  });

  // Friendly hand fanned along bottom center beneath hero arch (aligned to canonical 16:9 Hearthstone HAND_CARD_X, clear of mana tray at x=64%)
  const hCount = myHand.length;
  const myHandLayout = Array.from({ length: hCount }, (_, i) => {
    const t = hCount <= 1 ? 0 : i / (hCount - 1) - 0.5;
    const span = Math.min(25.5, Math.max(5.2, (hCount - 1) * 4.9));
    return {
      x: Number((47.8 + t * span).toFixed(2)),
      y: Number((93.8 + t * t * 4.6).toFixed(2)),
      rotDeg: Number((t * 16).toFixed(1)),
    };
  });

  return {
    oppHero: { x: 49.3, y: 17.6 },
    oppWeapon: { x: 39.6, y: 19.0 },
    oppPower: { x: 59.0, y: 19.0 },
    oppDeck: { x: 83.0, y: 32.5 },
    oppHand,
    oppMinions,
    oppSummonSlot: { x: Number(oppSummonX.toFixed(2)), y: 35.6 },
    myMinions,
    mySummonSlot: { x: Number(summonX.toFixed(2)), y: 56.2 },
    myHero: { x: 49.3, y: 75.0 },
    myWeapon: { x: 39.6, y: 75.4 },
    myPower: { x: 59.0, y: 75.4 },
    myDeck: { x: 83.0, y: 59.8 },
    myManaCapsule: { x: 64.0, y: 91.9 },
    endTurnBtn: { x: 79.8, y: 46.0 },
    centerArena: { x: 48.2, y: 46.0 },
    myHand: myHandLayout,
  };
}

const PASSIVE_STEP_PATTERNS = [
  /等待|观测|待机|无动作|跳过/i,
  /换牌|留牌|mulligan/i,
];

function findNamedIndex<T extends { name_zh?: string; card_id?: string }>(
  text: string,
  items: T[],
): { index: number; pos: number } | null {
  if (!text || items.length === 0) return null;
  let best: { index: number; pos: number; len: number } | null = null;
  for (let i = 0; i < items.length; i++) {
    const name = String(items[i].name_zh || '').trim();
    const cid = String(items[i].card_id || '').trim();
    for (const token of [name, cid]) {
      if (!token || token.length < 2) continue;
      const pos = text.indexOf(token);
      if (pos >= 0) {
        if (!best || pos < best.pos || (pos === best.pos && token.length > best.len)) {
          best = { index: i, pos, len: token.length };
        }
      }
    }
  }
  return best ? { index: best.index, pos: best.pos } : null;
}

/**
 * Resolves a step action (or AI recommended candidate) into a rich kinetic combat & VFX descriptor
 * on the locked top-down Hearthstone board (including exact entity keys & expected impact damage!).
 */
export function resolveTopDownCombatArc(
  actionText: string | null | undefined,
  me: SampleBoardSide | undefined,
  opp: SampleBoardSide | undefined,
  layout?: TopDownBattlefieldLayout,
  actionType?: string | null,
  stepMeta?: StepCombatMeta,
): TopDownCombatArc | null {
  const raw = String(actionText || '').trim();
  const actType = String(actionType || '').trim().toUpperCase();
  const isOppActor =
    stepMeta?.actor === 'opponent' ||
    actType.startsWith('OPP_') ||
    raw.startsWith('对手');
  if (!raw && actType !== 'END_TURN' && actType !== 'OPP_END_TURN') return null;
  for (const pat of PASSIVE_STEP_PATTERNS) {
    if (pat.test(raw)) return null;
  }

  const L = layout || computeTopDownBattlefieldLayout(me, opp);

  if (
    actType === 'END_TURN' ||
    actType === 'OPP_END_TURN' ||
    /结束回合|\bend[\s_-]*turn\b/i.test(raw)
  ) {
    return {
      kind: 'end_turn',
      actor: isOppActor ? 'opponent' : 'me',
      label: raw || (isOppActor ? '对手结束回合' : '结束回合'),
      from: L.endTurnBtn,
      to: L.endTurnBtn,
      targetEntityKey: 'end-turn',
    };
  }

  const myHand: SampleHandCard[] = me?.hand || [];
  const myBoard: SampleBoardMinion[] = me?.board || [];
  const oppBoard: SampleBoardMinion[] = opp?.board || [];

  let sourceClause = raw;
  let targetClause = '';
  const splitMatch = raw.match(/^(.*?)(?:->|→|=>|攻击|指向|目标|解掉|解)(.+)$/);
  if (splitMatch) {
    sourceClause = splitMatch[1].trim();
    targetClause = splitMatch[2].trim();
  }

  // Opponent-turn combat, card play, weapon equip & hero power choreography (top -> bottom)
  if (isOppActor) {
    const oppResolveTarget = (
      clause: string,
      excludeName?: string,
    ): {
      pos: Point2DPct;
      entityKey: string;
      myMinionIndex?: number;
      oppMinionIndex?: number;
    } | null => {
      const searchStr = clause.trim();
      if (!searchStr) return null;
      const filtered = excludeName ? searchStr.replace(excludeName, ' ') : searchStr;

      const myHit = findNamedIndex(filtered, myBoard);
      if (myHit && L.myMinions[myHit.index]) {
        return {
          pos: L.myMinions[myHit.index],
          entityKey: `my-m-${myHit.index}`,
          myMinionIndex: myHit.index,
        };
      }
      const oppHit = findNamedIndex(filtered, oppBoard);
      if (oppHit && L.oppMinions[oppHit.index]) {
        return {
          pos: L.oppMinions[oppHit.index],
          entityKey: `opp-m-${oppHit.index}`,
          oppMinionIndex: oppHit.index,
        };
      }
      if (/敌方英雄|对方英雄|对面英雄|对手英雄/.test(filtered)) {
        return { pos: L.oppHero, entityKey: 'opp-hero' };
      }
      // If a target name was specified (e.g. our hero name like "玛里苟斯" / "吉安娜") and isn't a minion, default to our hero!
      return { pos: L.myHero, entityKey: 'my-hero' };
    };

    const oppHpName = String(opp?.hero_power?.name_zh || '').trim();
    if (
      actType === 'OPP_HERO_POWER' ||
      /英雄技能/.test(sourceClause) ||
      (oppHpName && oppHpName.length >= 2 && sourceClause.includes(oppHpName))
    ) {
      const tgt = targetClause ? oppResolveTarget(targetClause, oppHpName || undefined) : null;
      const cls = String(opp?.hero_class || '').toUpperCase();
      const powerDmg =
        tgt && ['MAGE', 'HUNTER', 'DEMONHUNTER', 'DEATHKNIGHT', 'DRUID'].includes(cls)
          ? 1
          : undefined;
      return {
        kind: 'power',
        actor: 'opponent',
        label: raw,
        from: L.oppPower,
        to: tgt ? tgt.pos : L.centerArena,
        sourceEntityKey: 'opp-power',
        targetEntityKey: tgt?.entityKey,
        myMinionIndex: tgt?.myMinionIndex,
        oppMinionIndex: tgt?.oppMinionIndex,
        damage: powerDmg,
        cardId: stepMeta?.cardId || opp?.hero_power?.card_id,
      };
    }

    if (actType === 'OPP_ATTACK' || /攻击|\battack\b/i.test(raw)) {
      const oppMinionHit = findNamedIndex(sourceClause, oppBoard);
      if (oppMinionHit && L.oppMinions[oppMinionHit.index]) {
        const attacker = oppBoard[oppMinionHit.index];
        const tgt = oppResolveTarget(targetClause, attacker.name_zh);
        return {
          kind: 'attack',
          actor: 'opponent',
          label: raw,
          from: L.oppMinions[oppMinionHit.index],
          to: tgt ? tgt.pos : L.myHero,
          sourceEntityKey: `opp-m-${oppMinionHit.index}`,
          targetEntityKey: tgt ? tgt.entityKey : 'my-hero',
          oppMinionIndex: oppMinionHit.index,
          myMinionIndex: tgt?.myMinionIndex,
          damage: Math.max(1, Number(attacker.atk || 1)),
        };
      }
      // Opponent Hero attack (weapon / Druid Shapeshift / DH claws)
      const tgt = oppResolveTarget(targetClause);
      const heroAtk = Math.max(1, Number(opp?.atk || opp?.weapon?.atk || 1));
      return {
        kind: 'attack',
        actor: 'opponent',
        label: raw,
        from: L.oppHero,
        to: tgt ? tgt.pos : L.myHero,
        sourceEntityKey: 'opp-hero',
        targetEntityKey: tgt ? tgt.entityKey : 'my-hero',
        myMinionIndex: tgt?.myMinionIndex,
        damage: heroAtk,
      };
    }

    if (actType === 'OPP_USE_LOCATION' || /地标/.test(sourceClause)) {
      const locHit = findNamedIndex(sourceClause, oppBoard);
      const from =
        locHit && L.oppMinions[locHit.index] ? L.oppMinions[locHit.index] : L.centerArena;
      const tgt = targetClause ? oppResolveTarget(targetClause) : null;
      return {
        kind: 'spell',
        actor: 'opponent',
        label: raw,
        from,
        to: tgt ? tgt.pos : L.centerArena,
        sourceEntityKey: locHit ? `opp-m-${locHit.index}` : undefined,
        targetEntityKey: tgt?.entityKey,
        myMinionIndex: tgt?.myMinionIndex,
        cardId: stepMeta?.cardId,
      };
    }

    // Opponent plays a card from top hand (minion slam / weapon equip / spell cast)
    const oppHandIdx = L.oppHand.length > 0 ? Math.floor((L.oppHand.length - 1) / 2) : undefined;
    const from: Point2DPct =
      oppHandIdx !== undefined && L.oppHand[oppHandIdx]
        ? { x: L.oppHand[oppHandIdx].x, y: L.oppHand[oppHandIdx].y }
        : { x: 49.3, y: 4.0 };
    const ctype = String(stepMeta?.cardType || '').toUpperCase();
    const tgt = targetClause ? oppResolveTarget(targetClause) : null;
    if (ctype === 'WEAPON') {
      return {
        kind: 'weapon',
        actor: 'opponent',
        label: raw,
        from,
        to: L.oppWeapon,
        targetEntityKey: 'opp-weapon',
        oppHandIndex: oppHandIdx,
        cardId: stepMeta?.cardId,
      };
    }
    if (tgt || ctype === 'SPELL' || ctype === 'SECRET' || /奥秘|幸运币|硬币/.test(raw)) {
      return {
        kind: 'spell',
        actor: 'opponent',
        label: raw,
        from,
        to: tgt ? tgt.pos : L.centerArena,
        targetEntityKey: tgt?.entityKey,
        myMinionIndex: tgt?.myMinionIndex,
        oppHandIndex: oppHandIdx,
        cardId: stepMeta?.cardId,
      };
    }
    return {
      kind: 'slam',
      actor: 'opponent',
      label: raw,
      from,
      to: L.oppSummonSlot,
      oppHandIndex: oppHandIdx,
      cardId: stepMeta?.cardId,
    };
  }

  const resolveTarget = (
    clause: string,
    fallbackFullText: string,
    excludeName?: string,
  ): { pos: Point2DPct; entityKey: string; oppMinionIndex?: number } | null => {
    const searchStr = clause || fallbackFullText;
    if (!searchStr) return null;

    if (/敌方英雄|对方英雄|对面英雄|打脸|敌方主战者|\benemy\s*hero\b|\bface\b/i.test(searchStr)) {
      return { pos: L.oppHero, entityKey: 'opp-hero' };
    }
    if (/己方英雄|我方英雄|\bfriendly\s*hero\b|\bmy\s*hero\b/i.test(searchStr)) {
      return { pos: L.myHero, entityKey: 'my-hero' };
    }

    const filtered = excludeName ? searchStr.replace(excludeName, ' ') : searchStr;
    const oppHit = findNamedIndex(filtered, oppBoard);
    if (oppHit && L.oppMinions[oppHit.index]) {
      return {
        pos: L.oppMinions[oppHit.index],
        entityKey: `opp-m-${oppHit.index}`,
        oppMinionIndex: oppHit.index,
      };
    }

    if (clause) {
      const myHit = findNamedIndex(filtered, myBoard);
      if (myHit && L.myMinions[myHit.index]) {
        return {
          pos: L.myMinions[myHit.index],
          entityKey: `my-m-${myHit.index}`,
        };
      }
      const slotMatch = clause.match(/(?:#|位置|随从\s*)(\d+)/);
      if (slotMatch) {
        const idx = Math.max(0, Number(slotMatch[1]) - 1);
        if (L.oppMinions[idx]) {
          return {
            pos: L.oppMinions[idx],
            entityKey: `opp-m-${idx}`,
            oppMinionIndex: idx,
          };
        }
      }
    }
    return null;
  };

  // 1) Hero Power (explicit keyword, actionType, or matches equipped hero_power name like `食尸鬼冲锋`)
  const hpName = String(me?.hero_power?.name_zh || '').trim();
  const isHeroPowerByName = Boolean(
    hpName &&
      hpName.length >= 2 &&
      sourceClause.includes(hpName) &&
      !findNamedIndex(sourceClause, myHand),
  );
  if (
    actType === 'HERO_POWER' ||
    actType === 'USE_HERO_POWER' ||
    isHeroPowerByName ||
    /英雄技能|技能|食尸鬼冲锋|稳固射击|火焰冲击|生命分流|次级治疗术|匕首精通|图腾召唤|全副武装|援军|变形|恶魔之爪|\bhero[\s_-]*power\b/i.test(
      sourceClause,
    )
  ) {
    const tgt = resolveTarget(targetClause, raw, hpName || undefined);
    const cls = String(me?.hero_class || '').toUpperCase();
    const powerDmg =
      tgt && ['MAGE', 'HUNTER', 'DEMONHUNTER', 'DEATHKNIGHT', 'DRUID'].includes(cls)
        ? 1
        : undefined;
    return {
      kind: 'power',
      label: raw,
      from: L.myPower,
      to: tgt ? tgt.pos : L.centerArena,
      sourceEntityKey: 'my-power',
      targetEntityKey: tgt?.entityKey,
      oppMinionIndex: tgt?.oppMinionIndex,
      damage: powerDmg,
    };
  }

  // 2) Hand card play
  const isExplicitAttack = /攻击|\battack\b/i.test(raw) && !/打出|使用|\bplay\b/i.test(sourceClause);
  const handHit = !isExplicitAttack ? findNamedIndex(sourceClause, myHand) : null;
  if (handHit && L.myHand[handHit.index]) {
    const card = myHand[handHit.index];
    const from = { x: L.myHand[handHit.index].x, y: L.myHand[handHit.index].y };
    const tgt = resolveTarget(targetClause, targetClause ? raw : '', card.name_zh);
    const ctype = String(card.card_type || '').toUpperCase();

    if (tgt) {
      return {
        kind: 'spell',
        label: raw,
        from,
        to: tgt.pos,
        sourceEntityKey: `hand-${handHit.index}`,
        targetEntityKey: tgt.entityKey,
        handIndex: handHit.index,
        oppMinionIndex: tgt.oppMinionIndex,
        cardId: card.card_id,
      };
    }
    if (ctype === 'WEAPON') {
      return {
        kind: 'weapon',
        label: raw,
        from,
        to: L.myWeapon,
        sourceEntityKey: `hand-${handHit.index}`,
        targetEntityKey: 'my-weapon',
        handIndex: handHit.index,
        cardId: card.card_id,
      };
    }
    if (ctype === 'SPELL' || card.is_coin || /硬币|幸运币/.test(card.name_zh || '')) {
      return {
        kind: 'spell',
        label: raw,
        from,
        to: L.centerArena,
        sourceEntityKey: `hand-${handHit.index}`,
        handIndex: handHit.index,
        cardId: card.card_id,
      };
    }
    return {
      kind: 'slam',
      label: raw,
      from,
      to: L.mySummonSlot,
      sourceEntityKey: `hand-${handHit.index}`,
      handIndex: handHit.index,
      cardId: card.card_id,
    };
  }

  // 3) Friendly minion attack (physical lunge + exact attacker.atk damage splat!)
  const myMinionHit = findNamedIndex(sourceClause, myBoard);
  if (myMinionHit && L.myMinions[myMinionHit.index]) {
    const attacker = myBoard[myMinionHit.index];
    const tgt = resolveTarget(targetClause, raw, attacker.name_zh);
    return {
      kind: 'attack',
      label: raw,
      from: L.myMinions[myMinionHit.index],
      to: tgt ? tgt.pos : L.oppHero,
      sourceEntityKey: `my-m-${myMinionHit.index}`,
      targetEntityKey: tgt ? tgt.entityKey : 'opp-hero',
      myMinionIndex: myMinionHit.index,
      oppMinionIndex: tgt?.oppMinionIndex,
      damage: Math.max(1, Number(attacker.atk || 1)),
    };
  }

  // 4) Friendly hero weapon attack
  if (/英雄攻击|我方英雄|己方英雄|\bhero\s+attack/i.test(sourceClause) || isExplicitAttack) {
    const tgt = resolveTarget(targetClause, raw);
    const heroAtk = Math.max(1, Number(me?.atk || me?.weapon?.atk || 1));
    return {
      kind: 'attack',
      label: raw,
      from: L.myHero,
      to: tgt ? tgt.pos : L.oppHero,
      sourceEntityKey: 'my-hero',
      targetEntityKey: tgt ? tgt.entityKey : 'opp-hero',
      oppMinionIndex: tgt?.oppMinionIndex,
      damage: heroAtk,
    };
  }

  // 5) Fallback card play
  if (/打出|使用|释放|施放|\bplay\b/i.test(raw)) {
    const fallbackIdx = myHand.length > 0 ? Math.floor((myHand.length - 1) / 2) : -1;
    const from =
      fallbackIdx >= 0 && L.myHand[fallbackIdx]
        ? { x: L.myHand[fallbackIdx].x, y: L.myHand[fallbackIdx].y }
        : { x: 34, y: 90 };
    const tgt = resolveTarget(targetClause, '');
    return {
      kind: tgt ? 'spell' : 'slam',
      label: raw,
      from,
      to: tgt ? tgt.pos : L.mySummonSlot,
      handIndex: fallbackIdx >= 0 ? fallbackIdx : undefined,
      targetEntityKey: tgt?.entityKey,
      oppMinionIndex: tgt?.oppMinionIndex,
    };
  }

  return null;
}

// ============================================================================
// Legacy 3D Tuple Helpers (retained for unit-test compatibility)
// ============================================================================

export interface ReplayBoardLayout3D {
  oppHero: Vec3Tuple;
  oppWeapon: Vec3Tuple;
  oppPower: Vec3Tuple;
  oppSecretOrb: Vec3Tuple;
  oppDeck: Vec3Tuple;
  oppHand: Vec3Tuple[];
  oppMinions: Vec3Tuple[];
  myMinions: Vec3Tuple[];
  mySummonSlot: Vec3Tuple;
  myHero: Vec3Tuple;
  myWeapon: Vec3Tuple;
  myPower: Vec3Tuple;
  mySecretOrb: Vec3Tuple;
  myManaTray: Vec3Tuple;
  myDeck: Vec3Tuple;
  myHand: Vec3Tuple[];
  centerImpact: Vec3Tuple;
}

export interface ReplayActionArc3D {
  kind: 'play' | 'attack' | 'power' | 'choice';
  label: string;
  start: Vec3Tuple;
  apex: Vec3Tuple;
  end: Vec3Tuple;
  handIndex?: number;
  myMinionIndex?: number;
  oppMinionIndex?: number;
  isSummonDrop?: boolean;
}

function pctToVec3(p: Point2DPct, y = 0.2): Vec3Tuple {
  return [
    Number((((p.x - 50) / 50) * 7.2).toFixed(3)),
    y,
    Number((((p.y - 50) / 50) * 4.8).toFixed(3)),
  ];
}

export function computeReplayBoardLayout3D(
  me?: SampleBoardSide,
  opp?: SampleBoardSide,
): ReplayBoardLayout3D {
  const L = computeTopDownBattlefieldLayout(me, opp);
  return {
    oppHero: pctToVec3(L.oppHero, 0.22),
    oppWeapon: pctToVec3(L.oppWeapon, 0.18),
    oppPower: pctToVec3(L.oppPower, 0.18),
    oppSecretOrb: [0, 0.95, -4.1],
    oppDeck: pctToVec3(L.oppDeck, 0.28),
    oppHand: L.oppHand.map((h, i) => pctToVec3(h, 0.38 + i * 0.01)),
    oppMinions: L.oppMinions.map((m) => pctToVec3(m, 0.2)),
    myMinions: L.myMinions.map((m) => pctToVec3(m, 0.2)),
    mySummonSlot: pctToVec3(L.mySummonSlot, 0.12),
    myHero: pctToVec3(L.myHero, 0.22),
    myWeapon: pctToVec3(L.myWeapon, 0.18),
    myPower: pctToVec3(L.myPower, 0.18),
    mySecretOrb: [0, 0.92, 1.8],
    myManaTray: pctToVec3(L.myManaCapsule, 0.18),
    myDeck: pctToVec3(L.myDeck, 0.28),
    myHand: L.myHand.map((h, i) => pctToVec3(h, 0.72 + i * 0.01)),
    centerImpact: pctToVec3(L.centerArena, 0.24),
  };
}

export function resolveReplayActionArc(
  actionText: string | null | undefined,
  me: SampleBoardSide | undefined,
  opp: SampleBoardSide | undefined,
  layout?: ReplayBoardLayout3D,
  extraLift = 0,
): ReplayActionArc3D | null {
  const td = resolveTopDownCombatArc(actionText, me, opp);
  if (!td || td.kind === 'end_turn') return null;
  const L3 = layout || computeReplayBoardLayout3D(me, opp);
  const start: Vec3Tuple =
    td.handIndex !== undefined && L3.myHand[td.handIndex]
      ? L3.myHand[td.handIndex]
      : td.myMinionIndex !== undefined && L3.myMinions[td.myMinionIndex]
        ? L3.myMinions[td.myMinionIndex]
        : td.kind === 'power'
          ? L3.myPower
          : pctToVec3(td.from, 0.25);

  const end: Vec3Tuple =
    td.oppMinionIndex !== undefined && L3.oppMinions[td.oppMinionIndex]
      ? L3.oppMinions[td.oppMinionIndex]
      : td.targetEntityKey === 'opp-hero'
        ? L3.oppHero
        : td.targetEntityKey === 'my-hero'
          ? L3.myHero
          : td.kind === 'slam'
            ? L3.mySummonSlot
            : td.kind === 'weapon'
              ? L3.myWeapon
              : pctToVec3(td.to, 0.2);

  const dist = Math.hypot(end[0] - start[0], end[2] - start[2]);
  const apex: Vec3Tuple = [
    Number(((start[0] + end[0]) * 0.5).toFixed(3)),
    Number((Math.max(start[1], end[1]) + 1.65 + Math.min(1.8, dist * 0.2) + extraLift).toFixed(3)),
    Number(((start[2] + end[2]) * 0.5).toFixed(3)),
  ];

  return {
    kind: td.kind === 'attack' ? 'attack' : td.kind === 'power' ? 'power' : 'play',
    label: td.label,
    start,
    apex,
    end,
    handIndex: td.handIndex,
    myMinionIndex: td.myMinionIndex,
    oppMinionIndex: td.oppMinionIndex,
    isSummonDrop: td.kind === 'slam',
  };
}

export function computeStepTempoScore(step: SampleStepRecord): {
  myPower: number;
  oppPower: number;
  netAdvantage: number;
} {
  const me = step.board?.me;
  const opp = step.board?.opponent;
  const sumMinions = (list?: SampleBoardMinion[]) =>
    (list || []).reduce((acc, m) => {
      if (m.is_location) return acc + (m.durability ?? 1) * 1.5;
      const base = Math.max(0, m.atk) * 1.15 + Math.max(0, m.hp) * 0.85;
      const bonus = (m.divine_shield ? 2.2 : 0) + (m.taunt ? 1.2 : 0) + (m.reborn ? 1.8 : 0);
      return acc + base + bonus;
    }, 0);

  const myBoardVal = sumMinions(me?.board) + Math.max(0, Number(me?.atk || 0));
  const oppBoardVal = sumMinions(opp?.board) + Math.max(0, Number(opp?.atk || 0));
  const myHpScore =
    ((me?.hp ?? 30) + (me?.armor ?? 0)) * 0.25 +
    (me?.hand?.length ?? me?.hand_count ?? 0) * 1.1;
  const oppHpScore =
    ((opp?.hp ?? 30) + (opp?.armor ?? 0)) * 0.25 + (opp?.hand_count ?? 0) * 1.1;

  const myPower = Math.round((myBoardVal + myHpScore * 0.35) * 10) / 10;
  const oppPower = Math.round((oppBoardVal + oppHpScore * 0.35) * 10) / 10;
  const netAdvantage = Math.max(
    -100,
    Math.min(100, Math.round((myPower - oppPower) * 2.4)),
  );
  return {
    myPower,
    oppPower,
    netAdvantage,
  };
}

// ============================================================================
// Post-Action Board State Settlement (True Minion Landing, Weapon Equip & Combat Damage)
// ============================================================================

export interface DyingMinionGhost {
  key: string;
  minion: SampleBoardMinion;
  pos: Point2DPct;
  friendly: boolean;
}

export interface SettledBoardResult {
  settledMe: SampleBoardSide | undefined;
  settledOpp: SampleBoardSide | undefined;
  settledLayout: TopDownBattlefieldLayout;
  /** Indices in `settledMe.board` that newly entered play on this step */
  spawnedMyIndices: Set<number>;
  /** Indices in `settledOpp.board` that newly entered play on this step */
  spawnedOppIndices: Set<number>;
  /** Exact target point where a summoned minion lands in `settledLayout` */
  exactSlamPoint: Point2DPct | null;
  /** Minions killed by this step's attack/spell so they play a death-shatter animation */
  dyingMinions: DyingMinionGhost[];
}

function cloneSide(side?: SampleBoardSide): SampleBoardSide | undefined {
  if (!side) return undefined;
  return {
    ...side,
    weapon: side.weapon ? { ...side.weapon } : side.weapon,
    hero_power: side.hero_power ? { ...side.hero_power } : side.hero_power,
    secrets: side.secrets ? [...side.secrets] : side.secrets,
    board: (side.board || []).map((m) => ({ ...m })),
    hand: (side.hand || []).map((c) => ({ ...c })),
  };
}

function collectKilledMinions(
  preList: SampleBoardMinion[],
  postList: SampleBoardMinion[],
  prePositions: Point2DPct[],
  friendly: boolean,
): DyingMinionGhost[] {
  const postEntityIds = new Set<number>();
  const postCardCounts = new Map<string, number>();
  for (const m of postList) {
    if (m.entity_id != null) postEntityIds.add(m.entity_id);
    postCardCounts.set(m.card_id, (postCardCounts.get(m.card_id) || 0) + 1);
  }

  const usedCardCounts = new Map<string, number>();
  const dying: DyingMinionGhost[] = [];
  preList.forEach((m, i) => {
    let survived = false;
    if (m.entity_id != null && postEntityIds.size > 0) {
      survived = postEntityIds.has(m.entity_id);
    } else {
      const seen = usedCardCounts.get(m.card_id) || 0;
      const avail = postCardCounts.get(m.card_id) || 0;
      if (seen < avail) {
        survived = true;
        usedCardCounts.set(m.card_id, seen + 1);
      }
    }
    if (!survived && prePositions[i]) {
      dying.push({
        key: `${friendly ? 'my' : 'opp'}-die-${m.entity_id ?? `${m.card_id}-${i}`}`,
        minion: m,
        pos: prePositions[i],
        friendly,
      });
    }
  });
  return dying;
}

function collectSpawnedIndices(
  preList: SampleBoardMinion[],
  postList: SampleBoardMinion[],
): Set<number> {
  const preEntityIds = new Set<number>();
  const preCardCounts = new Map<string, number>();
  for (const m of preList) {
    if (m.entity_id != null) preEntityIds.add(m.entity_id);
    preCardCounts.set(m.card_id, (preCardCounts.get(m.card_id) || 0) + 1);
  }

  const matchedCardCounts = new Map<string, number>();
  const spawned = new Set<number>();
  postList.forEach((m, idx) => {
    let existed = false;
    if (m.entity_id != null && preEntityIds.size > 0) {
      existed = preEntityIds.has(m.entity_id);
    } else {
      const used = matchedCardCounts.get(m.card_id) || 0;
      const avail = preCardCounts.get(m.card_id) || 0;
      if (used < avail) {
        existed = true;
        matchedCardCounts.set(m.card_id, used + 1);
      }
    }
    if (!existed) spawned.add(idx);
  });
  return spawned;
}

/**
 * Computes the true post-action settled board state for `step`:
 * - Uses `nextStep.board` directly whenever `nextStep` is on the SAME turn (`nextStep.turn === step.turn`),
 *   giving 100% engine-accurate battlecries, buffs, deaths, reborn, mana, and hand updates;
 * - Synthesizes deterministic post-action settlement when `step` is the final action before turn end.
 */
export function computeSettledStepBoard(
  step: SampleStepRecord,
  nextStep: SampleStepRecord | undefined,
  arc: TopDownCombatArc | null,
  preLayout?: TopDownBattlefieldLayout,
): SettledBoardResult {
  const preMe = step.board?.me;
  const preOpp = step.board?.opponent;
  const L0 = preLayout || computeTopDownBattlefieldLayout(preMe, preOpp);

  if (!arc || arc.kind === 'end_turn') {
    return {
      settledMe: preMe,
      settledOpp: preOpp,
      settledLayout: L0,
      spawnedMyIndices: new Set(),
      spawnedOppIndices: new Set(),
      exactSlamPoint: null,
      dyingMinions: [],
    };
  }

  // 1) Same-turn next step exists -> ground-truth post-action state from game log / simulator!
  if (
    nextStep &&
    nextStep.turn === step.turn &&
    nextStep.board?.me &&
    nextStep.board?.opponent
  ) {
    const sMe = nextStep.board.me;
    const sOpp = nextStep.board.opponent;
    const sLayout = computeTopDownBattlefieldLayout(sMe, sOpp);
    const spawnedMyIndices = collectSpawnedIndices(
      preMe?.board || [],
      sMe.board || [],
    );
    const spawnedOppIndices = collectSpawnedIndices(
      preOpp?.board || [],
      sOpp.board || [],
    );
    const dyingMinions = [
      ...collectKilledMinions(
        preOpp?.board || [],
        sOpp.board || [],
        L0.oppMinions,
        false,
      ),
      ...collectKilledMinions(
        preMe?.board || [],
        sMe.board || [],
        L0.myMinions,
        true,
      ),
    ];

    let exactSlamPoint: Point2DPct | null = null;
    if (arc.kind === 'slam') {
      if (arc.actor === 'opponent') {
        const firstOppSpawn = Array.from(spawnedOppIndices)[0];
        if (firstOppSpawn !== undefined && sLayout.oppMinions[firstOppSpawn]) {
          exactSlamPoint = sLayout.oppMinions[firstOppSpawn];
        }
      } else {
        const firstSpawn = Array.from(spawnedMyIndices)[0];
        if (firstSpawn !== undefined && sLayout.myMinions[firstSpawn]) {
          exactSlamPoint = sLayout.myMinions[firstSpawn];
        }
      }
    }

    return {
      settledMe: sMe,
      settledOpp: sOpp,
      settledLayout: sLayout,
      spawnedMyIndices,
      spawnedOppIndices,
      exactSlamPoint,
      dyingMinions,
    };
  }

  // 2) Turn-ending action (nextStep is on a later turn or absent) -> synthesize immediate action delta
  const sMe = cloneSide(preMe);
  const sOpp = cloneSide(preOpp);
  const spawnedMyIndices = new Set<number>();
  const spawnedOppIndices = new Set<number>();
  const dyingMinions: DyingMinionGhost[] = [];

  if (arc.actor === 'opponent' && sOpp) {
    const oppBoard = sOpp.board || [];
    const myBoard = sMe?.board || [];
    if (arc.kind === 'slam' || arc.kind === 'spell' || arc.kind === 'weapon') {
      if ((sOpp.hand_count ?? 0) > 0) {
        sOpp.hand_count = Math.max(0, (sOpp.hand_count || 0) - 1);
      }
      if (arc.kind === 'slam' && oppBoard.length < 7 && arc.cardId) {
        const later = (nextStep?.board?.opponent?.board || []).find(
          (m) => m.card_id === arc.cardId,
        );
        if (later) {
          oppBoard.push({ ...later, slot: oppBoard.length + 1 });
          spawnedOppIndices.add(oppBoard.length - 1);
        }
      }
    } else if (arc.kind === 'attack') {
      const dmg = Math.max(1, arc.damage ?? 1);
      const attackerMinion =
        arc.oppMinionIndex !== undefined ? oppBoard[arc.oppMinionIndex] : undefined;
      if (arc.myMinionIndex !== undefined && myBoard[arc.myMinionIndex]) {
        const targetMinion = myBoard[arc.myMinionIndex];
        const counterAtk = Math.max(0, targetMinion.atk || 0);
        if (targetMinion.divine_shield) targetMinion.divine_shield = false;
        else targetMinion.hp = attackerMinion?.poisonous && dmg > 0 ? 0 : targetMinion.hp - dmg;
        if (counterAtk > 0) {
          if (attackerMinion) {
            if (attackerMinion.divine_shield) attackerMinion.divine_shield = false;
            else attackerMinion.hp = targetMinion.poisonous ? 0 : attackerMinion.hp - counterAtk;
          } else {
            const absorb = Math.min(sOpp.armor || 0, counterAtk);
            sOpp.armor = (sOpp.armor || 0) - absorb;
            sOpp.hp = (sOpp.hp ?? 30) - (counterAtk - absorb);
          }
        }
      } else if (sMe && arc.targetEntityKey === 'my-hero') {
        const absorb = Math.min(sMe.armor || 0, dmg);
        sMe.armor = (sMe.armor || 0) - absorb;
        sMe.hp = (sMe.hp ?? 30) - (dmg - absorb);
      }
      if (sMe && sMe.board) {
        const nextMy: SampleBoardMinion[] = [];
        sMe.board.forEach((m, idx) => {
          if (m.hp <= 0) {
            if (L0.myMinions[idx]) {
              dyingMinions.push({
                key: `my-die-${m.entity_id ?? `${m.card_id}-${idx}`}`,
                minion: { ...(preMe?.board?.[idx] || m) },
                pos: L0.myMinions[idx],
                friendly: true,
              });
            }
            if (m.reborn) nextMy.push({ ...m, hp: 1, reborn: false, divine_shield: false });
          } else {
            nextMy.push(m);
          }
        });
        sMe.board = nextMy;
      }
      const nextOpp: SampleBoardMinion[] = [];
      oppBoard.forEach((m, idx) => {
        if (m.hp <= 0) {
          if (L0.oppMinions[idx]) {
            dyingMinions.push({
              key: `opp-die-${m.entity_id ?? `${m.card_id}-${idx}`}`,
              minion: { ...(preOpp?.board?.[idx] || m) },
              pos: L0.oppMinions[idx],
              friendly: false,
            });
          }
          if (m.reborn) nextOpp.push({ ...m, hp: 1, reborn: false, divine_shield: false });
        } else {
          nextOpp.push(m);
        }
      });
      sOpp.board = nextOpp;
    }

    const sLayout = computeTopDownBattlefieldLayout(sMe, sOpp);
    let exactSlamPoint: Point2DPct | null = null;
    if (arc.kind === 'slam') {
      const firstOppSpawn = Array.from(spawnedOppIndices)[0];
      if (firstOppSpawn !== undefined && sLayout.oppMinions[firstOppSpawn]) {
        exactSlamPoint = sLayout.oppMinions[firstOppSpawn];
      }
    }
    return {
      settledMe: sMe,
      settledOpp: sOpp,
      settledLayout: sLayout,
      spawnedMyIndices,
      spawnedOppIndices,
      exactSlamPoint,
      dyingMinions,
    };
  }

  if (sMe) {
    const myHand = sMe.hand || [];
    const myBoard = sMe.board || [];
    const oppBoard = sOpp?.board || [];

    // Helper to look up stats if the minion still exists on board at start of nextStep's turn
    const findLaterMinionStats = (cardId: string) =>
      (nextStep?.board?.me?.board || []).find((m) => m.card_id === cardId);

    if (arc.kind === 'slam' && arc.handIndex !== undefined && myHand[arc.handIndex]) {
      const played = myHand[arc.handIndex];
      sMe.hand = myHand.filter((_, i) => i !== arc.handIndex);
      sMe.hand_count = sMe.hand.length;
      sMe.mana = Math.max(0, (sMe.mana ?? 0) - Math.max(0, played.cost || 0));

      if (myBoard.length < 7) {
        const later = findLaterMinionStats(played.card_id);
        const isLoc = String(played.card_type || '').toUpperCase() === 'LOCATION';
        const atk = played.atk ?? later?.atk ?? (isLoc ? 0 : 1);
        const hp = played.hp ?? played.durability ?? later?.max_hp ?? later?.hp ?? 1;
        const newMinion: SampleBoardMinion = {
          slot: myBoard.length + 1,
          entity_id: played.entity_id,
          card_id: played.card_id,
          name_zh: played.name_zh,
          atk,
          hp,
          max_hp: hp,
          taunt: played.taunt ?? later?.taunt,
          divine_shield: played.divine_shield ?? later?.divine_shield,
          reborn: played.reborn ?? later?.reborn,
          poisonous: played.poisonous ?? later?.poisonous,
          windfury: played.windfury ?? later?.windfury,
          can_attack: Boolean(played.charge || played.rush),
          is_location: isLoc,
          durability: isLoc ? played.durability ?? hp : undefined,
        };
        myBoard.push(newMinion);
        spawnedMyIndices.add(myBoard.length - 1);
      }
    } else if (
      arc.kind === 'weapon' &&
      arc.handIndex !== undefined &&
      myHand[arc.handIndex]
    ) {
      const played = myHand[arc.handIndex];
      sMe.hand = myHand.filter((_, i) => i !== arc.handIndex);
      sMe.hand_count = sMe.hand.length;
      sMe.mana = Math.max(0, (sMe.mana ?? 0) - Math.max(0, played.cost || 0));
      const wAtk = played.atk ?? 1;
      const wDur = played.durability ?? played.hp ?? 2;
      sMe.weapon = {
        card_id: played.card_id,
        name_zh: played.name_zh,
        atk: wAtk,
        durability: wDur,
        hp: wDur,
      };
      sMe.atk = Math.max(sMe.atk || 0, wAtk);
    } else if (
      arc.kind === 'spell' &&
      arc.handIndex !== undefined &&
      myHand[arc.handIndex]
    ) {
      const played = myHand[arc.handIndex];
      sMe.hand = myHand.filter((_, i) => i !== arc.handIndex);
      sMe.hand_count = sMe.hand.length;
      const isCoin =
        played.is_coin || /幸运币|硬币/.test(played.name_zh || '');
      if (isCoin) {
        sMe.mana = Math.min(10, (sMe.mana ?? 0) + 1);
      } else {
        sMe.mana = Math.max(0, (sMe.mana ?? 0) - Math.max(0, played.cost || 0));
      }
    } else if (arc.kind === 'power') {
      const pCost = sMe.hero_power?.cost ?? 2;
      sMe.mana = Math.max(0, (sMe.mana ?? 0) - pCost);
      sMe.hero_power = {
        card_id: sMe.hero_power?.card_id || '',
        name_zh: sMe.hero_power?.name_zh || '英雄技能',
        cost: pCost,
        exhausted: true,
      };
      const cls = String(sMe.hero_class || '').toUpperCase();
      if (cls === 'DEATHKNIGHT' && myBoard.length < 7) {
        myBoard.push({
          slot: myBoard.length + 1,
          card_id: 'HERO_11bpt',
          name_zh: '脆弱的食尸鬼',
          atk: 1,
          hp: 1,
          max_hp: 1,
          can_attack: true,
        });
        spawnedMyIndices.add(myBoard.length - 1);
      } else if (cls === 'PALADIN' && myBoard.length < 7) {
        myBoard.push({
          slot: myBoard.length + 1,
          card_id: 'CS2_101t',
          name_zh: '白银之手新兵',
          atk: 1,
          hp: 1,
          max_hp: 1,
          can_attack: false,
        });
        spawnedMyIndices.add(myBoard.length - 1);
      } else if (cls === 'ROGUE') {
        sMe.weapon = {
          card_id: 'CS2_082',
          name_zh: '邪恶短刀',
          atk: 1,
          durability: 2,
          hp: 2,
        };
        sMe.atk = Math.max(sMe.atk || 0, 1);
      } else if (cls === 'WARRIOR') {
        sMe.armor = (sMe.armor || 0) + 2;
      } else if (cls === 'DRUID') {
        sMe.armor = (sMe.armor || 0) + 1;
        sMe.atk = (sMe.atk || 0) + 1;
      } else if (cls === 'HUNTER' && sOpp) {
        const dmg = 2;
        const absorb = Math.min(sOpp.armor || 0, dmg);
        sOpp.armor = (sOpp.armor || 0) - absorb;
        sOpp.hp = (sOpp.hp ?? 30) - (dmg - absorb);
      } else if (cls === 'MAGE') {
        if (arc.oppMinionIndex !== undefined && oppBoard[arc.oppMinionIndex]) {
          const tm = oppBoard[arc.oppMinionIndex];
          if (tm.divine_shield) tm.divine_shield = false;
          else tm.hp -= 1;
        } else if (arc.targetEntityKey === 'opp-hero' && sOpp) {
          if ((sOpp.armor || 0) > 0) sOpp.armor -= 1;
          else sOpp.hp -= 1;
        }
      }
    } else if (arc.kind === 'attack') {
      const dmg = Math.max(1, arc.damage ?? 1);
      const attackerMinion =
        arc.myMinionIndex !== undefined ? myBoard[arc.myMinionIndex] : undefined;
      if (attackerMinion) {
        attackerMinion.can_attack = false;
      } else if (sMe.weapon) {
        const nextDur = (sMe.weapon.durability ?? sMe.weapon.hp ?? 1) - 1;
        if (nextDur <= 0) {
          sMe.weapon = null;
          sMe.atk = 0;
        } else {
          sMe.weapon.durability = nextDur;
          sMe.weapon.hp = nextDur;
        }
      }

      if (arc.oppMinionIndex !== undefined && oppBoard[arc.oppMinionIndex]) {
        const targetMinion = oppBoard[arc.oppMinionIndex];
        const counterAtk = Math.max(0, targetMinion.atk || 0);

        // Apply damage to target minion
        if (targetMinion.divine_shield) {
          targetMinion.divine_shield = false;
        } else {
          targetMinion.hp =
            attackerMinion?.poisonous && dmg > 0 ? 0 : targetMinion.hp - dmg;
        }

        // Apply counter-damage to attacker
        if (counterAtk > 0) {
          if (attackerMinion) {
            if (attackerMinion.divine_shield) {
              attackerMinion.divine_shield = false;
            } else {
              attackerMinion.hp =
                targetMinion.poisonous ? 0 : attackerMinion.hp - counterAtk;
            }
          } else {
            const absorb = Math.min(sMe.armor || 0, counterAtk);
            sMe.armor = (sMe.armor || 0) - absorb;
            sMe.hp = (sMe.hp ?? 30) - (counterAtk - absorb);
          }
        }
      } else if (sOpp && arc.targetEntityKey === 'opp-hero') {
        const absorb = Math.min(sOpp.armor || 0, dmg);
        sOpp.armor = (sOpp.armor || 0) - absorb;
        sOpp.hp = (sOpp.hp ?? 30) - (dmg - absorb);
      }

      // Sweep dead minions (with Reborn respawn support!)
      if (sOpp && sOpp.board) {
        const nextOppBoard: SampleBoardMinion[] = [];
        sOpp.board.forEach((m, idx) => {
          if (m.hp <= 0) {
            if (L0.oppMinions[idx]) {
              dyingMinions.push({
                key: `opp-die-${m.entity_id ?? `${m.card_id}-${idx}`}`,
                minion: { ...(preOpp?.board?.[idx] || m) },
                pos: L0.oppMinions[idx],
                friendly: false,
              });
            }
            if (m.reborn) {
              nextOppBoard.push({ ...m, hp: 1, reborn: false, divine_shield: false });
            }
          } else {
            nextOppBoard.push(m);
          }
        });
        sOpp.board = nextOppBoard;
      }

      const nextMyBoard: SampleBoardMinion[] = [];
      myBoard.forEach((m, idx) => {
        if (m.hp <= 0) {
          if (L0.myMinions[idx]) {
            dyingMinions.push({
              key: `my-die-${m.entity_id ?? `${m.card_id}-${idx}`}`,
              minion: { ...(preMe?.board?.[idx] || m) },
              pos: L0.myMinions[idx],
              friendly: true,
            });
          }
          if (m.reborn) {
            nextMyBoard.push({ ...m, hp: 1, reborn: false, divine_shield: false });
          }
        } else {
          nextMyBoard.push(m);
        }
      });
      sMe.board = nextMyBoard;
    }
  }

  const sLayout = computeTopDownBattlefieldLayout(sMe, sOpp);
  let exactSlamPoint: Point2DPct | null = null;
  if (arc.kind === 'slam') {
    const firstSpawn = Array.from(spawnedMyIndices)[0];
    if (firstSpawn !== undefined && sLayout.myMinions[firstSpawn]) {
      exactSlamPoint = sLayout.myMinions[firstSpawn];
    }
  }

  return {
    settledMe: sMe,
    settledOpp: sOpp,
    settledLayout: sLayout,
    spawnedMyIndices,
    spawnedOppIndices,
    exactSlamPoint,
    dyingMinions,
  };
}

/**
 * Convert Hearthstone raw `TAG_TURN` half-turn ply (`T1, T3, T5...` for first player,
 * `T2, T4, T6...` for second player, `0` for Mulligan) to 1-based player round number.
 * Returns `0` for Mulligan / pre-turn-1 (`rawTurn <= 0` or `phase === 'MULLIGAN'`).
 */
export function toPlayerRound(rawTurn?: number | null, phase?: string | null): number {
  if (phase === 'MULLIGAN') return 0;
  const n = Number(rawTurn || 0);
  if (!Number.isFinite(n) || n <= 0) return 0;
  return Math.ceil(n / 2);
}

/** Convert total max `TAG_TURN` of a match into total player round count (e.g. `TAG_TURN=15` -> `8`). */
export function toPlayerRoundCount(maxRawTurn?: number | null): number {
  const n = Number(maxRawTurn || 0);
  if (!Number.isFinite(n) || n <= 0) return 0;
  return Math.ceil(n / 2);
}

/** Compact player round label for pills & step stream, e.g. `留牌`, `第1回合`, `第5回合`. */
export function formatPlayerRoundShort(rawTurn?: number | null, phase?: string | null): string {
  const round = toPlayerRound(rawTurn, phase);
  return round <= 0 ? '留牌' : `第${round}回合`;
}

/** Spaced player round label for headers & banners, e.g. `起手留牌`, `第 1 回合`, `第 5 回合`. */
export function formatPlayerRoundLong(rawTurn?: number | null, phase?: string | null): string {
  const round = toPlayerRound(rawTurn, phase);
  return round <= 0 ? '起手留牌' : `第 ${round} 回合`;
}

/** Diagnostic tooltip explaining player round vs raw Hearthstone `TAG_TURN` half-turn. */
export function formatPlayerRoundTooltip(rawTurn?: number | null, phase?: string | null): string {
  const round = toPlayerRound(rawTurn, phase);
  const raw = Number(rawTurn || 0);
  if (round <= 0) {
    return '起手留牌阶段（TAG_TURN = 0）';
  }
  const sideLabel = phase === 'OPP_ACTION' ? '对手' : '我方';
  return `${sideLabel}第 ${round} 回合（底层半回合 TAG_TURN = ${raw}）`;
}
