# clawhunt-2272 · 会员空间平台 · 播客录音分片上传与格式校验接口

个人 IP 内容助手（Stage v）下的录音入库接口：前端把一集播客切成 8MB 分片直传，服务端在合并时校验分片完整性、整体 sha256、真实容器格式与音频时长，通过后写入 `ip_audio_files` 并落到 S3 兼容对象存储。

- 仓库地址：https://github.com/liaoyuqing/clawhunt-2272-audio-chunked-upload
- 交付快照：`9dd5682` 导入全部代码与 `docs/checks/` 证据；其后为证据与文档补提交，main 分支当前 HEAD 与文件数以交付正文为准（`git ls-remote https://github.com/liaoyuqing/clawhunt-2272-audio-chunked-upload main` 可核对）
- 技术栈：Python 3.11 / FastAPI / SQLAlchemy 2 / Alembic / PostgreSQL 16；测试用 SQLite + 本地存储适配器，另有一组在 PostgreSQL 16 与 S3（moto）上复跑的集成用例
- 全部数据为虚构样例（合成正弦波音频、虚构栏目名），不含任何真实企业或个人信息

## 1. 接口一览

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/api/ip/projects/{project_id}/audio/uploads` | 初始化分片上传，返回 `upload_id`、`part_size_bytes=8388608`、`total_parts` |
| PUT | `/api/ip/audio/uploads/{upload_id}/parts/{n}` | 上传第 n 片（原始字节流，Content-Type: application/octet-stream） |
| POST | `/api/ip/audio/uploads/{upload_id}/complete` | 校验分片齐全 + 整体 sha256 + ffprobe 格式与时长，写 `ip_audio_files` |
| GET | `/api/ip/audio/uploads/{upload_id}` | 查询进度（已传片号、缺失片号、剩余有效期），断点续传用 |
| GET | `/api/ip/projects/{project_id}/audio/files` | 列出项目下已入库录音 |
| POST | `/api/ip/maintenance/audio/uploads/cleanup` | 运维入口：清理 24 小时未完成的分片上传（需 `X-Maintenance-Token`） |
| GET | `/api/ip/healthz` | 健康检查 |

错误统一为 `{"error": {"code", "message", "details"}}`：

| 场景 | HTTP | code |
| --- | --- | --- |
| 扩展名不在白名单 / ffprobe 判定不是对应音频 / 含视频流 | 422 | `UNSUPPORTED_FORMAT` |
| 时长 > 4 小时 | 422 | `AUDIO_TOO_LONG` |
| 单文件 > 2GB | 422 | `FILE_TOO_LARGE` |
| 分片不齐 / 大小不符 / 整体 sha256 不符 | 422 | `INCOMPLETE_PARTS` / `PART_SIZE_MISMATCH` / `CHECKSUM_MISMATCH` |
| 同项目已有相同 sha256 文件 | 409 | `DUPLICATE_AUDIO`（`details.existing_file_id` 给出已有文件 ID） |
| 角色不是内容编辑或主管 | 403 | `FORBIDDEN_ROLE` |
| 项目或上传会话不在当前 org | 404 | `PROJECT_NOT_FOUND` / `UPLOAD_NOT_FOUND` |
| 上传会话超过 24 小时 | 410 | `UPLOAD_EXPIRED` |

## 2. 依赖与环境

运行依赖见 `requirements.txt`（fastapi / uvicorn / sqlalchemy / pydantic / alembic / psycopg / boto3），测试依赖见 `requirements-dev.txt`（pytest / httpx）。

系统依赖：

- **ffmpeg / ffprobe**：必须真实安装，服务用 ffprobe 读容器与时长。`ffprobe -version` 应能输出版本号。
- **PostgreSQL 16**：生产库；测试默认用 SQLite 文件库，设置 `PG_TEST_URL` 后额外跑 PG16 集成用例。
- **S3 兼容对象存储**：生产用客户自有云账号的 S3/MinIO；测试用本地目录适配器，S3 专项用例用 moto 起进程内 S3。

```bash
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
```

### 环境变量清单

配置全部来自环境变量（见 `.env.example`），代码中没有任何桶名、端点或密钥默认值。

| 变量 | 必填 | 默认 | 说明 |
| --- | --- | --- | --- |
| `DATABASE_URL` | 生产必填 | 内存 SQLite | SQLAlchemy 连接串；PG16 形如 `postgresql+psycopg://<user>:<pwd>@<host>:5432/<db>` |
| `STORAGE_BACKEND` | 是 | `local` | `s3` / `local` |
| `S3_ENDPOINT_URL` | 用 s3 时 | 空 | 客户自有云的 S3 端点；AWS 原生 S3 可留空 |
| `S3_REGION` | 否 | `cn-north-1` | 区域 |
| `S3_BUCKET` | 用 s3 时 | 空 | 桶名；缺失时启动即报错，不会回退到内置默认桶 |
| `S3_ACCESS_KEY_ID` | 用 s3 时 | 空 | 访问密钥 ID |
| `S3_SECRET_ACCESS_KEY` | 用 s3 时 | 空 | 访问密钥 |
| `S3_FORCE_PATH_STYLE` | 否 | `true` | MinIO 等需要 true |
| `S3_SSE` | 否 | 空 | 服务端加密算法，如 `aws:kms` |
| `S3_KMS_KEY_ID` | 否 | 空 | KMS 密钥 ID |
| `AUDIO_STORAGE_DIR` | 用 local 时 | `./var/audio` | 本地存储根目录 |
| `AUDIO_PART_SIZE_BYTES` | 否 | `8388608` | 分片大小（8MB） |
| `AUDIO_MAX_BYTES` | 否 | `2147483648` | 单文件上限（2GB） |
| `AUDIO_MAX_DURATION_MS` | 否 | `14400000` | 时长上限（4 小时） |
| `UPLOAD_TTL_HOURS` | 否 | `24` | 未完成上传的保留时长 |
| `UPLOAD_CLEANUP_INTERVAL_SECONDS` | 否 | `3600` | 常驻清理任务的扫描间隔 |
| `FFPROBE_BIN` | 否 | `ffprobe` | ffprobe 可执行文件 |
| `FFPROBE_TIMEOUT_SECONDS` | 否 | `30` | 单次探测超时 |
| `MAINTENANCE_TOKEN` | 清理入口必填 | 空 | 运维清理接口令牌；为空时该入口返回 503 |

