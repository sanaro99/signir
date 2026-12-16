"""Scored missing-word check, with an authored model so no restricted data is needed."""
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from signir import lexicon, scorer
from signir.compare import check_pair

N1, N2 = 21, 16   # features of the two models


def wordnet_available():
    if importlib.util.find_spec('nltk') is None:
        return False
    import nltk
    local = str(scorer.DEFAULT_PATH / 'nltk_data')
    if local not in nltk.data.path:
        nltk.data.path.insert(0, local)
    try:
        nltk.data.find('corpora/wordnet')
    except LookupError:
        try:
            nltk.data.find('corpora/wordnet.zip')
        except LookupError:
            return False
    return True


def write_model(folder, words):
    """A model whose only clue is how often translators leave the word out."""
    first = [[0.] * N1, [1.] * N1, [0.] * (N1 + 1)]
    first[2][12] = -2.
    second = [[0.] * N2, [1.] * N2, [1.] + [0.] * N2]
    model = {'version': 'test', 'cutoff': .675, 'stage1': first, 'stage2': second, 'words': words, 'signs': {},
             'types': {t: [1, 2] for t in scorer.TYPES}, 'signs_total': [1, 2]}
    Path(folder, 'model.json').write_text(json.dumps(model), encoding='utf-8')
    for name in ('signbank.json', 'learned.json'):
        Path(folder, name).write_text('{"entries": {}}', encoding='utf-8')


class LabelFixTests(unittest.TestCase):
    def test_repetition_after_a_variant_number(self):
        self.assertEqual(lexicon.label_core('BOOK_2+'), 'BOOK')
        self.assertEqual(lexicon.label_core('BOOK_2++'), 'BOOK')
        self.assertEqual(lexicon.label_core('BOOK_2'), 'BOOK')

    def test_native_country_sign_prefix(self):
        from signir.natural import analyze_token
        self.assertEqual(analyze_token('ns-nat-GERMANY')['core'], 'GERMANY')


class SmallPartsTests(unittest.TestCase):
    def test_shares_beginning(self):
        self.assertTrue(scorer.shares_beginning('educate', 'education'))
        self.assertFalse(scorer.shares_beginning('person', 'perfume'))

    def test_joined_sign(self):
        self.assertTrue(scorer._joined({'raincoat'}, ['rain+coat']))
        self.assertFalse(scorer._joined({'dog'}, ['rain+coat']))

    def test_no_model_folder_means_no_scorer(self):
        with tempfile.TemporaryDirectory() as folder:
            self.assertIsNone(scorer.load(folder))

    def test_incomplete_model_folder_is_an_error(self):
        with tempfile.TemporaryDirectory() as folder:
            write_model(folder, {})
            Path(folder, 'learned.json').unlink()
            with self.assertRaises(FileNotFoundError):
                scorer.load(folder)


@unittest.skipUnless(wordnet_available(), 'needs NLTK and WordNet')
class ScorerTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        write_model(self.folder.name, {'dog': [0, 50], 'topic': [45, 50], 'buy': [0, 50]})
        self.scorer = scorer.load(self.folder.name)

    def tearDown(self):
        self.folder.cleanup()
        lexicon.configure()

    def status(self, english, gloss, **kw):
        return {k: v['status'] for k, v in self.scorer.check_pair(english, gloss, **kw)['checks'].items()}

    def test_word_that_translators_keep_raises_an_alarm(self):
        check = self.scorer.check_pair('The dog sleeps.', 'SLEEP')['checks']['entities']
        self.assertEqual((check['status'], check['confidence'], check['missing']), ('MISSING', 'high', ['DOG']))

    def test_word_that_translators_often_drop_does_not(self):
        self.assertEqual(check_pair('The topic matters.', 'MATTER')['checks']['entities']['status'], 'MISSING')
        check = self.scorer.check_pair('The topic matters.', 'MATTER')['checks']['entities']
        self.assertEqual((check['status'], check['confidence']), ('UNKNOWN', None))

    def test_complete_gloss_has_no_alarm(self):
        self.assertEqual(self.status('The dog sleeps.', 'DOG SLEEP')['entities'], 'MATCH')

    def test_dropped_negation(self):
        self.assertEqual(check_pair('I do not like the dog.', 'IX-1p LIKE DOG')['checks']['negation']['status'], 'UNKNOWN')
        self.assertEqual(self.status('I do not like the dog.', 'IX-1p LIKE DOG')['negation'], 'MISSING')
        self.assertEqual(self.status('I do not like the dog.', 'IX-1p NOT LIKE DOG')['negation'], 'MATCH')

    def test_head_shake_still_counts_as_negation(self):
        self.assertNotIn(self.status('I do not like the dog.', 'IX-1p LIKE DOG', gloss_nmm={'negation': True})['negation'],
                         ('MISSING', 'MISMATCH'))

    def test_numbers_keep_the_rule_answer(self):
        self.assertEqual(self.status('I have three dogs.', 'IX-1p HAVE 5 DOG')['numbers'], 'MISMATCH')

    def test_environment_variable(self):
        with mock.patch.dict(os.environ, {'SIGNIR_SCORER': self.folder.name}):
            self.assertIs(scorer.load(), self.scorer)

    def test_opposites(self):
        self.assertTrue(scorer.opposite('buy', 'sell'))
        self.assertFalse(scorer.opposite('dog', 'dog'))
        self.assertFalse(scorer.opposite('movie', 'film'))


if __name__ == '__main__':
    unittest.main()
