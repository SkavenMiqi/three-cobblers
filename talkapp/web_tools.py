"""Bounded, model-selected web search for the current chat turn."""
import json
import re
from .app_tools import TEXT, function
from .reading import fetch_page, search_commons_images, search_web
from urllib.parse import parse_qs, urlparse

import httpx
from bs4 import BeautifulSoup

NAME = 'search_public_web'
TOOL = function(NAME, '搜索公开互联网或查找图片。用户要实物照片、图片或图像链接时，设 kind 为 images；普通网页搜索设为 web。仅提交公开关键词。',
                {'query': TEXT, 'kind': {'type': 'string', 'enum': ['web', 'images']}}, ['query'])
MAX_CALLS = 2
READ_NAME = 'read_public_web_page'
READ_TOOL = function(READ_NAME, '读取本轮用户给出或本轮搜索返回的公开网页；用来核实标题、日期和内容。',
                     {'url': TEXT}, ['url'])


def fallback_query(rows):
    question = rows[-1][1].split('<attachments>', 1)[0].strip()
    retry = re.match(r'^(?:请\s*)?再搜(?:一下|一次|一遍)?[，,。\s]*(?:这次|刚才|上次|$)', question)
    if retry:
        question = next((text.split('<attachments>', 1)[0] for role, text, _ in reversed(rows[:-1])
                         if role == 'user' and text != '（语音消息）' and not text.startswith('再搜')), '')
    question = re.sub(r'^(?:请|帮我|联网|搜索|搜一下|搜一次|查找|查一下|找一下|再搜)[：:，,\s]*', '', question).strip()
    # A short follow-up often omits the subject. Only reuse part/model IDs from recent answers.
    if len(question) < 18:
        identifiers = []
        for role, text, _ in reversed(rows[:-1]):
            if role != 'assistant':
                continue
            for match in re.findall(r'(?<![A-Za-z0-9_])(?=[A-Z0-9-]{4,20}\b)(?=[A-Z0-9-]*[A-Z])(?=[A-Z0-9-]*\d)[A-Z0-9]+(?:-[A-Z0-9]+)*', text):
                if match not in identifiers and len(identifiers) < 3:
                    identifiers.append(match)
            if identifiers:
                break
        question = ' '.join([*identifiers, question]).strip()
    if not question or re.search(r'(?i)(?:sk-|tvly-|oc_sk_|\bbearer\s+|\bapi[_ -]?key\b|密钥|密码)', question):
        raise ValueError('缺少可用于联网的公开关键词')
    return question[:400]


def search_configured(arguments, reading, cancel=None):
    query = arguments.get('query') if isinstance(arguments, dict) else None
    if not isinstance(query, str) or not query.strip() or len(query) > 400:
        raise ValueError('搜索词需为 1–400 字符')
    kind = arguments.get('kind', 'web')
    if kind not in ('web', 'images'):
        raise ValueError('搜索类型必须为 web 或 images')
    if not reading.search_key:
        try:
            if kind == 'images':
                return search_commons_images(query.strip())
            return search_free_web(query.strip(), cancel)
        except httpx.HTTPError:
            name = 'Wikimedia Commons' if kind == 'images' else '免密钥网页搜索'
            raise ValueError(f'{name}暂不可用，请检查网络或稍后重试。') from None
    try:
        return search_web(query.strip(), reading.search_endpoint, reading.search_key, images=kind == 'images')
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code
        hint = {401: '请检查 Tavily 搜索密钥', 403: '请检查 Tavily 密钥权限', 429: '搜索过于频繁',
                432: '搜索额度不足', 433: '搜索额度不足'}.get(status, '请稍后重试')
        raise ValueError(f'Tavily 搜索失败（HTTP {status}）：{hint}') from None


def search_free_web(query, cancel):
    # Based on the anonymous providers documented by github.com/240xu/dsh-websearch.
    empty = False
    for provider in (search_exa, search_parallel, search_duckduckgo):
        if cancel is not None and cancel.is_set():
            return []
        try:
            results = provider(query)
        except (httpx.HTTPError, ValueError):
            continue
        if results:
            return results
        empty = True
    if empty:
        return []
    raise ValueError('Exa、Parallel 和 DuckDuckGo 均未取得可用结果，可能是网络或匿名限流。')


def call_search_tool(endpoint, name, arguments):
    request = {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
               'params': {'name': name, 'arguments': arguments}}
    with httpx.Client(timeout=8, follow_redirects=False) as client:
        with client.stream('POST', endpoint, json=request,
                           headers={'Accept': 'application/json, text/event-stream', 'User-Agent': 'TalkApp/1.0'}) as response:
            response.raise_for_status()
            body = bytearray()
            for chunk in response.iter_bytes():
                body.extend(chunk)
                if len(body) > 256 * 1024:
                    raise ValueError('搜索响应过大')
    text = body.decode('utf-8', errors='replace')
    if 'text/event-stream' in response.headers.get('content-type', ''):
        payload = {}
        for event in re.split(r'\r?\n\r?\n', text):
            data = '\n'.join(line[5:].lstrip() for line in event.splitlines() if line.startswith('data:'))
            if data:
                item = json.loads(data)
                if isinstance(item, dict) and item.get('id') == request['id']:
                    payload = item
                    break
    else:
        payload = json.loads(text)
    result = payload.get('result') if isinstance(payload, dict) else None
    if not isinstance(result, dict) or result.get('isError'):
        raise ValueError('搜索服务未返回有效结果')
    return result


