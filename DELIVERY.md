# 交付说明：口述史撤回 · 正片/预告漏修核对台

> 交付日期：2026-12-06　技术栈：Flask 3 + SQLite + 原生 HTML/Jinja + Docker Compose
> 结论：需求全部落地；自动化测试 **11/11 通过**、真实 HTTP 场景实测 **24/24 通过**、
> 页面渲染冒烟 **28/28 通过**；重复引用与“剪掉再加回”两条规定场景均已实测。

---

## 1. 需求逐条对照

| 需求 | 实现 | 关键位置 |
| --- | --- | --- |
| Flask 核对页 | Flask 应用工厂 + 3 个 HTML 页面（总览/素材/版本核对页）+ JSON API | `app/__init__.py`、`app/routes_web.py`、`app/templates/` |
| 逐次录入声画引用的原素材、起止、成片起点，均按原速 | 引用记录 `(source_id, src_start, src_end, film_start)`；原速映射斜率恒为 1：`t成片 = film_start + (t原片 − src_start)`，页面同时展示原片时长与映射后成片区间 | `app/audit.py: compute_ref_items`、`app/templates/version.html` 录入表单 |
| 标记原片禁用的画段/声段 | `forbidden_segments.kind ∈ {video, audio}`，素材页按类型录入、展示、删除 | `app/routes_web.py: sources_page/add_forbidden`、`app/templates/sources.html` |
| 为每次引用登记成片上已做的打码/消音 | `repairs.kind ∈ {mask, mute}`，修补挂在具体引用下，录入成片区间与说明；支持一键按缺口补登 | `app/services.py: add_repair/auto_register_repairs`、版本页引用卡 |
| 打码只抵画段，消音只抵声段 | 核算时 `video 缺口只减 mask 区间`、`audio 缺口只减 mute 区间`，类型不匹配永不抵扣；修补按引用作用域隔离，不跨引用 | `app/audit.py: REQUIRED_REPAIR_KIND`、`subtract_intervals` |
| 改剪只保留成片位置与原片出处均未变的修补 | 继承匹配元组 `(source_id, src_start, src_end, film_start)` 严格相等（毫秒舍入）；匹配上才复制修补并写继承报告，未匹配列入 `skipped` 并提示重新登记 | `app/audit.py: inherit_repairs`、`app/routes_api.py: POST /api/versions/<id>/inherit` |
| 剪掉再加回须重新登记 | 两条可验证路径：①“复制母版建改剪版”后在版本页“剪掉此引用”→ 外键级联删除该引用全部修补；重新录入生成新引用 id，不带修补，缺口重现。②新剪手工录入后用“按坐标继承”，移位/新录入的引用匹配不上 | `app/db.py` 外键 `ON DELETE CASCADE`、`app/services.py: delete_reference`；实测场景 B |
| 网页逐版列出漏修的成片时段和原片出处 | 首页每个版本一块“漏修清单”表，版本页同表；每行含类型（画面漏打码/声音漏消音）、漏修成片起止、时长、原素材名、原片相交区间、引用 id 与映射参数、禁用说明 | `app/templates/_macros.html: gap_table`、`app/templates/dashboard.html`、`app/templates/version.html` |
| 无缺口才标为可交片 | `audit.deliverable = (gap_count == 0)`，页面徽章/横幅与 API 同口径；有缺口时显示处数与时长，不提供人工“强制交片”开关 | `app/audit.py: build_audit`、`_macros.html: status_badge` |
| Docker Compose 启动 | `Dockerfile`（python:3.12-slim + gunicorn，含 HEALTHCHECK）+ `docker-compose.yml`（端口 8000、`./data:/data` 持久化、环境变量、健康检查） | 仓库根目录 |
| 交付前核对改动、实测重复引用和剪掉再加回、写明实现/实测/余项 | pytest 11 例 + `scripts/verify_scenarios.py` 24 项真实 HTTP 断言 + `scripts/smoke_html.py` 28 项页面断言；原始日志在 `verification/`；本报告第 4、6 节 | `tests/test_audit.py`、`scripts/`、`verification/` |

