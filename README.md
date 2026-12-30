# permleak

**Your search hides a document. Does the order of the results still tell people what is in it?**

On seven of ten search engines, yes, if all documents share one index and permissions are a filter in the query. A person who can search and add pages, and who sees nothing but the order of results, named all 20 tested words from hidden documents and none of 13 others.

[Try the attack in your browser](https://cristianccw.github.io/VaultSearch/) · [All results and fixes](RESULTS.md) · [Test your own search](#test-your-own-search)

| Engine | One index, filter in the query | What stopped it in the test |
| --- | --- | --- |
| Elasticsearch 8.15, 9.6 | **leaks** | one index per access rule |
| OpenSearch 2.17, 3.10 | **leaks** | one index per access rule |
| Qdrant 1.21 | **leaks** | the setting `params.idf.corpus`, or one collection per access rule |
| Weaviate 1.41 | **leaks** | one tenant per access rule |
| Milvus 2.6 | **leaks** | one collection per access rule |
| Redis 8.12 | **leaks** | one index per access rule |
| ParadeDB 0.28 | **leaks** | one table per access rule |
| Typesense 30.2 | leaks a little, in searches for the beginning of a word | a higher `max_candidates`, or `prefix=false` |
| Meilisearch 1.60 | no leak found; **leaks** with `matchingStrategy: frequency` | the default strategy |
| PostgreSQL 18 `ts_rank` | no leak found, with row-level security | nothing to fix |

Every line was measured on a real server, with and without the hidden documents. [The runs are public.](https://github.com/CristianCCW/permleak/actions/workflows/engines.yml)

## How it works

BM25, the usual ranking, gives rare words more weight. How rare a word is, it counts over the whole index.

1. Add some pages with the word `larkspur`, and equally many with a made-up word.
2. Search for both words.
3. If every page with the made-up word comes before every page with `larkspur`, then `larkspur` is on more pages than you can see. A document you may not open contains it.

This is how BM25 works, not a bug in one product. A filter decides which documents come back. The statistics still cover all of them, and [Qdrant](https://qdrant.tech/documentation/manage-data/multitenancy/), [Elastic](https://www.elastic.co/docs/deploy-manage/security/limitations) and [ParadeDB](https://www.paradedb.com/docs/reference/full-text/score) say so in their documentation. Hiding the scores is not enough, because the order is enough. A large collection does not help either: one hidden document among 100,000 gave its words away on all seven engines.

It matters where people with few rights search next to things they must not know: an intranet, a support portal, several customers in one index, an AI assistant that retrieves company documents. If everybody may read everything, there is nothing to leak.

## Install

```sh
pip install git+https://github.com/CristianCCW/permleak
permleak
```

Without arguments it shows a demonstration that needs no server. Or copy [permleak.py](permleak.py): one file, Python 3.9 or newer, no dependencies.

## Test your own search

Use a **test system that you are allowed to test**. The probe adds some hundred pages and removes them again.

Write `adapter.py` with three functions that act as a person with few rights:

```python
def search(query): ...   # ids of the results this person sees, best first, 40 if possible; words are alternatives (OR)
def add(text): ...       # adds a page this person can see, waits until it is searchable, returns its id
def remove(id): ...      # deletes that page
```

[engines.py](engines.py) has working code for all ten engines to copy from. Put words from hidden documents, and some that are nowhere, in `words.txt`. Then:

```sh
permleak adapter.py words.txt      # exit code 0: no leak found, 1: leak, 2: inconclusive
```

### Hybrid or vector search

The probe usually says INCONCLUSIVE there, because embeddings move its pages too. Use `compare`, which works with any ranking. It needs a second copy of the test system without the hidden documents:

```python
from permleak import compare
print(compare(search_full, search_without_hidden, queries))
```

Both search as the same person. Every difference is an influence of hidden documents.

## What an answer means

- **LEAK**: the made-up word was above the real one on every planted page, and control words showed no such difference.
- **NO LEAK FOUND**: for these words and this channel only. Response time, result counts, suggestions and error messages are not covered.
- **INCONCLUSIVE**: the test could not work here. This is not a pass.

## Limits

- The table comes from 49 invented documents, 39 of them hidden, on single servers.
- The application sets the filter. The access control that these products bring themselves was not tested, except row-level security in PostgreSQL.
- Engines that count words per shard can hide a leak or make the probe inconclusive.
- Versions and settings differ, so test your own system. [Reports with an adapter are very welcome.](https://github.com/CristianCCW/permleak/issues/new/choose) If a product's own access control leaks and its documentation does not say so, please tell the vendor first.

## Credit

The weakness was described by [Büttcher and Clarke in 2005](https://www.usenix.org/conference/fast-05/security-model-full-text-file-system-search-multi-user-environments) and shown on Elasticsearch and hosted services by [Wang and others in 2017](https://stressattack.github.io). This is an independent, small implementation for testing your own systems. It grew out of [VaultSearch](https://github.com/CristianCCW/VaultSearch), a document search that counts only what the reader may open. Built with AI assistance. MIT License.
