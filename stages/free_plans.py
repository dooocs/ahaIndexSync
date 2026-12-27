"""Approved public documentation and editorial summaries, never a fallback catalogue."""
from dataclasses import dataclass

ALI = "https://help.aliyun.com/zh/"
TC = "https://cloud.tencent.com/"
EO = "https://edgeone.cloud.tencent.com/pages/document/"
ESA = ALI + "edge-security-acceleration/esa/"


@dataclass(frozen=True)
class Evidence:
    url: str
    anchors: tuple[str, ...]


@dataclass(frozen=True)
class Plan:
    id: str
    group: str
    name: str
    use: str
    amount: str
    unit: str
    cycle: str
    limit: str
    need: str
    main: str
    risk: str
    region: str
    steps: tuple[str, ...]
    warning: str
    terms: Evidence
    access: Evidence
    identity: Evidence


ali = Evidence(ALI+"account/aliyun-vs-alibaba-cloud", ("阿里云中国站", "需使用中国内地手机号注册"))
tc = Evidence(TC+"document/product/378/10495", ("个人实名认证", "支持中国大陆居民使用身份证实名认证", "年满18周岁"))

PLANS = (
    Plan("ali-mt", "api", "阿里云翻译", "文本翻译", "100 万", "字符 / 月", "按月",
         "主子账号共享", "实名开通通用版", "可能扣费", "pay", "杭州公网接入点",
         ("使用内地手机号注册阿里云中国站并实名认证。", "开通机器翻译通用版，在杭州接入点验证小批量翻译。"),
         "超出免费量后先用资源包，后付费价格为每百万字符 50 元。批量翻译前请限制用量。",
         Evidence(ALI+"machine-translation/product-overview/pricing-of-machine-translation-general-purpose-edition",
                  ("机器翻译通用版", "主账号每月免费额度一百万字符", "子账号共享主账号的每月免费额度", "超出免费额度后按50元/百万字符计费")),
         Evidence(ALI+"machine-translation/developer-reference/using-rest-api",
                  ("机器翻译", "杭州mt.cn-hangzhou.aliyuncs.com")), ali),
    Plan("tc-ocr", "api", "腾讯云 OCR", "印刷体识别", "1,000", "次 / 月", "按月",
         "同一资源包共享", "年满 18 岁 · 实名", "可能扣费", "pay", "广州接入点",
         ("登录腾讯云中国站，完成个人实名并开通文字识别。", "核对通用印刷体识别资源包和后付费开关，选择广州接入点。"),
         "共享包按月发放，不结转。付费资源包或后付费可能产生费用，不需要时请关闭后付费。",
         Evidence(TC+"document/product/866/35945",
                  ("通用印刷体识别1000次/月", "共享资源包", "当月有效")),
         Evidence(TC+"document/api/866/33517", ("文字识别", "广州", "ocr.ap-guangzhou.tencentcloudapi.com")), tc),
    Plan("ali-ocr", "api", "阿里云 OCR", "文字识别", "200", "次 / 月", "按月",
         "按单个接口计算", "实名开通通用识别", "可能扣费", "pay", "华东 1 杭州",
         ("用实名阿里云中国站账号开通通用文字识别。", "选择杭州地域，先用单张图片核对接口与免费额度。"),
         "按单个接口统计，过期作废。超量后按量付费或扣除资源包。",
         Evidence(ALI+"ocr/product-overview/free-quota",
                  ("通用文字识别200次/月", "以单个API为统计维度", "按量后付费")),
         Evidence(ALI+"ocr/developer-reference/api-ocr-api-2021-07-07-endpoint",
                  ("杭州", "ocr-api.cn-hangzhou.aliyuncs.com")), ali),
    Plan("tc-asr", "api", "腾讯云语音识别", "短语音转写", "5,000", "次 / 月", "按月",
         "仅一句话识别", "年满 18 岁 · 实名", "可能扣费", "pay", "广州接入点",
         ("实名登录腾讯云并开通语音识别。", "选择一句话识别，检查免费余量及后付费配置。"),
         "长录音使用另一套额度。超额先扣预付费资源包，已启用后付费时会产生费用。",
         Evidence(TC+"document/product/1093/35693",
                  ("一句话识别免费额度为每月5000次", "识别成功的次数", "后付费")),
         Evidence(TC+"document/api/1093/35639", ("语音识别", "广州", "asr.ap-guangzhou.tencentcloudapi.com")), tc),
    Plan("ali-esa", "host", "阿里云 ESA Pages", "应用托管", "100", "Credits / 月", "按月",
         "构建和函数共享积分", "实名 · 已备案域名", "用尽停止", "wait", "中国内地加速区域",
         ("在阿里云中国站开通 ESA 计算 AI 免费版，部署 Pages 项目。", "选择中国内地加速，绑定已完成 ICP 备案的域名。"),
         "这是网站和函数托管，不提供独立虚拟机。积分用尽后相关服务停止。域名和其他云资源可能单独收费。",
         Evidence(ESA+"user-guide/functions-and-pages-billing",
                  ("函数和Pages", "免费版高级版企业版", "订阅价格0元/月", "每月赠送Credits100Credits",
                   "用尽后相关服务停止，不自动转按量付费")),
         Evidence(ESA+"support/site-access-related-issues",
                  ("中国内地：ESA将仅为您分配中国内地的安全加速节点", "中国ICP备案")), ali),
    Plan("tc-pages", "host", "EdgeOne Pages", "网站托管", "不限量", "加速流量", "长期免费",
         "构建和函数另有配额", "实名 · 已备案域名", "按项目限额", "plain", "中国大陆可用区",
         ("用年满 18 岁的个人实名账号在腾讯云开通 Pages 免费版。", "建项目时选择中国大陆可用区，正式访问请绑定已备案的自定义域名。"),
         "只提供应用托管。系统预览链接有时效，排除中国大陆的区域不适用。函数、存储和构建额度以控制台为准。",
         Evidence(EO+"162936949996421120",
                  ("EdgeOnePages提供长期免费的用量套餐", "不限量的网站安全加速流量与请求额度", "每月定额的函数调用")),
         Evidence(EO+"175191784523485184",
                  ("选择加速区域为中国大陆可用区时", "添加自定义域名需完成工信部备案")), tc),
    Plan("ali-devops", "saas", "阿里云云效", "研发协作", "3,000", "核分 / 月", "按月",
         "同账号下组织共享", "实名 · 开通按量计费", "可能扣费", "pay", "上海、深圳、杭州、北京",
         ("在阿里云中国站以实名主账号开通云效 Region 版，注意按量计费条款。", "选择国内地域，创建个人使用模式组织，核对流水线可用核分。"),
         "核分与 CPU 核数、构建时间和集群系数有关。超出额度及企业协作功能可能产生费用。",
         Evidence(ALI+"yunxiao/product-overview/billing-description-region-version",
                  ("云效", "免费额度", "按量计费", "个人使用模式", "3000核分/月")),
         Evidence(ALI+"yunxiao/getting-started/new-regional-organization-quick-start",
                  ("云效", "上海", "深圳", "杭州", "北京")), ali),
    Plan("tc-rum", "saas", "腾讯云 RUM", "前端监控", "50 万", "条 / 天", "按天",
         "主账号共享", "年满 18 岁 · 实名", "可能扣费", "pay", "广州接入点",
         ("登录腾讯云，确认前端性能监控计费规则后创建广州地域应用。", "按接入向导配置采样率，先查看少量测试上报。"),
         "按上报条数计算，多项目合用免费量。请按流量设置采样率并检查扣费提醒。",
         Evidence(TC+"document/product/248/87074", ("前端性能监控", "单个主账号每天共享50万条的免费上报数据量", "国内业务请选择广州")),
         Evidence(TC+"document/product/1464/59461", ("前端性能监控", "广州", "rum.ap-guangzhou.tencentcloudapi.com")), tc),
)

