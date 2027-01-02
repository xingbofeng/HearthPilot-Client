import React from 'react';
import ReactDOM from 'react-dom/client';
import { App } from './App';
import { ControlPillOverlay } from './components/ControlPillOverlay';
import { MatchOverlay } from './components/MatchOverlay';
import { TrackerOverlay } from './components/TrackerOverlay';
import './styles.css';

interface RootErrorBoundaryState {
  error: Error | null;
  componentStack: string;
}

class RootErrorBoundary extends React.Component<
  { children: React.ReactNode },
  RootErrorBoundaryState
> {
  state: RootErrorBoundaryState = { error: null, componentStack: '' };

  static getDerivedStateFromError(error: Error): Partial<RootErrorBoundaryState> {
    return { error };
  }

  componentDidCatch(error: Error, info: React.ErrorInfo): void {
    console.error('[HearthPilot-Client] Uncaught React render error:', error, info.componentStack);
    this.setState({ componentStack: info.componentStack || '' });
  }

  render() {
    const { error, componentStack } = this.state;
    if (!error) return this.props.children;

    const desktop = window.hsDesktop;
    const softwareActive = Boolean(desktop?.softwareRenderActive);
    const detail = [error.stack || error.message, componentStack].filter(Boolean).join('\n\n');

    return (
      <div
        style={{
          minHeight: '100vh',
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'center',
          padding: 32,
          background: '#090c12',
          color: '#f1f5f9',
          fontFamily: '-apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif',
        }}
      >
        <div
          style={{
            width: '100%',
            maxWidth: 640,
            background: '#121826',
            border: '1px solid rgba(148,163,184,0.22)',
            borderRadius: 16,
            padding: '28px 30px',
            boxShadow: '0 20px 50px rgba(0, 0, 0, 0.35)',
          }}
        >
          <div style={{ fontSize: 12, color: '#94a3b8', marginBottom: 10 }}>
            HearthPilot-Client (HPC) · 渲染异常保护
          </div>
          <h1 style={{ margin: '0 0 10px', fontSize: 20, fontWeight: 700 }}>
            界面渲染发生意外中断
          </h1>
          <p style={{ margin: '0 0 16px', fontSize: 14, lineHeight: 1.6, color: '#94a3b8' }}>
            已拦截未捕获的前端异常并阻止白屏。你可以点击下方按钮重载界面，或在 Windows 上切换兼容软件渲染模式。
          </p>
          <pre
            style={{
              margin: '0 0 20px',
              padding: '12px 14px',
              background: '#0b101b',
              border: '1px solid rgba(148,163,184,0.2)',
              borderRadius: 10,
              fontSize: 12,
              lineHeight: 1.5,
              color: '#cbd5e1',
              whiteSpace: 'pre-wrap',
              wordBreak: 'break-all',
              maxHeight: 200,
              overflow: 'auto',
            }}
          >
            {detail}
          </pre>
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 10 }}>
            <button
              type="button"
              onClick={() => {
                if (desktop?.retryLoadUi) {
                  void desktop.retryLoadUi();
                } else {
                  window.location.reload();
                }
              }}
              style={{
                border: 'none',
                borderRadius: 10,
                padding: '10px 16px',
                fontSize: 13,
                fontWeight: 600,
                cursor: 'pointer',
                background: '#2563eb',
                color: '#ffffff',
              }}
            >
              重试加载界面
            </button>
            {desktop?.relaunchSoftwareRender && (
              <button
                type="button"
                onClick={() => void desktop.relaunchSoftwareRender?.(!softwareActive)}
                style={{
                  border: 'none',
                  borderRadius: 10,
                  padding: '10px 16px',
                  fontSize: 13,
                  fontWeight: 600,
                  cursor: 'pointer',
                  background: '#1e293b',
                  color: '#e2e8f0',
                }}
              >
                {softwareActive ? '恢复硬件加速并重启' : '以兼容模式重启（禁用硬件加速）'}
              </button>
            )}
            {desktop?.openLogsDir && (
              <button
                type="button"
                onClick={() => void desktop.openLogsDir?.()}
                style={{
                  border: 'none',
                  borderRadius: 10,
                  padding: '10px 16px',
                  fontSize: 13,
                  fontWeight: 600,
                  cursor: 'pointer',
                  background: '#1e293b',
                  color: '#e2e8f0',
                }}
              >
                打开日志目录
              </button>
            )}
          </div>
        </div>
      </div>
    );
  }
}

if (window.hsDesktop?.onOverlay || window.hsDesktop?.onTrackerOverlay || window.hsDesktop?.onControlPill) {
  document.documentElement.dataset.overlay = 'true';
}

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <RootErrorBoundary>
      {window.hsDesktop?.onControlPill ? (
        <ControlPillOverlay />
      ) : window.hsDesktop?.onTrackerOverlay ? (
        <TrackerOverlay />
      ) : window.hsDesktop?.onOverlay ? (
        <MatchOverlay />
      ) : (
        <App />
      )}
    </RootErrorBoundary>
  </React.StrictMode>
);
