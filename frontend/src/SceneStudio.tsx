import { useEffect, useState } from "react";
import { Download, Plus, Save, Trash2, Upload } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { api } from "./lib/api";

type Shot = {
  speaker: string;
  focus: string;
  text: string;
  action: string;
  seconds: number;
  start?: number;
  end?: number;
  number?: number;
  camera?: string;
  lighting_blocking?: string;
  visual?: string;
  segment_break_after?: boolean;
};
type Sheet = {
  id: string;
  revision: number;
  name: string;
  setting: string;
  a_name: string;
  b_name: string;
  a_look?: string;
  b_look?: string;
  a_voice_desc?: string;
  b_voice_desc?: string;
  source_copy?: Record<string, string>;
  rounds?: Record<string, Record<string, string>>;
  asset_reviews?: Record<string, { sha256: string; verified: boolean }>;
  resolution: string;
  channel: string;
  prompt_extend?: boolean;
  use_context_ir: boolean;
  include_b_audio?: boolean;
  ratio: string;
  limit: number;
  shots: Shot[];
  assets: Record<string, string>;
};
type Asset = {
  asset_id: string;
  name: string;
  kind: string;
  duration: number | null;
  speech_seconds?: number;
  leading_silence?: number;
  trailing_silence?: number;
  warnings?: string[];
};
const slots = [
  ["a_image", "主角三视图", "image"],
  ["b_image", "配角三视图", "image"],
  ["scene_image", "统一场景图", "image"],
  ["a_audio", "主角音色", "audio"],
  ["b_audio", "配角音色", "audio"],
] as const;
const blankShot = (): Shot => ({
  speaker: "A",
  focus: "A",
  text: "",
  action: "",
  seconds: 0,
});
const blank = (): Sheet => ({
  id: "",
  revision: 0,
  name: "",
  setting: "",
  a_name: "",
  b_name: "",
  ratio: "4:3",
  limit: 30,
  resolution: "480P",
  channel: "wan",
  prompt_extend: false,
  include_b_audio: true,
  use_context_ir: true,
  shots: [blankShot()],
  assets: {},
});
function generationOptions(sheet: Sheet) {
  const { channel, resolution, ratio, limit, use_context_ir } = sheet;
  return { channel, resolution, ratio, limit, use_context_ir,
    prompt_extend: !!sheet.prompt_extend, include_b_audio: !!sheet.include_b_audio };
}

let pending: Sheet | null = null;
let lastId = "";

function Reference({
  label,
  kind,
  value,
  assets,
  onPick,
  onImport,
  onVerify,
  locked,
  disabled,
}: {
  label: string;
  kind: string;
  value: string;
  assets: Asset[];
  onPick: (id: string) => void;
  onImport: () => void;
  onVerify: () => void;
  locked: boolean;
  disabled: boolean;
}) {
  const [url, setUrl] = useState("");
  const [error, setError] = useState("");
  useEffect(() => {
    let active = true;
    setUrl("");
    setError("");
    if (value)
      api("scene_preview", value)
        .then((v) => {
          if (active) setUrl(v);
        })
        .catch((e) => {
          if (active) setError(String(e.message || e));
        });
    return () => {
      active = false;
    };
  }, [value]);
  const asset = assets.find((a) => a.asset_id === value);
  return (
    <div className="scene-reference">
      <strong>{label}</strong>
      <Badge variant={locked ? "default" : "secondary"}>
        {value ? (locked ? "已锁定" : "待核对") : "未导入"}
      </Badge>
      {asset?.duration != null && (
        <small>
          总长 {asset.duration.toFixed(2)} 秒
          {asset.speech_seconds != null && (
            <>
              {" "}
              · 净有效语音约 {asset.speech_seconds.toFixed(2)} 秒 · 首尾静音{" "}
              {asset.leading_silence?.toFixed(2)} /{" "}
              {asset.trailing_silence?.toFixed(2)} 秒
            </>
          )}
          {asset.warnings?.map((w) => (
            <span key={w}> · {w}</span>
          ))}
        </small>
      )}
      <Button
        size="sm"
        variant="outline"
        disabled={!url || disabled || locked}
        onClick={onVerify}
      >
        核对通过
      </Button>
      {url &&
        (kind === "image" ? (
          <img src={url} alt={label} />
        ) : (
          <audio controls preload="metadata" src={url} aria-label={label} />
        ))}
      {error && <span role="alert">{error}</span>}
      <select
        aria-label={label}
        value={value}
        disabled={disabled}
        onChange={(e) => onPick(e.target.value)}
      >
        <option value="">选择已导入素材</option>
        {assets
          .filter((a) => a.kind === kind)
          .map((a) => (
            <option key={a.asset_id} value={a.asset_id}>
              {a.name}
            </option>
          ))}
      </select>
      <Button
        size="sm"
        variant="outline"
        disabled={disabled}
        onClick={onImport}
      >
        <Upload size={14} />
        导入{kind === "image" ? "图片" : "音频"}
      </Button>
    </div>
  );
}

