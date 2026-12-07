import { useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { api } from "./lib/api";

export type PublishPlan = {title: string; caption: string; hashtags: string[]; publish_mode: "public" | "draft" | "scheduled"; schedule_at: string};
const splitTags = (value: string) => value.trim().split(/\s+/).filter(Boolean);

export function PublishPlanEditor({plan, onChange, mediaId}: {plan: PublishPlan; onChange: (plan: PublishPlan) => void; mediaId: string}) {
  const [tags, setTags] = useState(plan.hashtags.join(" "));
  const [message, setMessage] = useState("");
  const [loading, setLoading] = useState(false);
  useEffect(() => {
    setTags(current => splitTags(current).join(" ") === plan.hashtags.join(" ") ? current : plan.hashtags.join(" "));
  }, [plan.hashtags]);
  async function apply(action: "defaults" | "tags" | "save") {
    setLoading(true);
    setMessage("");
    try {
      if (action === "defaults") onChange(await api("douyin_publish_plan_defaults", mediaId));
      else if (action === "tags") onChange({...plan, hashtags: await api("douyin_default_hashtags")});
      else {
        const saved = await api("douyin_default_hashtags", plan.hashtags);
        onChange({...plan, hashtags:saved});
        setMessage("常用话题已保存");
      }
    } catch (e) {setMessage(String(e));}
    finally {setLoading(false);}
  }
  return <fieldset disabled={loading} className="publish-plan">
    <label>标题<input aria-label="标题" value={plan.title} onChange={e => onChange({...plan, title:e.target.value})}/>
      <small>{Array.from(plan.title).length}/20 字，超出时抖音标题框会截断</small>
    </label>
    <label>正文<textarea aria-label="正文" rows={2} value={plan.caption} onChange={e => onChange({...plan, caption:e.target.value})}/></label>
    <label>话题（空格分隔）<input value={tags} onChange={e => {setTags(e.target.value); onChange({...plan, hashtags:splitTags(e.target.value)});}}/></label>
    <div className="row wrap">
      <Button size="sm" variant="outline" onClick={() => apply("tags")}>套用常用话题</Button>
      <Button size="sm" variant="ghost" onClick={() => apply("save")}>存为常用话题</Button>
      <Button size="sm" variant="ghost" onClick={() => apply("defaults")}>恢复推荐文案</Button>
    </div>
    <label>发布方式<select value={plan.publish_mode} onChange={e => onChange({...plan, publish_mode:e.target.value as PublishPlan["publish_mode"], schedule_at:""})}>
      <option value="public">立即公开</option><option value="scheduled">定时发布</option><option value="draft">存草稿</option>
    </select></label>
    {plan.publish_mode === "scheduled" && <label>定时时间（2 小时至 14 天）<input type="datetime-local" value={plan.schedule_at.replace(" ", "T")} onChange={e => onChange({...plan, schedule_at:e.target.value.replace("T", " ")})}/></label>}
    {message && <small role="status">{message}</small>}
  </fieldset>;
}
