"""OpenAI-compatible SSE client; retains fitness's MiMo authentication support."""
import base64
from http.client import IncompleteRead, RemoteDisconnected
import io
import json
import ssl
import urllib.error
import urllib.request
from uuid import uuid4

import certifi
from PIL import Image, ImageOps


OPENCODE_GO_BASE = 'https://opencode.ai/inference/go/openai/v1'


def provider_base(base):
    base = base.rstrip('/').removesuffix('/chat/completions')
    if base in ('https://opencode.ai/zen/go', 'https://opencode.ai/inference/go'):
        return OPENCODE_GO_BASE
    return base


def image_data(path):
    with Image.open(path) as original:
        # JPEG draft asks the decoder for a reduced raster before allocating
        # full-resolution pixels. Shrink before EXIF transpose (which copies).
        original.draft('RGB', (1600, 1600))
        original.thumbnail((1600, 1600))
        with ImageOps.exif_transpose(original) as image:
            output = io.BytesIO()
            with image.convert("RGB") as rgb:
                rgb.save(output, format="JPEG", quality=85)
    return "data:image/jpeg;base64," + base64.b64encode(output.getvalue()).decode("ascii")


def image_list(value):
    if isinstance(value, list):
        return value
    if isinstance(value, str) and value.startswith('['):
        try:
            values = json.loads(value)
            return [item for item in values if isinstance(item, str) and item.startswith('data:image/')]
        except ValueError:
            return []
    return [value] if isinstance(value, str) and value.startswith('data:image/') else []


def audio_input(value):
    if isinstance(value, str) and value.startswith('{'):
        try:
            result = json.loads(value).get('audio')
            if isinstance(result, dict) and result.get('format') in ('wav', 'm4a', 'mp3') and isinstance(result.get('data'), str):
                return result
        except (ValueError, AttributeError):
            pass
    return None


def messages_for_api(rows, prompt, *, prepared=False):
    # Retain whole recent turns, with a bounded text budget. Disk history is never truncated.
    selected, budget = list(rows) if prepared else [], 0
    if not prepared:
        for row in reversed(rows):
            budget += len(row[1])
            if selected and (budget > 48000 or len(selected) >= 40):
                break
            selected.append(row)
        selected.reverse()
    while selected and selected[0][0] != "user":
        selected.pop(0)
    messages = [{"role": "system", "content": prompt}] if prompt else []
    for role, text, image in selected:
        content = text
        audio = audio_input(image)
        if audio:
            content = [{'type': 'input_audio', 'input_audio': audio},
                       {'type': 'text', 'text': '请直接听这段语音并理解用户的请求，用文字回复。' if text == '（语音消息）' else text}]
        elif image_list(image):
            content = [{"type": "text", "text": text or "请描述这些图片"}] + [
                {"type": "image_url", "image_url": {"url": value}} for value in image_list(image)]
        messages.append({"role": role, "content": content})
    return messages


def cached_input_tokens(usage):
    """None means the provider did not explicitly report a cache count."""
    for key in ('prompt_tokens_details', 'input_tokens_details'):
        fields = usage.get(key)
        value = fields.get('cached_tokens') if isinstance(fields, dict) else None
        if type(value) is int and value >= 0:
            return value
    for key in ('prompt_cache_hit_tokens', 'cache_read_input_tokens'):
        value = usage.get(key)
        if type(value) is int and value >= 0:
            return value
    return None


