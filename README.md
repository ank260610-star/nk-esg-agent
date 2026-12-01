# ESG Agent · 企业环境信息披露质量评估智能体

“智金未来”金融智能体挑战赛小组项目。第一版聚焦碳排放、能源、水资源六项指标，提供原文证据追溯、跨年可比性核查、自建披露质量评分与人工复核。评价对象是选定环境信息的**披露质量**，不是完整 ESG 评级、企业经营质量或投资价值。

## 当前进度

截至 2026-12-01，PR #17 已合并到 main（合并提交 `0d51884`）；当前 codex 还包含待审核的部署与运行控制更新。前端采用 HTML/CSS、少量 JavaScript 与 FastAPI/Jinja2，已接入业务后端及后台 Harness 宿主。

| 模块 | 已实现行为 |
|---|---|
| 报告上传 | 正式PDF上传页、用户归属任务创建、持久同键重放、文件与页数校验；上传后进入任务启动分析 |
| 业务工作台 | 真实处理步骤与计数、运行取消、单一指标复核入口、下一步待办定位、检查项复核、资料不足记录与历史 |
| 多报告年度对比 | 同账号、同企业的多年度报告任务汇总为六指标表与柱形图；保留来源、复核与冲突，不自动换算单位或计算同比，见[使用说明](docs/annual-comparison.md) |
| 证据与计算 | 登记 PDF 的物理页定位、持久解析与检索、六项指标校验、跨年比较、后端确定性评分 |
| 业务一致性 | SQLite 持久化、任务版本、写入幂等、审计、派生结果与旧导出失效 |
| Agent 接入 | 十个任务级领域工具、后台 SDK 宿主、人工复核暂停、原 session_id 恢复、有限制完成状态 |
| 模型预算 | 主 SDK 与提取模型共用费用台账；默认额度 0、默认 5 元检查点、10 元硬上限；用量不确定时保留预留并暂停 |
| 导出 | Markdown/CSV/JSON；新 Agent 导出绑定已认证运行发起人；无可信归属时拒绝下载；历史产物支持逐条证据限定迁移 |
| 私有内测 | Caddy 登录与可信代理身份、任务归属校验、持久业务副本、PDF 和导出下载 |

代码合并不等于部署更新或最终交付验收。部署版本、公网实机验收和真实模型运行证据须分别留档；仓库自动测试不能代替这些记录。新归属逻辑不会自动修复既有导出，旧产物需备份、逐条核对证据、预演后再限定迁移。

当前代码最近验证记录为 **Python 679 passed、30 subtests passed、0 skipped；Node 前端 26/26**，见[分析后的复核指引](docs/review-workflow.md)。运行控制的历史验证见[原记录](docs/run-progress-cancel.md)。核心目标选择的历史验证见[原记录](docs/validation/target-selection-2026-11-30.md)。上传与分析衔接的历史验证见[原记录](docs/validation/pdf-upload-2026-11-29.md)。归属专项 21 项及迁移限制见[导出归属审核记录](docs/validation/export-ownership-2026-11-29.md)。这些是对应代码版本的离线验证结果，不表示运行中的服务已升级。

## 本地快速体验

环境：Python 3.11 或以上；完整插件联调另需 Node.js 22 或以上。以下命令从仓库根目录执行。

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -e '.[dev]'
.venv/bin/python scripts/preview_business_fixture.py --port 8767
```

打开[离线业务工作台](http://127.0.0.1:8767/?task_id=offline_browser_fixture)，可体验指标确认、修正、复核历史、PDF 查看及导出。该入口使用明确标识的合成企业数据和临时数据库，不加载 SDK、不调用模型；退出进程后临时数据清除。Windows 将 `.venv/bin/python` 替换为 `.venv\Scripts\python.exe`。

需复现“提交成功但响应不确定”场景时，使用 `--uncertain-first` 启动夹具；页面保留原请求并支持显式同键核对，不能把网络错误直接视为业务回滚。

## 持久业务服务与 Agent

业务应用入口为 `backend/src/esg_app/main.py:create_app`。已有可信任务数据库时，指定该数据库后启动：

```sh
ESG_DATABASE_PATH=/绝对路径/task.sqlite3 \
  .venv/bin/python -m uvicorn esg_app.main:create_app --factory \
  --app-dir backend/src --host 127.0.0.1 --port 8000
```

浏览器访问 `http://127.0.0.1:8000/reports/new`，上传PDF并创建任务；也可直接打开 `http://127.0.0.1:8000/?task_id=你的任务ID`。数据库、登记的 PDF 和产物目录需要配套保留；空库不会自动生成真实企业任务。上传本身不调用模型，进入任务后点击“启动分析”才使用已配置的宿主与预算，详见[上传与分析说明](docs/upload-analysis.md)。原独立前端演示仍可通过 `esg_app.frontend_demo:app` 启动，其预设分析结果不作为业务验收依据。

启用真实 Agent 前须另外安装 `.[harness]`，构建插件并准备独立 SDK home/workspace。SDK/runtime 锁定 `0.2.2rc2`；操作步骤见[SDK 接入说明](docs/live-integration.md)，当前预算配置以[共享预算说明](docs/model-budget.md)为准。较早接入文档中的“指标确认未实现”“预算尚未统一”等进度描述属于历史记录，应以本 README 及对应专项验证记录为准。

