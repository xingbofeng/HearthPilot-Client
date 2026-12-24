import React, { useEffect, useRef, useState } from 'react';
import {
  Alert,
  Button,
  Progress,
  Select,
  Space,
  Tag,
  Typography,
  message,
} from 'antd';
import {
  CheckCircle,
  CloudArrowDown,
  Lightning,
  StopCircle,
} from '@phosphor-icons/react';
import { api } from '../api';
import type { OfficialBundleStatus } from '../types';

const { Text } = Typography;

interface Props {
  bundle: OfficialBundleStatus | null;
  compact?: boolean;
  disabled?: boolean;
  onStatusChange?: (next: OfficialBundleStatus) => void;
  onUpdated?: () => Promise<void> | void;
  onActivateOfficial?: () => Promise<void>;
}

const PHASE_LABELS: Record<string, string> = {
  preparing: '准备下载线路…',
  downloading: '正在下载官方 HearthPilot 冠军权重包',
  extracting: '正在安全解压权重与词表…',
  verifying: '正在校验全部 8 份权重 SHA-256 摘要…',
  activating: '正在热加载官方集成推理引擎…',
  done: '官方集成权重已就绪',
};

function formatMb(bytes: number | null | undefined): string {
  if (typeof bytes !== 'number' || !Number.isFinite(bytes) || bytes < 0) return '0.0 MB';
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

export const OfficialWeightsCard: React.FC<Props> = ({
  bundle,
  compact = false,
  disabled = false,
  onStatusChange,
  onUpdated,
  onActivateOfficial,
}) => {
  const [mirror, setMirror] = useState<'tuna' | 'official'>('tuna');
  const [starting, setStarting] = useState(false);
  const [canceling, setCanceling] = useState(false);
  const [switching, setSwitching] = useState(false);
  const wasRunningRef = useRef(false);

  const running = Boolean(bundle?.running);

  useEffect(() => {
    if (!running) {
      if (wasRunningRef.current) {
        wasRunningRef.current = false;
        if (bundle?.succeeded && bundle?.ready) {
          message.success('官方 HearthPilot 冠军集成权重下载并校验完成');
        }
        void onUpdated?.();
      }
      return;
    }
    wasRunningRef.current = true;
    let alive = true;
    const poll = async () => {
      try {
        const next = await api.getOfficialBundleStatus();
        if (!alive) return;
        onStatusChange?.(next);
        if (!next.running) {
          wasRunningRef.current = false;
          if (next.succeeded && next.ready) {
            message.success('官方 HearthPilot 冠军集成权重下载并校验完成');
          } else if (next.error) {
            message.warning(`官方权重下载未完成：${next.error}`);
          }
          await onUpdated?.();
        }
      } catch {
        // transient poll error; next tick retries
      }
    };
    const timer = window.setInterval(() => {
      void poll();
    }, 1000);
    return () => {
      alive = false;
      window.clearInterval(timer);
    };
  }, [running, onStatusChange, onUpdated, bundle?.succeeded, bundle?.ready]);

  if (!bundle || !bundle.supported) {
    return null;
  }

  const handleStartDownload = async (autoActivate: boolean) => {
    setStarting(true);
    try {
      const res = await api.downloadOfficialBundle({ mirror, auto_activate: autoActivate });
      if (!res.ok) {
        message.error(res.error || '启动官方权重下载失败');
        return;
      }
      if (res.status) {
        onStatusChange?.(res.status);
      }
      message.info('已开始下载官方 HearthPilot 冠军权重包（约 576 MB）');
    } catch (err) {
      message.error(err instanceof Error ? err.message : '启动下载异常');
    } finally {
      setStarting(false);
    }
  };

  const handleCancelDownload = async () => {
    setCanceling(true);
    try {
      const res = await api.cancelOfficialBundleDownload();
      if (res.status) onStatusChange?.(res.status);
    } catch (err) {
      message.error(err instanceof Error ? err.message : '取消下载失败');
    } finally {
      setCanceling(false);
    }
  };

  const handleSwitchToOfficial = async () => {
    setSwitching(true);
    try {
      if (onActivateOfficial) {
        await onActivateOfficial();
      } else {
        const res = await api.activateModel(bundle.model_id || 'official:ensemble');
        if (!res.ok) {
          message.error(res.error || '切换官方推理模型失败');
          return;
        }
        if (res.official_bundle) onStatusChange?.(res.official_bundle);
        message.success('已切换当前推理模型为官方 HearthPilot 冠军集成');
        await onUpdated?.();
      }
    } catch (err) {
      message.error(err instanceof Error ? err.message : '切换官方模型异常');
    } finally {
      setSwitching(false);
    }
  };

  const prog = bundle.progress;
  const pct = typeof prog?.percent === 'number' ? prog.percent : 0;
  const phaseLabel = PHASE_LABELS[prog?.phase || 'downloading'] || '正在处理官方权重包…';
  const lastLog = bundle.logs && bundle.logs.length > 0 ? bundle.logs[bundle.logs.length - 1] : '';

  return (
    <div
      style={{
        padding: compact ? '10px 12px' : '12px 16px',
        borderRadius: 12,
        background: 'var(--hs-card-elevated)',
        border: bundle.is_active
          ? '1px solid var(--hs-emerald)'
          : '1px solid var(--hs-shell-ring)',
        marginBottom: compact ? 0 : 14,
      }}
    >
      <div
        style={{
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          gap: 10,
          flexWrap: 'wrap',
        }}
      >
        <div style={{ display: 'flex', flexDirection: 'column', gap: 3, minWidth: 220, flex: 1 }}>
          <Space size={6} wrap>
            <Lightning size={15} weight="fill" style={{ color: 'var(--hs-accent)' }} />
            <Text strong style={{ fontSize: compact ? 13 : 13.5 }}>
              官方 HearthPilot 冠军集成
            </Text>
            <Tag bordered={false} color="gold" style={{ margin: 0, fontSize: 11 }}>
              8 模型异构集成
            </Tag>
            {bundle.is_active ? (
              <Tag bordered={false} color="success" style={{ margin: 0, fontSize: 11, fontWeight: 600 }}>
                当前推理中
              </Tag>
            ) : bundle.ready ? (
              <Tag bordered={false} color="cyan" style={{ margin: 0, fontSize: 11 }}>
                已就绪 ({bundle.size_mb.toFixed(0)} MB)
              </Tag>
            ) : (
              <Tag bordered={false} style={{ margin: 0, fontSize: 11 }}>
                按需下载 · 约 {bundle.archive_size_mb.toFixed(0)} MB
              </Tag>
            )}
          </Space>
          <Text type="secondary" style={{ fontSize: 12 }}>
            {bundle.ready
              ? `文本 Transformer + AutoStoneNet 异构冻结集成（已校验 ${bundle.model_count}/${bundle.expected_count} 份权重），覆盖内置 52 套标准卡组。`
              : '首次使用请按需下载官方 HearthPilot 冠军权重包（SHA-256 自动校验），下载后保存在本地数据目录，升级客户端无需重复下载。'}
          </Text>
        </div>

        <Space size={8} wrap style={{ flexShrink: 0 }}>
          {running ? (
            <Button
              size="small"
              danger
              icon={<StopCircle size={14} />}
              loading={canceling}
              onClick={() => void handleCancelDownload()}
            >
              取消下载
            </Button>
          ) : bundle.ready ? (
            !bundle.is_active ? (
              <Button
                size="small"
                type="primary"
                icon={<CheckCircle size={14} weight="bold" />}
                loading={switching}
                disabled={disabled}
                onClick={() => void handleSwitchToOfficial()}
              >
                立即启用官方模型
              </Button>
            ) : null
          ) : (
            <>
              <Select
                size="small"
                value={mirror}
                onChange={(v) => setMirror(v)}
                style={{ width: 126 }}
                options={[
                  { value: 'tuna', label: '国内镜像加速' },
                  { value: 'official', label: 'GitHub 官方' },
                ]}
              />
              <Button
                size="small"
                type="primary"
                icon={<CloudArrowDown size={14} weight="bold" />}
                loading={starting}
                onClick={() => void handleStartDownload(!disabled)}
              >
                {disabled ? '下载官方权重包' : '一键下载并启用'}
              </Button>
            </>
          )}
        </Space>
      </div>

      {running && (
        <div style={{ marginTop: 10 }}>
          <div
            style={{
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'space-between',
              gap: 8,
              fontSize: 12,
              marginBottom: 4,
            }}
          >
            <Text style={{ fontSize: 12 }}>{phaseLabel}</Text>
            <Text type="secondary" style={{ fontSize: 11.5 }}>
              {prog?.phase === 'downloading' && prog.total_bytes
                ? `${formatMb(prog.downloaded_bytes)} / ${formatMb(prog.total_bytes)}${
                    prog.speed_mb_s != null ? ` · ${prog.speed_mb_s.toFixed(1)} MB/s` : ''
                  }`
                : `${pct}%`}
            </Text>
          </div>
          <Progress percent={pct} size="small" status="active" showInfo={false} />
          {lastLog && (
            <Text type="secondary" style={{ fontSize: 11.5, display: 'block', marginTop: 4 }} ellipsis>
              {lastLog}
            </Text>
          )}
        </div>
      )}

      {!running && bundle.error && !bundle.ready && (
        <Alert
          type="warning"
          showIcon
          style={{ marginTop: 10, borderRadius: 8 }}
          message={`官方权重下载未完成：${bundle.error}`}
        />
      )}
    </div>
  );
};
