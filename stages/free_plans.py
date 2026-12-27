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
