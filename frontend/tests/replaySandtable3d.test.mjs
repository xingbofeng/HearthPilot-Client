import assert from 'node:assert/strict';
import test from 'node:test';
import {
  getCardPortraitUrls,
  resolveHeroArtCardId,
  resolveHeroPowerArtCardId,
} from '../src/utils/hearthstoneArt.ts';
import {
  computeReplayBoardLayout3D,
  computeSettledStepBoard,
  computeStepTempoScore,
  computeTopDownBattlefieldLayout,
  formatPlayerRoundLong,
  formatPlayerRoundShort,
  formatPlayerRoundTooltip,
  isOpponentStep,
  resolveReplayActionArc,
  resolveTopDownCombatArc,
  toPlayerRound,
  toPlayerRoundCount,
} from '../src/utils/replayTrajectory.ts';

test('computeTopDownBattlefieldLayout and resolveTopDownCombatArc align to canonical 16:9 Hearthstone sockets and compute impact damage', () => {
  const me = {
    hero_class: 'DEATHKNIGHT',
    hero_class_zh: '死亡骑士',
    hp: 27,
    armor: 0,
    atk: 0,
    mana: 2,
    max_mana: 4,
    hand_count: 2,
    deck_count: 22,
    board: [
      { slot: 1, card_id: 'TLC_250', name_zh: '重生的翼手龙', atk: 4, hp: 3, can_attack: true },
    ],
    hand: [
      { slot: 1, card_id: 'TLC_110', name_zh: '残骸大炮', card_type: 'WEAPON', cost: 2, can_use: true },
      { slot: 2, card_id: 'CS2_029', name_zh: '火球术', card_type: 'SPELL', cost: 4, can_use: true },
    ],
  };
  const opp = {
    hero_class: 'ROGUE',
    hero_class_zh: '潜行者',
    hp: 24,
    armor: 2,
    atk: 0,
    hand_count: 5,
    deck_count: 23,
    board: [
      { slot: 1, card_id: 'CORE_UNG_205', name_zh: '晶石魔像', atk: 2, hp: 4, taunt: true },
    ],
  };

  const L = computeTopDownBattlefieldLayout(me, opp);
  assert.deepEqual(L.oppHero, { x: 49.3, y: 17.6 });
  assert.deepEqual(L.myHero, { x: 49.3, y: 75.0 });
  assert.deepEqual(L.endTurnBtn, { x: 79.8, y: 46.0 });
  // Friendly hand must be centered beneath hero (~47.8%), never shifted into the far-left corner
  const handMidX = (L.myHand[0].x + L.myHand[L.myHand.length - 1].x) / 2;
  assert.ok(handMidX >= 46.0 && handMidX <= 50.0, `unexpected handMidX=${handMidX}`);

  const atk = resolveTopDownCombatArc('重生的翼手龙 -> 晶石魔像', me, opp, L);
  assert.ok(atk);
  assert.equal(atk.kind, 'attack');
  assert.equal(atk.damage, 4);
  assert.equal(atk.sourceEntityKey, 'my-m-0');
  assert.equal(atk.targetEntityKey, 'opp-m-0');

  const wep = resolveTopDownCombatArc('打出「残骸大炮」', me, opp, L);
  assert.ok(wep);
  assert.equal(wep.kind, 'weapon');
  assert.equal(wep.targetEntityKey, 'my-weapon');

  const endTurn = resolveTopDownCombatArc('结束回合', me, opp, L);
  assert.ok(endTurn);
  assert.equal(endTurn.kind, 'end_turn');
  assert.equal(endTurn.targetEntityKey, 'end-turn');

  const endTurnByType = resolveTopDownCombatArc('', me, opp, L, 'END_TURN');
  assert.ok(endTurnByType);
  assert.equal(endTurnByType.kind, 'end_turn');

  const dkOfflinePower = resolveTopDownCombatArc('打出「食尸鬼冲锋」', me, opp, L, 'PLAY_CARD');
  assert.ok(dkOfflinePower);
  assert.equal(dkOfflinePower.kind, 'power');
  assert.equal(dkOfflinePower.sourceEntityKey, 'my-power');
});

