"""实验 E 关键回答的人工核验材料（#99，0.2 里对应 0.1 的 experiments/world_v01/review.py，0.1 的模块一行不改）：每个场景、
每问、固定路径与模型遍历两组各取第 1 次尝试里有效的那次运行（至多 5×6×2 = 60 份；2026-10-08 用户定，只看这两组），
引用一律还原成播种里的对象、块、组件与事件——对象写类型、标题、版本与块名，块与组件带那一版的正文，事件写记录人、
动作与内容——并标出每条引用是不是应引项、每条断言落在哪类反例上，交 E&O DRI 对照标准答案判定内容对不对（机器指标
只看引用）。

    python -m experiments.world_v02.review --seeded-output O2 --output O3 --material M.json

O2 是那次播种的输出（manifest.json），O3 是实验输出目录（summary.json 与各组的运行）。正式还是彩排按 O3 的 setup.json
（同 experiment.summarize）：正式只认 E&O DRI 批准的标准答案，彩排不要求批准。材料里只有标准答案、应引项、各组回答的
断言与引用，以及页面顶部用的指标；人名一律是角色名（场景文件里的显示名）。核验页与判定不在仓库里（同 0.1）。
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from . import counterexamples, gold, metrics, spec

# 核验的作答组：固定路径（服务自己的取法）与模型遍历（2026-10-08 用户定；全量塞入与 RAG 不进核验材料）。
GROUPS = ('fixed', 'traverse')
SELECTION = '每个场景、每问，固定路径与模型遍历两组各取第 1 次尝试里有效的那次运行'


def first_valid_run(folder: Path, key: str) -> Path | None:
    """第 1 次尝试里有效的那次运行：`<场景>.<问>-1`，或它的重试 `<场景>.<问>-1-retryN` 里状态为 ok 的那个。"""
    for path in sorted(folder.glob(f'{key}-1*'), key=lambda item: (len(item.name), item.name)):
        if path.name != f'{key}-1' and not path.name.startswith(f'{key}-1-retry'):
            continue
        run = path / 'run.json'
        if run.exists() and json.loads(run.read_text())['status'] == 'ok':
            return path
    return None


def _texts(previous: dict, blocks: dict | None) -> dict:
    """一版的块与组件正文（(块, None) 是块自己的文字，(块, 组件) 是组件的），按契约第 12 节的合并规则算下一版。"""
    texts = dict(previous)
    for block, value in (blocks or {}).items():
        if value is None:
            texts = {where: text for where, text in texts.items() if where[0] != block}
            continue
        if value.get('text'):
            texts[(block, None)] = value['text']
        for item in value.get('components', []):
            if item.get('removed'):
                texts.pop((block, item['id']), None)
            elif item.get('id'):
                texts[(block, item['id'])] = item.get('text', '')
    return texts


class _World(spec.World):
    """spec.World 只记组件 id；这里另按同样的版本规则记各版的正文，给核验材料写引用的内容。"""

    def __init__(self, scenarios: dict):
        self.texts: dict[str, list[dict]] = {}
        super().__init__(scenarios)

    def apply(self, scenario: str | None, step: dict) -> None:
        super().apply(scenario, step)
        if step['do'] in spec.MAKES_OBJECT:
            self.texts[step['key']] = [_texts({}, step['payload'].get('blocks'))]

    def bump(self, key: str, patch_blocks: dict | None = None) -> None:
        super().bump(key, patch_blocks)
        self.texts[key].append(_texts(self.texts[key][-1], patch_blocks))


class Labels:
    """把回答里的业务形式引用与标准答案的占位还原成人读得懂的说明。"""

    def __init__(self, scenarios: dict, manifest: dict) -> None:
        self.describer = gold._Describer(scenarios)
        self.world = _World(scenarios)
        self.steps = {step['key']: step for _, step in spec.steps(scenarios) if step.get('key')}
        self.by_object = {item['object_id']: key for key, item in manifest['objects'].items()}
        self.by_event = {event_id: key for key, event_id in manifest['events'].items()}

    def placeholder(self, ref: str) -> str:
        """标准答案的占位：对象、块与组件写说明并带那一版的正文，事件写记录人、动作与内容。"""
        kind, key = next(spec.placeholders(ref))
        try:
            text = self.describer.ref(ref)
        except (KeyError, StopIteration):  # 登记里没有的块
            return f'（播种里没有：`{ref}`）'
        if kind == 'event':
            content = (self.steps[key].get('params') or {}).get('content') or {}
            return text + (f"：{content['text']}" if content.get('text') else '')
        key, version, block, component = spec.parts(ref)
        versions = self.world.texts[key]
        body = versions[min(version or len(versions), len(versions)) - 1].get((block, component)) if block else None
        return text + (f'：{body}' if body else '')

    def cited(self, ref: str) -> dict:
        """回答里的一条引用：原文、对应的占位写法与说明；本 scope 里没有的照写原文。"""
        normal = counterexamples.normalize(ref)
        parsed = counterexamples.parse(normal)
        if parsed is None:
            return {'raw': ref, 'key': None, 'label': '（认不出的引用）'}
        if 'event_id' in parsed:
            key = self.by_event.get(parsed['event_id'])
            return ({'raw': ref, 'key': None, 'label': '（本 scope 里没有这条事件）'} if key is None
                    else {'raw': ref, 'key': f'event:{key}', 'label': self.placeholder(f'event:{key}')})
        key = self.by_object.get(parsed['object_id'])
        if key is None:
            return {'raw': ref, 'key': None, 'label': '（本 scope 里没有这个对象）'}
        if parsed['version'] > len(self.world.texts[key]):
            return {'raw': ref, 'key': None, 'label': f"（{key} 没有第 {parsed['version']} 版）"}
        placeholder = (f"@{key}@{parsed['version']}" + (f"#{parsed['block']}" if parsed['block'] else '')
                       + (f"/{parsed['component']}" if parsed['component'] else ''))
        return {'raw': ref, 'key': placeholder, 'label': self.placeholder(placeholder)}


def _answer(run: Path, expected: list[str], resolved: dict, question: str, labels: Labels) -> dict:
    claims = json.loads((run / 'answer.json').read_text())['claims']
    judged = counterexamples.judge(claims, resolved, question)
    alternatives = resolved.get('alternatives', {}).get(question, {})  # 可接受的其他引用也标为应引项
    shown = []
    for index, claim in enumerate(claims):
        cited = {counterexamples.normalize(ref) for ref in claim['refs']}
        refs = []
        for raw in claim['refs']:
            ref = labels.cited(raw)
            ref['expected'] = any(metrics.covers(want, {counterexamples.normalize(raw)}, alternatives.get(want, ()))
                                  for want in expected)
            refs.append(ref)
        shown.append({'text': claim['claim'], 'kind': claim['kind'], 'refs': refs,
                      'covers': sum(metrics.covers(want, cited, alternatives.get(want, ())) for want in expected),
                      'counterexamples': [category for category, item in judged.items() if index in item['claims']]})
    return {'run': run.name, 'claims': shown,
            'counterexamples': {category: item['reason'] or True for category, item in judged.items() if item['occurred']}}


def material(seeded_output: Path, output: Path, gold_path: Path = gold.GOLD) -> dict:
    manifest = json.loads((seeded_output / 'manifest.json').read_text())
    setup = output / 'setup.json'
    rehearsal = setup.exists() and bool(json.loads(setup.read_text()).get('rehearsal'))
    loaded = (gold.load_for_rehearsal if rehearsal else gold.load_approved)(gold_path, manifest)
    answers, scenarios = loaded['gold'], loaded['scenarios']
    golds = metrics.resolve(answers, manifest)
    labels = Labels(scenarios, manifest)
    summary = json.loads((output / 'summary.json').read_text())
    found = []
    for item in answers['scenario_answers']:
        resolved, questions = golds[item['id']], []
        for asked in item['questions']:
            expected = resolved['questions'][asked['id']]
            runs = {group: first_valid_run(output / group, metrics.key(item['id'], asked['id'])) for group in GROUPS}
            questions.append({
                'id': asked['id'], 'question': asked['question'], 'gold_answer': asked['answer'],
                'expected': [{'ref': ref, 'label': labels.placeholder(ref)} for ref in asked['expected']],
                'answers': {group: _answer(run, expected, resolved, asked['id'], labels)
                            for group, run in runs.items() if run is not None}})
        found.append({'id': item['id'], 'title': spec.SCENARIOS[item['id']],
                      'start': labels.placeholder('@' + item['start']), 'questions': questions})
    shown = {group: {'recall': part['recall'], 'traceability': part['traceability'],
                     'answer_coverage': part['answer_coverage'],
                     'counterexamples': sum(part['counterexamples'].values()),
                     'decoys_taken': sum(part.get('decoys_taken', {}).values()), 'chars': part['chars']}
             for group, part in summary['groups'].items() if group in GROUPS}
    return {'source': {'experiment': output.name, 'content_sha256': manifest['content_sha256'], 'rehearsal': rehearsal,
                       'selection': SELECTION},
            'metrics': shown, 'scenarios': found}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--seeded-output', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--material', type=Path, required=True)
    args = parser.parse_args()
    data = material(args.seeded_output, args.output)
    args.material.write_text(json.dumps(data, ensure_ascii=False, indent=1) + '\n', encoding='utf-8')
    questions = [question for item in data['scenarios'] for question in item['questions']]
    print(json.dumps({'questions': len(questions), 'answers': sum(len(item['answers']) for item in questions)},
                     ensure_ascii=False))


if __name__ == '__main__':
    main()