def valid_result_url(url):
    if not isinstance(url, str) or len(url) > 1600 or any(char.isspace() or char in '<>' for char in url):
        return False
    try:
        parsed = urlparse(url)
        return parsed.scheme in ('https', 'http') and bool(parsed.hostname) and not (parsed.username or parsed.password)
    except ValueError:
        return False


def search_exa(query):
    """Call Exa's hosted anonymous search tool over Streamable HTTP."""
    result = call_search_tool('https://mcp.exa.ai/mcp?tools=web_search_exa', 'web_search_exa',
                              {'query': query, 'numResults': 3})
    meta = result.get('_meta')
    if isinstance(meta, dict) and meta.get('ai.exa/rateLimited'):
        raise ValueError('Exa 搜索触发匿名限流')

    pages = []
    for block in result.get('content') or []:
        value = block.get('text') if isinstance(block, dict) else None
        if not isinstance(value, str):
            continue
        for entry in re.split(r'(?m)^Title:[ \t]*', value)[1:]:
            match = re.match(r'([^\n]*)\r?\nURL:[ \t]*(\S+)[ \t]*(?:\r?\n|$)', entry)
            if not match:
                continue
            title, url = match.groups()
            if not valid_result_url(url) or any(item['url'] == url for item in pages):
                continue
            excerpt = re.split(r'(?m)^(?:Highlights|Text):[ \t]*', entry[match.end():], maxsplit=1)[-1]
            pages.append({'title': (title.strip() or url)[:160], 'url': url, 'text': excerpt.strip()[:850]})
            if len(pages) == 3:
                return pages
    if not pages:
        raise ValueError('Exa 未返回可用的网页结果')
    return pages


def search_parallel(query):
    result = call_search_tool('https://search.parallel.ai/mcp', 'web_search',
                              {'objective': query, 'search_queries': [query]})
    payload = result.get('structuredContent')
    if not isinstance(payload, dict) or not isinstance(payload.get('results'), list):
        text = next((block['text'] for block in result.get('content') or []
                     if isinstance(block, dict) and isinstance(block.get('text'), str)), '')
        payload = json.loads(text)
    rows = payload.get('results') if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        raise ValueError('Parallel 未返回有效搜索结果')
    pages = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        url = row.get('url')
        if not valid_result_url(url) or any(item['url'] == url for item in pages):
            continue
        excerpts = row.get('excerpts')
        text = '\n'.join(part[:850] for part in excerpts[:3] if isinstance(part, str)) if isinstance(excerpts, list) else ''
        pages.append({'title': str(row.get('title') or url)[:160], 'url': url, 'text': text[:850]})
        if len(pages) == 3:
            break
    return pages


def search_duckduckgo(query):
    return search({'query': query})


def search(arguments):
    """Read the public HTML search endpoint without credentials."""
    query = arguments.get('query') if isinstance(arguments, dict) else None
    if not isinstance(query, str) or not query.strip() or len(query) > 400:
        raise ValueError('搜索词需为 1–400 字符')
    with httpx.Client(timeout=8, follow_redirects=False) as client:
        response = client.post('https://html.duckduckgo.com/html/', data={'q': query.strip()},
                               headers={'User-Agent': 'Mozilla/5.0 (compatible; TalkApp/0.2)'})
        response.raise_for_status()
    soup = BeautifulSoup(response.text, 'html.parser')
    results = []
    for row in soup.select('.result'):
        link = row.select_one('.result__a[href]')
        if not link:
            continue
        url = link['href']
        if url.startswith('//'):
            url = 'https:' + url
        parsed = urlparse(url)
        if parsed.hostname in ('duckduckgo.com', 'www.duckduckgo.com') and parsed.path == '/l/':
            url = parse_qs(parsed.query).get('uddg', [''])[0]
        parsed = urlparse(url)
        if parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.username or parsed.password or len(url) > 2000:
            continue
        snippet = row.select_one('.result__snippet')
        results.append({'title': link.get_text(' ', strip=True)[:160], 'url': url,
                        'text': snippet.get_text(' ', strip=True)[:500] if snippet else ''})
        if len(results) == 3:
            break
    if not results and not soup.select_one('.no-results'):
        raise ValueError('免密钥搜索暂不可用或被限流，未取得可核实的结果。')
    return results


def read(arguments, allowed):
    url = arguments.get('url') if isinstance(arguments, dict) else None
    if not isinstance(url, str) or url not in allowed:
        raise ValueError('只能读取本轮用户给出或搜索返回的链接')
    page = fetch_page(url)
    return {**page, 'text': page['text'][:1300]}
