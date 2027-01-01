# 天启 · 使用说明（V2.1）

这是天启正式包。**图形窗口 + 命令行双形态**，用文字提问或描述任务即可，不需要记任何命令。

## 准备

1. 电脑上已安装 **Python 3.10 或以上**（用 exe 则无需）
2. 把本压缩包**全部解压**到一个文件夹（不要只打开不解压）

## 怎么打开

- **方式一（推荐）**：双击 `天启.exe`（V2.1 独立程序，无需 Python）
- **方式二**：解压后双击 `启动天启.bat`（源码方式，需 Python 3.10+）
- **方式三（终端编码）**：双击 `启动天启code.bat`，或在终端运行
  `python -m agent.code`（pip 安装后可用 `tianqi-code`）——
  **v0.1.0 默认直连 Agent 循环**（实时流式 + 工具事件可视，`/mode`
  可切回三角色流水线），支持 `@文件引用`、`/undo` 一键回滚、
  `/init` 生成项目说明、`/review` AI 审查、`/run` 执行命令，
  以及一次性模式 `tianqi-code "任务"`（跑完即退，退出码 0 = 通过）；
  会话 / 定时 / 权限与桌面版同一内核

## 第一次用：先接上模型

本包不自带模型额度，也没有默认接入方式。

1. 打开天启后，如果还没接过 API，会自动弹出「API 接入」窗口  
   （以后也可以点左侧「API 接入」）
2. **新用户直接点「🚀 免费领取天启 Key」**——一键拿到 100AP/月（1000 万 tokens）
   免费额度，16 个免费模型随便用，自动填好配置，点「保存」即可开聊
3. 或选其他方式：
   - **小米 / MiMo**：用你本机已登录的 MiMo 账号
   - **外部 OpenAI 兼容**：自己填接口地址、模型名和 Key
4. 点「获取 Key 步骤」可以看申请说明；点「查询额度」随时看剩余多少
5. 填好后点「保存」

命令行等价方式（终端里）：

    python -m agent.setup             # 交互向导
    python -m agent.setup --show      # 查看配置（Key 打码）
    python -m agent.setup --check     # 连通性测试

## 怎么用

在输入框里**直接写中文**就行，例如：

- 你好，介绍一下你自己
- 帮我在桌面建一个记事本文件，写上今天日期
- 这段代码为什么报错？（把代码贴进来）

问问题就回答问题；说清楚要做的事，它会自己动手完成。  
回车发送，Shift+Enter 换行。

左侧按钮（两行）：设置、API 接入、日志、统计 / 图片、研究、自迭代、帮助。

## V2.0 新能力（工作台形态 + 自主智能体）

### 工作台
- **左侧三标签**：「会话」历史列表 /「文件」工作区文件树 /「计划」待办 + 定时任务
- **文件树点击预览**：按工作目录递归展示（跳过 .git / node_modules / __pycache__ 等重型目录，
  深度 3 层上限），点击目录展开收起，点击文件弹窗只读预览（二进制/超大文件友好降级）
- **多会话并行标签**：顶部标签栏显示打开的会话（运行中带 ● 标记），可随时切换 / 关闭 / 新建；
  每个会话的任务独立运行（流式输出、停止、重试互不干扰），切换不打断后台任务
- **任务计划面板**：「计划」标签里显示当前工作目录的待办清单（☑/☐，来自 todo 工具）与
  定时任务列表（时间 / 重复 / 内容，可删除）
- **工具调用可视化卡片**：Agent 每次调用工具在对话中以图标卡片呈现（📖 read_file、✍ write_file、
  ▶ run_command、🧪 run_tests、🔎 web_search …）
- **消息编辑重发**：用户消息右键 →「✏ 编辑并重发」，修改后从该条重新执行
- **自主定时任务**：「计划」→ 定时任务「＋ 添加」可视化设定时间（HH:MM 或 +30m/+2h）、
  任务内容与重复（一次 / 每天 / 每小时），后台到点自动执行

### 自主智能体
- **🔬 深度研究模式**：侧栏「研究」按钮或输入 `/研究 主题`（等价 `/research 主题`）——
  模型自主多步联网检索（web_search / web_fetch 只读工具，免逐条确认）并交叉验证，
  最终输出完整 Markdown 报告（摘要 / 分节 / 风险 / 参考资料），自动保存到工作目录
  `研究-<主题>-<时间>.md`；达到轮次上限保留阶段性发现并如实说明
- **与既有能力协同**：子代理委派（delegate）、技能包、MCP、长期记忆、自迭代、
  定时队列全部保留；深度研究同样支持「■ 停止」与「重试」

## V2.1 新能力（Docker 镜像版正式纳入发布）

