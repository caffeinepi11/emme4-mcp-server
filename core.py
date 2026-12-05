# -*- coding: utf-8 -*-
"""
EMME MCP server - core (server.py가 호출마다 변경 여부를 보고 다시 불러온다)
================

역할 분담
- 파일 작업(.in / .mac 작성, 결과 파일 읽기, 엑셀 처리)은 AI가 filesystem/excel 도구로 직접 한다.
- 이 서버는 "EMME 안에서만 되는 일"만 맡는다.
    1) EMME Prompt 매크로 실행 (batchin, 3.11, 3.21, 5.23 ... 같은 모듈 입력)
    2) emmebank 조회 (시나리오/매트릭스/추가속성 목록, 매트릭스 요약)
    3) 링크 결과를 CSV로 내보내기 (이후 분석은 다시 파일 작업으로)
    4) (고급) Modeller 툴 직접 호출

실행 구조
- 이 파일은 일반 Python 3.10+ (mcp 패키지 설치)에서 돈다.
- EMME API(inro.*)가 필요한 작업은 EMME에 내장된 python.exe로 emme_worker.py를 subprocess로 실행한다.
- 모든 작업은 사용자가 켜 둔 EMME Desktop에 붙어서(inro.emme.desktop.app.connect) 실행한다(attach 전용).
  Desktop이 꺼져 있으면 실행하지 않는다. Desktop을 새로 띄우거나 닫지 않는다.
"""
from __future__ import annotations

import datetime as _dt
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parent
CONFIG_PATH = ROOT / "config.json"
WORKER = ROOT / "emme_worker.py"
LOG_DIR = ROOT / "logs"
JOB_DIR = ROOT / "jobs"
for _d in (LOG_DIR, JOB_DIR):
    _d.mkdir(exist_ok=True)

DEFAULT_CONFIG: dict[str, Any] = {
    # EMME 프로젝트(.emp)와 Data Bank(emmebank가 있는 Database 폴더)
    "project": "",
    "database_dir": "",
    # 비워두면 자동 탐색
    "emme_install_dir": "",
    "emme_python": "",
    "emme_exe": "",
    # attach 고정: 실행 중인 EMME Desktop에 붙어서만 동작
    "backend": "attach",
    # Desktop 원격 연결 포트 (0이면 API 기본값)
    "desktop_port": 0,
    # 매크로/리포트 파일 인코딩 (한국어 Windows는 보통 cp949)
    "file_encoding": "cp949",
    "default_timeout_s": 3600,
    # True면 Modeller 범용 툴 호출(modeller_run_tool)을 허용
    "allow_modeller_tool": True,
    # worker를 띄워 둔 채 Desktop 연결을 재사용 (호출당 수십 초 -> 수 초)
    "persistent_worker": True,
    "worker_idle_timeout_s": 300,
    "worker_start_timeout_s": 240,
}

INSTRUCTIONS = """\
EMME 자동화(실행 중인 EMME Desktop에 붙어서만 동작).
- 파일 작성/수정·결과 읽기·엑셀은 filesystem/excel 도구로 직접 하라. 이 서버는 EMME 안에서만 되는 일만 한다.
- Prompt 입력: prompt_run_lines(["batchin=mf91.in","3.11","2"]) ("" = Enter), 매크로: prompt_run_macro("x.mac").
- 결과 ok=false거나 issues가 있으면 output_tail을 보고 고쳐 다시 실행. 자세히 볼 때만 verbose=True 또는 full_log를 읽어라.
- {status:running, job_id}가 오면 job_status(job_id, wait_s=50).
- 전용 툴이 없는 작업(네트워크 편집, 라인 생성, 결과 집계)은 exec_python(code_file=...)로. Modeller 툴 결과의 긴 목록은 자동으로 요약된다.
- EMME 제약: 라인 hdw와 effective headway는 999.99분 이하, 차량/모드 설명은 10자 이하.
- desktop_running=false면 실행하지 말고 사용자에게 EMME Desktop을 켜 달라고 하라.
"""


_JOBS: dict[str, dict[str, Any]] = {}
_LOCK = threading.Lock()


# --------------------------------------------------------------------------- config
def load_config() -> dict[str, Any]:
    cfg = dict(DEFAULT_CONFIG)
    if CONFIG_PATH.exists():
        try:
            cfg.update(json.loads(CONFIG_PATH.read_text(encoding="utf-8")))
        except Exception as e:  # noqa: BLE001
            cfg["_config_error"] = str(e)
    return cfg


def save_config(cfg: dict[str, Any]) -> None:
    clean = {k: v for k, v in cfg.items() if not k.startswith("_")}
    CONFIG_PATH.write_text(json.dumps(clean, ensure_ascii=False, indent=2), encoding="utf-8")


