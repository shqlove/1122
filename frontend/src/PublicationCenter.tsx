import { useEffect, useState, type ComponentType } from "react";
import { Play, RefreshCw, Plus, Film } from "lucide-react";
import { Button } from "@/components/ui/button";
import { api } from "./lib/api";
import { ReviewCard, type PendingReview } from "./PublicationReview";

const labels: Record<string,string> = {
  queued:"待分发", uploaded:"已传待发布", draft_saved:"已存草稿", pending:"发布待核验", published:"已确认发布", scheduled:"已定时"
};
const evidence: Record<string,string> = {
  cover:"原片封面", prepared:"选片页", armed:"提交前设置", result:"提交结果", verification:"核验画面", account:"账号主页", work:"作品详情"
};
const modes: Record<string,string> = {public:"公开",draft:"草稿",scheduled:"定时"};
type Row = {
  status:string; slot:string; account:string; title:string; excerpt:string; file:string; caption:string; hashtags:string[];
  time?:number; batch_id?:string; media_id?:string; selection?:string; manual?:boolean; original_binding?:boolean;
  warnings?:{reasons:string[];previous_slot:string;account:string;time:number;title:string}[];
  evidence:string[]; duration?:number; detail?:string; digest:string; overlap:string[]; sheet?:string; revision?:number;
  generated?:boolean; verified_at?:number; link?:string; mode?:string; schedule?:string; result:string;
};
type Snapshot = {rows:Row[]; reviews:PendingReview[]};
type Props = {
  initial:{slot:string;status:string}; items:any[]; Poster:ComponentType<{item:any}>; play:(item:any)=>void;
  onPrepared:(id:string)=>void; reloadLibrary:()=>Promise<void>;
};
const date = (t?:number) => t ? new Date(t*1000).toLocaleString("zh-CN",{hour12:false}) : "时间未记录";
const day = (t?:number) => t ? new Date(t*1000).toLocaleDateString("sv-SE") : "";
const name = (item:any) => [item.project_name,item.path?.split(/[\\/]/).pop(),item.output_sha256?.slice(0,8)].filter(Boolean).join(" · ");
const title = (r:Row) => r.title || (r.excerpt && "字幕摘录 · "+r.excerpt.slice(0,35)) || r.file || "标题未记录";

function Evidence({row}: {row:Row}) {
  const [image,setImage] = useState("");
  const [error,setError] = useState("");
  return <>
    <div className="row wrap">留存画面
      {!row.evidence.length && " · 无截图"}
      {row.evidence.map(k=><Button key={k} size="sm" variant="outline" onClick={async()=>{
        setError(""); setImage("");
        try {
          const result = await api("douyin_publish_preview",row.batch_id,row.slot,k);
          if (result) setImage(result); else setError("画面已不可用");
        } catch(e) {setError(String(e));}
      }}>{evidence[k]}</Button>)}
      {image && <Button size="sm" variant="ghost" onClick={()=>setImage("")}>关闭画面</Button>}
      {error && <span role="alert">{error}</span>}
    </div>
    {image && <img className="max-h-[65vh] max-w-full" src={image} alt="留存截图"/>}
  </>;
}

function Manual({posts,busy,save,cancel}:{posts:any[];busy:boolean;save:(data:any)=>void;cancel:()=>void}) {
  const [confirmed,setConfirmed] = useState(false);
  return <form className="pub-manual" onChange={e=>{if (!(e.target instanceof HTMLInputElement && e.target.name==="confirmed")) setConfirmed(false);}}
    onSubmit={e=>{
      e.preventDefault();
      if (!confirmed || busy) return;
      const data = new FormData(e.currentTarget);
      const file = posts.find(i=>i.id===data.get("media_id"));
      save({slot:data.get("slot"),account:data.get("account"),title:data.get("title"),link:data.get("link"),
        caption:data.get("caption"),hashtags:String(data.get("tags")).split(/\s+/).filter(Boolean),
        time:new Date(String(data.get("time"))).getTime()/1000,media_id:file?.id,digest:file?.output_sha256,confirmed});
    }}>
    <strong>补录已发布作品</strong>
    <p>用于工作台之外发布的作品。待核验记录请在原条目核验。关联成片后，同文件和同源版本将禁止再发。</p>
    <fieldset disabled={busy}>
      <select name="slot" aria-label="补录手机"><option value="01">01 号</option><option value="02">02 号</option></select>
      <input required name="account" placeholder="抖音账号" aria-label="补录账号"/>
      <input required name="title" placeholder="作品标题" aria-label="补录标题"/>
      <input required type="datetime-local" name="time" aria-label="实际发布时间"/>
      <input name="caption" placeholder="文案（可选）" aria-label="补录文案"/>
      <input name="tags" placeholder="话题用空格分隔" aria-label="补录话题"/>
      <select name="media_id" aria-label="关联本地成片"><option value="">关联本地成片，或填写作品链接</option>
        {posts.filter(i=>i.available&&!i.trashed).map(i=><option key={i.id} value={i.id}>{name(i)}</option>)}</select>
      <input name="link" type="url" aria-label="作品链接" placeholder="抖音作品链接（不含问号及参数）"/>
      <label><input name="confirmed" type="checkbox" checked={confirmed} onChange={e=>setConfirmed(e.target.checked)}/>
        已在抖音核对原账号、作品和发布时间</label>
      <Button size="sm" type="submit" disabled={!confirmed}>确认补录</Button>
      <Button type="button" size="sm" variant="ghost" onClick={cancel}>取消</Button>
    </fieldset>
  </form>;
}