真实调用需要已授权额度、显式预算台账及配置，不能仅因配置了 API Key 就放行。缺失用量、异常响应或不完整流式终态均保留费用预留并进入 `waiting_budget`，核对后才继续原会话。费用台账是保守准入上界，不是供应商实际账单；价格策略有有效期，详见[预算说明](docs/model-budget.md)。

运行状态含义：

- `waiting_review`：等待正式人工复核，不能当作完整分析完成。
- `waiting_budget`：费用核对或授权暂停，保留原 session_id。
- `completed_with_limitations`：核查流程结束但仍存在使用限制，不代表全部事实已确认，也不保证存在最终分数。

## 公网部署与交付

使用[受保护公网内测操作手册](docs/private-beta.md)准备 owner 绑定的数据副本、配置、预检与 Docker Compose 服务。公网入口经 Caddy 认证并注入可信代理身份；后端端口不得直接公开，本地调试用 X-User/cookie 不能当作公网认证。

公网内测默认保持模型额度 0。发布前备份数据库、产物、PDF、manifest 及配置，保留上一版镜像；部署后验证未登录/错误密码拒绝、正确账号访问、跨账号隔离、复核保存、PDF、三格式导出和重启持久性。升级代码和迁移历史导出是两个独立步骤；迁移必须先预演并核对结果，不能为恢复链接重新运行模型。

## 架构与职责

```mermaid
flowchart TD
    U[用户] --> W[FastAPI/Jinja2 工作台]
    W --> S[后台 SDK 宿主]
    S --> H[Harness：任务编排与解释]
    H --> P[十工具插件：固定接口适配]
    P --> B[Python 后端：解析、检索与提取]
    B --> V[确定性校验、比较与评分]
    V --> H
    W --> R[原文证据与人工复核]
    R --> B
```

插件负责传输，不决定评分或直接修改人工复核结论。后端维护证据、指标提取与规则、持久状态、版本、审计和评分；主智能体调用受控工具并解释结果。人工修正和资料不足处置通过正式用户接口入库。

| 目录 | 用途 |
|---|---|
| `backend/src/esg_app/` | FastAPI/Jinja2 业务服务、SDK 宿主、证据、复核、计算和导出 |
| `harness-plugin/` | Harness 十工具适配与插件测试 |
| `contracts/` | 工具契约、Schema 及明确标识的示例 |
| `rules/` | 六指标词典及自建披露评分规则 |
| `scripts/` | 离线夹具、SDK 准备、业务副本预检及受控迁移 |
| `deploy/` | Docker Compose、Caddy 与配置模板 |
| `tests/` | Python、跨语言桥和前端验证 |
| `docs/` | 接入、协作、部署、专项验收及历史记录 |

## 开发与验证

完整离线回归需安装可选 SDK/runtime 依赖并先构建插件，确保跨语言桥可以执行：

```sh
.venv/bin/python -m pip install -e '.[dev,harness]'
npm --prefix harness-plugin ci
npm --prefix harness-plugin run check
npm --prefix harness-plugin run build
npm --prefix harness-plugin test
.venv/bin/python -m pytest -q
node --test tests/test_business_client.mjs tests/test_frontend_data.mjs tests/test_page_submit_recovery.mjs tests/test_report_upload.mjs tests/test_run_cancel_client.mjs tests/test_review_navigation.mjs
```

跨语言桥与预算网关测试需允许监听本机回环地址；测试使用合成提供器，不需要真实模型额度。只有本地依赖及运行环境齐全，才能复现全部检查；跳过项、缺失依赖和实机未验收范围应在交付记录中说明。

Codex 固定使用 `codex` 分支，向 `main` 提交 PR；合并后继续复用该分支。修改前检查分支与工作区，保留队友改动；提交前审核完整 PR 差异与受影响模块，并运行必要验证。需求与协作入口见[项目需求](项目需求文档.md)、[协作约定](docs/COLLABORATION.md)和[接口说明](contracts/README.md)。

## 评价与资料边界

[核心碳目标选择对话](docs/target-selection.md)会列出当前PDF的原文候选，由用户明确选择后保存到当前任务；智能体提示词及T01—T04使用同一选择。候选是规则线索，可能遗漏或重复，需核对原件；不自动选目标、不把选定等同于检查已满足。

业务工作台现增加企业判断与金融研究建议：从有效、人工确认且可比的环境指标生成趋势说明、条件性金融影响、具体核查动作与补充资料清单，Markdown/JSON 同步导出。披露分不用于推断绿色程度；年报财务字段、项目收益及同行基准尚未结构化接入，转型潜力保留待验证状态。详见[企业判断与金融研究建议](docs/financial-insights.md)。

新增[绿色声明与漂绿风险线索核查](docs/green-claims.md)：自动提取已解析正文中的声明候选，核对已确认指标，展示原文、支持证据、替代解释和后续核查动作；区分潜在不一致、未来目标、范围及证据待核对。功能是报告内部规则筛查，未检出不代表无风险，不作漂绿认定。

缺失不是 0，检索失败不是未披露，内部资料无法取得时应保留 unknown 与使用限制，不能为了流程闭环改成已满足。只有评分规则要求的适用项均得到可判断结论时才产生最终分数；覆盖不足时保留覆盖率和区间，不能把未知包装成完整评级。详见[核查与使用限制](docs/review-uncertainty.md)。

公开报告按[来源清单](docs/DATA_SOURCES.md)自行下载。完整 PDF、业务数据库、真实会话、密钥及审核账号不提交 Git。本仓库暂未授予统一开源许可；第三方代码复用需核对原许可证，项目公开及许可由小组决定。
