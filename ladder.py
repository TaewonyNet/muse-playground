#!/usr/bin/env python3
"""획득 폴백 사다리 — 기본 획득이 막히면 다음 방법, 그래도 막히면 우회.

`reference/ux.py`(hermes/ux.py 복제본, 수정 금지)의 수집 순서(빠른 방법
먼저)와 봇 차단 서명(`_BOT_SIGS`/`_is_blocked`)을 그대로 따르되, 사용자의
실제 Chrome 프로필을 쓰는 `real_profile` 단계는 넣지 않는다(내 쿠키·로그인을
외부 사이트에 보내므로). 단계 순서:

  requests    정직한 User-Agent(robots 준수) — 지금 수집기의 기본 획득
  curl        curl_cffi 브라우저 위장 TLS (정적 HTML, 가볍다)
  fetcher     scrapling Fetcher (정적, 브라우저 TLS 위장 + stealthy_headers)
  playwright  headless Chromium (JS 렌더링)
  dynamic     scrapling DynamicFetcher (Playwright 기반 JS 렌더링, network_idle)
  stealth     scrapling StealthyFetcher (사용자 테스트처럼 headless=False,
              Cloudflare 챌린지 풀이 `solve_cloudflare`; 디스플레이가 없으면
              headless=True 로 폴백)

scrapling 세 페처(Fetcher·DynamicFetcher·StealthyFetcher)는 `fetcher`·`dynamic`·
`stealth` 단계다. 기존 단계(requests·curl·playwright)는 그대로 두고 그 사이에
끼워 넣었으므로 `fetch_trace` 형식(`단계:결과`)과 옛 행은 바뀌지 않는다.
`fetcher`·`dynamic` 획득기를 넘기지 않은 호출(옛 테스트)에서는 그 단계를 기록 없이
건너뛴다.

넘어가는 조건(기계 판정): 상태 코드 403·429·5xx·응답 없음, 봇 차단 페이지
서명, 본문이 빈 200, 본문이 `LadderConfig.min_words` 미만인 «짧은 껍데기» 200
(2026-11-08). 짧은 본문은 다음 단계로 넘어가되 모든 단계 중 가장 긴 것을
기억해 두었다가, 어느 단계도 기준을 못 넘으면 그 가장 긴 본문을 채택한다
(`success_short`). 404·410은 페이지가 없는 것이라 넘어가지 않는다. 정적
단계(requests·curl)가 본문이 빈 200을 받았다면 같은 HTML이 또 올 뿐이라 남은
정적 단계는 건너뛰고 브라우저 단계로 간다.

robots.txt가 막은 주소는 `ignore_robots=True`일 때만(사용자가 우회를 명시
한 실행) 같은 사다리로 받으며, 그때도 `robots_allowed`는 사실대로 False로
남긴다. 모든 요청 앞에 `delay_seconds`를 둔다.

도메인별로 성공한 단계는 `method_cache`(dict, 선택적으로 JSON 파일)에 남겨
다음 요청에서 그 단계를 먼저 시도한다(ux.py `_method_order`와 같은 방식)."""

from __future__ import annotations

import importlib.util
import json
import logging
import os
import re
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable
from urllib.parse import urlparse

logger = logging.getLogger(__name__)

STAGE_ORDER = ("requests", "curl", "fetcher", "playwright", "dynamic", "stealth")
STATIC_STAGES = ("requests", "curl", "fetcher")
# 획득기가 안 주어지면 오류 기록 없이 건너뛰는 단계(scrapling 세 페처 중 새로 둔 둘).
OPTIONAL_STAGES = ("fetcher", "dynamic")
# 페이지가 없는 것이라 다른 방법으로 받아도 같다 — 사다리를 멈춘다.
TERMINAL_STATUSES = (404, 410)
# «짧은 껍데기 200» 하한(낱말 수). 근거(2026-11-08 운영 원장 오늘 행 503개 중
# requests 단계 성공 420개의 words 분포): 0~49 단어 86개, 50~99 단어 32개,
# 100~149 단어 21개, 300 이상 238개. 실제로 JS 렌더링 껍데기였던 filmarks(21~28),
# youtube watch(46), tving·cinematoday·kinolights 는 모두 100 미만이었고, 100~149
# 구간부터는 짧은 본래 기사가 섞인다. 100 미만만 «껍데기 의심»으로 보고 브라우저
# 단계까지 가 본다(채택 기준 `MIN_WORDS_PER_SOURCE`=300 과는 별개 — 그건 LLM 입력용).
MIN_BODY_WORDS = 100

_UX_PATH = Path(__file__).resolve().parent.parent / "reference" / "ux.py"
_BOT_SIGS_FALLBACK = (
    "captcha-delivery.com", "datadome", "challenges.cloudflare.com", "__cf_chl_",
    "cf-browser-verification", "px.captcha.com", "grecaptcha.execute", "captcha_form",
)