export function PublicationCenter({initial,items,Poster,play,onPrepared,reloadLibrary}:Props) {
  const [snapshot,setSnapshot] = useState<Snapshot>();
  const [filter,setFilter] = useState(initial);
  const [query,setQuery] = useState("");
  const [account,setAccount] = useState("");
  const [stamp,setStamp] = useState("");
  const [error,setError] = useState("");
  const [manual,setManual] = useState(false);
  const [busy,setBusy] = useState(false);
  const [limit,setLimit] = useState(24);
  const posts = items.filter(i=>i.kind==="post" && i.output_sha256);
  const byId = new Map(posts.map(i=>[i.id,i]));
  const rows = snapshot?.rows || [];
  const visible = rows.filter(r=>(!filter.status || r.status===filter.status) && (!filter.slot || r.slot===filter.slot)
    && (!account || r.account===account) && (!stamp || day(r.time)===stamp)
    && [r.title,r.file,r.caption,r.excerpt,r.digest].join(" ").toLowerCase().includes(query.trim().toLowerCase()));
  async function refresh() {
    setBusy(true); setError("");
    try {setSnapshot(await api("douyin_publication_center"));}
    catch(e) {setError(String(e));}
    finally {setBusy(false);}
  }
  useEffect(()=>{void refresh();},[]);
  useEffect(()=>{setFilter(initial);setStamp("");setQuery("");setAccount("");},[initial]);
  function reset(slot="",status="") {
    setFilter({slot,status}); setStamp(""); setQuery(""); setAccount(""); setLimit(24);
  }
  async function prepare(row:Row, makePublic=false) {
    if (busy) return;
    setBusy(true); setError("");
    try {
      const batch = await api("douyin_prepare_selected",row.slot,row.selection,makePublic);
      onPrepared(batch.id);
    } catch(e) {setError(String(e));}
    finally {setBusy(false);}
  }
  return <section className="pub-center">
    <div className="row wrap">
      <strong>手机发布记录</strong>
      <Button size="sm" variant="outline" disabled={busy} onClick={()=>void refresh()}><RefreshCw size={14}/>刷新记录</Button>
      <Button size="sm" variant="outline" disabled={busy} onClick={()=>setManual(!manual)}><Plus size={14}/>补录历史</Button>
      <span className="muted">含本地记录和人工补录，未连接抖音全量历史。</span>
    </div>
    {manual && <Manual posts={posts} busy={busy} cancel={()=>setManual(false)} save={async spec=>{
      setBusy(true); setError("");
      try {
        await api("douyin_manual_publication",spec); setManual(false); reset(spec.slot,"published");
        await Promise.all([refresh(),reloadLibrary()]);
      } catch(e) {setError(String(e));} finally {setBusy(false);}
    }}/>}
    {error && <p role="alert" className="notice error">{error}</p>}
    <div className="pub-stats">{["01","02"].map(slot=><div key={slot}>
      <strong>{slot} 号</strong>
      {Object.keys(labels).filter(k=>k!=="scheduled").map(k=><button key={k}
        aria-pressed={filter.slot===slot && filter.status===k} onClick={()=>reset(slot,k)}>
        {labels[k]} <b>{snapshot ? rows.filter(r=>r.slot===slot && !r.original_binding && r.status===k).length : "—"}</b>
      </button>)}
    </div>)}</div>
    <p className="muted">统计按当前手机绑定计算。同一作品可同时排队、已传和存草稿，各项不能相加。已传按分发记录统计，预检时重新核对 USB。</p>
    <div className="pub-filters">
      <select aria-label="发布状态" value={filter.status} onChange={e=>setFilter({...filter,status:e.target.value})}>
        <option value="">全部状态</option>{Object.entries(labels).map(([k,v])=><option value={k} key={k}>{v}</option>)}
      </select>
      <select aria-label="发布手机" value={filter.slot} onChange={e=>setFilter({...filter,slot:e.target.value})}>
        <option value="">全部手机</option><option value="01">01 号</option><option value="02">02 号</option>
      </select>
      <select aria-label="发布账号" value={account} onChange={e=>setAccount(e.target.value)}>
        <option value="">全部账号</option>{[...new Set(rows.map(r=>r.account).filter(Boolean))].map(a=><option key={a}>{a}</option>)}
      </select>
      <input type="date" aria-label="记录日期" value={stamp} onChange={e=>setStamp(e.target.value)}/>
      <input type="search" aria-label="搜索发布记录" placeholder="标题、文案、字幕或文件名" value={query} onChange={e=>setQuery(e.target.value)}/>
      <Button variant="ghost" size="sm" onClick={()=>reset()}>清空筛选</Button>
    </div>
    <strong>{filter.status?labels[filter.status]:"全部记录"} · {visible.length} 条</strong>
    {!snapshot && busy && <p role="status">正在读取本地记录…</p>}
    {snapshot && !visible.length && <p className="muted">没有符合条件的记录。</p>}
    {visible.slice(0,limit).map(r=>{
      const item=byId.get(r.media_id);
      const review=snapshot?.reviews.find(v=>v.batch_id===r.batch_id && v.slot===r.slot);
      const versions=posts.filter(i=>i.id!==r.media_id && ((r.sheet && (i.qc_scene_sheet_id||i.scene_sheet_id)===r.sheet)
        || (item?.source_sha256 && i.source_sha256===item.source_sha256)));
      const when=r.status==="uploaded"?"分发":r.status==="queued"?"排队":r.manual?"发布":"提交";
      return <article className="pub-record" key={[r.batch_id||r.selection||r.digest,r.slot,r.status].join("-")}>
        <button className="pub-cover" disabled={!item?.available} aria-label={"播放 "+title(r)} onClick={()=>play({...item,publicationDigest:r.digest})}>
          {item?.available ? <><Poster item={item}/><Play size={22} fill="white"/></> : <Film/>}
          {!!r.duration && <span>{Number(r.duration).toFixed(1)} 秒</span>}
        </button>
        <div className="grid min-w-0 gap-2">
          <div className="row wrap">
            <span className={"pub-tag "+r.status}>{labels[r.status]}</span>
            <b>{r.slot} 号{r.original_binding && "（原绑定）"} · {r.account || "账号待核对"}</b>
            <span className="muted">{when}于 {date(r.time)}</span>
            {r.manual && <span>人工补录</span>}{r.verified_at && <span>已人工核验</span>}
          </div>
          <h3>{title(r)}</h3>
          <p className="muted">{r.file} {r.digest && " · "+r.digest.slice(0,10)} {!item?.available && " · 无本地预览"}</p>
          {!!r.overlap.length && <p className="text-amber-800">同一成片也在 · {r.overlap.map(k=>labels[k]).join("、")}</p>}
          {r.status==="pending" && <p>{r.result==="reviewing"?"抖音审核中":"提交结果不明"} · 请先核验，勿重复提交。</p>}
          {!!r.warnings?.length && <details className="text-amber-800">
            <summary>有 {r.warnings.length} 条相似记录 · {r.warnings[0].reasons.join("、")}</summary>
            {r.warnings.map((w,i)=><p key={i}>{w.previous_slot} 号 {w.account} · {date(w.time)} · {w.title} · {w.reasons.join("、")}</p>)}
          </details>}
          {r.status==="uploaded" && <div className="row wrap">
            <Button size="sm" disabled={busy} onClick={()=>void prepare(r)}>预检这一条</Button>
            {r.mode==="draft" && <Button size="sm" variant="outline" disabled={busy} onClick={()=>void prepare(r,true)}>改为公开并预检原片</Button>}
            <span>{modes[r.mode||"public"]} {r.schedule} · 预检后需另行确认</span>
          </div>}
          {r.status==="draft_saved" && r.overlap.includes("uploaded") &&
            <Button className="justify-self-start" size="sm" variant="outline" onClick={()=>{reset(r.slot,"uploaded");setQuery(r.digest);}}>查看已传原片</Button>}
          <details>
            <summary>文案、发布凭据与来源</summary>
            <div className="grid gap-2 pt-2">
              <p>标题 · {r.title||"未记录"}　文案 · {r.caption||"未记录"}　话题 · {r.hashtags.join(" ")||"未记录"}</p>
              <p>AI 声明 · {r.generated==null?"未记录":r.generated?"按规则需声明，实际回显请核对留存画面":"无生成标记"}
                {r.mode && "　计划 · "+modes[r.mode]} {r.schedule}</p>
              {r.excerpt && <p>字幕 · {r.excerpt}</p>}
              {r.detail && <p>记录 · {r.detail}</p>}
              {r.verified_at && <p>人工核验于 {date(r.verified_at)}</p>}
              {r.link && <p>作品链接 · {r.link}</p>}
              <Evidence row={r}/>
              <p>制作单 · {r.sheet||"未关联"} {r.revision && " · 版本 "+r.revision}</p>
              {item?.source_id && items.find(i=>i.id===item.source_id)?.available &&
                <Button className="justify-self-start" variant="outline" size="sm" onClick={()=>play(items.find(i=>i.id===item.source_id))}>播放来源原片</Button>}
              {versions.map(i=><button className="text-left underline" key={i.id} disabled={!i.available} onClick={()=>play(i)}>
                相关版本 · {name(i)} {i.available?"播放":"不可用"}</button>)}
            </div>
          </details>
        </div>
        {review && <div className="col-span-full"><ReviewCard row={review} disabled={busy} refresh={async()=>{await refresh();await reloadLibrary();}}/></div>}
      </article>;
    })}
    {visible.length>limit && <Button variant="outline" onClick={()=>setLimit(limit+24)}>查看更多</Button>}
  </section>;
}
