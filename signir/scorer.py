"""Scored missing-word check: decides which missing English words deserve an alarm.

``compare.check_pair`` raises an alarm whenever a core English word has no matching sign.
Human translators also leave words out or express them in another way, so many of those
alarms are false. This module scores every missing word with two small logistic models and
raises an alarm only above a fixed cut-off. It also alarms when the English is negative and
the gloss has no sign with a negative meaning. Numbers, roles and added negation keep the
answers of ``compare``.

The two readers stay independent: scoring happens after both records exist.

The weights, word counts and dictionaries are learned from restricted corpora, so they are
not in the repository. They live in a model folder (default ``private/scorer``, or the path
in SIGNIR_SCORER) holding ``model.json``, ``signbank.json`` and ``learned.json``, plus
WordNet under ``nltk_data`` unless NLTK already finds it. ``load()`` returns None when there
is no model folder; a folder that is present but incomplete is an error.
"""
from functools import lru_cache
import json
import math
import os
from pathlib import Path
import re

from . import lexicon, natural
from .compare import ALARMS, check_pair
from .gloss import is_annotated

DEFAULT_PATH = Path(__file__).resolve().parents[1] / 'private' / 'scorer'
TYPES = ('corenoun', 'sidenoun', 'mainverb', 'sideverb', 'light', 'adj', 'adv')
CONTENT_KINDS = ('entity', 'action', 'ambiguous')
STOP = set('''be have do the a an of to in on at for and or but if it i you he she we they that this my your
his her our their not no so as with from by what how why who when where will would can could should must may
might am is are was were'''.split())
BROAD_NOUNS = set('''topic concept issue situation instance area place aspect field point idea problem reason
result process role matter opportunity choice norm experience level range group type kind form part term subject
event activity information condition position purpose'''.split())
NO_NEGATION = 'No manual negation sign'


# --- WordNet relations -------------------------------------------------------------------

def _wordnet():
    from nltk.corpus import wordnet
    return wordnet


@lru_cache(maxsize=None)
def _synsets(word, per_pos):
    wn, out = _wordnet(), []
    for pos in ('n', 'v', 'a', 'r'):
        out += wn.synsets(word.replace('-', '_'), pos)[:per_pos]
    return out


def _antonyms(word, per_pos):
    return {a.name().lower() for s in _synsets(word, per_pos) for lemma in s.lemmas()
            if lemma.name().lower() == word for a in lemma.antonyms()}


@lru_cache(maxsize=None)
def _same_meaning(a, b):
    first, second = _synsets(a, 4), _synsets(b, 4)
    if not first or not second:
        return False
    if any(x.name().lower() == b for s in first for lemma in s.lemmas() for x in lemma.antonyms()):
        return False
    if set(first) & set(second):
        return True
    return any(lemma.name().lower() == a and any(d.synset() in second and d.name().lower() == b
                                                 for d in lemma.derivationally_related_forms())
               for s in first for lemma in s.lemmas())


@lru_cache(maxsize=None)
def opposite(a, b):
    """Antonyms, or two different things under one specific parent (mother/father, buy/sell)."""
    if a == b or _same_meaning(a, b):
        return False
    if b in _antonyms(a, 3):
        return True
    second = set(_synsets(b, 2))
    return any(h.min_depth() >= 4 and len(h.hyponyms()) <= 40 and second & set(h.hyponyms())
               for s in _synsets(a, 2) for h in s.hypernyms())


# --- words and signs ----------------------------------------------------------------------

@lru_cache(maxsize=None)
def pieces(core):
    """English words behind the parts of a sign label: MOTHER+FATHER -> mother, father."""
    out = set()
    for part in re.split(r'[+/]', core):
        if re.fullmatch(r'[A-Z]+', part) and part != 'AGENT' and len(part) > 1:
            out |= natural.lemmas(part)
        if part == 'TELEVISION':
            out.add('tv')
    return frozenset(out)


def shares_beginning(a, b):
    """educate/education: at least five shared letters and 60% of the longer word."""
    n = len(os.path.commonprefix((a, b)))
    return n >= 5 and n >= .6 * max(len(a), len(b))


def _explained(item, text, gloss, noun):
    """True when a short form (#HS for high school) or a related word form covers the item."""
    if noun:
        before = re.findall(r'[A-Za-z]+', text[:item['evidence'][-1]['end']])[-3:]
        initials = {''.join(w[0] for w in before[-k:]).upper() for k in (2, 3) if len(before) >= k}
        if any(s['letters'] in initials for s in gloss['spellings']):
            return True
    if item.get('name'):
        return False
    words = [w for w in item['candidates'] if w.isalpha() and len(w) > 1]
    return any(shares_beginning(w, g) for s in gloss['signs'] for g in pieces(s['core']) for w in words)


