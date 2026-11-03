# Nexus 与 Runtime HTTP 联测

使用已有隔离 PostgreSQL 验收环境和当前审查的 Nexus 源码；不接飞书、生产、真实模型或业务资料。准备方式见 `acceptance/runtime/README.md`，不要连接生产或 Clark 的数据库。

```sh
NEXUS_SOURCE_ROOT=/absolute/path/to/nexus-meeting-coagent \
python3 acceptance/runtime/infra.py run --migration -- .venv/bin/python \
-m pytest acceptance/nexus_collaboration/test_http_client.py -q --show-capture=no --tb=short
```

测试启动临时 loopback API，API 使用验收应用角色，所有公司/身份/资料均为合成样本。实际 Nexus Node 客户端使用临时 0600 凭据文件，子进程只继承 PATH 和该次验收参数，结束后关闭自己的 API 与队列。

覆盖普通来源提交成功但响应丢失、重启恢复原回执、业务效果仅一次及后续跨人依赖取材；另覆盖重要提案由本人办理后，重启客户端通过公共证明读回实际结果、不重复提交、不暴露私有确认正文。未提供 `NEXUS_SOURCE_ROOT` 时明确跳过；这些是隔离工程证据，不算真实会议或下一次业务使用验收。
