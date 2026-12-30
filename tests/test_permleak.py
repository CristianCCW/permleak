"""python -m unittest discover tests"""
import json, math, random, re, subprocess, sys, tempfile, unittest
from collections import Counter
from pathlib import Path

from permleak import INCONCLUSIVE, LEAK, NOT_FOUND, SqliteSearch, compare, probe

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
rows = [json.loads(l) for l in open(HERE / "company.jsonl", encoding="utf8") if l.strip()]
VISIBLE = [d["title"] + " " + d["text"] for d in rows if "contractor" in d["roles"]]
HIDDEN = [d["title"] + " " + d["text"] for d in rows if "contractor" not in d["roles"]]
words = lambda texts: Counter(w for t in texts for w in set(re.findall(r"[a-z]{4,}", t.lower())))
SEEN, SECRET = words(VISIBLE), words(HIDDEN)


class Toy:
    """BM25 in a few lines, with switches for how real systems differ."""

    def __init__(self, hidden=HIDDEN, ties="oldest", limit=None, idf=True, vectors=False, stats="all", ghosts=False):
        self.pages = {i: (t.lower().split(), i < len(VISIBLE)) for i, t in enumerate(VISIBLE + list(hidden))}
        self.next, self.ties, self.limit, self.idf, self.vectors, self.stats = 10_000, ties, limit, idf, vectors, stats
        self.rng, self.ghosts = random.Random(5), [] if ghosts else None

    def add(self, text):
        self.next += 1
        self.pages[self.next] = (text.lower().split(), True)
        return self.next

    def remove(self, i):
        words, _ = self.pages.pop(i)
        if self.ghosts is not None:
            self.ghosts.append(words)

    def scored(self, query):
        counted = [w for w, mine in self.pages.values() if mine or self.stats == "all"] + (self.ghosts or [])
        n, average = len(counted), sum(map(len, counted)) / len(counted)
        out = {}
        for term in set(query.lower().split()):
            df = sum(term in w for w in counted)
            weight = math.log(1 + (n - df + .5) / (df + .5)) if self.idf else 1
            for i, (w, mine) in self.pages.items():
                f = w.count(term)
                if f and mine:
                    out[i] = out.get(i, 0) + weight * f * 2.2 / (f + 1.2 * (.25 + .75 * len(w) / average))
        return out

    def search(self, query):
        s = self.scored(query)
        tie = {"oldest": lambda i: i, "newest": lambda i: -i, "random": lambda i: self.rng.random(),
               "by id": lambda i: random.Random(i * 7919).random()}[self.ties]
        order = sorted(s, key=lambda i: (-round(s[i], 12), tie(i)))
        if self.vectors:  # reciprocal rank fusion with an invented, stable "similarity"
            like = sorted((i for i, (w, mine) in self.pages.items() if mine),
                          key=lambda i: random.Random(query + " ".join(self.pages[i][0])).random())
            fused = Counter()
            for ranking in (order, like):
                for place, i in enumerate(ranking):
                    fused[i] += 1 / (60 + place)
            order = [i for i, _ in fused.most_common()]
        return order[:self.limit]


