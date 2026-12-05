# -*- coding: utf-8 -*-
"""
EMME 내장 Python에서만 실행되는 작업자 (attach 전용).
    <emme python.exe> emme_worker.py in.json out.json
    <emme python.exe> emme_worker.py --serve <idle_s>      (상주 모드)

사용자가 켜 둔 EMME Desktop에 inro.emme.desktop.app.connect()로 붙어서,
그 Desktop의 Modeller / Data Bank로만 작업한다. Desktop을 새로 띄우거나 닫지 않는다.
Desktop이 꺼져 있으면 연결 단계에서 실패하고 아무것도 하지 않는다.

2026-11-25
- 상주 모드 교착 수정: 요청 처리 중에는 stdin을 읽지 않는다(Windows 파이프 핸들 교착).
- exec_python: Desktop/Modeller/emmebank를 쓰는 임의 파이썬 코드 실행 (result 변수로 결과 반환)
- export_nodes, network_summary 추가
"""
from __future__ import print_function

import io
import json
import os
import sys
import time
import traceback

_PROG = {"path": None, "t0": time.time()}
_CTX = {}

# Prompt 이름 -> Network API 이름
ALIAS = {
    "len": "length", "length": "length",
    "volau": "auto_volume", "timau": "auto_time", "volad": "additional_volume",
    "volax": "aux_transit_volume",
    "lan": "num_lanes", "vdf": "volume_delay_func", "type": "type",
    "ul1": "data1", "ul2": "data2", "ul3": "data3",
    # node
    "lab": "label", "xi": "x", "yi": "y",
    "ui1": "data1", "ui2": "data2", "ui3": "data3",
}


def log(msg):
    p = _PROG["path"]
    if not p:
        return
    try:
        if not isinstance(msg, type(u"")):
            msg = msg.decode("utf-8", "replace")
        with io.open(p, "a", encoding="utf-8") as f:
            f.write(u"[%6.1fs] %s\n" % (time.time() - _PROG["t0"], msg))
    except Exception:
        pass


def _s(obj, attr):
    """EMME 문자열 속성을 안전하게 읽는다 (cp949로 못 읽는 UTF-8 설명 등)."""
    try:
        return getattr(obj, attr)
    except UnicodeDecodeError as ex:
        try:
            return ex.object.decode("utf-8")
        except Exception:
            return u"<decode error>"
    except Exception as ex:  # noqa
        return u"<error %r>" % (ex,)


def _jsonable(v):
    try:
        json.dumps(v)
        return v
    except Exception:
        return json.loads(json.dumps(v, default=str))


# --------------------------------------------------------------- 연결
def _connect(args):
    if "desktop" in _CTX:
        return _CTX["desktop"], _CTX["modeller"]
    log("import inro.emme.desktop.app")
    import inro.emme.desktop.app as _app
    port = int(args.get("desktop_port") or 0)
    tries = []
    if port:
        tries.append(("connect(port=%d)" % port, lambda: _app.connect(port=port)))
    tries.append(("connect()", lambda: _app.connect()))
    desktop, last = None, None
    for name, fn in tries:
        try:
            log("try " + name)
            desktop = fn()
            log("connected via " + name)
            break
        except Exception as ex:  # noqa
            last = ex
            log("%s failed: %r" % (name, ex))
    if desktop is None:
        raise RuntimeError(
            "EMME Desktop에 연결하지 못했습니다. Desktop이 켜져 있고 프로젝트가 열려 있는지, "
            "원격 연결이 허용되어 있는지 확인하세요. last=%r" % (last,))
    log("import inro.modeller")
    import inro.modeller as _m
    try:
        modeller = _m.Modeller(desktop)
    except Exception as ex:  # noqa
        log("Modeller(desktop) failed: %r, retry Modeller()" % (ex,))
        modeller = _m.Modeller()
    log("modeller ready")
    _CTX["desktop"], _CTX["modeller"] = desktop, modeller
    return desktop, modeller


