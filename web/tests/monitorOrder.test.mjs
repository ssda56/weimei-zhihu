import assert from "node:assert/strict";
import { test } from "node:test";

import { pendingSortUpdateCount } from "../src/lib/monitorOrder.ts";

test("same-order telemetry ticks never accumulate a pending reorder count", () => {
  const frozen = [1, 2, 3, 4];
  for (let tick = 0; tick < 500; tick += 1) {
    assert.equal(pendingSortUpdateCount(frozen, [1, 2, 3, 4]), 0);
  }
});

test("pending count reflects displaced patients, not the number of ticks", () => {
  const frozen = [1, 2, 3, 4];
  const live = [4, 1, 3, 2];
  assert.equal(pendingSortUpdateCount(frozen, live), 3);
  assert.equal(pendingSortUpdateCount(frozen, live), 3);
  assert.equal(pendingSortUpdateCount(frozen, [2, 1, 3, 4]), 2);
  assert.equal(pendingSortUpdateCount(frozen, [2, 3, 4, 1]), 4);
});

test("returning to the frozen ranking clears pending updates", () => {
  const frozen = [1, 2, 3, 4];
  assert.equal(pendingSortUpdateCount(frozen, [2, 1, 3, 4]), 2);
  assert.equal(pendingSortUpdateCount(frozen, frozen), 0);
});

test("added and removed patients count as changed positions", () => {
  const frozen = [1, 2, 3, 4];
  assert.equal(pendingSortUpdateCount(frozen, [1, 2, 3]), 1);
  assert.equal(pendingSortUpdateCount(frozen, [1, 2, 3, 4, 5]), 1);
});
