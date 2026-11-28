"""读隔离第一步的 Why 不回归（ADR-0029，设计稿 A6 末尾）：实验 E 的固定路径组，换成装了 enforce 读策略再取一遍。

同一个播好的实验 E 世界（seed.py 播在 0.2 上），先原地升到 tkos.world/0.3（读策略只装在 0.3 的 scope 上），再由单元成员
E&O Agent（只在 E&O 域持 AGENT，同 experiment.prepare）把五个场景每一问的取上下文各取一遍：没有读策略、装 enforce 读策略。
取到的集合与交给模型的字符数按固定路径组的算法（experiment.fixed_context），应引项与诱饵按标准答案（gold.json）。比三项：

- 应引项召回：每问取到的应引项与没有读策略时相同；不同的逐条列出（differs），带检索计划里扣下的条目（withheld），好归因到
  设计稿 A6 表里的某一行；
- 反例「另一责任单元的目标与约束混入」（cross_unit）取到的诱饵为 0；
- 每问交给模型的字符数不增。

experiment.prepare 只读 0.2 的对象，所以这里自己取上下文，不跑它的全量与 RAG 两组。不调模型；凭据只从私有目录读，输出
只有引用、计数与字符数。

    python -m experiments.world_v02.read_isolation --env-file P/env.json --seeded-private P2 --seeded-output O2 \\
        --private P3 --output O3
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from acceptance.protocol_a1_independent.control_adapter import ControlAdapter
from acceptance.protocol_a1_independent.support import private_json, public_json
from acceptance.world_common.harness import MethodHarness

from . import counterexamples, experiment, metrics

FOLDER = Path(__file__).resolve().parent
ROOT = FOLDER.parents[1]
REASON = 'Why non-regression under read isolation (ADR-0029), synthetic experiment E world'


def _contexts(client, answers: dict, golds: dict) -> dict[str, dict]:
    """每个场景每一问的固定路径组：取到的集合、应引项召回、cross_unit 诱饵、字符数与扣下的条目。"""
    found = {}
    for item in answers['scenario_answers']:
        gold = golds[item['id']]
        start = counterexamples.parse(gold['start'])['object_id']
        for question in item['questions']:
            expected = gold['questions'][question['id']]
            body = client.json('POST', f'/v1/world/objects/{start}/context', {'question': question['question']})
            fixed = experiment.fixed_context(body)
            taken = experiment._taken(fixed)
            found[metrics.key(item['id'], question['id'])] = {
                'recall': [sum(ref in taken for ref in expected), len(expected)],
                'missing': sorted(ref for ref in expected if ref not in taken),
                'cross_unit_decoys': counterexamples.reached(taken, gold).get('cross_unit', []),
                'chars': fixed['chars'], 'withheld': body['plan'].get('withheld')}
    return found


def compare(off: dict[str, dict], enforce: dict[str, dict]) -> dict:
    totals = {'questions': len(off), 'recall_off': [0, 0], 'recall_enforce': [0, 0],
              'cross_unit_decoys_off': 0, 'cross_unit_decoys_enforce': 0, 'chars_increased': 0, 'differs': 0}
    rows = []
    for key, before in off.items():
        after = enforce[key]
        for mode, item in (('off', before), ('enforce', after)):
            totals[f'recall_{mode}'] = [a + b for a, b in zip(totals[f'recall_{mode}'], item['recall'])]
            totals[f'cross_unit_decoys_{mode}'] += len(item['cross_unit_decoys'])
        totals['chars_increased'] += after['chars'] > before['chars']
        differs = sorted(set(before['missing']) ^ set(after['missing']))
        totals['differs'] += bool(differs)
        rows.append({'question': key, 'recall': {'off': before['recall'], 'enforce': after['recall']},
                     'chars': {'off': before['chars'], 'enforce': after['chars']}, 'differs': differs,
                     'cross_unit_decoys': after['cross_unit_decoys'], 'withheld': after['withheld']})
    return {'format': 'tkos-world-02-read-isolation-why/0.1', 'totals': totals, 'questions': rows}


def run(env_file: Path, seeded_private: Path, seeded_output: Path, private: Path, output: Path) -> dict:
    if private.exists() or output.exists():
        raise ValueError('use fresh private and output paths')
    answers = json.loads((FOLDER / 'gold.json').read_text())
    manifest, actor = experiment._seeded(seeded_private, seeded_output)
    golds = metrics.resolve(answers, manifest)
    scope_id = manifest['scope']['scope_id']
    h = MethodHarness(env_file.resolve(), output.resolve(), private.resolve())
    try:
        control = ControlAdapter(h, ROOT / 'src', 'memory_service_runtime.governed.control')
        control.cli('why-upgrade', ['upgrade-world', '--scope', scope_id, '--to', 'tkos.world/0.3'], expected_exit=0)
        _, url, _ = h.start_api(ROOT / 'src')
        client = h.clients(url, {'actors': {experiment.AGENT: actor}})[experiment.AGENT]
        try:
            off = _contexts(client, answers, golds)
            policy = h.private / 'read-policy.json'
            private_json(policy, {'schema_version': 'tkos.read-policy/0.1', 'mode': 'enforce'})
            control.cli('why-read-policy', ['install-read-policy', '--scope-id', scope_id, '--content-json', str(policy),
                                            '--reason', REASON], expected_exit=0)
            enforce = _contexts(client, answers, golds)
        finally:
            client.close()
    finally:
        h.close()
    result = compare(off, enforce)
    public_json(output / 'why.json', result)
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    for name in ('--env-file', '--seeded-private', '--seeded-output', '--private', '--output'):
        parser.add_argument(name, type=Path, required=True)
    args = parser.parse_args()
    result = run(args.env_file, args.seeded_private, args.seeded_output, args.private, args.output)
    print(json.dumps(result['totals'], ensure_ascii=False))


if __name__ == '__main__':
    main()
