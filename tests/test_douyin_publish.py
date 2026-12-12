from pathlib import Path
import threading
import time
from types import SimpleNamespace

import pytest
from PIL import Image, ImageDraw

from dialogue_tool import douyin_publish as publishing
from dialogue_tool import phone_distribution
from dialogue_tool.workbench import read_json, save_json


SLOT = "01"
ACCOUNT = "测试账号 test-01"
VIDEO = "IMG_0017.MOV"
MEDIA = {"filename": "IMG_0017.MOV", "size": 100, "media_sha256": "ab" * 32}
TARGET = (77, 94)
ALBUM_NAME = "tempVideo_12CD5758-63F1-48C7-95F3-7E68540E4BAE.MOV"
TRASH = (90, 94)
DELETE_VIDEO = (50, 84)


@pytest.fixture
def session(tmp_path, monkeypatch):
    def unavailable(uid, **options):
        raise OSError("simulated USB disconnect")
    monkeypatch.setattr(publishing, "usb_screenshot", unavailable)
    publisher = publishing.DouyinPublish(tmp_path, postprocess_root=tmp_path / "post")
    save_json(publisher.distribution.root / "phones.json", {"01": "stable-01", "02": "stable-02"})
    monkeypatch.setattr(publishing, "devices", lambda **options: {
        "stable-01": {"serial": "live-01", "connectTime": 1},
        "stable-02": {"serial": "live-02", "connectTime": 1},
    })
    monkeypatch.setattr(publishing, "_read_video", lambda _uid, _filename: dict(MEDIA))
    monkeypatch.setattr(publishing, "_usb_position", lambda *args, **kwargs: {"total_videos": 6, "reverse_index": 2})
    monkeypatch.setattr(publishing, "desktop_directory", lambda: tmp_path)
    fake = SimpleNamespace(cover="#986da1", info_name="IMG_0017.MOV", taps=[], texts=[], before_tap=None, scene="publish")

    def request(action, devices, data, **options):
        assert devices in {"live-01", "live-02"}
        if action == "screenFile":
            image = Image.new("RGB", (200, 450), "white")
            draw = ImageDraw.Draw(image)
            if fake.scene in {"publish", "share", "share_red", "share_other"}:
                draw.rectangle((38, 40, 160, 130), fill=fake.cover)
                if fake.scene == "publish":
                    draw.rounded_rectangle((102, 412, 196, 439), radius=8, fill="#ff2852")
                else:
                    if fake.scene == "share_other":
                        # Two equal patches replace the gray cover without changing its mean.
                        draw.rectangle((46, 50, 95, 119), fill="#404040")
                        draw.rectangle((96, 50, 145, 119), fill="#c0c0c0")
                    top = image.crop((0, 0, image.width, 230))
                    image.paste(top.point(lambda p: round(p * .65)), (0, 0))
                    draw.rectangle((0, 230, 200, 449), fill="#dddddd")
                    draw.rectangle((40, 359, 60, 380), fill="red" if fake.scene == "share_red" else "white")
            elif fake.scene == "info":
                draw.rectangle((20, 80, 180, 210), fill=fake.cover)
                draw.rectangle((1, 230, 199, 425), fill="#444444")
                draw.text((12, 260), fake.info_name, fill="white")
            elif fake.scene == "fullscreen":
                draw.rectangle((20, 80, 180, 310), fill=fake.cover)
            elif fake.scene == "deletion":
                draw.rectangle((8, 300, 192, 419), fill="#d6d6d6")
                draw.rectangle((90, 376, 110, 381), fill="#e02029")
            elif fake.scene == "deletion_right":
                draw.rectangle((79, 350, 196, 425), fill="#d6d6d6")
                draw.rectangle((123, 404, 151, 413), fill="#e02029")
            image.save(Path(data["savePath"]) / "capture.png")
        elif action == "pointerEvent":
            fake.taps.append(data)
            if fake.before_tap:
                fake.before_tap()
        elif action == "inputText":
            fake.texts.append(data["content"])

    monkeypatch.setattr(publishing, "request", request)
    return publisher, fake


def _observation(publisher, batch_id):
    return publisher.screen(batch_id, SLOT)["observation_id"]


def _record(publisher, batch_id, status):
    return publisher.record(batch_id, SLOT, status, "核对通过", ACCOUNT, VIDEO,
                            MEDIA["media_sha256"], _observation(publisher, batch_id))


def _prepare(publisher, album_name=MEDIA["filename"]):
    batch_id = publisher.begin([SLOT])["id"]
    publisher.verify_media(batch_id, SLOT, album_name)
    _record(publisher, batch_id, "ready")
    publisher.end(batch_id)
    return batch_id


def _submit(publisher, batch_id, observation):
    return publisher.submit(batch_id, SLOT, observation, *TARGET, ACCOUNT, VIDEO, MEDIA["media_sha256"])


def _distribution_receipt(publisher, batch_id, created, *assignments):
    rows = [{"slot": slot, "job_id": job_id} for slot, job_id in assignments]
    save_json(publisher.distribution.root / "batches" / f"{batch_id}.json",
              {"id": batch_id, "action": "分发", "created": created, "rows": rows})


@pytest.mark.parametrize(("output", "diagnosis"), [
    ("missing", "未返回截图文件"), ("corrupt", "无法解码"),
    ("black", "接近纯色"), ("tiny", "尺寸过小"), ("rejected", "截图请求失败"),
])
def test_desktop_preflight_finishes_before_worker_on_bad_capture(session, monkeypatch, output, diagnosis):
    from dialogue_tool import desktop, settings

    publisher, _ = session
    save_json(publisher.distribution.queue, {"job": {
        "uid": "stable-01", "file": "chosen.mp4", "phase": "done",
        "remote": f"/DCIM/{VIDEO}", "sha256": MEDIA["media_sha256"],
    }})
    _distribution_receipt(publisher, "latest", 1, (SLOT, "job"))
    calls = []

    def capture(action, devices, data):
        calls.append((action, devices))
        path = Path(data["savePath"]) / "01.png"
        if output == "corrupt":
            path.write_bytes(b"incomplete PNG")
        elif output == "black":
            Image.new("RGB", (180, 360)).save(path)
        elif output == "tiny":
            Image.new("RGB", (1, 1)).save(path)
        elif output == "rejected":
            raise ValueError("连接已断开")

    monkeypatch.setattr(publishing, "request", capture)
    monkeypatch.setattr(publishing, "CAPTURE_FILE_TIMEOUT", .03)
    monkeypatch.setattr(settings, "resolve_codex", lambda *_: "test-codex")
    monkeypatch.setattr(desktop.threading, "Thread", lambda **_: pytest.fail("unexpected worker"))
    api = object.__new__(desktop.DesktopAPI)
    api._douyin, api._service = publisher, SimpleNamespace(config={})
    batch = api.douyin_publish_start()

    assert calls == [("screenFile", "live-01")]
    assert batch["status"] == "finished"
    failed, unassigned = batch["rows"]
    assert failed["status"] == "blocked" and diagnosis in failed["detail"]
    if output in {"missing", "corrupt", "rejected"}:
        assert "USB 截图失败" in failed["detail"] and "效卫备用截图失败" in failed["detail"]
    assert failed["target"]["filename"] == VIDEO
    assert unassigned["status"] == "blocked" and "未给这台手机指定" in unassigned["detail"]
    assert publisher.state()["batch"] == batch
    assert not publisher.state()["busy"]


def test_preflight_only_dispatches_phone_with_readable_frame(session, monkeypatch):
    from dialogue_tool import douyin_agent

    publisher, _ = session
    capture = publishing.request
    requests = []

    def request(action, devices, data):
        requests.append((action, devices))
        if devices == "live-02":
            return capture(action, devices, data)
        raise OSError("disconnected")

    monkeypatch.setattr(publishing, "request", request)
    # 01 disappears between list and capture. 02 still has a usable frame.
    online = publishing.devices()
    listings = iter([online])
    monkeypatch.setattr(publishing, "devices", lambda: next(listings, {"stable-02": online["stable-02"]}))
    batch = publisher.begin(["01", "02"])
    failed, healthy = batch["rows"]
    assert failed["status"] == "blocked" and "手机离线" in failed["detail"]
    assert healthy["status"] == "running"
    assert requests == [("screenFile", "live-02")]
    assert not publisher._observations
    dispatched = []
    monkeypatch.setattr(douyin_agent, "_run_phone", lambda _p, _b, row, *_: dispatched.append(row["slot"]))
    douyin_agent.run_batch(publisher, batch, "test-codex",
                           client_factory=lambda *_: SimpleNamespace(close=lambda: None))
    assert dispatched == ["02"]


def test_preflight_waits_for_png_to_finish_without_second_request(session, monkeypatch):
    publisher, _ = session
    paths = []

    def request(action, devices, data):
        assert (action, devices) == ("screenFile", "live-01")
        path = Path(data["savePath"]) / "01.png"
        path.write_bytes(b"\x89PNG")
        paths.append(path)

    def finish_write(_delay):
        image = Image.new("RGB", (180, 360), "black")
        ImageDraw.Draw(image).rectangle((5, 5, 20, 10), fill="white")
        image.save(paths[0])

    monkeypatch.setattr(publishing, "request", request)
    monkeypatch.setattr(publishing.time, "sleep", finish_write)
    batch = publisher.begin([SLOT])
    try:
        assert len(paths) == 1
        assert batch["rows"][0]["status"] == "running"
    finally:
        publisher.end(batch["id"])


def test_preflight_skips_offline_and_published_targets(session, monkeypatch):
    publisher, _ = session
    online = publishing.devices()
    monkeypatch.setattr(publishing, "devices", lambda: {"stable-02": online["stable-02"]})
    monkeypatch.setattr(publishing, "request", lambda *a, **kw: pytest.fail("unexpected capture"))
    _seed_other_publication(publisher, "published")
    save_json(publisher.distribution.queue, {"job": {
        "uid": "stable-02", "file": "chosen.mp4", "phase": "done",
        "remote": f"/DCIM/{VIDEO}", "sha256": MEDIA["media_sha256"],
    }})
    _distribution_receipt(publisher, "latest", 1, ("02", "job"))
    batch = publisher.begin(["01", "02"])
    offline, published = batch["rows"]
    assert offline["status"] == "blocked" and "手机离线" in offline["detail"]
    assert published["status"] == "already_published"
    assert batch["status"] == "finished"


@pytest.mark.parametrize("channel, expected", [
    ("优云智算H3", True), ("即梦", True), ("万相3.0", True), ("万相3x0", False),
])
def test_generated_channel_prefix(channel, expected):
    assert publishing.DouyinPublish._is_generated(f"第01组_{channel}_测试_最终.mp4") is expected


