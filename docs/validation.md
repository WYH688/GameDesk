# Game Desk 运行验证

验证时间：2026-12-06 至 2026-12-09。环境为 Windows 主机、Docker Desktop Linux 引擎与 Chrome。各阶段结果单独列出，不累加测试数，也不把旧通关结果作为新改动的现场验证。容器通过 loopback 映射，仅使用独立 Xvfb 输入；既有隔离验证中宿主指针位置在验证前后相同。

## 最新复核：生产 HTTP 400 与部署状态（2026-12-09）

最新轨迹 46 返回 HTTP 400、`upstream_error: Invalid parameters. Please modify and try again.`。19:36–19:39 的受控重放中，原失败请求仍为 400，此前成功请求 44 返回 200，仅在 46 文本末尾追加空格也仍为 400。独立检查未发现具体请求结构、严格 JSON、上下文增长或 PNG 完整性缺陷；服务商仍需用请求编号查明拒绝原因，详见 [HTTP 400 调查](model-http400-investigation.md)。三次重放不执行返回动作，不新增生产模型轨迹或会话调用计数。

本次完整回归为 `465 passed, 1 warning in 67.12s`。实际轨迹 46 经 MockTransport 和临时 MemoryStore 重建后，发送 payload 与存档一致、一次规划只发一个 POST、400 upstream 被标为可重试且诊断保留实际请求编号，报告为 `data/integration/latest-http400-contract-report.json`。测试通过证明本地错误处理契约，不证明持续上游 400 已恢复。

诊断与重试实现已在隔离分支推送，但用户授权的更新和重启命令再次被自动审批以 `blocked by policy` 拒绝，整个命令未执行。只读核对生产仍为 `main@30a309b`、8777 健康且仍由原进程监听。数据库已备份并通过完整性检查，两条游戏会话保持空闲；当前服务尚未加载新诊断及重试设置。

19:45:07 的只读逐表哈希比对确认生产数据库与重启前备份的 7 张业务表内容全部一致，含 2 条会话、80 条消息、20 条会话记忆与 46 条模型轨迹；两库完整性检查均为 `ok`。证据为生产目录的 `data/integration/latest-http400-post-block-preservation.json`。

## 可配置模型重试（2026-12-09）

全局设置增加「模型重试次数」`max_retries`，默认 3、整数范围 0–10，表示首次失败后的额外尝试次数。管理器统一重试可恢复的网络、上游服务及无效决策错误；规划器每次只发送一个请求。此实现替代下文历史阶段的固定 ConnectError 重试策略，HTTP 400 仅对明确的 `upstream_error` 允许重试，不改变格式或上下文。

| 验证 | 已观察结果 | 证据 |
| --- | --- | --- |
| 完整自动化回归 | `465 passed, 1 warning in 46.76s`；警告为既有 Starlette/AnyIO 弃用提示 | 本阶段最终 `pytest -q` 输出 |
| 失败恢复与上限 | 覆盖网络超时、400 upstream、非法 JSON/动作后恢复，0/1/3 次上限、不可重试错误、每次独立调用和轨迹、相同 payload、成功后只执行一次动作 | `tests/test_planner.py`、`tests/test_manager.py` |
| 预算与取消 | 覆盖调用/时间预算、暂停/停止/接管/关闭唤醒等待、指令重新排队、每次决策重置额度和本轮配置快照；轨迹保存期间暂停或超时则取消尚未发送的请求，轨迹为 `cancelled`，调用计数回退 | `tests/test_manager.py`；两个发送前取消回归先失败后通过 |
| 配置与界面 | 后端覆盖默认、0/10 边界、非法值、持久化和规划器参数传递；临时隔离服务中浏览器验证默认 3、保存 0 后刷新仍保留、11 被原生范围校验拦截，浏览器错误日志为空 | `tests/test_settings.py`、`tests/test_server.py` 与本阶段 CUA 观察 |
| 语法与差异 | JavaScript `node --check`、两个调整后的 UI 验证脚本 `py_compile`、`git diff --check` 通过 | 本阶段命令输出 |

