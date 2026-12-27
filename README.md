# 梭罗记账 SoloBooks · 小微经营账与财税协同工作台

<p align="center">
  <img src="brand/cover-16-9.png" alt="梭罗记账 SoloBooks —— 小微经营账与财税协同工作台" width="100%" />
</p>

<p align="center">
  <a href="https://solobooks.cn/login?utm_source=github_readme"><img src="https://img.shields.io/badge/%E2%98%81%EF%B8%8F%20%E4%BA%91%E7%AB%AF%E5%85%8D%E8%B4%B9%E7%89%88-0%E5%85%83%E6%B3%A8%E5%86%8C%E5%8D%B3%E7%94%A8-1747B0?style=for-the-badge" alt="云端免费版 · 0 元注册即用" /></a>
  <a href="#自托管快速开始"><img src="https://img.shields.io/badge/%F0%9F%90%B3%20%E8%87%AA%E6%89%98%E7%AE%A1-%E6%B0%B8%E4%B9%85%E5%85%8D%E8%B4%B9-0F7354?style=for-the-badge" alt="自托管 · 永久免费" /></a>
</p>

<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-SoloBooks_v2.0-blue.svg" alt="SoloBooks License v2.0" /></a>
  <a href="#工程成熟度与技术栈"><img src="https://img.shields.io/badge/Python-3.13-brightgreen.svg" alt="Python 3.13" /></a>
  <a href="#工程成熟度与技术栈"><img src="https://img.shields.io/badge/Vue-3.x-42b883.svg" alt="Vue 3" /></a>
</p>

很多人心里都有一条想出发的 318，困住小微经营者与创业者的，往往不是热爱的事，而是月底对不完的流水、记不完的手工 Excel 表。**我们坚信 AI 替代的从来不是人，而是消耗生命的机械劳动。**

