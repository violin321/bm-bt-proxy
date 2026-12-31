"""Local exact-code source for the BM-BT generic JSON protocol."""
import asyncio
import hashlib
import http.cookiejar
import json
import logging
import os
import re
import tempfile
import time
import urllib.request
import uuid
from html import unescape
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

from fastapi import FastAPI, HTTPException

from app.aggregation import dedup_key

app = FastAPI(docs_url=None, redoc_url=None)
HOSTS = {'fanza': 'fanza.fastcdn.dpdns.org', 'ltxlib': 'ltxlib.dpdns.org'}
COLLECT = Path(__file__).with_name('collect.js').read_text()
SLOTS = asyncio.Semaphore(2)
FLARE_URL = os.getenv('FLARESOLVERR_URL', '').rstrip('/')
FLARE_SITES = {s for s in os.getenv('FLARESOLVERR_SITES', 'fanza').split(',') if s}
FLARE_TTL = 900
API_URL = os.getenv('FANZA_API', '').rstrip('/')
SUKEBEI_URL = os.getenv('SUKEBEI_URL', 'https://sukebei.nyaa.si').rstrip('/')
API_UA = 'Mozilla/5.0'
API_TTL = 1500
DEADLINE = 44
DEFAULT_UA = ('Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) '
              'Chrome/152.0.0.0 Safari/537.36')
CLEARANCE = {}
TAG_NAMES = {'cracked': '去码', 'ltx': 'LTX破解', 'uncensored': '无码',
             'fhd': 'FHD', 'hd': 'HD', 'zh_sub': '中文字幕'}
API_SESSION = {'opener': None, 'expires': 0.0, 'cookie': '', 'agent': ''}
API_LOCK = asyncio.Lock()
UC_TAGS = ('去码', '无码', '去碼', '無碼', 'LTX破解')

log = logging.getLogger('bm-bt-sites')
if not log.handlers:
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter('%(asctime)s %(levelname)s %(message)s'))
    log.addHandler(handler)
    log.setLevel(os.getenv('BM_SITES_LOG_LEVEL', 'INFO'))
    log.propagate = False


def brief(text, limit=240):
    return ' '.join(str(text or '').split())[:limit]


def _flare(payload):
    request = urllib.request.Request(
        FLARE_URL + '/v1', data=json.dumps(payload).encode(),
        headers={'Content-Type': 'application/json'})
    with urllib.request.urlopen(request, timeout=60) as response:
        return json.loads(response.read())


async def clearance(site, host):
    """Cloudflare clearance and UA from FlareSolverr, cached per host."""
    if not FLARE_URL or site not in FLARE_SITES:
        return None, {}
    cached = CLEARANCE.get(host)
    if cached and time.monotonic() - cached[0] < FLARE_TTL:
        return cached[1], cached[2]
    session = 'bm-sites-' + uuid.uuid4().hex[:12]
    try:
        result = await asyncio.to_thread(_flare, {
            'cmd': 'request.get', 'url': 'https://' + host + '/',
            'session': session, 'maxTimeout': 45000})
        solution = result.get('solution') or {}
        solution_status = solution.get('status')
        if (result.get('status') != 'ok' or not isinstance(solution_status, int)
                or not 200 <= solution_status < 400):
            log.warning('flare %s status=%s message=%s', host, result.get('status'),
                        brief(result.get('message')))
            raise HTTPException(502, 'Cloudflare 校验未完成')
        cookies = [{'name': c['name'], 'value': c['value'], 'domain': c['domain'],
                    'path': c['path'], 'secure': c.get('secure', True),
                    'sameSite': c.get('sameSite', 'None')}
                   for c in solution.get('cookies') or []]
        CLEARANCE[host] = (time.monotonic(), solution.get('userAgent'), cookies)
        return solution.get('userAgent'), cookies
    finally:
        await asyncio.to_thread(_flare, {'cmd': 'sessions.destroy', 'session': session})


