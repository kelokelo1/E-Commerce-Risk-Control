# 电商实时风控系统 (E-Commerce Risk Control)

<p align="center">
  <strong>面向电商核心交易链路的实时风险控制、图谱反欺诈与 LLM 辅助研判平台</strong>
</p>

<p align="center">
  <img src="https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white" alt="Python 3.12" />
  <img src="https://img.shields.io/badge/FastAPI-0.115-009688?logo=fastapi&logoColor=white" alt="FastAPI" />
  <img src="https://img.shields.io/badge/React-18-61DAFB?logo=react&logoColor=black" alt="React 18" />
  <img src="https://img.shields.io/badge/TypeScript-5.7-3178C6?logo=typescript&logoColor=white" alt="TypeScript" />
  <img src="https://img.shields.io/badge/PostgreSQL-16-4169E1?logo=postgresql&logoColor=white" alt="PostgreSQL" />
  <img src="https://img.shields.io/badge/Redis-7.4-DC382D?logo=redis&logoColor=white" alt="Redis" />
  <img src="https://img.shields.io/badge/Kafka-3.9-231F20?logo=apachekafka&logoColor=white" alt="Kafka" />
  <img src="https://img.shields.io/badge/Neo4j-5.26-4581C3?logo=neo4j&logoColor=white" alt="Neo4j" />
  <img src="https://img.shields.io/badge/License-MIT-green.svg" alt="License: MIT" />
</p>

系统覆盖**羊毛党刷券、黄牛恶意囤货、虚假交易刷单、恶意退款索赔**四类高频电商风险场景，打通「事件接入 → 实时特征计算 → 名单/规则/模型多引擎评分 → 四态仲裁 → 案件复核与图谱溯源 → 业务处置 → 哈希链审计」的完整闭环。

---

## 目录