def _refresh(desktop):
    """작업 후 Desktop 화면을 Data Bank와 맞춘다 ('not synchronized' 대화상자 방지)."""
    for name in ("refresh_data", "refresh"):
        fn = getattr(desktop, name, None)
        if fn is None:
            continue
        try:
            fn()
            log("desktop.%s() ok" % name)
            return name
        except Exception as ex:  # noqa
            log("desktop.%s() failed: %r" % (name, ex))
    return None


def _bank(args):
    _, m = _connect(args)
    return m.emmebank


def _bank_dir(eb):
    return os.path.dirname(eb.path)


def _scen(eb, n):
    sc = eb.scenario(int(n))
    if sc is None:
        raise ValueError("scenario %s not found" % n)
    return sc


def _project_path(desktop):
    for getter in (
        lambda d: d.project_file_name(),
        lambda d: d.project.path,
        lambda d: d.project_path(),
    ):
        try:
            v = getter(desktop)
            if v:
                return v
        except Exception:
            pass
    return ""


# --------------------------------------------------------------- commands
def cmd_env_check(args):
    out = {"python": sys.version, "executable": sys.executable}
    log("import inro")
    import inro.emme.database.emmebank as e
    out["inro_path"] = os.path.dirname(e.__file__)
    out.update(cmd_ping(args))
    return out


def cmd_ping(args):
    desktop, m = _connect(args)
    eb = m.emmebank
    out = {"emmebank_path": eb.path, "database_dir_open": _bank_dir(eb), "bank_title": _s(eb, "title"),
           "project_path": _project_path(desktop)}
    try:
        out["primary_scenario"] = m.scenario.number
    except Exception:
        pass
    try:
        out["scenario_count"] = len(list(eb.scenarios()))
    except Exception:
        pass
    return out


def cmd_overview(args):
    eb = _bank(args)
    dims = {}
    try:
        dims = dict(eb.dimensions)
    except Exception:
        pass
    scens = []
    for s in eb.scenarios():
        d = {"number": s.number, "title": _s(s, "title")}
        for a in ("has_traffic_results", "has_transit_results"):
            try:
                d[a] = bool(getattr(s, a))
            except Exception:
                pass
        scens.append(d)
    mats = [{"id": m.id, "name": _s(m, "name"), "description": _s(m, "description")} for m in eb.matrices()]
    return {"title": _s(eb, "title"), "dimensions": dims, "scenarios": scens, "matrices": mats}


def cmd_scenario_attributes(args):
    eb = _bank(args)
    sc = _scen(eb, args["scenario"])
    attrs = [{"name": a.name, "type": a.type, "description": _s(a, "description")} for a in sc.extra_attributes()]
    return {"scenario": sc.number, "title": _s(sc, "title"), "extra_attributes": attrs}


def _matrix_array(eb, mid, scenario):
    m = eb.matrix(mid)
    if m is None:
        raise ValueError("matrix %s not found" % mid)
    try:
        arr = m.get_numpy_data(scenario) if scenario is not None else m.get_numpy_data()
    except TypeError:
        arr = m.get_numpy_data()
    return m, arr


def cmd_matrix_summary(args):
    eb = _bank(args)
    m, arr = _matrix_array(eb, args["matrix"], args.get("scenario"))
    return {"id": m.id, "name": _s(m, "name"), "description": _s(m, "description"),
            "shape": list(arr.shape), "sum": float(arr.sum()), "min": float(arr.min()),
            "max": float(arr.max()), "nonzero": int((arr != 0).sum())}


