# world：tkos.world 实例（公开版存根）

这个目录是 world 实例（原代号 world-02）的部署脚本与样例：供给与安装（`provision.py`、`provision-and-install.sh`）、
本人授权写入（`gate.py`）、代理模板（`proxy.py`、`proxy-templates/`）、给天枢的实测示例（`examples.py`）、冒烟
（`smoke.py`）、镜像构建（`build_images.py`）、加主体、加域与改角色（`add_principals.py`、`add_domains.py`、
`change_roles.py`）、十月起点播种（`seed_eo.py`、`seed-eo-2026-10.json`）、外接库换版套件（`external-swap/`）与定时
任务模板（`ops/`）。env 样例是 `world-02.env.example` 与 `tkos-prod-world-ontology.env.example`。

原来的 README 是内部主机上的部署操作记录（主机、目录、上线步骤与操作日志），不随公开版发布。各脚本的用法见脚本
自身的 `--help` 与文件头的说明。
