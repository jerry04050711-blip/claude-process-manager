#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Claude 程序管理：檢視並結束 Claude Desktop 留在背景的閒置 `claude` 程序。

設計重點（安全）：
- 只綁 127.0.0.1（預設埠 5098，可透過 PORT 環境變數或 --port 參數調整）；
  檢查 Host 標頭（防 DNS rebinding）；POST 需 JSON + 自訂標頭。
- 讀環境變數時只用 regex 抽出 CLAUDE_CODE_HOST_SESSION_ID，原始字串立即丟棄，絕不記錄或回傳。
- Session 中繼資料唯讀；只輸出白名單欄位。
- 結束程序只送 SIGTERM（永不 SIGKILL），送出前伺服器端逐筆重新驗證。
- 相容 macOS 系統內建 /usr/bin/python3（3.9+），只用標準函式庫。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
import urllib.parse
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable, Dict, List, Optional, Set, Tuple

APP_VERSION = "1.0.0"
HOST = "127.0.0.1"
DEFAULT_PORT = 5098
REQUIRED_XRW = "claude-proc-manager"
MAX_BODY = 64 * 1024
MAX_TERMINATE_ITEMS = 40
TERM_WAIT_SECONDS = 5.0


def parse_port(raw: object) -> int:
    """將輸入值解析為 1–65535 的合法 TCP 埠號，不合法時拋出 ValueError。"""
    if isinstance(raw, bool):
        raise ValueError("PORT 必須是 1 到 65535 之間的整數")
    if isinstance(raw, int):
        port = raw
    elif isinstance(raw, str):
        text = raw.strip()
        if not text or not re.fullmatch(r"[0-9]+", text):
            raise ValueError("PORT 必須是 1 到 65535 之間的整數")
        port = int(text)
    else:
        raise ValueError("PORT 必須是 1 到 65535 之間的整數")
    if not (1 <= port <= 65535):
        raise ValueError("PORT 必須是 1 到 65535 之間的整數")
    return port


def allowed_hosts_for(port: int) -> Set[str]:
    return {"127.0.0.1:%d" % port, "localhost:%d" % port}


def allowed_origins_for(port: int) -> Set[str]:
    return {"http://127.0.0.1:%d" % port, "http://localhost:%d" % port}


PORT = DEFAULT_PORT
ALLOWED_HOSTS: Set[str] = allowed_hosts_for(PORT)
ALLOWED_ORIGINS: Set[str] = allowed_origins_for(PORT)


def configure_port(port: int) -> int:
    """設定監聽埠號，並同步更新允許的 Host 與 Origin 白名單。"""
    global PORT, ALLOWED_HOSTS, ALLOWED_ORIGINS
    validated = parse_port(port)
    PORT = validated
    ALLOWED_HOSTS = allowed_hosts_for(validated)
    ALLOWED_ORIGINS = allowed_origins_for(validated)
    return validated


def resolve_port(cli_port: Optional[int] = None, env_port: Optional[str] = None) -> int:
    """決定伺服器埠號：優先使用 CLI `--port`，其次為環境變數 `PORT`，最後為預設 5098。"""
    if cli_port is not None:
        return parse_port(cli_port)
    raw = os.environ.get("PORT") if env_port is None else env_port
    if raw is not None and raw.strip() != "":
        return parse_port(raw)
    return DEFAULT_PORT


try:
    if (os.environ.get("PORT") or "").strip():
        configure_port(parse_port(os.environ.get("PORT")))
except ValueError:
    configure_port(DEFAULT_PORT)

APP_DIR = Path(__file__).resolve().parent
STATIC_DIR = (APP_DIR / "static").resolve()
LOG_DIR = APP_DIR / "logs"
ACTIONS_LOG = LOG_DIR / "actions.log"

HOME = Path.home()
CLAUDE_SUPPORT = HOME / "Library" / "Application Support" / "Claude"
DESKTOP_EXE_PREFIX = str(CLAUDE_SUPPORT / "claude-code") + "/"
SESSIONS_DIR = CLAUDE_SUPPORT / "claude-code-sessions"
MAIN_LOG = HOME / "Library" / "Logs" / "Claude" / "main.log"