test('computeSettledStepBoard truly spawns played minions onto board, removes played hand card, spends mana, and resolves attack kills', () => {
  const stepPlay = {
    step_index: 1,
    ts: 1,
    turn: 5,
    phase: 'MAIN',
    channel: 'offline_import',
    action_type: 'PLAY_CARD',
    action_text: '打出「重生的翼手龙」',
    winrate: null,
    winrate_delta: null,
    board: {
      me: {
        hero_class: 'DEATHKNIGHT',
        hero_class_zh: '死亡骑士',
        hp: 30,
        armor: 0,
        atk: 0,
        mana: 5,
        max_mana: 5,
        hand_count: 2,
        deck_count: 20,
        board: [{ slot: 1, card_id: 'CATA_210', name_zh: '暮光龙卵', atk: 0, hp: 2, can_attack: true }],
        hand: [
          { slot: 1, card_id: 'TLC_436', name_zh: '重生的翼手龙', card_type: 'MINION', cost: 5, atk: 4, hp: 3, rush: true },
          { slot: 2, card_id: 'RLK_707', name_zh: '墓地之力', card_type: 'SPELL', cost: 4 },
        ],
      },
      opponent: {
        hero_class: 'ROGUE',
        hero_class_zh: '潜行者',
        hp: 26,
        armor: 0,
        atk: 0,
        hand_count: 4,
        deck_count: 20,
        board: [{ slot: 1, card_id: 'BE_861', name_zh: '晶石魔像', atk: 2, hp: 4, taunt: true }],
      },
    },
  };

  // 1) Turn-ending play (nextStep is T7): minion truly lands on settledMe.board with 4/3 stats & Rush!
  const nextTurnStep = { ...stepPlay, step_index: 2, turn: 7 };
  const playArc = resolveTopDownCombatArc(stepPlay.action_text, stepPlay.board.me, stepPlay.board.opponent);
  const settledPlay = computeSettledStepBoard(stepPlay, nextTurnStep, playArc);
  assert.equal(settledPlay.settledMe.hand.length, 1);
  assert.equal(settledPlay.settledMe.mana, 0);
  assert.equal(settledPlay.settledMe.board.length, 2);
  assert.equal(settledPlay.settledMe.board[1].name_zh, '重生的翼手龙');
  assert.equal(settledPlay.settledMe.board[1].atk, 4);
  assert.equal(settledPlay.settledMe.board[1].hp, 3);
  assert.equal(settledPlay.settledMe.board[1].can_attack, true);
  assert.equal(settledPlay.spawnedMyIndices.has(1), true);
  assert.ok(settledPlay.exactSlamPoint);

  // 2) Attack lethal trade against 2/4 Taunt: target shatters into dyingMinions, attacker drops 4/3 -> 4/1!
  const stepAttack = {
    ...stepPlay,
    step_index: 2,
    action_type: 'ATTACK',
    action_text: '重生的翼手龙 -> 晶石魔像',
    board: {
      me: settledPlay.settledMe,
      opponent: settledPlay.settledOpp,
    },
  };
  const atkArc = resolveTopDownCombatArc(stepAttack.action_text, stepAttack.board.me, stepAttack.board.opponent);
  const settledAtk = computeSettledStepBoard(stepAttack, undefined, atkArc);
  assert.equal(settledAtk.settledOpp.board.length, 0);
  assert.equal(settledAtk.dyingMinions.length, 1);
  assert.equal(settledAtk.dyingMinions[0].minion.name_zh, '晶石魔像');
  assert.equal(settledAtk.settledMe.board[1].hp, 1);
  assert.equal(settledAtk.settledMe.board[1].can_attack, false);
});

test('resolveHeroArtCardId and resolveHeroPowerArtCardId fall back to canonical class IDs', () => {
  assert.equal(resolveHeroArtCardId('HERO_11b', 'DEATHKNIGHT'), 'HERO_11b');
  assert.equal(resolveHeroArtCardId('', 'DEATHKNIGHT'), 'HERO_11');
  assert.equal(resolveHeroArtCardId('DBF_999', 'MAGE'), 'HERO_08');
  assert.equal(resolveHeroPowerArtCardId('', 'DEATHKNIGHT'), 'HERO_11bp');
  assert.equal(resolveHeroPowerArtCardId('CS2_034', 'WARRIOR'), 'CS2_034');
  assert.deepEqual(getCardPortraitUrls('RLK_061'), [
    'https://art.hearthstonejson.com/v1/256x/RLK_061.webp',
    'https://art.hearthstonejson.com/v1/256x/RLK_061.png',
    'https://art.hearthstonejson.com/v1/tiles/RLK_061.webp',
  ]);
});

