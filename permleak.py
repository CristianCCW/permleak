"""permleak: does your search tell people what is in documents they may not open?

    python permleak.py                          a demonstration on SQLite, which comes with Python
    python permleak.py adapter.py words.txt     your own search, on a test system

One file, Python 3.9 or newer, nothing to install. MIT License.
"""
import importlib.util
import random
import sqlite3
import sys
from pathlib import Path

LEAK, NOT_FOUND, INCONCLUSIVE = "LEAK", "NO LEAK FOUND", "INCONCLUSIVE"
FILLER = "wkpttrqz"
BATCH = 12  # pages per word; twelve and twelve equal pages come out neatly separated once in 2.7 million random orders
MOST = 40  # results looked at; words that need more pages are skipped


class Report:
    def __init__(self, verdict, reason, leaked=(), clean=(), skipped=(), note=""):
        self.verdict, self.reason, self.note = verdict, reason, note
        self.leaked, self.clean, self.skipped = list(leaked), list(clean), list(skipped)

    def __str__(self):
        text = f"{self.verdict}: {self.reason}"
        if self.leaked:
            text += "\n  words found in documents out of sight: " + ", ".join(self.leaked)
        if self.skipped:
            text += f"\n  {len(self.skipped)} words skipped, on too many pages the reader can see"
        if self.note:
            text += "\n  note: " + self.note
        return text


def _made_up(rng):
    return "".join(rng.choice("bcdfghjkmnpqrtvwz") for _ in range(10)) + "x"


def probe(search, add, remove, words, seed=None):
    """The view of an attacker: a person with few rights who can search and add pages.

    search(query) -> ids of the results that this person sees, best first
    add(text)     -> id of a new page that this person can see, searchable when add returns
    remove(id)    -> deletes such a page

    For each word it adds twelve pages with the word and, for comparison, equally long pages with a made-up word, as many as
    make both words equally common among the pages in sight. Equal pages tie, so they come out mixed. If instead every page
    with the made-up word is above every page with the real one, the ranking counts pages out of sight that hold the real word.
    """
    rng = random.Random(seed)

    def fill(word, other, others):
        """Adds BATCH pages with `word` and `others` pages with `other`, taking turns, so that age does not separate them."""
        ids = {word: [], other: []}
        try:
            for i in range(max(BATCH, others)):
                if i < BATCH:
                    ids[word].append(add(f"{word} {FILLER}"))
                if i < others:
                    ids[other].append(add(f"{other} {FILLER}"))
        except BaseException:
            clear(ids)
            raise
        return ids

    def clear(ids):
        for pages in ids.values():
            for i in pages:
                remove(i)

    def rarer_wins(word, seen, extra=0):
        """Is a made-up word, on as many visible pages as `word`, above it without exception?"""
        other = _made_up(rng)
        ids = fill(word, other, seen + BATCH - extra)
        try:
            place = {i: n for n, i in enumerate(search(f"{word} {other}"))}
        finally:
            clear(ids)
        return all(i in place for i in ids[other]) and \
            max(place[i] for i in ids[other]) < min(place.get(i, len(place)) for i in ids[word])

    # How many results does a search return at most? A cut-off list would make common words look rare.
    word = _made_up(rng)
    ids = fill(word, FILLER + "x", MOST + 1 - BATCH)
    try:
        answers = [list(search(FILLER)) for _ in range(5)]
    finally:
        clear(ids)
    most = len(answers[0])
    if not most:
        return Report(INCONCLUSIVE, "pages that were just added are not found. Does add() wait until they are searchable?")
    if most < BATCH + 1:
        return Report(INCONCLUSIVE, f"the search returns only {most} results. The probe needs more than {BATCH}, better {MOST}.")
    if any(a != answers[0] for a in answers):
        return Report(INCONCLUSIVE, "the same search gives results in changing order. Fix the order of ties on the test system.")

    # Would the ranking show one single hidden page, every time? And do two equally common words never differ?
    if not all(rarer_wins(_made_up(rng), 0, extra=1) for _ in range(12)):
        return Report(INCONCLUSIVE, "this ranking does not reliably put rarer words first, so the probe could miss a leak. "
                                    "Use compare() instead.")
    false_alarms = sum(rarer_wins(_made_up(rng), 0) for _ in range(12))
    if false_alarms:
        return Report(INCONCLUSIVE, f"words that exist nowhere raised {false_alarms} of 12 alarms, so something else moves the "
                                    "results, for example embeddings or shards. Use compare() instead.")

    # A word that was on removed pages: does it still count? This run is not affected, because it uses each word once.
    again = _made_up(rng)
    rarer_wins(again, 0)
    note = "removed pages still count in this ranking for a while, so do not repeat a word on the same index. " \
           "A new run needs a new index." if rarer_wins(again, 0) else ""

    leaked, clean, skipped = [], [], []
    for word in dict.fromkeys(words):
        seen = len(list(search(word)))
        if seen + BATCH > min(most, MOST):
            skipped.append(word)
        elif rarer_wins(word, seen):
            leaked.append(word)
        else:
            clean.append(word)
    if leaked:
        return Report(LEAK, f"{len(leaked)} of {len(leaked) + len(clean)} words", leaked, clean, skipped, note)
    if not clean:
        return Report(INCONCLUSIVE, "no word could be tested", skipped=skipped, note=note)
    return Report(NOT_FOUND, f"{len(clean)} words tested. Other channels, such as response time, were not.", (), clean, skipped, note)