SESSION_ID_RE = re.compile(r"^local_[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
HOST_SESSION_ENV_RE = re.compile(r"CLAUDE_CODE_HOST_SESSION_ID=(local_[0-9a-f-]{36})")
BUSY_CHILD_RE = re.compile(r"^(zsh|bash|sh|python3?|Python)$")
FLAG_NAME_RE = re.compile(r"^--[A-Za-z0-9][A-Za-z0-9_-]*$")
META_FILE_RE = re.compile(r"^local_[0-9a-f-]{36}\.json$")
# governor 行的防禦性遮蔽（理論上不含秘密，但以防萬一）
REDACT_RE = re.compile(r"(sk-ant-[A-Za-z0-9_\-]+|(?i:(?:token|authorization|bearer|secret|password)\s*[=:]\s*)\S+)")

ACTIVE_CPU = 5.0
ACTIVE_IDLE_MINUTES = 3.0
DEFAULT_DAYS = 14
MAX_DAYS = 365
STATE_TTL_SECONDS = 5.0

STATUS_ACTIVE = "active"
STATUS_BUSY = "busy_children"
STATUS_IDLE = "idle"
STATUS_UNKNOWN = "unknown"

_TERMINATE_LOCK = threading.Lock()
_LOG_LOCK = threading.Lock()
_STATE_LOCK = threading.Lock()
_STATE_SNAPSHOT: Optional[Tuple[float, Dict[str, object]]] = None


# ───────────────────────── 可注入的系統呼叫（測試以 mock 取代） ─────────────────────────

def default_runner(args: List[str], timeout: float = 8.0) -> Tuple[int, str]:
    """執行外部指令（list 參數、不經 shell），回傳 (returncode, stdout)；失敗不丟例外。"""
    env = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "LC_ALL": "en_US.UTF-8", "LANG": "en_US.UTF-8"}
    try:
        res = subprocess.run(
            args,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
            env=env,
        )
    except (subprocess.TimeoutExpired, OSError):
        return 124, ""
    return res.returncode, res.stdout or ""


RUNNER: Callable[..., Tuple[int, str]] = default_runner
KILL_FN: Callable[[int, int], None] = os.kill
OPEN_FN: Callable[[List[str]], int] = lambda args: subprocess.run(args, check=False, timeout=15).returncode
SLEEP_FN: Callable[[float], None] = time.sleep


def now_ms() -> int:
    return int(time.time() * 1000)


def pid_alive(pid: int) -> bool:
    """以 ps 查詢程序是否仍存在（不送任何訊號）。"""
    rc, out = RUNNER(["/bin/ps", "-o", "pid=", "-p", str(pid)])
    return rc == 0 and out.strip() == str(pid)


# ───────────────────────── 解析工具 ─────────────────────────

def parse_ps_output(text: str) -> List[Dict[str, object]]:
    """解析 `ps -axo pid=,ppid=,rss=,pcpu=,etime=,comm=`。

    執行檔路徑可能含空白，所以只切前 5 欄（maxsplit=5），剩下整段即路徑。
    """
    rows: List[Dict[str, object]] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        parts = line.split(None, 5)
        if len(parts) < 6:
            continue
        pid_s, ppid_s, rss_s, cpu_s, etime, path = parts
        try:
            pid = int(pid_s)
            ppid = int(ppid_s)
            rss_kb = int(rss_s)
            cpu = float(cpu_s.replace(",", "."))
        except ValueError:
            continue
        rows.append({"pid": pid, "ppid": ppid, "rss_kb": rss_kb, "cpu": cpu, "etime": etime, "path": path})
    return rows


def comm_basename(path: str) -> str:
    """`-/bin/zsh` → `zsh`；`/A B/claude` → `claude`。"""
    p = path.strip()
    while p.startswith("-"):
        p = p[1:]
    return os.path.basename(p.rstrip("/")) or p


def etime_to_seconds(etime: str) -> int:
    """`[[dd-]hh:]mm:ss` → 秒數；格式錯誤回 0。"""
    try:
        days = 0
        rest = etime.strip()
        if "-" in rest:
            d, rest = rest.split("-", 1)
            days = int(d)
        nums = [int(x) for x in rest.split(":")]
        if len(nums) == 3:
            h, m, s = nums
        elif len(nums) == 2:
            h, m, s = 0, nums[0], nums[1]
        elif len(nums) == 1:
            h, m, s = 0, 0, nums[0]
        else:
            return 0
        return days * 86400 + h * 3600 + m * 60 + s
    except (ValueError, AttributeError):
        return 0


def extract_host_session_id(env_text: str) -> Optional[str]:
    """只從環境字串抽出 HOST_SESSION_ID；出現多個不同值時視為無法判定（回 None）。

    回傳值只會是符合格式的 session id，不會帶出任何其他環境內容。
    """
    found = set(HOST_SESSION_ENV_RE.findall(env_text or ""))
    if len(found) != 1:
        return None
    sid = found.pop()
    return sid if SESSION_ID_RE.fullmatch(sid) else None


