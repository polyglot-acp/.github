# Polyglot

A native, cross-platform ecosystem for **ACP (Agent Client Protocol)** coding agents — combining a fast Flutter desktop (& future mobile) workbench, a single Rust ACP daemon & static spec layer, a self-hostable Go Hub/Relay server, and hot-swappable plugin suites.

## Repositories

| Repository | Stack | Role |
| :--- | :--- | :--- |
| [**polyglot-client**](https://github.com/polyglot-acp/polyglot-client) | Flutter (Dart) + Godot 4 | Native desktop workbench for ACP coding agents (`agy`, `codex-acp`, `grok`, Custom ACP) with rich Markdown & Web Chips, 120Hz embedded CEF browser, diff review, Git worktrees, cross-session orchestration, and 3D desktop pets. |
| [**polyglot-acpd**](https://github.com/polyglot-acp/polyglot-acpd) | Static Specs (JSON Schema / YAML) + Rust | **Single ACP Source of Truth.** Language-agnostic protocol/provider specs (`spec/`), golden NDJSON conformance fixtures, and the dynamic Rust ACP engine exposing both **FFI** (zero-IPC-hop desktop embedding) and **WS/UDS daemon** modes. |
| [**polyglot-server**](https://github.com/polyglot-acp/polyglot-server) | Go (+ embedded Web/PWA) | Self-hostable Hub & Relay server (`CGO_ENABLED=0` static binary): cross-device C2C relay, C2S headless `polyglot-acpd` backend, embedded Web/PWA client, and mobile push notifications. |
| [**polyglot-chips**](https://github.com/polyglot-acp/polyglot-chips) | YAML + SVG | Community & first-party hot-swappable Website Chip plugin suites (including the 26-product Alibaba Cloud showcase suite). |
| [**polyglot-webview-cef**](https://github.com/polyglot-acp/polyglot-webview-cef) | C++ / SwiftPM / Dart | Polyglot's CEF 149 off-screen WebView fork powering the 120Hz embedded side-panel browser on Windows and macOS. |

## Architecture at a Glance

```mermaid
flowchart TB
    D["polyglot-client\n(Desktop & Mobile Flutter)"] <-->|Outbound WSS / Hub Protocol v1| S["polyglot-server\n(Go Hub · C2C Relay · C2S Sync · Embedded Web · Push)"]
    W["Embedded Web / PWA"] <-->|WSS + REST| S
    S <-->|UDS / WS| ACPD["polyglot-acpd\n(Rust Core · Static Specs · providers/*.yaml)"]
    D -.->|Direct FFI| ACPD
    ACPD <-->|ACP over stdio| AGENTS["Antigravity · Codex · Grok · Custom ACP"]
```

Core public repositories are licensed under the **Apache License, Version 2.0** (`polyglot-chips` is licensed under the **MIT License**); see each repository's `LICENSE` file for details.
