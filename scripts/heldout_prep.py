"""Prepare the sealed held-out set (heldout-v1) for machine glosses and a GPU run.

Two steps, both pure file conversion (no model calls, no labels, no scoring):

generation-inputs
    Write a data folder and config for the sign_language_gen generator so it glosses the
    held-out English sentences. Its example pool is copied with every row from a reserved
    held-out group, or with the same English as a held-out sentence, removed, so the
    generator's few-shot examples and vocabulary never include held-out material.

        python scripts/heldout_prep.py generation-inputs \
            --heldout private/heldout-v1 --manifest reports/heldout-v1/manifest.json \
            --pool ../sign_language_gen/data/processed/asllrp_strat/example_pool.jsonl \
            --base-config ../sign_language_gen/configs/asllrp_strat_gpt54mini_baseline.yaml \
            --data-out ../sign_language_gen/data/processed/heldout_v1 \
            --config-out private/heldout-v1/generation/heldout_v1_gpt54mini_baseline.yaml \
            --config-data-dir data/processed/heldout_v1

gpu-input
    Turn the candidates file (reference glosses plus machine glosses from
    `python -m signir heldout add-candidates`) into the input format of
    experiments/dgx-spark/run.sh. Pair IDs are the blind item IDs, so the system that
    wrote each gloss is not visible in the model input.

        python scripts/heldout_prep.py gpu-input --heldout private/heldout-v1 \
            --candidates private/heldout-v1/candidates-gpt54mini.jsonl \
            --out private/heldout-v1/gpu-input.jsonl
"""
import argparse
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from signir.heldout import group_key, norm, reserved_groups  # noqa: E402


def read_jsonl(path):
    return [json.loads(line) for line in Path(path).read_text(encoding='utf-8').splitlines() if line.strip()]


def write_jsonl(path, rows):
    path = Path(path)
    if path.exists():
        raise ValueError(f'Output already exists: {path}')
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('w', encoding='utf-8', newline='\n') as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False) + '\n')


def generation_inputs(heldout, manifest, pool, base_config, data_out, config_out,
                      name='heldout_v1_gpt54mini_baseline', config_data_dir=None):
    heldout, data_out, config_out = Path(heldout), Path(data_out), Path(config_out)
    if data_out.exists() and any(data_out.iterdir()):
        raise ValueError(f'Data folder must be new or empty: {data_out}')
    if config_out.exists():
        raise ValueError(f'Config already exists: {config_out}')
    reserved = reserved_groups(manifest)
    if not reserved:
        raise ValueError('Manifest lists no reserved groups')
    pairs = read_jsonl(heldout / 'pairs.jsonl')
    held_english = {norm(p['english']) for p in pairs}
    kept, removed = [], {'reserved_group': 0, 'heldout_english': 0}
    for row in read_jsonl(pool):
        if group_key(row.get('source'), row.get('doc_id') or '') in reserved:
            removed['reserved_group'] += 1
        elif norm(row['text']) in held_english:
            removed['heldout_english'] += 1
        else:
            kept.append(row)
    # The generator reads text/gloss/source/doc_id. The reference gloss is only used for its
    # own scoring and error tags; prompts show the pool examples' glosses, never this one.
    test = [{'text': p['english'], 'gloss': p['reference_gloss'], 'source': p['corpus'],
             'doc_id': p['doc_id'], 'sent_idx': None} for p in pairs]
    write_jsonl(data_out / 'example_pool.jsonl', kept)
    write_jsonl(data_out / 'test.jsonl', test)
    lines, seen = [], set()
    for line in Path(base_config).read_text(encoding='utf-8').splitlines():
        key = re.match(r'^(name|data_dir|n_examples):', line)
        if key:
            seen.add(key.group(1))
            line = {'name': f'name: {name}', 'n_examples': f'n_examples: {len(test)}',
                    'data_dir': f'data_dir: {config_data_dir or data_out.as_posix()}'}[key.group(1)]
        lines.append(line)
    if seen != {'name', 'data_dir', 'n_examples'}:
        raise ValueError('Base config must set name, data_dir and n_examples on their own lines')
    if any(re.match(r'^\s*(retrieval|context):.*enabled:\s*true', line) for line in lines):
        raise ValueError('Use a base config with retrieval and context off (static shots only)')
    header = ['# Held-out heldout-v1 machine glosses. Written by signir scripts/heldout_prep.py from',
              f'# {Path(base_config).name}; only name, data_dir and n_examples differ.',
              f'# Example pool: {len(kept)} rows kept, {removed["reserved_group"]} from reserved groups and',
              f'# {removed["heldout_english"]} with held-out English removed.']
    config_out.parent.mkdir(parents=True, exist_ok=True)
    config_out.write_text('\n'.join(header + lines) + '\n', encoding='utf-8')
    return {'test': len(test), 'pool_kept': len(kept), 'pool_removed': removed}


def gpu_input(heldout, candidates, out):
    pairs = {p['id']: p for p in read_jsonl(Path(heldout) / 'pairs.jsonl')}
    rows = []
    for c in read_jsonl(candidates):
        p = pairs[c['pair_id']]
        if not isinstance(c.get('gloss'), str) or not c['gloss'].strip():
            continue
        rows.append({'id': c['item_id'], 'english': p['english'], 'gloss': c['gloss'],
                     'source_group': p['source_group'], 'split': 'test'})
    if len({r['id'] for r in rows}) != len(rows):
        raise ValueError('Candidate item IDs must be unique')
    write_jsonl(out, rows)
    return {'pairs': len(rows)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    sub = parser.add_subparsers(dest='command', required=True)
    g = sub.add_parser('generation-inputs')
    for name in ('heldout', 'manifest', 'pool', 'base-config', 'data-out', 'config-out'):
        g.add_argument('--' + name, required=True, type=Path)
    g.add_argument('--config-data-dir', help='data_dir as the generator should see it, relative to '
                   'the sign_language_gen folder (default: --data-out)')
    u = sub.add_parser('gpu-input')
    for name in ('heldout', 'candidates', 'out'):
        u.add_argument('--' + name, required=True, type=Path)
    args = parser.parse_args(argv)
    if args.command == 'generation-inputs':
        result = generation_inputs(args.heldout, args.manifest, args.pool, args.base_config,
                                   args.data_out, args.config_out, config_data_dir=args.config_data_dir)
    else:
        result = gpu_input(args.heldout, args.candidates, args.out)
    print(json.dumps(result))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
