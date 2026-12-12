from pathlib import Path

import pytest

from dialogue_tool import phone_distribution as phones
from dialogue_tool.workbench import save_json


@pytest.fixture
def setup(tmp_path, monkeypatch):
    queue = phones.PhoneDistribution(tmp_path)
    save_json(queue.root / "phones.json", {"01": "stable1", "02": "stable2"})
    library = {}
    for media_id in ("a", "b"):
        path = tmp_path / (media_id + ".mp4")
        path.write_bytes(media_id.encode())
        library[media_id] = {"path": str(path), "kind": "post", "available": True}
    online = {"stable1": {"serial": "live1"}, "stable2": {"serial": "live2"}}
    monkeypatch.setattr(phones, "devices", lambda: online)
    monkeypatch.setattr(phones.time, "sleep", lambda _: None)
    return queue, library, online


def test_distribution_validates_plans_before_transfer_and_snapshots_by_digest(setup, monkeypatch):
    queue, library, online = setup
    online.clear()
    plan = {"title": "确认标题", "publish_mode": "draft", "hashtags": ["#话题"]}
    with pytest.raises(ValueError, match="定时"):
        queue.start({"01": "a", "02": "b"}, library, {"a": plan, "b": {"publish_mode": "scheduled"}})
    assert not queue.jobs() and not queue.batches()
    job, = queue.start({"01": "a"}, library, {"a": plan})
    persisted = phones.PhoneDistribution(queue.root.parent).jobs()[job["id"]]
    assert persisted["sha256"] == phones.file_digest(Path(library["a"]["path"]))
    assert persisted["publish_plan"]["title"] == "确认标题"
    assert queue.batches()[0]["rows"][0]["publish_plan"] == persisted["publish_plan"]
    fresh, = queue.start({"01": "a"}, library)
    assert "publish_plan" not in fresh


def test_timeout_then_reopen_verifies_before_resend(setup, monkeypatch):
    queue, lib, online = setup
    online.pop("stable2")
    received = set()
    calls = []

    def send(action, devices, data):
        calls.append((action, devices))
        assert data["fileType"] == 2
        received.add(phones.file_digest(Path(data["filePath"])))
        raise TimeoutError("回执丢失")

    monkeypatch.setattr(phones, "request", send)
    monkeypatch.setattr(phones, "find_on_phone", lambda uid, size, sha: "/DCIM/m.mov" if sha in received else None)
    first, second = queue.start({"01": "a", "02": "b"}, lib)
    assert (first["phase"], second["phase"]) == ("verify", "queued")
    reopened = phones.PhoneDistribution(queue.root.parent)
    assert reopened.resume(first["id"], True)["phase"] == "done"
    assert calls == [("uploadFile", "live1")]
    online["stable2"] = {"serial": "reconnected2"}
    reopened.resume(second["id"])
    assert calls[-1] == ("uploadFile", "reconnected2")


def test_slow_usb_write_verified_in_first_polling_window(setup, monkeypatch):
    queue, lib, _ = setup
    waits, requests = [], []
    monkeypatch.setattr(phones.time, "sleep", waits.append)
    monkeypatch.setattr(phones, "request", lambda action, **kwargs: requests.append(action))
    monkeypatch.setattr(phones, "find_on_phone",
                        lambda *_: "/DCIM/slow.mov" if sum(waits) >= 61 else None)
    job, = queue.start({"01": "a"}, lib)
    assert sum(waits[:-1]) < 61 <= sum(waits) == 75
    assert (job["phase"], job["remote"], job["attempts"]) == ("done", "/DCIM/slow.mov", 1)
    assert requests == ["uploadFile"]


def test_retry_only_after_negative_verification_and_explicit_request(setup, monkeypatch):
    queue, lib, _ = setup
    now = [1000]
    calls = []
    monkeypatch.setattr(phones.time, "time", lambda: now[0])
    monkeypatch.setattr(phones, "request", lambda *args, **kwargs: calls.append(kwargs))
    monkeypatch.setattr(phones, "find_on_phone", lambda *args: None)
    job, = queue.start({"01": "a"}, lib)
    assert queue.resume(job["id"], True)["phase"] == "verify"
    now[0] += 121
    assert queue.resume(job["id"])["phase"] == "missing"
    assert queue.start({"01": "a"}, lib)[0]["attempts"] == 1
    queue.resume(job["id"], True)
    assert len(calls) == 2


def test_reject_entire_invalid_assignment_before_transferring(setup):
    queue, lib, _ = setup
    lib["b"]["trashed"] = True
    with pytest.raises(ValueError):
        queue.start({"01": "a", "02": "b"}, lib)
    assert not queue.jobs()


