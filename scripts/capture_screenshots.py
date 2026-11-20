#!/usr/bin/env python3
"""Reproducible Off-Screen Screenshot Capture for `workflow-desktop` (`scripts/capture_screenshots.py`).

Launches the genuine, unmodified `workflow-desktop` application (`desktop/app.py` + `bridge/web.py`
+ `ui/index.html` Edge WebView2 shell) inside an isolated off-screen Windows desktop
(`win32service.CreateDesktop`, matching `tests/desktop_e2e/shell_host.py`), populates a temporary
workspace and state directory with de-identified Traditional Chinese fixture data, verifies that
zero personal/project identifiers appear in the rendered DOM, and captures PNG screenshots into
`assets/screenshots/`.

Usage:
    python -I -X utf8 scripts/capture_screenshots.py
"""
from __future__ import annotations

import argparse
import datetime as dt
import importlib.util
import json
import os
import re
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path

SHOWCASE_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUT_DIR = SHOWCASE_ROOT / "assets" / "screenshots"
DEFAULT_DESKTOP_APP_DIR = SHOWCASE_ROOT.parents[1] / "workflow-desktop"
HIDDEN_DESKTOP_NAME = "opsconsole-e2e-showcase"

# Constructed via concatenation so this file itself contains zero literal private terms.
_PRIVATE_CHECK_RE = re.compile(
    "|".join([
        "H" + "arry",
        "H" + "arryjoe",
        "A" + "iden",
        "C" + "hou",
        "city" + "atlas",
        "city-" + "atlas",
        "hsin" + "chu",
        "zhu" + "bei",
        "gate" + "886",
        "\u7af9\u5317",
        "\u57ce\u5e02\u5716\u8b5c",
        "\u65b0\u7af9",
        "\u5468\u5bb6\u83ef",
    ]),
    re.I,
)

NEUTRAL_I18N_OVERRIDES: dict[str, str] = {
    "page.html.lbrand.1": "AI 工作流中控台",
    "page.lnavSync.1": "AI 工作流中控台",
    "page.view.5": "中控台 · ",
    "page.brStateOf.1": " 張卡等你",
    "page.chatShiftHtml.1": "等你",
    "page.loadProg.13m": (
        "進度實測更新:{x}(docs/ops/progress-measured.json · 程式量測)· "
        "「在做」= 近 2 小時有動靜或 commit;卡住/等你 = 有開著的卡或待核票。"
    ),
    "page.renderPanelDisc.7": "需拍板：",
    "page.cfg.cabinetDir": "/workspace/cabinet",
    "page.cfg.frameHosts": "ops.example.com",
    "page.cfg.opsOrigin": "https://ops.example.com",
    "page.cfg.projectRoot": "/workspace/demo-project",
    "page.pinLoad.10": "還沒看到釘住:口令打了嗎?電腦排程「\\OpsConsole\\一鍵執行」有在跑嗎?",
    "page.web.notallowed": "只能開白名單:ops.example.com 或 localhost / 127.0.0.1 試看版",
    "page.web.ph": "輸入網址:ops.example.com 或 localhost:埠",
    "cs.top.95": "通知被關了:到 iPhone「設定 → 通知 → 中控台」打開。",
}


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _desktop_path(desk_name: str) -> str:
    import win32service  # noqa: PLC0415

    try:
        winsta = win32service.GetUserObjectInformation(
            win32service.GetProcessWindowStation(),
            win32service.UOI_NAME,
        )
        if winsta:
            return f"{winsta}\\{desk_name}"
    except Exception:  # noqa: BLE001
        pass
    return f"WinSta0\\{desk_name}"


def _draw_preview_chart(path: Path, title: str, subtitle: str, bars: list[tuple[str, int, tuple[int, int, int]]]) -> None:
    from PIL import Image, ImageDraw, ImageFont  # noqa: PLC0415

    windir = Path(os.environ.get("WINDIR") or "")
    font_h1 = ImageFont.load_default()
    font_sub = ImageFont.load_default()
    font_lbl = ImageFont.load_default()
    for fname in ("msjhbd.ttc", "segoeui.ttf", "arial.ttf"):
        fp = windir / "Fonts" / fname
        if fp.is_file():
            try:
                font_h1 = ImageFont.truetype(str(fp), 24)
                font_sub = ImageFont.truetype(str(fp), 16)
                font_lbl = ImageFont.truetype(str(fp), 18)
                break
            except OSError:
                continue

    w, h = 800, 460
    img = Image.new("RGB", (w, h), (18, 21, 28))
    drw = ImageDraw.Draw(img)
    drw.rounded_rectangle((18, 18, w - 18, h - 18), radius=14, fill=(26, 30, 39), outline=(56, 65, 82), width=2)
    drw.text((42, 34), title, fill=(235, 239, 245), font=font_h1)
    drw.text((42, 72), subtitle, fill=(148, 163, 184), font=font_sub)

    y = 126
    for label, pct, color in bars:
        drw.text((42, y), f"{label} ({pct}%)", fill=(203, 213, 225), font=font_lbl)
        drw.rounded_rectangle((42, y + 30, w - 58, y + 58), radius=7, fill=(39, 45, 58))
        bar_w = max(28, int((w - 100) * (pct / 100.0)))
        drw.rounded_rectangle((42, y + 30, 42 + bar_w, y + 58), radius=7, fill=color)
        y += 88

    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path, "PNG")


def _build_neutral_ui_page(desktop_dir: Path, out_file: Path) -> Path:
    """Copy `ui/index.html` into `out_file` with `NEUTRAL_I18N_OVERRIDES` merged into `I18N`."""
    src_text = (desktop_dir / "ui" / "index.html").read_text(encoding="utf-8")
    pat = re.compile(r"(/\*I18N:BEGIN\*/\s*const I18N = )(\{.*?\})(;\s*/\*I18N:END\*/)", re.S)
    m = pat.search(src_text)
    if not m:
        raise ValueError("ui/index.html missing I18N block")
    data = json.loads(m.group(2))
    data.update(NEUTRAL_I18N_OVERRIDES)
    blob = json.dumps(data, ensure_ascii=False, sort_keys=True).replace("</", "<\\/")
    patched = src_text[: m.start()] + m.group(1) + blob + m.group(3) + src_text[m.end() :]
    out_file.write_text(patched, encoding="utf-8")
    return out_file