def stream_reply(config, rows, on_delta, cancel, *, prompt=None, prepared=False, task='chat', on_usage=None,
                 tools=None, on_tools=None, api_messages=None, session_id=None):
    config.validate()
    if getattr(config, 'uses_chatgpt', False):
        from .openai_plan import stream
        messages = api_messages if api_messages is not None else messages_for_api(
            rows, config.system_prompt if prompt is None else prompt, prepared=prepared)
        return stream(config, messages, tools, cancel, on_delta, on_tools, on_usage, task)
    base = provider_base(config.api_base_url)
    headers = {"Content-Type": "application/json", "Accept": "text/event-stream"}
    opencode_go = base == OPENCODE_GO_BASE
    if opencode_go:
        headers['User-Agent'] = 'TalkApp/1.0'
        headers['x-opencode-session'] = session_id or 'ses_' + uuid4().hex
    if base.count('/') == 2 and not config.api_base_url.rstrip('/').endswith('/chat/completions'):
        base += '/v1'
    base += '/chat/completions'
    if "xiaomimimo" in urllib.parse.urlparse(base).hostname.lower():
        headers["api-key"] = config.api_key
    else:
        headers["Authorization"] = "Bearer " + config.api_key
    body = {"model": config.model, "messages": api_messages if api_messages is not None else messages_for_api(rows, config.system_prompt if prompt is None else prompt,
                                                             prepared=prepared), "stream": True}
    if tools:
        body['tools'] = tools
        body['tool_choice'] = 'auto'
    from .context import request_budget
    request_budget(config, body['messages'], tools)
    body['max_completion_tokens'] = config.max_output_tokens
    if task == 'audio_parse' and 'xiaomimimo' in (urllib.parse.urlparse(base).hostname or '').lower():
        # Transcription is a direct perception task. Reasoning-only streams may
        # consume the completion budget without emitting a usable transcript.
        body['thinking'] = {'type': 'disabled'}
    request = urllib.request.Request(base, data=json.dumps(body).encode(), headers=headers)
    text = ""
    finished = False
    received_response = False
    usage = {}
    tool_calls = {}
    finish_reason = None
    reasoning_seen = False

    def check_completion(calls):
        if cancel.is_set():
            return
        if calls and finish_reason == 'length':
            raise ValueError('工具参数达到本轮输出上限，未执行这批调用。请缩小任务范围后重试。')
        if text.strip() or calls or on_tools is None:
            return
        details = usage.get('completion_tokens_details') or {}
        reasoning = reasoning_seen or bool(details.get('reasoning_tokens'))
        if finish_reason == 'length':
            stage = '推理阶段已达到' if reasoning else '已达到'
            raise ValueError(f'{stage}本轮输出上限（{config.max_output_tokens} tokens），尚未生成正文。请缩小任务范围或调整输出预留。')
        if finish_reason == 'content_filter':
            raise ValueError('服务商过滤了本轮回复（content_filter），没有返回正文。')
        if finish_reason == 'tool_calls':
            raise ValueError('接口标记了工具调用，但缺少工具数据，本轮未执行新操作。')
        if reasoning:
            raise ValueError('本轮只有推理，没有收到最终正文。请重试或简化任务。')
        raise ValueError('模型接口返回空回复，没有正文或工具调用。请重试；若反复出现，请检查服务商状态。')
    try:
        with urllib.request.urlopen(request, timeout=60, context=ssl.create_default_context(cafile=certifi.where())) as response:
            received_response = True
            if "text/event-stream" not in response.headers.get("Content-Type", ""):
                payload = json.load(response)
                usage = payload.get('usage') or {}
                choice = (payload.get('choices') or [{}])[0]
                message = choice.get('message') or {}
                finish_reason = choice.get('finish_reason')
                reasoning_seen = bool(message.get('reasoning_content') or message.get('reasoning'))
                text = message.get('content') or ''
                calls = message.get('tool_calls') or []
                check_completion(calls)
                if on_tools:
                    on_tools(calls)
                if not cancel.is_set():
                    on_delta(text)
                return text
            for raw in response:
                if cancel.is_set():
                    break
                line = raw.decode("utf-8").strip()
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    finished = True
                    break
                payload = json.loads(data)
                if payload.get('usage'):
                    usage = payload['usage']
                if "error" in payload:
                    raise ValueError("服务商返回流式错误，请检查模型与账户状态")
                choices = payload.get("choices") or []
                if choices and choices[0].get('finish_reason'):
                    finished = True
                    finish_reason = choices[0]['finish_reason']
                event_delta = (choices[0].get('delta') or choices[0].get('message') or {}) if choices else {}
                reasoning_seen |= bool(event_delta.get('reasoning_content') or event_delta.get('reasoning'))
                delta = event_delta.get('content')
                for call in event_delta.get('tool_calls') or []:
                    index = call.get('index', 0)
                    current = tool_calls.setdefault(index, {'id': '', 'type': 'function', 'function': {'name': '', 'arguments': ''}})
                    if call.get('id'):
                        current['id'] = call['id']
                    function = call.get('function') or {}
                    current['function']['name'] += function.get('name') or ''
                    current['function']['arguments'] += function.get('arguments') or ''
                if isinstance(delta, str):
                    text += delta
                    on_delta(text)
    except urllib.error.HTTPError as exc:
        if opencode_go and exc.code == 403:
            try:
                payload = json.loads(exc.read(8192))
                error = payload.get('error') if isinstance(payload, dict) else None
                if isinstance(error, dict):
                    message = error.get('message') or error.get('type') or error.get('code')
                elif isinstance(payload, dict):
                    message = payload.get('message') or error
                else:
                    message = None
            except (ValueError, AttributeError, OSError):
                message = None
            if isinstance(message, str) and message.strip():
                detail = ' '.join(message.replace(config.api_key, '[已隐藏]').split())[:240]
                raise ValueError(f'API 403：{detail}') from None
        if exc.code == 400:
            try:
                error = json.loads(exc.read(8192)).get('error', {})
                message = error.get('message', '') if isinstance(error, dict) else ''
                if 'audio input is not available' in message.lower():
                    raise ValueError('当前模型服务接口未开放音频输入，请换用支持音频的模型/服务商；未进行文字转写') from None
            except (json.JSONDecodeError, AttributeError):
                pass
        hints = {401: "密钥无效", 403: "无访问权限", 404: "接口地址或模型不存在",
                 429: "额度不足或请求过于频繁", 400: "请求不被支持，请确认模型支持图片及当前接口"}
        raise ValueError(f"API {exc.code}：{hints.get(exc.code, '服务暂不可用')}") from None
    except (TimeoutError, urllib.error.URLError) as exc:
        if isinstance(exc, TimeoutError) or isinstance(getattr(exc, 'reason', None), TimeoutError):
            if received_response:
                raise ValueError('模型响应接收超时，已保留收到的内容') from None
            raise ValueError('等待模型接口响应超时，请稍后重试') from None
        raise ValueError("网络连接失败，请检查网络及 API 地址") from None
    except (IncompleteRead, RemoteDisconnected, ConnectionResetError, ssl.SSLEOFError):
        if received_response:
            raise ValueError('模型响应连接提前结束，已保留收到的内容，可重试') from None
        raise ValueError('模型接口在响应前断开连接，请稍后重试') from None
    finally:
        if on_usage:
            from .context import estimate
            reported = 'prompt_tokens' in usage or 'input_tokens' in usage
            incoming = int(usage.get('prompt_tokens', usage.get('input_tokens', 0))) if reported else int(sum(estimate(r[1]) + 2400 * len(image_list(r[2])) for r in rows) + estimate(config.system_prompt if prompt is None else prompt))
            outgoing = int(usage.get('completion_tokens', usage.get('output_tokens', 0))) if reported else int(estimate(text)) if text else 0
            cost = (incoming * config.input_price + outgoing * config.output_price) / 1000000 if reported and (config.input_price or config.output_price) else None
            on_usage(dict(task=task, model=config.model, provider=urllib.parse.urlparse(base).hostname,
                          input_tokens=incoming, output_tokens=outgoing, reported=int(reported), cost=cost,
                          cached_input_tokens=cached_input_tokens(usage) if reported else None))
    if not cancel.is_set() and not finished:
        raise ValueError('连接提前结束，已保存部分回答，可重试')
    if on_tools and not cancel.is_set():
        check_completion(tool_calls)
        on_tools([tool_calls[index] for index in sorted(tool_calls)])
    return text