def cmd_export_matrix(args):
    eb = _bank(args)
    sc_id = args.get("scenario")
    m, arr = _matrix_array(eb, args["matrix"], sc_id)
    sc = eb.scenario(int(sc_id)) if sc_id is not None else list(eb.scenarios())[0]
    zones = list(sc.zone_numbers)
    n = 0
    with io.open(args["out_csv"], "w", encoding="utf-8") as f:
        if arr.ndim == 2:
            f.write(u"o,d,value\n")
            for i, zo in enumerate(zones):
                row = arr[i]
                for j, zd in enumerate(zones):
                    v = float(row[j])
                    if args.get("only_nonzero", True) and v == 0:
                        continue
                    f.write(u"%d,%d,%r\n" % (zo, zd, v))
                    n += 1
        else:
            f.write(u"zone,value\n")
            for i, z in enumerate(zones):
                f.write(u"%d,%r\n" % (z, float(arr.flat[i])))
                n += 1
    return {"out_csv": args["out_csv"], "rows": n, "matrix": m.id}


def _fmt(v):
    if hasattr(v, "__iter__") and not isinstance(v, (type(u""), str)):
        try:
            return u"".join(sorted(getattr(x, "id", u"%s" % x) for x in v))
        except Exception:
            pass
    if hasattr(v, "id") and not isinstance(v, (int, float)):
        return u"%s" % v.id
    return u"%s" % (v,)


def cmd_export_links(args):
    eb = _bank(args)
    sc = _scen(eb, args["scenario"])
    log("load network of scenario %s" % sc.number)
    net = sc.get_partial_network(["LINK"], include_attributes=True)
    req = args["attributes"]
    names = [ALIAS.get(a, a) for a in req]
    flt = args.get("only_nonzero") or ""
    flt = ALIAS.get(flt, flt)
    n = 0
    with io.open(args["out_csv"], "w", encoding="utf-8") as f:
        f.write(u",".join([u"inode", u"jnode"] + [u"%s" % a for a in req]) + u"\n")
        for ln in net.links():
            if flt and not ln[flt]:
                continue
            vals = [_fmt(ln[nm]) for nm in names]
            f.write(u"%d,%d," % (ln.i_node.number, ln.j_node.number) + u",".join(vals) + u"\n")
            n += 1
    return {"out_csv": args["out_csv"], "rows": n, "scenario": sc.number}


def cmd_export_nodes(args):
    """노드 속성을 CSV로. attributes 예: ["x","y","label","is_centroid","@xxx"]"""
    eb = _bank(args)
    sc = _scen(eb, args["scenario"])
    net = sc.get_partial_network(["NODE"], include_attributes=True)
    req = args.get("attributes") or ["x", "y", "label", "is_centroid"]
    names = [ALIAS.get(a, a) for a in req]
    n = 0
    with io.open(args["out_csv"], "w", encoding="utf-8") as f:
        f.write(u",".join([u"node"] + req) + u"\n")
        for nd in net.nodes():
            vals = []
            for nm in names:
                if nm == "is_centroid":
                    vals.append(u"%d" % int(nd.is_centroid))
                else:
                    vals.append(_fmt(nd[nm]).replace(u",", u" "))
            f.write(u"%d," % nd.number + u",".join(vals) + u"\n")
            n += 1
    return {"out_csv": args["out_csv"], "rows": n, "scenario": sc.number}


def cmd_network_summary(args):
    """시나리오의 모드/차량/노드·링크 수/노선 수 요약."""
    eb = _bank(args)
    sc = _scen(eb, args["scenario"])
    net = sc.get_network()
    modes = []
    for md in net.modes():
        d = {"id": md.id, "type": md.type, "description": _s(md, "description")}
        for a in ("speed", "speed_by_length"):
            try:
                d[a] = md[a]
            except Exception:
                pass
        modes.append(d)
    vehs = []
    for v in net.transit_vehicles():
        vehs.append({"id": v.number, "mode": v.mode.id, "description": _s(v, "description"),
                     "seated_capacity": v.seated_capacity, "total_capacity": v.total_capacity})
    lines_by_mode = {}
    for ln in net.transit_lines():
        lines_by_mode[ln.mode.id] = lines_by_mode.get(ln.mode.id, 0) + 1
    link_modes = {}
    for lk in net.links():
        k = u"".join(sorted(m.id for m in lk.modes))
        link_modes[k] = link_modes.get(k, 0) + 1
    return {"scenario": sc.number, "title": _s(sc, "title"),
            "nodes": sum(1 for _ in net.nodes()), "centroids": sum(1 for _ in net.centroids()),
            "links": sum(1 for _ in net.links()), "modes": modes, "transit_vehicles": vehs,
            "transit_lines_by_mode": lines_by_mode, "link_mode_sets": link_modes}


