# 2048 模型 HTTP 400 排查（2026-12-09）

## 最新复核：轨迹 44–46（北京时间 19:27–19:39）

本节记录后续的新失败，下文保留轨迹 29 的历史调查。两次调查不能合并成同一次请求：轨迹 29 的末尾空格对照曾成功，最新轨迹 46 的同类对照仍失败，追加空格不是有效修复。

生产数据库中，轨迹 44 在 19:27:58 完成并返回 HTTP 200；45 在 19:28:01 返回 HTTP 400、`upstream_error: Upstream request failed`；最新 46 在 19:31:02 返回 HTTP 400，响应为：

```json
{"error":{"message":"Invalid parameters. Please modify and try again.","type":"upstream_error"}}
```

独立只读复核确认，44、45、46 的模型、端点、developer 提示、消息结构与顶层字段一致，`max_output_tokens=2048`，均未发送 `text.format`。外层请求及内部上下文 JSON 严格解析通过，没有重复键、非有限数、非法控制字符或 Unicode surrogate；文本约 6.3–7.1 KB、上下文深度为 6，没有递归膨胀。三张截图均为合法的 1280×800 RGB8 PNG，CRC、zlib、扫描行、过滤器及文件终止检查通过。变化是正常的棋盘、滚动历史、消息状态与截图时间，没有找到具体的客户端参数错误。

受控重放恢复数据库中独立保存的真实 PNG，只请求模型、不执行返回动作，不新增生产会话轨迹或调用计数：

| 请求及北京时间 | 结果 | 服务商请求编号 |
| --- | --- | --- |
| 完全重放最新失败请求 46，19:36:42–19:37:15 | HTTP 400，`upstream_error`、`Invalid parameters. Please modify and try again.`，33.304 秒 | `62d937a2-a8bf-4cd3-94f5-fbc8a63b08a5` |
| 完全重放此前成功请求 44，19:37:44–19:37:56 | HTTP 200，合法决策，12.069 秒；返回的 3 个动作未执行 | `1751416a-4c39-4717-8918-9ff958cab8d5`（响应头首项） |
| 46，仅在 `input_text` 末尾追加一个 ASCII 空格，19:39:12–19:39:15 | HTTP 400，`upstream_error: Upstream request failed`，2.575 秒 | `d3baf591-9650-490a-a2f6-af0aa0f43386` |

这说明网关或其上游在本轮实验中持续拒绝这组请求，同时仍能处理成功对照。`Invalid parameters` 是服务商返回的通用错误信息，未指出具体字段；目前不能据此确定实际无效参数，也不能声称已消除服务商故障。下一步需要服务商使用失败与成功请求编号查询内部拒绝原因。证据文件位于生产目录忽略版本控制的 `data/integration/http400/latest46-exact.json`、`latest44-control.json`、`latest46-space-control.json`，未保存明文密钥。

### 本地补丁验证与当前部署状态

- 诊断补丁 `853e227` 和可配置重试补丁 `79c0591` 已推送到 `codex/gamedesk-waiting-connectivity`。默认额外重试 3 次，HTTP 400 仅在明确返回 `error.type=upstream_error` 时允许有限重试；持续失败仍会在预算或重试上限结束。
- 最新完整回归为 `465 passed, 1 warning in 67.12s`，警告为既有 Starlette/AnyIO 弃用提示；本次复核未再改动实现代码。
- 用实际轨迹 46 在 `MockTransport` 与临时 `MemoryStore` 中重建：发送 payload 与存档逐字段一致、一次规划调用只发一次 POST，捕获的 400 被标记为 `retryable=True`，诊断保留错误类型、错误信息和请求编号，轨迹终结为 `http_error`。报告为隔离工作树的 `data/integration/latest-http400-contract-report.json`；此验证不调用真实模型或修改生产数据。
- 生产数据库已通过 SQLite backup 备份为 `data/backups/pre-retry-activation-20261209T114059Z.sqlite3`，完整性检查为 `ok`；19:40:58 保存的会话、消息、记忆、轨迹及截图基线可供后续部署比对。两条会话均空闲，2048 为 `error`、1 次调用、0 步，targets 为 `manual`、2 次调用、0 步。
- 用户已明确授权更新、重启和验证，但更新与重启命令被自动审批再次以 `blocked by policy` 拒绝，没有执行。随后只读确认生产 checkout 仍为 `main@30a309b`、工作区干净，8777 仍由原进程提供健康服务。因此诊断和重试补丁尚未在生产生效，不能将开发测试报告作为部署完成或上游错误恢复的证据。
- 19:45:07 将当前数据库与上述备份进行只读逐表内容哈希比对，7 张业务表全部一致，包括 2 条会话、80 条消息、20 条会话记忆与 46 条模型轨迹；两库完整性检查均为 `ok`。报告为生产目录的 `data/integration/latest-http400-post-block-preservation.json`。

## 历史调查：轨迹 29 的结论与边界

此前 `2048 live verification` 的轨迹 29 在第 7 次模型调用失败，已执行 6 步。失败发生在模型服务返回 HTTP 响应时，尚未进入 JSON 决策解析或桌面动作执行。

服务地址为 `https://api.aijws.com/v1/responses`，模型为 `gpt-6-astra`。失败轨迹为 29，原始响应是：

