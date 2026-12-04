import {useCallback,useEffect,useLayoutEffect,useRef,useState} from "react";
import {SLIDE_GAP,slideViewport,slideScrollTarget} from "./slideScroll.js";
import {PreviewMessage,getPreviewUrl} from "./previewShared.jsx";
import {attr,child,children,descendants,relationshipId,fetchOfficePackage} from "./officePackage.js";

const hex = value => /^[0-9a-f]{6}$/i.test(value || "") ? "#"+value : undefined;
const num = (value, fallback=0) => Number.isFinite(Number(value)) && value != null ? Number(value) : fallback;
const clamp = (value,min,max) => Math.max(min,Math.min(max,value));
const val = (node,name) => attr(child(node,name),"val");
const on = (node,name) => Boolean(child(node,name)) && !["0","false","off"].includes(val(node,name));
const align = value => ({l:"left",ctr:"center",c:"center",r:"right",just:"justify",both:"justify"}[value] || (["left","right","center"].includes(value)?value:undefined));
function color(node,theme={}) {
    return hex(attr(child(node,"srgbClr"),"val")) || theme[attr(child(node,"schemeClr"),"val")] || hex(attr(child(node,"sysClr"),"lastClr"));
}
function wordStyle(p) {
    const r=child(p,"rPr");
    const size=val(r,"sz") == null ? null : num(val(r,"sz"),22)/2;
    return {fontWeight:on(r,"b")?700:undefined,fontStyle:on(r,"i")?"italic":undefined,
        textDecoration:[on(r,"u")?"underline":"",on(r,"strike")?"line-through":""].filter(Boolean).join(" ")||undefined,
        color:hex(val(r,"color")),fontSize:size == null ? undefined : clamp(size,6,96)+"pt"};
}
async function wordRun(run,pkg,rels) {
    const values=[];
    for(const item of children(run)) {
        if(item.localName==="t") values.push({type:"text",text:item.textContent});
        else if(item.localName==="tab") values.push({type:"text",text:"    "});
        else if(item.localName==="br"||item.localName==="cr") values.push({type:"break"});
        else if(item.localName==="drawing"||item.localName==="pict") {
            const blip=descendants(item,"blip")[0];
            const id=attr(blip,"embed");
            const url=await pkg.image(rels.get(id));
            if(url) {
                const extent=descendants(item,"extent")[0];
                values.push({type:"image",url,width:clamp(num(attr(extent,"cx"),0)/9525,0,1200)});
            }
        }
    }
    return {style:wordStyle(run),values};
}
async function wordBlocks(parent,pkg,rels) {
    const blocks=[];
    for(const node of children(parent)) {
        if(node.localName==="p") {
            const p=child(node,"pPr"), heading=/^heading\s*(\d)/i.exec(val(p,"pStyle")||"");
            const runs=[];
            for(const entry of children(node)) {
                const group=entry.localName==="r"?[entry]:["hyperlink","smartTag","sdt","ins"].includes(entry.localName)?descendants(entry,"r"):[];
                for(const run of group) runs.push(await wordRun(run,pkg,rels));
            }
            blocks.push({type:"paragraph",runs,heading:heading?Number(heading[1]):0,align:align(val(p,"jc")),
                bullet:Boolean(child(p,"numPr")),before:num(attr(child(p,"spacing"),"before"))/20,after:num(attr(child(p,"spacing"),"after"),100)/20});
        } else if(node.localName==="tbl") {
            const rows=[];
            for(const row of children(node,"tr")) {
                const cells=[];
                for(const cell of children(row,"tc")) cells.push({span:clamp(num(val(child(cell,"tcPr"),"gridSpan"),1),1,100),blocks:await wordBlocks(cell,pkg,rels)});
                rows.push(cells);
            }
            blocks.push({type:"table",rows});
        } else if(node.localName==="sdt") blocks.push(...await wordBlocks(child(node,"sdtContent"),pkg,rels));
    }
    return blocks;
}
function WordBlocks({blocks}) {
    return blocks.map((block,i)=>block.type==="table"?<div key={i} className="my-3 overflow-x-auto"><table className="w-full border-collapse text-sm"><tbody>{block.rows.map((row,j)=><tr key={j}>{row.map((cell,k)=><td key={k} colSpan={cell.span} className="border border-gray-400 p-2 align-top"><WordBlocks blocks={cell.blocks}/></td>)}</tr>)}</tbody></table></div>:
        <p key={i} style={{textAlign:block.align,marginTop:block.before,marginBottom:block.after,fontWeight:block.heading?700:undefined,fontSize:block.heading?Math.max(14,26-block.heading*2)+"pt":undefined,whiteSpace:"pre-wrap",overflowWrap:"anywhere"}}>
            {block.bullet&&"• "}{block.runs.length?block.runs.map((run,j)=><span key={j} style={run.style}>{run.values.map((v,k)=>v.type==="break"?<br key={k}/>:v.type==="image"?<img key={k} alt="Embedded document image" src={v.url} style={{width:v.width||"auto",maxWidth:"100%",height:"auto",verticalAlign:"middle"}}/>:<span key={k}>{v.text}</span>)}</span>):<br/>}
        </p>);
}
function slideTheme(xml) {
    const scheme=descendants(xml,"clrScheme")[0], result={};
    for(const item of children(scheme)) result[item.localName]=hex(attr(child(item,"srgbClr"),"val"))||hex(attr(child(item,"sysClr"),"lastClr"));
    return {...result,tx1:result.dk1||"#111111",tx2:result.dk2||"#444444",bg1:result.lt1||"#ffffff",bg2:result.lt2||"#eeeeee"};
}
function slideParagraph(p,theme,defaultSize=18) {
    const props=child(p,"pPr"), def=child(props,"defRPr");
    return {align:align(attr(props,"algn")),bullet:attr(child(props,"buChar"),"char"),runs:children(p).filter(x=>["r","fld","br"].includes(x.localName)).map(run=>{
        if(run.localName==="br")return {break:true};
        const r=child(run,"rPr");
        return {text:child(run,"t")?.textContent||"",color:color(child(r,"solidFill"),theme)||color(child(def,"solidFill"),theme),size:clamp(num(attr(r,"sz")||attr(def,"sz"),defaultSize*100)/100,6,180),bold:attr(r,"b")==="1",italic:attr(r,"i")==="1",underline:attr(r,"u")&&attr(r,"u")!=="none"};
    })};
}
async function slideData(pkg,path,theme) {
    const xml=await pkg.xml(path), rels=await pkg.relationships(path);
    if(!xml) throw Error("Slide data is missing.");
    const layoutPath=[...rels.values()].find(p=>/^ppt\/slideLayouts\/[^/]+\.xml$/.test(p));
    const layout=layoutPath?await pkg.xml(layoutPath):null;
    const layoutRels=layoutPath?await pkg.relationships(layoutPath):new Map();
    const masterPath=[...layoutRels.values()].find(p=>/^ppt\/slideMasters\/[^/]+\.xml$/.test(p));
    const master=masterPath?await pkg.xml(masterPath):null;
    const masterRels=masterPath?await pkg.relationships(masterPath):new Map();
    const themePath=[...masterRels.values()].find(p=>/^ppt\/theme\/[^/]+\.xml$/.test(p));
    if(themePath) theme=slideTheme(await pkg.xml(themePath));
    const shapes=descendants(xml,"spTree")[0];
    const placeholder=node=>descendants(node,"ph")[0];
    const matchPlaceholder=(root,ph)=>{
        if(!ph)return null;
        const idx=attr(ph,"idx"),type=attr(ph,"type")||"obj";
        const candidates=children(descendants(root,"spTree")[0],"sp");
        return candidates.find(n=>idx!=null&&attr(placeholder(n),"idx")===idx)
            ||candidates.find(n=>placeholder(n)&&(attr(placeholder(n),"type")||"obj")===type)
            ||(type==="ctrTitle"?candidates.find(n=>attr(placeholder(n),"type")==="title"):null);
    };
    const transformOf=node=>child(child(node,"spPr"),"xfrm")||child(node,"xfrm");
    const backgroundOf=root=>color(descendants(child(child(root,"cSld"),"bg"),"solidFill")[0],theme);
    const background=backgroundOf(xml)||backgroundOf(layout)||backgroundOf(master)||theme.bg1||"#fff";
    const items=[];
    for(const node of children(shapes)) {
        if(!["sp","pic","graphicFrame"].includes(node.localName)) continue;
        const ph=placeholder(node), inherited=matchPlaceholder(layout,ph), masterShape=matchPlaceholder(master,placeholder(inherited)||ph);
        const props=child(node,"spPr"), transform=transformOf(node)||transformOf(inherited)||transformOf(masterShape);
        if(!transform) continue;
        const off=child(transform,"off"),ext=child(transform,"ext");
        const x=num(attr(off,"x")),y=num(attr(off,"y")),w=num(attr(ext,"cx")),h=num(attr(ext,"cy"));
        if(w<=0||h<=0)continue;
        const box={x,y,w,h,rotation:num(attr(transform,"rot"))/60000,fill:color(child(props,"solidFill"),theme),stroke:color(child(child(props,"ln"),"solidFill"),theme)};
        if(node.localName==="pic"){
            const url=await pkg.image(rels.get(attr(descendants(node,"blip")[0],"embed")));
            if(url) items.push({...box,url});
        }else if(node.localName==="graphicFrame"){
            const table=descendants(node,"tbl")[0];
            if(table)items.push({...box,table:children(table,"tr").map(row=>children(row,"tc").map(cell=>descendants(cell,"t").map(t=>t.textContent).join(" ")))});
        }else{
            const tx=child(node,"txBody");
            const phType=attr(ph,"type")||"obj";
            const defaultSize=["title","ctrTitle"].includes(phType)?32:18;
            items.push({...box,paragraphs:children(tx,"p").map(p=>slideParagraph(p,theme,defaultSize)),ellipse:attr(child(props,"prstGeom"),"prst")==="ellipse"});
        }
    }
    return {background,items};
}
function Slide({slide,width,height,scale}) {
    return <div style={{width:width*scale,height:height*scale,position:"relative",overflow:"hidden",background:slide.background,flexShrink:0}}>
        {slide.items.map((shape,i)=><div key={i} style={{position:"absolute",left:shape.x*scale/9525,top:shape.y*scale/9525,width:shape.w*scale/9525,height:shape.h*scale/9525,
            transform:"rotate("+shape.rotation+"deg)",background:shape.fill,border:shape.stroke?"1px solid "+shape.stroke:undefined,borderRadius:shape.ellipse?"50%":undefined,overflow:"hidden",boxSizing:"border-box",color:"#111"}}>
            {shape.url?<img src={shape.url} alt="Slide image" style={{width:"100%",height:"100%",objectFit:"fill"}}/>:shape.table?<table style={{width:"100%",height:"100%",fontSize:Math.max(8,12*scale),borderCollapse:"collapse"}}><tbody>{shape.table.map((r,j)=><tr key={j}>{r.map((c,k)=><td key={k} style={{border:"1px solid #999",padding:2}}>{c}</td>)}</tr>)}</tbody></table>:
                <div style={{padding:4*scale,whiteSpace:"pre-wrap",overflowWrap:"anywhere"}}>{shape.paragraphs?.map((p,j)=><div key={j} style={{textAlign:p.align,lineHeight:1.15}}>{p.bullet&&p.bullet+" "}{p.runs.map((r,k)=>r.break?<br key={k}/>:<span key={k} style={{fontSize:r.size*4/3*scale,color:r.color,fontWeight:r.bold?700:400,fontStyle:r.italic?"italic":undefined,textDecoration:r.underline?"underline":undefined}}>{r.text}</span>)}</div>)}</div>}
        </div>)}
    </div>;
}
/** Load slide content only near the viewport. The outer slot never changes size. */
function LazySlide({data,path,scale}) {
    const [slide,setSlide]=useState(null),[error,setError]=useState("");
    useEffect(()=>{
        let cancelled=false;
        setSlide(null);setError("");
        slideData(data.pkg,path,data.theme).then(value=>{
            if(!cancelled)setSlide(value);
        }).catch(error=>{
            if(!cancelled)setError(error.message||"Could not display slide.");
        });
        return()=>{cancelled=true;};
    },[data,path]);
    if(error)return <PreviewMessage message={error}/>;
    if(!slide)return <PreviewMessage message="Loading slide…"/>;
    return <Slide slide={slide} width={data.width} height={data.height} scale={scale}/>;
}

