"""Bound iPhone control and durable records for two-stage Douyin publishing."""

from __future__ import annotations

import base64
import hashlib
import io
import math
import re
import threading
import time
import uuid
from contextlib import ExitStack, closing
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory

from PIL import Image, ImageChops, ImageFilter

from .phone_distribution import PhoneDistribution, devices, request, usb_screenshot
from .project_run import AnalysisBusy, analysis_lock, analysis_running
from .projects import file_digest
from .providers import ProviderError, run
from .publication_center import PublicationCenter, warnings
from .publication_history import publication_message
from .publication_review import PublicationReview
from .publish_plan import clean_text, copy_fields, validate_plan
from .settings import desktop_directory, settings
from .workbench import read_json, save_json


APPS = {"photos": "com.apple.mobileslideshow", "douyin": "com.ss.iphone.ugc.Aweme"}
VIDEO_SUFFIXES = {".mp4", ".mov", ".m4v"}
CAPTURE_SUFFIXES = {".png", ".jpg", ".jpeg"}
CAPTURE_FILE_TIMEOUT = 8
FRESH_SECONDS = 90
CLEANUP_ACTIVE = {"waiting", "checking", "matched", "confirming", "deletion_unknown"}
_IMPORT_NAME = re.compile(r"tempVideo_[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}(?:\.(?:mp4|mov|m4v))?", re.I)


class _UnknownVideoName(ValueError):
    pass


def _matches_screen(prepared, current, regions=("cover", "settings", "actions")):
    """Ignore the clock; compare the cover, posting settings and actions."""
    if not prepared or prepared["size"] != current["size"]:
        return False
    for name in regions:
        if name not in prepared or name not in current:
            return False
        before = base64.b64decode(prepared[name])
        after = base64.b64decode(current[name])
        if sum(abs(a - b) for a, b in zip(before, after)) > len(before) * 5:
            return False
    return True


def _matches_dimmed_screen(prepared, current, regions=("cover",)):
    """Compare each region after compensating for the iOS share sheet's dimming."""
    if not prepared or not current or prepared["size"] != current["size"]:
        return False
    for name in regions:
        before = base64.b64decode(prepared.get(name, ""))
        after = base64.b64decode(current.get(name, ""))
        before_sum = sum(before)
        if not before_sum or len(before) != len(after):
            return False
        ratio = sum(after) / before_sum
        if not .35 <= ratio <= 1.05:
            return False
        if sum(abs(a * ratio - b) for a, b in zip(before, after)) > len(before) * 5:
            return False
    return True


def _screen_regions(image):
    width, height = image.size
    regions = {"size": [width, height]}
    for name, box in {
        "cover": (.15, .075, .84, .29),
        "settings": (.025, .30, .975, .88),
        "actions": (.48, .89, .98, .965),
        "draft_action": (.02, .89, .48, .965),
        "share_menu": (.02, .52, .98, .97),
        "picker_tile": (.005, .20, .33, .405),
        "picker_selection": (.005, .785, .30, .90),
    }.items():
        left, top, right, bottom = box
        crop = image.crop((int(left * width), int(top * height), int(right * width), int(bottom * height)))
        regions[name] = base64.b64encode(crop.resize((28, 16)).convert("L").tobytes()).decode()
    return regions


_PHOTO_INFO_SIZE = (192, 96)
UNLOCK_MESSAGE = "检测到手机已息屏或锁屏，请解锁手机停留在原选片页后重新点击确认发布"
STEP_LABELS = {"preflight": "正在检查投屏", "usb_verified": "USB 哈希已核验", "checking_account": "核对抖音账号与已有作品",
               "selecting_video": "正在核对选片", "ready": "选片已核对，等待确认", "entering_publish": "进入发布页",
               "typing_copy": "填写并核对文案", "armed": "发布设置已核对", "submitting": "正在提交",
               "verifying_post": "核验提交结果", "complete": "提交结果已登记"}


def _screen_asleep(image):
    sample = image.resize((32, 32))
    return all(hi - lo <= 5 for lo, hi in sample.getextrema()) or max(hi for _, hi in sample.getextrema()) < 14


def _photo_info_pixels(image):
    width, height = image.size
    panel = image.crop((int(width * .025), int(height * .56), int(width * .975), int(height * .80)))
    return panel.convert("L").resize(_PHOTO_INFO_SIZE).tobytes()


def _matches_photo_info(prepared, image):
    if prepared["size"] != list(image.size):
        return False
    if not prepared.get("photo_info"):
        return _matches_screen(prepared, _screen_regions(image))
    # Keep the complete filename area in the comparison, excluding the playing preview above it.
    before = Image.frombytes("L", _PHOTO_INFO_SIZE, base64.b64decode(prepared["photo_info"]))
    current = Image.frombytes("L", _PHOTO_INFO_SIZE, _photo_info_pixels(image))
    delta = ImageChops.difference(before, current).filter(ImageFilter.BoxBlur(2))
    return delta.getextrema()[1] <= 8


