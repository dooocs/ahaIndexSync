"""Read one edition's subscriptions from the shared Octopus observations."""

from __future__ import annotations

from datetime import date
import os
import time


def prepare_daily_input(sb, snapshot_date: str, suffix: str, *, preview: bool = False) -> dict:
    if suffix not in ("", "_test"):
        raise ValueError(f"Unsupported projection target {suffix!r}")
    params = {"p_date": date.fromisoformat(snapshot_date).isoformat(), "p_test": suffix == "_test", "p_preview": preview}
    deadline = time.monotonic() + int(os.getenv("OCTOPUS_WAIT_SECONDS", "0"))
    while True:
        receipt = sb.rpc("sync_prepare_daily_input", params).execute().data
        if not isinstance(receipt, dict):
            raise RuntimeError("Invalid response from sync_prepare_daily_input")
        if receipt.get("state") == "ready":
            ids = receipt.get("item_ids")
            if not isinstance(ids, list) or not ids or len(ids) != len(set(ids)) or len(ids) != receipt.get("count"):
                raise RuntimeError(f"Incomplete daily input receipt for {snapshot_date}")
            if failed := receipt.get("failed_channels"):
                print(f"::warning::Octopus 部分来源采集失败 · {', '.join(failed)}")
            return receipt
        if receipt.get("state") != "waiting":
            raise RuntimeError(f"Octopus {snapshot_date}: {receipt.get('reason')} {receipt.get('channels', '')}")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise RuntimeError(f"Octopus has no completed daily collection for {snapshot_date}")
        time.sleep(min(30, remaining))