def _candidate_install_dirs() -> list[Path]:
    cands: list[str] = []
    if os.environ.get("EMMEPATH"):
        cands.append(os.environ["EMMEPATH"])
    for pf in {os.environ.get("ProgramFiles", r"C:\Program Files"), r"C:\Program Files", r"C:\Program Files (x86)"}:
        cands += glob.glob(os.path.join(pf, "INRO", "Emme", "*", "*"))
        cands += glob.glob(os.path.join(pf, "INRO", "Emme", "*"))
        cands += glob.glob(os.path.join(pf, "Bentley", "OpenPaths", "*"))
        cands += glob.glob(os.path.join(pf, "Bentley", "OpenPaths", "*", "*"))
        cands += glob.glob(os.path.join(pf, "Bentley", "*EMME*"))
        cands += glob.glob(os.path.join(pf, "Bentley", "*EMME*", "*"))
    out, seen = [], set()
    for c in cands:
        p = Path(c)
        if p.is_dir() and str(p).lower() not in seen:
            seen.add(str(p).lower())
            out.append(p)
    return sorted(out, key=lambda p: str(p), reverse=True)  # 최신 버전 우선


def _find_in_install(base: Path) -> dict[str, str]:
    res: dict[str, str] = {}
    for rel in ("programs/emme.exe", "emme.exe", "programs/Emme.exe"):
        p = base / rel
        if p.exists():
            res["emme_exe"] = str(p)
            break
    pys = sorted(glob.glob(str(base / "Python*" / "python.exe")), reverse=True)
    pys += glob.glob(str(base / "python" / "python.exe"))
    if pys:
        res["emme_python"] = pys[0]
    return res


