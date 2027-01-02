import React, { useEffect, useState } from 'react';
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
  ArrowSquareOut,
  ClockCounterClockwise,
  CursorClick,
  FloppyDisk,
  HandPointing,
  Keyboard,
  ShieldCheck,
  Sliders,
  Sparkle,
} from '@phosphor-icons/react';
import { api, detectHostPlatform } from '../api';
import type { DelaysConfig, HumanLikeConfig, StatusSnapshot, UserPriorityConfig } from '../types';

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

const DEFAULT_USER_PRIORITY_UI: UserPriorityConfig = {
  enabled: true,
  idle_return_seconds: 3.0,
  restore_window_and_cursor: true,
  lock_on_manual_play: true,
  rope_policy: 'warn_only',
  rope_threshold_seconds: 15.0,
  hotkey: 'Alt+R',
  pill_enabled: true,
};

const PARADESK_GUIDE_URL = 'https://github.com/sinpoce/ParaDesk#%E7%AE%80%E4%BD%93%E4%B8%AD%E6%96%87';

function formatAcceleratorFromKeyEvent(e: KeyboardEvent): string | null {
  const key = e.key;
  if (['Shift', 'Control', 'Alt', 'Meta', 'OS'].includes(key)) return null;
  const mods: string[] = [];
  if (e.ctrlKey) mods.push('Control');
  if (e.altKey) mods.push('Alt');
  if (e.shiftKey) mods.push('Shift');
  if (e.metaKey) mods.push('Command');
  if (mods.length === 0) return null;
  let main = '';
  if (key === ' ') main = 'Space';
  else if (/^[a-z0-9]$/i.test(key)) main = key.toUpperCase();
  else if (/^F\d{1,2}$/i.test(key)) main = key.toUpperCase();
  else if (e.code?.startsWith('Key') && e.code.length === 4) main = e.code.slice(3).toUpperCase();
  else if (e.code?.startsWith('Digit') && e.code.length === 6) main = e.code.slice(5);
  if (!main) return null;
  return [...mods, main].join('+');
}

