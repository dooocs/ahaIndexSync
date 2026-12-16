"""Research one completed observation window without changing the daily briefing."""
from __future__ import annotations

from stages import deal_queue, deal_bundles
from datetime import timedelta
import json
import re
from urllib.parse import urlsplit

from stages.deal_devices import DEVICE_REASON, device_offer
from stages.deal_evidence import AZURE_REGION, AZURE_TERMS, CASH_HOSTS, app_id, issuer_terms
from stages.deal_claims import verified_claim
from stages.deal_publication import origin
from stages.deal_proposals import admission, jetbrains, live, psbc, standard
from stages.deal_review import (CASH, OVERSEAS, TRIAL, UNAVAILABLE, Verdict,
                                cn_scope, evaluate, review, window)
from stages.deal_sources import (AZURE, DEV, FOLLOW_UP, LEADS, PACK, fetch, pack_slug,
                                 source_link)

MIN_SCORE = 65
DAILY_DISCOVERY = 72
CATCHUP = 220


def excerpt(text, anchors, limit=1400):
    """Keep headings and conditions even on pages with long site navigation."""
    hits = [m.start() for m in re.finditer(anchors, text, re.I)]
    if not hits:
        return text[:limit]
    sections = []
    for pos in hits:
        if not sections or pos > sections[-1][1]:
            sections.append((max(0, pos-70), pos+390))
        if len(sections) == 3:
            break
    return " … ".join(text[a:b] for a, b in sections)[:limit]


def plan(row):
    if deal_bundles.is_bundle(row):
        return [deal_bundles.MEITUAN], [deal_bundles.NATIONAL]
    key = pack_slug(row)
    if row["sub_source_type"] == "deals_azure_student":
        return [AZURE_TERMS], [AZURE, AZURE_REGION]
    if key:
        targets = list(DEV.get(key, ()))
        return (targets[:1] or [PACK]), targets[1:] + ([PACK] if targets else [])
    related = [u for phrase, urls in FOLLOW_UP.items() if phrase in row["title"] for u in urls]
    return [source_link(row)], related[:2]


def references(rows, selected, scores, getter):
    """Survey the primary page first. For missing facts follow only approved links."""
    plans = {i: plan(rows[i]) for i in selected}
    first = getter([u for primary, _ in plans.values() for u in primary if u])
    for i, (primary, follow) in plans.items():
        focus = scores.get(i, [0, "资格"])[1]
        for url in primary:
            _, links = first.get(url, ("", ()))
            if not links or rows[i]["sub_source_type"] not in LEADS:
                continue
            # Never pass a free-form URL back from the model. Only linked first
            # parties, and at most two requests per candidate.
            needles = {"价格": "price|pricing|buy|/app/", "资格": "rules|terms|edu|/cn/",
                       "期限": "rules|terms|promotion", "领取": "apply|promotion|claim"}
            pattern = needles.get(focus, "terms|offer|/cn/")
            ordered = sorted(links, key=lambda s: not re.search(pattern, s, re.I))
            follow.extend(ordered[:max(0, 2-len(follow))])
    more = getter([u for _, follow in plans.values() for u in follow if u and u not in first])
    pages = {url: body for url, (body, _) in {**first, **more}.items() if body}
    return {i: {u: pages[u] for u in a+b if u in pages} for i, (a, b) in plans.items()}


def official_cash(row, sources, now):
    """Resolve additional issuer pages, including a linked bank's actual terms."""
    for url, page in sources.items():
        host = urlsplit(url).netloc
        bank = next((k for k, v in CASH_HOSTS.items() if v[0] == host), None)
        if not bank or bank == "deals_meituan":
            continue
        if bank != row["sub_source_type"] and row["sub_source_type"] not in LEADS:
            continue
        # Do not promote unrelated links, site navigation or aggregated offers.
        normalized = re.sub(r"(活动时间|领取时间|活动地区|适用地区|覆盖范围|领取条件|适用人群|活动对象|参与条件)\s+",
                            r"\1：", page)
        start = re.search(r"活动时间[：:]|领取时间[：:]|活动对象[：:]", normalized)
        if not start:
            continue
        body = normalized[max(0, start.start()-100):start.start()+3500]
        info = issuer_terms(body)
        if not (cn_scope(info.get("region")) and info.get("conditions") and info.get("ends_on")):
            continue
        if bank != row["sub_source_type"]:
            amounts = set(CASH.findall(row["content"]))
            if len(amounts) != 1 or amounts != set(CASH.findall(body)):
                continue
        official = dict(row, sub_source_type=bank, url=url, content=body, deal=info)
        try:
            offer = review(official, now, {"issuer": {url: body}})
        except Verdict:
            continue
        if bank != row["sub_source_type"]:
            offer["title"] = CASH_HOSTS[bank][1] + " · " + offer["benefit"]
        return standard(offer)


