# PR #18 审核问题修复

审核基线：834fcf36bd7ae01df8827adf46b5d3df66807de3。

## 修改

1. 中断恢复使用 AgentRunStore.recover_interrupted，在同一个业务库事务中撤销运行令牌、保存等待预算状态并释放该运行占用。原会话和费用预留保留，账本仍先暂停，不重试模型或退款。没有 token_identity 的旧版本运行无法精确定位令牌，保守撤销本任务令牌；其他任务不受影响。正常取消逻辑保持不变。
2. 保留“吨/t”等价单位，证据匹配另行检查数量级前缀、英文单位边界及复合单位后缀，拒绝把“万吨”当“吨”、把“kt/mt”当“t”、把“吨/万元营收”当“吨”，不引入自动换算。单位可以在表头，但仍需存在完整支持上下文。
3. Linux验证镜像显式安装git，供完整bundle回归使用；仍仅作为验证镜像，不修改实际生产镜像。

## 验证边界

修复前已复现旧令牌写入200、任务revision 0→1；“1234.50 万吨”候选被当作“1234.50 吨”通过；缺git环境的bundle回归报FileNotFoundError。

本次补充19个回归案例：带绑定及旧版无绑定令牌的恢复后读写拒绝、其他任务令牌保留、事务失败回滚；10种不同或带前缀单位、4种合法吨/t引用、2种复合单位或英文单词反例。

提交5600958时执行环境断开，随后环境恢复并同步到该提交完成复验：修复相关73项通过；Python全量698 passed、30 subtests passed，0 skipped；前端26项通过；插件TypeScript检查及11项测试通过。19个新增回归已纳入验证。保留1项既有Starlette弃用提示。

Docker仍未完成：docker info连接本机守护进程返回permission denied，不能据此宣称验证镜像已构建或Linux容器回归已通过。没有真实模型调用、正式业务修改、服务器部署或合并。

复验及待完成的容器验证命令：

~~~sh
python -m pytest tests/test_authenticated_runtime.py tests/test_unit_identity.py tests/test_model_extractor.py tests/test_run_control.py -q
python -m pytest -q
node --test tests/*.mjs
npm --prefix harness-plugin run check
npm --prefix harness-plugin test
docker build --platform linux/amd64 -f deploy/Dockerfile.verify -t esg-pr18-verify .
docker run --rm --network none --read-only --tmpfs /tmp:rw,size=512m --cap-drop ALL --security-opt no-new-privileges esg-pr18-verify python -m pytest -q -p no:cacheprovider tests/test_authenticated_runtime.py tests/test_prepare_model_backend.py tests/test_run_control.py tests/test_unit_identity.py
~~~

令牌失效与单位边界问题的新增回归均已通过；验证镜像已补git依赖，但其构建和Linux运行仍待Docker可用环境执行。PR草稿状态保持，实机模型、原会话恢复、linger及固定公网入口仍需独立验收。
