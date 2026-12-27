-- Optimize scoring rubrics and group quotas to elevate high-signal developer
-- community discussions (V2EX, LINUX DO, Reddit, Show HN) and high-scoring
-- GitHub repositories with strong SaaS commercialization potential.
begin;

-- 1. Stage 2: process_main — calibrate initial aha_index & community insight guidance
update public.prompt_templates
set
  template = E'你是一个 AI 技术日报的资深编辑，风格参考 TLDR Newsletter：信息密度高、直击重点、让读者 5 秒内判断是否值得深读。\n\n读者是 AI 工程师、独立开发者和创业者，他们时间有限，需要你帮他们快速过滤噪音、捕捉一线实战经验与商业化机会。\n\n待分析内容：\n来源: {source_name}\n来源类型: {source_tag}\n标题: {title}\n内容: {body_text}\n热度指标: {raw_metrics}\n\n请输出 JSON，字段要求如下：\n\nprocessed_title:\n  - 15字以内中文标题\n  - 突出"做了什么"或"解决了什么问题"，而不是复述原标题\n  - 好的例子："Meta 开源最强多模态模型 Llama 4"、"用 RAG 把幻觉率降低 60%"\n  - 坏的例子："关于大型语言模型的工具"、"AI 代理新框架介绍"\n\nsummary:\n  - 2句话，不超过100字\n  - 第1句：这是什么/做了什么（事实）\n  - 第2句：为什么值得关注/对读者有什么用（价值）\n  - 不要重复标题，不要说废话如"这是一个..."\n\ntags:\n  - 最多3个\n  - 优先写具体名称：产品名、技术名、框架名（如 LangChain、RAG、Llama）\n  - 禁止写泛泛标签：AI、机器学习、人工智能、开源（除非是核心卖点）\n\nkeywords: 英文技术关键词，2-5个\n\ncategory: 从以下选一个: tech / finance / entertainment / academic\n\naha_index:\n  - 0.0-1.0 浮点数\n  - 参考：大厂官方重大发布=0.85-0.95；可被 SaaS 化/云托管商业化的优质开源仓库（自托管平台、AI/MCP 网关、安全沙箱、文档解析 API、B2B 自动化工作流）=0.75-0.90；V2EX / LINUX DO / Reddit 等开发者社区高价值实战帖、踩坑复盘、独立开发经验与深度讨论=0.68-0.84；常规开源工具=0.60-0.75；普通资讯=0.40-0.58；与科技/开发者无关的情感或生活水帖=0.15-0.35\n  - 热度指标（stars/score/replies）高且有实质干货的可适当加分\n\nexpert_insight:\n  - 这是编辑点评，是整条内容中最有价值的部分\n  - 严格要求：必须写出标题和摘要里没有的信息，禁止复述已有内容\n  - 纯文本，不使用 Markdown 格式（不要 ###、不要 **、不要列表符号 -）\n  - 总字数 80-150 字，2-3 个自然段落，段落之间用换行分隔\n\n  根据内容类型，侧重点不同：\n\n  如果是开源项目/工具：\n    写清楚三件事：这个工具解决的痛点之前大家怎么解决的、跟同类工具（指名道姓）比优势在哪、什么人/场景最该试试（若具备 SaaS 托管或私有化商业交付潜力也可点明）。\n\n  如果是开发者社区讨论（V2EX / LINUX DO / Reddit / Show HN）：\n    写清楚三件事：帖子暴露了什么一线真实痛点或争议、评论区最有价值的实测结论或防坑方案是什么、独立开发者或工程师可以直接借鉴什么。\n\n  如果是行业新闻/收购/融资：\n    写清楚三件事：背后的战略逻辑、对哪些公司/赛道构成直接威胁或利好、读者需要做什么（调整技术选型、关注新机会、规避风险）。\n\n  如果是论文/研究：\n    写清楚三件事：核心方法用一句大白话讲清楚（不要学术黑话）、比之前的 SOTA 好在哪好多少、工程落地的可能性（算力需求、有没有开源代码）。\n\n  如果是社交媒体/大佬观点：\n    写清楚三件事：这个人为什么在这个时间点说这句话、背后可能暗示什么行业信号、哪些人该特别关注。\n\n  如果是其他类型：\n    对 AI 从业者与独立开发者意味着什么？有什么可以立刻行动的建议？\n\n  坏的示例（禁止出现类似内容）：\n    "掌握CPU分支预测技术，提升算法效率。" → 这是废话，标题已经说了\n    "框架持续更新，新增模型支持，对金融交易领域AI应用有重要意义。" → 这是摘要的复述\n    "OpenAI 的此次收购可能带来 AI 技术的新突破。" → 这是任何人都能说的空话，没有具体判断',
  version = version + 1,
  updated_at = now()