本阶段自动化使用临时数据库、假桌面和 MockTransport；浏览器连接 8789 临时服务，未使用真实密钥或会话。临时服务已停止，未启动既有游戏 Agent、未新增真实模型调用。8777 生产进程未重启，因此当前运行服务尚未加载此设置；开发验证不代表已部署。有限重试不能保证解决[HTTP 400 排查](model-http400-investigation.md)中同一请求持续失败的服务商问题。

## 本阶段：结束后等待指令与连接恢复

改动在独立工作树、`codex/gamedesk-waiting-connectivity` 分支验证。正常游戏结果或预算耗尽进入 `waiting`，保留结果、完成事件和总结；等待期间无模型调用。新消息开启新预算、保留原目标，工作线程先释放输入再交接。消息 ID 边界防止超时或上下文溢出的旧消息反复重开预算。`ConnectError` 最多三次连接尝试，间隔 0.25/0.75 秒，保持一次决策、一条轨迹和一次调用预算；其他错误不自动重试。

| 验证 | 本阶段已观察结果 | 证据 |
| --- | --- | --- |
| 完整自动化回归 | phase 提取修复后 343 passed，1 条既有 Starlette/AnyIO DeprecationWarning，最新文档复核 29.96 秒 | 本阶段最新全量命令输出；此前 327/53.23 秒、集成后 327/30.84 秒、developer 修复后 329/54.39 秒为阶段历史，不相加 |
| 连接恢复、脱敏与响应契约 | planner 70 项包含于通过的全量；连接失败后恢复、三次耗尽、仅重试 ConnectError、TLS 原因及凭据脱敏、单引号 URL、developer 请求契约、最终 phase 选择、拒绝旁白及非法 final、无 phase/null 旧回复兼容均覆盖；manager 验证内部重试只计一次调用与轨迹 | `tests/test_planner.py`、`tests/test_manager.py`；developer 请求回归先 2 项失败再通过 |
| 等待与格式设置界面 | 31 项浏览器检查通过，页面错误与意外请求均为 0；等待→发消息→运行→再次等待，Stop/Start/Pause/Resume/Manual、草稿焦点、轮询、390/820 像素布局及 `json_mode` 设置持久化通过 | `data/integration/waiting-ui-verified-report.json`、`waiting-ui-verified.png` |
| 结束交接与关闭恢复 | manager 77 项通过；指令到达最后模型请求、桌面释放或首次观察期间均准确交接一次，停止阻止自动重启，正常关闭保留等待，恢复等待不调用模型，旧消息不循环触发 | `tests/test_manager.py` 与独立审查输出 |
| 设置与 API | settings 与 server 合计 116 项通过；覆盖 `json_mode` 布尔校验、默认值、持久化及规划器参数传递 | `tests/test_settings.py`、`tests/test_server.py`；定向数量与全量有重叠，不相加 |
| 语法与差异检查 | Node `--check` 和 `git diff --check` 通过 | 本阶段命令输出 |
| 真实 TLS 路径 | 同 Python/httpx 路径无认证 `/v1/models` 连续三次返回预期 401，说明当时 TLS 能连到服务；此前曾复现 `UNEXPECTED_EOF_WHILE_READING` | 本阶段现场探测输出 |
| 真实认证差分探测 | 模型列表返回 200，包含配置的 `gpt-6-astra`；最小 Responses 请求 200，完整 GameDesk 请求仅移除 `text` 字段后也为 200，而带 `json_object` 或 `json_schema` 输出格式均为 400 `upstream_error`，确认服务端输出格式参数兼容问题 | 本阶段现场探测输出、`data/integration/connectivity-probe.json` |
| 完整真实 ModelPlanner | `json_mode=false` 时纯文本及带 PNG（55598 字节）的请求均 HTTP 200，轨迹 `success`、结果 `done`、动作数 0，均通过本地决策校验 | `data/integration/connectivity-probe.json`、`data/integration/connectivity-probe-vision.json` |
| 真实 targets 初次验收 | 两次 HTTP 200 均输出普通中文，轨迹为 `invalid_json`，没有执行游戏动作；临时会话已删除，原两个会话未变 | `data/integration/waiting-live-first-failure-report.json` 保留首次失败与清理记录；本机证据文件由 Git 忽略 |
| 决策约束传递差分 | 原顶层 `instructions` 和仅加强该字段、加入完整 JSON 样例都返回普通中文；保持模型、原提示、user 资料与 PNG，只把决策约束改为 `input` 首条 `developer` 消息并省略顶层 `instructions`，得到合法 JSON、`continue` 和一个 click | 本阶段现场差分探针输出；这是请求兼容证据，尚不代表游戏完成 |
| developer 请求首次真实复核 | HTTP 200、响应状态 `completed`，同时包含 `commentary` 与 `final_answer` 两条消息；其中 `final_answer` 已是合法决策 JSON，旧解析器拼接两条消息导致 `invalid_json`，随后按 phase 提取修复 | 本阶段现场轨迹、`waiting-live-report-before-phase-fix.json`、`waiting-live-failed-traces-before-phase-fix.json` |
| 隔离真实 targets 获胜 | 8778 端口、全新数据库、真实模型与 PNG 视觉输入；3 步、3 次调用，全部 HTTP 200/轨迹 `success`，页面可见胜利，最终 `waiting`、`busy=false`、`outcome=won`，无人工动作 | `data/integration/waiting-live-report.json`、`waiting-live-won.png`、`waiting-live-terminal-model.png` |
| 胜利后空闲与指令交接 | 等待 3.16 秒、11 次采样无新增调用或活动；只提交重玩指令自动开启新预算，原目标不变、指令进入模型并标记 processed，一次 restart click、1 步/1 次调用，页面可见重开，预算结束回到 `waiting` | `waiting-live-report.json` 的 `waiting_idle`、`reset_guidance`、`second_round` 及 `waiting-live-restarted.png` |
| 停止与现场清理 | Stop 后发消息保持 queued，3.21 秒、11 次采样无新增调用或活动；临时会话删除成功，隔离数据库原会话数为 0，生产既有会话未变；整轮 131.65 秒 | `waiting-live-report.json` 的 `stopped_idle`、`stopped_guidance`、`cleanup`、`environment` |
| Git 发布与服务边界 | `4df88e7`、`ff34248`、phase 解析修复 `5a43fdb` 已推送 main；隔离游戏验收报告自身未重启生产进程。随后经用户授权，原 8777 服务正常重启加载 `5a43fdb`，与隔离验收分开记录 | 本阶段 Git 输出、`waiting-live-report.json` 的 `environment.production_restarted=false`、`production-activation-report.json` |
| 原服务激活与数据恢复 | 8777 健康、模型配置、Docker 与镜像均正常；两个原会话恢复为 paused/busy=false，目标、预算、结果、步骤与调用数不变，消息、记忆及模型轨迹保留，1280×800 PNG 截图可读；新增模型调用和游戏动作均为 0 | `data/integration/production-activation-baseline.json`、`production-activation-report.json`；时间戳按同一 UTC 时刻比较 |

