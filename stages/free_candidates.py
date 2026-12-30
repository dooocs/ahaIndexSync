"""Projection for unverified directory results. Never grant an offer or a fetch permission."""
from collections import Counter
from hashlib import sha256
from datetime import timedelta
from urllib.parse import urlsplit
import re

from stages.free_discovery import WATCH, POLICIES

README = 'https://github.com/ripienaar/free-for-dev/blob/master/README.md'
DISALLOW = re.compile(
    r"\b(?:adult|porn|gambling|casino|phishing|botnet|malware|ddos|password cracking|darknet|vpn|residential prox(?:y|ies)|"
    r"free trial|trial only|us only|us residents only|outside china|excluding china|except china)\b|"
    r"\b(?:not (?:for|available in)|exclud(?:e|es|ing)) (?:mainland )?china|\b\d+[- ]day(?:s)? (?:free )?trial|"
    r"内地不可用|不支持中国大陆|仅限海外|试用|仅限新用户|整机|抽奖", re.I)
UNSAFE = re.compile(r'[<>@\\\x00-\x1f\u202a-\u202e]|https?:|www\.\S+/|\d{11,}|加群|返利|邀请码|代充|代领|微信号|请联系|扫码|公众号',re.I)

# Product-specific checks to make manual evaluation actionable. No guessed quota.
TOP = {
    'ms':('模型推理','核对魔粒消耗与有效期'), 'bigmodel':('模型推理','确认免费模型与并发'),
    'siliconflow':('模型推理','区分长期免费与赠金'), 'bd':('文本翻译','确认版本与超量计费'),
    'amap':('地图服务','核对商业授权与日限额'), 'map':('地图服务','区分个人与企业额度'),
    'gh':('代码数据','区分匿名和令牌限流'), 'om':('天气数据','核对署名与商用许可'),
    'br':('邮件发送','部分邮件可能被判为垃圾邮件'), 're':('邮件发送','核对域名验证与日限额'),
    'cf':('模型推理','核对模型消耗和地区'), 'or':('模型推理','核对免费模型和频率'),
    'tav':('联网搜索','核对单次查询积分'), 'serper':('联网搜索','确认额度是否重置'),
    'voice':('语音识别','核对速率与音频时长'), 'photos':('图片检索','核对授权与调用频率'),
    'pics':('图片检索','核对署名和生产配额'), 'lite':('IP 查询','确认可查询的字段'),
    'aq':('空气质量','确认数据覆盖和速率'), 'nasa':('科学数据','核对密钥与接口限额'),
    'library':('图书数据','核对请求频率与用途'), 'worker':('函数计算','核对请求量和 CPU 限制'),
    'oci':('云主机','核对绑卡、区域和库存'), 'render':('应用托管','核对休眠和流量规则'),
    'feishu':('团队协作','核对人数与容量限制'), 'gitee':('代码托管','区分个人版和企业版'),
    'supa':('后端服务','核对项目数和暂停规则'), 'linear':('项目管理','核对成员和任务上限'),
    'upt':('网站监控','核对监控频率和数量'), 'ali-agent':('运维智能体','核对云管范围与计费'),
}
USES = [
    (r'email|mail |smtp|inbox|newsletter','邮件服务'),(r'weather|climate','天气数据'),
    (r'currenc|exchange rate','汇率数据'),(r'geocod|\bmaps?\b|geolocation','地图定位'),
    (r'ocr|image|photo|picture|screenshot|video','图像视频'),
    (r'pdf|document generat','文档处理'),(r'ip address|ipinfo|geoip','IP 查询'),
    (r'web scrap|crawl|search engine|data extraction','网页检索'),
    (r'language model|llm|inference|machine learning|generative ai','模型服务'),
    (r'mock|testing|api develop','开发测试'),(r'webhook|automation|workflow','流程自动化'),
    (r'ci and cd|ci/cd|build pipeline|continuous integration','持续集成'),
    (r'analytics|metrics','数据分析'),(r'monitor|uptime|observability','监控告警'),
    (r'project management|task management','项目管理'),(r'design|icon|font','设计素材'),
    (r'database|postgres|mysql|nosql|redis|managed data','数据库'),
    (r'object storage|file storage|cloud storage','云存储'),(r'baas|backend','后端服务'),
    (r'function|serverless|lambda','函数计算'),(r'static site|static web|pages hosting','静态托管'),
    (r'virtual machine|vps|iaas|compute engine','云主机'),(r'container|kubernetes','容器托管'),
    (r'paas|web hosting|web app','应用托管'),
]
UNITS={'requests':'次请求','calls':'次调用','credits':'积分','emails':'封邮件','builds':'次构建','users':'人',
       'events':'个事件','images':'张图片','hours':'小时','minutes':'分钟','projects':'个项目',
       'gb':'GB','mb':'MB','tb':'TB','tokens':'tokens','checks':'次检查','messages':'条消息'}