def _assigned_plan(publisher, plan=None, **extra):
    job = dict(uid="stable-01", phase="done", file="改名成片.mp4", remote=f"/DCIM/{VIDEO}",
               sha256=MEDIA["media_sha256"], source_sha256="cd" * 32, **extra)
    if plan is not None:
        job["publish_plan"] = plan
    save_json(publisher.distribution.queue, {"assigned": job})
    _distribution_receipt(publisher, "latest", 1, (SLOT, "assigned"))


def test_fast_prepare_attaches_both_frames_to_initial_turn(session, qc_media, monkeypatch):
    import base64
    import io
    from queue import Queue
    from dialogue_tool import douyin_agent

    publisher, fake = session
    api, local, _ = qc_media
    path = Path(local["path"])
    digest = publishing.file_digest(path)
    _assigned_plan(publisher, model="wan3.0-video", path=str(path))
    jobs = publisher.distribution.jobs()
    jobs["assigned"]["sha256"] = digest
    save_json(publisher.distribution.queue, jobs)
    usb = []
    def read(uid, filename):
        usb.append((uid, filename))
        return dict(MEDIA, media_sha256=digest, size=path.stat().st_size)
    monkeypatch.setattr(publishing, "_read_video", read)
    monkeypatch.setattr(publishing, "settings", lambda: api._service.config)

    class Client:
        def __init__(self):
            self.events = Queue()
            self.events.put({"method": "turn/completed", "params": {"turn": {"id": "turn"}}})

        def request(self, method, params):
            if method == "thread/start":
                return {"thread": {"id": "thread"}}
            assert method == "turn/start"
            inputs = params["input"]
            assert '"duration_seconds": 6.0' in inputs[0]["text"] and 'phone_open(app="douyin")' in inputs[0]["text"]
            assert [i["text"] for i in inputs[1:] if i["type"] == "text"] == ["参考帧 0 秒", "参考帧 4 秒"]
            frames = [i["url"] for i in inputs if i["type"] == "image"]
            assert len(set(frames)) == 2
            for frame in frames:
                with Image.open(io.BytesIO(base64.b64decode(frame.split(",", 1)[1]))) as image:
                    assert image.format == "JPEG" and image.width == 320
            return {"turn": {"id": "turn"}}

    batch = publisher.begin([SLOT])
    try:
        row, = batch["rows"]
        assert row["status"] == "running" and row["generated"] and row["source_sha256"] == "cd" * 32
        assert row["filename"] == VIDEO and row["media_sha256"] == digest and "album_filename" not in row
        douyin_agent._run_phone(publisher, batch, row, Client(), "mock")
        assert usb == [("stable-01", VIDEO)] and not fake.taps
        publisher.record(batch["id"], SLOT, "ready", "选片唯一", ACCOUNT, VIDEO, digest, _observation(publisher, batch["id"]))
        for kind in ("cover", "prepared"):
            with Image.open(publisher.preview_path(batch["id"], SLOT, kind)) as preview:
                assert preview.format == "JPEG" and preview.width <= 320
    finally:
        publisher.end(batch["id"])


def _final_page(publisher, plan):
    _assigned_plan(publisher, plan)
    batch_id = _prepare(publisher)
    publisher.confirm(batch_id)
    publisher.resume_prepared(batch_id, SLOT, _observation(publisher, batch_id))
    for _ in range(2):
        publisher.gesture(batch_id, SLOT, _observation(publisher, batch_id), "tap", *TARGET)
    return batch_id


def test_failed_usb_preverification_requires_matching_fallback_read(session, monkeypatch):
    publisher, _ = session
    _assigned_plan(publisher)
    monkeypatch.setattr(publishing, "_read_video", lambda *_: dict(MEDIA, media_sha256="ee"*32))
    batch = publisher.begin([SLOT])
    try:
        row, = batch["rows"]
        assert row["status"] == "running" and not row.get("usb_preverified") and not row.get("media_sha256")
        with pytest.raises(ValueError):
            _record(publisher, batch["id"], "ready")
        with pytest.raises(ValueError, match="不匹配最近分发"):
            publisher.verify_media(batch["id"], SLOT, VIDEO)
        monkeypatch.setattr(publishing, "_read_video", lambda *_: dict(MEDIA))
        publisher.verify_media(batch["id"], SLOT, VIDEO)
        _record(publisher, batch["id"], "ready")
    finally:
        publisher.end(batch["id"])


@pytest.mark.parametrize("meta", [{"model":"wan3.0-video"}, {"model":"MiniMax-H3"}, {"provider":"dreamina"},
                                  {"scene_sheet_id":"sheet"}])
def test_renamed_manual_media_recognized_by_manifest_digest(session, meta):
    publisher, _ = session
    path = publisher.distribution.postprocess_root / "batches" / "external" / "manifest.json"
    save_json(path, {"jobs":[{"output":"renamed.mp4", "source":"raw.mp4",
                              "outputSha256":MEDIA["media_sha256"], "workbench":meta}]})
    assert publisher._source(MEDIA) == {"generated": True, "source":"renamed.mp4"}
    assert publisher._source(dict(MEDIA, media_sha256="ee"*32))["generated"] is False


@pytest.mark.parametrize(("mode", "outcome"), [("public", "published"), ("draft", "draft_saved"), ("scheduled", "scheduled")])
def test_confirmed_plan_input_and_mode_specific_result(session, mode, outcome, monkeypatch):
    from datetime import datetime, timedelta
    publisher, fake = session
    monkeypatch.setattr(publishing.time, "sleep", lambda _: None)
    plan = dict(title="标题", caption="一"*45 + "尾", hashtags=["#话题"], publish_mode=mode,
                schedule_at=(datetime.now() + timedelta(days=1)).strftime("%Y-%m-%d %H:%M") if mode == "scheduled" else "")
    batch_id = _final_page(publisher, plan)
    try:
        def arm(observed):
            return publisher.record(batch_id, SLOT, "armed", "已读回", ACCOUNT, VIDEO, MEDIA["media_sha256"],
                                    _observation(publisher, batch_id), observed_plan=observed)
        with pytest.raises(ValueError, match="全部文案"):
            arm(plan)
        observation = _observation(publisher, batch_id)
        for invalid in ("", "无关", "一"*46, "标\n题"):
            with pytest.raises(ValueError):
                publisher.input_text(batch_id, SLOT, observation, invalid, 10, 25)
        with pytest.raises(ValueError, match="提交区域"):
            publisher.input_text(batch_id, SLOT, observation, "标题", *TARGET)
        for chunk in ("标题", "一"*45, "尾", "#话题"):
            before = _observation(publisher, batch_id)
            assert publisher.input_text(batch_id, SLOT, before, chunk, 10, 25) == {"typed": chunk}
            with pytest.raises(ValueError, match="过期"):
                publisher.text_echo(batch_id, SLOT, before, True)
            publisher.text_echo(batch_id, SLOT, _observation(publisher, batch_id), True)
        assert fake.texts == ["标题", "一"*45, "尾", "#话题"]
        with pytest.raises(ValueError, match="回显"):
            arm(dict(plan, caption="另一文案"))
        arm(plan)
        coords = (23, 94) if mode == "draft" else TARGET
        incorrect = TARGET if mode == "draft" else (23, 94)
        with pytest.raises(ValueError, match="区域"):
            publisher.submit(batch_id, SLOT, _observation(publisher, batch_id), *incorrect, ACCOUNT, VIDEO, MEDIA["media_sha256"])
        publisher.submit(batch_id, SLOT, _observation(publisher, batch_id), *coords, ACCOUNT, VIDEO, MEDIA["media_sha256"])
        assert float(fake.taps[-1]["x"]) == coords[0]
        with pytest.raises(ValueError, match="方式不符"):
            _record(publisher, batch_id, "published" if mode != "public" else "draft_saved")
        _record(publisher, batch_id, outcome)
    finally:
        publisher.end(batch_id)
    history = publisher.distribution._history()
    match = history.find("ef"*32, "cd"*32, published_only=True)
    if mode == "draft":
        assert match is None and history.find(MEDIA["media_sha256"]) is None
        assert publisher.begin([SLOT])["rows"][0]["status"] == "running"
        publisher.end(publisher._active_id)
    else:
        assert match["status"] == outcome


def test_share_menu_draft_checks_dimmed_cover_target_and_current_panel(session):
    publisher, fake = session
    fake.cover = "#808080"
    batch = _final_page(publisher, {"publish_mode": "draft"})
    plan = publisher._load(batch)["rows"][0]["publish_plan"]
    try:
        with pytest.raises(ValueError, match="已核对"):
            publisher.gesture(batch, SLOT, _observation(publisher, batch), "open_share", 8, 94)
        publisher.record(batch, SLOT, "armed", "已核对主发布页", ACCOUNT, VIDEO, MEDIA["media_sha256"],
                         _observation(publisher, batch), observed_plan=plan)
        publisher.gesture(batch, SLOT, _observation(publisher, batch), "open_share", 8, 94)

        def submit(observation, x=25, y=82):
            return publisher.submit(batch, SLOT, observation, x, y, ACCOUNT, VIDEO, MEDIA["media_sha256"])

        with pytest.raises(ValueError, match="分享面板"):
            submit(_observation(publisher, batch))
        fake.scene = "share"
        with pytest.raises(ValueError, match="存草稿"):
            submit(_observation(publisher, batch), 8, 94)
        fake.scene = "share_red"
        with pytest.raises(ValueError, match="存草稿"):
            submit(_observation(publisher, batch))
        fake.scene = "share_other"
        with pytest.raises(ValueError, match="截图不同"):
            submit(_observation(publisher, batch))
        fake.scene = "share"
        observed = _observation(publisher, batch)
        fake.scene = "share_other"
        with pytest.raises(ValueError, match="已变化"):
            submit(observed)
        fake.scene = "publish"
        with pytest.raises(ValueError, match="已变化"):
            submit(observed)
        assert len(fake.taps) == 3
        fake.scene = "share"
        assert submit(_observation(publisher, batch))["status"] == "submission_unknown"
        with pytest.raises(ValueError, match="尚未提交"):
            submit(_observation(publisher, batch))
        assert len(fake.taps) == 4 and fake.taps[-1] == {"type": "10", "x": "25.0", "y": "82.0"}
    finally:
        publisher.end(batch)