def test_batch_receipts_keep_exact_pairs_and_per_click_outcomes(setup, monkeypatch):
    queue, lib, _ = setup
    remote = {("stable2", phones.file_digest(Path(lib["a"]["path"])))}
    uploads = []

    def send(action, devices, data):
        uploads.append((devices, Path(data["filePath"]).name))
        remote.add((devices.replace("live", "stable"), phones.file_digest(Path(data["filePath"]))))

    monkeypatch.setattr(phones, "request", send)
    monkeypatch.setattr(phones, "find_on_phone",
                        lambda uid, size, sha: "/DCIM/test.mov" if (uid, sha) in remote else None)
    plan = {"01": ["a", "b"], "02": ["a"]}
    first = queue.start(plan, lib)[0]["batch_id"]
    second = queue.start(plan, lib)[0]["batch_id"]
    receipts = {b["id"]: b["rows"] for b in phones.PhoneDistribution(queue.root.parent).state()["batches"]}
    assert uploads == [("live1", "a.mp4"), ("live1", "b.mp4")]
    assert [(r["slot"], r["file"], r["result"]) for r in receipts[first]] == [
        ("01", "a.mp4", "uploaded"), ("01", "b.mp4", "uploaded"), ("02", "a.mp4", "found")]
    assert all(r["result"] == "skipped_record" and not r["submitted"] for r in receipts[second])


def _save_publication(queue, digest, status="published", *, source=None):
    batch_id = "2" * 32
    save_json(queue.root.parent / "douyin-publish" / "batches" / f"{batch_id}.json", {
        "id": batch_id, "mode": "publish", "status": "finished", "created": 1,
        "rows": [{
            "slot": "01", "uid": "stable1", "filename": "IMG_0777.MOV", "status": status,
            "account": "历史抖音号", "submitted": 2, "updated": 3,
            "media_sha256": digest, "source_sha256": source,
        }],
    })


def test_distribution_rejects_reexport_of_published_video_before_writes(setup, monkeypatch):
    queue, lib, _ = setup
    old = phones.file_digest(Path(lib["a"]["path"]))
    new = phones.file_digest(Path(lib["b"]["path"]))
    origin = "11" * 32
    queue.postprocess_root = queue.root.parent / "postprocessing"
    save_json(queue.postprocess_root / "batches" / "history" / "manifest.json", {
        "jobs": [
            {"outputSha256": old, "sourceSha256": origin},
            {"outputSha256": new, "sourceSha256": origin},
        ],
    })
    _save_publication(queue, old)
    calls = []
    monkeypatch.setattr(phones, "request", lambda *args, **kwargs: calls.append(args))
    with pytest.raises(ValueError, match="01 号手机.*历史抖音号.*已发布"):
        queue.start({"02": "b"}, lib)
    assert not queue.jobs() and not calls


def test_distribution_keeps_readonly_verify_after_publication_but_denies_upload(setup, monkeypatch):
    queue, lib, online = setup
    calls = []
    found = False

    def find(*_args):
        return "/DCIM/100APPLE/IMG_0777.MOV" if found else None

    monkeypatch.setattr(phones, "request", lambda *args, **kwargs: calls.append(args))
    monkeypatch.setattr(phones, "find_on_phone", find)
    second = online.pop("stable2")
    verifying, queued = queue.start({"01": "a", "02": "a"}, lib)
    assert [verifying["phase"], queued["phase"]] == ["verify", "queued"]
    assert calls == [("uploadFile",)]
    _save_publication(queue, verifying["sha256"])
    online["stable2"] = second

    before = queue.jobs()
    with pytest.raises(ValueError, match="历史抖音号"):
        queue.resume(queued["id"])
    with pytest.raises(ValueError, match="历史抖音号"):
        queue.resume(verifying["id"], resend=True)
    assert queue.jobs() == before and calls == [("uploadFile",)]

    checked = queue.resume(verifying["id"])
    assert checked["phase"] == "verify"
    assert "历史抖音号" in checked["detail"]
    found = True
    assert queue.resume(verifying["id"])["phase"] == "done"
    assert calls == [("uploadFile",)]
    assert all(job["publication"]["status"] == "published" for job in queue.state()["jobs"])


def test_distribution_does_not_block_pending_publication(setup, monkeypatch):
    queue, lib, _ = setup
    _save_publication(queue, phones.file_digest(Path(lib["a"]["path"])), "reviewing")
    calls = []
    monkeypatch.setattr(phones, "request", lambda *args, **kwargs: calls.append(args))
    monkeypatch.setattr(phones, "find_on_phone",
                        lambda *args: "/DCIM/100APPLE/IMG_0777.MOV" if calls else None)
    row, = queue.start({"02": "a"}, lib)
    assert row["phase"] == "done"
    assert calls == [("uploadFile",)]


