# marimo over MCP

A fork of [marimo](https://github.com/marimo-team/marimo) that unifies the editor's JSON endpoints, the Host Protocol, live kernel execution, and notebook event streams onto one stateless `/mcp` endpoint.

Open a notebook in the browser, point Claude Code, Codex, or any MCP client at `http://localhost:2718/mcp`, and pair on the live kernel without installing a separate `marimo pair` plugin or shell wrapper.

![Claude Code pairing with a live marimo notebook over /mcp to build a linked jscatter plot and National Gallery of Art gallery, inspect a selected cluster, and zoom to Rothko and Picasso works](.github/demo.gif)

[Watch full-resolution 1440x900 MP4 (.github/demo.mp4)](.github/demo.mp4)

## Architecture

Every JSON action goes through `/mcp`. The browser editor keeps marimo's existing `/ws` WebSocket and `/sse` fallback for kernel streaming, while agents and SDK clients share the same `/mcp` tools and event streams.

```mermaid
flowchart LR
  Agent["AI Client"] --> MCP["/mcp (tools, skills, MCP Events)"]
  SDK["SDK Client (flong)"] --> MCP
  Browser["Browser (flong)"] --> MCP
  Browser --> WS["/ws + /sse (kernel runtime stream)"]
```

<details open>
<summary><strong>Tool visibility via <a href="https://github.com/modelcontextprotocol/ext-apps">MCP Apps</a></strong></summary>

Editor-only actions set `_meta.ui.visibility: ["app"]`. The browser can call every editor endpoint over `/mcp` while AI clients only see model-facing tools.

</details>

<details open>
<summary><strong>Code mode</strong></summary>

`kernel_execute` runs Python synchronously in the live kernel scratchpad with `marimo._code_mode`, letting agents inspect live variables and widget state and batch cell edits without touching the `.py` file on disk.

</details>

<details open>
<summary><strong><a href="https://github.com/modelcontextprotocol/ext-skills">Skills over MCP</a> (SEP-2640)</strong></summary>

The server exposes marimo's bundled `marimo-pair` skill (`skill://marimo-pair/SKILL.md` and its references) natively over `skills/list`, `skills/get`, and `resources/read`, alongside `initialize` instructions.

</details>

<details open>
<summary><strong>Typed clients with <a href="https://github.com/holon-sh/flong">flong</a></strong></summary>

`flong` generates typed TypeScript, Python, and Go clients straight from `/mcp` tool schemas. Against a running marimo server:

```sh
uvx --from flong==0.0.1.dev8 flong generate . -s marimo=http://localhost:2718/mcp
```

Inside this repository, `make fe-codegen` runs `flong` at build time (via `uv run --isolated`, never in `pyproject.toml`) to regenerate marimo's own frontend client.

</details>

<details open>
<summary><strong>Streams over <a href="https://github.com/modelcontextprotocol/experimental-ext-triggers-events/blob/main/docs/design-sketch-proposal.md">MCP Events</a></strong></summary>

Host Protocol streams run over `/mcp`, implemented in `marimo/_server/host/streams.py`:

- **`catalog` stream** (`cursor`, `kinds`): Tracks workspace and notebook inventory changes across the server.
- **`notebook` stream** (`notebook_id`, `cursor`, `kinds`, `run_id`, `attachment_identity`, `attachment_kind`, `attachment_name`): Tracks cell edits, runs, outputs, and custom notebook events such as sending errors to an attached agent.

When a client subscribes (`events/subscribe`) or polls (`events/poll`), the server subscribes and captures state in one event-loop turn so no updates are dropped between snapshot and live events.

The browser editor's live kernel connection stays on marimo's upstream `/ws` WebSocket and `/sse` transport without changes.

</details>

## Quick start

```sh
make py && make fe
claude mcp add --transport http marimo http://localhost:2718/mcp
marimo edit notebook.py --no-token --port 2718
claude
```

## Pull request stack

The changes in this fork correspond to https://github.com/hughhan1/marimo/stack/40.