def drop_clearance(site, host):
    if site in FLARE_SITES:
        CLEARANCE.pop(host, None)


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
            size = re.search(r'(\d+(?:\.\d+)?)\s*(TiB|GiB|MiB|KiB|TB|GB|MB|KB|T|G|M|K)\b',
                             row['size'], re.I)
            if size:
                unit = size[2].upper()
                factor = (1024 ** 2 if unit.startswith('T') else 1024 if unit.startswith('G')
                          else 1 / 1024 if unit.startswith('K') else 1)
                item['size_mb'] = float(size[1]) * factor
        seed = re.search(r'\d+', row.get('seeds', ''))
        if seed:
            item['seeders'] = int(seed[0])
        item['uc'] = any(t in ('去码', '无码', '去碼', '無碼') for t in tags)
        items.append(item)
    return items


def session_cookie(site):
    directory = os.getenv('LTX_SESSION_DIR')
    if directory:
        return (Path(directory) / site).read_text().strip()
    return os.getenv(site.upper() + '_SESSION_COOKIE', '').strip()


def site_user_agent(site):
    directory = os.getenv('LTX_SESSION_DIR')
    if directory:
        path = Path(directory) / (site + '.ua')
        if path.is_file():
            return path.read_text().strip()
    return os.getenv(site.upper() + '_USER_AGENT', '').strip()


INIT = ("Object.defineProperty(navigator,'webdriver',{get:()=>undefined});"
        "try{localStorage.setItem('ltx.disclaimer','1')}catch(e){}")


def browser_cookies(site, host, cookie, cleared):
    cookies = []
    for part in cookie.split(';'):
        name, sep, value = part.strip().partition('=')
        if not sep or not name:
            continue
        if name.lower().startswith(('cf_', '__cf', '_cf')):
            raise HTTPException(400, '仅支持普通账号登录信息')
        cookies.append({'name': name, 'value': value, 'domain': host,
                        'path': '/', 'secure': True})
    cookies.extend(cleared)
    return cookies


def challenged(page_url, html):
    return '__cf_chl' in page_url or 'Just a moment' in html or '加载失败' in html


def pow_nonce(salt, bits):
    prefix = (salt + ':').encode()
    nonce = 0
    while True:
        digest = hashlib.sha256(prefix + str(nonce).encode()).digest()
        if int.from_bytes(digest[:4], 'big') >> (32 - bits) == 0:
            return nonce
        nonce += 1


def api_call(opener, path, payload=None, user_agent=''):
    headers = {'Accept': 'application/json', 'User-Agent': user_agent or API_UA}
    data = None
    if payload is not None:
        headers['Content-Type'] = 'application/json'
        data = json.dumps(payload).encode()
    request = urllib.request.Request(API_URL + path, data=data, headers=headers)
    try:
        with opener.open(request, timeout=25) as response:
            return response.status, response.read().decode()
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode()


def api_cookie_jar(cookie):
    jar = http.cookiejar.CookieJar()
    for part in cookie.split(';'):
        name, sep, value = part.strip().partition('=')
        if not sep or not name:
            continue
        if name.lower().startswith(('cf_', '__cf', '_cf')):
            raise HTTPException(400, '仅支持普通账号登录信息')
        jar.set_cookie(http.cookiejar.Cookie(
            0, name, value, None, False, '.sukebei.cv', True, True,
            '/', True, True, None, False, None, None, {}, False))
    return jar


def open_api_session(cookie, user_agent):
    opener = urllib.request.build_opener(
        urllib.request.HTTPCookieProcessor(api_cookie_jar(cookie)))
    status, body = api_call(opener, '/v1/ui/tick/a', user_agent=user_agent)
    if status == 401 and 'IP_LOGIN_REQUIRED' in body:
        log.warning('fanza tick/a HTTP 401 %s', brief(body))
        if cookie:
            raise HTTPException(502, 'FANZA 登录 Cookie 已失效或本机被限流，请更新后重试')
        raise HTTPException(502, 'FANZA 接口限制了本机访问，请先在数据源里填写登录 Cookie')
    if status != 200:
        log.warning('fanza tick/a HTTP %s %s', status, brief(body))
        raise HTTPException(502, f'FANZA 接口校验失败（HTTP {status}）')
    challenge = json.loads(body)
    status, body = api_call(opener, '/v1/ui/tick/b', {
        'challenge': challenge['challenge'], 'salt': challenge['salt'], 'bits': challenge['bits'],
        'exp': challenge['exp'], 'sig': challenge['sig'],
        'nonce': pow_nonce(challenge['salt'], challenge['bits'])}, user_agent=user_agent)
    if status != 200:
        log.warning('fanza tick/b HTTP %s %s', status, brief(body))
        raise HTTPException(502, f'FANZA 校验提交失败（HTTP {status}）')
    return opener


