import React, { useRef, useState } from 'react';
import {
  Alert,
  App as AntdApp,
  Button,
  Col,
  Collapse,
  Divider,
  Empty,
  Input,
  InputNumber,
  Modal,
  Row,
  Segmented,
  Select,
  Slider,
  Space,
  Switch,
  Tag,
  Typography,
} from 'antd';
import {
  FlagBanner,
  FloppyDisk,
  Plus,
  ShieldCheck,
  Stack,
  Trash,
  Trophy,
  WarningCircle,
} from '@phosphor-icons/react';
import { api } from '../api';
import {
  HS_CLASSES,
  type AutoSurrenderConfig,
  type ConcedeConfig,
  type RankStopConfig,
  type ResidentConfig,
  type StatusSnapshot,
  type SurrenderDeckRule,
  type SurrenderLeafCondition,
} from '../types';

const { Text, Title } = Typography;

interface SurrenderPanelProps {
  status: StatusSnapshot;
  onRefreshStatus: () => Promise<void>;
}

const CONDITION_TYPES: Array<{ value: SurrenderLeafCondition['type']; label: string }> = [
  { value: 'played_or_revealed', label: '对手打出或亮出卡牌' },
  { value: 'played', label: '对手主动打出卡牌' },
  { value: 'revealed', label: '对手亮出/发现卡牌' },
  { value: 'start_of_game', label: '对战开始触发（如奇偶/王子）' },
  { value: 'turn', label: '当前回合数区间限制' },
];

