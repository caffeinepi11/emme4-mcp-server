# emme4-mcp-server

EMME Desktop을 Claude에서 조작하는 MCP 서버.

## 도구 목록

| 도구 | 설명 |
| --- | --- |
| `emme_status` | Desktop 연결 여부, 열린 프로젝트/Data Bank, 설정 |
| `emme_configure` | 설정 변경 후 저장 |
| `worker_check` | EMME 내장 Python에서 inro import 확인 + Desktop 연결 확인 |
| `prompt_run_macro(macro, args, scenario)` | Prompt 매크로 실행(`~<macro args`). 실행 후 reports/errors를 분석해 오류 건수 반환 |
| `prompt_run_lines(lines, scenario)` | Prompt 키 입력을 줄 목록으로 실행. `""`는 Enter |
| `job_status(job_id, wait_s)` | 오래 걸리는 작업의 결과 확인 |
| `reports_tail` | Database 폴더 reports / errors 파일 끝부분 |
| `bank_overview` | 시나리오·매트릭스 목록 |
| `bank_scenario_attributes` | 시나리오의 추가속성(@...) 목록 |
| `bank_matrix_summary` | 매트릭스 합계·최소·최대·0 아닌 칸 수 |
| `bank_export_links` | 링크 속성을 CSV로 |
| `bank_export_nodes` | 노드 속성을 CSV로 |
| `bank_export_matrix` | 매트릭스를 o,d,value CSV로 |
| `bank_set_matrix_info` | 매트릭스 이름/설명만 변경(값 불변) |
| `network_summary(scenario)` | 모드/차량/노드·링크 수/모드조합별 링크 수/모드별 노선 수 |
| `modeller_run_tool(namespace, spec_json, kwargs_json, scenario)` | Modeller 툴 직접 호출 |
| `exec_python(code, code_file, scenario, params)` | Desktop에 붙은 상태로 파이썬 실행. 결과는 `result` 변수 |
| `work_report(since, until)` | 작업 기록(logs/)으로 보고서 md 1개 생성. 프로그램이 기록을 그대로 옮기며 AI 문장 없음 |
