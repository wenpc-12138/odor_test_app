<div align="center">

# 三点比较式臭袋法（HJ 1262）嗅辨实验管理系统

**Odor Measurement Experiment Management System**

[![License](https://img.shields.io/badge/license-MIT-green.svg)](./LICENSE)
![Python](https://img.shields.io/badge/python-3.11%2B-blue.svg)
![Flask](https://img.shields.io/badge/flask-3.x-black.svg)

</div>

---

## 1. 简介

面向环境检测机构与监测站的**三点比较式臭袋法（HJ 1262）**嗅辨实验管理系统。覆盖实验创建、配气稀释轮次、
嗅辨员手机端作答、阈值与正解率计算、t 检验判定、校核审核、报告导出、档案归档的全流程。

## 2. 特性

- **局域网多端协同** — 单机部署，配气师在 PC 端配气，嗅辨员手机扫码作答，数据实时汇总
- **角色体系** — 系统管理员 / 配气师 / 嗅辨师 / 校核验证 / 审核 / 档案管理
- **标准算法** — 阈值计算、正解率、固定污染源 t 检验、稀释轮次规则（10→100→1000…）
- **嗅辨能力管理** — 人员档案、合格证管理、阈值嗅辨与强制选择测试、到期提醒
- **报告与导出** — PDF / Excel 报告与原始记录、操作审计日志、档案受控号
- **双运行形态** — Flask Web 服务（`run.py`）或单文件 Windows 桌面程序（`build.bat`）

## 3. 技术栈

| 层次 | 选型 |
|---|---|
| 后端 | Python 3.11、Flask 3.x、Flask-SQLAlchemy、Flask-CORS |
| 数据库 | SQLite（主库 `experiment.db`，人员/合格证/账户/选取实验为独立库） |
| 前端 | Jinja2 模板、原生 JavaScript / CSS（无构建步骤） |
| 导出 | ReportLab（PDF）、openpyxl（Excel）、qrcode（二维码） |
| 桌面壳 | pywebview（WebView2，仅打包版） |

## 4. 安装与运行

**依赖**：Python 3.11+；Windows 10/11（打包版另需 WebView2 运行时）

```bash
python -m venv .venv
.venv\Scripts\activate          # Windows
# source .venv/bin/activate      # Linux / macOS

pip install -r requirements.txt
python run.py                   # http://127.0.0.1:5000
```

首次启动自动建库并写入默认账号：

| 账号 | 密码 | 角色 |
|---|---|---|
| `admin` | `admin123` | 系统管理员 |
| `pc_operator` | `pc123` | 配气师 |
| `sniffer` | `sn123` | 嗅辨师 |

部署前请修改默认密码。

**单文件 EXE**

```bat
build.bat
```

产物位于 `dist\`。`entry.py` 为桌面启动器：检查 5000 端口防火墙规则、打开 WebView2 窗口、
轮询 `/api/health` 显示启动进度。

**数据目录**

- 开发模式：`test_instance\experiment.db`（自动创建）
- 打包模式（`ODOR_PACKAGED=1`）：可执行文件同级 `instance\`，日志在 `data\`
- 环境变量 `ODOR_DB_PATH` 可指定主库路径

**业务流转**

1. 管理员：建立嗅辨员档案、分配账号与角色、维护合格证
2. 配气师：新建实验 → 选择样品类型与嗅辨员 → 创建稀释轮次（稀释倍数 / 注入量 / 有臭气袋号）→ 开始嗅辨实验
3. 嗅辨员：同一局域网内扫码进入，逐轮作答
4. 系统：计算阈值、正解率与 t 检验结论
5. 校核 / 审核 / 档案：复核签发、导出报告、归档受控号

## 5. 目录结构

```
odor_test_app/
├── app.py                   App assembly: Flask app, config, hooks, error handlers, db.init_app
├── config.py                Configuration constants (PACKAGED_MODE, SECRET_KEY)
├── entry.py                 Desktop launcher (UAC elevation / firewall / pywebview / splash)
├── run.py                   Web server entry point
├── models.py                SQLAlchemy data models
├── db_manager.py            Standalone DB wrappers: personnel / certification / account / selection
├── calculator.py            HJ 1262 algorithms: threshold, correct-rate, t-test
├── gb_round.py              National standard dilution round rules
├── export_utils.py          PDF / Excel report and record export
├── audit_logger.py          Operation audit logging
├── logger_config.py         Logging setup and rotation
├── network_manager.py       NIC / LAN mode / hotspot management
├── seed_manager.py          Sample experiment data generator
├── init_independent_dbs.py  Initialize the standalone databases
├── common/
│   ├── auth.py              login_required / role_required / session helpers
│   ├── constants.py         Shared constants (round labels, threshold dilution sequence)
│   └── paths.py             data_dir() accessor and misc helpers
├── services/
│   ├── db_init.py           Database schema init, migrations, seed data, db readiness flag
│   ├── experiment_service.py Experiment calculation helpers (threshold, t-test, analysis)
│   └── cert_pdf.py          Sniffer certificate PDF generation
├── blueprints/
│   ├── __init__.py          BLUEPRINTS list and register_blueprints(app)
│   ├── auth.py              Login / logout / role selection / health
│   ├── admin.py             Administrator dashboard, user & experiment management
│   ├── operator.py          Gas operator workspace and experiment preparation pages
│   ├── experiment.py        Experiment rounds, start, calculate, analysis, PDF export
│   ├── mobile.py            Sniffer mobile pages and answer submission
│   ├── personnel.py         Sniffer records, personnel DB, n-butanol records
│   ├── cert.py              Sniffer certification pages, issuance, certificate DB
│   ├── sniff_test.py        Sniffer competency tests and mobile test answers
│   ├── threshold.py         Threshold sniff tests, selection tests, B4 evaluation
│   ├── network.py           NIC / hotspot / QR code / server info
│   ├── verification.py      Verification (校核) pages and APIs
│   ├── review_archive.py    Review (审核) and archive (档案) pages and APIs
│   └── audit.py             Audit log pages and APIs
├── requirements.txt         Python dependencies
├── build.bat                PyInstaller build script
├── odor_app.spec            PyInstaller spec
├── admin_manifest.xml       Windows manifest (UAC)
├── LICENSE                  MIT License
├── static/
│   ├── css/style.css        Global styles
│   └── js/personnel.js, certification.js
└── templates/               23 Jinja2 page templates
    ├── login.html           Login
    ├── admin_dashboard.html Administrator dashboard
    ├── pc_dashboard.html    Gas operator dashboard
    ├── pc_experiment.html   Experiment detail · gas preparation
    ├── mobile_*.html        Sniffer mobile pages
    ├── threshold_sniff.html Threshold sniff test
    ├── verification*.html   Verification
    ├── review*.html         Review center
    ├── archive*.html        Archive
    ├── personnel.html       Sniffer records
    ├── certification.html   Sniffer certification
    ├── control_number.html  Control number management
    ├── audit_log.html       Audit log
    └── network_panel.html, qr_modal.html
```

## 6. 许可证

[MIT License](./LICENSE)

---

## 1. Introduction

A **triangle odor bag method (HJ 1262)** olfactory panel experiment management system for
environmental testing laboratories and monitoring stations. It covers the full workflow:
experiment creation, dilution rounds, sniffer answer collection on mobile over LAN, threshold
and correct-rate computation, t-test evaluation, review and sign-off, report export, and
archiving.

## 2. Features

- **LAN multi-device collaboration** — single-host deployment; operators prepare bags on
  desktop, sniffers answer on mobile via QR code, results aggregate in real time
- **Role system** — administrator, gas operator, sniffer, verifier, reviewer, archivist
- **Standard algorithms** — threshold, correct-rate, stationary-source t-test, dilution round
  rules (10→100→1000…)
- **Competency management** — personnel records, certification, threshold and forced-choice
  tests, expiry reminders
- **Reporting & export** — PDF / Excel reports and raw records, audit log, archive control numbers
- **Two run modes** — Flask web service (`run.py`) or single-file Windows desktop app (`build.bat`)

## 3. Tech Stack

| Layer | Choice |
|---|---|
| Backend | Python 3.11, Flask 3.x, Flask-SQLAlchemy, Flask-CORS |
| Database | SQLite (`experiment.db`; personnel / certification / account / selection are separate DBs) |
| Frontend | Jinja2 templates, vanilla JavaScript / CSS (no build step) |
| Export | ReportLab (PDF), openpyxl (Excel), qrcode |
| Desktop shell | pywebview (WebView2, packaged build only) |

## 4. Installation & Usage

**Requirements**: Python 3.11+; Windows 10/11 (packaged build also needs WebView2 runtime)

```bash
python -m venv .venv
.venv\Scripts\activate          # Windows
# source .venv/bin/activate      # Linux / macOS

pip install -r requirements.txt
python run.py                   # http://127.0.0.1:5000
```

The database and default accounts are created on first start: `admin / admin123`
(administrator), `pc_operator / pc123` (gas operator), `sniffer / sn123` (sniffer).
Change these credentials before real use.

**Single-file EXE**

```bat
build.bat
```

Output goes to `dist\`. `entry.py` is the desktop launcher: it ensures the firewall rule for
port 5000, opens a WebView2 window, and shows a splash screen while polling `/api/health`.

**Data directories**

- Development: `test_instance\experiment.db` (auto-created)
- Packaged (`ODOR_PACKAGED=1`): `instance\` next to the executable, logs in `data\`
- Override the main database with `ODOR_DB_PATH`

## 5. Project Structure

See the annotated tree in section 5 of the Chinese part above — source files at the repository
root, templates in `templates/`, assets in `static/`.

## 6. License

[MIT License](./LICENSE)