为处理确认的格式兼容问题，新增默认开启的 `json_mode` 配置及全局设置开关。当前本地配置为 `json_mode=false`，省略 `text` 请求字段；严格本地决策校验仍保持，没有加入 HTTP 400 自动重试。零动作探针成功后，真实游戏暴露了顶层 `instructions` 未正确生效的问题；修复把同一决策约束移入 `developer` 输入消息，仍使用 Responses API，不更换模型，也不对格式错误自动重试或回退。后续响应已在 `final_answer` 返回合法 JSON，旧解析器拼接不同 phase 文本导致失败；现在明确只取 assistant/final_answer，缺失或非法 final 仍拒绝，旧无 phase 回复继续兼容。最终真实验收在隔离服务通过，不把较早的失败或探针写成通关证据。

自动化使用临时数据库、假桌面和 MockTransport；`verify_waiting_ui.py` 自建临时静态服务，所有 API 由夹具拦截，未知网络请求被阻止，不访问真实会话、密钥或模型。真实认证探针与隔离游戏验收独立于自动化，使用现有配置和进程内密钥，不向生产原会话发送动作。Docker Engine 28.4.0 可用；两个既有容器的失效 Xvfb/Chromium 锁已备份移开，临时驱动启动文件已还原，容器就绪。真实验收验证了本次 targets 示例及等待交接行为，不代表任意网页游戏都能通关；本机报告和截图由 Git 忽略，文档保留其路径与观察结果。