## 2. 实现说明

### 2.1 数据模型（SQLite，`app/db.py`）

- `sources`：原素材（名称、可选时长、备注）。
- `forbidden_segments`：原片禁用段，`kind=video`（画段）/`audio`（声段），原片时间轴区间。
- `versions`：剪辑版本，`parent_id` 记录母版，`carry_report`（JSON）保存最近一次复制/继承的
  保留/已存在/跳过明细，页面据此展示“哪些修补被保留、哪些须重登”。
- `citations`（表名避开 SQLite 保留字 `REFERENCES`；HTTP 路径仍为 `/references`）：
  声画引用，含原素材、原片起止、成片起点、`lineage_ref_id`（复制来源）。
- `repairs`：成片修补，`kind=mask`（打码）/`mute`（消音），成片时间轴区间，
  `origin_repair_id` 记录继承来源。
- 所有连接开启 `foreign_keys=ON` 与 `busy_timeout=5000`；删除引用级联删除修补。
- 数据库路径由环境变量 `AUDIT_DB` 决定，默认 `./data/audit.db`；Compose 中为 `/data/audit.db`
  并绑定挂载宿主机 `./data`。

### 2.2 核对算法（`app/audit.py`）

1. 对版本内每条引用 `R`，取其素材上所有禁用段 `F`，求原片区间交
   `[max(R.src_start,F.src_start), min(R.src_end,F.src_end)]`；相交长度 > 1ms 才计。
2. 按原速（斜率 1）映射到成片：
   `[R.film_start + (lo − R.src_start), R.film_start + (hi − R.src_start)]`。
3. 按禁用类型选抵扣修补类型（video→mask，audio→mute），把该引用下同类型修补区间
   归一化后做**区间并集求差**（`subtract_intervals`），剩余片即漏修缺口；
   多段修补重叠、部分覆盖、首尾相接均正确处理。
4. 每条缺口输出完整出处：成片时段、时长、引用 id、素材名、原片相交区间、
   引用的原片入/出点与成片起点、禁用段备注。
5. 同版本内识别两类重复：元组完全相同（含成片位置）标记“完全重复录入”；
   同素材同原片区间但成片位置不同标记“同段素材重复引用 ×N（各自独立核算）”。
   重复引用的每个实例独立产生缺口、独立需要修补——这正是“正片+预告复用同一段”的情形。
6. 附加提示：禁用段所在素材虽被引用、但禁用区间与所有引用都不相交时，给出
   “不会出现在成片中”的警告。
7. `deliverable` 仅当缺口总数为 0。

### 2.3 改剪继承的两条路径

- **复制改剪（fork）**：`POST /api/versions {clone_from}` 或版本页“据此版新建改剪版本”。
  新版复制全部引用（带 `lineage_ref_id`），并把每条修补按相同坐标复制（带 `origin_repair_id`），
  生成 `mode=fork` 继承报告。此后在新版删除引用即“剪掉”，修补随级联删除；重新录入即为新实例。
- **按坐标继承（inherit）**：针对“在新版里逐次手工录入引用”的工作方式。对旧版每条修补，
  用其所属引用的四元组在目标版引用索引中精确查找；命中则复制修补（重复点击幂等：
  按 `origin_repair_id` 去重计入 `already`），未命中进入 `skipped` 并附原因。
  报告持久化到版本并在核对页分两栏展示。

### 2.4 页面与交互

- 首页 `/`：统计卡（版本/可交片/缺口数/画声拆分/素材数）、新建版本表单（可选母版）、
  **逐版漏修清单**（每版一块，含状态徽章与警告）。
- `/sources`：素材登记、每个素材下的禁用画/声段列表与添加表单、删除（被引用的素材拒绝删除）。
- `/versions/<id>`：交片横幅、继承报告（保留/跳过）、漏修清单、每条引用的
  “禁用映射→覆盖状态”表、修补表与登记表单、一键补登、剪掉引用、新增引用、跨版继承。
