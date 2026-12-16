"""Display-only leads for individual review. No model output or internal audit data."""
from __future__ import annotations

from collections import Counter
from datetime import timedelta
import re
from urllib.parse import urlsplit
from unicodedata import normalize

from stages.deal_devices import device_offer
from stages.deal_evidence import CASH_HOSTS
from stages.deal_publication import origin
from stages.deal_review import CHANCE, OVERSEAS, TRIAL, UNAVAILABLE, Verdict, instant, window
from stages.deal_sources import pack_slug, source_link

# Only deep links to a known public listing, never user redirects, ads or referral URLs.
NEWS = {
    'deals_wool_payments': (r'/activities/[0-9]+\.html', '消费优惠'),
    'deals_ios_cn': (r'/free/app/[0-9]+/?', '应用限免'),
    'deals_mergeek': (r'/projects/[a-zA-Z0-9_-]+/?', '应用优惠'),
    'deals_appinn': (r'/[a-zA-Z0-9_-]+/?', '软件折扣'),
    'deals_smzdm': (r'/p/[0-9]+/?', '商品比价'),
    'deals_manmanbuy': (r'/discuxiao_[0-9]+\.aspx', '商品比价'),
}
SOFT = '领取门槛、可用性或实际增益未通过价值复核'
BAD = re.compile(
    r'[<>@\\\x00-\x1f\u202a-\u202e]|https?:|www\.|\d{11,}|[A-Z0-9._%+-]+@|'
    r'口令|邀请码|加群|转发到|微信号|扫码|返利|代领|代充|网盘资源|破解版|抽\d|抽取|抽奖|盲盒|'
    r'借款|贷款|博彩|赌博|信用卡套现|新客试用|仅限境外|指定境外|不适用大陆|仅限美国|'
    r'买烟|白酒|香烟|电子烟|处方药|海外限定|含税海淘', re.I)


def summarize_title(title, use):
    if use in ('应用限免','应用优惠'):
        return '核对国区售价', '区分本体与内购'
    if use=='商品比价':
        return '查看报价', '核对同款到手价'
    if '券包' in title or '礼包' in title:
        return '组合券包', '面额合计并非实省'
    # Preserve qualifiers. Do not turn "最高减" or uncertain tiers into a guaranteed price.
    match=re.search(r'满\s*\d+(?:\.\d+)?元?\s*(?:立)?减\s*\d+(?:\.\d+)?元?(?![\d.折%])',title)
    if match and not re.search(r'最高|随机|有机会|至多|多档|低至',title):
        return match[0], '确认名额及适用范围'
    return '优惠待确认','核对日期和参与条件'


def candidate(row, log, now, observed):
    if log['status']!='待核实' and not (log['status']=='不入选' and log['reason']==SOFT):
        return
    source, url = row['sub_source_type'], row['url']
    title = row['title'].strip()
    deal = row['deal']
    text = title + ' ' + row['content'] + ' ' + str(deal.get('benefit') or '')+' '+str(deal.get('conditions') or '')
    if not 2<=len(title)<=120 or BAD.search(normalize('NFKC',title)) or not row['content'] or device_offer(row):
        return
    if (deal.get('kind')=='trial' or any(rx.search(text) for rx in (TRIAL,OVERSEAS,UNAVAILABLE,CHANCE))
        or re.search(r'强制续费|到期自动续费|仅限美国|不支持中国大陆|仅限海外|首月试用',text)):
        return
    end=window(deal,now)
    observed=instant(row["_observed"]) if row.get("_observed") else observed
    deadline=min(now,observed)+timedelta(hours=24)
    if end:
        deadline=min(deadline,instant(end))
    if deadline<=now:
        return
    parts=urlsplit(url)
    slug=pack_slug(row)
    if slug:
        if not re.fullmatch(r'[a-z0-9-]{1,70}',slug) or slug in {'microsoft','jetbrains'}:
            return
        tag,group,use='pack','edu','学生权益'
        quota,check='学生包项目','核对学校与地区资格'
        if re.search('hosting|cloud|codespaces|heroku|appwrite|azure',title,re.I):
            use='云服务'
        elif re.search('course|masters|datacamp|educative|scrimba|codedex|boot.dev',title,re.I):
            use='学习课程'
        elif re.search(r'namecheap|name\.com|\.tech',title,re.I):
            use='域名服务'
        else:
            use='开发工具'
    else:
        if not source_link(row) or not re.fullmatch(r'/[A-Za-z0-9_./~-]+',parts.path) or '..' in parts.path or len(url)>320:
            return
        group='deal'
        if source in NEWS:
            path,use=NEWS[source]
            if not re.fullmatch(path,parts.path):
                return
            tag='news'
            if use=='商品比价' and log.get('priority',0)<3:
                return
            if use=='消费优惠' and re.search('门票|景区|文旅|酒店|旅游',title):
                use='出行优惠'
        elif source in CASH_HOSTS or source in ('deals_mct','deals_czbank','deals_epic_free'):
            if re.search(r'/20(?:1\d|2[0-5])(?:0[1-9]|1[012]|/)',parts.path) and not end:
                return
            tag='issuer'
            use='支付优惠' if source in CASH_HOSTS else '活动优惠'
        else:
            return
        quota,check=summarize_title(title,use)
    return dict(id=origin(source,url), group=group, name=title, use=use, domain=parts.hostname,
                url=url, quota=quota, cycle='限时活动' if end else '期限待查', check=check,
                summary=('来源标注的截止时间为 '+instant(end).strftime('%Y-%m-%d %H:%M')+'（北京时间）'
                         if end else '来源未明确截止时间，请查看当前领取页面。'),
                source=tag, until=int(deadline.timestamp()*1000))


def deal_candidates(rows, audit, now, observed):
    if len(rows)!=len(audit):
        raise ValueError('候选与审核明细不匹配')
    result=[]
    seen=set()
    for row,log in sorted(zip(rows,audit),key=lambda p:-p[1].get('priority',0)):
        try:
            item=candidate(row,log,now,observed)
        except (TypeError,KeyError,ValueError,AttributeError,OverflowError,Verdict):
            continue
        if not item or item['id'] in seen or item['name'] in seen:
            continue
        seen.update([item['id'],item['name']])
        result.append(item)
    print('Unverified activity candidates',dict(Counter(i['group'] for i in result)))
    return result
