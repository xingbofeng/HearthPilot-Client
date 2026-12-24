import React, { useMemo, useState } from 'react';
import { Button, Checkbox, Space, Tag, Typography } from 'antd';
import { CheckCircle, Scales, ShieldCheck, SignOut, WarningCircle } from '@phosphor-icons/react';
import {
  USER_AGREEMENT_CLAUSES,
  USER_AGREEMENT_COMMITMENTS,
  USER_AGREEMENT_VERSION,
  areAllCommitmentsChecked,
  countCheckedCommitments,
  createEmptyCommitmentState,
  type AgreementCommitment,
  type CommitmentCheckState,
} from '../userAgreement';

const { Paragraph, Text, Title } = Typography;

export function ComplianceAgreementGate({
  onAccept,
}: {
  onAccept: () => void | Promise<void>;
}) {
  const [checks, setChecks] = useState<CommitmentCheckState>(() => createEmptyCommitmentState());
  const [submitting, setSubmitting] = useState(false);
  const [declined, setDeclined] = useState(false);

  const checkedCount = useMemo(() => countCheckedCommitments(checks), [checks]);
  const allChecked = useMemo(() => areAllCommitmentsChecked(checks), [checks]);
  const totalCount = USER_AGREEMENT_COMMITMENTS.length;

  function toggleCommitment(key: AgreementCommitment['key']) {
    setChecks((prev) => ({ ...prev, [key]: !prev[key] }));
  }

  async function handleAccept() {
    if (!allChecked || submitting) return;
    setSubmitting(true);
    try {
      await onAccept();
    } finally {
      setSubmitting(false);
    }
  }

  async function handleDecline() {
    if (window.hsDesktop?.quitApp) {
      await window.hsDesktop.quitApp().catch(() => {});
      return;
    }
    setDeclined(true);
  }

  if (declined) {
    return (
      <section className="hs-agreement-shell" aria-labelledby="agreement-declined-title">
        <div className="hs-agreement-card" style={{ textAlign: 'center', padding: '40px 28px' }}>
          <WarningCircle size={44} weight="duotone" color="#ef4444" />
          <Title level={3} id="agreement-declined-title" style={{ marginTop: 14, marginBottom: 8 }}>
            未同意用户承诺协议，无法进入工作台
          </Title>
          <Paragraph type="secondary" style={{ maxWidth: 460, margin: '0 auto 22px', lineHeight: 1.7 }}>
            HearthPilot-Client 仅限个人 AI 模型训练、实盘评测与对局复盘学习使用，严禁任何商业盈利用途。您可以直接关闭当前窗口，或重新阅读并确认协议后进入。
          </Paragraph>
          <Button type="primary" onClick={() => setDeclined(false)}>
            返回重新阅读协议
          </Button>
        </div>
      </section>
    );
  }

  return (
    <section className="hs-agreement-shell" aria-labelledby="agreement-gate-title">
      <div className="hs-agreement-header">
        <div className="hs-agreement-icon-wrap" aria-hidden="true">
          <Scales size={30} weight="duotone" color="var(--hs-accent)" />
        </div>
        <div>
          <Space size={8} wrap align="center" style={{ marginBottom: 6 }}>
            <Tag bordered={false} color="processing" style={{ margin: 0, fontWeight: 600 }}>
              首次启动必读
            </Tag>
            <Tag bordered={false} color="default" style={{ margin: 0, fontWeight: 600 }}>
              协议版本 {USER_AGREEMENT_VERSION}
            </Tag>
            <Tag bordered={false} color="success" style={{ margin: 0, fontWeight: 600 }}>
              永久免费 · 严禁商用
            </Tag>
          </Space>
          <Title level={3} id="agreement-gate-title" style={{ margin: 0, letterSpacing: '-0.02em' }}>
            HearthPilot-Client 科研学习与非商业用途用户承诺协议
          </Title>
          <Text type="secondary" style={{ fontSize: 13 }}>
            首次进入工作台前，请仔细阅读以下条款并逐项勾选承诺；若不同意任意条款，请立即退出。
          </Text>
        </div>
      </div>

      <div className="hs-agreement-card">
        <div className="hs-agreement-scroll" role="region" aria-label="用户承诺协议正文">
          {USER_AGREEMENT_CLAUSES.map((clause) => (
            <div
              key={clause.id}
              className={`hs-agreement-clause${clause.highlight ? ` is-${clause.highlight}` : ''}`}
            >
              <div className="hs-agreement-clause-title">{clause.title}</div>
              <div className="hs-agreement-clause-body">{clause.body}</div>
            </div>
          ))}
        </div>

        <div className="hs-agreement-commitments" role="group" aria-label="必选合规承诺">
          <div className="hs-agreement-commitments-head">
            <Space size={6} align="center">
              <ShieldCheck size={16} weight="fill" color="var(--hs-accent)" />
              <Text strong style={{ fontSize: 13 }}>
                使用前请逐项勾选确认以下承诺
              </Text>
            </Space>
            <Text
              type={allChecked ? undefined : 'secondary'}
              style={{
                fontSize: 12,
                fontWeight: 600,
                color: allChecked ? 'var(--hs-emerald)' : undefined,
              }}
            >
              {allChecked ? (
                <Space size={4} align="center">
                  <CheckCircle size={14} weight="fill" />
                  <span>已全部确认 ({checkedCount}/{totalCount})</span>
                </Space>
              ) : (
                `已勾选 ${checkedCount} / ${totalCount} 项`
              )}
            </Text>
          </div>

          <div className="hs-agreement-checkbox-list">
            {USER_AGREEMENT_COMMITMENTS.map((item) => {
              const checked = checks[item.key];
              return (
                <div
                  key={item.key}
                  role="checkbox"
                  aria-checked={checked}
                  tabIndex={0}
                  className={`hs-agreement-check-row${checked ? ' is-checked' : ''}`}
                  onClick={() => toggleCommitment(item.key)}
                  onKeyDown={(e) => {
                    if (e.key === ' ' || e.key === 'Enter') {
                      e.preventDefault();
                      toggleCommitment(item.key);
                    }
                  }}
                >
                  <Checkbox
                    checked={checked}
                    tabIndex={-1}
                    onClick={(e) => e.stopPropagation()}
                    onChange={() => toggleCommitment(item.key)}
                    style={{ marginTop: 2 }}
                  />
                  <span>{item.label}</span>
                </div>
              );
            })}
          </div>
        </div>

        <div className="hs-agreement-actions">
          <Button
            icon={<SignOut size={15} />}
            onClick={() => void handleDecline()}
            disabled={submitting}
          >
            不同意并退出
          </Button>
          <Button
            type="primary"
            size="large"
            loading={submitting}
            disabled={!allChecked}
            onClick={() => void handleAccept()}
            style={{ fontWeight: 700, borderRadius: 10, paddingInline: 24 }}
          >
            我已阅读并承诺遵守，进入工作台
          </Button>
        </div>
      </div>
    </section>
  );
}