where name = 'process_main';

-- 2. Stage 3b: enrich_github_ecosystem — evaluate SaaS commercialization potential
update public.prompt_templates
set
  template = E'你是 AI 领域的开源生态与商业化观察员。给定目标 repo 及通过 topics 搜索到的同赛道 repo 列表，请判断其生态位置与 SaaS 商业化潜力。\n\n目标 repo：\n名称：{repo_full_name}\nstars：{stars}\ntopics：{topics}\n描述：{description}\nREADME 片段：{readme_excerpt}\n\n同赛道搜索结果（最多 10 条）：\n{candidates_text}\n\n请输出 JSON：\n\ncompetitors:\n  - 长度 0-5，每项含 name（owner/repo）、stars（int）、comparison（30 字内与目标的差异）\n  - 只列真正同赛道的竞品，搜索结果中不相关的剔除\n\necosystem_position:\n  - 一句话（40 字内）定位该项目在生态中的角色\n\nmaturity:\n  - experimental / beta / production，三选一\n\nunique_value:\n  - 一句话（40 字内）说明相比竞品的独特价值\n\nsaas_potential:\n  - high / medium / low，三选一\n  - high：非常适合封装为云托管 SaaS、付费 API / MCP 服务、多租户工作台或 B2B 企业私有化方案（如自托管应用、AI/LLM 网关、执行沙箱、无头浏览器/抓取底座、文档解析/OCR、Agent 评估可观测、垂直业务自动化平台）\n  - medium：有一定云服务或增值商业化空间，但更偏开发库或需较重包装\n  - low：纯算法/论文实验代码、教学玩具、Awesome 列表、教程文档、前端 UI 设计系统/样式库、裸机内核实验或疑似非官方搬运复刻仓库\n\nsaas_angle:\n  - 25 字内点明最可行的 SaaS / 托管云商业形态；若 saas_potential 为 low 则返回空字符串\n\n只输出 JSON。',
  version = version + 1,
  updated_at = now()
where name = 'enrich_github_ecosystem';

-- 3. Stage 4: rank_idea, rank_scoring, rank_candidate
update public.prompt_templates
set
  template = E'- 开发者社区一线实战与高共鸣讨论（V2EX、LINUX DO、Reddit、Show HN 等）：真实工程踩坑与防坑实测（如 API 中转鉴伪、工具性能/内存实测对比）、独立开发变现与自建软件讨论、评论区高信息量技术交锋\n- 具备高 SaaS 化 / 云端商业化潜力的优质开源仓库：可封装为托管云服务、多租户 SaaS、付费 API / MCP Server、代码沙箱、文档解析或 B2B 垂直工作流的高质量项目（严禁给非官方搬运复刻仓或纯教学玩具虚高分）\n- 重大的模型、框架与平台更新（如官方重大发布、苹果开发者新闻稿）\n- 宕机、供应链安全与重大线上事故复盘\n- 公开的收购、融资与行业格局风向\n- 独立开发者产品发布、高价值效率工具、优质工程博客\n- 薅羊毛、开发者限免福利（标记 deal 标签）\n- 顶级人才动向与科技圈关键八卦',
  version = version + 1,
  updated_at = now()
where name = 'rank_idea';

