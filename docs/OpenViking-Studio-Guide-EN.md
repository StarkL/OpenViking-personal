# OpenViking Studio User Guide

> Getting-started manual based on OpenViking Personal (development mode). Screenshots use fictional demo data ("Starbridge Demo Project"). Minor UI details may vary in newer releases.

## 1. In One Sentence

**OpenViking is a "context database" for AI agents, and Studio is its web console.**

Store documents, memories, and skills in a structured virtual filesystem so your AI agents can retrieve them on demand — and inspect, search, or edit everything visually in Studio.

```text
Docs / Web / Repos ──Add Resource──┐
Conversations ──────Session Commit─┼──▶ viking:// tree ──▶ Search / VikingBot / External Agents
Workflows ──────────Add Skill──────┘           │
                                               └──Compile──▶ Wiki / Daily / Weekly Reports
```

## 2. Four Core Concepts

| Concept | Plain English | Example URI |
|---|---|---|
| Resource | Documents and materials you import (shared within the same account) | `viking://resources/project-docs` |
| Memory | Preferences, events, and entities automatically extracted from chats | `viking://user/default/memories` |
| Skill | Reusable workflows written as `SKILL.md` | `viking://user/default/skills` (personal), `viking://agent/skills` (shared) |
| Session | A conversation log; committing it extracts long-term memories | `viking://user/default/sessions` |

Every item is tiered into three levels to save tokens:

| Level | Meaning | Purpose |
|---|---|---|
| L0 Abstract | Short semantic summary | Quickly judge relevance |
| L1 Overview | Structure and key points | Decide which sections to read |
| L2 Full Content | Complete raw text | Loaded only when truly needed |

## 3. 5-Minute Quick Start

Complete three steps in the desktop app first (the onboarding tour guides you automatically on first launch):

1. **Settings**: Enter your OpenAI-compatible LLM Gateway URL and API Key, then test both the LLM and Embedding models.
2. **Agents**: Keep the detected local clients checked and click **Connect Selected**.
3. **Settings → Start**: Start the local service. Closing the window minimizes it to the system tray so it keeps running.

Then open the Studio web console:

1. Click **Open OpenViking Studio**. The URL looks like `http://127.0.0.1:19330/studio/` (check **Settings** for your active port; upgrades from older releases may use `1933`).
2. Complete the first-time connection wizard: choose **Open Source Server** → confirm the URL → verify connection. In development mode, leave the API Key **blank**.
3. Go to **File System → Add Resource** and drop a document.
4. Watch **Task Center** until the task status turns **Completed**.
5. Ask natural-language questions in **Retrieval**, or chat directly in **VikingBot**.

![Connect Server](Studio指南配图/01-连接服务.png)

## 4. Feature Map

| Group | Menu | Purpose | Frequency |
|---|---|---|---|
| Workspace | Home | Context volume, token usage, search count | ★★ |
| | File System | Browse, upload, and edit all items | ★★★ |
| | VikingBot | Built-in assistant that searches your memory & docs | ★★★ |
| | Retrieval | Semantic, regex, and glob search | ★★★ |
| | Skills | View and add reusable skills | ★★ |
| | Compile | Turn source materials into structured docs via a skill | ★★ |
| Activity | Sessions | Conversation logs and their memory impact | ★★ |
| | Agent Experience | Operational experience extracted from sessions | ★ |
| | Request Logs | API troubleshooting | ★ |
| | Task Center | Background job progress and failure reasons | ★★ |
| | Scheduled Sync | Periodically pull remote sources | ★★ |
| | Monitor | Component health checks | ★ |
| Other | OAuth Verification | Authorize MCP clients | ★ |
| Resources | Docs / SDK & API / Agent Setup | Official external documentation | ★ |

Use the top bar to switch server, account, or user; the top-right user menu manages saved connections, language, theme (light/dark), and default landing page.

## 5. Feature Walkthrough

### 1. Home

Displays three summary cards (context count, today's token usage, today's searches), followed by a 14-day token trend chart and commit heatmap.

![Home](Studio指南配图/02-首页.png)

### 2. File System

Three-pane layout: **directory tree on the left, content viewer in the middle, terminal / Agent on the right**.

![File System](Studio指南配图/03-文件系统.png)

| Goal | Action |
|---|---|
| View directory summary | Click a folder to inspect L0 / L1 in the center pane |
| Read a file | Click a file and toggle Preview / Source |
| Edit a file | Click Edit → Save (summaries and vectors regenerate automatically) |
| Copy, move, rename, delete | Use the top `⋯` menu (no custom right-click menu) |
| Save version snapshot | Click the clock icon (Version History) |
| Export / import bundle | `OVPack` button (restricted in development mode; see Section 7) |
| Compile from folder | Click "Compile with this directory" |

> Do not edit or delete `.watch_tasks.json` under `resources`; it is used internally by Scheduled Sync.

#### Add Resource

Two input modes: **Upload Files** (PDF, Word, PPTX, Excel, Markdown, code, images, up to 10 files at once) or **Remote Resource** (URLs, Git repos, etc.).

Choose either a parent directory (auto-named) or exact target URI, click **Start Processing**, and monitor progress in **Task Center**.

![Add Resource](Studio指南配图/04-添加资源.png)

#### Side Terminal

Type `/` to list commands, use `↑↓` to select, and press `Enter` to autocomplete.

| Command | Action |
|---|---|
| `/add-resource` | Import a document or file |
| `/add-skill` | Add a skill from a Git URL |
| `/add-memory "content"` | Save a memory (optionally with `--session-id`) |
| `/find` | Search within the current scope |

![Terminal](Studio指南配图/05-终端.png)

The **Agent** tab beside Terminal lets you ask questions about the current directory with quick actions like "Summarize directory" and "Find related docs recursively".

