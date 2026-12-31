"""Self-contained local Web UI for onboarding and managing iOS backup devices."""
# ruff: noqa: E501

from __future__ import annotations

_INDEX_HTML = r"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width,initial-scale=1">
  <title>iOS Backup Vault</title>
  <link rel="icon" href="/favicon.svg" type="image/svg+xml">
  <link rel="icon" href="/favicon.ico" sizes="any">
  <link rel="apple-touch-icon" href="/apple-touch-icon.png">
  <style>
    :root {
      color-scheme: dark;
      --bg: #0b1120;
      --surface: #111827;
      --surface-2: #1e293b;
      --surface-3: #0f172a;
      --border: rgba(148, 163, 184, 0.18);
      --border-strong: rgba(148, 163, 184, 0.32);
      --text: #f1f5f9;
      --muted: #94a3b8;
      --accent: #38bdf8;
      --accent-hover: #0ea5e9;
      --ok: #22c55e;
      --warn: #f59e0b;
      --err: #ef4444;
    }
    * { box-sizing: border-box; }
    html, body { max-width: 100%; overflow-x: hidden; }
    body {
      margin: 0;
      background: radial-gradient(ellipse at top, rgba(56, 189, 248, 0.12), var(--bg) 55%);
      color: var(--text);
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      line-height: 1.5;
      min-height: 100vh;
    }
    .sr-only {
      position: absolute;
      width: 1px;
      height: 1px;
      padding: 0;
      margin: -1px;
      overflow: hidden;
      clip: rect(0, 0, 0, 0);
      white-space: nowrap;
      border: 0;
    }
    .wrap {
      max-width: 1040px;
      margin: 0 auto;
      padding: 1.25rem 1.25rem 5rem;
    }
    header {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 0.75rem 1rem;
      margin-bottom: 1.15rem;
    }
    .brand-lockup {
      display: flex;
      align-items: center;
      gap: 0.78rem;
    }
    .brand-icon {
      width: 40px;
      height: 40px;
      flex-shrink: 0;
      border-radius: 10px;
      box-shadow: 0 4px 14px rgba(2, 132, 199, 0.28);
    }
    h1 { margin: 0; font-size: 1.45rem; font-weight: 700; letter-spacing: -0.02em; }
    h2 { margin: 0 0 0.75rem; font-size: 1.05rem; font-weight: 650; }
    h3 { margin: 0 0 0.45rem; font-size: 0.92rem; font-weight: 600; color: #cbd5e1; }
    .sub { color: var(--muted); font-size: 0.88rem; margin: 0.15rem 0 0; }
    .card {
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 14px;
      padding: 1.2rem;
      margin-bottom: 1rem;
      box-shadow: 0 10px 30px rgba(0, 0, 0, 0.28);
    }
    .card-header {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 0.6rem;
      margin-bottom: 0.75rem;
    }
    .card-header h2 { margin: 0; }
    .grid {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(300px, 1fr));
      gap: 1rem;
    }
    .row {
      display: flex;
      flex-wrap: wrap;
      gap: 0.55rem;
      align-items: center;
    }
    .row-between {
      display: flex;
      flex-wrap: wrap;
      gap: 0.6rem;
      align-items: center;
      justify-content: space-between;
    }
    .field {
      display: flex;
      flex-direction: column;
      gap: 0.3rem;
      margin-bottom: 0.75rem;
      flex: 1 1 180px;
    }
    label {
      font-size: 0.82rem;
      color: var(--muted);
      font-weight: 500;
    }
    input, select {
      background: var(--surface-2);
      border: 1px solid var(--border);
      border-radius: 8px;
      color: var(--text);
      padding: 0.55rem 0.75rem;
      font-size: 0.92rem;
      width: 100%;
    }
    input[type="checkbox"] {
      width: auto;
      margin: 0;
      accent-color: var(--accent);
    }
    input:focus, select:focus {
      outline: 2px solid rgba(56, 189, 248, 0.45);
      border-color: var(--accent);
    }
    .pw-wrap {
      position: relative;
      display: flex;
      align-items: center;
      width: 100%;
    }
    .pw-wrap input { padding-right: 4rem; }
    .pw-toggle {
      position: absolute;
      right: 0.35rem;
      background: transparent;
      color: var(--muted);
      border: 1px solid transparent;
      border-radius: 6px;
      padding: 0.28rem 0.5rem;
      font-size: 0.76rem;
      font-weight: 600;
    }
    .pw-toggle:hover:not(:disabled) {
      background: rgba(148, 163, 184, 0.14);
      color: var(--text);
    }
    button {
      background: var(--accent);
      color: #082f49;
      border: none;
      border-radius: 8px;
      padding: 0.52rem 0.92rem;
      font-size: 0.86rem;
      font-weight: 650;
      cursor: pointer;
      transition: background 0.15s ease, opacity 0.15s ease, border-color 0.15s ease;
    }
    button:hover:not(:disabled) { background: var(--accent-hover); }
    button:disabled { opacity: 0.45; cursor: not-allowed; }
    button.sm { padding: 0.34rem 0.65rem; font-size: 0.78rem; border-radius: 7px; }
    button.secondary {
      background: var(--surface-2);
      color: var(--text);
      border: 1px solid var(--border);
    }
    button.secondary:hover:not(:disabled) { background: #334155; }
    button.ghost {
      background: transparent;
      color: var(--muted);
      border: 1px solid var(--border);
    }
    button.ghost:hover:not(:disabled) {
      color: var(--text);
      background: rgba(148, 163, 184, 0.1);
    }
    button.danger {
      background: rgba(239, 68, 68, 0.16);
      color: #fca5a5;
      border: 1px solid rgba(239, 68, 68, 0.35);
    }
    button.danger:hover:not(:disabled) { background: rgba(239, 68, 68, 0.28); }
    button.danger-solid {
      background: #dc2626;
      color: #fff;
      border: 1px solid #ef4444;
    }
    button.danger-solid:hover:not(:disabled) { background: #b91c1c; }
    button.link-pill {
      background: rgba(245, 158, 11, 0.14);
      color: #fcd34d;
      border: 1px solid rgba(245, 158, 11, 0.35);
      border-radius: 999px;
      padding: 0.24rem 0.68rem;
      font-size: 0.78rem;
      font-weight: 600;
    }
    button.link-pill:hover:not(:disabled) { background: rgba(245, 158, 11, 0.24); }
    .tabs {
      display: flex;
      gap: 0.35rem;
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 12px;
      padding: 0.3rem;
      margin-bottom: 1rem;
      overflow-x: auto;
    }
    .tab-btn {
      flex: 1 1 auto;
      display: inline-flex;
      align-items: center;
      justify-content: center;
      gap: 0.45rem;
      background: transparent;
      color: var(--muted);
      border: 1px solid transparent;
      border-radius: 9px;
      padding: 0.52rem 0.85rem;
      font-size: 0.88rem;
      font-weight: 600;
      white-space: nowrap;
    }
    .tab-btn:hover:not(:disabled) {
      color: var(--text);
      background: rgba(148, 163, 184, 0.08);
    }
    .tab-btn.active {
      background: rgba(56, 189, 248, 0.16);
      color: #7dd3fc;
      border-color: rgba(56, 189, 248, 0.38);
    }
    .tab-dot {
      width: 8px;
      height: 8px;
      border-radius: 999px;
      background: var(--warn);
      box-shadow: 0 0 0 2px rgba(245, 158, 11, 0.22);
      flex-shrink: 0;
    }
    .pill {
      display: inline-flex;
      align-items: center;
      gap: 0.35rem;
      padding: 0.19rem 0.58rem;
      border-radius: 999px;
      font-size: 0.76rem;
      font-weight: 600;
      background: rgba(148, 163, 184, 0.14);
      color: #cbd5e1;
      border: 1px solid var(--border);
    }
    .pill.ok {
      background: rgba(34, 197, 94, 0.14);
      color: #86efac;
      border-color: rgba(34, 197, 94, 0.35);
    }
    .pill.warn {
      background: rgba(245, 158, 11, 0.14);
      color: #fcd34d;
      border-color: rgba(245, 158, 11, 0.35);
    }
    .pill.err {
      background: rgba(239, 68, 68, 0.15);
      color: #fca5a5;
      border-color: rgba(239, 68, 68, 0.35);
    }
    .pill.info {
      background: rgba(56, 189, 248, 0.14);
      color: #7dd3fc;
      border-color: rgba(56, 189, 248, 0.35);
    }
    .readiness-card {
      background: linear-gradient(135deg, rgba(245, 158, 11, 0.09), rgba(17, 24, 39, 0.96));
      border-color: rgba(245, 158, 11, 0.32);
    }
    .readiness-list {
      display: flex;
      flex-direction: column;
      gap: 0.5rem;
      margin-top: 0.65rem;
    }
    .readiness-item {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 0.5rem;
      padding: 0.55rem 0.75rem;
      border-radius: 9px;
      background: rgba(15, 23, 42, 0.72);
      border: 1px solid var(--border);
      font-size: 0.85rem;
    }
    .callout {
      border-radius: 10px;
      padding: 0.72rem 0.9rem;
      font-size: 0.84rem;
      margin-bottom: 0.85rem;
      border: 1px solid var(--border);
      background: var(--surface-3);
      color: #cbd5e1;
    }
    .callout.info {
      border-color: rgba(56, 189, 248, 0.35);
      background: rgba(56, 189, 248, 0.09);
      color: #bae6fd;
    }
    .callout.warn {
      border-color: rgba(245, 158, 11, 0.38);
      background: rgba(245, 158, 11, 0.1);
      color: #fde68a;
    }
    .callout.err {
      border-color: rgba(239, 68, 68, 0.42);
      background: rgba(239, 68, 68, 0.12);
      color: #fecaca;
    }
    .preflight-steps {
      margin: 0.3rem 0 0;
      padding-left: 1.2rem;
    }
    .preflight-steps li { margin: 0.18rem 0; }
    .device-card {
      background: var(--surface-2);
      border: 1px solid var(--border);
      border-radius: 11px;
      padding: 0.95rem 1rem;
      margin-bottom: 0.75rem;
      transition: border-color 0.2s ease, box-shadow 0.2s ease;
    }
    .device-card:last-child { margin-bottom: 0; }
    .device-card.highlight {
      border-color: var(--accent);
      box-shadow: 0 0 0 2px rgba(56, 189, 248, 0.28);
    }
    .device-name { font-size: 1rem; font-weight: 680; }
    .copy-chip {
      display: inline-flex;
      align-items: center;
      gap: 0.3rem;
      background: rgba(15, 23, 42, 0.7);
      color: var(--muted);
      border: 1px solid var(--border);
      border-radius: 6px;
      padding: 0.15rem 0.45rem;
      font-size: 0.76rem;
      font-weight: 500;
    }
    .copy-chip:hover:not(:disabled) {
      background: rgba(56, 189, 248, 0.14);
      color: #bae6fd;
      border-color: rgba(56, 189, 248, 0.35);
    }
    .ip-input { max-width: 210px; min-width: 150px; }
    .mono {
      font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
      font-size: 0.82rem;
    }
    .code-head {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 0.5rem;
      margin-top: 0.75rem;
    }
    .code-head:first-of-type { margin-top: 0.25rem; }
    .code-head h3 { margin: 0; }
    pre {
      background: #020617;
      border: 1px solid var(--border);
      border-radius: 8px;
      padding: 0.8rem;
      overflow-x: auto;
      font-size: 0.8rem;
      margin: 0.35rem 0 0;
      color: #e2e8f0;
    }
    .usb-chip {
      display: inline-flex;
      align-items: center;
      gap: 0.4rem;
      padding: 0.36rem 0.72rem;
      border-radius: 8px;
      background: rgba(56, 189, 248, 0.1);
      border: 1px solid rgba(56, 189, 248, 0.32);
      color: #bae6fd;
      cursor: pointer;
      font-size: 0.8rem;
      text-align: left;
    }
    .usb-chip:hover { background: rgba(56, 189, 248, 0.22); }
    .usb-chip.selected {
      background: rgba(56, 189, 248, 0.28);
      border-color: var(--accent);
      color: #e0f2fe;
      box-shadow: 0 0 0 2px rgba(56, 189, 248, 0.25);
    }
    .hidden { display: none !important; }
    .hint { font-size: 0.82rem; color: var(--muted); margin: 0.2rem 0 0.7rem; }
    .match-ok { color: #86efac; font-size: 0.78rem; margin: -0.35rem 0 0.65rem; }
    .match-err { color: #fca5a5; font-size: 0.78rem; margin: -0.35rem 0 0.65rem; }
    .checkbox-row {
      display: flex;
      align-items: center;
      gap: 0.5rem;
      font-size: 0.84rem;
      color: #cbd5e1;
      margin: 0.25rem 0 0.75rem;
      cursor: pointer;
    }
    .job-progress { margin-top: 0.65rem; }
    .stage-steps {
      display: flex;
      flex-wrap: wrap;
      gap: 0.4rem;
      margin-top: 0.55rem;
    }
    .stage-step {
      font-size: 0.75rem;
      font-weight: 600;
      padding: 0.16rem 0.55rem;
      border-radius: 999px;
      border: 1px solid var(--border);
      color: var(--muted);
      background: rgba(148, 163, 184, 0.08);
    }
    .stage-step.done {
      color: #86efac;
      border-color: rgba(34, 197, 94, 0.35);
      background: rgba(34, 197, 94, 0.12);
    }
    .stage-step.active {
      color: #7dd3fc;
      border-color: rgba(56, 189, 248, 0.5);
      background: rgba(56, 189, 248, 0.16);
    }
    .progress-meta {
      display: flex;
      justify-content: space-between;
      align-items: baseline;
      gap: 0.75rem;
      font-size: 0.84rem;
      color: var(--text);
      margin: 0.6rem 0 0.35rem;
    }
    .progress-track {
      width: 100%;
      height: 10px;
      border-radius: 999px;
      background: var(--surface-2);
      border: 1px solid var(--border);
      overflow: hidden;
      position: relative;
    }
    .progress-fill {
      height: 100%;
      border-radius: 999px;
      background: linear-gradient(90deg, #0ea5e9, #38bdf8, #7dd3fc);
      transition: width 0.35s ease;
    }
    .progress-fill.indeterminate {
      width: 35%;
      position: absolute;
      animation: progress-indeterminate 1.4s ease-in-out infinite;
    }
    @keyframes progress-indeterminate {
      0% { left: -35%; }
      100% { left: 100%; }
    }
    details.log-drawer {
      margin-top: 0.8rem;
      border-top: 1px solid var(--border);
      padding-top: 0.65rem;
    }
    details.card > summary, details.log-drawer > summary {
      list-style: none;
      cursor: pointer;
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 0.5rem;
      user-select: none;
    }
    details.card > summary::-webkit-details-marker,
    details.log-drawer > summary::-webkit-details-marker { display: none; }
    .summary-title {
      display: inline-flex;
      align-items: center;
      gap: 0.45rem;
      font-weight: 650;
      font-size: 0.92rem;
    }
    .summary-caret {
      display: inline-block;
      color: var(--muted);
      transition: transform 0.15s ease;
      font-size: 0.78rem;
    }
    details[open] > summary .summary-caret { transform: rotate(90deg); }
    pre.log-view {
      max-height: 220px;
      overflow-y: auto;
      font-size: 0.76rem;
      line-height: 1.45;
      white-space: pre-wrap;
      word-break: break-word;
      margin-top: 0.55rem;
    }
    .history-table-wrap {
      overflow-x: auto;
      margin-top: 0.7rem;
    }
    table.history-table {
      width: 100%;
      border-collapse: collapse;
      font-size: 0.82rem;
    }
    table.history-table th, table.history-table td {
      text-align: left;
      padding: 0.5rem 0.6rem;
      border-bottom: 1px solid var(--border);
      vertical-align: top;
      white-space: nowrap;
    }
    table.history-table td.err-col {
      white-space: normal;
      min-width: 140px;
      color: #fca5a5;
    }
    table.history-table th {
      color: var(--muted);
      font-size: 0.76rem;
      font-weight: 600;
      text-transform: uppercase;
      letter-spacing: 0.03em;
    }
    table.history-table tr:last-child td { border-bottom: none; }
    .toast-stack {
      position: fixed;
      right: 1rem;
      bottom: 1rem;
      z-index: 100;
      display: flex;
      flex-direction: column;
      gap: 0.55rem;
      width: min(400px, calc(100vw - 2rem));
      pointer-events: none;
    }
    .toast-item {
      pointer-events: auto;
      display: flex;
      align-items: flex-start;
      justify-content: space-between;
      gap: 0.65rem;
      padding: 0.72rem 0.85rem;
      border-radius: 10px;
      font-size: 0.85rem;
      box-shadow: 0 12px 32px rgba(0, 0, 0, 0.45);
      border: 1px solid var(--border-strong);
      background: #0f172a;
      color: var(--text);
    }
    .toast-item.ok {
      border-color: rgba(34, 197, 94, 0.45);
      background: #052e16;
      color: #dcfce7;
    }
    .toast-item.err {
      border-color: rgba(239, 68, 68, 0.5);
      background: #450a0a;
      color: #fee2e2;
    }
    .toast-item.info {
      border-color: rgba(56, 189, 248, 0.45);
      background: #082f49;
      color: #e0f2fe;
    }
    .toast-close {
      background: transparent;
      color: inherit;
      opacity: 0.78;
      padding: 0.05rem 0.35rem;
      font-size: 1rem;
      line-height: 1.2;
      flex-shrink: 0;
    }
    .toast-close:hover:not(:disabled) {
      background: rgba(255, 255, 255, 0.12);
      opacity: 1;
    }
    @media (max-width: 640px) {
      .wrap { padding: 1rem 0.75rem 5.5rem; }
      h1 { font-size: 1.25rem; }
      .card { padding: 0.9rem; }
      .tabs { gap: 0.18rem; padding: 0.22rem; scrollbar-width: none; }
      .tabs::-webkit-scrollbar { display: none; }
      .tab-btn { padding: 0.42rem 0.34rem; font-size: 0.72rem; gap: 0.22rem; }
      .ip-input { max-width: none; flex: 1 1 150px; }
      .toast-stack { right: 0.75rem; left: 0.75rem; bottom: 0.75rem; width: auto; }
      .msg-layout { grid-template-columns: 1fr !important; min-height: 0; }
      .msg-sidebar.mobile-hidden { display: none; }
      .msg-pane.mobile-hidden { display: none; }
      .msg-back-btn { display: inline-flex !important; }
    }
    .msg-toolbar {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 0.55rem;
      padding-bottom: 0.75rem;
      margin-bottom: 0.75rem;
      border-bottom: 1px solid var(--border);
    }
    .msg-layout {
      display: grid;
      grid-template-columns: 310px 1fr;
      gap: 0.85rem;
      min-height: 520px;
    }
    .msg-sidebar {
      display: flex;
      flex-direction: column;
      border: 1px solid var(--border);
      border-radius: 10px;
      background: var(--surface-3);
      overflow: hidden;
      max-height: 620px;
    }
    .msg-search-box {
      padding: 0.55rem;
      border-bottom: 1px solid var(--border);
      display: flex;
      gap: 0.35rem;
    }
    .msg-search-box input { padding: 0.4rem 0.55rem; font-size: 0.83rem; }
    .msg-chat-list {
      overflow-y: auto;
      flex: 1 1 auto;
    }
    .msg-chat-item {
      width: 100%;
      display: block;
      text-align: left;
      background: transparent;
      color: var(--text);
      border: none;
      border-bottom: 1px solid var(--border);
      border-radius: 0;
      padding: 0.62rem 0.72rem;
      font-weight: 400;
    }
    .msg-chat-item:hover:not(:disabled) { background: rgba(56, 189, 248, 0.09); }
    .msg-chat-item.active {
      background: rgba(56, 189, 248, 0.16);
      border-left: 3px solid var(--accent);
    }
    .msg-chat-top {
      display: flex;
      justify-content: space-between;
      align-items: baseline;
      gap: 0.4rem;
    }
    .msg-chat-title {
      font-weight: 650;
      font-size: 0.86rem;
      overflow: hidden;
      text-overflow: ellipsis;
      white-space: nowrap;
    }
    .msg-chat-date {
      font-size: 0.7rem;
      color: var(--muted);
      white-space: nowrap;
      flex-shrink: 0;
    }
    .msg-chat-preview {
      font-size: 0.78rem;
      color: var(--muted);
      overflow: hidden;
      text-overflow: ellipsis;
      white-space: nowrap;
      margin-top: 0.14rem;
    }
    .msg-pane {
      display: flex;
      flex-direction: column;
      border: 1px solid var(--border);
      border-radius: 10px;
      background: var(--surface-3);
      overflow: hidden;
      max-height: 620px;
    }
    .msg-pane-head {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 0.5rem;
      padding: 0.58rem 0.78rem;
      border-bottom: 1px solid var(--border);
      background: rgba(15, 23, 42, 0.85);
    }
    .msg-back-btn { display: none; }
    .msg-stream {
      flex: 1 1 auto;
      overflow-y: auto;
      padding: 0.8rem;
      display: flex;
      flex-direction: column;
      gap: 0.5rem;
    }
    .bubble-row {
      display: flex;
      flex-direction: column;
      max-width: 78%;
    }
    .bubble-row.me { align-self: flex-end; align-items: flex-end; }
    .bubble-row.them { align-self: flex-start; align-items: flex-start; }
    .bubble-meta {
      font-size: 0.7rem;
      color: var(--muted);
      margin-bottom: 0.16rem;
      padding: 0 0.25rem;
    }
    .bubble {
      padding: 0.48rem 0.72rem;
      border-radius: 13px;
      font-size: 0.86rem;
      line-height: 1.4;
      white-space: pre-wrap;
      word-break: break-word;
    }
    .bubble-row.me .bubble {
      background: #0284c7;
      color: #f0f9ff;
      border-bottom-right-radius: 4px;
    }
    .bubble-row.them .bubble {
      background: var(--surface-2);
      color: var(--text);
      border: 1px solid var(--border);
      border-bottom-left-radius: 4px;
    }
    .att-list {
      display: flex;
      flex-direction: column;
      gap: 0.4rem;
      margin-top: 0.35rem;
    }
    .att-img {
      max-width: min(290px, 65vw);
      max-height: 320px;
      border-radius: 9px;
      border: 1px solid var(--border);
      display: block;
      object-fit: cover;
    }
    .att-media {
      max-width: min(300px, 65vw);
      border-radius: 8px;
    }
    .att-link {
      display: inline-flex;
      align-items: center;
      gap: 0.35rem;
      font-size: 0.76rem;
      color: #7dd3fc;
      text-decoration: none;
      margin-top: 0.18rem;
    }
    .att-link:hover { text-decoration: underline; }
    .restore-mode-grid {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(170px, 1fr));
      gap: 0.5rem;
      margin: 0.5rem 0 0.75rem;
    }
    .mode-option {
      display: flex;
      align-items: flex-start;
      gap: 0.5rem;
      padding: 0.6rem 0.7rem;
      border-radius: 9px;
      border: 1px solid var(--border);
      background: var(--surface-3);
      cursor: pointer;
      font-size: 0.82rem;
    }
    .mode-option input[type="radio"] { width: auto; margin-top: 0.18rem; accent-color: var(--accent); }
    .staged-item {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 0.55rem;
      padding: 0.62rem 0.75rem;
      border-radius: 9px;
      border: 1px solid var(--border);
      background: var(--surface-3);
      margin-bottom: 0.5rem;
    }
    .staged-item:last-child { margin-bottom: 0; }
    .checklist-box {
      border: 1px solid rgba(245, 158, 11, 0.32);
      background: rgba(245, 158, 11, 0.06);
      border-radius: 10px;
      padding: 0.75rem 0.85rem;
      margin: 0.65rem 0 0.85rem;
    }
    .checklist-box .checkbox-row { margin: 0.32rem 0; }
    .sub-box {
      border: 1px solid var(--border);
      background: var(--surface-3);
      border-radius: 10px;
      padding: 0.8rem 0.9rem;
      margin: 0.55rem 0 0.85rem;
    }
    .sched-status-grid {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(240px, 1fr));
      gap: 0.65rem;
      margin-top: 0.65rem;
    }
    .sched-dev-card {
      border: 1px solid var(--border);
      background: var(--surface-2);
      border-radius: 9px;
      padding: 0.7rem 0.85rem;
      font-size: 0.82rem;
    }
    .per-dev-override {
      border: 1px solid var(--border);
      background: var(--surface-2);
      border-radius: 9px;
      padding: 0.7rem 0.85rem;
      margin-bottom: 0.6rem;
    }
    .per-dev-override:last-child { margin-bottom: 0; }
  </style>
</head>
<body>
  <div class="wrap">
    <header>
      <div class="brand-lockup">
        <svg class="brand-icon" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512" width="40" height="40" aria-hidden="true">
          <rect x="24" y="24" width="464" height="464" rx="108" ry="108" fill="#0f172a"/>
          <rect x="208" y="90" width="170" height="280" rx="28" ry="28" fill="#0284c7"/>
          <rect x="172" y="116" width="170" height="284" rx="28" ry="28" fill="#38bdf8"/>
          <rect x="134" y="142" width="170" height="288" rx="30" ry="30" fill="#f8fafc"/>
          <rect x="196" y="158" width="46" height="11" rx="5.5" ry="5.5" fill="#0f172a"/>
          <circle cx="219" cy="268" r="19" fill="#38bdf8"/>
          <rect x="209" y="276" width="20" height="38" rx="10" ry="10" fill="#38bdf8"/>
        </svg>
        <div>
          <h1>iOS Backup Vault</h1>
          <p class="sub">Local encrypted iOS backup, Messages &amp; Restic vault</p>
        </div>
      </div>
      <div class="row">
        <span id="health-pill" class="pill">Checking health…</span>
        <span id="inhibit-pill" class="pill hidden">Sleep Inhibit</span>
        <button id="lock-btn" class="secondary sm hidden" type="button">Lock</button>
      </div>
    </header>

    <section id="auth-card" class="card hidden">
      <h2>Unlock with Worker Auth Token</h2>
      <p class="hint">
        Paste your <code>WORKER_AUTH_TOKEN</code> (stored only in this browser tab's
        <code>sessionStorage</code> and sent as an <code>Authorization: Bearer</code> header).
      </p>
      <form id="auth-form" class="row">
        <input type="text" name="username" value="ios-backup-vault" autocomplete="username" class="sr-only" tabindex="-1" aria-hidden="true">
        <div class="pw-wrap" style="flex:1 1 260px;">
          <input id="token-input" type="password" placeholder="Paste WORKER_AUTH_TOKEN…" autocomplete="current-password" required>
          <button class="pw-toggle" type="button" data-toggle-pw="token-input">Show</button>
        </div>
        <button type="submit">Unlock</button>
      </form>
    </section>

    <div id="app" class="hidden">
      <nav class="tabs" role="tablist" aria-label="Workspace navigation">
        <button id="tab-btn-dashboard" class="tab-btn active" type="button" role="tab" data-tab="dashboard" aria-selected="true">
          Dashboard
        </button>
        <button id="tab-btn-messages" class="tab-btn" type="button" role="tab" data-tab="messages" aria-selected="false">
          Messages
        </button>
        <button id="tab-btn-restore" class="tab-btn" type="button" role="tab" data-tab="restore" aria-selected="false">
          Restore
        </button>
        <button id="tab-btn-setup" class="tab-btn" type="button" role="tab" data-tab="setup" aria-selected="false">
          Pair &amp; Setup
          <span id="badge-setup" class="tab-dot hidden" title="Setup action needed"></span>
        </button>
        <button id="tab-btn-settings" class="tab-btn" type="button" role="tab" data-tab="settings" aria-selected="false">
          Settings
          <span id="badge-settings" class="tab-dot hidden" title="Restic passphrase not configured"></span>
        </button>
      </nav>

      <div id="tab-dashboard" role="tabpanel">
        <section id="readiness-banner" class="card readiness-card hidden">
          <div class="row-between">
            <h2 style="margin:0;">Setup Checklist</h2>
            <span id="readiness-summary" class="pill warn">Action needed</span>
          </div>
          <div id="readiness-list" class="readiness-list"></div>
        </section>

        <section class="card">
          <div class="card-header">
            <h2>Worker Status</h2>
            <div class="row">
              <button id="refresh-btn" class="secondary sm" type="button">Refresh</button>
              <button id="cancel-btn" class="danger sm hidden" type="button">Cancel Active Job</button>
              <span id="cancel-confirm-wrap" class="row hidden">
                <button id="cancel-confirm-btn" class="danger-solid sm" type="button">Confirm Cancel?</button>
                <button id="cancel-keep-btn" class="ghost sm" type="button">Keep Running</button>
              </span>
            </div>
          </div>
          <div id="job-status" class="hint" style="margin:0;">Loading…</div>

          <details id="live-log-details" class="log-drawer">
            <summary>
              <span class="summary-title">
                <span class="summary-caret">&#9656;</span>
                Live Output Log
                <span id="live-log-count" class="pill hidden">0</span>
              </span>
              <button id="copy-log-btn" class="secondary sm" type="button">Copy Log</button>
            </summary>
            <pre id="live-log-pre" class="log-view mono">No job output yet.</pre>
          </details>
        </section>

        <section class="card">
          <div class="card-header">
            <h2>Configured Devices &amp; Backups</h2>
            <button id="goto-pair-btn" class="secondary sm" type="button">+ Pair New Device</button>
          </div>
          <div id="devices-list"><p class="hint" style="margin:0;">Loading devices…</p></div>
        </section>

        <details id="history-details" class="card">
          <summary>
            <span class="summary-title">
              <span class="summary-caret">&#9656;</span>
              Recent Jobs
              <span id="history-count" class="pill">0</span>
            </span>
            <span class="hint" style="margin:0;">Last 20 persisted runs</span>
          </summary>
          <div id="history-body" class="history-table-wrap">
            <p class="hint" style="margin:0;">No completed jobs recorded yet.</p>
          </div>
        </details>
      </div>

      <div id="tab-messages" class="hidden" role="tabpanel">
        <section id="msg-locked-card" class="card">
          <h2>Unlock Messages Viewer</h2>
          <div class="callout info">
            <strong>Zero-stored-password mode:</strong> Your iOS backup password is never saved on Unraid and no plaintext HTML archive sits on disk. Unlocking keeps a decrypted copy only in a private temporary session folder (auto-locked after 30 minutes of inactivity or when you click <strong>Lock Messages</strong>).
          </div>
          <form id="msg-unlock-form">
            <input type="text" name="username" value="ios-messages-viewer" autocomplete="username" class="sr-only" tabindex="-1" aria-hidden="true">
            <div class="row" style="align-items:flex-end;">
              <div class="field">
                <label for="msg-device">Device</label>
                <select id="msg-device" required></select>
              </div>
              <div class="field">
                <label for="msg-snapshot">Backup / Restic Snapshot</label>
                <div class="row" style="flex-wrap:nowrap;">
                  <select id="msg-snapshot">
                    <option value="latest">Latest backup</option>
                  </select>
                  <button id="msg-refresh-snaps-btn" class="secondary sm" type="button" title="Load Restic snapshots">Refresh</button>
                </div>
              </div>
            </div>
            <div class="row" style="align-items:flex-end;">
              <div class="field">
                <label for="msg-pw">iOS Backup Encryption Password</label>
                <div class="pw-wrap">
                  <input id="msg-pw" type="password" autocomplete="current-password" placeholder="Enter your iOS backup password" required>
                  <button class="pw-toggle" type="button" data-toggle-pw="msg-pw">Show</button>
                </div>
              </div>
              <button id="msg-unlock-btn" type="submit" style="margin-bottom:0.75rem;">Unlock Messages</button>
            </div>
          </form>
        </section>

        <section id="msg-reader-card" class="card hidden">
          <div class="msg-toolbar">
            <div class="row">
              <span class="pill ok">Unlocked</span>
              <strong id="msg-session-device"></strong>
              <span id="msg-session-snap" class="pill info mono">latest</span>
              <span id="msg-session-meta" class="hint" style="margin:0;"></span>
            </div>
            <div class="row">
              <button id="msg-export-zip-btn" class="secondary sm" type="button">Export HTML (.zip)</button>
              <button id="msg-lock-btn" class="danger sm" type="button">Lock Messages</button>
            </div>
          </div>
          <div class="msg-layout">
            <aside id="msg-sidebar" class="msg-sidebar">
              <form id="msg-search-form" class="msg-search-box">
                <input id="msg-search-input" type="search" placeholder="Search chats or messages…">
                <button class="secondary sm" type="submit">Go</button>
              </form>
              <div id="msg-chat-list" class="msg-chat-list">
                <p class="hint" style="padding:0.75rem;margin:0;">Select a conversation.</p>
              </div>
            </aside>
            <div id="msg-pane" class="msg-pane mobile-hidden">
              <div class="msg-pane-head">
                <div class="row" style="min-width:0;">
                  <button id="msg-back-btn" class="ghost sm msg-back-btn" type="button">&larr; Chats</button>
                  <strong id="msg-active-title" style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">Select a conversation</strong>
                </div>
                <span id="msg-active-meta" class="hint" style="margin:0;white-space:nowrap;"></span>
              </div>
              <div id="msg-stream" class="msg-stream">
                <p class="hint" style="margin:auto;text-align:center;">Choose a conversation on the left to read messages.<br>HEIC photos transcode to JPEG automatically.</p>
              </div>
            </div>
          </div>
        </section>
      </div>

      <div id="tab-restore" class="hidden" role="tabpanel">
        <section class="card">
          <div class="card-header">
            <h2>Select Device &amp; Snapshot</h2>
            <button id="restore-refresh-snaps-btn" class="secondary sm" type="button">Refresh Snapshots</button>
          </div>
          <div class="row">
            <div class="field" style="margin-bottom:0;">
              <label for="restore-device">Device</label>
              <select id="restore-device"></select>
            </div>
            <div class="field" style="margin-bottom:0;">
              <label for="restore-snapshot">Source Backup / Restic Snapshot</label>
              <select id="restore-snapshot">
                <option value="latest">Latest backup</option>
              </select>
            </div>
          </div>
          <p id="restore-snap-status" class="hint" style="margin:0.5rem 0 0;"></p>
        </section>

        <section class="card">
          <div class="card-header">
            <h2>Stage Snapshot for Finder / Apple Devices (SMB)</h2>
            <button id="stage-snapshot-btn" class="secondary sm" type="button">Stage Selected Snapshot</button>
          </div>
          <p class="hint">
            Restores a full encrypted Restic snapshot into <code>&lt;device&gt;/restores/&lt;short_id&gt;/&lt;udid&gt;/</code> with Unraid SMB ownership so macOS Finder or Windows Apple Devices can restore directly over USB.
          </p>
          <div id="staged-list"><p class="hint" style="margin:0;">No staged restore folders.</p></div>
        </section>

        <section class="card">
          <h2>Guided USB Restore</h2>
          <div class="callout warn">
            <strong>Important:</strong> USB restore requires a direct USB cable to this Unraid server, <strong>Find My iPhone turned OFF</strong>, and will reboot the device. Selective modes use the same <code>mobilebackup2</code> protocol as iMazing and <strong>overwrite</strong> (do not merge) the selected database. Your <code>latest/</code> backup is never modified.
          </div>
          <form id="restore-form">
            <input type="text" name="username" value="ios-usb-restore" autocomplete="username" class="sr-only" tabindex="-1" aria-hidden="true">
            <label style="display:block;margin-bottom:0.35rem;">Restore Mode</label>
            <div class="restore-mode-grid">
              <label class="mode-option">
                <input type="radio" name="restore-mode" value="full" checked>
                <span><strong>Full Restore</strong><br><span class="hint" style="margin:0;">Recommended full device restore (apps, settings, data).</span></span>
              </label>
            </div>
            <details style="margin-bottom:0.75rem;">
              <summary style="cursor:pointer;font-size:0.86rem;font-weight:600;color:#7dd3fc;">Advanced: Selective Restore (iMazing-style)</summary>
              <div class="restore-mode-grid" style="margin-top:0.55rem;">
                <label class="mode-option">
                  <input type="radio" name="restore-mode" value="messages">
                  <span><strong>Messages Only</strong><br><span class="hint" style="margin:0;">Overwrites SMS/iMessage DB &amp; media.</span></span>
                </label>
                <label class="mode-option">
                  <input type="radio" name="restore-mode" value="contacts">
                  <span><strong>Contacts Only</strong><br><span class="hint" style="margin:0;">Overwrites AddressBook database.</span></span>
                </label>
                <label class="mode-option">
                  <input type="radio" name="restore-mode" value="call_history">
                  <span><strong>Call History Only</strong><br><span class="hint" style="margin:0;">Overwrites CallHistory.storedata.</span></span>
                </label>
              </div>
            </details>

            <label class="checkbox-row">
              <input id="restore-safety-backup" type="checkbox" checked>
              <span><strong>Run pre-restore USB safety backup first</strong> (recommended)</span>
            </label>

            <div class="checklist-box">
              <strong style="font-size:0.85rem;">Pre-Restore Safety Checklist</strong>
              <label class="checkbox-row"><input class="restore-check" type="checkbox"><span>iPhone/iPad is plugged into Unraid via USB cable and unlocked</span></label>
              <label class="checkbox-row"><input class="restore-check" type="checkbox"><span>Find My iPhone is turned <strong>OFF</strong> on the device</span></label>
              <label class="checkbox-row"><input class="restore-check" type="checkbox"><span>This device is already trusted/paired with this worker</span></label>
              <label class="checkbox-row"><input class="restore-check" type="checkbox"><span>I understand the device will reboot and selected data will be overwritten</span></label>
            </div>

            <div class="row" style="align-items:flex-end;">
              <div class="field">
                <label for="restore-confirm-device">Type exact device name to confirm (<code id="restore-target-label">select device</code>)</label>
                <input id="restore-confirm-device" type="text" placeholder="Exact device name" autocomplete="off" required>
              </div>
              <div class="field">
                <label for="restore-pw">iOS Backup Encryption Password</label>
                <div class="pw-wrap">
                  <input id="restore-pw" type="password" autocomplete="current-password" placeholder="Enter backup password" required>
                  <button class="pw-toggle" type="button" data-toggle-pw="restore-pw">Show</button>
                </div>
              </div>
            </div>
            <button id="restore-submit-btn" type="submit" class="danger-solid" disabled>Start USB Restore</button>
          </form>
        </section>
      </div>

      <div id="tab-setup" class="hidden" role="tabpanel">
        <div class="grid">
          <section class="card">
            <h2>Step 1 — Pair New Device over USB</h2>
            <div class="callout info">
              <strong>Before clicking Pair:</strong>
              <ol class="preflight-steps">
                <li>Unlock the iPhone/iPad to the <strong>Home Screen</strong> and keep it awake.</li>
                <li>Click <strong>Pair &amp; Enable Wi-Fi Sync</strong> (waits up to 45s if locked).</li>
                <li>Tap <strong>Trust This Computer</strong> and enter your device passcode.</li>
              </ol>
            </div>
            <div class="row" style="margin-bottom:0.65rem;">
              <button id="scan-usb-btn" class="secondary sm" type="button">Scan USB Devices</button>
              <span id="usb-scan-status" class="hint" style="margin:0;"></span>
            </div>
            <div id="usb-list" class="row" style="margin-bottom:0.75rem;"></div>
            <div id="pair-error-box" class="callout err hidden"></div>
            <form id="pair-form">
              <div class="field">
                <label for="pair-name">Device Name (letters, numbers, dashes)</label>
                <input id="pair-name" type="text" placeholder="willy-iphone" pattern="[A-Za-z0-9][A-Za-z0-9._-]{0,63}" required>
              </div>
              <div class="field">
                <label for="pair-ip">Static LAN IP on Pikachu (optional now, recommended)</label>
                <input id="pair-ip" type="text" placeholder="192.168.1.50">
              </div>
              <div class="field">
                <label for="pair-udid">UDID (leave blank to auto-detect single USB device)</label>
                <input id="pair-udid" type="text" class="mono" placeholder="Auto-detected on pair">
              </div>
              <button id="pair-submit" type="submit">Pair &amp; Enable Wi-Fi Sync</button>
            </form>
          </section>

          <section class="card">
            <h2>Step 2 — Enable Encrypted Backups</h2>
            <p class="hint">
              Turns on iOS backup encryption over USB. <strong>Zero-stored-password mode:</strong> this password is <em>never</em> saved on Unraid — keep it in your password manager to unlock Messages or restore later.
            </p>
            <form id="enc-form">
              <input type="text" name="username" value="ios-backup-encryption" autocomplete="username" class="sr-only" tabindex="-1" aria-hidden="true">
              <div class="field">
                <label for="enc-device">Paired Device</label>
                <select id="enc-device" required></select>
              </div>
              <div class="field">
                <label for="enc-pw">iOS Backup Encryption Password</label>
                <div class="pw-wrap">
                  <input id="enc-pw" type="password" autocomplete="new-password" placeholder="Choose or enter existing backup password" required>
                  <button class="pw-toggle" type="button" data-toggle-pw="enc-pw">Show</button>
                </div>
              </div>
              <div class="field">
                <label for="enc-pw-confirm">Confirm Password</label>
                <div class="pw-wrap">
                  <input id="enc-pw-confirm" type="password" autocomplete="new-password" placeholder="Confirm password" required>
                  <button class="pw-toggle" type="button" data-toggle-pw="enc-pw-confirm">Show</button>
                </div>
              </div>
              <div id="enc-pw-match" class="hidden"></div>
              <label id="enc-overwrite-wrap" class="checkbox-row hidden">
                <input id="enc-overwrite" type="checkbox">
                <span>Re-verify encryption on device</span>
              </label>
              <button id="enc-submit" type="submit">Enable Encryption on Device</button>
            </form>
          </section>
        </div>
      </div>

      <div id="tab-settings" class="hidden" role="tabpanel">
        <section class="card">
          <div class="card-header">
            <h2>Manage Devices</h2>
            <button id="settings-goto-pair-btn" class="secondary sm" type="button">+ Pair New Device</button>
          </div>
          <p class="hint">
            Assign each device's static LAN IP (updates the snippets below live) or remove a device from <code>devices.json</code> without deleting backup files on disk.
          </p>
          <div id="manage-devices-list"><p class="hint" style="margin:0;">No devices paired yet.</p></div>
        </section>

        <section id="restic-card" class="card">
          <div class="card-header">
            <div>
              <h2>Restic Repository Passphrase</h2>
              <p class="hint" style="margin:0.15rem 0 0;">
                Encrypts local point-in-time snapshots under <code>/mnt/user/backups/iphone/&lt;device&gt;/restic-repo</code>.
              </p>
            </div>
            <div class="row">
              <span id="restic-pill" class="pill">Checking…</span>
              <button id="restic-replace-btn" class="secondary sm hidden" type="button">Change Password</button>
            </div>
          </div>
          <div id="restic-rotate-info" class="callout info hidden">
            Changing the Restic passphrase safely adds and verifies a new key on all existing Restic repositories, atomically updates <code>0600 /config/secrets/restic.pass</code>, and removes the old key.
          </div>
          <div id="restic-caution" class="callout warn hidden">
            Overwrite-only mode updates <code>/config/secrets/restic.pass</code> and does <strong>not</strong> re-key existing Restic repositories.
            Only use this if correcting a wrong saved passphrase or initializing fresh repositories.
          </div>
          <form id="restic-form">
            <input type="text" name="username" value="restic-repository" autocomplete="username" class="sr-only" tabindex="-1" aria-hidden="true">
            <div class="row" style="align-items:flex-end;">
              <div class="field" style="margin-bottom:0.5rem;">
                <label for="restic-pw">New Restic Passphrase</label>
                <div class="pw-wrap">
                  <input id="restic-pw" type="password" placeholder="New restic passphrase" autocomplete="new-password" required>
                  <button class="pw-toggle" type="button" data-toggle-pw="restic-pw">Show</button>
                </div>
              </div>
              <div class="field" style="margin-bottom:0.5rem;">
                <label for="restic-pw-confirm">Confirm Passphrase</label>
                <div class="pw-wrap">
                  <input id="restic-pw-confirm" type="password" placeholder="Confirm passphrase" autocomplete="new-password" required>
                  <button class="pw-toggle" type="button" data-toggle-pw="restic-pw-confirm">Show</button>
                </div>
              </div>
              <button id="restic-submit" type="submit" style="margin-bottom:0.5rem;">Save Restic Password</button>
            </div>
            <div id="restic-pw-match" class="hidden" style="margin-top:0.2rem;"></div>
            <details id="restic-advanced" class="hidden" style="margin-top:0.65rem;">
              <summary style="cursor:pointer;font-size:0.84rem;font-weight:600;color:var(--muted);">Advanced recovery options</summary>
              <div style="margin-top:0.55rem;">
                <div class="field" style="max-width:420px;margin-bottom:0.5rem;">
                  <label for="restic-current-pw">Current Restic Passphrase (optional — leave blank to use saved <code>restic.pass</code>)</label>
                  <div class="pw-wrap">
                    <input id="restic-current-pw" type="password" placeholder="Only needed if saved restic.pass is out of sync" autocomplete="current-password">
                    <button class="pw-toggle" type="button" data-toggle-pw="restic-current-pw">Show</button>
                  </div>
                </div>
                <label class="checkbox-row" style="margin-bottom:0;">
                  <input id="restic-overwrite-only" type="checkbox">
                  <span>Overwrite <code>/config/secrets/restic.pass</code> only (do NOT re-key existing repos)</span>
                </label>
              </div>
            </details>
          </form>
        </section>

        <section id="scheduler-card" class="card">
          <div class="card-header">
            <div>
              <h2>Automated Scheduler &amp; Battery Guard</h2>
              <p class="hint" style="margin:0.15rem 0 0;">
                Optional built-in schedule for standalone Docker/Unraid deployments.
              </p>
            </div>
            <span id="sched-state-pill" class="pill">Disabled</span>
          </div>
          <div class="callout info">
            <strong>External Pi Coordinator Users:</strong> Built-in scheduling is <strong>disabled by default</strong>. Keep it disabled if you run the Raspberry Pi HA coordinator so the two schedulers never compete.
          </div>
          <form id="scheduler-form">
            <label class="checkbox-row">
              <input id="sched-enabled" type="checkbox">
              <span><strong>Enable built-in automated backups</strong></span>
            </label>
            <div class="row">
              <div class="field">
                <label for="sched-interval">Interval (hours, 1–720)</label>
                <input id="sched-interval" type="number" min="1" max="720" value="24" required>
              </div>
              <div class="field">
                <label for="sched-win-start">Window Start (24h)</label>
                <input id="sched-win-start" type="time" value="09:00" required>
              </div>
              <div class="field">
                <label for="sched-win-end">Window End (24h)</label>
                <input id="sched-win-end" type="time" value="22:30" required>
              </div>
            </div>
            <div class="row">
              <div class="field">
                <label for="sched-tz">Timezone (IANA)</label>
                <input id="sched-tz" type="text" list="tz-suggestions" value="America/Los_Angeles" placeholder="America/Los_Angeles" required>
                <datalist id="tz-suggestions">
                  <option value="America/Los_Angeles"></option>
                  <option value="America/Denver"></option>
                  <option value="America/Chicago"></option>
                  <option value="America/New_York"></option>
                  <option value="UTC"></option>
                  <option value="Europe/London"></option>
                  <option value="Europe/Berlin"></option>
                  <option value="Asia/Tokyo"></option>
                  <option value="Australia/Sydney"></option>
                </datalist>
              </div>
              <div class="field">
                <label for="sched-passcode-timeout">Passcode Wait Timeout (30–1800s)</label>
                <input id="sched-passcode-timeout" type="number" min="30" max="1800" value="300" required>
              </div>
            </div>

            <div class="sub-box">
              <label class="checkbox-row" style="margin-top:0;">
                <input id="sched-battery-guard" type="checkbox" checked>
                <span><strong>Enable Battery &amp; Charging Pre-Backup Guard</strong> (queries <code>com.apple.mobile.battery</code> before scheduled runs)</span>
              </label>
              <div class="row" style="align-items:flex-end;">
                <div class="field" style="margin-bottom:0;max-width:220px;">
                  <label for="sched-min-battery">Minimum Battery % (0–100)</label>
                  <input id="sched-min-battery" type="number" min="0" max="100" value="20" required>
                </div>
                <label class="checkbox-row" style="margin-bottom:0.35rem;">
                  <input id="sched-require-charging" type="checkbox">
                  <span>Require device plugged in / charging</span>
                </label>
              </div>
            </div>

            <details id="sched-per-device-details" style="margin-bottom:0.85rem;">
              <summary style="cursor:pointer;font-size:0.86rem;font-weight:600;color:#7dd3fc;">Per-Device Schedule Overrides (optional)</summary>
              <div id="sched-per-device-list" style="margin-top:0.65rem;">
                <p class="hint" style="margin:0;">Pair a device to configure per-device overrides.</p>
              </div>
            </details>

            <div class="row">
              <button id="sched-save-btn" type="submit">Save Settings</button>
              <button id="sched-refresh-btn" class="secondary sm" type="button">Refresh Status</button>
            </div>
          </form>

          <div style="margin-top:0.95rem;border-top:1px solid var(--border);padding-top:0.75rem;">
            <div class="row-between">
              <h3 style="margin:0;">Scheduler Status</h3>
              <span id="sched-status-summary" class="hint" style="margin:0;">Loading…</span>
            </div>
            <div id="sched-status-list" class="sched-status-grid"></div>
          </div>
        </section>

        <section id="notifications-card" class="card">
          <div class="card-header">
            <div>
              <h2>Notifications &amp; Webhooks</h2>
              <p class="hint" style="margin:0.15rem 0 0;">
                Send alerts for backup success, failures, expired Wi-Fi pairing, and overdue devices. Secrets are stored <code>0600</code> and masked on read.
              </p>
            </div>
            <span id="notif-state-pill" class="pill">Disabled</span>
          </div>
          <form id="notif-form">
            <input type="text" name="username" value="ios-backup-vault-notifications" autocomplete="username" class="sr-only" tabindex="-1" aria-hidden="true">
            <label class="checkbox-row">
              <input id="notif-enabled" type="checkbox">
              <span><strong>Enable notifications</strong></span>
            </label>
            <div class="row">
              <div class="field">
                <label for="notif-provider">Provider</label>
                <select id="notif-provider">
                  <option value="none">None (disabled)</option>
                  <option value="discord">Discord Webhook</option>
                  <option value="telegram">Telegram Bot</option>
                  <option value="ntfy">ntfy</option>
                  <option value="generic">Generic JSON Webhook</option>
                </select>
              </div>
              <div class="field" style="max-width:240px;">
                <label for="notif-overdue-days">Overdue Alert Threshold (days, 1–365)</label>
                <input id="notif-overdue-days" type="number" min="1" max="365" step="1" value="7" required>
              </div>
            </div>

            <div id="notif-fields-discord" class="sub-box hidden">
              <div class="field" style="margin-bottom:0.35rem;">
                <div class="row-between">
                  <label for="notif-discord-url">Discord Webhook URL</label>
                  <span id="notif-discord-url-status" class="pill hidden"></span>
                </div>
                <div class="pw-wrap">
                  <input id="notif-discord-url" type="password" autocomplete="new-password" placeholder="https://discord.com/api/webhooks/...">
                  <button class="pw-toggle" type="button" data-toggle-pw="notif-discord-url">Show</button>
                </div>
              </div>
              <label id="notif-clear-discord-wrap" class="checkbox-row hidden" style="margin-bottom:0;">
                <input id="notif-clear-discord-url" type="checkbox">
                <span>Clear saved Discord webhook URL</span>
              </label>
            </div>

            <div id="notif-fields-telegram" class="sub-box hidden">
              <div class="field">
                <div class="row-between">
                  <label for="notif-telegram-token">Telegram Bot Token</label>
                  <span id="notif-telegram-token-status" class="pill hidden"></span>
                </div>
                <div class="pw-wrap">
                  <input id="notif-telegram-token" type="password" autocomplete="new-password" placeholder="123456789:ABC...">
                  <button class="pw-toggle" type="button" data-toggle-pw="notif-telegram-token">Show</button>
                </div>
              </div>
              <label id="notif-clear-telegram-wrap" class="checkbox-row hidden" style="margin-top:-0.25rem;margin-bottom:0.6rem;">
                <input id="notif-clear-telegram-token" type="checkbox">
                <span>Clear saved Telegram bot token</span>
              </label>
              <div class="field" style="margin-bottom:0;">
                <label for="notif-telegram-chat-id">Telegram Chat ID</label>
                <input id="notif-telegram-chat-id" type="text" placeholder="e.g. 123456789 or -1001234567890">
              </div>
            </div>

            <div id="notif-fields-ntfy" class="sub-box hidden">
              <div class="field">
                <div class="row-between">
                  <label for="notif-ntfy-url">ntfy Topic URL</label>
                  <span id="notif-ntfy-url-status" class="pill hidden"></span>
                </div>
                <div class="pw-wrap">
                  <input id="notif-ntfy-url" type="password" autocomplete="new-password" placeholder="https://ntfy.sh/my-ios-backup-topic">
                  <button class="pw-toggle" type="button" data-toggle-pw="notif-ntfy-url">Show</button>
                </div>
              </div>
              <label id="notif-clear-ntfy-url-wrap" class="checkbox-row hidden" style="margin-top:-0.25rem;margin-bottom:0.6rem;">
                <input id="notif-clear-ntfy-url" type="checkbox">
                <span>Clear saved ntfy URL</span>
              </label>
              <div class="field" style="margin-bottom:0.35rem;">
                <div class="row-between">
                  <label for="notif-ntfy-token">ntfy Access Token (optional)</label>
                  <span id="notif-ntfy-token-status" class="pill hidden"></span>
                </div>
                <div class="pw-wrap">
                  <input id="notif-ntfy-token" type="password" autocomplete="new-password" placeholder="Optional Bearer token">
                  <button class="pw-toggle" type="button" data-toggle-pw="notif-ntfy-token">Show</button>
                </div>
              </div>
              <label id="notif-clear-ntfy-token-wrap" class="checkbox-row hidden" style="margin-bottom:0;">
                <input id="notif-clear-ntfy-token" type="checkbox">
                <span>Clear saved ntfy token</span>
              </label>
            </div>

            <div id="notif-fields-generic" class="sub-box hidden">
              <div class="field">
                <div class="row-between">
                  <label for="notif-generic-url">Webhook URL (<code>http://</code> or <code>https://</code>)</label>
                  <span id="notif-generic-url-status" class="pill hidden"></span>
                </div>
                <div class="pw-wrap">
                  <input id="notif-generic-url" type="password" autocomplete="new-password" placeholder="https://hooks.example.com/ios-backup">
                  <button class="pw-toggle" type="button" data-toggle-pw="notif-generic-url">Show</button>
                </div>
              </div>
              <label id="notif-clear-generic-url-wrap" class="checkbox-row hidden" style="margin-top:-0.25rem;margin-bottom:0.6rem;">
                <input id="notif-clear-generic-url" type="checkbox">
                <span>Clear saved webhook URL</span>
              </label>
              <div class="field" style="margin-bottom:0.35rem;">
                <div class="row-between">
                  <label for="notif-generic-secret">HMAC-SHA256 Signing Secret (optional)</label>
                  <span id="notif-generic-secret-status" class="pill hidden"></span>
                </div>
                <div class="pw-wrap">
                  <input id="notif-generic-secret" type="password" autocomplete="new-password" placeholder="Adds X-Webhook-Signature header">
                  <button class="pw-toggle" type="button" data-toggle-pw="notif-generic-secret">Show</button>
                </div>
              </div>
              <label id="notif-clear-generic-secret-wrap" class="checkbox-row hidden" style="margin-bottom:0;">
                <input id="notif-clear-generic-secret" type="checkbox">
                <span>Clear saved signing secret</span>
              </label>
            </div>

            <div style="margin:0.5rem 0 0.85rem;">
              <label style="display:block;margin-bottom:0.35rem;">Trigger Events</label>
              <div class="row" style="gap:1rem;">
                <label class="checkbox-row" style="margin:0;"><input id="notif-ev-success" type="checkbox" checked><span>Backup succeeded</span></label>
                <label class="checkbox-row" style="margin:0;"><input id="notif-ev-failure" type="checkbox" checked><span>Backup failed</span></label>
                <label class="checkbox-row" style="margin:0;"><input id="notif-ev-pairing" type="checkbox" checked><span>Pairing expired</span></label>
                <label class="checkbox-row" style="margin:0;"><input id="notif-ev-overdue" type="checkbox" checked><span>Backup overdue</span></label>
              </div>
            </div>

            <div class="row">
              <button id="notif-save-btn" type="submit">Save Settings</button>
              <button id="notif-test-btn" type="button" class="secondary">Send Test Notification</button>
            </div>
          </form>
        </section>

        <details id="homelab-snippets-details" class="card">
          <summary>
            <span class="summary-title">
              <span class="summary-caret">&#9656;</span>
              Personal Homelab Config Snippets (Copy-Paste)
            </span>
            <span class="hint" style="margin:0;">Optional Pi coordinator &amp; OpenWrt DHCP helpers</span>
          </summary>
          <div style="margin-top:0.75rem;">
            <p class="hint">
              For setups running the external Raspberry Pi HA coordinator (<code>kir-pi-primary</code>, <code>kir-pi-secondary</code>) and OpenWrt (<code>kir-router</code>), copy these snippets after assigning static IPs above.
            </p>
            <div class="code-head">
              <h3>Pi Coordinator (<code>sudo rpi-set-iphone-backup</code>)</h3>
              <button id="copy-pis-btn" class="secondary sm" type="button">Copy</button>
            </div>
            <pre id="snippet-pis" class="mono"># Pair a device with a static IP above to generate DEVICES=...</pre>
            <div class="code-head">
              <h3>OpenWrt Static Leases (<code>openwrt/hosts/kir-router/dhcp.nix</code>)</h3>
              <button id="copy-dhcp-btn" class="secondary sm" type="button">Copy</button>
            </div>
            <pre id="snippet-dhcp" class="mono"># Pair a device with a static IP above to generate dhcp.nix snippets</pre>
          </div>
        </details>
      </div>
    </div>
  </div>

  <div id="toast-stack" class="toast-stack" role="status" aria-live="polite"></div>

  <script>
    (function () {
      const TOKEN_KEY = "iphone_backup_worker_token";
      const MSG_SESSION_KEY = "iphone_backup_worker_msg_session";
      const BASE_TITLE = "iOS Backup Vault";
      const VALID_TABS = ["dashboard", "messages", "restore", "setup", "settings"];

      let token = sessionStorage.getItem(TOKEN_KEY) || "";
      let msgSessionId = sessionStorage.getItem(MSG_SESSION_KEY) || "";
      let msgSessionMeta = null;
      let msgChats = [];
      let msgActiveChatId = null;
      let msgActiveTitle = "";
      let msgNextBeforeId = null;
      let msgSearchMode = false;
      const restoreSnapshotsCache = {};
      const confirmDeleteStageActive = {};
      const confirmDeleteStageTimers = {};
      let authRequired = true;
      let currentTab = "dashboard";
      let initialTabPicked = false;
      let pollTimer = null;
      let pendingSizeTimer = null;
      let logTimer = null;
      let elapsedTimer = null;
      let cancelConfirmTimer = null;
      let lastDevicesData = null;
      let lastSettingsData = null;
      let lastStatusData = null;
      let lastHistoryJobs = [];
      let lastBusy = null;
      let devicesInFlight = false;
      let settingsInFlight = false;
      let historyInFlight = false;
      let logInFlight = false;
      let activeJobStartMs = null;
      let activeJobBaseSec = 0;
      let activeJobBaseAtMs = 0;
      let replaceResticOpen = false;
      let selectedUsbUdid = "";
      let lastScannedAt = 0;
      const dirtyIps = {};
      const confirmRemoveTimers = {};
      const confirmRemoveActive = {};

      const $ = (id) => document.getElementById(id);

      function escapeHtml(s) {
        return String(s == null ? "" : s)
          .replace(/&/g, "&amp;").replace(/</g, "&lt;")
          .replace(/>/g, "&gt;").replace(/"/g, "&quot;");
      }

      function showToast(msg, kind = "info") {
        const stack = $("toast-stack");
        const item = document.createElement("div");
        item.className = "toast-item " + kind;
        const text = document.createElement("span");
        text.textContent = msg;
        const closeBtn = document.createElement("button");
        closeBtn.type = "button";
        closeBtn.className = "toast-close";
        closeBtn.setAttribute("aria-label", "Dismiss notification");
        closeBtn.textContent = "\u00d7";
        const remove = () => {
          if (item.parentNode) item.parentNode.removeChild(item);
        };
        closeBtn.onclick = remove;
        item.appendChild(text);
        item.appendChild(closeBtn);
        stack.appendChild(item);
        while (stack.children.length > 4) {
          stack.removeChild(stack.firstChild);
        }
        if (kind !== "err") {
          setTimeout(remove, 6000);
        }
      }

      function copyText(text, btn, doneLabel) {
        const markCopied = () => {
          if (!btn) return;
          const prev = btn.dataset.origLabel || btn.textContent;
          btn.dataset.origLabel = prev;
          btn.textContent = doneLabel || "Copied \u2713";
          setTimeout(() => { btn.textContent = prev; }, 1600);
        };
        const fallback = () => {
          const ta = document.createElement("textarea");
          ta.value = text;
          ta.setAttribute("readonly", "readonly");
          ta.style.position = "fixed";
          ta.style.opacity = "0";
          document.body.appendChild(ta);
          ta.select();
          let ok = false;
          try { ok = document.execCommand("copy"); } catch (_) {}
          document.body.removeChild(ta);
          if (ok) markCopied();
          else showToast("Could not copy automatically. Please select and copy manually.", "err");
        };
        if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
          navigator.clipboard.writeText(text).then(markCopied).catch(fallback);
        } else {
          fallback();
        }
      }

      function fmtBytes(n) {
        if (!n || n <= 0) return "0 B";
        const units = ["B", "KB", "MB", "GB", "TB"];
        let i = 0;
        let v = n;
        while (v >= 1024 && i < units.length - 1) { v /= 1024; i++; }
        return v.toFixed(i === 0 ? 0 : 1) + " " + units[i];
      }

      function fmtDuration(sec) {
        const s = Math.max(0, Math.floor(sec || 0));
        const h = Math.floor(s / 3600);
        const m = Math.floor((s % 3600) / 60);
        const rem = s % 60;
        if (h > 0) return h + "h " + String(m).padStart(2, "0") + "m " + String(rem).padStart(2, "0") + "s";
        if (m > 0) return m + "m " + String(rem).padStart(2, "0") + "s";
        return rem + "s";
      }

      function fmtLocalTime(iso) {
        if (!iso) return "";
        const ms = Date.parse(iso);
        if (Number.isNaN(ms)) return iso;
        try {
          return new Date(ms).toLocaleString(undefined, {
            month: "short",
            day: "numeric",
            hour: "numeric",
            minute: "2-digit",
          });
        } catch (_) {
          return iso;
        }
      }

      function fmtRelativeTime(iso) {
        if (!iso) return "";
        const ms = Date.parse(iso);
        if (Number.isNaN(ms)) return iso;
        const diffSec = Math.max(0, Math.floor((Date.now() - ms) / 1000));
        if (diffSec < 60) return "just now";
        if (diffSec < 3600) return Math.floor(diffSec / 60) + "m ago";
        if (diffSec < 86400) return Math.floor(diffSec / 3600) + "h ago";
        return Math.floor(diffSec / 86400) + "d ago";
      }

      function slugifyDeviceName(raw) {
        const cleaned = String(raw || "")
          .toLowerCase()
          .replace(/[\u2018\u2019']/g, "")
          .replace(/[^a-z0-9._-]+/g, "-")
          .replace(/^[^a-z0-9]+/, "")
          .replace(/-+$/g, "")
          .slice(0, 64);
        return cleaned;
      }

      function getHashTab() {
        const h = (location.hash || "").replace(/^#/, "").trim().toLowerCase();
        return VALID_TABS.indexOf(h) >= 0 ? h : null;
      }

      function switchTab(tab, opts) {
        const options = opts || {};
        const target = VALID_TABS.indexOf(tab) >= 0 ? tab : "dashboard";
        currentTab = target;
        for (const name of VALID_TABS) {
          const panel = $("tab-" + name);
          const btn = $("tab-btn-" + name);
          const active = name === target;
          panel.classList.toggle("hidden", !active);
          btn.classList.toggle("active", active);
          btn.setAttribute("aria-selected", active ? "true" : "false");
        }
        if (options.updateHash !== false) {
          const desired = "#" + target;
          if (location.hash !== desired) {
            try { history.replaceState(null, "", desired); } catch (_) { location.hash = desired; }
          }
        }
        if (target === "setup" && !lastBusy && (!authRequired || token)) {
          if (Date.now() - lastScannedAt > 15000) {
            scanUsbDevices(true);
          }
        }
        if (target === "messages" && (!authRequired || token)) {
          syncDeviceSelectors();
          if (msgSessionId) {
            showMessagesUnlockedUI();
            if (!msgChats.length) loadMessagesChats();
          } else {
            showMessagesLockedUI();
            const dev = $("msg-device").value;
            if (dev) loadSnapshotsForSelect(dev, "msg-snapshot", false);
          }
        }
        if (target === "restore" && (!authRequired || token)) {
          syncDeviceSelectors();
          const dev = $("restore-device").value;
          if (dev) {
            loadSnapshotsForSelect(dev, "restore-snapshot", true);
            loadStagedRestores(dev);
          }
          updateRestoreSubmitState();
        }
        if (target === "settings" && (!authRequired || token)) {
          refreshSettings();
        }
        if (options.focusId) {
          setTimeout(() => {
            const el = $(options.focusId);
            if (el) {
              el.scrollIntoView({ behavior: "smooth", block: "center" });
              if (typeof el.focus === "function") el.focus();
            }
          }, 40);
        }
      }

      async function api(method, path, body, extraHeaders) {
        const headers = Object.assign({}, extraHeaders || {});
        if (token) headers["Authorization"] = "Bearer " + token;
        const opts = { method, headers, cache: "no-store" };
        if (body !== undefined) {
          opts.headers["Content-Type"] = "application/json";
          opts.body = JSON.stringify(body);
        }
        const res = await fetch(path, opts);
        let data = {};
        try { data = await res.json(); } catch (_) {}
        if (res.status === 401) {
          if (data && data.error === "session_locked") {
            clearMessagesSession("Messages session locked or expired. Unlock again.");
            throw new Error(data.message || "Messages session locked");
          }
          if (data && data.error === "invalid_password") {
            throw new Error(data.message || "Incorrect iOS backup password.");
          }
          lockUI("Token rejected (401). Please unlock again.");
          throw new Error("Unauthorized");
        }
        if (!res.ok) {
          throw new Error(data.message || data.error || ("HTTP " + res.status));
        }
        return data;
      }

      async function msgApi(method, path, body) {
        const headers = {};
        if (msgSessionId) headers["X-Messages-Session"] = msgSessionId;
        return api(method, path, body, headers);
      }

      function stopElapsedTimer() {
        if (elapsedTimer) { clearInterval(elapsedTimer); elapsedTimer = null; }
        activeJobStartMs = null;
      }

      function startElapsedTimer(baseSec, startedAtIso) {
        activeJobBaseSec = Math.max(0, Math.floor(baseSec || 0));
        activeJobBaseAtMs = Date.now();
        activeJobStartMs = Date.parse(startedAtIso || "") || activeJobBaseAtMs;
        if (elapsedTimer) return;
        elapsedTimer = setInterval(() => {
          const el = $("elapsed-clock");
          if (!el || activeJobStartMs === null) { stopElapsedTimer(); return; }
          const delta = Math.max(0, Math.floor((Date.now() - activeJobBaseAtMs) / 1000));
          el.textContent = fmtDuration(activeJobBaseSec + delta);
        }, 1000);
      }

      function resetCancelConfirm() {
        if (cancelConfirmTimer) { clearTimeout(cancelConfirmTimer); cancelConfirmTimer = null; }
        $("cancel-confirm-wrap").classList.add("hidden");
        if (lastStatusData && lastStatusData.busy && lastStatusData.current_job) {
          $("cancel-btn").classList.remove("hidden");
        } else {
          $("cancel-btn").classList.add("hidden");
        }
      }

      function stopLogPolling() {
        if (logTimer) { clearTimeout(logTimer); logTimer = null; }
      }

      async function fetchJobLog() {
        if ((authRequired && !token) || logInFlight) return;
        logInFlight = true;
        try {
          const data = await api("GET", "/api/job-log");
          const lines = Array.isArray(data.lines) ? data.lines : [];
          $("live-log-count").textContent = String(lines.length);
          $("live-log-count").classList.remove("hidden");
          const pre = $("live-log-pre");
          const nearBottom = (pre.scrollHeight - pre.scrollTop - pre.clientHeight) < 36;
          if (!lines.length) {
            pre.textContent = "No job output yet.";
          } else {
            pre.textContent = lines.map((entry) => {
              const t = fmtLocalTime(entry.ts);
              const st = entry.stage ? ("[" + entry.stage + "] ") : "";
              return (t ? t + " " : "") + st + (entry.line || "");
            }).join("\n");
            if (nearBottom) pre.scrollTop = pre.scrollHeight;
          }
        } catch (_) {
        } finally {
          logInFlight = false;
          stopLogPolling();
          if ($("live-log-details").open && (!authRequired || token)) {
            logTimer = setTimeout(fetchJobLog, lastBusy ? 2000 : 8000);
          }
        }
      }

      function clearMessagesSession(msg) {
        msgSessionId = "";
        msgSessionMeta = null;
        msgChats = [];
        msgActiveChatId = null;
        msgActiveTitle = "";
        msgNextBeforeId = null;
        msgSearchMode = false;
        sessionStorage.removeItem(MSG_SESSION_KEY);
        showMessagesLockedUI();
        if (msg) showToast(msg, "info");
      }

      function showMessagesLockedUI() {
        $("msg-locked-card").classList.remove("hidden");
        $("msg-reader-card").classList.add("hidden");
      }

      function showMessagesUnlockedUI() {
        $("msg-locked-card").classList.add("hidden");
        $("msg-reader-card").classList.remove("hidden");
        $("msg-session-device").textContent = (msgSessionMeta && msgSessionMeta.device) || $("msg-device").value || "";
        const snap = (msgSessionMeta && msgSessionMeta.snapshot_id) || "latest";
        $("msg-session-snap").textContent = snap === "latest" ? "latest" : snap.slice(0, 8);
        const parts = [];
        if (msgSessionMeta && msgSessionMeta.ios_version) parts.push("iOS " + msgSessionMeta.ios_version);
        if (msgSessionMeta && msgSessionMeta.backup_date) parts.push(fmtLocalTime(msgSessionMeta.backup_date));
        $("msg-session-meta").textContent = parts.join(" \u00b7 ");
        $("msg-export-zip-btn").disabled = snap !== "latest";
        $("msg-export-zip-btn").title = snap === "latest"
          ? "Generate and download a zipped imessage-exporter HTML archive"
          : "HTML ZIP export is available when unlocked from Latest backup";
      }

      function attachmentUrl(attId, download) {
        const params = [];
        if (msgSessionId) params.push("session=" + encodeURIComponent(msgSessionId));
        if (download) params.push("download=1");
        return "/api/messages/attachments/" + encodeURIComponent(String(attId)) + (params.length ? "?" + params.join("&") : "");
      }

      function renderChatList(chats) {
        const box = $("msg-chat-list");
        box.innerHTML = "";
        if (!chats.length) {
          box.innerHTML = '<p class="hint" style="padding:0.75rem;margin:0;">No conversations found.</p>';
          return;
        }
        for (const c of chats) {
          const btn = document.createElement("button");
          btn.type = "button";
          btn.className = "msg-chat-item" + (c.chat_id === msgActiveChatId ? " active" : "");
          const top = document.createElement("div");
          top.className = "msg-chat-top";
          const title = document.createElement("span");
          title.className = "msg-chat-title";
          title.textContent = c.title || c.chat_identifier || ("Chat " + c.chat_id);
          const date = document.createElement("span");
          date.className = "msg-chat-date";
          date.textContent = c.last_date ? fmtRelativeTime(c.last_date) : "";
          top.appendChild(title);
          top.appendChild(date);
          const preview = document.createElement("div");
          preview.className = "msg-chat-preview";
          preview.textContent = (c.preview || "") + (c.message_count ? " (" + c.message_count + ")" : "");
          btn.appendChild(top);
          btn.appendChild(preview);
          btn.onclick = () => openChat(c.chat_id, c.title || c.chat_identifier || ("Chat " + c.chat_id));
          box.appendChild(btn);
        }
      }

      function renderSearchResults(results) {
        const box = $("msg-chat-list");
        box.innerHTML = "";
        const header = document.createElement("div");
        header.className = "row-between";
        header.style.padding = "0.45rem 0.7rem";
        header.style.borderBottom = "1px solid var(--border)";
        const lbl = document.createElement("span");
        lbl.className = "hint";
        lbl.style.margin = "0";
        lbl.textContent = results.length + " message match" + (results.length === 1 ? "" : "es");
        const clr = document.createElement("button");
        clr.type = "button";
        clr.className = "ghost sm";
        clr.textContent = "Clear";
        clr.onclick = () => {
          $("msg-search-input").value = "";
          msgSearchMode = false;
          renderChatList(msgChats);
        };
        header.appendChild(lbl);
        header.appendChild(clr);
        box.appendChild(header);
        if (!results.length) {
          const empty = document.createElement("p");
          empty.className = "hint";
          empty.style.padding = "0.75rem";
          empty.textContent = "No matching messages.";
          box.appendChild(empty);
          return;
        }
        for (const r of results) {
          const btn = document.createElement("button");
          btn.type = "button";
          btn.className = "msg-chat-item";
          const top = document.createElement("div");
          top.className = "msg-chat-top";
          const title = document.createElement("span");
          title.className = "msg-chat-title";
          title.textContent = r.chat_title || ("Chat " + r.chat_id);
          const date = document.createElement("span");
          date.className = "msg-chat-date";
          date.textContent = r.date ? fmtRelativeTime(r.date) : "";
          top.appendChild(title);
          top.appendChild(date);
          const snippet = document.createElement("div");
          snippet.className = "msg-chat-preview";
          snippet.textContent = (r.sender ? r.sender + ": " : "") + (r.snippet || "");
          btn.appendChild(top);
          btn.appendChild(snippet);
          btn.onclick = () => openChat(r.chat_id, r.chat_title || ("Chat " + r.chat_id));
          box.appendChild(btn);
        }
      }

      async function loadMessagesChats() {
        if (!msgSessionId) return;
        $("msg-chat-list").innerHTML = '<p class="hint" style="padding:0.75rem;margin:0;">Loading chats\u2026</p>';
        try {
          const res = await msgApi("GET", "/api/messages/chats");
          msgChats = Array.isArray(res.chats) ? res.chats : [];
          if (!msgSessionMeta) {
            msgSessionMeta = { device: res.device, snapshot_id: res.snapshot_id };
            showMessagesUnlockedUI();
          }
          renderChatList(msgChats);
        } catch (_) {}
      }

      function buildBubbleEl(m) {
        const row = document.createElement("div");
        row.className = "bubble-row " + (m.is_from_me ? "me" : "them");
        const meta = document.createElement("div");
        meta.className = "bubble-meta";
        const parts = [];
        if (!m.is_from_me && m.sender) parts.push(m.sender);
        if (m.date) parts.push(fmtLocalTime(m.date));
        meta.textContent = parts.join(" \u00b7 ");
        row.appendChild(meta);

        const bubble = document.createElement("div");
        bubble.className = "bubble";
        if (m.text) {
          const txt = document.createElement("div");
          txt.textContent = m.text;
          bubble.appendChild(txt);
        }
        const atts = Array.isArray(m.attachments) ? m.attachments : [];
        if (atts.length) {
          const attWrap = document.createElement("div");
          attWrap.className = "att-list";
          for (const a of atts) {
            const viewUrl = attachmentUrl(a.attachment_id, false);
            const dlUrl = attachmentUrl(a.attachment_id, true);
            if (a.is_image) {
              const img = document.createElement("img");
              img.className = "att-img";
              img.loading = "lazy";
              img.alt = a.filename || "Image attachment";
              img.src = viewUrl;
              attWrap.appendChild(img);
            } else if (a.is_video) {
              const vid = document.createElement("video");
              vid.className = "att-media";
              vid.controls = true;
              vid.preload = "none";
              vid.src = viewUrl;
              attWrap.appendChild(vid);
            } else if (a.is_audio) {
              const aud = document.createElement("audio");
              aud.className = "att-media";
              aud.controls = true;
              aud.preload = "none";
              aud.src = viewUrl;
              attWrap.appendChild(aud);
            }
            const link = document.createElement("a");
            link.className = "att-link";
            link.href = dlUrl;
            link.download = a.filename || "attachment";
            link.textContent = "\u2193 " + (a.filename || "Attachment") + (a.size_bytes ? " (" + fmtBytes(a.size_bytes) + ")" : "");
            attWrap.appendChild(link);
          }
          bubble.appendChild(attWrap);
        }
        if (!m.text && !atts.length) {
          bubble.textContent = "[Empty message]";
        }
        row.appendChild(bubble);
        return row;
      }

      async function openChat(chatId, title, appendOlder) {
        if (!msgSessionId) return;
        msgActiveChatId = chatId;
        msgActiveTitle = title;
        $("msg-active-title").textContent = title;
        $("msg-sidebar").classList.add("mobile-hidden");
        $("msg-pane").classList.remove("mobile-hidden");
        if (!msgSearchMode) renderChatList(msgChats);

        const stream = $("msg-stream");
        let url = "/api/messages/chats/" + encodeURIComponent(String(chatId)) + "?limit=80";
        if (appendOlder && msgNextBeforeId) {
          url += "&before_id=" + encodeURIComponent(String(msgNextBeforeId));
        } else {
          stream.innerHTML = '<p class="hint" style="margin:auto;">Loading messages\u2026</p>';
        }
        try {
          const res = await msgApi("GET", url);
          const msgs = Array.isArray(res.messages) ? res.messages : [];
          msgNextBeforeId = res.has_more ? res.next_before_id : null;
          if (!appendOlder) {
            stream.innerHTML = "";
          } else {
            const oldBtn = $("msg-load-more-btn");
            if (oldBtn) oldBtn.remove();
          }
          const prevHeight = stream.scrollHeight;
          const frag = document.createDocumentFragment();
          if (msgNextBeforeId) {
            const moreBtn = document.createElement("button");
            moreBtn.id = "msg-load-more-btn";
            moreBtn.type = "button";
            moreBtn.className = "secondary sm";
            moreBtn.style.alignSelf = "center";
            moreBtn.style.marginBottom = "0.45rem";
            moreBtn.textContent = "Load earlier messages";
            moreBtn.onclick = () => openChat(chatId, title, true);
            frag.appendChild(moreBtn);
          }
          for (const m of msgs) {
            frag.appendChild(buildBubbleEl(m));
          }
          if (!appendOlder) {
            stream.appendChild(frag);
            stream.scrollTop = stream.scrollHeight;
          } else {
            stream.insertBefore(frag, stream.firstChild);
            stream.scrollTop = stream.scrollHeight - prevHeight;
          }
          $("msg-active-meta").textContent = msgNextBeforeId ? "Showing recent" : "Start of thread";
        } catch (_) {}
      }

      async function loadSnapshotsForSelect(deviceName, selectId, showStatus) {
        const sel = $(selectId);
        if (!sel || !deviceName) return;
        const prev = sel.value || "latest";
        sel.innerHTML = '<option value="latest">Latest backup</option>';
        if (showStatus) $("restore-snap-status").textContent = "Loading Restic snapshots\u2026";
        try {
          const res = await api("GET", "/api/devices/" + encodeURIComponent(deviceName) + "/snapshots");
          const snaps = Array.isArray(res.snapshots) ? res.snapshots : [];
          restoreSnapshotsCache[deviceName] = snaps;
          for (const s of snaps) {
            const opt = document.createElement("option");
            opt.value = s.short_id || s.id;
            const labelTime = s.time ? fmtLocalTime(s.time) : "unknown time";
            opt.textContent = (s.short_id || s.id.slice(0, 8)) + " \u2014 " + labelTime;
            sel.appendChild(opt);
          }
          if (Array.from(sel.options).some((o) => o.value === prev)) sel.value = prev;
          if (showStatus) {
            $("restore-snap-status").textContent = snaps.length
              ? (snaps.length + " Restic snapshot(s) available.")
              : "No Restic snapshots yet for this device.";
          }
        } catch (e) {
          if (showStatus) $("restore-snap-status").textContent = "Could not load snapshots: " + e.message;
        }
      }

      async function loadStagedRestores(deviceName) {
        const box = $("staged-list");
        if (!deviceName) {
          box.innerHTML = '<p class="hint" style="margin:0;">Select a device first.</p>';
          return;
        }
        try {
          const res = await api("GET", "/api/devices/" + encodeURIComponent(deviceName) + "/restores");
          const items = Array.isArray(res.restores) ? res.restores : [];
          if (!items.length) {
            box.innerHTML = '<p class="hint" style="margin:0;">No staged restore folders.</p>';
            return;
          }
          box.innerHTML = "";
          for (const item of items) {
            const key = deviceName + ":" + item.stage_id;
            const row = document.createElement("div");
            row.className = "staged-item";
            const info = document.createElement("div");
            info.innerHTML = '<strong class="mono">' + escapeHtml(item.stage_id) + '</strong> ' +
              '<span class="pill">' + escapeHtml(fmtBytes(item.size_bytes)) + '</span> ' +
              '<span class="hint" style="margin:0;">' + escapeHtml(fmtLocalTime(item.created_at)) + '</span>' +
              '<div class="mono hint" style="margin:0.18rem 0 0;">' + escapeHtml(item.path) + '</div>';
            const btns = document.createElement("div");
            btns.className = "row";
            const cpBtn = document.createElement("button");
            cpBtn.type = "button";
            cpBtn.className = "secondary sm";
            cpBtn.textContent = "Copy Path";
            cpBtn.onclick = () => copyText(item.path, cpBtn, "Copied \u2713");
            btns.appendChild(cpBtn);
            if (confirmDeleteStageActive[key]) {
              const confBtn = document.createElement("button");
              confBtn.type = "button";
              confBtn.className = "danger-solid sm";
              confBtn.textContent = "Confirm Delete?";
              confBtn.onclick = async () => {
                if (confirmDeleteStageTimers[key]) clearTimeout(confirmDeleteStageTimers[key]);
                delete confirmDeleteStageActive[key];
                try {
                  await api("DELETE", "/api/devices/" + encodeURIComponent(deviceName) + "/restores/" + encodeURIComponent(item.stage_id));
                  showToast("Deleted staged folder " + item.stage_id + ".", "ok");
                  await loadStagedRestores(deviceName);
                } catch (e) { showToast(e.message, "err"); }
              };
              const cancelBtn = document.createElement("button");
              cancelBtn.type = "button";
              cancelBtn.className = "ghost sm";
              cancelBtn.textContent = "Cancel";
              cancelBtn.onclick = () => {
                if (confirmDeleteStageTimers[key]) clearTimeout(confirmDeleteStageTimers[key]);
                delete confirmDeleteStageActive[key];
                loadStagedRestores(deviceName);
              };
              btns.appendChild(confBtn);
              btns.appendChild(cancelBtn);
            } else {
              const delBtn = document.createElement("button");
              delBtn.type = "button";
              delBtn.className = "danger sm";
              delBtn.textContent = "Delete";
              delBtn.onclick = () => {
                confirmDeleteStageActive[key] = true;
                if (confirmDeleteStageTimers[key]) clearTimeout(confirmDeleteStageTimers[key]);
                confirmDeleteStageTimers[key] = setTimeout(() => {
                  delete confirmDeleteStageActive[key];
                  loadStagedRestores(deviceName);
                }, 5000);
                loadStagedRestores(deviceName);
              };
              btns.appendChild(delBtn);
            }
            row.appendChild(info);
            row.appendChild(btns);
            box.appendChild(row);
          }
        } catch (e) {
          box.innerHTML = '<p class="hint" style="margin:0;">Error loading staged folders: ' + escapeHtml(e.message) + '</p>';
        }
      }

      function syncDeviceSelectors() {
        const devs = (lastDevicesData && lastDevicesData.devices) ? lastDevicesData.devices : [];
        for (const id of ["msg-device", "restore-device"]) {
          const sel = $(id);
          if (!sel) continue;
          const prev = sel.value;
          sel.innerHTML = "";
          if (!devs.length) {
            const opt = document.createElement("option");
            opt.value = "";
            opt.textContent = "No paired devices";
            sel.appendChild(opt);
          } else {
            for (const d of devs) {
              const opt = document.createElement("option");
              opt.value = d.name;
              opt.textContent = d.name + (d.has_latest_backup ? "" : " (no backup yet)");
              sel.appendChild(opt);
            }
            if (prev && devs.some((d) => d.name === prev)) sel.value = prev;
          }
        }
        $("restore-target-label").textContent = $("restore-device").value || "select device";
        updateRestoreSubmitState();
      }

      function updateRestoreSubmitState() {
        const dev = $("restore-device").value;
        const conf = $("restore-confirm-device").value.trim();
        const pw = $("restore-pw").value;
        const checks = Array.from(document.querySelectorAll(".restore-check"));
        const allChecked = checks.length > 0 && checks.every((c) => c.checked);
        $("restore-submit-btn").disabled = Boolean(lastBusy) || !dev || conf !== dev || !pw || !allChecked;
        $("stage-snapshot-btn").disabled = Boolean(lastBusy) || !dev || ($("restore-snapshot").value === "latest");
      }

      function lockUI(msg) {
        authRequired = true;
        token = "";
        clearMessagesSession();
        lastDevicesData = null;
        lastSettingsData = null;
        lastStatusData = null;
        lastHistoryJobs = [];
        lastBusy = null;
        stopElapsedTimer();
        stopLogPolling();
        resetCancelConfirm();
        document.title = BASE_TITLE;
        sessionStorage.removeItem(TOKEN_KEY);
        if (pollTimer) { clearTimeout(pollTimer); pollTimer = null; }
        if (pendingSizeTimer) { clearTimeout(pendingSizeTimer); pendingSizeTimer = null; }
        $("app").classList.add("hidden");
        $("lock-btn").classList.add("hidden");
        $("auth-card").classList.remove("hidden");
        $("token-input").value = "";
        if (msg) showToast(msg, "err");
      }

      async function checkHealth() {
        try {
          const res = await fetch("/health", { cache: "no-store" });
          if (res.ok) {
            $("health-pill").textContent = "Worker Online";
            $("health-pill").className = "pill ok";
            return;
          }
        } catch (_) {}
        $("health-pill").textContent = "Worker Unreachable";
        $("health-pill").className = "pill err";
      }

      function renderStatus(st) {
        lastStatusData = st;
        const inhibit = $("inhibit-pill");
        inhibit.classList.remove("hidden");
        if (st.inhibit_active) {
          inhibit.textContent = "Sleep Inhibit Active";
          inhibit.className = "pill warn";
        } else {
          inhibit.textContent = "Sleep Inhibit Idle";
          inhibit.className = "pill";
        }

        const box = $("job-status");
        if (st.busy && st.current_job) {
          const j = st.current_job;
          if ($("cancel-confirm-wrap").classList.contains("hidden")) {
            $("cancel-btn").classList.remove("hidden");
          }
          const elapsed = (typeof j.duration_seconds === "number" && j.duration_seconds > 0)
            ? j.duration_seconds
            : Math.max(0, Math.floor((Date.now() - Date.parse(j.started_at || "")) / 1000) || 0);
          startElapsedTimer(elapsed, j.started_at);

          let stageOrder = j.stage === "tunnel"
            ? ["tunnel", "backup", "restic", "cleanup"]
            : ["backup", "restic", "cleanup"];
          if (j.stage === "stage") {
            stageOrder = ["stage", "cleanup"];
          } else if (j.stage === "safety_backup" || j.stage === "prepare" || j.stage === "restore") {
            stageOrder = ["safety_backup", "prepare", "restore", "cleanup"];
          }
          const stageLabels = {
            tunnel: "Tunnel",
            backup: "iOS Backup",
            export: "Export",
            restic: "Restic",
            stage: "Stage Snapshot",
            safety_backup: "Safety Backup",
            prepare: "Prepare",
            restore: "USB Restore",
            cleanup: "Cleanup",
          };
          const activeIdx = stageOrder.indexOf(j.stage);
          const stepsHtml = stageOrder.map((key, idx) => {
            let cls = "stage-step";
            if (activeIdx >= 0 && idx < activeIdx) cls += " done";
            else if (idx === activeIdx) cls += " active";
            return '<span class="' + cls + '">' + escapeHtml(stageLabels[key] || key) + '</span>';
          }).join("");
          const hasPct = typeof j.progress_percent === "number" && !Number.isNaN(j.progress_percent);
          const pct = hasPct ? Math.max(0, Math.min(100, j.progress_percent)) : null;
          const pctLabel = hasPct ? pct.toFixed(pct % 1 === 0 ? 0 : 1) + "%" : "Working\u2026";
          const detailText = j.progress_detail || ("Stage: " + (j.stage || "running"));
          const fillHtml = hasPct
            ? '<div class="progress-fill" style="width:' + pct + '%"></div>'
            : '<div class="progress-fill indeterminate"></div>';
          document.title = (hasPct ? pctLabel : "Working\u2026") + " \u00b7 " + BASE_TITLE;
          box.innerHTML =
            '<div><span class="pill info">Running</span> ' +
            '<strong>' + escapeHtml(j.device) + '</strong> \u2014 elapsed <code id="elapsed-clock">' +
            escapeHtml(fmtDuration(elapsed)) + '</code></div>' +
            '<div class="job-progress">' +
            '<div class="stage-steps">' + stepsHtml + '</div>' +
            '<div class="progress-meta"><span>' + escapeHtml(detailText) + '</span>' +
            '<span class="mono">' + escapeHtml(pctLabel) + '</span></div>' +
            '<div class="progress-track">' + fillHtml + '</div>' +
            '<div class="hint" style="margin:0.35rem 0 0;" title="' + escapeHtml(j.started_at || "") + '">Started ' +
            escapeHtml(fmtLocalTime(j.started_at)) + '</div></div>';
        } else if (st.busy) {
          stopElapsedTimer();
          resetCancelConfirm();
          document.title = "Busy \u00b7 " + BASE_TITLE;
          box.innerHTML =
            '<div><span class="pill info">Busy</span> Onboarding action in progress\u2026</div>' +
            '<div class="job-progress"><div class="progress-track">' +
            '<div class="progress-fill indeterminate"></div></div></div>';
        } else {
          stopElapsedTimer();
          resetCancelConfirm();
          document.title = BASE_TITLE;
          if (st.last_job) {
            const j = st.last_job;
            const cls = j.status === "succeeded" ? "ok" : (j.status === "cancelled" ? "warn" : "err");
            const extra = j.status === "succeeded"
              ? fmtBytes(j.backup_bytes) + " in " + fmtDuration(j.duration_seconds)
              : (j.error_code || "error") + (j.error_message ? ": " + j.error_message : "");
            box.innerHTML =
              '<span class="pill">Idle</span> Last job: <span class="pill ' + cls + '">' +
              escapeHtml(j.status) + '</span> <strong>' + escapeHtml(j.device) +
              '</strong> \u2014 ' + escapeHtml(extra) + ' <span title="' +
              escapeHtml(j.finished_at || "") + '">(finished ' +
              escapeHtml(fmtLocalTime(j.finished_at)) + ')</span>';
          } else {
            box.innerHTML = '<span class="pill ok">Idle</span> Ready for onboarding or backups.';
          }
        }
      }

      function renderHistory(jobs) {
        lastHistoryJobs = Array.isArray(jobs) ? jobs : [];
        $("history-count").textContent = String(lastHistoryJobs.length);
        const body = $("history-body");
        if (!lastHistoryJobs.length) {
          body.innerHTML = '<p class="hint" style="margin:0;">No completed jobs recorded yet.</p>';
          return;
        }
        const rowsHtml = lastHistoryJobs.map((j) => {
          const cls = j.status === "succeeded" ? "ok" : (j.status === "cancelled" ? "warn" : "err");
          const sizeTxt = j.backup_bytes ? fmtBytes(j.backup_bytes) : "\u2014";
          const detail = j.error_message || j.error_code || "";
          return (
            "<tr>" +
            '<td title="' + escapeHtml(j.finished_at || j.started_at || "") + '">' + escapeHtml(fmtLocalTime(j.finished_at || j.started_at)) + "</td>" +
            "<td><strong>" + escapeHtml(j.device || "") + "</strong></td>" +
            '<td><span class="pill ' + cls + '">' + escapeHtml(j.status || "") + "</span></td>" +
            '<td class="mono">' + escapeHtml(sizeTxt) + "</td>" +
            '<td class="mono">' + escapeHtml(fmtDuration(j.duration_seconds)) + "</td>" +
            '<td class="err-col">' + escapeHtml(detail) + "</td>" +
            "</tr>"
          );
        }).join("");
        body.innerHTML =
          '<table class="history-table"><thead><tr>' +
          "<th>Finished</th><th>Device</th><th>Status</th><th>Size</th><th>Duration</th><th>Note</th>" +
          "</tr></thead><tbody>" + rowsHtml + "</tbody></table>";
      }

      function updateEncOverwriteVisibility() {
        const name = $("enc-device").value;
        const devs = (lastDevicesData && lastDevicesData.devices) ? lastDevicesData.devices : [];
        const match = devs.find((d) => d.name === name);
        const hasPass = Boolean(match && match.has_backup_password);
        $("enc-overwrite-wrap").classList.toggle("hidden", !hasPass);
        if (!hasPass) $("enc-overwrite").checked = false;
      }

      function updatePasswordMatchHint(pwId, cfId, hintId) {
        const pw = $(pwId).value;
        const cf = $(cfId).value;
        const el = $(hintId);
        if (!pw && !cf) {
          el.className = "hidden";
          el.textContent = "";
          return;
        }
        if (!cf) {
          el.className = "hidden";
          return;
        }
        if (pw === cf) {
          el.className = "match-ok";
          el.textContent = "Passwords match \u2713";
        } else {
          el.className = "match-err";
          el.textContent = "Passwords do not match yet";
        }
      }

      function renderResticCard(configured) {
        const rp = $("restic-pill");
        const form = $("restic-form");
        const replaceBtn = $("restic-replace-btn");
        const rotateInfo = $("restic-rotate-info");
        const caution = $("restic-caution");
        const adv = $("restic-advanced");
        const overwriteOnly = Boolean($("restic-overwrite-only").checked);
        if (configured) {
          rp.textContent = "Configured";
          rp.className = "pill ok";
          replaceBtn.classList.remove("hidden");
          replaceBtn.textContent = replaceResticOpen ? "Cancel" : "Change Password";
          form.classList.toggle("hidden", !replaceResticOpen);
          adv.classList.toggle("hidden", !replaceResticOpen);
          rotateInfo.classList.toggle("hidden", !replaceResticOpen || overwriteOnly);
          caution.classList.toggle("hidden", !replaceResticOpen || !overwriteOnly);
          $("restic-submit").textContent = overwriteOnly ? "Overwrite File Only" : "Change Restic Password";
        } else {
          rp.textContent = "Not Set";
          rp.className = "pill warn";
          replaceBtn.classList.add("hidden");
          replaceResticOpen = false;
          $("restic-overwrite-only").checked = false;
          form.classList.remove("hidden");
          adv.classList.add("hidden");
          rotateInfo.classList.add("hidden");
          caution.classList.add("hidden");
          $("restic-submit").textContent = "Save Restic Password";
        }
      }

      function renderReadiness(data) {
        const devs = data.devices || [];
        const hasRestic = Boolean(data.restic_password_configured);
        const hasDevices = devs.length > 0;
        const unencrypted = devs.filter((d) => !d.has_backup_password);

        $("badge-settings").classList.toggle("hidden", hasRestic);
        $("badge-setup").classList.toggle("hidden", hasDevices && unencrypted.length === 0);

        const missingCount = (hasRestic ? 0 : 1) + (hasDevices ? 0 : 1) + unencrypted.length;
        const banner = $("readiness-banner");
        if (missingCount === 0) {
          banner.classList.add("hidden");
          return;
        }
        banner.classList.remove("hidden");
        $("readiness-summary").textContent = missingCount + " step" + (missingCount === 1 ? "" : "s") + " left";

        const list = $("readiness-list");
        list.innerHTML = "";

        const addItem = (ok, label, btnText, onClick) => {
          const row = document.createElement("div");
          row.className = "readiness-item";
          const left = document.createElement("span");
          const pill = document.createElement("span");
          pill.className = "pill " + (ok ? "ok" : "warn");
          pill.textContent = ok ? "Done" : "Todo";
          left.appendChild(pill);
          const txt = document.createElement("span");
          txt.style.marginLeft = "0.55rem";
          txt.textContent = label;
          left.appendChild(txt);
          row.appendChild(left);
          if (!ok && btnText && onClick) {
            const btn = document.createElement("button");
            btn.type = "button";
            btn.className = "sm";
            btn.textContent = btnText;
            btn.onclick = onClick;
            row.appendChild(btn);
          }
          list.appendChild(row);
        };

        addItem(hasDevices, "Pair an iPhone or iPad over USB", "Pair Device \u2192", () => {
          switchTab("setup", { focusId: "pair-name" });
        });
        if (hasDevices && unencrypted.length > 0) {
          for (const d of unencrypted) {
            addItem(false, "Enable backup encryption for " + d.name, "Enable Encryption \u2192", () => {
              $("enc-device").value = d.name;
              updateEncOverwriteVisibility();
              switchTab("setup", { focusId: "enc-pw" });
            });
          }
        } else if (hasDevices) {
          addItem(true, "All paired devices have encryption enabled", null, null);
        }
        addItem(hasRestic, "Set one-time Restic repository passphrase", "Set Passphrase \u2192", () => {
          switchTab("settings", { focusId: "restic-pw" });
        });
      }

      function renderManageDevices(data, busy) {
        const list = $("manage-devices-list");
        const devs = data.devices || [];
        if (!devs.length) {
          list.innerHTML = '<p class="hint" style="margin:0;">No devices paired yet. Use the Pair &amp; Setup tab to add one.</p>';
          return;
        }
        const activeEl = document.activeElement;
        const focusedDevice = (activeEl && activeEl.dataset && activeEl.dataset.ipDevice) || null;
        const selStart = focusedDevice && typeof activeEl.selectionStart === "number" ? activeEl.selectionStart : null;
        const selEnd = focusedDevice && typeof activeEl.selectionEnd === "number" ? activeEl.selectionEnd : null;

        list.innerHTML = "";
        for (const d of devs) {
          const card = document.createElement("div");
          card.className = "device-card";
          card.id = "manage-dev-" + d.name;
          const serverIp = d.ip || "";
          const currentVal = Object.prototype.hasOwnProperty.call(dirtyIps, d.name) ? dirtyIps[d.name] : serverIp;
          const isDirty = currentVal !== serverIp;
          const confirming = Boolean(confirmRemoveActive[d.name]);

          const top = document.createElement("div");
          top.className = "row-between";
          top.style.marginBottom = "0.55rem";
          const titleWrap = document.createElement("div");
          titleWrap.className = "row";
          const strong = document.createElement("strong");
          strong.textContent = d.name;
          const udidSpan = document.createElement("span");
          udidSpan.className = "mono";
          udidSpan.style.color = "var(--muted)";
          udidSpan.textContent = d.udid;
          titleWrap.appendChild(strong);
          titleWrap.appendChild(udidSpan);
          top.appendChild(titleWrap);

          if (isDirty) {
            const unsaved = document.createElement("span");
            unsaved.className = "pill warn";
            unsaved.textContent = "Unsaved";
            top.appendChild(unsaved);
          }
          card.appendChild(top);

          const actions = document.createElement("div");
          actions.className = "row-between";

          const ipGroup = document.createElement("div");
          ipGroup.className = "row";
          ipGroup.style.flex = "1 1 260px";
          const ipInput = document.createElement("input");
          ipInput.type = "text";
          ipInput.className = "ip-input";
          ipInput.dataset.ipDevice = d.name;
          ipInput.value = currentVal;
          ipInput.placeholder = "Static IP (e.g. 192.168.1.50)";
          const saveIpBtn = document.createElement("button");
          saveIpBtn.type = "button";
          saveIpBtn.className = "secondary sm";
          saveIpBtn.textContent = "Save IP";

          const doSaveIp = async () => {
            const newIp = ipInput.value.trim();
            saveIpBtn.disabled = true;
            try {
              await api("POST", "/api/devices/update-ip", { name: d.name, ip: newIp });
              delete dirtyIps[d.name];
              showToast("Updated IP for " + d.name + (newIp ? " (" + newIp + ")" : ""), "ok");
              await refreshDevices();
            } catch (e) {
              showToast(e.message, "err");
            } finally {
              saveIpBtn.disabled = false;
            }
          };

          ipInput.addEventListener("input", () => {
            if (ipInput.value === serverIp) delete dirtyIps[d.name];
            else dirtyIps[d.name] = ipInput.value;
            let badge = top.querySelector(".unsaved-pill");
            const nowDirty = Object.prototype.hasOwnProperty.call(dirtyIps, d.name);
            if (nowDirty && !badge) {
              badge = document.createElement("span");
              badge.className = "pill warn unsaved-pill";
              badge.textContent = "Unsaved";
              top.appendChild(badge);
            } else if (!nowDirty && badge) {
              badge.remove();
            }
          });
          ipInput.addEventListener("keydown", (ev) => {
            if (ev.key === "Enter") {
              ev.preventDefault();
              doSaveIp();
            }
          });
          saveIpBtn.onclick = doSaveIp;

          ipGroup.appendChild(ipInput);
          ipGroup.appendChild(saveIpBtn);
          actions.appendChild(ipGroup);

          const remGroup = document.createElement("div");
          remGroup.className = "row";
          if (confirming) {
            const confirmBtn = document.createElement("button");
            confirmBtn.type = "button";
            confirmBtn.className = "danger-solid sm";
            confirmBtn.disabled = busy;
            confirmBtn.textContent = "Confirm Remove?";
            confirmBtn.onclick = async () => {
              if (confirmRemoveTimers[d.name]) clearTimeout(confirmRemoveTimers[d.name]);
              delete confirmRemoveActive[d.name];
              delete dirtyIps[d.name];
              try {
                await api("DELETE", "/api/devices/" + encodeURIComponent(d.name));
                showToast("Removed " + d.name + " from devices.json (files on disk kept).", "ok");
                await refreshDevices();
              } catch (e) {
                showToast(e.message, "err");
              }
            };
            const keepBtn = document.createElement("button");
            keepBtn.type = "button";
            keepBtn.className = "ghost sm";
            keepBtn.textContent = "Cancel";
            keepBtn.onclick = () => {
              if (confirmRemoveTimers[d.name]) clearTimeout(confirmRemoveTimers[d.name]);
              delete confirmRemoveActive[d.name];
              renderManageDevices(lastDevicesData, Boolean(lastBusy));
            };
            remGroup.appendChild(confirmBtn);
            remGroup.appendChild(keepBtn);
          } else {
            const delBtn = document.createElement("button");
            delBtn.type = "button";
            delBtn.className = "danger sm";
            delBtn.disabled = busy;
            delBtn.title = busy ? "Wait for the active job to finish before removing a device" : "Remove device from registry (keeps backup files on disk)";
            delBtn.textContent = "Remove";
            delBtn.onclick = () => {
              confirmRemoveActive[d.name] = true;
              if (confirmRemoveTimers[d.name]) clearTimeout(confirmRemoveTimers[d.name]);
              confirmRemoveTimers[d.name] = setTimeout(() => {
                delete confirmRemoveActive[d.name];
                if (lastDevicesData) renderManageDevices(lastDevicesData, Boolean(lastBusy));
              }, 5000);
              renderManageDevices(lastDevicesData, Boolean(lastBusy));
            };
            remGroup.appendChild(delBtn);
          }
          actions.appendChild(remGroup);
          card.appendChild(actions);
          list.appendChild(card);

          if (focusedDevice === d.name) {
            ipInput.focus();
            if (selStart !== null && selEnd !== null) {
              try { ipInput.setSelectionRange(selStart, selEnd); } catch (_) {}
            }
          }
        }
      }

      function renderDevices(data, busy) {
        lastDevicesData = data;
        renderResticCard(Boolean(data.restic_password_configured));
        renderReadiness(data);

        const sel = $("enc-device");
        const prev = sel.value;
        sel.innerHTML = "";
        if (!data.devices.length) {
          const opt = document.createElement("option");
          opt.value = "";
          opt.textContent = "Pair a device in Step 1 first";
          sel.appendChild(opt);
          $("enc-submit").disabled = true;
        } else {
          $("enc-submit").disabled = busy;
          for (const d of data.devices) {
            const encOn = Boolean(d.encryption_enabled || d.has_backup_password);
            const opt = document.createElement("option");
            opt.value = d.name;
            opt.textContent = d.name + (encOn ? " (encrypted)" : " (needs encryption)");
            sel.appendChild(opt);
          }
          const firstMissing = data.devices.find((d) => !(d.encryption_enabled || d.has_backup_password));
          if (prev && data.devices.some((d) => d.name === prev)) sel.value = prev;
          else if (firstMissing) sel.value = firstMissing.name;
        }
        updateEncOverwriteVisibility();
        syncDeviceSelectors();

        const list = $("devices-list");
        if (!data.devices.length) {
          list.innerHTML = '<div class="callout info" style="margin:0;">No devices paired yet. Open <strong>Pair &amp; Setup</strong> to connect an iPhone or iPad over USB.</div>';
        } else {
          list.innerHTML = "";
          for (const d of data.devices) {
            const card = document.createElement("div");
            card.className = "device-card";
            const ready = d.has_backup_password && data.restic_password_configured;

            const top = document.createElement("div");
            top.className = "row-between";
            top.style.marginBottom = "0.55rem";

            const identity = document.createElement("div");
            identity.className = "row";
            const nameEl = document.createElement("span");
            nameEl.className = "device-name";
            nameEl.textContent = d.name;
            const udidBtn = document.createElement("button");
            udidBtn.type = "button";
            udidBtn.className = "copy-chip mono";
            udidBtn.title = "Click to copy UDID";
            udidBtn.textContent = d.udid;
            udidBtn.onclick = () => copyText(d.udid, udidBtn, "Copied \u2713");
            identity.appendChild(nameEl);
            identity.appendChild(udidBtn);
            top.appendChild(identity);

            const manageBtn = document.createElement("button");
            manageBtn.type = "button";
            manageBtn.className = "ghost sm";
            manageBtn.textContent = "Manage";
            manageBtn.onclick = () => {
              switchTab("settings");
              setTimeout(() => {
                const row = $("manage-dev-" + d.name);
                if (row) {
                  row.classList.add("highlight");
                  row.scrollIntoView({ behavior: "smooth", block: "center" });
                  setTimeout(() => row.classList.remove("highlight"), 2200);
                }
              }, 40);
            };
            top.appendChild(manageBtn);
            card.appendChild(top);

            const pills = document.createElement("div");
            pills.className = "row";
            pills.style.marginBottom = "0.7rem";
            const addPill = (text, cls, title) => {
              const sp = document.createElement("span");
              sp.className = "pill" + (cls ? " " + cls : "");
              sp.textContent = text;
              if (title) sp.title = title;
              pills.appendChild(sp);
            };
            addPill(d.has_backup_password ? "Encrypted \u2713" : "Needs Encryption", d.has_backup_password ? "ok" : "warn");
            if (d.size_pending && !d.latest_bytes) {
              addPill(
                busy ? "Backup: Updating\u2026" : "Backup: Calculating\u2026",
                "info",
                busy
                  ? "Backup is actively running; directory size will refresh on completion"
                  : "Calculating backup directory size in background\u2026"
              );
            } else if (d.has_latest_backup) {
              addPill("Backup: " + fmtBytes(d.latest_bytes), "ok");
            } else {
              addPill("No Backup Yet", "");
            }
            if (d.last_backup_at) {
              addPill("Last backup: " + fmtRelativeTime(d.last_backup_at), "ok", fmtLocalTime(d.last_backup_at) + " (" + d.last_backup_at + ")");
            } else if (d.last_job_status === "failed") {
              addPill("Last run failed", "err", fmtLocalTime(d.last_job_at));
            }
            addPill(d.has_restic_repo ? "Restic \u2713" : "No Restic Yet", d.has_restic_repo ? "ok" : "");
            card.appendChild(pills);

            const actionRow = document.createElement("div");
            actionRow.className = "row-between";

            const blockerWrap = document.createElement("div");
            blockerWrap.className = "row";
            if (!d.has_backup_password) {
              const b = document.createElement("button");
              b.type = "button";
              b.className = "link-pill";
              b.textContent = "Enable encryption \u2192";
              b.onclick = () => {
                $("enc-device").value = d.name;
                updateEncOverwriteVisibility();
                switchTab("setup", { focusId: "enc-pw" });
              };
              blockerWrap.appendChild(b);
            } else if (!data.restic_password_configured) {
              const b = document.createElement("button");
              b.type = "button";
              b.className = "link-pill";
              b.textContent = "Set Restic passphrase \u2192";
              b.onclick = () => switchTab("settings", { focusId: "restic-pw" });
              blockerWrap.appendChild(b);
            }
            actionRow.appendChild(blockerWrap);

            const btnGroup = document.createElement("div");
            btnGroup.className = "row";
            const blockerReason = !d.has_backup_password
              ? "Enable device encryption in Pair & Setup first"
              : (!data.restic_password_configured ? "Set the Restic passphrase in Settings first" : "");

            const usbBtn = document.createElement("button");
            usbBtn.type = "button";
            usbBtn.className = "sm";
            usbBtn.textContent = "USB Backup";
            usbBtn.disabled = busy || !ready;
            usbBtn.title = busy ? "Another job is currently running" : (blockerReason || "Run encrypted backup over USB (fastest for initial backup)");
            usbBtn.onclick = async () => {
              try {
                const res = await api("POST", "/backup", { device: d.name, usb_mode: true });
                showToast("Started USB backup (" + res.job_id + "). Unlock iPhone if prompted.", "info");
                await pollStatus();
              } catch (e) { showToast(e.message, "err"); }
            };

            const wifiBtn = document.createElement("button");
            wifiBtn.type = "button";
            wifiBtn.className = "secondary sm";
            wifiBtn.textContent = "Wi-Fi Backup";
            wifiBtn.disabled = busy || !ready;
            wifiBtn.title = busy ? "Another job is currently running" : (blockerReason || "Run encrypted backup over Wi-Fi RemotePairing");
            wifiBtn.onclick = async () => {
              try {
                const res = await api("POST", "/backup", { device: d.name, usb_mode: false });
                showToast("Started Wi-Fi backup (" + res.job_id + "). Enter passcode on iPhone when prompted.", "info");
                await pollStatus();
              } catch (e) { showToast(e.message, "err"); }
            };

            const msgBtn = document.createElement("button");
            msgBtn.type = "button";
            msgBtn.className = "secondary sm";
            msgBtn.textContent = "Messages";
            msgBtn.disabled = !d.has_latest_backup && !d.has_restic_repo;
            msgBtn.title = (!d.has_latest_backup && !d.has_restic_repo)
              ? "Run a backup first to unlock Messages"
              : "Open encrypted Messages viewer";
            msgBtn.onclick = () => {
              syncDeviceSelectors();
              $("msg-device").value = d.name;
              switchTab("messages", { focusId: msgSessionId ? null : "msg-pw" });
            };

            const rstBtn = document.createElement("button");
            rstBtn.type = "button";
            rstBtn.className = "ghost sm";
            rstBtn.textContent = "Restore";
            rstBtn.disabled = !d.has_latest_backup && !d.has_restic_repo;
            rstBtn.title = "Open snapshot staging & guided USB restore";
            rstBtn.onclick = () => {
              syncDeviceSelectors();
              $("restore-device").value = d.name;
              switchTab("restore");
            };

            btnGroup.appendChild(usbBtn);
            btnGroup.appendChild(wifiBtn);
            btnGroup.appendChild(msgBtn);
            btnGroup.appendChild(rstBtn);
            actionRow.appendChild(btnGroup);
            card.appendChild(actionRow);
            list.appendChild(card);
          }
        }

        renderManageDevices(data, busy);

        const withIp = data.devices.filter((d) => d.ip);
        if (!withIp.length) {
          $("snippet-pis").textContent = "# Pair a device with a static IP above to generate DEVICES=...";
          $("snippet-dhcp").textContent = "# Pair a device with a static IP above to generate dhcp.nix snippets";
        } else {
          const devStr = withIp.map((d) => d.name + "=" + d.ip).join(",");
          $("snippet-pis").textContent = 'DEVICES="' + devStr + '"\n# Run on both 192.168.1.12 and 192.168.1.11:\nsudo rpi-set-iphone-backup "' + devStr + '"';
          $("snippet-dhcp").textContent = withIp.map((d) => {
            const macVar = "MAC_" + d.name.toUpperCase().replace(/[^A-Z0-9]+/g, "_");
            return '  (uci.mkHost {\n    name = "' + d.name + '";\n    dns = 1;\n    mac = "@' + macVar + '@";\n    ip = "' + d.ip + '";\n  })';
          }).join("\n");
        }
      }

      async function scanUsbDevices(silent) {
        if (authRequired && !token) return;
        lastScannedAt = Date.now();
        $("usb-scan-status").textContent = "Scanning USB\u2026";
        $("usb-list").innerHTML = "";
        try {
          const res = await api("GET", "/api/usb-devices");
          const devs = res.devices || [];
          $("usb-scan-status").textContent = devs.length
            ? ("Found " + devs.length + " device(s) \u2014 click to select:")
            : "No USB iOS devices found. Check cable & unlock phone.";
          for (const d of devs) {
            const btn = document.createElement("button");
            btn.type = "button";
            btn.className = "usb-chip mono" + (selectedUsbUdid === d.udid ? " selected" : "");
            btn.textContent = (d.device_name ? d.device_name + " \u00b7 " : "") + d.udid + " (" + d.connection_type + ")";
            btn.onclick = () => {
              selectedUsbUdid = d.udid;
              $("pair-udid").value = d.udid;
              const slug = slugifyDeviceName(d.device_name);
              if (!$("pair-name").value.trim() && slug) {
                $("pair-name").value = slug;
              }
              for (const el of $("usb-list").querySelectorAll(".usb-chip")) {
                el.classList.remove("selected");
              }
              btn.classList.add("selected");
            };
            $("usb-list").appendChild(btn);
          }
        } catch (e) {
          $("usb-scan-status").textContent = "";
          if (!silent) showToast(e.message, "err");
        }
      }

      async function refreshHistory() {
        if ((authRequired && !token) || historyInFlight) return;
        historyInFlight = true;
        try {
          const res = await api("GET", "/api/history");
          renderHistory(res.jobs || []);
        } catch (_) {
        } finally {
          historyInFlight = false;
        }
      }

      function updateNotifProviderVisibility() {
        const prov = $("notif-provider").value || "none";
        $("notif-fields-discord").classList.toggle("hidden", prov !== "discord");
        $("notif-fields-telegram").classList.toggle("hidden", prov !== "telegram");
        $("notif-fields-ntfy").classList.toggle("hidden", prov !== "ntfy");
        $("notif-fields-generic").classList.toggle("hidden", prov !== "generic");
      }

      function setSecretIndicator(inputId, statusId, clearWrapId, clearCheckboxId, hasSecret, maskedValue, defaultPlaceholder) {
        const inp = $(inputId);
        const pill = $(statusId);
        const wrap = $(clearWrapId);
        const cb = $(clearCheckboxId);
        inp.value = "";
        if (cb) cb.checked = false;
        if (hasSecret) {
          pill.textContent = "Saved (" + (maskedValue || "masked") + ")";
          pill.className = "pill ok";
          pill.classList.remove("hidden");
          if (wrap) wrap.classList.remove("hidden");
          inp.placeholder = "Saved — leave blank to keep or paste new value";
        } else {
          pill.className = "pill hidden";
          pill.textContent = "";
          if (wrap) wrap.classList.add("hidden");
          inp.placeholder = defaultPlaceholder;
        }
      }

      function renderPerDeviceOverrides(settingsObj) {
        const container = $("sched-per-device-list");
        const devs = (lastDevicesData && lastDevicesData.devices) ? lastDevicesData.devices : [];
        const sched = (settingsObj && settingsObj.scheduler) ? settingsObj.scheduler : {};
        const overrides = (sched.per_device && typeof sched.per_device === "object") ? sched.per_device : {};
        if (!devs.length) {
          container.innerHTML = '<p class="hint" style="margin:0;">Pair a device to configure per-device overrides.</p>';
          return;
        }
        container.innerHTML = "";
        for (const d of devs) {
          const ov = overrides[d.name];
          const hasOv = Boolean(ov && typeof ov === "object");
          const card = document.createElement("div");
          card.className = "per-dev-override";
          card.dataset.device = d.name;

          const toggleLabel = document.createElement("label");
          toggleLabel.className = "checkbox-row";
          toggleLabel.style.margin = "0";
          const toggleCb = document.createElement("input");
          toggleCb.type = "checkbox";
          toggleCb.className = "ov-toggle";
          toggleCb.checked = hasOv;
          const toggleTxt = document.createElement("span");
          toggleTxt.innerHTML = "<strong>" + escapeHtml(d.name) + "</strong> — override global schedule";
          toggleLabel.appendChild(toggleCb);
          toggleLabel.appendChild(toggleTxt);
          card.appendChild(toggleLabel);

          const fieldsWrap = document.createElement("div");
          fieldsWrap.className = "ov-fields" + (hasOv ? "" : " hidden");
          fieldsWrap.style.marginTop = "0.6rem";
          const valEnabled = hasOv ? Boolean(ov.enabled) : true;
          const valInterval = hasOv ? ov.interval_hours : (sched.interval_hours || 24);
          const valStart = hasOv ? ov.window_start : (sched.window_start || "09:00");
          const valEnd = hasOv ? ov.window_end : (sched.window_end || "22:30");
          const valBat = hasOv ? ov.min_battery_percent : (sched.min_battery_percent != null ? sched.min_battery_percent : 20);
          const valChg = hasOv ? Boolean(ov.require_charging) : Boolean(sched.require_charging);

          fieldsWrap.innerHTML =
            '<label class="checkbox-row"><input type="checkbox" class="ov-enabled"' + (valEnabled ? " checked" : "") + '><span>Schedule enabled for this device</span></label>' +
            '<div class="row">' +
            '<div class="field"><label>Interval (hours)</label><input type="number" class="ov-interval" min="1" max="720" value="' + escapeHtml(String(valInterval)) + '"></div>' +
            '<div class="field"><label>Window Start</label><input type="time" class="ov-start" value="' + escapeHtml(String(valStart)) + '"></div>' +
            '<div class="field"><label>Window End</label><input type="time" class="ov-end" value="' + escapeHtml(String(valEnd)) + '"></div>' +
            '</div>' +
            '<div class="row" style="align-items:flex-end;">' +
            '<div class="field" style="margin-bottom:0;max-width:180px;"><label>Min Battery %</label><input type="number" class="ov-bat" min="0" max="100" value="' + escapeHtml(String(valBat)) + '"></div>' +
            '<label class="checkbox-row" style="margin-bottom:0.35rem;"><input type="checkbox" class="ov-chg"' + (valChg ? " checked" : "") + '><span>Require charging</span></label>' +
            '</div>';

          toggleCb.addEventListener("change", () => {
            fieldsWrap.classList.toggle("hidden", !toggleCb.checked);
          });
          card.appendChild(fieldsWrap);
          container.appendChild(card);
        }
      }

      function renderSchedulerStatus(schedStatus, settingsObj) {
        const pill = $("sched-state-pill");
        const summary = $("sched-status-summary");
        const list = $("sched-status-list");
        const st = schedStatus || {};
        const enabled = Boolean(st.enabled);
        pill.textContent = enabled ? (st.running ? "Active" : "Enabled") : "Disabled";
        pill.className = "pill " + (enabled ? "ok" : "");
        summary.textContent = enabled
          ? ("Window " + (st.window_start || "09:00") + "\u2013" + (st.window_end || "22:30") + " (" + (st.timezone || "UTC") + ") \u00b7 every " + (st.interval_hours || 24) + "h")
          : "Built-in scheduler disabled (manual / Pi coordinator mode)";

        const devs = (lastDevicesData && lastDevicesData.devices) ? lastDevicesData.devices : [];
        const statusDevices = (st.devices && typeof st.devices === "object") ? st.devices : {};
        const overrides = (settingsObj && settingsObj.scheduler && settingsObj.scheduler.per_device) ? settingsObj.scheduler.per_device : {};
        const names = Array.from(new Set([
          ...devs.map((d) => d.name),
          ...Object.keys(statusDevices),
        ])).sort();
        if (!names.length) {
          list.innerHTML = '<p class="hint" style="margin:0;">No devices paired yet.</p>';
          return;
        }
        list.innerHTML = "";
        for (const name of names) {
          const ds = statusDevices[name] || {};
          const devInfo = devs.find((d) => d.name === name);
          const ov = overrides[name];
          const devEnabled = enabled && (!ov || ov.enabled !== false);
          const intervalH = (ov && ov.interval_hours) ? ov.interval_hours : (st.interval_hours || 24);
          let nextTxt = devEnabled ? "Ready in next window" : "Disabled";
          if (devEnabled && ds.failure_backoff_until_iso) {
            nextTxt = "Failure backoff until " + fmtLocalTime(ds.failure_backoff_until_iso);
          } else if (devEnabled && ds.next_retry_at_iso) {
            nextTxt = "Retry at " + fmtLocalTime(ds.next_retry_at_iso);
          } else if (devEnabled && devInfo && devInfo.last_backup_at) {
            const nextMs = Date.parse(devInfo.last_backup_at) + Number(intervalH) * 3600 * 1000;
            if (!Number.isNaN(nextMs)) {
              nextTxt = nextMs <= Date.now() ? "Due in window" : ("Due " + fmtLocalTime(new Date(nextMs).toISOString()));
            }
          }

          const card = document.createElement("div");
          card.className = "sched-dev-card";
          const batStr = (ds.last_battery_percent !== null && ds.last_battery_percent !== undefined)
            ? (String(ds.last_battery_percent) + "%" + (ds.last_is_charging === true ? " (charging)" : (ds.last_is_charging === false ? " (on battery)" : "")))
            : "Not probed yet";
          const skipHtml = ds.last_skip_reason
            ? ('<div style="color:#fcd34d;margin-top:0.25rem;">Skip: ' + escapeHtml(ds.last_skip_reason) + (ds.last_skip_at_iso ? " (" + escapeHtml(fmtLocalTime(ds.last_skip_at_iso)) + ")" : "") + "</div>")
            : "";
          const dispHtml = ds.last_dispatched_at_iso
            ? ('<div class="hint" style="margin:0.2rem 0 0;">Last scheduled run: ' + escapeHtml(fmtLocalTime(ds.last_dispatched_at_iso)) + "</div>")
            : "";
          card.innerHTML =
            '<div class="row-between" style="margin-bottom:0.25rem;"><strong>' + escapeHtml(name) + '</strong>' +
            '<span class="pill ' + (devEnabled ? "info" : "") + '">' + escapeHtml(nextTxt) + "</span></div>" +
            '<div class="hint" style="margin:0;">Last battery: ' + escapeHtml(batStr) + "</div>" +
            skipHtml + dispHtml;
          list.appendChild(card);
        }
      }

      function renderSettings(payload) {
        if (!payload || !payload.settings) return;
        lastSettingsData = payload;
        const settings = payload.settings;
        const sched = settings.scheduler || {};
        const notif = settings.notifications || {};

        $("sched-enabled").checked = Boolean(sched.enabled);
        $("sched-interval").value = String(sched.interval_hours != null ? sched.interval_hours : 24);
        $("sched-win-start").value = sched.window_start || "09:00";
        $("sched-win-end").value = sched.window_end || "22:30";
        $("sched-tz").value = sched.timezone || "America/Los_Angeles";
        $("sched-passcode-timeout").value = String(sched.passcode_wait_timeout != null ? sched.passcode_wait_timeout : 300);
        $("sched-battery-guard").checked = sched.battery_guard_enabled !== false;
        $("sched-min-battery").value = String(sched.min_battery_percent != null ? sched.min_battery_percent : 20);
        $("sched-require-charging").checked = Boolean(sched.require_charging);
        renderPerDeviceOverrides(settings);
        renderSchedulerStatus(payload.scheduler_status, settings);

        const notifEnabled = Boolean(notif.enabled);
        const provider = notif.provider || "none";
        const np = $("notif-state-pill");
        np.textContent = notifEnabled && provider !== "none" ? ("Active (" + provider + ")") : "Disabled";
        np.className = "pill " + (notifEnabled && provider !== "none" ? "ok" : "");

        $("notif-enabled").checked = notifEnabled;
        $("notif-provider").value = provider;
        $("notif-overdue-days").value = String(notif.overdue_days != null ? notif.overdue_days : 7);
        $("notif-telegram-chat-id").value = notif.telegram_chat_id || "";

        const evs = notif.events || {};
        $("notif-ev-success").checked = evs.success !== false;
        $("notif-ev-failure").checked = evs.failure !== false;
        $("notif-ev-pairing").checked = evs.pairing_expired !== false;
        $("notif-ev-overdue").checked = evs.overdue !== false;

        setSecretIndicator("notif-discord-url", "notif-discord-url-status", "notif-clear-discord-wrap", "notif-clear-discord-url", Boolean(notif.has_discord_webhook_url), notif.discord_webhook_url, "https://discord.com/api/webhooks/...");
        setSecretIndicator("notif-telegram-token", "notif-telegram-token-status", "notif-clear-telegram-wrap", "notif-clear-telegram-token", Boolean(notif.has_telegram_bot_token), notif.telegram_bot_token, "123456789:ABC...");
        setSecretIndicator("notif-ntfy-url", "notif-ntfy-url-status", "notif-clear-ntfy-url-wrap", "notif-clear-ntfy-url", Boolean(notif.has_ntfy_url), notif.ntfy_url, "https://ntfy.sh/my-ios-backup-topic");
        setSecretIndicator("notif-ntfy-token", "notif-ntfy-token-status", "notif-clear-ntfy-token-wrap", "notif-clear-ntfy-token", Boolean(notif.has_ntfy_token), notif.ntfy_token, "Optional Bearer token");
        setSecretIndicator("notif-generic-url", "notif-generic-url-status", "notif-clear-generic-url-wrap", "notif-clear-generic-url", Boolean(notif.has_generic_webhook_url), notif.generic_webhook_url, "https://hooks.example.com/ios-backup");
        setSecretIndicator("notif-generic-secret", "notif-generic-secret-status", "notif-clear-generic-secret-wrap", "notif-clear-generic-secret", Boolean(notif.has_generic_webhook_secret), notif.generic_webhook_secret, "Adds X-Webhook-Signature header");
        updateNotifProviderVisibility();
      }

      async function refreshSettings() {
        if ((authRequired && !token) || settingsInFlight) return;
        settingsInFlight = true;
        try {
          const res = await api("GET", "/api/settings");
          renderSettings(res);
        } catch (_) {
        } finally {
          settingsInFlight = false;
        }
      }

      function buildSchedulerPayload() {
        const perDevice = {};
        for (const card of document.querySelectorAll("#sched-per-device-list .per-dev-override")) {
          const devName = card.dataset.device;
          const ovToggle = card.querySelector(".ov-toggle");
          if (!devName || !ovToggle || !ovToggle.checked) continue;
          perDevice[devName] = {
            enabled: Boolean(card.querySelector(".ov-enabled").checked),
            interval_hours: parseInt(card.querySelector(".ov-interval").value, 10) || 24,
            window_start: card.querySelector(".ov-start").value || "09:00",
            window_end: card.querySelector(".ov-end").value || "22:30",
            min_battery_percent: parseInt(card.querySelector(".ov-bat").value, 10) || 0,
            require_charging: Boolean(card.querySelector(".ov-chg").checked),
          };
        }
        return {
          scheduler: {
            enabled: Boolean($("sched-enabled").checked),
            interval_hours: parseInt($("sched-interval").value, 10) || 24,
            window_start: $("sched-win-start").value || "09:00",
            window_end: $("sched-win-end").value || "22:30",
            timezone: $("sched-tz").value.trim() || "America/Los_Angeles",
            passcode_wait_timeout: parseInt($("sched-passcode-timeout").value, 10) || 300,
            battery_guard_enabled: Boolean($("sched-battery-guard").checked),
            min_battery_percent: parseInt($("sched-min-battery").value, 10) || 0,
            require_charging: Boolean($("sched-require-charging").checked),
            per_device: perDevice,
          },
        };
      }

      function buildNotificationsPayload() {
        const notif = {
          enabled: Boolean($("notif-enabled").checked),
          provider: $("notif-provider").value || "none",
          telegram_chat_id: $("notif-telegram-chat-id").value.trim(),
          overdue_days: parseFloat($("notif-overdue-days").value) || 7,
          events: {
            success: Boolean($("notif-ev-success").checked),
            failure: Boolean($("notif-ev-failure").checked),
            pairing_expired: Boolean($("notif-ev-pairing").checked),
            overdue: Boolean($("notif-ev-overdue").checked),
          },
        };
        const secretSpecs = [
          ["discord_webhook_url", "notif-discord-url", "notif-clear-discord-url"],
          ["telegram_bot_token", "notif-telegram-token", "notif-clear-telegram-token"],
          ["ntfy_url", "notif-ntfy-url", "notif-clear-ntfy-url"],
          ["ntfy_token", "notif-ntfy-token", "notif-clear-ntfy-token"],
          ["generic_webhook_url", "notif-generic-url", "notif-clear-generic-url"],
          ["generic_webhook_secret", "notif-generic-secret", "notif-clear-generic-secret"],
        ];
        for (const [key, inpId, clrId] of secretSpecs) {
          const val = $(inpId).value.trim();
          const clr = Boolean($(clrId).checked);
          if (clr) {
            notif[key] = "";
            notif["clear_" + key] = true;
          } else if (val) {
            notif[key] = val;
          }
        }
        return { notifications: notif };
      }

      async function refreshDevices() {
        if ((authRequired && !token) || devicesInFlight) return;
        devicesInFlight = true;
        try {
          const devs = await api("GET", "/api/devices");
          renderDevices(devs, Boolean(lastBusy));
          if (lastSettingsData) {
            if (!$("sched-per-device-list").contains(document.activeElement)) {
              renderPerDeviceOverrides(lastSettingsData.settings);
            }
            renderSchedulerStatus(lastSettingsData.scheduler_status, lastSettingsData.settings);
          }
          if (pendingSizeTimer) { clearTimeout(pendingSizeTimer); pendingSizeTimer = null; }
          if (!lastBusy && Array.isArray(devs.devices) && devs.devices.some((d) => d.size_pending)) {
            pendingSizeTimer = setTimeout(refreshDevices, 4000);
          }
          if (!initialTabPicked) {
            initialTabPicked = true;
            const hashTab = getHashTab();
            if (hashTab) {
              switchTab(hashTab, { updateHash: false });
            } else {
              switchTab(devs.devices && devs.devices.length === 0 ? "setup" : "dashboard", { updateHash: true });
            }
          }
        } catch (_) {
        } finally {
          devicesInFlight = false;
        }
      }

      async function pollStatus() {
        if (authRequired && !token) return;
        try {
          const st = await api("GET", "/status");
          const wasBusy = lastBusy;
          lastBusy = Boolean(st.busy);
          renderStatus(st);
          if (lastDevicesData && wasBusy !== lastBusy) {
            renderDevices(lastDevicesData, lastBusy);
          }
          if (wasBusy === true && !lastBusy) {
            refreshDevices();
            refreshHistory();
            refreshSettings();
            if ($("live-log-details").open) fetchJobLog();
            if (currentTab === "restore" && $("restore-device").value) {
              loadStagedRestores($("restore-device").value);
            }
          }
          updateRestoreSubmitState();
          if (pollTimer) clearTimeout(pollTimer);
          pollTimer = setTimeout(pollStatus, lastBusy ? 2000 : 10000);
        } catch (_) {}
      }

      async function refreshAll() {
        if (authRequired && !token) return;
        refreshDevices();
        refreshHistory();
        refreshSettings();
        if ($("live-log-details").open) fetchJobLog();
        await pollStatus();
      }

      for (const btn of document.querySelectorAll(".tab-btn")) {
        btn.addEventListener("click", () => switchTab(btn.dataset.tab));
      }
      window.addEventListener("hashchange", () => {
        const t = getHashTab();
        if (t && t !== currentTab) switchTab(t, { updateHash: false });
      });

      for (const btn of document.querySelectorAll(".pw-toggle")) {
        btn.addEventListener("click", () => {
          const target = $(btn.dataset.togglePw);
          if (!target) return;
          const show = target.type === "password";
          target.type = show ? "text" : "password";
          btn.textContent = show ? "Hide" : "Show";
        });
      }

      $("auth-form").addEventListener("submit", async (ev) => {
        ev.preventDefault();
        token = $("token-input").value.trim();
        if (!token) return;
        try {
          await api("GET", "/status");
          sessionStorage.setItem(TOKEN_KEY, token);
          $("auth-card").classList.add("hidden");
          $("app").classList.remove("hidden");
          $("lock-btn").classList.remove("hidden");
          await refreshAll();
        } catch (_) {}
      });

      $("lock-btn").addEventListener("click", () => lockUI("Locked. Token cleared from browser session."));
      $("refresh-btn").addEventListener("click", () => refreshAll());
      $("goto-pair-btn").addEventListener("click", () => switchTab("setup", { focusId: "pair-name" }));
      $("settings-goto-pair-btn").addEventListener("click", () => switchTab("setup", { focusId: "pair-name" }));

      $("cancel-btn").addEventListener("click", () => {
        $("cancel-btn").classList.add("hidden");
        $("cancel-confirm-wrap").classList.remove("hidden");
        if (cancelConfirmTimer) clearTimeout(cancelConfirmTimer);
        cancelConfirmTimer = setTimeout(resetCancelConfirm, 5000);
      });
      $("cancel-keep-btn").addEventListener("click", () => resetCancelConfirm());
      $("cancel-confirm-btn").addEventListener("click", async () => {
        resetCancelConfirm();
        try {
          await api("POST", "/cancel");
          showToast("Cancellation requested.", "info");
          await pollStatus();
        } catch (e) { showToast(e.message, "err"); }
      });

      $("live-log-details").addEventListener("toggle", () => {
        if ($("live-log-details").open) fetchJobLog();
        else stopLogPolling();
      });
      $("copy-log-btn").addEventListener("click", (ev) => {
        ev.preventDefault();
        ev.stopPropagation();
        copyText($("live-log-pre").textContent || "", $("copy-log-btn"), "Copied \u2713");
      });
      $("copy-pis-btn").addEventListener("click", () => {
        copyText($("snippet-pis").textContent || "", $("copy-pis-btn"), "Copied \u2713");
      });
      $("copy-dhcp-btn").addEventListener("click", () => {
        copyText($("snippet-dhcp").textContent || "", $("copy-dhcp-btn"), "Copied \u2713");
      });

      $("notif-provider").addEventListener("change", updateNotifProviderVisibility);
      $("sched-refresh-btn").addEventListener("click", () => refreshSettings());

      $("scheduler-form").addEventListener("submit", async (ev) => {
        ev.preventDefault();
        const btn = $("sched-save-btn");
        btn.disabled = true;
        try {
          const res = await api("POST", "/api/settings", buildSchedulerPayload());
          renderSettings(res);
          showToast("Saved scheduler & battery guard settings.", "ok");
        } catch (e) {
          showToast(e.message, "err");
        } finally {
          btn.disabled = false;
        }
      });

      $("notif-form").addEventListener("submit", async (ev) => {
        ev.preventDefault();
        const btn = $("notif-save-btn");
        btn.disabled = true;
        try {
          const res = await api("POST", "/api/settings", buildNotificationsPayload());
          renderSettings(res);
          showToast("Saved notification settings.", "ok");
        } catch (e) {
          showToast(e.message, "err");
        } finally {
          btn.disabled = false;
        }
      });

      $("notif-test-btn").addEventListener("click", async () => {
        const btn = $("notif-test-btn");
        btn.disabled = true;
        try {
          const res = await api("POST", "/api/notifications/test", buildNotificationsPayload());
          showToast("Sent test notification via " + (res.provider || "webhook") + ".", "ok");
        } catch (e) {
          showToast(e.message, "err");
        } finally {
          btn.disabled = false;
        }
      });

      $("restic-replace-btn").addEventListener("click", () => {
        replaceResticOpen = !replaceResticOpen;
        if (!replaceResticOpen) {
          $("restic-overwrite-only").checked = false;
          $("restic-current-pw").value = "";
        }
        renderResticCard(Boolean(lastDevicesData && lastDevicesData.restic_password_configured));
        if (replaceResticOpen) $("restic-pw").focus();
      });
      $("restic-overwrite-only").addEventListener("change", () => {
        renderResticCard(Boolean(lastDevicesData && lastDevicesData.restic_password_configured));
      });
      $("restic-pw").addEventListener("input", () => updatePasswordMatchHint("restic-pw", "restic-pw-confirm", "restic-pw-match"));
      $("restic-pw-confirm").addEventListener("input", () => updatePasswordMatchHint("restic-pw", "restic-pw-confirm", "restic-pw-match"));

      $("restic-form").addEventListener("submit", async (ev) => {
        ev.preventDefault();
        const pw = $("restic-pw").value;
        const cf = $("restic-pw-confirm").value;
        if (pw !== cf) { showToast("Restic passwords do not match.", "err"); return; }
        const configured = Boolean(lastDevicesData && lastDevicesData.restic_password_configured);
        const overwriteOnly = Boolean($("restic-overwrite-only").checked);
        const submitBtn = $("restic-submit");
        submitBtn.disabled = true;
        try {
          if (!configured || overwriteOnly) {
            await api("POST", "/api/restic-password", { password: pw, overwrite: configured });
            showToast(configured ? "Overwrote /config/secrets/restic.pass (0600) without re-keying repos." : "Saved /config/secrets/restic.pass (0600).", "ok");
          } else {
            const cur = $("restic-current-pw").value;
            const res = await api("POST", "/api/restic-password/rotate", {
              new_password: pw,
              current_password: cur || null,
            });
            const repos = Array.isArray(res.rotated_repos) ? res.rotated_repos : [];
            const msg = repos.length
              ? ("Rotated Restic password across " + repos.length + " repo(s) and updated restic.pass (0600).")
              : "Updated /config/secrets/restic.pass (0600) (no initialized repos found).";
            showToast(msg, "ok");
            if (Array.isArray(res.warnings)) {
              for (const w of res.warnings) showToast(w, "err");
            }
          }
          $("restic-pw").value = "";
          $("restic-pw-confirm").value = "";
          $("restic-current-pw").value = "";
          $("restic-overwrite-only").checked = false;
          updatePasswordMatchHint("restic-pw", "restic-pw-confirm", "restic-pw-match");
          replaceResticOpen = false;
          await refreshDevices();
        } catch (e) {
          showToast(e.message, "err");
        } finally {
          submitBtn.disabled = false;
        }
      });

      $("scan-usb-btn").addEventListener("click", () => scanUsbDevices(false));

      $("pair-form").addEventListener("submit", async (ev) => {
        ev.preventDefault();
        const name = $("pair-name").value.trim();
        const ip = $("pair-ip").value.trim();
        const udid = $("pair-udid").value.trim();
        $("pair-error-box").classList.add("hidden");
        $("pair-submit").disabled = true;
        showToast("Pairing '" + name + "' over USB\u2026 Unlock the phone and tap Trust if prompted.", "info");
        try {
          const res = await api("POST", "/api/pair", { name, ip: ip || null, udid: udid || null });
          showToast("Paired '" + res.device.name + "' (UDID " + res.device.udid + ") and enabled Wi-Fi sync!", "ok");
          $("pair-name").value = "";
          $("pair-ip").value = "";
          $("pair-udid").value = "";
          selectedUsbUdid = "";
          await refreshDevices();
          $("enc-device").value = res.device.name;
          updateEncOverwriteVisibility();
          $("enc-pw").focus();
        } catch (e) {
          const msg = e.message || "Pairing failed";
          const lower = msg.toLowerCase();
          if (lower.indexOf("password protected") >= 0 || lower.indexOf("still locked") >= 0) {
            const box = $("pair-error-box");
            box.textContent = "iPhone is locked. Swipe up to the Home Screen (not just Face ID on the Lock Screen), unplug and replug if needed, keep the screen awake, then click Pair again.";
            box.classList.remove("hidden");
          }
          showToast(msg, "err");
        } finally {
          $("pair-submit").disabled = false;
        }
      });

      $("enc-device").addEventListener("change", updateEncOverwriteVisibility);
      $("enc-pw").addEventListener("input", () => updatePasswordMatchHint("enc-pw", "enc-pw-confirm", "enc-pw-match"));
      $("enc-pw-confirm").addEventListener("input", () => updatePasswordMatchHint("enc-pw", "enc-pw-confirm", "enc-pw-match"));

      $("enc-form").addEventListener("submit", async (ev) => {
        ev.preventDefault();
        const name = $("enc-device").value;
        const pw = $("enc-pw").value;
        const cf = $("enc-pw-confirm").value;
        const overwrite = Boolean($("enc-overwrite").checked);
        if (!name) { showToast("Select a paired device first.", "err"); return; }
        if (pw !== cf) { showToast("Backup encryption passwords do not match.", "err"); return; }
        $("enc-submit").disabled = true;
        showToast("Enabling encrypted backups on '" + name + "' over USB\u2026 Unlock phone if prompted.", "info");
        try {
          const res = await api("POST", "/api/enable-encryption", { name, password: pw, overwrite });
          $("enc-pw").value = "";
          $("enc-pw-confirm").value = "";
          $("enc-overwrite").checked = false;
          updatePasswordMatchHint("enc-pw", "enc-pw-confirm", "enc-pw-match");
          const msg = res.newly_enabled
            ? "Enabled encrypted backups on '" + name + "' (password was not saved on disk)."
            : "Encrypted backups were already enabled on '" + name + "' (password was not saved on disk).";
          showToast(msg, "ok");
          await refreshDevices();
        } catch (e) {
          showToast(e.message, "err");
        } finally {
          $("enc-submit").disabled = false;
        }
      });

      $("msg-device").addEventListener("change", () => {
        const dev = $("msg-device").value;
        if (dev) loadSnapshotsForSelect(dev, "msg-snapshot", false);
      });
      $("msg-refresh-snaps-btn").addEventListener("click", () => {
        const dev = $("msg-device").value;
        if (dev) loadSnapshotsForSelect(dev, "msg-snapshot", false);
      });
      $("msg-unlock-form").addEventListener("submit", async (ev) => {
        ev.preventDefault();
        const device = $("msg-device").value;
        const snapshot_id = $("msg-snapshot").value || "latest";
        const password = $("msg-pw").value;
        if (!device || !password) return;
        $("msg-unlock-btn").disabled = true;
        try {
          const res = await api("POST", "/api/messages/unlock", { device, snapshot_id, password });
          msgSessionId = res.session_id;
          msgSessionMeta = res;
          sessionStorage.setItem(MSG_SESSION_KEY, msgSessionId);
          $("msg-pw").value = "";
          msgActiveChatId = null;
          msgSearchMode = false;
          showMessagesUnlockedUI();
          await loadMessagesChats();
          showToast("Unlocked Messages for " + device + " (" + (snapshot_id === "latest" ? "latest" : snapshot_id.slice(0, 8)) + ").", "ok");
        } catch (e) {
          showToast(e.message, "err");
        } finally {
          $("msg-unlock-btn").disabled = false;
        }
      });
      $("msg-lock-btn").addEventListener("click", async () => {
        const sid = msgSessionId;
        clearMessagesSession("Messages locked and temporary session data wiped.");
        if (sid) {
          try { await api("POST", "/api/messages/lock", { session_id: sid }); } catch (_) {}
        }
      });
      $("msg-back-btn").addEventListener("click", () => {
        $("msg-sidebar").classList.remove("mobile-hidden");
        $("msg-pane").classList.add("mobile-hidden");
      });
      $("msg-search-form").addEventListener("submit", async (ev) => {
        ev.preventDefault();
        const q = $("msg-search-input").value.trim();
        if (!q) {
          msgSearchMode = false;
          renderChatList(msgChats);
          return;
        }
        try {
          const res = await msgApi("GET", "/api/messages/search?q=" + encodeURIComponent(q) + "&limit=50");
          msgSearchMode = true;
          renderSearchResults(Array.isArray(res.results) ? res.results : []);
        } catch (_) {}
      });
      $("msg-export-zip-btn").addEventListener("click", async () => {
        if (!msgSessionId) return;
        const btn = $("msg-export-zip-btn");
        btn.disabled = true;
        showToast("Generating HTML ZIP export (this may take a few minutes)\u2026", "info");
        try {
          const headers = { "X-Messages-Session": msgSessionId };
          if (token) headers["Authorization"] = "Bearer " + token;
          const res = await fetch("/api/messages/export-zip", { method: "POST", headers, cache: "no-store" });
          if (!res.ok) {
            let err = {};
            try { err = await res.json(); } catch (_) {}
            if (res.status === 401 && err.error === "session_locked") {
              clearMessagesSession("Messages session expired. Unlock again.");
              return;
            }
            throw new Error(err.message || err.error || ("HTTP " + res.status));
          }
          const blob = await res.blob();
          const url = URL.createObjectURL(blob);
          const a = document.createElement("a");
          a.href = url;
          a.download = ((msgSessionMeta && msgSessionMeta.device) || "iphone") + "-imessage-html.zip";
          document.body.appendChild(a);
          a.click();
          document.body.removeChild(a);
          setTimeout(() => URL.revokeObjectURL(url), 5000);
          showToast("Downloaded HTML ZIP archive (temp server files deleted).", "ok");
        } catch (e) {
          showToast(e.message, "err");
        } finally {
          btn.disabled = !(msgSessionMeta && msgSessionMeta.snapshot_id === "latest");
        }
      });

      $("restore-device").addEventListener("change", () => {
        const dev = $("restore-device").value;
        $("restore-target-label").textContent = dev || "select device";
        if (dev) {
          loadSnapshotsForSelect(dev, "restore-snapshot", true);
          loadStagedRestores(dev);
        }
        updateRestoreSubmitState();
      });
      $("restore-snapshot").addEventListener("change", updateRestoreSubmitState);
      $("restore-refresh-snaps-btn").addEventListener("click", () => {
        const dev = $("restore-device").value;
        if (dev) {
          loadSnapshotsForSelect(dev, "restore-snapshot", true);
          loadStagedRestores(dev);
        }
      });
      $("stage-snapshot-btn").addEventListener("click", async () => {
        const dev = $("restore-device").value;
        const snap = $("restore-snapshot").value;
        if (!dev || !snap || snap === "latest") return;
        try {
          const res = await api("POST", "/api/devices/" + encodeURIComponent(dev) + "/restores/stage", { snapshot_id: snap });
          showToast("Started staging snapshot " + snap.slice(0, 8) + " (" + res.job_id + ").", "info");
          switchTab("dashboard");
          await pollStatus();
        } catch (e) {
          showToast(e.message, "err");
        }
      });
      $("restore-confirm-device").addEventListener("input", updateRestoreSubmitState);
      $("restore-pw").addEventListener("input", updateRestoreSubmitState);
      for (const cb of document.querySelectorAll(".restore-check")) {
        cb.addEventListener("change", updateRestoreSubmitState);
      }
      $("restore-form").addEventListener("submit", async (ev) => {
        ev.preventDefault();
        const device = $("restore-device").value;
        const snapshot_id = $("restore-snapshot").value || "latest";
        const confirm_device = $("restore-confirm-device").value.trim();
        const password = $("restore-pw").value;
        const safety_backup = Boolean($("restore-safety-backup").checked);
        const modeEl = document.querySelector('input[name="restore-mode"]:checked');
        const mode = modeEl ? modeEl.value : "full";
        try {
          const res = await api("POST", "/api/restore", { device, snapshot_id, mode, confirm_device, password, safety_backup });
          $("restore-pw").value = "";
          $("restore-confirm-device").value = "";
          for (const cb of document.querySelectorAll(".restore-check")) cb.checked = false;
          updateRestoreSubmitState();
          showToast("Started " + mode + " USB restore (" + res.job_id + "). Do not unplug the device.", "info");
          switchTab("dashboard");
          await pollStatus();
        } catch (e) {
          showToast(e.message, "err");
        }
      });

      checkHealth();
      setInterval(checkHealth, 15000);
      fetch("/api/auth-info", { cache: "no-store" })
        .then((res) => (res.ok ? res.json() : { auth_required: true }))
        .catch(() => ({ auth_required: true }))
        .then((info) => {
          authRequired = info.auth_required !== false;
          if (!authRequired) {
            $("auth-card").classList.add("hidden");
            $("lock-btn").classList.add("hidden");
            $("app").classList.remove("hidden");
            refreshAll();
          } else if (token) {
            api("GET", "/status")
              .then(() => {
                $("auth-card").classList.add("hidden");
                $("app").classList.remove("hidden");
                $("lock-btn").classList.remove("hidden");
                refreshAll();
              })
              .catch(() => {
                $("auth-card").classList.remove("hidden");
              });
          } else {
            $("auth-card").classList.remove("hidden");
          }
        });
    })();
  </script>
</body>
</html>
"""


def render_index_html() -> str:
    """Return the self-contained local Web UI HTML."""
    return _INDEX_HTML
