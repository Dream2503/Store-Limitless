import test from "node:test";
import assert from "node:assert/strict";
import {fullscreenSwipe, sidebarSwipe} from "../src/pages/dashboard/mobileGestures.js";

test("up enters fullscreen and down exits",()=>{
    assert.equal(fullscreenSwipe(4,-80,180,false),true);
    assert.equal(fullscreenSwipe(5,80,180,true),false);
    assert.equal(fullscreenSwipe(0,80,180,false),null);
    assert.equal(fullscreenSwipe(0,-80,180,true),null);
});
test("video rejects horizontal, small, diagonal and prolonged motion",()=>{
    for (const [x,y,t] of [[80,0,180],[0,-10,180],[60,-60,180],[0,-90,1100]])
        assert.equal(fullscreenSwipe(x,y,t,false),null);
});
test("both dashboard swipe directions open; left dismisses",()=>{
    assert.equal(sidebarSwipe(-100,6,300,false),true);
    assert.equal(sidebarSwipe(100,6,300,false),true);
    assert.equal(sidebarSwipe(-100,6,300,true),false);
    assert.equal(sidebarSwipe(100,6,300,true),null);
});
test("dashboard respects scroll direction, vertical movement and short/slow gestures",()=>{
    assert.equal(sidebarSwipe(-100,0,300,false,false,true),null);
    assert.equal(sidebarSwipe(100,0,300,false,true,false),null);
    assert.equal(sidebarSwipe(100,100,300,false),null);
    assert.equal(sidebarSwipe(50,0,300,false),null);
    assert.equal(sidebarSwipe(100,0,1000,false),null);
});
