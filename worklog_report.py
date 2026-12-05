#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""EMME MCP 작업 기록 -> 보고서 md 파일 1개.  AI를 거치지 않는다. 표준 라이브러리만 쓴다.

사용:
  python3 -I worklog_report.py <logs 폴더> --out 보고서.md [--since 2026-11-25] [--until 2026-11-26T06:00]

읽는 기록
  audit.jsonl           (2026-12-05부터) 호출마다 입력, 결과 숫자, 바뀐 파일
  worker_*.log          (그 이전) 명령 이름, 대상 툴, 성공/실패, 오류 원문만 있음
규칙
  - 기록에 있는 값만 옮긴다. 계산은 개수 세기뿐이다.
  - 모든 줄에 근거 번호 [E#]를 달고, 맨 아래 부록에 그 번호의 기록 원문(파일명:줄번호)을 붙인다.
  - 같은 입력이면 항상 같은 문서가 나온다 (생성 시각 한 줄만 다르다).
"""
import argparse, datetime as dt, glob, hashlib, io, json, os, re, sys

# ---------------------------------------------------------------- 근거 번호
EVID = []
_seen = {}


def cite(path, line, text):
    key = (os.path.basename(path), line)
    if key not in _seen:
        EVID.append((key[0], line, text.strip()[:300]))
        _seen[key] = "E%d" % len(EVID)
    return _seen[key]


def sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def when(s):
    for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M", "%Y-%m-%d", "%Y%m%d_%H%M%S"):
        try:
            return dt.datetime.strptime(s, fmt)
        except (ValueError, TypeError):
            pass
    return None


def lines_of(path):
    with io.open(path, encoding="utf-8", errors="replace") as f:
        return f.read().splitlines()


# ---------------------------------------------------------------- 기록 읽기
def read_audit(path, keep):
    """audit.jsonl 한 줄 = 호출 1건"""
    calls, used_logs = [], set()
    for n, raw in enumerate(lines_of(path), 1):
        if not raw.strip():
            continue
        try:
            r = json.loads(raw)
        except ValueError:
            continue
        t = when(r.get("start"))
        if not keep(t):
            continue
        inp, res = r.get("input") or {}, r.get("result") or {}
        target = inp.get("namespace") or inp.get("code_file") or inp.get("macro") or ""
        nums = {}
        inner = res.get("result") if isinstance(res.get("result"), dict) else res
        summ = inner.get("summary") if isinstance(inner, dict) else None
        if isinstance(summ, dict):
            for k in ("total_demand", "assigned_demand", "not_assigned_demand", "aux_transit_only_demand",
                      "total_boardings"):
                if k in summ:
                    nums[k] = summ[k]
        for k in ("sum", "nonzero", "rows"):
            if isinstance(res.get(k), (int, float)):
                nums[k] = res[k]
        txt = json.dumps(res, ensure_ascii=False)
        for m in re.finditer(r"(\d+) (node|link|line|matrix) records (?:read|processed)[^,]*,? ?error count=\s*(\d+)", txt):
            nums["%s 레코드" % m.group(2)] = int(m.group(1))
            nums["%s 오류" % m.group(2)] = int(m.group(3))
        calls.append({"t": t, "cmd": r.get("cmd"), "target": target, "scenario": inp.get("scenario"),
                      "ok": r.get("ok"), "error": r.get("error"), "nums": nums,
                      "files": r.get("files_changed") or [], "ev": cite(path, n, raw), "src": "audit"})
        if r.get("progress_log"):
            used_logs.add(os.path.basename(r["progress_log"]))
    return calls, used_logs


NAME = re.compile(r"worker_(\d{8}_\d{6})_([a-z_]+?)(?:_[0-9a-f]{4})?\.log$")


def read_worker_log(path, keep):
    """worker_*.log 1개 = 호출 1건. 'done' 줄이 있으면 성공, 'FAILED:' 줄이 있으면 실패, 둘 다 없으면 미기록."""
    m = NAME.match(os.path.basename(path))
    if not m:
        return None
    t = when(m.group(1))
    if not keep(t):
        return None
    L = lines_of(path)
    c = {"t": t, "cmd": m.group(2), "target": "", "scenario": None, "ok": None, "error": None, "nums": {},
         "files": [], "ev": None, "src": "worker_log"}
    pick = (1, L[0] if L else "(빈 파일)")          # 근거 줄: 결과 줄(done/FAILED)이 있으면 그 줄
    for n, ln in enumerate(L, 1):
        body = re.sub(r"^\[\s*[\d.]+s\]\s*", "", ln)
        mt = re.match(r"run tool (\S+) on scenario (\S+)", body)
        if mt:
            c["target"], c["scenario"] = mt.group(1), mt.group(2)
            c["pending_tool"] = (path, n, ln)        # 어떤 툴인지 보여주는 줄도 근거로
        if body.startswith("FAILED:"):
            c["ok"], c["error"], pick = False, body[7:].strip(), (n, ln)
        elif body.strip() == "done":
            c["ok"], pick = True, (n, ln)
    c["pending"] = (path,) + pick                   # 기간 필터를 통과한 뒤 순서대로 번호를 붙인다
    return c


# ---------------------------------------------------------------- 문서 쓰기
def fmt_num(v):
    return ("{:,.2f}".format(v).rstrip("0").rstrip(".")) if isinstance(v, float) else "{:,}".format(v)


def short(target):
    """툴 이름은 마지막 마디(standard_transit_assignment), 스크립트는 파일명(my_script.py)"""
    if not target:
        return "-"
    t = target.replace("\\", "/").split("/")[-1]
    return t if t.endswith((".py", ".mac", ".in")) else t.split(".")[-1]


def main():
    try:                                    # -I 모드에선 PYTHONIOENCODING이 무시되므로 직접 UTF-8로
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass
    ap = argparse.ArgumentParser()
    ap.add_argument("logs")
    ap.add_argument("--out", required=True)
    ap.add_argument("--since")
    ap.add_argument("--until")
    a = ap.parse_args()
    t0, t1 = when(a.since), when(a.until)

    def keep(t):
        return t is None or ((not t0 or t >= t0) and (not t1 or t <= t1))

    calls, used, inputs = [], set(), []
    ap_ = os.path.join(a.logs, "audit.jsonl")
    if os.path.exists(ap_):
        c, used = read_audit(ap_, keep)
        calls += c
        inputs.append(ap_)
    for p in sorted(glob.glob(os.path.join(a.logs, "worker_*.log"))):
        if os.path.basename(p) in used:
            continue
        c = read_worker_log(p, keep)
        if c:
            calls.append(c)
            inputs.append(p)
    calls.sort(key=lambda c: c["t"] or dt.datetime.min)
    for c in calls:                                  # 시간순으로 근거 번호 부여
        refs = []
        if c.get("pending_tool"):
            refs.append(cite(*c.pop("pending_tool")))
        if c.get("pending"):
            refs.append(cite(*c.pop("pending")))
        if refs:
            c["ev"] = "][".join(refs)

    ok = sum(c["ok"] is True for c in calls)
    bad = sum(c["ok"] is False for c in calls)
    unk = sum(c["ok"] is None for c in calls)
    kinds = {}
    for c in calls:
        kinds[c["cmd"]] = kinds.get(c["cmd"], 0) + 1
    old = sum(c["src"] == "worker_log" for c in calls)

    W = []
    w = W.append
    w("# EMME 작업 보고 (%s ~ %s)\n" % (calls[0]["t"].strftime("%Y-%m-%d %H:%M") if calls else "-",
                                     calls[-1]["t"].strftime("%Y-%m-%d %H:%M") if calls else "-"))
    w("> 이 문서는 `worklog_report.py`가 작업 기록에서 그대로 옮겨 만든 것이며, AI가 쓰거나 고친 문장은 없습니다.")
    w("> 모든 줄의 [E#]는 맨 아래 부록의 기록 원문(파일명:줄번호)을 가리킵니다.\n")

    w("## 1. 한눈에\n")
    w("| 항목 | 건수 |\n| --- | --- |")
    w("| 전체 호출 | %d |\n| 성공 | %d |\n| 실패 | %d |\n| 결과 기록 없음 | %d |" % (len(calls), ok, bad, unk))
    w("\n명령별: " + ", ".join("%s %d" % kv for kv in sorted(kinds.items(), key=lambda x: -x[1])) + "\n")

    # 예전 형식 exec_python 은 무엇을 실행했는지 몰라서 표에 넣지 않는다 (1절 개수, 5절에 표시)
    tools = [c for c in calls if c["cmd"] in ("run_tool", "run_macro") or c["nums"]
             or (c["src"] == "audit" and c["target"])]
    w("## 2. 실행한 작업 (시간순)\n")
    if tools:
        w("| 시각 | 명령 | 툴·스크립트 | 시나리오 | 결과 | 기록된 숫자 | 근거 |\n| --- | --- | --- | --- | --- | --- | --- |")
        for c in tools:
            res = {True: "성공", False: "실패", None: "기록 없음"}[c["ok"]]
            nums = ", ".join("%s %s" % (k, fmt_num(v)) for k, v in c["nums"].items()) or "-"
            w("| %s | %s | %s | %s | %s | %s | [%s] |" % (c["t"].strftime("%m-%d %H:%M:%S"), c["cmd"], short(c["target"]),
                                                  c["scenario"] or "-", res, nums, c["ev"]))
    else:
        w("이 기간에 툴 실행 기록이 없습니다.")
    w("")

    w("## 3. 실패 (오류 원문 그대로)\n")
    fails = [c for c in calls if c["ok"] is False]
    for c in fails:
        w("- %s %s %s: `%s` [%s]" % (c["t"].strftime("%m-%d %H:%M:%S"), c["cmd"], short(c["target"]),
                                     (c["error"] or "").replace("`", "'"), c["ev"]))
    if not fails:
        w("실패 기록이 없습니다.")
    nores = [c for c in calls if c["ok"] is None]
    if nores:
        w("\n결과 줄(done/FAILED)이 없는 호출: " + ", ".join("%s %s [%s]" % (c["t"].strftime("%H:%M:%S"), c["cmd"], c["ev"])
                                                       for c in nores))
    w("")

    files = {}
    for c in calls:
        for f in c["files"]:
            files[f["path"]] = (f, c["ev"])
    w("## 4. 바뀐 파일\n")
    if files:
        w("| 파일 | 크기(bytes) | 수정 시각 | sha256 앞 12자리 | 근거 |\n| --- | --- | --- | --- | --- |")
        for p, (f, e) in sorted(files.items()):
            w("| %s | %s | %s | %s | [%s] |" % (p, "{:,}".format(f.get("bytes", 0)), f.get("mtime", "-"),
                                               (f.get("sha256") or "(대용량, 생략)")[:12], e))
    else:
        w("기록 없음 (2026-12-05 이전 작업은 바뀐 파일이 기록되지 않았습니다).")
    w("")

    w("## 5. 기록에 없어서 이 문서로 확인할 수 없는 것\n")
    if old:
        w("- 호출 %d건은 예전 형식 기록이라 입력값(코드·설정), 결과 숫자, 바뀐 파일이 남아 있지 않습니다." % old)
        n_exec = sum(c["src"] == "worker_log" and c["cmd"] == "exec_python" for c in calls)
        if n_exec:
            w("- 그중 exec_python %d건은 어떤 코드를 실행했는지 알 수 없습니다." % n_exec)
    else:
        w("- 해당 없음")
    w("")

    me = os.path.abspath(__file__)
    w("## 6. 다시 만들어 확인하는 방법\n")
    w("```\npython3 -I worklog_report.py <logs 폴더> --out 보고서.md%s%s\n```" %
      (" --since " + a.since if a.since else "", " --until " + a.until if a.until else ""))
    w("- 같은 기록 파일이면 이 문서와 같은 내용이 나옵니다 (아래 생성 시각만 다름).")
    w("- 생성 시각: %s" % dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    w("- 프로그램 sha256: `%s`" % sha(me))
    w("- 입력 기록 파일 %d개, 합친 sha256: `%s`\n" % (
        len(inputs), hashlib.sha256("".join(sha(p) for p in sorted(inputs)).encode()).hexdigest()))

    w("## 부록. 근거 원문\n")
    w("| 번호 | 파일:줄 | 원문 |\n| --- | --- | --- |")
    for i, (fn, ln, tx) in enumerate(EVID, 1):
        w("| E%d | %s:%d | `%s` |" % (i, fn, ln, tx.replace("|", "/").replace("`", "'")))

    with io.open(a.out, "w", encoding="utf-8") as f:
        f.write("\n".join(W) + "\n")
    print("보고서: %s (호출 %d건, 성공 %d, 실패 %d, 기록 없음 %d)" % (a.out, len(calls), ok, bad, unk))


if __name__ == "__main__":
    main()
