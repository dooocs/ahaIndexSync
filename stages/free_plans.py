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
