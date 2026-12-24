import React, { useState } from 'react';
import { Alert, Button, Col, Modal, Row, Space, Tag, Typography } from 'antd';
import {
  ArrowSquareOut,
  GithubLogo,
  Heart,
  Scales,
  ShieldWarning,
  Sparkle,
  Star,
} from '@phosphor-icons/react';
import { ReleaseUpdatePanel } from './ReleaseUpdatePanel';
import { USER_AGREEMENT_CLAUSES, USER_AGREEMENT_VERSION } from '../userAgreement';

const { Paragraph, Text, Title } = Typography;

declare const __HS_DESKTOP_VERSION__: string;
const APP_VERSION = String(__HS_DESKTOP_VERSION__ || '1.0.0').replace(/^v/i, '');

export const GITHUB_REPO_URL = 'https://github.com/xingbofeng/HearthPilot-Client';
export const GITHUB_ISSUES_URL = 'https://github.com/xingbofeng/HearthPilot-Client/issues';
export const HSLEGEND_ARRIVER_URL = 'https://gitee.com/donaldyip/hslegend-arriver';

const UPSTREAM_REFS = [
  {
    name: 'HearthPilot',
    url: 'https://github.com/AmazingAmbudance/HearthPilot',
    desc: '核心离线策略与神经搜索推理层（.NET 10 FasterStone 离线模拟器与 AutoStoneNet 神经网络架构）',
  },
  {
    name: 'HSLegendArriver（Arriver 原版）',
    url: HSLEGEND_ARRIVER_URL,
    desc: '操作层主要搬运来源（作者本人未自行生产操作层代码），提供对局日志状态机与基础交互适配框架',
  },
  {
    name: 'HSArriver-Moyu',
    url: 'https://github.com/tomoe1-1/HSArriver-Moyu',
    desc: '日志后置条件确认、复杂卡牌事件解析与历史交互适配逻辑参考',
  },
  {
    name: 'HdtArenaHelper',
    url: 'https://github.com/dokson/HdtArenaHelper',
    desc: '竞技场选牌加权评分模型（Bayesian 胜率收缩、曲线协同、传说组合包）与选牌浮窗槽位布局参考',
  },
  {
    name: 'AutoHS / FasterStone / HearthSim',
    url: 'https://github.com/KeyStarr/SoloStone',
    desc: '早期状态机设计脉络、跨平台底层适配参考与高速离线规则仿真基石',
  },
];

