"""Re-score a finished protocol-version-1 GPU run from its saved model answers.

No model is called. This is a declared after-the-fact re-scoring ("rescore-1"), not
protocol version 1 or 2, and its results must be labeled that way:

1. Evidence: version 1 asked the model for character offsets, which it often miscounted.
   Each span is re-grounded from the text the model quoted in that span. Where the quote
   occurs more than once, the occurrence nearest the model's stated offset is used. A
   quote that is not in the unchanged text stays a failure (no trimming or case folding).
2. Labels: '_' and '-' are treated as the same separator in canonical labels on every
   side and arm (BREAK_DOWN == BREAK-DOWN).
3. Action alignment: an action MISMATCH becomes UNKNOWN when
   a. the two labels share a component word after lemmatizing (SURF vs WEB-SURF), or
   b. each side's chosen action also occurs in the other text, which means the readers
      picked different predicates of a multi-predicate sentence (no event alignment).

4. Label formatting: a label the model wrote in lowercase or with spaces ("cream cheese",
   "IX-3p") is upper-cased with spaces turned into '-' before validation. Labels that still
   break the label rule after that stay failures.

Everything else (prompts, answers, validation rules, comparison policy) is unchanged.
Rules 2 and 3 are applied to the CPU arm too, so all arms share one comparison policy.
Run outside the frozen package so existing freezes still verify:

    python scripts/rescore_spark_run.py --run private/dgx-ngc-643-01/run --out private/dgx-ngc-643-01-rescore-1
"""
import argparse
import copy
from collections import Counter
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from signir.gpu.evaluation import evaluate, write_reports  # noqa: E402
from signir.gpu.protocol import compare_records, parse_extraction, parse_judge  # noqa: E402
from signir.gpu.runner import unknown_checks  # noqa: E402
from signir.schema import CHECKS  # noqa: E402

RESCORE = 'rescore-1'
TOKEN = re.compile(r"[A-Za-z]+")


def reground(spans, text, stats):
    """Replace offsets with the quoted text's nearest occurrence in the unchanged text."""
    if not isinstance(spans, list):
        raise ValueError('Evidence must be a list')
    out = []
    for span in spans:
        if not isinstance(span, dict) or not isinstance(span.get('text'), str) or not span['text']:
            raise ValueError('Evidence spans need nonempty quoted text')
        quote, stated = span['text'], span.get('start')
        if (type(stated) is int and type(span.get('end')) is int
                and 0 <= stated < span['end'] <= len(text) and text[stated:span['end']] == quote):
            stats['offsets_correct'] += 1
            out.append({'start': stated, 'end': span['end'], 'text': quote})
            continue
        starts, at = [], text.find(quote)
        while at >= 0:
            starts.append(at)
            at = text.find(quote, at + 1)
        if not starts:
            stats['quote_not_in_text'] += 1
            raise ValueError('Evidence quote is not in the unchanged original text: ' + repr(quote[:80]))
        stats['offsets_regrounded'] += 1
        start = min(starts, key=lambda s: (abs(s - stated) if type(stated) is int else 0, s))
        out.append({'start': start, 'end': start + len(quote), 'text': quote})
    return out


def format_label(value, stats):
    if not isinstance(value, str):
        return value
    fixed = re.sub(r'\s+', '-', value.strip()).upper()
    if fixed != value:
        stats['labels_reformatted'] += 1
    return fixed


def format_labels(facts, stats):
    for name, fact in facts.items():
        value = fact.get('value') if isinstance(fact, dict) else None
        if fact.get('state') != 'KNOWN' or value is None:
            continue
        if name in ('entities', 'action'):
            fact['value'] = ([format_label(v, stats) for v in value] if isinstance(value, list)
                             else format_label(value, stats))
        elif name == 'numbers' and isinstance(value, list):
            fact['value'] = [{**v, 'entity': format_label(v.get('entity'), stats)} if isinstance(v, dict) else v
                             for v in value]
        elif isinstance(value, dict):
            fact['value'] = {k: v if k == 'negative' else format_label(v, stats) for k, v in value.items()}


def interpret(task, pair, response, stats):
    try:
        if response.get('error'):
            raise ValueError(response['error'])
        if response.get('finish_reason') != 'stop':
            raise ValueError('Incomplete generation: ' + str(response.get('finish_reason')))
        payload = json.loads(response['text'])
        if task == 'judge':
            for check in payload['checks'].values():
                for side in ('english', 'gloss'):
                    check[side + '_evidence'] = reground(check[side + '_evidence'], pair[side], stats)
            parsed = parse_judge(payload, pair['english'], pair['gloss'])
        else:
            for fact in payload['facts'].values():
                fact['evidence'] = reground(fact['evidence'], pair[task], stats)
            format_labels(payload['facts'], stats)
            parsed = parse_extraction(payload, pair[task], task)
        return {'status': 'ok', 'record': parsed, 'error': None}
    except (ValueError, TypeError, KeyError, AttributeError) as exc:
        return {'status': 'error', 'record': None, 'error': type(exc).__name__ + ': ' + str(exc)}


def normalize_label(value):
    return value.replace('_', '-') if isinstance(value, str) else value


