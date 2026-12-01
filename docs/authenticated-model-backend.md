# 模型运行与受保护内测入口

日期：2026-12-01。对应现有 Ubuntu 22.04 / x86_64 / yinzhixue 账号，无 sudo、Docker 或域名。用户已授权首轮模型累计费用上限 5 元。

## 当前交付边界

旧测试服务运行在服务器 loopback 46367，经 SSH 转发到本机18001；用户确认上传、原件打开、复核保存、刷新、导出正常。新代码提供独立的模型运行入口、登录保护、用户级服务和临时 HTTPS 隧道。尚未在目标服务器安装新版本、输入模型密钥、实际调用模型或开通隧道，不能据此宣称完整链通过或正式上线。

现有静态演示站不随本次脚本更新。新入口服务真实 FastAPI 页面和后台，保留证据不足为 unknown、待确认数据不参与最终评分等现有规则。

## 准备和启动

先将本仓库 `scripts/prepare_model_backend.py` 从 Mac 传到服务器，避免此前 raw.githubusercontent.com 下载卡住的问题：

```sh
scp "/Users/ankun/NKU/大一/金融智能体/data/e02-fix-review/scripts/prepare_model_backend.py" \
  yinzhixue@10.10.14.217:nk-esg-model-setup.py
```

在服务器已登录的 SSH 终端执行，`REVIEWED_COMMIT` 替换为本次交付的完整提交号：

```sh
"$HOME/.venvs/nk-esg-agent/bin/python" "$HOME/nk-esg-model-setup.py" \
  --source-ref REVIEWED_COMMIT --public
```

脚本默认复用已有业务数据库 `~/.local/share/nk-esg-agent/test-deploy/data/business.sqlite3`，仅接受存在且归当前账号所有的文件。默认应用身份是旧上传流程使用的 `local_user`，不是服务器登录名；只有该身份确实拥有任务且不存在运行占用时才继续，发现冲突停止，不变更任务归属。如果旧任务的实际应用身份不同，核对后使用 `--actor 实际身份`。

准备步骤：

1. 在私有目录 `~/.local/share/nk-esg-agent/model-deploy` 创建独立 release，检出指定40位提交；不修改旧 release。
2. 独立安装项目和锁定 SDK 0.2.2rc2。需要 Node 22+；没有则下载官方 Node22 二进制并校验官方 SHA256，不修改系统 Node。构建十工具插件，用固定 pnpm10.29.2 安装至独立 SDK profile。
3. 初始化真实 SDK、校验工作目录；不运行模型。准备公开入口时从官方 GitHub release 下载 cloudflared，按 release 的 SHA256 digest 校验。
4. 在服务器终端隐藏输入 DeepSeek API Key，以及至少16字符的网站密码并重复确认。网站默认账号 `reviewer`。密码只保存加盐派生校验值；密钥保存在700目录内的600配置文件，不出现在命令行、单元文件、页面或脚本输出中。不要上传配置、账本或日志。
5. 给已有数据库做一致性 SQLite 备份 `model-deploy/before-model.sqlite3`；上传PDF和导出仍在原数据目录，备份不是整机灾备。
6. 创建 `nk-esg-model.service` 用户服务，绑定新的系统分配 loopback 端口，验证认证运行时的 `/health` 后才启动 `nk-esg-tunnel.service`。
7. 临时 HTTPS 地址保存到 `model-deploy/public-url.txt`。网站仍需账号密码。访问公网 `/health` 只能看到最小健康摘要，不能据此确认模型链通过。

安装期间每条子命令有超时，下载连接/读取有30秒超时；依赖安装日志位于新 release 的 install.log。脚本失败不要改目录权限或反复重建账本。配置一旦生成再次执行安装器会停止，应按既有服务及日志定位，不使用新的 `--root` 绕过累计预算。

## 访问与运行验收

在服务器查看临时地址及服务状态：

```sh
cat "$HOME/.local/share/nk-esg-agent/model-deploy/public-url.txt"
systemctl --user is-active nk-esg-model.service nk-esg-tunnel.service
loginctl show-user "$(id -u)" -p Linger --value
```

没有公网地址时，仍可按安装脚本打印的 SSH 转发命令，从本机18002进入新服务。不要照搬旧远端端口46367。

用新服务验证以下内容，保留任务ID、源提交、会话ID、修订号、状态及脱敏账本摘要：

- 未登录访问首页返回401并要求登录；登录后能打开原任务和原PDF；伪造用户身份不能读取其他任务。
- 确认“启动分析”可用后点击一次。该操作会开始真实模型费用；安装器本身不调用模型。等待任务终态，断线先查询状态，不重复启动。
- 数据、检查建议、证据引用应来自当前PDF；资料不足保留未知，不编造分母、因子、范围3数据或正式目标。覆盖不足时最终总分仍可能为空，这是规则行为。
- 按当前版本人工复核、保存、刷新并导出；旧导出应被标识过期。保存新的修订号与下载文件。
- 任务无运行占用且预算账本无未决费用时重启模型服务，检查任务、PDF、审计与新导出仍可访问；通过“继续原会话”核对同一个真实SDK会话，不把空会话初始化当成持久对话恢复。
- 汇总模型及提取调用费用与未决预留。累计上限5元，SDK与提取共用账本；预算不足或用量不明时可能暂停，不能删除账本或直接新建会话绕过。

