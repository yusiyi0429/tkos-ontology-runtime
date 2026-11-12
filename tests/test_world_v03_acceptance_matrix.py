"""world 0.3 独立验收矩阵（票 #176）：格由 0.3 登记（与升级要解释的 0.2 登记）推出，每条检查归到场景与格上；每格被某条列了
的检查证明、或写明不适用、或记为服务与契约不符（不配检查，算未覆盖）；有格未覆盖、有检查没列进矩阵、列了没跑、放错场景、
失败，报告都不是 passed；world_v03_accepted 只在 passed 且钉定提交时为 true。"""
import ast
import json
from pathlib import Path
import re

import pytest

from acceptance.world_v03 import matrix
from acceptance.world_v03.agent_face import tools
from acceptance.world_v03.matrix import (ACTION_KINDS, CELLS, CHECKS, DEVIATIONS, GUARD_KINDS, ITEMS, MAPPED,
                                         NOT_APPLICABLE, ROW_KINDS, TITLES, cell_check, cell_checks, deviated, evaluate,
                                         generated_checks, mapping_check, render_markdown, row_key, rows, states_02,
                                         structured, topic_cells, unswitched_code)
from acceptance.world_v03.run import SCENARIOS, Book
from acceptance.world_v03.state_cells import RIGHT, WRONG, repeats

ROOT = Path(__file__).resolve().parents[1]
REGISTRY = json.loads((ROOT / 'docs/contracts/world-registry-0.3.json').read_text())
REGISTRY_02 = json.loads((ROOT / 'docs/contracts/world-registry-0.2.json').read_text())
SUPPORT = json.loads((ROOT / 'docs/runtime-world-support-0.3.json').read_text())


def every_check():
    return {name: scenario for scenario, named in CHECKS.items() for name in named}


def all_passed():
    names = every_check()
    return {name: True for name in names}, dict(names)


def test_the_cells_are_derived_from_the_registry():
    transitions = sum(len(spec['transitions']) for spec in REGISTRY['lifecycles'].values())
    transitions += len(REGISTRY['issue']['lifecycle']['transitions'])
    topics = sum(len(named) for named in topic_cells().values())
    assert len(rows()) == transitions
    assert len(CELLS) == 2 * len(REGISTRY['actions']) + 3 * transitions + topics
    assert {row['item'] for row in CELLS.values()} == set(ITEMS)


def test_every_action_is_implemented_and_has_a_passing_and_a_refused_cell():
    assert set(SUPPORT['actions']) == {item['action'] for item in REGISTRY['actions']}
    for item in REGISTRY['actions']:
        for kind in ACTION_KINDS:
            assert f"action:{item['action']}:{kind}" in CELLS


def test_every_row_of_every_state_table_has_its_three_cells():
    keys = [row_key(object_type, row) for object_type, row in rows()]
    assert len(keys) == len(set(keys))
    for key in keys:
        for kind in ROW_KINDS:
            assert f'lifecycle:{key}:{kind}' in CELLS
    names = [cell_check(object_type, row, kind) for object_type, row in rows() for kind in ROW_KINDS]
    assert len(names) == len(set(names))
    assert set(names) <= set(CHECKS['state_cells'])