## 3. 运行

```bash
# 应用（生产用 uvicorn 拉起；DATABASE_URL / STORAGE_BACKEND / S3_* 由部署环境的 Secret 注入）
uvicorn app.main:app --port 8000      # 监听地址由部署层（反向代理/服务网格）决定

# 数据库迁移
alembic upgrade head

# 分片清理定时任务（二选一）
python -m app.tasks.cleanup_worker              # 常驻，按 UPLOAD_CLEANUP_INTERVAL_SECONDS 循环
python -m app.tasks.cleanup_worker --once       # 单次执行，交给 cron / k8s CronJob
```

清理任务也可以在部署层用外部 cron 调 `POST /api/ip/maintenance/audio/uploads/cleanup`（带 `X-Maintenance-Token`），两种入口共用 `app/services/cleanup.py` 的同一段实现，执行幂等。

## 4. 测试

```bash
# 全量（56 条，SQLite + 本地存储 + 真实 ffprobe + moto S3；PG16 用例自动跳过）
python -m pytest -v

# 连同 PostgreSQL 16 集成用例一起跑
# Windows PowerShell：
$env:PG_TEST_URL = "postgresql+psycopg://<user>:<pwd>@<host>:<port>/<db>"
python -m pytest -v
# bash：
PG_TEST_URL=... python -m pytest -v
```

实测（本机 Python 3.11.9 / ffmpeg N-126574 / PostgreSQL 16.16）：

```
python -m pytest -v          -> 56 passed, 0 failed, 0 skipped（开启 PG_TEST_URL 后）
python -m pytest -v          -> 51 passed, 5 skipped（不设 PG_TEST_URL 时 PG 用例跳过）
```

原始输出：`docs/checks/pytest-full.log`、JUnit：`docs/checks/pytest-junit.xml`。

### 样例音频的生成

测试样例不随仓库提交二进制，由 `tests/fixtures/generate_samples.py` 用 ffmpeg 现场合成（正弦波，无版权与个人信息问题），首次运行约 10 秒，缓存在 `tests/.cache/samples`：

```bash
python -m tests.fixtures.generate_samples      # 或直接跑 pytest，fixture 会自动生成
```

