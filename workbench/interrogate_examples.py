"""Bound functional examples to an approved driver's data contract and the original requirement."""
import hashlib
import json
import re


PREFIX = 'IBOARD_RESULT '
DRIVER_PASSAGES = 'driver-passages-v2'
GROUNDED_VERDICTS = 'grounded-check-verdicts-v3'
PASSAGE_PROTOCOLS = (DRIVER_PASSAGES, GROUNDED_VERDICTS)
MAX_EXAMPLES = 10
NAME = re.compile(r'[a-z][a-z0-9-]{0,30}')
FIELD = re.compile(r'[a-zA-Z][a-zA-Z0-9_]{0,30}')


def canonical(data):
    return json.dumps(data, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False)


def issue_lines(intent):
    return {f'I{i}': line for i, line in enumerate(intent.splitlines(), 1) if line.strip()}


def _domain(spec):
    if isinstance(spec, dict) and set(spec) == {'min', 'max'}:
        if all(type(v) is int for v in spec.values()) and -1_000_000_000 <= spec['min'] <= spec['max'] <= 1_000_000_000:
            return
    if isinstance(spec, list) and 1 <= len(spec) <= 32 and len({canonical(v) for v in spec}) == len(spec):
        if all(type(v) is bool for v in spec) or all(
                isinstance(v, str) and len(v) <= 80 and (not v or re.fullmatch(r'[\w -]+', v)) for v in spec):
            return
    raise ValueError('example domains must be bounded integer ranges or finite ordinary text or Boolean enumerations')


def _allowed(spec, value):
    if isinstance(spec, dict):
        return type(value) is int and spec['min'] <= value <= spec['max']
    return any(type(item) is type(value) and item == value for item in spec)


def check_drivers(drivers, reserved, check_command):
    if not isinstance(drivers, list) or not 1 <= len(drivers) <= 3:
        raise ValueError('declare one to three functional example drivers')
    taken = set(reserved)
    for driver in drivers:
        if not isinstance(driver, dict) or set(driver) != {'id', 'command', 'intent', 'inputs', 'result'}:
            raise ValueError('declare the fixed driver, its intent, its input fields and its result domain')
        ident = driver['id']
        if not isinstance(ident, str) or not NAME.fullmatch(ident) or ident in taken:
            raise ValueError('use distinct example driver and catalog probe IDs')
        taken.add(ident)
        check_command(driver)
        fields = driver['inputs']
        if not isinstance(fields, dict) or not 1 <= len(fields) <= 8:
            raise ValueError('declare one to eight named input fields for the example driver')
        for field, spec in fields.items():
            if not FIELD.fullmatch(field):
                raise ValueError('invalid example input field name')
            _domain(spec)
        _domain(driver['result'])


def inspect(row, drivers, excerpts, original):
    if not isinstance(row, dict) or set(row) != {'driver','input','expected','line','issue_line','reason'}:
        raise ValueError('example requires a driver, input, expected value, changed line, issue line and reason')
    driver = next((item for item in drivers if item['id'] == row['driver']), None)
    if driver is None or not isinstance(row['input'], dict) or set(row['input']) != set(driver['inputs']):
        raise ValueError('example names an unknown driver or undeclared input fields')
    if not all(_allowed(spec, row['input'][field]) for field, spec in driver['inputs'].items()):
        raise ValueError('example inputs must belong to the approved driver domains')
    if not _allowed(driver['result'], row['expected']):
        raise ValueError('expected result outside the approved driver domain')
    if not (isinstance(row['line'], str) and row['line'] in excerpts and isinstance(row['issue_line'], str)
            and row['issue_line'] in original and isinstance(row['reason'], str)
            and 0 < len(row['reason'].strip()) and len(row['reason']) <= 900):
        raise ValueError('cite one changed line and one original requirement line and explain the expected value')
    return {**row, 'quote': excerpts[row['line']], 'issue_quote': original[row['issue_line']]}


def materialize(drivers, by_role, reserved):
    definitions = {d['id']: d for d in drivers}
    examples = {}
    for rows in by_role.values():
        for row in rows:
            case = {key: row[key] for key in ('driver', 'input', 'expected')}
            identity = canonical([case['driver'], case['input']])
            if identity in examples:
                if canonical(examples[identity]['example']['expected']) != canonical(case['expected']):
                    raise ValueError('conflicting expected results for the same proposed input; inspect the original request')
                continue
            driver = definitions[row['driver']]
            ident = 'example-' + hashlib.sha256(identity.encode()).hexdigest()[:20]
            if ident in reserved:
                raise ValueError('generated example ID collides with an approved catalog probe')
            examples[identity] = {'id': ident, 'command': [*driver['command'], '--iboard-input', canonical(row['input'])],
                                  'marker': PREFIX + canonical(row['expected']), 'exit_code': 0, 'example': case,
                                  'intent': driver['intent']}
    return list(examples.values())