def make_proposal(row, pages, seed, now):
    if deal_bundles.is_bundle(row):
        return deal_bundles.bundle(row, pages, now)
    if seed:
        if seed["source"] == "Microsoft Azure" and not (
                "100 美元" in pages.get(AZURE, "") and "学校电子邮件" in pages[AZURE]):
            return None
        return standard(seed)
    if pack_slug(row) == "jetbrains":
        return jetbrains(row, pages)
    regional = admission(row, pages, now)
    if regional:
        return regional
    article = pages.get(source_link(row), "")
    if article and not any(p.search(article) for p in (UNAVAILABLE, OVERSEAS, TRIAL)):
        proposal = psbc(row, article, now)
        if proposal:
            return proposal
    return official_cash(row, pages, now)


def feedback(row, community):
    # Other users' reports are red flags only. A community post cannot
    # substitute for issuer terms. Do not send account details to the model.
    words = re.findall(r"[a-zA-Z][a-zA-Z0-9]{4,}|[\u4e00-\u9fff]{4,10}", row["title"].lower())
    return [s[:80] for s in community if any(w in s.lower() for w in words)
            and s != row["title"] and re.search(r"失败|领不到|翻车|无法|涨价|过期|实测|成功", s)][:3]


def summarize(row, pages, evidence):
    sections = []
    for url, text in pages.items():
        if any(k in row["title"] for k in FOLLOW_UP) and url == source_link(row):
            # Prioritize the dated notices over third-party coupon copy.
            continue
        if url in FOLLOW_UP["千岛湖"]:
            sections.append(urlsplit(url).netloc + " " + excerpt(text, "2026年11月1日|杭州发布|淳安发布"))
            continue
        if row["sub_source_type"] == "deals_psbc" and "肯德基" in row["title"] and "天天减" in text:
            conditions = re.search(r"活动对象.{0,450}?天天减.{0,12}活动1[：:].{10,600}?(?=活动2[：:])", text)
            supply = re.search(r".{0,38}月初一次性投放.{0,160}", text)
            if conditions and supply:
                sections.append(urlsplit(url).netloc + " " + conditions[0] + " " + supply[0])
                continue
        if url == deal_bundles.NATIONAL:
            if deal_bundles.LABEL in text:
                idx=text.index(deal_bundles.LABEL)
                sections.append("兴业银行全国优惠活动 " + text[max(0,idx-14):idx+len(deal_bundles.LABEL)])
            continue
        if url == PACK:
            # Match this card only. Never substitute navigation or another benefit.
            title = re.escape(row["title"])
            card = re.search(r"About\s+"+title+r"(?=\s).{1,1800}?(?= Tags | Get help at | About |$)",text,re.I)
            if card and "Offer" in card[0]:
                sections.append("education.github.com " + card[0])
            continue
        elif url == AZURE_REGION:
            pattern = "China is included"
        elif url == AZURE_TERMS:
            pattern = r"\$100|exhaust your"
        else:
            pattern = r"中国大陆|千岛湖景区|兴文石海|免票|活动对象|活动时间|满\d|商业工作|学信网|资格|student|[0-9]+ months|free for"
        sections.append(urlsplit(url).netloc + " " + excerpt(text, pattern, 1250))
    if row["sub_source_type"] == "deals_ios_cn":
        app = evidence["apps"].get(app_id(row["url"]), {})
        sections.append(str({k: app.get(k) for k in ("trackName","price","currency")}))
    if row["sub_source_type"] == "deals_epic_free":
        sections.append(json.dumps(row["deal"], ensure_ascii=False)[:800])
    return "\n".join(sections)[:4500]