def test_topic_cells_follow_the_registry_enumerations():
    named = {cell for cells in topic_cells().values() for cell in cells}
    assert {f"guard:{item['id']}:{kind}" for item in REGISTRY['guards'] for kind in GUARD_KINDS} <= named
    assert {f'mapping:{t}:{s}' for t, s in states_02()} <= named
    assert len(states_02()) == sum(len(spec['states']) for spec in REGISTRY_02['lifecycles'].values()) + len(
        REGISTRY_02['issue']['lifecycle']['states'])
    assert {f"unswitched:{item['action']}" for item in REGISTRY_02['actions']} <= named
    assert {f"delegation:passes:{family['id']}" for family in REGISTRY['delegation']['families']} <= named
    assert {f"boundary:delegation:{family['id']}" for family in REGISTRY_02['delegation']['families']} <= named
    assert {f'boundary:withdrawal:{name}' for name in REGISTRY['rules']['withdrawal']['classes']} <= named
    # 0.2 能开一轮的类型（长期目标没有开轮动作）、开在被映射状态里的一轮、形成期带候选的类型。
    assert {cell for cell in named if re.fullmatch(r'boundary:round:[A-Za-z]+', cell)} == {
        'boundary:round:Mission', 'boundary:round:PeriodGoal', 'boundary:round:Strategy'}
    assert {cell for cell in named if ':opened_in:' in cell} == {
        'boundary:round:Mission:opened_in:delivered', 'boundary:round:Mission:opened_in:adjusting'}
    assert {cell for cell in named if re.fullmatch(r'boundary:formation_candidate:[A-Z][A-Za-z]+', cell)} == {
        'boundary:formation_candidate:Mission', 'boundary:formation_candidate:PeriodGoal'}
    # 0.2、0.3 各自独有的事件种类，0.3 才能代记的 0.2 种类。
    assert {cell for cell in named if cell.startswith('db:event:0_3_row:')} == {
        'db:event:0_3_row:accept', 'db:event:0_3_row:reject'}
    assert {cell for cell in named if cell.startswith('db:event:0_2_row:')} == {
        'db:event:0_2_row:complete', 'db:event:0_2_row:plan_confirmed', 'db:event:0_2_row:checkpoint_change_confirmed',
        'db:event:0_2_row:task_change_confirmed'}
    assert {cell for cell in named if cell.startswith('db:event:0_2_on_behalf:')} == {
        'db:event:0_2_on_behalf:object_created', 'db:event:0_2_on_behalf:object_revised'}
    # 0.2 独有的动作（验收通过、退回）各一格重放。
    assert {cell for cell in named if cell.startswith('replay:0_2:removed:')} == {
        'replay:0_2:removed:world_accept', 'replay:0_2:removed:world_reject'}


def test_the_structured_cells_are_the_components_and_attributes_0_3_added():
    old = {item['id']: {a['id'] for a in item['attributes']} for item in REGISTRY_02['components']['types']}
    new = {item['id']: {a['id'] for a in item['attributes']} for item in REGISTRY['components']['types']}
    expected = {f'structured:component:{t}' for t in new if t not in old}
    expected |= {f'structured:attribute:{t}.{a}' for t, attributes in new.items() for a in attributes - old.get(t, set())}
    found = structured()
    assert {cell for key, cells in found.items() if key != '__payload__' for cell in cells} == expected
    assert found['__payload__'] == ['structured:payload_block:execution_state.milestones']
    assert expected >= {'structured:component:milestone_status', 'structured:attribute:governance_point.judge'}


def test_the_mapping_is_the_table_of_contract_0_3_section_1_3():
    assert MAPPED == {('Activity', 'delivered'): 'closed', ('Activity', 'adjusting'): 'in_progress',
                      ('Task', 'delivered'): 'in_progress', ('Task', 'adjusting'): 'in_progress',
                      ('Mission', 'delivered'): 'in_progress', ('Mission', 'adjusting'): 'in_progress'}
    states_03 = {t: {s['id'] for s in spec['states']} for t, spec in REGISTRY['lifecycles'].items()}
    for (object_type, state), target in MAPPED.items():
        assert state not in states_03[object_type] and target in states_03[object_type]
    for object_type, state in states_02():
        if object_type != 'Issue' and (object_type, state) not in MAPPED:
            assert state in states_03[object_type], (object_type, state)
        assert mapping_check(object_type, state) in CHECKS['mapping']


def test_an_unswitched_client_gets_the_codes_of_contract_0_3_section_1_2():
    codes = {item['action']: unswitched_code(item['action']) for item in REGISTRY_02['actions']}
    assert codes.pop('world_accept') == codes.pop('world_reject') == 'FORBIDDEN'
    assert codes.pop('world_create_object') == codes.pop('world_refresh_state') == 'PROTOCOL_NOT_SUPPORTED'
    disabled = {'world_record_event', 'world_grant_delegation', 'world_revoke_delegation', 'world_raise_issue',
                'world_route_issue', 'world_own_issue', 'world_dispose_issue', 'world_return_issue'}
    assert {action for action, code in codes.items() if code == 'PROTOCOL_WRITE_DISABLED'} == disabled
    assert {code for action, code in codes.items() if action not in disabled} == {'PROTOCOL_BINDING_CONFLICT'}


