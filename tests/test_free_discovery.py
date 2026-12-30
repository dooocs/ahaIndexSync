from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from stages.free_discovery import INDEX, OCR, WATCH, SOURCES, metered_apis, research, scan
from stages.free_resources import CN, PolicyLinks, collect, compact, verify_manifest, follow


def table(amount="200次/月", name="企业资质识别", rule="以单个API为统计维度，当月生效，过期作废。"):
    return ("<table><tr><th>商品名称</th><th>API功能</th><th>免费额度</th><th>具体说明</th></tr>"
            "<tr><td>"+name+"</td><td>营业执照</td><td>"+amount+"</td><td>"+rule+"</td></tr></table>")


class FreeDiscoveryTests(unittest.TestCase):
    def test_family_schema_and_scope(self):
        plans = metered_apis(table()+table()+table(name="物流识别"))
        self.assertEqual([p.amount for p in plans], ["200","200"])
        self.assertNotEqual(plans[0].id,plans[1].id)
        for raw in (table("试用"),table("500次"),table("0次/月"),table(rule="仅限企业"),
                    table(name="通用文字识别"),table().replace("商品名称","套餐"),"<script>"+table()+"</script>"):
            self.assertEqual(metered_apis(raw),[])

    def test_new_product_needs_all_proofs(self):
        plan, = metered_apis(table())
        sources = {d.url: compact(" ".join(d.anchors)) for d in [plan.identity,plan.access,plan.terms]}
        def run():
            return collect(datetime.now(CN),sources.get,[plan])[0]
        self.assertEqual(len(run()["offers"]),1)
        verify_manifest(run(),{"ali":["help.aliyun.com"]})
        with self.assertRaises(ValueError):
            verify_manifest(run(),{"x":["unrelated.net"]})
        sources[plan.identity.url]="未证实"
        self.assertFalse(run()["offers"])

    def test_public_directory_is_not_a_fetch_permission(self):
        now=datetime.now(CN)
        line="## APIs, Data and ML\n- [Example](https://example.org) 1,000 calls per day"
        visited=set()
        def getter(url):
            visited.add(url)
            return (line if url==INDEX else "free plan " * 20, None)
        with TemporaryDirectory() as tmp:
            ledger=Path(tmp)/"seen"
            state=Path(tmp)/"research"
            for i,change in enumerate(("new","same","changed")):
                if i==2:
                    line=line.replace("1,000","500")
                result=scan(now,getter,ledger)
                self.assertEqual(result["change"], {change:1})
                self.assertIn("recurring",result["candidates"][0]["hints"])
                research(now,result,state,lambda url: [])
                self.assertEqual(result["stats"]["deep"],len(WATCH) if i==0 else 0)
            research(now+timedelta(days=1),result,state,lambda url: [])
            self.assertEqual(result["stats"]["deep"],len(WATCH))
        self.assertEqual(visited,set(SOURCES))
        self.assertFalse(follow("https://example.org"))

    def test_catalog_triggers_pinned_pricing_only(self):
        listing = "## Web Hosting\n- [Netlify](https://netlify.com/adhoc) 100 calls per day"
        visited = []
        def get(url):
            visited.append(url)
            return (listing if url==INDEX else "", None)
        with TemporaryDirectory() as tmp:
            scan(datetime.now(CN),get,Path(tmp)/"seen")
        self.assertEqual(set(visited)-SOURCES, {"https://www.netlify.com/pricing/"})

    def test_policy_pages_same_site_only(self):
        parser=PolicyLinks("https://dev.qweather.com/docs/")
        for url in ("/pricing/","https://example.org/pricing","/checkout/terms","/billing?key=x",
                    "https://help.aliyun.com/terms","/terms#auth","/pricing/"):
            parser.feed('<a href="'+url+'">policy</a>')
        self.assertEqual(parser.links,["https://dev.qweather.com/pricing/"])

    def test_global_vs_domestic_signals_and_waf_diagnosis(self):
        from stages.free_discovery import extract, is_domestic_provider_url
        self.assertTrue(is_domestic_provider_url("https://help.aliyun.com/zh/ocr/free-quota"))
        self.assertFalse(is_domestic_provider_url("https://www.brevo.com/free-smtp-server/"))
        hints = extract("On the forever free plan you can send 300 emails a day. Create your free account, no credit card needed.")
        self.assertTrue({"recurring", "quota", "account"}.issubset(hints))
        self.assertNotIn("payment", hints)
        now = datetime.now(CN)
        def getter(url):
            if url == "https://www.brevo.com/free-smtp-server/":
                return ("", "HTTP 403 (反爬或访问受限)")
            return ("free plan 300 emails a day sign up free " * 5, None)
        with TemporaryDirectory() as tmp:
            result = scan(now, getter, Path(tmp) / "seen")
            br_probe = next(p for p in result["probes"] if p["id"] == "br")
            self.assertIn("触发反爬拦截", br_probe["reason"])


class DirectoryProjection(unittest.TestCase):
    def test_source_is_pinned_and_only_safe_fields_display(self):
        from stages.free_candidates import free_candidates
        sample="## APIs, Data and ML\n- [Source X](https://example.org/test?promo=xy) 100 calls per day\n"
        now=datetime.now(CN)
        with TemporaryDirectory() as folder:
            data=scan(now,lambda url:(sample if url==INDEX else "",None),Path(folder)/"dir")
            research(now,data,Path(folder)/"follow",lambda url:[])
        rows=free_candidates(data,{"offers":[]},now)
        item=next(i for i in rows if i['name']=='Source X')
        self.assertEqual(item['quota'],'100 次调用 / 天')
        self.assertTrue(item['url'].endswith('README.md#L2'))
        self.assertNotIn('promo',str(item))
        self.assertTrue(set(item).isdisjoint({'hints','sha256','reviewedAt','scope','verification'}))
        self.assertFalse(any(r['name']=='Source X' for r in free_candidates(data,{"offers":[{"name":"Source X"}]},now)))
        data['candidates'][0]['description']='not available in China'
        self.assertFalse(any(r['name']=='Source X' for r in free_candidates(data,{"offers":[]},now)))

    def test_exclude_trial_and_restricted_sources(self):
        from stages.free_candidates import free_candidates
        def entry(text):
            return dict(domain="example.org",origin="free-for-dev",next="needOfficialSource",
                        hints={},name="A",group="api",description=text)
        self.assertFalse(free_candidates(dict(probes=[], candidates=[entry("7-day free trial"),entry("US residents only")]),{"offers":[]},datetime.now(CN)))

    def test_cloud_products_are_not_all_servers(self):
        from stages.free_candidates import classify, numeric
        def cloud(name,domain):
            return classify(dict(name=name,group="host",section="major cloud providers",domain=domain))
        self.assertEqual(cloud("Docs","zoho.com"),("Zoho Docs","saas","文档处理"))
        self.assertEqual(cloud("Lambda","aws.amazon.com"),("AWS Lambda","host","函数计算"))
        self.assertEqual(cloud("SES","aws.amazon.com"),("AWS SES","api","邮件服务"))
        self.assertEqual(cloud("D1","developers.cloudflare.com"),("Cloudflare D1","saas","数据库"))
        self.assertEqual(numeric("3.000 messages/month (6mo)")[0],"免费档待查")
