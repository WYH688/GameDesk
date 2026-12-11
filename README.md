# Game Desk · 通用网页游戏 Agent

Game Desk 为每个游戏会话创建独立的 Linux 图形桌面，在桌面内运行 Chromium。模型读取截图、页面文字、游戏规则和历史记忆，输出受约束的鼠标与键盘操作。你可以继续使用 Windows，通过本地控制台查看游戏，暂停 Agent，或进入桌面人工操作。

输入游戏地址与玩家目标即可创建会话。每段对话对应一个小游戏，规则、对话和手工笔记只用于该对话。新对话默认独立；创建时填写相同「经验分组（版本 / 关卡）」的同网址对话，可以复用经过后续试验验证的经验。项目包含键盘操作的 2048 与鼠标操作的目标点击示例，均使用同一套观察与动作接口。

## 安装与启动

准备 Python 3.12 或更新版本，以及已经启动 Linux 容器引擎的 Docker Desktop。Windows 上需要可用的 WSL2 后端。首次构建会下载 Chromium、桌面组件和 Python 依赖，耗时取决于网络。

在项目目录运行以下 PowerShell 命令。

```powershell
.\setup.ps1
.\start.ps1
```

打开 [本地控制台](http://127.0.0.1:8777)。保留启动终端，控制服务与会话线程在该进程中运行。使用其他端口时运行 `.\start.ps1 -Port 8778`。

只安装宿主依赖时使用 `.\setup.ps1 -SkipImage`。手动重新构建镜像的命令如下。

```powershell
docker build --tag virtual-game-agent:local .
```

通过 [诊断接口](http://127.0.0.1:8777/api/diagnostics) 检查环境，`available` 表示 Docker 引擎可用，`image_ready` 表示已找到桌面镜像。

## 配置模型

默认配置使用 OpenAI Responses API 兼容服务。服务需要支持 Responses API、图片输入，并能按提示生成游戏决策 JSON；默认还请求服务端 JSON 输出格式，模型标识由服务提供方决定。

```json
{
  "base_url": "https://api.openai.com/v1",
  "model": "gpt-4.1",
  "vision": true,
  "json_mode": true,
  "request_timeout": 90
}
```

点击工作台顶栏的「全局设置」可编辑 API 根地址、模型名、视觉开关、JSON 输出格式开关、请求超时和新会话预算默认值。仓库提供 `config.example.json` 作为配置示例；复制为 `config.json` 后可按所用的 OpenAI 兼容服务修改。`base_url` 必须是无内嵌凭据的 HTTP/HTTPS API 根地址。只填主机（如 `https://api.example.com`）时会请求标准 `/v1/responses`；包含 `/v1` 时也会请求 `/v1/responses`；结尾误带 `/v1/models` 时会自动按 `/v1` 处理；自定义代理前缀会追加 `/responses`。不要填写完整的 `/responses` 端点。模型名不能为空。超时单位为秒，范围为大于 0 且不超过 600。`vision=true` 时，每次决策会通过 Responses API 的 `input_image` 发送桌面 PNG，并同时发送页面可见文字。

`json_mode` 默认为 `true`，会在请求中加入 `text.format.type="json_object"`。若服务商支持 Responses API，但拒绝这一输出格式参数，可在全局设置中关闭 JSON 输出格式，或保存 `"json_mode": false`。关闭后仅省略请求的 `text` 字段；提示仍要求 JSON，返回值仍必须通过本地 JSON、`Decision` 字段及动作批次校验，非法输出不会执行。GameDesk 不会收到 HTTP 400 后自动重试或切换格式；请根据服务商能力显式配置。

决策约束通过 Responses `input` 中的 `developer` 消息发送，目标、页面文字、截图、记忆与对话作为 `user` 任务资料发送。这样兼容部分不能正确应用顶层 `instructions` 的网关；模型返回的 JSON 仍须经过上述本地校验。

普通配置保存到 `config.json`，密钥通过独立的保存或清除操作管理；「保存密钥」同时用于首次写入和替换。密钥框不预填，API 不返回明文或加密密文；保存普通配置不会替换或清空密钥。`OPENAI_BASE_URL`、`OPENAI_MODEL` 覆盖的字段会显示来源并设为只读；有效密钥来自 `OPENAI_API_KEY` 环境变量时，密钥操作也锁定。

`start.ps1` 按以下顺序取得密钥：调用方提供的 `OPENAI_API_KEY` → 本项目 `.secrets/api-key.dpapi` → 相邻 `../web-game-player/.secrets/api-key.dpapi` → 无密钥。仅在本项目密钥文件不存在、且本项目 `.secrets/api-key.disabled` 不存在时，才读取相邻项目的兼容路径。清除密钥会删除本项目密钥并写入该禁用标记，防止重启后旧密钥再次生效，不删除相邻项目文件。重新保存本项目密钥时，本项目文件优先于遗留标记，并尝试移除标记。

DPAPI 文件绑定当前 Windows 用户。启动脚本只在进程环境中使用解密结果，退出时恢复调用方原环境；明文不会放入命令行参数、日志或公开响应。直接运行 `python -m game_desktop.server` 时不会解密 DPAPI 文件，启动时已有的 `OPENAI_API_KEY` 被视为环境变量来源并锁定密钥操作；需要读取本机 DPAPI 文件时使用 `start.ps1`。

设置保存后，之后「开始 Agent」或等待状态收到指令而开启的新一轮使用新模型配置；当前轮次及其暂停、人工接管后的继续操作保留本轮模型快照。控制服务重启后，模型配置根据当前有效设置重建，不保留上个进程的模型实例。如果文件已保存但新规划器初始化失败，接口返回 503，保留已保存值并禁止新开始，当前工作线程继续使用原快照。修正设置并成功保存后可重新开始。

模型密钥只供宿主进程使用。桌面容器收到各自的驱动令牌和 VNC 密码。缺少模型密钥时，控制台仍可创建、查看和人工接管桌面。

| 环境变量 | 用途 | 默认值 |
| --- | --- | --- |
| `OPENAI_API_KEY` | 模型密钥，优先于 DPAPI 文件 | 空 |
| `OPENAI_BASE_URL` | 覆盖配置中的服务地址 | 配置文件中的地址 |
| `OPENAI_MODEL` | 覆盖配置中的模型名 | 配置文件中的模型 |
| `VGA_CONFIG` | 指定 JSON 配置文件 | 项目根目录的 `config.json` |
| `VGA_DATA_DIR` | 持久数据目录 | 项目根目录的 `data` |
| `VGA_IMAGE` | 桌面镜像标签 | `virtual-game-agent:local` |
| `VGA_PORT` | Python 直接启动时的端口 | `8777` |

## 使用一个游戏桌面

工作台采用游戏画面优先布局：左侧切换会话，中间最大的区域显示实时桌面，右侧默认显示当前会话的对话与输入框。右侧的「对话」「目标与规则」「记忆」「Agent 轨迹」页签分别提供会话消息、目标与规则来源、长期记忆维护和完整调用与活动记录。

1. 点击「新建游戏桌面」，输入 HTTP/HTTPS 游戏地址与目标。目标写清可见的完成条件，例如「阅读规则，按顺序点击所有目标，直到页面显示完成」。
2. 可展开「提供规则或玩法说明」，粘贴规则文字，或每行填写一个规则网页地址。Agent 也会根据当前画面阅读游戏内说明。
3. 等待桌面就绪，查看游戏加载情况。首页示例入口会自动填入本地 2048 或目标点击地址。
4. 创建时可覆盖预算，或通过「本局设置」保存下一次开始使用的预算，再点击「开始 Agent」。新会话默认上限为 30 个观察步骤、30 次模型调用和 300 秒；步骤与调用数范围为 1–1000，秒数范围为 1–3600。
5. 在右侧对话中补充指令，查看 Agent 的简短观察、进度、结果与错误摘要。在「目标与规则」的「本游戏规则」中保存补充规则，范围为「仅用于当前对话的游戏」；在「记忆」中编辑或删除规则、笔记。后续决策只检索当前对话的记忆。

需要复盘模型调用时，打开右侧「Agent 轨迹」，展开对应记录即可查看发送的完整请求 JSON、当时的游戏截图、原始回复、HTTP 状态与解析错误。图片默认单独显示；勾选「显示图片 Base64」可在请求 JSON 中展开原始图片数据。页面自动更新新的调用与已展开调用的返回结果；超时记录显示实际网络错误，不会生成不存在的回复。详情和截图按需加载；轨迹保存在本机数据库，归属当前对话，并保留到该对话被删除。请求头和 API 密钥不保存；若服务响应回显凭据，轨迹会先脱敏。请求与截图可能包含游戏页面内容，应按本地游戏数据妥善保管。

全局设置中的预算默认值只用于之后创建的新会话，不修改已有会话。本局设置保存的是下一次新一轮的预算；修改后，当前运行和「继续」仍沿用本轮的预算快照、已用步骤、调用次数与运行时间。重新「开始 Agent」或等待状态收到新指令时，使用保存预算并重置本轮计数。

桌面查看器默认只读。「独立查看」打开同一桌面，关闭查看窗口后会话继续运行。「接管桌面」暂停模型执行并启用查看器中的鼠标、键盘输入，随后点击「交还 Agent」继续。

「暂停」和「继续」沿用本轮剩余预算。「停止」结束当前控制循环，桌面保持可查看。「开始 Agent」开启新一轮预算，当前浏览器画面作为起点。同一对话的继续、新一轮和进程恢复都保留该对话的规则与记忆。左侧游戏列表每行的「删除」和本局设置中的「删除桌面」使用同一删除操作：确认后移除对应容器、会话、消息、活动、记忆与每局总结，其他对话不受影响。删除未选中的对话保留当前页面；删除当前对话切换到剩余对话，列表清空后返回欢迎页。

游戏胜利、失败、任务完成或本轮预算耗尽后，会话进入「等待指令」，保留本轮结果和活动记录。等待期间不调用模型、不执行桌面动作。发送新指令会自动开始新一轮，保留原始目标并把指令交给模型；可以直接要求继续原目标、重玩或查看下一关。「停止」可结束等待，之后发送的消息会排队，需手动开始。

暂停期间正在等待的模型请求会完成或超时，返回的旧决策会被丢弃。当前动作批次结束并释放按键后，Agent 才交出执行权。若立刻继续时提示工作线程仍在结束，待 `busy=false` 后继续。

正常关闭控制服务会使工作线程失效并释放输入，保留桌面容器和「等待指令」状态；其他会话结束控制循环。异常退出前处于运行、暂停或接管状态的会话，恢复时进入暂停状态，等待用户继续。保存为「等待指令」的会话恢复后保持等待，不因重启或已有排队消息自行调用模型。已停止的容器会显示恢复错误，可删除旧会话后新建桌面。新建桌面属于新对话，不继承旧对话的规则和笔记；只有显式填写相同经验分组时，才检索同网址的已验证学习经验。

重新连接已有桌面后，工作台会在首次读取会话时检查浏览器。若容器重启后停在 `about:blank`，会自动打开该会话保存的游戏地址；已有游戏页面保持原样。开始或继续 Agent 时也会先恢复空白页面，再请求模型决策。页面恢复本身不调用模型。恢复失败会显示错误并写入活动记录，避免后台反复重试；修复游戏站点或网络问题后，可点击「开始 Agent」重试。

### 对话指令的处理时间

用户消息去除首尾空白后须为 1–6000 字符，并按会话持久化。「等待指令」时发送新消息会自动开启新预算，继续原始目标并参考该指令；就绪、暂停、人工接管、停止或错误状态下发送的消息保持排队，之后开始或继续时才进入规划。运行时发送的消息只在下一次可用规划边界读取；当前规划已经捕获消息快照后到达的新消息不改写正在执行的动作。若消息恰好在本轮结束期间到达，旧工作线程释放桌面后才交接给新一轮。

状态按 `queued`（排队中）→ `processing`（处理中）→ `processed`（已处理）变化。只有模型输出可解析、通过 `Decision` 校验、且该次运行的代号与时间预算仍有效时，本轮消息才会在动作开始前标记为已处理。若接受决策之前发生请求或校验错误、暂停、停止或超时，消息退回排队；服务启动时也会把遗留的处理中消息恢复为排队。已接受决策后发生的动作错误不会让这批指令再次投递。

每次规划的对话上下文最多包含 20 条、合计 24000 字符，优先完整带入待处理用户消息，再补充近期历史；本轮容不下的待处理消息继续排队。用户文本只是模型任务资料，不会直接执行鼠标、键盘、脚本或命令。动作始终来自经过校验的结构化决策；对话中显示简短摘要，完整决策与执行记录见「活动」。删除会话会一并删除该会话的消息与任务记忆。

已经被本轮领取、但因超时或上下文容量限制退回队列的旧消息，不会单独触发无限的新预算。它们等待新指令或手动「开始 Agent」。若等待时模型尚未配置，消息仍保存成功并保持排队，界面显示配置错误。

### 访问本地游戏

浏览器桌面运行在容器中。本工具会把输入的 `localhost`、`127.0.0.1` 与 `::1` 游戏地址转换为 `host.docker.internal`，让容器访问宿主服务。控制台为这一路径开放示例游戏的 GET/HEAD 请求。

其他本地游戏服务器需要允许来自 Docker 宿主网关的连接。若游戏无法加载，检查容器能否访问对应端口，以及服务监听地址、Host 校验与 Windows 防火墙设置。外部 HTTPS 游戏直接使用原地址。

## 虚拟桌面与记忆

每个会话拥有自己的 Xvfb 显示服务、窗口管理器、Chromium 配置目录、鼠标位置和键盘焦点。宿主通过 HTTP 把动作发到指定容器，容器内的 PyAutoGUI 执行 X11 输入。Windows 控制进程使用 HTTP 客户端与 Docker CLI。

桌面分辨率为 1280 × 800。每容器限制 2 CPU、2 GiB 内存、512 MiB 共享内存和 512 个进程，实际并发数取决于宿主资源与游戏负载。驱动和 noVNC 端口随机分配，并绑定宿主 `127.0.0.1`。

SQLite 按不可变的会话 ID 保存规则、用户笔记、手工策略与每局总结；消息与事件也属于该会话。新建的 `session_memories` 表保存当前任务记忆，控制台可新增、修改和删除，编辑时保留类型及来源。规范化 URL 生成的 `game_id` 去掉片段标识、保留路径与查询参数，不决定规则和笔记的归属；独立的学习经验库使用该 ID 与显式经验分组限定共享范围。同 URL 的新对话从自己的规则开始，只有显式匹配经验分组时才读取其他对话的已验证学习经验。

每步决策只检索当前会话的有限条记忆，并结合该会话的近期事件重新观察。创建时输入的规则、规则网页提取内容及模型发现的规则都写入当前会话。记录包含来源与时间，规则和用户笔记拥有较高检索优先级。新增、编辑或删除规则从下一次规划边界生效；已经发出的模型请求继续使用它捕获的规则快照。删除规则后，界面与规划不会再从创建字段恢复该规则。

规划上下文会过滤过往决策中的 `rules`、`memory`、`thought`，完成事件中的 `summary`，以及助手的进度消息；完成消息也不再复制最后一次决策中的经验或思路。旧格式的管理器局总结在作为记忆检索时会裁剪为目标、结果、步骤和调用次数元数据，普通局总结保留。模型提示以当前存储的会话记忆为准，旧历史与进度可能过时，不能用于恢复已编辑或删除的规则。原始事件和消息仍完整保留在数据库与「活动」界面；规划过滤不清除其历史文字。

「本游戏规则」保存失败时保留草稿，切换对话时保留各自草稿。规则以文字显示，包含 HTML 样式的内容不会作为标记执行。模型设置与新会话预算默认值仍是全局设置，规则和任务记忆的隔离不改变它们。

旧版按 URL 保存的 `memories` 表保留为历史归档，不进入当前界面或模型检索，也不会自动导入任何会话。即使旧 URL 只对应一个现存会话，也无法证明旧记录的来源；程序不会从事件重建规则。尚未初始化会话记忆的旧会话可能返回并显示 `memory_scope_notice`，提示重新提供本游戏规则。成功保存 `kind=rule` 或 `kind=rules` 的规则后，程序持久清除该操作提示；保存失败或只保存笔记不会清除。之后删除规则或重启也不会重新导入旧记忆或恢复提示。删除会话保留历史归档。

## 从动作结果学习

「学习记录」页签显示每批动作的预期、执行前后画面、模型评估和条件经验。正常决策前，Agent 记录预期变化；动作执行后立即采集真实观察。下一次正常模型调用在规划新动作的同时，对比上一批动作的前后证据。这个流程不增加单独的模型调用，但含有待复盘动作时，会发送额外的前后截图。

经验经历以下状态：

- **候选**：模型提出的条件假设，可以谨慎用于当前对话；一次失败不会直接形成永久规则。
- **已验证**：至少两次不同的后续动作试验提供支持，且没有反例。这里的验证仍是模型依据可见证据进行的评估。
- **有反例**：后续策略试验失败并反驳该经验，立即停止跨对话复用。模型可以提出修订后的新候选。
- **已停用**：点击自己的经验旁的「停用」后，该经验不再参与检索，相同内容和条件也不会自动重新创建。

网络、浏览器或执行器错误，以及只有网址/标题、缺少有效画面或页面内容的观察，不能作为成功经验的验证依据。每批动作最多复盘一次，只有该批实际采用、且模型能看到描述的经验可以获得支持或反例。新经验不再直接写成已接受的 `strategy`；旧版模型生成的策略保留在数据库中，但不进入权威记忆检索。

本轮预算耗尽或结束时，最后一批动作可等下次明确开始后复盘，不会为了学习自动追加调用。模型跳过复盘并开始下一批动作，或会话暂停、停止、人工接管、控制服务重启时，未完成的复盘会标为不确定并关闭；已有证据和经验保留。这样不会把人工后续操作算作 Agent 的效果。

新建桌面时可填写「经验分组」，例如 `v1 / 第一关`。留空时仅使用当前对话的学习经验；相同规范化网址和完全相同非空分组，只共享已验证经验及简短来源证据，不共享原始截图、对话、规则和笔记。删除来源对话会删除其学习数据；删除提供支持的对话后，系统会按剩余证据重新计算经验状态。

学习记录的前后截图按需加载。Agent 轨迹中的完整请求也会分别还原当前、执行前、执行后的图片。已有模型和运行预算设置继续生效。自动化回归验证了学习闭环与隔离行为；真实游戏成功率是否提高，仍需对固定游戏任务进行重复对照评测。

## 动作与控制节奏

模型输出 JSON 决策，包含简短评估、规则、可复用经验、结果判断与动作列表。支持单击、双击、移动、按键、组合键、按住、文本输入、滚动、等待和网页导航。

单动作声明时长最多 2 秒，每批最多 20 个动作，声明时长合计最多 5 秒。容器执行短批次后重新观察。动作校验检查屏幕坐标、键名、URL、字段与时长，按住动作通过 `finally` 释放按键。

模型负责规划下一段操作，容器负责批次内计时与执行。批次之间仍需等待模型返回，适合离散操作、回合制和中低速互动游戏。逐帧反应类游戏还需要低延迟策略或专门的控制模型。

## API

写请求先从 `GET /api/control` 获取令牌，再通过 `X-Control-Token` 请求头提交。带 `Origin` 的写请求还需匹配控制台来源。记忆接口使用会话 ID；会话详情中的 `game_id` 只表示规范化游戏地址。

| 方法 | 路径 | 用途 |
| --- | --- | --- |
| GET | `/api/health` | 模型配置与缓存的环境状态 |
| GET | `/api/diagnostics` | 重新检查 Docker 与镜像 |
| GET / PATCH | `/api/settings` | 读取公开设置或保存普通配置 |
| PUT / DELETE | `/api/settings/api-key` | 独立替换或清除本机 DPAPI 密钥 |
| GET / POST | `/api/sessions` | 列出会话或创建桌面 |
| GET / DELETE | `/api/sessions/{sid}` | 会话详情或删除桌面 |
| GET / POST | `/api/sessions/{sid}/messages` | 读取最近 100 条消息或排队用户指令 |
| PATCH | `/api/sessions/{sid}/budget` | 保存该会话下一次开始的预算 |
| GET | `/api/sessions/{sid}/screenshot` | PNG 截图 |
| POST | `/api/sessions/{sid}/start` | 开始新一轮；可选预算请求体，不传则使用保存预算 |
| POST | `/api/sessions/{sid}/pause` | 暂停 Agent |
| POST | `/api/sessions/{sid}/resume` | 继续或交还 Agent |
| POST | `/api/sessions/{sid}/stop` | 停止当前运行 |
| POST | `/api/sessions/{sid}/manual` | 人工接管 |
| POST | `/api/sessions/{sid}/actions` | 人工模式提交动作批次 |
| GET | `/api/sessions/{sid}/learning` | 学习经验、动作转换摘要和统计 |
| GET | `/api/sessions/{sid}/learning/transitions/{id}` | 动作前后观察及模型评估 |
| GET | `/api/sessions/{sid}/learning/transitions/{id}/screenshots/{before或after}` | 动作证据 PNG |
| DELETE | `/api/sessions/{sid}/learning/experiences/{id}` | 停用当前对话拥有的经验 |
| GET / POST | `/api/sessions/{sid}/memory` | 查看当前对话记忆或增加笔记、规则 |
| PATCH / DELETE | `/api/sessions/{sid}/memory/{memory_id}` | 编辑或删除当前对话中的记忆 |

不存在的会话或属于另一会话的 `memory_id` 返回 404。旧版 `/api/games/{game_id}/memory` 及其单条记忆 CRUD 路径返回 410，并提示改用会话记忆接口，不再访问历史归档。

创建请求可省略 `budget` 以使用全局新会话默认值，也可显式覆盖。

```json
{
  "url": "http://127.0.0.1:8777/demos/targets/",
  "goal": "阅读规则并完成目标点击游戏",
  "name": "目标点击",
  "rules_urls": [],
  "rules_text": "",
  "budget": {"max_steps": 10, "max_calls": 10, "max_seconds": 180}
}
```

为当前对话补充规则时，向 `POST /api/sessions/{sid}/memory` 提交以下对象；「本游戏规则」表单使用同一接口。

```json
{"content": "按数字从小到大点击目标。", "kind": "rules"}
```

发送指令的 `POST /api/sessions/{sid}/messages` 请求体如下。成功响应表示消息已接受并保存；等待状态可自动开始新一轮，不表示模型已完成处理。

```json
{"content": "先阅读页面规则，再继续游戏。"}
```

`PATCH /api/sessions/{sid}/budget` 与显式覆盖预算的开始请求均直接提交完整预算对象。`POST /api/sessions/{sid}/start` 不传请求体或提交 JSON `null` 时使用已保存预算；提交 `{}` 则按预算对象的默认值使用 30/30/300，并保存为该会话预算。

```json
{"max_steps": 10, "max_calls": 10, "max_seconds": 180}
```

`PATCH /api/settings` 仅接受普通配置，可只提交需要修改的字段。例如：

```json
{
  "base_url": "https://api.openai.com/v1",
  "model": "gpt-4.1",
  "vision": true,
  "json_mode": true,
  "request_timeout": 90,
  "default_budget": {"max_steps": 30, "max_calls": 30, "max_seconds": 300}
}
```

公开设置返回有效配置、每字段的 `sources`（`environment`、`config` 或 `default`）与 `read_only`，以及 `has_api_key`、`api_key_source`（`environment`、`dpapi` 或 `none`）、`key_read_only`。没有密钥明文字段。`PUT /api/settings/api-key` 单独接受 `{"api_key": "待保存的新密钥"}`，清除使用无请求体的 `DELETE`。环境覆盖的字段或密钥不能通过这些接口修改，返回 409；无效设置返回不含原始输入的 422，持久化失败返回通用 500。

## 验证与故障处理

运行回归测试的命令如下。

```powershell
.\.venv\Scripts\python.exe -m pytest -q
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
.\.venv\Scripts\python.exe scripts\verify_model_traces_ui.py
.\.venv\Scripts\python.exe scripts\verify_waiting_ui.py
.\.venv\Scripts\python.exe scripts\verify_session_delete_ui.py
```

本次完整回归为 343 passed，保留 1 条既有 Starlette/AnyIO 弃用警告，最新复核耗时 29.96 秒。等待及 JSON 格式设置界面夹具 31 项检查通过，页面错误和意外请求均为 0。使用全新数据库、8778 端口的隔离真实服务已验证 targets 游戏 3 步、3 次调用获胜，结束后空闲等待，新指令自动触发新一轮，停止后消息保持排队；临时会话已清理，生产原会话未变。完整证据及验证边界见 [运行验证记录](docs/validation.md)。

`verify_waiting_ui.py` 自行启动临时本机静态服务并拦截全部 API，验证等待、发消息自动运行、再次等待、停止、显式开始、其他状态、草稿焦点、响应式布局及 `json_mode` 的设置持久化。它不需要应用服务或 Docker，不读写真实会话、数据库、配置或密钥，也不请求模型。

`verify_session_delete_ui.py` 同样使用独立静态服务和拦截 API，验证列表删除、确认取消、失败、重复提交防护、切换会话及旧轮询响应竞态、最后一项删除、手机多行列表与 ReadTimeout 提示，不删除真实会话或调用模型。

真实对话、noVNC 和记忆维护脚本需要已启动的本机控制台、Docker、Chrome 和既有集成会话；接管脚本使用同一运行环境自行创建并清理临时桌面。`verify_settings_ui.py`、`verify_title_ui.py` 与 `verify_rules_scope_ui.py` 仅从本机服务加载前端文件，所有 `/api/**` 请求均被夹具拦截，不读取或修改真实配置、密钥、模型及会话，也不需要 Docker。规则隔离脚本验证同 URL 对话的独立规则、增改删、失败及延迟保存、草稿切换、安全文字显示和轮询。`verify_memory_polling_ui.py` 读取真实会话与记忆作为基线，随后拦截记忆轮询与修改并阻止所有持久写入。该脚本以 DOM、会话和记忆卡片就绪状态判断页面加载，不等待 noVNC 网络空闲，因为查看器可能保持连接。`verify_settings_live.py` 使用临时配置、数据库和合成密钥验证真实 Windows DPAPI 与启动脚本，不改生产凭据，也不调用模型。

`verify_conversation_scope_live.py` 在已启动的真实控制台上核对健康状态、既有会话与旧归档指纹；只在既有会话中临时新增、编辑并删除笔记，以验证归属、404 与旧接口 410。脚本确认清理后存储未变化，不创建桌面、不修改设置或密钥，也不调用模型。

模拟界面证据位于 `data/ui-qa`；分阶段的真实 Docker、模型、noVNC、输入隔离及历史记忆复用与工作台回归结果见 [运行验证记录](docs/validation.md)，机器可读证据在 `data/integration`。

| 现象 | 检查方式 |
| --- | --- |
| Docker 连接错误 | 检查 Docker Desktop Linux 引擎及诊断接口 |
| 找不到桌面镜像 | 运行 `.\setup.ps1` 或重新构建镜像 |
| 模型返回 HTTP 错误 | 核对密钥、模型名、地址和余额，在「Agent 轨迹」中查看状态码 |
| Responses API 返回 HTTP 400 `upstream_error` | 查看服务商返回的原始错误；若相同请求仅移除 `text.format` 后成功，关闭全局设置的 JSON 输出格式（`json_mode=false`），再显式开始新一轮 |
| `Model API request failed (ConnectError)` | 在「Agent 轨迹」的调用详情查看已脱敏的 TLS/socket 原因，检查服务商、DNS 与代理连接。连接建立失败最多尝试 3 次，仍失败则保留错误和排队指令 |
| `Model API request failed (ReadTimeout)` | 等待模型接口响应超时。检查模型服务或代理状态，可在全局设置中把请求超时从 90 秒提高到 180 秒，再点击「开始 Agent」开启新一轮；「继续」仍沿用旧超时。延长等待不能修复服务商故障；读取超时不自动重试，避免重复提交可能已被处理的请求 |
| Responses API 返回 HTTP 404 | 检查服务商是否支持 `/responses`，API 根不要带 `/models`；GameDesk 会为主机根自动补 `/v1/responses` |
| 模型返回非法决策 | 检查服务的图片、JSON 输出和模型参数支持 |
| 页面加载失败 | 检查网络、网站限制和本地服务监听配置 |
| 游戏停在启动进度条，日志出现 `WebGL1 blocklisted` | 重建镜像后新建桌面。默认 Chromium 已显式启用 SwiftShader 软件 WebGL；重建镜像不会更新已有容器中的驱动，已有桌面需单独更新或重建 |
| 查看器连接中断 | 刷新画面，检查对应容器状态与日志 |
| 删除时提示线程正在结束 | 等待 `busy=false` 后再次删除 |

`docker ps --filter label=io.virtual-game-agent.managed=true` 列出本工具的桌面。使用 `docker logs <container-id>` 查看对应容器日志。完整的 `docker inspect` 包含桌面访问凭据，分享诊断时只提取必要字段。

模型请求仅对连接建立阶段的 `httpx.ConnectError` 重试，间隔为 0.25 秒和 0.75 秒；这些尝试属于同一次决策、一次调用预算和一条模型轨迹。超时、HTTP 错误、非法 JSON 与决策校验失败均不自动重试。持续的 TLS/代理故障仍需修复对应网络路径；不要通过关闭证书校验处理。轨迹保留最多 300 字符的安全连接诊断，移除配置密钥、Bearer/Basic 凭据及 URL 用户信息、查询参数和片段；会话错误仍为简短通用提示。

## 适用范围

网站登录、验证码、WebGL、音频、浏览器兼容性和反作弊机制会影响具体游戏。默认镜像显式使用 ANGLE + SwiftShader，并通过 `--enable-unsafe-swiftshader` 启用软件 WebGL；该路径使用 CPU，性能受容器资源限制。GPU 加速与 Windows 原生客户端需要另配运行时。目标达成判断来自可见画面与文字，游戏应提供可检查的反馈。

Docker 容器共享 Linux 内核，本工具通过独立显示会话与容器内输入实现桌面使用隔离，强隔离场景可采用独立虚拟机运行时。noVNC 密码包含在查看地址中，持有地址的本机进程可以访问桌面。模型服务会收到截图、可见页面文字和检索到的记忆。

## AgentDesk 与详细设计

本项目借鉴 AgentDesk 的桌面生命周期与桌面内驱动分离方式，使用 Windows Docker CLI、独立令牌、资源配额和受限动作批次实现本地运行。[AgentDesk](https://github.com/agentsea/agentdesk) · [agentd](https://github.com/agentsea/agentd)

详细组件与数据流见 [技术方案](<C:/Users/Windows 10/Documents/ChatGPT/game-agents/virtual-game-agent/docs/architecture.md>)。原始目标见 [设计规格](<C:/Users/Windows 10/Documents/ChatGPT/game-agents/virtual-game-agent/docs/superpowers/specs/2026-12-05-virtual-game-agent-design.md>)，上游固定版本核查见 [AgentDesk 研究](<C:/Users/Windows 10/Documents/ChatGPT/game-agents/agentdesk-research.md>)。

2048 示例沿用原项目 MIT 许可，许可文本随示例源码保存。目标点击示例用于验证规则阅读与鼠标操作。

学习界面的独立回归可运行 `.\.venv\Scripts\python.exe scripts\verify_learning_ui.py`。它启动临时静态服务并拦截 API，不需要 Docker 或模型，也不操作真实会话。
