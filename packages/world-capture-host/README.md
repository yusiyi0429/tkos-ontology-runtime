# world 可选本机宿主：平台工程进展（#284 / #285）

共享 Electron 宿主直接调用 `@tkos/world-capture`，包内带固定版本 Electron/Node。成员通过窗口选择目录和来源类型、关联已在 world 确认的本人来源、查看历史范围/本人/公司/设备/版本/覆盖截止、启用和停止。目录选择只取得位置元数据；登录、当前来源授权和明确的本地提炼能力均接通后才读取正文。授权失效或无法核对时暂停；更换目录清除原来源关联和覆盖显示。

**本次工程不是完整 #284/#285 验收。** 生产入口没有连接提供者，明确显示登录未接通。没有 Keychain/Credential Manager、个人令牌文件、Agent secret 读取、后台注册、模型密钥、原始聊天上传或生产连接。独立 OAuth/OS 保存提案仍待决定；本包不替代该决定。测试显式注入短期合成身份与提炼函数，不能当作成员登录或后台理解能力。

## 工程命令

开发维护方使用 Node 24 和 npm 12.0.2：

```sh
cd packages/world-capture-host
npm ci --no-audit --no-fund
npm run runtime
npm test
npm run test:desktop
npm run make
npm run test:packaged
```

`runtime` 显式下载 lock 中 Electron 版本的官方运行时（Electron 45 不再使用 npm postinstall）。npm 的本项目 `allowScripts` 只允许固定版本的 Forge 原生打包依赖；没有更改全局 npm 安装策略。普通成员不运行上述命令，也不需要安装 Node、Python 或配置 PATH。

产物在仓库忽略目录 `artifacts/world-capture-host/`：

- Mac：`World Capture-darwin-<arch>/World Capture.app`，`make/zip/darwin/<arch>/*.zip`，`make/dmg/<arch>/*.dmg`。包带原生应用，DMG 用于图形安装。
- Windows：`World Capture-win32-<arch>/WorldCapture.exe`，ZIP，以及 Windows runner 上构建的 `make/squirrel.windows/<arch>/WorldCaptureSetup.exe`、完整 NuGet 更新包和 `RELEASES`。Squirrel 负责用户级安装、更新和卸载事件；Mac 生成 Windows ZIP 不证明 Windows 执行。

`.github/workflows/world-capture-host.yml` 分别在真实 Mac/Windows runner 上执行依赖安装、核心回归、原生 UI、打包、包内启动和临时安装启动。Windows CI 在一次性 runner 用户中执行真实 Setup；本机临时安装测试只在设置 `CAPTURE_ISOLATED_INSTALL=true` 时允许，复制到临时 Applications 后测试，不安装到本人 Applications。未运行的 CI 不记作已通过。

## 生命周期、隐私与更新

宿主独立于 Agent 进程；仅在本组件打开、用户登录、本机来源可用且授权有效时运行。退出组件先停止监听和新读取，再等待在途请求落到原 checkpoint；不注册开机任务。注销/关机期间不获取新本机内容；重开后重新核对同人同公司和原选择，复用同一来源进度及原请求。每日 20:30 之后按来源已确认的时区做一次日终检查，不推定这一天有业务进展；无增量仅产生运行回执。历史补传范围仍由已确认的 Source 选择决定。

设置仅保存设备公开 id、所选位置、格式和来源选择 id；必要增量计划沿原 checkpoint 私有保存。POSIX 用户目录 0700、文件 0600；Windows 用系统 `whoami /user` 与 `icacls` 将组件目录的继承权限收敛到当前用户和 SYSTEM。它们不用于业务身份、凭证保存或权限扩大。UI 不显示原文、内部错误、日志或秘密；主进程的有限 IPC 不允许远程导航、任意路径读取或 shell 执行。

更新复用 Electron `autoUpdater` / Squirrel，不再写一套替换安装器；来源状态目录不属于更新目标。`app/release.json` 当前没有更新 feed，界面明确提示未接通签名更新。已下载更新仍要等采集空闲并停止后才能重启安装；下载/检查/安装失败保留原进度与当前版本。原生更新失败测试不是成功签名升级的证明。

## 自动化证据与剩余条件

Node 行为回归覆盖真实所选文件监听、撤销前停止提炼、无登录/无提炼不读正文、原进度重开、来源变更不沿用旧覆盖、私有设置、更新失败和占用延后。桌面测试打开真实 Electron 窗口，走 renderer/preload/IPC，替换的只有系统目录选择结果；另用真实原生更新器制造失败。`tests/test_world_capture_host_db.py` 通过真实 Source HTTP、隔离 app-role PostgreSQL 验证提交后进程退出、原计划重放、独立读回、无重复业务效果及撤销/缺提炼时停止。

仍需：确定并批准组件自身登录/凭据保存方案、接通已获准的本地提炼能力、签名与分发/更新地址、实际支持架构的干净 Mac/Windows 成员安装、真实 OAuth/授权与后台运行条件、成功升级/卸载和故障恢复、三人真实材料与后续五工作日证据。没有发布、部署、安装到本人登录环境或真实 world 写入。

技术依据：[Electron 打包](https://www.electronjs.org/docs/latest/tutorial/tutorial-packaging)、[原生更新器](https://www.electronjs.org/docs/latest/api/auto-updater)、[Squirrel.Windows](https://www.electronforge.io/config/makers/squirrel.windows)、[DMG](https://www.electronforge.io/config/makers/dmg)、[原生目录选择](https://www.electronjs.org/docs/latest/api/dialog)、[Windows ACL](https://learn.microsoft.com/en-us/windows-server/administration/windows-commands/icacls)。