async def fanza_api_search(code):
    cookie = session_cookie('fanza')
    agent = site_user_agent('fanza') or API_UA
    async with API_LOCK:
        if (API_SESSION['opener'] is None or API_SESSION['cookie'] != cookie
                or API_SESSION['agent'] != agent
                or time.monotonic() >= API_SESSION['expires']):
            try:
                API_SESSION['opener'] = await asyncio.to_thread(open_api_session, cookie, agent)
            except HTTPException:
                raise
            except (OSError, ValueError, KeyError) as error:
                raise HTTPException(502, 'FANZA 接口校验未通过') from error
            API_SESSION['cookie'] = cookie
            API_SESSION['agent'] = agent
            API_SESSION['expires'] = time.monotonic() + API_TTL
        try:
            status, body = await asyncio.to_thread(
                api_call, API_SESSION['opener'], '/v1/ui/res?code=' + quote(code), None, agent)
        except OSError as error:
            API_SESSION['opener'] = None
            log.warning('fanza api %s transport error: %s: %s', code, type(error).__name__, error)
            raise HTTPException(502, 'FANZA 接口暂时不可用') from error
    if status == 428:
        API_SESSION['opener'] = None
        log.warning('fanza api %s HTTP 428 %s', code, brief(body))
        raise HTTPException(502, 'FANZA 接口要求重新校验，请重试')
    if status == 401 and 'IP_LOGIN_REQUIRED' in body:
        API_SESSION['opener'] = None
        log.warning('fanza api %s HTTP 401 %s', code, brief(body))
        if cookie:
            raise HTTPException(502, 'FANZA 登录 Cookie 已失效或本机被限流，请更新后重试')
        raise HTTPException(502, 'FANZA 接口限制了本机访问，请先在数据源里填写登录 Cookie')
    if status == 404:
        log.info('fanza api %s HTTP 404 %s', code, brief(body))
        if 'unknown 番号' in body:
            return []
        raise HTTPException(502, 'FANZA 接口暂时不可用')
    if status != 200:
        log.warning('fanza api %s HTTP %s %s', code, status, brief(body))
        raise HTTPException(502, 'FANZA 接口暂时不可用')
    try:
        payload = json.loads(body)
    except ValueError as error:
        log.warning('fanza api %s bad json: %s', code, brief(body))
        raise HTTPException(502, 'FANZA 接口返回异常') from error
    rows = [{'link': link.get('uri', ''), 'title': link.get('file_name', ''),
             'tags': [TAG_NAMES.get(tag, tag) for tag in link.get('tags') or []],
             'size': f"{link['size_bytes'] / 1024 ** 2:.1f} MB" if link.get('size_bytes') else '',
             'seeds': str(link.get('seeders') or '')}
            for link in payload.get('links') or []]
    items = normalize('fanza', code, rows)
    for item in items:
        if any(tag in UC_TAGS for tag in item['tags']):
            item['uc'] = True
    return items


def sukebei_tags(title):
    lower = title.lower()
    tags = []
    if any(marker in lower for marker in ('无码', '無碼', 'uncensored')):
        tags.append('无码')
    if '中文字幕' in title or '中字' in title:
        tags.append('中文字幕')
    if re.search(r'(?<![a-z0-9])fhd(?![a-z0-9])', lower):
        tags.append('FHD')
    elif re.search(r'(?<![a-z0-9])hd(?![a-z0-9])', lower):
        tags.append('HD')
    return tags