验证新入口正常后，在旧服务所属终端 Ctrl+C 停止旧前台服务，避免继续从无认证的旧入口修改同一数据库。不要按端口批量杀进程；不影响其他账号服务。停止旧的18001 SSH转发后，使用新入口或18002隧道。

## 常驻与中断

脚本只使用用户级 systemd，不调用 sudo，也不修改管理员策略。若用户服务管理器不可用，会打印保留 SSH 终端的前台命令，不能标记常驻完成。

`Linger=yes` 才能支持登出后持续运行及开机用户服务。若为 no 或未知，需要管理员确认是否允许为 yinzhixue 启用 linger；脚本不会申请提权或自行修改。仍须实际执行退出SSH与重启验收，不能仅凭配置文件宣称可用。

```sh
systemctl --user status nk-esg-model.service nk-esg-tunnel.service --no-pager
systemctl --user stop nk-esg-tunnel.service
systemctl --user stop nk-esg-model.service
```

先关隧道再停模型可停止新访问；停止进程不代表已向供应商发出的请求取消或免费。原运行如果被中断，新运行入口保留原会话、原费用预留，将运行标记为等待预算核对，并暂停整个账本；不自动补跑、不自动退款、不自动解除暂停。核对供应商实际用量后另行处理，不将预算暂停视为成功完成。

## 公网入口性质

Cloudflare Quick Tunnel 不需要域名，但属于临时测试入口，重启后域名会变化、没有可用性保证、不支持SSE。本页面使用轮询查询运行状态，暂不依赖SSE。隧道监听本机、由应用Basic登录保护；仅SDK直连loopback并持有任务令牌才能访问工具路由，来自隧道/代理的工具调用拒绝。

临时域名由隧道进程自动登记到受保护的配置中，运行服务只热更新允许的来源；配置权限错误时网页拒绝访问。更换密钥或密码需重启模型服务，不会在网页热切换。

正式交付仍需要固定域名、正式隧道/认证策略、备份恢复和实机验收。此脚本不购买域名、不建立正式Cloudflare账号配置、不承诺临时地址可长期使用。5元也不承诺足够跑完整报告；达到预算前暂停是正常受控结果。现有价格锁定有到期拒绝机制，到期后应重新核价，而不是关闭预算校验。

官方依据：
- https://developers.cloudflare.com/tunnel/get-started/quick-tunnels/
- https://www.freedesktop.org/software/systemd/man/latest/loginctl.html

## 本次验证记录

- 本地 Python：652 passed、30 subtests passed；新增14项覆盖登录、跨任务隔离、来源校验、请求体限额、来源刷新、HTTPS隧道上传、私有配置、共享预算、中断保留与暂停、服务命令转义、数据库归属冲突及下载校验，以及真实HTTP进程重启与独占锁。
- 前端JavaScript：19/19测试通过。插件：TypeScript检查与构建、11/11测试通过。
- 真实SDK/运行时0.2.2rc2：使用隔离profile加载当前插件，初始化成功，工作目录校验通过，未调用模型。
- 原生SDK经本地模拟供应商：请求被预算网关截获、流式响应完成、预留归零；真实模型调用0。该模拟探针使用独立测试账本，不是用户5元生产账本。
- 目标Ubuntu安装、Node官方包下载、用户systemd启动、linger、Cloudflare登录及真实PDF模型分析仍待实机执行。当前代理不能直接SSH到10.10.14.217，不能替代用户运行上述服务器步骤。

## GitHub连接超时后的本机中转（2026-12-01）

实机反馈：服务器Git克隆连接github.com:443，约131秒后超时；不是密钥、应用或权限报错。该失败发生在新服务配置前，旧服务及已有业务数据保留。

安装器新增 `--source-bundle`，从传入的完整Git bundle克隆并核对指定完整提交，不访问项目远端。`--node-archive/--node-sha256` 与 `--cloudflared-binary/--cloudflared-sha256` 支持传入官方Linux安装文件，校验通过后只复制到独立release。校验失败保留输入文件、删除失败副本并停止，不执行二进制。

本机准备的中转目录为 `data/model-deploy-transfer`，包含：已提交源码的完整bundle、当前安装器、`run_model_transfer.py`、manifest.json、官方Node22 Linux x64压缩包和cloudflared Linux amd64二进制。Node以官网SHASUMS256校验，cloudflared以官方GitHub release的digest校验。bundle只携带已提交对象，不包含工作区密钥、数据库或日志。中转目录不提交到Git。

