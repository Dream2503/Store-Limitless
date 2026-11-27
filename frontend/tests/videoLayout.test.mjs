import test from "node:test";
import assert from "node:assert/strict";
import {videoLayout, inlinePlayerHeight, validVideoAspect, DEFAULT_VIDEO_ASPECT} from "../src/pages/dashboard/components/videoLayout.js";
test("controls sit directly below the contained picture for every ratio", () => {
    for (const ratio of [16/9, 9/16, 4/3, 1, 2.39, 4]) {
        for (const [w,h] of [[360,780],[780,360],[1280,720]]) {
            const {picture:p, controls:c} = videoLayout(w,h,ratio,64);
            assert.ok(Math.abs(p.width/p.height-ratio)<1e-9);
            assert.ok(p.left>=0 && p.top>=0 && p.left+p.width<=w+1e-9);
            assert.ok(Math.abs(c.top-p.top-p.height)<1e-9);
            assert.ok(c.top+c.height<=h+1e-9);
            assert.ok(c.width>=p.width && c.width<=w);
        }
    }
});
test("inline height follows actual ratio and available height", () => {
    assert.equal(inlinePlayerHeight(360,780,16/9,64),266.5);
    assert.equal(inlinePlayerHeight(360,780,9/16,64),704);
    assert.equal(inlinePlayerHeight(360,300,9/16,64),300);
    assert.equal(validVideoAspect(0),DEFAULT_VIDEO_ASPECT);
    assert.equal(validVideoAspect(Infinity),DEFAULT_VIDEO_ASPECT);
});
test("tiny viewport stays within bounds and controls retain a minimum usable width when possible", () => {
    const tiny=videoLayout(200,45,9/16,64);
    assert.ok(tiny.controls.top+tiny.controls.height<=45);
    assert.equal(tiny.controls.width,200);
    const portrait=videoLayout(780,360,9/16,64);
    assert.equal(portrait.controls.width,320);
});

test("fullscreen uses all available picture space regardless of control height", () => {
    for (const [w,h] of [[1536,691],[780,360],[360,780],[1920,1080],[200,45]]) {
        for (const ratio of [16/9, 9/16, 4/3, 1, 2.39, 4]) {
            for (const reserve of [0,64,96,180]) {
                const {picture:p, controls:c} = videoLayout(w,h,ratio,reserve,true);
                const expectedWidth = Math.min(w,h*ratio);
                assert.ok(Math.abs(p.width-expectedWidth)<1e-9);
                assert.ok(Math.abs(p.height-expectedWidth/ratio)<1e-9);
                assert.ok(Math.abs(p.left*2+p.width-w)<1e-9);
                assert.ok(Math.abs(p.top*2+p.height-h)<1e-9);
                assert.equal(c.left,0);
                assert.equal(c.width,w);
                assert.ok(Math.abs(c.top+c.height-h)<1e-9);
            }
        }
    }
});
test("landscape fullscreen removes control-induced margins and exit restores inline layout", () => {
    const inline = videoLayout(1536,691,16/9,74);
    const full = videoLayout(1536,691,16/9,74,true);
    assert.ok(full.picture.width>inline.picture.width);
    assert.equal(full.picture.height,691);
    assert.equal(full.picture.top,0);
    assert.deepEqual(videoLayout(1536,691,16/9,74,false),inline);
});
