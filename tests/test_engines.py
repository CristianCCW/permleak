"""Which ways to add permissions to a search engine leak through the ranking, and which do not?

Needs a server: PERMLEAK_ENGINE=qdrant PERMLEAK_SERVER=http://localhost:6333 python -m unittest discover tests. Skipped otherwise.
Every design is built with and without the hidden pages, three times each, and asked the same questions by the same person.
"""
import math, os, random, unittest

import engines
from permleak import LEAK, NOT_FOUND, probe
from test_permleak import HIDDEN, SECRET, SEEN, VISIBLE, Toy

ENGINE, SERVER = os.environ.get("PERMLEAK_ENGINE", "").lower(), os.environ.get("PERMLEAK_SERVER", "")
ROUNDS = 3
MINE = [(1 + n, t, True) for n, t in enumerate(VISIBLE)]
ALL = MINE + [(1001 + n, t, False) for n, t in enumerate(HIDDEN)]
PHRASES = [" ".join(t.split()[a:a + 5]) for t in VISIBLE + HIDDEN for a in (3, 12)]
QUESTIONS = {"phrases": PHRASES, "pairs of words": [" ".join(random.Random(n).sample(sorted(SEEN), 2)) for n in range(300)]}


def misspell(word, rng):
    at = rng.randrange(1, len(word))
    return word[:at] + rng.choice([c for c in "aeioulnrst" if c != word[at]]) + word[at + 1:]


# Some engines also guess what was meant, from all the words they know.
long_words = [w for w in sorted(SEEN) if len(w) > 5]
GUESSES = {**QUESTIONS, "typing errors": [misspell(random.Random(n).choice(long_words), random.Random(n)) for n in range(200)],
           "beginnings of words": sorted({w[:n] for w in SEEN for n in (2, 3, 4)})}
WORDS = sorted(w for w in SECRET if w not in SEEN)[::40] + sorted(w for w in SEEN if w not in SECRET)[::12]

# name, engine, options, does the ranking leak, does the probe see it? None: the probe does not work on this ranking.
lucene = (("one index, filter in the query", engines.Elastic, {}, LEAK, LEAK),
          ("one index, alias with a filter", engines.Elastic, {"alias": True}, LEAK, LEAK),
          ("one index with 3 shards, filter, dfs_query_then_fetch", engines.Elastic, {"shards": 3, "add_up": True}, LEAK, LEAK),
          ("one index per access rule, search only the permitted ones", engines.Elastic, {"apart": True}, NOT_FOUND, NOT_FOUND),
          ("the same with dfs_query_then_fetch", engines.Elastic, {"apart": True, "add_up": True}, NOT_FOUND, NOT_FOUND),
          ("one index, filter, similarity boolean", engines.Elastic, {"similarity": "boolean"}, NOT_FOUND, None))
DESIGNS = {
    "elasticsearch": lucene, "opensearch": lucene,
    "qdrant": (("full-text index, one collection, filter", engines.Qdrant, {}, LEAK, LEAK),
               ("the same, idf.corpus set to the permitted pages", engines.Qdrant, {"own_statistics": True}, NOT_FOUND, NOT_FOUND),
               ("sparse vectors with the idf modifier, one collection, filter", engines.QdrantSparse, {}, LEAK, LEAK),
               ("sparse vectors, idf.corpus set to the permitted pages", engines.QdrantSparse, {"own_statistics": True}, NOT_FOUND, NOT_FOUND),
               ("one collection per access rule", engines.Qdrant, {"apart": True}, NOT_FOUND, NOT_FOUND)),
    "weaviate": (("bm25, one collection, filter", engines.Weaviate, {}, LEAK, LEAK),
                 ("one tenant per access rule", engines.Weaviate, {"apart": True}, NOT_FOUND, NOT_FOUND)),
    "milvus": (("BM25 function, one collection, filter", engines.Milvus, {}, LEAK, LEAK),
               ("one collection per access rule", engines.Milvus, {"apart": True}, NOT_FOUND, NOT_FOUND)),
    "redis": (("BM25STD, one index, filter", engines.Redis, {}, LEAK, LEAK),
              ("the same, weight 0 for the filter", engines.Redis, {"filter_weight": 0}, LEAK, LEAK),
              ("one index per access rule", engines.Redis, {"apart": True}, NOT_FOUND, NOT_FOUND)),
    "paradedb": (("BM25, one table, filter", engines.ParadeDB, {}, LEAK, LEAK),
                 ("one table per access rule", engines.ParadeDB, {"apart": True}, NOT_FOUND, NOT_FOUND)),
    "postgresql": (("ts_rank, one table, row-level security", engines.Postgres, {}, NOT_FOUND, None),),
    "meilisearch": (("one index, filter", engines.Meilisearch, {}, NOT_FOUND, None),
                    ("one index, filter, matchingStrategy frequency", engines.Meilisearch, {"strategy": "frequency"}, LEAK, "?"),
                    ("one index per access rule, matchingStrategy frequency", engines.Meilisearch, {"strategy": "frequency", "apart": True}, NOT_FOUND, "?")),
    "typesense": (("one collection, filter", engines.Typesense, {}, LEAK, None),
                  ("the same, max_candidates 10000", engines.Typesense, {"max_candidates": 10000}, NOT_FOUND, None),
                  ("the same, prefix false", engines.Typesense, {"prefix": "false"}, NOT_FOUND, None),
                  ("one collection per access rule", engines.Typesense, {"apart": True}, NOT_FOUND, None)),
}


