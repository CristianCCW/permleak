# Which search engines leak through the ranking, and what stops it

Every design was built with and without the documents that a person may not open. The same person asked both systems the same questions. The numbers say how many answers came in another order. Without any influence of hidden documents, every number is 0.

**Probe** says how many of 20 words from hidden documents [permleak](README.md) named, seeing nothing but the order of results. It named none of 13 other words, except where noted. A dash means that the probe does not work on this ranking.

[Test](tests/test_engines.py) · [Runs on GitHub](https://github.com/CristianCCW/permleak/actions/workflows/engines.yml) · [Adapters](engines.py)

## What to do

1. **Do people with few rights search next to documents they must not know about?** If not, there is nothing to fix.
2. **Qdrant**: set `params.idf.corpus` to the permission filter. One collection is enough.
3. **Elasticsearch, OpenSearch**: one index per access rule. One search can name several indexes.
4. **Weaviate, Milvus, Redis, ParadeDB**: one tenant, collection, index or table per access rule. A person with several rules needs several searches here, and their scores cannot be compared directly.
5. **Do not rely on hiding the scores.** The order is enough.

Many small indexes are a burden of their own, so this suits a limited number of access rules.

## Elasticsearch and OpenSearch

Elasticsearch 8.15.0 and 9.6.0 and OpenSearch 2.17.0 and 3.10.1 gave exactly the same numbers.

| Design | 98 phrases | 300 pairs of words | Probe | Result |
| --- | ---: | ---: | ---: | --- |
| One index, filter in the query | 25 | 69 | 20 of 20 | **leaks** |
| One index, alias with a filter | 25 | 69 | 20 of 20 | **leaks** |
| One index with 3 shards, filter, `dfs_query_then_fetch` | 25 | 69 | 20 of 20 | **leaks** |
| One index per access rule, search names only the permitted ones | 0 | 0 | 0 of 20 | no leak found |
| The same with `dfs_query_then_fetch` | 0 | 0 | 0 of 20 | no leak found |
| One index, filter, `"similarity": "boolean"` | 0 | 0 | – | no leak found |

The permitted documents were in two indexes, the hidden ones in a third. `dfs_query_then_fetch` adds up the statistics of the indexes that the search names, and only of those:

```
POST /sales,everyone/_search?search_type=dfs_query_then_fetch
```

`boolean` works because it has no statistics. It also gives up what makes BM25 good: rare words no longer count more. How much worse the results get was not measured.

## Qdrant 1.21.0

| Design | 98 phrases | 300 pairs of words | Probe | Result |
| --- | ---: | ---: | ---: | --- |
| Full-text index, one collection, filter | 25 | 72 | 20 of 20 | **leaks** |
| The same, `params.idf.corpus` set to the permission filter | 0 | 0 | 0 of 20 | no leak found |
| Sparse vectors with `"modifier": "idf"`, one collection, filter | 26 | 72 | 20 of 20 | **leaks** |
| The same, `params.idf.corpus` set to the permission filter | 0 | 0 | 0 of 20 | no leak found |
| One collection per access rule | 0 | 0 | 0 of 20 | no leak found |

The setting exists since 1.19. It needs the same filter a second time:

```
POST /collections/pages/points/query
{
  "query": { "text": "budget reno" }, "using": "body",
  "filter": { "must": [{ "key": "mine", "match": { "value": true } }] },
  "params": { "idf": { "corpus": { "must": [{ "key": "mine", "match": { "value": true } }] } } }
}
```

## Weaviate 1.41.3

| Design | 98 phrases | 300 pairs of words | Probe | Result |
| --- | ---: | ---: | ---: | --- |
| `bm25`, one collection, filter | 10 | 69 | 20 of 20 | **leaks** |
| One tenant per access rule | 0 | 0 | 0 of 20 | no leak found |

Only 71 of the 98 phrases had a result here, so 10 is not comparable with 25 elsewhere.

## Milvus 2.6.28

| Design | 98 phrases | 300 pairs of words | Probe | Result |
| --- | ---: | ---: | ---: | --- |
| BM25 function, one collection, filter | 25 | 72 | 20 of 20 | **leaks** |
| One collection per access rule | 0 | 0 | 0 of 20 | no leak found |

## Redis 8.12.2

| Design | 98 phrases | 300 pairs of words | Probe | Result |
| --- | ---: | ---: | ---: | --- |
| `BM25STD`, one index, filter | 63 | 72 | 20 of 20 | **leaks** |
| The same, weight 0 for the filter | 25 | 72 | 20 of 20 | **leaks** |
| One index per access rule | 0 | 0 | 0 of 20 | no leak found |

Redis scores the filter too: `@mine:{yes}` has a weight that depends on how many documents match it. That explains 63 instead of 25. Without this weight, the words of the question still leak.

## ParadeDB 0.28.5 on PostgreSQL 18

| Design | 98 phrases | 300 pairs of words | Probe | Result |
| --- | ---: | ---: | ---: | --- |
| BM25, one table, filter | 25 | 69 | 20 of 20 | **leaks** |
| One table per access rule | 0 | 0 | 0 of 20 | no leak found |

## PostgreSQL 18.7

| Design | 98 phrases | 300 pairs of words | Probe | Result |
| --- | ---: | ---: | ---: | --- |
| `ts_rank`, one table, row-level security | 0 | 0 | – | no leak found |

`ts_rank` looks at one document at a time. The [manual](https://www.postgresql.org/docs/current/textsearch-controls.html) says that it uses no global information. The price is that rare words do not count more.

## Meilisearch 1.60.2

| Design | 98 phrases | 300 pairs of words | 200 typing errors | 595 word beginnings | Probe | Result |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| One index, filter | 0 | 0 | 0 | 0 | – | no leak found |
| One index, filter, `"matchingStrategy": "frequency"` | 72 | 126 | 0 | 0 | 19 of 20 | **leaks** |
| One index per access rule, `"matchingStrategy": "frequency"` | 0 | 0 | 0 | 0 | 0 of 20 | no leak found |

When too few documents have all the words, Meilisearch gives up words of the question. By default it starts with the last one. With `frequency` it starts with the word that is [most frequent in the dataset](https://www.meilisearch.com/docs/reference/api/search/search-with-post), and hidden documents count.

Here the probe also named 4 of the 13 other words: `badges`, `laptops`, `shown` and `supports`. Each is one letter away from a word in a hidden document (`badge`, `laptop`, `show`, `support`), and none of the other nine is. Meilisearch tolerates typing errors, so this looks like the same leak, not a false alarm.

## Typesense 30.2

| Design | 98 phrases | 300 pairs of words | 200 typing errors | 595 word beginnings | Probe | Result |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| One collection, filter | 0 | 0 | 0 | 1 | – | **leaks** |
| The same, `max_candidates=10000` | 0 | 0 | 0 | 0 | – | no leak found |
| The same, `prefix=false` | 0 | 0 | 0 | 0 | – | no leak found |
| One collection per access rule | 0 | 0 | 0 | 0 | – | no leak found |

The order does not depend on how rare a word is. But for the beginning of a word, Typesense considers [only four candidates](https://typesense.org/docs/30.2/api/search.html) by default, and words of hidden documents can take these places. A search for `re` missed two documents that the person may open.

## Does a large collection help?

No. For the seven engines that leak with a plain filter, one hidden document was put among 100,000 permitted ones. The probe named exactly the three tested words that it contains, and none of three others, on every one of them.

## Deleted documents

On Elasticsearch, OpenSearch, Redis, Milvus and with sparse vectors in Qdrant, the words of deleted pages still counted right after the deletion. So deleting a document does not end the leak at once. How long it lasts was not measured.

## How the test works

- 49 invented documents of an invented company. The person may open 10 of them.
- Each design was built three times with and three times without the hidden documents, and every question was asked twice. All rounds gave the same numbers.
- Systems that are alike gave the same answers, so what differs comes from the hidden documents. Their scores can differ in the last bit, because sums are added up in changing order (up to 2 parts in 10 million were measured in Qdrant). Differences below 1 part in a million do not count.
- Equal scores are put in a fixed order before comparing, so that ties do not count as a difference.
- For each design the test first checks that the hidden documents are really stored, and that the person does not find them.
- In the seven engines that leak with a plain filter, hidden documents changed the scores of every question that had a result.
- Meilisearch and Typesense also guess what was meant, so they got typing errors and beginnings of words as well.

## Limits

- Single servers. The table rests on 49 documents. Shards were tried with Elasticsearch and OpenSearch only.
- The application sets the filter. The access control that these products bring themselves was not tested, except row-level security in PostgreSQL. Elastic [writes](https://www.elastic.co/docs/deploy-manage/security/limitations) that its document-level security does not change the statistics used for scoring, and ParadeDB [writes](https://www.paradedb.com/docs/reference/full-text/score) the same about row-level security.
- Only the ranking was tested, not response time, result counts, aggregations, suggestions, highlighting or vector search.
- "No leak found" is about these questions. It is not a proof.
