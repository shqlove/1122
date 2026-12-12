import { useRef, useState } from "react";
import { Sparkles } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import { api } from "./lib/api";
import { slots, useScenePreview } from "./SceneCards";
import type { Sheet, Asset } from "./SceneStudio";

const checks = {dialogue: "开口与口型", camera: "站位与轴线", continuity: "动作与语速", timing: "分段衔接"};
type Stage = "dialogue" | "director" | "review" | "image";
type Version = {copy: string; selected: string};
type Result = {direct: Version; question: Version; shots: Sheet["shots"]; warnings: string[];
  director: Record<string,string>; a_look: string; b_look: string} & Record<keyof typeof checks,string>;
type Proposal = {source: Sheet; stage: Stage; result?: Result; asset?: Asset; slot?: string};

export function SceneAssistant({ form, edit, bind }: {
  form: Sheet;
  edit: (changes: Partial<Sheet>) => void;
  bind: (slot: string, asset: Asset) => void;
}) {
  const [proposal, setProposal] = useState<Proposal>();
  const [status, setStatus] = useState("");
  const [busy, setBusy] = useState(false);
  const running = useRef(false);
  const {url, error} = useScenePreview(proposal?.asset?.asset_id);
  const rounds = form.rounds || {};
  const selected = rounds.dialogue?.selected || "";
  const current = proposal?.source === form ? proposal : undefined;
  const result = current?.result;

  async function ask(stage: Stage, slot?: string) {
    if (running.current) return;
    running.current = true;
    setBusy(true);
    setProposal(undefined);
    setStatus("Astra 正在处理，请留在此页。修改制作单后将无法套用本次建议。");
    try {
      if (slot) {
        const asset = await api("scene_generate_asset", form, slot);
        setProposal({source: form, stage, slot, asset});
        setStatus("已加入素材库，尚未绑定。请核对人物、服装、画幅和构图。");
      } else {
        const response = await api("scene_propose", form, stage);
        setProposal({source: form, stage, result: response.result});
        setStatus("仅供预览，采纳后请保存制作单。");
      }
    } catch (e: any) {
      setStatus(String(e.message || e));
    } finally {
      running.current = false;
      setBusy(false);
    }
  }

  function apply(changes: Partial<Sheet>, note: string) {
    edit(changes);
    setProposal(undefined);
    setStatus(note);
  }

  return <div className="scene-astra">
    <div className="row wrap">
      <strong className="row"><Sparkles size={16}/> GPT-6.3 Astra</strong>
      <span className="muted">只发送当前步骤所需的文字，使用 Codex 额度。采纳不会提交视频。</span>
    </div>
    <div className="row wrap">
      <Button size="sm" variant="outline" disabled={busy} onClick={() => ask("dialogue")}>1 · 生成两版对白</Button>
      <Button size="sm" variant="outline" disabled={busy || !selected.trim()} onClick={() => ask("director")}>2 · 按选定对白排镜</Button>
      <Button size="sm" variant="outline" disabled={busy} onClick={() => ask("review")}>3 · 复核当前分镜</Button>
    </div>
    <details open={!!selected}>
      <summary>选定对白 · 每行用 A：或 B：开头，也可直接粘贴</summary>
      <Textarea aria-label="排镜用对白" value={selected} placeholder={"A：你看，雨停了。\nB：伞还要还吗？"}
        onChange={e => edit({rounds: {...rounds, dialogue: {...rounds.dialogue, selected: e.target.value}}})}/>
    </details>
    <details>
      <summary>用 Codex 内置生图生成单张素材</summary>
      <p className="muted">使用当前定妆词或空镜词。每次点击生成一张并加入素材库，已有绑定保留到你选择替换。</p>
      <div className="row wrap">{slots.filter(([, , kind]) => kind === "image").map(([slot, label]) =>
        <Button key={slot} size="sm" variant="outline" disabled={busy}
          onClick={() => ask("image", slot)}>生成{label}</Button>)}</div>
    </details>
    {status && <p role="status">{proposal && !current ? "制作单已变化，旧建议不能套用。生成的图片可在素材库中选择。" : status}</p>}
    {current?.stage === "dialogue" && result && <div className="scene-fields">
      {([["direct", "主角直接开场"], ["question", "配角提问开场"]] as const).map(([key, title]) =>
        <article key={key}>
          <strong>{title}</strong><p>{result[key].copy}</p><p>{result[key].selected}</p>
          <Button size="sm" onClick={() => apply({
            source_copy: {...form.source_copy, original: form.source_copy?.original || form.source_copy?.final || "", final: result[key].copy},
            rounds: {...rounds, dialogue: {...rounds.dialogue, candidates: result.direct.selected + "\n\n" + result.question.selected, selected: result[key].selected}}
          }, "已更新口播和选定对白。现有镜头未变，填写角色与场景后可按新对白排镜。")}>采用{title}</Button>
        </article>)}
    </div>}
    {current?.stage === "director" && result && <article>
      <p>主角 · {result.a_look}<br/>配角 · {result.b_look}</p>
      {Object.values(result.director).map((value, i) => <p key={i}>{value}</p>)}
      {result.shots.map((shot, i) => <p key={i}><b>{i + 1} · {shot.seconds} 秒 · 拍 {shot.focus} · {shot.speaker} 说</b>　{shot.text}
        <br/>{[shot.camera, shot.lighting_blocking, shot.action, shot.visual, shot.segment_break_after && "分段"].filter(Boolean).join(" · ")}</p>)}
      {result.warnings.map((warning, i) => <p key={i} className="notice">{warning}</p>)}
      <Button size="sm" onClick={() => apply({
        shots: result.shots, a_look: result.a_look, b_look: result.b_look,
        rounds: {...rounds, director: {...rounds.director, ...result.director}, review: {}}
      }, "已更新分镜并清空上一版复核。请检查原有素材是否仍匹配，再复核当前分镜。")}>替换分镜、定妆词和导演记录</Button>
    </article>}
    {current?.stage === "review" && result && <article>
      {(Object.keys(checks) as (keyof typeof checks)[]).map(k => <p key={k}><b>{checks[k]}</b>　{result[k]}</p>)}
      <Button size="sm" onClick={() => apply({rounds: {...rounds, review: {...rounds.review, dialogue: result.dialogue, camera: result.camera, continuity: result.continuity, timing: result.timing}}},
        "已写入第三轮复核记录，分镜未改。")}>记录复核建议</Button>
    </article>}
    {current?.asset && <article>
      {error || (url && <img src={url} alt={current.asset.name}/>)}
      <Button size="sm" disabled={!url} onClick={() => {
        bind(current.slot!, current.asset!);
        setProposal(undefined);
        setStatus("已绑定到当前草稿，请核对素材并保存。");
      }}>绑定到当前制作单</Button>
    </article>}
  </div>;
}
