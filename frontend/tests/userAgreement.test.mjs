import test from 'node:test';
import assert from 'node:assert/strict';

import {
  USER_AGREEMENT_CLAUSES,
  USER_AGREEMENT_COMMITMENTS,
  USER_AGREEMENT_STORAGE_KEY,
  USER_AGREEMENT_VERSION,
  areAllCommitmentsChecked,
  countCheckedCommitments,
  createEmptyCommitmentState,
  isUserAgreementAccepted,
} from '../src/userAgreement.ts';

test('user agreement requires exact current version from localStorage or desktop preferences', () => {
  assert.ok(USER_AGREEMENT_STORAGE_KEY.length > 0);
  assert.equal(isUserAgreementAccepted({}), false);
  assert.equal(isUserAgreementAccepted({ localVersion: null, desktopVersion: null }), false);
  assert.equal(isUserAgreementAccepted({ localVersion: 'old-v0', desktopVersion: '' }), false);
  assert.equal(isUserAgreementAccepted({ localVersion: USER_AGREEMENT_VERSION }), true);
  assert.equal(isUserAgreementAccepted({ desktopVersion: USER_AGREEMENT_VERSION }), true);
  assert.equal(
    isUserAgreementAccepted({ localVersion: 'stale', desktopVersion: USER_AGREEMENT_VERSION }),
    true,
  );
});

test('all three compliance commitments must be ticked before entering the app', () => {
  const state = createEmptyCommitmentState();
  assert.equal(USER_AGREEMENT_COMMITMENTS.length, 3);
  assert.equal(countCheckedCommitments(state), 0);
  assert.equal(areAllCommitmentsChecked(state), false);

  state.research_only = true;
  state.no_commercial = true;
  assert.equal(countCheckedCommitments(state), 2);
  assert.equal(areAllCommitmentsChecked(state), false);

  state.open_source_risk = true;
  assert.equal(countCheckedCommitments(state), 3);
  assert.equal(areAllCommitmentsChecked(state), true);
});

test('agreement clauses and commitments explicitly cover AI study, non-commercial ban, and free open-source terms', () => {
  const fullText = [
    ...USER_AGREEMENT_CLAUSES.map((c) => `${c.title} ${c.body}`),
    ...USER_AGREEMENT_COMMITMENTS.map((c) => c.label),
  ].join('\n');

  assert.match(fullText, /AI/);
  assert.match(fullText, /训练/);
  assert.match(fullText, /严禁.*商业/);
  assert.match(fullText, /永久免费/);
  assert.match(fullText, /不接受.*金钱|不接受.*费用/);
  assert.match(fullText, /风险/);
});
