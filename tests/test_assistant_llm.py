from assistant.llm import OllamaChat


def test_warm_payload_matches_chat_runner_options():
    chat = OllamaChat()
    warm = chat.warm_payload()
    live = chat._payload([{"role": "user", "content": "目前有幾個電廠？"}], None, think=False)
    assert warm["options"]["num_ctx"] == chat.num_ctx
    assert warm["options"]["num_ctx"] == live["options"]["num_ctx"]
    assert warm["keep_alive"] == live["keep_alive"]
    assert warm.get("think") is False
    assert live.get("think") is False