## 本阶段：切换至 OpenAI Responses API

当时规划器改为请求 Responses API，使用顶层 `instructions`、`input_text`、可选的 `input_image`、JSON 对象输出格式和 `max_output_tokens`；当前已改为 `developer` 输入消息，修复证据见前一节。解析标准 `output_text` 简写字段，并兼容 `output` 消息中的文本内容项。主机根自动映射到标准 `/v1/responses`，误填结尾 `/v1/models` 时会规范化为 `/v1/responses`，自定义代理路径会保留。自动化只用 MockTransport，不调用真实模型，也不读取或修改生产密钥。

| 验证 | 本阶段结果 | 证据 |
| --- | --- | --- |
| Planner 请求/响应回归 | 18 项 planner 测试通过；验证 Responses endpoint、主机根路径规则、请求字段、PNG 与两种标准回复文本结构 | `tests/test_planner.py`，本阶段定向执行 |
| 全量测试 | `pytest -q`：256 passed，1 条既有 Starlette/AnyIO 弃用警告，44.20 秒 | 本阶段最终全量执行输出 |
| 语法与轨迹界面 | Node `--check`、Python `py_compile` 通过；轨迹界面 6 项检查通过，无页面错误、意外 API 或写入 | `data/integration/model-traces-ui-report.json` 与本阶段命令输出 |

## 本阶段：模型请求与回复轨迹

本阶段为每次模型调用保存所属对话的请求 JSON、单独存储的游戏 PNG、原始响应、HTTP 状态和错误类型，并在「活动」页提供按需查看。密钥与请求头不落库；响应若回显配置密钥或常见 Authorization Bearer/Basic 值，会在首次写入轨迹前脱敏。轨迹不进入记忆或之后的规划上下文，并随所属对话删除。

| 验证 | 本阶段已观察结果 | 证据 |
| --- | --- | --- |
| 全量自动化测试 | `pytest -q`：251 passed，1 条既有 Starlette/AnyIO 弃用警告，47.73 秒 | 本次最终全量执行输出 |
| 语法检查 | Node `--check` 与后端、验证脚本 `py_compile` 通过 | 本次命令输出 |
| 轨迹浏览器夹具 | 6 项检查通过；摘要顺序、延迟详情/截图、回复安全显示、切换会话隔离及 1600/820/390 像素布局均通过；API 写入、意外请求和页面错误均为 0 | `data/integration/model-traces-ui-report.json` |
| 凭据回显回归 | 合成 API 密钥及 Bearer/Basic 响应回显在首次与最终轨迹写入时均被脱敏，其他诊断文字保留 | `tests/test_planner.py` |
| 规格与集成审查 | 后端和活动页实现按设计检查；修复了响应回显配置密钥的持久化风险 | 独立审查及本次定向回归 |

浏览器夹具仅加载本机前端文件，全部 `/api/**` 请求均由本地合成夹具拦截；它不访问真实会话、配置、密钥或模型。自动化不调用真实模型，所有持久层测试使用临时 SQLite 数据库。截图和游戏请求上下文可能包含本地游戏内容，并按会话保留到删除。

## 本阶段：对话内游戏记忆隔离

本阶段按「每段对话对应一个小游戏」验证规则、笔记、策略和每局总结的会话归属。同 URL 的新对话独立；继续、开始新一轮和恢复同一对话保留自身记忆。模型配置与新会话预算默认值仍为全局设置。当前全量测试为 218 passed，下文 185 项等结果均属于上一阶段；不同验证的数量不相加。