def test_late_text_echo_confirms_without_a_second_paste(session, monkeypatch):
    publisher, fake = session
    title = "中文标题"
    batch = _final_page(publisher, {"title": title})
    plan = publisher._load(batch)["rows"][0]["publish_plan"]
    waits = []
    monkeypatch.setattr(publishing.time, "sleep", lambda delay: waits.append((delay, list(fake.texts))))
    try:
        publisher.input_text(batch, SLOT, _observation(publisher, batch), title, 12, 32)
        assert waits == [(.5, []), (1.0, [title])]
        before = _observation(publisher, batch)
        publisher.text_echo(batch, SLOT, before, False)
        with pytest.raises(ValueError, match="过期"):
            publisher.text_echo(batch, SLOT, before, True)
        fresh = _observation(publisher, batch)
        with pytest.raises(ValueError, match="没有待截图"):
            publisher.text_echo(batch, SLOT, fresh, False)
        publisher.text_echo(batch, SLOT, fresh, True)
        with pytest.raises(ValueError, match="没有待截图"):
            publisher.text_echo(batch, SLOT, _observation(publisher, batch), True)
        publisher.record(batch, SLOT, "armed", "已回显", ACCOUNT, VIDEO, MEDIA["media_sha256"],
                         _observation(publisher, batch), observed_plan=plan)
        assert fake.texts == [title]
    finally:
        publisher.end(batch)


def test_text_requires_final_page_and_two_failed_echoes_stop_submission(session, monkeypatch):
    publisher, fake = session
    monkeypatch.setattr(publishing.time, "sleep", lambda _: None)
    _assigned_plan(publisher, {"title": "原文"})
    batch = publisher.begin([SLOT])["id"]
    with pytest.raises(ValueError, match="最终发布页"):
        publisher.input_text(batch, SLOT, _observation(publisher, batch), "原文", 12, 32)
    publisher.end(batch)
    batch = _final_page(publisher, {"title": "原文"})
    try:
        for _ in range(2):
            publisher.input_text(batch, SLOT, _observation(publisher, batch), "原文", 12, 32)
            result = publisher.text_echo(batch, SLOT, _observation(publisher, batch), False)
        assert result["status"] == "blocked" and "苹果自带输入法" in result["detail"]
        with pytest.raises(ValueError):
            _submit(publisher, batch, "")
        assert len(fake.taps) == 4
    finally:
        publisher.end(batch)


def test_identical_title_and_caption_each_require_confirmed_input(session, monkeypatch):
    publisher, _ = session
    monkeypatch.setattr(publishing.time, "sleep", lambda _: None)
    batch = _final_page(publisher, {"title": "同文", "caption": "同文"})
    try:
        plan = publisher._load(batch)["rows"][0]["publish_plan"]
        for index in range(2):
            publisher.input_text(batch, SLOT, _observation(publisher, batch), "同文", 12, 30)
            publisher.text_echo(batch, SLOT, _observation(publisher, batch), True)
            if index == 0:
                with pytest.raises(ValueError, match="全部文案"):
                    publisher.record(batch, SLOT, "armed", "相同字段", ACCOUNT, VIDEO, MEDIA["media_sha256"],
                                     _observation(publisher, batch), observed_plan=plan)
        publisher.record(batch, SLOT, "armed", "均已回显", ACCOUNT, VIDEO, MEDIA["media_sha256"],
                         _observation(publisher, batch), observed_plan=plan)
    finally:
        publisher.end(batch)


def test_wan_source_fallback_and_assigned_album_import(session, tmp_path, monkeypatch):
    publisher, _ = session
    path = tmp_path / "最终视频" / "批次" / "第01组_万相3.0_测试_最终.mp4"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"wan test video")
    media = dict(filename=VIDEO, size=path.stat().st_size, media_sha256=publishing.file_digest(path))
    expected = {"source": path.name, "generated": True}

    # No distribution receipt yet: locate the local export by size and hash.
    assert publisher._video_sources()[media["size"]] == [path]
    assert publisher._source(media) == expected
    assert not publisher._source(dict(media, media_sha256="00" * 32))["generated"]

    def read_video(uid, filename):
        assert uid == "stable-01"
        if filename == ALBUM_NAME:
            raise publishing._UnknownVideoName(filename)
        assert filename == VIDEO
        return dict(media)

    monkeypatch.setattr(publishing, "_read_video", read_video)
    monkeypatch.setattr(publishing, "settings", lambda: {})
    monkeypatch.setattr(publisher, "_media_previews", lambda *_: (15, [{"filename": VIDEO}]))
    save_json(publisher.distribution.queue, {"wan": {
        "uid": "stable-01", "phase": "done", "file": path.name, "path": str(path),
        "remote": f"/DCIM/{VIDEO}", "sha256": media["media_sha256"],
    }})
    _distribution_receipt(publisher, "latest", 1, (SLOT, "wan"))
    batch = publisher.begin([SLOT])["id"]
    try:
        direct = publisher.verify_media(batch, SLOT, VIDEO)
        offered = publisher.verify_media(batch, SLOT, ALBUM_NAME)
        assert offered["needs_visual_match"]
        candidate, = offered["candidates"]
        confirmed = publisher.verify_media(batch, SLOT, ALBUM_NAME, candidate["filename"])
        for item in (direct, candidate, confirmed):
            assert item["source"] == path.name and item["generated"] is True
            assert item["media_sha256"] == media["media_sha256"]
    finally:
        publisher.end(batch)


@pytest.mark.parametrize("legacy", [False, True])
def test_precheck_pins_most_recent_distribution_to_exact_phone_file(session, monkeypatch, legacy):
    publisher, _ = session
    save_json(publisher.distribution.queue, {
        "old": {"uid": "stable-02", "file": "previous.mp4", "phase": "done", "remote": "/DCIM/IMG_0001.MOV",
                "sha256": "ef" * 32},
        "new": {"uid": "stable-01", "file": "chosen.mp4", "phase": "done", "remote": f"/DCIM/{VIDEO}",
                "sha256": MEDIA["media_sha256"]},
    })
    _distribution_receipt(publisher, "first", 1, ("01", "new"))
    _distribution_receipt(publisher, "second", 2, ("02", "old"))
    first, second = publisher.state()["phones"]
    assert [(p["target_status"], p["target_file"], p["has_target"]) for p in (first, second)] == [
        ("ready", "chosen.mp4", True), ("ready", "previous.mp4", True)]
    batch = publisher.begin(["01", "02"])
    assert [r["distribution_batch_id"] for r in batch["rows"]] == ["first", "second"]
    assert batch["rows"][0]["target"]["filename"] == VIDEO
    assert batch["rows"][1]["target"]["filename"] == "IMG_0001.MOV"
    monkeypatch.setattr(publishing, "_read_video", lambda _uid, filename: dict(MEDIA, filename=filename))
    try:
        with pytest.raises(ValueError, match="不匹配最近分发"):
            publisher.verify_media(batch["id"], SLOT, "IMG_0001.MOV")
        assert publisher.verify_media(batch["id"], SLOT, VIDEO)["media_sha256"] == MEDIA["media_sha256"]
        _record(publisher, batch["id"], "ready")
    finally:
        publisher.end(batch["id"])

    if legacy:
        saved = publisher._load(batch["id"])
        saved["distribution_batch_id"] = "first"
        for row in saved["rows"]:
            del row["distribution_batch_id"]
        publisher._save(saved)
    _distribution_receipt(publisher, "second-again", 3, ("02", "old"))
    try:
        assert publisher.confirm(batch["id"])["slots"] == ["01"]
    finally:
        publisher.end(batch["id"])


def test_confirm_rejects_new_distribution_on_ready_slot(session):
    publisher, _ = session
    _assigned_plan(publisher)
    batch_id = _prepare(publisher)
    _distribution_receipt(publisher, "replacement", 2, (SLOT, "assigned"))
    with pytest.raises(ValueError, match="01 号手机分发清单已更新"):
        publisher.confirm(batch_id)


@pytest.mark.parametrize("found", [True, False])
def test_begin_rechecks_pending_usb_without_upload(session, monkeypatch, found):
    publisher, _ = session
    _assigned_plan(publisher, size=MEDIA["size"], attempts=0, sent=0, slot=SLOT, path="chosen.mp4")
    jobs = publisher.distribution.jobs()
    jobs["assigned"].update(phase="verify", queue_entry_id="entry")
    del jobs["assigned"]["remote"]
    save_json(publisher.distribution.queue, jobs)
    checks = []

    def find(uid, size, digest):
        checks.append((uid, size, digest))
        return f"/DCIM/{VIDEO}" if found else None

    monkeypatch.setattr(phone_distribution, "find_on_phone", find)
    monkeypatch.setattr(phone_distribution, "request", lambda *a, **kw: pytest.fail("unexpected phone request"))
    first, second = publisher.state()["phones"]
    assert (first["target_status"], first["verify_job_id"], first["has_target"]) == ("verify", "assigned", False)
    assert second["target_status"] == "none" and not checks
    batch = publisher.begin([SLOT])
    try:
        assert checks == [("stable-01", MEDIA["size"], MEDIA["media_sha256"])]
        job = publisher.distribution.jobs()["assigned"]
        receipt = publisher.distribution.batches()[0]
        assert receipt["action"] == "复核手机" and receipt["rows"][0]["submitted"] is False
        assert receipt["rows"][0]["queue_entry_id"] == "entry"
        if found:
            assert (job["phase"], job["remote"]) == ("done", f"/DCIM/{VIDEO}")
            assert batch["rows"][0]["status"] == "running" and batch["rows"][0]["target"]["filename"] == VIDEO
            assert publisher.state()["phones"][0]["target_status"] == "ready"
        else:
            assert job["phase"] == "missing" and batch["rows"][0]["status"] == "blocked"
    finally:
        if batch["status"] == "running":
            publisher.end(batch["id"])


def test_repeat_of_same_distributed_video_skips_second_phone_after_first_ready(session):
    publisher, _ = session
    save_json(publisher.distribution.queue, {
        "01-file": {"uid": "stable-01", "file": "chosen.mp4", "phase": "done", "remote": f"/DCIM/{VIDEO}",
                    "sha256": MEDIA["media_sha256"]},
        "02-file": {"uid": "stable-02", "file": "chosen.mp4", "phase": "done", "remote": "/DCIM/IMG_0043.MOV",
                    "sha256": MEDIA["media_sha256"]},
    })
    _distribution_receipt(publisher, "latest", 2, ("01", "01-file"), ("02", "02-file"))
    batch_id = publisher.begin(["01", "02"])["id"]
    try:
        assert not publisher.skip_duplicate_target(batch_id, "02")
        publisher.verify_media(batch_id, SLOT, VIDEO)
        _record(publisher, batch_id, "ready")
        assert publisher.skip_duplicate_target(batch_id, "02")
        row = publisher._load(batch_id)["rows"][1]
        assert row["duplicate_reason"] == "same_batch" and "01 号手机" in row["detail"]
    finally:
        publisher.end(batch_id)


def test_worker_timeout_cannot_overwrite_successful_precheck(session):
    publisher, _ = session
    batch_id = publisher.begin([SLOT])["id"]
    try:
        publisher.verify_media(batch_id, SLOT, VIDEO)
        _record(publisher, batch_id, "ready")
        with pytest.raises(ValueError, match="保留原结果"):
            publisher.record(batch_id, SLOT, "blocked", "本台手机操作超时")
    finally:
        publisher.end(batch_id)
    assert publisher._load(batch_id)["rows"][0]["status"] == "ready"