def cmd_exec_python(args):
    """임의 파이썬 코드 실행. 전역: desktop, modeller, emmebank, scenario, params, log, inro.
    코드에서 result 변수에 dict/list/값을 넣으면 그대로 돌려준다. print 출력은 stdout으로 반환."""
    desktop, m = _connect(args)
    eb = m.emmebank
    os.chdir(_bank_dir(eb))
    code = args.get("code") or ""
    if args.get("code_file"):
        with io.open(args["code_file"], "r", encoding="utf-8") as f:
            code = f.read()
    sc_no = args.get("scenario")
    sc = _scen(eb, sc_no) if sc_no is not None else m.scenario
    import inro  # noqa
    g = {"__name__": "__mcp__", "desktop": desktop, "modeller": m, "emmebank": eb, "scenario": sc,
         "params": args.get("params") or {}, "log": log, "inro": inro, "json": json, "result": None}
    buf = io.StringIO()
    old = sys.stdout
    sys.stdout = buf
    try:
        exec(compile(code, "<mcp_exec>", "exec"), g)
    finally:
        sys.stdout = old
    out = {"result": _jsonable(g.get("result"))}
    s = buf.getvalue()
    if s:
        out["stdout"] = s if len(s) < 20000 else u"...(앞부분 생략)...\n" + s[-20000:]
    if args.get("refresh", True):
        out["refreshed"] = _refresh(desktop)
    return out


def cmd_run_macro(args):
    desktop, m = _connect(args)
    os.chdir(_bank_dir(m.emmebank))
    tool = m.tool("inro.emme.prompt.run_macro")
    macro = args["macro"]
    margs = args.get("macro_args") or ""
    log("run_macro %s %s" % (macro, margs))
    attempts = [
        ("macro_name/macro_arguments", lambda: tool(macro_name=macro, macro_arguments=margs)),
        ("positional", lambda: tool(macro, margs)),
        ("macro_name/macro_args", lambda: tool(macro_name=macro, macro_args=margs)),
    ]
    last = None
    for name, fn in attempts:
        try:
            r = fn()
            log("run_macro finished (%s)" % name)
            text = r if isinstance(r, type(u"")) else repr(r)
            return {"log": text, "call_style": name, "refreshed": _refresh(desktop)}
        except TypeError as ex:
            last = ex
            log("call style %s rejected: %r" % (name, ex))
    try:
        import inspect
        sig = str(inspect.signature(tool.__call__))
    except Exception:
        sig = "(unknown)"
    raise TypeError("run_macro 호출 형식을 맞추지 못했습니다. signature=%s, last=%r" % (sig, last))


def cmd_run_tool(args):
    ns = args.get("namespace") or ""
    if ns.startswith("bank:"):  # worker 명령 직접 호출 (kwargs가 인자)
        sub = dict(args.get("kwargs") or {})
        sub["desktop_port"] = args.get("desktop_port")
        return COMMANDS[ns[5:]](sub)
    desktop, m = _connect(args)
    os.chdir(_bank_dir(m.emmebank))
    tool = m.tool(args["namespace"])
    kw = dict(args.get("kwargs") or {})
    spec = args.get("spec")
    sc_no = args.get("scenario")
    sc = _scen(m.emmebank, sc_no) if sc_no is not None else m.scenario
    log("run tool %s on scenario %s" % (args["namespace"], getattr(sc, "number", "?")))
    buf = io.StringIO()
    old = sys.stdout
    sys.stdout = buf
    try:
        if spec is not None:
            r = tool(spec, scenario=sc, **kw)
        else:
            r = tool(**kw)
    finally:
        sys.stdout = old
    out = {"result": _shrink(_jsonable(r), bool(args.get("full_result"))), "refreshed": _refresh(desktop)}
    if buf.getvalue():
        out["stdout"] = buf.getvalue()[-5000:]
    return out