export const SurrenderPanel: React.FC<SurrenderPanelProps> = ({ status, onRefreshStatus }) => {
  const { message } = AntdApp.useApp();

  // 1. AI Winrate Concede
  const [concede, setConcede] = useState<ConcedeConfig>(status.concede ?? {
    enabled: false,
    threshold: 15,
    rounds: 2,
  });
  const [savingConcede, setSavingConcede] = useState(false);

  // 2. Opponent Deck Recognition Auto-Surrender Rules
  const [rulesCfg, setRulesCfg] = useState<AutoSurrenderConfig>(() => {
    const rules = status.auto_surrender;
    return {
      enabled: Boolean(rules?.enabled),
      aliases: rules?.aliases,
      decks: Array.isArray(rules?.decks) ? rules.decks : [],
    };
  });
  const [savingRules, setSavingRules] = useState(false);
  const [cardOptions, setCardOptions] = useState<Array<{ label: string; value: string }>>([]);
  const searchTimerRef = useRef<number | null>(null);

  // 3. Rank Stop & Resident Watchdog
  const [rankStop, setRankStop] = useState<RankStopConfig>(status.rank_stop ?? {
    enabled: false,
    mode: 'legend',
    action: 'stop',
    legend_number: 1000,
  });
  const [savingRank, setSavingRank] = useState(false);

  const [resident, setResident] = useState<Partial<ResidentConfig>>(status.resident ?? {
    enabled: false,
    stale_in_game_seconds: 180,
    warn_seconds: 90,
    max_restarts: 5,
  });
  const [savingResident, setSavingResident] = useState(false);

  const handleSaveConcede = async () => {
    setSavingConcede(true);
    try {
      const res = await api.saveConcede(concede);
      if (!res.ok) {
        message.error(res.error || '保存胜率早停阈值失败');
      } else {
        message.success(res.message || 'AI 胜率早停阈值已保存并立即生效');
        await onRefreshStatus();
      }
    } catch (err) {
      message.error(err instanceof Error ? err.message : '保存异常');
    } finally {
      setSavingConcede(false);
    }
  };

  const handleCardSearch = (q: string) => {
    if (searchTimerRef.current) window.clearTimeout(searchTimerRef.current);
    if (!q.trim()) return;
    searchTimerRef.current = window.setTimeout(async () => {
      try {
        const hits = await api.searchCards(q);
        setCardOptions(
          hits.map((c) => ({
            value: c.name,
            label: c.cost != null ? `${c.name} (${c.cost}费 · ${c.id})` : `${c.name} (${c.id})`,
          }))
        );
      } catch {
        // ignore transient search error
      }
    }, 200);
  };

  const addDeckRule = () => {
    const next: SurrenderDeckRule = {
      name: `针对规则 #${rulesCfg.decks.length + 1}`,
      classes: [],
      when: {
        all: [{ type: 'played_or_revealed', card: [] }],
      },
    };
    setRulesCfg((prev) => ({ ...prev, decks: [...prev.decks, next] }));
  };

  const updateDeckRule = (idx: number, updater: (r: SurrenderDeckRule) => SurrenderDeckRule) => {
    setRulesCfg((prev) => ({
      ...prev,
      decks: prev.decks.map((d, i) => (i === idx ? updater(d) : d)),
    }));
  };

  const removeDeckRule = (idx: number) => {
    setRulesCfg((prev) => ({
      ...prev,
      decks: prev.decks.filter((_, i) => i !== idx),
    }));
  };

  const submitSurrenderRules = async (confirmNow = false) => {
    setSavingRules(true);
    try {
      const res = await api.saveSurrenderRules(rulesCfg, confirmNow);
      if (res.needs_confirm) {
        Modal.confirm({
          title: '当前对局已命中此终止规则',
          content: res.error || '保存后当前对局将立即触发结束流程，是否确认保存？',
          okText: '确认保存并生效',
          okButtonProps: { danger: true },
          cancelText: '取消',
          onOk: () => submitSurrenderRules(true),
        });
        return;
      }
      if (!res.ok) {
        const detail = (res.errors || []).map((e) => e.message).filter(Boolean).join('；');
        message.error(detail ? `${res.error}：${detail}` : res.error || '保存失败');
      } else {
        message.success(res.message || '对手卡组识别终止规则已保存');
        await onRefreshStatus();
      }
    } catch (err) {
      message.error(err instanceof Error ? err.message : '保存异常');
    } finally {
      setSavingRules(false);
    }
  };

  const handleSaveRankStop = async () => {
    setSavingRank(true);
    try {
      const res = await api.saveRankStop(rankStop);
      if (!res.ok) {
        message.error(res.error || '保存段位目标失败');
      } else {
        message.success(res.message || '段位目标配置已保存');
        await onRefreshStatus();
      }
    } catch (err) {
      message.error(err instanceof Error ? err.message : '保存异常');
    } finally {
      setSavingRank(false);
    }
  };

  const handleSaveResident = async () => {
    setSavingResident(true);
    try {
      const res = await api.saveResident({
        enabled: Boolean(resident.enabled),
        stale_in_game_seconds: resident.stale_in_game_seconds,
        warn_seconds: resident.warn_seconds,
        max_restarts: resident.max_restarts,
      });
      if (!res.ok) {
        message.error(res.error || '保存看门狗守护失败');
      } else {
        message.success(res.message || '守护配置已保存');
        await onRefreshStatus();
      }
    } catch (err) {
      message.error(err instanceof Error ? err.message : '保存异常');
    } finally {
      setSavingResident(false);
    }
  };

  const detect = status?.concede_detect;

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 18 }}>
      <Row gutter={[18, 18]}>
        {/* Left: AI Winrate Auto-Concede */}
        <Col xs={24} lg={12}>
          <div className="hs-bezel" style={{ height: '100%' }}>
            <div className="hs-bezel-inner">
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                <div>
                  <div className="hs-eyebrow">
                    <FlagBanner size={14} weight="bold" />
                    <span>AI 胜率早停（Early Stopping）</span>
                  </div>
                  <Title level={5} style={{ margin: '4px 0 0' }}>
                    低胜率阈值早停当前对局
                  </Title>
                </div>
                <Switch
                  checked={concede.enabled}
                  onChange={(v) => setConcede((p) => ({ ...p, enabled: v }))}
                  checkedChildren="开启"
                  unCheckedChildren="关闭"
                />
              </div>

              <Text type="secondary" style={{ display: 'block', marginTop: 8, fontSize: 13 }}>
                当实盘评测中模型估值胜率连续 N 个回合低于设定阈值（已失去有效采样与胜负悬念）时，提前结束本局并自动归档错题轨迹，提升单位时间有效评测样本密度。
              </Text>

              <div style={{ marginTop: 20 }}>
                <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: 6 }}>
                  <Text strong>低胜率阈值 (%)</Text>
                  <InputNumber
                    size="small"
                    min={1}
                    max={99}
                    value={concede.threshold}
                    onChange={(v) => setConcede((p) => ({ ...p, threshold: Number(v ?? 15) }))}
                    addonAfter="%"
                    style={{ width: 96 }}
                  />
                </div>
                <Slider
                  min={1}
                  max={60}
                  value={concede.threshold}
                  onChange={(v) => setConcede((p) => ({ ...p, threshold: v }))}
                  marks={{ 5: '5%', 15: '15% 推荐', 30: '30%', 45: '45%' }}
                />
              </div>

              <div
                style={{
                  marginTop: 22,
                  display: 'flex',
                  justifyContent: 'space-between',
                  alignItems: 'center',
                }}
              >
                <div>
                  <Text strong>连续低胜率回合数</Text>
                  <div style={{ fontSize: 12, color: 'var(--hs-text-muted)' }}>
                    建议设为 2 回合，防止单回合偶发场面波动误判早停
                  </div>
                </div>
                <InputNumber
                  min={1}
                  max={15}
                  value={concede.rounds}
                  onChange={(v) => setConcede((p) => ({ ...p, rounds: Number(v ?? 2) }))}
                  addonAfter="回合"
                  style={{ width: 110 }}
                />
              </div>

              {detect && (
                <div
                  style={{
                    marginTop: 18,
                    padding: '10px 14px',
                    borderRadius: 10,
                    background: 'var(--hs-card-elevated)',
                    border: '1px solid var(--hs-shell-ring)',
                    fontSize: 12.5,
                    display: 'flex',
                    justifyContent: 'space-between',
                  }}
                >
                  <span>
                    实时监测胜率：<strong>{detect.rate != null ? `${detect.rate.toFixed(1)}%` : '--'}</strong>
                  </span>
                  <span>
                    连续低胜率计数：<strong>{detect.streak} / {concede.rounds}</strong>
                  </span>
                </div>
              )}

              <div style={{ marginTop: 18, display: 'flex', justifyContent: 'flex-end' }}>
                <Button
                  type="primary"
                  loading={savingConcede}
                  icon={<FloppyDisk size={16} />}
                  onClick={handleSaveConcede}
                >
                  保存早停阈值配置
                </Button>
              </div>
            </div>
          </div>
        </Col>

        {/* Right: Watchdog & Boundary Stop */}
        <Col xs={24} lg={12}>
          <div className="hs-bezel" style={{ height: '100%' }}>
            <div className="hs-bezel-inner">
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                <div>
                  <div className="hs-eyebrow">
                    <ShieldCheck size={14} weight="bold" />
                    <span>进程守护与测试环境边界</span>
                  </div>
                  <Title level={5} style={{ margin: '4px 0 0' }}>
                    异常恢复看门狗 & 测试边界停机
                  </Title>
                </div>
                <Switch
                  checked={Boolean(resident.enabled)}
                  onChange={(v) => setResident((p) => ({ ...p, enabled: v }))}
                  checkedChildren="守护中"
                  unCheckedChildren="关闭"
                />
              </div>

              <Text type="secondary" style={{ display: 'block', marginTop: 8, fontSize: 12.5 }}>
                客户端无响应或日志长时间停滞时触发异常自愈恢复，避免长时间采样批次中途卡死。
              </Text>

              <Row gutter={12} style={{ marginTop: 12 }}>
                <Col span={12}>
                  <Text type="secondary" style={{ fontSize: 12 }}>
                    局内无响应判定秒数
                  </Text>
                  <InputNumber
                    style={{ width: '100%', marginTop: 4 }}
                    min={60}
                    max={900}
                    value={resident.stale_in_game_seconds ?? 180}
                    onChange={(v) =>
                      setResident((p) => ({ ...p, stale_in_game_seconds: Number(v ?? 180) }))
                    }
                    addonAfter="秒"
                  />
                </Col>
                <Col span={12}>
                  <Text type="secondary" style={{ fontSize: 12 }}>
                    最大连续自愈重启次数
                  </Text>
                  <InputNumber
                    style={{ width: '100%', marginTop: 4 }}
                    min={1}
                    max={30}
                    value={resident.max_restarts ?? 5}
                    onChange={(v) => setResident((p) => ({ ...p, max_restarts: Number(v ?? 5) }))}
                    addonAfter="次"
                  />
                </Col>
              </Row>

              <div style={{ marginTop: 12, display: 'flex', justifyContent: 'flex-end' }}>
                <Button size="small" type="primary" ghost loading={savingResident} onClick={handleSaveResident}>
                  保存看门狗配置
                </Button>
              </div>

              <Divider style={{ margin: '14px 0' }} />

              <Collapse
                ghost
                size="small"
                defaultActiveKey={rankStop.enabled ? ['boundary'] : []}
                items={[
                  {
                    key: 'boundary',
                    label: (
                      <Space size={8}>
                        <Trophy size={14} weight="duotone" style={{ color: 'var(--hs-text-secondary)' }} />
                        <Text strong style={{ fontSize: 12.5 }}>
                          测试环境边界停机（上游兼容选项）
                        </Text>
                        {rankStop.enabled && (
                          <Tag bordered={false} color="processing" style={{ margin: 0, fontSize: 11 }}>
                            已启用
                          </Tag>
                        )}
                      </Space>
                    ),
                    children: (
                      <div>
                        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                          <Text type="secondary" style={{ fontSize: 12 }}>
                            当对局测试分段达到设定边界时自动结束本批采样，便于保持对照组环境一致。
                          </Text>
                          <Switch
                            size="small"
                            checked={rankStop.enabled}
                            onChange={(v) => setRankStop((p) => ({ ...p, enabled: v }))}
                            checkedChildren="启用"
                            unCheckedChildren="关闭"
                          />
                        </div>

                        <Row gutter={[12, 12]} style={{ marginTop: 12 }}>
                          <Col span={12}>
                            <Text type="secondary" style={{ fontSize: 12 }}>
                              边界触发策略
                            </Text>
                            <Select
                              style={{ width: '100%', marginTop: 4 }}
                              value={rankStop.action}
                              onChange={(v) => setRankStop((p) => ({ ...p, action: v }))}
                              options={[
                                { value: 'stop', label: '触达分段边界后停止采样' },
                                { value: 'keep', label: '保持同分段对照组环境' },
                              ]}
                            />
                          </Col>
                          <Col span={12}>
                            <Text type="secondary" style={{ fontSize: 12 }}>
                              分段边界类型
                            </Text>
                            <Select
                              style={{ width: '100%', marginTop: 4 }}
                              value={rankStop.mode}
                              onChange={(v) => setRankStop((p) => ({ ...p, mode: v }))}
                              options={[
                                { value: 'legend', label: '传说分段边界停机' },
                                { value: 'legend_number', label: '指定分段区间阈值' },
                              ]}
                            />
                          </Col>
                        </Row>

                        {(rankStop.mode === 'legend_number' || rankStop.action === 'keep') && (
                          <div
                            style={{
                              marginTop: 12,
                              display: 'flex',
                              justifyContent: 'space-between',
                              alignItems: 'center',
                            }}
                          >
                            <Text>边界区间阈值</Text>
                            <InputNumber
                              min={1}
                              max={100000}
                              value={rankStop.legend_number}
                              onChange={(v) =>
                                setRankStop((p) => ({ ...p, legend_number: Number(v ?? 1000) }))
                              }
                              addonBefore="阈值"
                              style={{ width: 150 }}
                            />
                          </div>
                        )}

                        <div style={{ marginTop: 12, display: 'flex', justifyContent: 'flex-end' }}>
                          <Button
                            size="small"
                            type="primary"
                            ghost
                            loading={savingRank}
                            onClick={handleSaveRankStop}
                          >
                            保存边界条件
                          </Button>
                        </div>
                      </div>
                    ),
                  },
                ]}
              />
            </div>
          </div>
        </Col>
      </Row>

      {/* Bottom Full-Width: Opponent Deck Recognition Auto-Surrender Builder */}
      <div className="hs-bezel">
        <div className="hs-bezel-inner">
          <div
            style={{
              display: 'flex',
              flexWrap: 'wrap',
              justifyContent: 'space-between',
              alignItems: 'center',
              gap: 12,
            }}
          >
            <div>
              <div className="hs-eyebrow">
                <Stack size={14} weight="bold" />
                <span>评测样本过滤规则（支持运行中热更新）</span>
              </div>
              <Title level={5} style={{ margin: '4px 0 0' }}>
                识别到非目标测试对局（指定职业或标志性单卡）时提前跳过采样
              </Title>
            </div>

            <Space size={12}>
              <Switch
                checked={rulesCfg.enabled}
                onChange={(v) => setRulesCfg((p) => ({ ...p, enabled: v }))}
                checkedChildren="规则已启用"
                unCheckedChildren="规则已关闭"
              />
              <Button icon={<Plus size={15} />} onClick={addDeckRule}>
                新增卡组规则
              </Button>
              <Button
                type="primary"
                loading={savingRules}
                icon={<FloppyDisk size={16} />}
                onClick={() => submitSurrenderRules(false)}
              >
                保存全部规则
              </Button>
            </Space>
          </div>

          {status?.surrenders?.hit && (
            <Alert
              type="warning"
              showIcon
              icon={<WarningCircle size={18} />}
              style={{ marginTop: 12, borderRadius: 10 }}
              message={`本局已命中终止规则：${status.surrenders.hit}`}
            />
          )}

          {rulesCfg.decks.length === 0 ? (
            <div style={{ padding: '28px 0' }}>
              <Empty
                image={Empty.PRESENTED_IMAGE_SIMPLE}
                description="暂未添加对手卡组识别规则，点击右上角「新增卡组规则」按对手职业 + 关键卡牌配置"
              />
            </div>
          ) : (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 14, marginTop: 16 }}>
              {rulesCfg.decks.map((rule, rIdx) => {
                const logicMode: 'all' | 'any' = rule.when.any ? 'any' : 'all';
                const conditions: SurrenderLeafCondition[] =
                  (logicMode === 'any' ? rule.when.any : rule.when.all) || [];

                const setConditions = (
                  nextMode: 'all' | 'any',
                  nextConds: SurrenderLeafCondition[]
                ) => {
                  updateDeckRule(rIdx, (old) => ({
                    ...old,
                    when: nextMode === 'any' ? { any: nextConds } : { all: nextConds },
                  }));
                };

                return (
                  <div
                    key={rIdx}
                    style={{
                      padding: 16,
                      borderRadius: 14,
                      background: 'var(--hs-card-elevated)',
                      border: '1px solid var(--hs-shell-ring)',
                    }}
                  >
                    <div
                      style={{
                        display: 'flex',
                        flexWrap: 'wrap',
                        gap: 10,
                        justifyContent: 'space-between',
                        alignItems: 'center',
                      }}
                    >
                      <Space size={10} wrap style={{ flex: 1 }}>
                        <Tag color="blue" bordered={false} style={{ margin: 0, fontWeight: 700 }}>
                          规则 #{rIdx + 1}
                        </Tag>
                        <Input
                          placeholder="规则名称（如：特定防守套牌）"
                          value={rule.name}
                          onChange={(e) =>
                            updateDeckRule(rIdx, (old) => ({ ...old, name: e.target.value }))
                          }
                          style={{ width: 200 }}
                        />
                        <Select
                          mode="multiple"
                          allowClear
                          placeholder="限定对手职业（留空代表任意职业）"
                          value={rule.classes || []}
                          onChange={(vals) =>
                            updateDeckRule(rIdx, (old) => ({ ...old, classes: vals }))
                          }
                          style={{ minWidth: 260 }}
                          options={HS_CLASSES.map((c) => ({
                            value: c.code,
                            label: `${c.name} (${c.code})`,
                          }))}
                        />
                        <Segmented
                          size="small"
                          value={logicMode}
                          onChange={(val) => setConditions(val as 'all' | 'any', conditions)}
                          options={[
                            { label: '满足全部条件 (ALL)', value: 'all' },
                            { label: '满足任一条件 (ANY)', value: 'any' },
                          ]}
                        />
                      </Space>

                      <Button
                        danger
                        type="text"
                        icon={<Trash size={16} />}
                        onClick={() => removeDeckRule(rIdx)}
                      >
                        删除
                      </Button>
                    </div>

                    {/* Conditions List */}
                    <div style={{ display: 'flex', flexDirection: 'column', gap: 8, marginTop: 12 }}>
                      {conditions.map((cond, cIdx) => (
                        <div
                          key={cIdx}
                          style={{
                            display: 'flex',
                            flexWrap: 'wrap',
                            gap: 8,
                            alignItems: 'center',
                          }}
                        >
                          <Select
                            value={cond.type}
                            style={{ width: 220 }}
                            options={CONDITION_TYPES}
                            onChange={(nextType) => {
                              const next = conditions.map((c, i) =>
                                i === cIdx
                                  ? nextType === 'turn'
                                    ? { type: 'turn' as const, min: 1, max: 6 }
                                    : { type: nextType, card: c.card || [] }
                                  : c
                              );
                              setConditions(logicMode, next);
                            }}
                          />

                          {cond.type === 'turn' ? (
                            <Space size={6}>
                              <InputNumber
                                min={1}
                                max={50}
                                value={cond.min ?? 1}
                                addonBefore="第"
                                onChange={(v) => {
                                  const next = conditions.map((c, i) =>
                                    i === cIdx ? { ...c, min: Number(v ?? 1) } : c
                                  );
                                  setConditions(logicMode, next);
                                }}
                              />
                              <span>至</span>
                              <InputNumber
                                min={1}
                                max={50}
                                value={cond.max ?? 10}
                                addonAfter="回合内"
                                onChange={(v) => {
                                  const next = conditions.map((c, i) =>
                                    i === cIdx ? { ...c, max: Number(v ?? 10) } : c
                                  );
                                  setConditions(logicMode, next);
                                }}
                              />
                            </Space>
                          ) : (
                            <Select
                              mode="tags"
                              showSearch
                              style={{ flex: 1, minWidth: 280 }}
                              placeholder="输入中文卡名即时检索（支持选多张同组或回车输入）"
                              value={cond.card || []}
                              onSearch={handleCardSearch}
                              filterOption={false}
                              options={cardOptions}
                              onChange={(cards) => {
                                const next = conditions.map((c, i) =>
                                  i === cIdx ? { ...c, card: cards } : c
                                );
                                setConditions(logicMode, next);
                              }}
                            />
                          )}

                          {conditions.length > 1 && (
                            <Button
                              size="small"
                              type="text"
                              danger
                              icon={<Trash size={14} />}
                              onClick={() => {
                                const next = conditions.filter((_, i) => i !== cIdx);
                                setConditions(logicMode, next);
                              }}
                            />
                          )}
                        </div>
                      ))}

                      <div>
                        <Button
                          size="small"
                          type="dashed"
                          icon={<Plus size={13} />}
                          onClick={() =>
                            setConditions(logicMode, [
                              ...conditions,
                              { type: 'played_or_revealed', card: [] },
                            ])
                          }
                        >
                          添加子条件
                        </Button>
                      </div>
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </div>
      </div>
    </div>
  );
};