def test_publishing_and_cleanup_share_the_device_lock_across_instances(session, monkeypatch):
    publisher, _ = session
    competing = publishing.DouyinPublish(publisher.root.parent)
    prepared = _prepare(publisher)
    publisher.confirm(prepared)
    try:
        assert competing.cleanup_state()["busy"] is True
        with pytest.raises(ValueError, match="抖音批次正在运行"):
            competing.begin_auto_cleanup()
    finally:
        publisher.end(prepared)

    _auto_cleanup_fixture(publisher, monkeypatch)
    cleanup = publisher.begin_auto_cleanup()
    try:
        assert competing.state()["busy"] is True
        with pytest.raises(ValueError, match="抖音批次正在运行"):
            competing.begin([SLOT])
        with pytest.raises(ValueError, match="抖音批次正在运行"):
            competing.confirm(prepared)
    finally:
        publisher.end(cleanup["id"])


def test_opening_photos_for_cleanup_invalidates_prior_preflight_on_that_phone(session, monkeypatch):
    publisher, _ = session
    prepared = _prepare(publisher)
    old_id = "1" * 32
    save_json(publisher.root / "batches" / f"{old_id}.json", {
        "id": old_id, "mode": "publish", "status": "finished", "created": 100,
        "rows": [{"slot": SLOT, "uid": "stable-01", "filename": "IMG_1234.MOV",
                  "album_filename": "IMG_1234.MOV", "status": "published", "media_sha256": "31" * 32}],
    })
    monkeypatch.setattr(publishing, "_read_video", lambda uid, filename: (
        {"filename": filename, "media_sha256": "31" * 32, "size": 101} if filename == "IMG_1234.MOV" else dict(MEDIA)
    ))
    cleanup = publisher.begin_cleanup([f"{old_id}:{SLOT}"])["id"]
    try:
        assert publisher.state()["batch"]["rows"][0]["status"] == "ready"
        publisher.cleanup_open(cleanup, SLOT)
        assert publisher.state()["batch"]["rows"][0]["status"] == "stale"
    finally:
        publisher.end(cleanup)

    reopened = publishing.DouyinPublish(publisher.root.parent)
    assert reopened.state()["batch"]["rows"][0]["status"] == "stale"
    with pytest.raises(ValueError, match="重新点击「抖音发布」"):
        reopened.confirm(prepared)
    assert publisher._load(prepared)["rows"][0]["status"] == "ready"
    _prepare(reopened)
    assert reopened.state()["batch"]["rows"][0]["status"] == "ready"


def test_preflight_cannot_tap_red_button_or_submit(session):
    publisher, fake = session
    batch_id = publisher.begin([SLOT])["id"]
    try:
        observation = _observation(publisher, batch_id)
        with pytest.raises(ValueError, match="红色按钮"):
            publisher.gesture(batch_id, SLOT, observation, "tap", *TARGET)
        with pytest.raises(ValueError, match="用户确认"):
            _submit(publisher, batch_id, observation)
        assert fake.taps == []
    finally:
        publisher.end(batch_id)


def test_confirmed_batch_rejects_changed_picker_screen(session):
    publisher, fake = session
    batch_id = _prepare(publisher)
    publisher.confirm(batch_id)
    try:
        fake.cover = "#143c55"
        with pytest.raises(ValueError, match="当前选片页"):
            publisher.resume_prepared(batch_id, SLOT, _observation(publisher, batch_id))
        assert fake.taps == []
    finally:
        publisher.end(batch_id)


def test_unknown_submission_is_recorded_before_tap_and_cannot_be_retried(session):
    publisher, fake = session
    batch_id = _prepare(publisher)
    publisher.confirm(batch_id)
    try:
        publisher.resume_prepared(batch_id, SLOT, _observation(publisher, batch_id))
        for _ in range(2):
            publisher.gesture(batch_id, SLOT, _observation(publisher, batch_id), "tap", *TARGET)
        with pytest.raises(ValueError, match="红色按钮"):
            publisher.gesture(batch_id, SLOT, _observation(publisher, batch_id), "tap", *TARGET)
        _record(publisher, batch_id, "armed")

        def lose_reply():
            stored = read_json(publisher.root / "batches" / f"{batch_id}.json")
            assert stored["rows"][0]["status"] == "submission_unknown"
            raise TimeoutError("回执丢失")

        fake.before_tap = lose_reply
        observation = _observation(publisher, batch_id)
        with pytest.raises(TimeoutError, match="回执丢失"):
            _submit(publisher, batch_id, observation)
        with pytest.raises(ValueError, match="尚未提交"):
            _submit(publisher, batch_id, observation)
        with pytest.raises(ValueError, match="红色按钮"):
            publisher.gesture(batch_id, SLOT, _observation(publisher, batch_id), "tap", *TARGET)
    finally:
        publisher.end(batch_id)

    reopened = publishing.DouyinPublish(publisher.root.parent)
    assert reopened.state()["batch"]["rows"][0]["status"] == "submission_unknown"
    fresh = reopened.begin([SLOT])["id"]
    try:
        reopened.verify_media(fresh, SLOT, MEDIA["filename"])
        with pytest.raises(ValueError, match="已有这条视频的提交记录"):
            _record(reopened, fresh, "ready")
        assert len(fake.taps) == 3
    finally:
        reopened.end(fresh)


def _publish(publisher, batch_id, result):
    publisher.resume_prepared(batch_id, SLOT, _observation(publisher, batch_id))
    for _ in range(2):
        publisher.gesture(batch_id, SLOT, _observation(publisher, batch_id), "tap", *TARGET)
    _record(publisher, batch_id, "armed")
    _submit(publisher, batch_id, _observation(publisher, batch_id))
    assert publisher.cleanup_context(batch_id, SLOT) is None
    _record(publisher, batch_id, result)


@pytest.mark.parametrize("result", ["published", "reviewing"])
def test_publish_never_deletes_and_only_verified_results_are_candidates(session, result):
    publisher, fake = session
    batch_id = _prepare(publisher)
    with pytest.raises(ValueError, match="布尔值"):
        publisher.confirm(batch_id, delete_after="true")
    with pytest.raises(ValueError, match="独立"):
        publisher.confirm(batch_id, delete_after=True)
    publisher.confirm(batch_id)
    try:
        _publish(publisher, batch_id, result)
        assert publisher.cleanup_context(batch_id, SLOT) is None
        with pytest.raises(ValueError, match="独立清理批次"):
            publisher.cleanup_open(batch_id, SLOT)
        assert len(fake.taps) == 3
    finally:
        publisher.end(batch_id)
    row = publisher.state()["batch"]["rows"][0]
    assert row["status"] == result
    assert {"armed", "result"} <= set(publisher.publication_center()["rows"][0]["evidence"])
    assert publisher.preview_path(batch_id, SLOT, "result").is_file()
    assert row["cleanup_status"] == "retained"
    state = publisher.cleanup_state()
    assert state["batch"] is None
    assert bool(state["candidates"]) == (result == "published")


def _published_batch(publisher, album_name=ALBUM_NAME):
    batch_id = _prepare(publisher, album_name)
    publisher.confirm(batch_id)
    try:
        _publish(publisher, batch_id, "published")
    finally:
        publisher.end(batch_id)
    return batch_id


def _open_trash(publisher, fake, batch_id, candidate_id=None):
    assert publisher.cleanup_context(batch_id, SLOT, candidate_id)["album_filename"] == ALBUM_NAME
    publisher.cleanup_open(batch_id, SLOT)
    fake.scene = "info"
    with pytest.raises(ValueError, match="文件名与本次发布"):
        publisher.cleanup_verify(batch_id, SLOT, "IMG_9999.MOV", _observation(publisher, batch_id))
    publisher.cleanup_verify(batch_id, SLOT, Path(ALBUM_NAME).stem, _observation(publisher, batch_id))
    with pytest.raises(ValueError, match="先关闭"):
        publisher.cleanup_trash(batch_id, SLOT, _observation(publisher, batch_id), *TRASH)
    publisher.gesture(batch_id, SLOT, _observation(publisher, batch_id), "swipe_down")
    fake.scene = "fullscreen"
    publisher.cleanup_trash(batch_id, SLOT, _observation(publisher, batch_id), *TRASH)
    fake.scene = "deletion"


def test_cleanup_accepts_verified_right_side_confirmation(session):
    publisher, fake = session
    published_id = _published_batch(publisher)
    batch_id = publisher.begin_cleanup([f"{published_id}:{SLOT}"])["id"]
    try:
        _open_trash(publisher, fake, batch_id)
        fake.scene = "deletion_right"
        observation_id = _observation(publisher, batch_id)
        with pytest.raises(ValueError, match="请选择系统"):
            publisher.cleanup_delete(batch_id, SLOT, observation_id, 68.5, 80)
        response = publisher.cleanup_delete(batch_id, SLOT, observation_id, 68.5, 90.7)
        assert response["cleanup_status"] == "deletion_unknown"
    finally:
        publisher.end(batch_id)


@pytest.mark.parametrize("name_changes", [False, True])
def test_cleanup_closes_info_if_only_playback_changes(session, name_changes):
    publisher, fake = session
    published_id = _published_batch(publisher)
    batch_id = publisher.begin_cleanup([f"{published_id}:{SLOT}"])["id"]
    try:
        publisher.cleanup_open(batch_id, SLOT)
        fake.scene = "info"
        publisher.cleanup_verify(batch_id, SLOT, ALBUM_NAME, _observation(publisher, batch_id))
        observation_id = _observation(publisher, batch_id)
        tap_count = len(fake.taps)
        fake.cover = "#131313"
        if name_changes:
            fake.info_name = "IMG_0018.MOV"
            with pytest.raises(ValueError, match="信息页画面已变化"):
                publisher.gesture(batch_id, SLOT, observation_id, "tap", 50, 94)
            assert len(fake.taps) == tap_count
        else:
            publisher.gesture(batch_id, SLOT, observation_id, "tap", 50, 94)
            assert len(fake.taps) == tap_count + 1
            with pytest.raises(ValueError, match="信息页尚未关闭"):
                publisher.cleanup_trash(batch_id, SLOT, _observation(publisher, batch_id), *TRASH)
    finally:
        publisher.end(batch_id)