- **⚡ 推理强度滑块（Low / Medium / High / Max / Ultra）**：输入区上方的星光滑块 + 右侧「⚡ 模型 · 档位」胶囊——
  Low=简洁直接先给结论，Medium=默认，High=深入严谨（拆解要点/验证/边界条件），
  Max=最高推理深度（穷举路径/备选方案、逐项验证），Ultra=极限推理强度（子任务拆解、交叉验证、反复自检）；
  档位持久化保存（`~/.tianqi/effort.json`），并对聊天、Agent 任务、深度研究生效
  （兼容旧版中文档位值读取）
- **思考过程可折叠 / 灰色字体**：支持推理模型（DeepSeek / GLM 等）的 `reasoning_content`——
  生成时实时灰色显示「▾ 思考中…」，完成后自动收成可折叠灰色块
  「▸ 思考过程（N 字，点击展开）」，点击展开/收起正文；聊天、Agent 任务、深度研究均支持
- **Docker 镜像版随 V2.1 正式发布**：`tianqi:2.1` 可直接在 Docker 容器里安装运行——
  含 网页聊天网关（`http://localhost:8765/`）+ 天启code 终端编码智能体 + 天启 CLI，纯标准库零依赖
- **一键安装脚本**：`bash docker/install.sh`（Linux/macOS）或
  `powershell -ExecutionPolicy Bypass -File docker\install.ps1`（Windows）；
  `.env.example` 模板填 `TIANQI_API_KEY` 即可；镜像内置 `HEALTHCHECK` 健康检查
- **配套 API 网关 Docker 自托管版** `tianqi-gw:2.1`（`官网/gateway`）：Node 24 容器 + 内置 SQLite 替代 D1，
  管理后台 / 注册 / 兑换 / 下单 / 福利中心全功能，`bash docker/install.sh` 一键起 8787 端口
- 桌面端保持 V2.0 全部能力（工作台 / 多会话并行 / 深度研究 / 福利公告等）

## Docker 镜像版使用

不想装 Python 环境？一条命令起天启（纯标准库镜像，含 网页聊天网关 + 天启code + CLI）：

    # 在 源码/ 目录下；TIANQI_API_KEY 可填天启官方网关 Key 或任意 OpenAI 兼容 Key
    cp .env.example .env                   # 编辑填入 TIANQI_API_KEY
    bash docker/install.sh                 # 或 docker compose up -d --build
    # 浏览器打开 http://localhost:8765/   （网页聊天）

    # 终端版（天启code 编码智能体）
    docker compose run --rm tianqi code --workdir /workspace

- 详见 `docker/README.md`；环境变量 `TIANQI_BASE_URL` / `TIANQI_MODEL` / `TIANQI_PORT` 可覆盖默认配置
- 配套的 **API 网关 Docker 自托管版**见 `官网/gateway/docker/README.md`（Node 24 + 内置 SQLite 替代 D1）

## V1.9 新能力（体验增强）

- **■ 停止生成**：顶栏新增「■ 停止」按钮——流式回复中途可停（保留已输出内容），
  任务执行中可中断（在流式下行或下一轮模型/工具调用前生效），点「重试」可重新执行
- **导出对话**：顶栏「导出」把当前会话存成 Markdown 文件（含标题/导出时间/用户与天启消息）
- **代码块一键复制**：每条代码块末尾带「📋 复制代码」按钮，点一下复制纯代码
- **任务失败重试**：任务未通过/出错时提示可点顶栏「重试」（或输入 `/retry`）重跑上一条
- **天启福利公告**：后台发放的福利（重置卡 / 双倍额度 / 加量额度 / 延期卡，含全员福利）
  自动生效并弹窗 + 首页横幅公告（V1.9 起纳入版本）

## V1.8 桌面端新能力（同步天启code v0.1.0）

- **直连 Agent 循环（默认）**：说清任务直接开工——实时流式气泡 + 工具事件状态行
  （`· write_file` / `· run_command`）+ finish 一句话总结；`/mode` 可切回
  「规划 / 执行 / 验收」三角色流水线（再输一次切回）
- **@文件引用**：输入 `@文件路径`（如 `@agent/code.py`、`@utils.py`）自动把文件内容
  带进对话/任务（限工作目录内，单次最多 3 个文件；聊天与任务两种场景都生效）
- **/undo 回滚**：Agent 写文件、打补丁前自动备份原内容，`/undo` 一键还原最近一次修改
  （本次新建的文件则删除）；没东西可回滚时给出友好提示
