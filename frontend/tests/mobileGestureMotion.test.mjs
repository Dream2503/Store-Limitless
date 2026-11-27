import test from "node:test";
import assert from "node:assert/strict";
import {drawerBackdropTap, drawerProgress, interpolateVideoRect, videoSwipeProgress, inlineVideoRect} from "../src/pages/dashboard/mobileGestures.js";

test("drawer follows either opening direction and closing movement", () => {
    assert.equal(drawerProgress(120,240,false,1),.5);
    assert.equal(drawerProgress(-120,240,false,-1),.5);
    assert.equal(drawerProgress(-120,240,true,-1),.5);
    assert.equal(drawerProgress(400,240,false,1),1);
    assert.equal(drawerProgress(-400,240,true,-1),0);
    assert.equal(drawerProgress(-50,240,false,1),0);
});
test("video rectangle interpolates both position and size without overshoot", () => {
    const a={left:0,top:56,width:360,height:202};
    const b={left:0,top:0,width:360,height:800};
    assert.deepEqual(interpolateVideoRect(a,b,0),a);
    assert.deepEqual(interpolateVideoRect(a,b,1),b);
    assert.deepEqual(interpolateVideoRect(a,b,.5),{left:0,top:28,width:360,height:501});
    assert.deepEqual(interpolateVideoRect(b,a,2),a);
});
test("vertical swipe progress is reversible and direction-aware", () => {
    assert.equal(videoSwipeProgress(-180,800,false),.5);
    assert.equal(videoSwipeProgress(180,800,true),.5);
    assert.equal(videoSwipeProgress(180,800,false),0);
    assert.equal(videoSwipeProgress(-900,800,false),.92);
});
test("inline target remains valid after rotation", () => {
    const rect={left:0,top:56,width:360,height:202};
    const saved={rect,viewportWidth:360,viewportHeight:800};
    assert.deepEqual(inlineVideoRect(saved,{width:360,height:800}),rect);
    const rotated=inlineVideoRect(saved,{width:800,height:360});
    assert.ok(rotated.width<=800 && rotated.top+rotated.height<=360);
    const tiny=inlineVideoRect(null,{width:360,height:45});
    assert.ok(tiny.top+tiny.height<=45);
});

test("one fresh backdrop tap closes but a swipe release or unrelated pointer does not", () => {
    const start={id:1,x:320,y:220};
    assert.equal(drawerBackdropTap(start,{id:1,x:324,y:224}),true);
    assert.equal(drawerBackdropTap(null,{id:1,x:324,y:224}),false);
    assert.equal(drawerBackdropTap(start,{id:2,x:324,y:224}),false);
    assert.equal(drawerBackdropTap(start,{id:1,x:200,y:220}),false);
});
