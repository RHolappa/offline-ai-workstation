"""
title: Finna and Europeana
description: Optional external searches. Query terms are sent to the selected service.
"""
import json
from urllib.parse import quote

import aiohttp
from pydantic import BaseModel, Field


class Tools:
    class Valves(BaseModel):
        EUROPEANA_KEY: str = Field(default="", description="Europeana API key")

    def __init__(self):
        self.valves = self.Valves()

    async def finna_search(self, query: str, limit: int = 8) -> str:
        """Search Finna with a public query after the user asks for an external search."""
        params = [
            ("lookfor", query),
            ("type", "AllFields"),
            ("lng", "en"),
            ("limit", str(max(1, min(15, limit)))),
        ]
        params += [("field[]", name) for name in ("id", "title", "year")]
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as client:
            async with client.get(
                "https://api.finna.fi/v1/search",
                params=params,
                headers={"User-Agent": "local-ai-workstation/1.0"},
            ) as response:
                response.raise_for_status()
                result = await response.json()
        return json.dumps(
            [
                {
                    "title": r.get("title"),
                    "year": r.get("year"),
                    "url": "https://www.finna.fi/Record/" + quote(r["id"], safe=""),
                }
                for r in result.get("records", [])
                if r.get("id")
            ],
            ensure_ascii=False,
        )

    async def europeana_search(self, query: str, limit: int = 8) -> str:
        """Search Europeana with a public query after the user asks for an external search."""
        if not self.valves.EUROPEANA_KEY:
            return "Europeana API key is missing."
        params = {"query": query, "rows": str(max(1, min(15, limit)))}
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as client:
            async with client.get(
                "https://api.europeana.eu/record/v2/search.json",
                params=params,
                allow_redirects=False,
                headers={"X-Api-Key": self.valves.EUROPEANA_KEY},
            ) as response:
                if response.status != 200:
                    return f"Europeana search failed (HTTP {response.status})."
                result = await response.json()
        return json.dumps(
            [{"title": r.get("title"), "year": r.get("year"), "url": r.get("guid")} for r in result.get("items", [])],
            ensure_ascii=False,
        )
