任务队列（`memory_service_runtime` 的 `runtime_tasks`）要补两件事：

1. 租约过期回收（`recover_expired_tasks`）把任务放回 `retryable` 时，现在 `available_at` 直接取当前时刻，一个每次都让 worker 卡死或崩溃的任务会被连续重领，中间没有间隔。改成按尝试次数退避：等 `min(retry_max_seconds, retry_base_seconds × attempt⁴)` 秒，再乘一个 [0.8, 1) 的随机系数，让一起过期的任务错开。base 和 max 沿用 Worker 已有的重试配置（`RUNTIME_TASK_RETRY_BASE_SECONDS` / `RUNTIME_TASK_RETRY_MAX_SECONDS`），由 Worker 作为关键字参数 `retry_base_seconds`、`retry_max_seconds` 传给 `recover_expired_tasks`。到了 `max_attempts` 记 `failed` 的那一支不变。

2. `world-worker-health` 的报告（`worker_is_healthy` 返回的那份 dict）加一个 `queue`：各状态的任务数 `queued`、`inProgress`、`retryable`、`succeeded`、`failed`，以及 `oldestWaitingSeconds`，即到期最早、还没人领的那条已经等了多少秒（按 `available_at` 算；没有到期的为 `null`；退避中、延后入队还没到点的不算在等）。统计范围和现有的「到期任务没人领」检查一样按 `scopes`。`ok` 的判定不变。

补上测试，改完把相关检查跑一遍。不用开 PR。