export const AboutPanel: React.FC = () => {
  const [agreementModalOpen, setAgreementModalOpen] = useState(false);
  const openUrl = (url: string) => {
    window.open(url, '_blank', 'noopener,noreferrer');
  };

  return (
    <div style={{ maxWidth: 1080, margin: '4px auto 32px', display: 'flex', flexDirection: 'column', gap: 18 }}>
      {/* Hero: Study Purpose & GitHub Star */}
      <div className="hs-bezel">
        <div className="hs-bezel-inner" style={{ padding: '24px 28px' }}>
          <div
            style={{
              display: 'flex',
              flexWrap: 'wrap',
              alignItems: 'center',
              justifyContent: 'space-between',
              gap: 20,
            }}
          >
            <div style={{ flex: '1 1 460px', minWidth: 280 }}>
              <div style={{ marginBottom: 8 }}>
                <div className="hs-eyebrow">
                  <Sparkle size={14} weight="fill" />
                  <span>开源学习交流 · 永久免费 · 不接受任何金钱付费与赞赏</span>
                </div>
              </div>
              <Space size={10} wrap align="center">
                <Title level={3} style={{ margin: 0, letterSpacing: '-0.02em' }}>
                  HearthPilot-Client
                </Title>
                <Tag bordered={false} color="default" style={{ margin: 0, fontWeight: 700 }}>
                  HPC · v{APP_VERSION}
                </Tag>
                <Tag bordered={false} color="processing" style={{ margin: 0, fontWeight: 600 }}>
                  AGPL-3.0 开源
                </Tag>
                <Tag bordered={false} color="success" style={{ margin: 0, fontWeight: 600 }}>
                  AI 模型训练 · 实盘评测 · 对局复盘客户端
                </Tag>
              </Space>
              <Paragraph
                type="secondary"
                style={{ marginTop: 10, marginBottom: 0, fontSize: 13.5, lineHeight: 1.75 }}
              >
                <Text strong>HearthPilot-Client</Text>（简称 <Text code>HPC</Text>）是围绕上游开源项目 <Text strong>HearthPilot</Text> 构建的<Text strong>第三方非官方 AI 模型训练、评测与对局复盘客户端</Text>，由作者纯粹出于学习{' '}
                <Text strong>AI（人工智能）、机器学习（PyTorch 强化学习与神经搜索）、Python 工程与 Electron 跨平台桌面技术</Text>{' '}
                的目的而构建，仅限个人技术学习与开源研究交流。客户端内的实盘评测执行器、只读悬浮窗与可选外部盒子适配器，均作为
                <Text strong>评测探针服务于全通道轨迹采集、错题盘面深度复盘及反哺离线自博弈定向训练</Text>。本项目永久完全免费，
                <Text strong>不接受任何形式的金钱、付费或赞赏/打赏</Text>；如果其中的离线模拟训练、模型评测或桌面端架构对你的学习有启发，欢迎在
                GitHub 点亮免费的 <Text strong>⭐ Star</Text> 交流探讨。
              </Paragraph>
            </div>

            <Space direction="vertical" size={10} style={{ minWidth: 220 }}>
              <Button
                type="primary"
                size="large"
                block
                icon={<Star size={17} weight="fill" style={{ color: '#fde047' }} />}
                onClick={() => openUrl(GITHUB_REPO_URL)}
                style={{
                  height: 44,
                  borderRadius: 11,
                  fontWeight: 700,
                  boxShadow: '0 6px 18px rgba(37, 99, 235, 0.28)',
                }}
              >
                前往 GitHub 开源仓库
              </Button>
              <Button
                size="middle"
                block
                icon={<GithubLogo size={16} weight="bold" />}
                onClick={() => openUrl(GITHUB_ISSUES_URL)}
                style={{ borderRadius: 10, fontWeight: 600 }}
              >
                技术交流 / 问题反馈 (Issues)
              </Button>
            </Space>
          </div>
        </div>
      </div>

      {/* Prominent Legal, Attribution & Zero-Donation Notice */}
      <div className="hs-bezel">
        <div className="hs-bezel-inner" style={{ padding: '20px 24px' }}>
          <div
            style={{
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'space-between',
              gap: 12,
              flexWrap: 'wrap',
              marginBottom: 12,
            }}
          >
            <Space size={8} align="center">
              <ShieldWarning size={19} weight="fill" style={{ color: '#f59e0b' }} />
              <Title level={5} style={{ margin: 0 }}>
                项目定位、操作层溯源与严正声明（请务必阅读）
              </Title>
            </Space>
            <Button
              size="small"
              icon={<Scales size={14} />}
              onClick={() => setAgreementModalOpen(true)}
            >
              查看已签署的用户承诺协议（{USER_AGREEMENT_VERSION}）
            </Button>
          </div>

          <Alert
            type="warning"
            showIcon={false}
            style={{ borderRadius: 12, padding: '14px 16px' }}
            description={
              <div style={{ display: 'flex', flexDirection: 'column', gap: 10, fontSize: 13, lineHeight: 1.75 }}>
                <div>
                  <Text strong>1. 模型评测客户端定位与学习初衷：</Text>
                  本项目定位为上游 <Text strong>HearthPilot</Text> 的<Text strong>第三方模型训练与评测客户端</Text>，作者制作本项目完全出于学习 <Text strong>AI 算法、机器学习（PyTorch 模型训练/评测与导出）、Python 工程化及 Electron 桌面端开发技术</Text>{' '}
                  的个人兴趣，仅供开源社区技术学习与研究交流。
                </div>
                <div>
                  <Text strong style={{ color: '#d97706' }}>2. 实盘评测探针、对局复盘采样与操作层溯源（重点标注）：</Text>
                  本项目聚焦 AI 模型实盘验证与数据采集；其中保留的评测执行器与只读状态机探针，纯粹用于<Text strong>端到端评测各版本模型决策质量、旁路沉淀单步盘面快照至「样本与错题库」开展复盘归因，并将薄弱对局闭环带入 FasterStone 定向加练</Text>；可选的网易炉石盒子（DOM/OCR）适配器仅用于<Text strong>采集参考教师轨迹（模仿学习/行为克隆数据）及作为模型复盘对照组</Text>。作者本人的学习实践聚焦于离线模拟器封装、本地训练与配对评测、零内存膨胀样本复盘库、便携模型导出及 Electron 无端口 IPC 框架；
                  <Text strong>
                    本项目中涉及的游戏操作层与交互适配代码完全基于前人开源项目（HSLegendArriver / HSArriver-Moyu / AutoHS）搬运整合，作者本人未自行生产或原创任何操作层代码
                  </Text>
                  ，仅用于模型评测验证、日志状态机学习与架构研究。
                </div>
                <div>
                  <Text strong style={{ color: '#dc2626' }}>3. 永久免费 · 绝不接受任何金钱、付费或赞赏（重点标注）：</Text>
                  本项目永久免费开源，
                  <Text strong>
                    作者绝不接受任何形式的金钱往来、付费定制、赞赏/打赏、赞助、付费群或商业合作
                  </Text>
                  。任何渠道以本项目名义收费、售卖或提供代练服务均属假冒行为，与作者无关，请谨防受骗。
                </div>
                <div>
                  <Text strong>4. 合规边界与责任归属：</Text>
                  本项目不修改、不注入、不破解任何客户端内存或网络协议，严禁用于任何商业牟利或违反《炉石传说》及第三方软件服务条款（EULA）的用途。使用本项目代码或权重产生的一切行为与后果，均由使用者自行承担；如权利人认为存在任何不妥，请通过 GitHub Issues 联系，本人将在第一时间配合修改或下架。
                </div>
                <div>
                  <Text strong>5. 商标与版权声明：</Text>
                  <Text italic>Hearthstone</Text>（《炉石传说》）与 <Text italic>Blizzard</Text>
                  （暴雪）相关名称、图标及商标均归 Blizzard Entertainment, Inc.
                  或其各自权利人所有；本项目独立于 Blizzard Entertainment 与网易公司，未获其背书或授权。本项目整体依据
                  AGPL-3.0 协议开源发布。
                </div>
              </div>
            }
          />
        </div>
      </div>

      <ReleaseUpdatePanel />

      {/* Upstream Acknowledgements */}
      <div className="hs-bezel">
        <div className="hs-bezel-inner" style={{ padding: '22px 24px' }}>
          <Space size={8} align="center" style={{ marginBottom: 14 }}>
            <Heart size={18} weight="duotone" style={{ color: '#ef4444' }} />
            <Title level={5} style={{ margin: 0 }}>
              上游开源项目溯源与致谢
            </Title>
          </Space>

          <Row gutter={[12, 12]}>
            {UPSTREAM_REFS.map((item) => (
              <Col xs={24} md={12} key={item.name}>
                <div
                  style={{
                    height: '100%',
                    padding: '12px 14px',
                    borderRadius: 10,
                    background: 'var(--hs-card-bg)',
                    border: '1px solid var(--hs-shell-ring)',
                  }}
                >
                  <div
                    style={{
                      display: 'flex',
                      alignItems: 'center',
                      justifyContent: 'space-between',
                      gap: 8,
                      marginBottom: 4,
                    }}
                  >
                    <Text strong style={{ fontSize: 13 }}>
                      {item.name}
                    </Text>
                    <Button
                      type="link"
                      size="small"
                      icon={<ArrowSquareOut size={13} />}
                      onClick={() => openUrl(item.url)}
                      style={{ padding: 0, height: 'auto', fontSize: 12 }}
                    >
                      仓库
                    </Button>
                  </div>
                  <Text type="secondary" style={{ fontSize: 12, lineHeight: 1.55 }}>
                    {item.desc}
                  </Text>
                </div>
              </Col>
            ))}
          </Row>
        </div>
      </div>
      <Modal
        open={agreementModalOpen}
        onCancel={() => setAgreementModalOpen(false)}
        footer={
          <Button type="primary" onClick={() => setAgreementModalOpen(false)}>
            我知道了
          </Button>
        }
        width={680}
        title={
          <Space size={8} align="center">
            <Scales size={18} weight="duotone" color="var(--hs-accent)" />
            <span>HearthPilot-Client 科研学习与非商业用途用户承诺协议</span>
            <Tag bordered={false} color="processing" style={{ margin: 0 }}>
              {USER_AGREEMENT_VERSION}
            </Tag>
          </Space>
        }
      >
        <div style={{ display: 'flex', flexDirection: 'column', gap: 12, marginTop: 12 }}>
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
      </Modal>
    </div>
  );
};
