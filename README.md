# 天启 TianQi

[![MIT License](https://img.shields.io/badge/license-MIT-5b8cff.svg)](LICENSE)
[![Website](https://img.shields.io/badge/website-online-4fe3ff.svg)](https://mimocodeultaspeed.github.io/tianqi/)
[![GitHub release](https://img.shields.io/github/v/release/MimoCodeUltaspeed/tianqi?color=9d7bff)](https://github.com/MimoCodeUltaspeed/tianqi/releases/latest)
[![GitHub stars](https://img.shields.io/github/stars/MimoCodeUltaspeed/tianqi?style=social)](https://github.com/MimoCodeUltaspeed/tianqi/stargazers)

> **会自己动手干活的 AI 桌面智能体** —— 你说清任务，我规划 → 执行 → 验收，直到把事办成。

[🌐 官网](https://mimocodeultaspeed.github.io/tianqi/) · [⬇️ 下载安装包](https://github.com/MimoCodeUltaspeed/tianqi/releases/latest) · [📖 桌面端文档](source/README.md) · [💬 问题反馈](https://github.com/MimoCodeUltaspeed/tianqi/issues)

**如果天启对你有帮助，欢迎点个 ⭐ Star 支持一下——这是对开源作者最直接的鼓励！**

![天启桌面端](img/app-window.png)

本仓库是天启的**开源主仓库**（MIT），包含官网、订阅/API 网关以及桌面端完整源码。

## 仓库内容

| 目录 | 内容 |
|---|---|
| `index.html`、`css/`、`js/`、`img/` | 官网静态页面（GitHub Pages） |
| `gateway/` | 订阅与 API 网关：Cloudflare Workers + D1，OpenAI 兼容 `/v1`，兑换码 / API Key / AP 额度计费 / 管理后台，另含 Docker 自托管版 |
| `source/` | 天启桌面端完整源码（Python 3.10+）：桌面工作台 + 自主 Agent 循环 + 深度研究 + MCP/技能/记忆/定时任务 + 五档推理强度 |
| `article.html`、`xingyao*.html` | 文章与活动页 |

## 主要特性

- **自主 Agent 循环**：用中文直接描述任务，天启会自己规划、调用工具、读写文件、执行命令、联网检索并验证结果
- **桌面工作台**：多会话并行标签、文件树预览、计划面板（待办 + 定时任务）、工具调用可视化、消息编辑重发
- **五档推理强度**：`Low / Medium / High / Max / Ultra`（输入区上方滑轨 + 「⚡ 模型 · 档位」胶囊）
- **深度研究模式**：`/研究 主题` 自动多步联网检索并输出 Markdown 报告
- **多形态**：Windows 桌面端（`TianQi-Setup.exe` / `TianQi.exe`）、终端 `天启code`、Docker 网页聊天版
- **多模型接入**：天启官方网关 Key（`sk-tq-...`、AP 额度），或任意 OpenAI 兼容接口

## 快速开始

- **直接使用**：到 [Releases](https://github.com/MimoCodeUltaspeed/tianqi/releases/latest) 下载 `TianQi-Setup.exe` 或 `TianQi.exe`
- **从源码运行**：
  ```bash
  git clone https://github.com/MimoCodeUltaspeed/tianqi.git
  cd tianqi/source
  python -m agent.desktop     # 桌面端
  python -m pytest -q         # 运行测试（384 passed）
  ```
- **桌面端详细文档**：[source/README.md](source/README.md)、[source/README_内测.md](source/README_内测.md)
- **部署订阅网关**：[gateway/DEPLOY.md](gateway/DEPLOY.md)；Docker 自托管见 [gateway/docker/README.md](gateway/docker/README.md)

## English

**TianQi** is an open-source AI desktop agent (MIT) for Windows that plans, executes, and verifies real tasks on your computer — file editing, command execution, web research, and more. It ships with a multi-session desktop workspace, five reasoning effort levels (**Low / Medium / High / Max / Ultra**), deep research, MCP/skills/memory/scheduler, an OpenAI-compatible gateway, and a Docker edition.

Links: [Website](https://mimocodeultaspeed.github.io/tianqi/) · [Releases](https://github.com/MimoCodeUltaspeed/tianqi/releases/latest) · [Source](source/README.md)

If you find TianQi useful, please consider giving the repo a ⭐ **Star** — thank you!

## 许可证

本项目基于 [MIT License](LICENSE) 开源。
