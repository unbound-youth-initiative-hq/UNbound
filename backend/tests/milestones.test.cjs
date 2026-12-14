const test = require('node:test');
const assert = require('node:assert/strict');
const { rankSummary, badgeDetails } = require('../static/milestones.js');

const badge = { id: 4, rule: 'evidence', instructions: 'Describe the trial.', xp_reward: 100 };

test('rank summary distinguishes the next rank from the final rank', () => {
  const progress = { earned_count: 3, xp_points: 350, total_count: 12,
    next_rank: { title: 'Trailblazer • Level 2', remaining: 1 } };
  assert.equal(rankSummary(progress), '350 XP · 3 of 12 badges. 1 more badge to reach Trailblazer • Level 2.');
  assert.match(rankSummary({ earned_count: 12, xp_points: 1200, total_count: 12 }), /highest rank/);
  assert.doesNotMatch(rankSummary({ earned_count: 3, xp_points: 300, total_count: 3 }), /highest rank/);
});

test('evidence shows one appropriate action and escapes instructions and feedback', () => {
  const fresh = badgeDetails({ ...badge, instructions: '<work>', related_url: 'https://example.org/form' });
  assert.match(fresh, /&lt;work&gt; · 100 XP/);
  assert.match(fresh, /Related resource/);
  assert.match(fresh, /data-submit-badge="4">Submit evidence/);
  const pending = badgeDetails({ ...badge, review_status: 'pending' });
  assert.match(pending, /reviewing/);
  assert.doesNotMatch(pending, /data-submit-badge/);
  const returned = badgeDetails({ ...badge, review_status: 'returned', feedback: '<img src=x>' });
  assert.match(returned, /Resubmit evidence/);
  assert.match(returned, /&lt;img src=x&gt;/);
  assert.doesNotMatch(returned, /<img/);
});

test('assignment badges handle a missing task, a returned task and a finished team review', () => {
  const task = { ...badge, rule: 'approval' };
  assert.match(badgeDetails(task), /No matching assignment/);
  const returned = badgeDetails({ ...task, related_task_id: 6, review_status: 'returned' });
  assert.match(returned, /reopen the task/);
  assert.match(returned, /data-related-task="6"/);
  assert.doesNotMatch(returned, /data-submit-badge/);
  assert.match(badgeDetails({ ...task, review_status: 'approved' }), /Contact your coordinator/);
});

test('earned awards show the Monterrey date, XP and no resubmission action', () => {
  const earned = { ...badge, earned: true, earned_at: '2026-12-14T02:30:00Z' };
  assert.match(badgeDetails(earned), /Earned Dec 13, 2026 · \+100 XP/);
  assert.doesNotMatch(badgeDetails(earned), /Submit evidence/);
  const peer = { ...earned, rule: 'nomination' };
  assert.doesNotMatch(badgeDetails(peer, ''), /Nominate/);
  assert.match(badgeDetails(peer, 'abc'), /Nominate a fellow/);
  assert.match(badgeDetails(peer, 'abc'), /value="abc"/);
});