test('resolveReplayActionArc computes elevated 3D parabolic arcs for summon, targeted spell/play, minion trade, and hero power', () => {
  const me = {
    hero_class: 'DEATHKNIGHT',
    hero_class_zh: '死亡骑士',
    hp: 27,
    armor: 0,
    atk: 0,
    mana: 4,
    max_mana: 6,
    hand_count: 3,
    deck_count: 22,
    board: [
      { slot: 1, card_id: 'RLK_061', name_zh: '战场通灵师', atk: 2, hp: 2, can_attack: false },
      { slot: 2, card_id: 'CORE_ICC_096', name_zh: '扛包收尸人', atk: 1, hp: 1, can_attack: true },
    ],
    hand: [
      { slot: 1, card_id: 'GAME_005', name_zh: '幸运币', card_type: 'SPELL', cost: 0, is_coin: true },
      { slot: 2, card_id: 'VAC_426', name_zh: '累叠食尸鬼', card_type: 'MINION', cost: 4, can_use: true },
      { slot: 3, card_id: 'TLC_110', name_zh: '残骸大炮', card_type: 'MINION', cost: 2, can_use: true },
    ],
  };
  const opp = {
    hero_class: 'DEATHKNIGHT',
    hero_class_zh: '死亡骑士',
    hp: 30,
    armor: 4,
    atk: 2,
    hand_count: 4,
    deck_count: 23,
    board: [
      { slot: 1, card_id: 'VAC_501', name_zh: '拼接骑士', atk: 3, hp: 3, taunt: true },
      { slot: 2, card_id: 'VAC_502', name_zh: '饱胀水蛭', atk: 0, hp: 2 },
    ],
  };

  const layout = computeReplayBoardLayout3D(me, opp);
  assert.equal(layout.oppMinions.length, 2);
  assert.equal(layout.myMinions.length, 2);
  assert.equal(layout.myHand.length, 3);
  assert.equal(layout.oppHand.length, 4);

  // 1) Untargeted minion summon lands on open friendly summon drop slot with elevated Y apex
  const summonArc = resolveReplayActionArc('打出「残骸大炮」', me, opp, layout);
  assert.ok(summonArc);
  assert.equal(summonArc.kind, 'play');
  assert.equal(summonArc.handIndex, 2);
  assert.equal(summonArc.isSummonDrop, true);
  assert.deepEqual(summonArc.end, layout.mySummonSlot);
  assert.ok(summonArc.apex[1] > summonArc.start[1] + 1.5);

  // 2) Targeted AI best-move play resolves exact hand source -> enemy Taunt minion target
  const aiArc = resolveReplayActionArc('打出「累叠食尸鬼」解拼接骑士', me, opp, layout, 0.55);
  assert.ok(aiArc);
  assert.equal(aiArc.kind, 'play');
  assert.equal(aiArc.handIndex, 1);
  assert.equal(aiArc.oppMinionIndex, 0);
  assert.deepEqual(aiArc.end, layout.oppMinions[0]);
  assert.ok(aiArc.apex[1] > summonArc.apex[1]);

  // 3) Friendly minion attack on enemy hero
  const atkArc = resolveReplayActionArc('扛包收尸人 攻击 敌方英雄', me, opp, layout);
  assert.ok(atkArc);
  assert.equal(atkArc.kind, 'attack');
  assert.equal(atkArc.myMinionIndex, 1);
  assert.deepEqual(atkArc.end, layout.oppHero);

  // 4) Hero power targeting enemy minion
  const hpArc = resolveReplayActionArc('英雄技能 -> 饱胀水蛭', me, opp, layout);
  assert.ok(hpArc);
  assert.equal(hpArc.kind, 'power');
  assert.equal(hpArc.oppMinionIndex, 1);
  assert.deepEqual(hpArc.start, layout.myPower);

  // 5) End turn emits no spurious arrow
  assert.equal(resolveReplayActionArc('结束回合', me, opp, layout), null);
});

