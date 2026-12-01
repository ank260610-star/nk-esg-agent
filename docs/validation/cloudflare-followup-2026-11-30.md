# Cloudflare 兼容性验证：第二轮

基线：PR #17 合并后的功能代码 `d5c918f`（远端main合并点 `0d51884`）。本轮不修改生产认证、数据库、运行状态机或模型权限。

## 已完成

1. 增加可重复脚本 `scripts/probe_cloudflare_candidate.py`。每次只使用新建临时目录和合成PDF，经正式上传/导出接口创建任务。不会读取现有业务副本；输出文件采用独占创建，拒绝覆盖历史证据。
2. 子进程通过正式启动接口创建后台线程，注入不调用SDK的合成宿主，确认线程进入等待后直接结束进程。重建应用后旧运行仍为running，新启动返回409/RUN_BUSY。与第一轮只写入running状态的实验不同，本轮确实中断了独立进程中的后台线程。
3. 同目录重建后，任务、PDF和三导出均200；使用另一空目录重建后，五项均404。不删除原数据目录，不把本地文件系统控制实验当作Cloudflare实测。
4. 本地可信代理模拟：伪造客户端身份401，正确代理组合200，另一账号访问404，模型入口403。这不是Cloudflare Access端到端认证验收。
5. 增加 `deploy/Dockerfile.verify` 和手动工作流 `.github/workflows/cloudflare-compatibility.yml`。工作流构建linux/amd64真实应用镜像与独立验证镜像，在禁止外部网络的运行容器内检查HTTP健康、上传页、包内资源及99项相关回归，执行探针并保存JSON产物。验证镜像不作为生产部署镜像。

工作流只有 workflow_dispatch，没有push/PR自动触发；只有contents:read，不使用Cloudflare或模型密钥，不推送镜像或部署资源。探针成功代表阻塞被稳定复现，报告仍为 `assessment_status=blocked`，工作流成功不等于允许上线。GitHub托管执行仍受仓库Actions配额/计费约束，本轮没有触发运行。

## 本机结果

| 检查 | 结果 |
| --- | --- |
| 独立探针 | 全部断言通过；整体部署评估仍blocked |
| 运行时 | macOS arm64 / Python3.14.6，非Linux容器 |
| 上传、导出归属、公网门禁、SDK宿主、部署配置、目标选择回归 | 99 passed；1项既有Starlette弃用提示 |
| Python脚本语法 | 通过 |
| 工作流YAML、手动触发、只读权限、各run块bash语法 | Ruby YAML与bash -n检查通过；未冒充GitHub服务端校验 |
| Docker构建与运行 | 尚未完成，本机先前访问Docker socket被权限拦截 |
| Cloudflare部署、真实模型调用 | 均未执行 |

结构化本机结果：`docs/validation/cloudflare-candidate-repro-2026-11-30.json`。

## 执行方法

本地安装开发依赖后，在仓库根目录执行：

```sh
python scripts/probe_cloudflare_candidate.py
```

需要保存证据时，使用尚不存在的输出文件：

```sh
python scripts/probe_cloudflare_candidate.py --output /tmp/cloudflare-candidate-new.json
```

Linux容器检查可在Docker可用的环境照工作流执行。工作流进入默认分支后，具备权限的维护者可在Actions中手动运行，并确认运行记录对应的commit、架构及结果产物；本轮没有取得此运行证据。

## 仍需实现的生产改造

- 为SQLite中的任务、版本、幂等、审计、预算及独占运行提供可靠持久状态；为PDF、导出及SDK会话文件提供独立持久存储。
- 对中断运行核对进程状态、模型结果、费用预留和会话，再进行受控恢复。不能自动删除旧claim、把running改成completed，或不核对费用就重复发起模型请求。
- 实现并验证Worker/DO的认证、Host/Origin、身份覆盖、代理密钥与上传限制。不能通过关闭public_mode消除门禁报错。
- 构建包含SDK、插件和隔离profile的真实分析镜像；当前基础镜像仍是零模型内测用途。原子状态更新、崩溃一致性、实例更换与滚动更新均需单独验收。

因此本轮交付的是可执行验证和后续Linux证据入口，不是持久化及恢复功能已修复，也不是Cloudflare可上线结论。