- 所有写操作走 HTML 表单 PRG（POST→redirect→flash），无 JavaScript 依赖即可用；
  另提供完整 JSON API 供脚本/外部工具调用。样式为自带 CSS，无外网 CDN 依赖。
- 时间控件为文本输入，`timeutil.parse_time` 支持秒 / `mm:ss[.mmm]` / `hh:mm:ss[.mmm]`，
  显示统一为 `mm:ss.mmm`（超 1 小时 `h:mm:ss.mmm`）。

### 2.5 容器化

- `Dockerfile`：`python:3.12-slim`，先拷贝 `requirements.txt` 利用层缓存安装
  Flask + gunicorn，再拷贝 `app/`、`scripts/`；以 gunicorn 2 worker 监听 `0.0.0.0:8000`，
  内置 `/api/health` HEALTHCHECK；CMD 为 exec 数组（`app:create_app()` 带括号也不会被 shell 解释）。
- `docker-compose.yml`：服务 `oral-history-audit`，端口 `8000:8000`，
  `./data:/data` 绑定挂载持久化 SQLite，`SECRET_KEY` 可用环境变量覆盖，`restart: unless-stopped`，
  并带同等健康检查。

## 3. 交付前核对：改动清单

仓库初始提交 `cc41dbe` 为不含文件的平台归档提交，工作区此前干净。本次新增（`git status` 可见）：

```
.dockerignore  .gitignore  Dockerfile  docker-compose.yml  pytest.ini
requirements.txt  requirements-dev.txt  README.md  DELIVERY.md
app/ (__init__.py db.py timeutil.py audit.py services.py routes_web.py routes_api.py
      templates/base.html dashboard.html sources.html version.html _macros.html
      static/style.css)
scripts/seed_demo.py  scripts/verify_scenarios.py  scripts/smoke_html.py
tests/conftest.py  tests/test_audit.py
verification/ (01-seed.txt 02-e2e-scenarios.txt 04-pytest.txt 05-html-smoke.txt 及运行日志)
```

本地验证用虚拟环境 `.venv/`、工具目录 `.tools/`、运行库 `data/`、缓存 `.pytest_cache/`
均已在 `.gitignore` 忽略。按规范未执行 git commit（用户未要求提交）。

## 4. 实测结果（均为本机真实执行输出）

环境：Debian 12、Python 3.11.2（venv：Flask 3.1.3 / pytest 9.2.0 / gunicorn 27.0.1）；
以与镜像相同的 gunicorn 入口 `gunicorn -w 2 -b 127.0.0.1:8000 'app:create_app()'`
+ `AUDIT_DB=./data/audit.db` 起服务后实测。原始日志：`verification/04-pytest.txt`、
`verification/02-e2e-scenarios.txt`、`verification/05-html-smoke.txt`、`verification/01-seed.txt`。

### 4.1 自动化单元/场景测试：11/11 通过

命令：`.venv/bin/python -m pytest -o addopts="" -v` → `11 passed`。用例：

1. `test_time_parse_and_format` — 三种时间格式解析与格式化、非法输入。
2. `test_full_loop_deliverable_only_when_both_kinds_covered` — 原速映射
   原片 `[120,180]`、入点 100、成片起点 1000 → 缺口 `[1020,1080]` 画+声；
   只打码后仅剩声音缺口；再消音才 `deliverable=true`。
3. `test_partial_coverage_and_union` — 部分覆盖求差、多段修补并集、首尾相接。
4. `test_repairs_scoped_per_reference_not_cross_cover` — 两条引用相邻时 A 的修补不抵 B。
5. `test_duplicate_references_each_occurrence_needs_own_repair` — **重复引用**：
   同一素材 `[0,100]` 在成片 200 与 900 两处引用，禁用 `[50,80]` 产生
   `[250,280]` 与 `[950,980]` 共 4 缺口；只修第一处后第二处双缺口仍在；两处都修才交片；
   `reuse_counts=2`。
