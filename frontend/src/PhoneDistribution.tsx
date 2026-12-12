import { useEffect, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { api } from "./lib/api";
import { PublishPlanEditor, type PublishPlan } from "./PublishPlanEditor";
import { committed, PublicationDestination, type Publication } from "./Publication";

export type DistributionMedia = { id: string; path?: string; project_name?: string; available?: boolean; trashed?: boolean; publication?: Publication };
type Phone = { slot: string; suffix: string; online: boolean; operation?: string };
type Job = { id: string; slot: string; file: string; phase: string; detail: string; remote?: string; publication?: Publication };
type Row = { job_id: string; file: string; source: string; project?: string; slot: string; suffix: string;
  result: string; detail?: string; remote?: string; submitted?: boolean };
type Batch = { id: string; created: number; action: string; rows: Row[] };
type State = { phones: Phone[]; jobs: Job[]; error: string; batches: Batch[] };

const filename = (path = "") => path.split(/[\\/]/).pop();
const results: Record<string, string> = {
  uploaded: "已上传并核验", skipped_record: "此前已核验，本次跳过", found: "手机已有相同文件，本次跳过上传",
  registered: "已登记，结果待核对", queued: "待分发", verify: "待核验", missing: "待补传", done: "已核验",
};

function Receipt({ batch }: { batch: Batch }) {
  return <ul className="grid gap-2">{batch.rows.map((row, index) =>
    <li key={index} className="rounded-md border p-3">
      <strong className="break-all" title={row.source}>{row.file}</strong>
      {row.project && <small className="block muted">{row.project}</small>}
      <div>→ {row.slot} 号 iPhone · 尾号 {row.suffix}</div>
      <div>{results[row.result]}{row.submitted && row.result !== "uploaded" && " · 已尝试提交"}</div>
      {row.detail && ["queued", "verify", "missing"].includes(row.result) && <small>{row.detail}</small>}
      {row.remote && <small className="block muted">手机文件 {filename(row.remote)}</small>}
    </li>)}</ul>;
}

export function PhoneDistribution({ items, history, goPublish }: { items: DistributionMedia[]; history: boolean; goPublish: () => void }) {
  const [state, setState] = useState<State | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const running = useRef(false);
  const [choices, setChoices] = useState<Record<string, string[]>>({});
  const [receiptId, setReceiptId] = useState("");
  const [plans, setPlans] = useState<Record<string, PublishPlan>>({});
  const [planAttempt, setPlanAttempt] = useState(0);
  const [queued, setQueued] = useState(false);
  async function refresh() {
    setState(await api("phone_distribution_state"));
  }
  useEffect(() => { refresh().catch(e => setError(String(e))); }, []);

  async function run(action: () => Promise<any>) {
    if (running.current) return;
    running.current = true;
    setBusy(true);
    setError("");
    try {
      const reply = await action();
      setReceiptId((Array.isArray(reply) ? reply[0] : reply).batch_id);
    } catch (e) {
      setError(String(e));
    } finally {
      try { await refresh(); } catch (e) { setError(String(e)); }
      running.current = false;
      setBusy(false);
    }
  }

  const phones = state?.phones || [];
  const batches = state?.batches || [];
  const occupied = (slot: string) => phones.find(p => p.slot === slot)?.operation;
  const selected = (id: string) => (choices[id] || []).filter(slot => !occupied(slot));
  const distributable = items.filter(item =>
    !committed(item.publication) && item.available && !item.trashed && /\.mp4$/i.test(item.path || "")
  );
  const distributableIds = new Set(distributable.map(item => item.id));
  const idsKey = JSON.stringify([...distributableIds]);
  useEffect(() => {
    let active = true;
    const ids = JSON.parse(idsKey);
    if (!history && ids.length) {
      api("douyin_publish_plan_defaults", ids).then(result => {
        if (active) setPlans(current => ({...result, ...current}));
      }).catch(e => {if (active) setError(String(e));});
    }
    return () => {active = false;};
  }, [idsKey, history, planAttempt]);
  const plansReady = distributable.length > 0 && distributable.every(item => plans[item.id]);
  async function enqueue(slot: string) {
    if (running.current) return;
    running.current = true;
    setBusy(true); setError("");
    try {
      await api("publish_queue_add", distributable.map((item, index) => ({
        slot: slot === "alternate" ? (index % 2 === 0 ? "01" : "02") : slot, media_id:item.id, publish_plan:plans[item.id]
      })));
      setQueued(true);
    } catch (e) {setError(String(e));}
    finally {running.current = false; setBusy(false);}
  }
  const unassigned = distributable.filter(item => !selected(item.id).length);
  const assignments = Object.fromEntries(phones.map(phone => [phone.slot,
    distributable.filter(item => selected(item.id).includes(phone.slot)).map(item => item.id)
  ] as const).filter(([, ids]) => ids.length));
  const copies = Object.values(assignments).reduce((n, ids) => n + ids.length, 0);
  const crowded = phones.filter(phone => (assignments[phone.slot]?.length || 0) > 1);
  const receipt = batches.find(batch => batch.id === receiptId);
  const pendingJobs = state?.jobs.filter(job => job.phase !== "done") || [];

  return <div className="grid gap-4">
    {error && <p className="notice error" role="alert">{error}</p>}
    {state?.error && <p className="notice error" role="alert">{state.error}</p>}
    {!state && !error && <p role="status">正在读取设备和分发记录…</p>}
    {receipt && <section aria-label="本次分发结果"><h3>本次{receipt.action}结果</h3><Receipt batch={receipt}/></section>}
    {(queued || receipt) && !history && <div className="row wrap">{queued && <span role="status">已加入待发队列</span>}
      <Button onClick={goPublish}>前往技能大全核对发布 →</Button></div>}
    {!history && !receiptId && !queued && <>
      <div className="overflow-x-auto"><table className="w-full text-left">
        <thead><tr><th className="p-2">已选成片（{items.length} 条）</th>
          {phones.map(phone => <th className="p-2 whitespace-nowrap" key={phone.slot}>{phone.slot} 号 iPhone
            <small className="block muted">尾号 {phone.suffix} · {phone.online ? "在线" : "离线"}{phone.operation && " · " + phone.operation + "中"}</small></th>)}</tr></thead>
        <tbody>{items.map(item => <tr key={item.id} className="border-t">
          <td className="p-2"><strong className="break-all" title={item.path}>{filename(item.path) || item.id}</strong>
            <small className="block muted">{item.project_name}</small>
            {plans[item.id] && <details><summary>编辑发布计划 · {plans[item.id].title || "无标题"}</summary>
              <fieldset disabled={busy}><PublishPlanEditor mediaId={item.id} plan={plans[item.id]} onChange={plan => setPlans(p => ({...p, [item.id]:plan}))}/></fieldset>
            </details>}
            {committed(item.publication) ? <>
              <PublicationDestination publication={item.publication} />
              <small className="muted">{item.publication.status === "scheduled" ? "已定时" : "已发布"}成片不可再分发</small>
            </> : !distributableIds.has(item.id) && <small>该成片不可分发，请返回重新选择</small>}
          </td>
          {phones.map(phone => <td className="p-2" key={phone.slot}><label className="check-label">
            <input type="checkbox" aria-label={filename(item.path) + " 发给 " + phone.slot + " 号"}
              disabled={busy || !!phone.operation || !distributableIds.has(item.id)}
              checked={distributableIds.has(item.id) && selected(item.id).includes(phone.slot)} onChange={e => {
                const checked = e.target.checked;
                setChoices(current => {
                  const slots = current[item.id] || [];
                  return { ...current, [item.id]: checked ? [...slots, phone.slot] : slots.filter(s => s !== phone.slot) };
                });
              }}/>接收</label></td>)}
        </tr>)}</tbody>
      </table></div>
      <section className="rounded-md border p-3 grid gap-2" aria-label="本次发送清单">
        <h3>本次发送清单</h3>
        {distributable.map(item => <div key={item.id} className="break-all">{filename(item.path) || item.id}
          <strong> → {phones.filter(p => selected(item.id).includes(p.slot)).map(p => p.slot + " 号" + (p.online ? "" : "（离线待传）")).join("、") || "待选手机"}</strong></div>)}
        {!distributable.length && <small className="muted">没有可分发的成片</small>}
      </section>
      {!!crowded.length && <p className="notice error" role="alert">
        {crowded.map(p => p.slot + " 号").join("、")} iPhone 已选多条成片。「技能大全 → 抖音发布」每次每台手机仅支持 1 条待发视频，单台一次分发多条会导致自动发布阻塞。建议每台每次仅发 1 条，发完再发下一条。
      </p>}
      <div className="row wrap"><Button disabled={!plansReady || !state || busy || !copies || !!unassigned.length} onClick={() => run(() => api("phone_distribution_start", assignments, Object.fromEntries(distributable.map(i => [i.id, plans[i.id]]))))}>
        {busy ? "正在处理…" : `确认分发 · ${copies} 份至 ${Object.keys(assignments).length} 台手机`}</Button>
        {!!unassigned.length && <small>还有 {unassigned.length} 条成片待选手机</small>}</div>
      <fieldset disabled={busy || !plansReady} className="row wrap"><legend>加入待发排期队列</legend>
        <Button variant="outline" onClick={() => enqueue("alternate")}>交替分配给 01 / 02 号</Button>
        {["01","02"].map(slot => <Button key={slot} variant="outline" onClick={() => enqueue(slot)}>全部排入 {slot} 号</Button>)}
      </fieldset>
    </>}
    {history && <>
      {batches.filter(b => b.id !== receiptId).map(batch => <details key={batch.id} className="rounded-md border p-3">
        <summary className="cursor-pointer">{new Date(batch.created * 1000).toLocaleString("zh-CN", {hour12:false})} · {batch.action} · {batch.rows.length} 份 · {Array.from(new Set(batch.rows.map(r => r.slot + " 号"))).join("、")}</summary>
        <Receipt batch={batch}/>
      </details>)}
      {state && !batches.length && <p className="muted">新版分发清单将从下一次确认分发开始保存。</p>}
      {state && state.jobs.length > 0 && <details className="rounded-md border p-3"><summary className="cursor-pointer">按成片查看设备任务（{state.jobs.length}）</summary>
        {state.jobs.map(job => <div className="py-2 break-all" key={job.id}>
          {job.file} → {job.slot} 号 · {results[job.phase]}<small className="block muted">{job.detail}</small>
          {job.publication && <PublicationDestination publication={job.publication} />}
        </div>)}
      </details>}
    </>}
    {(history || receipt) && pendingJobs.length > 0 && <section aria-label="待处理分发任务">
      <h3>待处理任务</h3>
      {pendingJobs.map(job => {
        const published = committed(job.publication);
        return <div className="py-2" key={job.id}>
          <span className="break-all">{job.file} → {job.slot} 号 · {job.detail} {occupied(job.slot) && " · " + occupied(job.slot) + "中"}</span>
          {published && <>
            <PublicationDestination publication={job.publication} />
            <small className="muted">{job.publication.status === "scheduled" ? "已定时" : "已发布"}成片不可再分发</small>
          </>}
          <div className="row">
            {(!published || job.phase === "verify" || job.phase === "missing") &&
              <Button variant="outline" disabled={busy || !!occupied(job.slot)} onClick={() => run(() => api("phone_distribution_resume", job.id, false))}>
                {job.phase === "queued" ? "继续分发" : "复核手机"}
              </Button>}
            {job.phase === "missing" && !published &&
              <Button disabled={busy || !!occupied(job.slot)} onClick={() => run(() => api("phone_distribution_resume", job.id, true))}>复核后补传</Button>}
          </div>
        </div>;
      })}
    </section>}
    <div><Button variant="outline" disabled={busy} onClick={() => {setError(""); setPlanAttempt(n => n+1); refresh().catch(e => setError(String(e)));}}>刷新设备与记录</Button></div>
  </div>;
}
