# Cloudflare Containers 迁移兼容性验证

验证日期：2026-11-30；源码基线：`d5c918f0c4fe866751cefaedaaea8d4cc7d1146f`（codex）。

结论：平台路线具备候选条件，但当前代码不能原样作为可靠的 Cloudflare 后端发布。此结论来自源码检查、官方文档和本地实验；没有创建 Cloudflare 资源，没有容器构建通过或云端部署通过的证据，没有调用真实模型。

## 已执行检查

| 检查 | 结果与边界 |
| --- | --- |
| Docker 启动条件 | 客户端29.9.2，当前宿主为darwin/arm64；访问 Docker socket 返回 permission denied。镜像构建、linux/amd64依赖安装和启动均未验证，不将其归因于应用本身。 |
| Python 应用定向回归 | `tests/test_report_upload.py tests/test_export_ownership.py tests/test_public_gate.py tests/test_agent_host.py tests/test_beta_deploy_config.py tests/test_target_selection.py`：99 passed，1项既有Starlette弃用提示。运行于本地Python3.14环境，不代表目标Python3.12 Linux镜像通过。 |
| 纯本地安装包尝试 | 从git archive HEAD复制到独立临时目录，运行pip wheel --no-deps --no-build-isolation --no-index。因环境缺少setuptools.build_meta失败；未产生可验收wheel，不作为应用代码故障或容器构建失败。 |
| 同目录重启实验 | 合成PDF上传、创建任务及生成MD/CSV/JSON后关闭仓库连接，使用同一目录重建应用：任务200、PDF200、三导出均200。 |
| 空目录替换实验 | 新建另一空目录并重建应用，不删除原目录：同任务404、PDF404、三导出均404。仅模拟临时文件系统被替换，不冒充Cloudflare实机试验。 |
| 活跃运行中断实验 | 创建持久running记录后重建应用：旧记录仍running，新的运行申请被旧claim拒绝。此实验未启动真实线程或SDK；它证明启动时没有自动将旧持久claim恢复为可运行状态。后台进程能否在Cloudflare中断后安全续接仍未通过。 |
| 云端资源/费用 | 未创建资源、未启用付费计划、未读取凭据、未上传正式PDF/数据库。 |

## 已确认的阻塞

1. **持久存储**：`main.py`把ArtifactStore放在数据库相邻目录，`report_upload.py`把PDF写入该目录，`parse_repository.py`直接使用sqlite3文件。现有Compose依赖宿主目录挂载至/data。Cloudflare默认临时磁盘不等价于此卷；任务、幂等、费用账本、审计、PDF和导出都必须有可验证的持久存储方案。
2. **运行中断与会话恢复**：后台分析由`main.py`中的daemon线程执行，运行claim保存在SQLite。新实例不会自动恢复旧线程，必须识别中断、核对不确定模型调用及预算、恢复SDK文件和会话，并以同一任务串行机制续接；不能直接清空claim后重复调用。
3. **真实分析镜像不齐**：现有Dockerfile仅安装基础包，不安装`.[harness]`，且没有复制harness-plugin和隔离profile准备脚本。Compose显式关闭Harness和提取模型；public_gate还会拒绝在公网模式开启它们。现有镜像面向零模型内测，不是完整自动分析镜像。
4. **云端入口适配**：仓库尚无Cloudflare Worker/DO路由和Wrangler配置。Compose的Caddy不会被Containers自动一并编排。Worker需要保留可信认证、身份覆盖、密钥注入、原始Host/Origin及上传体积限制；不能直接把public_mode关闭或信任客户端身份头来绕过检查。
5. **镜像平台与构建**：Cloudflare要求linux/amd64。当前Mac为arm64，不能用宿主Python测试替代目标镜像验证。需要在可用Docker引擎或CI完成构建与启动检查。

## 不能直接视为持久化修复的方法

- Cloudflare快照是某一时点的文件系统状态，默认临时盘睡眠后重建；快照不包含内存/运行进程，且绑定原镜像版本，后续写入需另行快照。因此不能据此保证每次已确认上传、复核和费用写入都已可靠保存，也不能据此声称SDK进程已恢复。
- R2 FUSE官方说明不提供完整POSIX语义。不能未经锁、事务、崩溃和并发验证就把现有SQLite数据库文件放到该挂载上，宣称与本地持久磁盘等价。
- 建议先将PDF和导出迁移为对象存储接口，再为关系状态选定持久数据库方案；Cloudflare D1/DO并不是现有Python sqlite3文件路径的直接替换。此处是迁移建议，尚未实现或验证。

## 下一阶段验收顺序

1. 恢复可用的Docker构建环境，以linux/amd64构建现有零模型镜像，运行健康、上传、复核、PDF、三导出和权限测试。
2. 确定持久数据库和文件存储，保持单任务串行、版本及幂等契约；验证突发退出与替换实例后数据可恢复，而非只测正常进程重启。
3. 实现Worker/DO认证路由，用合成文件在独立Cloudflare测试资源验收身份隔离、50MiB边界、冷启动和部署更新；费用及资源权限需届时确认，账号计划尚未核对。
4. 单独适配分析镜像、SDK会话、活跃claim协调与预算；完成真实模型授权后再跑整链，不以99项离线测试替代。

## 官方依据（本次已读取）

- [Containers 入门](https://developers.cloudflare.com/containers/get-started/)：Docker构建、linux/amd64、Worker与DO启动和就绪检查。
- [容器生命周期](https://developers.cloudflare.com/containers/concepts/architecture/)：默认临时磁盘、睡眠及退出、启动与进程就绪的区别。
- [快照](https://developers.cloudflare.com/containers/guides/snapshots/)：时点快照、镜像绑定、不恢复内存或进程、后续修改需新快照。
- [R2 FUSE](https://developers.cloudflare.com/containers/examples/r2-fuse-mount/)：非完整POSIX文件系统语义。
- [规格限制](https://developers.cloudflare.com/containers/platform/limits/)：规格和上传限制须按真实路径分别验收。
- [计费](https://developers.cloudflare.com/containers/platform/pricing/)：需Workers付费计划，容器与Worker/DO等用量分别计费；本次未购买或部署。

本地实验的结构化结果见同目录 `cloudflare-storage-probe-2026-11-30.json`。现有完整应用的历史全量成绩与此次定向回归、容器/云端未验证状态应分开记录。