def test_cleanup_unknown_is_durable_and_no_duplicate_delete(session):
    publisher, fake = session
    published_id = _published_batch(publisher)
    candidate_id = f"{published_id}:{SLOT}"
    batch_id = publisher.begin_cleanup([candidate_id])["id"]
    assert publisher.state()["batch"]["id"] == published_id
    try:
        _open_trash(publisher, fake, batch_id)

        def lose_reply():
            stored = read_json(publisher.root / "batches" / f"{batch_id}.json")
            row = stored["rows"][0]
            assert row["status"] == "published"
            assert row["cleanup_status"] == "deletion_unknown"
            raise TimeoutError("删除回执丢失")

        fake.before_tap = lose_reply
        with pytest.raises(TimeoutError, match="删除回执丢失"):
            publisher.cleanup_delete(batch_id, SLOT, _observation(publisher, batch_id), *DELETE_VIDEO)
        with pytest.raises(ValueError, match="独立清理批次"):
            publisher.cleanup_delete(batch_id, SLOT, _observation(publisher, batch_id), *DELETE_VIDEO)
        checked = publisher.cleanup_record(batch_id, SLOT, "blocked", "连接超时")
        assert checked["cleanup_status"] == "deletion_unknown"
    finally:
        publisher.end(batch_id)

    reopened = publishing.DouyinPublish(publisher.root.parent)
    row = reopened.cleanup_state()["batch"]["rows"][0]
    assert row["status"] == "published" and row["cleanup_status"] == "deletion_unknown"
    assert reopened.state()["batch"]["rows"][0]["cleanup_status"] == "retained"
    assert reopened.cleanup_state()["candidates"][0]["available"] is False
    with pytest.raises(ValueError, match="结果待核对"):
        reopened.begin_cleanup([candidate_id])
    assert len(fake.taps) == 6


def test_cleanup_records_deleted_only_with_new_album_evidence(session):
    publisher, fake = session
    published_id = _published_batch(publisher)
    candidate_id = f"{published_id}:{SLOT}"
    batch_id = publisher.begin_cleanup([candidate_id])["id"]
    try:
        _open_trash(publisher, fake, batch_id)
        publisher.cleanup_delete(batch_id, SLOT, _observation(publisher, batch_id), *DELETE_VIDEO)
        with pytest.raises(ValueError, match="仍显示删除前画面"):
            publisher.cleanup_record(batch_id, SLOT, "deleted", "仍有对话框", _observation(publisher, batch_id))
        fake.scene = "album_without_original"
        publisher.cleanup_record(batch_id, SLOT, "deleted", "原片已移出图库", _observation(publisher, batch_id))
    finally:
        publisher.end(batch_id)
    row = publisher.cleanup_state()["batch"]["rows"][0]
    assert row["status"] == "published" and row["cleanup_status"] == "deleted"
    with pytest.raises(ValueError, match="已确认从相册删除"):
        publisher.begin_cleanup([candidate_id])


def test_cleanup_retains_shared_source_when_peer_did_not_publish(session):
    publisher, fake = session
    batch_id = publisher.begin([SLOT, "02"])["id"]
    publisher.verify_media(batch_id, SLOT, ALBUM_NAME)
    _record(publisher, batch_id, "ready")
    publisher.verify_media(batch_id, "02", MEDIA["filename"])
    publisher.record(batch_id, "02", "blocked", "无法发表作品")
    publisher.end(batch_id)
    publisher.confirm(batch_id)
    try:
        _publish(publisher, batch_id, "published")
        assert len(fake.taps) == 3
    finally:
        publisher.end(batch_id)
    candidate, = publisher.cleanup_state()["candidates"]
    assert candidate["id"] == f"{batch_id}:{SLOT}" and not candidate["available"]
    assert "相册可能同步" in candidate["reason"]


def test_legacy_published_uses_exact_canonical_name_and_preclick_block_can_retry(session):
    publisher, fake = session
    published_id = _published_batch(publisher)
    path = publisher.root / "batches" / f"{published_id}.json"
    legacy = read_json(path)
    del legacy["rows"][0]["album_filename"]
    save_json(path, legacy)
    candidate, = publisher.cleanup_state()["candidates"]
    assert candidate["available"] and candidate["album_filename"] == MEDIA["filename"]
    assert candidate["id"] == f"{published_id}:{SLOT}"
    batch_id = publisher.begin_cleanup([candidate["id"]])["id"]
    publisher.cleanup_open(batch_id, SLOT)
    fake.scene = "info"
    with pytest.raises(ValueError, match="文件名与本次发布"):
        publisher.cleanup_verify(batch_id, SLOT, ALBUM_NAME, _observation(publisher, batch_id))
    publisher.cleanup_record(batch_id, SLOT, "blocked", "相册显示名称无法核对")
    publisher.end(batch_id)

    fresh = publisher.begin_cleanup([candidate["id"]])["id"]
    try:
        publisher.cleanup_open(fresh, SLOT)
        checked = publisher.cleanup_verify(fresh, SLOT, Path(MEDIA["filename"]).stem, _observation(publisher, fresh))
        assert checked["cleanup_status"] == "matched"
        assert len(fake.taps) == 3
    finally:
        publisher.end(fresh)


def test_probe_takes_one_readonly_frame_per_online_phone(session, monkeypatch):
    publisher, fake = session
    _assigned_plan(publisher)
    assert [(p["slot"], p["has_target"]) for p in publisher.state()["phones"]] == [("01", True), ("02", False)]
    actions = []
    original = publishing.request

    def capture(action, devices, data, timeout):
        actions.append((action, devices))
        assert 0 < timeout <= 6
        if devices == "live-02":
            Image.new("RGB", (240, 480), "black").save(Path(data["savePath"]) / "screen.png")
        else:
            original(action, devices, data)

    monkeypatch.setattr(publishing, "request", capture)
    good, dark = publisher.probe_screens()
    assert sorted(actions) == [("screenFile", "live-01"), ("screenFile", "live-02")]
    assert good["ok"] and (good["width"], good["height"]) == (200, 450)
    assert good["preview_url"].startswith("data:image/jpeg;base64,")
    assert dark["online"] and not dark["ok"] and "解锁" in dark["message"]
    monkeypatch.setattr(publishing, "devices", lambda **options: {})
    assert all(not r["online"] for r in publisher.probe_screens())
    assert len(actions) == 2 and not fake.taps and not publisher._batches() and not publisher._observations


def test_probe_parallel_high_resolution_frames_share_six_second_budget(session, monkeypatch):
    publisher, _ = session
    sizes = {"live-01": (750, 1334), "live-02": (1125, 2436)}
    frames = {serial: Image.new("RGB", size, "white") for serial, size in sizes.items()}
    for frame in frames.values():
        ImageDraw.Draw(frame).rectangle((5, 5, 200, 200), fill="black")
    device_state = publisher._device_state
    both_capturing = threading.Barrier(2)
    clock = SimpleNamespace(now=0)
    monkeypatch.setattr(publishing, "time", SimpleNamespace(monotonic=lambda: clock.now))

    def devices(*, timeout):
        assert timeout == 2
        clock.now += .2
        return device_state(timeout=timeout)

    def capture(serial, *, timeout):
        assert timeout == pytest.approx(5.8)
        both_capturing.wait(timeout=2)
        time.sleep(1.31 if serial == "live-02" else 1.0)
        return frames[serial]

    monkeypatch.setattr(publisher, "_device_state", devices)
    monkeypatch.setattr(publisher, "_capture", capture)
    results = publisher.probe_screens()
    assert [(row["ok"], row["width"], row["height"]) for row in results] == [
        (True, 750, 1334), (True, 1125, 2436)]


def test_manual_cover_preview_and_lock_retry_keep_original_selection(session):
    import threading
    from urllib.request import urlopen
    from dialogue_tool.desktop import DesktopAPI

    publisher, fake = session
    batch_id = publisher.begin([SLOT])["id"]
    publisher.verify_media(batch_id, SLOT, VIDEO)
    assert publisher._load(batch_id)["rows"][0]["step"] == "usb_verified"
    publisher.open(batch_id, SLOT, "douyin")
    assert publisher._load(batch_id)["rows"][0]["step"] == "checking_account"
    publisher.record(batch_id, SLOT, "ready", "已选中", ACCOUNT, VIDEO, MEDIA["media_sha256"],
                     _observation(publisher, batch_id), cover_box=[10, 10, 50, 32])
    publisher.end(batch_id)
    with Image.open(publisher.preview_path(batch_id, SLOT, "cover")) as im:
        assert im.format == "JPEG" and im.width == 80
    assert publisher.preview_path(batch_id, SLOT, "prepared").is_file()
    desktop = object.__new__(DesktopAPI)
    desktop._douyin, desktop.lock = publisher, threading.RLock()
    url = desktop.douyin_publish_preview(batch_id, SLOT, "prepared")
    try:
        assert url.startswith("http://127.0.0.1:")
        with urlopen(url, timeout=2) as response:
            assert response.headers.get_content_type() == "image/jpeg"
            assert response.read() == publisher.preview_path(batch_id, SLOT, "prepared").read_bytes()
    finally:
        desktop._media_server.server.shutdown()
        desktop._media_server.server.server_close()
    for args in [(batch_id, "02", "prepared"), ("../invalid", SLOT, "cover"), (batch_id, SLOT, "../other")]:
        with pytest.raises(ValueError):
            publisher.preview_path(*args)
    row = publisher._load(batch_id)["rows"][0]
    assert row["step_label"] == publishing.STEP_LABELS["ready"]
    snapshot = row["prepared_screen"]
    fake.scene = "asleep"
    with pytest.raises(ValueError, match="请解锁"):
        publisher.confirm(batch_id)
    assert publisher._load(batch_id)["rows"][0]["status"] == "ready"
    fake.scene = "publish"
    publisher.confirm(batch_id)
    locked = publisher.resume_prepared(batch_id, SLOT, _observation(publisher, batch_id), locked=True)
    assert locked["awaiting_unlock"]
    publisher.end(batch_id)
    batch = publisher._load(batch_id)
    assert batch["confirmable"] and batch["rows"][0]["prepared_screen"] == snapshot
    peer = {"slot": "02", "uid": "stable-02", "status": "published", "media_sha256": "cd" * 32}
    batch["rows"].append(peer)
    publisher._save(batch)
    assert publisher.confirm(batch_id)["slots"] == [SLOT]
    _publish(publisher, batch_id, "published")
    publisher.end(batch_id)
    row, other = publisher._load(batch_id)["rows"]
    assert len(fake.taps) == 3 and (row["step"], row["status"]) == ("complete", "published")
    assert other == peer


