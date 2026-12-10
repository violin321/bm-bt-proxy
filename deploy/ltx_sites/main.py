"""Local exact-code source for the BM-BT generic JSON protocol."""
import asyncio
import json
import os
import re
import tempfile
from pathlib import Path
from urllib.parse import unquote, urlsplit

from fastapi import FastAPI, HTTPException

from app.aggregation import dedup_key

app = FastAPI(docs_url=None, redoc_url=None)
HOSTS = {'fanza': 'fanza.fastcdn.dpdns.org', 'ltxlib': 'ltxlib.dpdns.org'}
COLLECT = Path(__file__).with_name('collect.js').read_text()
SLOTS = asyncio.Semaphore(2)


def code_from(keyword):
    code = keyword.strip().upper()
    return code if re.fullmatch(r'[A-Z0-9]{2,12}-[0-9]{2,9}', code) else ''


def snapshot(site, code):
    root = Path(os.environ.get('LTX_SNAPSHOT_DIR', '.preview-data/ltx-sites'))
    # Keep existing LTX Library snapshots readable at their original path.
    directory = root if site == 'ltxlib' else root / site
    return directory / (code + '.json')


def save_snapshot(site, code, items):
    if not items:
        raise ValueError('没有可保存的资源')
    dest = snapshot(site, code)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode='w', dir=dest.parent, delete=False) as f:
        try:
            json.dump(items, f, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
            os.replace(f.name, dest)
        finally:
            Path(f.name).unlink(missing_ok=True)


def normalize(site, code, rows):
    items = []
    seen = set()
    for row in rows:
        link = row['link']
        key = dedup_key({'download_url': link})
        magnet = link.startswith('magnet:?') and key.startswith('btih:')
        ed2k = re.fullmatch(r'ed2k://\|file\|([^|]+)\|(\d+)\|([a-f0-9]{32})\|(?:/|[^\r\n]*)', link, re.I)
        if not (magnet or ed2k):
            raise ValueError('无效下载链接')
        if key in seen:
            continue
        seen.add(key)
        tags = row['tags']
        title = row['title'] or code
        item = {'site': HOSTS[site], 'number': code, 'title': title, 'download_url': link,
                'type': 'magnet' if magnet else 'ed2k', 'tags': tags}
        if ed2k:
            item['size_mb'] = int(ed2k[2]) / 1024**2
            if not row['title']:
                item['title'] = unquote(ed2k[1])
        else:
            size = re.search(r'(\d+(?:\.\d+)?)\s*(GB|MB|G|M)\b', row['size'], re.I)
            if size:
                item['size_mb'] = float(size[1]) * (1024 if size[2].upper().startswith('G') else 1)
        seed = re.search(r'\d+', row.get('seeds', ''))
        if seed:
            item['seeders'] = int(seed[0])
        item['uc'] = any(t in ('去码', '无码', '去碼', '無碼') for t in tags)
        items.append(item)
    return items


async def live(site, code):
    from playwright.async_api import async_playwright

    host = HOSTS[site]
    path = '/search?q=' if site == 'fanza' else '/movie/'
    async with async_playwright() as driver:
        browser = await driver.chromium.launch(channel=os.getenv('LTX_BROWSER_CHANNEL', 'chrome'))
        try:
            context = await browser.new_context()
            cookie = os.getenv(site.upper() + '_SESSION_COOKIE', '')
            if cookie:
                cookies = []
                for part in cookie.split(';'):
                    name, sep, value = part.strip().partition('=')
                    if not sep or not name:
                        raise ValueError('Cookie 格式无效')
                    cookies.append({'name': name, 'value': value, 'url': 'https://' + host, 'secure': True})
                await context.add_cookies(cookies)
            page = await context.new_page()
            response = await page.goto('https://' + host + path + code, wait_until='domcontentloaded')
            if response and response.status == 404:
                return []
            if response is None or response.status >= 400:
                raise HTTPException(502, '站点拒绝访问或暂时不可用')
            if site == 'fanza':
                await page.wait_for_function("""() => /^\\/works\\/\\d+$/.test(location.pathname) ||
                    document.querySelector('.container.page .empty__title, .card-grid .work-card__code-text')""", timeout=9000)
                if urlsplit(page.url).path == '/search':
                    if await page.locator('.empty button').count():
                        raise HTTPException(502, '上游搜索失败')
                    matches = page.locator('a[href^="/works/"]').filter(
                        has=page.locator('.work-card__code-text', has_text=re.compile('^' + re.escape(code) + '$', re.I)))
                    if not await matches.count():
                        return []
                    await matches.first.click()
                    await page.wait_for_url(re.compile(r'^https://fanza\.fastcdn\.dpdns\.org/works/\d+$'))
                await page.locator('.magnet-section .magnet-row__copy').first.wait_for(timeout=9000)
            else:
                await page.locator('.detail-hero button.copy-btn').wait_for(timeout=9000)
            if urlsplit(page.url).hostname != host:
                raise HTTPException(502, '站点跳转异常')
            return normalize(site, code, await page.evaluate(COLLECT, {'site': site}))
        finally:
            await browser.close()


@app.get('/{site}/search')
async def search(site: str, keyword: str = ''):
    if site not in HOSTS:
        raise HTTPException(404)
    code = code_from(keyword)
    if not code:
        return {'data': []}
    path = snapshot(site, code)
    if path.is_file():
        return {'data': json.loads(path.read_text()), 'mode': 'snapshot'}
    if os.getenv('LTX_SNAPSHOT_ONLY') == '1':
        return {'data': [], 'mode': 'snapshot_miss'}
    from playwright.async_api import Error as BrowserError

    try:
        async with asyncio.timeout(35), SLOTS:
            return {'data': await live(site, code), 'mode': 'live'}
    except (TimeoutError, BrowserError, ValueError):
        raise HTTPException(502, '作品查询未完成或资源格式不受支持') from None