def _profile_plus_at(image, x, y):
    """Match the outlined central navigation icon and the separate + inside it."""
    if not (47 <= x <= 53 and 89 <= y <= 97):
        return False
    # A notification dot is narrow. Reject a full-width red publishing action.
    if _red_action_at(image, 62, y) and _red_action_at(image, 86, y):
        return False
    import cv2
    import numpy as np

    width, height = image.size
    left, top = round(width * .40), round(height * .86)
    crop = image.crop((left, top, width - left, height)).convert("L")
    dark = (np.asarray(crop) < 120).astype("uint8")
    _, labels, stats, _ = cv2.connectedComponentsWithStats(dark)
    for index, (bx, by, w, h, area) in enumerate(stats[1:], 1):
        if not (.075 * width <= w <= .14 * width and 1.05 <= w / h <= 1.55
                and .15 <= area / (w * h) <= .45):
            continue
        cx, cy = left + bx + w / 2, top + by + h / 2
        if (abs(cx - width / 2) > .015 * width or abs(cx - x * width / 100) > .32 * w
                or abs(cy - y * height / 100) > .40 * h):
            continue
        # The outer frame must surround a distinct centered cross.
        frame = labels[by:by+h, bx:bx+w] == index
        if not (frame[h//2, 0] and frame[h//2, -1] and frame[0, w//2] and frame[-1, w//2]):
            continue
        cross_id = labels[by + h//2, bx + w//2]
        if cross_id in (0, index):
            continue
        px, py, pw, ph, ink = stats[cross_id]
        if not (.24*w <= pw <= .48*w and .30*h <= ph <= .58*h and .8 <= pw/ph <= 1.25
                and .20 <= ink/(pw*ph) <= .55):
            continue
        cross = labels[py:py+ph, px:px+pw] == cross_id
        if cross[ph//2, :].mean() >= .85 and cross[:, pw//2].mean() >= .85:
            return True
    return False


def _red_action_at(image, x, y):
    if x < 52 or y < 85:
        return False
    return _red_fraction(image, x, y) >= .24


def _red_fraction(image, x, y):
    width, height = image.size
    cx, cy = x * width / 100, y * height / 100
    dx, dy = width * .035, height * .012
    crop = image.crop((max(0, int(cx - dx)), max(0, int(cy - dy)),
                       min(width, int(cx + dx)), min(height, int(cy + dy))))
    pixels = crop.tobytes()
    red = sum(r > 135 and r > g * 1.25 and r > b * 1.15
              for r, g, b in zip(pixels[::3], pixels[1::3], pixels[2::3]))
    return red / (len(pixels) // 3) if pixels else 0


def _album_name(filename):
    if not isinstance(filename, str) or not filename.isprintable() or any(c in filename for c in "/\\:"):
        raise ValueError("请使用照片详情中显示的原始视频名称")
    name = Path(filename.strip())
    return (name.stem if name.suffix.lower() in VIDEO_SUFFIXES else name.name).casefold()


def _media_identity(row):
    uid, filename, digest = (row.get(key) for key in ("uid", "filename", "media_sha256"))
    if (not isinstance(uid, str) or not uid or not isinstance(filename, str)
            or not isinstance(digest, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", digest)
            or Path(filename).suffix.lower() not in VIDEO_SUFFIXES):
        return None
    try:
        if not _album_name(filename):
            return None
    except ValueError:
        return None
    return uid, filename.casefold(), digest.lower()


def _video_entries(afc):
    for folder in afc.listdir("/DCIM"):
        if not re.fullmatch(r"[0-9]{3}APPLE", folder, flags=re.I):
            continue
        directory = f"/DCIM/{folder}"
        for entry in afc.listdir_info(directory):
            if Path(entry.st_name).suffix.lower() in VIDEO_SUFFIXES and entry.st_size > 0:
                yield f"{directory}/{entry.st_name}", entry


def _digest_video(afc, remote, size):
    digest = hashlib.sha256()
    read_size = 0
    for chunk in afc.iter_content(remote):
        if not chunk:
            raise OSError("读取手机视频中断")
        read_size += len(chunk)
        digest.update(chunk)
    if read_size != size:
        raise OSError("手机视频未完整回读")
    return {"filename": remote.rsplit("/", 1)[-1], "size": size, "media_sha256": digest.hexdigest()}


def _read_video(uid, filename):
    import tidevice

    if not filename or not filename.isprintable() or any(c in filename for c in "/\\:"):
        raise ValueError("请填写系统相册信息页显示的单个视频文件名")
    wanted = filename.strip().casefold()
    with closing(tidevice.Device(uid).sync) as afc:
        afc.get_socket().settimeout(12)
        matches = [(remote, entry.st_size) for remote, entry in _video_entries(afc)
                   if wanted in (entry.st_name.casefold(), Path(entry.st_name).stem.casefold())]
        if not matches:
            raise _UnknownVideoName("USB 相册中找不到这个文件名，请回到系统相册核对")
        if len(matches) != 1:
            raise ValueError("USB 相册中有多个同名文件，请回到系统相册核对")
        return _digest_video(afc, *matches[0])


def _usb_position(row, *, verify_unique=False):
    import tidevice
    with closing(tidevice.Device(row["uid"]).sync) as afc:
        afc.get_socket().settimeout(12)
        entries = sorted(_video_entries(afc), key=lambda item: (item[1].st_mtime, item[0]), reverse=True)
        matches = [(i, entry.st_size) for i, (_, entry) in enumerate(entries, 1)
                   if entry.st_name.casefold() == row["filename"].casefold()]
        if len(matches) != 1:
            raise ValueError("USB 目标文件名无法唯一定位")
        index, size = matches[0]
        if verify_unique:
            digests = [path for path, entry in entries if entry.st_size == size
                       and _digest_video(afc, path, size)["media_sha256"] == row["media_sha256"]]
            if len(digests) != 1 or Path(digests[0]).name.casefold() != row["filename"].casefold():
                raise ValueError("USB 中无法按哈希唯一确认导入原片")
        return {"total_videos": len(entries), "reverse_index": index, "size": size}


class DouyinPublish(PublicationReview, PublicationCenter):
    def __init__(self, workspace, *, postprocess_root=None, library=None):
        self.distribution = PhoneDistribution(workspace, postprocess_root=postprocess_root)
        self.root = Path(workspace) / "douyin-publish"
        self.root.mkdir(parents=True, exist_ok=True)
        self._lease = None
        self._active_id = None
        self._review_proofs = {}
        self._observations = {}
        self._media_candidates = {}
        self._library = library
        self._generated_files = None
        self._prepare_images = {}
        self._cleanup_current = {}
        self._mutex = threading.RLock()

    def _path(self, batch_id):
        if not isinstance(batch_id, str) or not re.fullmatch(r"[0-9a-f]{32}", batch_id):
            raise ValueError("发布批次编号无效")
        return self.root / "batches" / (batch_id + ".json")

    def _batches(self):
        return [read_json(path) for path in (self.root / "batches").glob("*.json")]

    def _latest(self, *, cleanup=False):
        return max((batch for batch in self._batches() if (batch["mode"] == "cleanup") == cleanup),
                   key=lambda batch: batch["created"], default=None)

    def _load(self, batch_id):
        path = self._path(batch_id)
        if not path.is_file():
            raise ValueError("找不到这个抖音发布批次")
        return read_json(path)

    def _save(self, batch):
        for row in batch["rows"]:
            if row.get("step"):
                row["step_label"] = STEP_LABELS.get(row["step"], row.get("step_label", ""))
        save_json(self._path(batch["id"]), batch)

    def _public(self, batch):
        if batch is None:
            return None
        return {**batch, "rows": [
            {k: v for k, v in row.items() if k not in {
                "uid", "prepared_screen", "armed_screen", "cleanup_target", "cleanup_info_screen",
                "cleanup_dialog_screen", "cleanup_fullscreen",
                "copy_progress", "pending_text", "retry_text", "share_requested",
            }}
            for row in batch["rows"]
        ]}

    def _visible_batch(self, *, cleanup=False):
        batch = self._latest(cleanup=cleanup)
        if batch and batch["status"] == "running" and not analysis_running(self.root):
            batch = self._load(batch["id"])
            if batch["status"] == "running":
                self._finish(batch, "工作台上次运行中断，请核对手机上的结果", status="interrupted")
        if not cleanup:
            self._invalidate_after_cleanup(batch)
        return self._public(batch)

    def _invalidate_after_cleanup(self, batch):
        if not batch or batch["status"] != "finished":
            return
        ready = {(row["slot"], row["uid"]): row for row in batch["rows"] if row["status"] == "ready"}
        if not ready:
            return
        for cleanup in self._batches():
            if cleanup["mode"] != "cleanup" or cleanup["created"] < batch["created"]:
                continue
            for cleaned in cleanup["rows"]:
                row = ready.get((cleaned["slot"], cleaned.get("uid")))
                if not row or row["status"] != "ready":
                    continue
                # Older cleanup records did not separately record the time Photos was opened.
                legacy_opened = cleanup["created"] if cleaned.get("cleanup_status") != "waiting" else None
                opened = cleaned.get("cleanup_opened_at", legacy_opened)
                if opened and opened > (row.get("updated") or batch["created"]):
                    row.update(status="stale", detail="发布预检后这台手机执行了相册清理，请重新点击「抖音发布」检查选片。")

    def _device_state(self, **options):
        try:
            slots = self.distribution.bindings()
        except (OSError, ValueError) as exc:
            return {}, {}, f"无法读取效卫手机绑定。{exc}"
        try:
            online = devices(**options)
            error = ""
        except Exception:
            online = {}
            error = "无法连接效卫，请检查苹果投屏客户端和 API"
        return slots, online, error

    def _phones(self, slots, online):
        return [{"slot": slot, "suffix": uid[-6:], "online": uid in online,
                 "operation": self.distribution.occupied(slot)} for slot, uid in sorted(slots.items())]

    def state(self):
        slots, online, error = self._device_state()
        phones = self._phones(slots, online)
        batches = self.distribution.batches()
        receipts = self._latest_distributions(batches)
        targets = [{"slot": p["slot"], "uid": slots[p["slot"]], "status": "running"} for p in phones]
        history = self.distribution._history()
        self._set_distribution_targets(targets, receipts, history=history)
        transfers = self._transfers(history, slots, batches)
        batch = self._visible_batch()
        if batch and batch["status"] == "finished":
            alerts, token = warnings(batch, history)
            if alerts:
                batch.update(warnings=alerts, warning_token=token)
        notes = {"ready": "已传待发布", "verify": "待复核 USB", "already_published": "已发布", "none": "暂无分发记录"}
        for phone, target in zip(phones, targets):
            status = target["target_status"]
            uploaded = [t["media_sha256"] for t in transfers if t["slot"] == phone["slot"] and t["status"] == "uploaded"]
            events = [r for r in history.events if r.get("slot") == phone["slot"] and r.get("uid") == target["uid"]]
            phone.update(uploaded=uploaded,
                         draft_count=len({r.get("media_sha256") for r in events if r["status"] == "draft_saved"}),
                         pending_count=len({r.get("media_sha256") for r in events if r["status"] in {"submission_unknown", "reviewing"}}))
            phone.update(has_target=status == "ready", target_status=status, target_file=target.get("target_file", ""),
                         published_count=history.published_count(phone["slot"], target["uid"]),
                         ready_sha256=target["target"]["media_sha256"] if status == "ready" else None,
                         target_note=notes.get(status, target.get("detail", "")), distribution_batch_id=target["distribution_batch_id"])
            if status == "verify":
                phone["verify_job_id"] = target["verify_job_id"]
        return {"phones": phones, "distribution_batch_id": next(iter(receipts.values()), {}).get("id"), "batch": batch,
                "pending_reviews": self.pending_reviews(), "busy": analysis_running(self.root), "error": error}

    def probe_screens(self):
        deadline = time.monotonic() + 6
        slots, online, error = self._device_state(timeout=2)
        if error:
            raise ValueError(error)
        def probe(pair):
            slot, uid = pair
            result = dict(slot=slot, online=uid in online, ok=False, width=0, height=0, preview_url=None, message="手机离线")
            if uid in online:
                try:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise ValueError("效卫设备查询超时，请重测投屏")
                    with self.distribution.occupy([slot], "投屏检测"):
                        target = (online[uid]["serial"], online[uid].get("connectTime"))
                        image = self._phone_image({"slot": slot, "uid": uid}, target, timeout=remaining)
                    result["source"] = image.info["capture_source"]
                    ok = min(image.size) >= 32 and not _screen_asleep(image)
                    result.update(ok=ok, width=image.width, height=image.height, message=("USB 截图正常" if result["source"] == "usb" else "效卫备用截图正常")
                                  if ok else "截图过小或近似纯色，请检查解锁状态")
                    image.thumbnail((160, 280))
                    buf = io.BytesIO()
                    image.save(buf, "JPEG")
                    result["preview_url"] = "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()
                except (OSError, ValueError) as exc:
                    result["message"] = str(exc)
            return result
        with ThreadPoolExecutor(max_workers=2) as pool:
            return list(pool.map(probe, sorted(slots.items())))

    def preview_path(self, batch_id, slot, kind):
        if slot not in ("01", "02") or kind not in ("prepared", "cover", "armed", "result", "verification", "account", "work"):
            raise ValueError("预览类型或手机编号无效")
        batch = self._load(batch_id)
        row = next((r for r in batch["rows"] if r["slot"] == slot), None)
        if batch["mode"] == "cleanup" or row is None:
            raise ValueError("这台手机不在发布批次中")
        return self._evidence_path(batch_id, row, kind)

    def _evidence_path(self, batch_id, row, kind):
        slot = row.get("slot")
        if slot not in ("01", "02") or not re.fullmatch(r"[0-9a-f]{32}", batch_id):
            return None
        name = f"{batch_id}-slot{slot}-{kind}.jpg"
        if kind in ("account", "work"):
            names = (row.get("manual_review") or {}).get("evidence", [])
            name = next((n for n in names if re.fullmatch(fr"{batch_id}-slot{slot}-[0-9a-f]{{32}}-{kind}\.jpg", n)), None)
            if not name:
                return None
        elif kind != "verification" and not row.get(f"has_{kind}_preview"):
            return None
        path = self._path(batch_id).with_name(name)
        return path if path.is_file() and not path.is_symlink() and path.resolve().parent == self.root.resolve() / "batches" else None

    def cleanup_state(self):
        slots, online, error = self._device_state()
        candidates = [candidate for candidate, _ in self._cleanup_candidates(slots, online).values()]
        latest = self._visible_batch(cleanup=True)
        previous = sorted((batch for batch in self._batches() if batch["mode"] == "cleanup"
                           and (latest is None or batch["id"] != latest["id"])),
                          key=lambda batch: batch["created"], reverse=True)[:4]
        recent = [latest, *(self._public(batch) for batch in previous)] if latest else []
        return {"phones": self._phones(slots, online), "batch": latest, "recent_batches": recent,
                "candidates": candidates, "eligible_count": sum(candidate["available"] for candidate in candidates),
                "busy": analysis_running(self.root), "error": error}

    def _acquire(self):
        if self._lease is not None:
            raise ValueError("已有抖音批次正在运行")
        with ExitStack() as stack:
            try:
                stack.enter_context(analysis_lock(self.root))
            except AnalysisBusy as exc:
                raise ValueError("已有抖音批次正在运行") from exc
            self._lease = stack.pop_all()

    def _release(self):
        lease, self._lease = self._lease, None
        self._active_id = None
        self._observations.clear()
        self._media_candidates.clear()
        self._prepare_images.clear()
        self._generated_files = None
        self._cleanup_current.clear()
        if lease is not None:
            lease.close()

    def _active_batch(self, batch_id):
        if batch_id != self._active_id or self._lease is None:
            raise ValueError("这个批次当前未运行")
        return self._load(batch_id)

    def _active(self, batch_id, slot):
        batch = self._active_batch(batch_id)
        automatic_cleanup = batch["mode"] == "cleanup" and batch.get("automatic")
        current = self._cleanup_current.get(slot)
        row = next((row for row in batch["rows"] if row["slot"] == slot
                    and (not automatic_cleanup or row.get("candidate_id") == current)), None)
        if row is None:
            raise ValueError("这台手机不在本批次")
        return batch, row

    def _recover_abandoned(self):
        for batch in self._batches():
            if batch["status"] == "running":
                self._finish(batch, "上次运行中断，请核对手机上的结果", status="interrupted")
                self._save(batch)

    def begin_selected(self, slot, selection, public=False):
        if not isinstance(selection, str) or not selection or type(public) is not bool:
            raise ValueError("请选择一条分发记录")
        return self.begin([slot], selection=selection, public=public)

    def _selected_receipt(self, slot, selection, history):
        choices = self._transfers(history, self.distribution.bindings())
        for choice in choices:
            if choice["slot"] == slot and choice.get("selection") == selection:
                return choice["receipt"]
        raise ValueError("分发记录、发布计划或手机绑定已变化，请刷新后重新选片")

    def begin(self, slots, mode="prepare", *, selection=None, public=False):
        if mode != "prepare":
            raise ValueError("发布前请先运行预检查")
        bound = self.distribution.bindings()
        if (not isinstance(slots, list) or not slots or
                not all(isinstance(slot, str) and slot in bound for slot in slots)):
            raise ValueError("请选择本机已绑定的 iPhone")
        with self._mutex:
            self._acquire()
            try:
                self._lease.enter_context(self.distribution.occupy(slots, "发布预检"))
                if self.distribution.bindings() != bound:
                    raise ValueError("手机绑定已变化，请刷新")
                self._recover_abandoned()
                rows = [{"slot": slot, "uid": bound[slot], "status": "running", "step": "preflight", "detail": "待检查",
                         "account": "", "video": ""} for slot in sorted(set(slots))]
                try:
                    online = devices()
                except Exception:
                    online = {}
                    unavailable = "无法连接效卫，请检查苹果投屏和 API"
                else:
                    unavailable = "手机离线，请重新连接并解锁"
                for row in rows:
                    if row["uid"] not in online:
                        row.update(status="blocked", detail=unavailable, updated=time.time())
                receipts = self._latest_distributions()
                if selection:
                    slot = slots[0]
                    rows[0].update(selection=selection, head_id=receipts.get(slot, {}).get("id"))
                    receipt = self._selected_receipt(slot, selection, self.distribution._history())
                    receipts = {slot: receipt}
                self._set_distribution_targets(rows, receipts, verify_pending=True)
                if public and rows[0]["status"] == "running":
                    plan = rows[0].get("publish_plan") or {}
                    if plan.get("publish_mode") != "draft":
                        raise ValueError("仅草稿计划可在此改为公开")
                    rows[0]["publish_plan"] = validate_plan(dict(plan, publish_mode="public"))
                batch = {"id": uuid.uuid4().hex, "mode": mode, "status": "running", "created": time.time(),
                         "slots": [row["slot"] for row in rows], "rows": rows}
                self._save(batch)
                for row in rows:
                    if row["status"] == "running":
                        device = online[row["uid"]]
                        self._preflight_screen(row, (device["serial"], device.get("connectTime")))
                        if row["status"] == "running" and row.get("target"):
                            self._preverify(row)
                        if selection and row["status"] == "running" and not row.get("usb_preverified"):
                            reason = row["detail"].split("。", 1)[-1] if "预核验未命中" in row["detail"] else ""
                            row.update(status="blocked", detail="所选成片未通过 USB 核验，请检查手机原片和本地文件后重试。" + reason)
                        if row.get("usb_preverified"):
                            row["step"] = "usb_verified"
                        self._save(batch)
                if all(row["status"] != "running" for row in rows):
                    self._finish(batch, "")
                self._save(batch)
                if batch["status"] == "finished":
                    self._release()
                else:
                    self._active_id = batch["id"]
                return self._public(batch)
            except BaseException:
                self._release()
                raise

    def _latest_distributions(self, batches=None):
        receipts = {}
        for batch in (self.distribution.batches() if batches is None else batches):  # Newest first; verification receipts are not assignments.
            if batch["action"] == "分发":
                for item in batch["rows"]:
                    receipts.setdefault(item["slot"], batch)
        return receipts

    def _set_distribution_targets(self, rows, receipts, *, verify_pending=False, history=None):
        jobs = self.distribution.jobs() if receipts else {}
        if receipts and history is None:
            history = self.distribution._history()
        for row in rows:
            receipt = receipts.get(row["slot"])
            row["distribution_batch_id"] = receipt["id"] if receipt else None
            row["target_status"] = "none"
            if row["status"] != "running":
                continue
            if not receipt:
                if receipts:
                    row.update(status="blocked", detail="分发记录未给这台手机指定成片", updated=time.time())
                continue
            assignments = [item for item in receipt["rows"] if item["slot"] == row["slot"]]
            if len(assignments) != 1:
                row.update(status="blocked", target_status="multi", detail="本机分发了多条成片，请在发布中心点选一条预检", updated=time.time())
                continue
            job_id = assignments[0]["job_id"]
            job = jobs.get(job_id)
            row["target_file"] = assignments[0].get("file", "")
            row["target_status"] = "blocked"
            if not job or job["uid"] != row["uid"] or job.get("slot", row["slot"]) != row["slot"]:
                row.update(status="blocked", detail="分发记录与本机绑定不符，请重新分发", updated=time.time())
                continue
            row["target_file"] = job["file"]
            if job["phase"] in {"verify", "missing"}:
                if verify_pending:
                    # begin() owns this phone. Only the affected job is merged into the ledger.
                    self.distribution._resume_locked(jobs, job_id, False, history=history)
                if job["phase"] != "done":
                    row.update(target_status="verify", verify_job_id=job_id)
            if job["phase"] != "done" or not job.get("remote"):
                row.update(status="blocked", detail=job.get("detail") or "最近分发的成片尚未在这台手机核验成功", updated=time.time())
                continue
            source, filename, digest = job["file"], Path(job["remote"]).name, job["sha256"]
            if job.get("publish_plan"):
                try:
                    row["publish_plan"] = validate_plan(job["publish_plan"])
                except ValueError as exc:
                    row.update(status="blocked", detail=str(exc), updated=time.time())
                    continue
            row.update(scene_sheet_id=job.get("qc_scene_sheet_id") or job.get("scene_sheet_id"),
                       sheet_revision=job.get("sheet_revision"))
            row.update(source=source, video=filename, target={"job_id": job_id, "source": source,
                       "filename": filename, "media_sha256": digest,
                       "source_sha256": job.get("source_sha256") or history.source_for(digest)})
            previous = history.find(digest, job.get("source_sha256"))
            if previous:
                row.update(status="already_published" if previous["status"] == "published" else "blocked",
                           detail=publication_message(previous), updated=time.time())
                row["target_status"] = row["status"]
            else:
                row["target_status"] = "ready"
                row["detail"] = "正在核对最近分发的成片与手机相册"

    def skip_duplicate_target(self, batch_id, slot):
        with self._mutex:
            batch, row = self._active(batch_id, slot)
            target = row.get("target")
            if batch["mode"] != "prepare" or row["status"] != "running" or not target:
                return False
            history = self.distribution._history()
            keys = history.identity(target["media_sha256"], target.get("source_sha256"))
            for other in batch["rows"]:
                if other["status"] == "ready" and keys & history.identity(other.get("media_sha256"), other.get("source_sha256")):
                    detail = f'同一成片已列入 {other["slot"]} 号手机（{other["account"]}）的发布确认清单，只能发布一次'
                    self._block_duplicate(row, ("same_batch", detail))
                    self._save(batch)
                    return True
            return False

    def confirm(self, batch_id, delete_after=False, warning_token=None):
        if type(delete_after) is not bool:
            raise ValueError("删除原片选项必须是布尔值")
        if delete_after:
            raise ValueError("发布会保留手机原片，请通过独立的相册清理技能选择要删除的已发布视频")
        with self._mutex:
            self._acquire()
            try:
                self._recover_abandoned()
                batch = self._latest()
                retry = batch and batch.get("confirmable") and batch["mode"] == "publish"
                if not batch or batch["id"] != batch_id or (batch["mode"] != "prepare" and not retry) or batch["status"] != "finished":
                    raise ValueError("请确认最新一批已完成的预检查结果")
                # Lock before reading assignment receipts so a parallel transfer cannot
                # replace the selected phone's target between validation and confirmation.
                selected = [row["slot"] for row in batch["rows"] if row["status"] == "ready"]
                if selected:
                    self._lease.enter_context(self.distribution.occupy(selected, "抖音发布"))
                receipts = self._latest_distributions()
                self._invalidate_after_cleanup(batch)
                if not any(row["status"] == "ready" for row in batch["rows"]) and any(
                        row["status"] == "stale" for row in batch["rows"]):
                    raise ValueError("手机在预检后执行了相册清理，请重新点击「抖音发布」检查选片")
                history = self.distribution._history()
                ready = []
                for row in batch["rows"]:
                    if row["status"] != "ready":
                        continue
                    if "distribution_batch_id" in row or "distribution_batch_id" in batch:
                        recorded = row.get("distribution_batch_id", batch.get("distribution_batch_id"))
                        if row.get("selection"):
                            receipt = self._selected_receipt(row["slot"], row["selection"], history)
                            if receipt["id"] != recorded or row.get("media_sha256") != row["target"]["media_sha256"]:
                                raise ValueError("所选成片已变化，请重新预检")
                            recorded = row["head_id"]
                        if recorded != receipts.get(row["slot"], {}).get("id"):
                            raise ValueError(f'{row["slot"]} 号手机分发清单已更新，请重新检查待发成片')
                    validate_plan(row.get("publish_plan", {}))
                    duplicate = self._duplicate(history, row, ready)
                    if duplicate:
                        self._block_duplicate(row, duplicate)
                    else:
                        ready.append(row)
                        row.update(cleanup_status="retained", cleanup_detail="保留手机相册原片")
                if not ready:
                    self._save(batch)
                    raise ValueError("本批次没有通过预检查的手机")
                _, expected = warnings(batch, history)
                if expected != warning_token:
                    raise ValueError("请刷新并核对内容相似提醒，再确认发布")
                for row in ready:
                    if _screen_asleep(self._phone_image(row, self._target(row))):
                        row.update(detail=UNLOCK_MESSAGE)
                        self._save(batch)
                        raise ValueError(f'{row["slot"]} 号：{UNLOCK_MESSAGE}')
                for row in ready:
                    row.pop("awaiting_unlock", None)
                    row["step"] = "entering_publish"
                batch.pop("confirmable", None)
                batch.update(mode="publish", status="running", slots=[row["slot"] for row in ready], confirmed_at=time.time(),
                             delete_after_publish=False)
                self._save(batch)
                self._active_id = batch_id
                return self._public(batch)
            except BaseException:
                self._release()
                raise

    def _finish(self, batch, message, *, status="finished"):
        for row in batch["rows"]:
            if row.get("awaiting_unlock") and row["status"] == "ready":
                batch["confirmable"] = True
            elif (row["status"] in {"running", "preparing_publish", "armed"}
                    or batch["mode"] == "publish" and row["status"] == "ready"):
                row.update(status="blocked", detail=message or "流程结束前未完成核对")
            cleanup = row.get("cleanup_status")
            if cleanup in CLEANUP_ACTIVE and cleanup != "deletion_unknown":
                if batch["mode"] == "cleanup":
                    row.update(cleanup_status="blocked", cleanup_detail=message or "原片删除未完成，请在相册核对")
                else:
                    row.update(cleanup_status="retained", cleanup_detail="已保留手机相册原片")
        batch.update(status=status, ended=time.time())

    def end(self, batch_id, message=""):
        with self._mutex:
            if batch_id != self._active_id:
                return
            try:
                batch = self._load(batch_id)
                self._finish(batch, message)
                self._save(batch)
            finally:
                self._release()

    def _target(self, row, **options):
        uid = row["uid"]
        if self.distribution.bindings().get(row["slot"]) != uid:
            raise ValueError("这台手机的绑定已变化，请重新检查")
        target = devices(**options).get(uid)
        if not target:
            raise ValueError("手机离线，请重新连接并解锁")
        return (target["serial"], target.get("connectTime"))

    def _phone_image(self, row, target, *, timeout=None):
        """USB first. A failed read can fall back once, never replay a phone action."""
        deadline = time.monotonic() + timeout if timeout is not None else None

        def remaining():
            if deadline is None:
                return None
            budget = deadline - time.monotonic()
            if budget <= 0:
                raise ValueError("截图检测超时，请重测")
            return budget

        def check_target():
            options = {"timeout": remaining()} if deadline is not None else {}
            try:
                current = self._target(row, **options)
            except ValueError:
                raise
            except Exception as exc:
                raise ValueError("截图期间无法复核效卫设备连接，请刷新设备") from exc
            if current != target:
                raise ValueError("截图期间手机连接已变化，请重新核对")

        if self.distribution.bindings().get(row["slot"]) != row["uid"]:
            raise ValueError("这台手机的绑定已变化，请重新检查")
        try:
            image = usb_screenshot(row["uid"], timeout=min(3, remaining() or 3))
            if min(image.size) < 32:
                raise ValueError("USB 截图尺寸过小")
        except Exception as usb_error:
            check_target()
            try:
                image = self._capture(target[0], timeout=remaining())
            except (OSError, ValueError) as exc:
                raise ValueError(f"USB 截图失败（{type(usb_error).__name__}），效卫备用截图失败。{exc}") from exc
            source = "xiaowei"
        else:
            source = "usb"
            if timeout is None:
                image.thumbnail((640, 1160))
        check_target()
        image.info["capture_source"] = source
        return image

    def _capture(self, serial, *, timeout=None):
        # Inherit the workspace ACL. The separately running Xiaowei process
        # writes the screenshot and the workbench must be able to reopen it.
        directory = self.root.resolve() / ("capture-" + uuid.uuid4().hex[:12])
        directory.mkdir()
        try:
            deadline = time.monotonic() + timeout if timeout is not None else None
            try:
                options = {"timeout": timeout} if timeout is not None else {}
                request("screenFile", devices=serial, data={"savePath": str(directory)}, **options)
            except Exception as exc:
                raise ValueError(f"效卫截图请求失败，请检查客户端和 Open API。{exc}") from exc
            deadline = deadline or time.monotonic() + CAPTURE_FILE_TIMEOUT
            saw_file = False
            while time.monotonic() < deadline:
                for path in directory.iterdir():
                    if path.suffix.lower() not in CAPTURE_SUFFIXES or not path.is_file():
                        continue
                    saw_file = True
                    try:
                        with Image.open(path) as source:
                            image = source.convert("RGB")
                        if timeout is None:
                            image.thumbnail((640, 1160))
                        return image
                    except (OSError, SyntaxError, Image.DecompressionBombError):
                        continue
                time.sleep(.15)
            if saw_file:
                raise ValueError("画面异常：效卫已写出截图文件，但无法解码，请检查客户端自带截图")
            raise ValueError(f"效卫已接受 screenFile，但 {timeout or CAPTURE_FILE_TIMEOUT:g} 秒内未返回截图文件。"
                             "请在效卫中核对「截图到电脑」，必要时重新连接投屏")
        finally:
            try:
                for path in directory.iterdir():
                    if path.suffix.lower() in CAPTURE_SUFFIXES and path.is_file() and not path.is_symlink():
                        path.unlink()
                directory.rmdir()
            except OSError:
                pass

    def _preflight_screen(self, row, target):
        try:
            image = self._phone_image(row, target)
            row["capture_source"] = image.info["capture_source"]
            if min(image.size) < 32 or all(high - low <= 2 for low, high in image.getextrema()):
                raise ValueError("画面异常：截图尺寸过小或接近纯色，请检查手机解锁状态和投屏画面")
        except (ValueError, OSError) as exc:
            detail = str(exc) if isinstance(exc, ValueError) else f"工作台无法读取本地截图目录。{exc}"
            try:
                online = devices()
            except Exception:
                pass  # Preserve the capture error when connectivity cannot be rechecked.
            else:
                if row["uid"] not in online:
                    detail = "手机离线，请重新连接并解锁"
            row.update(status="blocked", detail=detail, updated=time.time())

    def screen(self, batch_id, slot):
        with self._mutex:
            batch, row = self._active(batch_id, slot)
            if (row["status"] not in {"running", "ready", "preparing_publish", "armed", "submission_unknown"}
                    and not self._cleanup_allowed(batch, row)):
                raise ValueError("该设备本阶段已结束")
            self._observations.pop(slot, None)
            target = self._target(row)
            image = self._phone_image(row, target)
            identifier = uuid.uuid4().hex
            if batch["mode"] == "publish" and row["status"] == "ready" and _screen_asleep(image):
                row.update(awaiting_unlock=True, detail=UNLOCK_MESSAGE, step="ready")
                self._save(batch)
                return {"status": "ready", "awaiting_unlock": True, "detail": UNLOCK_MESSAGE}
            self._observations[slot] = {"id": identifier, "time": time.monotonic(), "target": target,
                                        "screen": _screen_regions(image), "image": image}
            out = io.BytesIO()
            image.save(out, "JPEG", quality=88)
            return {"observation_id": identifier, "capture_source": image.info["capture_source"], "images": [{
                "image_url": "data:image/jpeg;base64," + base64.b64encode(out.getvalue()).decode(),
                "width": image.width, "height": image.height,
            }]}

    def open(self, batch_id, slot, app):
        with self._mutex:
            batch, row = self._active(batch_id, slot)
            if app not in APPS:
                raise ValueError("只能通过发布技能打开系统相册或抖音")
            if batch["mode"] != "prepare" or row["status"] != "running":
                raise ValueError("仅预检查可以主动打开应用")
            target = self._target(row)
            self._observations.pop(slot, None)
            request("startApp", devices=target[0], data={"app": APPS[app]})
            row["detail"] = "正在核对系统相册中的视频" if app == "photos" else "正在核对抖音账号和选片"
            row["step"] = "selecting_video" if app == "photos" else "checking_account"
            self._save(batch)
            return {"opened": app}

    @staticmethod
    def _coordinates(x, y):
        try:
            x, y = float(x), float(y)
        except (ValueError, TypeError):
            raise ValueError("触控坐标需为 0–100 的百分比") from None
        if not all(math.isfinite(v) and 0 <= v <= 100 for v in (x, y)):
            raise ValueError("触控坐标需为 0–100 的百分比")
        return x, y

    def _observation(self, slot, observation_id, target):
        observation = self._observations.get(slot)
        if (not observation or observation["id"] != observation_id or observation["target"] != target
                or time.monotonic() - observation["time"] > FRESH_SECONDS):
            raise ValueError("画面已过期或设备连接变化，请先重新截图")
        return observation

    def gesture(self, batch_id, slot, observation_id, kind, x=None, y=None, selecting_video=False):
        with self._mutex:
            batch, row = self._active(batch_id, slot)
            cleanup = row.get("cleanup_status") if self._cleanup_allowed(batch, row) else None
            if kind == "open_share":
                if (batch["mode"] != "publish" or row["status"] != "armed" or row.get("share_requested")
                        or (row.get("publish_plan") or {}).get("publish_mode") != "draft"):
                    raise ValueError("仅可在已核对的草稿发布页打开一次分享面板")
            elif not (batch["mode"] == "prepare" and row["status"] == "running" or
                    batch["mode"] == "publish" and row["status"] in {"preparing_publish", "submission_unknown"} or
                    cleanup in {"checking", "matched", "deletion_unknown"}):
                raise ValueError("请先核对已检查的选片页，或使用专用发布工具")
            target = self._target(row)
            observation = self._observation(slot, observation_id, target)
            if kind == "open_share":
                x, y = self._coordinates(x, y)
                if not (0 <= x <= 45 and 85 <= y <= 100):
                    raise ValueError("请定位主发布页左下角的分享入口")
                latest = self._phone_image(row, target)
                regions = ("cover", "settings", "actions", "draft_action")
                if (_red_fraction(latest, x, y) >= .10
                        or not _matches_screen(row["armed_screen"], observation["screen"], regions)
                        or not _matches_screen(row["armed_screen"], _screen_regions(latest), regions)):
                    raise ValueError("分享入口已变化，请重新检查")
                row["share_requested"] = True
                self._save(batch)
                data = {"type": "10", "x": str(x), "y": str(y)}
            elif kind == "tap":
                x, y = self._coordinates(x, y)
                # A red unread badge at 75% can sit beside the profile's central +.
                # Only a fresh, visually verified navigation tap may ignore that badge.
                profile_plus = (batch["mode"] == "prepare" and row.get("step") == "checking_account"
                                and selecting_video is True and 47 <= x <= 53 and 89 <= y <= 97)
                if profile_plus:
                    if not _profile_plus_at(observation["image"], x, y):
                        raise ValueError("未确认主页底部中央的＋号，请重新截图核对，未点击")
                    latest = self._phone_image(row, target)
                    if (not _profile_plus_at(latest, x, y) or not _matches_screen(
                            observation["screen"], _screen_regions(latest), ("cover", "draft_action", "actions"))):
                        self._observations.pop(slot, None)
                        raise ValueError("主页或底部导航已变化，请重新截图核对，未点击")
                elif (batch["mode"] == "prepare" and x < 52 and y >= 85
                      and _red_action_at(observation["image"], 75, y)):
                    raise ValueError("预检查不可点击发布页底部的存草稿按钮")
                if (batch["mode"] == "publish" and row.get("next_taps", 0) >= 2
                        and (x < 52 and y >= 85
                             or row.get("share_requested") and 15 <= x <= 45 and 78 <= y <= 96)):
                    raise ValueError("存草稿只可通过已确认的提交工具执行")
                if cleanup == "checking":
                    if x >= 68 and (y <= 16 or y >= 80):
                        raise ValueError("清理只处理单个核对过的原片，不能进入多选或直接点击垃圾桶")
                    if 38 <= x <= 62 and 65 <= y <= 95:
                        latest = self._phone_image(row, target)
                        if (_red_fraction(latest, x, y) >= .02
                                or _red_fraction(observation["image"], x, y) >= .02):
                            raise ValueError("不得通过普通触控确认删除，请先核对单条原片")
                if cleanup == "matched" and not (40 <= x <= 60 and 85 <= y <= 98):
                    raise ValueError("原片已锁定，只可关闭当前视频的信息页")
                if cleanup == "deletion_unknown":
                    if 0 <= x <= 12 and 6 <= y <= 14:
                        action = "cleanup_gallery_returned"
                        regions = ("cover", "actions")
                    elif 39 <= x <= 61 and 44 <= y <= 68:
                        action = "cleanup_notice_dismissed"
                        regions = ("cover", "settings", "actions")
                    else:
                        raise ValueError("删除确认已发出，请在系统说明或返回图库后核验")
                    if row.get(action) or tuple(row["cleanup_target"]) != target:
                        raise ValueError("请核对已显示的删除结果，切勿重复操作")
                    latest = self._phone_image(row, target)
                    latest_screen = _screen_regions(latest)
                    if (_red_fraction(latest, x, y) >= .02
                            or _matches_screen(row["cleanup_dialog_screen"], latest_screen)
                            or not _matches_screen(observation["screen"], latest_screen, regions)):
                        raise ValueError("请核对系统说明或返回图库按钮后重试查看")
                    row[action] = True
                    self._save(batch)
                if not profile_plus and x >= 52 and y >= 85:
                    latest = self._phone_image(row, target)
                    red = _red_action_at(latest, x, y)
                    if (red != _red_action_at(observation["image"], x, y)
                            or red and not _matches_screen(observation["screen"], _screen_regions(latest), ("actions",))):
                        self._observations.pop(slot, None)
                        raise ValueError("屏幕已变化，请重新截图后操作")
                    if red:
                        if row["status"] != "preparing_publish" or row["next_taps"] >= 2:
                            raise ValueError("右下角红色按钮不能用普通触控提交，请停在当前页面")
                        row["next_taps"] += 1
                        self._save(batch)
                data = {"type": "10", "x": str(x), "y": str(y)}
            elif kind == "swipe_up":
                data = {"type": "6"}
            elif kind == "swipe_down":
                data = {"type": "7"}
            else:
                raise ValueError("不支持此触控动作")
            if cleanup == "matched":
                if (row.get("cleanup_info_dismissed") or kind not in {"tap", "swipe_down"}
                        or tuple(row["cleanup_target"]) != target
                        or not _matches_photo_info(row["cleanup_info_screen"], observation["image"])):
                    raise ValueError("只可从已核对的信息页关闭一次说明，随后核对垃圾桶")
                latest = self._phone_image(row, target)
                if not _matches_photo_info(row["cleanup_info_screen"], latest):
                    raise ValueError("信息页画面已变化，请保留原片")
                row["cleanup_info_dismissed"] = True
                self._save(batch)
            elif cleanup == "deletion_unknown" and kind != "tap":
                raise ValueError("删除确认已发出，请查看结果，切勿重复操作")
            self._observations.pop(slot)
            request("pointerEvent", devices=target[0], data=data)
            if batch["mode"] == "prepare" and kind == "tap" and selecting_video:
                row["step"] = "selecting_video"
                self._save(batch)
            return {"processed": kind}

    def resume_prepared(self, batch_id, slot, observation_id, locked=False):
        with self._mutex:
            batch, row = self._active(batch_id, slot)
            if batch["mode"] != "publish" or row["status"] != "ready":
                raise ValueError("仅可继续经过用户确认的预检查结果")
            observation = self._observation(slot, observation_id, self._target(row))
            if locked is True or _screen_asleep(observation["image"]):
                row.update(awaiting_unlock=True, detail=UNLOCK_MESSAGE, step="ready")
                self._observations.pop(slot)
                self._save(batch)
                return {"status": "ready", "awaiting_unlock": True, "detail": UNLOCK_MESSAGE}
            if not _matches_screen(row["prepared_screen"], observation["screen"],
                                   ("cover", "settings", "actions", "picker_tile", "picker_selection")):
                raise ValueError("当前选片页与已核对的截图不同，请重新检查")
            self._observations.pop(slot)
            row.update(status="preparing_publish", detail="已确认原选片，正在准备发布", next_taps=0)
            self._save(batch)
            return {"status": row["status"]}

    def input_text(self, batch_id, slot, observation_id, text, x, y):
        with self._mutex:
            batch, row = self._active(batch_id, slot)
            if batch["mode"] != "publish" or row["status"] != "preparing_publish" or row["next_taps"] < 2:
                raise ValueError("只能在已确认的最终发布页输入文字")
            plan = row.get("publish_plan") or {}
            if not clean_text(text) or not 1 <= len(text) <= 45 or not any(text in field for field in copy_fields(plan)):
                raise ValueError("每次仅可输入已确认文案中的 1–45 个字符")
            if row.get("pending_text") or (row.get("retry_text") and row["retry_text"] != text):
                raise ValueError("请先截图核对上一段输入，未回显时仅可重试该段")
            x, y = self._coordinates(x, y)
            if y >= 85:
                raise ValueError("请点击文字输入框，避开底部提交区域")
            target = self._target(row)
            self._observation(slot, observation_id, target)
            self._observations.pop(slot)
            request("pointerEvent", devices=target[0], data={"type": "10", "x": str(x), "y": str(y)})
            time.sleep(.5)
            row["pending_text"] = text
            row["step"] = "typing_copy"
            self._save(batch)
            request("inputText", devices=target[0], data={"content": text})
            time.sleep(min(2.2, .8 + len(text) * .05))
            return {"typed": text}

    def text_echo(self, batch_id, slot, observation_id, visible):
        with self._mutex:
            batch, row = self._active(batch_id, slot)
            if (batch["mode"] != "publish" or row["status"] != "preparing_publish"
                    or type(visible) is not bool
                    or not (row.get("pending_text") or (visible and row.get("retry_text")))):
                raise ValueError("没有待截图核对的文字")
            self._observation(slot, observation_id, self._target(row))
            self._observations.pop(slot)
            text = row.pop("pending_text", None) or row["retry_text"]
            if visible:
                row.pop("retry_text", None)
                fields = copy_fields(row["publish_plan"])
                progress = row.setdefault("copy_progress", [0] * len(fields))
                for index, value in enumerate(fields):
                    offset = progress[index]
                    if value.startswith(text, offset):
                        progress[index] += len(text)
                        break
            elif row.get("retry_text"):
                row.update(status="blocked", detail="文本框未写入预期文案，请检查手机是否切换为苹果自带输入法",
                           updated=time.time())
            else:
                row["retry_text"] = text
            self._save(batch)
            return {"status": row["status"], "visible": visible, "detail": row.get("detail")}

    def _source(self, file):
        digest = file["media_sha256"]
        jobs = [job for job in self.distribution.jobs().values() if job.get("sha256") == digest]
        for job in jobs:
            if self._is_generated(job.get("file"), job):
                return {"generated": True, "source": job["file"]}
        known = self._generated_paths().get(digest)
        if known:
            return {"generated": True, "source": known.name}
        for path in (desktop_directory() / "最终视频").rglob("*.mp4"):
            try:
                if self._is_generated(path.name) and path.stat().st_size == file["size"] and file_digest(path) == digest:
                    return {"generated": True, "source": path.name}
            except OSError:
                continue
        return {"generated": False, "source": jobs[0]["file"] if jobs else ""}

    @staticmethod
    def _is_generated(filename, metadata=None):
        meta = metadata or {}
        model = (meta.get("model") or "").lower()
        if (meta.get("scene_sheet_id") or meta.get("qc_scene_sheet_id") or
                model in {"wan3.0-video", "minimax-h3", "minimax-h3-lite", "dreamina"} or
                model.startswith("seedance") or meta.get("provider") == "dreamina"):
            return True
        return bool(re.match(r"^第\d+组_(?:优云智算H3|即梦|万相3\.0)_", filename or "", re.I))

    def _generated_paths(self):
        if self._generated_files is not None:
            return self._generated_files
        files = {}
        if self._library:
            for item in self._library()["items"]:
                sha = item.get("output_sha256") or item.get("sha256")
                if sha and item.get("path") and self._is_generated(Path(item["path"]).name, item):
                    files[sha] = Path(item["path"])
        else:
            post_root = self.distribution.postprocess_root or settings().get("postprocess_root")
            for path in (Path(post_root) / "batches").glob("*/manifest.json") if post_root else ():
                for job in read_json(path).get("jobs", []):
                    if (job.get("outputSha256") and job.get("output") and
                            self._is_generated(Path(job.get("source") or "").name, {**job, **job.get("workbench", {})})):
                        files[job["outputSha256"]] = Path(job["output"])
        self._generated_files = files
        return files

    def _video_sources(self):
        local_paths = [Path(job["path"]) for job in self.distribution.jobs().values() if job.get("path")]
        linked_paths = set(self._generated_paths().values())
        local_paths.extend(path for path in (desktop_directory() / "最终视频").rglob("*.mp4")
                           if path in linked_paths or self._is_generated(path.name))
        by_size = {}
        for path in dict.fromkeys(local_paths):
            try:
                if path.suffix.lower() in VIDEO_SUFFIXES and path.is_file():
                    by_size.setdefault(path.stat().st_size, []).append(path)
            except OSError:
                continue
        return by_size

    def _media_previews(self, path, filename, config):
        ffprobe, ffmpeg = config.get("ffprobe"), config.get("ffmpeg")
        if not ffprobe or not ffmpeg:
            raise ValueError("缺少 FFmpeg 或 FFprobe，无法核对导入视频的时长和画面")
        output = run([ffprobe, "-v", "error", "-show_entries", "format=duration",
                      "-of", "csv=p=0", str(path)], timeout=10)
        if output.returncode:
            raise ValueError("无法读取匹配成片的时长")
        duration = float(output.stdout.strip())
        if not math.isfinite(duration) or duration <= 0:
            raise ValueError("视频时长无效")
        images = []
        with TemporaryDirectory(prefix="video-", dir=self.root) as directory:
            for seconds in (0, 4 if duration > 4 else duration / 2):
                frame = Path(directory) / f"frame-{seconds}.jpg"
                result = run([ffmpeg, "-v", "error", "-nostdin", "-ss", str(seconds), "-i", str(path),
                              "-map", "0:v:0", "-frames:v", "1", "-vf", "scale=320:-2",
                              "-q:v", "3", "-update", "1", str(frame)], timeout=12)
                if result.returncode or not frame.is_file():
                    continue
                with Image.open(frame) as image:
                    images.append({"filename": filename, "seconds": seconds, "width": image.width,
                                   "height": image.height, "image_url": "data:image/jpeg;base64,"
                                   + base64.b64encode(frame.read_bytes()).decode()})
        return round(duration, 3), images

    def _candidate_matches(self, uid):
        import tidevice

        sources = self._video_sources()
        if not sources:
            raise ValueError("未找到本地成片，无法用 USB 文件哈希核对导入素材")
        config = settings()
        matched = []
        seen = set()
        local_digests = {}
        with closing(tidevice.Device(uid).sync) as afc:
            afc.get_socket().settimeout(12)
            recent = [(remote, entry) for remote, entry in _video_entries(afc) if entry.st_size in sources]
            recent.sort(key=lambda candidate: candidate[1].st_mtime, reverse=True)
            for remote, entry in recent[:6]:
                file = _digest_video(afc, remote, entry.st_size)
                digest = file["media_sha256"]
                if digest in seen:
                    continue
                seen.add(digest)
                for path in sources[entry.st_size]:
                    try:
                        if path not in local_digests:
                            local_digests[path] = file_digest(path)
                        if local_digests[path] == digest:
                            matched.append((file, path))
                            break
                    except OSError:
                        continue
        candidates, images = [], []
        for file, path in matched:
            try:
                duration, previews = self._media_previews(path, file["filename"], config)
                if previews:
                    candidates.append(dict(file, source=path.name, generated=self._source(file)["generated"],
                                           duration_seconds=duration))
                    images.extend(previews)
            except (OSError, ValueError, ProviderError):
                continue
        if not candidates:
            raise ValueError("最近的 USB 视频中没有同时通过哈希核验并可预览的本地成片")
        return candidates, images

    def verify_media(self, batch_id, slot, filename, dcim_filename=None):
        with self._mutex:
            batch, row = self._active(batch_id, slot)
            if batch["mode"] != "prepare" or row["status"] != "running":
                raise ValueError("仅预检查可登记手机视频")
            target = self._target(row)
            if dcim_filename is None:
                self._media_candidates.pop(slot, None)
                self._prepare_images.pop(slot, None)
                try:
                    file = _read_video(row["uid"], filename)
                except _UnknownVideoName:
                    if not _IMPORT_NAME.fullmatch(filename.strip()):
                        raise
                    for key in ("filename", "album_filename", "media_sha256", "source_sha256", "video", "source", "generated"):
                        row.pop(key, None)
                    row.update(video=filename, detail="导入名称与 USB 文件名不同，正在核对时长和画面")
                    self._save(batch)
                    if row.get("target"):
                        candidate, images = self._assigned_candidate(row)
                        candidates = [candidate]
                    else:
                        candidates, images = self._candidate_matches(row["uid"])
                    self._media_candidates[slot] = (target, filename.strip().casefold(),
                                                    {item["filename"].casefold(): item for item in candidates}, images)
                    return {"needs_visual_match": True, "filename": filename, "candidates": candidates, "images": images}
                file.update(self._source(file))
            else:
                offered = self._media_candidates.get(slot)
                candidate = (offered[2].get(dcim_filename.strip().casefold())
                             if offered and offered[:2] == (target, filename.strip().casefold()) else None)
                if not candidate:
                    raise ValueError("该 USB 文件不在这台手机本轮的候选列表，请重新核对")
                file = _read_video(row["uid"], candidate["filename"])
                if file["media_sha256"] != candidate["media_sha256"] or file["size"] != candidate["size"]:
                    raise ValueError("候选视频已变化，请重新核对")
                file.update(source=candidate["source"], generated=candidate["generated"],
                            duration_seconds=candidate["duration_seconds"])
                self._prepare_images[slot] = [im for im in offered[3] if im.get("filename") == file["filename"]]
                self._media_candidates.pop(slot)
            self._check_assigned_media(row, file["filename"], file["media_sha256"])
            if not self._prepare_images.get(slot) and file.get("source"):
                for path in self._video_sources().get(file["size"], []):
                    if path.name == file["source"] and file_digest(path) == file["media_sha256"]:
                        try:
                            file["duration_seconds"], self._prepare_images[slot] = self._media_previews(path, file["filename"], settings())
                        except (OSError, ValueError, ProviderError):
                            pass
                        break
            row.update(filename=file["filename"], media_sha256=file["media_sha256"],
                       source_sha256=(row.get("target") or {}).get("source_sha256") or
                                     self.distribution._history().source_for(file["media_sha256"]),
                       album_filename=filename.strip(), video=file["filename"],
                       source=file["source"], generated=file["generated"],
                       step="usb_verified", duration_seconds=file.get("duration_seconds") or row.get("duration_seconds"),
                       detail="已回读相册视频，正在核对选片")
            self._save(batch)
            return file

    @staticmethod
    def _check_assigned_media(row, filename, digest):
        target = row.get("target")
        if target and (filename.casefold() != target["filename"].casefold() or digest != target["media_sha256"]):
            raise ValueError(f'当前相册视频不匹配最近分发的成片「{target["source"]}」，请核对这台手机的目标视频')

    def _assigned_candidate(self, row):
        target = row["target"]
        file = _read_video(row["uid"], target["filename"])
        self._check_assigned_media(row, file["filename"], file["media_sha256"])
        job = self.distribution.jobs()[target["job_id"]]
        path = Path(job.get("path") or "")
        if not path.is_file() or file_digest(path) != file["media_sha256"]:
            raise ValueError("所选分发的本地成片已移动或修改，无法核对手机图库中的同一条视频")
        duration, images = self._media_previews(path, file["filename"], settings())
        if not images:
            raise ValueError("无法生成本次分发成片的参考图，请重新核对成片")
        generated = self._is_generated(target["source"], job) or file["media_sha256"] in self._generated_paths()
        return dict(file, source=target["source"], generated=generated,
                    duration_seconds=duration), images

    def _preverify(self, row):
        try:
            file, images = self._assigned_candidate(row)
        except (OSError, ValueError, ProviderError, ImportError) as exc:
            row["detail"] = f"预核验未命中，请通过系统照片核对。{exc}"
            return
        if len(images) == 2:
            row.update(file, video=file["filename"], source_sha256=row["target"].get("source_sha256"),
                       usb_preverified=True, detail="USB 哈希已核对，待核对抖音账号与选片")
            self._prepare_images[row["slot"]] = images

    def prepare_images(self, batch_id, slot):
        with self._mutex:
            self._active(batch_id, slot)
            return self._prepare_images[slot]

    @staticmethod
    def _duplicate(history, row, ready=()):
        digest, source = row.get("media_sha256"), row.get("source_sha256")
        publication = history.find(digest, source)
        if publication:
            return publication["status"], publication_message(publication)
        keys = history.identity(digest, source)
        for other in ready:
            if keys & history.identity(other.get("media_sha256"), other.get("source_sha256")):
                return "same_batch", f'同一视频已安排给本批次 {other["slot"]} 号手机（抖音账号「{other["account"]}」），本机跳过'
        return None

    @staticmethod
    def _block_duplicate(row, duplicate):
        reason, detail = duplicate
        row.update(status="blocked", duplicate_reason=reason, detail=detail, updated=time.time())
        return detail

    def record(self, batch_id, slot, status, detail, account="", video="", media_sha256="", observation_id="",
               observed_plan=None, cover_box=None):
        with self._mutex:
            batch, row = self._active(batch_id, slot)
            plan = row.get("publish_plan") or {}
            mode = plan.get("publish_mode", "public")
            if status == "ready":
                if (batch["mode"] != "prepare" or row["status"] != "running" or not account.strip()
                        or video.strip().casefold() != row.get("filename", "").casefold()
                        or not media_sha256 or row.get("media_sha256") != media_sha256):
                    raise ValueError("请先核对抖音账号、手机视频和已勾选的相册页面")
                observation = self._observation(slot, observation_id, self._target(row))
                duplicate = self._duplicate(self.distribution._history(), row,
                                            (other for other in batch["rows"] if other["status"] == "ready"))
                if duplicate:
                    row.update(account=account.strip(), video=video.strip())
                    self._observations.pop(slot, None)
                    detail = self._block_duplicate(row, duplicate)
                    self._save(batch)
                    raise ValueError(detail)
                row.update(account=account.strip(), video=video.strip(), prepared_screen=observation["screen"])
                prepared = observation["image"].copy()
                prepared.thumbnail((320, 560))
                folder = self._path(batch_id).parent
                prepared.save(folder / f"{batch_id}-slot{slot}-prepared.jpg", "JPEG", quality=85)
                row["has_prepared_preview"] = True
                frames = self._prepare_images.get(slot, [])
                first = next((frame for frame in frames if frame.get("seconds") == 0 and frame.get("image_url")), None)
                if first:
                    with Image.open(io.BytesIO(base64.b64decode(first["image_url"].split(",", 1)[1]))) as cover:
                        cover.convert("RGB").save(folder / f"{batch_id}-slot{slot}-cover.jpg", "JPEG")
                    row["has_cover_preview"] = True
                elif cover_box is not None:
                    if not isinstance(cover_box, list) or len(cover_box) != 4:
                        raise ValueError("请选择唯一已选视频的缩略图区域")
                    left, top = self._coordinates(*cover_box[:2])
                    right, bottom = self._coordinates(*cover_box[2:])
                    image = observation["image"]
                    box = (int(left*image.width/100), int(top*image.height/100), int(right*image.width/100), int(bottom*image.height/100))
                    if box[2]-box[0] < 4 or box[3]-box[1] < 4:
                        raise ValueError("选片缩略图区域太小")
                    image.crop(box).save(folder / f"{batch_id}-slot{slot}-cover.jpg", "JPEG")
                    row.update(has_cover_preview=True, cover_from_picker=True)
            elif status == "armed":
                if (batch["mode"] != "publish" or row["status"] != "preparing_publish" or row["next_taps"] != 2
                        or account.strip() != row["account"] or video.strip() != row["video"]
                        or media_sha256 != row["media_sha256"]):
                    raise ValueError("请核对已确认的账号和视频，并完成选片页、预览页的两次「下一步」")
                observation = self._observation(slot, observation_id, self._target(row))
                if plan:
                    fields = copy_fields(plan)
                    if fields or mode != "public":
                        if (row.get("pending_text") or row.get("retry_text") or
                                row.get("copy_progress", []) != [len(value) for value in fields]):
                            raise ValueError("请分段填写并截图核对全部文案回显")
                        if observed_plan != validate_plan(plan):
                            raise ValueError("页面回显的文案、发布方式或时间与确认计划不一致")
                row["armed_screen"] = observation["screen"]
            elif status == "blocked":
                waiting_to_publish = batch["mode"] == "publish" and row["status"] == "ready"
                if row["status"] not in {"running", "preparing_publish", "armed"} and not waiting_to_publish:
                    raise ValueError("这台手机已有核对或提交结果，请保留原结果")
                if row["status"] == "running" and account.strip():
                    row["account"] = account.strip()
                if row["status"] == "running" and video.strip():
                    row["video"] = video.strip()
            elif status in {"published", "reviewing", "draft_saved", "scheduled"}:
                if batch["mode"] != "publish" or row["status"] != "submission_unknown":
                    raise ValueError("只能为本批次已提交的视频登记发布结果")
                outcomes = {"draft": {"draft_saved"}, "scheduled": {"scheduled"}, "public": {"published", "reviewing"}}
                if status not in outcomes[mode]:
                    raise ValueError("提交结果与已确认发布方式不符")
                if not detail.strip():
                    raise ValueError("请记录抖音显示的实际结果")
                observation = self._observation(slot, observation_id, self._target(row))
            else:
                raise ValueError("无效的发布状态")
            if status in {"armed", "published", "reviewing", "draft_saved", "scheduled"}:
                kind = "armed" if status == "armed" else "result"
                image = observation["image"].copy()
                image.thumbnail((720, 1280))
                try:
                    image.convert("RGB").save(self._path(batch_id).with_name(f"{batch_id}-slot{slot}-{kind}.jpg"), "JPEG", quality=90)
                    row[f"has_{kind}_preview"] = True
                except OSError:
                    row[f"has_{kind}_preview"] = False
            self._observations.pop(slot, None)
            row.update(status=status, detail=detail.strip(), updated=time.time())
            if status in ("ready", "armed"):
                row["step"] = status
            elif status in {"published", "reviewing", "draft_saved", "scheduled"}:
                row["step"] = "complete"
            self._save(batch)
            return self._public(batch)

    def submit(self, batch_id, slot, observation_id, x, y, account, video, media_sha256):
        with self._mutex:
            batch, row = self._active(batch_id, slot)
            if batch["mode"] != "publish" or row["status"] != "armed":
                raise ValueError("仅可提交用户确认过且尚未提交的视频")
            if (account.strip() != row["account"] or video.strip() != row["video"]
                    or media_sha256 != row["media_sha256"]):
                raise ValueError("账号或视频与已确认的预检查结果不符")
            self._check_assigned_media(row, video.strip(), media_sha256)
            x, y = self._coordinates(x, y)
            plan = validate_plan(row.get("publish_plan") or {})
            draft = plan["publish_mode"] == "draft"
            footer_draft = 3 <= x <= 45 and 89 <= y <= 97
            menu_draft = 15 <= x <= 45 and 78 <= y <= 96
            if draft and not (footer_draft or menu_draft):
                raise ValueError("提交位置不在已确认的「存草稿」区域")
            if not draft and not (55 <= x <= 97 and 89 <= y <= 97):
                raise ValueError("提交位置不在已检查的底部「发作品」区域")
            target = self._target(row)
            observation = self._observation(slot, observation_id, target)
            regions = ("cover", "settings", "actions")
            share_panel = False
            if draft:
                image = observation["image"]
                footer_visible = _red_action_at(image, 75, 93) or (footer_draft and _red_action_at(image, 75, y))
                share_panel = row.get("share_requested") or not footer_visible
            if share_panel:
                menu_unchanged = row.get("share_requested") and _matches_screen(
                    row["armed_screen"], observation["screen"], ("share_menu", "actions"))
                if not menu_draft or menu_unchanged or _red_fraction(observation["image"], x, y) >= .10:
                    raise ValueError("请重新核对分享面板中的「存草稿」位置")
                regions = ("cover",)
            elif draft:
                if not footer_draft:
                    raise ValueError("提交位置不在底栏「存草稿」区域")
                regions += ("draft_action",)
            matches_armed = _matches_dimmed_screen if share_panel else _matches_screen
            if not matches_armed(row["armed_screen"], observation["screen"], regions):
                raise ValueError("发布页与最终核对的截图不同，请重新检查")
            duplicate = self._duplicate(self.distribution._history(), row)
            if duplicate:
                self._observations.pop(slot, None)
                detail = self._block_duplicate(row, duplicate)
                self._save(batch)
                raise ValueError(detail)
            if _read_video(row["uid"], row["filename"])["media_sha256"] != media_sha256:
                raise ValueError("手机视频已变更，请重新检查")
            target = self._target(row)
            self._observation(slot, observation_id, target)
            latest = self._phone_image(row, target)
            latest_screen = _screen_regions(latest)
            if share_panel:
                valid_button = (_red_fraction(latest, x, y) < .10
                                and _matches_screen(observation["screen"], latest_screen, ("share_menu",)))
            elif draft:
                valid_button = _red_fraction(latest, x, y) < .10 and _red_action_at(latest, 75, y)
            else:
                valid_button = _red_action_at(latest, x, y)
            if not valid_button or not matches_armed(row["armed_screen"], latest_screen, regions):
                raise ValueError("点击前发现发布页已变化，请重新检查")
            self._observations.pop(slot)
            row.update(status="submission_unknown", step="submitting", submitted=time.time(), updated=time.time(),
                       detail="已尝试提交，请核对抖音结果。切勿重复点击")
            self._save(batch)
            request("pointerEvent", devices=target[0], data={"type": "10", "x": str(x), "y": str(y)})
            row["step"] = "verifying_post"
            self._save(batch)
            return {"status": "submission_unknown", "detail": "请截图核对抖音实际发布状态"}

    def _cleanup_candidates(self, slots, online):
        historic = sorted(self._batches(), key=lambda batch: batch["created"], reverse=True)
        attempted, aliases = {}, {}
        for batch in historic:
            for row in batch["rows"]:
                identity = _media_identity(row)
                if not identity:
                    continue
                cleanup = row.get("cleanup_status")
                if cleanup in {"deleted", "deletion_unknown"}:
                    attempted.setdefault(identity, cleanup)
                if batch["mode"] in {"prepare", "publish"} and row.get("album_filename"):
                    try:
                        alias = _album_name(row["album_filename"])
                    except ValueError:
                        continue
                    if alias:
                        aliases.setdefault(identity, {})[alias] = row["album_filename"]

        candidates, seen = {}, set()
        for batch in historic:
            if batch["mode"] != "publish":
                continue
            for row in batch["rows"]:
                identity = _media_identity(row)
                if row["status"] != "published" or not identity or identity in seen:
                    continue
                slot, uid = row["slot"], row["uid"]
                candidate_id = f'{batch["id"]}:{slot}'
                album_filename = row.get("album_filename")
                known_aliases = aliases.get(identity, {})
                if not album_filename:
                    album_filename = next(iter(known_aliases.values())) if len(known_aliases) == 1 else row["filename"]
                if attempted.get(identity) == "deletion_unknown":
                    reason = "此前已发送删除，结果待核对"
                elif attempted.get(identity) == "deleted":
                    reason = "此前已确认从相册删除"
                elif not row.get("album_filename") and len(known_aliases) > 1:
                    reason = "原片存在多个相册显示名，无法唯一核对"
                elif slots.get(slot) != uid:
                    reason = "原手机绑定已变化"
                elif uid not in online:
                    reason = "手机离线"
                elif operation := self.distribution.occupied(slot):
                    reason = f"手机正在执行{operation}"
                elif any(peer["slot"] != slot and peer.get("media_sha256") == row["media_sha256"]
                         and peer["status"] != "published" and peer.get("duplicate_reason") not in {"same_batch", "published"}
                         for peer in batch["rows"]):
                    reason = "原发布批次中其他手机尚未核验此视频，保留相册可能同步的原片"
                else:
                    reason = ""
                seen.add(identity)
                candidates[candidate_id] = ({
                    "id": candidate_id, "slot": slot, "account": row.get("account") or "",
                    "video": row.get("video") or row["filename"], "source": row.get("source") or "",
                    "album_filename": album_filename,
                    "unrecorded_alias": not row.get("album_filename") and not known_aliases,
                    "published_at": row.get("updated") or row.get("submitted") or batch["created"],
                    "online": slots.get(slot) == uid and uid in online,
                    "available": not reason, "reason": reason,
                }, row)
        return candidates

    def begin_cleanup(self, selection_ids):
        if (not isinstance(selection_ids, list) or not selection_ids
                or not all(isinstance(identifier, str) for identifier in selection_ids)
                or len(set(selection_ids)) != len(selection_ids)):
            raise ValueError("请选择需要清理的已发布原片")
        return self._begin_cleanup(selection_ids)

    def begin_auto_cleanup(self):
        return self._begin_cleanup(None)

    def _begin_cleanup(self, selection_ids):
        automatic = selection_ids is None
        with self._mutex:
            self._acquire()
            try:
                self._recover_abandoned()
                slots, online, error = self._device_state()
                if error:
                    raise ValueError(error)
                records = self._cleanup_candidates(slots, online)
                if automatic:
                    selection_ids = sorted((identifier for identifier, (candidate, _) in records.items()
                                            if candidate["available"]), key=lambda identifier: records[identifier][0]["slot"])
                    if not selection_ids:
                        raise ValueError("没有当前可安全清理的已发布原片")
                rows = []
                selected_slots = set()
                for identifier in selection_ids:
                    if identifier not in records:
                        raise ValueError("选中的原片没有可核验的发布记录，请刷新清单")
                    candidate, published = records[identifier]
                    if not candidate["available"]:
                        raise ValueError(f'{candidate["slot"]} 号手机：{candidate["reason"]}')
                    if not automatic and candidate["slot"] in selected_slots:
                        raise ValueError("同一手机每批只能清理一条原片，请分批选择")
                    selected_slots.add(candidate["slot"])
                    row = {key: published[key] for key in ("uid", "filename", "media_sha256")}
                    row["require_visual_match"] = bool(candidate["unrecorded_alias"] and published.get("usb_preverified"))
                    row.update({key: candidate[key] for key in ("slot", "account", "video", "source",
                                                                 "album_filename", "published_at", "unrecorded_alias")})
                    row.update(candidate_id=identifier, status="published", detail="对应作品已核验发布",
                               cleanup_status="waiting", cleanup_detail="等待核对手机相册原片", cleanup_opened_at=None)
                    rows.append(row)
                self._lease.enter_context(self.distribution.occupy(selected_slots, "相册清理"))
                for row in rows:
                    try:
                        self._target(row)
                        self._recheck_cleanup_media(row)
                    except Exception:
                        row.update(cleanup_status="blocked", cleanup_detail="无法通过 USB 核验原片，已保留")
                batch = {"id": uuid.uuid4().hex, "mode": "cleanup", "status": "running", "created": time.time(),
                         "automatic": automatic, "slots": sorted(selected_slots), "rows": rows}
                self._save(batch)
                self._active_id = batch["id"]
                return self._public(batch)
            except BaseException:
                self._release()
                raise

    @staticmethod
    def _cleanup_allowed(batch, row):
        return (batch["mode"] == "cleanup" and row["status"] == "published"
                and row.get("cleanup_status") in CLEANUP_ACTIVE)

    def _cleanup(self, batch_id, slot, *statuses):
        batch, row = self._active(batch_id, slot)
        if not self._cleanup_allowed(batch, row) or statuses and row["cleanup_status"] not in statuses:
            raise ValueError("仅可处理独立清理批次中选定的已发布原片")
        return batch, row

    def cleanup_context(self, batch_id, slot, candidate_id=None):
        with self._mutex:
            batch = self._active_batch(batch_id)
            if batch["mode"] != "cleanup":
                return None
            if batch.get("automatic"):
                rows = [row for row in batch["rows"] if row["slot"] == slot]
                row = next((row for row in rows if row["candidate_id"] == candidate_id), None)
                if row is None:
                    raise ValueError("清理项不在本台手机的计划中")
                if not self._cleanup_allowed(batch, row):
                    return None
                if any(other["candidate_id"] != candidate_id and other["cleanup_status"] == "deletion_unknown"
                       for other in rows):
                    row.update(cleanup_status="blocked", cleanup_detail="同一手机此前删除结果待核对，本项已保留")
                    self._save(batch)
                    return None
                previous = next((other for other in rows if other["candidate_id"] == self._cleanup_current.get(slot)), None)
                if previous is not None and previous["candidate_id"] != candidate_id:
                    if previous["cleanup_status"] in CLEANUP_ACTIVE:
                        previous.update(cleanup_status="blocked", cleanup_detail="任务未完成核验，已保留原片")
                        self._save(batch)
                    self._observations.pop(slot, None)
                self._cleanup_current[slot] = candidate_id
            else:
                _, row = self._active(batch_id, slot)
                if candidate_id is not None and row.get("candidate_id") != candidate_id:
                    raise ValueError("清理项不在本台手机的计划中")
            if not self._cleanup_allowed(batch, row):
                return None
            return {key: row.get(key) for key in
                    ("slot", "candidate_id", "album_filename", "filename", "media_sha256", "source", "account", "cleanup_status")}

    def cleanup_open(self, batch_id, slot):
        with self._mutex:
            batch, row = self._cleanup(batch_id, slot, "waiting")
            if not row.get("album_filename") or not row.get("filename") or not row.get("media_sha256"):
                raise ValueError("缺少本次提交的原始相册文件名或哈希，已保留原片")
            target = self._target(row)
            self._observations.pop(slot, None)
            row.update(cleanup_status="checking", cleanup_detail="正在相册核对发布原片",
                       cleanup_opened_at=time.time())
            self._save(batch)
            request("startApp", devices=target[0], data={"app": APPS["photos"]})
            try:
                position = _usb_position(row)
            except (ImportError, OSError, ValueError) as exc:
                position = {"position_message": str(exc)}
            preview = self._cleanup_preview(row, position.get("size"))
            row["reference_duration"] = preview.get("duration_seconds") if len(preview.get("images", [])) == 2 else None
            self._save(batch)
            return {"cleanup_status": row["cleanup_status"], "unrecorded_alias": row.get("unrecorded_alias", False),
                    "require_visual_match": row.get("require_visual_match", False), **position, **preview}

    def _cleanup_preview(self, row, size=None):
        digest = row["media_sha256"]
        jobs = self.distribution.jobs()
        original_job = jobs.get(f'{row["uid"]}:{digest}')
        def candidates():
            if original_job and original_job.get("path"):
                yield Path(original_job["path"])
            if row.get("source") and Path(row["source"]).is_absolute():
                yield Path(row["source"])
            if self._library:
                for item in self._library()["items"]:
                    if item.get("output_sha256") == digest and item.get("path"):
                        yield Path(item["path"])
            if size:
                yield from self._video_sources().get(size, [])

        seen = set()
        for path in candidates():
            if path in seen:
                continue
            seen.add(path)
            try:
                if path.is_file() and file_digest(path) == digest:
                    duration, images = self._media_previews(path, row["filename"], settings())
                    return {"duration_seconds": duration, "images": images}
            except (OSError, ValueError, ProviderError):
                continue
        return {}

    @staticmethod
    def _recheck_cleanup_media(row):
        file = _read_video(row["uid"], row["filename"])
        if file["media_sha256"] != row["media_sha256"]:
            raise ValueError("USB 视频与本次发布时的哈希不同，已保留原片")

    def cleanup_verify(self, batch_id, slot, filename, observation_id, frames_match=False, duration_seconds=None):
        with self._mutex:
            batch, row = self._cleanup(batch_id, slot, "checking")
            original = _album_name(row["album_filename"])
            alias = _album_name(filename) != original
            if alias or row.get("require_visual_match"):
                if (not row.get("unrecorded_alias") or (alias and not _IMPORT_NAME.fullmatch(filename))
                        or frames_match is not True or not row.get("reference_duration")
                        or type(duration_seconds) not in (float, int) or not math.isfinite(duration_seconds)
                        or abs(duration_seconds - row["reference_duration"]) >= 1):
                    raise ValueError("相册文件名与本次发布的原片不同，需唯一匹配两张参考帧、时长及 USB 哈希")
                for previous in self._batches():
                    for other in previous["rows"]:
                        if (other.get("uid") == row["uid"] and other.get("media_sha256") != row["media_sha256"]
                                and other.get("album_filename") and _album_name(other["album_filename"]) == _album_name(filename)):
                            raise ValueError("相册导入名与其他原片的记录冲突")
                _usb_position(row, verify_unique=True)
            target = self._target(row)
            observation = self._observation(slot, observation_id, target)
            self._recheck_cleanup_media(row)
            if alias:
                row["album_filename"] = filename
            self._observations.pop(slot)
            info_screen = {**observation["screen"],
                           "photo_info": base64.b64encode(_photo_info_pixels(observation["image"])).decode()}
            row.update(cleanup_status="matched", cleanup_detail="已核对相册原始名称和视频 SHA-256",
                       cleanup_target=list(target), cleanup_info_screen=info_screen,
                       cleanup_info_dismissed=False)
            self._save(batch)
            return {"cleanup_status": row["cleanup_status"], "album_filename": row["album_filename"]}

    def _cleanup_view(self, slot, observation_id, row):
        target = self._target(row)
        if tuple(row["cleanup_target"]) != target:
            raise ValueError("手机连接已变化，请保留原片")
        observation = self._observation(slot, observation_id, target)
        self._recheck_cleanup_media(row)
        if self._target(row) != target:
            raise ValueError("复核时手机连接发生变化，请保留原片")
        latest = self._phone_image(row, target)
        if not _matches_screen(observation["screen"], _screen_regions(latest)):
            self._observations.pop(slot, None)
            raise ValueError("相册画面已变化，请重新查看当前原片")
        return target, latest

    def cleanup_trash(self, batch_id, slot, observation_id, x, y):
        with self._mutex:
            batch, row = self._cleanup(batch_id, slot, "matched")
            x, y = self._coordinates(x, y)
            if not (70 <= x <= 99 and 83 <= y <= 98) or not row.get("cleanup_info_dismissed"):
                raise ValueError("请先关闭已核对的信息页，再核对单个视频底部的垃圾桶")
            target, latest = self._cleanup_view(slot, observation_id, row)
            fullscreen = _screen_regions(latest)
            if (_matches_photo_info(row["cleanup_info_screen"], latest)
                    or _matches_screen(row["cleanup_info_screen"], fullscreen, ("settings", "actions"))):
                raise ValueError("原片信息页尚未关闭，请核对全屏单个视频")
            self._observations.pop(slot)
            row.update(cleanup_status="confirming", cleanup_detail="等待核对单个视频的系统删除确认",
                       cleanup_fullscreen=fullscreen)
            self._save(batch)
            request("pointerEvent", devices=target[0], data={"type": "10", "x": str(x), "y": str(y)})
            return {"cleanup_status": row["cleanup_status"]}

    def cleanup_delete(self, batch_id, slot, observation_id, x, y):
        with self._mutex:
            batch, row = self._cleanup(batch_id, slot, "confirming")
            x, y = self._coordinates(x, y)
            center_sheet = 38 <= x <= 62 and 65 <= y <= 95
            right_popover = 62 < x <= 82 and 86 <= y <= 95
            if not (center_sheet or right_popover):
                raise ValueError("请选择系统对当前单个视频显示的红色删除确认")
            target, latest = self._cleanup_view(slot, observation_id, row)
            dialog = _screen_regions(latest)
            if _red_fraction(latest, x, y) < .02 or _matches_screen(row["cleanup_fullscreen"], dialog):
                raise ValueError("未检出单个视频的红色删除确认，请保留原片")
            self._observations.pop(slot)
            row.update(cleanup_status="deletion_unknown", cleanup_detail="已尝试移入最近删除，等待相册画面核验",
                       cleanup_dialog_screen=dialog, cleanup_submitted=time.time())
            self._save(batch)
            request("pointerEvent", devices=target[0], data={"type": "10", "x": str(x), "y": str(y)})
            return {"cleanup_status": row["cleanup_status"]}

    def cleanup_record(self, batch_id, slot, status, detail, observation_id=""):
        with self._mutex:
            batch, row = self._cleanup(batch_id, slot)
            detail = detail.strip()
            if not detail:
                raise ValueError("请注明相册清理的核对结果")
            if status == "deleted":
                if row["cleanup_status"] != "deletion_unknown":
                    raise ValueError("只能核验本批次已发送的删除操作")
                target = self._target(row)
                if tuple(row["cleanup_target"]) != target:
                    raise ValueError("连接已变化，原片删除结果待核对")
                observation = self._observation(slot, observation_id, target)
                if any(_matches_screen(row[key], observation["screen"]) for key in
                       ("cleanup_dialog_screen", "cleanup_fullscreen")):
                    raise ValueError("仍显示删除前画面，请核对原片是否已移出图库")
                row.update(cleanup_status="deleted", cleanup_detail=detail)
            elif status == "blocked":
                if row["cleanup_status"] == "deletion_unknown":
                    row["cleanup_detail"] = "删除结果待核对，切勿重复点击。" + detail
                else:
                    row.update(cleanup_status="blocked", cleanup_detail=detail)
            else:
                raise ValueError("无效的原片清理状态")
            self._observations.pop(slot, None)
            self._save(batch)
            return {"cleanup_status": row["cleanup_status"], "cleanup_detail": row["cleanup_detail"]}
