<p align="center">
  <a href="README.md">English</a> | <strong>简体中文</strong>
</p>

# OpenViking 个人版（OpenViking-personal）

基于开源项目 [**OpenViking**](https://github.com/volcengine/OpenViking) 封装的 Windows 桌面应用与一键安装程序（`.exe`），免去手动配置 Python、Node.js 和复杂依赖的繁琐步骤，开箱即用，方便在个人电脑上快速运行本地化 AI 记忆库与智能体接入服务。

> [!NOTE]
> 本项目为个人封装工具，旨在解决目前官方尚未提供 Windows 一键安装包与图形化管理壳的使用门槛。如果后续 [OpenViking 官方](https://github.com/volcengine/OpenViking) 推出了类似的简化桌面版或一键安装方案，**请优先使用官方版本**，届时本仓库将停止维护。

## 为什么用它？

**跨 Agent、跨平台、跨会话共享记忆**是它最核心的能力：

- 无论你本机使用的是 **Claude Code、Codex、Cursor、Antigravity、TRAE、GitHub Copilot、OpenCode、DeepSeek Harness、MiniMax Code** 还是其他支持 MCP（Model Context Protocol，模型上下文协议）的智能体，只要一键接入本机运行的 OpenViking 个人版，即可**全体共享同一套本地记忆库**。
- 在一个 Agent 或会话中沉淀下来的个人偏好、项目背景、架构决策与经验资料，切换到另一个 Agent 或开启全新会话时也能自动召回、无缝延续，真正打破不同 AI 工具之间的记忆孤岛，且所有数据完全保存在本地。
- **完整中英双语支持**：首次运行自动匹配系统或安装向导语言，左下角提供「中文 / EN」按钮随时一键热切换（含界面、托盘菜单、引导、接入提示词、使用指南与更新日志）。

## 界面预览

### 概览
查看记忆条数、已接入智能体数量、服务状态与最近保存的记忆，并可一键打开 OpenViking Studio 管理界面。

![概览](docs/assets/01-overview.png)

### 智能体接入
自动检测本机已安装的编码与桌面智能体（Claude Code、Codex、GitHub Copilot、Cursor、TRAE、DeepSeek Harness、MiniMax Code 等），支持离线插件包一键完整集成或复制接入提示词。

![智能体接入](docs/assets/02-agents.png)

### 设置
可视化配置服务端口、大模型与向量模型的 OpenAI 兼容网关、模型名称与向量维度，支持独立连通性测试、数据备份恢复与重建索引。

![设置](docs/assets/03-settings.png)

### 日志
实时查看服务运行日志与脱敏异常日志，支持自动刷新、一键复制及打开日志目录。

![日志](docs/assets/04-logs.png)

### 使用指南
内置离线图文操作手册（提供中英双语版本），随时查阅 OpenViking 核心概念与 Studio 管理台用法，并可重新播放新手引导。

![使用指南](docs/assets/05-guide.png)

### 更新日志
内置中英双语版本变更说明，直观查看每个版本的新功能、优化与修复。

![更新日志](docs/assets/06-changelog.png)

## 目录结构

- `app/`：桌面壳（`pywebview` + 系统托盘）、服务与配置管理、多语言模块（`i18n.py`）、智能体目录与前端界面
- `packaging/`：双语 Inno Setup 安装脚本（`openviking-personal.iss`）、C# 启动器（`launcher.cs`）与中文语言包
- `scripts/`：打包脚本（`build.ps1`）、云端运行时组装脚本（`assemble_runtime.py`）、运行时补丁与冒烟校验、内核升级与离线插件构建脚本
- `docs/`：中英双语 OpenViking Studio 使用指南、配图与界面预览
- `tests/`：核心逻辑单元测试（`unittest`）

## 开发与打包

运行单元测试：

```powershell
python -m unittest discover -s tests
```

本地打包 Windows 安装程序（需预先准备好 `build\runtime` 便携运行时及 Inno Setup 6）：

```powershell
powershell -ExecutionPolicy Bypass -File scripts\build.ps1
```

也可直接在 GitHub Actions 触发 `.github/workflows/release.yml`，在线上 Windows 环境自动组装便携运行时、跑完测试、打包 `.exe` 并发布到 GitHub Releases。

## 开源协议与致谢

本项目封装代码采用 [Apache-2.0](LICENSE) 协议开源；上游核心项目为 [volcengine/OpenViking](https://github.com/volcengine/OpenViking)（遵循其原 AGPL-3.0 协议）。