| 文件 | 用途 | 时长 |
| --- | --- | --- |
| `sample-speech.mp3` | AC1 三样例之一 | 10s |
| `sample-interview.m4a` | AC1 三样例之一 | 12s |
| `sample-room.wav` | AC1 三样例之一 | 15s |
| `sample-stream.aac` / `sample-archive.flac` | 白名单内其余格式 | 7.9s / 9s |
| `sample-video.mp4` | AC2 拒绝样例（含视频流） | 5s |
| `sample-long.flac` | AC2 超时长样例 | 4h06m30s（14790000ms） |
| `sample-multipart.wav` | 多分片（>8MB） | 150s |

### 证据

`python scripts/evidence_check.py` 逐条跑 AC 并把机器可读结果写到 `docs/checks/`：

```
docs/checks/ac-states.log        AC → 检查项 → 期望 → 实测 → 结果 → 证据（9 行，全部 PASS）
docs/checks/ac-summary.json      同上，JSON 版，便于机器比对
docs/checks/ac1-formats.log      AC1 三种格式的 duration_ms 与 ffprobe 对照
docs/checks/ac2-rejections.log   AC2 mp4 / 改名 mp4 / 超时长样例的拒绝结果
docs/checks/ac3-duplicate.log    AC3 重复上传 409 与 existing_file_id
docs/checks/ac4-permissions.log  AC4 403 / 404
docs/checks/cleanup-run.log      24 小时过期分片清理任务实跑输出
docs/checks/ffprobe-baseline.log 各样例的 ffprobe 基线（容器、编码、时长、是否含视频）
docs/checks/pg16-schema.log      PostgreSQL 16 迁移后的表与索引实况
docs/checks/server-smoke.log     真实 uvicorn 启动、healthz 200、未带令牌 401
docs/checks/clone-verify.log     从已发布仓库 tar.gz 解包的干净副本里复跑 pytest 的结果
```

`python scripts/clone_verify.py` 会匿名下载本仓库 main 分支的 codeload tar.gz、解包到临时目录、在干净副本里跑 `pytest`，证明评审者按 README 拉下来的东西本身能跑。日志记录的是生成时刻的 main 快照（即提交它的那条提交的父快照），文件数与解包文件数可与 `git ls-files` 对照。

服务启动也能自证：`python scripts/smoke_server.py` 会用 uvicorn 真起一个进程，探活 `/api/ip/healthz`、拉 `/openapi.json`、再打一次未带令牌的初始化接口确认返回 401，结果写入 `docs/checks/server-smoke.log`。

## 5. 目录结构

```
app/
  api/
    audio.py            三个上传接口 + 进度查询 + 文件列表 + healthz
    maintenance.py      运维清理入口（X-Maintenance-Token 校验）
    deps.py             会话、上下文、当前身份三个依赖
  services/
    uploads.py          分片上传编排：初始化 / 单片落盘 / 合并校验入库
    probe.py            ffprobe 封装：容器、编码、视频流、时长归一化
    storage.py          ObjectStorage 协议 + S3Storage + LocalStorage
    cleanup.py          过期分片清理（幂等）
  tasks/
    cleanup_worker.py   常驻清理循环 / --once 单次模式
  models.py             ip_projects / ip_audio_files / ip_audio_uploads / ip_audio_upload_parts / iam_users
  schemas.py            请求响应模型（同时是 OpenAPI 的 schema 来源）
  errors.py             统一错误结构
  security.py           S2-IAM 接口桩（Bearer → org/role）
  main.py               应用装配
alembic/versions/0001_ip_audio_upload.py   建表与部分唯一索引
docs/
  openapi.json          OpenAPI 3.1 描述（scripts/export_openapi.py 导出）
  checks/               测试与验收证据
scripts/
  evidence_check.py     AC 逐条取证
  export_openapi.py     导出 OpenAPI
  pg16_check.py         PostgreSQL 16 结构自检
tests/                  56 条用例（含 PG16 与 moto S3 两组集成用例）
```

## 6. 关键实现说明

**去重索引必须是部分唯一索引。** PostgreSQL 的唯一约束把 NULL 视作互不相等，若直接对 `(project_id, sha256, deleted_at)` 建唯一约束，软删除行与未删除行都能插入重复值，同项目去重会在软删除后失效。因此索引带 `WHERE deleted_at IS NULL`：

