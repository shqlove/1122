"""Two bound iPhones. Upload through Xiaowei and verify the original bytes over USB."""
import hashlib
import json
import time
from time import sleep as lock_pause
import uuid
from contextlib import ExitStack, closing, contextmanager
from pathlib import Path

from .project_run import AnalysisBusy, analysis_lock, analysis_running, workflow_lock
from .projects import file_digest
from .publish_plan import validate_plan
from .publication_history import PublicationHistory, publication_message
from .workbench import read_json, save_json


def request(action, *, timeout=12, **params):
    from websocket import create_connection

    with closing(create_connection("ws://127.0.0.1:33333/", timeout=timeout,
                                   http_no_proxy=["127.0.0.1"])) as ws:
        ws.send(json.dumps({"action": action, **params}))
        result = json.loads(ws.recv())
    if result.get("code") != 10000:
        raise ValueError(result.get("message") or "效卫接口错误")
    return result.get("data")


def devices(*, timeout=12):
    found = {}
    for device in request("list", timeout=timeout):
        uid = device.get("onlySerial")
        if uid and device.get("serial"):
            if uid in found:
                raise ValueError("效卫返回了重复的设备标识，请检查连接")
            found[uid] = device
    return found


def usb_screenshot(uid, *, timeout=6):
    """Read only the explicitly bound USB device, never the first or Wi-Fi peer."""
    import base64
    import http.client
    import io
    import tidevice
    from PIL import Image

    mux = tidevice.Usbmux()
    matches = [d for d in mux.device_list() if uid and d.udid == uid and d.conn_type == "usb"]
    if len(matches) != 1:
        raise ValueError("无法唯一匹配绑定的 USB 手机")
    with closing(mux.connect_device_port(matches[0].device_id, 8100)) as connection:
        sock = connection.get_socket()
        sock.settimeout(timeout)
        sock.sendall(b"GET /screenshot HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n")
        with http.client.HTTPResponse(sock) as response:
            response.begin()
            if response.status != 200:
                raise ValueError(f"WebDriverAgent HTTP {response.status}")
            payload = json.load(response)
    pixels = base64.b64decode(payload["value"], validate=True)
    with Image.open(io.BytesIO(pixels)) as image:
        return image.convert("RGB")


def find_on_phone(uid, size, expected):
    import tidevice

    # Only the paired USB device with this UDID may attest to delivery.
    with closing(tidevice.Device(uid).sync) as afc:
        afc.get_socket().settimeout(12)
        if not afc.stat("/DCIM").is_dir():
            raise ValueError("无法读取手机相册，请解锁并检查 USB 信任状态")
        for folder in sorted(afc.listdir("/DCIM"), reverse=True):
            if not folder.isprintable():
                raise ValueError("读取手机相册目录失败")
            if not folder.upper().endswith("APPLE"):
                continue
            directory = f"/DCIM/{folder}"
            for item in afc.listdir_info(directory):
                if item.st_size != size or Path(item.st_name).suffix.lower() not in {".mp4", ".mov", ".m4v"}:
                    continue
                path = f"{directory}/{item.st_name}"
                digest = hashlib.sha256()
                for chunk in afc.iter_content(path):
                    if not chunk:
                        raise OSError("USB 文件回读中断")
                    digest.update(chunk)
                if digest.hexdigest() == expected:
                    return path
    return None