PERIODS={'day':'天','month':'月','year':'年','week':'周','hour':'小时','minute':'分钟'}
QUOTA = re.compile(r'(?<![\w.,$-])([1-9][\d,]*(?:\.\d+)?)\s*('+'|'.join(UNITS)+
                   r')\s*(?:/| per )\s*('+'|'.join(PERIODS)+r')\b',re.I)


def numeric(text):
    match=QUOTA.search(text)
    if match and not re.search(r'\b(?:paid|costs?|trial|only for|starting at|per user)\b|\$',text,re.I):
        n,u,t=match.groups()
        if len(n)<=12 and not re.search(r'\.\d{3}$',n) and re.fullmatch(r'(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?',n):
            unit,period=UNITS[u.lower()],PERIODS[t.lower()]
            return f'{n} {unit} / {period}', '按'+period
    return '免费档待查','周期待查'


def norm(x):
    return re.sub(r'[^a-z0-9一-龥]','',x.lower())


# A cloud provider's catalogue mixes compute with mail, databases and office
# products. Only the compute and hosting entries belong in the hosting tab.
CLOUD = {
    '云主机': 'Compute Engine|Amazon Web Services|Microsoft Azure|Google Cloud Platform|IBM Cloud',
    '应用托管': 'App Engine|App Service|Catalyst by Zoho',
    '静态托管': 'Pages|Static Web Apps',
    '容器托管': 'Google Kubernetes Engine|Azure Kubernetes Service|Cloud Run',
    '函数计算': 'Cloud Functions|Functions|Lambda',
    '数据库': 'Cloud Firestore|Cosmos DB|DynamoDB|Workers KV|D1',
    '云存储': 'R2|Cloud Storage|Storage',
    '云开发': 'Cloud Shell|DevTest Labs|Azure DevOps|Google Colab|Kaggle',
    '持续集成': 'Cloud Build|CodeBuild|CodePipeline|Azure Pipelines',
    '代码托管': 'CodeCommit', '监控告警': 'CloudWatch',
    '数据分析': 'BigQuery|Zoho Apptics', '远程协作': 'ChromeRemoteDesktop|Zoho Assist',
    '身份管理': 'Active Directory|Active Directory B2C|Zero Trust & SASE|Vault',
    '网络服务': 'Load Balancer|Bandwidth|CloudFront|TURN|Cloudflare|Cloudflare Tunnel|Application Services',
    '消息服务': 'SNS|SQS|Cloud Pub/Sub|Microsoft IoT Hub|Notification Hubs|Event Grid|Service Bus|Queues',
    '模型服务': 'Cognitive Services|Google AI Studio', '网页检索': 'Cognitive Search',
    '邮件服务': 'SES|Email|Campaigns', '项目管理':'Sprints|Projects',
    '团队协作':'Zoho|Connect|Meeting|Showtime|Cliq', '文档处理':'Docs|Notebook|Wiki|Sign',
    '问卷表单':'Forms|Surveys', '在线预约':'Bookings', '订阅收款':'Subscriptions|Checkout', '客服管理':'Desk',
}
CLOUD_USES = {key:use for use,names in CLOUD.items() for key in names.split('|')}
PREFIX = {'zoho.com':'Zoho', 'azure.microsoft.com':'Azure', 'aws.amazon.com':'AWS',
          'developers.cloudflare.com':'Cloudflare', 'cloud.google.com':'Google'}
