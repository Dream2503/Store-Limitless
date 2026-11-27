import test from "node:test";
import assert from "node:assert/strict";
import {pullDecision, REFRESH_THRESHOLD} from "../src/pullToRefresh.js";

test("pull shows progress, arms at threshold and disarms on reversal", () => {
    assert.deepEqual(pullDecision(0, 0), {state: "waiting", progress: 0});
    assert.deepEqual(pullDecision(0, REFRESH_THRESHOLD / 2), {state: "pulling", progress: .5});
    assert.deepEqual(pullDecision(0, REFRESH_THRESHOLD), {state: "armed", progress: 1});
    assert.deepEqual(pullDecision(0, REFRESH_THRESHOLD * 2), {state: "armed", progress: 1});
    assert.equal(pullDecision(0, 70).state, "pulling");
});
test("horizontal swipes, upward movement and invalid coordinates cannot arm", () => {
    for (const [x,y] of [[120,20],[-120,20],[0,-30],[NaN,110]]) {
        assert.equal(pullDecision(x,y).state, "cancel");
    }
    assert.equal(pullDecision(100,120).state, "waiting");
    assert.equal(pullDecision(10,110).state, "armed");
});