**梭罗记账（SoloBooks）**是[芥子星辰](https://jiezixingchen.com)打造的**小微经营账与财税协同工作台**：一套系统同时跑通「老板前台经营视图 + 会计后台合规做账关账」，底层严格遵循《小企业会计准则》，凭证账表全合规、不用记两遍账。老板花 10 秒标记流水用途，就能告别手工 Excel、归集个人垫付并盯紧法定免税/低税临界点；合作财税机构也能通过 `/firm` 三端协同，渐进式把重点客户从低价机械报税升级为「一页纸经营与税负月报」高感知交付。

> 告别手工账，不交冤枉税；你花 10 秒标流水，会计审账出月报。不做糊涂账，合规用梭罗。

## 快速入口（按角色分流）

| 你的角色 | 推荐路径 |
|---|---|
| 👔 **老板 / 一人公司 / 财税机构**<br>不用懂代码、不用装环境 | **[在线直接体验（0 元免费注册）→](https://solobooks.cn/login?utm_source=github_readme)**（注册自带演示账套，30 秒上手；权益说明见 [免费版介绍](https://solobooks.cn/free?utm_source=github_readme)）<br>想看演示或反馈业务需求 → **[加微信沟通](#加微信看演示与反馈需求)** |
| 🧑‍💻 **开发者 / 自托管用户**<br>本地部署、MCP 接入或代码交流 | **[自托管快速开始 →](#自托管快速开始)** · **[AI 连接（37 个原生 MCP 工具）→](#ai-连接mcp)** · 欢迎 **[提 Issue / PR](#贡献)**<br>觉得项目有启发，欢迎顺手点个 **Star ⭐** 支持持续更新 |

## 产品演示

49 秒看懂 SoloBooks 月度结账闭环（导入发票流水 → AI 建议自动对账 → 五项核验锁账）与财税问答对话：

https://github.com/user-attachments/assets/64a6c4ec-66ee-4db3-94a3-e3a643d9aa8c

## 解决什么问题 & 适用边界

传统低价代账只抄发票不记流水，月底只发一句「已报税」；老板看不懂会计账，被迫另记手工 Excel，容易漏归集个人垫付、踩中季度 30 万 / 年度 300 万法定临界点，不知不觉多交冤枉税。

| 维度 | 专职会计 | 传统低价代账 | 梭罗记账 SoloBooks |
|---|---|---|---|
| **成本** | 年薪 8~15 万 | ¥200~500/月 | **云端免费版 0 元 / 开源自托管免费** |
| **账本质量** | 规范，但成本高 | 只抄发票不记流水，缺少业务背景 | 遵循《小企业会计准则》，票流账税一致 |
| **协同与答疑** | 依赖个人响应 | 只发「已报税」，沟通滞后 | 老板 10 秒标流水 + 合作会计审账 + 随时问答 |
| **经营掌控** | 专业报表偏晦涩 | 账本黑盒，被迫另记手工 Excel | 一本账同步出经营视图 + 经营与税负月报 |
| **数据归属** | 人员交接易断层 | 换服务交接繁琐 | **100% 归企业，云端/本地随时全量导出** |

**适用行业边界**（坦诚界定范围，减少选型试错）：

| 适配梯队 | 适用行业 | 核算支持 |
|---|---|---|
| **核心适配** | 现代服务与轻资产（软件/SaaS、设计创意、咨询、自媒体、商务服务） | 原生全闭环：收款开票、费用报销、薪酬个税、研发支出归集、公私往来核销 |
| **完整支持** | 商贸零售与轻型加工（电商、批发贸易、委外 OEM/ODM、当月交货定制工坊） | 存货简化闭环：原材料/库存商品/委托加工物资数量金额核算，月末一键结转成本 |
| **暂不适用** | 重度生产加工制造（自建产线、多级 BOM、跨月在产品、多工序车间成本分摊） | 超出边界，建议选用生产型 ERP |

## 核心能力

### 老板经营账与省税护栏
- **智能记账（人机双签）**：文字 / 语音 / 单据识别自动生成凭证草稿，**AI 只起草，入账必须人工确认**
- **微信 / 银行流水智能认领**：以真实流水为客观事实认领发票或凭证；微信账单支持逐笔或按月汇总生成综合凭证
- **企业专属记忆规则**：确认过的流水沉淀「对手方 + 用途 + 金额区间」，同类流水下次自动优先命中，规则可查可改可停用
- **老板私账与公私垫资隔离**：个人收支与垫付记录自动联动公司账目，归集合规转回，避开股东借款长期挂账风险
- **AI 经营分析与账本体检**：实时看清真利润、可用资金、应收账龄与免税临界点提醒

### 《小企业会计准则》合规内核
- **发票全流程与电子原件归档**：全电发票 Excel 导入、数电 XML/PDF/OFD 原件管理、AI 智能分类与进销项核对
- **月度结账向导**：五步向导 + 五项结账检查 + 跨期补记 / 暂估闭环，未配平不允许关账
- **完整标准财税报表**：资产负债表、利润表、现金流量表、所有者权益变动表、试算平衡、余额表、总账 / 明细账 / 序时账 / 多栏账
- **自助报税与申报小抄**：增值税、企业所得税预缴 / 汇算、经营所得个税（A/B/C 表）测算，一键生成申报底稿数据包
- **固定 / 无形资产与薪酬管理**：资产卡片自动折旧摊销、工资表导入、社保公积金计提、工资四凭证与研发工时分配
- **进阶核算**：科目级数量金额式核算、辅助核算与通用归集分摊、旧账期初导入与电子账簿打印 / ZIP 归档导出

### 财税协同与开放生态
- **财税工作室三端协同（`/firm`）**：多客户账套集中审账、老板端 10 秒确认业务用途、直出一页纸经营与税负月报
- **老板 / 会计双视图**：同一套账、同一个 URL 一键切换经营视角与专业视角，只改信息密度、不改权限
- **只读协审分享（Solo Audit Share）**：一键签发脱敏只读链接，银行或合作方免注册在线验账
- **多账本与角色权限**：支持多公司账套切换，提供 `owner / accountant / preparer / viewer` 四级权限

## AI 连接（MCP）

梭罗记账原生内置 **37 个原生 MCP 工具**（30 只读 + 7 写入/草稿）、**3 个内置 Prompt 模板**与 **4 类只读 Resource URI**，支持 **Claude Desktop、Cursor、Trae、WorkBuddy、通义千问 / 百炼** 等任何兼容 MCP 协议的客户端接入你的账本。

安全红线是**人机双签**：AI 只能查询账目与生成待确认草稿，**绝不直接过账或锁账**，且所有写入动作保留完整审计轨迹。

- 完整图文配置指南：[solobooks.cn/ai-connect](https://solobooks.cn/ai-connect?utm_source=github_readme)

## 两种免费用法

### ☁️ 云端免费版 —— 推荐大多数老板与财税团队

**[solobooks.cn](https://solobooks.cn?utm_source=github_readme) 注册即用，0 元起步**：

- **全功能无阉割**，与付费版功能一致，最多 3 个账套，注册自动生成演示账套
- 新用户**首月赠 20 万 AI Token**（新人可 ¥1 扩容至 100 万），次月起每月赠 **10 万 Token**
- 免买免运维服务器，云端自动更新与备份

👉 **[立即免费注册 →](https://solobooks.cn/login?utm_source=github_readme)**（标准版 ¥598/年含 1,000 万 Token 与 1 对 1 旧账导入，人机双签版 ¥2,980/年含会计师季审，详见 [免费与版本说明](https://solobooks.cn/free?utm_source=github_readme)）

### 🐳 开源自托管 —— 推荐开发者与数据敏感企业

- [SoloBooks License v2.0](LICENSE)：个人、个体工商户、一人公司与小微企业可**永久免费自托管**用于本企业内部真实记账
- 数据 100% 留在自己的服务器，开源自部署**默认关闭 Token 额度卡口**（`QUOTA_ENFORCEMENT_ENABLED=0`）
- 模型供应商无关：支持任何 **OpenAI 兼容协议** API（通义千问、DeepSeek、智谱 GLM 等）

## 自托管快速开始

> 依赖：Docker（推荐生产一键部署）；本地开发需 Python 3.13+、Node.js 与 PostgreSQL 16。

### 方式一：Docker Compose 一键部署（PostgreSQL + 后端 + 前端）

```bash
cd deploy
cp .env.staging.example .env   # 填入数据库密码、JWT_SECRET 与大模型 API Key
docker compose up -d
```

启动后浏览器访问 `http://localhost:8080`（默认绑定环回地址，生产环境通过宿主 Nginx 反向代理暴露 HTTPS）。

> 内存小于 4G 的机器建议先执行 `bash deploy/setup-swap.sh` 增加 swap，避免前端镜像构建 OOM。

**切换大模型供应商（OpenAI 兼容，零代码改动）**：在 `.env` 中配置 `LLM_BASE_URL`、`LLM_API_KEY` 与模型名即可切换至 DeepSeek、智谱 GLM 等 OpenAI 兼容服务（示例见 `backend/.env.example`）；不填时默认走阿里云百炼（`DASHSCOPE_API_KEY`）。

### 方式二：本地开发（后端 8001 / 前端 5173）

```bash
# 1. 启动本地 PostgreSQL 16
docker run -d --name solobooks-pg -e POSTGRES_USER=postgres -e POSTGRES_PASSWORD=postgres \
  -e POSTGRES_DB=solobooks -p 5432:5432 postgres:16-alpine

# 2. 后端：配置 backend/.env 后迁移建表并启动
cp backend/.env.example backend/.env   # 至少配置 DATABASE_URL 与大模型 API Key
cd backend && python -m alembic upgrade head && python -m uvicorn main:app --port 8001 --reload

# 3. 前端
cd web && npm install && npm run dev
```

打开 `http://localhost:5173`，注册后自动生成演示账套。

## 运行测试

```bash
cd backend && pytest      # 后端测试
cd web && npm run test    # 前端测试
```

## 工程成熟度与技术栈

财税是“错不起”的严肃领域，只做对话生成分录的 Demo 很容易，但真实经营容不得幻觉。自 **2026 年 4 月底**立项至今，项目已历经 **800+ 次提交**与持续打磨：

- 借贷平衡、已过账只准红冲、跨期结账锁、私卡垫资隔离等硬约束全数写入底层状态机与数据库规则；
- 仓库沉淀 **3,400+ 项自动化测试**（后端 pytest + 前端 Vitest），覆盖冲销幂等、银企对账回退、多主体隔离与申报口径边界——交付的是可直接记真实经营账的成熟系统，而非概念 Demo。

| 层 | 技术 |
|---|---|
| 后端 | Python 3.13 · FastAPI · SQLAlchemy (async) · Alembic · FastMCP |
| 数据库 | PostgreSQL 16 |
| 前端 Web | Vue 3 · TypeScript · Vite · Naive UI · Pinia · Tailwind CSS |
| 部署 | Docker Compose · Nginx |

```
.
├── backend/            # FastAPI 后端与复式记账核心
│   ├── agent/          # AI Agent 循环、工具注册与 MCP Server
│   ├── routers/        # API 路由（记账/账簿/报表/发票/银行/资产/税务/MCP…）
│   ├── services/       # 业务服务（记账/分类/对账/折旧/税表/归集/协审…）
│   ├── alembic/        # 数据库迁移
│   └── tests/          # 后端自动化测试
├── web/                # Vue 3 前端工程
│   └── src/pages/      # 页面（工作台/财税问答/账本/报表/结账/归集/财税协同…）
├── deploy/             # Docker Compose、Nginx 与环境模板
└── brand/              # 品牌素材（logo、封面、favicon）
```

> 官方多租户运营后台、移动端工程与内部开发/运维手册仅在私有仓库维护，不随开源库发布；外部 AI 接入文档见在线版 [AI 连接中心](https://solobooks.cn/ai-connect?utm_source=github_readme)。

## 加微信看演示与反馈需求

- **老板 / 一人公司 / 财税机构**：微信扫码加创始人，备注「GitHub」，可约演示、反馈业务需求或领取建账自查清单。
- **开发者**：欢迎提 Issue / PR 或点 **Star ⭐**；有技术交流或合作想法也可以扫码联系。

<img src="web/public/wechat-beta-qr.png" alt="微信扫码看演示或反馈需求" width="180" />

## 关于芥子星辰

梭罗记账由**芥子星辰（杭州）智能科技有限责任公司**持续研发维护——「芥子」是每一个普通个体、创业者与小微组织；「星辰」是人从机械繁琐的事务中被解放出来后，真正该奔赴的创造与生活。

| 产品 | 定位 | 地址 |
|---|---|---|
| **梭罗记账 SoloBooks** | 小微经营账与财税协同工作台 | [solobooks.cn](https://solobooks.cn?utm_source=github_readme) |
| **签小抄 VisaNote** | 30 分钟搞定规范签证材料与检查的 AI 工具 | [visanote.cn](https://visanote.cn) |
| **签证钱包 Visa Wallet** | 护照与签证有效期自动提醒管理工具 | [jiezixingchen.com/app/](https://jiezixingchen.com/app/) |

## 贡献

欢迎通过 Issue 报告问题、提出建议或提交 PR，贡献规范见 [CONTRIBUTING.md](CONTRIBUTING.md)。

## 许可证与商业授权

本项目采用 [SoloBooks 源码可用许可 v2.0](LICENSE)：

- **个人与企业自用**：个人、个体工商户、一人公司与小微企业可**永久免费自托管**用于本企业内部记账（包括产生经营收入的真实记账场景），享有阅读源码、自用修改与部署运行的完整自由。
- **商业使用限制**：未经芥子星辰（杭州）智能科技有限公司书面授权，**禁止**将本软件用于对外 SaaS 托管经营、按用户 / 多租户收费、或持牌代账机构向客户提供商业记账 / 报税服务。
- **商业授权（Partner License）**：如需多租户云端连接器、代账批量管户平台或商业联合运营授权，请联系 **founder@jiezixingchen.com**。

## 免责声明

本项目不构成任何税务、法律或财务建议。涉及税务申报等专业事项，请咨询持牌专业人士。