def is_desktop_exe(path: str) -> bool:
    """執行檔必須位於 ~/Library/Application Support/Claude/claude-code/ 之下（拒絕含 .. 等非正規路徑）。"""
    return os.path.normpath(path) == path and path.startswith(DESKTOP_EXE_PREFIX)


def is_valid_session_id(sid: object) -> bool:
    return isinstance(sid, str) and bool(SESSION_ID_RE.fullmatch(sid))


def classify(cpu: float, idle_minutes: Optional[float], children: List[str],
             uptime_seconds: int, has_session_id: bool) -> Tuple[str, bool, str]:
    """回傳 (status, can_terminate, reason)。"""
    if cpu >= ACTIVE_CPU:
        return STATUS_ACTIVE, False, "CPU %.1f%% ≥ %.0f%%，可能正在執行" % (cpu, ACTIVE_CPU)
    if idle_minutes is not None and idle_minutes < ACTIVE_IDLE_MINUTES:
        return STATUS_ACTIVE, False, "最後活動在 %.0f 分鐘內，可能正在執行" % ACTIVE_IDLE_MINUTES
    if idle_minutes is None and uptime_seconds < ACTIVE_IDLE_MINUTES * 60:
        return STATUS_ACTIVE, False, "程序剛啟動且查無最後活動時間，可能正在執行"
    busy = sorted({c for c in children if BUSY_CHILD_RE.match(c)})
    if busy:
        return STATUS_BUSY, False, "有背景子程序（%s），可能有工作在跑" % "、".join(busy)
    if not has_session_id:
        return STATUS_UNKNOWN, False, "無法取得 session ID，不提供結束"
    return STATUS_IDLE, True, "閒置，可安全結束"


def sanitize_args(command_line: str) -> List[str]:
    """只保留執行檔名與 `--旗標` 名稱（不含值）。"""
    tokens = (command_line or "").split()
    if not tokens:
        return []
    out = [comm_basename(tokens[0])]
    for tok in tokens[1:]:
        if tok.startswith("--"):
            name = tok.split("=", 1)[0]
            if FLAG_NAME_RE.match(name):
                out.append(name)
    return out


# ───────────────────────── 系統資料蒐集 ─────────────────────────

def get_process_table() -> List[Dict[str, object]]:
    rc, out = RUNNER(["/bin/ps", "-axo", "pid=,ppid=,rss=,pcpu=,etime=,comm="])
    if rc != 0:
        return []
    return parse_ps_output(out)


def read_host_session_id(pid: int) -> Optional[str]:
    """讀單一程序環境並只抽出 session id；原始環境字串在函式內即丟棄。"""
    rc, env_text = RUNNER(["/bin/ps", "eww", "-o", "command=", "-p", str(pid)])
    sid = extract_host_session_id(env_text) if rc == 0 else None
    del env_text  # 原始環境字串立即丟棄，不記錄、不回傳
    return sid


def read_cwds(pids: List[int]) -> Dict[int, str]:
    if not pids:
        return {}
    rc, out = RUNNER(["/usr/sbin/lsof", "-a", "-d", "cwd", "-Fpn", "-p", ",".join(str(p) for p in pids)])
    result: Dict[int, str] = {}
    current: Optional[int] = None
    for line in out.splitlines():
        if line.startswith("p"):
            try:
                current = int(line[1:])
            except ValueError:
                current = None
        elif line.startswith("n") and current is not None:
            result[current] = line[1:]
    return result


def read_command_line(pid: int) -> str:
    """不含環境（無 e 旗標）的命令列，只供 sanitize_args 使用。"""
    rc, out = RUNNER(["/bin/ps", "-o", "command=", "-p", str(pid)])
    return out.strip() if rc == 0 else ""


_META_CACHE: Dict[str, Tuple[Tuple[int, int], Optional[Dict[str, object]]]] = {}
_META_LOCK = threading.Lock()
META_FIELDS = ("sessionId", "title", "cwd", "model", "effort", "isArchived",
               "lastActivityAt", "createdAt", "remoteControlAutoEligible")


def _read_meta_file(path: Path) -> Optional[Dict[str, object]]:
    try:
        with open(path, "r", encoding="utf-8") as fh:  # 唯讀
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    picked = {k: data.get(k) for k in META_FIELDS}
    del data
    if not is_valid_session_id(picked.get("sessionId")):
        return None
    return picked


