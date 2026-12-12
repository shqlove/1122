"""User-attested recovery of uncertain public posts. No gestures or submissions."""
import base64
import hashlib
import io
import json
import re
import time
import uuid
from contextlib import contextmanager

from .phone_distribution import usb_screenshot


def _revision(row):
    return hashlib.sha256(json.dumps(row, sort_keys=True).encode()).hexdigest()


def _pending(batch):
    if batch["mode"] != "publish" or batch["status"] not in ("finished", "interrupted"):
        return
    for row in batch["rows"]:
        plan = row.get("publish_plan") or {}
        if (row["status"] in ("submission_unknown", "reviewing") and row.get("submitted")
                and plan.get("publish_mode", "public") == "public" and row.get("account")
                and row.get("uid") and re.fullmatch("[0-9a-fA-F]{64}", row.get("media_sha256") or "")):
            yield row


class PublicationReview:
    def pending_reviews(self):
        return [{"batch_id": batch["id"], "revision": _revision(row), "slot": row["slot"],
                 "account": row["account"], "submitted": row["submitted"], "detail": row.get("detail"),
                 "title": (row.get("publish_plan") or {}).get("title") or row.get("source") or row.get("filename"),
                 "has_cover": bool(row.get("has_cover_preview"))}
                for batch in sorted(self._batches(), key=lambda b: b["created"], reverse=True)
                for row in _pending(batch)]

    @contextmanager
    def _review_row(self, batch_id, slot, revision):
        with self._mutex:
            self._acquire()
            try:
                self._lease.enter_context(self.distribution.occupy([slot], "发布结果复核"))
                batch = self._load(batch_id)
                rows = [r for r in _pending(batch) if r["slot"] == slot]
                if len(rows) != 1 or _revision(rows[0]) != revision:
                    raise ValueError("原提交记录已变化，请刷新后重新核验")
                row = rows[0]
                target = self._target(row)
                yield batch, row, target
            finally:
                self._release()

    def review_capture(self, batch_id, slot, revision, previous=None):
        from .douyin_publish import _screen_asleep
        with self._review_row(batch_id, slot, revision) as (_, row, target):
            proof = self._review_proofs.get(slot)
            if previous is not None:
                self._verify_proof(proof, batch_id, revision, target, previous, 1)
            try:
                image = usb_screenshot(row["uid"])
            except Exception:
                image = self._capture(target[0])
            if min(image.size) < 100 or _screen_asleep(image) or self._target(row) != target:
                raise ValueError("画面不可用或设备已重连，请解锁并重新核对")
            image.thumbnail((640, 1160))
            buf = io.BytesIO()
            image.save(buf, "JPEG", quality=90)
            data = buf.getvalue()
            if previous is None:
                proof = dict(batch_id=batch_id, revision=revision, target=target, start=time.monotonic(), images=[])
            if data in proof["images"]:
                raise ValueError("两次画面相同，请先打开对应作品详情")
            proof["images"].append(data)
            proof["token"] = uuid.uuid4().hex
            self._review_proofs[slot] = proof
            return {"token": proof["token"], "url": "data:image/jpeg;base64," + base64.b64encode(data).decode()}

    @staticmethod
    def _verify_proof(proof, batch_id, revision, target, token, count):
        if (not proof or proof["batch_id"] != batch_id or proof["revision"] != revision
                or proof["target"] != target or proof["token"] != token or len(proof["images"]) != count
                or time.monotonic() - proof["start"] > 300):
            raise ValueError("核验画面已过期或手机已重连，请重新核对")

    def review_confirm(self, batch_id, slot, revision, token, confirmed):
        if confirmed is not True:
            raise ValueError("请先核实原账号与对应作品确已发布")
        with self._review_row(batch_id, slot, revision) as (batch, row, target):
            proof = self._review_proofs.get(slot)
            self._verify_proof(proof, batch_id, revision, target, token, 2)
            names = []
            for kind, data in zip(("account", "work"), proof["images"]):
                path = self._path(batch_id).with_name(f"{batch_id}-slot{slot}-{token}-{kind}.jpg")
                path.write_bytes(data)
                names.append(path.name)
            row["manual_review"] = dict(previous_status=row["status"], previous_detail=row.get("detail"),
                                        previous_updated=row.get("updated"), evidence=names, verified_at=time.time())
            row.update(status="published", step="complete", updated=time.time(),
                       detail="本人已对照原账号与作品详情确认发布。未重新提交。")
            self._save(batch)
            self._review_proofs.pop(slot, None)
            return True