def _load_is_blocked() -> Callable[[str], bool]:
    """`reference/ux.py`의 `_is_blocked`를 그대로 가져온다(서명 목록 복사 금지).
    파일이 없으면(배포 일부만 복사한 환경) 같은 서명 목록으로 대신한다."""
    if _UX_PATH.exists():
        spec = importlib.util.spec_from_file_location("reference_ux", _UX_PATH)
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module  # ux.py의 @dataclass가 모듈을 찾는다
        spec.loader.exec_module(module)
        return module._is_blocked
    logger.warning("reference/ux.py 없음 — 봇 차단 서명 내장 목록 사용")
    return lambda html: any(sig in html[:6000].lower() for sig in _BOT_SIGS_FALLBACK)


is_blocked = _load_is_blocked()

_CJK_RE = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af]")

def word_count(text: str) -> float:
    """낱말 수 — 한중일 글자는 2글자당 1단어, 나머지는 공백 분리
    (`collect_sources._effective_word_count` 와 같은 환산, 순환 import 를 피해 여기 둔다)."""
    cjk = len(_CJK_RE.findall(text))
    return len(_CJK_RE.sub(" ", text).split()) + cjk / 2


FetchFn = Callable[[str], "tuple[str, int | None]"]


@dataclass
class Attempt:
    stage: str
    status: int | None = None
    outcome: str = ""  # success | blocked | http_<코드> | empty | error | skipped_static
    ms: int = 0
    error: str = ""

    def brief(self) -> str:
        return f"{self.stage}:{self.outcome}"


@dataclass
class LadderResult:
    status: int | None
    html: str
    text: str
    method: str | None  # 성공한 단계 이름, 실패면 None
    robots_allowed: bool
    attempts: list[Attempt] = field(default_factory=list)

    @property
    def trace(self) -> str:
        """행마다 원장에 남기는 시도 기록(단계:결과, 쉼표 구분)."""
        return ",".join(a.brief() for a in self.attempts)


@dataclass
class LadderConfig:
    """사다리 실행 설정 + 실행 중 쌓이는 기록. 한 실행(스크립트 1회)에 하나."""

    stages: tuple[str, ...] = STAGE_ORDER
    ignore_robots: bool = False
    delay_seconds: float = 1.5
    method_cache_path: Path | None = None
    method_cache: dict[str, str] = field(default_factory=dict)
    min_words: int = MIN_BODY_WORDS
    results: list[LadderResult] = field(default_factory=list)

    def __post_init__(self) -> None:
        unknown = [s for s in self.stages if s not in STAGE_ORDER]
        if unknown:
            raise ValueError(f"알 수 없는 단계: {unknown} (가능: {STAGE_ORDER})")
        if self.method_cache_path is not None and self.method_cache_path.exists():
            self.method_cache.update(json.loads(self.method_cache_path.read_text(encoding="utf-8")))

    def save_cache(self) -> None:
        if self.method_cache_path is not None:
            self.method_cache_path.parent.mkdir(parents=True, exist_ok=True)
            self.method_cache_path.write_text(
                json.dumps(self.method_cache, ensure_ascii=False, indent=2), encoding="utf-8",
            )


# --- 단계별 획득기 (html, http_status). 테스트는 `fetchers`로 바꿔 끼운다. ---

def fetch_curl(url: str) -> tuple[str, int | None]:
    from curl_cffi import requests as curl_requests
    response = curl_requests.Session(impersonate="chrome124").get(
        url, timeout=30,
        headers={"Referer": "https://www.google.com/", "Accept": "text/html,*/*;q=0.8",
                 "Accept-Language": "en-US,en;q=0.9"},
    )
    return response.text, response.status_code


def fetch_playwright(url: str) -> tuple[str, int | None]:
    from playwright.sync_api import sync_playwright
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            context = browser.new_context(
                user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
                ignore_https_errors=True,
            )
            page = context.new_page()
            page.set_default_timeout(60_000)
            response = page.goto(url, wait_until="domcontentloaded", timeout=60_000)
            page.wait_for_timeout(3_000)
            return page.content(), (response.status if response else None)
        finally:
            browser.close()


def fetch_scrapling_static(url: str) -> tuple[str, int | None]:
    """scrapling `Fetcher` — 정적 요청(브라우저 TLS 지문 위장, 구글 검색 Referer)."""
    from scrapling.fetchers import Fetcher
    page = Fetcher.get(url, impersonate="chrome", stealthy_headers=True, timeout=30)
    return page.html_content, page.status


def fetch_scrapling_dynamic(url: str) -> tuple[str, int | None]:
    """scrapling `DynamicFetcher` — Playwright 로 JS 렌더링 후 네트워크가 잠잠해질 때까지."""
    from scrapling.fetchers import DynamicFetcher
    page = DynamicFetcher.fetch(url, headless=True, network_idle=True, timeout=60_000)
    return page.html_content, page.status