def run(rows, now, evidence, analyst, getter=fetch, *, queue_path=None, active=()):
    _, audit = evaluate(rows, now, evidence)
    seeds, inputs, seen = {}, {}, set()
    community = [r["title"] for r in rows if r["sub_source_type"] in
                 ("deals_v2ex","deals_linuxdo","deals_zuankeba","deals_smzdm")]
    for i, (row, log) in enumerate(zip(rows, audit)):
        if log["status"] in ("不入选", "重复"):
            continue
        if log["status"] == "入选":
            seeds[i] = review(row, now, evidence)
            log.update(status="待核实", reason="基础核验通过，等待价值复核")
        key = (row["sub_source_type"], row["url"])
        if key in seen:
            log.update(status="重复", reason="同一来源的相同活动")
            continue
        seen.add(key)
        if not isinstance(row.get("deal"), dict) or not row.get("title") or not row.get("content"):
            continue
        try:
            window(row["deal"], now)
        except (TypeError, ValueError, KeyError, AttributeError, OverflowError, Verdict):
            continue
        inputs[i] = [row["title"][:98], row["content"][:155],
                     row["sub_source_type"], row["deal"].get("ends_on"), row["deal"].get("expires_at")]
    screens = analyst.batch(inputs)
    for i, v in screens.items():
        audit[i].update(priority=v[0], focus=v[1])
    state = deal_queue.load(queue_path, now)
    # Keep the existing 55-call limit and reserve four possible repair calls.
    capacity = max(0, 51 - analyst.calls) * 5
    selected = deal_queue.choose(rows, audit, seeds, screens, now, state, active,
                                 min(DAILY_DISCOVERY if state else CATCHUP, capacity))
    for i in inputs.keys() - screens.keys() - set(selected):
        audit[i]["queue"] = "screenFailed"
    sources = references(rows, selected, screens, getter)
    proposals, docs = {}, {}
    for i in selected:
        row, pages = rows[i], sources[i]
        log = audit[i]
        log["references"] = list(pages)
        try:
            candidate = make_proposal(row, pages, seeds.get(i), now)
        except (ValueError, TypeError, KeyError, OverflowError, AttributeError):
            log["reason"] = "官方条款格式异常"
            continue
        if candidate:
            proposals[i] = candidate
            log["verifiedTitle"] = candidate["title"]
        doc = summarize(row, pages, evidence)
        if doc:
            # The review unit may be one tier of a campaign.
            # Mixing the raw lead with this scope causes cross-tier errors.
            docs[i] = {"title": candidate["title"] if candidate else row["title"],
                       "lead": candidate["benefit"] if candidate else row["content"][:240],
                       "focus": log.get("focus"), "evidence": doc, "feedback": feedback(row, community),
                       "verified": candidate, "hours": candidate["_hours"] if candidate else 24}
        elif not candidate:
            log["reason"] = "无法读取可用的核验页面"
    votes = analyst.batch(docs, deep=True)
    published = {}
    for i in selected:
        log, vote, proposal = audit[i], votes.get(i), proposals.get(i)
        if not vote:
            if i in docs:
                log["reason"] = "深度复核未返回有效依据"
            continue
        log.update(points=vote["points"], assessment=vote["reason"], recommended=vote["recommend"])
        if not proposal and vote["recommend"] and not deal_bundles.is_bundle(rows[i]):
            proposal = verified_claim(rows[i], sources[i], vote.get("claim"), now)
            if proposal:
                proposals[i] = proposal
                log["verifiedTitle"] = proposal["title"]
        if not proposal:
            log["reason"] = "缺少可独立核对的大陆资格、权益或领取条款"
            continue
        if device_offer(proposal):
            log.update(status="不入选", reason=DEVICE_REASON)
            continue
        score = sum(vote["points"])
        if not vote["recommend"] or score < MIN_SCORE or vote["points"][2] < 12:
            log.update(status="不入选", reason="领取门槛、可用性或实际增益未通过价值复核")
            continue
        key = proposal["url"]
        if key in published:
            log.update(status="重复", reason="相同的官方领取入口")
            continue
        deadline = now + timedelta(hours=proposal.pop("_hours"))
        proposal.update(reviewedAt=now.isoformat(), validUntil=deadline.isoformat())
        proposal["research"]["score"] = score
        proposal["origin"] = origin(rows[i]["sub_source_type"], rows[i]["url"])
        if not live(proposal, now):
            continue
        log.update(status="入选", reason=proposal["benefit"])
        published[key] = proposal
    stats = dict(candidates=len(rows), initial=len(inputs), screened=len(screens), selected=len(selected),
                 investigated=len(docs), scored=len(votes), proven=len(proposals), approved=len(published),
                 cacheHits=analyst.hits, calls=analyst.calls, failures=analyst.failures)
    stats.update(deal_queue.finish(rows, audit, selected, votes, state, now, queue_path))
    return list(published.values()), audit, stats
