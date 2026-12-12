"""Interactive, screenshot-driven Xiaowei session. Run from the workbench checkout."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
from pathlib import Path
import sys
import time
from uuid import uuid4
from PIL import Image

sys.path.insert(0, str(Path.cwd()))
from dialogue_tool.douyin_publish import APPS, DouyinPublish
from dialogue_tool.phone_distribution import request, usb_screenshot
from dialogue_tool.settings import settings


def persist(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


class Phone:
    def __init__(self, bridge, folder, slot, uid, quota, mirror=False):
        self.bridge = bridge
        self.slot = slot
        self.path = folder / (slot + ".json")
        self.state = json.loads(self.path.read_text(encoding="utf-8")) if self.path.exists() else {
            "slot": slot, "uid": uid, "quota": quota, "account": "", "confirmed": [], "pending": None
        }
        if self.state["uid"] != uid or self.state["quota"] != quota:
            raise ValueError("续跑的设备绑定和目标人数必须与原记录一致")
        persist(self.path, self.state)
        self.target = None
        self.last = None
        self.account_checked = False
        self.mirror = mirror
        self.needs_image_since = time.time()

    def save_image(self, image):
        image.thumbnail((450, 900))
        path = self.path.parent / f"{self.slot}-{uuid4().hex[:12]}.png"
        image.save(path)
        self.last = str(path)
        return self.last

    def capture(self, target):
        self.last = None
        self.needs_image_since = time.time()
        if self.mirror:
            return {"needs_mirror": self.slot}
        try:
            image = usb_screenshot(self.state["uid"])
            source = "usb"
        except Exception as usb_error:
            try:
                image = self.bridge._capture(target[0])
                source = "xiaowei"
            except Exception as capture_error:
                raise ValueError(f"USB 截图失败（{usb_error}），效卫截图失败（{capture_error}）") from capture_error
        return {"image": self.save_image(image), "source": source}

    def act(self, job):
        op = job["op"]
        s = self.state
        if op == "status":
            return {"account": s["account"], "quota": s["quota"], "confirmed": s["confirmed"], "pending": s["pending"]}
        target = self.bridge._target({"slot": self.slot, "uid": s["uid"]})
        if target != self.target:
            self.target = target
            self.last = None
            self.account_checked = False
        if op == "screen":
            return self.capture(target)
        if op == "mirror":
            path = Path(job["file"])
            if not self.mirror or path.stat().st_mtime < self.needs_image_since:
                raise ValueError("请重新截取当前绑定手机的效卫窗口")
            with Image.open(path) as frame:
                left, top, right, bottom = job["box"]
                if not (0 <= left < right <= frame.width and 0 <= top < bottom <= frame.height):
                    raise ValueError("投屏区域超出截图")
                return {"image": self.save_image(frame.crop((left, top, right, bottom)))}
        if op == "open":
            self.last = None
            self.account_checked = False
            request("startApp", devices=target[0], data={"app": APPS["douyin"]})
        else:
            if not self.last or job.get("image") != self.last:
                raise ValueError("请先读取本台手机的新截图")
            observed = self.last
            if op == "account":
                name = job["name"].strip()
                if not name or (s["account"] and s["account"] != name):
                    raise ValueError("当前账号与本轮记录不符")
                s["account"] = name
                persist(self.path, s)
                self.account_checked = True
                return {"account": name}
            if op in {"confirm", "unapplied"}:
                pending = s["pending"]
                if not self.account_checked or not pending or pending["name"] != job["name"] or observed == pending["before"]:
                    raise ValueError("需要同一账号、待核验观众和操作后的截图")
                records = s["confirmed"] if op == "confirm" else s.setdefault("unapplied", [])
                records.append({**pending, "after": observed})
                s["pending"] = None
                persist(self.path, s)
                return {"confirmed": len(s["confirmed"]), "quota": s["quota"], "receipt": observed}
            if op in {"tap", "follow"}:
                x, y = self.bridge._coordinates(job["x"], job["y"])
                if op == "follow":
                    name = job["name"].strip()
                    if (not self.account_checked or not name or s["pending"] or len(s["confirmed"]) >= s["quota"]
                            or any(r["name"] == name for r in s["confirmed"])):
                        raise ValueError("请核对账号、观众、待核验记录及剩余人数")
                    s["pending"] = {"name": name, "before": observed}
                    persist(self.path, s)
                self.last = None
                request("pointerEvent", devices=target[0], data={"type": "10", "x": str(x), "y": str(y)})
            elif op == "text":
                self.last = None
                request("inputText", devices=target[0], data={"content": job["text"]})
            else:
                raise ValueError("未知操作")
        time.sleep(1.2)
        return self.capture(target)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--slots", nargs="+", choices=["01", "02"], required=True)
    parser.add_argument("--count", type=int, required=True, help="每台新增人数")
    parser.add_argument("--resume", type=Path, help="上次输出的任务目录")
    parser.add_argument("--mirror-slot", choices=["01", "02"], help="该机使用效卫窗口截图")
    args = parser.parse_args()
    if args.count < 1 or len(set(args.slots)) != len(args.slots):
        parser.error("需要正整数目标及互不重复的设备")
    bridge = DouyinPublish(settings()["data"])
    folder = args.resume or (bridge.root.parent / "douyin-live-follow" /
                             (datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid4().hex[:6]))
    folder = folder.resolve()
    if args.resume and not all((folder / (slot + ".json")).is_file() for slot in args.slots):
        parser.error("原任务缺少所选手机的记录")
    folder.mkdir(parents=True, exist_ok=True)
    with bridge.distribution.occupy(args.slots, "直播间关注"), ThreadPoolExecutor(len(args.slots)) as pool:
        bindings = bridge.distribution.bindings()
        phones = {slot: Phone(bridge, folder, slot, bindings[slot], args.count, slot == args.mirror_slot)
                  for slot in args.slots}
        print(json.dumps({"run": str(folder), "slots": args.slots}), flush=True)

        def run(job):
            slot = job["slot"]
            try:
                return {"slot": slot, **phones[slot].act(job)}
            except Exception as exc:
                phones[slot].last = None
                return {"slot": slot, "error": str(exc)}

        for line in sys.stdin:
            if line.strip() == "end":
                break
            try:
                jobs = json.loads(line)
                slots = [j["slot"] for j in jobs]
                if len(set(slots)) != len(slots) or not set(slots) <= phones.keys():
                    raise ValueError("每次每台手机只执行一个动作")
                result = list(pool.map(run, jobs))
            except Exception as exc:
                result = {"error": str(exc)}
            print(json.dumps(result), flush=True)


if __name__ == "__main__":
    main()