在Mac执行：

```sh
scp -r "/Users/ankun/NKU/大一/金融智能体/data/e02-fix-review/data/model-deploy-transfer" \
  yinzhixue@10.10.14.217:nk-esg-model-transfer
```

第一次传输后，在服务器执行：

```sh
"$HOME/.venvs/nk-esg-agent/bin/python" "$HOME/nk-esg-model-transfer/run_model_transfer.py" --public
```

启动器先校验四份输入的SHA256，再用manifest记录的固定源码提交启动安装器。此方式避免服务器Git克隆与上述两个二进制下载，不是完整离线依赖包；PyPI、npm、SDK profile依赖安装和Cloudflare连通性仍需在目标服务器验证。如果同名接收目录已经存在，应先核对目录结构，避免scp在原目录内再嵌套一层。

无需删除前次 `release-j3x8qfxt`，也不要删除预算账本或业务目录。前次尚未生成runtime.json时，安装器可以正常创建新release；配置一旦生成，不允许再次安装绕过已有配置或预算。

补充验证：全量657 passed、30个子测试通过，新增5项验证本地bundle精确检出与未提交文件排除、传入Node/cloudflared的无网络复制、摘要不符停止及中转清单校验。目标服务器重试仍待执行，模型调用仍未发生。

## 用户服务路径语法修复（2026-12-01）

目标服务器已完成依赖安装与真实SDK初始化（0.2.2rc2、工作目录校验通过、模型未调用），但用户服务报 `WorkingDirectory= path is not absolute`。日志中的路径两侧带双引号：生成器误把ExecStart的参数引用方式用于单路径指令，导致systemd将引号视为路径字符。不是服务器账号或模型密钥错误。

生成器已将WorkingDirectory与日志路径改为无外层引号的绝对路径，单独转义systemd百分号说明符并拒绝控制符等歧义字符；ExecStart仍按参数引用。新增回归覆盖此边界。本机没有systemd，不能把字符串回归当作目标systemd验收。

现有安装不重跑。先备份并修复两个已生成单元文件的WorkingDirectory行，再执行daemon-reload、启动模型服务并验证健康；之后才启动隧道。此修复不修改runtime.json、数据库、SDK profile或预算账本，不发起模型调用。

```sh
sed -i.before-workingdir-fix 's/^WorkingDirectory="\(.*\)"$/WorkingDirectory=\1/' \
  "$HOME/.config/systemd/user/nk-esg-model.service" \
  "$HOME/.config/systemd/user/nk-esg-tunnel.service"
systemctl --user daemon-reload
systemctl --user start nk-esg-model.service
systemctl --user status nk-esg-model.service --no-pager -l
```

此处截图只证明修复前服务inactive，尚未取得修复后目标服务器成功启动的证据。先确认新服务健康，再恢复隧道启用及linger检查；原安装器在enable --now阶段停止，没有完成这些后续步骤。

## 实机恢复与公网匿名检查（2026-12-01）

用户已在服务器原地修复两个单元文件。模型服务显示enabled / active，PID195162；服务器127.0.0.1:37575健康检查返回 `status=ok, authenticated_runtime=true, model_cap_cny=5`。隧道服务enabled / active，PID195269。截图的active状态仅代表取样时进程状态，不替代持续运行或重启验收。

当次临时公网地址：https://undertake-theory-how-brad.trycloudflare.com 。代理从外部以开启证书校验的HTTPS访问取得：

| 请求 | 实测 |
| --- | --- |
| GET /health | 200，返回认证运行时和5元上限的最小摘要 |
| GET /，不带凭据 | 401，WWW-Authenticate要求Basic登录 |
| GET /reports/new，伪造X-User及本地身份cookie | 401 |
| POST /tasks/authorization-probe-not-a-task/agent-runs，无凭据、空JSON | 401，未启动任务 |
| POST /agent/tool，无凭据、get_rulebook探测 | 403，公网不能直连内部工具 |

外部检查没有使用网站密码，没有读取任务或PDF，没有发起模型调用。首次本机系统Python缺少CA链导致客户端证书校验失败，改用已有certifi受信CA包后保持证书校验成功；未关闭TLS验证，不能将首次客户端错误记成站点证书故障。

`Linger=no` 为用户实机输出：用户服务退出登录后的持续运行、开机恢复条件尚未补齐，需管理员确认并为该账号启用linger，随后实测退出SSH及重启。临时域名也不满足固定公网域名交付要求。

待验：本人登录新地址、原任务和PDF归属访问、5元账本下真实模型分析及提取、人工复核与当前版本导出、真实原会话恢复、退出登录/重启、固定域名与备份恢复。不能将本次匿名门禁通过等同于Task7或正式交付通过。旧18001仍指向旧测试服务，不会随新公网入口自动切换。
