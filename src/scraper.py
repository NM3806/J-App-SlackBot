import asyncio
import os
import requests
from crawl4ai import AsyncWebCrawler
from dotenv import load_dotenv
from jobspy import scrape_jobs
from tavily import TavilyClient


load_dotenv()


class JobScraper:
    def __init__(self):
        self.tavily_key = os.getenv("TAVILY_API_KEY", "")
        self.serper_key = os.getenv("SERPER_API_KEY", "")

    def search_jobspy(
        self,
        role: str,
        location: str = "",
        results_wanted: int = 10,
        site_names: list[str] | None = None,
    ) -> list[dict]:
        sites = site_names or ["indeed", "linkedin", "glassdoor"]
        df = scrape_jobs(
            site_name=sites,
            search_term=role,
            location=location,
            results_wanted=results_wanted,
            hours_old=72,
        )
        if df is None or df.empty:
            return []

        jobs = []
        for _, row in df.iterrows():
            jobs.append(
                {
                    "title": str(row.get("title", "") or ""),
                    "company": str(row.get("company", "") or ""),
                    "location": str(row.get("location", "") or ""),
                    "url": str(row.get("job_url", "") or ""),
                    "source": str(row.get("site", "jobspy") or "jobspy"),
                    "description": str(row.get("description", "") or ""),
                }
            )
        return jobs

    def dork_jobs(self, query: str, num_results: int = 10) -> list[dict]:
        if self.tavily_key:
            client = TavilyClient(api_key=self.tavily_key)
            resp = client.search(query=query, max_results=num_results)
            return [
                {
                    "title": item.get("title", ""),
                    "company": "",
                    "location": "",
                    "url": item.get("url", ""),
                    "source": "tavily",
                    "description": item.get("content", ""),
                }
                for item in resp.get("results", [])
            ]

        if self.serper_key:
            resp = requests.post(
                "https://google.serper.dev/search",
                headers={"X-API-KEY": self.serper_key, "Content-Type": "application/json"},
                json={"q": query, "num": num_results},
                timeout=20,
            )
            resp.raise_for_status()
            data = resp.json()
            return [
                {
                    "title": item.get("title", ""),
                    "company": "",
                    "location": "",
                    "url": item.get("link", ""),
                    "source": "serper",
                    "description": item.get("snippet", ""),
                }
                for item in data.get("organic", [])
            ]

        return []

    async def crawl_page(self, url: str) -> str:
        async with AsyncWebCrawler() as crawler:
            result = await crawler.arun(url=url)
            return result.markdown or ""

    def crawl_sync(self, url: str) -> str:
        return asyncio.run(self.crawl_page(url))

    def discover(
        self,
        role: str,
        location: str = "",
        dork_query: str | None = None,
        results_wanted: int = 10,
    ) -> list[dict]:
        combined = self.search_jobspy(role, location=location, results_wanted=results_wanted)
        if dork_query:
            combined.extend(self.dork_jobs(dork_query, num_results=results_wanted))

        seen: set[str] = set()
        unique: list[dict] = []
        for job in combined:
            url = job.get("url", "").strip()
            if url and url in seen:
                continue
            if url:
                seen.add(url)
            unique.append(job)
        return unique