CLOUD_HOST = {'云主机','应用托管','静态托管','容器托管','函数计算'}
SECTIONS = {'email':'邮件服务', 'ci and cd':'持续集成', 'design and ui':'设计素材',
            'monitoring':'监控告警', 'analytics, events and statistics':'数据分析',
            'data visualization on maps':'地图定位', 'baas':'后端服务',
            'paas':'应用托管', 'web hosting':'网站托管', 'iaas':'云主机'}


def classify(d):
    name, group, host = d['name'], d['group'], d['domain']
    section = d.get('section','')
    if section == 'major cloud providers':
        use = CLOUD_USES.get(name,'云服务')
        if use in CLOUD_HOST:
            group='host'
        elif use in ('模型服务','网页检索','消息服务') or name == 'SES':
            group='api'
        else:
            group='saas'
        prefix=PREFIX.get(host)
        if prefix and not name.startswith((prefix,'Microsoft','Amazon')):
            name=prefix+' '+name
        if use=='云主机' and not d.get('description'):
            use='云平台'
    elif section in SECTIONS:
        use=SECTIONS[section]
        if group=='host' and re.search('static (?:site|web)',d.get('description',''),re.I):
            use='静态托管'
    else:
        use=next((label for pattern,label in USES if re.search(pattern,name+' '+d.get('description',''),re.I)),
                 {'api':'数据接口','host':'云服务','saas':'在线工具'}[group])
    return name,group,use


def free_candidates(discovery, catalog, now):
    seen={norm(o['name']) for o in catalog['offers']}
    probes={p['id']:p for p in discovery['probes']}
    until=int((now+timedelta(days=3)).timestamp()*1000)
    aliases={'tavilyai':'tavily','rendercom':'render','ipinfo':'ipinfolite','workers':'cloudflareworkers',
             'workersai':'cloudflareworkersai','groq':'groqcloud','onesignalcom':'onesignal'}
    rows=[]

    def add(name, group, use, domain, url, source, text, check, rank):
        namekey=aliases.get(norm(name),norm(name))
        if not namekey or namekey in seen or UNSAFE.search(name) or DISALLOW.search(name+' '+text):
            return
        if not re.fullmatch(r'(?:[a-z0-9-]+\.)+[a-z]{2,24}',domain):
            return
        if not re.fullmatch(r'https://[a-z0-9.-]+/[a-zA-Z0-9_./~-]*(?:#L[1-9]\d*)?',url):
            return
        seen.add(namekey)
        quota,cycle=numeric(text)
        summary='' if not text or UNSAFE.search(text) else '目录摘录 · '+text[:145]+('…' if len(text)>145 else '')
        ident=sha256(('free:'+domain+':'+namekey).encode()).hexdigest()[:24]
        row=dict(id=ident,group=group,name=name,use=use,domain=domain,url=url,quota=quota,
                 check=check,source=source,summary=summary,cycle=cycle,until=until)
        rows.append((rank,quota=='免费档待查',row))

    for i,(key,(use,check)) in enumerate(TOP.items()):
        p=probes.get(key)
        if not p or key not in WATCH or p['error']=='已撤下' or 'restriction' in p['hints']:
            continue
        group,name,url=WATCH[key]
        add(name,group,use,urlsplit(url).hostname,url,'provider','',check,i)
    for d in discovery['candidates']:
        if not d['domain'] or d['origin']!='free-for-dev' or d['next'] in ('checkTrial','restricted'):
            continue
        name,group,use=classify(d)
        host=d['domain']
        text=d.get('description','')
        if 'restriction' in d['hints'] or 'trial' in d['hints'] or DISALLOW.search(host+' '+text):
            continue
        check='核对免费档和计费条件'
        if 'payment' in d['hints']: check='核对绑卡与超额费用'
        if group=='host': check='核对地域和续费条件'
        if host in POLICIES:
            url=POLICIES[host]
            add(name,group,use,urlsplit(url).hostname,url,'provider',text,check,40)
        else:
            # Point to the public directory row, never a scraped destination.
            line=d.get('line')
            url=README+(f'#L{line}' if line else '')
            add(name,group,use,host,url,'index',text,check,50)
    results=[r for _,_,r in sorted(rows,key=lambda entry:entry[:2])]
    print('Unverified resource candidates', dict(Counter(o['group'] for o in results)))
    return results
