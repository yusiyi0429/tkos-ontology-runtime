-- 0067_worker_any_scope_task：一个 Worker 领整库所有 scope 的任务（#453）。
--
-- 心跳仍记在 Worker 自己那一对 (MEMORY_TENANT, MEMORY_ORG) 下，手上的任务却可能属于任何一对；
-- 0015 的外键要求 current_task_id 与心跳同一对，Worker 一领别的 scope 的任务，记心跳就违反外键、
-- 整个认领事务回滚。改成只指 task_id。

ALTER TABLE runtime_worker_heartbeats
    DROP CONSTRAINT fk_runtime_worker_current_task,
    ADD CONSTRAINT fk_runtime_worker_current_task
        FOREIGN KEY (current_task_id) REFERENCES runtime_tasks (task_id) ON DELETE SET NULL;