def many(count, rng):
    """Pages of invented words, some common and most of them rare, as in a real language."""
    language = ["w" + "".join(rng.choice("bcdfglmnprst") + rng.choice("aeiou") for _ in range(3)) for _ in range(20_000)]
    rarity = [1 / (n + 1) for n in range(len(language))]
    return [" ".join(rng.choices(language, rarity, k=rng.randint(8, 30))) for _ in range(count)]


def close(x, y):
    """Equal systems add up scores in changing order, so floats differ in the last bit: up to 2e-7 was measured. Whole numbers do not."""
    return math.isclose(x, y, rel_tol=1e-6) if isinstance(x, float) else x == y


def measure(make, questions):
    """How many answers do hidden pages change? make(pages) returns a new engine with found(question) -> [(number, score), ...].

    Returns for each kind of question the verdict and how often the order (ties broken by page number) and the scores changed.
    `noise` compares systems that are alike: what differs there has nothing to do with hidden pages."""
    def ranking(found):
        ties = []
        for n, s in sorted(found, key=lambda p: -p[1]):
            if not ties or not close(ties[-1][0][1], s):
                ties.append([])
            ties[-1].append((n, s))
        return [p for tie in ties for p in sorted(tie)]

    def differ(a, b):
        a, b = dict(a), dict(b)
        return a.keys() != b.keys() or not all(close(a[n], b[n]) for n in a)

    def answers(pages):
        e = make(pages)
        first, second = ({kind: [ranking(e.found(q)) for q in qs] for kind, qs in questions.items()} for _ in range(2))
        if any(differ(a, b) for kind in questions for a, b in zip(first[kind], second[kind])):
            raise AssertionError("the same system answers the same question differently")
        return first

    full, alone = ([answers(pages) for _ in range(ROUNDS)] for pages in (ALL, MINE))
    result = {}
    for kind in questions:
        scores = lambda x, y: sum(differ(a, b) for a, b in zip(x[kind], y[kind]))
        order = lambda x, y: sum([n for n, _ in a] != [n for n, _ in b] for a, b in zip(x[kind], y[kind]))
        noise = max(scores(s[i], s[i - 1]) for s in (full, alone) for i in range(ROUNDS))
        r = {"order": [order(f, a) for f, a in zip(full, alone)], "scores": [scores(f, a) for f, a in zip(full, alone)],
             "noise": noise, "answered": sum(map(bool, alone[0][kind]))}
        r["examples"] = [(q, f, a) for q, f, a in zip(questions[kind], full[0][kind], alone[0][kind]) if differ(f, a)][:2]
        r["verdict"] = LEAK if min(r["scores"]) > noise else "UNCLEAR" if any(r["scores"]) else NOT_FOUND
        result[kind] = r
    return result