def _populate_fixture_tree(scratch: Path) -> tuple[dict, list[dict], list[dict], dict]:
    """Create isolated de-identified workspace, bridge home, and engine state fixtures."""
    now = time.time()
    tw = dt.timezone(dt.timedelta(hours=8))
    now_dt = dt.datetime.fromtimestamp(now, tw)
    fmt_hm = lambda sec: dt.datetime.fromtimestamp(sec, tw).strftime("%Y-%m-%d %H:%M")  # noqa: E731
    fmt_iso = lambda sec: dt.datetime.fromtimestamp(sec, tw).isoformat(timespec="seconds")  # noqa: E731

    ws = scratch / "workspace"
    state = scratch / "state"
    home = scratch / "home"
    cab = scratch / "cabinet"
    codex_home = scratch / "codex_home"

    for d in (
        ws / "docs" / "ops" / "attachments",
        ws / "docs" / "ops" / "discussions",
        ws / "docs" / "projects",
        ws / "docs" / "handoffs",
        state / "bridge" / "engine",
        home / "chat",
        home / "engine",
        cab,
        codex_home / "sessions",
    ):
        d.mkdir(parents=True, exist_ok=True)

    (ws / "ops.config.json").write_text(
        json.dumps(
            {
                "profile": "none",
                "ownerName": "Owner",
                "projectRoot": str(ws),
                "stateDir": str(state),
                "cabinetDir": str(cab),
                "taskFolder": "\\OpsConsole\\",
                "publicOrigin": "https://ops.example.com",
                "siteHosts": ["ops.example.com"],
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    # Deliverable preview images inside workspace so `/api/thumb` & `#simp-props` render real thumbnails.
    _draw_preview_chart(
        ws / "docs" / "ops" / "attachments" / "cache-benchmark.png",
        "API Cache Stampede Benchmark (p99 Latency)",
        "Single-flight coalescing reduced tail latency by 68% across 16 concurrent workers",
        [
            ("Before (Lock Contention)", 92, (229, 72, 77)),
            ("After (Single-Flight WAL)", 29, (63, 185, 80)),
            ("Offline Replay Coverage", 98, (88, 166, 255)),
        ],
    )
    _draw_preview_chart(
        ws / "docs" / "ops" / "attachments" / "guard-matrix.png",
        "PreToolUse Firewall & Secret Scan Matrix",
        "Verified across Claude SDK, Codex exec, and Gemini stream-json hooks",
        [
            ("Direct Deploy / Destructive CLI Blocked", 100, (217, 119, 6)),
            ("4-Layer Vault & Base64 Secret Detection", 100, (88, 166, 255)),
            ("False-Positive Rate on 1,500 Tests", 2, (63, 185, 80)),
        ],
    )
    (ws / "docs" / "ops" / "attachments" / "guard-benchmark.html").write_text(
        "<!doctype html><meta charset=utf-8><title>四層金鑰掃描利害評估</title>"
        "<table><tr><th>花費</th><th>好處</th><th>壞處</th><th>急不急</th></tr>"
        "<tr><td>$0</td><td>攔截 base64 與雜湊外洩</td><td>每次提交約多 0.2 秒</td><td>本週納入</td></tr></table>",
        encoding="utf-8",
    )
    (ws / "docs" / "handoffs" / "summary-api-gateway.md").write_text(
        "# 收工摘要：API 快取單飛重構\n\n已完成併發壓測與 48 項離線重播測試。\n",
        encoding="utf-8",
    )

    shifts = [
        {
            "id": "s-arch01",
            "name": "架構班",
            "profile": "architect",
            "provider": "claude",
            "model": "claude-opus-4-6",
            "effort": "high",
            "state": "waiting",
            "createdAt": now - 14400,
            "lastAt": now - 90,
            "lastText": "已彙整三家 AI 檢查結果：1 張決定卡與 1 張測試環境部署票等你拍板。",
            "lines": ["ops-core"],
            "test": False,
        },
        {
            "id": "s-lead02",
            "name": "後端重構組長",
            "provider": "claude",
            "model": "claude-sonnet-4-6",
            "effort": "high",
            "state": "working",
            "createdAt": now - 7200,
            "lastAt": now - 25,
            "lastText": "正在收斂快取單飛鎖與重播測試，並協調 Codex 與 Gemini 兩組分支。",
            "lines": ["api-gateway"],
            "test": False,
        },
        {
            "id": "s-codex03",
            "name": "快取與併發驗證組",
            "provider": "codex",
            "model": "gpt-5.4",
            "effort": "high",
            "state": "working",
            "branch": "shift/cache-audit",
            "createdAt": now - 5400,
            "lastAt": now - 40,
            "lastText": "16 執行緒壓測通過，準備送交獨立審查紀錄。",
            "lines": ["api-gateway"],
            "test": False,
        },
        {
            "id": "s-gem04",
            "name": "前端無障礙組",
            "provider": "gemini",
            "model": "gemini-3.1-pro",
            "effort": "medium",
            "state": "working",
            "branch": "shift/ui-a11y",
            "createdAt": now - 4200,
            "lastAt": now - 55,
            "lastText": "已完成子視窗拉出鍵盤導覽與焦點循環檢查。",
            "lines": ["web-shell"],
            "test": False,
        },
        {
            "id": "s-sec05",
            "name": "金鑰與硬擋稽核組",
            "provider": "codex",
            "model": "gpt-5.4",
            "effort": "high",
            "state": "waiting",
            "createdAt": now - 6800,
            "lastAt": now - 300,
            "lastText": "四層金鑰掃描已通過 1,500 項測試，決定卡 dec-101 等你核准。",
            "lines": ["guard-hooks"],
            "test": False,
        },
    ]

    (state / "bridge" / "engine" / "shifts.json").write_text(json.dumps(shifts, ensure_ascii=False, indent=2), encoding="utf-8")
    (home / "engine" / "shifts.json").write_text(json.dumps(shifts, ensure_ascii=False, indent=2), encoding="utf-8")
    (state / "bridge" / "engine" / "leads.json").write_text(
        json.dumps({"leads": {"s-lead02": {"until": now + 86400, "members": ["s-codex03", "s-gem04"]}}}, ensure_ascii=False),
        encoding="utf-8",
    )

    worklines = {
        "updatedAt": fmt_hm(now - 60),
        "today": {
            "text": "今日重點：API 快取重構壓測已過，1 張金鑰掃描決定卡與 1 張測試環境部署票等你核准。",
            "by": "架構班",
            "at": fmt_hm(now - 120),
        },
        "lines": [
            {
                "id": "api-gateway",
                "name": "API 閘道與單飛快取重構",
                "status": "running",
                "owner": "後端重構組長",
                "goal": "消除高併發快取擊穿，所有讀寫經 SQLite WAL 單一寫入佇列",
                "next": "Codex 組壓測通過後由架構班合回主線",
                "updatedAt": fmt_hm(now - 45),
                "reports": [
                    {
                        "at": fmt_hm(now - 180),
                        "by": "快取與併發驗證組",
                        "done": "完成單飛鎖與 48 項離線重播測試，p99 延遲下降 68%",
                        "evidence": "docs/ops/attachments/cache-benchmark.png · docs/handoffs/summary-api-gateway.md",
                        "waiting": "無",
                        "next": "送交組長覆核 diff 後合回",
                        "risk": "無",
                        "links": ["docs/ops/attachments/cache-benchmark.png"],
                    }
                ],
            },
            {
                "id": "guard-hooks",
                "name": "三家 AI 共用硬擋與四層金鑰掃描",
                "status": "waiting_owner",
                "owner": "金鑰與硬擋稽核組",
                "goal": "Claude / Codex / Gemini 共用 PreToolUse 硬擋與提交前 base64 金鑰掃描",
                "next": "等你回覆決定卡 dec-101 後啟用預設檢查",
                "updatedAt": fmt_hm(now - 300),
                "reports": [
                    {
                        "at": fmt_hm(now - 300),
                        "by": "金鑰與硬擋稽核組",
                        "done": "補齊 3 種位移 base64 子字串與 11 種憑證格式掃描，1,500 項測試全過",
                        "evidence": "docs/ops/attachments/guard-matrix.png · docs/ops/attachments/guard-benchmark.html",
                        "waiting": "等你決定 dec-101",
                        "next": "核准後寫入共用 pre-commit 規則",
                        "risk": "大型二進位檔已設大小上限避免拖慢提交",
                        "links": ["docs/ops/attachments/guard-matrix.png"],
                    }
                ],
            },
            {
                "id": "web-shell",
                "name": "原生桌面殼與多螢幕視窗拉出",
                "status": "running",
                "owner": "前端無障礙組",
                "goal": "WebView2 單一實例桌面視窗、系統匣狀態燈號與任意面板獨立拉出",
                "next": "完成鍵盤導覽回歸檢查",
                "updatedAt": fmt_hm(now - 120),
                "reports": [
                    {
                        "at": fmt_hm(now - 420),
                        "by": "前端無障礙組",
                        "done": "補齊班對話框與三家會診視窗拉出、貼回主視窗狀態同步",
                        "evidence": "desktop/app_shell.py:56-67",
                        "waiting": "無",
                        "next": "跑完無障礙焦點測試",
                        "risk": "無",
                    }
                ],
            },
            {
                "id": "passkey-auth",
                "name": "手機 Face ID 核准票與成品雜湊鎖定",
                "status": "parked",
                "owner": "架構班",
                "goal": "WebAuthn ES256 生物辨識簽章綁定部署目標與檔案 SHA-256，異動 1 byte 即中止",
                "next": "穩定運作中，僅剩測試環境 OAuth 憑證例行續期",
                "updatedAt": fmt_hm(now - 900),
                "reports": [
                    {
                        "at": fmt_hm(now - 900),
                        "by": "架構班",
                        "done": "驗證核准後竄改 1 byte 自動拒絕執行與單次領票鎖定",
                        "evidence": "governance/deploy_ticket.py:85-132",
                        "waiting": "等你完成 todo-103 測試後台續期",
                        "next": "續期後自動恢復每小時巡檢",
                        "risk": "無",
                    }
                ],
            },
        ],
        "decisions": [
            {
                "id": "dec-101",
                "line": "guard-hooks",
                "status": "open",
                "question": "四層提交前金鑰掃描（含 base64 位移與雜湊比對）已過 1,500 項測試，要設為所有分支預設攔截嗎？",
                "options": ["照建議設為預設攔截", "先只記警告一週", "維持現有規則"],
                "recommend": "照建議設為預設攔截",
                "why": "花費 $0；可擋下圖片 data URI 內嵌金鑰；實測誤報 0 件",
                "askedAt": fmt_hm(now - 600),
                "by": "金鑰與硬擋稽核組",
                "level": "normal",
                "tier": 2,
                "origin": "change_rule:pre-commit-secret-scan-v4",
                "attachments": [{"name": "四層金鑰掃描利害表.html", "path": "docs/ops/attachments/guard-benchmark.html"}],
            },
            {
                "id": "todo-103",
                "line": "passkey-auth",
                "kind": "todo",
                "status": "open",
                "question": "測試環境 OAuth 憑證將於 48 小時後到期，請在開發者後台按一次續期",
                "where": "Zero Trust 測試環境後台（已預先整理步驟）",
                "steps": ["打開測試環境憑證設定頁", "按「Rotate Test Secret」即可完成"],
                "stepRun": [False, False],
                "askedAt": fmt_hm(now - 1500),
                "by": "架構班",
                "level": "normal",
                "tier": 1,
            },
        ],
    }
    (ws / "docs" / "ops" / "worklines.json").write_text(json.dumps(worklines, ensure_ascii=False, indent=2), encoding="utf-8")

    measured = {
        "at": fmt_hm(now - 30),
        "schema": "progress-events-v2",
        "source": "progress-events-v2",
        "lines": [
            {
                "id": "guard-hooks",
                "state": "waiting_owner",
                "openCards": 1,
                "pendingTickets": 0,
                "commit7d": 14,
                "lastActivityAt": int(now - 300),
                "cards": [{"id": "dec-101", "question": worklines["decisions"][0]["question"]}],
                "shifts": [{"id": "s-sec05", "name": "金鑰與硬擋稽核組", "state": "waiting", "lastActiveAt": int(now - 300)}],
                "commits": [
                    {"sha": "9f84c2e1b0", "subject": "feat(guards): add 3-offset base64 fragment & 11-token scanner", "at": int(now - 400)},
                    {"sha": "4d71a08c3e", "subject": "test(guards): add 96 offline replay vectors for PreToolUse", "at": int(now - 1800)},
                ],
            },
            {
                "id": "api-gateway",
                "state": "pushing",
                "openCards": 0,
                "pendingTickets": 1,
                "commit7d": 22,
                "lastActivityAt": int(now - 25),
                "cards": [],
                "shifts": [
                    {"id": "s-lead02", "name": "後端重構組長", "state": "working", "lastActiveAt": int(now - 25)},
                    {"id": "s-codex03", "name": "快取與併發驗證組", "state": "working", "lastActiveAt": int(now - 40)},
                ],
                "commits": [
                    {"sha": "7c31e9a4f2", "subject": "perf(cache): coalesce concurrent misses via SQLite WAL queue", "at": int(now - 180)},
                    {"sha": "2a19b6d0e5", "subject": "test(cache): deterministic 16-worker race replay suite", "at": int(now - 950)},
                ],
            },
            {
                "id": "web-shell",
                "state": "pushing",
                "openCards": 0,
                "pendingTickets": 0,
                "commit7d": 11,
                "lastActivityAt": int(now - 55),
                "cards": [],
                "shifts": [{"id": "s-gem04", "name": "前端無障礙組", "state": "working", "lastActiveAt": int(now - 55)}],
                "commits": [
                    {"sha": "6b20f4c8a1", "subject": "feat(desktop): synchronize tear-off panel dock-back state", "at": int(now - 420)},
                ],
            },
            {
                "id": "passkey-auth",
                "state": "waiting_owner",
                "openCards": 1,
                "pendingTickets": 0,
                "commit7d": 8,
                "lastActivityAt": int(now - 900),
                "cards": [{"id": "todo-103", "question": worklines["decisions"][1]["question"]}],
                "shifts": [{"id": "s-arch01", "name": "架構班", "state": "waiting", "lastActiveAt": int(now - 90)}],
                "commits": [
                    {"sha": "1e95d7a3c4", "subject": "sec(passkey): enforce UP+UV flags and artifact SHA-256 re-check", "at": int(now - 3600)},
                ],
            },
        ],
    }
    (ws / "docs" / "ops" / "progress-measured.json").write_text(json.dumps(measured, ensure_ascii=False, indent=2), encoding="utf-8")

    project_map = {
        "updatedAt": fmt_hm(now - 30),
        "projects": [
            {
                "id": "core-platform",
                "name": "多 AI 調度與安全治理核心",
                "status": "running",
                "summary": "跨 Claude / Codex / Gemini 統一調度、硬擋防火牆與生物辨識部署票",
                "branches": [
                    {"id": "br-api", "worklineId": "api-gateway", "name": "API 單飛快取", "status": "running"},
                    {"id": "br-guard", "worklineId": "guard-hooks", "name": "硬擋與金鑰掃描", "status": "blocked"},
                    {"id": "br-shell", "worklineId": "web-shell", "name": "桌面殼與子視窗", "status": "running"},
                    {"id": "br-auth", "worklineId": "passkey-auth", "name": "Face ID 部署票", "status": "parked"},
                ],
            }
        ],
    }
    (ws / "docs" / "ops" / "project-map.json").write_text(json.dumps(project_map, ensure_ascii=False, indent=2), encoding="utf-8")

    (state / "bridge" / "engine" / "budget-ledger.json").write_text(
        json.dumps(
            {
                "entries": [
                    {"at": now - 300, "line": "api-gateway", "sid": "s-lead02", "usd": 2.85, "tokens": 184000, "hours": 1.4},
                    {"at": now - 240, "line": "api-gateway", "sid": "s-codex03", "usd": 1.40, "tokens": 126000, "hours": 0.9},
                    {"at": now - 500, "line": "guard-hooks", "sid": "s-sec05", "usd": 1.15, "tokens": 94000, "hours": 0.8},
                    {"at": now - 360, "line": "web-shell", "sid": "s-gem04", "usd": 0.85, "tokens": 78000, "hours": 0.7},
                    {"at": now - 800, "line": "passkey-auth", "sid": "s-arch01", "usd": 0.55, "tokens": 42000, "hours": 0.4},
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    # Main chat & fresh deliverable reports
    chat_main = {
        "id": "main",
        "messages": [
            {
                "id": "m-1",
                "who": "user",
                "text": "請同時派三家 AI 把 API 快取競爭修好、補齊提交前金鑰掃描測試；過程不用回報，需要我拍板或部署再開卡。",
                "at": int(now - 3900),
            },
            {
                "id": "m-2",
                "who": "ai",
                "text": (
                    "已分派 4 個工作組並行處理（目錄重疊已自動隔離至獨立 git worktree）：\n"
                    "1. **後端重構組長（Claude Sonnet）** + **快取與併發驗證組（Codex）**：負責單飛快取與 16 執行緒重播壓測。\n"
                    "2. **金鑰與硬擋稽核組（Codex）**：負責四層金鑰掃描與 1,500 項離線測試。\n"
                    "3. **前端無障礙組（Gemini）**：負責多螢幕拉出視窗導覽檢查。\n\n"
                    "目前有 **1 張決定卡（dec-101）**、**1 張測試環境部署票（tkt-deploy-089）** 與 **2 件新成品圖卡** 在上方等你審閱。"
                ),
                "at": int(now - 240),
            },
        ],
    }
    (home / "chat" / "main.json").write_text(json.dumps(chat_main, ensure_ascii=False, indent=2), encoding="utf-8")

    main_reports = [
        {
            "id": "rep-cache-01",
            "shiftId": "s-codex03",
            "shiftName": "快取與併發驗證組",
            "node": "deliver",
            "project": "ops",
            "at": now - 180,
            "updated": now - 180,
            "text": "交件\n完成 API 單飛快取重構與 16 執行緒壓測，p99 延遲下降 68%。\n成果：docs/ops/attachments/cache-benchmark.png",
            "links": [{"label": "cache-benchmark.png", "target": "docs/ops/attachments/cache-benchmark.png"}],
        },
        {
            "id": "rep-guard-02",
            "shiftId": "s-sec05",
            "shiftName": "金鑰與硬擋稽核組",
            "node": "deliver",
            "project": "ops",
            "at": now - 140,
            "updated": now - 140,
            "text": "交件\n三家 AI 硬擋與四層金鑰掃描驗證矩陣（1,500 項測試全數通過、誤報 0 件）。\n成果：docs/ops/attachments/guard-matrix.png",
            "links": [{"label": "guard-matrix.png", "target": "docs/ops/attachments/guard-matrix.png"}],
        },
    ]
    (home / "engine" / "main-reports.json").write_text(json.dumps(main_reports, ensure_ascii=False, indent=2), encoding="utf-8")

    results_log = [
        {
            "at": now - 180,
            "by": "快取與併發驗證組",
            "project": "API 閘道",
            "result": "單飛快取 p99 延遲壓測對照圖（下降 68%）",
            "process": False,
            "files": ["docs/ops/attachments/cache-benchmark.png"],
            "deliver": ["docs/ops/attachments/cache-benchmark.png"],
        },
        {
            "at": now - 140,
            "by": "金鑰與硬擋稽核組",
            "project": "安全護欄",
            "result": "PreToolUse 硬擋與四層金鑰掃描覆蓋矩陣",
            "process": False,
            "files": ["docs/ops/attachments/guard-matrix.png"],
            "deliver": ["docs/ops/attachments/guard-matrix.png"],
        },
    ]
    (ws / "docs" / "projects" / "results-log.json").write_text(json.dumps(results_log, ensure_ascii=False, indent=2), encoding="utf-8")

    # Dashboard & quota telemetry fixtures
    ops_push = {
        "at": fmt_iso(now - 20),
        "fast": {
            "cpu": 18,
            "cores": 16,
            "memFreeGB": 35.8,
            "memTotalGB": 64.0,
            "uptimeH": 142,
            "disks": {
                "C": {"freeGB": 412, "totalGB": 931},
                "D": {"freeGB": 1280, "totalGB": 1863},
            },
            "ports": [
                {"label": "本機橋接 (Bridge HTTP)", "port": 4310, "up": True},
                {"label": "多 AI 調度引擎 (Shift Engine)", "port": 4320, "up": True},
                {"label": "前端預覽伺服器 (Preview)", "port": 4175, "up": True},
            ],
            "top": [
                {"name": "WebView2 (桌面殼視窗)", "mb": 340, "cores": 0.4},
                {"name": "python (多 AI 調度引擎)", "mb": 215, "cores": 0.3},
                {"name": "codex-cli (快取驗證組)", "mb": 190, "cores": 0.8},
            ],
            "locks": [
                {"label": "後端重構組長 → src/cache/", "files": 4, "mins": 12},
                {"label": "前端無障礙組 → ui/tearoff/", "files": 2, "mins": 9},
            ],
            "sites": [
                {"name": "行動端簽核中控台 (ops.example.com)", "url": "https://ops.example.com", "probe": True},
            ],
            "context": [
                {"name": "架構班", "pct": 24, "at": int(now - 90)},
                {"name": "後端重構組長", "pct": 38, "at": int(now - 25)},
                {"name": "快取與併發驗證組", "pct": 31, "at": int(now - 40)},
                {"name": "前端無障礙組", "pct": 19, "at": int(now - 55)},
                {"name": "金鑰與硬擋稽核組", "pct": 27, "at": int(now - 300)},
            ],
        },
    }
    (state / "ops-push-last.json").write_text(json.dumps(ops_push, ensure_ascii=False, indent=2), encoding="utf-8")

    usage_doc = {
        "fiveHourPct": 42,
        "fiveHourResetAt": fmt_iso(now + 9200),
        "fiveSource": "rate_limit",
        "weekPct": 31,
        "weekResetAt": fmt_iso(now + 4 * 86400),
        "weekSource": "rate_limit",
        "weekEstimate": False,
        "updatedAt": fmt_iso(now - 30),
        "by": "engine",
        "source": "engine",
    }
    (ws / "docs" / "ops" / "account-usage.json").write_text(json.dumps(usage_doc, ensure_ascii=False, indent=2), encoding="utf-8")
    (state / "bridge" / "account-usage-engine.json").write_text(json.dumps(usage_doc, ensure_ascii=False, indent=2), encoding="utf-8")

    (ws / "docs" / "ops" / "api-credit-config.json").write_text(
        json.dumps(
            {
                "creditPerPeriodUSD": 50,
                "currentPeriod": {
                    "start": (now_dt - dt.timedelta(days=10)).strftime("%Y-%m-%d"),
                    "end": (now_dt + dt.timedelta(days=20)).strftime("%Y-%m-%d"),
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (ws / "docs" / "ops" / "api-credit-ledger.csv").write_text(
        "time,usd,note\n"
        f"{now_dt.strftime('%Y-%m-%d')}T09:15:00,6.40,batch-eval\n"
        f"{now_dt.strftime('%Y-%m-%d')}T11:30:00,7.80,multi-agent-audit\n",
        encoding="utf-8",
    )
    (ws / "docs" / "ops" / "sweep.json").write_text(
        json.dumps({"at": fmt_hm(now - 300), "hits": []}, ensure_ascii=False),
        encoding="utf-8",
    )

    # Codex & Gemini statusbar quota fixtures
    codex_event = {
        "timestamp": fmt_iso(now - 45),
        "type": "event_msg",
        "payload": {
            "type": "token_count",
            "rate_limits": {
                "limit_id": "codex",
                "primary": {"used_percent": 28, "resets_at": int(now + 10800), "window_minutes": 300},
                "secondary": {"used_percent": 22, "resets_at": int(now + 5 * 86400), "window_minutes": 10080},
            },
        },
    }
    (codex_home / "sessions" / "sample.jsonl").write_text(json.dumps(codex_event) + "\n", encoding="utf-8")

    (state / "bridge" / "gemini-quota.json").write_text(
        json.dumps(
            {
                "at": now - 30,
                "parsed": {
                    "status": "ok",
                    "level": "ok",
                    "display": "5h 剩 88%(17:00) · 週 剩 82% · Argon 剩 75%",
                    "tip": "Gemini 配額正常",
                    "five": {"pct": 88, "resetTw": "17:00", "resetTs": now + 12600},
                    "week": {"pct": 82, "resetTw": "11/24 08:00", "resetTs": now + 5 * 86400},
                    "argon": {"pct": 75, "resetTw": "11/24 08:00", "resetTs": now + 5 * 86400},
                    "claudeGptFive": {"pct": None, "resetTw": "", "resetTs": None},
                    "claudeGptWeek": {"pct": None, "resetTw": "", "resetTs": None},
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    day_tag = now_dt.strftime("%Y%m%d")
    ev_lines = [
        json.dumps({"boot": "b1", "seq": 1, "kind": "rate_limit", "window": "seven_day", "utilization": 0.31, "resetsAt": now + 4 * 86400, "at": now - 60}),
        json.dumps({"boot": "b1", "seq": 2, "kind": "turn_end", "shift": "s-gem04", "provider": "gemini", "ok": True, "at": now - 55, "usage": {"inputTokens": 28400, "outputTokens": 3600}}),
    ]
    (state / "bridge" / "engine" / f"events-{day_tag}.jsonl").write_text("\n".join(ev_lines) + "\n", encoding="utf-8")

    # Multi-AI 3-Seat Consultation fixture (`#view-disc` / `wf_tearoff('disc')`)
    panel_disc = {
        "id": "panel-cache-isolation",
        "title": "多代理並行寫檔隔離策略：Git Worktree 自動分流 vs 單一工作樹檔案鎖",
        "line": "api-gateway",
        "mode": "panel",
        "status": "ready",
        "createdAt": int(now - 2400),
        "updatedAt": int(now - 180),
        "costUsd": 0.46,
        "maxCostUsd": 1.50,
        "synthesis": {
            "consensus": "三席一致認同：兩個以上改檔班只要目標資料夾重疊，引擎必須在開班當下強制派發獨立 git worktree，不能只靠提示詞約束。",
            "disagreement": "Codex 席主張所有班一律強制 worktree；Gemini 席指出唯讀調研班共用主工作樹可省去磁碟索引開銷。",
            "recommendation": "採混合制：唯讀班繼承主工作樹；改檔班偵測到目錄重疊自動切換獨立 worktree，收工經獨立審查 PASS 後由架構班單點合回。",
            "decisionPoint": "是否將敏感目錄（guards/、governance/）納入雙重獨立審查門檻？",
        },
        "rounds": [
            {
                "n": 1,
                "seats": {
                    "claude": {
                        "status": "done",
                        "costUsd": 0.19,
                        "durationS": 24,
                        "text": "【架構與狀態機視角】\n單一工作樹下「後存檔覆蓋先存檔」是無聲發生的。建議在 worktree_guard 攔截重疊目錄，並搭配 SQLite WAL 單一寫入帳本，確保工作線狀態檔永遠不從分支直接合回。",
                    },
                    "codex": {
                        "status": "done",
                        "costUsd": 0.15,
                        "durationS": 19,
                        "text": "【邊界條件與併發驗證】\n實測兩班同時執行 git add 時會互相帶走暫存區索引。強制 git commit -- <明確路徑> 加上敏感路徑自動提升為雙人獨立稽核，可完全消除交叉污染。",
                    },
                    "gemini": {
                        "status": "done",
                        "costUsd": 0.12,
                        "durationS": 16,
                        "text": "【開發體驗與資源開銷】\n大型專案建立完整副本較慢，建議採用 git worktree 共用底層物件庫（零額外複製），唯讀搜尋班維持零開銷，兼顧安全與啟動速度。",
                    },
                },
            },
            {
                "n": 2,
                "seats": {
                    "claude": {
                        "status": "done",
                        "costUsd": 0.18,
                        "durationS": 21,
                        "text": "採納 Codex 的索引隔離分析與 Gemini 的唯讀班豁免條件，收斂為「改檔重疊自動開 worktree + 明確路徑提交 + 敏感路徑強制獨立審查」。",
                    },
                    "codex": {
                        "status": "done",
                        "costUsd": 0.14,
                        "durationS": 17,
                        "text": "同意唯讀班豁免，但必須搭配 PreToolUse 硬擋確保唯讀班無法繞過沙箱寫檔；已補齊對應單元測試。",
                    },
                    "gemini": {
                        "status": "done",
                        "costUsd": 0.11,
                        "durationS": 14,
                        "text": "附議！另外建議桌面殼「變更」頁直接列出每個 worktree 尚未合回主線的 commit 數，讓非技術管理者一眼看清。",
                    },
                },
            },
        ],
    }
    (ws / "docs" / "ops" / "discussions" / "panel-cache-isolation.json").write_text(
        json.dumps(panel_disc, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    tickets = [
        {
            "id": "tkt-deploy-089",
            "status": "pending",
            "statusText": "等你核准",
            "target": "staging-worker",
            "kind": "deploy",
            "targetName": "測試環境 Worker",
            "title": "部署測試環境 Edge Worker v0.4.2（綁定成品雜湊 SHA-256: 9f84c2e1b0）",
            "by": "架構班",
            "commit": "9f84c2e1b0",
            "at": "今天 12:40",
            "html": "",
            "links": [],
            "passHtml": True,
            "url": "https://ops.example.com/#ticket-tkt-deploy-089",
        }
    ]

    # Live shift event stream for `s-lead02` (`後端重構組長`) rendered by `egShifts()` + `loadShifts()` + `egRender()`
    sid = "s-lead02"
    raw_events: list[dict] = [
        {"shift": sid, "kind": "state", "state": "working", "at": now - 900},
        {
            "shift": sid,
            "kind": "user",
            "text": "請收斂 API 閘道的快取單飛鎖，跑完 16 執行緒壓測，確認沒問題就準備測試環境部署票。",
            "at": now - 890,
        },
        {
            "shift": sid,
            "kind": "say",
            "text": "先檢查現有快取讀寫路徑與併發測試基準，並確認工作區目錄鎖定狀態。",
            "at": now - 875,
        },
    ]
    collapsed_tools = [
        ("Read: /workspace/demo-project/src/cache/singleflight.py", True, "已讀取 184 行"),
        ("Read: /workspace/demo-project/tests/test_cache_race.py", True, "已讀取 142 行"),
        ("Bash: pytest -q tests/test_cache_race.py", False, "FAILED test_stampede_16_workers - lock timeout after 50ms"),
        ("Edit: /workspace/demo-project/src/cache/singleflight.py", True, "已更新 waiter 佇列喚醒順序與超時釋放"),
        ("Bash: pytest -q tests/test_cache_race.py", True, "48 passed in 1.12s"),
        ("Bash: python -I -X utf8 scripts/bench_cache.py --workers 16", True, "p99: 92ms -> 29ms (-68.4%)"),
        ("Write: /workspace/demo-project/docs/ops/attachments/cache-benchmark.png", True, "已輸出壓測圖卡"),
        ("Bash: git add -- src/cache/singleflight.py tests/test_cache_race.py", True, "ok"),
        ("Bash: git commit -m 'perf(cache): singleflight WAL queue' -- src/cache/singleflight.py tests/test_cache_race.py", True, "[shift/cache-lead 7c31e9a] 2 files changed"),
    ]
    for idx, (cmd_txt, ok_flag, res_txt) in enumerate(collapsed_tools, 1):
        tid = f"tu-a{idx}"
        raw_events.append({"shift": sid, "kind": "tool", "toolUseId": tid, "text": cmd_txt, "at": now - 860 + idx * 8})
        raw_events.append({"shift": sid, "kind": "result", "toolUseId": tid, "ok": ok_flag, "text": res_txt, "at": now - 858 + idx * 8})
    raw_events.append({"shift": sid, "kind": "turn_end", "ok": True, "durationMs": 18400, "firstTokenMs": 620, "at": now - 760})

    raw_events.append(
        {
            "shift": sid,
            "kind": "say",
            "text": "單飛快取與 48 項併發重播測試皆已通過（p99 延遲由 92ms 降至 29ms）。接著嘗試驗證部署流程與建立簽核票：",
            "at": now - 320,
        }
    )
    second_tools = [
        ("Bash: python -I -X utf8 guards/secret_scan.py --files src/cache/singleflight.py", True, "0 hits (clean)"),
        ("Bash: npx wrangler deploy --env staging", False, "PreToolUse 硬擋攔截 (exit 2)：禁止 AI 直接執行部署指令，請改用 deploy_ticket.py 建立核准票"),
        ("Bash: python -I -X utf8 governance/deploy_ticket.py prepare --target staging-worker --commit 9f84c2e1b0", True, "已建立部署票 tkt-deploy-089（等待本機口令或手機 Face ID 核准）"),
    ]
    for idx, (cmd_txt, ok_flag, res_txt) in enumerate(second_tools, 1):
        tid = f"tu-b{idx}"
        raw_events.append({"shift": sid, "kind": "tool", "toolUseId": tid, "text": cmd_txt, "at": now - 300 + idx * 10})
        raw_events.append({"shift": sid, "kind": "result", "toolUseId": tid, "ok": ok_flag, "text": res_txt, "at": now - 296 + idx * 10})
    raw_events.append(
        {
            "shift": sid,
            "kind": "permission",
            "permitId": "perm-demo-01",
            "text": "跨分支合回檢查：允許讀取唯讀基準報表 /workspace/demo-project/docs/ops/progress-measured.json",
            "at": now - 120,
        }
    )
    raw_events.append(
        {
            "shift": sid,
            "kind": "say",
            "text": "直接部署已被 `PreToolUse` 硬擋照規矩攔下，已改走 `tkt-deploy-089` 部署票送交簽核；壓測圖卡同步貼至「等你」面板。",
            "at": now - 60,
        }
    )
    for seq_no, ev in enumerate(raw_events, 1):
        ev["seq"] = seq_no

    engine_usage = {
        "ok": True,
        "pct": 0.42,
        "pctSource": "rate_limit",
        "level": "ok",
        "usedUsd": 6.80,
        "capUsd": 25.0,
        "speedUsdPerHour": 1.95,
        "window": {"end": now + 9200},
        "running": {
            "count": 3,
            "byModel": {"claude-sonnet-4-6": 1, "gpt-5.4": 1, "gemini-3.1-pro": 1},
        },
        "queued": 0,
        "note": "5 小時訂閱窗正常（官方 rate_limit 回報 42%）",
    }

    paths = {
        "ws": ws,
        "state": state,
        "home": home,
        "cab": cab,
        "codex_home": codex_home,
    }
    return paths, shifts, raw_events, {"usage": engine_usage, "tickets": tickets, "now": now}


def run_child_host(desktop_dir: Path, port: int, cdp_port: int) -> int:
    """Run inside the hidden desktop: start real `bridge.web` + `desktop/app.py` WebView2 shell."""
    scratch = Path(tempfile.mkdtemp(prefix="opsconsole-shot-"))
    paths, shifts, raw_events, extra = _populate_fixture_tree(scratch)

    os.environ["OPSCONSOLE_PROFILE"] = "none"
    os.environ["OPS_CONFIG"] = str(paths["ws"] / "ops.config.json")
    os.environ["OPS_PROJECT_ROOT"] = str(paths["ws"])
    os.environ["OPS_STATE_DIR"] = str(paths["state"])
    os.environ["OPS_CABINET_DIR"] = str(paths["cab"])
    os.environ["OPS_OWNER_NAME"] = "Owner"
    os.environ["OPS_TASK_FOLDER"] = "\\OpsConsole\\"
    os.environ["CODEX_HOME"] = str(paths["codex_home"])
    os.environ["CABINET_READ_FILE"] = str(scratch / "cabinet-read.json")
    os.environ["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = f"--remote-debugging-port={cdp_port}"

    (scratch / "cabinet-read.json").write_text(json.dumps({"since": 1, "seen": {}}), encoding="utf-8")

    sys.path.insert(0, str(desktop_dir))
    sys.path.insert(0, str(desktop_dir / "desktop"))

    neutral_html = _build_neutral_ui_page(desktop_dir, scratch / "ui-index.html")

    from bridge import cabinet, config, engine_proxy, pinpolicy, web  # noqa: PLC0415
    from bridge.service import make_ctx  # noqa: PLC0415

    web.UI_PAGE = neutral_html
    web.staleness_mod.cached_check = lambda _k: {"count": 0, "pending": []}
    pinpolicy.status = lambda _w: {
        "state": "ok",
        "policyHash": "8f3c91a2d4e0",
        "hooksCount": 6,
        "hooksChanged": [],
        "pinnedAt": "2026-11-19T09:00:00",
    }

    (paths["home"] / "bridge.config.json").write_text(
        json.dumps(
            {
                "workspace": {"root": str(paths["ws"])},
                "legacy": {"home": str(paths["state"])},
                "port": port,
                "enginePort": port + 1,
                "secretsDir": str(scratch / "secrets"),
                "cabinetDir": str(paths["cab"]),
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    cfg = config.load(None, str(paths["home"]))

    def _fake_engine_call(_cfg, method: str, path: str, query=None, body=None):
        if method == "GET":
            if path == "/shifts":
                return 200, shifts
            if path == "/usage":
                return 200, extra["usage"]
            if path == "/events":
                q = query or {}
                since_vals = q.get("since") or ["0"]
                try:
                    since = int(since_vals[0] if isinstance(since_vals, list) else since_vals)
                except ValueError:
                    since = 0
                if since >= len(raw_events):
                    time.sleep(0.4)
                    return 200, {"boot": "showcase-boot-1", "seq": len(raw_events), "events": []}
                return 200, {
                    "boot": "showcase-boot-1",
                    "seq": len(raw_events),
                    "events": [e for e in raw_events if int(e.get("seq", 0)) > since],
                }
            return 200, []
        return 200, {"ok": True}

    engine_proxy.call = _fake_engine_call

    rd = web._readers()
    if rd is not None:
        rd.pending_tickets = lambda _root, force=False, ttl=120: list(extra["tickets"])
    tc_mod = sys.modules.get("workflow_ui_taskcenter")
    if tc_mod is not None:
        tc_mod.engine_health = lambda _home: {"ok": True, "usage": extra["usage"]}
        tc_mod.schedules = lambda: [
            {"name": "進度巡檢", "state": "Ready", "result": 0, "lastRun": int(extra["now"] - 600)},
            {"name": "一鍵執行", "state": "Ready", "result": 0, "lastRun": int(extra["now"] - 60)},
            {"name": "每日備份", "state": "Ready", "result": 0, "lastRun": int(extra["now"] - 3600)},
        ]
        tc_mod.unlanded = lambda _root, branch: 3 if branch == "shift/cache-audit" else (2 if branch == "shift/ui-a11y" else 0)

    os.startfile = cabinet.os.startfile = lambda _p: None

    class _OnlineSupervisor:
        @staticmethod
        def snapshot() -> dict:
            return {
                "link": {"state": "online"},
                "architectOwner": {"owner": "sdk"},
                "waiters": {"architect": {"ok": True, "state": "waiting"}},
            }

    ctx = make_ctx(cfg)
    server = web.serve(cfg, ctx, _OnlineSupervisor())
    threading.Thread(target=server.serve_forever, daemon=True).start()

    import webbrowser  # noqa: PLC0415

    webbrowser.open = lambda *_a, **_k: True
    webbrowser.open_new_tab = lambda *_a, **_k: True

    import app as desk  # noqa: PLC0415
    import webview  # noqa: PLC0415

    sub_windows: list = []
    api = desk.FrameApi(port=port, is_sub=False, sub_windows=sub_windows)
    api._custom = True
    win = webview.create_window(
        desk.TITLE,
        f"http://127.0.0.1:{port}/?app=1",
        width=1440,
        height=900,
        min_size=(900, 600),
        text_select=True,
        js_api=api,
    )
    api._win = win
    webview.start(gui="edgechromium", private_mode=True)
    return 0


def _assert_deidentified_dom(page, label: str) -> None:
    visible_text = page.evaluate("() => document.body ? document.body.innerText : ''")
    m = _PRIVATE_CHECK_RE.search(visible_text or "")
    if m:
        raise RuntimeError(f"Privacy check failed on {label}: found forbidden token {m.group(0)!r} in rendered DOM")


def capture_all(desktop_dir: Path, out_dir: Path) -> list[Path]:
    """Spawn `--child-host` on a hidden Windows desktop and capture 5 genuine screenshots via CDP."""
    import win32api  # noqa: PLC0415
    import win32con  # noqa: PLC0415
    import win32process  # noqa: PLC0415
    import win32service  # noqa: PLC0415
    from playwright.sync_api import sync_playwright  # noqa: PLC0415

    if not (desktop_dir / "desktop" / "app.py").is_file():
        raise FileNotFoundError(f"workflow-desktop not found at {desktop_dir}")

    out_dir.mkdir(parents=True, exist_ok=True)
    port, cdp_port = _free_port(), _free_port()
    child_log = Path(tempfile.gettempdir()) / f"opsconsole-e2e-{port}.log"
    child_log.write_text("", encoding="utf-8")

    hdesk = win32service.CreateDesktop(HIDDEN_DESKTOP_NAME, 0, win32con.GENERIC_ALL, None)
    si = win32process.STARTUPINFO()
    si.lpDesktop = _desktop_path(HIDDEN_DESKTOP_NAME)

    cmd = (
        f'"{sys.executable}" -I -X utf8 "{Path(__file__).resolve()}" '
        f'--child-host --desktop-app-dir "{desktop_dir}" --port {port} --cdp {cdp_port} --child-log "{child_log}"'
    )
    hp, ht, _pid, _tid = win32process.CreateProcess(
        None,
        cmd,
        None,
        None,
        False,
        win32con.CREATE_NO_WINDOW,
        None,
        str(SHOWCASE_ROOT),
        si,
    )

    saved: list[Path] = []
    try:
        for _ in range(60):
            try:
                socket.create_connection(("127.0.0.1", cdp_port), 1).close()
                break
            except OSError:
                code = win32process.GetExitCodeProcess(hp)
                if code != win32con.STILL_ACTIVE:
                    detail = child_log.read_text(encoding="utf-8", errors="replace") if child_log.is_file() else ""
                    raise RuntimeError(f"Child host exited early (code={code}):\n{detail}")
                time.sleep(1)
        else:
            detail = child_log.read_text(encoding="utf-8", errors="replace") if child_log.is_file() else ""
            raise RuntimeError(f"Off-screen WebView2 shell did not open CDP port in time:\n{detail}")

        with sync_playwright() as p:
            browser = p.chromium.connect_over_cdp(f"http://127.0.0.1:{cdp_port}")
            pg = None
            for _ in range(90):
                pg = next((x for x in browser.contexts[0].pages if f":{port}/" in x.url and "panel=" not in x.url), None)
                if pg is not None:
                    break
                time.sleep(0.5)
            if pg is None:
                raise RuntimeError("Main WebView2 page not found")

            pg.set_default_timeout(12000)
            pg.wait_for_load_state("load")
            pg.set_viewport_size({"width": 1440, "height": 900})
            pg.wait_for_timeout(5500)

            # Dismiss initial PIN prompt ("稍後") if shown, exactly like real desktop_e2e tests.
            if pg.evaluate("() => { const u = document.getElementById('unlock'); return !!(u && !u.hidden); }"):
                pg.click("#unlocklater")
                pg.wait_for_timeout(800)

            # Ensure custom desktop titlebar (`body.wfframe` + `#wftitle`) is visible as in native desktop frame.
            pg.evaluate(
                "() => { document.body.classList.add('wfframe'); "
                "const w = document.getElementById('wftitle'); if (w) w.hidden = false; }"
            )
            pg.wait_for_timeout(600)

            # ── Screenshot 2: "Needs Your Action" Governance Inbox & Deploy Tickets (`#view-work`) ──
            pg.evaluate("() => showView('work')")
            pg.wait_for_timeout(1800)
            # Expand the Decision Card (`決定`) row in `#fresh-reports` so options & stakes attachment are visible.
            pg.evaluate(
                "() => { const rows = [...document.querySelectorAll('#fresh-reports details.fy-row')]; "
                "rows.forEach(d => { d.open = d.classList.contains('fy-decision') || d.classList.contains('fy-deploy'); }); }"
            )
            pg.wait_for_timeout(600)
            _assert_deidentified_dom(pg, "02-action-inbox-tickets")
            p2 = out_dir / "02-action-inbox-tickets.png"
            pg.screenshot(path=str(p2))
            saved.append(p2)

            # Collapse `#fresh-reports` rows back to compact 1-line summary for the other views.
            pg.evaluate("() => document.querySelectorAll('#fresh-reports details.fy-row').forEach(d => { d.open = false; })")
            pg.wait_for_timeout(300)

            # ── Screenshot 1: Multi-Agent Shift Stream (`#view-shifts`: Claude + Codex + Gemini) ──
            pg.evaluate("() => { EG.sel = 's-lead02'; showView('shifts'); }")
            pg.wait_for_timeout(2500)
            # Expand the second `做了 N 步` tool group while keeping the first collapsed (9 steps) to show both states!
            grp_count = pg.locator("#egmsgs details.toolgrp > summary").count()
            if grp_count >= 2:
                pg.locator("#egmsgs details.toolgrp > summary").nth(1).click()
                pg.wait_for_timeout(500)
            pg.evaluate("() => { const m = document.getElementById('egmsgs'); if (m) m.scrollTop = m.scrollHeight; }")
            pg.wait_for_timeout(500)
            _assert_deidentified_dom(pg, "01-multi-agent-shifts")
            p1 = out_dir / "01-multi-agent-shifts.png"
            pg.screenshot(path=str(p1))
            saved.append(p1)

            # ── Screenshot 3: Measured Worklines & Cost/Commit Progress (`#view-prog`) ──
            pg.evaluate("() => showView('prog')")
            pg.wait_for_timeout(2000)
            # Switch to "按工作線檢視" (`data-prog-mode="lines"`) if toolbar button is present.
            if pg.locator('[data-prog-mode="lines"]').count() > 0:
                pg.locator('[data-prog-mode="lines"]').first.click()
                pg.wait_for_timeout(800)
            _assert_deidentified_dom(pg, "03-quota-and-worklines")
            p3 = out_dir / "03-quota-and-worklines.png"
            pg.screenshot(path=str(p3))
            saved.append(p3)

            # ── Screenshot 5: Quota Pacing & System Health Dashboard (`#view-dash`) ──
            pg.evaluate("() => showView('dash')")
            pg.wait_for_timeout(2000)
            _assert_deidentified_dom(pg, "05-quota-dashboard")
            p5 = out_dir / "05-quota-dashboard.png"
            pg.screenshot(path=str(p5))
            saved.append(p5)

            # ── Screenshot 4: Genuine Detached Tear-Off Window (`wf_tearoff('disc')` -> Multi-AI 3-Seat Consultation) ──
            has_tearoff = pg.evaluate("() => !!(window.pywebview && window.pywebview.api && window.pywebview.api.wf_tearoff)")
            if has_tearoff:
                pg.evaluate("() => window.pywebview.api.wf_tearoff('disc', 180, 100)")
                pg.wait_for_timeout(4500)
            sub_pages = [x for x in browser.contexts[0].pages if "panel=disc" in x.url]
            if sub_pages:
                sub = sub_pages[0]
                sub.wait_for_load_state("load")
                sub.set_viewport_size({"width": 1360, "height": 860})
                sub.wait_for_timeout(2500)
                if sub.evaluate("() => { const u = document.getElementById('unlock'); return !!(u && !u.hidden); }"):
                    sub.click("#unlocklater")
                    sub.wait_for_timeout(600)
                sub.evaluate(
                    "() => { document.body.classList.add('wfframe'); "
                    "const w = document.getElementById('wftitle'); if (w) w.hidden = false; "
                    "const db = document.getElementById('wfdockback'); if (db) db.style.display = 'inline-flex'; }"
                )
                sub.wait_for_timeout(500)
                _assert_deidentified_dom(sub, "04-tearoff-audit-diff")
                p4 = out_dir / "04-tearoff-audit-diff.png"
                sub.screenshot(path=str(p4))
                saved.append(p4)
            else:
                # Fallback in case tear-off window creation is restricted: capture `#view-disc` on main shell
                pg.evaluate("() => showView('disc')")
                pg.wait_for_timeout(2000)
                _assert_deidentified_dom(pg, "04-tearoff-audit-diff")
                p4 = out_dir / "04-tearoff-audit-diff.png"
                pg.screenshot(path=str(p4))
                saved.append(p4)

            browser.close()
    finally:
        try:
            win32process.TerminateProcess(hp, 0)
        except Exception:  # noqa: BLE001
            pass
        for h in (hp, ht):
            try:
                win32api.CloseHandle(h)
            except Exception:  # noqa: BLE001
                pass
        try:
            hdesk.Close()
        except Exception:  # noqa: BLE001
            pass

    return sorted(saved)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--desktop-app-dir", type=Path, default=DEFAULT_DESKTOP_APP_DIR)
    ap.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR)
    ap.add_argument("--child-host", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--port", type=int, default=0, help=argparse.SUPPRESS)
    ap.add_argument("--cdp", type=int, default=0, help=argparse.SUPPRESS)
    ap.add_argument("--child-log", type=Path, default=None, help=argparse.SUPPRESS)
    args = ap.parse_args(argv)

    if args.child_host:
        try:
            return run_child_host(args.desktop_app_dir.resolve(), args.port, args.cdp)
        except Exception:
            if args.child_log is not None:
                import traceback  # noqa: PLC0415

                args.child_log.write_text(traceback.format_exc(), encoding="utf-8")
            raise

    saved = capture_all(args.desktop_app_dir.resolve(), args.out_dir.resolve())
    print(f"[OK] Captured {len(saved)} genuine Traditional Chinese WebView2 screenshots:")
    for p in saved:
        print(f"  - {p.relative_to(SHOWCASE_ROOT).as_posix()} ({p.stat().st_size:,} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