def test_unrecorded_import_name_requires_frames_duration_and_unique_bytes(session, monkeypatch):
    publisher, fake = session
    published_id = _published_batch(publisher)
    old = publisher._load(published_id)
    del old["rows"][0]["album_filename"]
    old["rows"][0]["usb_preverified"] = True
    publisher._save(old)
    batch_id = publisher.begin_auto_cleanup()["id"]
    monkeypatch.setattr(publisher, "_cleanup_preview", lambda *_: {"duration_seconds": 6.2, "images": [{}, {}]})
    try:
        publisher.cleanup_context(batch_id, SLOT, f"{published_id}:{SLOT}")
        result = publisher.cleanup_open(batch_id, SLOT)
        assert result["unrecorded_alias"] and result["reverse_index"] == 2 and result["total_videos"] == 6
        fake.scene = "info"
        def verify(name, matched, duration):
            return publisher.cleanup_verify(batch_id, SLOT, name, _observation(publisher, batch_id), matched, duration)
        for args in [(VIDEO, False, 6), (ALBUM_NAME, False, 6), (ALBUM_NAME, True, 8), ("IMG_9999.MOV", True, 6)]:
            with pytest.raises(ValueError, match="需唯一匹配"):
                verify(*args)
        def ambiguous(*args, verify_unique):
            assert verify_unique
            raise ValueError("USB 重复")
        with monkeypatch.context() as context:
            context.setattr(publishing, "_usb_position", ambiguous)
            with pytest.raises(ValueError, match="USB 重复"):
                verify(ALBUM_NAME, True, 6)
        assert publisher._load(batch_id)["rows"][0]["cleanup_status"] == "checking"
        assert verify(ALBUM_NAME, True, 6)["album_filename"] == ALBUM_NAME
        assert len(fake.taps) == 3  # Only the simulated publication, no cleanup tap.
    finally:
        publisher.end(batch_id)


def test_usb_position_orders_videos_and_requires_unique_matching_bytes(monkeypatch):
    import hashlib
    import sys
    files = {"new.mp4": (3, b"abc"), VIDEO: (2, b"xyz"), "old.mov": (1, b"0000"), "new.jpg": (4, b"img")}
    afc = SimpleNamespace(
        listdir=lambda _: ["100APPLE", "other"],
        listdir_info=lambda _: [SimpleNamespace(st_name=n, st_mtime=t, st_size=len(b)) for n, (t, b) in files.items()],
        iter_content=lambda path: iter([files[Path(path).name][1]]),
        get_socket=lambda: SimpleNamespace(settimeout=lambda _: None), close=lambda: None,
    )
    monkeypatch.setitem(sys.modules, "tidevice", SimpleNamespace(Device=lambda _: SimpleNamespace(sync=afc)))
    row = {"uid": "mock", "filename": VIDEO, "media_sha256": hashlib.sha256(b"xyz").hexdigest()}
    position = publishing._usb_position(row, verify_unique=True)
    assert (position["reverse_index"], position["total_videos"]) == (2, 3)
    files["copy.mp4"] = (0, b"xyz")
    with pytest.raises(ValueError, match="无法按哈希唯一"):
        publishing._usb_position(row, verify_unique=True)


def _seed_other_publication(publisher, status, *, digest=MEDIA["media_sha256"], source=None):
    batch_id = "f" * 32
    save_json(publisher.root / "batches" / f"{batch_id}.json", {
        "id": batch_id, "mode": "publish", "status": "finished", "created": 1,
        "rows": [{
            "slot": "01", "uid": "stable-01", "filename": "IMG_3001.MOV", "status": status,
            "account": "原抖音号", "submitted": 2, "updated": 3,
            "media_sha256": digest, "source_sha256": source,
        }],
    })


@pytest.mark.parametrize("status", ["published", "reviewing", "submission_unknown"])
def test_preflight_blocks_same_video_across_phone_and_account(session, status):
    publisher, fake = session
    _seed_other_publication(publisher, status)
    batch_id = publisher.begin(["02"])["id"]
    try:
        publisher.verify_media(batch_id, "02", MEDIA["filename"])
        screen = publisher.screen(batch_id, "02")
        with pytest.raises(ValueError, match="01 号手机.*原抖音号"):
            publisher.record(batch_id, "02", "ready", "核对通过", "新抖音号", VIDEO,
                             MEDIA["media_sha256"], screen["observation_id"])
        assert fake.taps == []
        row = publisher.state()["batch"]["rows"][0]
        assert row["status"] == "blocked"
        assert row["account"] == "新抖音号"
        assert row["duplicate_reason"] == ("published" if status == "published" else "pending")
    finally:
        publisher.end(batch_id)


def test_same_batch_duplicate_has_only_one_ready_destination(session):
    publisher, fake = session
    batch_id = publisher.begin(["01", "02"])["id"]
    try:
        publisher.verify_media(batch_id, "01", MEDIA["filename"])
        _record(publisher, batch_id, "ready")
        publisher.verify_media(batch_id, "02", MEDIA["filename"])
        screen = publisher.screen(batch_id, "02")
        with pytest.raises(ValueError, match="已安排给本批次 01 号"):
            publisher.record(batch_id, "02", "ready", "核对通过", "另一抖音号", VIDEO,
                             MEDIA["media_sha256"], screen["observation_id"])
    finally:
        publisher.end(batch_id)

    try:
        confirmed = publisher.confirm(batch_id)
        assert confirmed["slots"] == ["01"]
        assert [(row["slot"], row["status"]) for row in confirmed["rows"]] == [
            ("01", "ready"), ("02", "blocked"),
        ]
        assert fake.taps == []
    finally:
        publisher.end(batch_id)


def test_confirm_rechecks_legacy_reexport_lineage(session):
    publisher, fake = session
    original, source = "12" * 32, "34" * 32
    root = publisher.root.parent / "postprocessing"
    publisher.distribution.postprocess_root = root
    save_json(root / "batches" / "history" / "manifest.json", {
        "jobs": [
            {"outputSha256": original, "sourceSha256": source},
            {"outputSha256": MEDIA["media_sha256"], "sourceSha256": source},
        ],
    })
    batch_id = _prepare(publisher)
    # The old record didn't persist source lineage. The existing manifest supplies it.
    _seed_other_publication(publisher, "published", digest=original)
    with pytest.raises(ValueError, match="没有通过预检查"):
        publisher.confirm(batch_id)
    row = publisher.state()["batch"]["rows"][0]
    assert row["status"] == "blocked" and row["duplicate_reason"] == "published"
    assert "原抖音号" in row["detail"]
    assert fake.taps == []


def test_submit_rechecks_global_receipts_before_final_tap(session):
    publisher, fake = session
    batch_id = _prepare(publisher)
    publisher.confirm(batch_id)
    try:
        publisher.resume_prepared(batch_id, SLOT, _observation(publisher, batch_id))
        for _ in range(2):
            publisher.gesture(batch_id, SLOT, _observation(publisher, batch_id), "tap", *TARGET)
        _record(publisher, batch_id, "armed")
        _seed_other_publication(publisher, "submission_unknown")
        with pytest.raises(ValueError, match="待核对"):
            _submit(publisher, batch_id, _observation(publisher, batch_id))
        assert publisher.state()["batch"]["rows"][0]["status"] == "blocked"
        assert len(fake.taps) == 2
    finally:
        publisher.end(batch_id)


def _auto_cleanup_fixture(publisher, monkeypatch):
    assets = {
        ("stable-01", MEDIA["filename"]): MEDIA["media_sha256"],
        ("stable-01", "IMG_0034.MOV"): "34" * 32,
        ("stable-02", "IMG_0056.MOV"): "56" * 32,
        ("stable-02", "IMG_0078.MOV"): "78" * 32,
    }
    names = [ALBUM_NAME, "IMG_0034.MOV", "IMG_0056.MOV", "IMG_0078.MOV"]
    for index, ((uid, filename), digest) in enumerate(assets.items()):
        batch_id = f"{index + 1:032x}"
        save_json(publisher.root / "batches" / f"{batch_id}.json", {
            "id": batch_id, "mode": "publish", "status": "finished", "created": 100 - index,
            "rows": [{
                "slot": uid[-2:], "uid": uid, "filename": filename, "album_filename": names[index],
                "status": "reviewing" if index == 3 else "published", "media_sha256": digest,
                "account": "测试账号", "updated": 200 - index,
            }],
        })

    def video(uid, filename):
        return {"media_sha256": assets[(uid, filename)], "filename": filename, "size": 100}

    monkeypatch.setattr(publishing, "_read_video", video)


def test_auto_cleanup_queues_only_verified_publications_and_switches_exact_row(session, monkeypatch):
    publisher, fake = session
    _auto_cleanup_fixture(publisher, monkeypatch)
    assert publisher.cleanup_state()["eligible_count"] == 3
    batch = publisher.begin_auto_cleanup()
    batch_id = batch["id"]
    first, second, other = batch["rows"]
    assert batch["slots"] == ["01", "02"]
    assert [(row["slot"], row["filename"]) for row in batch["rows"]] == [
        ("01", MEDIA["filename"]), ("01", "IMG_0034.MOV"), ("02", "IMG_0056.MOV"),
    ]
    try:
        with pytest.raises(ValueError, match="本台手机"):
            publisher.cleanup_context(batch_id, "01", other["candidate_id"])
        with pytest.raises(ValueError, match="不在本批次"):
            publisher.cleanup_open(batch_id, "01")
        publisher.cleanup_context(batch_id, "01", first["candidate_id"])
        publisher.cleanup_open(batch_id, "01")
        fake.scene = "info"
        previous_view = _observation(publisher, batch_id)

        next_source = publisher.cleanup_context(batch_id, "01", second["candidate_id"])
        assert next_source["filename"] == "IMG_0034.MOV"
        publisher.cleanup_open(batch_id, "01")
        with pytest.raises(ValueError, match="过期"):
            publisher.cleanup_verify(batch_id, "01", "IMG_0034.MOV", previous_view)
        with pytest.raises(ValueError, match="文件名"):
            publisher.cleanup_verify(batch_id, "01", ALBUM_NAME, _observation(publisher, batch_id))
        publisher.cleanup_verify(batch_id, "01", "IMG_0034", _observation(publisher, batch_id))
        assert fake.taps == []
    finally:
        publisher.end(batch_id)


def test_auto_cleanup_uncertain_delete_blocks_only_later_rows_on_same_phone(session, monkeypatch):
    publisher, fake = session
    _auto_cleanup_fixture(publisher, monkeypatch)
    batch = publisher.begin_auto_cleanup()
    batch_id = batch["id"]
    first, second, other = batch["rows"]
    try:
        _open_trash(publisher, fake, batch_id, first["candidate_id"])

        def lost_delete():
            raise TimeoutError("删除回执超时")

        fake.before_tap = lost_delete
        with pytest.raises(TimeoutError, match="回执超时"):
            publisher.cleanup_delete(batch_id, "01", _observation(publisher, batch_id), *DELETE_VIDEO)
        assert publisher.cleanup_context(batch_id, "01", second["candidate_id"]) is None
        context = publisher.cleanup_context(batch_id, "02", other["candidate_id"])
        assert context["filename"] == "IMG_0056.MOV"
        rows = publisher.cleanup_state()["batch"]["rows"]
        assert [row["cleanup_status"] for row in rows] == ["deletion_unknown", "blocked", "waiting"]
        assert "待核对" in rows[1]["cleanup_detail"]
    finally:
        publisher.end(batch_id)


