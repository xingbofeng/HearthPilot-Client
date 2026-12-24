import React, { useState } from 'react';
import {
  App as AntdApp,
  Button,
  Col,
  Collapse,
  Divider,
  InputNumber,
  Row,
  Segmented,
  Slider,
  Space,
  Switch,
  Tag,
  Typography,
} from 'antd';
import {
  ClockCounterClockwise,
  CursorClick,
  FloppyDisk,
  HandPointing,
  Sliders,
  Sparkle,
} from '@phosphor-icons/react';
import { api, detectHostPlatform } from '../api';
import type { DelaysConfig, HumanLikeConfig, StatusSnapshot } from '../types';

const { Text, Title } = Typography;

interface HumanizationPanelProps {
  status: StatusSnapshot;
  onRefreshStatus: () => Promise<void>;
}

const PRESET_PROFILES: Record<
  HumanLikeConfig['preset'],
  Partial<HumanLikeConfig> & { desc: string }
> = {
  fast: {
    desc: '紧凑同步：短间隔平滑插值与步间等待，兼顾响应效率与画面同步稳定',
    post_delay_min: 0.25,
    post_delay_max: 0.65,
    hover_min: 0.3,
    hover_max: 0.8,
    minion_hover_min: 0.25,
    minion_hover_max: 0.65,
    drag_ratio: 1.0,
  },
  balanced: {
    desc: '均衡节拍（推荐）：平滑插值移动、步间同步间隔与标准缓冲（默认关闭非必要微交互）',
    post_delay_min: 0.45,
    post_delay_max: 1.25,
    hover_min: 0.5,
    hover_max: 1.4,
    minion_hover_min: 0.4,
    minion_hover_max: 1.1,
    drag_ratio: 1.0,
  },
  casual: {
    desc: '宽松观察：更充裕的步间间隔缓冲，便于开发者实时观察模型推理链路与盘面变化',
    post_delay_min: 0.9,
    post_delay_max: 2.2,
    hover_min: 0.9,
    hover_max: 2.3,
    minion_hover_min: 0.7,
    minion_hover_max: 1.8,
    drag_ratio: 1.0,
  },
};

