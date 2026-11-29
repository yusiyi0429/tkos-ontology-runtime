# World 0.1 freeze checkpoint

- 时间（UTC）: 2026-09-24T09:35:56.134368+00:00
- 提交: `0a6736ac19eca29ad2bca14099792b3d4adac133`
- 验收：`world_api_accepted: true`，12 组 248 项检查、4 个环境门槛全部通过；摘要见 [world-v01-summary.json](acceptance/world-v01-summary.json)
- 源码清单 SHA256（src/ 下 182 个文件）: `3e2bc742ab34c82a21167128760530e13508d875601364d988f52df432cf7fc9`
- 文件清单：相对基线 ef31b02 改动过的 src/ 文件，加上 world 契约、登记、profile 与支持登记，共 30 个

| 文件 | SHA256 |
|---|---|
| `docs/contracts/world-0.1.md` | `75b4fa00528423b9dfbbaf9ae33daa691b35684c469bde4f7ddf1904d1e4e8fc` |
| `docs/contracts/world-profile-0.1.json` | `c6e72a8266c50eec8bb5760bd39f236b1b32ca2da2106f0af5e7617adfadb970` |
| `docs/contracts/world-registry-0.1.json` | `7838b195dce252fcf812253462fb9087d91b90b508284b16694b5615412b7cd2` |
| `docs/runtime-world-support-0.1.json` | `b656d553b05d3344b392abc87cf7df27ef059b3d34b46169a254c4ddc2917e47` |
| `src/memory_service/__init__.py` | `daebe3cee0580f07074f3ada8e8bed13bc095f8e345f280e0c18a596ba1f3c9d` |
| `src/memory_service_app/migrations/0030_world_v01.sql` | `cd3913b8e64c8f481eb9fb7748275c5591be7a21d94eed7d287b9c2da233f6c6` |
| `src/memory_service_app/migrations/0031_world_v01_contract_repin.sql` | `c5445f6aee480dba09feb091b049faba55dfb4a4d14cb56310bfc6720f376338` |
| `src/memory_service_app/migrations/0032_world_v01_revise_repin.sql` | `26aec7a4f1eb759aaba24539300e9aa03276086254444be5a744d21721bcb03b` |
| `src/memory_service_app/migrations/0033_world_v01_state_events_repin.sql` | `153bfa7c9c92964ddd60202ffd13226e2c3c762871fb69dea968ae42f1c89719` |
| `src/memory_service_app/migrations/0034_world_v01_assign_owner.sql` | `c38961e11e6536ef4f47146d1899ac65af93656826f300573d556cedfbb030fe` |
| `src/memory_service_app/migrations/0035_world_v01_gates_repin.sql` | `b21e1c9ecdeb0641d62e02b56e8015ef8a8dcc54bac2673dd2e03c234aa71688` |
| `src/memory_service_app/migrations/0036_world_v01_context_packs.sql` | `988cf60e54d210446742f02e27c9d3f2bf55604867d0043a1f3d4a4b140f5434` |
| `src/memory_service_runtime/governed/control.py` | `961915bca39bb41d15f5ddc825d13c80d4fe088840fedd53b9760cfa5a78880f` |
| `src/memory_service_runtime/governed/models.py` | `d4d571d5303e0d7905d4cb1e748125492a44ff865e9a9fb2c32dac869ab27562` |
| `src/memory_service_runtime/governed/profile.py` | `e172fda2f58ac4ab30405de2b658de6a294de7f432ca57991f751da5bc592474` |
| `src/memory_service_runtime/governed/protocol.py` | `f7816c77b519f61dd177c292832d654baa945dda7a8f2cfe30d6704894d07b7d` |
| `src/memory_service_runtime/governed/readers.py` | `6f0ed6244384e0805bd6d9dee0f75cac93b97eb5c05459998ce72ef46518c93e` |
| `src/memory_service_runtime/governed/resources/world-registry-0.1.json` | `7838b195dce252fcf812253462fb9087d91b90b508284b16694b5615412b7cd2` |
| `src/memory_service_runtime/governed/routes.py` | `71b50ecac2ed48b8ad9bd1e0b33162f82e6a02afbdeba73ec48c9379f05e2014` |
| `src/memory_service_runtime/governed/service.py` | `dec9a44bae79e3019ef8b76aed7bf1df7429ac71ddcec3e500f75fb07f47db6b` |
| `src/memory_service_runtime/governed/world_v01.py` | `d64ef7361f58f4d1381fdd1e78165594bdb79952f68842c565cf64b64ca04e80` |
| `src/memory_service_runtime/governed/world_v01_context.py` | `1135821fc9bf10070acbf9f572e5f14e9a84a6a5b5c3d0ccfba31a365e8ca393` |
| `src/memory_service_runtime/governed/world_v01_lifecycle.py` | `ec9d555f30333f34d1f457e9b301f5ab61045448e343d9cc433f352c6e3e8cbd` |
| `src/memory_service_runtime/governed/world_v01_models.py` | `c089b2ad5ab1266c0e4bb0e3790000d47794ebedf426ba2bdbda4862b4a8b0c8` |
| `src/memory_service_runtime/governed/world_v01_profile.py` | `0a47c59cd90b6f62e2f62574f5372cdf59da4bc0de739e48f1f3a3dcb06ea788` |
| `src/memory_service_runtime/governed/world_v01_readers.py` | `3c5be31f25a96abda7983c06ab6fc2d06058e74ccdd18a99f33c8166aeb3aa9e` |
| `src/memory_service_runtime/governed/world_v01_registry.py` | `c1bb404ae7cea16f8a04091100186a094fbed3b8b4d43ec16122af15b9277512` |
| `src/world_mcp/__init__.py` | `0442f09becb18c325c998425e4d905ca728d15df39c183f2046f943a438ec640` |
| `src/world_mcp/cli.py` | `609f23de2969dca00e01e140d368e94886fa9e836e0c8813cf0adabc480d9471` |
| `src/world_mcp/server.py` | `fc2736d09d49583b7bd0f1df742c0b35e5c051591824591661734d574caf30de` |

## 冻结之后（2026-09-24 补记）

- **提交去处**：本页的提交 `0a6736a` 不在 main 的历史上。
  - PR #30 压缩合并为 `7e42004`。
  - 逐票提交在标签 `world-v0.1-tickets`，即 PR #30 的分支头 `06ae091`；也可以用 `git fetch origin pull/30/head` 取回。
- **冻结后改过的文件**：清单里只有 `src/world_mcp/server.py` 变了。
  - 改动在 `fdaeeab`（#29，静态截面实验）：运行日志多记 `read_refs` 与 `read_event_ids` 两个字段，七个工具的参数与返回不变。
  - 这部分由 `tests/test_world_mcp.py` 覆盖。
  - 上表的验收矩阵是在这次改动之前跑的。
  - 差异复验先在 `5734e0f` 上完成，#32 全部批次完成后又在 `d261eb9` 上重跑：两次都是 12 组、248 项、4 个门槛全部通过。见 [复验检查点](world-v01-recheck-checkpoint.md)。
- **冻结后追加的迁移**：`0037_append_only_grant_repair.sql` 收回只读角色在 `gov_world_events`、`gov_world_context_packs` 上的 INSERT，Method 的 `gov_method_commitments` 一并收回。表结构、触发器与绑定门都不变。