def load_sessions_metadata(base: Optional[Path] = None) -> Dict[str, Dict[str, object]]:
    """讀 `claude-code-sessions/*/*/local_*.json`（唯讀，依 mtime 快取）；同 id 取最新活動者。"""
    root = base or SESSIONS_DIR
    result: Dict[str, Dict[str, object]] = {}
    if not root.is_dir():
        return result
    seen = set()
    with _META_LOCK:
        for path in root.glob("*/*/local_*.json"):
            if not META_FILE_RE.fullmatch(path.name):
                continue
            key = str(path)
            seen.add(key)
            try:
                st = path.stat()
            except OSError:
                continue
            sig = (st.st_mtime_ns, st.st_size)
            cached = _META_CACHE.get(key)
            if cached and cached[0] == sig:
                meta = cached[1]
            else:
                meta = _read_meta_file(path)
                _META_CACHE[key] = (sig, meta)
            if not meta:
                continue
            sid = str(meta["sessionId"])
            prev = result.get(sid)
            if prev is None or _as_int(meta.get("lastActivityAt")) > _as_int(prev.get("lastActivityAt")):
                result[sid] = meta
        for stale in [k for k in _META_CACHE if k not in seen]:
            _META_CACHE.pop(stale, None)
    return result


def _as_int(v: object) -> int:
    try:
        return int(v)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0


