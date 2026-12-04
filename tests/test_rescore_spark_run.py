"""After-the-fact re-scoring of saved version-1 answers (scripts/rescore_spark_run.py)."""
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SPARK = ROOT / 'experiments/dgx-spark'


def load_script():
    spec = importlib.util.spec_from_file_location('rescore_spark_run', ROOT / 'scripts/rescore_spark_run.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def shifted(response_text, by):
    """Simulate a model that quotes the right words but miscounts every offset."""
    payload = json.loads(response_text)
    for item in (payload.get('facts') or payload.get('checks')).values():
        for key in [k for k in item if k.endswith('evidence')]:
            item[key] = [{**span, 'start': span['start'] + by, 'end': span['end'] + by} for span in item[key]]
    return json.dumps(payload)


def ir(language, text, action):
    from signir.schema import record
    value = record(text, language, 'test')
    value['facts']['action'] = {'state': 'KNOWN', 'value': action, 'reason': 'test',
                                'evidence': [{'start': 0, 'end': len(text), 'text': text}]}
    return value


class RegroundTests(unittest.TestCase):
    def setUp(self):
        from collections import Counter
        self.script, self.stats = load_script(), Counter()

    def test_quote_nearest_the_stated_offset_is_used(self):
        text = 'BUY APPLE BUY'
        spans = self.script.reground([{'start': 9, 'end': 12, 'text': 'BUY'}], text, self.stats)
        self.assertEqual(spans, [{'start': 10, 'end': 13, 'text': 'BUY'}])
        self.assertEqual(self.stats['offsets_regrounded'], 1)

    def test_an_end_past_the_text_is_regrounded(self):
        # Python slicing clamps, so text[0:33] can equal a 31-character quote.
        text = 'Is it easy?'
        spans = self.script.reground([{'start': 0, 'end': 13, 'text': text}], text, self.stats)
        self.assertEqual(spans, [{'start': 0, 'end': len(text), 'text': text}])

    def test_correct_offsets_are_kept_and_absent_quotes_still_fail(self):
        text = 'Alice buys 3 apples.'
        self.assertEqual(self.script.reground([{'start': 0, 'end': 5, 'text': 'Alice'}], text, self.stats)[0]['start'], 0)
        for quote in ('alice', 'Alicia', 'Alice '):
            if quote in text:
                continue
            with self.assertRaises(ValueError):
                self.script.reground([{'start': 0, 'end': 5, 'text': quote}], text, self.stats)


class LabelFormatTests(unittest.TestCase):
    def test_lowercase_and_spaced_labels_are_formatted(self):
        from collections import Counter
        script, stats = load_script(), Counter()
        facts = {'entities': {'state': 'KNOWN', 'value': ['cream cheese', 'IX-3p']},
                 'negation': {'state': 'KNOWN', 'value': {'action': 'like', 'negative': False}},
                 'numbers': {'state': 'UNKNOWN', 'value': None}}
        script.format_labels(facts, stats)
        self.assertEqual(facts['entities']['value'], ['CREAM-CHEESE', 'IX-3P'])
        self.assertEqual(facts['negation']['value'], {'action': 'LIKE', 'negative': False})
        self.assertEqual(stats['labels_reformatted'], 3)


class ComparisonGuardTests(unittest.TestCase):
    def setUp(self):
        self.script = load_script()

    def status(self, english, a, gloss, b):
        return self.script.rescored_checks(ir('english', english, a), ir('gloss', gloss, b))['action']['status']

    def test_separator_spelling_is_not_a_conflict(self):
        self.assertEqual(self.status('The car did not break down.', 'BREAK_DOWN', 'CAR NOT BREAK-DOWN', 'BREAK-DOWN'), 'MATCH')

    def test_shared_component_is_unknown(self):
        self.assertEqual(self.status('My friend is surfing the web.', 'SURF', 'POSS-1p FRIEND WEB-SURF', 'WEB-SURF'), 'UNKNOWN')

    def test_different_predicates_of_one_sentence_are_unknown(self):
        self.assertEqual(self.status('We know who arrived.', 'KNOW', 'IX-1p KNOW WHO ARRIVE', 'ARRIVE'), 'UNKNOWN')

    def test_a_replaced_verb_is_still_a_conflict(self):
        self.assertEqual(self.status('Alice buys apples.', 'BUY', 'fs-ALICE SELL APPLE', 'SELL'), 'MISMATCH')


class RescoreRunTests(unittest.TestCase):
    def test_miscounted_offsets_recover_the_correct_run(self):
        from signir.gpu.backend import ReplayBackend
        from signir.gpu.protocol import default_config
        from signir.gpu.runner import run_experiment
        from signir.gpu.storage import freeze_experiment
        script = load_script()
        saved = [json.loads(line) for line in
                 (SPARK / 'fixtures/responses.jsonl').read_text(encoding='utf-8').splitlines() if line.strip()]
        pairs = SPARK / 'fixtures/pairs.jsonl'

        def run(root, name, rows):
            responses = root / (name + '.jsonl')
            responses.write_text(''.join(json.dumps(row) + '\n' for row in rows), encoding='utf-8')
            frozen = freeze_experiment(pairs, default_config(), 'a' * 40, 'replay')
            run_experiment(pairs, frozen, root / name, ReplayBackend(responses))
            return [json.loads(line) for line in (root / name / 'records.jsonl').read_text(encoding='utf-8').splitlines()]

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            good = run(root, 'good', saved)
            bad_rows = [{**row, 'response': {**row['response'], 'text': shifted(row['response']['text'], 1)}}
                        for row in saved]
            bad = run(root, 'bad', bad_rows)
            self.assertTrue(all(row['arms']['structured']['status'] == 'error' for row in bad))
            records, summary = script.rescore(root / 'bad', root / 'rescored')
            self.assertEqual(summary['provenance']['model_calls'], 0)
            for before, after in zip(good, records):
                self.assertEqual(after['rescore'], 'rescore-1')
                for arm in ('structured', 'judge'):
                    self.assertEqual(after['arms'][arm]['status'], 'ok')
                    self.assertEqual({k: v['status'] for k, v in before['arms'][arm]['checks'].items()},
                                     {k: v['status'] for k, v in after['arms'][arm]['checks'].items()})
            self.assertTrue((root / 'rescored' / 'report.md').exists())
            with self.assertRaises(ValueError):
                script.rescore(root / 'bad', root / 'rescored')


if __name__ == '__main__':
    unittest.main()