export function SceneStudio({
  ready,
  onEnqueued,
}: {
  ready: boolean;
  onEnqueued: (id: string) => void;
}) {
  const [form, setForm] = useState<Sheet>(() => pending || blank());
  const [sheets, setSheets] = useState<Sheet[]>([]);
  const [assets, setAssets] = useState<Asset[]>([]);
  const [loaded, setLoaded] = useState(false);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [plan, setPlan] = useState<
    { seconds: number; shots: Shot[]; warnings?: string[] }[]
  >([]);
  const [preview, setPreview] = useState<{
    currency?: string;
    total_fee_fen: number;
    total_credits: number;
    warnings: string[];
    segments: {
      duration: number;
      bound_prompt: string;
      estimated_credits: number;
      estimated_fee_fen: number;
      references: {
        role: string;
        token: string;
        path: string;
        sha256: string;
      }[];
    }[];
  } | null>(null);
  const [prompts, setPrompts] = useState<Record<string, string>>({});
  useEffect(() => {
    if (!loaded) return;
    let active = true;
    const timer = setTimeout(
      () =>
        api("scene_image_prompts", form)
          .then((v) => {
            if (active) setPrompts(v);
          })
          .catch((e) => {
            if (active) setMessage(String(e));
          }),
      150,
    );
    return () => {
      active = false;
      clearTimeout(timer);
    };
  }, [
    loaded,
    form.a_name,
    form.b_name,
    form.a_look,
    form.b_look,
    form.setting,
    form.rounds,
  ]);
  const [planError, setPlanError] = useState("");
  const [dirty, setDirty] = useState(Boolean(pending));
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    if (!ready) return;
    let active = true;
    api("scene_state")
      .then((s) => {
        if (!active) return;
        setSheets(s.sheets);
        setAssets(s.assets);
        setForm(
          pending ||
            s.sheets.find((v: Sheet) => v.id === lastId) ||
            s.sheets[0] ||
            blank(),
        );
        setLoaded(true);
      })
      .catch((e) => {
        if (active) setMessage(String(e.message || e));
      });
    return () => {
      active = false;
    };
  }, [ready, retry]);
  useEffect(() => {
    if (!loaded) return;
    let active = true;
    setPlan([]);
    setPlanError("");
    const timer = setTimeout(
      () =>
        api("scene_plan", form)
          .then((p) => {
            if (active) setPlan(p);
          })
          .catch((e) => {
            if (active) setPlanError(String(e.message || e));
          }),
      150,
    );
    return () => {
      active = false;
      clearTimeout(timer);
    };
  }, [loaded, form.shots, form.limit, form.channel]);
  function edit(changes: Partial<Sheet>) {
    const next = { ...form, ...changes };
    pending = next;
    setPreview(null);
    setForm(next);
    setDirty(true);
    setMessage("");
  }
  function select(next: Sheet) {
    if (dirty && !window.confirm("放弃本制作单尚未保存的修改？")) return;
    pending = null;
    lastId = next.id;
    setDirty(false);
    setPreview(null);
    setForm(next);
    setMessage("");
  }
  async function perform(run: () => Promise<void>) {
    setBusy(true);
    setMessage("");
    try {
      await run();
    } catch (e: any) {
      setMessage(String(e.message || e));
    } finally {
      setBusy(false);
    }
  }
  async function save() {
    const saved: Sheet = await api("scene_save", form);
    setSheets((prev) => [saved, ...prev.filter((s) => s.id !== saved.id)]);
    setForm(saved);
    setDirty(false);
    pending = null;
    lastId = saved.id;
    return saved;
  }
  function changeShot(index: number, changes: Partial<Shot>) {
    edit({
      shots: form.shots.map((s, i) => (i === index ? { ...s, ...changes } : s)),
    });
  }
  if (!loaded)
    return (
      <div className="notice">
        {message || "正在载入制作单…"}{" "}
        {message && (
          <Button
            onClick={() => {
              setMessage("");
              setRetry((r) => r + 1);
            }}
          >
            重新载入
          </Button>
        )}
      </div>
    );
  const wan = form.channel === "wan";
  const complete = slots.every(
    ([key]) =>
      (key === "b_audio" && !form.include_b_audio) || !!form.assets[key],
  );
  function pick(key: string, id: string) {
    const assets = { ...form.assets };
    const reviews = { ...form.asset_reviews };
    if (id !== assets[key]) delete reviews[key];
    if (id) assets[key] = id;
    else delete assets[key];
    edit({ assets, asset_reviews: reviews });
  }
  function roundField(round: string, key: string, label: string) {
    return (
      <label key={key}>
        {label}
        <Textarea
          value={form.rounds?.[round]?.[key] || ""}
          onChange={(e) =>
            edit({
              rounds: {
                ...form.rounds,
                [round]: { ...form.rounds?.[round], [key]: e.target.value },
              },
            })
          }
        />
      </label>
    );
  }
  async function copyPrompt(key: string, area: HTMLTextAreaElement | null) {
    if (navigator.clipboard?.writeText)
      await navigator.clipboard.writeText(prompts[key]);
    else {
      area?.select();
      if (!document.execCommand("copy")) throw Error("请选中提示词后复制");
    }
    setMessage("提示词已复制");
  }
  return (
    <fieldset disabled={busy} className="scene-studio">
      <div className="row wrap">
        <select
          aria-label="选择场景制作单"
          value={form.id}
          onChange={(e) =>
            select(sheets.find((s) => s.id === e.target.value) || blank())
          }
        >
          <option value="">新制作单</option>
          {sheets.map((s) => (
            <option key={s.id} value={s.id}>
              {s.name}
            </option>
          ))}
        </select>
        <Button variant="outline" onClick={() => select(blank())}>
          <Plus />
          新建
        </Button>
        <Button
          variant="outline"
          disabled={!form.name.trim()}
          onClick={() =>
            perform(async () => {
              await save();
              setMessage("制作单已保存");
            })
          }
        >
          <Save />
          保存制作单
        </Button>
        <Button
          variant="ghost"
          onClick={() => {
            if (
              dirty &&
              !window.confirm("放弃未保存的修改，重新载入本地制作单？")
            )
              return;
            pending = null;
            lastId = form.id;
            setDirty(false);
            setPreview(null);
            setLoaded(false);
            setMessage("");
            setRetry((r) => r + 1);
          }}
        >
          重新载入
        </Button>
        {dirty && <span className="muted">有未保存的修改</span>}
      </div>
      {message && (
        <p role="status" className="notice">
          {message}
        </p>
      )}
      <section>
        <h2>角色与场景</h2>
        <div className="scene-fields">
          <label>
            制作单名称
            <Input
              value={form.name}
              onChange={(e) => edit({ name: e.target.value })}
            />
          </label>
          <label>
            A · 主角
            <Input
              value={form.a_name}
              onChange={(e) => edit({ a_name: e.target.value })}
            />
          </label>
          <label>
            B · 配角
            <Input
              value={form.b_name}
              onChange={(e) => edit({ b_name: e.target.value })}
            />
          </label>
        </div>
        <label>
          场景设定
          <Textarea
            value={form.setting}
            placeholder="地点、年代、光线和人物站位"
            onChange={(e) => edit({ setting: e.target.value })}
          />
        </label>
        <details>
          <summary>原口播与三轮制作记录</summary>
          <div className="scene-fields">
            {[
              ["original", "原爆款口播"],
              ["final", "洗稿定稿"],
              ["source", "来源"],
            ].map(([key, label]) => (
              <label key={key}>
                {label}
                <Textarea
                  value={form.source_copy?.[key] || ""}
                  onChange={(e) =>
                    edit({
                      source_copy: {
                        ...form.source_copy,
                        [key]: e.target.value,
                      },
                    })
                  }
                />
              </label>
            ))}
            {roundField("dialogue", "candidates", "第一轮 · 候选对白")}
            {roundField("dialogue", "selected", "选定版本与对白")}
            {roundField(
              "director",
              "a_character",
              "第二轮 · 主角年龄、身高、性格与语气",
            )}
            {roundField(
              "director",
              "b_character",
              "配角年龄、身高、性格与语气",
            )}
            {roundField("director", "height_difference", "身高差与站位")}
            {roundField("director", "scene_prompt", "独立场景空镜生图词")}
            {[
              ["dialogue", "张嘴与口型"],
              ["camera", "人物站位与轴线"],
              ["continuity", "动作逻辑与语速"],
              ["timing", "两段拼接"],
            ].map(([key, label]) =>
              roundField("review", key, "第三轮复核 · " + label),
            )}
          </div>
        </details>
        <details>
          <summary>准备生图提示词与声线</summary>
          <div className="scene-fields">
            {(["a", "b"] as const).map((role) => (
              <div key={role}>
                <label>
                  {role === "a" ? "主角" : "配角"}主体正向词
                  <Textarea
                    value={form[`${role}_look`] || ""}
                    onChange={(e) => edit({ [role + "_look"]: e.target.value })}
                  />
                </label>
                <label>
                  {role === "a" ? "主角" : "配角"}声线描述
                  <Textarea
                    value={form[`${role}_voice_desc`] || ""}
                    onChange={(e) =>
                      edit({ [role + "_voice_desc"]: e.target.value })
                    }
                  />
                </label>
                {wan && form.assets[`${role}_audio`] && (role === "a" || form.include_b_audio) && (
                  <p className="muted">
                    万相 3.0 直接提取已绑定参考音频的原声。此处声线描述仍会保存，不拼入提示词。
                  </p>
                )}
              </div>
            ))}
          </div>
          {[
            ["a", "主角三视图提示词"],
            ["b", "配角三视图提示词"],
            ["scene", "场景空镜提示词"],
          ].map(([key, label]) => (
            <div key={key}>
              <label>
                {label}
                <Textarea
                  id={"prompt-" + key}
                  readOnly
                  value={prompts[key] || ""}
                />
              </label>
              <Button
                size="sm"
                variant="outline"
                disabled={!prompts[key]}
                onClick={() =>
                  perform(() =>
                    copyPrompt(key, document.querySelector("#prompt-" + key)),
                  )
                }
              >
                复制{label}
              </Button>
            </div>
          ))}
        </details>
        <p className="muted">
          {wan
            ? (form.include_b_audio ? "主角和配角两份参考音色总时长须 ≤ 15 秒。" : "主角参考音色时长须 ≤ 15 秒。")
            : "H3 默认仅附带主角音色，防止配角覆盖主角声线。"}
        </p>
        <div className="scene-refs">
          {slots.map(([key, label, kind]) => (
            <Reference
              key={key}
              label={label}
              kind={kind}
              assets={assets}
              disabled={busy}
              value={form.assets[key] || ""}
              locked={
                !!form.assets[key] &&
                form.asset_reviews?.[key]?.sha256 === form.assets[key] &&
                form.asset_reviews[key].verified
              }
              onVerify={() =>
                edit({
                  asset_reviews: {
                    ...form.asset_reviews,
                    [key]: { sha256: form.assets[key], verified: true },
                  },
                })
              }
              onPick={(id) => pick(key, id)}
              onImport={() =>
                perform(async () => {
                  const a: Asset | null = await api("scene_choose_asset", key, form.channel);
                  if (!a) return;
                  setAssets((prev) => [
                    ...prev.filter((v) => v.asset_id !== a.asset_id),
                    a,
                  ]);
                  pick(key, a.asset_id);
                })
              }
            />
          ))}
        </div>
      </section>
      <section>
        <div className="row between wrap">
          <h2>分镜与台词</h2>
          <div className="row wrap">
            <label>
              画幅{" "}
              <select
                aria-label="画幅"
                value={form.ratio}
                onChange={(e) => edit({ ratio: e.target.value })}
              >
                {(wan ? ["4:3", "9:16", "16:9", "1:1", "3:4", "21:9", "adaptive"] : ["4:3", "9:16", "16:9"]).map((v) => (
                  <option key={v}>{v}</option>
                ))}
              </select>
            </label>
            <label>
              单段时长上限{" "}
              <select
                aria-label="单段时长上限"
                value={form.limit}
                onChange={(e) => edit({ limit: Number(e.target.value) })}
              >
                <option value={15}>15 秒</option>
                <option value={30}>30 秒</option>
              </select>
            </label>
          </div>
        </div>
        {form.shots.map((s, i) => (
          <div className="scene-shot" key={i}>
            <div className="row wrap">
              <b>镜头 {i + 1}</b>
              <label>
                说话人{" "}
                <select
                  value={s.speaker}
                  onChange={(e) => changeShot(i, { speaker: e.target.value })}
                >
                  <option>A</option>
                  <option>B</option>
                </select>
              </label>
              <label>
                画面拍谁{" "}
                <select
                  value={s.focus}
                  onChange={(e) => changeShot(i, { focus: e.target.value })}
                >
                  <option>A</option>
                  <option>B</option>
                  <option value="AB">双人同框</option>
                </select>
              </label>
              <label>
                镜头秒数{" "}
                <input
                  type="number"
                  min="0"
                  max="120"
                  step="0.5"
                  aria-label={`镜头 ${i + 1} 秒数`}
                  value={s.seconds || ""}
                  placeholder="自动"
                  onChange={(e) =>
                    changeShot(i, { seconds: Number(e.target.value) })
                  }
                />
              </label>
              <Button
                size="sm"
                variant="ghost"
                aria-label={`删除镜头 ${i + 1}`}
                onClick={() =>
                  edit({ shots: form.shots.filter((_, n) => n !== i) })
                }
              >
                <Trash2 size={15} />
              </Button>
            </div>
            <label>
              台词
              <Textarea
                value={s.text}
                onChange={(e) => changeShot(i, { text: e.target.value })}
              />
            </label>
            <label>
              动作与情绪
              <Input
                value={s.action}
                placeholder="例如 A 继续说，B 看向 A，保持闭口"
                onChange={(e) => changeShot(i, { action: e.target.value })}
              />
            </label>
            {(
              [
                ["camera", "机位与运镜"],
                ["lighting_blocking", "光景与站位"],
                ["visual", "画面描述"],
              ] as const
            ).map(([key, label]) => (
              <label key={key}>
                {label}
                <Textarea
                  value={s[key] || ""}
                  onChange={(e) => changeShot(i, { [key]: e.target.value })}
                />
              </label>
            ))}
            <label>
              <input
                type="checkbox"
                checked={!!s.segment_break_after}
                onChange={(e) =>
                  changeShot(i, { segment_break_after: e.target.checked })
                }
              />{" "}
              在此处分段
            </label>
          </div>
        ))}
        <Button
          variant="outline"
          onClick={() => edit({ shots: [...form.shots, blankShot()] })}
        >
          <Plus />
          添加镜头
        </Button>
      </section>
      <section>
        <h2>分段预览</h2>
        {planError ? (
          <p className="muted">{planError}</p>
        ) : (
          plan.map((p, i) => (
            <p key={i}>
              第 {i + 1} 段 · 镜头{" "}
              {p.shots.map((s: any) => s.number).join("、")} · 预计 {p.seconds}{" "}
              秒
              {p.shots.every((shot) => shot.start != null) && (
                <small className="block">
                  {p.shots
                    .map(
                      (shot) =>
                        "镜 " +
                        shot.number +
                        " · " +
                        shot.start +
                        "–" +
                        shot.end +
                        " 秒",
                    )
                    .join(" / ")}
                </small>
              )}
              {p.warnings?.map((w) => (
                <small className="block" key={w}>
                  {w}
                </small>
              ))}
            </p>
          ))
        )}
        <p className="muted">
          按每秒约 5
          字估时，可按半秒指定镜头时长。导演切点优先，未指定时按时长上限分段。
        </p>
        <Button
          disabled={
            !complete ||
            !form.name.trim() ||
            !form.setting.trim() ||
            !form.a_name.trim() ||
            !form.b_name.trim() ||
            !plan.length
          }
          onClick={() =>
            perform(async () => {
              const saved = dirty || !form.id ? await save() : form;
              const path = await api("scene_export", saved);
              setMessage(
                path ? "制作包已导出至 " + path : "制作单已保存，已取消导出",
              );
            })
          }
        >
          <Download />
          导出制作包
        </Button>
      </section>
      <section>
        <h2>视频生成任务</h2>
        <div className="row wrap">
          <label>
            生成通道
            <select aria-label="生成通道" value={form.channel} onChange={(e) => {
              const channel = e.target.value;
              edit({channel, limit: channel === "wan" ? 30 : 15, resolution: "480P",
                ratio: "4:3", prompt_extend: false, include_b_audio: channel === "wan", use_context_ir: true});
            }}>
              <option value="wan">万相 3.0 全能参考（默认，最长 30 秒直出）</option>
              <option value="compshare">优云智算 H3（备用，15 秒分段）</option>
            </select>
          </label>
          <label>
            分辨率{" "}
            <select
              aria-label="分辨率"
              value={form.resolution}
              onChange={(e) => edit({ resolution: e.target.value })}
            >
              {["480P", wan ? "720P" : "768P", "1080P"].map((v) => (
                <option key={v}>{v}</option>
              ))}
            </select>
          </label>
          {wan ? <label>
            <input type="checkbox" checked={!!form.prompt_extend}
              onChange={(e) => edit({prompt_extend: e.target.checked})} />
            提示词智能优化（prompt_extend）
          </label> : <label>
            <input
              type="checkbox"
              checked={form.use_context_ir}
              onChange={(e) => edit({ use_context_ir: e.target.checked })}
            />{" "}
            Context-IR
          </label>}
          <label>
            <input
              type="checkbox"
              checked={!!form.include_b_audio}
              onChange={(e) => edit({ include_b_audio: e.target.checked })}
            />{" "}
            附带配角音色
          </label>
        </div>
        <div className="row wrap">
          <Button
            variant="outline"
            disabled={!complete || !plan.length}
            onClick={() =>
              perform(async () => {
                setPreview(
                  await api("scene_queue_preview", form, generationOptions(form)),
                );
              })
            }
          >
            预览分段任务与绑定
          </Button>
          <Button
            disabled={!complete || !plan.length}
            onClick={() =>
              perform(async () => {
                const saved = dirty || !form.id ? await save() : form;
                const result = await api("scene_enqueue", saved.id, {
                  revision: saved.revision,
                  ...generationOptions(saved),
                });
                onEnqueued(result.batch_id);
              })
            }
          >
            送入生成队列（去确认费用）
          </Button>
        </div>
        {preview && (
          <div>
            <strong>{preview.currency === "CNY"
              ? "预计共 ¥" + (preview.total_fee_fen / 100).toFixed(2) + "（目录价估算，实际以千问账单为准）"
              : "预计共 " + preview.total_credits + " 积分"}</strong>
            {preview.warnings.map((w) => (
              <p key={w}>{w}</p>
            ))}
            {preview.segments.map((part, i) => (
              <details key={i} open>
                <summary>
                  第 {i + 1} 段 · {part.duration} 秒 · 预计{" "}
                  {preview.currency === "CNY" ? "¥" + (part.estimated_fee_fen / 100).toFixed(2) : part.estimated_credits + " 积分"}
                </summary>
                {part.references.map((r) => (
                  <p key={r.role} className="scene-file">
                    {r.token} · {r.role} · {r.path}
                    <br />
                    SHA-256 {r.sha256}
                  </p>
                ))}
                <pre className="task-prompt-full">{part.bound_prompt}</pre>
              </details>
            ))}
          </div>
        )}
      </section>
    </fieldset>
  );
}
