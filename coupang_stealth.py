"""Playwright + playwright-stealth 로 쿠팡 검색/상품 페이지 확인.
기존 Chrome for Testing을 쓰고, VM 프록시는 로컬 프록시(127.0.0.1:18080) 경유.
사용법: venv/bin/python coupang_stealth.py "검색어" [검색어2 ...]
결과: ~/workspace/scraping/out/<슬러그>.txt + .html
"""
import asyncio, sys, os, re, urllib.parse
from pathlib import Path
from playwright.async_api import async_playwright
from playwright_stealth import Stealth

CHROME = "/home/hatch/.local/share/chrome-for-testing/chrome-linux64/chrome"
OUT = Path("/home/hatch/workspace/scraping/out")
OUT.mkdir(parents=True, exist_ok=True)

async def check_one(pw, query):
    slug = re.sub(r"[^0-9A-Za-z가-힣]+", "_", query).strip("_")[:60]
    url = "https://www.coupang.com/np/search?q=" + urllib.parse.quote(query)
    browser = await pw.chromium.launch(
        executable_path=CHROME,
        headless=True,
        args=[
            "--proxy-server=http://127.0.0.1:18080",
            "--ignore-certificate-errors",
            "--lang=ko-KR",
            "--no-sandbox",
            "--disable-blink-features=AutomationControlled",
        ],
    )
    ctx = await browser.new_context(
        user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
        locale="ko-KR",
        viewport={"width": 1280, "height": 900},
    )
    page = await ctx.new_page()
    await Stealth().apply_stealth_async(page)
    try:
        await page.goto(url, wait_until="domcontentloaded", timeout=90000)
        await page.wait_for_timeout(10000)
        title = await page.title()
        body = await page.inner_text("body")
        (OUT / f"{slug}.html").write_text(await page.content(), encoding="utf-8")
        blocked = "사용권한이 없습니다" in body or "Access Denied" in body
        print(f"[{query}] title={title!r} blocked={blocked} body_len={len(body)}")
        # 1~2점 / 혹평 관련 줄만 발췌
        lines = [l.strip() for l in body.splitlines() if l.strip()]
        hits = [l for l in lines if any(k in l for k in ["코팅", "벗겨", "휘어", "찌그러", "눌어붙", "긁힘", "별점", "상품평", "리뷰"])]
        (OUT / f"{slug}.txt").write_text(
            f"query: {query}\nurl: {url}\ntitle: {title}\nblocked: {blocked}\n\n--- relevant lines ---\n" + "\n".join(hits[:80]),
            encoding="utf-8",
        )
        print("  relevant lines:", len(hits))
    except Exception as e:
        print(f"[{query}] ERROR {e!r}")
    finally:
        await browser.close()

async def main():
    queries = sys.argv[1:] or ["러브쿡 베이지 에디션 IH 사각팬"]
    async with async_playwright() as pw:
        for q in queries:
            await check_one(pw, q)

asyncio.run(main())
