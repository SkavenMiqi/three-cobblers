"""Small, persistent task plans extracted from conversation requirements."""
import json
import re


def is_continuation(text):
    text = re.sub(r'[\s，,。！!？?、；;：:]+', '', text)
    return bool(re.fullmatch(r'(?:好[的吧啊呀]?|明白了?|懂了|知道了|行|可以|'
                             r'(?:这个|这项|这一步|这些)?(?:我会了?|(?:之前|以前|昨天)?(?:就|才|已经)?学过了?|'
                             r'(?:之前|以前|昨天)(?:就|才|已经)?学了|做过了?|已经做完了))?'
                             r'(?:那就|然后|接下来|接着)?(?:下一步|下一项|下一个|继续(?:吧|下去)?|接着做|往下走|然后呢)', text))


def request_context(goal, steps, notes, *, continuing=False, completed_summary='', user_text='', compact=False):
    """Bound the current progress without letting a long backlog hide completed work."""
    from .memory import terms

    active = [step for step in steps if step['active'] and not step['done']]
    completed = [step for step in steps if step['done']]
    pending = [step for step in steps if not step['done'] and not step['active']]
    if not (goal or steps or notes or continuing):
        return ''
    state = {'goal': goal[:300], 'total': len(steps), 'completed_count': len(completed),
             'current_branch_notes': [{'title': note['title'][:60], 'text': note['text'][:180]} for note in notes]}
    if completed_summary:
        state['completed_summary'] = completed_summary[:120]
    numbered = re.search(r'(?:第\s*(\d{1,6})\s*(?:步|项)|(?:进度|步骤)\s*[#＃]?(\d{1,6})(?!\d))', user_text)
    number = int(next(group for group in numbered.groups() if group)) if numbered else 0
    target = steps[number - 1] if 1 <= number <= len(steps) else next(iter(active or pending), None)
    if target:
        index = steps.index(target)
        keywords = set(terms(target['title'] + ' ' + target.get('detail', '') + ' ' + user_text))
        prior = [(position, step) for position, step in enumerate(steps, 1) if step['done'] and step is not target]
        prior.sort(key=lambda entry: (len(keywords & set(terms(entry[1]['title'] + ' ' + entry[1].get('detail', '')))),
                                      entry[0]), reverse=True)
        state['target'] = {'number': index + 1, 'title': target['title'][:60], 'done': bool(target['done']),
                           'detail': target.get('detail', '')[:150 if compact else 300]}
        state['prior_completed'] = [{'number': position, 'title': step['title'][:60],
                                     'detail': step.get('detail', '')[:90 if compact else 250], 'done': True}
                                    for position, step in prior[:1 if compact else 3]]
        following = next(((position, step) for position, step in enumerate(steps, 1)
                          if position > index + 1 and not step['done']), None)
        if following and not compact:
            position, step = following
            state['next'] = {'number': position, 'title': step['title'][:60], 'done': False,
                             'detail': step.get('detail', '')[:100]}
    elif completed:
        state['prior_completed'] = [{'number': position, 'title': step['title'][:60],
                                     'detail': step.get('detail', '')[:90 if compact else 120], 'done': True}
                                    for position, step in list(enumerate(steps, 1))[-(1 if compact else 3):]]
    guidance = ('\n<current_progress>按进度表顺序及步骤摘要推进：'
                '有当前项先接当前项，否则接第一项待办；用户明确指定换项或复习时按用户要求。'
                '新方向先比对已完成步骤摘要和会话摘要，沿用重叠成果，只讲本项新增或未验证部分。'
                '用户最新明确确认优先；助手提过不等于已完成。节选缺席不代表没做；'
                '缺少判断依据时先查 get_progress，不自行另起计划。')
    if continuing:
        guidance += ('分支笔记由新到旧。用户在要求接续：从已有确认和正在做的事项继续，'
                     '不重讲或重建已完成项；无法判断当前位置时问一个具体问题。')
    return guidance + '\n' + json.dumps(state, ensure_ascii=False) + '\n</current_progress>'


def parse_steps(text):
    text = text.strip()
    if text.startswith('```'):
        text = re.sub(r'^```(?:json)?\s*|\s*```$', '', text)
    try:
        values = json.loads(text)
    except ValueError:
        return []
    if not isinstance(values, list):
        return []
    result, seen = [], set()
    for item in values[:12]:
        if not isinstance(item, dict):
            continue
        title, detail = item.get('title'), item.get('detail', '')
        if not isinstance(title, str) or not title.strip() or not isinstance(detail, str):
            continue
        title = title.strip()[:60]
        if title in seen:
            continue
        seen.add(title)
        result.append({'title': title, 'detail': detail.strip()[:500]})
    return result


def has_requirements(text):
    return len(text.strip()) >= 10 and any(word in text for word in (
        '我想', '需要', '帮我', '计划', '步骤', '目标', '实现', '做一个', '完成', '安排', '继续', '开发', '学习', '需求'))
