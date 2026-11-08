"""Compact conversation logging: only new messages per call, rebuilt exactly."""

from lab.store.conversation import delta, message_hash, reconstruct


def calls():
    system = {"role": "system", "content": "s"}
    goal = {"role": "user", "content": "goal"}
    a1 = {
        "role": "assistant",
        "content": "",
        "reasoning_content": "r1",
        "tool_calls": [{"id": "1"}],
    }
    t1 = {"role": "tool", "tool_call_id": "1", "content": "out1"}
    a2 = {
        "role": "assistant",
        "content": "",
        "reasoning_content": "r2",
        "tool_calls": [{"id": "2"}],
    }
    t2 = {"role": "tool", "tool_call_id": "2", "content": "out2"}
    note = {"role": "user", "content": "[1 earlier steps were removed to save space.]"}
    a3 = {"role": "assistant", "content": "done"}
    return [
        [system, goal],
        [system, goal, a1, t1],
        [system, goal, a1, t1, a2, t2],
        [system, goal, note, a2, t2, a3],  # history trimmed: step 1 dropped
    ]


def log(conversations):
    payloads, hashes = [], []
    for messages in conversations:
        payload = delta(hashes, messages)
        payloads.append(payload)
        hashes = payload["message_hashes"]
    return payloads


def test_only_new_messages_are_logged():
    payloads = log(calls())
    assert [p["kept_messages"] for p in payloads] == [0, 2, 4, 2]
    assert [len(p["new_messages"]) for p in payloads] == [2, 2, 2, 4]
    assert [p["message_count"] for p in payloads] == [2, 4, 6, 6]


def test_reconstruct_is_exact_including_after_trimming():
    assert reconstruct(log(calls())) == calls()


def test_logged_size_grows_linearly():
    conversation, conversations = [{"role": "system", "content": "s"}], []
    for i in range(200):
        conversation = conversation + [{"role": "tool", "content": "x" * 1000, "i": i}]
        conversations.append(conversation)
    payloads = log(conversations)
    assert all(len(p["new_messages"]) <= 1 for p in payloads[1:])


def test_unrebuildable_calls_are_none_not_wrong():
    payloads = log(calls())
    payloads[1] = {**payloads[1], "new_messages_truncated": True}
    rebuilt = reconstruct(payloads)
    assert rebuilt[0] == calls()[0]
    assert rebuilt[1] is None and rebuilt[2] is None  # depends on the cut call
    tampered = log(calls())
    tampered[2]["new_messages"][0] = {"role": "assistant", "content": "forged"}
    assert reconstruct(tampered)[2] is None  # hashes disagree: refuse, never guess


def test_old_full_format_still_reads():
    old = [{"messages": [{"role": "user", "content": "x"}]}]
    assert reconstruct(old) == [[{"role": "user", "content": "x"}]]


def test_hash_is_stable_and_order_insensitive():
    assert message_hash({"a": 1, "b": 2}) == message_hash({"b": 2, "a": 1})
    assert message_hash({"a": 1}) != message_hash({"a": 2})