def test_the_agent_face_is_the_same_in_both_registries_and_names_thirteen_tools():
    assert REGISTRY['agent_face'] == REGISTRY_02['agent_face']
    assert tools(REGISTRY) == ['world_deliver', 'world_get_context', 'world_get_events', 'world_get_object',
                               'world_get_state', 'world_list_objects', 'world_raise_issue', 'world_record_event',
                               'world_refresh_state', 'world_return_issue', 'world_revise_object', 'world_route_issue',
                               'world_start']


def test_each_check_is_listed_once_and_only_names_cells_of_the_matrix():
    names = [name for named in CHECKS.values() for name in named]
    assert len(names) == len(set(names))
    for named in CHECKS.values():
        for name, proved in named.items():
            assert set(proved) <= set(CELLS), (name, set(proved) - set(CELLS))


def test_the_groups_are_the_scenarios_of_the_run():
    assert list(CHECKS) == SCENARIOS and list(TITLES) == SCENARIOS
    assert all(CHECKS.values())


def test_every_cell_is_covered_by_a_listed_check_or_says_why_not():
    proved = cell_checks()
    assert set(NOT_APPLICABLE) <= set(CELLS) and deviated() <= set(CELLS)
    for cell in CELLS:
        assert [bool(proved[cell]), cell in NOT_APPLICABLE, cell in deviated()].count(True) == 1, cell
        assert cell not in NOT_APPLICABLE or NOT_APPLICABLE[cell].strip()
    for row in DEVIATIONS:
        assert set(row) == {'cell', 'expected', 'actual', 'reproduce'} and all(value.strip() for value in row.values())


def _scenario_checks():
    """每个场景函数里 check(...) 的名字：字面量原样，f-string 转成正则；其余写法（由登记生成的）不收。"""
    found = {}
    for path in sorted((ROOT / 'acceptance/world_v03').glob('*.py')):
        for top in ast.parse(path.read_text()).body:
            if not isinstance(top, ast.FunctionDef) or top.name not in CHECKS:
                continue
            for node in ast.walk(top):
                if not (isinstance(node, ast.Call) and node.args
                        and getattr(node.func, 'attr', getattr(node.func, 'id', None)) == 'check'):
                    continue
                arg = node.args[0]
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                    found.setdefault(top.name, []).append(re.compile(re.escape(arg.value) + '$'))
                elif isinstance(arg, ast.JoinedStr):
                    pattern = ''.join(re.escape(v.value) if isinstance(v, ast.Constant) else '.+?' for v in arg.values)
                    found.setdefault(top.name, []).append(re.compile(pattern + '$'))
                elif isinstance(arg, ast.BinOp):
                    value = ast.literal_eval(arg)
                    found.setdefault(top.name, []).append(re.compile(re.escape(value) + '$'))
    return found


def test_every_check_a_scenario_records_is_listed_under_that_scenario():
    """新加的检查没列进矩阵、或列在别的场景下，这里就失败：加检查不会漏掉矩阵。"""
    found = _scenario_checks()
    generated = generated_checks()
    for scenario, patterns in found.items():
        for pattern in patterns:
            assert any(pattern.match(name) for name in CHECKS[scenario]), (scenario, pattern.pattern)
    for scenario, named in CHECKS.items():
        for name in named:
            if name in generated:
                continue
            assert any(pattern.match(name) for pattern in found.get(scenario, [])), (scenario, name)


@pytest.fixture
def without_deviations(monkeypatch):
    """把服务与契约不符的格从矩阵里拿掉：服务改好、补上检查之后的样子，用来测判定逻辑本身。"""
    monkeypatch.setattr(matrix, 'CELLS', {cell: row for cell, row in CELLS.items() if cell not in deviated()})
    monkeypatch.setattr(matrix, 'DEVIATIONS', [])


def test_a_full_run_covers_everything_but_the_cells_where_the_service_deviates():
    recorded, where = all_passed()
    result = evaluate(recorded, where, {s: {'status': 'completed'} for s in CHECKS})
    assert set(result['matrix']['uncovered']) == deviated() and result['matrix_passed'] is (not DEVIATIONS)
    assert result['deviations'] == DEVIATIONS


