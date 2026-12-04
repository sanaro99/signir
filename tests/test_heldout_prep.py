"""Held-out preparation: generator inputs exclude reserved material; GPU input stays blind."""
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


def load_script():
    spec = importlib.util.spec_from_file_location('heldout_prep', ROOT / 'scripts/heldout_prep.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def write(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(''.join(json.dumps(r) + '\n' for r in rows), encoding='utf-8')


class HeldoutPrepTests(unittest.TestCase):
    def setUp(self):
        self.script = load_script()
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        write(self.root / 'held/pairs.jsonl', [
            {'id': 'h1', 'english': 'Alice buys 3 apples.', 'reference_gloss': 'fs-ALICE BUY 3 APPLE',
             'corpus': 'asllrp', 'doc_id': 'Reserved-Doc_1', 'source_group': 'asllrp:Reserved-Doc_1'},
            {'id': 'h2', 'english': 'Bob is not home.', 'reference_gloss': 'fs-BOB HOME NOT',
             'corpus': 'ncslgr', 'doc_id': 'Story_A', 'source_group': 'ncslgr:Story_A'}])
        (self.root / 'manifest.json').write_text(json.dumps(
            {'reserved_groups': ['asllrp:Reserved-Doc_1', 'ncslgr:Story_A']}), encoding='utf-8')
        write(self.root / 'pool.jsonl', [
            {'text': 'Shot one.', 'gloss': 'ONE', 'source': 'asllrp', 'doc_id': 'Dev-Doc_2', 'sent_idx': 0},
            {'text': 'Shot from reserved.', 'gloss': 'X', 'source': 'asllrp', 'doc_id': 'Reserved-Doc_1', 'sent_idx': 0},
            {'text': 'Alice buys 3 apples!', 'gloss': 'Y', 'source': 'asllrp', 'doc_id': 'Other_3', 'sent_idx': 0}])
        (self.root / 'base.yaml').write_text(
            'name: asllrp_strat_gpt54mini_baseline\ndataset: asllrp\ndata_dir: data/processed/asllrp_strat\n'
            'n_examples: 643\nstatic_shots: 8\nretrieval: {enabled: false}\ncontext: {enabled: false}\n',
            encoding='utf-8')

    def tearDown(self):
        self.tmp.cleanup()

    def test_generation_inputs_drop_reserved_and_heldout_sentences(self):
        r = self.root
        result = self.script.generation_inputs(r / 'held', r / 'manifest.json', r / 'pool.jsonl', r / 'base.yaml',
                                               r / 'data', r / 'gen/config.yaml', config_data_dir='data/processed/heldout_v1')
        self.assertEqual(result['pool_kept'], 1)
        self.assertEqual(result['pool_removed'], {'reserved_group': 1, 'heldout_english': 1})
        pool = self.script.read_jsonl(r / 'data/example_pool.jsonl')
        self.assertEqual([p['text'] for p in pool], ['Shot one.'])
        test = self.script.read_jsonl(r / 'data/test.jsonl')
        self.assertEqual([t['text'] for t in test], ['Alice buys 3 apples.', 'Bob is not home.'])
        config = (r / 'gen/config.yaml').read_text(encoding='utf-8')
        self.assertIn('data_dir: data/processed/heldout_v1', config)
        self.assertIn('n_examples: 2', config)
        self.assertIn('static_shots: 8', config)
        with self.assertRaises(ValueError):
            self.script.generation_inputs(r / 'held', r / 'manifest.json', r / 'pool.jsonl', r / 'base.yaml',
                                          r / 'data', r / 'gen/other.yaml')

    def test_retrieval_configs_are_refused(self):
        r = self.root
        (r / 'rag.yaml').write_text('name: x\ndata_dir: d\nn_examples: 1\nretrieval: {enabled: true, k: 8}\n', encoding='utf-8')
        with self.assertRaises(ValueError):
            self.script.generation_inputs(r / 'held', r / 'manifest.json', r / 'pool.jsonl', r / 'rag.yaml',
                                          r / 'data2', r / 'gen/rag.yaml')

    def test_gpu_input_uses_blind_item_ids_and_loads(self):
        from signir.gpu.storage import load_pairs
        r = self.root
        write(r / 'cand.jsonl', [
            {'item_id': 'aaa', 'pair_id': 'h1', 'system': 'reference', 'gloss': 'fs-ALICE BUY 3 APPLE'},
            {'item_id': 'bbb', 'pair_id': 'h1', 'system': 'gpt54mini', 'gloss': 'fs-ALICE BUY 9 APPLE'},
            {'item_id': 'ccc', 'pair_id': 'h2', 'system': 'gpt54mini', 'gloss': ''}])
        self.assertEqual(self.script.gpu_input(r / 'held', r / 'cand.jsonl', r / 'gpu.jsonl'), {'pairs': 2})
        rows = load_pairs(r / 'gpu.jsonl')
        self.assertEqual([row['id'] for row in rows], ['aaa', 'bbb'])
        self.assertNotIn('system', json.dumps(rows))


if __name__ == '__main__':
    unittest.main()