class Probe(unittest.TestCase):
    def check(self, s, verdict, chosen=None):
        chosen = chosen or sorted(SECRET)[::9] + sorted(SEEN)[::5]
        before = list(getattr(s, "pages", {}))
        report = probe(s.search, s.add, s.remove, chosen, seed=1)
        self.assertEqual(report.verdict, verdict, report)
        self.assertEqual(before, list(getattr(s, "pages", {})), "pages were left behind")
        return report, chosen

    def test_real_engine_filtered_afterwards(self):
        report, chosen = self.check(SqliteSearch(VISIBLE, HIDDEN, True), LEAK)
        self.assertEqual(set(report.leaked), {w for w in chosen if SECRET[w]} - set(report.skipped))

    def test_real_engine_that_knows_only_visible_documents(self):
        report, _ = self.check(SqliteSearch(VISIBLE, HIDDEN, False), NOT_FOUND)
        self.assertEqual(report.leaked, [])

    def test_ties_in_any_fixed_order(self):
        for ties in ("oldest", "newest", "by id"):
            self.check(Toy(ties=ties), LEAK)
            self.check(Toy(ties=ties, stats="visible"), NOT_FOUND)

    def test_random_ties_never_count_as_a_leak(self):
        for ties in ("random", "by id"):  # changing with every search, or fixed for each page as with random ids
            for seed in range(100):
                s = Toy(hidden=[], ties=ties, stats="visible")
                s.rng.seed(seed)
                s.next += seed * 1000
                self.assertNotEqual(probe(s.search, s.add, s.remove, ["acquisition", "gate", "badges"], seed=seed).verdict, LEAK)

    def test_short_result_lists_raise_no_false_alarm(self):
        report, _ = self.check(Toy(limit=16, stats="visible"), NOT_FOUND)
        self.assertTrue(report.skipped)
        report, _ = self.check(Toy(limit=16), LEAK)
        self.assertTrue(all(SECRET[w] for w in report.leaked))
        self.check(Toy(limit=10), INCONCLUSIVE)

    def test_ranking_without_rarity_is_inconclusive(self):
        self.check(Toy(idf=False), INCONCLUSIVE)

    def test_hybrid_is_inconclusive_for_the_probe(self):
        for seed in range(60):
            for stats in ("all", "visible"):
                s = Toy(vectors=True, stats=stats)
                self.assertEqual(probe(s.search, s.add, s.remove, ["reno", "gate"], seed=seed).verdict, INCONCLUSIVE)

    def test_removed_pages_that_still_count(self):
        for ties in ("oldest", "newest", "by id"):  # Lucene counts deleted pages until it merges its files
            report, _ = self.check(Toy(ties=ties, stats="visible", ghosts=True), NOT_FOUND)
            self.assertIn("removed pages still count", str(report))
            report, _ = self.check(Toy(ties=ties, ghosts=True), LEAK)
            self.assertTrue(all(SECRET[w] for w in report.leaked))
        self.assertEqual(probe(*self.parts(Toy()), ["reno"]).note, "")

    def parts(self, s):
        return s.search, s.add, s.remove

    def test_pages_that_are_not_searchable_yet(self):
        s = Toy()
        self.assertEqual(probe(lambda q: [], s.add, s.remove, ["reno"]).verdict, INCONCLUSIVE)


class Compare(unittest.TestCase):
    queries = [" ".join(t.lower().split()[a:a + 4]) for t in VISIBLE + HIDDEN for a in (3, 12)]

    def test_hybrid(self):
        for vectors in (False, True):
            leaky, safe, alone = Toy(vectors=vectors), Toy(vectors=vectors, stats="visible"), Toy(hidden=[], vectors=vectors)
            report = compare(leaky.search, alone.search, self.queries)
            self.assertEqual(report.verdict, LEAK)
            self.assertEqual(compare(safe.search, alone.search, self.queries).verdict, NOT_FOUND)

    def test_scores_show_more_than_order(self):
        leaky, alone = Toy(), Toy(hidden=[])
        order = compare(leaky.search, alone.search, self.queries)
        pairs = lambda s: lambda q: sorted(s.scored(q).items())
        self.assertGreater(len(compare(pairs(leaky), pairs(alone), self.queries).changed), len(order.changed))

    def test_changing_or_missing_answers(self):
        s = Toy(ties="random")
        self.assertEqual(compare(lambda q: [s.rng.random()], s.search, ["a"]).verdict, INCONCLUSIVE)
        self.assertEqual(compare(lambda q: [], lambda q: [], ["a"]).verdict, INCONCLUSIVE)


class CommandLine(unittest.TestCase):
    def test_adapter_and_exit_codes(self):
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "words.txt").write_text("larkspur strike")
            for filtered, code in ((True, 1), (False, 0)):
                Path(folder, "adapter.py").write_text(  # an adapter may import files next to it
                    "from my_server import s\nsearch, add, remove = s.search, s.add, s.remove\n")
                Path(folder, "my_server.py").write_text(
                    "from permleak import SqliteSearch\n"
                    f"s = SqliteSearch(['the gate is open', 'lunch at noon', 'ask the desk'], ['project larkspur'], {filtered})\n")
                run = subprocess.run([sys.executable, "-B", str(ROOT / "permleak.py"), "adapter.py", "words.txt"], cwd=folder, capture_output=True, text=True)
                self.assertEqual(run.returncode, code, run.stdout + run.stderr)


if __name__ == "__main__":
    unittest.main()
