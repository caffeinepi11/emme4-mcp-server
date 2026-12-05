# -*- coding: utf-8 -*-
"""
EMME MCP server (진입점). 실제 동작은 core.py / emme_worker.py.
- core.py 내용이 바뀌면 다음 호출 때 자동으로 다시 불러온다(툴 목록이 바뀔 때만 앱 재시작).
- 모든 툴은 RESPONSE_BUDGET_S 안에 끝나면 결과를, 넘으면 job_id를 돌려준다.
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import importlib
import json
import sys
import threading
import traceback
import uuid
from pathlib import Path
from typing import Any

try:  # mcp 2.x
    from mcp.server.mcpserver import MCPServer as _Server
except Exception:  # mcp 1.x
    from mcp.server.fastmcp import FastMCP as _Server  # type: ignore

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
sys.dont_write_bytecode = True
JOB_DIR = ROOT / "jobs"
JOB_DIR.mkdir(exist_ok=True)
RESPONSE_BUDGET_S = 40
MAX_WAIT_S = 50

_core_mod = None
_core_hash = ""


def core():
    """core.py를 불러오고, 내용이 바뀌었으면 다시 불러온다."""
    global _core_mod, _core_hash
    h = hashlib.md5((ROOT / "core.py").read_bytes()).hexdigest()
    if _core_mod is None:
        import core as c  # noqa
        _core_mod, _core_hash = c, h
    elif h != _core_hash:
        _core_mod = importlib.reload(_core_mod)
        _core_hash = h
    return _core_mod


mcp = _Server("emme4", instructions=core().INSTRUCTIONS)

# core가 현재 job에 진행 로그 경로를 기록할 수 있게 하는 thread-local
_TLS = threading.local()
sys._emme_mcp_tls = _TLS  # type: ignore[attr-defined]
_JOBS: dict[str, dict[str, Any]] = {}
_EVENTS: dict[str, threading.Event] = {}
_LOCK = threading.Lock()


def _save_job(rec: dict[str, Any]) -> None:
    try:
        (JOB_DIR / f"{rec['id']}.json").write_text(
            json.dumps({k: v for k, v in rec.items() if not k.startswith("_")},
                       ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    except Exception:
        pass


def _final(rec: dict[str, Any]) -> dict[str, Any]:
    if rec["status"] == "done":
        return rec["result"]
    return {"ok": False, "error": rec.get("error"), "traceback": rec.get("traceback")}


def _run(fn_name: str, *a, **kw) -> dict[str, Any]:
    """core.fn_name을 작업 스레드에서 실행. 예산 안에 끝나면 결과, 아니면 job_id."""
    job_id = uuid.uuid4().hex[:8]
    rec: dict[str, Any] = {"id": job_id, "kind": fn_name, "status": "running",
                           "started": _dt.datetime.now().isoformat(timespec="seconds")}
    ev = threading.Event()
    with _LOCK:
        _JOBS[job_id] = rec
        _EVENTS[job_id] = ev

    def _target():
        _TLS.job = rec
        try:
            rec["result"] = getattr(core(), fn_name)(*a, **kw)
            rec["status"] = "done"
        except Exception as e:  # noqa: BLE001
            rec["status"] = "failed"
            rec["error"] = repr(e)
            rec["traceback"] = "\n".join(traceback.format_exc().strip().splitlines()[-6:])
        rec["finished"] = _dt.datetime.now().isoformat(timespec="seconds")
        _TLS.job = None
        _save_job(rec)
        ev.set()

    threading.Thread(target=_target, daemon=True).start()
    if ev.wait(RESPONSE_BUDGET_S):
        with _LOCK:  # 바로 끝난 작업은 목록에 남기지 않는다
            _JOBS.pop(job_id, None)
            _EVENTS.pop(job_id, None)
        return _final(rec)
    return {"status": "running", "job_id": job_id}


def _new_progress(rec: dict[str, Any], n: int = 8) -> str:
    """이 job의 진행 로그 중 지난번 이후 새로 생긴 줄만(최대 n줄)."""
    p = rec.get("progress_log")
    if not p:
        return ""
    try:
        data = Path(p).read_bytes()
    except OSError:
        return ""
    off = rec.get("_progress_offset", 0)
    new = data[off:].decode("utf-8", errors="replace")
    rec["_progress_offset"] = len(data)
    lines = [ln for ln in new.splitlines() if ln.strip()]
    return "\n".join(lines[-n:])


# =========================================================================== TOOLS
@mcp.tool()
def emme_status(verbose: bool = False) -> dict[str, Any]:
    """EMME Desktop 연결 여부와 열린 프로젝트/Data Bank/시나리오. 처음과 문제 생겼을 때 호출."""
    return _run("emme_status", verbose)


@mcp.tool()
def emme_configure(project: str = "", database_dir: str = "", emme_install_dir: str = "",
                   emme_python: str = "", emme_exe: str = "", file_encoding: str = "") -> dict[str, Any]:
    """config.json 설정 변경(빈 값은 유지)."""
    return _run("emme_configure", project, database_dir, emme_install_dir, emme_python, emme_exe, "",
                file_encoding)


@mcp.tool()
def prompt_run_macro(macro: str, args: str = "", scenario: int | None = None,
                     timeout_s: int = 0, verbose: bool = False) -> dict[str, Any]:
    """Database 폴더의 Prompt 매크로 실행(~<macro args). scenario 지정 시 s=N 후 실행.
    ok/issues/error_counts/output_tail로 판단, 전체는 full_log."""
    return _run("prompt_run_macro", macro, args, scenario, timeout_s, verbose)


@mcp.tool()
def prompt_run_lines(lines: list[str], scenario: int | None = None, timeout_s: int = 0,
                     keep_macro: bool = False, verbose: bool = False) -> dict[str, Any]:
    """Prompt 키 입력을 줄 목록으로 실행. ""=Enter. 예: ["batchin=mf91.in","3.11","2"]"""
    return _run("prompt_run_lines", lines, scenario, timeout_s, keep_macro, verbose)


@mcp.tool()
def job_status(job_id: str = "", wait_s: int = 0) -> dict[str, Any]:
    """job 결과. wait_s(최대 50)만큼 끝나기를 기다린다. 실행 중이면 새 진행 로그만 보여준다."""
    with _LOCK:
        if not job_id:
            return {"jobs": [f"{j['id']} {j['kind']} {j['status']}" for j in _JOBS.values()]}
        rec = _JOBS.get(job_id)
        ev = _EVENTS.get(job_id)
    if rec is None:
        p = JOB_DIR / f"{job_id}.json"
        if p.exists():
            r = json.loads(p.read_text(encoding="utf-8"))
            return r.get("result") if r.get("status") == "done" else r
        return {"ok": False, "error": "job not found"}
    if ev is not None and wait_s > 0:
        ev.wait(min(wait_s, MAX_WAIT_S))
    if rec["status"] == "running":
        return {"status": "running", "job_id": job_id, "progress": _new_progress(rec)}
    with _LOCK:
        _JOBS.pop(job_id, None)
        _EVENTS.pop(job_id, None)
    return _final(rec)


@mcp.tool()
def reports_tail(n_lines: int = 40, which: str = "reports") -> dict[str, Any]:
    """Database 폴더 reports/errors 파일 끝부분."""
    return _run("reports_tail", n_lines, which)


@mcp.tool()
def bank_overview(verbose: bool = False) -> dict[str, Any]:
    """시나리오·매트릭스 목록."""
    return _run("bank_overview", verbose)


@mcp.tool()
def bank_scenario_attributes(scenario: int, verbose: bool = False) -> dict[str, Any]:
    """시나리오의 추가속성(@...) 목록."""
    return _run("bank_scenario_attributes", scenario, verbose)


@mcp.tool()
def bank_matrix_summary(matrix: str, scenario: int | None = None) -> dict[str, Any]:
    """매트릭스 합계/최소/최대/0 아닌 칸 수. 예: "mf10"."""
    return _run("bank_matrix_summary", matrix, scenario)


@mcp.tool()
def bank_export_links(scenario: int, attributes: list[str], out_csv: str,
                      only_nonzero: str = "") -> dict[str, Any]:
    """링크 속성을 CSV로(inode,jnode,...). len/volau/timau/lan/vdf/type/ul1~3/@... 사용 가능.
    only_nonzero="@bc1"이면 그 값이 0 아닌 링크만."""
    return _run("bank_export_links", scenario, attributes, out_csv, only_nonzero)


@mcp.tool()
def bank_export_matrix(matrix: str, out_csv: str, scenario: int | None = None,
                       only_nonzero: bool = True) -> dict[str, Any]:
    """매트릭스를 o,d,value CSV로."""
    return _run("bank_export_matrix", matrix, out_csv, scenario, only_nonzero)


@mcp.tool()
def bank_set_matrix_info(items: list[dict[str, str]], verbose: bool = False) -> dict[str, Any]:
    """매트릭스 이름/설명만 변경(값 불변). items: [{"id":"mf10","name":"my_matrix","description":"..."}]"""
    return _run("bank_set_matrix_info", items, verbose)


@mcp.tool()
def modeller_run_tool(namespace: str, spec_json: str = "", kwargs_json: str = "",
                      scenario: int | None = None, timeout_s: int = 3600,
                      verbose: bool = False) -> dict[str, Any]:
    """(고급) Desktop의 Modeller 툴 호출. 예: namespace="inro.emme.matrix_calculation.matrix_calculator",
    spec_json='{"type":"MATRIX_CALCULATION","expression":"mf1*1.3","result":"mf2"}'"""
    return _run("modeller_run_tool", namespace, spec_json, kwargs_json, scenario, timeout_s, verbose)


@mcp.tool()
def worker_check(verbose: bool = False) -> dict[str, Any]:
    """EMME 내장 python/inro 확인 + Desktop 연결 확인."""
    return _run("worker_check", verbose)


@mcp.tool()
def exec_python(code: str = "", code_file: str = "", scenario: int | None = None, params: dict | None = None,
                refresh: bool = True, timeout_s: int = 3600, verbose: bool = False) -> dict[str, Any]:
    """(고급) EMME Desktop에 붙어 파이썬 실행. 전역 desktop/modeller/emmebank/scenario/params/log,
    결과는 result 변수. 긴 작업은 code_file로 스크립트 경로를 주어라."""
    return _run("exec_python", code, code_file, scenario, params, refresh, timeout_s, verbose)


@mcp.tool()
def network_summary(scenario: int) -> dict[str, Any]:
    """시나리오의 모드/차량/노드·링크 수/모드조합별 링크 수/모드별 노선 수."""
    return _run("network_summary", scenario)


@mcp.tool()
def bank_export_nodes(scenario: int, out_csv: str, attributes: list[str] | None = None) -> dict[str, Any]:
    """노드 속성을 CSV로. attributes 예: ["x","y","lab","is_centroid","ui3","@..."]"""
    return _run("bank_export_nodes", scenario, out_csv, attributes)


@mcp.tool()
def work_report(since: str = "", until: str = "", out_md: str = "") -> dict[str, Any]:
    """작업 기록(logs/)으로 보고서 md 1개 생성. 프로그램이 기록을 그대로 옮기며 AI 문장 없음.
    since/until 예: "2026-11-25", "2026-11-26T06:00". out_md 비우면 reports/작업보고_<기간>.md.
    받은 보고서 내용은 고치거나 요약을 덧붙이지 말고, 파일 경로와 summary 줄만 전달하라."""
    return _run("work_report", since, until, out_md)


if __name__ == "__main__":
    c = core()
    if not c.CONFIG_PATH.exists():
        c.save_config(c.DEFAULT_CONFIG)
    mcp.run()