def test_twenty_item_queue_survives_reopen_and_checks_edited_heads(setup, monkeypatch, tmp_path):
    queue, library, online = setup
    entries = []
    for n in range(20):
        media_id = f"clip-{n}"
        path = tmp_path / f"{media_id}.mp4"
        path.write_bytes(media_id.encode())
        library[media_id] = dict(path=str(path), kind="post", available=True)
        entries.append(dict(media_id=media_id, slot="01" if n % 2 == 0 else "02"))
    with pytest.raises(ValueError):
        queue.queue_add([*entries, {"media_id": "missing", "slot": "01"}], library)
    assert not any(queue.queue_state()["slots"].values())
    slots = queue.queue_add(entries, library)["slots"]
    assert [len(rows) for rows in slots.values()] == [10, 10]
    queue = phones.PhoneDistribution(tmp_path)
    assert queue.queue_state()["slots"] == slots
    first, second = slots["01"][:2]
    order = [r["id"] for r in slots["01"]]
    queue.queue_reorder("01", [order[1], order[0], *order[2:]])
    queue.queue_modify(second["id"], {"title": "仅草稿", "publish_mode": "draft"})
    queue.queue_modify(first["id"])
    heads = {"01": second["id"], "02": slots["02"][0]["id"]}
    online.pop("stable2")
    monkeypatch.setattr(phones, "find_on_phone", lambda *args: "/DCIM/verified.mp4")
    monkeypatch.setattr(phones, "request", lambda *a, **k: pytest.fail("unexpected transfer"))
    receipt = queue.queue_dispatch(["01", "02"], library, heads)
    assert [job["phase"] for job in receipt["jobs"]] == ["done", "queued"]
    assert receipt["jobs"][0]["publish_plan"]["title"] == "仅草稿"
    assert [len(rows) for rows in receipt["slots"].values()] == [8, 10]
    with pytest.raises(ValueError, match="队首已变化"):
        queue.queue_dispatch(["01", "02"], library, heads)
    online["stable2"] = {"serial": "reconnected"}
    assert queue.resume(receipt["jobs"][1]["id"])["phase"] == "done"
    assert len(queue.queue_state()["slots"]["02"]) == 9


@pytest.mark.parametrize("status,kept", [("published", False), ("scheduled", False),
                                         ("reviewing", True), ("draft_saved", True)])
def test_queue_prunes_by_global_lineage(setup, status, kept):
    queue, library, _ = setup
    source = "ee" * 32
    for item in library.values():
        item.update(output_sha256=phones.file_digest(Path(item["path"])), source_sha256=source)
    queue.queue_add([{"media_id": "a", "slot": "01"}], library)
    with pytest.raises(ValueError, match="同源"):
        queue.queue_add([{"media_id": "b", "slot": "02"}], library)
    _save_publication(queue, library["b"]["output_sha256"], status, source=source)
    after = queue.queue_state()
    assert bool(after["slots"]["01"]) is kept
    assert bool(after["notices"]) is not kept


def test_queue_receipt_recovers_after_interruption_without_sending_next(setup, monkeypatch):
    queue, library, _ = setup
    slots = queue.queue_add([{"media_id": k, "slot": "01"} for k in library], library)["slots"]
    monkeypatch.setattr(phones, "find_on_phone", lambda *a: "/DCIM/found.mp4")
    monkeypatch.setattr(phones, "request", lambda *a, **k: pytest.fail("unexpected transfer"))
    def interrupted_save(path, value):
        if path.name == "publish-queue.json":
            raise OSError("模拟中断")
        save_json(path, value)
    with monkeypatch.context() as context:
        context.setattr(phones, "save_json", interrupted_save)
        with pytest.raises(OSError, match="模拟中断"):
            queue.queue_dispatch(["01"], library)
    reopened = phones.PhoneDistribution(queue.root.parent)
    assert reopened.queue_state()["slots"]["01"] == slots["01"][1:]
    Path(library["b"]["path"]).write_bytes(b"replacement")
    with pytest.raises(ValueError, match="内容已变化"):
        reopened.queue_dispatch(["01"], library)
    assert len(reopened.batches()) == 1


def test_parallel_delivery_merges_jobs_and_rejects_busy_resume(setup, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    dist, library, _ = setup
    barrier = Barrier(2)
    def find(uid, *_):
        barrier.wait(timeout=5)
        return f"/DCIM/{uid}.mov"
    monkeypatch.setattr(phones, "find_on_phone", find)
    with ThreadPoolExecutor(2) as pool:
        sends = [pool.submit(dist.start, {slot: media}, library) for slot, media in [("01", "a"), ("02", "b")]]
        first, second = [f.result()[0] for f in sends]
    assert {job["id"] for job in (first, second)} == set(dist.jobs())
    assert all(job["phase"] == "done" for job in dist.jobs().values())
    with dist.occupy(["01"], "关注"):
        with pytest.raises(ValueError, match="01 号手机"):
            dist.resume(first["id"], True)
        assert dist.resume(second["id"])["phase"] == "done"
