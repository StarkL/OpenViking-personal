# Changelog

<!--
Maintenance notes (not displayed in the UI):
- Add a new section at the top before building with the exact heading format "## x.y.z (YYYY-MM-DD)" matching app/VERSION.
- Use "### New / Improved / Fixed" for categories and "- " for bullet items. Write for end users without internal filenames.
-->

## 0.1.17 (2026-12-31)

### New
- Full bilingual support (Simplified Chinese & English) across the desktop UI, system tray menu, onboarding tour, agent setup prompts, built-in user guide, changelog, launcher dialogs, and Windows installer wizard
- Added a quick "中文 / EN" language switcher at the bottom-left sidebar for instant hot-switching without restarting; first launch automatically matches your installer or Windows display language

## 0.1.16 (2026-12-30)

### Improved
- Faster upgrade installs: skips reinstalling the portable runtime when unchanged, reducing upgrade time from minutes to seconds (takes effect starting from the next upgrade after this release)
- Added a "Cleanly reinstall runtime" option in the installer wizard for repairing broken installations

### Fixed
- The dsh command bundled with DeepSeek Harness Desktop is now recognized as the CLI edition and supports one-click integration

## 0.1.15 (2026-12-29)

### Fixed
- Claude Code, Codex, DeepSeek Harness, OpenCode, and Pi no longer falsely show as "Not Connected" after plugin integration

## 0.1.14 (2026-12-25)

### New
- Added the built-in "User Guide" tab with illustrated Studio documentation; moved the onboarding replay button to its top right
- Added MiniMax Code to supported agent integrations

### Improved
- Upgraded OpenViking core from 0.5.10 to 0.6.0 with full compatibility for existing memories and resources
- Updated agent integration plugins (click "Connect Selected" once in Agents to apply)

## 0.1.13 (2026-12-24)

### New
- Added a progress bar and item counter while rebuilding the vector index

### Improved
- Shows a clear "Starting" state and patience hint while the service initializes
- UI text and logs are now selectable and copyable

### Fixed
- Prevented slower first-time launches from being falsely reported as startup failures
- Prevented long vector reindex runs from being misreported as failed
- Displays "—" instead of 0 when memory count cannot be fetched
- Prevented auto-refresh from clearing selected text in the Logs viewer

## 0.1.12 (2026-12-23)

### Improved
- Upgraded OpenViking core from 0.5.9 to 0.5.10 without requiring migration
- Updated agent integration plugins with leaner tools plus move and rename support

### Fixed
- Fixed scrolling inside Studio's "Add Resource" modal when many items are listed
- Fixed broken image links in imported documents
- Fixed profile.md files being omitted during context assembly

## 0.1.11 (2026-12-23)

### New
- Added the "Logs" tab for viewing server logs and redacted error logs, with copy and open-folder buttons
- Added automatic redacted error logging to simplify bug reporting
- Added the "Changelog" tab to view version history inside the app
- Added "Copy Setup Prompt" on the Agents tab so any agent can connect itself

### Improved
- Reduced default embedding dimension from 3072 to 1024 for lower disk and memory usage, with automatic migration and reindex on supported models
- Refined agent status labels into Not Connected, Connected (Full), and Connected (MCP Only)
- Saving settings no longer auto-restarts the service unexpectedly
- Service start, stop, and restart progress/results now display immediately in Settings

### Fixed
- Fixed lingering background processes after quitting that blocked upgrade installs
- Fixed search errors when configured vector dimensions differed from model output
- Added timeout protection and a cancel button when vector reindexing stalls

## 0.1.10 (2026-12-21)

### Improved
- Agents now run against an independent Node.js copy outside the install directory so upgrades no longer require closing active agent sessions

## 0.1.9 (2026-12-21)

### New
- Displays the current app version in the sidebar and system tray tooltip

## 0.1.8 (2026-12-18)

### New
- Added an interactive onboarding tour for first-time setup

### Improved
- Prefills a default example gateway URL so users only need to adjust it and add an API Key
- Prompts with a dialog when a non-ASCII data directory is selected

## 0.1.7 (2026-12-18)

### Fixed
- Added a clear prompt when the data directory contains non-ASCII characters unsupported by the native vector engine on Windows

## 0.1.6 (2026-12-18)

### Improved
- Prevented agent status pills from wrapping and standardized undetected client labels

## 0.1.5 (2026-12-18)

### Fixed
- Fixed errors when VikingBot wrote memories

## 0.1.4 (2026-12-18)

### Improved
- Redesigned Settings layout so LLM and Embedding models can be tested independently

### Fixed
- Fixed backup export errors

## 0.1.3 (2026-12-18)

### New
- Added separate Gateway URL and API Key fields for the Embedding model (inherits LLM settings when blank)
- Displays local detection paths for each supported agent

### Improved
- Made start, stop, migration, and backup operations mutually exclusive to avoid conflicts

## 0.1.2 (2026-12-18)

### Fixed
- General stability improvements

## 0.1.0 ~ 0.1.1 (2026-12-17 ~ 12-18)

### New
- Initial release: one-click local OpenViking memory service and agent integration on Windows