- **Markdown 渲染升级**：表格（等宽对齐，支持中文宽度）、`[文字](链接)` 可点击样式
- **新快捷键**：`/undo`、`/mode` 已内置，可在「设置」里改键
- **天启福利公告**：管理员后台发放的福利（重置卡 / 双倍额度 / 加量额度）自动生效——
  客户端启动/每 5 分钟检查一次，收到新福利时首页弹窗公告 + 顶部横幅常驻展示，
  「查询额度」里也显示已生效福利汇总（无需任何兑换操作）

## V2.0 能力一览（命令行）

- **会话持久化**：交互历史自动保存（`~/.tianqi/sessions/`）；`/new` 开新会话、`/sessions` 列表；重启不丢对话
- **断点续跑**：任务中断后 `python -m agent.cli --resume` 从断点继续
- **子代理委派**：模型可用 `delegate` 工具把独立子任务并行委派给子代理（独立上下文、工具子集、嵌套受控）
- **权限安全**：危险命令与网络访问默认需人工确认 y/N；`python -m agent.permissions --show` 查看、`--mode auto` 放行
- **新工具**：apply_patch（补丁）、git、web_search/web_fetch（联网）、todo（待办）
- **技能包**：`~/.tianqi/skills/<名字>/SKILL.md` 写指令，自动注入所有角色
- **提示词定制**：`~/.tianqi/prompts/planner.md`（executor/supervisor/chat 同理）可覆盖默认提示词
- **长期记忆**：`/remember 内容` 记入 `~/.tianqi/memory.md`，跨会话自动注入；`/memory` 查看
- **运行统计**：`/stats` 看本次 LLM 调用、tokens（API 实测/估算）、工具调用分布
- **运行日志**：每次任务留档 `~/.tianqi/runs/*.jsonl`
- **自迭代**：`python -m agent.evolve` 管理反馈/教训/提案；`--approve ID` 批准的提示词提案自动落地为覆盖文件
- **搜索与 MCP**：web_search 三引擎（Bing 主源 → 百度备源 → DuckDuckGo 降级）；
  MCP 支持 stdio 与 HTTP/SSE 双传输（`~/.tianqi/mcp.json` 配 url 或 command，工具自动注入）
- **桌面体验**：危险命令在窗口弹确认对话框（允许/取消）；侧栏「统计」查看运行指标；
  会话与 CLI 统一存储，旧 `sessions.json` 首次启动自动迁移
- **命令沙箱**：Windows Job Object 进程树归组（父亡即杀）；可配 `use_docker` 走容器包装
- **编码深度（L1）**：`outline` 符号大纲、`ast_replace` AST 级整体替换（含装饰器/自动缩进/
  写回自检）、`find_symbol` 全仓符号检索、`run_tests` 验证闸
  （Planner 代码任务必含测试步，Supervisor 无 exit=0 证据不验收）
- **视觉输入（L2）**：消息里附图片路径（或桌面「图片」按钮选图）→ 自动转多模态消息；
  `read_file` 识别 PDF 自动提取文本（未加密，尽力解析）
- **浏览器操控（L3）**：`browse` 工具（open/text/eval/click/screenshot/close），
  纯标准库 CDP + 自实现 WebSocket，headless Edge/Chrome；截图落盘可附路径喂给模型
- **长程自治（L4）**：`/queue` 定时任务队列（HH:MM 或 +30m，支持 daily/hourly 重复），
  CLI/桌面后台轮询执行（忙时让路）；`python -m agent.cli --run-due` 供外部 cron
- **记忆检索（L5）**：长期记忆分条 → 字符二元组相关度 top-k 注入（不相关则回退最近 2 条）
- **网页网关（L6）**：`python -m agent.gateway` 单页聊天（`POST /api/chat` 复用压缩管线），
  默认仅本机，`--host 0.0.0.0` 开放局域网（手机同 WiFi 直接用）
- **安装程序**：`天启安装程序.exe`（V2.1 自制版，选目录安装 + 快捷方式）
- **工程化**：git 仓库 + pre-commit 钩子自动跑 CI（`ci.bat` = 编译检查 + 384 项测试）

## 从源码构建（开发者）

    ci.bat                                # 一键 CI：编译检查 + 全量测试
    python -m pytest -q                  # 只跑测试（384 项）
    python -m PyInstaller --onefile --noconsole --name 天启 run_desktop.py
    # 制作安装程序数据：把 dist\天启.exe 和 README_内测.md 压成 installer\payload.zip
    python -m PyInstaller --onefile --noconsole --name 天启安装程序 \
        --add-data "<绝对路径>\installer\payload.zip;." installer\make_installer.py

## 安全提醒

- Key 只存在你自己电脑上
- 不要把 Key 发到聊天群
- 如果 Key 泄露了，立刻去服务商网站作废它
- 危险命令默认需要你在终端确认 y/N；确认框里输入其他内容即取消

## 反馈

使用问题直接联系发包人。
