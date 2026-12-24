export const USER_AGREEMENT_VERSION = '2026-12-v1';
export const USER_AGREEMENT_STORAGE_KEY = 'hpc_user_agreement_accepted_version';

export interface AgreementClause {
  id: string;
  title: string;
  body: string;
  highlight?: 'warning' | 'danger';
}

export interface AgreementCommitment {
  key: 'research_only' | 'no_commercial' | 'open_source_risk';
  label: string;
}

export const USER_AGREEMENT_CLAUSES: readonly AgreementClause[] = [
  {
    id: 'purpose',
    title: '一、科研学习与 AI 模型评测定位',
    body: 'HearthPilot-Client（简称 HPC）是围绕上游开源项目 HearthPilot 构建的第三方非官方桌面端，仅面向个人 AI 算法学习、强化学习自博弈训练、神经搜索模型评测、对局轨迹录制与错题复盘研究使用。客户端内置的实盘评测执行器、只读悬浮窗及可选第三方数据源适配器，均服务于策略对比验证、训练样本采集与离线复盘分析。',
  },
  {
    id: 'non_commercial',
    title: '二、严禁任何商业盈利与违规用途',
    body: '严禁将本软件（含源码、安装包、模型权重与采集样本）用于任何形式的商业售卖、收费代练、工作室批量运行、引流变现、打包牟利或其他商业盈利行为；严禁用于任何违反《炉石传说》/ Blizzard Entertainment / 网易用户协议（EULA）或所在地区法律法规的用途。',
    highlight: 'danger',
  },
  {
    id: 'free_open_source',
    title: '三、永久免费开源与反倒卖提示',
    body: '本项目基于 AGPL-3.0 协议永久免费开源，作者不接受任何形式的金钱、付费定制、赞赏/打赏、赞助或付费社群合作。如果您是通过任何收费渠道购得本软件，请立即停止使用并申请退款，谨防倒卖受骗。',
    highlight: 'warning',
  },
  {
    id: 'upstream_and_risk',
    title: '四、上游代码溯源与风险自担',
    body: '本软件核心离线模拟与神经搜索来自上游开源项目 HearthPilot，界面交互适配层主要移植整合自前人开源项目（HSLegendArriver / HSArriver-Moyu / AutoHS 等，作者本人未自行生产交互操作层代码）；本软件不修改、不注入、不破解游戏客户端内存或网络通信。您充分知悉并同意，因使用本软件产生的一切账号、设备、数据及合规责任与风险，均由使用者本人自行承担。',
  },
];

export const USER_AGREEMENT_COMMITMENTS: readonly AgreementCommitment[] = [
  {
    key: 'research_only',
    label: '本人承诺仅将 HearthPilot-Client 用于个人 AI 模型训练、算法学习、实盘评测与对局复盘研究。',
  },
  {
    key: 'no_commercial',
    label: '本人承诺绝不将本软件用于任何商业盈利、收费代练、工作室批量运行或违反游戏协议及法律法规的用途。',
  },
  {
    key: 'open_source_risk',
    label: '本人已知晓本项目永久免费开源（作者不接受任何费用或赞赏）、操作层源自前人开源项目，并愿自行承担一切使用风险。',
  },
];

export type CommitmentCheckState = Record<AgreementCommitment['key'], boolean>;

export function createEmptyCommitmentState(): CommitmentCheckState {
  return {
    research_only: false,
    no_commercial: false,
    open_source_risk: false,
  };
}

export function isUserAgreementAccepted(input: {
  localVersion?: string | null;
  desktopVersion?: string | null;
}): boolean {
  const local = String(input.localVersion || '').trim();
  const desktop = String(input.desktopVersion || '').trim();
  return local === USER_AGREEMENT_VERSION || desktop === USER_AGREEMENT_VERSION;
}

export function countCheckedCommitments(state: Partial<CommitmentCheckState>): number {
  return USER_AGREEMENT_COMMITMENTS.reduce((sum, item) => sum + (state[item.key] ? 1 : 0), 0);
}

export function areAllCommitmentsChecked(state: Partial<CommitmentCheckState>): boolean {
  return USER_AGREEMENT_COMMITMENTS.every((item) => Boolean(state[item.key]));
}