def test_a_full_run_passes_the_matrix(without_deviations):
    recorded, where = all_passed()
    result = evaluate(recorded, where, {s: {'status': 'completed'} for s in CHECKS})
    assert result['matrix_passed'] is True
    assert result['matrix']['uncovered'] == [] and result['matrix']['not_applicable'] == len(NOT_APPLICABLE)
    assert result['matrix']['covered'] + result['matrix']['not_applicable'] == result['matrix']['cells'] == len(matrix.CELLS)
    assert result['mandatory_groups'] == len(CHECKS) and result['mandatory_checks'] == len(recorded)
    assert all(row['passed'] == row['required'] for row in result['groups'].values())
    assert all(cells['passes'] and cells['refused'] for cells in result['action_coverage'].values())


def test_an_uncovered_cell_fails_the_matrix(without_deviations):
    recorded, where = all_passed()
    cell = 'mapping:no_events_written'
    only = cell_checks()[cell]
    assert only == ['the_upgrade_writes_no_world_event_and_no_receipt']
    del recorded[only[0]]
    result = evaluate(recorded, where)
    assert result['matrix_passed'] is False
    assert cell in result['matrix']['uncovered'] and result['missing_checks'] == only
    assert cell in result['matrix']['by_item']['upgrade_mapping']['uncovered']


def test_a_not_applicable_cell_is_not_counted_as_uncovered():
    recorded, where = all_passed()
    result = evaluate(recorded, where)
    assert not set(NOT_APPLICABLE) & set(result['matrix']['uncovered'])
    assert result['not_applicable'] == NOT_APPLICABLE


def test_a_check_outside_the_matrix_fails_it():
    recorded, where = all_passed()
    recorded['a_check_nobody_listed'], where['a_check_nobody_listed'] = True, 'seed'
    result = evaluate(recorded, where)
    assert result['matrix_passed'] is False and result['unlisted_checks'] == ['a_check_nobody_listed']


def test_a_check_recorded_in_another_scenario_fails_it():
    recorded, where = all_passed()
    name = next(iter(CHECKS['seed']))
    where[name] = 'upgrade'
    result = evaluate(recorded, where)
    assert result['matrix_passed'] is False and result['misplaced_checks'] == [name]


def test_a_failed_check_fails_it_and_does_not_cover_its_cells():
    recorded, where = all_passed()
    recorded['the_upgrade_writes_no_world_event_and_no_receipt'] = False
    result = evaluate(recorded, where)
    assert result['matrix_passed'] is False
    assert result['failed_checks'] == ['the_upgrade_writes_no_world_event_and_no_receipt']
    assert 'mapping:no_events_written' in result['matrix']['uncovered']


def run_through(book, skip=None):
    """按场景记下全部检查（skip 那条除外），场景都跑完。"""
    scenarios = book.metadata.setdefault('scenarios', {})
    for scenario, named in CHECKS.items():
        scenarios[scenario] = {'status': 'running'}
        for name in named:
            if name != skip:
                book.check(name)
        scenarios[scenario] = {'status': 'completed'}
    return book


def test_the_report_passes_only_with_the_matrix_and_is_accepted_only_when_pinned(tmp_path, without_deviations):
    report = run_through(Book(tmp_path)).save(source_unchanged=True)
    assert report['passed'] is True and report['matrix_passed'] is True
    assert report['world_v03_accepted'] is False and report['released'] is False and report['deployed'] is False
    assert 'world_v03_accepted = `false`' in render_markdown(report)
    pinned = run_through(Book(tmp_path / 'pinned')).save(source_unchanged=True, source_commit='c' * 40)
    assert pinned['passed'] is True and pinned['world_v03_accepted'] is True
    assert 'world_v03_accepted = `true`' in render_markdown(pinned) and 'c' * 40 in render_markdown(pinned)
    failed = run_through(Book(tmp_path / 'failed'), skip='the_upgrade_writes_no_world_event_and_no_receipt')
    assert failed.save(source_unchanged=True, source_commit='c' * 40)['world_v03_accepted'] is False
    assert run_through(Book(tmp_path / 'moved')).save(source_unchanged=False, source_commit='c' * 40)[
        'world_v03_accepted'] is False
    profile = json.loads((ROOT / 'docs/contracts/world-profile-0.3.json').read_text())
    assert all(value in report['scope'] for value in (profile['canonical_hash'], profile['revision'],
                                                     profile['action_contract_ref']['content_sha256'],
                                                     profile['world_registry_ref']['content_sha256']))
    assert report['check_scenarios']['the_rehearsal_scope_has_the_world_02_shape'] == 'seed'
    saved = json.loads((tmp_path / 'report.json').read_text())
    assert saved['matrix']['cells'] == len(matrix.CELLS)
    assert saved['required_checks'] == {s: list(n) for s, n in CHECKS.items()}
    text = render_markdown(report)
    assert all(title in text for title in ('## 已执行', '## 跳过', '## 未验证', '## 服务与契约不符'))
    assert f"矩阵共 {len(matrix.CELLS)} 格" in text and '未覆盖 0' in text