def _family(token):
    return natural.word_family(natural.lemmas(token.text) | {token.lemma_.lower()})


def _items(content, doc):
    """(item, type) for every English word that a sign could express."""
    out = [(i, 'corenoun' if i.get('core', True) else 'sidenoun') for i in content['entities']]
    out += [(p, 'light' if p['light'] else 'mainverb' if p.get('main', True) else 'sideverb')
            for p in content['predicates'] if p['dictionary']]
    out += [({'label': t.lemma_.upper(), 'candidates': sorted(_family(t)),
              'evidence': [{'start': t.idx, 'end': t.idx + len(t)}]}, t.pos_.lower())
            for t in doc if t.pos_ in ('ADJ', 'ADV') and t.is_alpha and t.lemma_.lower() not in STOP and not t.is_stop]
    return out


def _joined(candidates, parts):
    """The word is one half of a joined sign label such as RAIN+COAT."""
    for c in candidates:
        for p in parts:
            if ('+' in p and (p.replace('+', '') == c
                              or len(c) > 6 and any(len(s) > 3 and c.startswith(s) for s in p.split('+')))
                    or len(c) > 3 and c in p and c != p):
                return True
    return False


# --- the models ---------------------------------------------------------------------------

def _logit(p):
    p = max(p, 1e-6), max(1 - p, 1e-6)
    return math.log(p[0] / p[1])


def _predict(model, features):
    mean, spread, weights = model
    z = sum(w * (f - m) / s for w, f, m, s in zip(weights, features, mean, spread)) + weights[-1]
    return 1 / (1 + math.exp(-z))


