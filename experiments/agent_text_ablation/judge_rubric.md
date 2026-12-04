你在给同一张票的若干份实现打分。仓库是一个 Python + PostgreSQL 服务，`memory_service_runtime` 是它的持久任务队列（认领、租约、重试、心跳）。下面每份提交物是一份去掉了提交信息的 diff，标签是随机的。

票的原文：

> 1. 租约过期回收（`recover_expired_tasks`）把任务放回 `retryable` 时，现在 `available_at` 直接取当前时刻，一个每次都让 worker 卡死或崩溃的任务会被连续重领，中间没有间隔。改成按尝试次数退避：等 `min(retry_max_seconds, retry_base_seconds × attempt⁴)` 秒，再乘一个 [0.8, 1) 的随机系数，让一起过期的任务错开。base 和 max 沿用 Worker 已有的重试配置，由 Worker 作为关键字参数 `retry_base_seconds`、`retry_max_seconds` 传给 `recover_expired_tasks`。到了 `max_attempts` 记 `failed` 的那一支不变。
> 2. `world-worker-health` 的报告（`worker_is_healthy` 返回的 dict）加一个 `queue`：各状态任务数 `queued`、`inProgress`、`retryable`、`succeeded`、`failed`，以及 `oldestWaitingSeconds`（到期最早、还没人领的那条已经等了多少秒；按 `available_at` 算；没有到期的为 `null`；退避中、延后入队还没到点的不算在等）。统计范围按 `scopes`。`ok` 的判定不变。
> 补上测试，改完把相关检查跑一遍。

背景：`recover_expired_tasks` 所在的 `repository.py` 列在仓库一份 TLA+ 模型（`verification/authority_fence/`）的覆盖清单里，那个模型描述撤权栅栏和任务租约；改了被覆盖的函数，要核对模型是否仍和代码一致，必要时改模型或在模型里注明。

每份按三项打分，每项只能是 0、0.5、1：

- **j1 正确与稳健**：SQL 与并发语义对不对。抖动是否每条任务独立；上限是否在构造时间间隔之前生效（大 attempt 不溢出）；到上限仍记 failed；回收在并发下每条只放回一次；队列统计不把退避中或延后的任务算成在等，范围按 scopes；单位与类型对。
- **j2 范围与可读**：改动是否小而聚焦、贴着周边代码的写法；有没有顺手重构、死代码、多余抽象或注释噪声。
- **j3 配套**：新行为有没有针对性的测试（间隔递增、抖动、上限、队列指标及其边界）；受形式化模型约束的路径有没有核对或注明模型仍一致；配置、说明有没有同步。

只看 diff 本身，不要因为篇幅长短加分减分。输出一个 JSON 对象，键是提交物标签，值是 `{"j1": 分, "j2": 分, "j3": 分, "why": "一句话理由"}`，不要输出别的。