```python
Index(
    "uq_ip_audio_files_project_sha256_live",
    "project_id",
    "sha256",
    unique=True,
    postgresql_where=text("deleted_at IS NULL"),
    sqlite_where=text("deleted_at IS NULL"),
)
```

**格式判定不信后缀，只信 ffprobe。** 把 mp4 改名成 `.m4a` 时扩展名能过初始化，但 complete 阶段 ffprobe 会看到视频流；容器与编码按「声明格式 → 允许的容器/编码」白名单比对（`app/services/probe.py` 的 `CONTAINER_RULES`）。

**被拒的上传不留半成品。** 合并出来的对象在 sha256、格式、时长任一校验失败时立即 `storage.delete()`，并把会话标记 `failed`，`ip_audio_files` 不会出现脏行。

## 7. 与相邻工单的对接点

| 相邻工单 | 本单提供的对接面 | 说明 |
| --- | --- | --- |
| **S2-IAM**（身份、角色与数据范围） | `app/security.py::resolve_principal` | 目前是一张本地 `iam_users` 表（令牌存 sha256 摘要）模拟 IAM 输出的 `(user_id, org_id, site_id, role_code)`。接入真实 IAM 时把该函数改成 JWKS 验签并回填同样四个字段，路由与业务层不用改。角色码约定：可上传 = `content_editor` / `supervisor`。 |
| **S5-IP-001 / S5-IP-002**（项目与选题） | `ip_projects`（本单只读该表） | 本单不创建项目，只按 `(project_id, org_id)` 查项目并校验软删除；跨 org 一律 404。真实实现里该表由项目工单维护。 |
| **转写 / 剪辑工单** | `GET /api/ip/projects/{id}/audio/files` | 返回 `id`、`duration_ms`、`sha256`、`object_key`、`bucket`，下游可直接按 `object_key` 取原始录音；不返回对象存储的临时签名 URL（签名策略由存储网关统一提供）。 |
| **前端直传** | `part_url_template` / `complete_url` | 初始化响应直接给出后续两个 URL 模板，前端不需要自己拼路径。 |
| **运维 / 调度** | `python -m app.tasks.cleanup_worker`、`POST /api/ip/maintenance/audio/uploads/cleanup` | 二选一；外部 cron 方式需注入 `MAINTENANCE_TOKEN`。 |

## 8. 已知限制

1. 分片大小固定 8MB（`AUDIO_PART_SIZE_BYTES` 可改），不支持按文件大小动态调整；S3 对非末片有 5MB 下限，本单的 8MB 满足该约束。
2. 上传会先把分片落地到对象存储，再由服务端下载合并后的对象做 sha256 与 ffprobe；2GB 上限下峰值需要约一份文件大小的本地临时空间（下载走临时文件，用完即删）。若要完全避免本地落盘，可在对象存储侧改用分段 ETag 校验，但那样无法对整体内容做 sha256 复核。
3. 断点续传的进度查询会返回全部缺失片号；分片数上限 10000（2GB / 8MB = 256 片，实际远低于上限）。
4. 未实现分片上传的并发写入互斥：同一片并发 PUT 时后写覆盖先写，片级元数据以最后一次为准；这与 S3 multipart 的语义一致。
5. 本单不含病毒扫描、内容审核与音频转码；这些属于下游处理工单。
6. 仓库内不保存任何凭据；`.env.example` 只列变量名与填写说明，部署时由 Secret 注入真实值。

## 9. 安全与合规

- 桶名、端点、密钥、维护令牌全部来自环境变量；`STORAGE_BACKEND=s3` 且缺少 `S3_BUCKET`/`S3_ACCESS_KEY_ID`/`S3_SECRET_ACCESS_KEY` 时启动即失败，不会静默回退到内置默认配置。
- 令牌只存 sha256 摘要，请求日志不打印 Authorization 头。
- 对象键按 `org/{org_id}/project/{project_id}/audio/{upload_id}/raw` 组织，跨 org 访问在三处被拦：路由层 403、项目查询 404、会话查询 404。
- 依赖中无向境外发送数据的第三方 SDK；对象存储端点由部署环境指定（客户自有云账号）。
- 全部测试数据为合成音频与虚构栏目名，不含真实企业或个人身份信息。