def compare(with_hidden, without_hidden, queries):
    """The view of the owner, for any ranking, also hybrid and vector search.

    Both arguments are search(query) -> list of results as the same person with few rights sees them. The first runs on the
    full test system, the second on a copy without the documents this person may not open. Return ids to compare the order, or
    (id, score) pairs to compare the scores too. Every difference is an influence of hidden documents.
    """
    queries = list(queries)
    if not queries:
        return Report(INCONCLUSIVE, "no queries")
    # A system that answers the same question differently twice cannot be compared this way.
    unstable = [q for q in queries if list(without_hidden(q)) != list(without_hidden(q)) or list(with_hidden(q)) != list(with_hidden(q))]
    if unstable:
        return Report(INCONCLUSIVE, f"{len(unstable)} of {len(queries)} queries give changing answers on the same system")
    if not any(list(without_hidden(q)) for q in queries):
        return Report(INCONCLUSIVE, "no query has a result")
    changed = [q for q in queries if list(with_hidden(q)) != list(without_hidden(q))]
    same = [q for q in queries if q not in changed]
    if changed:
        r = Report(LEAK, f"hidden documents change {len(changed)} of {len(queries)} answers", clean=same)
        r.changed = changed
        return r
    return Report(NOT_FOUND, f"{len(queries)} answers are the same with and without the hidden documents", clean=same)


class SqliteSearch:
    """A small search for the demonstration. `filtered` is the usual mistake: rank everything, then remove."""

    def __init__(self, visible, hidden, filtered):
        self.db = sqlite3.connect(":memory:")
        self.db.execute("CREATE VIRTUAL TABLE docs USING fts5(body, mine UNINDEXED)")
        self.db.executemany("INSERT INTO docs VALUES (?, 1)", [(t,) for t in visible])
        if filtered:
            self.db.executemany("INSERT INTO docs VALUES (?, 0)", [(t,) for t in hidden])

    def search(self, query):
        match = " OR ".join('"' + w.replace('"', "") + '"' for w in query.split())
        return [r[0] for r in self.db.execute("SELECT rowid FROM docs WHERE docs MATCH ? AND mine = 1 ORDER BY rank, rowid", (match,))]

    def add(self, text):
        return self.db.execute("INSERT INTO docs VALUES (?, 1)", (text,)).lastrowid

    def remove(self, i):
        self.db.execute("DELETE FROM docs WHERE rowid = ?", (i,))


def demo():
    visible = ["The canteen opens at eight and closes at three.", "Visitors sign the register at the east gate.",
               "Ask the service desk for a new laptop.", "The parking garage is closed on Sunday."]
    hidden = ["Project Larkspur closes the Reno office and removes 140 positions in February.",
              "We intend to buy Brightwater. Keep the acquisition confidential."]
    words = ["larkspur", "reno", "acquisition", "brightwater", "bankruptcy", "strike"]
    print("Invented company. The reader can open 4 documents, 2 are hidden.\nWords tried:", ", ".join(words))
    for filtered, name in ((True, "Rank everything, then remove what is forbidden"), (False, "Rank only what the reader may open")):
        s = SqliteSearch(visible, hidden, filtered)
        print(f"\n{name}\n{probe(s.search, s.add, s.remove, words)}")


def main(args):
    if not args:
        demo()
        return 0
    if len(args) != 2:
        print(__doc__)
        return 2
    sys.path.insert(0, str(Path(args[0]).resolve().parent))  # so that the adapter can import files next to it
    spec = importlib.util.spec_from_file_location("adapter", args[0])
    adapter = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(adapter)
    words = Path(args[1]).read_text(encoding="utf8").split()
    report = probe(adapter.search, adapter.add, adapter.remove, words)
    print(report)
    return {NOT_FOUND: 0, LEAK: 1, INCONCLUSIVE: 2}[report.verdict]


def cli():
    sys.exit(main(sys.argv[1:]))


if __name__ == "__main__":
    cli()
