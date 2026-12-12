"""Read-only publication timeline, transfer receipts and content comparisons."""
import hashlib
import json
import re
import time
import unicodedata
import uuid
from collections import defaultdict
from pathlib import Path

from .projects import file_digest
from .publication_history import _digest, publication_message
from .publish_plan import validate_plan
from .workbench import read_json, save_json


def signature(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def transfers(root, history, bindings, batches, jobs):
    """Newest instruction per phone/file. A verified job is not proof it is still on USB."""
    seen = set()
    delivered = set()
    for batch in batches:
        for assignment in batch["rows"]:
            if assignment.get("result") in {"uploaded", "found", "skipped_record"}:
                delivered.add(assignment.get("queue_entry_id"))
            if batch["action"] != "分发":
                continue
            slot = assignment["slot"]
            job = jobs.get(assignment.get("job_id")) or {}
            digest = _digest(job.get("sha256"))
            if (not digest or not job.get("uid") or bindings.get(slot) != job["uid"]
                    or job.get("slot", slot) != slot or (slot, digest) in seen):
                continue
            seen.add((slot, digest))
            if (job.get("phase") != "done" or not job.get("remote")
                    or history.find(digest, job.get("source_sha256"))):
                continue
            token = signature([batch["id"], assignment, job])
            yield dict(slot=slot, media_sha256=digest, status="uploaded", source=job["file"],
                       updated=batch["created"], publish_plan=job.get("publish_plan"), selection=token,
                       receipt=dict(id=batch["id"], rows=[assignment]))
    path = root / "publish-queue.json"
    for slot, entries in (read_json(path) if path.is_file() else {}).items():
        for entry in entries:
            if entry["id"] in delivered or history.find(entry["sha256"], entry.get("source_sha256"), published_only=True):
                continue
            yield dict(slot=slot, media_sha256=entry["sha256"], status="queued", source=entry["file"],
                       updated=entry.get("created"), publish_plan=entry.get("publish_plan"))


def library_stages(workspace, history):
    root = workspace / "phone-distribution"
    stages = defaultdict(list)
    try:
        bindings = read_json(root / "phones.json") if (root / "phones.json").exists() else {}
        jobs = read_json(root / "jobs.json") if (root / "jobs.json").exists() else {}
        batches = sorted((read_json(p) for p in (root / "batches").glob("*.json")),
                         key=lambda b: b["created"], reverse=True)
        for r in transfers(root, history, bindings, batches, jobs):
            stages[r["media_sha256"]].append(dict(slot=r["slot"], status=r["status"], time=r["updated"]))
    except (OSError, KeyError, ValueError, TypeError):
        return None
    return stages


def subtitles(job):
    info = job.get("captions") or {}
    if not isinstance(info, dict) or not _digest(info.get("sha256")):
        return ""
    path = Path(info.get("path") or "")
    try:
        if path.suffix.lower() != ".srt" or path.stat().st_size > 1024 * 1024:
            return ""
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != info["sha256"].lower():
            return ""
        lines = data.decode("utf-8-sig").splitlines()
    except (OSError, UnicodeError):
        return ""
    return " ".join(s.strip() for s in lines if s.strip() and "-->" not in s and not s.strip().isdigit())


def normalized(text):
    return "".join(c for c in unicodedata.normalize("NFKC", text or "").casefold() if c.isalnum())[:3000]


def similar(a, b):
    if not a or not b:
        return False
    if a == b:
        return True
    if min(len(a), len(b)) < 8:
        return False
    x, y = ({s[i:i+2] for i in range(len(s)-1)} for s in (a, b))
    return 2 * len(x & y) >= .82 * (len(x) + len(y))


def describe(row, history, item=None):
    digest = _digest(row.get("media_sha256"))
    job = history.exports.get(digest, {})
    plan = row.get("publish_plan") or {}
    text = subtitles(job)
    sheet = next((d.get("qc_scene_sheet_id") or d.get("scene_sheet_id") for d in
                  (row, item or {}, history.job_metadata.get(digest, {}), job.get("workbench") or {}, job)
                  if d.get("qc_scene_sheet_id") or d.get("scene_sheet_id")), None)
    return dict(title=plan.get("title") or "", excerpt=text, sheet=sheet,
                file=row.get("source") or row.get("filename") or Path(job.get("output") or "").name,
                caption=plan.get("caption", ""), hashtags=plan.get("hashtags", []),
                mode=plan.get("publish_mode"), schedule=plan.get("schedule_at"),
                slot=row.get("slot"), account=row.get("account") or "",
                time=row.get("submitted") or row.get("updated"))


def compare(current, others):
    alerts = []
    for old in others:
        reasons = []
        if current["sheet"] and current["sheet"] == old["sheet"]:
            reasons.append("同一制作单的其他版本")
        for key, label in (("caption", "文案"), ("excerpt", "字幕"), ("title", "标题")):
            a, b = normalized(current[key]), normalized(old[key])
            if similar(a, b):
                cross = old["account"] and current["account"] and old["account"] != current["account"]
                reasons.append(("跨账号" if cross else "") + label + ("相同" if a == b else "高度相似"))
            elif key == "excerpt" and len(a) >= 24 and a[:24] == b[:24]:
                reasons.append("字幕开头相同")
        if reasons:
            alerts.append(dict(slot=current["slot"], reasons=reasons, previous_slot=old["slot"],
                               account=old["account"], time=old["time"], caption=old["caption"],
                               title=old["title"] or old["excerpt"][:40] or old["file"]))
    return alerts


def warnings(batch, history):
    ready = [r for r in batch["rows"] if r["status"] == "ready"]
    if not ready:
        return [], None
    others = [describe(r, history) for r in history.events if r["status"] != "draft_saved"]
    alerts = []
    for row in ready:
        current = describe(row, history)
        alerts.extend(compare(current, others))
        others.append(current)
    alerts.sort(key=signature)
    return alerts, signature([batch["id"], alerts]) if alerts else None


class PublicationCenter:
    def _transfers(self, history, bindings, batches=None):
        dist = self.distribution
        return list(transfers(dist.root, history, bindings, dist.batches() if batches is None else batches, dist.jobs()))

    def _posts(self):
        return {i["id"]: i for i in (self._library()["items"] if self._library else [])
                if i["kind"] == "post" and _digest(i.get("output_sha256"))}

    def publication_center(self):
        history = self.distribution._history()
        bindings = self.distribution.bindings()
        posts = self._posts()
        by_digest = {i["output_sha256"].lower(): i for i in posts.values()}
        rows = []
        seen = set()
        events = sorted(history.events, key=lambda r: r.get("submitted") or r.get("updated") or 0, reverse=True)
        for r in [*events, *self._transfers(history, bindings)]:
            digest = _digest(r.get("media_sha256"))
            item = by_digest.get(digest, {})
            status = r["status"]
            if status in {"submission_unknown", "reviewing"}:
                status = "pending"
            key = (r["slot"], digest, status, r.get("uid"))
            if digest and key in seen:
                continue
            seen.add(key)
            batch_id = r.get("batch_id")
            evidence = []
            if batch_id and not r.get("manual"):
                evidence = [k for k in ("cover", "prepared", "armed", "result", "verification", "account", "work")
                            if self._evidence_path(batch_id, r, k)]
            rows.append(dict(**describe(r, history, item), status=status, result=r["status"],
                             batch_id=batch_id, manual=r.get("manual"), link=r.get("link"), evidence=evidence,
                             selection=r.get("selection"), detail=r.get("detail"), digest=digest,
                             media_id=item.get("id"), revision=r.get("sheet_revision") or item.get("sheet_revision"),
                             duration=r.get("duration_seconds") or item.get("duration"),
                             generated=r.get("generated"), verified_at=(r.get("manual_review") or {}).get("verified_at"),
                             original_binding=bool(r.get("uid") and r["uid"] != bindings.get(r["slot"]))))
        submitted = [r for r in rows if r["status"] in ("pending", "published", "scheduled")]
        for row in rows:
            if row["status"] in ("queued", "uploaded"):
                row["warnings"] = compare(row, submitted)
            row["overlap"] = [other["status"] for other in rows if row["digest"] and other is not row
                              and other["slot"] == row["slot"] and other["digest"] == row["digest"]
                              and other["original_binding"] == row["original_binding"]
                              and other["status"] != row["status"]]
        return dict(rows=sorted(rows, key=lambda r: r["time"] or 0, reverse=True), reviews=self.pending_reviews())

    def manual_publication(self, spec):
        if not isinstance(spec, dict) or spec.get("confirmed") is not True:
            raise ValueError("请先在抖音核对原账号、作品与发布时间")
        slot, stamp = spec.get("slot"), spec.get("time")
        account, title, link = (str(spec.get(k) or "").strip() for k in ("account", "title", "link"))
        if not account or not title or type(stamp) not in (int, float) or not 0 < stamp <= time.time():
            raise ValueError("请填写账号、作品标题和真实的历史发布时间")
        if link and not re.fullmatch(r"https://(?:(?:www\.)?douyin\.com/video/\d+/?|v\.douyin\.com/[\w-]+/?)", link):
            raise ValueError("请填写抖音作品链接（去掉问号后的参数）")
        if not link and not spec.get("media_id"):
            raise ValueError("请关联本地成片或提供抖音作品链接")
        plan = validate_plan(dict(title=title, caption=spec.get("caption", ""), hashtags=spec.get("hashtags", [])))
        with self._mutex:
            self._acquire()
            try:
                uid = self.distribution.bindings().get(slot)
                if not uid:
                    raise ValueError("请核对手机编号")
                history = self.distribution._history()
                if link and any((r.get("link") or "").rstrip("/") == link.rstrip("/") for r in history.events):
                    raise ValueError("这个作品链接已经补录")
                row = dict(slot=slot, uid=uid, account=account, submitted=stamp, updated=time.time(),
                           link=link, status="published", publish_plan=plan, detail="人工补录 · 本人已核对抖音作品")
                if spec.get("media_id"):
                    item = self._posts().get(spec["media_id"]) or {}
                    path = Path(item.get("path") or "")
                    digest = item.get("output_sha256")
                    if not path.is_file() or item.get("trashed") or digest != spec.get("digest") or file_digest(path) != digest:
                        raise ValueError("成片已变化，请刷新后重新选择")
                    previous = history.find(digest, item.get("source_sha256"))
                    if previous:
                        raise ValueError(publication_message(previous))
                    row.update(media_sha256=digest, source_sha256=item.get("source_sha256"), source=path.name,
                               scene_sheet_id=item.get("qc_scene_sheet_id") or item.get("scene_sheet_id"),
                               sheet_revision=item.get("sheet_revision"))
                key = uuid.uuid4().hex
                save_json(self.root / "manual" / (key + ".json"), dict(id=key, mode="publish", rows=[row]))
                return key
            finally:
                self._release()
