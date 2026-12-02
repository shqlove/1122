import { useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogTitle, DialogDescription } from "@/components/ui/dialog";
import { api } from "./lib/api";

export const triageNames: Record<string,string> = {
  ai_needs_human: "🔴 AI 标红需人工", ai_suggest_repair: "🟡 AI 建议修音", ai_pass: "🟢 AI 初审通过",
};

export function BatchTriage({ids, refresh}: {ids: string[]; refresh: (force: boolean) => Promise<any>}) {
  const [plan,setPlan] = useState<any>(null), [run,setRun] = useState<any>(null);
  const [asr,setAsr] = useState(true), [visual,setVisual] = useState(true);
  const [busy,setBusy] = useState(false), [error,setError] = useState("");
  useEffect(() => {
    let live = true;
    api("qc_batch_triage_status").then(s => { if (live) setRun(s); }).catch(e => { if(live) setError(String(e)); });
    return () => { live = false; };
  }, []);
  useEffect(() => {
    if (run?.status !== "running") return;
    let live = true;
    const timer = setInterval(async () => {
      try {
        const state = await api("qc_batch_triage_status", run.run_id);
        if (!live) return;
        setRun(state);
        if (state.status !== "running") await refresh(true);
      } catch (e) { if (live) setError(String(e)); }
    }, 1500);
    return () => { live = false; clearInterval(timer); };
  }, [run?.run_id, run?.status]);
  return <section aria-label="批量 AI 预审" className="batch-scope">
    <div className="row wrap">
      <label><input type="checkbox" checked={asr} onChange={e=>setAsr(e.target.checked)}/>阿里云 ASR</label>
      <label><input type="checkbox" checked={visual} onChange={e=>setVisual(e.target.checked)}/>Codex 视觉初审</label>
      <Button disabled={!ids.length || busy || run?.status === "running"} onClick={async () => {
        setBusy(true); setError("");
        try { setPlan(await api("qc_batch_triage_preview", ids, asr, visual)); }
        catch(e) { setError(String(e)); } finally { setBusy(false); }
      }}>对所选 {ids.length} 条运行批量 AI 预审</Button>
    </div>
    {error && <p role="alert">{error}</p>}
    {run && <details open={run.status === "running"}><summary>
      预审{({running:"进行中",complete:"完成",interrupted:"中断",failed:"失败"} as Record<string,string>)[run.status]} · {run.done}/{run.total}
      {run.current && " · " + run.current}
    </summary>
      {run.results.map((r:any) => <p key={r.id}>{r.name} · {r.error || triageNames[r.triage_level]} {r.reason}</p>)}
      {run.error && <p>{run.error}</p>}
    </details>}
    <Dialog open={!!plan} onOpenChange={v=>{if(!v && !busy)setPlan(null);}}>
      <DialogContent><DialogTitle>确认本批 AI 预审</DialogTitle>
        <DialogDescription>本次共 {plan?.total} 条。将对其中 {plan?.uncached_count} 条未缓存原片调用阿里云 ASR 识别，预计 {plan?.call_count} 次识别请求，按阿里云账户计费。已缓存转写直接复用。</DialogDescription>
        <p>{plan?.run_visual ? "本机 Codex 离线时使用转写与媒体检查结果。" : "本批仅检查台词与媒体。"}</p>
        <details><summary>本批预审清单（{plan?.total} 条）</summary>
          <ul className="selected-source-list">{plan?.items.map((i:any)=><li key={i.id}>{i.name || i.id}</li>)}</ul></details>
        <div className="row"><Button variant="outline" disabled={busy} onClick={()=>setPlan(null)}>取消</Button>
          <Button disabled={busy} onClick={async () => {
            setBusy(true);setError("");
            try {setRun(await api("qc_batch_triage_start", plan.items.map((i:any)=>i.id), plan.run_asr, plan.run_visual, plan.run_id)); setPlan(null);}
            catch(e){setError(String(e));} finally{setBusy(false);}
          }}>确认并开始预审</Button></div>
      </DialogContent>
    </Dialog>
  </section>;
}
