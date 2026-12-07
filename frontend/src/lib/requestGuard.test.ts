import { test } from 'node:test';
import assert from 'node:assert/strict';

import { LatestRequest } from './requestGuard.ts';

test('rapid A -> B -> A supersession leaves only the newest token current', () => {
  const guard = new LatestRequest();

  const tokenA1 = guard.next();
  assert.equal(guard.isCurrent(tokenA1), true);

  const tokenB = guard.next();
  assert.equal(guard.isCurrent(tokenA1), false, 'older A1 must be stale once B starts');
  assert.equal(guard.isCurrent(tokenB), true);

  const tokenA2 = guard.next();
  assert.equal(guard.isCurrent(tokenA1), false, 'A1 remains stale even when returning to A');
  assert.equal(guard.isCurrent(tokenB), false, 'B must be stale once A2 starts');
  assert.equal(guard.isCurrent(tokenA2), true, 'only the newest A2 token is current');
});

test('invalidate makes any in-flight token stale', () => {
  const guard = new LatestRequest();

  const token = guard.next();
  assert.equal(guard.isCurrent(token), true);

  guard.invalidate();
  assert.equal(guard.isCurrent(token), false);

  const nextToken = guard.next();
  assert.equal(guard.isCurrent(token), false);
  assert.equal(guard.isCurrent(nextToken), true);
});