def stealth_headless() -> bool:
    """StealthyFetcher 를 headless 로 돌릴지. 사용자 테스트(`reference/ux.py`)는
    headless=False 다. `DISPLAY` 가 있으면 그대로, 비어 있고 X 서버 `:1` 소켓이
    있으면 `DISPLAY=:1` 로 잡아 headless=False, 디스플레이가 없으면 True."""
    if os.environ.get("DISPLAY"):
        return False
    if Path("/tmp/.X11-unix/X1").exists():
        os.environ["DISPLAY"] = ":1"
        return False
    return True


def fetch_stealth(url: str) -> tuple[str, int | None]:
    """scrapling `StealthyFetcher` — `reference/ux.py` 의 `_stealth` 와 같은 옵션
    (headless=False, block_webrtc, hide_canvas, network_idle)에 Cloudflare 챌린지
    풀이(`solve_cloudflare`)를 켠다."""
    from scrapling.fetchers import StealthyFetcher
    page = StealthyFetcher.fetch(
        url, headless=stealth_headless(), block_webrtc=True, hide_canvas=True,
        network_idle=True, solve_cloudflare=True, timeout=90_000,
    )
    return page.html_content, page.status


FETCHERS: dict[str, FetchFn] = {
    "curl": fetch_curl, "fetcher": fetch_scrapling_static, "playwright": fetch_playwright,
    "dynamic": fetch_scrapling_dynamic, "stealth": fetch_stealth,
}


def stage_order(domain: str, stages: tuple[str, ...], method_cache: dict[str, str]) -> list[str]:
    """캐시된 성공 단계가 있으면 맨 앞에, 나머지는 사다리 순서."""
    known = method_cache.get(domain)
    if known in stages:
        return [known] + [s for s in stages if s != known]
    return list(stages)


def run_ladder(
    url: str, config: LadderConfig, fetchers: dict[str, FetchFn],
    extract: Callable[[str], str], robots_allowed: bool = True,
    sleep: Callable[[float], None] = time.sleep,
) -> LadderResult:
    """`url`을 사다리 순서로 받는다. `extract(html)`이 비지 않은 본문을 돌려주는
    단계가 성공이다. `fetchers`는 단계 이름 -> (url -> (html, status)).
    본문이 `config.min_words` 미만이면(`short`) 다음 단계로 가되 가장 긴 것을
    기억해 두고, 끝까지 기준을 못 넘으면 그것을 채택한다(`success_short`).
    robots 판정은 호출자가 해서 `robots_allowed`로 넘긴다(막혔는데
    `ignore_robots`가 아니면 호출하지 않는다)."""
    domain = urlparse(url).netloc
    attempts: list[Attempt] = []
    last_status: int | None = None
    skip_static = False
    best: tuple[float, int, str, str, int | None] | None = None  # (낱말 수, attempts 위치, html, text, status)
    for stage in stage_order(domain, config.stages, config.method_cache):
        if stage in OPTIONAL_STAGES and fetchers.get(stage) is None:
            continue
        if skip_static and stage in STATIC_STAGES:
            attempts.append(Attempt(stage, outcome="skipped_static"))
            continue
        fetch = fetchers.get(stage)
        if fetch is None:
            attempts.append(Attempt(stage, outcome="error", error="획득기 없음"))
            continue
        sleep(config.delay_seconds)
        started = time.monotonic()
        try:
            html, status = fetch(url)
        except Exception as error:  # 라이브러리 미설치·브라우저 실패 등 — 기록하고 다음 단계로
            ms = int((time.monotonic() - started) * 1000)
            logger.warning("획득 실패 %s [%s]: %s", url, stage, error)
            attempts.append(Attempt(stage, outcome="error", ms=ms, error=str(error)[:120]))
            continue
        ms = int((time.monotonic() - started) * 1000)
        if status is not None:
            last_status = status
        if status in TERMINAL_STATUSES:
            attempts.append(Attempt(stage, status, f"http_{status}", ms))
            break
        if status != 200:
            attempts.append(Attempt(stage, status, f"http_{status}", ms))
            continue
        if is_blocked(html):
            attempts.append(Attempt(stage, status, "blocked", ms))
            continue
        text = extract(html)
        if not text.strip():
            attempts.append(Attempt(stage, status, "empty", ms))
            if stage in STATIC_STAGES:
                skip_static = True
            continue
        words = word_count(text)
        if words < config.min_words:
            attempts.append(Attempt(stage, status, "short", ms))
            if best is None or words > best[0]:
                best = (words, len(attempts) - 1, html, text, status)
            continue
        attempts.append(Attempt(stage, status, "success", ms))
        config.method_cache[domain] = stage
        result = LadderResult(status, html, text, stage, robots_allowed, attempts)
        config.results.append(result)
        return result
    if best is not None:
        _, position, html, text, status = best
        attempts[position].outcome = "success_short"
        result = LadderResult(status, html, text, attempts[position].stage, robots_allowed, attempts)
        config.results.append(result)
        return result
    result = LadderResult(last_status, "", "", None, robots_allowed, attempts)
    config.results.append(result)
    return result