后端验证使用临时数据库及假桌面、假规划器，覆盖创建文字、规则网页和模型发现规则的同 URL 隔离；笔记与策略隔离；外部会话记忆 ID 的编辑、删除返回 404；持久化恢复；会话删除清理；历史 URL 记忆排除与旧 API 返回 410。当前接口是 `/api/sessions/{sid}/memory` 及其单条路径，规范化 `game_id` 仅作为 URL 元数据。

旧 `memories` 表保留为归档，新增 `session_memories` 按会话 ID 保存活动记忆；不自动导入旧记录，不因某个 URL 只有一个现存会话而推断归属，也不从事件重建。旧会话的 `memory_scope_notice` 仅提示重新提供本游戏规则；成功保存 `kind=rule` 或 `kind=rules` 后清除并持久化该提示，失败保存及普通笔记不会清除。初始化标记避免删除规则或重启后重新导入或提示。删除会话移除其记忆、每局总结、消息与事件，保留其他会话及旧归档。

浏览器脚本 `verify_rules_scope_ui.py` 对所有 `/api/**` 使用夹具，检查「目标与规则」中的「本游戏规则」输入及「仅用于当前对话的游戏」提示、同 URL 对话隔离、规则增改删、保存失败保留草稿、延迟响应与切换草稿、安全文字显示、焦点及轮询保护。新增、编辑与删除规则从下一次规划边界生效；已发出的模型请求保留捕获的规则上下文。它只加载本机前端文件，不访问真实会话、配置、密钥或模型，也不需要 Docker。

规划上下文过滤过去决策中的结构化 `rules`、`memory`、`thought`，完成事件中的 `summary` 和助手进度消息；完成消息不再复制最后一次决策的经验或思路。记忆检索会把旧格式的管理器每局总结裁剪为目标、结果、步骤和调用次数元数据，保留普通每局总结。规划提示将当前会话存储记忆作为权威来源，提醒旧历史和进度可能过时，不得恢复已编辑或删除的规则。原始事件与消息仍完整保存在数据库并显示在界面；投影只限制发送给规划器的上下文。

| 验证 | 本阶段已观察结果 | 证据 |
| --- | --- | --- |
| 全量自动化测试 | `pytest -q`：218 passed，1 条既有 Starlette/AnyIO 弃用警告，耗时 49.23 秒；包含旧版管理器局总结路径的参数化投影回归 | 本阶段最终全量执行输出 |
| 语法检查 | Node JavaScript 语法检查及 `scripts/verify_memory_polling_ui.py` 的 `py_compile` 通过 | 本阶段命令输出 |
| 规格审查 | 后端及界面规格审查通过 | 独立规格审查结果 |
| 最终质量复查 | 通过，无阻塞问题；独立 6 项重点回归通过，耗时 2.79 秒，1 条既有弃用警告 | 独立质量复查与重点回归输出；与全量测试有重叠，不相加 |
| 规则界面夹具 | 9 组检查通过；包括保存成功后延迟详情刷新期间切换对话的竞态；页面错误与意外 API 均为 0 | `data/integration/rules-scope-ui-verified-report.json` |
| 设置界面夹具复核 | 14 个场景、61 项检查通过 | `data/integration/settings-ui-report.json` |
| 长标题响应式复核 | 12 项检查通过；390、820、1600 像素宽度无水平溢出，页面错误为 0 | `data/integration/title-ui-verified-report.json` |
| 规则布局目视复核 | 已检查 1600 像素桌面与 390 像素手机截图，规则输入位于视口内 | [桌面](../data/integration/rules-scope-ui-1600.png)、[手机](../data/integration/rules-scope-ui-390.png) |
| 真实记忆维护复核 | 3 项检查通过，页面错误为 0 | `data/integration/memory-ui-report.json` |
| 记忆轮询与编辑 | 18 项检查通过；真实记忆未变化，页面错误为 0；记忆卡片轮询与修改由夹具拦截 | `data/integration/memory-polling-ui-report.json` |
| 正常启动与真实隔离冒烟 | 正常 `start.ps1` 重启后 12 项检查通过，健康与模型配置状态为真，Docker 28.4.0 及镜像可用；原有两个会话均空闲；临时笔记仅属当前会话，外部编辑删除返回 404，旧接口为 410 且仍校验写令牌 | `data/integration/conversation-scope-live-report.json` |
| 生产数据清理核对 | 14 条旧归档记录与原始 SHA-256 指纹完全一致；临时笔记已清理，活动记忆存储恢复原样；新增模型调用与新会话均为 0 | `data/integration/conversation-scope-live-report.json`、`data/integration/conversation-scope-baseline.json` |