### 3. Retrieval

| Mode | Best For | Example |
|---|---|---|
| `find` | One-shot semantic search (recommended default) | How to fix release failure |
| `search` | Context-aware semantic search with session history | Are there other causes for that issue? |
| `grep` | Exact text / regular expressions | `pnpm` |
| `glob` | Path wildcard matching | `**/*.md` |

Configure result limit, context type, and scope. Results include tier, URI, and relevance score.

![Retrieval](Studio指南配图/06-检索.png)

### 4. VikingBot

Click **New Chat** and ask a question. VikingBot automatically searches and reads your context and memories; expand tool call traces to verify its sources.

Requires the server to run with Bot enabled (`--with-bot`, enabled by default in OpenViking Personal).

![VikingBot](Studio指南配图/07-VikingBot.png)

### 5. Sessions

Browse or start sessions (`⌘N`). Click **Memory Impact** at the top right to see which memories a conversation added or updated.

Memories are extracted **after a session is committed** and then appear under `memories`.

![Sessions](Studio指南配图/08-会话.png)

### 6. Skills

Split into **User Skills** and **Shared Skills**. Add skills by pasting content or selecting a `SKILL.md` file (single file upload in the web UI). Click a card to view details and files.

![Skill Details](Studio指南配图/09-技能详情.png)

### 7. Compile

Synthesize a set of source materials into new documents using a skill. Built-in recipes include **Daily Report, Knowledge Distillation, Knowledge Wiki, and Session Q&A Weekly**, or pick any custom skill.

Steps: New Compile → choose recipe → **change the source directory** → set output directory → Start.

![New Compile](Studio指南配图/10-新建编译.png)

> ⚠️ **Common Pitfall**: The default source directory is `viking://user/default/resources`. If you forget to change it and it is empty, the task still reports "Completed" with an empty output folder.

The **Schedule** tab configures recurring compilation jobs, and **Copy Command** generates the equivalent CLI command.

### 8. Scheduled Sync

Supports Feishu / Lark, Git repositories, web pages/sites, and remote files. Intervals are in **minutes** (60 = hourly, 1440 = daily).

Use the list actions to trigger **Sync Now**, edit settings, inspect run history, or delete a sync job.

![Scheduled Sync](Studio指南配图/11-定时同步.png)

### 9. Task Center

Adding resources, committing sessions, and compiling documents all run in the background. **Check here first whenever an action seems to have no effect**: filter by type or status and expand failed jobs to see the error.

![Task Center](Studio指南配图/12-任务中心.png)

### 10. Request Logs & Monitor

- **Request Logs**: View success rate, all/error requests, paths, HTTP status codes, latency, and request IDs. Include the request ID when reporting issues.
- **Monitor**: Live health checks for Queue, Vector DB, Models, Filesystem, Locks, and Retrieval.

![Monitor](Studio指南配图/13-监控.png)

### 11. Other Pages

| Entry | Description |
|---|---|
| Agent Experience | Automatically extracted from committed sessions; displays a checklist when empty |
| OAuth Verification | Enter the 6-digit code shown by an MCP client to authorize access |
| Settings `/studio/settings` | Add, switch, edit, or remove server connections |
| Admin Console | Account, user, permission, and gateway management (mostly unavailable in dev mode) |

## 6. New Workbench Preview

Click **Try New UI** in the top bar to switch to the modern workbench, and **Back to Classic** to return.

| Capability | Description |
|---|---|
| Unified Import | Local uploads, web URLs, sync sources, compile schedules, and skills in one place |
| Global Search | `Ctrl+K` / `⌘K` semantic search with advanced filters |
| Multi-tab Content | Open multiple items in tabs with L0 / L1 and Preview / Source toggles |
| Side Panel | VikingBot and Terminal with `@` mentions |

![New Workbench](Studio指南配图/14-新版工作台.png)

## 7. Development Mode Limitations

OpenViking Personal runs in local development mode by default (no login required, local loopback only).

| Symptom | Cause | Solution |
|---|---|---|
| OVPack download returns 403 | Requires `api_key` auth mode and `root_api_key` | Switch to authenticated server mode if needed |
| Admin Console asks for admin auth | Same as above | Configure keys for multi-user/team deployments |
| Gateway management disabled | Off by default | Run `openviking-server init` or set `gateway.enabled` in `ov.conf` |

## 8. Troubleshooting

| Issue | Solution |
|---|---|
| Uploaded files do not show up in search | Open Task Center and confirm processing completed without errors |
| Web scraping failed | Check task details; usually caused by network or proxy restrictions |
| Compile succeeded with empty output | Verify the selected source directory is correct and non-empty |
| "Cannot read local encrypted credentials" | Browser local storage was cleared or moved; re-add the connection |
| Model errors | Check the "Models" component in Monitor; verify API Key, network, and system root certificates |

## 9. Best Practices

- Never import secrets, passwords, or confidential customer data directly into memories.
- `OVPack` archives are **unencrypted ZIP files** — store them carefully.
- Shared namespaces (`resources`, `agent`) are visible across the same account.
- Double-check the target URI before deleting, and create a snapshot for important items.

## 10. Tested Scope

| Verified | Viewed Only |
|---|---|
| Connection wizard, file upload, edit & save, all 4 search modes, session commit & memory extraction, VikingBot Q&A, manual compile | OAuth authorization, Feishu/Git sync, scheduled compile, OVPack import, move/delete, gateway admin |

## Further Reading

- [Official Studio Getting Started](https://docs.openviking.ai/en/getting-started/studio)
- [viking:// URI Specification](https://docs.openviking.ai/en/concepts/viking-uri)
- [Context Model](https://docs.openviking.ai/en/concepts/context-model)