export const HumanizationPanel: React.FC<HumanizationPanelProps> = ({
  status,
  onRefreshStatus,
}) => {
  const { message } = AntdApp.useApp();

  const [human, setHuman] = useState<HumanLikeConfig>(status.human_like ?? {
    enabled: false,
    preset: 'balanced',
    start_emote_enabled: true,
    lethal_emote_enabled: false,
    hand_hover_enabled: true,
    minion_hover_enabled: true,
    board_click_enabled: false,
    think_hand_hover_enabled: true,
    fakeout_enabled: false,
    reset_mouse_to_corner: false,
    post_delay_min: 0.45,
    post_delay_max: 1.25,
    hover_min: 0.5,
    hover_max: 1.4,
    minion_hover_min: 0.4,
    minion_hover_max: 1.1,
    drag_ratio: 1.0,
  });
  const [savingHuman, setSavingHuman] = useState(false);

  const [delays, setDelays] = useState<DelaysConfig>(status.delays ?? {
    mulligan_ready_delay_seconds: 18.0,
    mulligan_post_ocr_delay_seconds: 1.0,
    mulligan_retry_delay_seconds: 5.0,
    post_action_delay_seconds: 0.25,
    draw_extra_delay_per_card_seconds: 0.2,
    discover_target_delay_seconds: 0.3,
  });
  const [savingDelays, setSavingDelays] = useState(false);

  const applyPreset = (preset: HumanLikeConfig['preset']) => {
    const p = PRESET_PROFILES[preset];
    setHuman((old) => ({
      ...old,
      preset,
      post_delay_min: p.post_delay_min ?? old.post_delay_min,
      post_delay_max: p.post_delay_max ?? old.post_delay_max,
      hover_min: p.hover_min ?? old.hover_min,
      hover_max: p.hover_max ?? old.hover_max,
      minion_hover_min: p.minion_hover_min ?? old.minion_hover_min,
      minion_hover_max: p.minion_hover_max ?? old.minion_hover_max,
      drag_ratio: p.drag_ratio ?? old.drag_ratio,
    }));
  };

  const handleSaveHuman = async () => {
    setSavingHuman(true);
    try {
      const res = await api.saveHumanLike(human);
      if (!res.ok) {
        message.error(res.error || '保存步间节拍配置失败');
      } else {
        message.success(res.message || '平滑插值与步间节拍配置已保存并热生效');
        await onRefreshStatus();
      }
    } catch (err) {
      message.error(err instanceof Error ? err.message : '保存异常');
    } finally {
      setSavingHuman(false);
    }
  };

  const handleSaveDelays = async () => {
    setSavingDelays(true);
    try {
      const res = await api.saveDelays(delays);
      if (!res.ok) {
        message.error(res.error || '保存等待时间失败');
      } else {
        message.success(res.message || '动画与动作等待时间已更新');
        await onRefreshStatus();
      }
    } catch (err) {
      message.error(err instanceof Error ? err.message : '保存异常');
    } finally {
      setSavingDelays(false);
    }
  };

  const handleResetRecommendedDelays = () => {
    setDelays({
      mulligan_ready_delay_seconds: 18.0,
      mulligan_post_ocr_delay_seconds: 1.0,
      mulligan_retry_delay_seconds: 5.0,
      post_action_delay_seconds: 0.25,
      draw_extra_delay_per_card_seconds: 0.2,
      discover_target_delay_seconds: 0.3,
    });
    message.info('已填入推荐动画等待时间，点击「保存等待时间」生效');
  };

  return (
    <Row gutter={[18, 18]}>
      {/* Left (Primary): Fine-Grained Animation & UI Sync Delays */}
      <Col xs={24} lg={11}>
        <div className="hs-bezel" style={{ height: '100%' }}>
          <div className="hs-bezel-inner" style={{ display: 'flex', flexDirection: 'column', justifyContent: 'space-between' }}>
            <div>
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                <div>
                  <div className="hs-eyebrow">
                    <Sliders size={14} weight="bold" />
                    <span>客户端动画同步与保护延时（秒）</span>
                  </div>
                  <Title level={5} style={{ margin: '4px 0 0' }}>
                    炉石客户端动画缓冲与换牌延时
                  </Title>
                </div>
                <Button
                  size="small"
                  icon={<ClockCounterClockwise size={14} />}
                  onClick={handleResetRecommendedDelays}
                >
                  恢复推荐值
                </Button>
              </div>

              <Text type="secondary" style={{ display: 'block', marginTop: 8, fontSize: 12.5 }}>
                针对炉石抽牌浮空动画、多选特殊机制弹窗（发现、古神、拼装、回溯、抉择、星舰）展开及起手换牌结算设定的保护延时，防止动画未结束导致画面采样或坐标偏移，支持运行中热更新。
              </Text>

              <div style={{ display: 'flex', flexDirection: 'column', gap: 16, marginTop: 20 }}>
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                  <div>
                    <Text strong>单步动作后基础缓冲</Text>
                    <div style={{ fontSize: 12, color: 'var(--hs-text-muted)' }}>
                      每次出牌/攻击后等待结算动画的时间
                    </div>
                  </div>
                  <InputNumber
                    step={0.05}
                    min={0.1}
                    max={4}
                    value={delays.post_action_delay_seconds}
                    onChange={(v) =>
                      setDelays((p) => ({ ...p, post_action_delay_seconds: Number(v ?? 0.35) }))
                    }
                    addonAfter="秒"
                    style={{ width: 115 }}
                  />
                </div>

                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                  <div>
                    <Text strong>抽牌入库附加等待（每张）</Text>
                    <div style={{ fontSize: 12, color: 'var(--hs-text-muted)' }}>
                      防止新抽到手牌尚在右侧浮空预览时位置偏移
                    </div>
                  </div>
                  <InputNumber
                    step={0.05}
                    min={0.15}
                    max={3}
                    value={delays.draw_extra_delay_per_card_seconds}
                    onChange={(v) =>
                      setDelays((p) => ({
                        ...p,
                        draw_extra_delay_per_card_seconds: Number(v ?? 0.45),
                      }))
                    }
                    addonAfter="秒"
                    style={{ width: 115 }}
                  />
                </div>

                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                  <div>
                    <Text strong>发现 / 古神 / 拼装 / 回溯 / 抉择弹窗展开等待</Text>
                    <div style={{ fontSize: 12, color: 'var(--hs-text-muted)' }}>
                      覆盖发现、古神技能、拼装、回溯时间线、抉择及星舰面板展开缓冲
                    </div>
                  </div>
                  <InputNumber
                    step={0.05}
                    min={0.2}
                    max={3}
                    value={delays.discover_target_delay_seconds}
                    onChange={(v) =>
                      setDelays((p) => ({ ...p, discover_target_delay_seconds: Number(v ?? 0.55) }))
                    }
                    addonAfter="秒"
                    style={{ width: 115 }}
                  />
                </div>

                <Divider style={{ margin: '4px 0' }} />

                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                  <div>
                    <Text strong>起手换牌面板就绪延时</Text>
                    <div style={{ fontSize: 12, color: 'var(--hs-text-muted)' }}>
                      进入换牌阶段等待起始手牌飞入屏幕中央
                    </div>
                  </div>
                  <InputNumber
                    step={0.5}
                    min={0.5}
                    max={60}
                    value={delays.mulligan_ready_delay_seconds}
                    onChange={(v) =>
                      setDelays((p) => ({
                        ...p,
                        mulligan_ready_delay_seconds: Number(v ?? 18.0),
                      }))
                    }
                    addonAfter="秒"
                    style={{ width: 115 }}
                  />
                </div>

                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                  <div>
                    <Text strong>换牌勾选后确认延迟</Text>
                    <div style={{ fontSize: 12, color: 'var(--hs-text-muted)' }}>
                      替换卡牌与按下「确认」按钮之间的同步间隔
                    </div>
                  </div>
                  <InputNumber
                    step={0.05}
                    min={0.1}
                    max={3}
                    value={delays.mulligan_post_ocr_delay_seconds}
                    onChange={(v) =>
                      setDelays((p) => ({
                        ...p,
                        mulligan_post_ocr_delay_seconds: Number(v ?? 0.4),
                      }))
                    }
                    addonAfter="秒"
                    style={{ width: 115 }}
                  />
                </div>
              </div>
            </div>

            <div style={{ marginTop: 24, display: 'flex', justifyContent: 'flex-end' }}>
              <Button
                type="primary"
                loading={savingDelays}
                icon={<FloppyDisk size={16} />}
                onClick={handleSaveDelays}
              >
                保存等待时间
              </Button>
            </div>
          </div>
        </div>
      </Col>

      {/* Right (Secondary): Upstream Adapter Pacing & Smooth Trajectory */}
      <Col xs={24} lg={13}>
        <div className="hs-bezel" style={{ height: '100%' }}>
          <div className="hs-bezel-inner">
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
              <div>
                <div className="hs-eyebrow">
                  <HandPointing size={14} weight="bold" />
                  <span>
                    {detectHostPlatform() === 'win32'
                      ? '上游适配层指针插值与步间节拍（Win32 贝塞尔曲线）'
                      : '上游适配层指针插值与步间节拍（macOS Quartz 贝塞尔曲线）'}
                  </span>
                </div>
                <Title level={5} style={{ margin: '4px 0 0' }}>
                  指针平滑插值与步间同步节拍（默认关闭冗余交互）
                </Title>
              </div>
              <Switch
                checked={human.enabled}
                onChange={(v) => setHuman((p) => ({ ...p, enabled: v }))}
                checkedChildren="平滑节拍"
                unCheckedChildren="快速直驱"
              />
            </div>

            <div style={{ marginTop: 18 }}>
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                <Text strong>步间节拍预设</Text>
                <Segmented
                  value={human.preset}
                  onChange={(v) => applyPreset(v as HumanLikeConfig['preset'])}
                  options={[
                    { label: '紧凑同步 (Fast)', value: 'fast' },
                    { label: '均衡推荐 (Balanced)', value: 'balanced' },
                    { label: '宽松观察 (Casual)', value: 'casual' },
                  ]}
                />
              </div>
              <div
                style={{
                  marginTop: 8,
                  fontSize: 12.5,
                  color: 'var(--hs-text-secondary)',
                  padding: '8px 12px',
                  borderRadius: 10,
                  background: 'var(--hs-card-elevated)',
                }}
              >
                <Sparkle size={13} weight="fill" style={{ color: 'var(--hs-accent)', marginRight: 6 }} />
                {PRESET_PROFILES[human.preset]?.desc}
              </div>
            </div>

            <Divider style={{ margin: '16px 0' }} />

            <Row gutter={[18, 14]}>
              <Col xs={24} sm={12}>
                <Text style={{ fontSize: 13 }} strong>
                  步间同步间隔区间（秒）
                </Text>
                <div style={{ display: 'flex', gap: 8, alignItems: 'center', marginTop: 6 }}>
                  <InputNumber
                    step={0.05}
                    min={0}
                    max={5}
                    value={human.post_delay_min}
                    onChange={(v) => setHuman((p) => ({ ...p, post_delay_min: Number(v ?? 0.3) }))}
                    style={{ flex: 1 }}
                  />
                  <span>~</span>
                  <InputNumber
                    step={0.05}
                    min={0.1}
                    max={8}
                    value={human.post_delay_max}
                    onChange={(v) => setHuman((p) => ({ ...p, post_delay_max: Number(v ?? 1.2) }))}
                    style={{ flex: 1 }}
                  />
                </div>
              </Col>

              <Col xs={24} sm={12}>
                <Text style={{ fontSize: 13 }} strong>
                  手牌区停留缓冲（秒）
                </Text>
                <div style={{ display: 'flex', gap: 8, alignItems: 'center', marginTop: 6 }}>
                  <InputNumber
                    step={0.05}
                    min={0.1}
                    max={5}
                    value={human.hover_min}
                    onChange={(v) => setHuman((p) => ({ ...p, hover_min: Number(v ?? 0.4) }))}
                    style={{ flex: 1 }}
                  />
                  <span>~</span>
                  <InputNumber
                    step={0.05}
                    min={0.2}
                    max={8}
                    value={human.hover_max}
                    onChange={(v) => setHuman((p) => ({ ...p, hover_max: Number(v ?? 1.4) }))}
                    style={{ flex: 1 }}
                  />
                </div>
              </Col>

              <Col span={24}>
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                  <Space size={6}>
                    <CursorClick size={15} />
                    <Text style={{ fontSize: 13 }} strong>
                      平滑拖拽出牌比例（macOS 推荐保持 100% 以防手牌放大预览遮挡棋盘）
                    </Text>
                  </Space>
                  <Tag color="blue" bordered={false}>
                    {Math.round((human.drag_ratio ?? 1) * 100)}%
                  </Tag>
                </div>
                <Slider
                  min={0.5}
                  max={1}
                  step={0.05}
                  value={human.drag_ratio ?? 1}
                  onChange={(v) => setHuman((p) => ({ ...p, drag_ratio: v }))}
                />
              </Col>
            </Row>

            <Divider style={{ margin: '12px 0' }} />

            <Collapse
              ghost
              size="small"
              items={[
                {
                  key: 'upstream_compat',
                  label: (
                    <Text strong style={{ fontSize: 12.5 }}>
                      上游适配层兼容交互开关（非必需项，默认保持精简）
                    </Text>
                  ),
                  children: (
                    <Row gutter={[16, 14]}>
                      <Col xs={24} sm={12}>
                        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                          <div>
                            <Text strong>回合初手牌区指针扫描</Text>
                            <div style={{ fontSize: 11.5, color: 'var(--hs-text-muted)' }}>
                              回合初沿手牌区域平滑移动指针（上游保留选项）
                            </div>
                          </div>
                          <Switch
                            size="small"
                            checked={human.think_hand_hover_enabled}
                            onChange={(v) =>
                              setHuman((p) => ({ ...p, think_hand_hover_enabled: v, hand_hover_enabled: v }))
                            }
                          />
                        </div>
                      </Col>

                      <Col xs={24} sm={12}>
                        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                          <div>
                            <Text strong>新随从位置短暂停留</Text>
                            <div style={{ fontSize: 11.5, color: 'var(--hs-text-muted)' }}>
                              对手回合新随从出现时短暂悬停观察
                            </div>
                          </div>
                          <Switch
                            size="small"
                            checked={human.minion_hover_enabled}
                            onChange={(v) => setHuman((p) => ({ ...p, minion_hover_enabled: v }))}
                          />
                        </div>
                      </Col>

                      <Col xs={24} sm={12}>
                        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                          <div>
                            <Text strong>等待回合边界测试点击</Text>
                            <div style={{ fontSize: 11.5, color: 'var(--hs-text-muted)' }}>
                              默认关闭；上游开源适配层保留选项
                            </div>
                          </div>
                          <Switch
                            size="small"
                            checked={human.board_click_enabled}
                            onChange={(v) => setHuman((p) => ({ ...p, board_click_enabled: v }))}
                          />
                        </div>
                      </Col>

                      <Col xs={24} sm={12}>
                        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                          <div>
                            <Text strong>开局交互标记（上游保留）</Text>
                            <div style={{ fontSize: 11.5, color: 'var(--hs-text-muted)' }}>
                              每局首回合触发一次默认开局交互
                            </div>
                          </div>
                          <Switch
                            size="small"
                            checked={human.start_emote_enabled ?? true}
                            onChange={(v) => setHuman((p) => ({ ...p, start_emote_enabled: v }))}
                          />
                        </div>
                      </Col>

                      <Col xs={24} sm={12}>
                        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                          <div>
                            <Text strong>终局交互标记（上游保留）</Text>
                            <div style={{ fontSize: 11.5, color: 'var(--hs-text-muted)' }}>
                              默认关闭；终局判定时触发一次交互
                            </div>
                          </div>
                          <Switch
                            size="small"
                            checked={Boolean(human.lethal_emote_enabled)}
                            onChange={(v) => setHuman((p) => ({ ...p, lethal_emote_enabled: v }))}
                          />
                        </div>
                      </Col>

                      <Col xs={24} sm={12}>
                        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                          <div>
                            <Text strong>实验性指针回撤测试</Text>
                            <div style={{ fontSize: 11.5, color: 'var(--hs-text-muted)' }}>
                              默认关闭；保留自前人开源适配层
                            </div>
                          </div>
                          <Switch
                            size="small"
                            checked={Boolean(human.fakeout_enabled)}
                            onChange={(v) => setHuman((p) => ({ ...p, fakeout_enabled: v }))}
                          />
                        </div>
                      </Col>

                      <Col xs={24} sm={12}>
                        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                          <div>
                            <Text strong>动作后安全空白区驻留</Text>
                            <div style={{ fontSize: 11.5, color: 'var(--hs-text-muted)' }}>
                              开启后指针停留在安全空白区而非画面角落
                            </div>
                          </div>
                          <Switch
                            size="small"
                            checked={!human.reset_mouse_to_corner}
                            onChange={(natural) =>
                              setHuman((p) => ({ ...p, reset_mouse_to_corner: !natural }))
                            }
                          />
                        </div>
                      </Col>
                    </Row>
                  ),
                },
              ]}
            />

            <div style={{ marginTop: 14, display: 'flex', justifyContent: 'flex-end' }}>
              <Button
                type="primary"
                loading={savingHuman}
                icon={<FloppyDisk size={16} />}
                onClick={handleSaveHuman}
              >
                保存节拍设置
              </Button>
            </div>
          </div>
        </div>
      </Col>
    </Row>
  );
};