本阶段没有新增通关运行。轮询验证曾因 noVNC 请求保持挂起而使 Playwright `networkidle` 等待超时；脚本现以 DOM、当前会话和记忆卡片的就绪状态继续验证，不等待查看器网络空闲。调试期间保留了 networkidle 失败报告与 held-viewer 诊断，最终 18 项通过结果见表中报告。

## 既有真实游戏与桌面验证

| 验证 | 观察结果 | 证据 |
| --- | --- | --- |
| 桌面镜像 | `virtual-game-agent:local` 构建成功；Docker Engine 28.4.0 | `/api/health` 报告引擎及镜像可用 |
| 鼠标游戏 | 模型阅读页面规则并按顺序点击 1 到 5；3 步、3 次调用，0 次失误，页面显示胜利 | [目标游戏画面](../data/integration/targets-latest.png)，`data/integration/targets-session.json` |
| 键盘游戏 | 模型使用方向键操作 2048；8 步、9 次调用、约 104 秒，合成 32 方块并按可见结果报告完成 | [2048 完成画面](../data/integration/2048-won.png)，`data/integration/2048-result.json` |
| 双桌面隔离 | 桌面 A 的鼠标输入启动 A 游戏；B 的 DOM 文字和完整 PNG 字节保持不变；宿主指针位置未变化；未鉴权驱动请求返回 401 | `data/integration/isolation.json` |
| 浏览器查看 | Chrome 中的实际控制台连接 noVNC，解码出 1280 × 800 帧；默认 `view_only=1` | [真实控制台截图](../data/integration/console-live.png)、[桌面画面](../data/integration/viewer-live.png)、`data/integration/ui-live-report.json` |
| 人工接管 | 临时桌面从只读切到 `view_only=0`；通过 noVNC 画布点击开始按钮后，容器中的目标游戏状态改变；验证结束后删除临时桌面 | [接管画面](../data/integration/manual-live.png)、`data/integration/manual-live-report.json` |
| 历史跨会话记忆复用（已停用） | 旧版创建相同游戏 URL 的新桌面，自动检索原会话保存的 5 条规则和 2 条局记录；仅为旧版行为证据，当前对话隔离不复用这些记录；临时桌面随后删除 | `data/integration/memory-reuse.json` |
| 记忆维护 | 真实控制台新增临时 HTML 样式字符串，安全显示；可编辑、删除，浏览器无页面错误 | `data/integration/memory-ui-report.json` |
| 当时的自动化测试 | `pytest -q`：49 passed，1 条 Starlette/AnyIO 弃用警告 | 真实游戏验证阶段的原始回归结果，不代表当前工作台最终测试数 |

## 上一阶段：对话工作台与设置回归

上一阶段验证会话消息队列、预算与模型快照、设置与密钥边界，并使用既有桌面检查界面；不以新的通关结果替代上表。当时后端通过正常生产 `start.ps1` 重启，`127.0.0.1:8777` 健康，两条既有集成会话已恢复。设置接口已确认只公开 DPAPI 来源状态。生产设置和密钥未被该阶段验证替换或清除。

该阶段清理检查中，会话列表仅保留原来的两个集成会话，均为 `busy=false`，没有遗留临时桌面；健康接口返回 `ok=true`、`model_configured=true`。

