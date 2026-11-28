import test from "node:test";
import assert from "node:assert/strict";
import {groupTreemapItems,layoutTreemapTiles} from "../src/pages/dashboard/components/storageTreemap.js";

test("root folders remain visible as two proportional tiles",()=>{
    const items=[{name:"Games",size:902.37},{name:"Movies",size:764.86}];
    const grouped=groupTreemapItems(items);
    assert.equal(grouped.length,2);
    const tiles=layoutTreemapTiles(grouped,600,350);
    assert.equal(tiles.length,2);
    assert.equal(tiles[0].item.name,"Games");
    assert.ok(Math.abs(tiles[0].width*tiles[0].height/(600*350)-902.37/(902.37+764.86))<1e-10);
});
test("small items are grouped without losing bytes or identities",()=>{
    const items=Array.from({length:80},(_,i)=>({name:String(i),size:i===0?1000:1}));
    const grouped=groupTreemapItems(items);
    assert.equal(grouped.length,2);
    assert.equal(grouped[1].items.length,79);
    assert.equal(grouped.reduce((sum,item)=>sum+item.size,0),1079);
    assert.equal(groupTreemapItems([{size:0},{size:NaN}]).length,0);
    const many=groupTreemapItems(Array.from({length:30},(_,i)=>({name:String(i),size:100})));
    assert.equal(many.length,12);
    assert.equal(many.at(-1).items.length,19);
});
test("responsive layout remains proportional, bounded and nonoverlapping",()=>{
    const items=groupTreemapItems(Array.from({length:25},(_,i)=>({name:String(i),size:26-i})));
    const total=items.reduce((sum,item)=>sum+item.size,0);
    for(const [w,h] of [[900,400],[320,520],[400,400]]) {
        const rects=layoutTreemapTiles(items,w,h);
        assert.equal(rects.length,items.length);
        for(const [i,r] of rects.entries()){
            assert.ok(r.x>=0 && r.y>=0 && r.x+r.width<=w+1e-8 && r.y+r.height<=h+1e-8);
            assert.ok(Math.abs(r.width*r.height/(w*h)-r.item.size/total)<1e-10);
            for(const s of rects.slice(i+1)){
                assert.ok(Math.min(r.x+r.width,s.x+s.width)-Math.max(r.x,s.x)<=1e-8 ||
                    Math.min(r.y+r.height,s.y+s.height)-Math.max(r.y,s.y)<=1e-8);
            }
        }
    }
    assert.deepEqual(layoutTreemapTiles([],100,100),[]);
});
