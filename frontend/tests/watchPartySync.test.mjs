import test from "node:test";
import assert from "node:assert/strict";
import {createGuestSyncState, synchronizeGuest} from "../src/pages/dashboard/hooks/watchPartySync.js";

function video({position=100, paused=false, end=140, ready=4}={}) {
    let p=position;
    return {duration:1000, paused, readyState:ready, seeking:false, ended:false,
        playbackRate:1, seekCount:0, pauseCount:0,
        buffered:{length:1,start:()=>90,end:()=>end},
        get currentTime(){return p;},
        set currentTime(x){p=x;this.seekCount++;},
        pause(){this.paused=true;this.pauseCount++;}};
}
const history=()=>({...createGuestSyncState(),initialized:true,seekId:null});
const base={position:102,playing:true,buffering:false,rate:1,seek_id:null};

test("brief stalls do not interrupt playback; sustained stalls preserve buffer",()=>{
    const v=video(), h=history(), stall={...base,playing:false,buffering:true};
    synchronizeGuest(v,stall,0,true,h,1000);
    assert.equal(v.paused,false);
    synchronizeGuest(v,stall,0,true,h,3999);
    assert.equal(v.paused,false);
    synchronizeGuest(v,stall,0,true,h,4001);
    assert.equal(v.paused,true);
    assert.equal(v.seekCount,0);
    assert.equal(synchronizeGuest(v,base,0,true,h,4100),true);
});

test("paused guests wait for buffer, and low-buffer active guests do not chase the host",()=>{
    const v=video({paused:true,end:104});
    assert.equal(synchronizeGuest(v,base,0,true,history(),5000),false);
    const playing=video({end:103});
    synchronizeGuest(playing,{...base,position:140},0,true,history(),6000);
    assert.equal(playing.playbackRate,1);
    assert.equal(playing.seekCount,0);
});

test("deliberate pause takes precedence even during a local seek",()=>{
    const v=video(); v.seeking=true;
    synchronizeGuest(v,{...base,playing:false,position:100},0,true,history(),7000);
    assert.equal(v.paused,true);
});

test("new explicit seek supersedes a prior seek and duplicate IDs do not repeat",()=>{
    const v=video(),h=history();
    synchronizeGuest(v,{...base,seek_id:"first",position:400},0,true,h,8000);
    assert.equal(v.currentTime,398);
    synchronizeGuest(v,{...base,seek_id:"second",position:500},0,true,h,8100);
    assert.equal(v.currentTime,498);
    synchronizeGuest(v,{...base,seek_id:"second",position:501},0,true,h,8200);
    assert.equal(v.seekCount,2);
});

test("disconnected stale guest pauses",()=>{
    const v=video();
    synchronizeGuest(v,base,7,false,history(),9000);
    assert.equal(v.paused,true);
});

test("modest drift uses bounded playback rate and large drift only seeks into buffered media",()=>{
    const v=video({end:150});
    synchronizeGuest(v,{...base,position:104},0,true,history(),10000);
    assert.ok(v.playbackRate>1&&v.playbackRate<=1.03);
    assert.equal(v.seekCount,0);
    const large=video({end:150});
    synchronizeGuest(large,{...base,position:115},0,true,history(),10000);
    assert.equal(large.currentTime,113);
    assert.equal(large.seekCount,1);
});
