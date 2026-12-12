import { useState } from "react";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { api } from "./lib/api";

export type PendingReview = {
  batch_id: string; revision: string; slot: string; account: string; title: string;
  submitted: number; detail?: string; has_cover: boolean;
};
type Capture = {token: string; url: string};

export function ReviewCard({row, disabled, refresh}: {
  row: PendingReview; disabled: boolean; refresh: () => Promise<void>
}) {
  const [open, setOpen] = useState(false);
  const [cover, setCover] = useState("");
  const [profile, setProfile] = useState<Capture>();
  const [work, setWork] = useState<Capture>();
  const [confirmed, setConfirmed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const blocked = disabled || busy;

  async function run(action: () => Promise<void>) {
    if (blocked) return;
    setBusy(true);
    setError("");
    try { await action(); }
    catch (e) { setError(String(e)); }
    finally { setBusy(false); }
  }

  function reset() {
    setConfirmed(false);
    setProfile(undefined);
    setWork(undefined);
    setError("");
  }

  return <Card><CardContent className="grid gap-2 px-3 py-2">
    <div className="row wrap">
      <strong>{row.slot} 号 · 发布结果待核查</strong>
      <span className="break-all text-sm">{row.title}</span>
      <Button variant="outline" size="sm" disabled={busy} onClick={() => {
        reset(); setOpen(!open);
        if (!open && row.has_cover && !cover)
          void api("douyin_publish_preview", row.batch_id, row.slot, "cover").then(setCover).catch(e=>setError(String(e)));
      }}>{open ? "收起核验" : "重新核验发布结果"}</Button>
    </div>
    {open && <>
      <p className="text-sm">{row.account} · {new Date(row.submitted*1000).toLocaleString("zh-CN")}</p>
      <p className="muted text-xs">{row.detail}</p>
      <p className="text-sm">在这台手机打开抖音「我」并截取主页，再打开对应作品，核对作者、文案、画面和发布时间。仅凭封面无法确认。截图在确认后保存到本机，不会重新上传或发布。</p>
      <div className="flex flex-wrap gap-3">
        {[["原成片封面",cover],["账号主页",profile?.url],["作品详情",work?.url]].map(([title,url]) =>
          url && <figure key={title}><figcaption>{title}</figcaption><img className="max-h-96 max-w-full" src={url} alt={title}/></figure>)}
      </div>
      <div className="row wrap">
        <Button disabled={blocked} variant="outline" size="sm" onClick={() => void run(async()=>{
          reset();
          setProfile(await api("douyin_review_capture",row.batch_id,row.slot,row.revision,null));
        })}>{profile ? "重新截取主页" : "截取账号主页"}</Button>
        <Button disabled={blocked || !profile || !!work} variant="outline" size="sm" onClick={() => void run(async()=>{
          setWork(await api("douyin_review_capture",row.batch_id,row.slot,row.revision,profile!.token));
        })}>截取作品详情</Button>
      </div>
      {work && <div className="row wrap">
        <label><input type="checkbox" disabled={blocked} checked={confirmed} onChange={e=>setConfirmed(e.target.checked)}/>
          已核实原账号、作品内容和发布时间一致，作品确已发布</label>
        <Button size="sm" disabled={blocked || !confirmed} onClick={() => void run(async()=>{
          await api("douyin_review_confirm",row.batch_id,row.slot,row.revision,work.token,confirmed);
          await refresh();
        })}>登记为已发布</Button>
      </div>}
      {error && <p role="alert" className="notice error">{error}</p>}
    </>}
  </CardContent></Card>;
}