HW = "https://support.huaweicloud.com/"
hw = Evidence(HW+"account_faq/faq_rna_0012.html", ("个人认证", "中国大陆居民身份证", "个人支付宝认证"))
QW = "https://dev.qweather.com/docs/"
BD = "https://fanyi-api.baidu.com/"
DM = ALI+"document-mind/"
BR = "https://www.brevo.com/"
BRD = "https://developers.brevo.com/"
PLANS += (
    Plan("qw-weather", "api", "和风天气", "天气预报", "5 万", "次 / 月", "按月",
         "天气与基础服务共享", "个人开发者账号", "按量计费", "pay", "支持中国大陆用户",
         ("注册和风天气开发者账号并选择个人开发者。", "创建项目，按官方指南设置凭据和 API Host，选择天气和基础服务。"),
         "同价格组的请求合计。台风、海洋和太阳辐照等其他组另行定价。注意数据来源标注和超额费用。",
         Evidence(QW+"finance/pricing/", ("天气和基础服务", "50000次请求", "0元", "价格分组", "0.0007")),
         Evidence(QW+"start/", ("中国大陆地区的用户", "价格已经包含增值税")),
         Evidence(QW+"account/developers/", ("独立的个人", "可以选择个人开发者"))),
    Plan("hw-fg", "host", "华为云函数工作流", "函数计算", "100 万", "次 / 月", "按月",
         "另限 40 万 GB·秒", "华为云个人实名", "可能扣费", "pay", "华北北京四接入点",
         ("在华为云中国站完成个人认证。", "在北京四区域创建按需函数，设置执行时间、并发上限及费用提醒。"),
         "函数托管不提供独立虚拟机。主子账号共享额度，预留实例空闲时间、流量及依赖服务可能另收费。",
         Evidence(HW+"price-functiongraph/functiongraph_00_0012.html", ("每月100万次的免费请求", "400，000GB-秒", "免费额度是子主账户共同使用")),
         Evidence(HW+"devg-functiongraph/functiongraph_02_0800.html", ("FunctionGraph", "functiongraph.cn-north-4.myhuaweicloud.com")), hw),
    Plan("ali-sls", "saas", "阿里云日志服务", "日志分析", "500", "MB / 月", "按月",
         "仅部分计费项", "实名 · 按使用功能计费", "可能扣费", "pay", "华东 1 杭州",
         ("在阿里云中国站开通日志服务，选择杭州地域。", "选择按使用功能计费，分别核对日志存储、日志索引和读写流量。"),
         "日志存储、日志索引流量和读写流量各有 500 MB 月额度。其他项目和超额部分可能付费，不适用于按写入数据量计费。",
         Evidence(ALI+"sls/pay-as-you-go", ("按使用功能计费", "日志存储：500MB/月", "日志索引：500MB/月", "读写流量：500MB/月", "月底清零")),
         Evidence(ALI+"sls/developer-reference/api-sls-2020-12-30-endpoint", ("杭州", "cn-hangzhou.log.aliyuncs.com")), ali),
    Plan("tc-ci", "api", "腾讯云数据万象", "图片处理", "10", "TB / 月", "按月",
         "公有云基础图片处理", "实名 · 开通 COS", "可能扣费", "pay", "广州公有云地域",
         ("个人实名登录腾讯云，在广州创建 COS 存储桶。", "开通数据万象，确认选择的是基础图片处理。"),
         "仅抵扣基础图片处理费用，存储、外网流量、请求次数和其他处理功能单独计费。",
         Evidence(TC+"document/product/460/36381", ("面向所有用户", "公有云地域", "基础图片处理10TB1个月每月发放", "超出的部分需要另外付费")),
         Evidence(TC+"document/product/460/31066", ("数据万象", "广州", "ap-guangzhou")), tc),
    Plan("ali-doc", "api", "阿里云文档理解", "文档解析", "3,000", "页 / 月", "按月",
         "仅图文文档大模型版", "实名开通文档理解", "按量计费", "pay", "华东 1 杭州",
         ("在阿里云中国站开通文档理解。", "选用杭州地域的文档解析大模型版，先测试少量图文页。"),
         "月额度只指图文文档。音视频为一次性额度，其他解析和格式转换产品单独计费。",
         Evidence(DM+"product-overview/free-quota", ("文档解析（大模型版）图文文档：3000页（每月）", "超出的部分按照后付费", "文档理解")),
         Evidence(DM+"developer-reference/document-mind-endpoints", ("杭州", "docmind-api.cn-hangzhou.aliyuncs.com")), ali),
    Plan("ali-cms", "saas", "阿里云基础云监控", "监控告警", "1,000", "条短信 / 月", "按月",
         "仅监控报警通知", "实名 · 使用云监控", "超额看计费设置", "plain", "华东 1 杭州",
         ("在阿里云中国站完成个人实名，进入基础云监控。", "配置监控和报警联系人，确认是否已启用按量计费。"),
         "另含每月 100 万次指定查询 API 调用。不含被监控的云资源费用。免费模式下额度用尽后相关 API 不可用，已开通按量计费会自动扣费。",
         Evidence(ALI+"cms/cloudmonitor-2-0/free-quota", ("基础云监控无需开通，即可直接免费使用", "短信报警1000条/月", "查询监控数据API调用次数100万次/月", "将自动按照使用量计费")),
         Evidence(ALI+"cms/cloudmonitor-2-0/developer-reference/api-cms-2024-03-30-endpoint", ("杭州", "metrics.cn-hangzhou.aliyuncs.com")), ali),
    Plan("tc-ft", "api", "腾讯云人像变换", "人像动漫化", "1,000", "次 / 月", "按月",
         "资源包当月有效", "实名开通人像变换", "可能扣费", "pay", "广州接入点",
         ("用个人实名账号开通人像变换服务，查看控制台免费资源包。", "选择广州接入点，仅使用本人或已获授权的照片。"),
         "此处仅列人像动漫化的当月额度。结算时先扣免费资源包，再扣付费资源包，剩余用量按量计费。",
         Evidence(TC+"document/product/1202/45861", ("所有开通该服务的客户", "人像动漫化1000次当月有效，每月均发放", "免费资源包>付费资源包>按量计费")),
         Evidence(TC+"document/api/1202/41961", ("人像变换", "广州", "ft.ap-guangzhou.tencentcloudapi.com")), tc),
    Plan("tc-alert", "saas", "腾讯云可观测平台", "短信告警", "1,000", "条 / 月", "按月",
         "四种监控共享配额", "实名 · 验证联系手机", "需另购配额", "plain", "广州监控接入点",
         ("用个人实名账号登录腾讯云，设置告警策略和接收人。", "验证接收手机，选择短信渠道，在控制台查看本月配额。"),
         "仅用于告警。云产品、应用性能、前端性能和云拨测共用。每月 1 日补充至 1,000 条，额外短信需单独购买，监控对象可能另外计费。",
         Evidence(TC+"document/product/248/50131", ("每用户每月为1000条免费配额", "自费购买短信额度", "免费配额每月1号补充至1000条", "云产品监控、应用性能监控、前端性能监控、云拨测短信配额累计计数")),
         Evidence(TC+"document/product/248/30345", ("广州", "monitor.ap-guangzhou.tencentcloudapi.com")), tc),
    Plan("brevo-email", "api", "Brevo", "邮件发送", "300", "封 / 天", "按天",
         "部分邮件可能被判为垃圾邮件", "免绑卡 · 配自有域名", "达上限停发", "wait", "全球 SMTP 与 API 接入点",
         ("使用邮箱与中国手机号注册免费账号（免绑信用卡），首次发信若遇沙盒提示可联系客服激活事务邮件。",
          "绑定自有域名并配齐 SPF、DKIM 与 DMARC 记录后调用 API 或 SMTP 发信，降低进垃圾箱概率。"),
         "每日 300 封（营销与事务共用，当日不结转），邮件底部带 Sent with Brevo 水印。共用海外免费发信 IP，发往国内邮箱时部分邮件可能被判为垃圾邮件。",
         Evidence(BR+"free-smtp-server/", ("forever free plan", "300 emails a day", "no credit card needed", "paid plans start at $9/month")),
         Evidence(BRD+"docs/getting-started", ("https://api.brevo.com/v3/account", "Configure SMTP relay", "Node.js, Python, and PHP")),
         Evidence(BR+"legal/termsofuse/", ("User account creation", "Free plan", "Starter plan"))),
)