def observed(raw):
    if raw['exit_code'] != 0:
        return None
    lines = [line[len(PREFIX):] for line in raw['stdout'].splitlines() if line.startswith(PREFIX)]
    if len(lines) != 1 or len(lines[0]) > 1000:
        return None
    try:
        value = json.loads(lines[0])
    except (ValueError, RecursionError):
        return None
    return value if type(value) in (str, int, bool) else None


def outcome(raw, expected):
    value = observed(raw)
    if value is None:
        return 'inconclusive'
    return 'matched' if type(value) is type(expected) and value == expected else 'mismatch'


def challenges(plan, config, observations):
    """Index fresh examples and the original, attributable proposal for each one."""
    cases = {}
    if not plan or 'examples' not in plan:
        return cases
    for probe in config['probes']:
        if 'example' not in probe:
            continue
        case = probe['example']
        citations = {}
        for role, rows in plan['examples'].items():
            for row in rows:
                if row['driver'] == case['driver'] and canonical(row['input']) == canonical(case['input']):
                    citations.setdefault(role, []).append({k: row[k] for k in ('line','quote','issue_line','issue_quote','reason')})
        ident = probe['id']
        a, b = observations[ident]['a'], observations[ident]['b']
        if a['outcome'] == 'mismatch' and a == b:
            state = 'needs-review'
        elif a['outcome'] == b['outcome'] == 'matched':
            state = 'matched'
        else:
            state = 'inconclusive'
        cases[ident] = {**case, 'proposed_by': citations, 'observation': state,
                        'actual': a.get('actual') if state != 'inconclusive' else None}
    return cases


def driver_passages(source):
    return {f'D{i}': line[:1000] for i, line in enumerate(source['text'].splitlines(), 1)
            if len(line[:1000].strip()) >= 6}


def review_prompt(cases, intent, sources=None, *, protocol=None):
    pending = {key: value for key, value in cases.items() if value['observation'] == 'needs-review'}
    if not pending:
        return ''
    if protocol in PASSAGE_PROTOCOLS:
        drivers = {ident: {'path': sources[ident]['path'], 'sha256': sources[ident]['sha256'],
                           'lines': driver_passages(sources[ident])} for ident in pending}
        check_instruction = ('For each checks entry, verdict must be the literal clear or blocked. A repeated '
                             'wrong result that contradicts the requirement takes blocked, with overall verdict '
                             'blocked. A check verdict describes acceptance; stdout may separately describe a mismatch. '
                             if protocol == GROUNDED_VERDICTS else '')
        return ('\nADJUDICATE OPTIONAL PREDICTIONS. A repeated mismatch to a prediction is a hypothesis. '
                + check_instruction +
                'For every pending ID add one example_assessments object with exactly: id, disposition, '
                'issue_line, expected, actual, driver_line, observations, reason. Use the original issue line '
                'identifier (I-number) and select ONE D-number from drivers[id].lines which shows how this '
                'driver invokes the product or observes its output. The D-number is resolved to the frozen '
                'driver source. Changed-product L-numbers and product-source quotations cannot establish '
                'which driver ran. Copy expected as one JSON scalar, and actual as the one observed JSON '
                'scalar shared by the two runs. Example: if A and B both observed 2, actual is 2. '
                'For observations use ["a","b"]. Explain how this behavior follows or violates the original '
                'requirement. Use contradicts-requirement for a demonstrated defect (blocked check), '
                'satisfies-requirement when a false OPTIONAL prediction is disproved by the original '
                'requirement (clear check), or unsupported for ambiguity (blocked check). Never dismiss a '
                'failure of a required catalog check.\n' + json.dumps({
                    'pending': pending, 'original_issue_lines': issue_lines(intent), 'drivers': drivers}, ensure_ascii=False))
    return ('\nADJUDICATE OPTIONAL PREDICTIONS. A repeated mismatch to a proposed value is a hypothesis. '
            'Check the original requirement, the tracked driver assertions and both observed values. '
            'Add example_assessments with exactly one object for each pending ID. Required fields are '
            'id, disposition, issue_line (I-number in original_issue_lines), expected, actual (the two JSON '
            'scalar values), source_quote (an exact substantive passage from the tracked driver for this ID), '
            'observations (["a","b"]), and reason. Explain why the observed behavior follows or violates '
            'that requirement. Use contradicts-requirement for a demonstrated defect (blocked check), '
            'satisfies-requirement when the product meets the original requirement and the optional prediction '
            'is disproved (clear check), or unsupported for ambiguity (blocked check). '
            'Never dismiss a failure of a required catalog check.\n'
            + json.dumps({'pending': pending, 'original_issue_lines': issue_lines(intent)}, ensure_ascii=False))