def sukebei_rows(page):
    rows = []
    for row in re.findall(r'<tr[^>]*class="(?:default|success|danger)"[^>]*>(.*?)</tr>',
                          page, re.S | re.I):
        title_match = re.search(r'<a href="/view/\d+"[^>]*>(.*?)</a>', row, re.S | re.I)
        magnet_match = re.search(r'href="(magnet:\?[^"]+)"', row, re.I)
        cells = re.findall(r'<td[^>]*>(.*?)</td>', row, re.S | re.I)
        if not title_match or not magnet_match or len(cells) < 6:
            continue
        title = unescape(re.sub(r'<[^>]+>', '', title_match.group(1))).strip()
        rows.append({
            'link': unescape(magnet_match.group(1)),
            'title': title,
            'tags': sukebei_tags(title),
            'size': unescape(re.sub(r'<[^>]+>', '', cells[3])).strip(),
            'seeds': unescape(re.sub(r'<[^>]+>', '', cells[5])).strip(),
        })
    return rows


def sukebei_match(title, code):
    pattern = r'(?<![A-Za-z0-9])' + re.escape(code) + r'(?![A-Za-z0-9])'
    return re.search(pattern, title, re.I) is not None


def fetch_sukebei(code):
    request = urllib.request.Request(
        SUKEBEI_URL + '/?f=0&c=0_0&q=' + quote(code),
        headers={'User-Agent': DEFAULT_UA, 'Accept': 'text/html'})
    try:
        with urllib.request.urlopen(request, timeout=25) as response:
            return response.read().decode('utf-8', 'replace')
    except urllib.error.HTTPError as error:
        log.warning('sukebei %s HTTP %s', code, error.code)
        raise HTTPException(502, f'Sukebei 搜索失败（HTTP {error.code}）') from None
    except OSError as error:
        log.warning('sukebei %s transport error: %s: %s', code, type(error).__name__, error)
        raise HTTPException(502, 'Sukebei 搜索暂时不可用') from error


async def sukebei_search(code):
    page = await asyncio.to_thread(fetch_sukebei, code)
    rows = [row for row in sukebei_rows(page) if sukebei_match(row['title'], code)]
    return normalize('fanza', code, rows)


async def fanza_search(code):
    if API_URL:
        return await fanza_api_search(code)
    return await sukebei_search(code)


async def live(site, code):
    from playwright.async_api import async_playwright

    host = HOSTS[site]
    path = '/search?q=' if site == 'fanza' else '/movie/'
    cookie = session_cookie(site)
    async with async_playwright() as driver:
        browser = await driver.chromium.launch(
            channel=os.getenv('LTX_BROWSER_CHANNEL', 'chrome') or None,
            args=['--disable-blink-features=AutomationControlled'])
        try:
            for attempt in (1, 2):
                ua, cleared = await clearance(site, host)
                context = await browser.new_context(user_agent=ua or site_user_agent(site) or DEFAULT_UA)
                try:
                    await context.add_init_script(INIT)
                    cookies = browser_cookies(site, host, cookie, cleared)
                    if cookies:
                        await context.add_cookies(cookies)
                    items, html, page_url = await visit(context, site, host, path, code)
                finally:
                    await context.close()
                if attempt == 1 and cleared and challenged(page_url, html):
                    drop_clearance(site, host)
                    continue
                if challenged(page_url, html):
                    log.warning('%s %s challenge or login required url=%s body=%s',
                                site, code, page_url, brief(html))
                    raise HTTPException(502, '站点校验未通过或需要登录会话')
                return items
            raise HTTPException(502, '站点校验未通过')
        finally:
            await browser.close()


class DetailPageMissing(Exception):
    """The detail URL returned 404 before any resource list was available."""