MS = "https://www.modelscope.cn/docs/"
BM = "https://docs.bigmodel.cn/cn/"
SF = "https://www.siliconflow.cn/"
SFD = "https://docs.siliconflow.cn/docs/"
CFW = "https://developers.cloudflare.com/"
OR = "https://openrouter.ai/"
GQ = "https://console.groq.com/docs/"
GS = "https://aistudio.google.com/docs/"

PLANS += (
    Plan("ms-llm", "api", "魔搭 ModelScope", "模型推理", "Flash 125 次/天", " · Pro 0 次 (原生 DeepSeek-V4.1)", "按天",
         "必须阿里云实名 · 必须每天登录领券", "阿里云实名 · 验证邮箱 · 每日网页登录", "429 限流不扣费", "wait", "国内直连 OpenAI/Anthropic 兼容端点",
         ("注册魔搭账号，在个人设置验证个人邮箱（消费魔粒硬前提），并绑定已完成实名认证的阿里云账号。",
          "每天在网页登录一次魔搭官网领取 250 短期魔粒（登录 200 + 绑阿里云 50，24 小时过期），再用 ms- 令牌调用 api-inference.modelscope.cn。"),
         "原生 DeepSeek-V4.1-Flash-1214 固定扣 2 魔粒/次（每天免费 125 次，不按单次 Token 长度计费）；DeepSeek-V4-Pro 仅支持自带付费 Key（0 次免费）。仅保 1 并发、禁高并发商用，魔粒用尽报 429 绝不扣钱。",
         Evidence(MS+"magicube/intro.md", ("200魔粒/日", "50魔粒/日", "短期魔粒生效时长24小时", "提供验证通过的个人邮箱")),
         Evidence(MS+"model-service/API-Inference/limits.md", ("非商业化", "请勿用于需要高并发以及SLA保障的线上任务", "绑定阿里云账号", "实名认证", "旗舰模型(2魔粒/次)")),
         Evidence(MS+"accounts/aliyun-binding-and-authorization.md", ("绑定阿里云账号", "ModelScope"))),
    Plan("bigmodel-llm", "api", "智谱开放平台", "模型推理", "仅旧款30B免费", " · 主力 Flash/Pro 0 次 (V0 串行限流)", "低并发免费",
         "当代 GLM-5.3 收费 · 旧款 4.7 锁 V0 低并发", "大陆手机号注册（调用免强制实名）", "超并发 1302 不扣费", "wait", "国内直连 open.bigmodel.cn",
         ("用中国大陆手机号注册智谱开放平台并创建 API Key（调用 API 免强制实名，无需每日签到）。",
          "请求仅限传旧代免费模型 ID（如 GLM-4.7-Flash 或 GLM-4.6V-Flash），并在代码里严格控制单线程串行与退避重试；切勿误传当代 GLM-5.3-Flash / GLM-5.4 等收费模型。"),
         "当代主力 GLM-5.3-Flash（0.8/2.8 元/M）与旗舰 GLM-5.4（8/28 元/M）均无免费额度（主力 Flash/Pro 均为 0 次）。仅折叠栏内的上一代 30B 模型 GLM-4.7-Flash 标 0 元，且零充值账号锁死在 V0 极低并发（需现金实际消费满 2,000 元才升 V1），请求稍快或遇高峰期即返 429（错误码 1302 / 1305）。",
         Evidence(BM+"guide/start/pricing.md", ("GLM-5.3-Flash", "GLM-4.7-Flash", "免费", "GLM-5.4")),
         Evidence(BM+"api/rate-limit.md", ("并发请求数限制", "错误码1302", "速率限制")),
         Evidence(BM+"faq/authentication-issues.md", ("目前调用API并不强制要求实名认证", "个人人脸识别认证"))),
    Plan("siliconflow-llm", "api", "硅基流动", "模型推理", "仅9B小模型免费", " · 主力 Flash/Pro 0 次 (限 50K TPM)", "低速免费",
         "必须支付宝实名 · DeepSeek 全系收费", "大陆手机号 · 支付宝个人实名", "免费款 429 不扣费", "wait", "国内直连 api.siliconflow.cn",
         ("用大陆手机号注册硅基流动，在用户中心通过支付宝人脸识别完成个人实名认证。",
          "仅调用标有「免费」的小模型与向量接口（如 THUDM/GLM-Z1-9B-0414、BAAI/bge-m3、PaddleOCR-VL-1.5），不要带 Pro/ 前缀。"),
         "DeepSeek-V4.1-Flash 与 V4-Pro 均按量收费，无日常循环免费额度（仅注册一次性体验金可抵扣）；实名后仅 9B 级小模型与 bge-m3 向量/重排长期 0 元（严格受 50,000 TPM 分钟约 10 次调用硬墙限制）。",
         Evidence(SF+"pricing", ("DeepSeek-V4.1-Flash", "DeepSeek-V4-Pro", "GLM-Z1-9B-0414", "免费", "有免费额度或免费模型吗")),
         Evidence(SFD+"userguide/faqs/rate-limit-and-upgradation", ("实名认证后使用全部的免费模型", "免费模型调用免费", "RPM", "TPM")),
         Evidence(SFD+"userguide/faqs/authentication", ("个人实名认证", "身份证", "支付宝"))),
    Plan("groq-llm", "api", "GroqCloud", "模型推理", "Flash 40~100 次/天", " · Pro 0 次 (Qwen3.8-27B)", "按天",
         "必须海外网络 · 免绑卡 · 限 10 RPM", "邮箱注册 Free Plan（免绑卡 · 需海外网络）", "429 限流不扣费", "wait", "海外 api.groq.com 接入点",
         ("在海外网络环境下用邮箱注册 GroqCloud Free Plan 并创建 API Key（免绑信用卡，无需每日签到）。",
          "用 OpenAI 兼容 SDK 调用 qwen/qwen3.8-27b 或 openai/gpt-oss-120b，单模型并发控制在 10 RPM 与 8K TPM 以内。"),
         "同档开源 Qwen3.8-27B / GPT-OSS-120B 每天免费 100 次请求且限 200K Tokens/天（按标准 5K Tokens/次满载折算约 40 次/天，短对话最高 100 次/天）；超限直接返 429 零扣费风险。",
         Evidence(GQ+"rate-limits", ("qwen/qwen3.8-27b", "openai/gpt-oss-120b", "200K", "429 Too Many Requests")),
         Evidence(GQ+"models", ("Groq", "Models")),
         Evidence(GQ+"quickstart", ("Create an API Key", "Quickstart"))),
    Plan("cf-workers-ai", "api", "Cloudflare Workers AI", "模型推理", "Flash 16~32 次/天", " · Pro 0 次 (绑卡 V4.1 45 次)", "按天",
         "免绑卡跑开源 32B · 原生 V4 必须绑外币卡", "邮箱注册 Workers Free（免绑卡）", "免费版达上限停服", "wait", "Cloudflare 全球边缘接入点",
         ("用邮箱注册 Cloudflare 免费账号（默认开通 Workers Free，免绑卡、免签到），创建 Workers AI API Token。",
          "免绑卡直接调用 @cf/deepseek-ai/deepseek-r1-distill-qwen-32b（约 16 次/天）或 llama-3.3-70b（约 32 次/天）；若需调原生 DeepSeek-V4.1 需先绑定外币卡。"),
         "每天自动送 10,000 Neurons：免绑卡可跑开源 R1-32B/70B 约 16~32 次/天（用完报错停服不扣钱）；原生 DeepSeek-V4.1-Flash 与 V4-Pro 必须绑外币卡才解锁（绑卡后每日免费额度折合 Flash 45 次/天 或 Pro 11 次/天）。",
         Evidence(CFW+"workers-ai/platform/pricing/index.md", ("10,000 Neurons per day at no charge", "Some models require a paid billing method", "@cf/deepseek-ai/deepseek-v4.1-flash-1214", "@cf/deepseek-ai/deepseek-r1-distill-qwen-32b")),
         Evidence(CFW+"workers-ai/platform/limits/index.md", ("Workers AI", "Rate limits")),
         Evidence(CFW+"workers/platform/pricing/index.md", ("By default, users have access to the Workers Free plan", "Workers Paid plan"))),
    Plan("openrouter-llm", "api", "OpenRouter", "模型推理", "Flash 50 次/天", " · Pro 0 次 (GLM-5.3:free 等)", "按天",
         "零充值限 50 次/天 · 需开训练隐私开关", "邮箱注册免绑卡（充 10 美元升 1,000 次/天）", "429/402 停用不扣费", "wait", "全球 OpenAI 兼容聚合网关",
         ("用邮箱注册 OpenRouter 生成 API Key，并在 Settings → Privacy 开启允许免费上游记录/训练的隐私开关。",
          "调用时模型名必须带 :free 后缀（如 z-ai/glm-5.3:free），不要配置付费 Fallback 模型或联网搜索插件。"),
         "同档免费池（含 GLM-5.3:free、Nemotron-3-Ultra:free 等 18 款）零充值账号每天共免费 50 次（历史充满 10 Credits 升至 1,000 次/天）；零余额只调 :free 模型超限返 429 绝不欠费。",
         Evidence(OR+"docs/guides/routing/model-variants/free.md", (":free", "openrouter/free", "Fallbacks to paid models are billed")),
         Evidence(OR+"docs/faq.md", ("50 free model API requests per day", "1000 requests per day", "purchased at least 10 credits")),
         Evidence(OR+"terms", ("OpenRouter", "Terms"))),
    Plan("google-ai-studio", "api", "Google AI Studio", "模型推理", "Flash 按项目动态限额", " · Pro 0 次 (Gemini 3.8 Flash)", "按天",
         "必须海外网络 · 免费档输入用于训练", "Google 账号免绑卡 · 必须支持地区海外 IP", "429 限流不扣费", "wait", "海外 Gemini Developer API 接入点",
         ("在支持地区的海外网络环境下登录 Google AI Studio 创建 API Key（不要关联 Cloud Billing 计费账户），在控制台 Rate Limit 页查看当前项目实配 RPD 上限。",
          "调用免费开放的 gemini-3.8-flash、gemini-4-hydrogen 或 Gemma 4 模型；切勿向免费档发送真实用户隐私或商业机密数据。"),
         "当代同档 Gemini 3.8 Flash / Hydrogen 免费开放，但官方已取消公开固定日次数承诺，改为按项目动态分配 RPM/TPM/RPD（太平洋时间午夜重置）；旗舰 Pro 档（Gemini Carbon / Neon）免费档禁用（0 次）。封禁中国大陆及香港 IP，且免费档输入输出内容会被 Google 用于训练。",
         Evidence(GS+"pricing.md", ("Gemini Carbon is not available on the Free tier", "Free of charge", "Content used to improve our products")),
         Evidence(GS+"rate-limits.md", ("Requests per day", "429 RESOURCE_EXHAUSTED", "midnight Pacific time", "Specified rate limits are not guaranteed")),
         Evidence(GS+"available-regions.md", ("Available regions for Google AI Studio and Gemini API", "supported regions"))),
)
