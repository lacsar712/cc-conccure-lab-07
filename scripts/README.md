# conccure-07 · 龄期冲正（甲/乙路径）核验脚本与证据索引

本目录存放任务要求的三个可执行核验脚本、一键 live  runner，以及 TDD 红/绿与变异
证据日志。所有脚本仅用 Python 标准库（HTTP 模式）；服务直连对账模式需要
`PYTHONPATH=/workspace/backend`。

## 一键 live 核验（推荐）

```bash
bash /workspace/scripts/run_live_checks.sh
```

它会：用 `/tmp/ccvenv/bin/python`（无则回退系统 python3）在 `127.0.0.1:14200`
启动 Sanic（`CONCCURE_DATA=/tmp/cc-live-data` 全新临时库、
`LAB_FRONTEND=/workspace/frontend`、`PYTHONPATH=/workspace/backend`），等待
`/login` 就绪后依次执行 ① 并发双会话冲正 ② HTTP 跨表对账 ③ 五页顺序+甲乙端到端
④ 服务直连对账（含原生 SQL JOIN），日志写入 `live-logs/`，结束自动停服。
本次最终运行：**runner 退出码 0，race 16 项断言全过，five-pages 59/59，两处对账
均 balanced=true**（末次完整控制台见 `live_run_final.log`；首轮排障控制台 `live_run_console.log`；分阶段日志在 `live-logs/`）。

## 三个脚本

| 脚本 | 任务对应交付物 | 用法 | 退出码 |
|---|---|---|---|
| `correction_race.py` | 冲正并发双请求脚本·双会话 | `python3 scripts/correction_race.py [--base-url http://127.0.0.1:14200] [--user-a…]`（参数见 `--help`；`--user-b` 可指定第二账号，默认同账号两次登录得两个独立 token） | 0 至多一路成功且三账不变量成立；1 失败；2 连接/登录致命错误 |
| `reconcile_correction.py` | 凭证与原日边跨表联查双写对账 | 服务直连：`python3 scripts/reconcile_correction.py --data-dir /tmp/cc-live-data [--json]`；HTTP：`python3 scripts/reconcile_correction.py --base-url http://127.0.0.1:14200` | 0 balanced；1 不平；2 连接失败 |
| `verify_five_pages.py` | 五页 龄期台账→报告签发→同条件养护→强度评定→试块浇筑 + 甲乙全链 | `python3 scripts/verify_five_pages.py [--base-url …]` | 0 全部检查通过；1 有失败；2 服务未就绪/登录失败 |

脚本产物：`race_result.json`、`five_pages_result.json`（最近一次运行的结构化结果）。

## TDD 红→绿与变异证据

- `red_run_1.log` —— 三个测试文件在实现前收集即红：
  `ImportError: cannot import name 'age_corr' from 'services'`（须先红，见红后才改）。
- `run_2.log` / `run_3.log` —— 夹具引导问题与首轮 5 个失败（含缺回写夹具复现）。
- `run_4.log` —— 实现完成后 **16 passed**（alpha 7 + beta 5 + race 4）。
- `half_fix_third_red.log` —— `test_half_fix_voucher_without_writeback_four_surfaces_same_code`
  单独通过：静态「只开凭证不回写原日边」夹具下，台账列表/详情/凭证附页/原日明细
  四表面同码 `AGE_CORR_NO_DAY_EDGE`，`cure_gate` 挂红、报告签发同码拒绝。
- `mutation_voucher_only.log` —— 变异獠牙检查：临时把 `voucher_completeness`
  改成「凭证存在即三腿齐」（模拟禁止的单点假修），alpha 套件立即
  `1 failed, 6 passed`，失败点正是四表面同码断言
  `assert None == 'AGE_CORR_NO_DAY_EDGE'`；变异已还原（grep `MUTATION-TEETH` 无残留）。
- `run_5_full.log` / `run_6_final.log` —— 全量 `pytest tests/`：**18 passed in ~10s**
  （16 冲正用例 + 既有 `test_seed`、`test_main_chain` 2 个）。

测试命令（本机系统 python3 无 pytest/sanic，使用已建 venv）：

```bash
PYTHONPATH=/workspace/backend:/workspace/tests /tmp/ccvenv/bin/python -m pytest /workspace/tests/ -q
```

## 后端契约速览（单一域模块 `backend/services/age_corr.py`）

- 甲路径 `POST /api/ages/corrections`：一个 `BEGIN IMMEDIATE` 事务内
  改现行 → 开凭证 → 回写原日边 → 沉只读归档 → 提交前联查三腿；
  缺凭证 `AGE_CORR_NO_VOUCHER`、缺回写 `AGE_CORR_NO_DAY_EDGE` 一律 ROLLBACK。
- 乙路径 `POST /api/ages/shadow-corrections`（票轨+账轨双写，正式账零改）→
  `POST /api/ages/shadow-corrections/<no>/promote`（双轨对账后复用甲路径三腿升正）。
- 四表面同码读口：`GET /api/ages`（列表行 `corr_code`）、
  `GET /api/ages/detail/<id>`、`GET /api/ages/corrections/<vno>`（凭证附页）、
  `GET /api/ages/day-edges?age_no=`（原日明细）；报告侧
  `GET /api/reports/correction-read?age_no=` 与 `POST /api/reports/<id>/sign`；
  门闩 `GET /api/gate/snapshot` 的 `correction_gate`；对账
  `GET /api/ages/corrections/reconcile`。
- 并发：`BEGIN IMMEDIATE` + `expect_days` 乐观旧值 + 同值重复冲正拦截 +
  UNIQUE 约束 → 同龄期键双冲正至多一路成功，败者 `AGE_CORR_CONTENDED`。