def _shrink(res, full=False):
    """툴 결과를 짧게: zone_summaries 같은 목록은 빼고, 긴 트랜잭션 로그는 요약 줄만 남긴다.
    전체가 필요하면 kwargs가 아닌 상위 args의 full_result=True."""
    if full:
        return res
    if isinstance(res, dict):
        o = {}
        for k, v in res.items():
            if isinstance(v, list) and len(v) > 20:
                o[k + "_count"] = len(v)
                o[k + "_head"] = v[:2]
            else:
                o[k] = v
        return o
    if isinstance(res, (type(u""), str)) and len(res) > 3000:
        keep = [ln for ln in res.splitlines() if any(t in ln for t in (
            "records", "error", "Error", "initialized", "added", "processed", "skipped", "warning", "Warning"))]
        return u"\n".join(keep[-40:]) + u"\n...(요약됨: 전체 %d자)" % len(res)
    return res


def cmd_api_doc(args):
    """inro API 문서 확인용 (Desktop 연결 없이)."""
    import inspect
    import importlib
    out = {}
    for target in args.get("targets") or ["inro.emme.desktop.app.connect", "inro.emme.desktop.app.start_dedicated"]:
        mod_name, _, attr = target.rpartition(".")
        try:
            obj = getattr(importlib.import_module(mod_name), attr)
            try:
                sig = str(inspect.signature(obj))
            except Exception:
                sig = ""
            out[target] = {"signature": sig, "doc": inspect.getdoc(obj) or ""}
        except Exception as ex:  # noqa
            try:
                mod = importlib.import_module(target)
                out[target] = {"members": [n for n in dir(mod) if not n.startswith("_")],
                               "doc": (inspect.getdoc(mod) or "")[:3000]}
            except Exception as ex2:  # noqa
                out[target] = {"error": "%r / %r" % (ex, ex2)}
    return out


def cmd_set_matrix_info(args):
    """매트릭스 이름/설명만 바꾼다(값은 그대로). items: [{"id":"mf10","name":"...","description":"..."}]"""
    desktop, m = _connect(args)
    eb = m.emmebank
    items = args.get("items") or []
    # 이름 중복을 피하려고 먼저 바꿀 대상의 이름을 비운다
    mats = {}
    for it in items:
        mx = eb.matrix(it["id"])
        if mx is None:
            raise ValueError("matrix %s not found" % it["id"])
        mats[it["id"]] = mx
    for it in items:
        if "name" in it:
            mats[it["id"]].name = u""
    done = []
    for it in items:
        mx = mats[it["id"]]
        before = {"name": _s(mx, "name"), "description": _s(mx, "description")}
        if "name" in it:
            mx.name = it["name"]
        if "description" in it:
            mx.description = it["description"]
        done.append({"id": it["id"], "before": before,
                     "after": {"name": _s(mx, "name"), "description": _s(mx, "description")}})
        log("set %s -> %s / %s" % (it["id"], it.get("name"), it.get("description")))
    return {"changed": done, "refreshed": _refresh(desktop)}


COMMANDS = {
    "set_matrix_info": cmd_set_matrix_info,
    "api_doc": cmd_api_doc,
    "env_check": cmd_env_check,
    "ping": cmd_ping,
    "overview": cmd_overview,
    "scenario_attributes": cmd_scenario_attributes,
    "matrix_summary": cmd_matrix_summary,
    "export_matrix": cmd_export_matrix,
    "export_links": cmd_export_links,
    "export_nodes": cmd_export_nodes,
    "network_summary": cmd_network_summary,
    "exec_python": cmd_exec_python,
    "run_macro": cmd_run_macro,
    "run_tool": cmd_run_tool,
}