6. `test_exact_duplicate_rows_allowed_and_flagged` — 完全相同的重复录入允许并标记。
7. `test_inherit_only_carries_unchanged_coordinate_repairs` — **剪掉再加回（继承路径）**：
   母版 K@0、C@100 均修好；新剪 K 坐标不变、C 移位到 260 重新录入；继承后 K 的 2 条修补
   carried、C 的 2 条 skipped（原因含“重新登记”）；C 新位置缺口 `[270,290]` 复现；
   重登后可交片；重复继承幂等（already=2）。
8. `test_fork_delete_and_readd_must_reregister` — **剪掉再加回（复制工作流）**：
   复制母版 → 复制版可交片且修补随复制；删除 C 引用（级联删修补）；同坐标 100 再加回为新引用，
   缺口 `[110,130]` 立即重现；一键补登 2 条后可交片；再点补登为 0（幂等）。
9. `test_inherit_rejects_same_version` — 同版继承返回 400。
10. `test_validation_errors` — 空素材名、终点≤起点、非法 kind、引用区间非法、
    修补超出引用成片区间、删除被引用素材均 400。
11. `test_html_pages_render_and_form_flow` — 表单 POST 录入引用/打码（302 跳转）、
    总览/素材/版本页渲染关键中文与时间串、补消音后出现“无缺口，本版可交片”、健康接口。

### 4.2 真实 HTTP 端到端实测：24/24 通过

命令：`.venv/bin/python -I scripts/verify_scenarios.py http://127.0.0.1:8000`
（纯标准库 urllib 打真实 gunicorn，含两个 worker）→ `实测结果：24 通过 / 0 失败`，
退出码 0。覆盖：健康检查；场景 A 重复引用 9 项断言（4 缺口定位、出处字段、
只修一处另一处仍漏、类型隔离、删消音后声音缺口重现、补回恢复）；
场景 B 剪掉再加回 14 项断言（坐标继承 carried/skipped 明细、移位新位置缺口、
一键补登、fork 复制 4 条修补、删除引用、同坐标加回缺口重现、重登可交片、总览可见）。

### 4.3 HTML 页面冒烟：28/28 通过

命令：`.venv/bin/python -I scripts/smoke_html.py http://127.0.0.1:8000`
→ `HTML 冒烟结果：28/28 通过`。校验静态 CSS、首页逐版清单与演示缺口时间
（`05:20.000`、`26:20.000`）、素材页画/声段标记与 `30:00.000 – 31:00.000`、
版本页漏修表/修补表单/“同段素材重复引用 ×2”/不可交片横幅、v2 继承报告
“已保留修补（2）/已复制 3 条引用、2 条修补”。

### 4.4 演示数据自洽性核对

`scripts/seed_demo.py` 写入一份可重复执行（按名去重）的演示台账，API 核算 v1 结果为
**3 处缺口**，与人工推算一致：

- 引用 #1（正片，原片 29:40–31:40 → 成片起点 10:00）：禁用 30:00–31:00 映射
  成片 `10:20–11:20`，已登记同区间 mask+mute → 无缺口；
- 引用 #2（结尾，原片 39:10–41:00 → 成片 25:00）：声音禁用 40:00–40:30 映射
  `25:50–26:20`，未消音 → 1 处声音缺口；
- 引用 #3（30 秒预告，与 #1 同出处，成片起点 05:00）：同一禁用段映射 `05:20–06:20`，
  未修补 → 画面+声音 2 处缺口（页面显示“同段素材重复引用 ×2”）。
- v2 由 v1 复制，2 条修补随坐标继承，缺口与 v1 相同，继承报告可在页面查看。

gunicorn 访问日志中本次实测流量状态码仅 `200/201`，无 5xx；错误日志仅有一条
沙箱内 `HOME=/home/node` 不可写导致的 gunicorn 控制套接字提示（`Control server error:
Permission denied: '/home/node/.gunicorn'`），不影响服务与任何请求；容器内以 root 运行、
`HOME=/root`，不会出现该提示。

### 4.5 Docker Compose 验证情况（如实说明）