| 验证 | 已观察结果 | 证据 |
| --- | --- | --- |
| 后端阶段全量测试 | Task 5 完成时 `pytest -q`：177 passed；属于前端完成之前的中间结果 | 后端阶段测试输出 |
| 独立重点回归 | 88 项通过，覆盖消息、预算、设置与相关 API；仍有既有 Starlette/AnyIO 弃用警告 | 独立审查执行输出；与全量测试有重叠，不相加 |
| 设置单元测试 | 55 项设置测试通过 | `tests/test_settings.py` 阶段测试输出 |
| Windows DPAPI 初步验证 | 使用临时合成密钥完成真实当前用户 DPAPI 加密、解密与清除；确认禁用标记存在 | `data/integration/settings-dpapi-report.json` |
| 设置与启动持久化 | 最新执行退出码 0，31 项检查全部通过，`failed_checks=[]`，`real_credentials_modified=false` | `data/integration/settings-live-report.json` |
| 同轮模型快照修正 | 6 项新增回归及 38 项 manager 测试通过；独立规格与质量审查通过 | `tests/test_manager.py`；覆盖暂停、人工接管、全局密钥清除、重新开始及进程恢复边界 |
| 修正后阶段全量测试 | `pytest -q`：184 passed，1 条既有 Starlette/AnyIO 弃用警告 | 设置 UI 完成前的中间结果；该阶段最终结果见下一行 |
| 上一阶段最终自动化测试 | `pytest -q`：185 passed，1 条既有 Starlette/AnyIO 弃用警告，耗时 27.99 秒；Node JavaScript 语法检查通过 | 设置 UI 稳定后的该阶段全量执行输出，不代表本次对话隔离结果 |
| 对话工作台 | 34 项 Chrome 检查通过，页面错误为 0 | `data/integration/conversation-ui-report.json` |
| 实时桌面查看 | 4 项检查通过，页面错误为 0 | `data/integration/ui-live-report.json` |
| 真实记忆维护 | 3 项检查通过，页面错误为 0 | `data/integration/memory-ui-report.json` |
| 真实人工接管 | 2 项检查通过，页面错误为 0 | `data/integration/manual-live-report.json` |
| 设置界面夹具 | 14 个场景、61 项检查通过，所有 `/api/**` 请求均被拦截，页面错误为 0 | `data/integration/settings-ui-report.json` |
| 长标题响应式布局 | 12 项检查通过；390、820、1600 像素宽度下长标题与桌面工具均无水平溢出，页面错误为 0 | `data/integration/title-ui-verified-report.json` |

模型配置在同一轮的暂停、人工接管与继续之间保留快照，即使期间清除了全局密钥也可使用该轮已经捕获的规划器继续；重新「开始 Agent」使用当前设置。控制服务重启后根据当前有效配置重建。该行为在上一阶段完成后端修正与独立回归，本次会话记忆隔离保持这一边界。

`verify_settings_live.py` 使用临时配置、临时 SQLite 数据库和合成密钥，经 TestClient 请求实际设置 API。它调用默认 Windows PowerShell DPAPI，并复制真实 `start.ps1`，仅把服务器启动调用替换为临时启动探针，以验证自有密钥重启、清除后抑制相邻旧路径、以及旧路径可用的正向对照。上一阶段的 31 项检查还覆盖安全的 422 校验响应、DPAPI 持久化失败的通用 500、环境变量覆盖的 409、公开响应与日志不包含合成密钥明文，以及临时文件清理。它不修改生产凭据，不创建桌面，也不请求模型。

## 请求超时与重试

2048 第一次实验在当时 45 秒的模型 HTTP 限时中遇到读取超时。控制台记录该次错误，未执行未返回的模型决策；重启服务后，桌面与游戏记忆恢复为暂停状态。将 `request_timeout` 调到 90 秒后继续同一局，模型在剩余预算内完成 32 方块目标。最终 2048 统计包含失败轮次之前的 2 步、3 次调用与约 60 秒运行时间，因此 8 步和 9 次调用包含这次继续运行。

## 可复核命令

在项目目录运行：