def assess(answer, cases, sources, intent, *, protocol=None):
    pending = {key for key, case in cases.items() if case['observation'] == 'needs-review'}
    if not pending:
        return answer, {}
    if not isinstance(answer, dict) or not isinstance(answer.get('example_assessments'), list):
        raise ValueError('independent reviewer omitted functional example adjudication')
    common_keys = {'id', 'disposition', 'issue_line', 'expected', 'actual', 'observations', 'reason'}
    verdicts = {'contradicts-requirement': 'blocked', 'satisfies-requirement': 'clear', 'unsupported': 'blocked'}
    checks = {check['id']: check['verdict'] for check in answer['checks']}
    original = issue_lines(intent)
    assessed, normalized = {}, {}
    for row in answer['example_assessments']:
        if not isinstance(row, dict):
            raise ValueError('invalid functional adjudication')
        source_field = 'driver_line' if protocol in PASSAGE_PROTOCOLS and 'driver_line' in row else 'source_quote'
        if set(row) != common_keys | {source_field} or row['id'] not in pending or row['id'] in assessed:
            raise ValueError('example assessment IDs or fields do not match the repeated observations')
        ident = row['id']
        quote = (driver_passages(sources[ident]).get(row[source_field])
                 if source_field == 'driver_line' else row[source_field])
        actual = row['actual']
        if protocol in PASSAGE_PROTOCOLS and isinstance(actual, list):
            # challenges() only sends mismatches with two identical, independently checked observations.
            if len(actual) != 2 or any(canonical(value) != canonical(cases[ident]['actual']) for value in actual):
                raise ValueError('per-run values do not match both independent observations')
            actual = actual[0]
        check_verdict = checks.get(ident)
        translate = (protocol == GROUNDED_VERDICTS and check_verdict == 'mismatch'
                     and answer.get('verdict') == 'blocked' and row['disposition'] == 'contradicts-requirement')
        if (row['disposition'] not in verdicts or verdicts[row['disposition']] != ('blocked' if translate else check_verdict)
                or row['issue_line'] not in original or row['observations'] != ['a', 'b']
                or canonical(row['expected']) != canonical(cases[ident]['expected'])
                or canonical(actual) != canonical(cases[ident]['actual'])
                or not isinstance(quote, str) or not 6 <= len(quote.strip()) <= 1000 or quote not in sources[ident]['text']
                or not isinstance(row['reason'], str) or not row['reason'].strip() or len(row['reason']) > 1000):
            raise ValueError('functional adjudication lacks consistent check, requirement, source, or observed values')
        assessed[ident] = {**row, 'source_quote': quote, 'actual': actual, 'issue_quote': original[row['issue_line']]}
        if translate:
            normalized[ident] = 'blocked'
            assessed[ident]['reported_check_verdict'] = check_verdict
    if set(assessed) != pending:
        raise ValueError('independent reviewer did not adjudicate every repeated new mismatch')
    standard = {k: v for k, v in answer.items() if k != 'example_assessments'}
    if normalized:
        standard['checks'] = [{**check, 'verdict': normalized.get(check['id'], check['verdict'])}
                              for check in answer['checks']]
    return standard, assessed


def dispositions(cases, roles, assessments):
    result = {}
    for ident, case in cases.items():
        rows = {role: by_id[ident] for role, by_id in assessments.items() if ident in by_id}
        state = case['observation']
        if state == 'needs-review':
            votes = {row['disposition'] for row in rows.values()}
            if set(rows) != set(roles):
                state = 'incomplete-review'
            elif len(votes) > 1:
                state = 'disputed'
            else:
                state = {'contradicts-requirement': 'confirmed-finding',
                         'satisfies-requirement': 'dismissed', 'unsupported': 'unsupported'}[votes.pop()]
        result[ident] = {'status': state, 'proposed_by': list(case['proposed_by']), 'reviews': rows}
    return result