def test_while_the_service_deviates_a_full_run_is_not_passed_and_says_where(tmp_path):
    report = run_through(Book(tmp_path)).save(source_unchanged=True, source_commit='c' * 40)
    assert report['checks_failed'] == 0 and report['all_scenarios_completed'] is True
    assert report['passed'] is (not DEVIATIONS) and report['world_v03_accepted'] is (not DEVIATIONS)
    text = render_markdown(report)
    assert all(f"`{row['cell']}`" in text for row in DEVIATIONS)


def test_the_report_fails_with_a_missing_check_a_changed_source_or_an_empty_run(tmp_path, without_deviations):
    report = run_through(Book(tmp_path / 'a'), skip='the_upgrade_writes_no_world_event_and_no_receipt').save(
        source_unchanged=True)
    assert report['passed'] is False and report['all_scenarios_completed'] is True
    assert report['matrix']['uncovered'] == ['mapping:no_events_written']
    assert 'the_upgrade_writes_no_world_event_and_no_receipt' in render_markdown(report)
    assert run_through(Book(tmp_path / 'b')).save(source_unchanged=False)['passed'] is False
    empty = Book(tmp_path / 'c').save()
    assert empty['passed'] is False and empty['matrix']['covered'] == 0


def test_a_fresh_database_says_the_same_database_regression_was_vacuous(tmp_path):
    book = run_through(Book(tmp_path))
    vacuous = book.save(same_database={'pre_existing_scopes': 0, 'pre_existing_events': 0, 'captured_reads': 0})
    assert '同库回归：本次是新建库' in render_markdown(vacuous) and '之前留下的 0.1 scope 的三条' in render_markdown(vacuous)
    rows_only = book.save(same_database={'pre_existing_scopes': 3, 'pre_existing_events': 40, 'captured_reads': 0})
    assert '只核对了它们的行没被改写' in render_markdown(rows_only)
    assert '之前留下的 0.1 scope 的三条是空真' in render_markdown(rows_only)


# ------------------------------------------------------------------ 账本自身的守卫（同 0.2 的 META-04）
def test_a_check_cannot_be_recorded_twice(tmp_path):
    book = Book(tmp_path)
    book.metadata['scenarios'] = {'seed': {'status': 'running'}}
    book.check('the_rehearsal_scope_has_the_world_02_shape')
    with pytest.raises(ValueError):
        book.check('the_rehearsal_scope_has_the_world_02_shape')
    assert book.checks == {'the_rehearsal_scope_has_the_world_02_shape': True}


def test_a_failed_check_is_recorded_and_stops_the_run(tmp_path):
    book = Book(tmp_path)
    book.metadata['scenarios'] = {'seed': {'status': 'running'}}
    with pytest.raises(AssertionError, match='^the_rehearsal_scope_has_the_world_02_shape$'):
        book.check('the_rehearsal_scope_has_the_world_02_shape', False)
    saved = json.loads((tmp_path / 'report.json').read_text())
    assert saved['checks'] == {'the_rehearsal_scope_has_the_world_02_shape': False}
    assert saved['checks_failed'] == 1 and saved['passed'] is False
    assert saved['check_scenarios'] == {'the_rehearsal_scope_has_the_world_02_shape': 'seed'}


