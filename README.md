# 口述史撤回 · 正片/预告漏修核对台

受访者撤回一段口述史后，剪辑师用本工具逐次登记**声画引用**（原素材、原片起止、成片起点，原速 1:1）、
原片**禁用画段/声段**，以及成片上已做的**打码/消音**；系统逐版算出仍漏修的成片时段与原片出处，
**画面缺口只认打码、声音缺口只认消音，无缺口才标记“可交片”**。改剪时按“成片位置 + 原片出处均未变”
继承修补；剪掉再加回的部分必须重新登记。

## 快速启动（Docker Compose，推荐）

```bash
docker compose up --build
# 打开 http://127.0.0.1:8000
```

- 数据持久化在宿主机 `./data/audit.db`（挂载到容器 `/data`），容器重建不丢数据。
- 健康检查：`curl http://127.0.0.1:8000/api/health` → `{"ok":true,...}`。
- 可选写入一份演示数据：

```bash
docker compose exec web python scripts/seed_demo.py
```

停止：`docker compose down`（加 `-v` 不影响 `./data` 绑定挂载；删除数据请直接删 `./data`）。

## 本地直接运行（不用 Docker）

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt   # 或用 uv
AUDIT_DB=./data/audit.db .venv/bin/gunicorn -w 2 -b 127.0.0.1:8000 'app:create_app()'
# 开发时也可用：.venv/bin/flask --app app run --port 8000
```

## 核对工作流

1. **原素材与禁用段**（`/sources`）：登记访谈素材（可选时长），把受访者撤回内容标成
   `画段`（画面不得出现 → 需要打码）或 `声段`（声音不得出现 → 需要消音）。
2. **新建剪辑版本**（首页）：可建空白版手工录入，或选择母版**复制改剪版本**
   （引用与修补按坐标原样复制，并生成继承记录）。
3. **逐次录入声画引用**（版本页底部）：选原素材，填原片入点/出点与成片起点。
   原速映射恒为 `t成片 = 成片起点 + (t原片 − 原片入点)`，页面显示映射后的成片区间。
   同一原片段可重复引用（正片、预告、不同位置），每个引用实例独立核算。
4. **查看漏修清单**：每个禁用段与引用区间求交并映射到成片；未被同类型修补覆盖的片即为缺口，
   表格给出漏修成片时段、时长、原素材、原片区间和引用映射。
5. **登记修补**：在每条引用下登记 `打码`（成片区间，只抵画面缺口）或 `消音`（只抵声音缺口）；
   也可点“按当前漏段一键补登”。修补区间必须落在该引用的成片区间内。
6. **改剪继承**：新版本可在版本页选择旧版执行“按坐标继承修补”。仅当目标版本存在
   `(原素材, 原片入点, 原片出点, 成片起点)` 完全一致的引用时才带回修补；
   匹配不上（剪掉、移位、剪掉后重新录入）的修补列入“未继承/须重新登记”。
   在复制版里点“剪掉此引用”会级联删除其修补；之后重新录入的引用是全新实例，不带修补。
7. **交片判定**：版本所有画面/声音缺口均被覆盖时，页面与 API 标记 `可交片`；否则显示
   N 处漏修且不可交片。首页按版本逐块列出全部漏修清单。

时间录入支持秒数（`90`）、`mm:ss[.mmm]`（`1:30.5`）、`hh:mm:ss[.mmm]`（`01:02:03.250`），
内部统一为秒（毫秒精度）。

## 相邻展位轮播串音核对（`/booths`）

相邻展位被投诉串音时，用本模块还原“当时哪两段可能一起响”。

1. **登记展位与轮播**：为相邻两个展位各登记一次轮播，选择一个**已提交（无缺口、可交片）
   的成片版本**，填**开播时刻**与**周期**（统一秒、可带毫秒）。周期不得短于成片时长，
   片尾 `[成片时长, 周期)` 空档算静音。有漏修的版本在下拉框中不可选、API 直接拒绝。
2. **登记即冻结快照**：登记瞬间把版本当时的全部**引用**与每条引用自己的**消音**复制为
   不可变快照（`carousels.snapshot_json`）。之后无论怎么改剪（删消音、剪掉引用、复制改剪版），
   本条轮播记录都不变，投诉永远**按原记录查**。被轮播快照引用的版本禁止删除。
3. **有声区间口径**：每条引用的成片区间只减去**它自己**的消音（打码不影响声音）；
   不同引用各自独立，一条消音不会让别的引用变静音。
4. **停播时刻可补记**：在展位台账里补记停播时刻后，停播之后的播放不再计入；可清除停播恢复。
5. **投诉查询**：填投诉起止，系统枚举两条轮播在该窗口内的有声片段（按周期取模，不逐轮展开，
   开播数小时后也能查），双指针求交，给出窗口内**最早一段两边同时有声的重叠**，并列出：
   - 实际重叠时段（绝对时间，毫秒精度）与时长；
   - 双方当时所在轮次、轮内偏移、**实际重叠对应的成片时段**（附引用整片区间对照）；
   - **原素材出处**：素材名、引用 id、原片对应区间。
   仅首尾相接（零长度）或完全没有有声重叠时，结论为“未发现串音时段”。可对同一对轮播反复查，每次结果留档。

### 串音相关 HTTP JSON API

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/booths/state` | 全部展位、轮播（含冻结快照） |
| GET | `/api/booths/versions` | 各版本可交片状态（只有可交片能登记） |
| POST | `/api/booths` | 新建展位 `{name,note?}` |
| DELETE | `/api/booths/<id>` | 删除展位（有轮播时拒绝） |
| POST | `/api/carousels` | 登记轮播 `{booth_id,version_id,start_at,period,stop_at?,note?}` |
| POST | `/api/carousels/<id>/stop` | 补记 `{stop_at}` 或 `{clear:true}` 清除停播 |
| DELETE | `/api/carousels/<id>` | 删除轮播（级联删除其投诉留档） |
| POST | `/api/crosstalk/query` | 投诉查询 `{carousel_a_id,carousel_b_id,window_start,window_end,note?}` |
| GET | `/api/crosstalk/complaints` | 投诉留档列表（含每次完整结果） |

