import test from "node:test";
import assert from "node:assert/strict";
import {pullDecision, REFRESH_THRESHOLD, installTopEdgeRefresh} from "../src/pullToRefresh.js";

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


// Minimal DOM fixture: exercise the real installed handlers, not just the
// direction helper. No network, browser or Android device is required.
test("gesture lifecycle excludes tray, scrolling and cancelled gestures; reloads only on release", () => {
    const saved = {};
    const listeners = new Map(), timers = new Map();
    let seq = 0, reloads = 0;
    class FakeElement {
        constructor(blocked = false, scrollTop = 0) {
            this.blocked = blocked;
            this.scrollTop = scrollTop;
            this.scrollHeight = scrollTop ? 500 : 100;
            this.clientHeight = 100;
            this.parentElement = null;
            this.dataset = {};
            this.style = {setProperty() {}};
            this.isConnected = true;
            this.children = [];
        }
        closest() { return this.blocked ? this : null; }
        setAttribute() {}
        append(...items) { this.children.push(...items); }
        querySelector() { return this.children[1]; }
        remove() { this.isConnected = false; }
    }
    const root = new FakeElement(), body = new FakeElement();
    const media = {matches: true, addEventListener() {}, removeEventListener() {}};
    const globals = {
        Element: FakeElement,
        document: {body, documentElement: root, createElement: () => new FakeElement()},
        location: {href: "https://example.test/home"},
        sessionStorage: {setItem() {}, removeItem() {}},
        window: {
            scrollY: 0,
            matchMedia: () => media,
            getComputedStyle: element => ({overflowY: element.scrollTop ? "auto" : "visible"}),
            addEventListener: (name, fn) => listeners.set(name, fn),
            removeEventListener: name => listeners.delete(name),
            setTimeout: (fn, ms) => { const id = ++seq; timers.set(id, {fn, ms}); return id; },
            clearTimeout: id => timers.delete(id),
            location: {reload: () => reloads++}
        }
    };
    for (const [key, value] of Object.entries(globals)) {
        saved[key] = Object.getOwnPropertyDescriptor(globalThis, key);
        Object.defineProperty(globalThis, key, {value, configurable: true, writable: true});
    }
    let cleanup;
    try {
        cleanup = installTopEdgeRefresh();
        const normal = new FakeElement();
        const touch = (x,y,id=1) => ({clientX:x, clientY:y, identifier:id});
        const event = (target, x, y, phase="move", extra={}) => ({
            target, touches: phase === "end" ? [] : [touch(x,y)],
            changedTouches: [touch(x,y)], timeStamp: phase === "start" ? 0 : 150,
            cancelable: true, defaultPrevented: false,
            preventDefault() { this.defaultPrevented = true; }, ...extra
        });
        const send = (name, e) => listeners.get(name)(e);
        function pull(target, distance=125, extra={}) {
            send("touchstart",event(target,0,0,"start"));
            send("touchmove",event(target,0,distance,"move",extra));
            send("touchend",event(target,0,distance,"end"));
        }
        pull(new FakeElement(true)); // floating tray/player/dialog
        pull(new FakeElement(false, 40)); // scrolled nested content
        pull(normal,125,{defaultPrevented:true}); // drag already owns it
        pull(normal,60);
        assert.equal(timers.size,0);
        send("touchstart",event(normal,0,0,"start"));
        send("touchmove",event(normal,0,125));
        assert.equal(body.children.at(-1).dataset.state,"armed");
        send("touchmove",event(normal,0,60));
        send("touchend",event(normal,0,60,"end"));
        assert.equal(timers.size,0);
        send("touchstart",event(normal,0,0,"start"));
        send("touchmove",event(normal,0,125));
        send("touchcancel",event(normal,0,125,"end"));
        send("touchend",event(normal,0,125,"end"));
        assert.equal(timers.size,0);
        send("touchstart",event(normal,0,0,"start"));
        send("touchmove",event(normal,0,125));
        assert.equal(reloads,0);
        send("touchend",event(normal,0,125,"end"));
        assert.equal(body.children.at(-1).dataset.state,"loading");
        assert.equal(reloads,0);
        const task = [...timers.values()].find(item => item.ms === 160);
        assert.ok(task);
        task.fn();
        assert.equal(reloads,1);
    } finally {
        cleanup?.();
        for (const [key, descriptor] of Object.entries(saved)) {
            if (descriptor) Object.defineProperty(globalThis,key,descriptor);
            else delete globalThis[key];
        }
    }
});
