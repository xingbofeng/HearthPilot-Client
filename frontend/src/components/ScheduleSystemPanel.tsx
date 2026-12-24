import React, { useEffect, useState } from 'react';
import { Alert, App as AntdApp, Button, Col, DatePicker, Row, Select, Space, Switch, Tag, Typography } from 'antd';
import dayjs, { type Dayjs } from 'dayjs';
import { CalendarCheck, Export, ShieldCheck, Trash } from '@phosphor-icons/react';
import { api, detectHostPlatform } from '../api';
import { inferDeckClass, type StatusSnapshot } from '../types';

const { Text, Title } = Typography;

interface ScheduleSystemPanelProps {
  status: StatusSnapshot | null;
  onRefreshStatus: () => Promise<void>;
}

export const ScheduleSystemPanel: React.FC<ScheduleSystemPanelProps> = ({
  status,
  onRefreshStatus,
}) => {
  const { message } = AntdApp.useApp();
  const isWin = detectHostPlatform() === 'win32';
  const supportsWinAdminPref =
    isWin && typeof window !== 'undefined' && Boolean(window.hsDesktop?.setAlwaysRunAsAdmin);

  const [schedStart, setSchedStart] = useState<Dayjs | null>(() => dayjs().add(15, 'minute'));
  const [schedEnd, setSchedEnd] = useState<Dayjs | null>(() => dayjs().add(3, 'hour'));
  const [schedDeck, setSchedDeck] = useState<string>(status?.strategy?.key || '');
  const [savingSched, setSavingSched] = useState(false);
  const [exportingDiag, setExportingDiag] = useState(false);
  const [alwaysRunAsAdmin, setAlwaysRunAsAdmin] = useState<boolean>(() =>
    Boolean(typeof window !== 'undefined' && window.hsDesktop?.initialAlwaysRunAsAdmin)
  );
  const [savingAdminPref, setSavingAdminPref] = useState(false);
  const [relaunchingAdmin, setRelaunchingAdmin] = useState(false);

  const savedStrategy = status?.strategy?.key;
  useEffect(() => {
    if (savedStrategy) setSchedDeck((current) => current || savedStrategy);
  }, [savedStrategy]);

  useEffect(() => {
    if (!supportsWinAdminPref) return;
    let cancelled = false;
    void window.hsDesktop
      ?.getUiPreferences?.()
      .then((res) => {
        if (!cancelled && res?.ok && typeof res.alwaysRunAsAdmin === 'boolean') {
          setAlwaysRunAsAdmin(res.alwaysRunAsAdmin);
        }
      })
      .catch(() => {});
    const unsub = window.hsDesktop?.onUiPreferencesChanged?.((prefs) => {
      if (typeof prefs?.alwaysRunAsAdmin === 'boolean') {
        setAlwaysRunAsAdmin(prefs.alwaysRunAsAdmin);
      }
    });
    return () => {
      cancelled = true;
      unsub?.();
    };
  }, [supportsWinAdminPref]);

  const strategyOptions = status?.strategy_options || [];

  const applySchedulePreset = (mode: 'in30m' | 'tonight' | '2hours') => {
    const now = dayjs();
    if (mode === 'in30m') {
      setSchedStart(now.add(30, 'minute').second(0));
      setSchedEnd(now.add(3, 'hour').add(30, 'minute').second(0));
    } else if (mode === '2hours') {
      setSchedStart(now.add(2, 'minute').second(0));
      setSchedEnd(now.add(2, 'hour').add(2, 'minute').second(0));
    } else {
      const midnight =
        now.hour() < 5
          ? now.add(5, 'minute').second(0)
          : now.add(1, 'day').hour(0).minute(5).second(0);
      const morning = midnight.hour(6).minute(30).second(0);
      setSchedStart(midnight);
      setSchedEnd(morning);
    }
  };

  const handleSaveSchedule = async () => {
    if (!schedStart) {
      message.warning('请选择计划开始时间');
      return;
    }
    if (!schedDeck) {
      message.warning('请选择定时实测的策略来源或训练套牌');
      return;
    }
    setSavingSched(true);
    try {
      const startIso = schedStart.format('YYYY-MM-DDTHH:mm:ss');
      const endIso = schedEnd ? schedEnd.format('YYYY-MM-DDTHH:mm:ss') : null;
      const res = await api.setSchedule(startIso, endIso, schedDeck);
      if (!res.ok) {
        message.error(res.error || '设置定时任务失败');
      } else {
        message.success(res.message || '定时计划已启用');
        await onRefreshStatus();
      }
    } catch (err) {
      message.error(err instanceof Error ? err.message : '定时请求异常');
    } finally {
      setSavingSched(false);
    }
  };

  const handleCancelSchedule = async () => {
    setSavingSched(true);
    try {
      const res = await api.cancelSchedule();
      if (!res.ok) {
        message.error(res.error || '取消定时任务失败');
      } else {
        message.info(res.message || '已取消当前定时任务');
        await onRefreshStatus();
      }
    } catch (err) {
      message.error(err instanceof Error ? err.message : '取消失败');
    } finally {
      setSavingSched(false);
    }
  };

  const handleExportDiagnostics = async () => {
    setExportingDiag(true);
    try {
      const res = await api.exportDiagnostics();
      if (!res.ok) {
        message.error(res.error || '导出诊断日志失败');
        return;
      }
      const note = res.redactions ? `（已脱敏 ${res.redactions} 处隐私字段）` : '';
      message.success(`${res.message || '已导出诊断日志 (.zip)'}${note}`);
      if (res.dir && window.hsDesktop?.openPath) {
        const dir = res.dir;
        void window.hsDesktop.openPath(dir).then((result) => {
          if (!result.ok) message.warning(`诊断包已保存至 ${dir}。`);
        }).catch(() => message.warning(`诊断包已保存至 ${dir}。`));
      }
    } catch (err) {
      message.error(err instanceof Error ? err.message : '导出诊断日志异常');
    } finally {
      setExportingDiag(false);
    }
  };


  const handleToggleAlwaysRunAsAdmin = async (checked: boolean) => {
    if (!window.hsDesktop?.setAlwaysRunAsAdmin) return;
    setSavingAdminPref(true);
    try {
      const res = await window.hsDesktop.setAlwaysRunAsAdmin(checked);
      if (res?.ok) {
        setAlwaysRunAsAdmin(res.alwaysRunAsAdmin);
        message.success(
          res.alwaysRunAsAdmin
            ? status?.is_admin
              ? '已开启「始终以管理员身份启动」'
              : '已开启「始终以管理员身份启动」，下次启动将请求提权'
            : '已关闭「始终以管理员身份启动」，下次将以标准权限启动'
        );
      }
    } catch (err) {
      message.error(err instanceof Error ? err.message : '保存启动权限设置失败');
    } finally {
      setSavingAdminPref(false);
    }
  };

  const handleRelaunchAsAdminNow = async () => {
    if (!window.hsDesktop?.relaunchAsAdmin) return;
    setRelaunchingAdmin(true);
    try {
      const res = await window.hsDesktop.relaunchAsAdmin();
      if (!res.ok && res.error) {
        message.warning(res.error);
      }
    } finally {
      setRelaunchingAdmin(false);
    }
  };

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
    <div className="hs-bezel">
      <div className="hs-bezel-inner">
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 10 }}>
          <div>
            <div className="hs-eyebrow">
              <CalendarCheck size={14} weight="bold" />
              <span>
                {isWin
                  ? '定时评测与采样窗口（支持预约起止时段）'
                  : '定时评测与采样窗口（挂载 macOS caffeinate 防休眠）'}
              </span>
            </div>
            <Title level={5} style={{ margin: '4px 0 0' }}>
              预约 AI 实盘评测与旁路轨迹采集时段
            </Title>
          </div>
          <Space size={6} wrap>
            <Button size="small" onClick={() => applySchedulePreset('in30m')}>
              短采样批 (+30分钟)
            </Button>
            <Button size="small" onClick={() => applySchedulePreset('2hours')}>
              标准采样批 (2小时)
            </Button>
            <Button size="small" onClick={() => applySchedulePreset('tonight')}>
              长时段采样窗
            </Button>
          </Space>
        </div>

        {status?.schedule_start && (
          <Alert
            type="info"
            showIcon
            style={{ marginTop: 14, borderRadius: 10 }}
            message={
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                <span>
                  已激活采样窗：<strong>{status.schedule_start.replace('T', ' ')}</strong>
                  {status.schedule_end
                    ? ` 至 ${status.schedule_end.replace('T', ' ')}（窗口截止后完成当局归档即停）`
                    : '（持续采样至手动停止）'}
                </span>
                <Button
                  size="small"
                  danger
                  icon={<Trash size={13} />}
                  loading={savingSched}
                  onClick={handleCancelSchedule}
                >
                  取消计划
                </Button>
              </div>
            }
          />
        )}

        <Row gutter={[12, 12]} style={{ marginTop: 16 }}>
          <Col xs={24} sm={12}>
            <Text type="secondary" style={{ fontSize: 12 }}>
              计划启动时间
            </Text>
            <DatePicker
              showTime
              style={{ width: '100%', marginTop: 4 }}
              value={schedStart}
              onChange={setSchedStart}
              format="YYYY-MM-DD HH:mm:ss"
            />
          </Col>
          <Col xs={24} sm={12}>
            <Text type="secondary" style={{ fontSize: 12 }}>
              采样窗口截止时间（留空则持续至手动停止）
            </Text>
            <DatePicker
              showTime
              allowClear
              style={{ width: '100%', marginTop: 4 }}
              value={schedEnd}
              onChange={setSchedEnd}
              format="YYYY-MM-DD HH:mm:ss"
            />
          </Col>
          <Col span={24}>
            <Text type="secondary" style={{ fontSize: 12 }}>
              定时实测策略来源或训练套牌
            </Text>
            <Select
              showSearch
              style={{ width: '100%', marginTop: 4 }}
              value={schedDeck || undefined}
              onChange={setSchedDeck}
              placeholder="选择外部适配器或 HearthPilot 训练套牌"
              options={strategyOptions.map((opt) => {
                if (opt.key === 'hsbox') {
                const boxLabel =
                  status?.box_dom?.enabled === false ? '盒子 OCR' : '盒子 DOM';
                return { value: opt.key, label: `炉石盒子（当前：${boxLabel}）` };
              }
                const cls = inferDeckClass(opt.key);
                const clean = opt.label.replace(/^HearthPilot\s*·\s*/, '').trim();
                return {
                  value: opt.key,
                  label: `[${cls.name}] ${clean}`,
                };
              })}
            />
          </Col>
        </Row>

        <div style={{ marginTop: 18, display: 'flex', justifyContent: 'flex-end' }}>
          <Button
            type="primary"
            loading={savingSched}
            icon={<CalendarCheck size={16} />}
            onClick={handleSaveSchedule}
          >
            保存并启用定时计划
          </Button>
        </div>
      </div>
    </div>

    <section className="hs-bezel" aria-labelledby="system-diagnostics-title">
      <div className="hs-bezel-inner hs-system-diagnostics">
        <div>
          <Title id="system-diagnostics-title" level={5} style={{ margin: '0 0 4px' }}>
            运行环境诊断包
          </Title>
          <Text type="secondary">生成脱敏的系统运行诊断 ZIP 包（如需批量导出对局复盘轨迹，请前往「训练与复盘库 → 样本与错题库」）。</Text>
        </div>
        <Button
          loading={exportingDiag}
          icon={<Export size={16} />}
          onClick={() => void handleExportDiagnostics()}
        >
          导出诊断日志 (.zip)
        </Button>
      </div>
    </section>

    {supportsWinAdminPref && (
      <div className="hs-bezel">
        <div className="hs-bezel-inner">
          <div
            style={{
              display: 'flex',
              justifyContent: 'space-between',
              alignItems: 'center',
              flexWrap: 'wrap',
              gap: 14,
            }}
          >
            <div style={{ flex: 1, minWidth: 260 }}>
              <div className="hs-eyebrow">
                <ShieldCheck size={14} weight="bold" />
                <span>Windows 启动与权限偏好</span>
              </div>
              <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginTop: 4, flexWrap: 'wrap' }}>
                <Title level={5} style={{ margin: 0 }}>
                  始终以管理员身份启动
                </Title>
                <Tag
                  bordered={false}
                  color={status?.is_admin ? 'success' : 'default'}
                  style={{ margin: 0, borderRadius: 6 }}
                >
                  {status?.is_admin ? '当前：管理员权限' : '当前：标准权限'}
                </Tag>
              </div>
              <Text type="secondary" style={{ display: 'block', marginTop: 6, fontSize: 12.5 }}>
                开启后每次启动 HPC 将请求管理员权限（UAC），适合需要兼容管理员权限窗口或第三方外部插件的场景；若启动时取消授权，仍会以标准权限正常打开界面。
              </Text>
            </div>
            <Space size={12} align="center">
              {status?.is_admin === false && window.hsDesktop?.relaunchAsAdmin && (
                <Button
                  size="small"
                  loading={relaunchingAdmin}
                  onClick={() => void handleRelaunchAsAdminNow()}
                >
                  立即以管理员重启
                </Button>
              )}
              <Switch
                aria-label="始终以管理员身份启动"
                checked={alwaysRunAsAdmin}
                loading={savingAdminPref}
                onChange={(checked) => void handleToggleAlwaysRunAsAdmin(checked)}
              />
            </Space>
          </div>
        </div>
      </div>
    )}
    </div>
  );
};