class PhoneDistribution:
    def __init__(self, workspace, *, postprocess_root=None):
        self.root = Path(workspace) / "phone-distribution"
        self.root.mkdir(parents=True, exist_ok=True)
        self.queue = self.root / "jobs.json"
        self.postprocess_root = postprocess_root

    def bindings(self):
        slots = read_json(self.root / "phones.json")
        if set(slots) != {"01", "02"} or len(set(slots.values())) != 2 or not all(slots.values()):
            raise ValueError("本机的两台效卫手机绑定记录无效")
        return slots

    def occupied(self, slot):
        if slot not in ("01", "02"):
            raise ValueError("手机编号无效")
        folder = self.root / "devices" / slot
        if not folder.is_dir() or not analysis_running(folder):
            return ""
        try:
            return read_json(folder / "operation.json")["operation"]
        except (OSError, KeyError, ValueError):
            return "手机操作"

    @contextmanager
    def occupy(self, slots, operation):
        """Lock only requested phones. OS locks release even on worker failure."""
        selected = sorted(set(slots))
        if not selected or any(slot not in ("01", "02") for slot in selected):
            raise ValueError("请选择有效手机")
        with ExitStack() as stack:
            for slot in selected:
                folder = self.root / "devices" / slot
                folder.mkdir(parents=True, exist_ok=True)
                # A simultaneous status probe briefly opens the same OS lock.
                for attempt in range(3):
                    try:
                        stack.enter_context(analysis_lock(folder))
                        break
                    except AnalysisBusy as exc:
                        if attempt == 2:
                            operation_name = self.occupied(slot) or "其他任务"
                            raise ValueError(f"{slot} 号手机正在执行{operation_name}，请稍后重试") from exc
                        lock_pause(.01)
                save_json(folder / "operation.json", {"operation": operation})
            # Older clients hold the distribution writer for their whole session.
            with self.writer():
                pass
            yield

    def jobs(self):
        return read_json(self.queue) if self.queue.exists() else {}

    def batches(self):
        return sorted((read_json(path) for path in (self.root / "batches").glob("*.json")),
                      key=lambda batch: batch["created"], reverse=True)

    def _history(self):
        return PublicationHistory(self.root.parent, postprocess_root=self.postprocess_root)

    @staticmethod
    def _published(history, job):
        return history.find(job["sha256"], job.get("source_sha256"), published_only=True)

    def state(self):
        slots = self.bindings()
        error = ""
        try:
            online = devices()
        except Exception as exc:
            online = {}
            error = f"无法读取效卫设备，请检查苹果投屏客户端和 API。{exc}"
        history = self._history()
        return {"phones": [{"slot": slot, "suffix": uid[-6:], "online": uid in online,
                            "operation": self.occupied(slot)} for slot, uid in sorted(slots.items())],
                "error": error, "jobs": [dict(job, publication=self._published(history, job))
                                         for job in reversed(self.jobs().values())],
                "batches": self.batches()}

    @contextmanager
    def writer(self):
        # Only serialize short merges of the shared jobs file, never USB I/O.
        with ExitStack() as stack:
            for attempt in range(16):
                try:
                    stack.enter_context(analysis_lock(self.root))
                    break
                except AnalysisBusy as exc:
                    if attempt == 15:
                        raise ValueError("手机记录正被占用，旧版任务结束后请刷新") from exc
                    lock_pause(.02)
            yield

    def _commit_jobs(self, jobs, keys):
        with self.writer():
            latest = self.jobs()
            latest.update({key: jobs[key] for key in keys})
            save_json(self.queue, latest)

    def start(self, assignments, library, publish_plans=None, *, queue_heads=None):
        slots = self.bindings()
        if not isinstance(assignments, dict) or not assignments or not assignments.keys() <= slots.keys():
            raise ValueError("请选择 01 或 02 号手机以及对应成片")
        with self.occupy(assignments, "视频分发"):
            if slots != self.bindings():
                raise ValueError("手机绑定已变化，请刷新")
            jobs = self.jobs()
            history = self._history()
            rows = []
            selected = []
            for slot, ids in assignments.items():
                if isinstance(ids, str):  # Existing desktop clients send one item per phone.
                    ids = [ids]
                if not isinstance(ids, list) or not ids or not all(isinstance(i, str) for i in ids):
                    raise ValueError("每台目标手机至少需要选择一条成片")
                selected.extend((slot, media_id) for media_id in dict.fromkeys(ids))
            plans = {} if publish_plans is None else publish_plans
            if not isinstance(plans, dict) or plans.keys() - {media_id for _, media_id in selected}:
                raise ValueError("发布计划必须对应本次所选成片")
            plans = {key: validate_plan(value) for key, value in plans.items()}
            for slot, media_id in selected:
                item = library.get(media_id, {})
                path = Path(item.get("path") or "")
                if (item.get("kind") != "post" or item.get("trashed") or not item.get("available")
                        or path.suffix.lower() != ".mp4" or not path.is_file()):
                    raise ValueError("所选成片已移动或已移入回收站，请重新选择")
                digest = file_digest(path)
                head = queue_heads[slot] if queue_heads else None
                if head and (head["sha256"] != digest or head["media_id"] != media_id):
                    raise ValueError("队首成片内容已变化，请重新选择")
                recorded_output = item.get("output_sha256")
                source_sha256 = (item.get("source_sha256")
                                 if isinstance(recorded_output, str) and recorded_output.lower() == digest else None)
                source_sha256 = source_sha256 or history.source_for(digest)
                publication = history.find(digest, source_sha256, published_only=True)
                if publication:
                    raise ValueError(f"{path.name}。{publication_message(publication)}")
                key = f"{slots[slot]}:{digest}"
                rows.append({"job_id": key, "slot": slot, "suffix": slots[slot][-6:],
                             "media_id": media_id, "project": item.get("project_name", ""),
                             "file": path.name, "source": str(path.resolve()), "result": "registered"})
                if key not in jobs:
                    jobs[key] = {"id": key, "slot": slot, "uid": slots[slot], "sha256": digest,
                                 "size": path.stat().st_size, "file": path.name, "path": str(path.resolve()),
                                 "phase": "queued", "detail": "已排队", "attempts": 0, "sent": 0}
                else:
                    jobs[key]["path"] = str(path.resolve())
                    jobs[key]["file"] = path.name
                if head:
                    rows[-1]["queue_entry_id"] = head["id"]
                    jobs[key]["queue_entry_id"] = head["id"]
                    if jobs[key]["phase"] == "done":
                        jobs[key]["phase"] = "verify"
                else:
                    jobs[key].pop("queue_entry_id", None)
                if source_sha256:
                    jobs[key]["source_sha256"] = source_sha256
                # A repeated distribution is a new instruction, even if USB already has these bytes.
                jobs[key].pop("publish_plan", None)
                if media_id in plans:
                    jobs[key]["publish_plan"] = rows[-1]["publish_plan"] = plans[media_id]
                if recorded_output == digest:
                    jobs[key].update({k: item.get(k) for k in ("model", "provider", "scene_sheet_id", "qc_scene_sheet_id", "sheet_revision")})
            self._commit_jobs(jobs, [r["job_id"] for r in rows])
            batch_id = self._run_batch(jobs, rows, "分发", history=history)
            return [dict(jobs[row["job_id"]], batch_id=batch_id) for row in rows]

    @contextmanager
    def _edit_queue(self):
        path = self.root / "publish-queue.json"
        with workflow_lock(self.root):
            queues = read_json(path) if path.exists() else {"01": [], "02": []}
            notices = []
            if any(queues.values()):
                history = self._history()
                delivered = {r["queue_entry_id"] for b in self.batches() for r in b["rows"]
                             if r.get("queue_entry_id") and r.get("result") in {"uploaded", "found", "skipped_record"}}
                for slot, rows in queues.items():
                    remaining = []
                    for entry in rows:
                        previous = self._published(history, entry)
                        if previous:
                            notices.append(f'{slot} 号 {entry["file"]}：{publication_message(previous)}')
                        elif entry["id"] in delivered:
                            notices.append(f'{slot} 号 {entry["file"]} 已核验分发')
                        else:
                            remaining.append(entry)
                    queues[slot] = remaining
                if notices:
                    save_json(path, queues)
            yield queues, notices

    def queue_state(self):
        with self._edit_queue() as (queues, notices):
            return {"slots": queues, "notices": notices}

    def queue_add(self, entries, library):
        if not isinstance(entries, list) or not entries:
            raise ValueError("请选择待入队成片")
        with self._edit_queue() as (queues, notices):
            history = self._history()
            known = set()
            for rows in queues.values():
                for row in rows:
                    known.update(history.identity(row["sha256"], row.get("source_sha256")))
            for spec in entries:
                if not isinstance(spec, dict) or spec.get("slot") not in queues:
                    raise ValueError("请选择有效的目标手机")
                item = library.get(spec.get("media_id"), {})
                path = Path(item.get("path") or "")
                if item.get("kind") != "post" or not item.get("available") or item.get("trashed") or not path.is_file() or path.suffix.lower() != ".mp4":
                    raise ValueError("所选成片不可用，请刷新成片库")
                digest = file_digest(path)
                if item.get("output_sha256") and item["output_sha256"].lower() != digest:
                    raise ValueError(f"{path.name} 内容已变化，请重新核对")
                source = item.get("source_sha256") if item.get("output_sha256") else history.source_for(digest)
                previous = history.find(digest, source, published_only=True)
                if previous:
                    raise ValueError(publication_message(previous))
                identity = history.identity(digest, source)
                if identity & known:
                    raise ValueError(f"{path.name} 或同源版本已在队列")
                known.update(identity)
                queues[spec["slot"]].append(dict(id=uuid.uuid4().hex, media_id=spec["media_id"], file=path.name,
                    path=str(path.resolve()), sha256=digest, source_sha256=source, project_name=item.get("project_name"),
                    publish_plan=validate_plan(spec.get("publish_plan", {})), created=time.time()))
            save_json(self.root / "publish-queue.json", queues)
            return {"slots": queues, "notices": notices}

    def queue_modify(self, entry_id, plan=None):
        with self._edit_queue() as (queues, notices):
            for rows in queues.values():
                for entry in rows:
                    if entry["id"] == entry_id:
                        if plan is None:
                            rows.remove(entry)
                        else:
                            entry["publish_plan"] = validate_plan(plan)
                        save_json(self.root / "publish-queue.json", queues)
                        return {"slots": queues, "notices": notices}
            raise ValueError("队列条目已变化，请刷新")

    def queue_reorder(self, slot, entry_ids):
        with self._edit_queue() as (queues, notices):
            if slot not in queues or not isinstance(entry_ids, list):
                raise ValueError("手机或顺序无效")
            current = {r["id"]: r for r in queues[slot]}
            if len(entry_ids) != len(current) or set(entry_ids) != current.keys():
                raise ValueError("队列成员已变化，请刷新后排序")
            queues[slot] = [current[key] for key in entry_ids]
            save_json(self.root / "publish-queue.json", queues)
            return {"slots": queues, "notices": notices}

    def queue_dispatch(self, slots, library, expected_heads=None):
        with self._edit_queue() as (queues, notices):
            if not isinstance(slots, list) or not slots or any(s not in queues for s in slots):
                raise ValueError("请选择待分发手机")
            heads = {s: queues[s][0] for s in slots if queues[s]}
            if expected_heads is not None and expected_heads != {s: r["id"] for s, r in heads.items()}:
                raise ValueError("。".join([*notices, "队首已变化，请刷新核对"]))
            if not heads:
                return {"slots": queues, "notices": notices or ["所选队列为空"], "jobs": []}
            jobs = self.start({s: r["media_id"] for s, r in heads.items()}, library,
                              {r["media_id"]: r["publish_plan"] for r in heads.values()}, queue_heads=heads)
            for job in jobs:
                if job["phase"] == "done":
                    queues[job["slot"]].pop(0)
                notices.append(f'{job["slot"]} 号 {job["file"]}：{job["detail"]}')
            save_json(self.root / "publish-queue.json", queues)
            return {"slots": queues, "notices": notices, "jobs": jobs}

    def resume(self, key, resend=False):
        original = self.jobs().get(key)
        if not original:
            raise ValueError("分发记录不存在")
        with self.occupy([original["slot"]], "分发复核"):
            jobs = self.jobs()
            if key not in jobs or jobs[key]["slot"] != original["slot"]:
                raise ValueError("分发记录不存在")
            return self._resume_locked(jobs, key, resend, history=self._history())

    def _resume_locked(self, jobs, key, resend, *, history):
        job = jobs[key]
        publication = self._published(history, job)
        if publication and (resend or job["phase"] == "queued"):
            raise ValueError(publication_message(publication))
        row = {"job_id": key, "slot": job["slot"], "suffix": job["uid"][-6:],
               "file": job["file"], "source": job["path"], "result": "registered"}
        if job.get("queue_entry_id"):
            row["queue_entry_id"] = job["queue_entry_id"]
        action = "复核后补传" if resend else ("继续分发" if job["phase"] == "queued" else "复核手机")
        batch_id = self._run_batch(jobs, [row], action, resend, history=history,
                                   verify_only=not resend and job["phase"] != "queued")
        return dict(job, batch_id=batch_id)

    def _run_batch(self, jobs, rows, action, resend=False, *, history, verify_only=False):
        batch = {"id": uuid.uuid4().hex, "created": time.time(), "action": action, "rows": rows}
        path = self.root / "batches" / (batch["id"] + ".json")
        save_json(path, batch)
        for row in rows:
            job = jobs[row["job_id"]]
            already_done = job["phase"] == "done"
            before = job["attempts"]
            self._process(jobs, row["job_id"], resend, history=history, verify_only=verify_only)
            result = job["phase"]
            if already_done:
                result = "skipped_record"
            elif result == "done":
                if job["attempts"] > before:
                    result = "uploaded"
                else:
                    result = "found"
            row.update(result=result, detail=job["detail"], remote=job.get("remote"),
                       submitted=job["attempts"] > before)
            save_json(path, batch)
        return batch["id"]

    def _process(self, jobs, key, resend=False, *, history, verify_only=False):
        job = jobs[key]
        if job["phase"] == "done":
            return

        def mark(phase, detail):
            job.update(phase=phase, detail=detail, updated=time.time())
            self._commit_jobs(jobs, [key])

        def verified(path):
            job["remote"] = path
            mark("done", "手机已有相同成片，已跳过上传" if not job["attempts"] else "已回读手机文件，SHA-256 一致")

        try:
            uid = self.bindings()[job["slot"]]
            if uid != job["uid"]:
                raise ValueError("设备绑定已变化，请核对原手机")
            if not verify_only:
                target = devices().get(uid)
                if not target:
                    raise ValueError("手机离线，请连接原手机后继续")
            match = find_on_phone(uid, job["size"], job["sha256"])
            if match:
                verified(match)
                return
            publication = self._published(self._history(), job)
            if publication:
                mark(job["phase"], "手机暂未找到匹配文件。" + publication_message(publication))
                return
            if verify_only or job["attempts"]:
                ready = time.time() - job["sent"] >= 120
                if verify_only or not (resend and ready and job["phase"] == "missing"):
                    mark("missing" if ready else "verify", "手机暂未找到匹配文件。请检查相册权限后复核")
                    return
            source = Path(job["path"])
            if not source.is_file() or file_digest(source) != job["sha256"]:
                raise ValueError("源文件已移动或内容已更改，请从成片库重新选择")
            job["attempts"] += 1
            job["sent"] = time.time()
            # An interruption from this point on must resume with verification first.
            mark("verify", "已开始提交，等待手机端核验")
            request("uploadFile", devices=target["serial"], data={"filePath": str(source), "fileType": 2})
            for delay in (2, 3, 5, 6, 8, 10, 12, 14, 15):
                time.sleep(delay)
                match = find_on_phone(uid, job["size"], job["sha256"])
                if match:
                    verified(match)
                    return
            mark("verify", "效卫已受理，手机暂未检出成片。请检查 Panda Helper 照片权限后复核")
        except Exception as exc:
            mark("verify" if verify_only or job["attempts"] else "queued", str(exc) or type(exc).__name__)