def normalized(ir):
    ir = copy.deepcopy(ir)
    for fact in ir['facts'].values():
        value = fact.get('value')
        if fact.get('state') != 'KNOWN' or value is None:
            continue
        if isinstance(value, str):
            fact['value'] = normalize_label(value)
        elif isinstance(value, list):
            fact['value'] = [normalize_label(v) if isinstance(v, str)
                             else {**v, 'entity': normalize_label(v['entity'])} for v in value]
        elif isinstance(value, dict):
            fact['value'] = {k: normalize_label(v) for k, v in value.items()}
    return ir


def lemma_set(word):
    from signir.natural import lemmas
    return lemmas(word)


def label_words(label):
    """Lemmas of each component word of a canonical label (PROPERTY:X counts as X)."""
    words = set()
    for part in TOKEN.findall(label.split(':')[-1]):
        words |= lemma_set(part)
    return words


def text_words(text):
    words = set()
    for part in TOKEN.findall(text):
        words |= lemma_set(part)
    return words


def components(label):
    return [label_words(p) for p in re.split(r'[-_]', label.split(':')[-1]) if TOKEN.search(p)]


def action_guard(check, english_ir, gloss_ir):
    if check['status'] != 'MISMATCH':
        return check
    a, b = english_ir['facts']['action']['value'], gloss_ir['facts']['action']['value']
    left, right = components(a), components(b)
    if any(x & y for x in left for y in right):
        reason = 'Labels share a component word; sense alignment needs review'
    elif label_words(a) & text_words(gloss_ir['text']) and label_words(b) & text_words(english_ir['text']):
        reason = 'Readers selected different predicates that occur in both texts; no event alignment'
    else:
        return check
    check = dict(check, status='UNKNOWN', confidence=None, reason=reason + f' ({RESCORE})')
    return check


def rescored_checks(english_ir, gloss_ir):
    english_ir, gloss_ir = normalized(english_ir), normalized(gloss_ir)
    checks = compare_records(english_ir, gloss_ir)
    checks['action'] = action_guard(checks['action'], english_ir, gloss_ir)
    return checks


def load_cache(cache):
    answers = {}
    for path in Path(cache).glob('*.json'):
        item = json.loads(path.read_text(encoding='utf-8'))
        request = item['request']
        answers[(request['task'], request['messages'][1]['content'])] = item['response']
    return answers


def user_content(task, pair):
    payload = ({'language': task, 'text': pair[task]} if task in ('english', 'gloss')
               else {'english': pair['english'], 'gloss': pair['gloss']})
    return json.dumps(payload, ensure_ascii=False)


def rescore(run, out):
    run, out = Path(run), Path(out)
    if out.exists() and any(out.iterdir()):
        raise ValueError('Output must be a new or empty directory')
    rows = [json.loads(line) for line in (run / 'records.jsonl').read_text(encoding='utf-8').splitlines() if line.strip()]
    answers = load_cache(run / 'cache')
    stats = {task: Counter() for task in ('english', 'gloss', 'judge')}
    records = []
    for row in rows:
        pair = {'english': row['english'], 'gloss': row['gloss']}
        found = {task: answers.get((task, user_content(task, pair))) for task in ('english', 'gloss', 'judge')}
        missing = [task for task, response in found.items() if response is None]
        if missing:
            raise ValueError(f"No saved answer for {row['id']}: {missing}")
        a, b, judge = (interpret(task, pair, found[task], stats[task]) for task in ('english', 'gloss', 'judge'))
        ok = a['status'] == b['status'] == 'ok'
        cpu = row['arms']['cpu']
        new = copy.deepcopy(row)
        new['rescore'] = RESCORE
        new['arms'] = {
            'cpu': {**cpu, 'checks': rescored_checks(cpu['english'], cpu['gloss'])},
            'structured': {'status': 'ok' if ok else 'error', 'english': a, 'gloss': b,
                           'checks': rescored_checks(a['record'], b['record']) if ok
                           else unknown_checks('Extraction failed after re-grounding; see recorded error')},
            'judge': {'status': judge['status'], 'error': judge['error'],
                      'checks': judge['record'] if judge['status'] == 'ok'
                      else unknown_checks('Direct judgment failed after re-grounding; see error')}}
        records.append(new)
    out.mkdir(parents=True, exist_ok=True)
    with (out / 'records.jsonl').open('w', encoding='utf-8') as handle:
        for row in records:
            handle.write(json.dumps(row, ensure_ascii=False) + '\n')
    summary = evaluate(records)
    summary['provenance'] = {'rescore': RESCORE, 'source_run': str(run), 'model_calls': 0,
                             'evidence_spans': {task: dict(c) for task, c in stats.items()}}
    write_reports(out, records, summary)
    return records, summary


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--run', required=True, type=Path, help='Finished run directory (records.jsonl + cache/)')
    parser.add_argument('--out', required=True, type=Path, help='New output directory')
    args = parser.parse_args(argv)
    records, summary = rescore(args.run, args.out)
    for arm, values in summary['arms'].items():
        print(f"{arm}: {values['pairs_with_assessed_check']} of {len(records)} pairs assessed, "
              f"{values['failed_pairs']} failed")
    print('Re-scored reports:', args.out)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