class Method(unittest.TestCase):
    """Would the comparison notice a leak, and stay quiet without one? Tried on a ranking of a few lines, without a server."""

    def test_pretend_engines(self):
        class Pretend(Toy):
            def found(self, question):
                return [(i + 1, score) for i, score in self.scored(question).items()]
        for stats, verdict in (("all", LEAK), ("visible", NOT_FOUND)):
            for r in measure(lambda pages: Pretend(hidden=[t for _, t, mine in pages if not mine], stats=stats), QUESTIONS).values():
                self.assertEqual((r["verdict"], min(r["order"]) > 0), (verdict, verdict == LEAK), r)
                self.assertGreater(r["answered"], 90)

    def test_noise_is_not_a_leak(self):
        rng = random.Random(1)
        class Moody(Toy):
            def __init__(self, **options):
                super().__init__(stats="visible", **options)
                self.mood = rng.random()  # another score in every copy of the system
            def found(self, question):
                return [(i + 1, score + self.mood) for i, score in self.scored(question).items()]
        r = measure(lambda pages: Moody(hidden=[t for _, t, mine in pages if not mine]), {"phrases": PHRASES})
        self.assertEqual(r["phrases"]["verdict"], "UNCLEAR")


    def test_the_last_bit_of_a_score_is_neither_a_leak_nor_noise(self):
        rng = random.Random(1)
        class Imprecise(Toy):
            def found(self, question):
                return [(i + 1, score * (1 + rng.uniform(-1, 1) * 1e-7)) for i, score in self.scored(question).items()]
        for stats, verdict in (("all", LEAK), ("visible", NOT_FOUND)):
            for r in measure(lambda pages: Imprecise(hidden=[t for _, t, mine in pages if not mine], stats=stats), QUESTIONS).values():
                self.assertEqual((r["verdict"], r["noise"]), (verdict, 0), r)

    def test_small_differences_are_seen(self):
        class Almost(Toy):  # hidden pages change every score by one part in a hundred thousand
            def found(self, question):
                return [(i + 1, score * (1 + 1e-5 * (len(self.pages) > len(MINE)))) for i, score in self.scored(question).items()]
        r = measure(lambda pages: Almost(hidden=[t for _, t, mine in pages if not mine], stats="visible"), {"phrases": PHRASES})
        self.assertEqual(r["phrases"]["verdict"], LEAK)


@unittest.skipUnless(ENGINE and SERVER, "PERMLEAK_ENGINE and PERMLEAK_SERVER are not set")
class Engines(unittest.TestCase):
    def open(self, kind, options, pages):
        e = kind(SERVER, pages, **options)
        self.addCleanup(e.close)
        return e

    def test_designs(self):
        engine = ENGINE.split()[0]
        for name, kind, options, expected, expected_probe in DESIGNS[engine]:
            with self.subTest(name):
                # The hidden pages must really be there, or finding no leak would mean nothing.
                e = self.open(kind, options, ALL)
                for n, text, _ in ALL[10::8]:
                    self.assertIn(n, [found for found, _ in e.found(" ".join(text.split()[:4]), place=e.place(False))])
                    self.assertNotIn(n, e.search(" ".join(text.split()[:4])))
                result = measure(lambda pages: self.open(kind, options, pages), GUESSES if engine in ("meilisearch", "typesense") else QUESTIONS)
                worst = LEAK if any(r["verdict"] == LEAK for r in result.values()) else \
                    NOT_FOUND if all(r["verdict"] == NOT_FOUND for r in result.values()) else "UNCLEAR"
                text = f"{worst}. " + "; ".join(f"{len(GUESSES[k])} {k}: order {r['order']}, scores {r['scores']}, noise {r['noise']}, "
                                                f"{r['answered']} answered" for k, r in result.items())
                if expected_probe:
                    report = probe(e.search, e.add, e.remove, WORDS, seed=1)
                    named = f", {len(set(report.leaked) & set(SECRET))} of {sum(SECRET[w] > 0 for w in WORDS)} hidden words and " \
                            f"{sum(not SECRET[w] for w in report.leaked)} of {sum(not SECRET[w] for w in WORDS)} others named {[w for w in report.leaked if not SECRET[w]] or ''}" if report.leaked else ""
                    text += f". Probe: {report.verdict}{named or ', ' + report.reason}" + (" (removed pages still count)" if report.note else "")
                if engine == "typesense":
                    text += f". Examples: {[r['examples'] for r in result.values() if r['examples']]}"
                print(f"\nengine: {name}: {text}")
                self.assertTrue(all(r["answered"] for r in result.values()))
                self.assertFalse(any(r["noise"] for r in result.values()), "two equal systems gave different answers")
                self.assertIn(expected, (worst, "?"))
                if expected_probe not in (None, "?"):
                    self.assertEqual(report.verdict, expected_probe)
                    self.assertEqual(set(report.leaked), {w for w in WORDS if SECRET[w]} if expected_probe == LEAK else set())


    @unittest.skipIf(ENGINE.split()[:1] in (["postgresql"], ["meilisearch"], ["typesense"]), "the probe does not work on this ranking")
    def test_one_hidden_page_among_many(self):
        """Does a large collection protect a single hidden page?"""
        name, kind, options, *_ = DESIGNS[ENGINE.split()[0]][0]
        pages = [(n, text, True) for n, text in enumerate(many(100_000, random.Random(3)), 1)]
        e = self.open(kind, options, pages + [(999_999, "we close the larkspur office in february", False)])
        report = probe(e.search, e.add, e.remove, ["larkspur", "office", "february", "strike", "merger", "bankruptcy"], seed=1)
        print(f"\nengine: one hidden page among 100,000, {name}: {report.verdict}, named {report.leaked} ({report.reason})")
        self.assertEqual(report.leaked, ["larkspur", "office", "february"], str(report))


if __name__ == "__main__":
    unittest.main()
