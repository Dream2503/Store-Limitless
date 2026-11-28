import test from "node:test";
import assert from "node:assert/strict";
import {uploadPercent, displayPercent} from "../src/pages/dashboard/uploadProgress.js";
test("unfinished upload never shows 100 even when all bytes are acknowledged",()=>{
    assert.equal(uploadPercent(100,100),99.9);
    assert.equal(uploadPercent(100,100,true),100);
    assert.equal(uploadPercent(276,404),276*100/404);
    assert.equal(uploadPercent(0,404),0);
    assert.equal(uploadPercent(999,404),99.9);
    assert.equal(displayPercent(99.99,0),"99");
    assert.equal(displayPercent(99.99,1),"99.9");
    assert.equal(displayPercent(100,0),"100");
    assert.equal(displayPercent(NaN),"0.0");
});
