from queue import Empty, Queue
from unittest.mock import Mock

import pytest

from dialogue_tool import douyin_agent


@pytest.mark.parametrize('mode', ['prepare', 'publish', 'cleanup'])
def test_phone_tasks_use_phase_effort_and_scoped_tools(mode):
    class Client:
        def __init__(self):
            self.events = Queue()
            self.events.put({'method': 'turn/completed', 'params': {'threadId': 'thread', 'turn': {'id': 'turn'}}})
            self.calls = []

        def request(self, method, params):
            self.calls.append((method, params))
            if method == 'thread/start':
                return {'thread': {'id': 'thread'}}
            assert method == 'turn/start'
            return {'turn': {'id': 'turn'}}

    client = Client()
    douyin_agent._run_phone(None, {'mode': mode}, {'slot': '01'}, client, 'test skill')
    (_, thread), (_, turn) = client.calls
    assert thread['model'] == turn['model'] == 'gpt-6.3-astra'
    assert thread['config']['model_reasoning_effort'] == turn['effort'] == ('medium' if mode == 'publish' else 'low')
    names = {tool['name'] for tool in thread['dynamicTools']}
    for tool in ('phone_input_text', 'phone_text_echo', 'phone_submit'):
        assert (tool in names) == (mode == 'publish')


@pytest.mark.parametrize(('mode', 'timeout'), [('publish', 600), ('prepare', 420), ('cleanup', 420)])
def test_phone_interrupts_at_phase_timeout(monkeypatch, mode, timeout):
    start = 100
    clock = Mock()
    clock.monotonic.side_effect = [start, start + timeout - 0.01, start + timeout]
    monkeypatch.setattr(douyin_agent, 'time', clock)
    client = Mock()
    client.request.side_effect = [{'thread': {'id': 'thread'}}, {'turn': {'id': 'turn'}}, {}]
    client.events.get.side_effect = Empty

    with pytest.raises(TimeoutError):
        douyin_agent._run_phone(None, {'mode': mode}, {'slot': '01'}, client, 'test skill')

    client.events.get.assert_called_once_with(timeout=1)
    client.request.assert_called_with('turn/interrupt', {'threadId': 'thread', 'turnId': 'turn'}, timeout=10)


def test_publication_stays_independent_of_cleanup_even_for_a_legacy_batch(monkeypatch):
    calls = []

    class Client:
        def close(self):
            pass

    class Batch:
        ended = False

        def cleanup_context(self, batch_id, slot):
            raise AssertionError("a publish batch must not check cleanup")

        def end(self, batch_id, error):
            assert batch_id == "batch"
            assert not error
            self.ended = True

    def run_phone(publish, batch, row, client, instructions):
        calls.append((batch["mode"], row["slot"]))
        assert "phone_cleanup_delete" not in instructions

    monkeypatch.setattr(douyin_agent, "_run_phone", run_phone)
    publish = Batch()
    batch = {"id": "batch", "mode": "publish", "delete_after_publish": True,
             "rows": [{"slot": "01", "status": "ready"}]}
    douyin_agent.run_batch(publish, batch, "fixture", client_factory=lambda *args: Client())
    assert publish.ended
    assert calls == [("publish", "01")]


def test_independent_cleanup_loads_its_own_skill_and_only_uses_selected_sources(monkeypatch):
    cleaned = []

    class Client:
        def close(self):
            pass

    class Batch:
        ended = False

        def cleanup_context(self, batch_id, slot):
            assert batch_id == "cleanup"
            if slot == "01":
                return {"slot": slot, "filename": "IMG_0017.MOV"}
            return None

        def end(self, batch_id, error):
            assert batch_id == "cleanup"
            assert not error
            self.ended = True

    def run_phone(publish, batch, row, client, instructions):
        assert batch["mode"] == "cleanup"
        assert "phone_cleanup_delete" in instructions
        assert "phone_submit" not in instructions
        cleaned.append((row["slot"], row["filename"]))

    monkeypatch.setattr(douyin_agent, "_run_phone", run_phone)
    publish = Batch()
    batch = {"id": "cleanup", "mode": "cleanup", "rows": [
        {"slot": "01", "status": "published"}, {"slot": "02", "status": "published"}]}
    douyin_agent.run_batch(publish, batch, "fixture", client_factory=lambda *args: Client())
    assert publish.ended
    assert cleaned == [("01", "IMG_0017.MOV")]
