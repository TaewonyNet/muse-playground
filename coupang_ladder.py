"""ladder.py 사다리를 쿠팡에 적용하는 실행기.
- requests 단계: 정직한 UA, VM egress 프록시(env) 경유
- playwright 단계: 기존 Chrome for Testing + 로컬 프록시 + playwright-stealth
- curl / fetcher / dynamic / stealth 단계는 ladder.py 기본 FETCHERS 사용
  (단, scrapling/playwright 기본 브라우저가 없으면 error로 넘어감)
- 쿠팡 차단 문구("사용권한이 없습니다", "Access Denied")가 있으면 본문을 빈 것으로 취급해 다음 단계로 넘어가게 한다.
사용법: venv/bin/python coupang_ladder.py "검색어" [검색어2 ...]
"""
import re, sys, html as htmlmod
sys.path.insert(0, "/home/hatch/workspace/scraping")
from pathlib import Path
import ladder

OUT = Path("/home/hatch/workspace/scraping/out")
OUT.mkdir(parents=True, exist_ok=True)
BLOCK_SIGS = ("사용권한이 없습니다", "Access Denied", "access denied")

def extract(html: str) -> str:
    if any(s in html for s in BLOCK_SIGS):
        return ""
    text = re.sub(r"<script.*?</script>|<style.*?</style>", " ", html, flags=re.S | re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    text = htmlmod.unescape(text)
    return " ".join(text.split())

def fetch_requests(url: str):
    import requests
    r = requests.get(url, timeout=30, headers={
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
        "Accept": "text/html,*/*;q=0.8", "Accept-Language": "ko-KR,ko;q=0.9",
        "Referer": "https://www.google.com/",
    })
    return r.text, r.status_code

def fetch_playwright_local(url: str):
    from playwright.sync_api import sync_playwright
    from playwright_stealth import Stealth
    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            executable_path="/home/hatch/.local/share/chrome-for-testing/chrome-linux64/chrome",
            headless=True,
            args=["--proxy-server=http://127.0.0.1:18080", "--ignore-certificate-errors", "--lang=ko-KR", "--no-sandbox"],
        )
        try:
            ctx = browser.new_context(
                user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
                locale="ko-KR", viewport={"width": 1280, "height": 900},
            )
            page = ctx.new_page()
            Stealth().apply_stealth_sync(page)
            resp = page.goto(url, wait_until="domcontentloaded", timeout=90000)
            page.wait_for_timeout(8000)
            return page.content(), (resp.status if resp else None)
        finally:
            browser.close()

def main():
    import urllib.parse
    queries = sys.argv[1:] or ["PN풍년 마레 카놀리 IH 리저브 28cm"]
    fetchers = dict(ladder.FETCHERS)
    fetchers["requests"] = fetch_requests
    fetchers["playwright"] = fetch_playwright_local
    # scrapling 0.5.3에는 DynamicFetcher가 없고, StealthyFetcher는 patchright
    # 브라우저를 새로 받아야 해서, 둘 다 기존 Chrome for Testing + 스텔스를
    # 쓰는 로컬 playwright 획득기로 대체한다 (다운로드 실패 회피).
    fetchers["dynamic"] = fetch_playwright_local
    fetchers["stealth"] = fetch_playwright_local
    cfg = ladder.LadderConfig(method_cache_path=OUT / "method_cache.json", delay_seconds=1.5)
    for q in queries:
        url = "https://www.coupang.com/np/search?q=" + urllib.parse.quote(q)
        print(f"\n== {q} ==")
        res = ladder.run_ladder(url, cfg, fetchers, extract)
        print(f"trace={res.trace} method={res.method} status={res.status} words={ladder.word_count(res.text):.0f}")
        slug = re.sub(r"[^0-9A-Za-z가-힣]+", "_", q).strip("_")[:60]
        (OUT / f"ladder-{slug}.txt").write_text(
            f"query: {q}\nurl: {url}\ntrace: {res.trace}\nmethod: {res.method}\nstatus: {res.status}\n\n"
            + "\n".join(l for l in res.text.splitlines() if any(k in l for k in ["코팅","벗겨","휘어","찌그러","눌어붙","별점","상품평","리뷰"]))[:4000],
            encoding="utf-8")
        cfg.save_cache()
    print("\ncache:", cfg.method_cache)

if __name__ == "__main__":
    main()