def read_governor_lines(path: Optional[Path] = None, max_lines: int = 2000, keep: int = 3) -> List[str]:
    """只讀 main.log 最後 max_lines 行，只取含 [CliGovernor] 的最後 keep 行。"""
    p = path or MAIN_LOG
    try:
        with open(p, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            block = 64 * 1024
            data = b""
            pos = size
            while pos > 0 and data.count(b"\n") <= max_lines:
                step = min(block, pos)
                pos -= step
                fh.seek(pos)
                data = fh.read(step) + data
                if size - pos > 32 * 1024 * 1024:  # 防禦：最多回讀 32MB
                    break
    except OSError:
        return []
    lines = data.decode("utf-8", errors="replace").splitlines()[-max_lines:]
    del data
    hits = [ln for ln in lines if "[CliGovernor]" in ln][-keep:]
    del lines
    return [REDACT_RE.sub("[已遮蔽]", ln)[:400] for ln in hits]


# ───────────────────────── 狀態彙整 ─────────────────────────

def _children_map(rows: List[Dict[str, object]]) -> Dict[int, List[str]]:
    cmap: Dict[int, List[str]] = {}
    for r in rows:
        cmap.setdefault(int(r["ppid"]), []).append(comm_basename(str(r["path"])))
    return cmap


def _idle_minutes(meta: Optional[Dict[str, object]], now: int) -> Optional[float]:
    if not meta:
        return None
    last = _as_int(meta.get("lastActivityAt"))
    if last <= 0:
        return None
    return max(0.0, (now - last) / 60000.0)


def _folder(cwd: Optional[str]) -> str:
    if not cwd:
        return ""
    return os.path.basename(str(cwd).rstrip("/")) or str(cwd)


def evaluate_desktop(row: Dict[str, object], sid: Optional[str], meta: Optional[Dict[str, object]],
                     children: List[str], now: int) -> Tuple[str, bool, str, Optional[float]]:
    idle = _idle_minutes(meta, now)
    uptime_s = etime_to_seconds(str(row["etime"]))
    status, can, reason = classify(float(row["cpu"]), idle, children, uptime_s, bool(sid))
    return status, can, reason, idle


def collect_state(days: int = DEFAULT_DAYS) -> Dict[str, object]:
    now = now_ms()
    rows = get_process_table()
    by_pid = {int(r["pid"]): r for r in rows}
    cmap = _children_map(rows)
    claude_rows = [r for r in rows if comm_basename(str(r["path"])) == "claude"]
    desktop_rows = [r for r in claude_rows if is_desktop_exe(str(r["path"]))]
    terminal_rows = [r for r in claude_rows if not is_desktop_exe(str(r["path"]))]
    metadata = load_sessions_metadata()
    cwds = read_cwds([int(r["pid"]) for r in claude_rows])

    desktop: List[Dict[str, object]] = []
    running_sids = set()
    for r in desktop_rows:
        pid = int(r["pid"])
        sid = read_host_session_id(pid)
        meta = metadata.get(sid) if sid else None
        if sid:
            running_sids.add(sid)
        children = cmap.get(pid, [])
        status, can, reason, idle = evaluate_desktop(r, sid, meta, children, now)
        cwd = cwds.get(pid) or (str(meta.get("cwd")) if meta and meta.get("cwd") else "")
        desktop.append({
            "pid": pid,
            "session_id": sid,
            "title": (str(meta.get("title")) if meta and meta.get("title") else "（未知 session）"),
            "folder": _folder(cwd),
            "cwd": cwd,
            "model": (meta.get("model") if meta else None),
            "effort": (meta.get("effort") if meta else None),
            "rss_mb": round(int(r["rss_kb"]) / 1024.0, 1),
            "cpu": float(r["cpu"]),
            "uptime": {"etime": str(r["etime"]), "seconds": etime_to_seconds(str(r["etime"]))},
            "last_activity_ms": (_as_int(meta.get("lastActivityAt")) or None) if meta else None,
            "idle_minutes": (round(idle, 1) if idle is not None else None),
            "children": children,
            "status": status,
            "can_terminate": can,
            "reason": reason,
        })
    desktop.sort(key=lambda d: (d["idle_minutes"] is None, -(d["idle_minutes"] or 0)))

    terminal: List[Dict[str, object]] = []
    for r in terminal_rows:
        pid = int(r["pid"])
        chain: List[str] = []
        cur = int(r["ppid"])
        for _ in range(4):
            pr = by_pid.get(cur)
            if not pr or cur <= 1:
                break
            chain.append(comm_basename(str(pr["path"])))
            cur = int(pr["ppid"])
        terminal.append({
            "pid": pid,
            "rss_mb": round(int(r["rss_kb"]) / 1024.0, 1),
            "uptime": {"etime": str(r["etime"]), "seconds": etime_to_seconds(str(r["etime"]))},
            "cwd": cwds.get(pid, ""),
            "args": sanitize_args(read_command_line(pid)),
            "parent_chain": chain,
        })

    days = max(1, min(MAX_DAYS, int(days)))
    cutoff = now - days * 86400 * 1000
    closed = []
    for sid, meta in metadata.items():
        if meta.get("isArchived") is not False or sid in running_sids:
            continue
        last = _as_int(meta.get("lastActivityAt"))
        if last < cutoff:
            continue
        closed.append({
            "session_id": sid,
            "title": str(meta.get("title") or "（未命名）"),
            "folder": _folder(str(meta.get("cwd") or "")),
            "model": meta.get("model"),
            "last_activity_ms": last,
        })
    closed.sort(key=lambda d: -int(d["last_activity_ms"]))

    total_rss = sum(int(r["rss_kb"]) for r in claude_rows) / 1024.0
    summary = {
        "total": len(claude_rows),
        "total_rss_mb": round(total_rss, 1),
        "desktop": len(desktop),
        "terminal": len(terminal),
        "idle": sum(1 for d in desktop if d["can_terminate"]),
    }
    return {
        "ok": True,
        "version": APP_VERSION,
        "generated_ms": now,
        "days": days,
        "summary": summary,
        "desktop": desktop,
        "terminal": terminal,
        "closed": closed,
        "governor": read_governor_lines(),
    }


def get_state_snapshot(days: int, refresh: bool = False) -> Dict[str, object]:
    global _STATE_SNAPSHOT
    requested_at = time.monotonic()
    with _STATE_LOCK:
        entry = _STATE_SNAPSHOT
        # 同時到達的請求共用鎖內完成的一次採樣，手動刷新只跳過先前已完成的快照。
        if (entry is None or time.monotonic() - entry[0] >= STATE_TTL_SECONDS
                or (refresh and entry[0] <= requested_at)):
            snapshot = collect_state(MAX_DAYS)
            entry = _STATE_SNAPSHOT = (time.monotonic(), snapshot)
        _, snapshot = entry
    cutoff = snapshot["generated_ms"] - days * 86400 * 1000
    return {**snapshot, "days": days,
            "closed": [row for row in snapshot["closed"] if row["last_activity_ms"] >= cutoff]}


# ───────────────────────── 結束／開啟 ─────────────────────────

def verify_terminable(pid: int, session_id: str) -> Tuple[bool, str, str]:
    """伺服器端即時重新驗證；回傳 (ok, reason, title)。"""
    title = ""
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 1 or pid == os.getpid():
        return False, "PID 不合法", title
    if not is_valid_session_id(session_id):
        return False, "session_id 格式不合法", title
    metadata = load_sessions_metadata()
    meta = metadata.get(session_id)
    if meta and meta.get("title"):
        title = str(meta.get("title"))
    rows = get_process_table()
    row = next((r for r in rows if int(r["pid"]) == pid), None)
    if row is None:
        return False, "程序不存在（可能已結束）", title
    path = str(row["path"])
    if comm_basename(path) != "claude":
        return False, "程序名稱不是 claude", title
    if not is_desktop_exe(path):
        return False, "執行檔不在 Claude Desktop 的 claude-code 目錄下（可能是終端機啟動的 claude）", title
    env_sid = read_host_session_id(pid)
    if env_sid is None:
        return False, "無法讀取程序的 session ID", title
    if env_sid != session_id:
        return False, "程序的 session ID 與要求不符（PID 可能已被重用）", title
    children = _children_map(rows).get(pid, [])
    status, can, reason, _ = evaluate_desktop(row, env_sid, meta, children, now_ms())
    if status != STATUS_IDLE or not can:
        return False, "即時狀態不是閒置：" + reason, title
    return True, "驗證通過", title


def terminate_one(pid: int, session_id: str) -> Dict[str, object]:
    ok, reason, title = verify_terminable(pid, session_id)
    if not ok:
        return {"pid": pid, "session_id": session_id, "title": title, "result": "refused", "reason": reason}
    try:
        KILL_FN(pid, signal.SIGTERM)  # 永不 SIGKILL
    except ProcessLookupError:
        return {"pid": pid, "session_id": session_id, "title": title, "result": "terminated",
                "reason": "送出前程序已結束"}
    except PermissionError:
        return {"pid": pid, "session_id": session_id, "title": title, "result": "refused",
                "reason": "沒有權限送出 SIGTERM"}
    deadline = time.monotonic() + TERM_WAIT_SECONDS
    while True:
        if not pid_alive(pid):
            return {"pid": pid, "session_id": session_id, "title": title, "result": "terminated",
                    "reason": "已送出 SIGTERM，程序已結束"}
        if time.monotonic() >= deadline:
            return {"pid": pid, "session_id": session_id, "title": title, "result": "still_running",
                    "reason": "已送出 SIGTERM，但 %.0f 秒內未結束（不會強制結束）" % TERM_WAIT_SECONDS}
        SLEEP_FN(0.25)


def log_action(entry: Dict[str, object]) -> None:
    allowed = ("action", "pid", "session_id", "title", "result", "reason")
    record = {"time": datetime.now().astimezone().isoformat(timespec="seconds")}
    for k in allowed:
        if k in entry:
            record[k] = entry[k]
    line = json.dumps(record, ensure_ascii=False)
    with _LOG_LOCK:
        try:
            LOG_DIR.mkdir(parents=True, exist_ok=True)
            with open(ACTIONS_LOG, "a", encoding="utf-8") as fh:
                fh.write(line + "\n")
        except OSError:
            pass


def parse_terminate_items(body: object) -> Tuple[Optional[List[Tuple[int, str]]], str]:
    if not isinstance(body, dict) or not isinstance(body.get("items"), list):
        return None, "body 需為 {\"items\": [...]}"
    items = body["items"]
    if not items:
        return None, "items 不可為空"
    if len(items) > MAX_TERMINATE_ITEMS:
        return None, "一次最多 %d 筆" % MAX_TERMINATE_ITEMS
    parsed: List[Tuple[int, str]] = []
    seen = set()
    for it in items:
        if not isinstance(it, dict):
            return None, "items 內每筆需為物件"
        pid = it.get("pid")
        sid = it.get("session_id")
        if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 1:
            return None, "pid 不合法"
        if not is_valid_session_id(sid):
            return None, "session_id 格式不合法"
        if pid in seen:
            continue
        seen.add(pid)
        parsed.append((pid, str(sid)))
    return parsed, ""


def handle_terminate(body: object) -> Tuple[int, Dict[str, object]]:
    global _STATE_SNAPSHOT
    items, err = parse_terminate_items(body)
    if items is None:
        return 400, {"ok": False, "error": err}
    results = []
    with _TERMINATE_LOCK:
        for pid, sid in items:
            res = terminate_one(pid, sid)
            log_action(dict(res, action="terminate"))
            results.append(res)
        # 即時驗證可能發現狀態已改變。等進行中的採樣完成後一併清除。
        with _STATE_LOCK:
            _STATE_SNAPSHOT = None
    return 200, {"ok": True, "results": results}


def handle_open(body: object) -> Tuple[int, Dict[str, object]]:
    if not isinstance(body, dict):
        return 400, {"ok": False, "error": "body 需為物件"}
    sid = body.get("session_id")
    if not is_valid_session_id(sid):
        return 400, {"ok": False, "error": "session_id 格式不合法"}
    meta = load_sessions_metadata().get(str(sid))
    if not meta:
        log_action({"action": "open", "session_id": sid, "result": "refused", "reason": "中繼資料中查無此 session"})
        return 404, {"ok": False, "error": "中繼資料中查無此 session"}
    title = str(meta.get("title") or "")
    try:
        rc = OPEN_FN(["/usr/bin/open", "claude://claude.ai/epitaxy/%s" % sid])
    except (OSError, subprocess.SubprocessError):
        rc = -1
    result = "opened" if rc == 0 else "failed"
    reason = "已請 App 開啟" if rc == 0 else "open 指令失敗（exit %s）" % rc
    log_action({"action": "open", "session_id": sid, "title": title, "result": result, "reason": reason})
    return (200 if rc == 0 else 500), {"ok": rc == 0, "session_id": sid, "title": title,
                                         "result": result, "reason": reason}


# ───────────────────────── HTTP 安全檢查（純函式，可測） ─────────────────────────

def check_host(host_header: Optional[str]) -> bool:
    return (host_header or "").strip().lower() in ALLOWED_HOSTS


def check_origin(origin: Optional[str]) -> bool:
    """沒有 Origin 視為同源工具呼叫；有就必須是本機白名單。"""
    if origin is None or origin == "":
        return True
    return origin.strip().lower() in ALLOWED_ORIGINS


def check_post_headers(headers: Dict[str, str]) -> Tuple[bool, str]:
    ctype = (headers.get("content-type") or "").split(";", 1)[0].strip().lower()
    if ctype != "application/json":
        return False, "Content-Type 必須是 application/json"
    if (headers.get("x-requested-with") or "") != REQUIRED_XRW:
        return False, "缺少或錯誤的 X-Requested-With 標頭"
    return True, ""


CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
    ".json": "application/json; charset=utf-8",
}


