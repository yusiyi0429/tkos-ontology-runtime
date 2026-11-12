# world 验收与实验共用件

`acceptance/world_v02/`、`acceptance/world_v03/` 与 `experiments/world_v02/` 共用的夹具、HTTP 驱动与进程控制。它们不属于任何一个会退役的家族（Method、A2、A3、world 0.1）：那些家族的目录移走或删除时，这里不跟着走，world 0.2、0.3 的验收仍能跑。

## 内容

| 文件 | 内容 | 原位置 |
| --- | --- | --- |
| `fixture.py` | `uid`、`seed_authority`（scope、五个域与基础身份）、`seed_world`、`grant`、`seed_actor`、`owner_rows`、`revoke_assignment`、`register_world`、`ROOT`、`WORLD_ROLES` | `method_independent/fixture.py`、`composition_a2_independent/fixture.py`、`world_v01/fixture.py` |
| `flow.py` | `Flow`：prepare + commit 驱动，拒绝时两个入口都核对库快照不变 | `world_v01/flow.py`（整文件移来） |
| `harness.py` | `MethodHarness`（起带检查点控制的真 API 进程）、`immutable_owner_probe`（回滚的 owner 事务里试改不可变历史） | `method_independent/harness.py`、`composition_a2_independent/storage.py` |
| `api_process.py` | `MethodHarness` 起的 API 进程入口 | `method_independent/api_process.py`（整文件移来） |

定义是逐字搬来的，只有 `_grant`、`_seed_actor` 去掉了下划线（现在叫 `grant`、`seed_actor`）。旧位置不留转发，各家族的验收脚本也改从这里取。

## 带过来的、仍带着原家族痕迹的部分

搬家时不改行为，所以下面这些没动；动它们会改变播种出的 scope 或被测的进程，应当单独做。

- `seed_authority` 的激活策略列着 A2 的动作名，显示名是 `Synthetic A2 ...`。world 的激活策略在它之上合并，不是替换。
- `register_world` 装的是 world 0.1 的 profile：读 `docs/contracts/world-profile-0.1.json`、`tkos-world-0.1.md`、`world-registry-0.1.json` 与 `docs/runtime-world-support-0.1.json`。world 0.2 的验收用它给对照 scope 装 0.1（0.1 的写入退役（#245）以后，这一步只在锁版副本上的同库回归里成立）；world 0.3 的验收不再建 0.1 的 scope，拿前三个文件核控制面装不进 0.1。所以这四个文件还得留着。
- `Flow` 的 `CONTRACT` 是 `tkos.world/0.1`；world 0.2、0.3 的跑器继承它（`V01Flow`）并改写命令声明的版本。
- `api_process.py` 登记的检查点名里有 A2、A3、Method、Workspace 的（`after_first_member_activation`、`after_a3_*`、`after_method_*`、`workspace_before_receipt`）。world 的验收不用它们；对应的服务端钩子随家族退役时，名单可以一起收。
