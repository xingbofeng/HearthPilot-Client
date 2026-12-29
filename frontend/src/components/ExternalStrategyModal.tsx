import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Alert,
  App as AntdApp,
  Button,
  Divider,
  Input,
  InputNumber,
  Modal,
  Popconfirm,
  Select,
  Space,
  Switch,
  Tabs,
  Tag,
  Typography,
} from 'antd';
import {
  ArrowsClockwise,
  CheckCircle,
  CloudArrowUp,
  Code,
  Copy,
  Flask,
  FolderOpen,
  Globe,
  Lightning,
  PlugsConnected,
  Robot,
  Sword,
  Trash,
} from '@phosphor-icons/react';
import { api } from '../api';
import type {
  AgentStatusResponse,
  ExternalPluginItem,
  PluginDryRunResponse,
  PluginSimEvalResponse,
  PluginsOverviewResponse,
  SampleMatchSummary,
} from '../types';

const { Text } = Typography;

interface ExternalStrategyModalProps {
  open: boolean;
  activeStrategyKey: string;
  disabled?: boolean;
  onClose: () => void;
  onSelectStrategy: (strategyKey: string) => Promise<void>;
  onRefreshStatus: () => Promise<void>;
}

export const ExternalStrategyModal: React.FC<ExternalStrategyModalProps> = ({
  open,
  activeStrategyKey,
  disabled = false,
  onClose,
  onSelectStrategy,
  onRefreshStatus,
}) => {
  const { message } = AntdApp.useApp();
  const [activeTab, setActiveTab] = useState<string>('mounted');
  const [loading, setLoading] = useState<boolean>(false);
  const [busyKey, setBusyKey] = useState<string | null>(null);
  const [overview, setOverview] = useState<PluginsOverviewResponse | null>(null);
  const [agentStatus, setAgentStatus] = useState<AgentStatusResponse | null>(null);
  const [recentSamples, setRecentSamples] = useState<SampleMatchSummary[]>([]);

  // Local directory / zip / scaffold state
  const [localDirPath, setLocalDirPath] = useState<string>('');
  const zipInputRef = useRef<HTMLInputElement | null>(null);
  const [scaffoldDir, setScaffoldDir] = useState<string>('');
  const [scaffoldId, setScaffoldId] = useState<string>('custom.my-policy');
  const [scaffoldName, setScaffoldName] = useState<string>('我的实验策略');
  const [scaffoldTemplate, setScaffoldTemplate] = useState<'rule' | 'llm'>('rule');

  // Remote HTTP state
  const [httpId, setHttpId] = useState<string>('remote-agent');
  const [httpName, setHttpName] = useState<string>('远程推理策略');
  const [httpUrl, setHttpUrl] = useState<string>('');
  const [httpTimeoutMs, setHttpTimeoutMs] = useState<number>(4000);
  const [httpDeckName, setHttpDeckName] = useState<string>('');

  // Playground & FasterStone Paired Sim Eval state
  const [playgroundTarget, setPlaygroundTarget] = useState<string>('rule:tempo');
  const [playgroundMatchId, setPlaygroundMatchId] = useState<string>('');
  const [dryRunResult, setDryRunResult] = useState<PluginDryRunResponse | null>(null);

  const [evalStratA, setEvalStratA] = useState<string>('rule:tempo');
  const [evalStratB, setEvalStratB] = useState<string>('heuristic');
  const [evalDeck1, setEvalDeck1] = useState<string>('打脸法');
  const [evalDeck2, setEvalDeck2] = useState<string>('艾雅贼');
  const [evalSeeds, setEvalSeeds] = useState<number>(6);
  const [simEvalResult, setSimEvalResult] = useState<PluginSimEvalResponse | null>(null);

  const fetchAll = useCallback(async () => {
    setLoading(true);
    try {
      const [plugRes, agRes, sampRes] = await Promise.all([
        api.getPlugins(),
        api.getAgentStatus().catch(() => null),
        api.listSamples({ limit: 15 }).catch(() => null),
      ]);
      if (plugRes.ok) {
        setOverview(plugRes);
      } else if (plugRes.error) {
        message.error(plugRes.error);
      }
      if (agRes?.ok) {
        setAgentStatus(agRes);
      }
      if (sampRes?.ok && Array.isArray(sampRes.items)) {
        setRecentSamples(sampRes.items);
      }
    } catch (err) {
      message.error(err instanceof Error ? err.message : '加载开放策略中心失败');
    } finally {
      setLoading(false);
    }
  }, [message]);

  useEffect(() => {
    if (open) {
      void fetchAll();
    }
  }, [open, fetchAll]);

  const plugins: ExternalPluginItem[] = useMemo(() => overview?.plugins || [], [overview]);

  const strategyChoices = useMemo(() => {
    const items: Array<{ value: string; label: string }> = [];
    for (const p of plugins) {
      items.push({ value: p.key, label: `外部策略 · ${p.name} (v${p.version})` });
    }
    for (const r of overview?.builtin_rules || []) {
      items.push({ value: r.key, label: `内置规则 · ${r.label}` });
    }
    if (!items.some((x) => x.value === 'rule:tempo')) {
      items.push({ value: 'rule:tempo', label: '内置规则 · 节奏中速' });
    }
    return items;
  }, [plugins, overview]);

  const copyText = async (text: string, tip: string) => {
    try {
      await navigator.clipboard.writeText(text);
      message.success(tip);
    } catch {
      message.error('复制失败，请手动选中文本复制');
    }
  };

  const handleBrowseLocalDir = async (setter: (p: string) => void, title: string) => {
    if (!window.hsDesktop?.pickDirectory) return;
    const picked = await window.hsDesktop.pickDirectory(title);
    if (picked) setter(picked);
  };

  const handleMountLocalDir = async () => {
    const trimmed = localDirPath.trim();
    if (!trimmed) {
      message.warning('请输入包含 hpc.toml 的本地策略目录绝对路径');
      return;
    }
    setBusyKey('mount_dir');
    try {
      const res = await api.mountLocalPluginDir(trimmed, true);
      if (!res.ok) {
        message.error(res.error || '挂载本地目录失败');
        return;
      }
      setOverview(res);
      message.success(res.message || '本地策略已挂载（独立子进程隔离运行）');
      await onRefreshStatus();
      setActiveTab('mounted');
    } catch (err) {
      message.error(err instanceof Error ? err.message : '挂载本地目录异常');
    } finally {
      setBusyKey(null);
    }
  };

  const handleScaffoldPlugin = async () => {
    if (!scaffoldDir.trim() || !scaffoldId.trim()) {
      message.warning('请填写策略工程目标目录与策略 ID');
      return;
    }
    setBusyKey('scaffold');
    try {
      const res = await api.scaffoldPlugin({
        target_dir: scaffoldDir.trim(),
        strategy_id: scaffoldId.trim(),
        name: scaffoldName.trim() || scaffoldId.trim(),
        template: scaffoldTemplate,
        mount: true,
      });
      if (!res.ok) {
        message.error(res.error || '生成策略脚手架失败');
        return;
      }
      message.success(`已创建并挂载 v1.1 策略工程：${res.root_dir}`);
      await fetchAll();
      await onRefreshStatus();
      if (res.plugin?.key) {
        setPlaygroundTarget(res.plugin.key);
        setEvalStratA(res.plugin.key);
      }
      setActiveTab('mounted');
    } catch (err) {
      message.error(err instanceof Error ? err.message : '生成脚手架异常');
    } finally {
      setBusyKey(null);
    }
  };

  const handleZipPicked = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    e.target.value = '';
    if (!file) return;
    setBusyKey('import_zip');
    try {
      const res = await api.importPluginZip(file, true);
      if (!res.ok) {
        message.error(res.error || '导入压缩包失败');
        return;
      }
      setOverview(res);
      message.success(res.message || `已安全导入并挂载 ${file.name}`);
      await onRefreshStatus();
      setActiveTab('mounted');
    } catch (err) {
      message.error(err instanceof Error ? err.message : '导入策略包异常');
    } finally {
      setBusyKey(null);
    }
  };

  const handleMountHttp = async () => {
    if (!httpId.trim() || !httpUrl.trim()) {
      message.warning('请填写策略 ID 与远程 HTTP 地址');
      return;
    }
    setBusyKey('mount_http');
    try {
      const res = await api.mountRemoteHttpPlugin({
        id: httpId.trim(),
        name: httpName.trim() || httpId.trim(),
        url: httpUrl.trim(),
        timeout_ms: httpTimeoutMs,
        deck_name: httpDeckName.trim(),
        activate: true,
      });
      if (!res.ok) {
        message.error(res.error || '挂载远程策略失败');
        return;
      }
      setOverview(res);
      message.success(res.message || '远程 HTTP 策略已挂载');
      await onRefreshStatus();
      setActiveTab('mounted');
    } catch (err) {
      message.error(err instanceof Error ? err.message : '挂载远程策略异常');
    } finally {
      setBusyKey(null);
    }
  };

  const handleReload = async (key: string) => {
    setBusyKey(`reload:${key}`);
    try {
      const res = await api.reloadPlugin(key);
      if (!res.ok) {
        message.error(res.error || '热重载失败');
        return;
      }
      message.success(res.message || '已热重载外部策略子进程');
      await fetchAll();
      await onRefreshStatus();
    } finally {
      setBusyKey(null);
    }
  };

  const handleRemove = async (key: string) => {
    setBusyKey(`remove:${key}`);
    try {
      const res = await api.removePlugin(key, true);
      if (!res.ok) {
        message.error(res.error || '卸载失败');
        return;
      }
      setOverview(res);
      message.success(res.message || '已卸载外部策略');
      await onRefreshStatus();
    } finally {
      setBusyKey(null);
    }
  };

  const handleDryRun = async () => {
    if (!playgroundTarget.trim()) {
      message.warning('请选择或输入要测试的策略');
      return;
    }
    setBusyKey('dry_run');
    setDryRunResult(null);
    try {
      const res = await api.dryRunPlugin({
        strategy: playgroundTarget.trim(),
        match_id: playgroundMatchId || undefined,
        include_card_text: true,
      });
      setDryRunResult(res);
      if (!res.ok) {
        message.error(res.error || '单帧测试失败');
      }
    } catch (err) {
      message.error(err instanceof Error ? err.message : '单帧测试请求异常');
    } finally {
      setBusyKey(null);
    }
  };

  const handleSimEval = async () => {
    if (!evalStratA.trim()) {
      message.warning('请选择待测策略 A');
      return;
    }
    setBusyKey('sim_eval');
    setSimEvalResult(null);
    try {
      const res = await api.simEvalPlugin({
        strategy_a: evalStratA.trim(),
        strategy_b: evalStratB.trim() || 'heuristic',
        deck1: evalDeck1.trim() || '打脸法',
        deck2: evalDeck2.trim() || '艾雅贼',
        seeds: evalSeeds,
      });
      setSimEvalResult(res);
      if (!res.ok) {
        message.error(res.error || 'FasterStone 配对评测失败');
      }
    } catch (err) {
      message.error(err instanceof Error ? err.message : 'FasterStone 配对评测请求异常');
    } finally {
      setBusyKey(null);
    }
  };

  const handleToggleLiveAgent = async (checked: boolean, activateNow = false) => {
    setBusyKey('agent_gate');
    try {
      const res = await api.saveAgentConfig({
        live_agent_enabled: checked,
        activate_strategy: activateNow,
      });
      if (!res.ok) {
        message.error(res.error || '更新 Agent 步进门禁失败');
        return;
      }
      setAgentStatus(res);
      if (res.message) message.success(res.message);
      await onRefreshStatus();
    } catch (err) {
      message.error(err instanceof Error ? err.message : '更新 Agent 门禁异常');
    } finally {
      setBusyKey(null);
    }
  };

  const liveAgentKey = agentStatus?.live_agent_strategy_key || 'agent:interactive';
  const isLiveAgentActive = activeStrategyKey === liveAgentKey;

  return (
    <Modal
      open={open}
      onCancel={onClose}
      footer={null}
      width={800}
      title={
        <Space size={8}>
          <PlugsConnected size={18} weight="bold" style={{ color: 'var(--hs-accent)' }} />
          <span>开放策略中心 & Coding Agent 联动（Protocol v1.1）</span>
        </Space>
      }
    >
      <input
        ref={zipInputRef}
        type="file"
        accept=".zip"
        style={{ display: 'none' }}
        onChange={(e) => void handleZipPicked(e)}
      />

      <Tabs
        activeKey={activeTab}
        onChange={setActiveTab}
        items={[
          {
            key: 'mounted',
            label: `已挂载策略 (${plugins.length})`,
            children: (
              <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
                <Text type="secondary" style={{ fontSize: 12.5 }}>
                  所有外部插件均按 <code>hpc-protocol v1.1</code> 以独立子进程隔离运行（零静默替打、实体 ID 防漂移重定位），100% 共享现有操作层与只读悬浮窗。
                </Text>

                <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                  {plugins.length === 0 && (
                    <div
                      style={{
                        padding: '18px 16px',
                        borderRadius: 10,
                        border: '1px dashed var(--hs-shell-ring)',
                        textAlign: 'center',
                      }}
                    >
                      <Text type="secondary" style={{ fontSize: 12.5 }}>
                        尚未挂载外部策略插件。可切换到「本地挂载 / 脚手架」创建规则或大模型策略模板，或在「Coding Agent (MCP)」页接入 Claude Code / Codex / Antigravity。
                      </Text>
                    </div>
                  )}
                  {plugins.map((p) => {
                    const isActive = activeStrategyKey === p.key;
                    return (
                      <div
                        key={p.key}
                        style={{
                          padding: '10px 12px',
                          borderRadius: 10,
                          border: `1px solid ${isActive ? 'var(--hs-accent)' : 'var(--hs-shell-ring)'}`,
                          display: 'flex',
                          alignItems: 'center',
                          justifyContent: 'space-between',
                          gap: 10,
                        }}
                      >
                        <div style={{ minWidth: 0 }}>
                          <Space size={6} wrap>
                            <Text strong>{p.name}</Text>
                            <Tag bordered={false} color={p.source_type === 'http' ? 'purple' : 'blue'}>
                              {p.source_type === 'http' ? 'HTTP' : `v${p.version}`}
                            </Tag>
                            {isActive && (
                              <Tag bordered={false} color="success" icon={<CheckCircle size={12} />}>
                                当前生效
                              </Tag>
                            )}
                          </Space>
                          <div>
                            <Text type="secondary" style={{ fontSize: 11.5 }} ellipsis>
                              {p.location}
                            </Text>
                          </div>
                        </div>
                        <Space size={6} wrap>
                          <Button
                            size="small"
                            type={isActive ? 'default' : 'primary'}
                            disabled={disabled || isActive}
                            onClick={() => void onSelectStrategy(p.key)}
                          >
                            {isActive ? '已选用' : '启用'}
                          </Button>
                          <Button
                            size="small"
                            icon={<Flask size={13} />}
                            onClick={() => {
                              setPlaygroundTarget(p.key);
                              setEvalStratA(p.key);
                              setActiveTab('playground');
                            }}
                          >
                            沙盒 / 评测
                          </Button>
                          {p.source_type !== 'http' && (
                            <Button
                              size="small"
                              icon={<ArrowsClockwise size={13} />}
                              loading={busyKey === `reload:${p.key}`}
                              onClick={() => void handleReload(p.key)}
                            >
                              热重载
                            </Button>
                          )}
                          <Popconfirm
                            title={`确认卸载 ${p.name}？`}
                            onConfirm={() => void handleRemove(p.key)}
                          >
                            <Button
                              size="small"
                              danger
                              icon={<Trash size={13} />}
                              loading={busyKey === `remove:${p.key}`}
                            />
                          </Popconfirm>
                        </Space>
                      </div>
                    );
                  })}
                </div>
              </div>
            ),
          },
          {
            key: 'local',
            label: '本地挂载 / 脚手架',
            children: (
              <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
                <div>
                  <Text strong>挂载包含 hpc.toml 的本地策略目录</Text>
                  <div style={{ display: 'flex', gap: 8, marginTop: 8 }}>
                    <Input
                      value={localDirPath}
                      onChange={(e) => setLocalDirPath(e.target.value)}
                      placeholder="/path/to/my-hearthstone-policy"
                    />
                    {typeof window !== 'undefined' && window.hsDesktop?.pickDirectory && (
                      <Button
                        onClick={() =>
                          void handleBrowseLocalDir(setLocalDirPath, '选择包含 hpc.toml 的本地策略目录')
                        }
                      >
                        浏览…
                      </Button>
                    )}
                    <Button
                      type="primary"
                      icon={<FolderOpen size={14} />}
                      loading={busyKey === 'mount_dir'}
                      onClick={() => void handleMountLocalDir()}
                    >
                      挂载并启用
                    </Button>
                  </div>
                  {overview?.template_dir && (
                    <Button
                      type="link"
                      size="small"
                      style={{
                        paddingLeft: 0,
                        marginTop: 4,
                        maxWidth: '100%',
                        overflow: 'hidden',
                        textOverflow: 'ellipsis',
                        whiteSpace: 'nowrap',
                        display: 'inline-block',
                        textAlign: 'left',
                      }}
                      title={overview.template_dir}
                      onClick={() => setLocalDirPath(overview.template_dir || '')}
                    >
                      填入内置模板目录：{overview.template_dir}
                    </Button>
                  )}
                </div>

                <div>
                  <Text strong>或导入第三方策略压缩包（.zip，含 Zip Slip 安全校验）</Text>
                  <div style={{ marginTop: 8 }}>
                    <Button
                      icon={<CloudArrowUp size={15} />}
                      loading={busyKey === 'import_zip'}
                      onClick={() => zipInputRef.current?.click()}
                    >
                      选择 .zip 策略包导入
                    </Button>
                  </div>
                </div>

                <Divider style={{ margin: '4px 0' }} />

                <div>
                  <Space size={6}>
                    <Code size={15} weight="bold" />
                    <Text strong>一键初始化 Protocol v1.1 策略工程脚手架</Text>
                  </Space>
                  <div style={{ display: 'flex', flexDirection: 'column', gap: 8, marginTop: 8 }}>
                    <div style={{ display: 'flex', gap: 8 }}>
                      <Input
                        value={scaffoldDir}
                        onChange={(e) => setScaffoldDir(e.target.value)}
                        placeholder="生成目标空目录路径，如 /path/to/my-llm-policy"
                      />
                      {typeof window !== 'undefined' && window.hsDesktop?.pickDirectory && (
                        <Button
                          onClick={() =>
                            void handleBrowseLocalDir(setScaffoldDir, '选择用于生成策略脚手架的目录')
                          }
                        >
                          选择目录…
                        </Button>
                      )}
                    </div>
                    <Space wrap size={8}>
                      <Input
                        addonBefore="策略 ID"
                        style={{ width: 230 }}
                        value={scaffoldId}
                        onChange={(e) => setScaffoldId(e.target.value)}
                      />
                      <Input
                        addonBefore="名称"
                        style={{ width: 200 }}
                        value={scaffoldName}
                        onChange={(e) => setScaffoldName(e.target.value)}
                      />
                      <Select
                        style={{ width: 220 }}
                        value={scaffoldTemplate}
                        onChange={(v) => setScaffoldTemplate(v)}
                        options={[
                          { value: 'rule', label: '规则/树搜索模板 (rule)' },
                          { value: 'llm', label: '大模型模板 (OpenAI 兼容接口)' },
                        ]}
                      />
                      <Button
                        type="primary"
                        loading={busyKey === 'scaffold'}
                        onClick={() => void handleScaffoldPlugin()}
                      >
                        生成并挂载
                      </Button>
                    </Space>
                  </div>
                </div>
              </div>
            ),
          },
          {
            key: 'playground',
            label: '沙盒测试 & 模拟器评测',
            children: (
              <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
                <div
                  style={{
                    padding: '12px 14px',
                    borderRadius: 10,
                    border: '1px solid var(--hs-shell-ring)',
                    display: 'flex',
                    flexDirection: 'column',
                    gap: 10,
                  }}
                >
                  <Space size={6}>
                    <Flask size={16} weight="bold" style={{ color: 'var(--hs-accent)' }} />
                    <Text strong>单帧真实盘面调试沙盒（SDK Playground）</Text>
                  </Space>
                  <Space wrap size={8}>
                    <Select
                      style={{ width: 240 }}
                      value={playgroundTarget}
                      onChange={setPlaygroundTarget}
                      options={strategyChoices}
                    />
                    <Select
                      allowClear
                      placeholder="使用内置标准中盘测试帧（或选历史样本）"
                      style={{ width: 300 }}
                      value={playgroundMatchId || undefined}
                      onChange={(v) => setPlaygroundMatchId(v || '')}
                      options={recentSamples.map((s) => ({
                        value: s.match_id,
                        label: `${s.my_class_zh} vs ${s.opp_class_zh} (${s.turns}T · ${s.match_id.slice(-6)})`,
                      }))}
                    />
                    <Button
                      type="primary"
                      icon={<Lightning size={14} />}
                      loading={busyKey === 'dry_run'}
                      onClick={() => void handleDryRun()}
                    >
                      发送单帧测试
                    </Button>
                  </Space>

                  {dryRunResult && (
                    <div
                      style={{
                        padding: '10px 12px',
                        borderRadius: 8,
                        background: 'var(--hs-card-elevated)',
                        border: '1px solid var(--hs-shell-ring)',
                        fontSize: 12,
                        display: 'flex',
                        flexDirection: 'column',
                        gap: 6,
                      }}
                    >
                      {dryRunResult.ok ? (
                        <>
                          <Space size={8} wrap>
                            <Tag bordered={false} color={dryRunResult.action_is_legal ? 'success' : 'error'}>
                              {dryRunResult.action_is_legal ? '合法动作校验通过' : '动作不合法'}
                            </Tag>
                            <Tag bordered={false} color="processing">
                              延迟 {dryRunResult.latency_ms} ms
                            </Tag>
                            <Tag bordered={false}>
                              可选合法动作 {dryRunResult.legal_actions_count} 项
                            </Tag>
                            <Text type="secondary" style={{ fontSize: 11.5 }}>
                              帧源：{dryRunResult.obs_source}（{dryRunResult.obs_summary?.state_fingerprint}）
                            </Text>
                          </Space>
                          <div>
                            <Text strong>策略输出动作：</Text>{' '}
                            <Text code>{dryRunResult.mapped_action_preview}</Text>
                            {dryRunResult.trace?.winrate != null && (
                              <Text type="secondary">
                                {' '}
                                · 预估胜率 {(Number(dryRunResult.trace.winrate) * 100).toFixed(1)}%
                              </Text>
                            )}
                          </div>
                          {dryRunResult.trace?.reason && (
                            <div>
                              <Text type="secondary">推理说明：</Text>
                              <Text>{dryRunResult.trace.reason}</Text>
                            </div>
                          )}
                          {!dryRunResult.action_is_legal && dryRunResult.legality_error && (
                            <Text type="danger">校验失败原因：{dryRunResult.legality_error}</Text>
                          )}
                          {dryRunResult.stderr_tail && dryRunResult.stderr_tail.length > 0 && (
                            <pre
                              style={{
                                margin: 0,
                                padding: 8,
                                maxHeight: 110,
                                overflow: 'auto',
                                borderRadius: 6,
                                fontSize: 11,
                              }}
                            >
                              {dryRunResult.stderr_tail.join('\n')}
                            </pre>
                          )}
                        </>
                      ) : (
                        <Text type="danger">
                          [{dryRunResult.error_code || 'ERROR'}] {dryRunResult.error}
                        </Text>
                      )}
                    </div>
                  )}
                </div>

                <div
                  style={{
                    padding: '12px 14px',
                    borderRadius: 10,
                    border: '1px solid var(--hs-shell-ring)',
                    display: 'flex',
                    flexDirection: 'column',
                    gap: 10,
                  }}
                >
                  <Space size={6}>
                    <Sword size={16} weight="bold" style={{ color: 'var(--hs-accent)' }} />
                    <Text strong>FasterStone (.NET 10) 外部策略同种子镜像配对评测</Text>
                  </Space>
                  <Space wrap size={8}>
                    <Select
                      style={{ width: 210 }}
                      value={evalStratA}
                      onChange={setEvalStratA}
                      options={strategyChoices}
                    />
                    <Text type="secondary">VS</Text>
                    <Select
                      style={{ width: 210 }}
                      value={evalStratB}
                      onChange={setEvalStratB}
                      options={[
                        { value: 'heuristic', label: 'FasterStone 内置启发式基线' },
                        ...strategyChoices,
                      ]}
                    />
                  </Space>
                  <Space wrap size={8}>
                    <Input
                      addonBefore="套牌 1"
                      style={{ width: 170 }}
                      value={evalDeck1}
                      onChange={(e) => setEvalDeck1(e.target.value)}
                    />
                    <Input
                      addonBefore="套牌 2"
                      style={{ width: 170 }}
                      value={evalDeck2}
                      onChange={(e) => setEvalDeck2(e.target.value)}
                    />
                    <Space size={4}>
                      <Text type="secondary" style={{ fontSize: 12 }}>
                        种子对数
                      </Text>
                      <InputNumber
                        min={2}
                        max={50}
                        value={evalSeeds}
                        onChange={(v) => setEvalSeeds(Number(v || 6))}
                      />
                    </Space>
                    <Button
                      type="primary"
                      loading={busyKey === 'sim_eval'}
                      onClick={() => void handleSimEval()}
                    >
                      开始同种子对决 ({evalSeeds * 2} 局)
                    </Button>
                  </Space>

                  {simEvalResult && (
                    <div
                      style={{
                        padding: '10px 12px',
                        borderRadius: 8,
                        background: 'var(--hs-card-elevated)',
                        border: '1px solid var(--hs-shell-ring)',
                        fontSize: 12,
                      }}
                    >
                      {simEvalResult.ok ? (
                        <Space size={10} wrap>
                          <Tag bordered={false} color="success">
                            总胜率 {((simEvalResult.win_rate || 0) * 100).toFixed(1)}% ({simEvalResult.wins}胜{' '}
                            {simEvalResult.losses}负)
                          </Tag>
                          <Tag bordered={false} color="processing">
                            先手 {((simEvalResult.first_seat_win_rate || 0) * 100).toFixed(1)}% / 后手{' '}
                            {((simEvalResult.second_seat_win_rate || 0) * 100).toFixed(1)}%
                          </Tag>
                          {simEvalResult.wilson_95_ci && (
                            <Tag bordered={false}>
                              95% CI [{(simEvalResult.wilson_95_ci[0] * 100).toFixed(1)}%,{' '}
                              {(simEvalResult.wilson_95_ci[1] * 100).toFixed(1)}%]
                            </Tag>
                          )}
                          <Tag bordered={false} color="purple">
                            McNemar p = {simEvalResult.mcnemar_p_value}
                          </Tag>
                          <Text type="secondary">
                            耗时 {simEvalResult.elapsed_sec}s（均 {simEvalResult.avg_turns} 回合）
                          </Text>
                        </Space>
                      ) : (
                        <Text type="danger">
                          [{simEvalResult.error_code || 'ERROR'}] {simEvalResult.error}
                        </Text>
                      )}
                    </div>
                  )}
                </div>
              </div>
            ),
          },
          {
            key: 'agent',
            label: 'Coding Agent (MCP)',
            children: (
              <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
                <Alert
                  type="info"
                  showIcon
                  message="本地无端口 MCP 服务（Protocol v1.1 · 零网络端口 · 零烧绳替打）"
                  description="支持 Claude Code、Codex、Cursor 与 Antigravity 通过 stdio 挂载 hpc mcp：离线可检索错题库、查询权威卡表、干跑校验与调用 FasterStone 跑配对评测；开启下方门禁后可通过私有 Unix Socket / Named Pipe 实时步进驱动操作层与只读浮窗。"
                />

                <div
                  style={{
                    padding: '12px 14px',
                    borderRadius: 10,
                    border: `1px solid ${
                      agentStatus?.live_agent_enabled ? 'var(--hs-accent)' : 'var(--hs-shell-ring)'
                    }`,
                    display: 'flex',
                    alignItems: 'center',
                    justifyContent: 'space-between',
                    gap: 12,
                    flexWrap: 'wrap',
                  }}
                >
                  <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
                    <Space size={8}>
                      <Robot size={17} weight="bold" style={{ color: 'var(--hs-accent)' }} />
                      <Text strong>允许本地 MCP Agent 步进接入（agent:interactive）</Text>
                      <Tag
                        bordered={false}
                        color={agentStatus?.broker?.decision_pending ? 'warning' : 'default'}
                      >
                        状态：{agentStatus?.broker?.status || 'IDLE'}
                      </Tag>
                    </Space>
                    <Text type="secondary" style={{ fontSize: 12 }}>
                      严格遵循 v1.1 协议：Agent 未提交动作前操作层绝不暗中调用内置规则替打；炉石端自然换回合或按下 Ctrl+Q 急停时旧令牌立即作废。
                    </Text>
                  </div>
                  <Space size={10}>
                    <Switch
                      checked={Boolean(agentStatus?.live_agent_enabled)}
                      loading={busyKey === 'agent_gate'}
                      onChange={(checked) => void handleToggleLiveAgent(checked, false)}
                    />
                    {agentStatus?.live_agent_enabled && (
                      <Button
                        size="small"
                        type={isLiveAgentActive ? 'default' : 'primary'}
                        disabled={disabled || isLiveAgentActive}
                        onClick={() => void onSelectStrategy(liveAgentKey)}
                      >
                        {isLiveAgentActive ? '当前已选为步进源' : '设为当前评测策略'}
                      </Button>
                    )}
                  </Space>
                </div>

                {agentStatus?.mcp_snippets && (
                  <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
                    <div>
                      <div
                        style={{
                          display: 'flex',
                          justifyContent: 'space-between',
                          alignItems: 'center',
                          marginBottom: 4,
                        }}
                      >
                        <Text strong style={{ fontSize: 12.5 }}>
                          1. Claude Code 一键挂载命令
                        </Text>
                        <Button
                          size="small"
                          icon={<Copy size={13} />}
                          onClick={() =>
                            void copyText(
                              agentStatus.mcp_snippets.claude_code_cli,
                              '已复制 Claude Code MCP 挂载命令'
                            )
                          }
                        >
                          复制命令
                        </Button>
                      </div>
                      <Input.TextArea
                        readOnly
                        autoSize={{ minRows: 2, maxRows: 3 }}
                        value={agentStatus.mcp_snippets.claude_code_cli}
                        style={{ fontFamily: 'var(--hs-font-mono)', fontSize: 11.5 }}
                      />
                    </div>

                    <div>
                      <div
                        style={{
                          display: 'flex',
                          justifyContent: 'space-between',
                          alignItems: 'center',
                          marginBottom: 4,
                        }}
                      >
                        <Text strong style={{ fontSize: 12.5 }}>
                          2. 通用 mcpServers JSON（Cursor / Codex / Antigravity）
                        </Text>
                        <Button
                          size="small"
                          icon={<Copy size={13} />}
                          onClick={() =>
                            void copyText(
                              agentStatus.mcp_snippets.mcp_servers_json,
                              '已复制 mcpServers JSON 配置'
                            )
                          }
                        >
                          复制 JSON
                        </Button>
                      </div>
                      <Input.TextArea
                        readOnly
                        autoSize={{ minRows: 5, maxRows: 9 }}
                        value={agentStatus.mcp_snippets.mcp_servers_json}
                        style={{ fontFamily: 'var(--hs-font-mono)', fontSize: 11.5 }}
                      />
                    </div>
                  </div>
                )}
              </div>
            ),
          },
          {
            key: 'http',
            label: '远程 HTTP',
            children: (
              <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
                <Input
                  addonBefore="策略 ID"
                  value={httpId}
                  onChange={(e) => setHttpId(e.target.value)}
                  placeholder="remote-agent"
                />
                <Input
                  addonBefore="显示名称"
                  value={httpName}
                  onChange={(e) => setHttpName(e.target.value)}
                />
                <Input
                  addonBefore="决策接口"
                  value={httpUrl}
                  onChange={(e) => setHttpUrl(e.target.value)}
                  placeholder="http://127.0.0.1:9009/v1/decide"
                />
                <Space>
                  <Text type="secondary">超时 (ms)</Text>
                  <InputNumber
                    min={300}
                    max={30000}
                    step={500}
                    value={httpTimeoutMs}
                    onChange={(v) => setHttpTimeoutMs(Number(v || 4000))}
                  />
                  <Input
                    value={httpDeckName}
                    onChange={(e) => setHttpDeckName(e.target.value)}
                    placeholder="可选卡组名"
                    style={{ width: 200 }}
                  />
                </Space>
                <div>
                  <Button
                    type="primary"
                    icon={<Globe size={15} />}
                    loading={busyKey === 'mount_http'}
                    onClick={() => void handleMountHttp()}
                  >
                    挂载远程策略并启用
                  </Button>
                </div>
              </div>
            ),
          },
        ]}
      />
      {loading && (
        <Text type="secondary" style={{ fontSize: 12 }}>
          正在同步开放策略与 Agent 通道状态...
        </Text>
      )}
    </Modal>
  );
};