RESP = "@@EMME_MCP_RESP@@"


def _execute(req):
    """요청 하나를 실행한다. 연결이 끊긴 것 같으면 연결을 버리고 한 번 재시도한다."""
    args = req.get("args") or {}
    _PROG["path"] = args.get("progress_log")
    _PROG["t0"] = time.time()
    log("worker cmd=%s python=%s cached_conn=%s" % (req["cmd"], sys.version.split()[0], "desktop" in _CTX))
    for attempt in (1, 2):
        try:
            res = COMMANDS[req["cmd"]](args)
            out = {"ok": True}
            out.update(res or {})
            log("done")
            return out
        except Exception as ex:  # noqa
            txt = repr(ex)
            stale = "desktop" in _CTX and any(k in txt for k in (
                "onnect", "Tcp", "Broken", "closed", "EOF", "Socket", "socket", "pipe"))
            if attempt == 1 and stale:
                log("connection looks stale (%s) -> reconnect" % txt)
                _CTX.clear()
                continue
            log("FAILED: %s" % txt)
            return {"ok": False, "error": txt, "traceback": traceback.format_exc()}


def _dump(out):
    data = json.dumps(out, ensure_ascii=True, default=str)
    return data if isinstance(data, type(u"")) else data.decode("utf-8")


def serve(idle_timeout):
    """상주 모드: stdin으로 JSON 한 줄씩 받고, RESP 접두어를 붙여 stdout으로 답한다.
    idle_timeout초 동안 요청이 없으면 종료해서 Desktop 연결을 놓아준다.

    주의(Windows): stdin 파이프에 ReadFile이 걸려 있는 동안 같은 핸들을 건드리는 다른 호출
    (inro import 중 isatty/GetFileType 등)이 교착된다. 그래서 요청 하나를 처리하는 동안에는
    다음 줄을 읽지 않도록 go 이벤트로 reader를 멈춘다."""
    import threading
    try:
        import queue
    except ImportError:  # py2
        import Queue as queue  # noqa
    q = queue.Queue()
    go = threading.Event()
    go.set()

    def reader():
        while True:
            go.wait()
            go.clear()
            line = sys.stdin.readline()
            q.put(line)
            if not line:
                return

    # 요청 처리 중 표준출력이 프로토콜을 깨지 않도록 실제 stdout을 따로 잡아 둔다
    real_out = sys.stdout

    t = threading.Thread(target=reader)
    t.daemon = True
    t.start()
    real_out.write(RESP + _dump({"ready": True, "pid": os.getpid()}) + "\n")
    real_out.flush()
    while True:
        try:
            line = q.get(timeout=idle_timeout)
        except queue.Empty:
            return  # 유휴 종료
        if not line:
            return  # stdin 닫힘
        line = line.strip()
        if not line:
            go.set()
            continue
        try:
            req = json.loads(line)
        except Exception as ex:  # noqa
            real_out.write(RESP + _dump({"ok": False, "error": "bad request: %r" % (ex,)}) + "\n")
            real_out.flush()
            go.set()
            continue
        if req.get("cmd") == "__quit__":
            return
        out = _execute(req)
        out["_rid"] = req.get("rid")
        real_out.write(RESP + _dump(out) + "\n")
        real_out.flush()
        go.set()


def main():
    if len(sys.argv) >= 2 and sys.argv[1] == "--serve":
        idle = float(sys.argv[2]) if len(sys.argv) >= 3 else 300.0
        serve(idle)
        return
    inp, outp = sys.argv[1], sys.argv[2]
    with io.open(inp, "r", encoding="utf-8") as f:
        req = json.load(f)
    out = _execute(req)
    with io.open(outp, "w", encoding="utf-8") as f:
        f.write(_dump(out))


if __name__ == "__main__":
    main()
