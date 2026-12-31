<p align="center">
  <strong>English</strong> | <a href="README_ZH.md">简体中文</a>
</p>

# OpenViking Personal

A Windows desktop application and one-click installer (`.exe`) built on top of the open-source [**OpenViking**](https://github.com/volcengine/OpenViking) project. It bundles a portable Python & Node.js runtime so you can run a local AI memory store and connect your coding/desktop agents out of the box — with zero manual environment setup.

> [!NOTE]
> This is an independent community wrapper created to fill the gap while no official simplified Windows desktop / one-click installer exists yet. Once the [OpenViking team](https://github.com/volcengine/OpenViking) releases an official simplified desktop or installer edition, **please prefer the official release** — this repository will be archived at that point.

## Why Use It?

**Cross-agent, cross-platform, cross-session shared memory** is its core superpower:

- Whether you use **Claude Code, Codex, Cursor, Antigravity, TRAE, GitHub Copilot, OpenCode, DeepSeek Harness, MiniMax Code**, or any other MCP (Model Context Protocol) compatible agent on your computer, connecting them to OpenViking Personal lets **every agent share the exact same local memory store**.
- Preferences, project context, architectural decisions, and knowledge captured in one agent or session are automatically recalled when you switch to another agent or start a fresh conversation — breaking memory silos across AI tools while keeping all data 100% local.
- **Full Bilingual UI (English & 简体中文)**: Automatically matches your Windows or installer language on first launch, with a one-click `中文 / EN` hot-switcher in the sidebar.

## Interface Preview

### Overview
Monitor memory count, detected agents, service status, and recent memories, or launch OpenViking Studio in one click.

![Overview](docs/assets/01-overview.png)

### Agents
Automatically detects installed local coding & desktop agents and connects them in one click using offline plugin bundles, or generates a ready-to-paste setup prompt for any agent.

![Agents](docs/assets/02-agents.png)

### Settings
Visually configure the service port, OpenAI-compatible LLM & Embedding gateways, model names, vector dimensions, independent connectivity tests, backup/restore, and vector index rebuilds.

![Settings](docs/assets/03-settings.png)

### Logs
Inspect live server logs and redacted application error logs with auto-refresh, one-click copy, and quick folder access.

![Logs](docs/assets/04-logs.png)

### User Guide
Built-in offline illustrated walkthrough (available in both English and Chinese) covering core OpenViking concepts and Studio usage, plus an interactive onboarding tour.

![User Guide](docs/assets/05-guide.png)

### Changelog
Built-in bilingual release history showing what changed in each version.

![Changelog](docs/assets/06-changelog.png)

## Repository Structure

- `app/`: Desktop shell (`pywebview` + system tray), service & settings manager, agent catalog, i18n module, and web UI
- `packaging/`: Bilingual Inno Setup 6 script (`openviking-personal.iss`), C# launcher (`launcher.cs`), and Simplified Chinese language pack
- `scripts/`: Build script (`build.ps1`), cloud runtime assembler (`assemble_runtime.py`), runtime patching & smoke tests, core upgrade, and offline plugin packaging scripts
- `docs/`: Bilingual OpenViking Studio guides, illustrations, and UI screenshots
- `tests/`: Unit test suite (`unittest`)

## Development & Packaging

Run unit tests:

```powershell
python -m unittest discover -s tests
```

Build the Windows installer locally (requires a prepared `build\runtime` portable runtime and Inno Setup 6):

```powershell
powershell -ExecutionPolicy Bypass -File scripts\build.ps1
```

Or trigger `.github/workflows/release.yml` on GitHub Actions to assemble the portable runtime, run all tests, build the `.exe` installer, and publish a GitHub Release automatically.

## License & Attribution

The wrapper code in this repository is licensed under the [Apache-2.0](LICENSE) License. The upstream core project is [volcengine/OpenViking](https://github.com/volcengine/OpenViking) (licensed under AGPL-3.0).
