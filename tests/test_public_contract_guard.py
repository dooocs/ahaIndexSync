from __future__ import annotations

from datetime import timedelta
import json
from pathlib import Path
import tempfile
import unittest

from stages.deal_review import instant
from stages.public_contract_guard import (
    main as guard_cli_main,
    validate_deals_catalog,
    validate_free_resources_catalog,
    validate_people_weekly_catalog,
)


class PublicContractGuardTests(unittest.TestCase):
    def test_cli_validates_free_resources_and_blocks_sudden_drop(self):
        providers = {"aliyun": ["help.aliyun.com"]}
        offer_tpl = {
            "group": "api",
            "name": "阿里云翻译",
            "use": "文本翻译",
            "amount": "100万",
            "unit": "字符/月",
            "cycle": "按月",
            "limit": "共享",
            "need": "实名",
            "main": "可能扣费",
            "risk": "pay",
            "region": "杭州",
            "steps": ["开通服务"],
            "warning": "注意超量后付费",
            "url": "https://help.aliyun.com/zh/mt/pricing",
            "evidence": "https://help.aliyun.com/zh/mt/api",
            "identity": "https://help.aliyun.com/zh/account/realname",
            "access": "identity",
            "scope": "CN-mainland",
            "verification": "official-terms",
            "reviewedAt": "2026-12-23T09:16:00+08:00",
            "validUntil": "2026-12-24T15:16:00+08:00",
        }
        now_dt = instant("2026-12-23T10:00:00+08:00")
        prev_offers = [
            {**offer_tpl, "id": f"ali-{i}", "url": f"https://help.aliyun.com/zh/mt/p{i}"}
            for i in range(8)
        ]
        prev_catalog = {"version": 1, "checkedAt": "2026-12-23T08:16:00+08:00", "offers": prev_offers}
        shrunk_catalog = {
            "version": 1,
            "checkedAt": "2026-12-23T09:16:00+08:00",
            "offers": prev_offers[:2],
        }

        ok, reason = validate_free_resources_catalog(
            shrunk_catalog, providers, now=now_dt, previous_catalog=prev_catalog
        )
        self.assertFalse(ok)
        self.assertTrue(reason.startswith("circuit_breaker_drop:"))

        ok_override, _ = validate_free_resources_catalog(
            shrunk_catalog,
            providers,
            now=now_dt,
            previous_catalog=prev_catalog,
            allow_shrink=True,
        )
        self.assertTrue(ok_override)

        with tempfile.TemporaryDirectory() as tmp:
            p_cat = Path(tmp) / "catalog.json"
            p_prov = Path(tmp) / "providers.json"
            checked_iso = (
                (instant("2026-12-23T10:00:00+08:00")).isoformat()
            )
            p_prov.write_text(json.dumps(providers), encoding="utf-8")
            # Live CLI uses current wall-clock time: test CLI failure exit code on invalid version
            p_cat.write_text(json.dumps({"version": 2, "offers": []}), encoding="utf-8")
            rc = guard_cli_main(
                ["--kind", "free-resources", "--catalog", str(p_cat), "--providers", str(p_prov)]
            )
            self.assertEqual(rc, 1)

    def test_validates_sibling_ahaindex2_live_snapshots_if_present(self):
        sibling_data = Path(__file__).resolve().parents[2] / "ahaIndex2" / "src" / "data"
        free_path = sibling_data / "free-resources.json"
        prov_path = sibling_data / "resource-providers.json"
        deals_path = sibling_data / "deals.json"
        if free_path.is_file() and prov_path.is_file():
            free_cat = json.loads(free_path.read_text(encoding="utf-8"))
            providers = json.loads(prov_path.read_text(encoding="utf-8"))
            checked_dt = instant(free_cat["checkedAt"])
            ok, detail = validate_free_resources_catalog(
                free_cat, providers, now=checked_dt + timedelta(minutes=1)
            )
            self.assertTrue(ok, f"Live free-resources.json failed contract guard: {detail}")
        if deals_path.is_file():
            deals_cat = json.loads(deals_path.read_text(encoding="utf-8"))
            checked_dt = instant(deals_cat["checkedAt"])
            ok, detail = validate_deals_catalog(
                deals_cat, now=checked_dt + timedelta(minutes=1)
            )
            self.assertTrue(ok, f"Live deals.json failed contract guard: {detail}")
        people_path = sibling_data / "people-weekly.json"
        if people_path.is_file():
            people_cat = json.loads(people_path.read_text(encoding="utf-8"))
            checked_dt = instant(people_cat["checkedAt"])
            ok, detail = validate_people_weekly_catalog(
                people_cat, now=checked_dt + timedelta(minutes=1)
            )
            self.assertTrue(ok, f"Live people-weekly.json failed contract guard: {detail}")


if __name__ == "__main__":
    unittest.main()