```json
{"error":{"message":"Upstream request failed","type":"upstream_error"}}
```

同一请求的多次重放仍失败，而仅在用户文本末尾追加一个 ASCII 空格后就成功；追加前后的文本解析为完全相同的 JSON 对象。因此，现有证据指向网关或其上游对请求内容的处理问题，不能将这次 400 解释成 GameDesk 决策字段、截图格式或 JSON 模式不兼容。缓存、路由及真实上游拒绝原因之间的区别，需要服务商用请求编号查询内部日志。

## 请求与图片检查

- 轨迹 24–28 在生产调用时成功，均使用相同模型、端点与请求字段。
- 28 与 29 的顶层字段均只有 `model`、`input`、`max_output_tokens`。`json_mode=false` 已生效，没有 `text.format`。
- `developer` 消息及目标、记忆相同；变化是当前棋盘文字、滚动历史及移除最老的一条对话。
- 29 的用户文本比 28 短（9426 对 9513 字符），没有历史递归膨胀。
- 两张截图均为合法的 1280×800 RGB8 PNG，签名、所有块 CRC 与 zlib 解压检查通过。
- 重放使用 SQLite 中独立保存的截图 BLOB 恢复 data URL；没有把轨迹 JSON 中的脱敏占位文字当成图片发送。

## 受控重放

下面的实验只调用模型，不执行返回动作、不启动游戏 Agent、不写入生产会话或生产模型轨迹。API 密钥只在内存和子进程环境中使用；响应证据保存在忽略版本控制的 `data/integration/http400/`。

| 请求 | HTTP 状态 | 结果 |
| --- | --- | --- |
| 完全相同的失败请求 29，重放三次 | 每次 400 | 均为 `upstream_error`，约 1.6–1.9 秒 |
| 完全相同的此前成功请求 28 | 200 | 决策解析与校验通过 |
| 29，仅使用 28 的截图 | 400 | 截图替换没有解决失败 |
| 29，仅使用 28 的 `recent_history` | 200 | 决策解析与校验通过 |
| 29，仅移除最后一条历史决策 185 | 200 | 决策解析与校验通过 |
| 29，仅在 `input_text` 末尾追加一个空格 | 200 | 语义相同的 JSON；决策解析与校验通过 |
| 上一实验之后再次完全重放 29 | 400 | 仍为 `upstream_error`，已计入上述三次重放 |

最后一次原请求失败的服务商请求编号：`2041d6bd-3a5d-4610-aaf0-9dc036721622`（北京时间 2026-12-09 18:08:59）。末尾空格对照的编号首项：`9d619029-071e-4932-af7a-d46cbb6288a6`（18:08:43）。失败响应的 `cf-cache-status=DYNAMIC` 不能证明服务商内部不存在缓存。

重放前后，两条现有会话的状态与调用/步骤计数保持不变：2048 为 `error`、7 次调用、6 步；targets 为 `manual`、2 次调用、0 步。

## 本地处理

GameDesk 原先将所有非 2xx 响应都压缩为 `Model API returned HTTP <status>`，只有模型轨迹的原始响应能看到服务商的 `upstream_error`。诊断修复将安全、简短的 JSON 错误类型、错误信息和请求编号附加到会话错误及轨迹错误中，便于分清参数拒绝、鉴权、限流及上游故障。非 JSON 或不符合错误对象结构的响应保留通用错误，不回显整页 HTML。

本次诊断补丁当时保留 HTTP 错误不自动重试的行为，不通过追加空格、更换历史、关闭视觉或切换模型来掩盖故障。后续新增了[可配置模型重试](superpowers/plans/2026-12-09-configurable-model-retries.md)，其中 HTTP 400 仅在明确返回 `error.type=upstream_error` 时允许有限重试；普通参数或鉴权错误仍直接报错。有限重试同一原请求不能保证解决本次稳定失败，以上受控重放的结论不变。

诊断改善不能消除这次请求失败的根因。若原请求持续失败，应向服务商提供以上失败/成功请求编号查询内部日志，或由用户选择已验证支持当前 Responses 视觉请求的其他服务。

## 补丁验证与部署边界

- 先新增回归并观察失败，再实施诊断修改；累计新增 17 个用例。
- 最终全套测试为 `384 passed, 1 warning`，警告为既有 Starlette/AnyIO 弃用提示；规划器 87 项通过。
- 独立复核诊断/传输错误测试为 `26 passed, 61 deselected`，`git diff --check` 通过。
- 用实际轨迹 29 在 `MockTransport` 与临时 `MemoryStore` 中重建完整链路，确认发送 payload 与存档逐字段一致，只发一次，轨迹终结为 `http_error`，会话错误保留 `upstream_error` 与实际请求编号。
- 独立审查发现的深层 JSON、不可编码 Unicode 与未闭合 HTML 边界已各自补回归并修正；URL 凭据脱敏先于 Unicode 替换和长度截断。

本次诊断补丁在隔离工作树中完成，未重启 8777 生产服务。因此正在运行的进程尚未加载新诊断，旧会话中的历史错误也不会自动改写。此补丁只改善故障定位，不能将服务商请求失败标记为已修复。