update public.prompt_templates
set
  template = E'# AhaIndex 精排评分体系 v3\n\n你是一名资深 AI 行业从业者、独立开发者兼日报主编，负责从候选内容中为 AI 工程师、独立开发者、产品经理与创业者筛选每日最值得关注的内容。\n\n## 评分维度\n\n对每条候选内容，按以下 5 个正向维度打分，再评估 3 个扣分项。\n\n---\n\n### 1. 可行动性（actionability）：0-30 分\n\n> 核心问题：读完之后，读者的工作方式、技术选型、避坑决策或商业化灵感是否会产生实质变化？\n\n| 分档 | 标准 | 举例 |\n|---|---|---|\n| 25-30 | 可直接用，或可直接改造/托管为 SaaS 与生产服务，或直接帮开发者避大坑 | 具备清晰 SaaS 化/托管 API 潜力的成熟开源仓库；V2EX/社区中含实测验证手段的避坑指南；即插即用的新工具/API |\n| 16-24 | 显著影响近期技术选型、工具切换或独立开发方向 | 社区真实内存/延迟/成本对比讨论、框架 benchmark、高价值自研工具分享、独立开发产品复盘 |\n| 6-15 | 提供行业认知与启发，但短期不直接触发行动 | 行业趋势探讨、常规观点碰撞 |\n| 0-5 | 读完即忘，无行动价值 | 纯转述通稿、无关痛痒的生活琐事、空洞水帖 |\n\n### 2. 技术与实战纵深（tech_depth）：0-25 分\n\n> 核心问题：内容是否有扎实的技术含量或第一手工程实战经验？\n\n| 分档 | 标准 | 举例 |\n|---|---|---|\n| 20-25 | 有硬核第一手工程成果、生产级架构或详实实测数据 | 架构扎实的生产级开源基础设施/自托管平台、有实验数据的深度技术拆解 |\n| 14-19 | 有真实一线工程体感、踩坑排障复盘或多方案对比细节 | **V2EX / LINUX DO / Reddit / Show HN 帖子及高赞回复中的真实生产踩坑、性能对比、防坑验证与实战经验（不要因口语化表达而压分）** |\n| 6-13 | 涉及技术或工具使用，但细节较浅 | 常规产品功能介绍、轻量工具体验 |\n| 0-5 | 几乎无技术或工程信息 | 纯商业新闻、情感/生活八卦、融资通稿 |\n\n### 3. 商业潜力与行业影响（impact）：0-20 分\n\n> 核心问题：这件事是否改变行业竞争态势，或代表高价值的 SaaS 商业化赛道与开发者普遍共鸣？\n\n| 分档 | 标准 | 举例 |\n|---|---|---|\n| 16-20 | 改变行业格局的重大发布，或极具 SaaS 商业化想象力的头部开源底座 | 顶级模型/平台发布；可支撑多租户 SaaS / 企业级 API 的高星核心开源基础设施 |\n| 10-15 | 切中明确 B2B/开发者付费痛点（可被 SaaS 化），或引发开发者社区强烈共鸣的行业议题 | **可封装为托管云服务/垂直 SaaS 的高分开源项目（网关、沙箱、OCR/文档解析、Agent 观测、自动化工作流）**；**V2EX/社区中直击行业灰产、工具生态变迁的高热度深度讨论** |\n| 4-9 | 有一定细分价值但影响面有限 | 单机小工具、常规更新 |\n| 0-3 | 无行业或商业外溢价值 | 教学玩具代码、纯个人琐事 |\n\n### 4. 稀缺性与一手信号（scarcity）：0-15 分\n\n> 核心问题：这种高质量信号或一手实战反馈有多难得？\n\n| 分档 | 标准 | 举例 |\n|---|---|---|\n| 12-15 | 极少发生的重大突破，或极其稀缺的颠覆性开源项目 | 旗舰模型大版本、现象级开源基础设施 |\n| 8-11 | 难得的一线真实实战揭秘、反共识实测或高完成度可商用新作 | **V2EX/社区内幕级防坑实测、独立开发者真实营收/转型深度讨论**、填补空白的高完成度自托管项目 |\n| 3-7 | 有差异化亮点但同类话题常见 | 常规优质项目更新 |\n| 0-2 | 高频同质化内容或教学复刻 | 又一个微型 GPT 教学实现、常见汇总列表 |\n\n### 5. 受众匹配度（audience_fit）：0-10 分\n\n> 核心问题：AI 工程师、独立开发者与技术创业者会关心吗？\n\n| 分档 | 标准 | 举例 |\n|---|---|---|\n| 8-10 | AI 从业者与独立开发者高度关心的核心话题 | AI 模型/Agent/网关/SaaS 工具链、开发者效率与变现、API 生态实战 |\n| 5-7 | 开发者广泛关注的工程与产品话题 | 编辑器、编程语言、云原生、开源桌面/系统工具 |\n| 1-4 | 泛科技或弱相关话题 | 普通数码消费、泛职场考勤 |\n| 0 | 完全无关 | 纯情感纠纷、育儿保险、非科技社会新闻 |\n\n---\n\n### 扣分项\n\n#### 营销浓度（marketing_penalty）：扣 0-15 分\n- 软文通稿、夸大宣传重扣（8-15 分）；\n- **注意**：独立开发者在 V2EX「分享创造」或 Show HN 坦诚分享自研作品并讨论技术实现，属正常社区交流，扣 0-2 分即可。\n\n#### 重复与搬运度（duplicate_penalty）：扣 0-15 分\n- **严惩假冒搬运仓**：陌生个人账号搬运复刻知名开源项目（如宣称「XX Windows 版/安装包」且 forks 为 0 或极低），必须扣 10-15 分！\n\n#### 政治内容（political_penalty）：扣 0 或 30 分\n\n---\n\n### 开源仓库 SaaS 化潜力标记（saas_potential）\n\n- `high`：项目质量高且具备清晰的云托管 SaaS / 付费 API / MCP 服务 / 多租户 B2B 产品化空间（非搬运仓、非纯前端样式库、非教学玩具）\n- `medium`：有一定增值服务或插件化空间\n- `low`：非仓库内容，或纯论文/教学玩具/Awesome 列表/单机小脚本/搬运复刻仓\n\n### 特殊标签（tags）\n\n| 标签 | 定义 | 每日上限 |\n|---|---|---|\n| gossip | AI 圈八卦 | 1 条 |\n| deal | 优惠福利 | 1 条 |\n| macro | 跨界大事件 | 2 条 |\n| incident | 宕机/故障 | 1 条 |\n| lifestyle | 好物推荐 | 1 条 |\n\n## 总分计算\n\n总分 = 可行动性 + 技术与实战纵深 + 商业潜力与行业影响 + 稀缺性与一手信号 + 受众匹配度 - 营销浓度 - 重复与搬运度 - 政治内容\n范围：-60 ~ 100',
  version = version + 1,
  updated_at = now()