本交付沙箱**没有安装 Docker  CLI 与守护进程**（`docker: command not found`、
无 `/var/run/docker.sock`，亦无 podman/nerdctl），因此无法在此环境实际执行
`docker compose up --build`。已完成的替代核对：

- `docker-compose.yml` 通过 PyYAML 解析，服务/端口/卷/环境/健康检查键齐全；
- `Dockerfile` 关键指令（基础镜像、依赖层缓存、`COPY app/`、gunicorn CMD）逐项核对；
- 容器将使用的 WSGI 入口 `app:create_app()` 已用**同一 gunicorn 命令行**在本机启动并完成
  全部 HTTP 实测；镜像依赖仅 `Flask>=3,<4` 与 `gunicorn>=21.2`，代码在 Python 3.11 实测通过，
  目标基础镜像为 Python 3.12-slim（所有模块均带 `from __future__ import annotations`，无版本风险）。

在装有 Docker 的机器上执行 `docker compose up --build` 后，访问 `http://127.0.0.1:8000`
即可；可用 `docker compose exec web python scripts/seed_demo.py` 灌入演示数据，
或在宿主机直接运行 `python scripts/verify_scenarios.py` 对容器化服务复测。

## 5. 使用方式（交付后）

```bash
docker compose up --build          # 启动核对台 → http://127.0.0.1:8000
docker compose exec web python scripts/seed_demo.py   # 可选：演示数据
# 复测（宿主机有 Python 3 即可，脚本仅用标准库）：
python scripts/verify_scenarios.py http://127.0.0.1:8000
python scripts/smoke_html.py http://127.0.0.1:8000
```

本地无 Docker 时：`.venv/bin/python -m pytest -v`；
`AUDIT_DB=./data/audit.db .venv/bin/gunicorn -w 2 -b 0.0.0.0:8000 'app:create_app()'`。

## 6. 余项与已知边界

1. **Docker 未在本沙箱实跑**：原因是环境无 Docker 运行时；Compose/Dockerfile 已静态校验、
   应用已用相同 WSGI 入口实测。建议在有 Docker 的环境首跑时补一次
   `docker compose up --build` 并跑两个脚本留档。
2. **时间码格式**：目前支持秒与 `时:分:秒.毫秒`（毫秒精度），未支持专业时间码
   `HH:MM:SS:FF`（帧）与帧率换算；若剪辑师按时间码录入可后续加 `fps` 解析。
3. **存储与并发**：SQLite 单文件 + gunicorn 2 worker，面向单剪辑师/小团队核对台账足够；
   已设外键与 `busy_timeout`。多人同时录入或需要审计留痕时，可换 Postgres 并加用户/登录与操作日志。
4. **不做媒体解码**：系统不读取/播放音视频，所有时间点由剪辑师依据剪辑软件录入；
   不校验素材文件是否真实存在于某路径（`duration` 为可选人工值，仅用于越界提示）。
5. **空版本语义**：版本内没有任何引用时核算结果为“无缺口/可交片”（撤回段确实不在片中）；
   页面同时显示“还没有声画引用”空态。若希望“至少一条引用才允许交片”，可再加一条交片前置规则。
6. **继承规则的操作语义**：坐标匹配是需求规定的机械条件——若一段被剪掉后在**完全相同坐标**
   重新录入、且用户随后显式执行“按坐标继承”，匹配器会按字面规则带回旧修补；
   而标准改剪工作流（复制版本 → 删除引用 = 剪掉 → 表单重新录入 → 按需重登）中，
   删除已级联清除修补，重录引用天然无修补，pytest 与 E2E 均验证此路径。
   页面继承报告对每条跳过/保留都给出明细，便于人工复核。
7. 本次验证在运行库中产生了 `【演示】` 与 `实测-*` 数据（`./data/` 已被 `.gitignore` 忽略，
   不进入代码交付）；如需干净环境，删除 `./data` 后重新 `docker compose up` 即可自动建表。
8. 代码与文档均未提交 git（按约定仅在用户要求时提交）；需要的话可整理为一次初始功能提交。