def test_passing_checks_mask_neither_a_failed_scenario_nor_a_run_error(tmp_path, without_deviations):
    failed = run_through(Book(tmp_path / 'scenario'))
    failed.metadata['scenarios']['state_cells'] = {'status': 'failed', 'exception_type': 'AssertionError'}
    report = failed.save(source_unchanged=True, source_commit='c' * 40)
    assert report['checks_failed'] == 0 and report['matrix_passed'] is True
    assert report['all_scenarios_completed'] is False and report['passed'] is False
    assert report['world_v03_accepted'] is False
    errored = run_through(Book(tmp_path / 'error')).save(
        source_unchanged=True, source_commit='c' * 40, run_error={'exception_type': 'RuntimeError', 'frames': []})
    assert errored['all_scenarios_completed'] is True and errored['matrix_passed'] is True
    assert errored['passed'] is False and errored['world_v03_accepted'] is False
    assert '运行错误：`RuntimeError`' in render_markdown(errored)


def test_a_check_outside_the_matrix_recorded_by_the_book_fails_the_report(tmp_path, without_deviations):
    book = run_through(Book(tmp_path))
    book.metadata['scenarios']['regression'] = {'status': 'running'}
    book.check('a_check_nobody_listed')
    book.metadata['scenarios']['regression'] = {'status': 'completed'}
    report = book.save(source_unchanged=True, source_commit='c' * 40)
    assert report['checks_failed'] == 0 and report['all_scenarios_completed'] is True
    assert report['unlisted_checks'] == ['a_check_nobody_listed']
    assert report['matrix_passed'] is False and report['passed'] is False and report['world_v03_accepted'] is False


# ------------------------------------------------------------------ 状态表逐格的走法
def test_the_walker_has_a_recorder_and_a_wrong_recorder_for_every_row():
    for object_type, row in rows():
        right, wrong = RIGHT[object_type][row['action']], WRONG[object_type][row['action']]
        assert right != wrong, (object_type, row)


def test_the_walker_expects_a_repeat_only_where_the_entered_state_loops_on_the_same_action():
    by_key = {row_key(t, row): (t, row) for t, row in rows()}
    assert repeats(*by_key['Task:unassigned>assigned:world_assign'])
    assert repeats(*by_key['Task:assigned>assigned:world_confirm_task_plan'])  # 计划确认是自环，记错了再记一条
    assert repeats(*by_key['Task:in_progress>in_progress:world_confirm_checkpoint_change'])
    assert repeats(*by_key['Mission:established>established:world_reconfirm_mission'])
    assert repeats(*by_key['LongTermGoal:draft>draft:world_confirm_long_term_goal:returned'])
    assert repeats(*by_key['Issue:pending_routing>routed:world_route_issue'])
    assert not repeats(*by_key['Mission:draft>draft:world_mark_core_battle'])  # 只标一次
    assert not repeats(*by_key['Strategy:draft>draft:world_agree_strategy'])  # 同一人对同一内容只记一条
    assert not repeats(*by_key['Task:assigned>assigned:world_confirm_task_change'])  # 确认过就没有待确认的改动
    assert not repeats(*by_key['Task:in_progress>closed:world_confirm_completion'])
    assert not repeats(*by_key['Activity:in_progress>closed:world_deliver'])  # 交付即关闭，再交付被拒
    assert not repeats(*by_key['Task:closed>in_progress:world_reopen'])


def test_the_matrix_does_not_import_the_implementation():
    tree = ast.parse(Path(matrix.__file__).read_text())
    modules = {alias.name for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names}
    modules |= {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
    assert modules <= {'__future__', 'json', 'pathlib'}


def test_the_acceptance_does_not_import_the_implementation():
    """独立验收只经 HTTP、控制面命令与命令行 / MCP 子进程、SQL 驱动被测实现，不导入它。"""
    for path in sorted((ROOT / 'acceptance/world_v03').glob('*.py')):
        tree = ast.parse(path.read_text())
        modules = {alias.name for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names}
        modules |= {node.module or '' for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
        assert not {name for name in modules if name.startswith(('memory_service', 'tkos_world'))}, path
