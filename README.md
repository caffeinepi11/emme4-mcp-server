# emme4-mcp-server

EMME Desktop을 Claude에서 조작하는 MCP 서버.

## 설치

1. Python 3.10 이상에서 패키지를 설치합니다.

   ```
   python -m pip install -r requirements.txt
   ```

2. Claude 데스크톱 앱 설정 파일 `%APPDATA%\Claude\claude_desktop_config.json`의 `"mcpServers"` 안에 아래 항목을 추가합니다.

   ```json
   "emme4": {
     "command": "<python.exe 경로>",
     "args": ["<emme4-mcp-server 폴더>\\server.py"]
   }
   ```

   - `<python.exe 경로>`: 1번에서 패키지를 설치한 Python. 예: `C:\\Python311\\python.exe`
   - `<emme4-mcp-server 폴더>`: 이 저장소를 받은 폴더
   - JSON 안에서는 `\` 를 `\\` 로 두 번 씁니다.

3. `config.example.json`을 복사해 `config.json`으로 저장합니다. 경로는 비워 둬도 됩니다.
   EMME 설치 폴더는 자동으로 찾고, 프로젝트와 Data Bank 경로는 `emme_status`를 처음 부를 때 열려 있는 EMME Desktop 기준으로 채워집니다.

4. Claude 데스크톱 앱을 완전히 종료했다가 다시 켭니다.

5. EMME Desktop을 켜고 프로젝트를 연 뒤, Claude에게 `emme_status`를 실행해 달라고 해서 연결을 확인합니다.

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