def resolve_paths(cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    """설정값 + 자동 탐색으로 실제 사용할 경로를 정한다."""
    cfg = cfg or load_config()
    info: dict[str, Any] = {
        "emme_install_dir": cfg.get("emme_install_dir") or "",
        "emme_exe": cfg.get("emme_exe") or "",
        "emme_python": cfg.get("emme_python") or "",
        "searched": [],
    }
    bases = [Path(info["emme_install_dir"])] if info["emme_install_dir"] else _candidate_install_dirs()
    # programs 폴더가 아니라 그 상위(설치 루트)를 우선
    bases = [b.parent if b.name.lower() == "programs" else b for b in bases]
    bases = list(dict.fromkeys(bases))
    for b in bases:
        info["searched"].append(str(b))
        found = _find_in_install(b)
        if found and not info["emme_install_dir"]:
            info["emme_install_dir"] = str(b)
        if not info["emme_exe"] and found.get("emme_exe"):
            info["emme_exe"] = found["emme_exe"]
        if not info["emme_python"] and found.get("emme_python"):
            info["emme_python"] = found["emme_python"]
        if info["emme_exe"] and info["emme_python"]:
            break
    if not info["emme_exe"]:
        w = shutil.which("emme") or shutil.which("emme.exe")
        if w:
            info["emme_exe"] = w
    info["backend"] = "attach"
    return info


def _emme_env(paths: dict[str, Any]) -> dict[str, str]:
    env = dict(os.environ)
    base = paths.get("emme_install_dir")
    if base:
        env.setdefault("EMMEPATH", base)
        extra = [os.path.join(base, "programs"), base]
        env["PATH"] = os.pathsep.join(extra + [env.get("PATH", "")])
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def _db_dir(cfg: dict[str, Any]) -> Path:
    d = cfg.get("database_dir") or ""
    if not d and cfg.get("project"):
        d = str(Path(cfg["project"]).parent / "Database")
    if not d:
        raise RuntimeError("database_dir가 설정되지 않았습니다. emme_configure로 지정하세요.")
    p = Path(d)
    if not (p / "emmebank").exists():
        raise RuntimeError(f"{p} 에 emmebank 파일이 없습니다. database_dir를 확인하세요.")
    return p


# --------------------------------------------------------------------------- report helpers
_ISSUE_RE = re.compile(
    r"(error|Error|ERROR|not found|Not found|Input error|Answer must be|Expected input|"
    r"invalid|Invalid|cannot|Cannot|failed|Failed|오류|찾을 수)"
)
_COUNT_RE = re.compile(r"error\s*count\s*=\s*(\d+)", re.I)


def _file_size(p: Path) -> int:
    try:
        return p.stat().st_size
    except OSError:
        return 0


def _read_from(p: Path, offset: int, enc: str) -> str:
    try:
        with open(p, "rb") as f:
            size = f.seek(0, 2)
            f.seek(offset if offset <= size else 0)
            data = f.read()
        return data.decode(enc, errors="replace")
    except OSError:
        return ""


def _summarize(text: str, max_issues: int = 40) -> dict[str, Any]:
    lines = text.splitlines()
    issues = [ln.strip() for ln in lines if _ISSUE_RE.search(ln) and not _COUNT_RE.search(ln)]
    counts = [int(m.group(1)) for m in _COUNT_RE.finditer(text)]
    processed = [ln.strip() for ln in lines if "records" in ln and ("read" in ln or "processed" in ln)]
    return {
        "error_counts": counts,
        "nonzero_error_count": any(c > 0 for c in counts),
        "issues": issues[:max_issues],
        "issues_truncated": max(0, len(issues) - max_issues),
        "records_lines": processed[-20:],
    }


def _tail(text: str, n_chars: int) -> str:
    return text if len(text) <= n_chars else "...(앞부분 생략)...\n" + text[-n_chars:]


# --------------------------------------------------------------------------- worker
# EMME Desktop은 원격 클라이언트를 한 번에 하나만 받는다 -> worker 호출을 직렬화한다.
# core.py가 다시 불러와져도 같은 상태를 쓰도록 sys에 보관한다.
_WLOCK = getattr(sys, "_emme_mcp_worker_lock", None)
if _WLOCK is None:
    _WLOCK = threading.Lock()
    sys._emme_mcp_worker_lock = _WLOCK  # type: ignore[attr-defined]
_PW: dict[str, Any] = getattr(sys, "_emme_mcp_pworker", None) or {}
sys._emme_mcp_pworker = _PW  # type: ignore[attr-defined]
RESP = "@@EMME_MCP_RESP@@"


def _note_progress(path: Path) -> None:
    """server.py가 실행 중인 job에 이 요청의 진행 로그 경로를 기록할 수 있게 한다."""
    tls = getattr(sys, "_emme_mcp_tls", None)
    job = getattr(tls, "job", None) if tls is not None else None
    if job is not None:
        job["progress_log"] = str(path)
        job["_progress_offset"] = 0


def _prepare(cmd: str, payload: dict[str, Any]):
    cfg = load_config()
    paths = resolve_paths(cfg)
    py = paths.get("emme_python")
    if not py:
        return None
    payload = dict(payload)
    payload["desktop_port"] = int(cfg.get("desktop_port") or 0)
    payload.setdefault("project", cfg.get("project", ""))
    try:
        payload.setdefault("database_dir", str(_db_dir(cfg)))
    except RuntimeError:
        payload.setdefault("database_dir", cfg.get("database_dir", ""))
    prog = LOG_DIR / f"worker_{_dt.datetime.now():%Y%m%d_%H%M%S}_{cmd}_{uuid.uuid4().hex[:4]}.log"
    payload["progress_log"] = str(prog)
    _note_progress(prog)
    return cfg, paths, py, payload, prog


def _run_worker_inner(cmd: str, payload: dict[str, Any], timeout: int = 600) -> dict[str, Any]:
    """worker를 한 번에 하나씩 실행. Desktop이 다른 클라이언트와 연결 중이면 잠시 뒤 재시도."""
    with _WLOCK:
        out: dict[str, Any] = {}
        for attempt in range(6):
            prep = _prepare(cmd, payload)
            if prep is None:
                return {"ok": False, "error": "EMME 내장 python.exe를 찾지 못했습니다. emme_configure(emme_python=...)"}
            cfg = prep[0]
            if cfg.get("persistent_worker", True):
                out = _run_persistent(cmd, prep, timeout)
                if out.get("_fallback"):
                    out = _run_oneshot(cmd, prep, timeout)
            else:
                out = _run_oneshot(cmd, prep, timeout)
            if "already connected" in str(out.get("error", "")):
                time.sleep(5)
                out["retried"] = attempt + 1
                continue
            break
        out.pop("_rid", None)
        return out


# --------------------------------------------------------------------------- audit (2026-12-05)
# 모든 worker 호출을 logs/audit.jsonl 에 한 줄씩 남긴다. 엔지니어가 AI 요약을 원본과 대조할 수 있도록
# "무엇을 넣었고(입력) / 무엇이 나왔고(결과) / 무엇이 바뀌었는지(파일)"를 사실 그대로 기록한다.
AUDIT_PATH = LOG_DIR / "audit.jsonl"
AUDIT_FILES = LOG_DIR / "audit_files"      # 실행한 스크립트 사본 (sha256 이름)
AUDIT_RESULTS = LOG_DIR / "audit_results"  # 결과 원문 (호출 id 이름)
_SKIP_PAYLOAD = {"progress_log", "desktop_port", "project", "database_dir"}
_HASH_LIMIT = 50 * 1024 * 1024


def _sha256_file(p: Path) -> str | None:
    import hashlib
    try:
        if p.stat().st_size > _HASH_LIMIT:
            return None
        h = hashlib.sha256()
        with open(p, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return None


def _audit_input(payload: dict[str, Any]) -> dict[str, Any]:
    import hashlib
    inp: dict[str, Any] = {}
    for k, v in payload.items():
        if k in _SKIP_PAYLOAD:
            continue
        if k == "code":
            if v:
                b = v.encode("utf-8")
                sha = hashlib.sha256(b).hexdigest()
                inp["code_sha256"] = sha
                inp["code_lines"] = v.count("\n") + 1
                inp["code_head"] = v[:400]
                try:
                    AUDIT_FILES.mkdir(exist_ok=True)
                    q = AUDIT_FILES / f"{sha[:16]}.py"
                    if not q.exists():
                        q.write_bytes(b)
                    inp["code_copy"] = str(q)
                except OSError:
                    pass
            continue
        if k == "code_file" and v:
            p = Path(v)
            inp["code_file"] = v
            sha = _sha256_file(p)
            inp["code_file_sha256"] = sha
            if sha:
                try:
                    AUDIT_FILES.mkdir(exist_ok=True)
                    q = AUDIT_FILES / f"{sha[:16]}_{p.name}"
                    if not q.exists():
                        shutil.copy2(p, q)
                    inp["code_file_copy"] = str(q)
                except OSError:
                    pass
            continue
        inp[k] = v
    return inp


def _audit_digest(v: Any, depth: int = 0) -> Any:
    """결과를 짧게: 숫자·짧은 문자열은 그대로, 긴 목록은 개수+앞 2개, 긴 로그는 핵심 줄만."""
    if isinstance(v, dict):
        if depth > 3:
            return "<dict %d keys>" % len(v)
        return {k: _audit_digest(x, depth + 1) for k, x in v.items() if k not in ("traceback", "_rid")}
    if isinstance(v, list):
        if len(v) > 12:
            return {"_count": len(v), "_head": [_audit_digest(x, depth + 1) for x in v[:2]]}
        return [_audit_digest(x, depth + 1) for x in v]
    if isinstance(v, str) and len(v) > 600:
        keep = [ln.strip() for ln in v.splitlines()
                if re.search(r"records|error count|initialized|added|processed|skipped|warning|Error", ln)]
        return {"_chars": len(v), "_key_lines": keep[-30:]}
    return v


def _scan_dirs(payload: dict[str, Any]) -> list[Path]:
    dirs: list[Path] = []
    for k in ("database_dir",):
        if payload.get(k):
            dirs.append(Path(payload[k]))
    for k in ("code_file", "out_csv", "macro"):
        if payload.get(k):
            dirs.append(Path(payload[k]).parent)
    seen, out = set(), []
    for d in dirs:
        key = str(d).lower()
        if key not in seen and d.is_dir():
            seen.add(key)
            out.append(d)
    return out


def _changed_files(dirs: list[Path], since: float) -> list[dict[str, Any]]:
    res = []
    for d in dirs:
        try:
            entries = list(d.iterdir())
        except OSError:
            continue
        for p in entries:
            try:
                st = p.stat()
            except OSError:
                continue
            if p.is_file() and st.st_mtime >= since - 1 and not p.name.startswith("_mcp_"):
                res.append({"path": str(p), "bytes": st.st_size,
                            "mtime": _dt.datetime.fromtimestamp(st.st_mtime).isoformat(timespec="seconds"),
                            "sha256": _sha256_file(p)})
    return res


def _audit_write(rec: dict[str, Any]) -> None:
    try:
        with open(AUDIT_PATH, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")
    except OSError:
        pass


def run_worker(cmd: str, payload: dict[str, Any], timeout: int = 600) -> dict[str, Any]:
    """_run_worker_inner + 감사 기록. 기록 실패가 작업을 막지 않는다."""
    t0 = time.time()
    aid = _dt.datetime.now().strftime("%Y%m%d_%H%M%S_") + uuid.uuid4().hex[:6]
    try:
        cfg = load_config()
        dirs_payload = dict(payload)
        dirs_payload.setdefault("database_dir", cfg.get("database_dir", ""))
        inp = _audit_input(payload)
    except Exception as e:  # noqa: BLE001
        dirs_payload, inp = dict(payload), {"_audit_error": repr(e)}
    out = _run_worker_inner(cmd, payload, timeout)
    try:
        rec: dict[str, Any] = {
            "id": aid, "start": _dt.datetime.fromtimestamp(t0).isoformat(timespec="seconds"),
            "end": _dt.datetime.now().isoformat(timespec="seconds"), "elapsed_s": round(time.time() - t0, 1),
            "cmd": cmd, "input": inp, "ok": bool(out.get("ok")),
        }
        if not out.get("ok"):
            rec["error"] = out.get("error")
            tb = out.get("traceback")
            if isinstance(tb, str):
                rec["traceback_tail"] = tb.strip().splitlines()[-4:]
        rec["result"] = _audit_digest({k: v for k, v in out.items() if k not in ("progress_log", "worker_stderr_tail")})
        rec["progress_log"] = out.get("progress_log")
        rec["files_changed"] = _changed_files(_scan_dirs(dirs_payload), t0)
        try:
            AUDIT_RESULTS.mkdir(exist_ok=True)
            raw = json.dumps(out, ensure_ascii=False, default=str)
            if len(raw) <= 5_000_000:
                q = AUDIT_RESULTS / f"{aid}.json"
                q.write_text(raw, encoding="utf-8")
                rec["result_full"] = str(q)
        except OSError:
            pass
        _audit_write(rec)
    except Exception:  # noqa: BLE001
        pass
    return out


def _worker_key(py: str) -> str:
    import hashlib
    return py + "|" + hashlib.md5(WORKER.read_bytes()).hexdigest()


def _stop_persistent() -> None:
    p = _PW.get("proc")
    if p is not None and p.poll() is None:
        try:
            p.kill()
        except Exception:
            pass
    _PW.clear()


def _start_persistent(cfg: dict[str, Any], paths: dict[str, Any], py: str, cwd: str) -> dict[str, Any]:
    import queue
    idle = int(cfg.get("worker_idle_timeout_s", 300))
    errf = open(LOG_DIR / "worker_stderr.log", "ab")
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.Popen([py, "-u", str(WORKER), "--serve", str(idle)], stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=errf, cwd=cwd or None, env=_emme_env(paths),
                            creationflags=flags)
    q: "queue.Queue[Any]" = queue.Queue()

    def reader():
        for raw in iter(proc.stdout.readline, b""):
            line = raw.decode("utf-8", errors="replace").strip()
            if line.startswith(RESP):
                try:
                    q.put(json.loads(line[len(RESP):]))
                except Exception:
                    pass
        q.put(None)

    threading.Thread(target=reader, daemon=True).start()
    try:
        first = q.get(timeout=int(cfg.get("worker_start_timeout_s", 240)))
    except Exception:
        first = None
    if not first or not first.get("ready"):
        try:
            proc.kill()
        except Exception:
            pass
        raise RuntimeError("persistent worker를 시작하지 못했습니다 (logs/worker_stderr.log 확인)")
    _PW.update(proc=proc, q=q, key=_worker_key(py), started=time.time())
    return _PW


def _run_persistent(cmd: str, prep, timeout: int) -> dict[str, Any]:
    import queue
    cfg, paths, py, payload, prog = prep
    for attempt in (1, 2):
        p = _PW.get("proc")
        if p is None or p.poll() is not None or _PW.get("key") != _worker_key(py):
            _stop_persistent()
            try:
                _start_persistent(cfg, paths, py, payload.get("database_dir", ""))
            except Exception as e:  # noqa: BLE001
                return {"_fallback": True, "error": repr(e)}
        rid = uuid.uuid4().hex[:8]
        try:
            _PW["proc"].stdin.write((json.dumps({"rid": rid, "cmd": cmd, "args": payload}, ensure_ascii=True)
                                     + "\n").encode("utf-8"))
            _PW["proc"].stdin.flush()
        except Exception:
            _stop_persistent()
            continue
        deadline = time.time() + timeout
        while True:
            try:
                msg = _PW["q"].get(timeout=max(1, deadline - time.time()))
            except queue.Empty:
                _stop_persistent()
                return {"ok": False, "error": f"worker timeout ({timeout}s)", "progress_log": str(prog)}
            if msg is None:  # 프로세스 종료(유휴 종료 직후 등) -> 새로 띄워 1회 재시도
                _stop_persistent()
                break
            if msg.get("_rid") == rid:
                msg["progress_log"] = str(prog)
                return msg
    return {"ok": False, "error": "persistent worker가 응답 없이 종료되었습니다.", "progress_log": str(prog)}


def _run_oneshot(cmd: str, prep, timeout: int) -> dict[str, Any]:
    cfg, paths, py, payload, prog = prep
    with tempfile.TemporaryDirectory(prefix="emme_mcp_") as td:
        inp, outp = Path(td) / "in.json", Path(td) / "out.json"
        inp.write_text(json.dumps({"cmd": cmd, "args": payload}, ensure_ascii=True), encoding="utf-8")
        try:
            proc = subprocess.run([py, str(WORKER), str(inp), str(outp)], capture_output=True,
                                  timeout=timeout, env=_emme_env(paths),
                                  cwd=payload.get("database_dir") or None)
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": f"worker timeout ({timeout}s)"}
        out = json.loads(outp.read_text(encoding="utf-8")) if outp.exists() else \
            {"ok": False, "error": "worker가 결과를 남기지 않았습니다."}
        out["progress_log"] = str(prog)
        err = proc.stderr.decode("utf-8", errors="replace")
        if err.strip() and not out.get("ok"):
            out["worker_stderr_tail"] = _tail(err, 800)
        return out


def compact(out: dict[str, Any], verbose: bool = False) -> dict[str, Any]:
    """기본 응답을 짧게: 내부용 키 제거, traceback은 마지막 몇 줄만."""
    if verbose or not isinstance(out, dict):
        return out
    o = {k: v for k, v in out.items() if k not in ("progress_log", "worker_returncode", "_rid", "retried")}
    if o.get("ok", True):
        o.pop("worker_stderr_tail", None)
    tb = o.get("traceback")
    if isinstance(tb, str):
        o["traceback"] = "\n".join(tb.strip().splitlines()[-6:])
    return o


# --------------------------------------------------------------------------- prompt runner
def _run_prompt(macro: str, args: str, timeout: int, scenario: int | None, keep_log: bool = True,
                verbose: bool = False) -> dict[str, Any]:
    cfg = load_config()
    paths = resolve_paths(cfg)
    db = _db_dir(cfg)
    enc = cfg.get("file_encoding", "cp949")
    macro_path = Path(macro)
    if not macro_path.is_absolute():
        macro_path = db / macro
    if not macro_path.exists():
        return {"ok": False, "error": f"매크로 파일이 없습니다: {macro_path}"}

    rep, errf = db / "reports", db / "errors"
    rep_off, err_off = _file_size(rep), _file_size(errf)
    t0 = time.time()
    result: dict[str, Any] = {"macro": macro_path.name}
    if args:
        result["args"] = args

    # attach 전용: 실행 중인 EMME Desktop에 붙어 그 안의 Modeller로 매크로를 실행한다
    try:
        mac_arg = str(macro_path.relative_to(db))
    except ValueError:
        mac_arg = str(macro_path)
    wrap = None
    run_path = macro_path
    if scenario is not None:
        # 사용자가 보고 있는 primary 시나리오는 건드리지 않고, 매크로 안에서 s=N 으로 바꾼다
        wrap = db / f"_mcp_wrap_{uuid.uuid4().hex[:8]}.mac"
        wrap.write_text(f"s={scenario}\n~<{mac_arg} {args}".rstrip() + "\n", encoding=enc, errors="replace")
        run_path, args_to_pass = wrap, ""
    else:
        args_to_pass = args
    try:
        w = run_worker("run_macro", {"macro": str(run_path), "macro_args": args_to_pass}, timeout=timeout)
    finally:
        if wrap is not None:
            try:
                wrap.unlink()
            except OSError:
                pass
    if not w.get("ok"):
        result.update(ok=False, error=w.get("error"))
        if verbose:
            result["worker"] = w
        else:
            result.update({k: v for k, v in compact(w).items() if k in ("traceback",)})
        return result
    out = w.get("log", "") or ""

    rep_txt = _read_from(rep, rep_off, enc)
    err_txt = _read_from(errf, err_off, enc)
    combined = out + "\n" + rep_txt + "\n" + err_txt
    summ = _summarize(combined, max_issues=40 if verbose else 12)
    log_path = None
    if keep_log:
        log_path = LOG_DIR / f"{_dt.datetime.now():%Y%m%d_%H%M%S}_{macro_path.stem}.log"
        log_path.write_text(
            f"# macro: {macro_path} {args}\n\n## prompt output\n{out}\n\n## reports(delta)\n{rep_txt}\n\n## errors(delta)\n{err_txt}\n",
            encoding="utf-8")
    ok = not summ["nonzero_error_count"] and not summ["issues"]
    result["ok"] = ok
    result["elapsed_s"] = round(time.time() - t0, 1)
    if summ["error_counts"]:
        result["error_counts"] = summ["error_counts"]
    if summ["issues"]:
        result["issues"] = summ["issues"]
        if summ["issues_truncated"]:
            result["issues_truncated"] = summ["issues_truncated"]
    if summ["records_lines"]:
        result["records_lines"] = summ["records_lines"][-5:] if not verbose else summ["records_lines"]
    if verbose:
        result["worker"] = {k: v for k, v in w.items() if k != "log"}
        result["console_tail"] = _tail(out, 4000)
        result["report_tail"] = _tail(rep_txt, 6000)
        if err_txt.strip():
            result["errors_file_tail"] = _tail(err_txt, 3000)
    else:
        # 기본: 마지막 출력만 짧게 (성공이면 더 짧게)
        tail_src = "\n".join(x for x in (out.strip(), rep_txt.strip(), err_txt.strip()) if x)
        result["output_tail"] = _tail(tail_src, 600 if ok else 1500)
    if log_path:
        result["full_log"] = str(log_path)
    return result


def _write_temp_macro(lines: list[str], name_hint: str = "lines") -> Path:
    cfg = load_config()
    db = _db_dir(cfg)
    enc = cfg.get("file_encoding", "cp949")
    p = db / f"_mcp_{name_hint}_{uuid.uuid4().hex[:8]}.mac"
    p.write_text("\n".join(lines) + "\n", encoding=enc, errors="replace")
    return p


def desktop_ping(sync_config: bool = True) -> dict[str, Any]:
    """실행 중인 EMME Desktop에 붙어 열린 프로젝트/Data Bank/primary 시나리오를 가져온다.
    sync_config=True면 config의 project/database_dir를 Desktop에 열린 것으로 맞춘다."""
    w = run_worker("ping", {}, timeout=300)
    if w.get("ok") and sync_config:
        cfg = load_config()
        changed = False
        for k_src, k_cfg in (("project_path", "project"), ("database_dir_open", "database_dir")):
            v = w.get(k_src)
            if v and cfg.get(k_cfg) != v:
                cfg[k_cfg] = v
                changed = True
        if changed:
            save_config(cfg)
            w["config_synced"] = True
    return w


def emme_status(verbose: bool = False) -> dict[str, Any]:
    ping = desktop_ping(sync_config=True)
    if not verbose:
        st: dict[str, Any] = {"desktop_running": bool(ping.get("ok"))}
        if ping.get("ok"):
            for k in ("project_path", "database_dir_open", "bank_title", "primary_scenario",
                      "scenario_count", "config_synced"):
                if k in ping:
                    st[k] = ping[k]
        else:
            st["error"] = ping.get("error")
            st["note"] = "EMME Desktop을 켜고 프로젝트를 연 뒤 다시 시도하세요."
        return st
    cfg = load_config()
    st = {"config_file": str(CONFIG_PATH), "resolved": resolve_paths(cfg), "desktop_running": bool(ping.get("ok")),
          "desktop": ping, "config": cfg, "persistent_worker": bool(_PW.get("proc") and _PW["proc"].poll() is None)}
    return st


def emme_configure(project: str = "", database_dir: str = "", emme_install_dir: str = "",
                   emme_python: str = "", emme_exe: str = "", backend: str = "",
                   file_encoding: str = "") -> dict[str, Any]:
    cfg = load_config()
    for k, v in dict(project=project, database_dir=database_dir, emme_install_dir=emme_install_dir,
                     emme_python=emme_python, emme_exe=emme_exe, file_encoding=file_encoding).items():
        if v:
            cfg[k] = v
    save_config(cfg)
    _stop_persistent()  # 경로가 바뀌었을 수 있으므로 worker 재시작
    return {"ok": True, "config": {k: v for k, v in cfg.items() if v not in ("", None)}}


def prompt_run_macro(macro: str, args: str = "", scenario: int | None = None,
                     timeout_s: int = 0, verbose: bool = False) -> dict[str, Any]:
    cfg = load_config()
    to = timeout_s or int(cfg.get("default_timeout_s", 3600))
    return _run_prompt(macro, args, to, scenario, verbose=verbose)


def prompt_run_lines(lines: list[str], scenario: int | None = None, timeout_s: int = 0,
                     keep_macro: bool = False, verbose: bool = False) -> dict[str, Any]:
    mac = _write_temp_macro(lines)
    cfg = load_config()
    to = timeout_s or int(cfg.get("default_timeout_s", 3600))
    try:
        r = _run_prompt(mac.name, "", to, scenario, verbose=verbose)
        if verbose:
            r["lines"] = lines
        return r
    finally:
        if not keep_macro:
            try:
                mac.unlink()
            except OSError:
                pass


def reports_tail(n_lines: int = 40, which: str = "reports") -> dict[str, Any]:
    cfg = load_config()
    db = _db_dir(cfg)
    p = db / ("errors" if which == "errors" else "reports")
    txt = _read_from(p, max(0, _file_size(p) - 200_000), cfg.get("file_encoding", "cp949"))
    return {"file": str(p), "tail": "\n".join(txt.splitlines()[-n_lines:])}


# ---------------------------------------------------------------- emmebank (worker)
def bank_overview(verbose: bool = False) -> dict[str, Any]:
    w = run_worker("overview", {})
    if verbose or not w.get("ok"):
        return compact(w, verbose)
    return {
        "ok": True, "title": w.get("title"),
        "scenarios": [f"{s['number']} {s['title']}" + (" [배정결과]" if s.get("has_traffic_results") else "")
                      for s in w.get("scenarios", [])],
        "matrices": [f"{m['id']} {m['name']}: {m['description']}".replace(" : ", ": ")
                     for m in w.get("matrices", [])],
    }


def bank_scenario_attributes(scenario: int, verbose: bool = False) -> dict[str, Any]:
    w = run_worker("scenario_attributes", {"scenario": scenario})
    if verbose or not w.get("ok"):
        return compact(w, verbose)
    return {"ok": True, "scenario": f"{w['scenario']} {w['title']}",
            "extra_attributes": [f"{a['name']}({a['type'][0]}): {a['description']}" for a in w["extra_attributes"]]}


def bank_matrix_summary(matrix: str, scenario: int | None = None) -> dict[str, Any]:
    return compact(run_worker("matrix_summary", {"matrix": matrix, "scenario": scenario}))


def bank_export_links(scenario: int, attributes: list[str], out_csv: str, only_nonzero: str = "") -> dict[str, Any]:
    return compact(run_worker("export_links", {"scenario": scenario, "attributes": attributes,
                                               "out_csv": out_csv, "only_nonzero": only_nonzero}, timeout=1800))


def bank_export_matrix(matrix: str, out_csv: str, scenario: int | None = None, only_nonzero: bool = True) -> dict[str, Any]:
    return compact(run_worker("export_matrix", {"matrix": matrix, "out_csv": out_csv, "scenario": scenario,
                                                "only_nonzero": only_nonzero}, timeout=1800))


def bank_set_matrix_info(items: list[dict[str, str]], verbose: bool = False) -> dict[str, Any]:
    w = run_worker("set_matrix_info", {"items": items}, timeout=600)
    if verbose or not w.get("ok"):
        return compact(w, verbose)
    return {"ok": True, "changed": [f"{c['id']} {c['after']['name']}: {c['after']['description']}"
                                    for c in w.get("changed", [])]}


def modeller_run_tool(namespace: str, spec_json: str = "", kwargs_json: str = "",
                      scenario: int | None = None, timeout_s: int = 3600, verbose: bool = False) -> dict[str, Any]:
    if namespace.startswith("bank:"):
        return compact(run_worker(namespace[5:], json.loads(kwargs_json) if kwargs_json else {}, timeout=timeout_s),
                       verbose)
    if not load_config().get("allow_modeller_tool", True):
        return {"ok": False, "error": "config에서 allow_modeller_tool=false"}
    payload = {"namespace": namespace, "spec": json.loads(spec_json) if spec_json else None,
               "kwargs": json.loads(kwargs_json) if kwargs_json else {}, "scenario": scenario}
    return compact(run_worker("run_tool", payload, timeout=timeout_s), verbose)


def worker_check(verbose: bool = False) -> dict[str, Any]:
    return compact(run_worker("env_check", {}, timeout=300), verbose)


def api_doc(targets: list[str] | None = None) -> dict[str, Any]:
    return compact(run_worker("api_doc", {"targets": targets or []}, timeout=300))


# ---------------------------------------------------------------- 2026-11-25 추가
def exec_python(code: str = "", code_file: str = "", scenario: int | None = None, params: dict | None = None,
                refresh: bool = True, timeout_s: int = 3600, verbose: bool = False) -> dict[str, Any]:
    """Desktop에 붙은 상태로 임의 파이썬 실행. 전역: desktop, modeller, emmebank, scenario, params, log.
    result 변수에 넣은 값을 돌려준다. 긴 작업은 code_file(스크립트 파일)로."""
    if not load_config().get("allow_modeller_tool", True):
        return {"ok": False, "error": "config에서 allow_modeller_tool=false"}
    payload = {"code": code, "code_file": code_file, "scenario": scenario, "params": params or {}, "refresh": refresh}
    return compact(run_worker("exec_python", payload, timeout=timeout_s), verbose)


def network_summary(scenario: int) -> dict[str, Any]:
    return compact(run_worker("network_summary", {"scenario": scenario}, timeout=900))


def bank_export_nodes(scenario: int, out_csv: str, attributes: list[str] | None = None) -> dict[str, Any]:
    return compact(run_worker("export_nodes", {"scenario": scenario, "out_csv": out_csv,
                                               "attributes": attributes or []}, timeout=1800))


# ---------------------------------------------------------------- 작업 보고서 (2026-12-05)
def work_report(since: str = "", until: str = "", out_md: str = "") -> dict[str, Any]:
    """logs/ 기록으로 작업 보고서 md 1개를 만든다. worklog_report.py(표준 라이브러리만 사용)를 그대로 실행하며
    AI가 쓰는 문장은 없다. EMME Desktop이 꺼져 있어도 된다."""
    script = ROOT / "worklog_report.py"
    if not script.exists():
        return {"ok": False, "error": f"{script} 가 없습니다."}
    if not out_md:
        tag = "_".join(x for x in (since, until) if x) or "전체"
        tag = re.sub(r"[^0-9A-Za-z가-힣_-]", "", tag.replace("T", "_").replace(":", ""))
        (ROOT / "reports").mkdir(exist_ok=True)
        out_md = str(ROOT / "reports" / f"작업보고_{tag}.md")
    cmd = [sys.executable, "-I", str(script), str(LOG_DIR), "--out", out_md]
    if since:
        cmd += ["--since", since]
    if until:
        cmd += ["--until", until]
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    p = subprocess.run(cmd, capture_output=True, timeout=300, env=env,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    out = p.stdout.decode("utf-8", errors="replace").strip()
    res: dict[str, Any] = {"ok": p.returncode == 0, "report": out_md, "summary": out.splitlines()[-1] if out else ""}
    if p.returncode != 0:
        res["error"] = p.stderr.decode("utf-8", errors="replace")[-1500:]
    return res
