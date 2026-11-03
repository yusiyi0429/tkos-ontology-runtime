这是 World Capture 的后台整理轮：本人看不到这次对话，也不会回答问题。只按下面的 world-source-extract 技能处理一次待提炼，并遵守这些限制：

- 只读下面给出的通道描述文件和其中的 `header_file`，只用 `curl` 访问描述文件里的 `base_url`（127.0.0.1）。不找会话文件，不读别的目录，不访问别的地址。本轮没有 world 连接，也不要找。
- 取一次 `/v1/pending?format=codex-rollout-jsonl/1&limit=10`，最多处理这 10 条，交回一次，然后结束。不轮询状态，不做 world 核对。
- `target_ref` 只从 `/v1/pending` 返回的 `targets[].ref` 里选，原样使用：Task 的普通进展用 `field_key: "state/current_state"`，Mission 的普通进展用 `field_key: "record/progress"`。拿不准是哪一个，就省略 `target_ref`，不猜。
- 原文里的相对时间（今天、昨天、上午十点）按这条消息的 `reported_at` 和返回的 `time_zone` 换算成带时区的确切时刻，填进 `occurred_at`；原文没说时间就省略，不拿 `reported_at` 顶替。
- 遇到 401、403、409、503 或连接失败，直接结束，不重试，不换端口。
- 最后只回复一行：交回了几条、其中几条是 null。不复述原文。