def resolve_static(url_path: str, static_dir: Optional[Path] = None) -> Optional[Path]:
    """把 URL 路徑對應到 static/ 內的實體檔；穿越、隱藏檔、非白名單副檔名一律回 None。"""
    base = (static_dir or STATIC_DIR).resolve()
    path = urllib.parse.unquote(url_path.split("?", 1)[0].split("#", 1)[0])
    if "\x00" in path or "\\" in path:
        return None
    if path in ("", "/", "/index.html"):
        rel = "index.html"
    elif path.startswith("/static/"):
        rel = path[len("/static/"):]
    else:
        return None
    parts = [p for p in rel.split("/") if p]
    if not parts or any(p in (".", "..") or p.startswith(".") for p in parts):
        return None
    candidate = (base / "/".join(parts)).resolve()
    try:
        candidate.relative_to(base)
    except ValueError:
        return None
    if candidate.suffix.lower() not in CONTENT_TYPES or not candidate.is_file():
        return None
    return candidate


def dispatch(method: str, raw_path: str, headers: Dict[str, str], body: bytes) -> Tuple[int, Dict[str, str], bytes]:
    """所有請求的路由與安全檢查；headers 鍵一律小寫。回傳 (status, headers, body)。"""
    def js(status: int, obj: Dict[str, object]) -> Tuple[int, Dict[str, str], bytes]:
        return status, {"Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store"}, \
            json.dumps(obj, ensure_ascii=False).encode("utf-8")

    if not check_host(headers.get("host")):
        return js(403, {"ok": False, "error": "Host 不被允許"})
    if not check_origin(headers.get("origin")):
        return js(403, {"ok": False, "error": "Origin 不被允許"})
    parsed = urllib.parse.urlsplit(raw_path)
    path = parsed.path
    query = urllib.parse.parse_qs(parsed.query)

    if method == "GET":
        if path == "/api/health":
            return js(200, {"ok": True})
        if path == "/api/state":
            days = DEFAULT_DAYS
            if "days" in query:
                try:
                    days = int(query["days"][0])
                except (ValueError, IndexError):
                    return js(400, {"ok": False, "error": "days 必須是整數"})
            days = max(1, min(MAX_DAYS, days))
            return js(200, get_state_snapshot(days, refresh=query.get("refresh") == ["1"]))
        if path.startswith("/api/"):
            return js(404, {"ok": False, "error": "找不到 API"})
        target = resolve_static(path)
        if target is None:
            return js(404, {"ok": False, "error": "找不到檔案"})
        data = target.read_bytes()
        hdrs = {"Content-Type": CONTENT_TYPES[target.suffix.lower()]}
        hdrs["Cache-Control"] = "no-cache" if target.suffix.lower() == ".html" else "public, max-age=300"
        return 200, hdrs, data

    if method == "POST":
        ok, why = check_post_headers(headers)
        if not ok:
            return js(403, {"ok": False, "error": why})
        if len(body) > MAX_BODY:
            return js(413, {"ok": False, "error": "body 超過 64KB"})
        try:
            obj = json.loads(body.decode("utf-8") or "null")
        except (UnicodeDecodeError, ValueError):
            return js(400, {"ok": False, "error": "JSON 格式錯誤"})
        if path == "/api/terminate":
            status, payload = handle_terminate(obj)
            return js(status, payload)
        if path == "/api/open":
            status, payload = handle_open(obj)
            return js(status, payload)
        return js(404, {"ok": False, "error": "找不到 API"})

    return js(405, {"ok": False, "error": "不支援的方法"})


