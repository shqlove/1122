import { useEffect, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { api } from "./lib/api";
import { PublishPlanEditor, type PublishPlan } from "./PublishPlanEditor";

type Phone = {uploaded?:string[]; draft_count?:number; pending_count?:number; slot:string; has_target:boolean; published_count:number; ready_sha256?:string};
type Entry = {id: string; sha256?: string; media_id: string; file: string; publish_plan: PublishPlan};
type Queue = {slots: Record<string, Entry[]>; notices: string[]};
const slots = ["01", "02"];

export function PublishQueue({connected, disabled, onBusy, onDispatch, phones, occupied, openCenter}: {
  openCenter: (slot:string,status:string)=>void;
  phones: Phone[]; occupied: string[];
  connected: boolean; disabled: boolean; onBusy: (busy: boolean) => void; onDispatch: () => Promise<void>
}) {
  const [queue, setQueue] = useState<Queue | null>(null);
  const [error, setError] = useState("");
  const [excluded, setExcluded] = useState<string[]>([]);
  const [editing, setEditing] = useState<{id:string; plan:PublishPlan} | null>(null);
  const busy = useRef(false);
  const revision = useRef(0);
  async function refresh() {
    const rev = ++revision.current;
    try {
      const next = await api("publish_queue_state");
      if (rev === revision.current) {setQueue(next); setError("");}
    } catch (e) {if (rev === revision.current) setError(String(e));}
  }
  useEffect(() => {if (connected) void refresh(); return () => {++revision.current;};}, [connected]);
  async function run(action: () => Promise<Queue>, dispatched = false) {
    if (busy.current || disabled) return;
    busy.current = true; ++revision.current; onBusy(true); setError("");
    try {
      const next = await action();
      setQueue(next); setEditing(null);
      if (dispatched) await onDispatch();
    } catch (e) {await refresh(); setError(String(e));}
    finally {busy.current = false; onBusy(false);}
  }
  function move(slot: string, index: number, delta: number) {
    const ids = queue!.slots[slot].map(row => row.id);
    [ids[index], ids[index+delta]] = [ids[index+delta], ids[index]];
    return run(() => api("publish_queue_reorder", slot, ids));
  }
  const selected = slots.filter(s => queue?.slots[s]?.length && !excluded.includes(s) && !occupied.includes(s));
  return <section className="queue-card" aria-label="手机分发与发布">
    <div className="row wrap"><strong>手机分发与发布</strong>
      <Button size="sm" disabled={disabled || !!editing || !selected.length} onClick={() => run(() => api("publish_queue_dispatch_next", selected,
        Object.fromEntries(selected.map(s => [s,queue!.slots[s][0].id]))), true)}>取出下一批并分发到手机</Button>
      <Button size="sm" variant="ghost" disabled={disabled}
        onClick={() => void Promise.all([refresh(), onDispatch()])}>刷新统计</Button>
    </div>
    <div className="phone-stages">
      {slots.map(s => {
        const phone = phones.find(p => p.slot === s);
        const entries = queue?.slots[s];
        const uploaded = phone?.uploaded ?? (phone?.ready_sha256 ? [phone.ready_sha256] : []);
        const overlap = entries?.some(e => e.sha256 && uploaded.includes(e.sha256));
        return <div role="group" aria-label={s+" 号发布统计"} className="phone-stages-row" key={s}>
          <strong>{s} 号</strong>
          <label title="勾选这台手机，参与下一批队首分发">
            <input type="checkbox" aria-label={s+" 号队首参与分发"}
              checked={selected.includes(s)} disabled={disabled || !entries?.length || occupied.includes(s)}
              onChange={e => setExcluded(current => e.target.checked ? current.filter(n => n!==s) : [...current,s])}/>
          </label>
          <button onClick={()=>openCenter(s,"queued")}>待分发 {entries?.length ?? "—"} 条</button>
          <button className={uploaded.length ? "is-ready" : ""} onClick={()=>openCenter(s,"uploaded")}>已传待发布 {phone ? phone.uploaded?.length ?? Number(phone.has_target) : "—"} 条</button>
          <button onClick={()=>openCenter(s,"draft_saved")}>已存草稿 {phone?.draft_count ?? "—"} 条</button>
          <button onClick={()=>openCenter(s,"pending")}>发布待核验 {phone?.pending_count ?? "—"} 条</button>
          <button onClick={()=>openCenter(s,"published")}>已发布 {phone?.published_count ?? "—"} 条</button>
          {overlap && <small>当前已传成片也在本机队列中</small>}
        </div>;
      })}
    </div>
    {error && <p className="notice error" role="alert">{error}</p>}
    {queue?.notices.map((n,i) => <p key={i} role="status">{n}</p>)}
    {queue && slots.some(s => queue.slots[s].length > 0) && <details><summary>管理待分发队列与发布计划</summary>
      <div className="queue-columns">{slots.map(s => <section key={s} aria-label={s+" 号队列"}><h4>{s} 号 iPhone</h4>
        <ol>{queue.slots[s].map((entry,i,rows) => <li key={entry.id}><strong>{i+1}. {entry.file}</strong>
          <div className="row wrap"><Button size="sm" variant="ghost" disabled={disabled || i===0} onClick={() => move(s,i,-1)}>上移</Button>
            <Button size="sm" variant="ghost" disabled={disabled || i===rows.length-1} onClick={() => move(s,i,1)}>下移</Button>
            <Button size="sm" variant="outline" disabled={disabled} onClick={() => setEditing({id:entry.id,plan:entry.publish_plan})}>编辑文案</Button>
            <Button size="sm" variant="ghost" disabled={disabled} onClick={() => run(() => api("publish_queue_remove", entry.id))}>移出队列</Button></div>
          {editing?.id === entry.id && <fieldset disabled={disabled}><PublishPlanEditor mediaId={entry.media_id} plan={editing.plan}
            onChange={plan => setEditing({id:entry.id,plan})}/>
            <Button size="sm" onClick={() => run(() => api("publish_queue_plan_save", entry.id, editing.plan))}>保存队列文案</Button>
            <Button size="sm" variant="ghost" onClick={() => setEditing(null)}>取消</Button></fieldset>}
        </li>)}</ol></section>)}</div></details>}
  </section>;
}