async def visit(context, site, host, path, code):
    from playwright.async_api import TimeoutError as BrowserTimeout

    page = await context.new_page()
    blocked = []

    def record_failure(response):
        url = urlsplit(response.url)
        is_site_api = url.hostname == host and url.path.startswith(('/api/', '/v1/'))
        if response.status in (401, 403, 429) and (is_site_api or url.hostname == 'fanza-api.fastcdn.dpdns.org'):
            blocked.append(response.status)

    page.on('response', record_failure)
    response = await page.goto('https://' + host + path + code, wait_until='domcontentloaded')
    if response and response.status == 404:
        log.info('%s %s page HTTP 404', site, code)
        if site == 'ltxlib':
            raise DetailPageMissing
        raise HTTPException(502, '搜索页面不存在（HTTP 404）')
    if response is None or response.status >= 400:
        log.warning('%s %s page HTTP %s', site, code, response.status if response else None)
        raise HTTPException(502, f'站点页面请求失败（HTTP {response.status if response else "未知"}）')
    if site == 'fanza':
        await page.wait_for_function("""() => /^\\/works\\/\\d+$/.test(location.pathname) ||
            document.querySelector('.container.page .empty__title, .card-grid .work-card__code-text')""", timeout=9000)
        if urlsplit(page.url).path == '/search':
            if await page.locator('.empty button').count():
                return [], await page.content(), page.url
            matches = page.locator('a[href^="/works/"]').filter(
                has=page.locator('.work-card__code-text', has_text=re.compile('^' + re.escape(code) + '$', re.I)))
            if not await matches.count():
                return [], '', page.url
            await matches.first.click()
            await page.wait_for_url(re.compile(r'^https://fanza\.fastcdn\.dpdns\.org/works/\d+$'))
    selector = '.magnet-section .magnet-row__copy' if site == 'fanza' else '.detail-hero button.copy-btn'
    try:
        await page.locator(selector).first.wait_for(timeout=10000)
    except BrowserTimeout:
        if blocked:
            raise HTTPException(502, f'站点接口请求失败（HTTP {blocked[-1]}）') from None
        if site == 'ltxlib' and await page.locator('.gate-body').count():
            raise HTTPException(502, '站点要求年龄确认') from None
        raise HTTPException(504, '资源页面加载超时') from None
    if urlsplit(page.url).hostname != host:
        raise HTTPException(502, '站点跳转异常')
    items = normalize(site, code, await page.evaluate(COLLECT, {'site': site}))
    return items, '', page.url


@app.get('/{site}/search')
async def search(site: str, keyword: str = ''):
    if site not in HOSTS:
        raise HTTPException(404)
    code = code_from(keyword)
    if not code:
        log.info('%s ignored keyword without code: %s', site, brief(keyword, 60))
        return {'data': []}
    started = time.monotonic()
    path = snapshot(site, code)
    if path.is_file():
        return {'data': json.loads(path.read_text()), 'mode': 'snapshot'}
    if os.getenv('LTX_SNAPSHOT_ONLY') == '1':
        return {'data': [], 'mode': 'snapshot_miss'}
    try:
        if site == 'fanza':
            items = await fanza_search(code)
        else:
            if os.getenv('LTX_SESSION_DIR') and not session_cookie(site):
                return {'data': [], 'mode': 'snapshot_miss'}
            async with asyncio.timeout(DEADLINE), SLOTS:
                items = await live(site, code)
    except DetailPageMissing:
        return {'data': [], 'mode': 'page_missing'}
    except HTTPException as error:
        log.warning('%s %s failed HTTP %s: %s (%.2fs)', site, code, error.status_code,
                    error.detail, time.monotonic() - started)
        raise
    except TimeoutError as error:
        log.warning('%s %s timed out', site, code)
        raise HTTPException(504, '资源页面加载超时') from error
    except Exception as error:
        log.warning('%s %s failed: %s: %s (%.2fs)', site, code,
                    type(error).__name__, error, time.monotonic() - started)
        raise HTTPException(502, '作品查询未完成或资源格式不受支持') from error
    log.info('%s %s live items=%d (%.2fs)', site, code, len(items), time.monotonic() - started)
    return {'data': items, 'mode': 'live'}
