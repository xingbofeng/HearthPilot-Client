import React, { useEffect, useRef, useState } from 'react';
import {
  Alert,
  App as AntdApp,
  Button,
  Checkbox,
  Col,
  Divider,
  Input,
  InputNumber,
  Modal,
  Popconfirm,
  Row,
  Select,
  Space,
  Tag,
  Tooltip,
  Typography,
} from 'antd';
import {
  ArrowCounterClockwise,
  CheckCircle,
  FolderOpen,
  GitBranch,
  Hammer,
  Trash,
  UploadSimple,
} from '@phosphor-icons/react';
import { api, detectHostPlatform } from '../api';
import type { CustomPilotEngineItem, HearthPilotEndpointInfo } from '../types';

const { Text } = Typography;

interface HearthPilotEngineModalProps {
  open: boolean;
  pilotInfo: HearthPilotEndpointInfo | null;
  activeEnginePath: string;
  onClose: () => void;
  onEngineChange: (syncedStrategy?: string | null) => Promise<void>;
}

export function HearthPilotEngineModal({
  open,
  pilotInfo,
  activeEnginePath,
  onClose,
  onEngineChange,
}: HearthPilotEngineModalProps) {
  const { message } = AntdApp.useApp();
  const isWin = detectHostPlatform() === 'win32';
  const [hpPilotRoot, setHpPilotRoot] = useState<string>(pilotInfo?.config?.pilot_root || '');
  const [hpDevice, setHpDevice] = useState<string>(pilotInfo?.config?.device || 'auto');
  const [hpCheckpoint, setHpCheckpoint] = useState<string>(pilotInfo?.config?.checkpoint || '');
  const [hpEvTop, setHpEvTop] = useState<number>(pilotInfo?.config?.ev_rerank_top ?? 4);
  const [savingHp, setSavingHp] = useState(false);

  // 4. Custom HearthPilot Engine Manager (ZIP upload / Git clone)
  const [zipModalOpen, setZipModalOpen] = useState(false);
  const [zipFile, setZipFile] = useState<File | null>(null);
  const [zipCustomName, setZipCustomName] = useState('');
  const [zipAutoBuild, setZipAutoBuild] = useState(true);
  const [zipActivate, setZipActivate] = useState(true);
  const [zipBusy, setZipBusy] = useState(false);
  const zipInputRef = useRef<HTMLInputElement | null>(null);

  const [gitModalOpen, setGitModalOpen] = useState(false);
  const [gitUrl, setGitUrl] = useState('');
  const [gitBranch, setGitBranch] = useState('');
  const [gitCustomName, setGitCustomName] = useState('');
  const [gitAutoBuild, setGitAutoBuild] = useState(true);
  const [gitActivate, setGitActivate] = useState(true);
  const [gitBusy, setGitBusy] = useState(false);

  const [engineBusyId, setEngineBusyId] = useState('');
  const customEngines = pilotInfo?.custom_engines || [];
  const activeEngineId = customEngines.find((engine) => engine.is_active)?.id || '';
  const isCustomEngineActive = Boolean(pilotInfo?.environment?.is_custom_pilot_root);
  const [engineSelection, setEngineSelection] = useState<string | null>(null);
  const [switchingEngineBusy, setSwitchingEngineBusy] = useState<'apply' | 'revert' | null>(null);
  const pickedEngineId = engineSelection ?? activeEngineId;
  const busy = zipBusy || gitBusy || Boolean(engineBusyId || switchingEngineBusy) || savingHp;
  const childDialogOpen = zipModalOpen || gitModalOpen;

  const lastPilotSyncKeyRef = useRef<string>('');
  useEffect(() => {
    if (!pilotInfo) return;
    const key = [
      pilotInfo.config?.pilot_root || '',
      pilotInfo.config?.checkpoint || '',
      pilotInfo.config?.device || 'auto',
      String(pilotInfo.config?.ev_rerank_top ?? 4),
    ].join('|');
    if (key === lastPilotSyncKeyRef.current) return;
    lastPilotSyncKeyRef.current = key;
    setHpPilotRoot(pilotInfo.config?.pilot_root || '');
    setHpDevice(pilotInfo.config?.device || 'auto');
    setHpCheckpoint(pilotInfo.config?.checkpoint || '');
    setHpEvTop(pilotInfo.config?.ev_rerank_top ?? 4);
  }, [pilotInfo]);

  const handlePickPilotRoot = async () => {
    if (!window.hsDesktop?.pickDirectory) return;
    try {
      const defaultPath = hpPilotRoot.trim() || pilotInfo?.environment?.pilot_root || '';
      const picked = await window.hsDesktop.pickDirectory(
        '选择自定义 HearthPilot 实验分支目录',
        defaultPath
      );
      if (picked) {
        setHpPilotRoot(picked);
      }
    } catch {
      // user canceled
    }
  };

  const handleOpenPath = async (dirPath: string) => {
    const target = String(dirPath || '').trim();
    if (!target || !window.hsDesktop?.openPath) return;
    const res = await window.hsDesktop.openPath(target);
    if (!res.ok) {
      message.error(res.error || '打开目录失败');
    }
  };

  const handleSaveHearthPilot = async (overridePilotRoot?: string) => {
    setSavingHp(true);
    try {
      const nextPilotRoot =
        overridePilotRoot !== undefined ? overridePilotRoot.trim() : hpPilotRoot.trim();
      const res = (await api.saveHearthPilot({
        pilot_root: nextPilotRoot,
        device: hpDevice,
        checkpoint: hpCheckpoint,
        ev_rerank_top: hpEvTop,
        reload: true,
      })) as {
        ok: boolean;
        message?: string;
        error?: string;
        synced_strategy?: string | null;
        config?: { pilot_root?: string; checkpoint?: string; device?: string; ev_rerank_top?: number };
      };
      if (!res.ok) {
        message.error(res.error || '更新推理引擎配置失败');
      } else {
        if (res.config) {
          setHpPilotRoot(res.config.pilot_root || '');
          setHpCheckpoint(res.config.checkpoint || '');
          setHpDevice(res.config.device || 'auto');
          setHpEvTop(res.config.ev_rerank_top ?? 4);
        }
        message.success(res.message || 'HearthPilot 推理配置已保存并热重载');
        await onEngineChange(res.synced_strategy);
        setEngineSelection(null);
      }
    } catch (err) {
      message.error(err instanceof Error ? err.message : '更新失败');
    } finally {
      setSavingHp(false);
    }
  };

  const handleConfirmZipImport = async () => {
    if (!zipFile) {
      message.warning('请先选择 HearthPilot 实验分支源码或完整包的 .zip 压缩包');
      return;
    }
    setZipBusy(true);
    try {
      const res = await api.importCustomPilotZip(zipFile, {
        name: zipCustomName.trim(),
        auto_build: zipAutoBuild,
        activate: zipActivate,
      });
      if (!res.ok) {
        message.error(res.error || '导入实验引擎失败');
        return;
      }
      if (res.build_warning) {
        message.warning(res.message || res.build_warning, 8);
      } else {
        message.success(res.message || 'HearthPilot 实验引擎导入成功');
      }
      setZipModalOpen(false);
      setZipFile(null);
      setZipCustomName('');
      await onEngineChange(res.synced_strategy);
      setEngineSelection(null);
    } catch (err) {
      message.error(err instanceof Error ? err.message : '导入实验引擎异常');
    } finally {
      setZipBusy(false);
    }
  };

  const handleConfirmGitClone = async () => {
    if (!gitUrl.trim()) {
      message.warning('请先填入 HearthPilot 实验分支的 Git 仓库链接');
      return;
    }
    setGitBusy(true);
    try {
      const res = await api.cloneCustomPilotGit({
        url: gitUrl.trim(),
        branch: gitBranch.trim(),
        name: gitCustomName.trim(),
        auto_build: gitAutoBuild,
        activate: gitActivate,
      });
      if (!res.ok) {
        message.error(res.error || '从 Git 拉取实验引擎失败');
        return;
      }
      if (res.build_warning) {
        message.warning(res.message || res.build_warning, 8);
      } else {
        message.success(res.message || '已拉取并启用 HearthPilot 实验引擎');
      }
      setGitModalOpen(false);
      setGitUrl('');
      setGitBranch('');
      setGitCustomName('');
      await onEngineChange(res.synced_strategy);
      setEngineSelection(null);
    } catch (err) {
      message.error(err instanceof Error ? err.message : '拉取实验引擎异常');
    } finally {
      setGitBusy(false);
    }
  };

  const handleActivateCustomEngine = async (engineId: string, action?: 'apply' | 'revert') => {
    if (action) {
      setSwitchingEngineBusy(action);
    } else {
      setEngineBusyId(engineId || '__builtin__');
    }
    try {
      const res = await api.activateCustomPilotEngine(engineId);
      if (!res.ok) {
        message.error(res.error || '切换引擎失败');
        return;
      }
      message.success(res.message || (engineId ? '已切换至所选实验引擎' : '已恢复内置官方 HearthPilot 引擎'));
      await onEngineChange(res.synced_strategy);
      setEngineSelection(null);
      if (action) onClose();
    } catch (err) {
      message.error(err instanceof Error ? err.message : '切换引擎异常');
    } finally {
      setEngineBusyId('');
      setSwitchingEngineBusy(null);
    }
  };

  const handleBuildCustomEngine = async (eng: CustomPilotEngineItem) => {
    setEngineBusyId(eng.id);
    try {
      const res = await api.buildCustomPilotEngine(eng.id);
      if (!res.ok) {
        message.error(res.error || '编译 Experiment.dll 失败', 8);
        return;
      }
      message.success(res.message || `「${eng.name}」Experiment.dll 编译完成`);
      await onEngineChange();
      setEngineSelection(null);
    } catch (err) {
      message.error(err instanceof Error ? err.message : '编译请求异常');
    } finally {
      setEngineBusyId('');
    }
  };

  const handleDeleteCustomEngine = async (eng: CustomPilotEngineItem) => {
    setEngineBusyId(eng.id);
    try {
      const res = await api.deleteCustomPilotEngine(eng.id);
      if (!res.ok) {
        message.error(res.error || '移除实验引擎失败');
        return;
      }
      message.success(res.message || `已移除自定义引擎「${eng.name}」`);
      await onEngineChange();
      setEngineSelection(null);
    } catch (err) {
      message.error(err instanceof Error ? err.message : '移除请求异常');
    } finally {
      setEngineBusyId('');
    }
  };


  return (
    <Modal
      open={open}
      title="切换 HearthPilot 引擎源码"
      width={800}
      centered
      styles={{ body: { maxHeight: '70dvh', overflowY: 'auto', overflowX: 'hidden' } }}
      keyboard={!childDialogOpen && !busy}
      maskClosable={!childDialogOpen && !busy}
      onCancel={() => {
        if (busy || childDialogOpen) return;
        setEngineSelection(null);
        onClose();
      }}
      footer={[
        isCustomEngineActive ? (
          <Button
            key="builtin"
            loading={switchingEngineBusy === 'revert'}
            disabled={busy}
            onClick={() => void handleActivateCustomEngine('', 'revert')}
          >
            恢复内置官方
          </Button>
        ) : null,
        <Button
          key="apply"
          type="primary"
          loading={switchingEngineBusy === 'apply'}
          disabled={!pilotInfo || busy}
          onClick={() => void handleActivateCustomEngine(pickedEngineId, 'apply')}
        >
          应用引擎
        </Button>,
      ]}
    >
      <div style={{ display: 'flex', flexDirection: 'column', gap: 12, marginTop: 8 }}>
        <Text type="secondary" style={{ fontSize: 12.5 }}>
          选择离线推理与训练使用的 HearthPilot 源码及 C# 模拟器（切换后清理模块缓存并热重置引擎）：
        </Text>
        <Select
          size="large"
          style={{ width: '100%' }}
          value={pickedEngineId}
          onChange={setEngineSelection}
          aria-label="HearthPilot 引擎源码"
          disabled={!pilotInfo || busy}
          options={[
            {
              value: '',
              label: (
                <Space size={8}>
                  <span style={{ fontWeight: 600 }}>内置官方 HearthPilot</span>
                  <Tag bordered={false} color="blue" style={{ margin: 0, fontSize: 11 }}>
                    官方内置
                  </Tag>
                  {!isCustomEngineActive && (
                    <Tag bordered={false} color="cyan" style={{ margin: 0, fontSize: 11 }}>
                      当前启用
                    </Tag>
                  )}
                </Space>
              ),
            },
            ...customEngines.map((eng) => ({
              value: eng.id,
              label: (
                <Space size={8}>
                  <span style={{ fontWeight: 600 }}>{eng.name}</span>
                  <Tag bordered={false} color="purple" style={{ margin: 0, fontSize: 11 }}>
                    {eng.source_label}
                    {eng.branch ? ` · ${eng.branch}` : ''}
                  </Tag>
                  <Tag
                    bordered={false}
                    color={eng.dll_ready ? 'cyan' : 'warning'}
                    style={{ margin: 0, fontSize: 11 }}
                  >
                    {eng.dll_ready ? 'DLL 已就绪' : '待编译'}
                  </Tag>
                  {eng.is_active && (
                    <Tag bordered={false} color="green" style={{ margin: 0, fontSize: 11 }}>
                      当前启用
                    </Tag>
                  )}
                </Space>
              ),
            })),
          ]}
        />
        {(() => {
          const targetEng = customEngines.find((e) => e.id === pickedEngineId);
          const previewPath = targetEng
            ? targetEng.root_path
            : !isCustomEngineActive
            ? activeEnginePath
            : '';
          if (!previewPath) return null;
          return (
            <div
              style={{
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'space-between',
                gap: 8,
                padding: '6px 10px',
                borderRadius: 8,
                background: 'var(--hs-card-elevated)',
                border: '1px solid var(--hs-shell-ring)',
              }}
            >
              <Text type="secondary" style={{ fontSize: 11.5 }} ellipsis={{ tooltip: previewPath }}>
                {previewPath}
              </Text>
              {window.hsDesktop?.openPath && (
                <Button
                  size="small"
                  type="link"
                  icon={<FolderOpen size={13} />}
                  onClick={() => void handleOpenPath(previewPath)}
                  style={{ paddingInline: 4, flexShrink: 0 }}
                >
                  打开目录
                </Button>
              )}
            </div>
          );
        })()}
      </div>
      <Divider style={{ margin: '14px 0' }} />
      <div style={{ marginBottom: 12 }}>
        <div
          style={{
            display: 'flex',
            justifyContent: 'space-between',
            alignItems: 'center',
            flexWrap: 'wrap',
            gap: 8,
          }}
        >
          <Space size={6} wrap>
            <Text type="secondary" style={{ fontSize: 12 }}>
              HearthPilot 引擎源码（默认保留内置官方版）
            </Text>
            <Tag
              color={pilotInfo?.environment?.is_custom_pilot_root ? 'purple' : 'blue'}
              style={{ margin: 0, fontSize: 11 }}
            >
              {pilotInfo?.environment?.is_custom_pilot_root ? '自定义实验引擎' : '内置官方引擎'}
            </Tag>
          </Space>
          <Space size={6} wrap>
            <Button
              size="small"
              icon={<UploadSimple size={13} />}
              disabled={busy}
              onClick={() => {
                setZipFile(null);
                setZipCustomName('');
                setZipAutoBuild(true);
                setZipActivate(true);
                setZipModalOpen(true);
              }}
            >
              上传实验引擎 (.zip)
            </Button>
            <Button
              size="small"
              icon={<GitBranch size={13} />}
              disabled={busy}
              onClick={() => {
                setGitUrl('');
                setGitBranch('');
                setGitCustomName('');
                setGitAutoBuild(true);
                setGitActivate(true);
                setGitModalOpen(true);
              }}
            >
              Git 拉取分支
            </Button>
          </Space>
        </div>
        <Space.Compact style={{ width: '100%', marginTop: 6 }}>
          <Input
            placeholder="留空 = 使用内置官方 HearthPilot（或手选本地实验分支目录）"
            value={hpPilotRoot}
            onChange={(e) => setHpPilotRoot(e.target.value)}
          />
          {window.hsDesktop?.pickDirectory && (
            <Tooltip title="选择本地实验引擎文件夹">
              <Button icon={<FolderOpen size={14} />} onClick={handlePickPilotRoot}>
                浏览
              </Button>
            </Tooltip>
          )}
          {window.hsDesktop?.openPath && (hpPilotRoot || pilotInfo?.environment?.pilot_root) && (
            <Tooltip
              title={`在访达 / 资源管理器中打开：${hpPilotRoot || pilotInfo?.environment?.pilot_root}`}
            >
              <Button
                onClick={() =>
                  void handleOpenPath(hpPilotRoot || pilotInfo?.environment?.pilot_root || '')
                }
              >
                打开目录
              </Button>
            </Tooltip>
          )}
          {(hpPilotRoot || pilotInfo?.environment?.is_custom_pilot_root) && (
            <Button
              icon={<ArrowCounterClockwise size={13} />}
              disabled={busy}
              onClick={() => void handleSaveHearthPilot('')}
            >
              恢复内置
            </Button>
          )}
        </Space.Compact>

        {customEngines.length > 0 && (
          <div
            style={{
              marginTop: 8,
              display: 'flex',
              flexDirection: 'column',
              gap: 6,
            }}
          >
            {customEngines.map((eng) => {
              const enginePending = engineBusyId === eng.id;
              return (
                <div
                  key={eng.id}
                  style={{
                    display: 'flex',
                    alignItems: 'center',
                    justifyContent: 'space-between',
                    flexWrap: 'wrap',
                    gap: 8,
                    padding: '7px 10px',
                    borderRadius: 9,
                    background: eng.is_active ? 'rgba(114, 46, 209, 0.06)' : 'var(--hs-card-elevated)',
                    border: eng.is_active
                      ? '1px solid rgba(114, 46, 209, 0.35)'
                      : '1px solid var(--hs-shell-ring)',
                  }}
                >
                  <div style={{ minWidth: 0, flex: '1 1 200px' }}>
                    <Space size={5} wrap align="center">
                      <Text strong style={{ fontSize: 12.5 }}>
                        {eng.name}
                      </Text>
                      {eng.is_active && (
                        <Tag color="green" style={{ margin: 0, fontSize: 11 }}>
                          当前启用
                        </Tag>
                      )}
                      <Tag bordered={false} style={{ margin: 0, fontSize: 11 }}>
                        {eng.source_label}
                        {eng.branch ? ` · ${eng.branch}` : ''}
                      </Tag>
                      {eng.csharp_feature_diff && (
                        <Tooltip title="该实验分支改动了 C# AutoStoneWorker.cs 特征编码，启用此完整引擎即可完整对齐其权重特征">
                          <Tag bordered={false} color="purple" style={{ margin: 0, fontSize: 11 }}>
                            C# 特征扩展
                          </Tag>
                        </Tooltip>
                      )}
                      <Tag
                        bordered={false}
                        color={eng.dll_ready ? 'cyan' : 'warning'}
                        style={{ margin: 0, fontSize: 11 }}
                      >
                        {eng.dll_ready ? 'DLL 已就绪' : '待编译 DLL'}
                      </Tag>
                    </Space>
                    <div style={{ fontSize: 11.5, color: 'var(--hs-text-secondary)', marginTop: 2 }}>
                      内置权重 {eng.checkpoint_count} 个 · 体积 {eng.size_mb} MB
                    </div>
                  </div>
                  <Space size={4}>
                    {eng.is_active ? (
                      <Button
                        size="small"
                        loading={engineBusyId === '__builtin__'}
                      disabled={busy}
                        icon={<ArrowCounterClockwise size={13} />}
                        onClick={() => void handleActivateCustomEngine('')}
                      >
                        切回内置
                      </Button>
                    ) : (
                      <Button
                        size="small"
                        type="primary"
                        ghost
                      loading={enginePending}
                      disabled={busy}
                        icon={<CheckCircle size={13} />}
                        onClick={() => void handleActivateCustomEngine(eng.id)}
                      >
                        启用
                      </Button>
                    )}
                    {window.hsDesktop?.openPath && eng.root_path && (
                      <Tooltip title={`打开目录：${eng.root_path}`}>
                        <Button
                          size="small"
                          icon={<FolderOpen size={13} />}
                          onClick={() => void handleOpenPath(eng.root_path)}
                        />
                      </Tooltip>
                    )}
                    {eng.has_csproj && (
                      <Tooltip title="使用本机 .NET 10 重新编译该引擎的 Experiment.dll">
                        <Button
                          size="small"
                        loading={enginePending}
                        disabled={busy}
                          icon={<Hammer size={13} />}
                          onClick={() => void handleBuildCustomEngine(eng)}
                        >
                          {eng.dll_ready ? '重编' : '编译'}
                        </Button>
                      </Tooltip>
                    )}
                    <Popconfirm
                      title={`确认移除「${eng.name}」？`}
                      description={
                        eng.is_active
                          ? '当前正在使用此引擎，移除后将切回内置官方 HearthPilot。'
                          : '仅删除该独立目录，不影响内置官方引擎与已保存战绩。'
                      }
                      okText="确认移除"
                      cancelText="取消"
                      okButtonProps={{ danger: true }}
                      onConfirm={() => void handleDeleteCustomEngine(eng)}
                    >
                      <Button
                        size="small"
                        danger
                        disabled={busy}
                        icon={<Trash size={13} />}
                        aria-label={`移除 ${eng.name}`}
                      />
                    </Popconfirm>
                  </Space>
                </div>
              );
            })}
          </div>
        )}
      </div>

      <Row gutter={[12, 12]}>
        <Col xs={24} sm={11}>
          <Text type="secondary" style={{ fontSize: 12 }}>
            策略模型权重 (HearthPilot/checkpoints)
          </Text>
          <Select
            style={{ width: '100%', marginTop: 4 }}
            value={hpCheckpoint}
            onChange={setHpCheckpoint}
            options={[
              { value: '', label: '默认选用最新权重（推荐）' },
              ...(pilotInfo?.environment?.checkpoints || []).map((cp) => ({
                value: cp,
                label: cp,
              })),
            ]}
          />
        </Col>
        <Col xs={12} sm={7}>
          <Text type="secondary" style={{ fontSize: 12 }}>
            推理加速设备
          </Text>
          <Select
            style={{ width: '100%', marginTop: 4 }}
            value={hpDevice}
            onChange={setHpDevice}
            options={
              isWin
                ? [
                    { value: 'auto', label: '智能选择 (CUDA / CPU)' },
                    { value: 'cuda', label: '强制 NVIDIA CUDA' },
                    { value: 'cpu', label: '仅 CPU' },
                  ]
                : [
                    { value: 'auto', label: '智能选择 (Apple MPS)' },
                    { value: 'mps', label: '强制 Metal MPS' },
                    { value: 'cpu', label: '仅 CPU' },
                  ]
            }
          />
        </Col>
        <Col xs={12} sm={6}>
          <Text type="secondary" style={{ fontSize: 12 }}>
            EV 重排候选数
          </Text>
          <InputNumber
            style={{ width: '100%', marginTop: 4 }}
            min={1}
            max={12}
            value={hpEvTop}
            onChange={(v) => setHpEvTop(Number(v ?? 4))}
          />
        </Col>
      </Row>

      <div
        style={{
          marginTop: 12,
          display: 'flex',
          justifyContent: 'space-between',
          alignItems: 'center',
        }}
      >
        <Text type="secondary" style={{ fontSize: 12 }}>
          {pilotInfo?.environment?.summary || '内置 HearthPilot 策略层就绪'}
        </Text>
        <Button
          size="small"
          type="primary"
          ghost
          loading={savingHp}
          disabled={!pilotInfo || busy}
          onClick={() => void handleSaveHearthPilot()}
        >
          应用并热重载权重
        </Button>
      </div>

      <Modal
        open={zipModalOpen}
        title="上传 HearthPilot 实验引擎压缩包 (.zip)"
        onCancel={() => !zipBusy && setZipModalOpen(false)}
        onOk={() => void handleConfirmZipImport()}
        confirmLoading={zipBusy}
        okText={zipBusy ? '正在解压与编译…' : '开始导入'}
        cancelText="取消"
        width={520}
      >
        <div style={{ display: 'flex', flexDirection: 'column', gap: 14, marginTop: 8 }}>
          <Alert
            type="info"
            showIcon
            style={{ borderRadius: 10, fontSize: 12.5 }}
            message="实验引擎将解压到独立目录 data/custom_pilots/，不会覆盖内置官方 HearthPilot，随时可一键切回。"
          />
          <input
            ref={zipInputRef}
            type="file"
            accept=".zip"
            style={{ display: 'none' }}
            onChange={(e) => {
              const f = e.target.files?.[0] || null;
              setZipFile(f);
              if (f && !zipCustomName) {
                setZipCustomName(f.name.replace(/\.zip$/i, '').slice(0, 64));
              }
              e.target.value = '';
            }}
          />
          <button
            type="button"
            disabled={zipBusy}
            onClick={() => zipInputRef.current?.click()}
            style={{
              padding: '20px 16px',
              borderRadius: 12,
              border: '1.5px dashed var(--hs-shell-ring)',
              background: 'var(--hs-card-elevated)',
              textAlign: 'center',
              fontFamily: 'inherit',
              color: 'inherit',
              cursor: zipBusy ? 'not-allowed' : 'pointer',
            }}
          >
            <UploadSimple size={26} style={{ color: 'var(--hs-accent)', marginBottom: 6 }} />
            <div style={{ fontWeight: 600, fontSize: 13.5 }}>
              {zipFile ? zipFile.name : '点击选择本地 HearthPilot 实验分支 .zip 压缩包'}
            </div>
            <div style={{ fontSize: 12, color: 'var(--hs-text-secondary)', marginTop: 4 }}>
              需包含 exp/autostone_advisor_bridge.py（支持带顶层文件夹，如 HSTF 主厨德 训练版.zip）
            </div>
          </button>
          <div>
            <Text type="secondary" style={{ fontSize: 12 }}>
              显示名称（可选）
            </Text>
            <Input
              maxLength={64}
              style={{ marginTop: 4 }}
              placeholder="留空默认使用压缩包文件名"
              value={zipCustomName}
              onChange={(e) => setZipCustomName(e.target.value)}
            />
          </div>
          <Space direction="vertical" size={6}>
            <Checkbox checked={zipAutoBuild} onChange={(e) => setZipAutoBuild(e.target.checked)}>
              缺少 Experiment.dll 时按需使用 .NET 10 编译（并离线补齐 SabberStone XML）
            </Checkbox>
            <Checkbox checked={zipActivate} onChange={(e) => setZipActivate(e.target.checked)}>
              导入完成后立即切换启用该实验引擎
            </Checkbox>
          </Space>
        </div>
      </Modal>

      {/* Modal 2: Clone Custom HearthPilot Engine from Git URL */}
      <Modal
        open={gitModalOpen}
        title="从 Git 仓库拉取 HearthPilot 实验分支"
        onCancel={() => !gitBusy && setGitModalOpen(false)}
        onOk={() => void handleConfirmGitClone()}
        confirmLoading={gitBusy}
        okText={gitBusy ? '正在拉取与编译…' : '开始拉取'}
        cancelText="取消"
        width={540}
      >
        <div style={{ display: 'flex', flexDirection: 'column', gap: 14, marginTop: 8 }}>
          <Alert
            type="info"
            showIcon
            style={{ borderRadius: 10, fontSize: 12.5 }}
            message="支持直接粘贴 GitHub / Gitee 仓库或分支页面链接（例如含 /tree/native-sampling），将克隆至独立目录并补齐 XML 与编译 Experiment.dll，不影响内置官方版。"
          />
          <div>
            <Text type="secondary" style={{ fontSize: 12 }}>
              Git 仓库或分支链接
            </Text>
            <Input
              style={{ marginTop: 4 }}
              placeholder="例如：https://github.com/Jassy930/HearthPilot/tree/native-sampling"
              value={gitUrl}
              onChange={(e) => setGitUrl(e.target.value)}
            />
          </div>
          <Row gutter={12}>
            <Col span={12}>
              <Text type="secondary" style={{ fontSize: 12 }}>
                指定分支（可选，/tree/ 链接将智能识别）
              </Text>
              <Input
                style={{ marginTop: 4 }}
                placeholder="留空则使用默认或链接中的分支"
                value={gitBranch}
                onChange={(e) => setGitBranch(e.target.value)}
              />
            </Col>
            <Col span={12}>
              <Text type="secondary" style={{ fontSize: 12 }}>
                显示名称（可选）
              </Text>
              <Input
                maxLength={64}
                style={{ marginTop: 4 }}
                placeholder="留空默认使用仓库/分支名"
                value={gitCustomName}
                onChange={(e) => setGitCustomName(e.target.value)}
              />
            </Col>
          </Row>
          <Space direction="vertical" size={6}>
            <Checkbox checked={gitAutoBuild} onChange={(e) => setGitAutoBuild(e.target.checked)}>
              拉取后补齐 XML 并编译 Experiment.dll（首次编译约需 10–30 秒）
            </Checkbox>
            <Checkbox checked={gitActivate} onChange={(e) => setGitActivate(e.target.checked)}>
              拉取完成后立即切换启用该实验引擎
            </Checkbox>
          </Space>
        </div>
      </Modal>
    </Modal>
  );
}