class Handler(BaseHTTPRequestHandler):
    server_version = "ClaudeProcManager/" + APP_VERSION
    sys_version = ""

    def _headers_lower(self) -> Dict[str, str]:
        return {k.lower(): v for k, v in self.headers.items()}

    def _send(self, status: int, headers: Dict[str, str], body: bytes) -> None:
        self.send_response(status)
        for k, v in headers.items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; "
                         "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _handle(self, method: str) -> None:
        headers = self._headers_lower()
        body = b""
        if method == "POST":
            try:
                length = int(headers.get("content-length") or "0")
            except ValueError:
                length = -1
            if length < 0 or length > MAX_BODY:
                # 先做 Host 檢查，避免對外洩漏資訊
                if not check_host(headers.get("host")):
                    status, hdrs, out = dispatch(method, self.path, headers, b"")
                else:
                    status, hdrs, out = 413, {"Content-Type": "application/json; charset=utf-8"}, \
                        json.dumps({"ok": False, "error": "body 超過 64KB 或長度不合法"},
                                   ensure_ascii=False).encode("utf-8")
                self.close_connection = True
                self._send(status, hdrs, out)
                return
            body = self.rfile.read(length) if length else b""
        try:
            status, hdrs, out = dispatch(method, self.path, headers, body)
        except Exception as exc:  # 不把例外細節回給瀏覽器
            sys.stderr.write("[錯誤] %s: %s\n" % (type(exc).__name__, exc))
            status, hdrs, out = 500, {"Content-Type": "application/json; charset=utf-8"}, \
                json.dumps({"ok": False, "error": "伺服器內部錯誤"}, ensure_ascii=False).encode("utf-8")
        self._send(status, hdrs, out)

    def do_GET(self) -> None:  # noqa: N802
        self._handle("GET")

    def do_POST(self) -> None:  # noqa: N802
        self._handle("POST")

    def do_PUT(self) -> None:  # noqa: N802
        self._handle("PUT")

    def do_DELETE(self) -> None:  # noqa: N802
        self._handle("DELETE")

    def log_message(self, fmt: str, *args: object) -> None:
        # 只記方法、路徑（去掉 query）與狀態碼
        try:
            line = fmt % args
        except Exception:
            line = fmt
        line = re.sub(r"\?[^ \"]*", "", line)
        sys.stderr.write("%s %s\n" % (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), line))


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Claude 程序管理：檢視並安全結束 Claude Desktop 的閒置背景程序（僅監聽 127.0.0.1）。"
    )
    parser.add_argument(
        "-p",
        "--port",
        type=int,
        default=None,
        help="監聽埠號（預設取自 PORT 環境變數，否則為 %d）" % DEFAULT_PORT,
    )
    return parser.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> None:
    args = parse_args(argv)
    try:
        port = configure_port(resolve_port(cli_port=args.port))
    except ValueError as exc:
        sys.stderr.write("[錯誤] %s\n" % exc)
        raise SystemExit(2)
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    httpd = ThreadingHTTPServer((HOST, port), Handler)
    httpd.daemon_threads = True
    sys.stderr.write("Claude 程序管理 %s 已啟動：http://%s:%d/\n" % (APP_VERSION, HOST, port))
    sys.stderr.flush()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