test('computeStepTempoScore yields positive friendly tempo when ahead on board', () => {
  const score = computeStepTempoScore({
    step_index: 3,
    ts: 100,
    turn: 5,
    phase: 'MAIN_ACTION',
    channel: 'offline_import',
    action_type: 'PLAY',
    action_text: '打出战场通灵师',
    winrate: null,
    winrate_delta: null,
    board: {
      me: {
        hero_class: 'DEATHKNIGHT',
        hero_class_zh: '死亡骑士',
        hp: 30,
        armor: 0,
        atk: 0,
        hand_count: 5,
        deck_count: 20,
        board: [{ slot: 1, card_id: 'A', name_zh: '强者', atk: 6, hp: 6, divine_shield: true }],
      },
      opponent: {
        hero_class: 'MAGE',
        hero_class_zh: '法师',
        hp: 24,
        armor: 0,
        atk: 0,
        hand_count: 3,
        deck_count: 20,
        board: [],
      },
    },
  });
  assert.ok(score.myPower > score.oppPower);
  assert.ok(score.netAdvantage > 0);
});

test('toPlayerRound and formatPlayerRound* convert Hearthstone half-turn TAG_TURN plies to continuous player rounds', () => {
  // Mulligan (turn 0 or phase MULLIGAN)
  assert.equal(toPlayerRound(0, 'MULLIGAN'), 0);
  assert.equal(toPlayerRound(1, 'MULLIGAN'), 0);
  assert.equal(formatPlayerRoundShort(0, 'MULLIGAN'), '留牌');
  assert.equal(formatPlayerRoundLong(0, 'MULLIGAN'), '起手留牌');

  // First player odd plies: T1=R1, T3=R2, T5=R3, T7=R4, T9=R5, T11=R6
  assert.equal(toPlayerRound(1), 1);
  assert.equal(toPlayerRound(3), 2);
  assert.equal(toPlayerRound(5), 3);
  assert.equal(toPlayerRound(7), 4);
  assert.equal(toPlayerRound(9), 5);
  assert.equal(toPlayerRound(11), 6);
  assert.equal(formatPlayerRoundShort(9, 'MAIN_ACTION'), '第5回合');
  assert.equal(formatPlayerRoundLong(11, 'MAIN_ACTION'), '第 6 回合');
  assert.match(formatPlayerRoundTooltip(9, 'MAIN_ACTION'), /第 5 回合.*TAG_TURN = 9/);

  // Second player even plies: T2=R1, T4=R2, T6=R3, T8=R4, T10=R5
  assert.equal(toPlayerRound(2), 1);
  assert.equal(toPlayerRound(4), 2);
  assert.equal(toPlayerRound(6), 3);
  assert.equal(toPlayerRound(8), 4);
  assert.equal(toPlayerRound(10), 5);

  // Match summary round counts
  assert.equal(toPlayerRoundCount(15), 8);
  assert.equal(toPlayerRoundCount(11), 6);
  assert.equal(toPlayerRoundCount(0), 0);
});

