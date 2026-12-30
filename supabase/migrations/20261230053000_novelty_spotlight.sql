-- Seed prompt templates and pipeline parameters for Stage 3c: Novelty Spotlight (今日新东西).
begin;

insert into public.pipeline_params (key, value, description) values
  ('novelty_spotlight_enabled', 'true'::jsonb, '今日新东西（新概念/新产品/新仓库搜索空白度核验与周报首条置顶）开关'),
  ('novelty_max_candidates', '16'::jsonb, '单期进入搜索引擎足迹反查的候选新词上限'),
  ('novelty_max_deep_verify', '6'::jsonb, '单期通过低搜索足迹门禁后进入 LLM 新物种深度核验的上限'),
  ('novelty_max_repo_age_days', '14'::jsonb, '新仓库（new_repo）允许的最大 GitHub 建仓天数'),
  ('novelty_max_prior_external_hits', '2'::jsonb, '搜索引擎允许的最大非同源历史网页命中条数（<=2 视为全网近零检索）'),
  ('novelty_min_worthiness_score', '65'::jsonb, '当选周报第 1 条【今日新东西】的最低含金量分数线（0-100）')
on conflict (key) do update set
  value = excluded.value,
  description = excluded.description,
  updated_at = now();

insert into public.prompt_templates (name, stage, template, model, temperature, max_retries, request_interval) values
(
  'novelty_extract',
  'novelty',
  E'你是 AI 与开发者情报的新词抽取器。请检查以下候选条目，判断每条是否提出或发布了一个**具体的专有新概念/新术语、新产品名或新开源项目名**（值得去搜索引擎反查它是不是全网刚冒出来的新物种）。\n\n排除规则：\n- 大厂成熟模型/框架/工具（如 Claude、OpenAI、Gemini、LangChain、vLLM、Cursor、MCP 等）的常规更新、评测或教程，一律跳过（has_novel_term=false）；\n- 纯经验总结、行业评论、宕机新闻、生活职场讨论且没有提出专有新造词/新产品的，填 has_novel_term=false。\n\n候选列表：\n{candidates_block}\n\n请只输出合法 JSON：\n{\n  "items": [\n    {\n      "index": 1,\n      "has_novel_term": true,\n      "term": "精确专有名词或产品/概念名（<=32字）",\n      "novelty_kind": "new_concept 或 new_product 或 new_repo"\n    }\n  ]\n}',
  'deepseek-flash',
  0.15,
  2,
  0.2
),
(
  'novelty_verify',
  'novelty',
  E'你是「向上研究所」每周情报的首席“新物种侦探”（今日新东西栏目主编）。\n我们要寻找放在周报第一条的【今日新东西】：它必须是一个**刚刚诞生、在搜索引擎里几乎搜不到历史痕迹的全新技术概念、首发新产品或全新开源仓库**。\n\n系统已经对候选条目完成了确定性的【搜索引擎足迹探测】与【仓库/时间新鲜度校验】，数据如下：\n\n候选原始标题：{raw_title}\n中文导读标题：{processed_title}\n来源：{source_name}（类型：{content_type}）\n链接：{original_url}\n初步抽取的待核验新词/标识：{candidate_term}（初步分类：{candidate_kind}）\n\n【确定性外部足迹证据】\n- 搜索查询词：{search_query}\n- 全网非同源历史命中数：{prior_external_hits} 条（首发共鸣/同源命中：{launch_echo_hits} 条；判定级别：{footprint_label}）\n- 代码仓库创建信息：{repo_freshness_note}\n- 外部命中样本摘要：{search_samples_text}\n\n【原文摘要与核心正文】\n{body_excerpt}\n\n请严格审查并输出合法的 JSON 对象（不要输出任何额外解释或 Markdown 代码块）：\n\nis_genuine_new_thing:\n  - true / false 布尔值\n  - 只有同时满足以下 3 点才允许填 true：\n    1. 它确实提出了一个新造的技术概念/范式/协议（new_concept）、刚发布的新产品/开发工具（new_product），或刚建仓不久的原创开源项目（new_repo）；\n    2. 有真实的技术实质、代码实现或产品交付，绝不是标题党自嗨词、普通新闻事件、大厂成熟产品的常规小版本更新、也不是搬运复刻仓或 Awesome 汇总列表；\n    3. 结合【外部足迹证据】确认该词/项目并非早已普及的老概念或老工具。\n\nnovelty_kind:\n  - "new_concept" / "new_product" / "new_repo" 三选一（若 is_genuine_new_thing 为 false 填 "new_product" 占位即可）\n\nterm:\n  - 这个“新东西”最精准、简洁的专有名称或仓库标识（不超过 32 个字符，如 "ZeroClaw"、"Agentic WAL"、"acme/lite-sandbox"）\n  - 严禁填泛泛的通用词（如 "AI Agent"、"MCP"、"开源工具"）\n\none_liner:\n  - 一句话纯文本中文定义“它到底是什么”（18-48 字，直击本质，禁止写“这是一个…”等废话前缀，禁止使用 Markdown 符号）\n\nwhy_new:\n  - 1 段纯文本中文（45-125 字），讲清楚它新在哪里：填补了什么之前没人做的空白、或者提出了什么反常规的新机制，以及为什么值得开发者第一时间关注（禁止使用 Markdown 符号）\n\nworthiness_score:\n  - 0-100 整数，代表它作为周报第一条【今日新东西】的首发含金量\n  - 80-98：极具启发性的新概念/新协议、架构扎实且全网首发的新仓库或切中硬核痛点的新工具\n  - 65-79：有明确新意和实用价值的首发新项目/新产品\n  - 0-64：新意不足、包装大于实质、老生常谈或非新物种',
  'deepseek-flash',
  0.15,
  2,
  0.2
)
on conflict (name) do update set
  stage = excluded.stage,
  template = excluded.template,
  model = excluded.model,
  temperature = excluded.temperature,
  max_retries = excluded.max_retries,
  request_interval = excluded.request_interval,
  version = public.prompt_templates.version + 1,
  updated_at = now();

notify pgrst, 'reload schema';
commit;
