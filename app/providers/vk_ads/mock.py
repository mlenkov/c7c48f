"""Deterministic mock VK Ads backend for contract/provider tests.

This is not a live provider and not the yandex fixture. It returns shaped
read-only responses with local-mock evidence.
"""

from __future__ import annotations

from mais_mcp import evidence

SOURCE = "local://providers/vk_ads/mock"


def _ev(action_id: str, limitations: list[str] | None = None) -> dict:
    return evidence.make(
        source=SOURCE,
        locator=f"vk_ads:{action_id}",
        authority="local-fixture",
        confidence="high",
        limitations=list(limitations or []) + [
            "Локальный mock VK Ads, не ответ реального API",
            "Не использовать как фактические данные кабинета",
        ],
    )


class VkAdsMockBackend:
    """Mock backend with the same read(action_id,args,context=None) shape."""

    accepts_context = True

    def read(self, action_id: str, args: dict, *, context=None) -> dict:
        # context is accepted for signature parity; token is never used.
        handlers = {
            "vk_ads.account.get": self._account_get,
            "vk_ads.clients.list": self._clients_list,
            "vk_ads.campaigns.list": self._campaigns_list,
            "vk_ads.campaigns.get": self._campaigns_get,
            "vk_ads.ad_groups.list": self._ad_groups_list,
            "vk_ads.ad_groups.get": self._ad_groups_get,
            "vk_ads.ads.list": self._ads_list,
            "vk_ads.ads.get": self._ads_get,
            "vk_ads.statistics.get": self._statistics_get,
            "vk_ads.demographics.get": self._demographics_get,
            "vk_ads.countries.list": self._countries_list,
            "vk_ads.regions.list": self._regions_list,
        }
        handler = handlers.get(action_id)
        if handler is None:
            raise KeyError(action_id)
        result = handler(args)
        result["evidence"] = _ev(action_id)
        return result

    def _account_get(self, args: dict) -> dict:
        return {"item": {"id": 1001, "username": "demo-vk-ads", "status": "active"}}

    def _clients_list(self, args: dict) -> dict:
        items = [
            {"id": 2001, "name": "Client A", "status": "active"},
            {"id": 2002, "name": "Client B", "status": "active"},
        ]
        return {"items": items[: args.get("limit", 50)], "count": len(items)}

    def _campaigns_list(self, args: dict) -> dict:
        items = [
            {"id": 3001, "name": "Campaign A", "status": "active"},
            {"id": 3002, "name": "Campaign B", "status": "blocked"},
        ]
        return {"items": items[: args.get("limit", 50)], "count": len(items)}

    def _campaigns_get(self, args: dict) -> dict:
        return {"item": {"id": args["campaign_id"], "name": "Campaign A", "status": "active"}}

    def _ad_groups_list(self, args: dict) -> dict:
        items = [{"id": 4001, "campaign_id": 3001, "name": "Group A", "status": "active"}]
        return {"items": items, "count": len(items)}

    def _ad_groups_get(self, args: dict) -> dict:
        return {"item": {"id": args["ad_group_id"], "campaign_id": 3001, "name": "Group A"}}

    def _ads_list(self, args: dict) -> dict:
        items = [{"id": 5001, "ad_group_id": 4001, "name": "Ad A", "status": "active"}]
        return {"items": items, "count": len(items)}

    def _ads_get(self, args: dict) -> dict:
        return {"item": {"id": args["ad_id"], "ad_group_id": 4001, "name": "Ad A"}}

    def _statistics_get(self, args: dict) -> dict:
        return {
            "items": [
                {
                    "id": args["id"],
                    "object_type": args["object_type"],
                    "date": args["date_from"],
                    "base": {"shows": 100, "clicks": 5, "spent": "123.45"},
                }
            ],
            "count": 1,
        }

    def _demographics_get(self, args: dict) -> dict:
        return {
            "items": [
                {
                    "id": args["id"],
                    "object_type": args["object_type"],
                    "date": args["date_from"],
                    "demographics": {"age": [], "sex": []},
                }
            ],
            "count": 1,
        }

    def _countries_list(self, args: dict) -> dict:
        items = [{"id": 1, "name": "Russia"}, {"id": 2, "name": "Kazakhstan"}]
        return {"items": items[: args.get("limit", 100)], "count": len(items)}

    def _regions_list(self, args: dict) -> dict:
        items = [{"id": 10, "name": "Moscow", "country_id": args.get("country_id", 1)}]
        return {"items": items[: args.get("limit", 100)], "count": len(items)}


MOCK = VkAdsMockBackend()