## HTTP JSON API（漏修核对）

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/health` | 健康检查 |
| GET | `/api/state` | 全部素材（含禁用段）与版本摘要（含可交片状态/缺口数） |
| GET | `/api/versions/<id>/audit` | 单版完整核算：引用、禁用映射、修补、缺口、继承报告 |
| POST | `/api/sources` | 新建原素材 `{name,duration?,note?}` |
| POST | `/api/sources/<id>/forbidden` | 加禁用段 `{kind:"video"\|"audio",src_start,src_end,note?}` |
| POST | `/api/versions` | 建版本 `{name?,clone_from?}`；`clone_from` 为母版 id 时复制 |
| POST | `/api/versions/<id>/references` | 录入引用 `{source_id,src_start,src_end,film_start,note?}` |
| POST | `/api/versions/<id>/inherit` | 按坐标继承 `{from_version}` |
| POST | `/api/references/<id>/repairs` | 登记修补 `{kind:"mask"\|"mute",film_start,film_end,note?}` |
| POST | `/api/references/<id>/auto-register` | 按当前缺口一键补登（幂等） |
| DELETE | `/api/references/<id>`、`/api/repairs/<id>`、`/api/forbidden/<id>`、`/api/sources/<id>`、`/api/versions/<id>` | 删除 |

## 测试与实测脚本

```bash
.venv/bin/python -m pytest -v                 # 23 个用例：漏修算法/规则/场景 + 串音 12 个场景
.venv/bin/python scripts/verify_scenarios.py http://127.0.0.1:8000  # 真实 HTTP：重复引用 + 剪掉再加回，24 项断言
.venv/bin/python scripts/verify_crosstalk.py http://127.0.0.1:8000  # 真实 HTTP：跨轮重叠/消音隔离/改剪查旧场，24 项断言
.venv/bin/python scripts/smoke_html.py http://127.0.0.1:8000          # 漏修页面渲染冒烟，28 项断言
```

实测结果与交付说明见 [DELIVERY.md](DELIVERY.md)，原始日志在 `verification/`。

## 目录结构

```
app/
  __init__.py        # 应用工厂、过滤器、错误处理、蓝图注册
  db.py              # SQLite schema / 连接（外键、busy_timeout；含展位/轮播/投诉表）
  timeutil.py        # 时间解析与 mm:ss.mmm 格式化
  audit.py           # 原速映射、区间求差、缺口核算、版本复制与坐标继承
  crosstalk.py       # 轮播快照、周期有声片段、双轮播串音求交（按模，不逐轮展开）
  services.py        # 漏修核对的带校验写操作与一键补登
  booth_services.py  # 展位/轮播/投诉的带校验写操作、快照冻结与留档
  routes_web.py      # 漏修核对 HTML 页（表单 PRG）
  routes_booth_web.py    # 展位串音 HTML 页（表单 PRG）
  routes_api.py      # 漏修核对 JSON API
  routes_booth_api.py    # 展位串音 JSON API
  templates/         # base/dashboard/sources/version/booths + 宏
  static/style.css
scripts/             # seed_demo / verify_scenarios / verify_crosstalk / smoke_html
tests/               # pytest 场景测试（test_audit + test_crosstalk）
Dockerfile / docker-compose.yml / .dockerignore
```

## 边界与说明

- 工具是单机核对台账，不做视频解码/自动识别；所有时间由剪辑师/展务员录入并核对。
- 同一时间轴上的重叠引用不做编排冲突检测（AV 原速映射只负责本段）。
- 坐标继承是严格相等匹配（毫秒四舍五入）；时间录入统一解析到毫秒。
- 串音核对只认**声音**：消音（mute）决定有声区间，打码（mask）不参与；轮播快照一旦登记不可变。
- 轮播周期按数学取模枚举轮次，与投诉绝对时刻大小无关，故开播数小时后的投诉计算量不变。