class Scorer:
    def __init__(self, path):
        path = Path(path)
        model = json.loads((path / 'model.json').read_text(encoding='utf-8'))
        self.path, self.version, self.cutoff = path, model['version'], model['cutoff']
        self.stage1, self.stage2 = model['stage1'], model['stage2']
        self.words, self.signs, self.types = model['words'], model['signs'], model['types']
        self.dictionaries = [lexicon.BUILTIN, str(path / 'signbank.json'), str(path / 'learned.json')]
        for name in self.dictionaries[1:]:
            if not Path(name).is_file():
                raise FileNotFoundError(f'Scorer model is incomplete: {name}')
        import nltk
        local = str(path / 'nltk_data')
        if local not in nltk.data.path:
            nltk.data.path.insert(0, local)
        _wordnet().ensure_loaded()
        self.activate()

    def activate(self):
        """Use this model's dictionaries. The scores are only valid with them."""
        lexicon.configure(self.dictionaries)

    def _stage1(self, item, kind, missing, items, unexplained, gloss, content, doc):
        words = [w for w in item['candidates'] if w not in STOP] or item['candidates']
        left_out, seen = self.words.get(min(item['candidates'], key=len), (0, 0))
        base = (self.types[kind][0] + 1) / (self.types[kind][1] + 2)
        pointing = bool(gloss.get('pointing'))
        spare = [pieces(s['core']) | ({s['core'].lower()} if s['name'] else set()) for s in unexplained]
        return [float(kind == t) for t in TYPES] + [
            float(bool(item.get('name'))), float(bool(item.get('abstract'))),
            float(bool(item.get('given')) and pointing), float(bool(gloss.get('classifier'))), float(pointing),
            _logit((left_out + 4 * base) / (seen + 4)), math.log1p(seen),
            float(any(opposite(w, g) for w in words for p in spare for g in p)),
            float(not unexplained), min(len(unexplained), 4) / 4, len(missing) / max(1, len(items)),
            math.log1p(len(missing)), math.log(content.get('sentences', 1)),
            math.log1p(len({t.lemma_.lower() for t in doc if t.is_alpha and not t.is_stop}))]

    def _stage2(self, item, kind, missing, unexplained, text, gloss_text, doc):
        tokens = gloss_text.split()
        cores = [natural.analyze_token(t)['core'] for t in tokens]
        words = set(item['candidates'])
        gesture = ' '.join(re.findall(r'"([^"]*)"', gloss_text)).lower()
        described = {w for p in re.findall(r'[a-z]+', gesture) for w in natural.lemmas(p)}
        parts = [p for c in cores for p in [re.sub(r'[^A-Z+]', '', c).lower()] if p]
        label, start = item['label'].lower(), item['evidence'][0]['start']
        spare = [(s['core'], *self.signs.get(s['core'], (0, 0))) for s in unexplained if s['kind'] in CONTENT_KINDS]
        rates = [(u + 1.5) / (n + 3) for _, u, n in spare]
        known = [r for r, (_, _, n) in zip(rates, spare) if n >= 3]
        pointing = bool(re.search(r'(?:^|\s)(?:\([^)]*\))*(?:IX|POSS|SELF)-(?:3p|loc)', gloss_text))
        place, spare_cores = start / max(1, len(text)), {s[0] for s in spare}
        head = [t for t in doc if t.idx == start]
        return [float(x) for x in (
            bool(words & described),
            _joined(words, parts),
            ("o'clock" in label or label in ('pm', 'am')) and 'TIME' in gloss_text,
            kind.endswith('noun') and not item.get('name') and bool(words & BROAD_NOUNS),
            self.words.get(min(item['candidates'], key=len), (0, 0))[1] <= 2,
            not spare and not gesture and not pointing,
            bool(known) and min(known) <= .25,
            bool(rates) and min(rates) >= .5,
            any(c in spare_cores and abs(i / max(1, len(tokens) - 1) - place) < .18 for i, c in enumerate(cores)),
            any(opposite(w, g) for w in words if w not in STOP for s in spare for g in pieces(s[0])),
            len(missing) >= 2,
            sum(t.is_alpha and (t.lemma_.lower() in words or t.text.lower() in words) for t in doc) >= 2,
            bool(head) and any(c.dep_ == 'prt' for c in head[0].children),
            'CL' in gloss_text and '"' in gloss_text,
            pointing)]

    def scores(self, english, gloss_text, record):
        """[(label, type, score, evidence)] for every English word without a sign."""
        content, gloss = record['english']['content'], record['gloss']
        doc = natural.english_pipeline()(english.replace('`', "'"))
        items = _items(content, doc)
        signed = {c for s in gloss['signs'] for c in s['concepts']}
        missing = [(i, kind) for i, kind in items if not set(i['candidates']) & signed
                   and not _explained(i, english, gloss, 'noun' in kind)]
        known = set().union(*(_family(t) for t in doc if t.is_alpha))
        unexplained = [s for s in gloss['signs'] if s['kind'] in CONTENT_KINDS + ('modifier',) and s['core']
                       and not set(s['concepts']) & known]
        out = []
        for item, kind in missing:
            first = _predict(self.stage1, self._stage1(item, kind, missing, items, unexplained, gloss, content, doc))
            second = self._stage2(item, kind, missing, unexplained, english, gloss_text, doc)
            out.append((item['label'], kind, _predict(self.stage2, [_logit(first)] + second), item['evidence']))
        return out

    def check_pair(self, english, gloss, gloss_nmm=None, notation=None):
        """Same contract as ``compare.check_pair``, with scored entity, action and negation alarms."""
        record = check_pair(english, gloss, gloss_nmm, notation)
        if is_annotated(gloss) or record['english'].get('content') is None:
            return record
        checks, scores = record['checks'], self.scores(english, gloss, record)
        for name, verbs in (('entities', False), ('action', True)):
            mine = [s for s in scores if (s[1] in ('mainverb', 'sideverb', 'light')) is verbs]
            checks[name] = self._decide(checks[name], mine)
        if checks['negation']['reason'].startswith(NO_NEGATION) and record['english']['content'].get('negative_sentence'):
            checks['negation'] = {**checks['negation'], 'status': 'MISSING', 'confidence': 'high',
                                  'reason': 'The English is negative but no gloss sign has a negative meaning'}
        record['scorer'] = self.version
        return record

    def _decide(self, check, scores):
        check = {k: v for k, v in check.items() if k != 'missing'}
        alarms = [s for s in scores if s[2] >= self.cutoff]
        check['scores'] = {label: round(score, 3) for label, _, score, _ in sorted(scores, key=lambda s: s[2])}
        if alarms:
            labels = list(dict.fromkeys(s[0] for s in alarms))
            return {**check, 'status': 'MISSING', 'confidence': 'high', 'missing': labels,
                    'english_evidence': [e for s in alarms for e in s[3]],
                    'reason': 'Not expressed in the gloss: ' + ', '.join(labels)}
        if check['status'] in ALARMS:
            return {**check, 'status': 'UNKNOWN', 'confidence': None,
                    'reason': 'No matching sign, but human translators often leave this out or sign it another way'}
        return check


_LOADED = {}


def load(path=None):
    """The scorer in ``path``, SIGNIR_SCORER or ``private/scorer``; None when there is no model folder."""
    path = Path(path or os.environ.get('SIGNIR_SCORER') or DEFAULT_PATH)
    if not (path / 'model.json').is_file():
        return None
    if path not in _LOADED:
        _LOADED[path] = Scorer(path)
    else:
        _LOADED[path].activate()
    return _LOADED[path]
