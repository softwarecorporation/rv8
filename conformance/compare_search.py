"""Index multilingual city guides and rank search results entirely in JavaScript."""

import json
import math
import time
from collections import Counter
from itertools import permutations


CITIES = ['Montréal', 'Kuala Lumpur', '東京', 'القاهرة', 'Zürich', 'São Paulo', '서울', 'Bogotá']
GUIDES = [
    [('Market', 'Visit the market before noon for fresh fruit.'),
     ('Garden', 'The garden has a quiet path by the river.'),
     ('Library', 'Find a quiet reading room in the library.'),
     ('Museum', 'Museum entry is free on Sunday.'),
     ('Station', 'The station has lockers near the exit.'),
     ('Café', 'Ask the café for a seat by the river.'),
     ('Ferry', 'Take the ferry across the river before sunset.'),
     ('Park', 'The park is open from sunrise to sunset.')],
    [('Marché', 'Le marché propose des fruits frais le matin.'),
     ('Jardin', 'Le jardin longe la rivière.'),
     ('Bibliothèque', 'La bibliothèque offre une salle calme.'),
     ('Musée', 'Le musée est gratuit le dimanche.'),
     ('Gare', 'La gare propose des consignes à la sortie.'),
     ('Café', 'Le café donne sur la rivière.'),
     ('Bateau', 'Le bateau traverse la rivière avant la nuit.'),
     ('Parc', 'Le parc ferme à la tombée de la nuit.')],
    [('السوق', 'في السوق، فواكه طازجة كل صباح.'),
     ('الحديقة', 'في الحديقة ممر هادئ قرب النهر.'),
     ('المكتبة', 'في المكتبة قاعة هادئة للقراءة.'),
     ('المتحف', 'دخول المتحف مجاني يوم الأحد.'),
     ('المحطة', 'في المحطة خزائن قرب المخرج.'),
     ('المقهى', 'يطل المقهى على النهر.'),
     ('العبارة', 'تعبر العبارة النهر قبل الغروب.'),
     ('المنتزه', 'يفتح المنتزه عند الشروق.')],
    [('市場', '市場、朝市、果物、午前中。'),
     ('庭園', '庭園、川沿い、静かな散歩道。'),
     ('図書館', '図書館、読書室、静かな席。'),
     ('博物館', '博物館、日曜日、入場無料。'),
     ('駅', '駅、出口、コインロッカー。'),
     ('カフェ', 'カフェ、川沿い、テラス席。'),
     ('フェリー', 'フェリー、川沿い、日没前。'),
     ('公園', '公園、日の出、日没。')],
]


def fixture():
    # One two-stop itinerary per ordered pair. IDs deliberately differ from insertion order.
    docs = []
    for city in CITIES:
        for guide in GUIDES:
            for (first, intro), (second, detail) in permutations(guide, 2):
                doc_id = (len(docs) * 509) % 65536 + 1
                docs.append([doc_id, f'{city} — {first}', f'{intro}\n{second}: {detail}'])
    labels = list(dict.fromkeys(name for guide in GUIDES for name, _ in guide))
    queries = labels + CITIES
    queries += [f'{CITIES[i % len(CITIES)]} {label}' for i, label in enumerate(labels)]
    queries += ['RIVER, café', 'library QUIET quiet', 'Musée; dimanche', 'GARE\tsortie',
                'النهر، المقهى', '東京、川沿い。カフェ', 'KUALA LUMPUR market', 'São Paulo 図書館',
                'Montréal parc nuit', 'garden museum', 'Jardin bibliothèque', 'السوق المكتبة',
                '駅、公園', 'CAFé', 'CAFÉ', 'cafe\u0301', 'market 博物館', 'observatory']
    return docs, queries


def reference(docs, queries):
    # Direct scan, with a translation table rather than the JS regex and inverted index.
    table = str.maketrans('ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz')
    table.update({ord(c): ' ' for c in '\t\n.,;:—،。、'})

    def words(text):
        return [word for word in text.translate(table).split(' ') if word]

    records = [(doc_id, Counter(words(title)), Counter(words(body))) for doc_id, title, body in docs]
    expected = []
    for query in queries:
        terms = set(words(query))
        hits = []
        for doc_id, title, body in records:
            if all(t in title or t in body for t in terms):
                score = sum(4 * title[t] + body[t] for t in terms)
                hits.append([doc_id, score])
        expected.append(sorted(hits, key=lambda pair: (-pair[1], pair[0])))
    return expected


DOCS, QUERIES = fixture()
EXPECTED = reference(DOCS, QUERIES)
SOURCE = json.dumps(DOCS, ensure_ascii=False, separators=(',', ':'))
SCRIPT = r'''((source, queries) => {
    function words(text) {
        return text.replace(/[A-Z]/g, c => String.fromCharCode(c.charCodeAt(0) + 32))
                   .split(/[ \t\n.,;:—،。、]+/).filter(Boolean);
    }
    const start = performance.now();
    const index = new Map();
    function add(id, text, weight) {
        for (const word of words(text)) {
            if (!index.has(word)) index.set(word, new Map());
            const postings = index.get(word);
            postings.set(id, (postings.get(id) || 0) + weight);
        }
    }
    for (const [id, title, body] of JSON.parse(source)) {
        add(id, title, 4);
        add(id, body, 1);
    }
    const results = queries.map(query => {
        const lists = Array.from(new Set(words(query)), word => index.get(word));
        if (lists.includes(undefined)) return [];
        const hits = [];
        for (const [id, initial] of lists[0]) {
            let score = initial;
            for (let i = 1; i < lists.length; ++i) {
                const weight = lists[i].get(id);
                if (weight === undefined) { score = 0; break; }
                score += weight;
            }
            if (score) hits.push([id, score]);
        }
        return hits.sort((a, b) => b[1] - a[1] || a[0] - b[0]);
    });
    const elapsed = performance.now() - start;
    return JSON.stringify([elapsed, results]);
})(''' + json.dumps(SOURCE, ensure_ascii=False) + ',' + json.dumps(QUERIES, ensure_ascii=False) + ')'


def javascript_search(evaluate):
    start = time.perf_counter()
    raw = evaluate(SCRIPT)
    host_ms = (time.perf_counter() - start) * 1000
    page_ms, results = json.loads(raw)
    if type(page_ms) not in (int, float) or not math.isfinite(page_ms) or page_ms <= 0:
        raise RuntimeError('invalid search timing')
    if type(results) is not list or len(results) != len(EXPECTED):
        raise RuntimeError('wrong number of search results')
    for i, (actual, expected) in enumerate(zip(results, EXPECTED)):
        if actual != expected or any(type(n) is not int for pair in actual for n in pair):
            raise RuntimeError(f'incorrect ranked hits at query {i}: {QUERIES[i]!r}')
    return page_ms, host_ms
