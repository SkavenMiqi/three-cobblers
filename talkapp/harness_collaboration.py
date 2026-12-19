"""The phone model delegates a bounded task, not the conversation transcript."""
import hashlib
import re
import secrets

from . import harness_lan
from .app_tools import TEXT, function

NAME = 'delegate_to_harness'
TOOL = function(NAME, '用户明确要求在电脑上执行工程任务时才使用。只传必要的任务和项目背景，不传聊天原文或密钥。',
                {'task': TEXT}, ['task'])
STATUS_NAME = 'check_harness_task'
STATUS_TOOL = function(STATUS_NAME, '检查当前对话的 Harness 任务结果或待授权操作。不提交新任务。', {})

INSTRUCTIONS = ('\n已配置电脑 Harness。仅当用户本轮明确委托电脑工作时调用 delegate_to_harness，'
                '结合前文整理目标、必要参数和限制，保留只读、不要上传等要求。仅询问任务进展请调用 check_harness_task。'
                '能力咨询、举例、否定、引用和历史内容均不是委托。不要口头假装执行。')


def command(text):
    """Fast path for an explicit imperative; leave conversational requests to the model."""
    text = text.strip()
    if re.fullmatch(r'(?:请|帮我)?(?:查一下|查查|查看|查询|看看)?(?:电脑端?|Harness)\s*(?:任务)?(?:进度|状态|结果|做到哪了|做完了吗|完成了吗|怎么样了)[？?。！!]*', text, re.I):
        return STATUS_NAME
    match = re.fullmatch(r'(?:请|帮我)?\s*(?:让|叫|交给|委托给?)\s*(?:电脑端?|PC端?|Harness|OpenCode)\s*(?:的?\s*(?:Harness|OpenCode))?\s*[：:,，]?\s*(.+)', text, re.I | re.S)
    if not match:
        return None
    task = match[1].strip()
    if (not task or re.search(r'[？?]|(?:吗|么|呢|行不行|好不好|可以不)[。！!]*$|什么意思|举例|只是示例|不要执行|先别执行', task)
            or re.match(r'不|别|先别|能否|能不能|可以|怎么|如何|是否|会不会|干什么|做什么|有什么|[“「\"『]', task)):
        return None
    return NAME


def receipt(result):
    if result.get('permission'):
        return 'Harness 等待授权（仅本次）：\n' + result['permission']['description'] + '\n请回复「好」或「拒绝」。'
    text = result.get('error') or result['status']
    if result.get('answer'):
        text += '\n\n' + result['answer']
    if '尚未确认' in text or '未确认送达' in text:
        text += '\n\n在本对话发送「电脑任务进度」可查询结果。'
    return '电脑 Harness · ' + text


def scope(replica, chat_id):
    return hashlib.sha256(f'{replica}:{chat_id}'.encode()).hexdigest()[:32]


def snapshot(path):
    """Bound the latest branch text and visible reply errors, without attachments."""
    rows, budget = [], 5600
    for node in reversed(path):
        if node['role'] not in ('user', 'assistant') or node.get('state') == 'generating':
            continue
        if budget <= 0 or len(rows) >= 20:
            break
        limit = min(1600, budget)
        error = (node.get('error') or '').strip() if node['role'] == 'assistant' else ''
        suffix = ''
        if error:
            suffix = ('【TalkApp 报错】' + error).encode('utf-8')[:min(480, limit)].decode('utf-8', 'ignore')
        text = node['text'].strip()
        separator = '\n\n' if text and suffix else ''
        available = max(0, limit - len((separator + suffix).encode('utf-8')))
        text = text.encode('utf-8')[:available].decode('utf-8', 'ignore').rstrip()
        if suffix:
            text = text + (separator if text else '') + suffix
        if not text:
            continue
        rows.append([node['role'], text])
        budget -= len(text.encode('utf-8'))
    return list(reversed(rows))


def observe(root, conversation, revision, rows):
    try:
        harness_lan.call(root, 'observe', scope=conversation, revision=revision, rows=rows)
    except (OSError, ValueError, KeyError):
        return False
    return True


def check(root, conversation):
    try:
        harness_lan.configure(root)
        state = harness_lan.call(root, 'read', scope=conversation)
    except (OSError, ValueError, KeyError):
        return {'error': '无法确认 Harness 任务状态'}
    if state['permission']:
        return {'status': '等待授权', 'permission': state['permission']}
    return {'status': state['finished'] or ('尚未确认完成' if state['latest_user'] else '暂无任务'),
            'answer': state['answer'][:2400]}


def delegate(root, conversation, args, cancel, *, observed=None, request_id=None, accepted=None):
    task = args.get('task') if isinstance(args, dict) else None
    if not isinstance(task, str) or not task.strip() or len(task.encode('utf-8')) > 8000:
        return {'error': '工程任务为空或太长'}
    try:
        harness_lan.configure(root)
        before = harness_lan.call(root, 'read', scope=conversation)
        if before['permission']:
            return {'status': '已有操作等待授权，不重复派单', 'permission': before['permission']}
        if before['latest_user'] and not before['finished']:
            return {'status': '当前任务尚未确认结束，不提交新任务'}
    except (ValueError, OSError, KeyError):
        return {'error': '电脑 Harness 未连接，任务没有发送'}
    try:
        if cancel.is_set():
            return {'status': '已停止，未发送'}
        payload = {'scope': conversation, 'id': request_id or secrets.token_hex(16), 'text': task.strip()}
        if observed is not None:
            payload.update(revision=observed[0], rows=observed[1])
        if harness_lan.call(root, 'send', **payload) is not True:
            return {'status': '未确认送达；没有重发'}
    except (OSError, ValueError, KeyError):
        return {'status': '未确认送达或结果；没有重发'}
    if accepted:
        accepted('电脑 Harness 已接单，正在等待结果…')
    try:
        for _ in range(20):
            if cancel.wait(1.5):
                break
            state = harness_lan.call(root, 'read', scope=conversation)
            if state['latest_user'] != 'msg_' + payload['id'] and state.get('auto_delivery'):
                return {'status': '已提交，结果将自动回到原对话。'}
            if state['permission']:
                return {'status': '等待授权，未确认完成', 'permission': state['permission']}
            if state.get('auto_delivery'):
                return {'status': '电脑已接单，结果将自动回到本对话。'}
            if state['finished'] and state['latest_user'] != before['latest_user'] and state['latest_user']:
                return {'status': state['finished'], 'answer': state['answer'][:2400]}
        return {'status': '已提交，尚未确认完成；不重复发送'}
    except (OSError, ValueError, KeyError):
        return {'status': '已提交，暂时无法查询，尚未确认完成'}