export const HumanizationPanel: React.FC<HumanizationPanelProps> = ({
  status,
  onRefreshStatus,
}) => {
  const { message } = AntdApp.useApp();

  const [userPriority, setUserPriority] = useState<UserPriorityConfig>({
    ...DEFAULT_USER_PRIORITY_UI,
    ...(status.user_priority || {}),
  });
  const [savingUserPriority, setSavingUserPriority] = useState(false);
  const [recordingHotkey, setRecordingHotkey] = useState(false);
  const [hotkeyWarn, setHotkeyWarn] = useState('');

  useEffect(() => {
    if (status.user_priority) {
      setUserPriority((prev) => ({ ...prev, ...status.user_priority }));
    }
  }, [status.user_priority]);

  const commitUserPriority = async (patch: Partial<UserPriorityConfig>, toastText?: string) => {
    const next = { ...userPriority, ...patch };
    setUserPriority(next);
    setSavingUserPriority(true);
    try {
      const res = await api.saveUserPriority(next);
      if (!res.ok) {
        message.error(res.error || '保存用户优先礼让配置失败');
        return;
      }
      if (res.user_priority) {
        setUserPriority(res.user_priority);
      }
      const syncRes = await window.hsDesktop?.syncControlHotkey?.({
        enabled: next.enabled,
        hotkey: next.hotkey,
      });
      if (next.enabled && syncRes && syncRes.registered === false) {
        setHotkeyWarn(`快捷键 ${next.hotkey} 可能被其他程序占用，建议换一个组合键`);
      } else {
        setHotkeyWarn('');
      }
      if (toastText) message.success(toastText);
      await onRefreshStatus();
    } catch (err) {
      message.error(err instanceof Error ? err.message : '保存异常');
    } finally {
      setSavingUserPriority(false);
    }
  };

  useEffect(() => {
    if (!recordingHotkey) return;
    const onKeyDown = (e: KeyboardEvent) => {
      e.preventDefault();
      e.stopPropagation();
      if (e.key === 'Escape') {
        setRecordingHotkey(false);
        return;
      }
      const combo = formatAcceleratorFromKeyEvent(e);
      if (!combo) return;
      setRecordingHotkey(false);
      void commitUserPriority({ hotkey: combo }, `全局交回快捷键已更新为 ${combo}`);
    };
    window.addEventListener('keydown', onKeyDown, true);
    return () => window.removeEventListener('keydown', onKeyDown, true);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [recordingHotkey, userPriority]);

  const openParaDeskGuide = () => {
    if (window.hsDesktop?.openExternalUrl) {
      void window.hsDesktop.openExternalUrl(PARADESK_GUIDE_URL);
    } else {
      window.open(PARADESK_GUIDE_URL, '_blank', 'noopener,noreferrer');
    }
  };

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
      {/* Top Full-Width Card: User-First Anti-Mouse-Hijacking & Handoff Mode */}
      <Col xs={24}>
        <div className="hs-bezel">
          <div className="hs-bezel-inner">
            <div
              style={{
                display: 'flex',
                justifyContent: 'space-between',
                alignItems: 'center',
                gap: 12,
                flexWrap: 'wrap',
              }}
            >
              <div>
                <div className="hs-eyebrow">
                  <ShieldCheck size={14} weight="bold" />
                  <span>防抢鼠 · 协同控制权礼让</span>
                </div>
                <Space align="center" size={8} style={{ marginTop: 4 }}>
                  <Title level={5} style={{ margin: 0 }}>
                    用户优先与防抢鼠礼让
                  </Title>
                  {userPriority.enabled && (
                    <Tag color="success" style={{ margin: 0 }}>
                      已启用 · 改完即时生效
                    </Tag>
                  )}
                </Space>
              </div>
              <Switch
                checked={userPriority.enabled}
                loading={savingUserPriority}
                checkedChildren="开启"
                unCheckedChildren="关闭"
                onChange={(checked) =>
                  void commitUserPriority(
                    { enabled: checked },
                    checked ? '已开启用户优先礼让模式（热生效）' : '已关闭用户优先礼让模式'
                  )
                }
              />
            </div>

            <Text type="secondary" style={{ display: 'block', marginTop: 8, fontSize: 12.5 }}>
              开启后，用户正在操作键鼠时绝不抢夺焦点或移动光标；执行中途动一下鼠标即立刻松手让出，操作完毕后还原原窗口与光标，并关闭所有对手回合闲置挪鼠。
            </Text>

            <div
              style={{
                display: 'flex',
                flexDirection: 'column',
                gap: 14,
                marginTop: 18,
                opacity: userPriority.enabled ? 1 : 0.62,
              }}
            >
              <div
                style={{
                  display: 'flex',
                  justifyContent: 'space-between',
                  alignItems: 'center',
                  gap: 16,
                  flexWrap: 'wrap',
                }}
              >
                <div style={{ minWidth: 210 }}>
                  <Text strong>空闲后交回控制权等待时间</Text>
                  <div style={{ fontSize: 12, color: 'var(--hs-text-muted)' }}>
                    停手不动达到设定秒数后平滑切回执行（最后 1.0 秒胶囊预告，动鼠标即取消）
                  </div>
                </div>
                <div style={{ display: 'flex', alignItems: 'center', gap: 14, minWidth: 240, flex: '0 1 320px' }}>
                  <Slider
                    style={{ flex: 1 }}
                    min={1}
                    max={10}
                    step={0.5}
                    value={userPriority.idle_return_seconds}
                    onChange={(v) =>
                      setUserPriority((prev) => ({ ...prev, idle_return_seconds: Number(v) }))
                    }
                    onChangeComplete={(v) =>
                      void commitUserPriority({ idle_return_seconds: Number(v) })
                    }
                    marks={{ 1: '1s', 3: '3s', 10: '10s' }}
                  />
                  <Text strong style={{ width: 52, textAlign: 'right', fontVariantNumeric: 'tabular-nums' }}>
                    {userPriority.idle_return_seconds.toFixed(1)} 秒
                  </Text>
                </div>
              </div>

              <Divider style={{ margin: '2px 0' }} />

              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 16 }}>
                <div>
                  <Text strong>操作完毕即时还原原窗口与光标</Text>
                  <div style={{ fontSize: 12, color: 'var(--hs-text-muted)' }}>
                    对方回合全程零触碰，结束回合瞬间切回你刚才使用的应用与光标坐标
                  </div>
                </div>
                <Switch
                  checked={userPriority.restore_window_and_cursor}
                  disabled={savingUserPriority}
                  onChange={(checked) => void commitUserPriority({ restore_window_and_cursor: checked })}
                />
              </div>

              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 16 }}>
                <div>
                  <Text strong>检测到炉石内手动出牌时锁定本回合</Text>
                  <div style={{ fontSize: 12, color: 'var(--hs-text-muted)' }}>
                    避免打断你的手动变招与思考；结束回合或手动点「交回 AI」后解除并按新盘面重规划
                  </div>
                </div>
                <Switch
                  checked={userPriority.lock_on_manual_play}
                  disabled={savingUserPriority}
                  onChange={(checked) => void commitUserPriority({ lock_on_manual_play: checked })}
                />
              </div>

              <div
                style={{
                  display: 'flex',
                  justifyContent: 'space-between',
                  alignItems: 'center',
                  gap: 16,
                  flexWrap: 'wrap',
                }}
              >
                <div>
                  <Text strong>临近烧绳时策略（预计剩余 ≤ {Math.round(userPriority.rope_threshold_seconds)}s）</Text>
                  <div style={{ fontSize: 12, color: 'var(--hs-text-muted)' }}>
                    默认绝不突然强抢你正在打字的窗口，只在顶部胶囊红灯温和提醒
                  </div>
                </div>
                <Segmented
                  value={userPriority.rope_policy}
                  onChange={(val) =>
                    void commitUserPriority({
                      rope_policy: val === 'force_takeover' ? 'force_takeover' : 'warn_only',
                    })
                  }
                  options={[
                    { label: '仅胶囊提醒，不强抢', value: 'warn_only' },
                    { label: `剩 ${Math.round(userPriority.rope_threshold_seconds)}s 强制兜底`, value: 'force_takeover' },
                  ]}
                />
              </div>

              <div
                style={{
                  display: 'flex',
                  justifyContent: 'space-between',
                  alignItems: 'center',
                  gap: 16,
                  flexWrap: 'wrap',
                }}
              >
                <div>
                  <Text strong>全局主动交回 / 锁定快捷键</Text>
                  <div style={{ fontSize: 12, color: 'var(--hs-text-muted)' }}>
                    礼让或锁定时按下立刻交回 AI 执行；AI 执行中按下立刻接管并锁定本回合
                  </div>
                  {hotkeyWarn && (
                    <div style={{ fontSize: 12, color: 'var(--hs-danger, #dc2626)', marginTop: 2 }}>
                      {hotkeyWarn}
                    </div>
                  )}
                </div>
                <Space size={8}>
                  <Tag
                    icon={<Keyboard size={13} style={{ marginRight: 4, verticalAlign: '-2px' }} />}
                    style={{
                      margin: 0,
                      padding: '3px 10px',
                      fontSize: 12.5,
                      fontWeight: 600,
                      fontFamily: 'var(--hs-font-mono)',
                      borderRadius: 6,
                    }}
                  >
                    {recordingHotkey ? '请按下组合键… (Esc 取消)' : userPriority.hotkey}
                  </Tag>
                  <Button
                    size="small"
                    type={recordingHotkey ? 'primary' : 'default'}
                    onClick={() => setRecordingHotkey((v) => !v)}
                  >
                    {recordingHotkey ? '取消' : '修改'}
                  </Button>
                </Space>
              </div>

              <div
                style={{
                  display: 'flex',
                  justifyContent: 'space-between',
                  alignItems: 'center',
                  gap: 16,
                  flexWrap: 'wrap',
                }}
              >
                <div>
                  <Text strong>顶部全局悬浮控制胶囊</Text>
                  <div style={{ fontSize: 12, color: 'var(--hs-text-muted)' }}>
                    切去其他软件时也在屏幕顶部常驻显示鼠标归属与倒计时（支持拖动，双击复位）
                  </div>
                </div>
                <Space size={10}>
                  <Button
                    size="small"
                    onClick={async () => {
                      await window.hsDesktop?.resetControlPillPos?.();
                      message.success('控制胶囊位置已复位到顶部居中');
                    }}
                  >
                    复位胶囊位置
                  </Button>
                  <Switch
                    checked={userPriority.pill_enabled}
                    disabled={savingUserPriority}
                    onChange={(checked) => void commitUserPriority({ pill_enabled: checked })}
                  />
                </Space>
              </div>
            </div>

            <div
              style={{
                marginTop: 16,
                padding: '9px 12px',
                borderRadius: 8,
                background: 'var(--hs-surface-2, rgba(37, 99, 235, 0.06))',
                border: '1px solid var(--hs-border, rgba(148, 163, 184, 0.22))',
                display: 'flex',
                justifyContent: 'space-between',
                alignItems: 'center',
                gap: 10,
                flexWrap: 'wrap',
                fontSize: 12.5,
              }}
            >
              <Text type="secondary">
                需要 100% 后台物理隔离、主桌面完全不共享光标？（适合 Windows 专业版重度多任务）
              </Text>
              <Button
                type="link"
                size="small"
                icon={<ArrowSquareOut size={13} />}
                onClick={openParaDeskGuide}
                style={{ padding: 0, height: 'auto', fontWeight: 600 }}
              >
                查看 Windows 分身桌面 (ParaDesk) 指南
              </Button>
            </div>
          </div>
        </div>
      </Col>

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