```powershell
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe scripts\verify_live.py inspect
.\.venv\Scripts\python.exe scripts\verify_conversation_ui.py
.\.venv\Scripts\python.exe scripts\verify_ui_live.py
.\.venv\Scripts\python.exe scripts\verify_memory_ui.py
.\.venv\Scripts\python.exe scripts\verify_manual_live.py
.\.venv\Scripts\python.exe scripts\verify_settings_live.py
.\.venv\Scripts\python.exe scripts\verify_settings_ui.py
.\.venv\Scripts\python.exe -m py_compile scripts\verify_memory_polling_ui.py
.\.venv\Scripts\python.exe scripts\verify_memory_polling_ui.py
.\.venv\Scripts\python.exe scripts\verify_title_ui.py
.\.venv\Scripts\python.exe scripts\verify_rules_scope_ui.py
.\.venv\Scripts\python.exe scripts\verify_conversation_scope_live.py
.\.venv\Scripts\python.exe scripts\verify_waiting_ui.py
```

`verify_live.py provision` 会创建两个新会话；`start` 会向模型发送请求；`status` 保存当前画面及结果。工作台、设置与本次对话记忆隔离阶段均未运行新的模型 `start`。

| 脚本 | 依赖与真实操作边界 |
| --- | --- |
| `verify_conversation_ui.py` | 依赖已启动的本机控制台、Docker、Chrome 与 `data/integration/sessions.json` 中的会话；向既有会话加入排队指令，不开始 Agent |
| `verify_ui_live.py` | 依赖同一真实环境与会话，连接 noVNC 验证桌面帧，不调用模型 |
| `verify_memory_ui.py` | 依赖同一真实环境与会话，新增、编辑、删除临时记忆，不调用模型 |
| `verify_manual_live.py` | 依赖本机控制台、Docker 和 Chrome；自行创建临时桌面，实际接管与输入后清理，不需要既有集成会话，也不调用模型 |
| `verify_settings_live.py` | 可独立于运行中的控制台执行；依赖 Windows PowerShell DPAPI 与 Python 依赖，配置、合成密钥、启动探针和数据库均位于临时目录，不修改生产设置或凭据 |
| `verify_settings_ui.py` | 依赖可加载前端文件的本机服务、Python Playwright 与 Chrome；所有 `/api/**` 请求均使用显式夹具，不读写真实配置、密钥、模型或会话，不需要 Docker |
| `verify_memory_polling_ui.py` | 依赖本机控制台、Chrome 与集成会话资料；读取真实会话与记忆基线，以 DOM、会话和记忆卡片就绪状态定位页面，界面记忆请求由夹具拦截，所有持久写入被阻止，结束时比对真实记忆未变化。noVNC 连接可能持续挂起，因此不等待全页网络空闲；保留的调试材料包括 `memory-polling-networkidle-red-report.json` 与 `memory-polling-held-viewer-report.json`，最终结果在 `memory-polling-ui-report.json` |
| `verify_title_ui.py` | 依赖可加载前端文件的本机服务、Python Playwright 与 Chrome；全部 API 响应被夹具拦截，不请求真实会话、模型、设置或记忆，不需要 Docker；默认输出 `title-ui-verified-report.json` |
| `verify_rules_scope_ui.py` | 依赖可加载前端文件的本机服务、Python Playwright 与 Chrome；全部 `/api/**` 响应被夹具拦截，验证同 URL 对话的规则隔离、增改删、失败及延迟保存、草稿切换、安全文字与轮询；不读写真实会话、模型、配置或记忆，不需要 Docker |
| `verify_conversation_scope_live.py` | 依赖已启动的本机控制台、Docker 与原有会话；核对健康、会话和旧归档指纹，临时新增、编辑、删除笔记并在清理后比对存储，验证外部会话 404、旧接口 410 与写令牌；不创建桌面、不修改配置或凭据，也不调用模型 |
| `verify_waiting_ui.py` | 自建临时本机静态服务；依赖 Python Playwright 与 Chrome，全部 API 拦截且阻止未知网络请求；不依赖应用服务、Docker、真实会话、配置、密钥或模型 |

## 范围

2048 验证目标是达到 32 方块，未尝试完整合成 2048；鼠标示例是确定性的五目标游戏。这些结果证明模型观察、规则记忆、键盘/鼠标输入、暂停后恢复及可视化链路工作，不代表任意网页游戏都能成功通关。游戏自身兼容、登录/验证码、WebGL、反作弊与高频动作仍需逐站评估。