export default function OfficeDocumentViewer({fileId,publicToken,kind,fileName,resumeState,onResumeStateChange}) {
    const [data,setData]=useState(null),[error,setError]=useState(""),[index,setIndex]=useState(0),[zoom,setZoom]=useState(1),[width,setWidth]=useState(0);
    const [visible,setVisible]=useState({first:0,last:0});
    const viewport=useRef(null);
    const currentIndex=useRef(0);
    const requestedScroll=useRef(null);
    const resumeAppliedRef=useRef(false);
    const count=data?.slides?.length||0;
    const scale=count?width/data.width*zoom:1;
    const slideHeight=count?data.height*scale:0;
    const slideWidth=count?data.width*scale:0;
    const updateVisible=useCallback((requested=null)=>{
        const node=viewport.current;
        if(!node||!count||slideHeight<=0)return;
        const result=slideViewport(count,slideHeight,node.scrollTop,node.clientHeight,
            Math.max(0,node.scrollHeight-node.clientHeight),requested);
        currentIndex.current=result.index;
        setIndex(result.index);
        setVisible(old=>old.first===result.first&&old.last===result.last?old:{first:result.first,last:result.last});
    },[count,slideHeight]);
    const goToSlide=useCallback(target=>{
        const node=viewport.current;
        if(!node||!count||slideHeight<=0)return;
        const next=Math.max(0,Math.min(count-1,target));
        const top=slideScrollTarget(next,count,slideHeight,Math.max(0,node.scrollHeight-node.clientHeight));
        // Several slides may fit on a phone screen. Even when the requested
        // slide is already visible at the bottom, the arrow advances exactly one.
        requestedScroll.current={top,index:next};
        node.scrollTop=top;
        updateVisible(next);
    },[count,slideHeight,updateVisible]);
    const handleScroll=useCallback(()=>{
        const node=viewport.current;
        if(!node)return;
        const requested=requestedScroll.current;
        if(requested&&Math.abs(node.scrollTop-requested.top)<=1){
            updateVisible(requested.index);
        }else{
            requestedScroll.current=null;
            updateVisible();
        }
        if(!resumeAppliedRef.current||!onResumeStateChange||!data)return;
        if(data.blocks){
            const maximum=Math.max(0,node.scrollHeight-node.clientHeight);
            onResumeStateChange({kind:"office",unit:"document",scroll_ratio:maximum>0?Math.max(0,Math.min(1,node.scrollTop/maximum)):0,zoom});
        }else if(count&&slideHeight>0){
            const slide=node.querySelector(`[data-pptx-slide="${currentIndex.current+1}"]`);
            if(slide){
                const top=slide.getBoundingClientRect().top-node.getBoundingClientRect().top+node.scrollTop;
                const offset=Math.max(0,Math.min(1,(node.scrollTop-top)/Math.max(1,slide.clientHeight)));
                onResumeStateChange({kind:"office",unit:"slide",slide:currentIndex.current+1,slide_count:count,offset,zoom});
            }
        }
    },[count,data,onResumeStateChange,slideHeight,updateVisible,zoom]);
    useLayoutEffect(()=>{
        const node=viewport.current;
        if(!node||!data||width<=0)return;
        if(resumeAppliedRef.current)return;
        const state=resumeState?.kind==="office"?resumeState:null;
        const targetZoom=state&&Number.isFinite(Number(state.zoom))?Math.max(0.5,Math.min(3,Number(state.zoom))):1;
        if(Math.abs(zoom-targetZoom)>0.001){
            setZoom(targetZoom);
            return;
        }
        if(data.blocks){
            if(state?.unit==="document"){
                const maximum=Math.max(0,node.scrollHeight-node.clientHeight);
                node.scrollTop=maximum*Math.max(0,Math.min(1,Number(state.scroll_ratio)||0));
            }
            resumeAppliedRef.current=true;
            return;
        }
        if(count&&slideHeight>0){
            const target=state?.unit==="slide"?Math.max(1,Math.min(count,Math.trunc(Number(state.slide)||1))):1;
            currentIndex.current=target-1;
            setIndex(target-1);
            const slide=node.querySelector(`[data-pptx-slide="${target}"]`);
            if(slide){
                const rect=slide.getBoundingClientRect();
                const top=rect.top-node.getBoundingClientRect().top+node.scrollTop;
                const offset=state?.unit==="slide"?Math.max(0,Math.min(1,Number(state.offset)||0)):0;
                node.scrollTop=Math.max(0,Math.min(node.scrollHeight-node.clientHeight,top+offset*rect.height-12));
                updateVisible(target-1);
            }
            resumeAppliedRef.current=true;
            return;
        }
    },[count,data,resumeState,slideHeight,updateVisible,width,zoom]);
    useEffect(()=>{
        if(resumeAppliedRef.current)handleScroll();
    },[handleScroll,zoom]);

    useEffect(()=>{
        const controller=new AbortController();let pkg=null,closed=false;
        setData(null);setError("");setIndex(0);setVisible({first:0,last:0});setZoom(1);
        currentIndex.current=0;requestedScroll.current=null;resumeAppliedRef.current=false;
        if(viewport.current){viewport.current.scrollTop=0;viewport.current.scrollLeft=0;}
        (async()=>{
            try{
                const url=await getPreviewUrl(fileId,publicToken,controller.signal);
                pkg=await fetchOfficePackage(url,controller.signal);
                if(closed){pkg.close();return;}
                if(kind==="docx"){
                    const xml=await pkg.xml("word/document.xml");if(!xml)throw Error("Not a valid DOCX document.");
                    const blocks=await wordBlocks(child(xml,"body"),pkg,await pkg.relationships("word/document.xml"));
                    if(!closed)setData({blocks});
                }else{
                    const path="ppt/presentation.xml",xml=await pkg.xml(path);if(!xml)throw Error("Not a valid PPTX presentation.");
                    const rels=await pkg.relationships(path);
                    const slides=children(child(xml,"sldIdLst"),"sldId").map(n=>rels.get(relationshipId(n))).filter(Boolean);
                    if(!slides.length)throw Error("No slides found.");
                    const size=child(xml,"sldSz");
                    const theme=slideTheme(await pkg.xml("ppt/theme/theme1.xml"));
                    if(!closed)setData({pkg,slides,theme,width:Math.max(1,num(attr(size,"cx"),9144000)/9525),height:Math.max(1,num(attr(size,"cy"),5143500)/9525)});
                }
            }catch(e){if(!closed)setError(e.message||"Could not open Office document.");}
        })();
        return()=>{closed=true;controller.abort();pkg?.close();};
    },[fileId,publicToken,kind]);
    useEffect(()=>{
        const node=viewport.current;if(!node)return;
        const measure=()=>{
            const css=window.getComputedStyle(node);
            const padding=(parseFloat(css.paddingLeft)||0)+(parseFloat(css.paddingRight)||0);
            setWidth(Math.max(1,node.clientWidth-padding));
        };measure();
        const observer=new ResizeObserver(measure);observer.observe(node);return()=>observer.disconnect();
    },[]);
    return <div className="flex h-full min-h-0 min-w-0 flex-col bg-[#111713]">
        <div className="flex shrink-0 flex-wrap items-center justify-between gap-2 border-b border-[#344239] p-2 text-xs">
            <span className="min-w-0 truncate">{kind==="docx"?"Word document":"PowerPoint presentation"} · Read only</span>
            <div className="flex items-center gap-2">
                {data?.slides&&<><button aria-label="Previous slide" disabled={!index} onClick={()=>goToSlide(currentIndex.current-1)} className="rounded border px-2 py-1 disabled:opacity-30">‹</button><span>{index+1} / {data.slides.length}</span><button aria-label="Next slide" disabled={index>=data.slides.length-1} onClick={()=>goToSlide(currentIndex.current+1)} className="rounded border px-2 py-1 disabled:opacity-30">›</button></>}
                <button aria-label="Zoom out" onClick={()=>setZoom(z=>Math.max(.5,z-.25))} className="rounded border px-2 py-1">−</button><button onClick={()=>setZoom(1)} className="rounded border px-2 py-1">{Math.round(zoom*100)}%</button><button aria-label="Zoom in" onClick={()=>setZoom(z=>Math.min(3,z+.25))} className="rounded border px-2 py-1">+</button>
            </div>
        </div>
        <div ref={viewport} onScroll={handleScroll} data-no-pull-refresh="true" className="min-h-0 min-w-0 flex-1 overflow-auto p-3" style={{overflowAnchor:"none",overscrollBehavior:"contain",overflowX:count&&zoom<=1?"hidden":undefined}}>
            {error?<PreviewMessage message={error}/>:!data?<PreviewMessage message="Loading Office document…"/>:data.blocks?<article className="mx-auto bg-white p-5 text-black shadow-xl sm:p-10" style={{width:Math.max(1,Math.min(width,816)*zoom),fontFamily:"Arial, sans-serif",zoom:undefined}}><div style={{fontSize:14}}><WordBlocks blocks={data.blocks}/></div></article>:width>0?<div className="flex flex-col items-center" style={{width:Math.max(width,slideWidth),gap:SLIDE_GAP}}>
                {data.slides.map((path,i)=><section key={i+":"+path} aria-label={`Slide ${i+1} of ${count}`} data-pptx-slide={i+1} className="relative shrink-0 overflow-hidden bg-[#1c241f] shadow-md" style={{width:slideWidth,height:slideHeight}}>
                    {i>=visible.first&&i<=visible.last?<LazySlide data={data} path={path} scale={scale}/>:null}
                </section>)}
            </div>:<PreviewMessage message="Loading slides…"/>}
        </div>
        <div className="truncate border-t border-[#344239] px-3 py-1 text-xs text-[#9ba99f]">{fileName} · Layout may differ from Microsoft Office</div>
    </div>;
}