- [页面预览](#页面预览)
- [核心决策链路](#核心决策链路)
- [功能模块](#功能模块)
- [技术栈](#技术栈)
- [快速开始](#快速开始)
  - [环境要求](#环境要求)
  - [启动依赖与前后端](#启动依赖与前后端)
  - [演示账号与服务地址](#演示账号与服务地址)
- [关键设计要点](#关键设计要点)
- [项目结构与文档](#项目结构与文档)
- [License](#license)

---

## 页面预览

| 风控态势大盘 | 审核工作台与案件列表 |
| --- | --- |
| ![风控态势大盘](docs/images/02-dashboard.png) | ![案件列表](docs/images/04-cases-list.png) |

| 系统判定与规则明细 | 关联实体图谱（Neo4j） |
| --- | --- |
| ![规则命中明细](docs/images/06-case-rules.png) | ![关联实体图谱](docs/images/09-case-graph.png) |

| LLM 辅助研判（带证据引用） | 策略规则与条件树配置 |
| --- | --- |
| ![LLM 研判结果](docs/images/10d-llm-review.png) | ![风控规则](docs/images/11-strategy-rules.png) |

| 事件仿真与链路回溯 | 模型评估与哈希链审计 |
| --- | --- |
| ![仿真结果链路](docs/images/16-lab-result.png) | ![审计日志与哈希链校验](docs/images/24-audit-chain.png) |

---

## 核心决策链路

```mermaid
flowchart LR
    A["业务事件接入<br/>login / coupon / order / pay / after_sale"] --> B["事件网关<br/>字段校验 · 幂等 · traceId"]
    B --> C["名单快速裁决<br/>黑名单 > 白名单 > 灰名单"]
    C --> D["实时特征引擎<br/>Redis ZSET 滑动窗口 (t-W, t]"]
    D --> E["规则评分引擎<br/>可视化条件树 · 累加封顶 100"]
    D --> F["模型推理引擎<br/>HistGradientBoosting · 可解释贡献"]
    E --> G["综合仲裁<br/>combined = max(规则+灰名单, 模型)"]
    F --> G
    G --> H1["Pass 放行"]
    G --> H2["Challenge 二次验证<br/>一次性凭据 + 邮件投递"]
    G --> H3["Review 转人工审核<br/>冻结证据链 + 自动建案"]
    G --> H4["Reject 拦截<br/>自动建案 + 业务处置"]
    H2 & H3 & H4 --> I["同事务 Outbox → Kafka → Neo4j 图谱 & 哈希链审计"]
```

### 决策分级（阈值支持策略版本动态调整）

| 综合风险分 | 风险等级 | 默认动作 |
| :---: | :---: | --- |
| `0 – 59` | 低风险 | `Pass` 放行 |
| `60 – 79` | 中风险 | 满足挑战条件时 `Challenge` 二次验证，否则 `Review` 转人工审核 |
| `80 – 100` | 高风险 | `Reject` 直接拦截并自动建案 |

> 黑名单命中直达 `Reject`；仅白名单命中直达 `Pass`；灰名单作为显式风险信号按策略分值参与综合评分。

---

## 功能模块

| 模块 | 核心能力 |
| --- | --- |
| **风控态势大盘** | 实时事件量、拦截率、风险分布、规则命中排行、估算挽回资损、实时事件滚屏、延迟分位与一致性自检 |
| **审核工作台** | 多条件筛选、冻结证据链（规则 / 特征 / 名单 / 模型解释）、事实与推断分离画像、Neo4j 关联图谱与团伙筛查、人工研判处置 |
| **LLM 辅助研判** | 基于冻结案件证据调用 OpenAI 兼容模型生成研判摘要、逐条带 `evidenceRef` 的疑点及建议动作；**仅辅助研判，不参与自动判定或处置** |
| **策略与规则配置** | 规则 CRUD / 启停 / 退役 / 变更历史、可视化条件树构建器、策略版本发布与回滚、多维名单库批量导入、特征字典 |
| **事件仿真测试** | 表单 / JSON 双模式提交、模板一键载入、逐步判定链路回溯与全量规则求值明细（含未命中原因） |
| **二次验证管理** | 挑战记录查询、一次性验证码校验（Mailpit 真实投递）与受控复核 |
| **模型与回测** | scikit-learn 模型训练、混淆矩阵 / PR-AUC / 特征重要性评估报告、模型版本发布与回滚、策略回测对比 |
| **审计与系统运行** | 操作审计与字段差异对比、SHA-256 哈希链完整性校验、依赖组件健康监控、Outbox 队列重投、Redis 特征缓存重建 |

---

## 技术栈

| 层次 | 技术选型 | 职责说明 |
| --- | --- | --- |
| **基础设施** | PostgreSQL 16、Redis 7.4、Kafka 3.9 (KRaft)、Neo4j 5.26、Mailpit、Prometheus、Grafana | 全部使用官方镜像，`docker compose up -d` 一键拉起 |
| **后端服务** | Python 3.12、FastAPI、SQLAlchemy 2.0 (asyncpg)、redis-py、aiokafka、Neo4j Driver | 异步事件网关、双路径特征引擎、规则与模型运行时、案件与审计服务 |
| **机器学习** | scikit-learn (`HistGradientBoosting`) | 真实训练、评估、模型注册、版本切换与遮挡法可核查解释 |
| **前端控制台** | React 18、TypeScript 5.7、Vite、Ant Design 5、ECharts、TanStack Query | 态势看板、可视化规则条件树、图谱分析与多角色工作台 |
| **可观测性** | prometheus-client + 预置告警规则 + Grafana 看板 | `/metrics` 指标暴露与 `/healthz` 依赖探活 |

---

## 快速开始

### 环境要求

- **Docker Desktop / Docker Engine 24+**（支持 `docker compose` v2，建议机器内存 16 GB）
- **Python 3.12+**
- **Node.js 20+**

### 启动依赖与前后端

```bash
# 1. 克隆仓库并准备环境变量
git clone https://github.com/kelokelo1/E-Commerce-Risk-Control.git
cd E-Commerce-Risk-Control
cp .env.example .env

# 2. 启动基础设施容器（PostgreSQL / Redis / Kafka / Neo4j / Mailpit / Prometheus / Grafana）
docker compose up -d
docker compose ps   # 等待依赖状态全部为 healthy（首次约 1 分钟）

# 3. 初始化并启动后端
cd backend
python -m venv .venv
# Windows PowerShell:
./.venv/Scripts/python.exe -m pip install -r requirements.txt
./.venv/Scripts/python.exe -m scripts.init_db            # 建表并收紧审计表权限
./.venv/Scripts/python.exe -m scripts.seed_demo          # 写入演示账号、规则策略与四类场景数据
./.venv/Scripts/python.exe -m scripts.train_and_publish  # 训练并发布初始风控模型
bash scripts/run_api.sh                                  # 默认监听 0.0.0.0:8000

# 4. 启动前端（另开终端）
cd frontend
npm install
npm run dev                                              # 默认监听 http://localhost:5174
```

> 若使用 LLM 辅助研判，请在 `.env` 中设置 `LLM_ENABLED=true` 并填入 `LLM_BASE_URL`、`LLM_MODEL` 与 `LLM_API_KEY`。未配置时接口会显式返回 `503`，不影响主风控链路。

### 演示账号与服务地址

| 账号 | 密码 | 角色 | 权限范围 |
| --- | --- | --- | --- |
| `reviewer` | `Reviewer@123` | 风控审核员 | 查看案件、冻结证据与关联图谱，执行复核与处置 |
| `strategist` | `Strategist@123` | 风控策略师 | 维护规则、名单库、事件仿真、回测与模型发布 |
| `admin` | `Admin@123` | 系统管理员 | 系统运行监控、审计哈希链校验与缓存重建 |

| 服务 | 访问地址 |
| --- | --- |
| 前端控制台 | `http://localhost:5174` |
| 后端 API / Swagger | `http://localhost:8000/api/v1` · `http://localhost:8000/docs` |
| 健康检查 | `http://localhost:8000/healthz` |
| Mailpit（验证码邮件） | `http://localhost:8025` |
| Neo4j Browser | `http://localhost:7474`（`neo4j / risk_graph_pass`） |
| Prometheus / Grafana | `http://localhost:19090` · `http://localhost:3000` |

---

## 关键设计要点

1. **特征计算双路径一致性**：线上热路径 `compute()` 使用 Redis ZSET 滑动窗口（先写后读，窗口边界 `(t-W, t]`），仿真与回测路径 `recompute()` 基于 `risk_events` 区间聚合；分母为零的比率特征显式标记 `not_applicable` 而不伪装为 `0`。
2. **决策与业务单据同事务 + Outbox**：事件、决策证据、业务动作、案件与 `evidence_outbox` 在同一数据库事务内提交，再由后台 Worker 异步可靠投递至 Kafka 与 Neo4j，避免决策已返回而证据丢失。
3. **规则与模型保守融合**：`combined = max(min(100, Σ规则分 + 灰名单分), 模型分)`，确保模型低分不会抵消高危确定性规则；模型不可用时显式标注 `modelScore = null`，不伪造推理结果。
4. **分层不可篡改审计**：数据库运行时角色 `risk_app` 对 `audit_logs` 仅授 `SELECT / INSERT`，配合触发器 `trg_audit_immutable` 阻断修改与删除，并通过 `SHA-256` 哈希链提供完整性校验。
5. **Challenge 受控复核**：验证码仅存 HMAC 哈希并绑定用户、事件与一次性凭据；验证通过后仅剔除 `challengeResolvable = true` 的身份不确定性规则贡献，其余风险证据完整保留并重新仲裁。

---

## 项目结构与文档

```text
.
├── docker-compose.yml       # PostgreSQL / Redis / Kafka / Neo4j / Mailpit / Prometheus / Grafana 编排
├── .env.example             # 环境变量模板
├── infra/                   # Prometheus、Grafana 与 PostgreSQL 权限初始化配置
├── backend/
│   ├── app/
│   │   ├── api/             # FastAPI 路由与权限依赖
│   │   ├── core/            # 配置、数据库连接、Redis/Neo4j 客户端、安全与审计哈希链
│   │   ├── db/              # SQLAlchemy ORM 模型
│   │   ├── domain/          # 事件契约、枚举与特征字典
│   │   ├── engine/          # 名单、特征、规则、模型推理与综合仲裁引擎
│   │   ├── ml/              # 数据集构建与模型训练评估
│   │   ├── services/        # 业务处置、案件、挑战、图谱、画像、仿真与 LLM 研判服务
│   │   ├── simulator/       # 四类风险场景数据生成器与默认规则种子
│   │   └── workers/         # Outbox 投递与 Kafka 消费者
│   └── scripts/             # 建表初始化、演示数据、模型训练与 API 启动脚本
├── frontend/                # React 18 + TypeScript + Ant Design 5 + ECharts 前端控制台
└── docs/                    # 架构设计、API 契约、运维手册与界面截图
```

- [系统架构与数据模型](docs/architecture.md)：整体架构、选型依据、核心表结构与设计取舍
- [API 接口契约](docs/api-contract.md)：全量接口定义、请求响应体与错误码规范
- [部署与运维手册](docs/operations.md)：启动排查、内存调优、备份恢复与数据重置清单

---

## License

本项目采用 [MIT License](LICENSE) 开源协议。