test('opponent-turn replay steps resolve top-down opponent slam, downward attack, hero power, end turn & settlement', () => {
  const me = {
    hero_class: 'MAGE',
    hero_class_zh: '法师',
    hp: 30,
    armor: 0,
    atk: 0,
    mana: 1,
    max_mana: 1,
    hand_count: 4,
    deck_count: 25,
    board: [
      { slot: 1, entity_id: 62, card_id: 'CORE_DRG_107', name_zh: '紫罗兰魔翼鸦', atk: 1, hp: 1, max_hp: 1 },
    ],
    hand: [],
  };
  const opp = {
    hero_class: 'DRUID',
    hero_class_zh: '德鲁伊',
    hp: 30,
    armor: 1,
    atk: 1,
    mana: 2,
    max_mana: 2,
    hand_count: 4,
    deck_count: 25,
    hero_power: { card_id: 'HERO_06bp', name_zh: '变形', cost: 2 },
    board: [],
  };

  const oppPlayStep = {
    step_index: 6,
    ts: 100,
    turn: 3,
    phase: 'OPP_ACTION',
    channel: 'opponent',
    action_type: 'OPP_PLAY_CARD',
    action_text: '对手打出「小蜘蛛」',
    winrate: null,
    winrate_delta: null,
    extra: { actor: 'opponent', card_id: 'JAIL_202', card_type: 'MINION' },
    board: { is_my_turn: false, me, opponent: opp },
  };
  const oppAfterPlayStep = {
    ...oppPlayStep,
    step_index: 7,
    action_type: 'OPP_ATTACK',
    action_text: '对手「玛法里奥·怒风」攻击 → 紫罗兰魔翼鸦',
    extra: { actor: 'opponent', card_id: 'HERO_06', card_type: 'HERO' },
    board: {
      is_my_turn: false,
      me,
      opponent: {
        ...opp,
        hand_count: 3,
        board: [{ slot: 1, entity_id: 37, card_id: 'JAIL_202', name_zh: '小蜘蛛', atk: 1, hp: 1, max_hp: 1 }],
      },
    },
  };
  const oppEndTurnStep = {
    ...oppAfterPlayStep,
    step_index: 8,
    action_type: 'OPP_END_TURN',
    action_text: '对手结束回合',
    board: {
      is_my_turn: false,
      me: { ...me, board: [] },
      opponent: oppAfterPlayStep.board.opponent,
    },
  };

  assert.equal(isOpponentStep(oppPlayStep), true);
  assert.match(formatPlayerRoundTooltip(3, 'OPP_ACTION'), /对手第 2 回合.*TAG_TURN = 3/);

  const L = computeTopDownBattlefieldLayout(me, opp);
  const slamArc = resolveTopDownCombatArc(
    oppPlayStep.action_text,
    me,
    opp,
    L,
    oppPlayStep.action_type,
    { actor: 'opponent', cardId: 'JAIL_202', cardType: 'MINION' },
  );
  assert.ok(slamArc);
  assert.equal(slamArc.actor, 'opponent');
  assert.equal(slamArc.kind, 'slam');
  assert.equal(slamArc.cardId, 'JAIL_202');
  assert.ok(slamArc.from.y < 10);
  assert.equal(slamArc.to.y, L.oppSummonSlot.y);

  const settledOppPlay = computeSettledStepBoard(oppPlayStep, oppAfterPlayStep, slamArc, L);
  assert.equal(settledOppPlay.spawnedOppIndices.has(0), true);
  assert.ok(settledOppPlay.exactSlamPoint);

  // Opponent hero attack downward into our 1/1 minion
  const L2 = computeTopDownBattlefieldLayout(oppAfterPlayStep.board.me, oppAfterPlayStep.board.opponent);
  const oppAtkArc = resolveTopDownCombatArc(
    oppAfterPlayStep.action_text,
    oppAfterPlayStep.board.me,
    oppAfterPlayStep.board.opponent,
    L2,
    oppAfterPlayStep.action_type,
    { actor: 'opponent', cardId: 'HERO_06', cardType: 'HERO' },
  );
  assert.ok(oppAtkArc);
  assert.equal(oppAtkArc.actor, 'opponent');
  assert.equal(oppAtkArc.kind, 'attack');
  assert.equal(oppAtkArc.sourceEntityKey, 'opp-hero');
  assert.equal(oppAtkArc.targetEntityKey, 'my-m-0');

  const settledOppAtk = computeSettledStepBoard(oppAfterPlayStep, oppEndTurnStep, oppAtkArc, L2);
  assert.equal(settledOppAtk.dyingMinions.length, 1);
  assert.equal(settledOppAtk.dyingMinions[0].friendly, true);
  assert.equal(settledOppAtk.dyingMinions[0].minion.name_zh, '紫罗兰魔翼鸦');

  // Opponent Hero Power & Opponent End Turn
  const oppHpArc = resolveTopDownCombatArc(
    '对手使用英雄技能「变形」',
    me,
    opp,
    L,
    'OPP_HERO_POWER',
    { actor: 'opponent', cardId: 'HERO_06bp', cardType: 'HERO_POWER' },
  );
  assert.ok(oppHpArc);
  assert.equal(oppHpArc.actor, 'opponent');
  assert.equal(oppHpArc.kind, 'power');
  assert.equal(oppHpArc.sourceEntityKey, 'opp-power');

  const oppEndArc = resolveTopDownCombatArc(
    oppEndTurnStep.action_text,
    oppEndTurnStep.board.me,
    oppEndTurnStep.board.opponent,
    L2,
    oppEndTurnStep.action_type,
    { actor: 'opponent' },
  );
  assert.ok(oppEndArc);
  assert.equal(oppEndArc.kind, 'end_turn');
  assert.equal(oppEndArc.actor, 'opponent');
});
