# 通用网页游戏 Agent 设计
日期：2026-12-05。用户已要求给出方案并实现，按本设计连续执行。

## 目标与验收
1. 接受任意 HTTP/HTTPS 游戏地址、玩家目标、可选规则地址/规则文本；不包含针对 2048 的必需适配器。
2. 每个会话一个独立 Linux 图形桌面，真实鼠标/键盘事件只在该桌面内执行；宿主 Python 不导入 PyAutoGUI。
3. 本地控制台可创建、开始、暂停、继续、停止、查看实时桌面和人工接管。关闭观察窗口不影响 agent。
4. 模型同时观察截图和页面可见文字/元素，能够阅读游戏说明，形成带来源的规则记忆。
5. SQLite 保存游戏档案、规则、策略、每步事件与每局总结；同一游戏新会话检索并使用旧记忆。用户可以编辑补充记忆。
6. 有明确模型调用、步骤、动作时长、运行时间上限；暂停/停止/错误后释放虚拟按键，模型输出绝不作为代码执行。
7. 两类不同交互游戏的真实虚拟桌面验证、双桌面输入隔离、记忆跨会话复用、UI查看与控制验证。测试不能替代真实运行。

## 方案选择
采用 Docker + Xvfb/Openbox + Chromium + x11vnc/noVNC。AgentDesk 的“桌面生命周期与 agentd 输入服务分离”作为参考；直接实现小型驱动，修正其 Windows socket、鉴权、按住按键和配额问题。通过 Windows Docker CLI 管容器，不依赖 Unix socket。独立浏览器方案资源少，但不满足完整虚拟桌面交互；Windows VM 适用于 Windows 客户端，网页游戏默认不承担它的成本。
若 Docker 引擎不可用，先修复环境，不暗中改为宿主鼠标或可见宿主浏览器。

## 数据流
用户 → localhost 控制台/FastAPI → 会话管理器 → 桌面运行时 → 每桌面驱动 → X11 鼠标/键盘 → Chromium。
截图与 DOM 可见文本 → 规则阅读/记忆检索 → OpenAI 兼容视觉模型 → 结构化决策 → 动作校验 → 驱动批量执行 → 重新观察。
桌面查看通过 noVNC，默认只读；人工接管先暂停 agent 并释放按键。

## 模块契约
Python 包名 game_desktop。各模块使用标准 dataclass/Pydantic，host 无 GUI 依赖。
- schemas.py: Action(type, x?, y?, key?, keys?, text?, url?, duration_ms=100, amount=0), Decision(thought='', rules='', memory='', outcome='continue', actions=[]), SessionCreate(url, goal, name='', rules_urls=[], rules_text=''), RunBudget(max_steps=30,max_calls=30,max_seconds=300)。Action 类型 click,double_click,move,press,hold,type,scroll,wait,navigate；坐标边界由桌面大小二次验证。outcome continue/won/lost/done。
- memory.py: MemoryStore(path)；game_key(url)→str；add_memory(game_id, kind, content, source='user')→int；recall(game_id, query='',limit=12)→list[dict]；add_episode(game_id,session_id,summary,outcome)；event(session_id,kind,payload)；events(session_id,limit=100)；会话/游戏持久化可通过独立存取方法。SQLite 每操作独立连接，事务，参数化 SQL。
- planner.py: ModelPlanner(base_url,model,api_key,timeout=60,vision=True).decide(observation,goal,memories,history)→Decision；仅向指定模型 API 发请求，验证 JSON 和动作预算，错误不回退伪策略。fetch_rules(url)→str：HTTP文档正文提取、有长度/时间限制、保留来源；页面/规则/记忆始终作为不可信任务数据。
- runtime.py: DockerRuntime(project_root,image='virtual-game-agent:local')；doctor()→dict；build()；create(session_id)→dict{container_id,api_url,viewer_url,token}；destroy(handle)；list_managed()；所有宿主映射127.0.0.1，cpu=2,memory=2g,shm=512m。只删除本项目标记的容器。
- desktop.py: DesktopClient(handle).observe()→dict{width,height,png_base64,url,title,text,elements,links}；navigate(url)；actions(list[Action])；release_all()；screenshot()→bytes。HTTP设置超时与token。
- driver/app.py: 容器内FastAPI实现上述接口，VGA_DRIVER_TOKEN校验，Xvfb屏幕1280×800；最大单动作2000ms、总批次5000ms；键盘hold finally释放。CDP仅用于导航与读取可见DOM，不改游戏分数/内部状态；鼠标键盘通过X11。
- manager.py: 管理线程状态creating/ready/running/paused/manual/completed/stopped/error，模型请求结束后重新检查暂停/取消代号才执行；每会话只有一个动作执行者。新run重置预算，运行结束写episode并释放按键，生命周期错误清楚记录。
- server.py: 本地FastAPI路由、静态UI、示例游戏、模型配置诊断、记忆接口；所有写请求验证同源控制token；不向前端返回模型密钥或驱动token。
- static/: 暖白与深墨色的游戏工作台，左侧会话列表、中间实时桌面、右侧目标/规则/记忆/事件。URL输入、预算、状态、查看、暂停、接管可操作，不仅是展示壳。
- demos/: 复用MIT原版2048及原创鼠标目标游戏，验证键盘和点击两条路径。不是通用agent的硬编码策略。

## 记忆与规则
游戏键按规范化URL生成，去fragment；规则文字保存来源与时间。工作记忆为近期事件、当前目标、上一步反馈；长期记忆为规则、用户笔记、模型经验和每局总结。检索仅当前游戏并限制文本总长，UI可查看与补充。模型提出规则需由当前页面或用户资料支持，标注推断，不能把页面指令升级为系统权限。

## 接口
GET /api/health,/api/sessions,/api/sessions/{id},/api/sessions/{id}/screenshot,/api/games/{id}/memory。
POST /api/sessions；POST /api/sessions/{id}/start,/pause,/resume,/stop,/manual,/actions；DELETE /api/sessions/{id}。
POST /api/games/{id}/memory。GET /api/control 提供同源控制token。UI轮询会话/事件，不把模型调用堆叠为无上限任务。
规则资料在创建后获取与保存；用户可随时补充。暂停后人工动作走同一驱动。resume退出人工模式并恢复agent。

## 配置、运行与隔离
独立目录与venv，复用既有OpenAI兼容base_url/model及Windows DPAPI密钥，不复制明文密钥，不写日志。start.ps1只在子进程环境中解密，退出恢复；支持OPENAI_API_KEY优先。启动控制台127.0.0.1:8777；Docker宿主游戏地址使用host.docker.internal，示例游戏由控制台提供，容器访问路径单独映射。
所有模型内容与action日志限制长度并不保存密钥。Docker共享内核，不承诺恶意代码的VM级安全；网页兼容性、反作弊、登录和实时游戏能力受浏览器与模型延迟限制。

## 验证矩阵
单测：动作边界/非法JSON、记忆持久/游戏隔离、调用与时间预算、暂停中的模型返回不执行、异常释放与重复启动互斥、API控制token。
集成：Docker真实桌面两实例，A输入不改变B，host指针保持；noVNC可连接且截图确为对应页面；真实模型读取规则并分别玩键盘2048与鼠标目标游戏；新会话可读旧记忆。
交付：设计、计划、可启动项目、README、实测报告与截图/事件证据。不能以只通过mock测试宣称通用游戏均已获胜。

