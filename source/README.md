# 天启 TianQi

[![MIT License](https://img.shields.io/badge/license-MIT-5b8cff.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-4fe3ff.svg)](pyproject.toml)
[![GitHub release](https://img.shields.io/github/v/release/MimoCodeUltaspeed/tianqi?color=9d7bff)](https://github.com/MimoCodeUltaspeed/tianqi/releases/latest)
[![GitHub stars](https://img.shields.io/github/stars/MimoCodeUltaspeed/tianqi?style=social)](https://github.com/MimoCodeUltaspeed/tianqi/stargazers)

> **会自己动手干活的 AI 桌面智能体** —— 你说清任务，我规划 → 执行 → 验收，直到把事办成。

[🌐 官网](https://mimocodeultaspeed.github.io/tianqi/) · [⬇️ 下载安装包](https://github.com/MimoCodeUltaspeed/tianqi/releases/latest) · [📖 使用说明](README_内测.md) · [🐳 Docker 镜像版](docker/README.md)

**如果天启对你有帮助，欢迎点个 ⭐ Star 支持一下——这是对开源作者最直接的鼓励！**

![天启桌面端](app-preview.png)

## 特性

- **桌面工作台**：多会话并行标签、文件树点击预览、计划面板（待办 + 定时任务）、会话持久化
- **自主 Agent 循环**：用中文描述任务，自动拆解步骤并调用工具；流式输出、工具调用可视化卡片、`@文件引用`、`/undo` 回滚、`/mode`、`/review`、`/init`、`/run`
- **五档推理强度**：`Low / Medium / High / Max / Ultra`（输入区上方滑轨 + 「⚡ 模型 · 档位」胶囊，持久化到 `~/.tianqi/effort.json`，兼容旧版中文档位存档）
- **深度研究模式**：`/研究 主题` 自动多步联网检索、交叉验证并输出 Markdown 报告
- **自主智能体能力**：子代理委派、技能包、MCP、长期记忆、自迭代、定时队列
- **多模型接入**：OpenAI 兼容接口、天启官方网关 `sk-tq-...` Key、本机 MiMo 凭证；首次启动有「API 接入」向导
- **Docker 镜像版**：网页聊天 + 天启code + CLI，纯标准库零依赖（见 [docker/README.md](docker/README.md)）
- **命令行形态**：`python -m agent.code`（终端编码智能体）、`python -m agent.cli`

## 快速开始

### 下载安装包

在 [Releases](https://github.com/MimoCodeUltaspeed/tianqi/releases/latest) 下载：

- `TianQi-Setup.exe` — 安装程序（推荐）
- `TianQi.exe` — 绿色便携版（免安装单文件）

### 从源码运行（Python 3.10+）

```bash
git clone https://github.com/MimoCodeUltaspeed/tianqi.git
cd tianqi/source
python -m agent.desktop        # 桌面端
python -m agent.code           # 终端编码智能体（天启code）
python -m agent.setup          # 交互式配置模型接入
```

也可以安装为命令：

```bash
pip install -e .
tianqi          # CLI
tianqi-code     # 终端编码智能体
```

### 接入模型

首次启动会弹出「API 接入」窗口，支持：

- **天启官方网关**：新用户可免费领取 Key（`100AP/月`，16 个免费模型）
- **小米 / MiMo**：使用本机已登录的 MiMo 账号凭证
- **外部 OpenAI 兼容接口**：自填接口地址、模型名与 Key

命令行配置：`python -m agent.setup`（`--show` 查看配置，`--check` 测试连通性）。

## 运行测试

```bash
python -m pytest -q
# 384 passed
```

## 目录结构

```text
agent/          核心能力：桌面端(desktop.py)、Agent 循环(code.py / loop.py)、工具(tools.py)、
                深度研究、MCP、定时调度、记忆、权限、会话、Provider 等
tests/          单元测试与端到端测试
docker/         Docker 镜像版（网页聊天 + 天启code + CLI）
installer/      安装包构建脚本
run_desktop.py  PyInstaller 桌面端打包入口
```

## 文档

- [使用说明（V2.1）](README_内测.md)
- [Docker 镜像版](docker/README.md)

## English

**TianQi** is an open-source AI desktop agent for Windows (Python 3.10+) that actually gets things done: describe a task in natural language and it plans, uses tools, edits files, runs commands, researches the web, and verifies the result.

Highlights:

- Multi-session desktop workspace with file tree preview, todo/schedule panel, and tool-call cards
- Direct agent loop (`@file` references, `/undo`, `/mode`, `/review`, `/init`, `/run`) and deep research (`/research`)
- Five reasoning effort levels: **Low / Medium / High / Max / Ultra**
- Sub-agents, skills, MCP, long-term memory, self-evolution, and scheduled tasks
- OpenAI-compatible providers, TianQi gateway keys, or MiMo local credentials
- Docker edition: web chat + CLI, zero third-party dependencies
- Fully open source under the **MIT License**

Links: [Website](https://mimocodeultaspeed.github.io/tianqi/) · [Releases](https://github.com/MimoCodeUltaspeed/tianqi/releases/latest) · [Docs (Chinese)](README_内测.md)

If you find TianQi useful, please consider giving the repo a ⭐ **Star** — it helps a lot!

## 许可证

本项目基于 [MIT License](LICENSE) 开源。