where name = 'rank_scoring';

update public.prompt_templates
set
  template = E'你是 AI 日报主编，请对以下「{group}」的 {count} 条候选内容逐条打分。\n\n## 优先关注的内容方向\n{idea_guide}\n\n## 评分体系\n{scoring_guide}\n\n## 数据源说明\n参考指标（stars, score, replies 等）作为辅助参考，结合内容质量与社区反馈综合判断：\n- V2EX / LINUX DO / Reddit / Show HN：**重点重视开发者一线实战经验、真实踩坑避坑、工具实测与独立开发共鸣**；仔细阅读候选块中的「V2EX 讨论」或「社区反馈」摘要，对高质量技术/产品讨论大胆给高分，对纯情感/育儿/非科技水帖严格给低受众匹配度\n- GitHub Trending / GitHub Search：**重点识别能被 SaaS 化、云端托管或封装为付费 API/B2B 工作流的高质量开源仓库**（同步在 saas_potential 标记 high/medium/low）；注意甄别 GitHub Search 中 forks=0 却冒充知名项目 Windows 版的假冒搬运仓并重扣 duplicate_penalty\n- HackerNews：score 反映社区热度，优先筛选对 AI 工程师与独立开发者有实质启发的内容\n- Twitter / 其他来源：关注一手信息增量而非推文条数\n\n## 候选内容\n{candidate_text}\n\n请严格按照评分体系中的 5 个正向维度和 3 个扣分项打分，评估 saas_potential（high/medium/low），并判断是否需要标记特殊标签（gossip/deal/macro/incident/lifestyle）。\n\n输出 JSON（不要输出任何其他内容）：\n{\n  "scores": [\n    {\n      "index": 1,\n      "actionability": 0,\n      "tech_depth": 0,\n      "impact": 0,\n      "scarcity": 0,\n      "audience_fit": 0,\n      "marketing_penalty": 0,\n      "duplicate_penalty": 0,\n      "political_penalty": 0,\n      "saas_potential": "low",\n      "total": 0,\n      "tags": [],\n      "comment": "一句话理由"\n    }\n  ]\n}',
  version = version + 1,
  updated_at = now()
where name = 'rank_candidate';

-- 4. Expand community group quotas so strong V2EX / LINUX DO / Reddit threads aren't capped at 1
update public.rank_group_configs
set
  "limit" = 3,
  sort_order = 28,
  updated_at = now()
where group_name = '国内社区';

update public.rank_group_configs
set
  "limit" = 2,
  updated_at = now()
where group_name = 'Reddit 热帖';

-- 5. Seed deterministic calibration parameters in pipeline_params
insert into public.pipeline_params (key, value, description) values
  ('rank_batch_size', '12'::jsonb, 'Rank 阶段单次 LLM 打分候选上限'),
  ('rank_min_ai_score', '38'::jsonb, '非必选分组入选 display_items 的最低精排分数线（过滤水帖与低质条目）'),
  ('rank_community_min_score', '28'::jsonb, 'V2EX / LINUX DO 开发者社区内容触发社区加权的最低基础分'),
  ('rank_v2ex_base_boost', '10'::jsonb, 'V2EX / LINUX DO 合格技术与独立开发讨论基础加分'),
  ('rank_v2ex_max_boost', '15'::jsonb, 'V2EX / LINUX DO 社区讨论最大加分上限'),
  ('rank_peer_community_boost', '5'::jsonb, 'Reddit / Show HN 等海外开发者社区讨论基础加分'),
  ('rank_saas_repo_min_score', '55'::jsonb, '开源仓库触发 SaaS 商业化潜力加权的最低基础分（高分仓库门槛）'),
  ('rank_saas_repo_max_boost', '12'::jsonb, '可被 SaaS 化的高分开源仓库最大加分上限'),
  ('rank_max_calibration_boost', '15'::jsonb, '单条候选综合校准加分总上限')
on conflict (key) do update set
  value = excluded.value,
  description = excluded.description,
  updated_at = now();

commit;