def test_follow_script_only_owns_requested_phone_across_processes(session, tmp_path, monkeypatch):
    import json
    import os
    import subprocess
    import sys

    publisher, fake = session
    folder = tmp_path / "workspaces"
    dist = phone_distribution.PhoneDistribution(folder)
    save_json(dist.root / "phones.json", publisher.distribution.bindings())
    api = publishing.DouyinPublish(folder, postprocess_root=tmp_path / "post")
    root = Path(publishing.__file__).resolve().parent
    script = root / "skills" / "douyin-live-follow" / "scripts" / "live_follow.py"
    # Only start the stdin loop. No device command is sent by this child.
    launch = ("from pathlib import Path; import runpy, sys; import dialogue_tool.settings as settings; "
              "settings.ROOT = Path.cwd(); sys.argv.pop(0); runpy.run_path(sys.argv[0], run_name='__main__')")
    worker = subprocess.Popen([sys.executable, "-X", "utf8", "-u", "-c", launch, str(script),
                               "--slots", "01", "--count", "2"],
                              cwd=tmp_path, env={**os.environ, "PYTHONPATH": str(root.parent)},
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf8")
    try:
        assert json.loads(worker.stdout.readline())["slots"] == ["01"]
        state = api.state()
        assert not state["busy"]
        assert [p["operation"] for p in state["phones"]] == ["直播间关注", ""]
        with pytest.raises(ValueError, match="01 号手机正在执行直播间关注"):
            api.begin(["02", "01"])
        assert not dist.occupied("02")
        with pytest.raises(ValueError, match="直播间关注"):
            dist.start({"01": "clip"}, {})
        batch = api.begin(["02"])
        try:
            assert batch["slots"] == ["02"] and batch["status"] == "running"
            assert dist.occupied("02") == "发布预检"
            with pytest.raises(ValueError, match="发布预检"):
                dist.start({"02": "clip"}, {})
        finally:
            api.end(batch["id"])
        monkeypatch.setattr(phone_distribution, "devices", lambda: {"stable-02": {"serial": "live-02"}})
        monkeypatch.setattr(phone_distribution, "find_on_phone", lambda uid, *_: "/DCIM/fake.mov" if uid == "stable-02" else pytest.fail(uid))
        clip = tmp_path / "fixture.mp4"
        clip.write_bytes(b"fixture")
        result, = dist.start({"02": "clip"}, {"clip": dict(kind="post", available=True, path=str(clip))})
        assert result["phase"] == "done" and result["slot"] == "02"
        assert not fake.taps
    finally:
        worker.communicate("end\n", timeout=10)
    assert worker.returncode == 0 and not dist.occupied("01")


def test_follow_conflicts_at_confirmation_only_on_matching_phone(session):
    api, fake = session
    prepared = _prepare(api)
    with api.distribution.occupy(["01"], "关注"):
        with pytest.raises(ValueError, match="01 号手机"):
            api.confirm(prepared)
    with api.distribution.occupy(["02"], "关注"):
        api.confirm(prepared)
        try:
            assert api.distribution.occupied("01") == "抖音发布"
        finally:
            api.end(prepared)
    assert not fake.taps


def test_review_requires_two_fresh_bound_screens_and_explicit_confirmation(session, monkeypatch):
    api, fake = session
    _seed_other_publication(api, "submission_unknown")
    item, = api.state()["pending_reviews"]
    ref = (item["batch_id"], item["slot"], item["revision"])
    monkeypatch.setattr(publishing, "usb_screenshot", lambda uid, **kw: api._capture("live-01"))
    with api.distribution.occupy(["01"], "关注"):
        with pytest.raises(ValueError, match="关注"):
            api.review_capture(*ref)
    with api.distribution.occupy(["02"], "关注"):
        profile = api.review_capture(*ref)
        with pytest.raises(ValueError, match="画面相同"):
            api.review_capture(*ref, profile["token"])
        with pytest.raises(ValueError, match="过期"):
            api.review_confirm(*ref, profile["token"], True)
        fake.scene = "info"
        work = api.review_capture(*ref, profile["token"])
        with pytest.raises(ValueError, match="请先核实"):
            api.review_confirm(*ref, work["token"], False)
        assert api.distribution._history().find(MEDIA["media_sha256"])["status"] == "pending"
        api._review_proofs["01"]["start"] -= 301
        with pytest.raises(ValueError, match="过期"):
            api.review_confirm(*ref, work["token"], True)
        fake.scene = "publish"
        profile = api.review_capture(*ref)
        fake.scene = "info"
        work = api.review_capture(*ref, profile["token"])
        with pytest.raises(ValueError, match="已变化"):
            api.review_confirm(ref[0], "01", "bad", work["token"], True)
        assert api.review_confirm(*ref, work["token"], True)
        with pytest.raises(ValueError, match="已变化"):
            api.review_confirm(*ref, work["token"], True)
    assert not api.state()["pending_reviews"] and not fake.taps
    row = api._load(ref[0])["rows"][0]
    assert row["submitted"] == 2 and row["manual_review"]["previous_status"] == "submission_unknown"
    assert all((api.root / "batches" / f).is_file() for f in row["manual_review"]["evidence"])
    assert api.distribution._history().find(MEDIA["media_sha256"])["status"] == "published"


def test_phone_stage_counts_include_direct_delivery_and_only_confirmed_posts(session, monkeypatch):
    publisher, fake = session
    dist = publisher.distribution
    monkeypatch.setattr(phone_distribution, "devices", lambda: {"stable-02": {"serial": "live-02"}})
    monkeypatch.setattr(phone_distribution, "find_on_phone", lambda *_: "/DCIM/IMG_0002.MOV")
    clip = publisher.root.parent / "direct.mp4"
    clip.write_bytes(b"direct")
    sent, = dist.start({"02": "clip"}, {"clip": dict(kind="post", available=True, path=str(clip))})
    assert not dist.queue_state()["slots"]["02"]
    assert sent["phase"] == "done" and not sent.get("queue_entry_id")

    def receipt(n, status, digest, slot="02", uid="stable-02", mode="publish"):
        key = f"{n:032x}"
        save_json(publisher.root / "batches" / f"{key}.json", {
            "id": key, "mode": mode, "status": "finished", "created": n,
            "rows": [dict(status=status, slot=slot, uid=uid, media_sha256=digest)]})

    receipt(1, "published", "ab" * 32)
    receipt(2, "published", "AB" * 32)
    receipt(3, "published", "cd" * 32, mode="cleanup")
    receipt(4, "published", "ef" * 32, uid="old-binding")
    receipt(5, "published", "01" * 32, slot="01", uid="stable-01")
    for n, status in enumerate(["draft_saved", "scheduled", "reviewing", "submission_unknown"], 6):
        receipt(n, status, f"{n:064x}")
    first, second = publisher.state()["phones"]
    assert [phone["published_count"] for phone in (first, second)] == [1, 1]
    assert second["target_note"] == "已传待发布" and second["has_target"]
    assert second["ready_sha256"] == sent["sha256"]
    receipt(10, "submission_unknown", sent["sha256"])
    second = publisher.state()["phones"][1]
    assert not second["has_target"] and second["published_count"] == 1
    receipt(11, "published", sent["sha256"])
    second = publisher.state()["phones"][1]
    assert not second["has_target"] and second["published_count"] == 2
    assert not second["ready_sha256"] and not fake.taps


def test_usb_first_from_preflight_to_final_check(session, monkeypatch):
    publisher, fake = session
    frames = []
    def capture(uid, *, timeout):
        assert uid == "stable-01" and 0 < timeout <= 3
        frames.append(uid)
        image = Image.new("RGB", (750, 1334), "white")
        draw = ImageDraw.Draw(image)
        draw.rectangle((90, 100, 620, 350), fill=fake.cover)
        draw.rectangle((385, 1220, 735, 1302), fill="#ff2852")
        return image
    monkeypatch.setattr(publishing, "usb_screenshot", capture)
    monkeypatch.setattr(publisher, "_capture", lambda *a, **k: pytest.fail("unexpected Xiaowei fallback"))
    batch_id = _prepare(publisher)
    assert publisher._load(batch_id)["rows"][0]["capture_source"] == "usb"
    publisher.confirm(batch_id)
    try:
        observation = publisher.screen(batch_id, SLOT)
        assert observation["capture_source"] == "usb"
        assert observation["images"][0]["width"] == 640
        publisher.resume_prepared(batch_id, SLOT, observation["observation_id"])
        for _ in range(2):
            publisher.gesture(batch_id, SLOT, _observation(publisher, batch_id), "tap", *TARGET)
        _record(publisher, batch_id, "armed")
        observed = _observation(publisher, batch_id)
        before = len(frames)
        assert _submit(publisher, batch_id, observed)["status"] == "submission_unknown"
        assert len(frames) == before + 1 and len(fake.taps) == 3
    finally:
        publisher.end(batch_id)


def test_usb_probe_falls_back_only_for_matching_phone(session, monkeypatch):
    publisher, fake = session
    calls = []
    original = publishing.request
    def usb(uid, *, timeout):
        if uid == "stable-02":
            raise TimeoutError("unavailable")
        image = Image.new("RGB", (750, 1334), "white")
        ImageDraw.Draw(image).rectangle((5, 5, 180, 220), fill="blue")
        return image
    def record(action, devices, **kwargs):
        calls.append((action, devices))
        return original(action, devices, **kwargs)
    monkeypatch.setattr(publishing, "usb_screenshot", usb)
    monkeypatch.setattr(publishing, "request", record)
    first, second = publisher.probe_screens()
    assert first["ok"] and first["source"] == "usb" and first["width"] == 750
    assert second["ok"] and second["source"] == "xiaowei"
    assert calls == [("screenFile", "live-02")] and not fake.taps


@pytest.mark.parametrize("read_ok", [True, False])
def test_usb_reconnect_discards_frame_and_never_uses_stale_serial(session, monkeypatch, read_ok):
    publisher, fake = session
    online = publishing.devices()
    monkeypatch.setattr(publishing, "devices", lambda **kw: online)
    def usb(uid, **kw):
        online[uid]["connectTime"] += 1
        if not read_ok:
            raise TimeoutError
        return Image.new("RGB", (200, 450), "white")
    monkeypatch.setattr(publishing, "usb_screenshot", usb)
    monkeypatch.setattr(publishing, "request", lambda *a, **kw: pytest.fail("stale device"))
    batch = publisher.begin(["02"])
    assert batch["status"] == "finished" and "连接已变化" in batch["rows"][0]["detail"]
    assert not publisher._observations and not fake.taps


def test_usb_screenshot_rejects_wifi_and_ambiguous_device(monkeypatch):
    import sys
    devices = [SimpleNamespace(udid="chosen", conn_type="network"),
               SimpleNamespace(udid="other", conn_type="usb")]
    mux = SimpleNamespace(device_list=lambda: devices,
                          connect_device_port=lambda *_: pytest.fail("wrong USB connection"))
    monkeypatch.setitem(sys.modules, "tidevice", SimpleNamespace(Usbmux=lambda: mux))
    with pytest.raises(ValueError, match="唯一匹配"):
        phone_distribution.usb_screenshot("chosen")
    devices.extend([SimpleNamespace(udid="chosen", conn_type="usb")] * 2)
    with pytest.raises(ValueError, match="唯一匹配"):
        phone_distribution.usb_screenshot("chosen")


def _profile_with_badge():
    image = Image.new("RGB", (535, 1160), "white")
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((242, 1055, 293, 1097), radius=12, outline="#10131c", width=4)
    draw.line((259, 1076, 276, 1076), fill="#10131c", width=4)
    draw.line((267, 1068, 267, 1084), fill="#10131c", width=4)
    draw.rounded_rectangle((389, 1053, 423, 1079), radius=12, fill="#ff2852")
    return image


def test_preflight_plus_with_unread_badge_is_navigation_only(session, monkeypatch):
    api, fake = session
    image = _profile_with_badge()
    assert publishing._red_action_at(image, 75, 92.8)
    monkeypatch.setattr(publishing, "usb_screenshot", lambda *_a, **_kw: image.copy())
    batch = api.begin(["02"])["id"]
    try:
        def tap(x=50, selecting=True):
            obs = api.screen(batch, "02")["observation_id"]
            api.gesture(batch, "02", obs, "tap", x, 92.8, selecting_video=selecting)
        with pytest.raises(ValueError, match="存草稿"):
            tap()
        api.open(batch, "02", "douyin")
        with pytest.raises(ValueError, match="存草稿"):
            tap(selecting=False)
        with pytest.raises(ValueError, match="存草稿"):
            tap(20)
        assert not fake.taps
        tap()
        assert api._load(batch)["rows"][0]["step"] == "selecting_video"
        with pytest.raises(ValueError, match="存草稿"):
            tap()
        assert len(fake.taps) == 1
    finally:
        api.end(batch)


def test_profile_plus_recheck_stops_on_changed_screen_or_publish_page(session, monkeypatch):
    api, fake = session
    image = _profile_with_badge()
    monkeypatch.setattr(publishing, "usb_screenshot", lambda *_a, **_kw: image.copy())
    batch = api.begin([SLOT])["id"]
    try:
        api.open(batch, SLOT, "douyin")
        seen = _observation(api, batch)
        ImageDraw.Draw(image).rectangle((282, 1045, 520, 1118), fill="#ff2852")
        with pytest.raises(ValueError, match="已变化"):
            api.gesture(batch, SLOT, seen, "tap", 50, 92.8, selecting_video=True)
        with pytest.raises(ValueError, match="过期"):
            api.gesture(batch, SLOT, seen, "tap", 50, 92.8, selecting_video=True)
        with pytest.raises(ValueError, match="未确认主页"):
            api.gesture(batch, SLOT, _observation(api, batch), "tap", 50, 92.8, selecting_video=True)
        with pytest.raises(ValueError, match="红色按钮"):
            api.gesture(batch, SLOT, _observation(api, batch), "tap", 75, 92.8, selecting_video=True)
        assert not fake.taps
    finally:
        api.end(batch)


def _two_transfers(publisher):
    job = dict(slot=SLOT, uid="stable-01", phase="done", remote="/DCIM/" + VIDEO,
               sha256=MEDIA["media_sha256"], file="chosen.mp4", publish_plan={"title": "指定作品"})
    save_json(publisher.distribution.queue, {"first": job, "second": dict(job, sha256="11"*32, file="other.mp4")})
    _distribution_receipt(publisher, "previous", 1, (SLOT, "first"))
    _distribution_receipt(publisher, "current", 2, (SLOT, "second"))
    rows = publisher.publication_center()["rows"]
    assert [r["file"] for r in rows] == ["other.mp4", "chosen.mp4"]
    return rows[-1]["selection"]


def test_center_read_only_counts_and_pending_exclusion(session):
    publisher, fake = session
    _two_transfers(publisher)
    path = publisher.distribution.root / "publish-queue.json"
    save_json(path, {"01": [dict(id="x", file="first.mp4", sha256=MEDIA["media_sha256"])]})
    original = path.read_bytes()
    _seed_other_publication(publisher, "draft_saved")
    rows = publisher.publication_center()["rows"]
    draft = next(r for r in rows if r["status"] == "draft_saved")
    assert set(draft["overlap"]) == {"queued", "uploaded"}
    assert publisher.state()["phones"][0]["draft_count"] == 1
    for status in ("submission_unknown", "published"):
        _seed_other_publication(publisher, status)
        assert publisher.state()["phones"][0]["uploaded"] == ["11"*32]
        assert not publisher.publication_center()["rows"][0]["original_binding"]
    assert path.read_bytes() == original and not fake.taps


def test_selected_requires_original_phone_receipt_and_usb(session):
    publisher, fake = session
    token = _two_transfers(publisher)
    with pytest.raises(ValueError, match="绑定"):
        publisher.begin_selected("02", token)
    result = publisher.begin_selected(SLOT, token)
    assert result["rows"][0]["status"] == "blocked" and "USB" in result["rows"][0]["detail"]
    jobs = publisher.distribution.jobs()
    jobs["first"]["publish_plan"]["title"] = "已修改"
    save_json(publisher.distribution.queue, jobs)
    with pytest.raises(ValueError, match="计划"):
        publisher.begin_selected(SLOT, token)
    assert not fake.taps


@pytest.mark.parametrize("stale", [True, False])
def test_selected_confirms_older_receipt_only_if_head_unchanged(session, monkeypatch, stale):
    publisher, fake = session
    token = _two_transfers(publisher)
    monkeypatch.setattr(publisher, "_assigned_candidate", lambda row: (dict(MEDIA), [{}, {}]))
    batch = publisher.begin_selected(SLOT, token)
    row = batch["rows"][0]
    assert row["usb_preverified"] and row["target"]["job_id"] == "first"
    assert row["distribution_batch_id"] == "previous" and row["publish_plan"]["title"] == "指定作品"
    _record(publisher, batch["id"], "ready")
    publisher.end(batch["id"])
    if stale:
        _distribution_receipt(publisher, "changed", 3, (SLOT, "second"))
        with pytest.raises(ValueError, match="清单已更新"):
            publisher.confirm(batch["id"])
    else:
        assert publisher.confirm(batch["id"])["mode"] == "publish"
        publisher.end(batch["id"])
    assert not fake.taps


def test_manual_history_bound_to_file_never_becomes_cleanup_or_latest(session, tmp_path):
    publisher, fake = session
    path = tmp_path / "手动.mp4"
    path.write_bytes(b"example")
    digest = publishing.file_digest(path)
    publisher._library = lambda: {"items": [dict(id="v", kind="post", path=str(path), output_sha256=digest,
                                                 source_sha256="cd"*32)]}
    spec = dict(slot="02", title="已核对作品", time=1000, account="抖音账号", media_id="v", digest=digest)
    with pytest.raises(ValueError, match="核对原账号"):
        publisher.manual_publication(spec)
    spec["confirmed"] = True
    publisher.manual_publication(spec)
    assert publisher._latest() is None and publisher.cleanup_state()["eligible_count"] == 0
    assert publisher.distribution._history().find("aa"*32, "cd"*32)["status"] == "published"
    with pytest.raises(ValueError, match="已有这条"):
        publisher.manual_publication(spec)
    _seed_other_publication(publisher, "submission_unknown", digest=digest)
    with pytest.raises(ValueError, match="已有这条"):
        publisher.manual_publication(spec)
    assert not fake.taps


def test_similar_content_requires_current_acknowledgement(session):
    publisher, fake = session
    publisher.manual_publication(dict(slot="02", title="作品一", time=1000, account="其他账号",
                                       link="https://www.douyin.com/video/1234", confirmed=True, caption="相似，文案！"))
    key = _prepare(publisher)
    batch = publisher._load(key)
    batch["rows"][0]["publish_plan"] = {"caption": "相似文案"}
    publisher._save(batch)
    state = publisher.state()["batch"]
    assert "跨账号文案相同" in state["warnings"][0]["reasons"]
    for token in (None, "old"):
        with pytest.raises(ValueError, match="相似"):
            publisher.confirm(key, warning_token=token)
    assert publisher.confirm(key, warning_token=state["warning_token"])["mode"] == "publish"
    publisher.end(key)
    assert not fake.taps


def test_center_never_fills_old_titles_and_only_compares_verified_captions(session, tmp_path):
    publisher, _ = session
    _two_transfers(publisher)
    _seed_other_publication(publisher, "published", digest="bb"*32)
    shared = "如果没有天赋，那就不断的重复。如果不是天才，那就一步步的来。"
    jobs = []
    for i, digest in enumerate(("bb"*32, MEDIA["media_sha256"])):
        path = tmp_path / f"{i}.srt"
        path.write_text("1\n00:00:01,000 --> 00:00:06,000\n" + shared +
                        ("完全不同的后半段" if i else "字幕记载了另一种结局"), encoding="utf-8-sig")
        jobs.append(dict(outputSha256=digest, scene_sheet_id="original-sheet",
                         captions=dict(path=str(path), sha256=publishing.file_digest(path))))
    save_json(tmp_path / "post/batches/v/manifest.json", dict(jobs=jobs))
    rows = publisher.publication_center()["rows"]
    old = next(r for r in rows if r["status"] == "published")
    assert not old["title"] and old["excerpt"].startswith(shared)
    chosen = next(r for r in rows if r["digest"] == MEDIA["media_sha256"])
    assert set(chosen["warnings"][0]["reasons"]) == {"同一制作单的其他版本", "字幕开头相同"}
    path.write_text("changed", encoding="utf-8")
    chosen = next(r for r in publisher.publication_center()["rows"] if r["digest"] == MEDIA["media_sha256"])
    assert chosen["warnings"][0]["reasons"] == ["同一制作单的其他版本"]


def test_draft_public_preflight_keeps_original_receipt_and_waits_for_user(session, monkeypatch):
    publisher, fake = session
    _two_transfers(publisher)
    jobs = publisher.distribution.jobs()
    jobs["first"]["publish_plan"].update(publish_mode="draft")
    save_json(publisher.distribution.queue, jobs)
    token = publisher.publication_center()["rows"][-1]["selection"]
    monkeypatch.setattr(publisher, "_assigned_candidate", lambda row: (dict(MEDIA), [{}, {}]))
    result = publisher.begin_selected(SLOT, token, True)
    assert result["mode"] == "prepare" and result["rows"][0]["publish_plan"]["publish_mode"] == "public"
    assert publisher.distribution.jobs() == jobs and not fake.taps
    publisher.end(result["id"])
