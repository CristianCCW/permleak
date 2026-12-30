"""Small adapters for permleak, standard library only. Copy the one for your engine.

Each one searches as a person who may open only some of the pages. By default all pages share one index and the search filters
on a field `mine`, as many applications do. With `apart=True`, pages with another access rule get an index of their own.

    e = Qdrant("http://localhost:6333", [(1, "a page this person may open", True), (2, "one they may not", False)])
    print(permleak.probe(e.search, e.add, e.remove, ["merger", "strike"]))
    e.close()
"""
import json
import re
import socket
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zlib
from collections import Counter

MOST = 100  # results per search


def words(text):
    return re.findall(r"[a-z0-9]+", text.lower())


class Engine:
    headers = {}

    def __init__(self, url, pages=(), apart=False):
        """pages: (number, text, may this person open it?)"""
        self.url, self.apart, self.last, self.new, self.gone = url.rstrip("/"), apart, 1_000_000, [], []
        self.places = ["permleak_" + uuid.uuid4().hex[:12] for _ in range(1 + apart)]
        self.start()
        for place in self.places:
            self.create(place)
        for mine in (True, False):
            chosen = [p for p in pages if p[2] == mine]
            for i in range(0, len(chosen), 2000):
                self.put(self.place(mine), chosen[i:i + 2000])

    def place(self, mine):
        return self.places[0 if mine or not self.apart else 1]

    def start(self):
        pass

    def call(self, method, path, body=None):
        data = body.encode() if isinstance(body, str) else None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(self.url + path, data, {"Content-Type": "application/json", **self.headers}, method=method)
        try:
            with urllib.request.urlopen(request, timeout=60) as answer:
                text = answer.read().decode()
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"{method} {path}: {e.code} {e.read().decode(errors='replace')[:400]}") from None
        try:
            return json.loads(text) if text else None
        except ValueError:
            return text

    # What each engine provides: create(place), put(place, pages), found(query), delete(place, numbers), drop(place)

    def search(self, query):
        """Sends the pages that were added and removed since the last search in one go, and waits until they count."""
        for do, waiting in ((self.put, self.new), (self.delete, self.gone)):
            if waiting:
                do(self.places[0], list(waiting))
                waiting.clear()
        return [n for n, _ in self.found(query)]

    def add(self, text):
        self.last += 1
        self.new.append((self.last, text, True))
        return self.last

    def remove(self, n):
        self.gone.append(n)

    def close(self):
        for place in self.places:
            self.drop(place)


class Elastic(Engine):
    """Elasticsearch or OpenSearch. With `apart`, the pages this person may open are in two indexes, and hidden ones in a third."""

    def __init__(self, url, pages=(), apart=False, alias=False, shards=1, similarity="BM25", add_up=False):
        self.alias, self.shards, self.similarity = alias, shards, similarity
        self.how = "?search_type=dfs_query_then_fetch" if add_up else ""
        super().__init__(url, pages, apart)

    def start(self):
        if self.apart:
            self.places.insert(1, self.places[0] + "b")

    def place(self, mine):
        return self.places[0 if mine or not self.apart else 2]

    def create(self, place):
        self.call("PUT", f"/{place}", {"settings": {"number_of_shards": self.shards, "number_of_replicas": 0}, "mappings": {"properties": {
            "body": {"type": "text", "similarity": self.similarity}, "mine": {"type": "boolean"}}}})
        if self.alias:
            self.call("POST", "/_aliases", {"actions": [{"add": {"index": place, "alias": place + "_mine", "filter": {"term": {"mine": True}}}}]})

    def put(self, place, pages):
        def index(n, mine):
            return self.places[1] if self.apart and mine and n <= 1_000_000 and n % 2 else place
        answer = self.call("POST", "/_bulk?refresh=true", "".join(json.dumps(line) + "\n" for n, t, mine in pages for line in (
            {"index": {"_index": index(n, mine), "_id": n}}, {"body": t, "mine": mine})))
        if answer["errors"]:
            raise RuntimeError(str(answer)[:400])

    def found(self, query, place=None):
        ask = {"must": {"match": {"body": query}}}
        if not place and not self.alias:
            ask["filter"] = {"term": {"mine": True}}
        where = place or (self.places[0] + "_mine" if self.alias else ",".join(self.places[:2]) if self.apart else self.places[0])
        return [(int(h["_id"]), h["_score"]) for h in self.call(
            "POST", f"/{where}/_search{self.how}", {"size": MOST, "_source": False, "query": {"bool": ask}})["hits"]["hits"]]

    def delete(self, place, numbers):
        self.call("POST", "/_bulk?refresh=true", "".join(json.dumps({"delete": {"_index": place, "_id": n}}) + "\n" for n in numbers))

    def drop(self, place):
        self.call("DELETE", f"/{place}")


class Qdrant(Engine):
    """BM25 from a full-text index (1.19 or newer for `own_statistics`, which counts only the pages this person may open)."""
    MINE = {"must": [{"key": "mine", "match": {"value": True}}]}

    def __init__(self, url, pages=(), apart=False, own_statistics=False):
        self.own_statistics = own_statistics
        super().__init__(url, pages, apart)

    def create(self, place):
        self.call("PUT", f"/collections/{place}", {"vectors": {}})
        for field, schema in (("body", {"type": "text", "scoring": True}), ("mine", "bool")):
            self.call("PUT", f"/collections/{place}/index?wait=true", {"field_name": field, "field_schema": schema})

    def vector(self, text):
        return {}

    def ask(self, query):
        return {"query": {"text": query}, "using": "body"}

    def put(self, place, pages):
        self.call("PUT", f"/collections/{place}/points?wait=true", {"points": [
            {"id": n, "vector": self.vector(t), "payload": {"body": t, "mine": mine}} for n, t, mine in pages]})

    def found(self, query, place=None):
        body = {**self.ask(query), "limit": MOST}
        if not place:
            body["filter"] = self.MINE
        if self.own_statistics:
            body["params"] = {"idf": {"corpus": self.MINE}}
        return [(p["id"], p["score"]) for p in self.call(
            "POST", f"/collections/{place or self.places[0]}/points/query", body)["result"]["points"]]

    def delete(self, place, numbers):
        self.call("POST", f"/collections/{place}/points/delete?wait=true", {"points": numbers})

    def drop(self, place):
        self.call("DELETE", f"/collections/{place}")


class QdrantSparse(Qdrant):
    """BM25 as sparse vectors: the application weighs the words of a page, Qdrant multiplies by rarity (modifier "idf")."""

    def create(self, place):
        self.call("PUT", f"/collections/{place}", {"vectors": {}, "sparse_vectors": {"bm25": {"modifier": "idf"}}})
        self.call("PUT", f"/collections/{place}/index?wait=true", {"field_name": "mine", "field_schema": "bool"})

    def vector(self, text, k=1.2, b=0.75, usual_length=256):
        counts = Counter(words(text))
        length = k * (1 - b + b * sum(counts.values()) / usual_length)
        return {"bm25": {"indices": [zlib.crc32(w.encode()) for w in counts],
                         "values": [f * (k + 1) / (f + length) for f in counts.values()]}}

    def ask(self, query):
        chosen = sorted(set(words(query)))
        return {"query": {"indices": [zlib.crc32(w.encode()) for w in chosen], "values": [1.0] * len(chosen)}, "using": "bm25"}


class Weaviate(Engine):
    """`apart` uses tenants of one collection, which is how Weaviate separates customers."""

    def start(self):
        self.kind = self.places[0].replace("permleak_", "Permleak")
        self.places = ["mine", "other"] if self.apart else [""]
        self.call("POST", "/v1/schema", {"class": self.kind, "vectorizer": "none", "multiTenancyConfig": {"enabled": self.apart}, "properties": [
            {"name": "body", "dataType": ["text"], "tokenization": "word"}, {"name": "mine", "dataType": ["boolean"]},
            {"name": "number", "dataType": ["int"]}]})
        if self.apart:
            self.call("POST", f"/v1/schema/{self.kind}/tenants", [{"name": p} for p in self.places])

    def create(self, place):
        pass

    def key(self, n):
        return str(uuid.uuid5(uuid.NAMESPACE_OID, str(n)))

    def put(self, place, pages):
        for stored in self.call("POST", "/v1/batch/objects", {"objects": [
                {"class": self.kind, "id": self.key(n), "properties": {"body": t, "mine": mine, "number": n},
                 **({"tenant": place} if place else {})} for n, t, mine in pages]}):
            if (stored.get("result") or {}).get("errors"):
                raise RuntimeError(stored["result"]["errors"])

    def found(self, query, place=None):
        tenant = place or self.places[0]
        only = "" if place is not None else ', where: {path: ["mine"], operator: Equal, valueBoolean: true}'
        answer = self.call("POST", "/v1/graphql", {"query": "{ Get { %s(limit: %d%s, bm25: {query: %s, properties: [\"body\"]}%s) "
                                                            "{ number _additional { score } } } }" % (
            self.kind, MOST, f', tenant: "{tenant}"' if tenant else "", json.dumps(query), only)})
        if answer.get("errors"):
            raise RuntimeError(answer["errors"])
        return [(p["number"], float(p["_additional"]["score"])) for p in answer["data"]["Get"][self.kind]]

    def delete(self, place, numbers):
        for n in numbers:
            self.call("DELETE", f"/v1/objects/{self.kind}/{self.key(n)}" + (f"?tenant={place}" if place else ""))

    def close(self):
        self.call("DELETE", f"/v1/schema/{self.kind}")


class Milvus(Engine):
    """BM25 from a function of the collection, over the REST interface."""

    def milvus(self, path, body):
        answer = self.call("POST", "/v2/vectordb/" + path, body)
        if answer.get("code"):
            raise RuntimeError(f"{path}: {answer}")
        return answer["data"]

    def create(self, place):
        self.milvus("collections/create", {"collectionName": place, "schema": {"autoId": False, "enabledDynamicField": False, "fields": [
            {"fieldName": "id", "dataType": "Int64", "isPrimary": True}, {"fieldName": "mine", "dataType": "Bool"},
            {"fieldName": "body", "dataType": "VarChar", "elementTypeParams": {"max_length": 4000, "enable_analyzer": True}},
            {"fieldName": "sparse", "dataType": "SparseFloatVector"}],
            "functions": [{"name": "bm25", "type": "BM25", "inputFieldNames": ["body"], "outputFieldNames": ["sparse"], "params": {}}]},
            "indexParams": [{"fieldName": "sparse", "indexName": "sparse", "metricType": "BM25", "indexType": "SPARSE_INVERTED_INDEX", "params": {}}]})
        self.milvus("collections/load", {"collectionName": place})

    def put(self, place, pages):
        self.milvus("entities/insert", {"collectionName": place, "data": [{"id": n, "body": t, "mine": mine} for n, t, mine in pages]})
        self.changed = True

    def found(self, query, place=None):
        # The first search after a change waits until the change is visible, the others need not.
        level, self.changed = ("Strong" if self.changed or place else "Eventually"), False
        return [(int(p["id"]), p["distance"]) for p in self.milvus("entities/search", {
            "collectionName": place or self.places[0], "data": [query], "annsField": "sparse", "limit": MOST, "outputFields": ["id"],
            "consistencyLevel": level, **({} if place else {"filter": "mine == true"})})]

    def delete(self, place, numbers):
        self.milvus("entities/delete", {"collectionName": place, "filter": f"id in {numbers}"})
        self.changed = True

    def drop(self, place):
        self.milvus("collections/drop", {"collectionName": place})


class Redis(Engine):
    """The query engine of Redis 8, spoken to directly. url: redis://localhost:6379

    Without SKIPINITIALSCAN a scan in the background may index new pages a second time, and scores change while it runs.
    Redis scores the filter too, unless `filter_weight` is 0."""

    def __init__(self, url, pages=(), apart=False, filter_weight=None):
        self.only = "@mine:{yes} " if filter_weight is None else "(@mine:{yes})=>{$weight: %s} " % filter_weight
        super().__init__(url, pages, apart)

    def start(self):
        host, port = self.url.split("//")[1].split(":")
        self.socket = socket.create_connection((host, int(port)), timeout=60)
        self.stream = self.socket.makefile("rb")

    def redis(self, *args):
        parts = [str(a).encode() for a in args]
        self.socket.sendall(b"*%d\r\n" % len(parts) + b"".join(b"$%d\r\n%s\r\n" % (len(p), p) for p in parts))
        answer = self.read()
        if isinstance(answer, Exception):
            raise answer
        return answer

    def read(self):
        kind, rest = (line := self.stream.readline()[:-2])[:1], line[1:]
        if kind == b"-":
            return RuntimeError(rest.decode())
        if kind == b":":
            return int(rest)
        if kind == b"$":
            return None if rest == b"-1" else self.stream.read(int(rest) + 2)[:-2].decode()
        if kind == b"*":
            return [self.read() for _ in range(int(rest))]
        return rest.decode()

    def create(self, place):
        self.redis("FT.CREATE", place, "ON", "HASH", "PREFIX", 1, place + ":", "STOPWORDS", 0,
                   "SKIPINITIALSCAN", "SCHEMA", "body", "TEXT", "NOSTEM", "mine", "TAG")

    def put(self, place, pages):
        for n, t, mine in pages:
            self.redis("HSET", f"{place}:{n}", "body", t, "mine", "yes" if mine else "no")

    def found(self, query, place=None):
        ask = "@body:(" + "|".join(dict.fromkeys(words(query))) + ")"
        answer = self.redis("FT.SEARCH", place or self.places[0], ask if place else self.only + ask,
                            "NOCONTENT", "WITHSCORES", "LIMIT", 0, MOST, "DIALECT", 2)
        return [(int(key.split(":")[1]), float(score)) for key, score in zip(answer[1::2], answer[2::2])]

    def delete(self, place, numbers):
        self.redis("DEL", *(f"{place}:{n}" for n in numbers))

    def drop(self, place):
        self.redis("FT.DROPINDEX", place, "DD")


class Postgres(Engine):
    """PostgreSQL's own full-text search, with row-level security. Needs the program psql. url: postgresql://user:password@host/db"""

    def start(self):
        self.psql = subprocess.Popen(["psql", "-qAtX", "-F", "\t", "-v", "ON_ERROR_STOP=1", self.url], text=True, encoding="utf8",
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        self.sql("SET client_min_messages = error")

    def sql(self, text):
        self.psql.stdin.write(text + ";\n\\echo -- done\n")
        self.psql.stdin.flush()
        lines = []
        for line in self.psql.stdout:
            if line == "-- done\n":
                return [tuple(l.split("\t")) for l in lines]
            lines.append(line.rstrip("\n"))
        raise RuntimeError(f"{text[:200]}: {' '.join(lines)}")

    quote = staticmethod(lambda text: "'" + text.replace("'", "''") + "'")

    def create(self, place):
        self.sql(f"CREATE TABLE {place} (id int PRIMARY KEY, body text, mine boolean, "
                 f"v tsvector GENERATED ALWAYS AS (to_tsvector('simple', body)) STORED); CREATE INDEX ON {place} USING gin (v); "
                 f"CREATE ROLE {place}_reader; GRANT SELECT ON {place} TO {place}_reader; ALTER TABLE {place} ENABLE ROW LEVEL SECURITY; "
                 f"CREATE POLICY only_mine ON {place} FOR SELECT TO {place}_reader USING (mine)")

    def put(self, place, pages):
        self.sql(f"INSERT INTO {place} (id, body, mine) VALUES " + ", ".join(f"({n}, {self.quote(t)}, {mine})" for n, t, mine in pages))

    def rows(self, sql):
        return [(int(n), float(score)) for n, score in self.sql(sql)]

    def found(self, query, place=None):
        ask = f"SELECT id, ts_rank(v, q) FROM {place or self.places[0]}, to_tsquery('simple', '{' | '.join(words(query))}') q " \
              f"WHERE v @@ q ORDER BY 2 DESC, 1 LIMIT {MOST}"
        return self.rows(ask if place else f"SET ROLE {self.places[0]}_reader; {ask}; RESET ROLE")

    def delete(self, place, numbers):
        self.sql(f"DELETE FROM {place} WHERE id IN ({', '.join(map(str, numbers))})")

    def drop(self, place):
        self.sql(f"DROP TABLE {place}; DROP ROLE IF EXISTS {place}_reader")

    def close(self):
        super().close()
        self.psql.communicate()


class ParadeDB(Postgres):
    """BM25 in Postgres from the extension pg_search."""

    def create(self, place):
        self.sql(f"CREATE EXTENSION IF NOT EXISTS pg_search; CREATE TABLE {place} (id int PRIMARY KEY, body text, mine boolean); "
                 f"CREATE INDEX {place}_search ON {place} USING paradedb (id, body, mine)")

    def found(self, query, place=None):
        return self.rows(f"SELECT id, pdb.score(id) FROM {place or self.places[0]} WHERE body ||| {self.quote(' '.join(words(query)))}"
                         f"{'' if place else ' AND mine'} ORDER BY 2 DESC, 1 LIMIT {MOST}")


class Meilisearch(Engine):
    """`strategy` is Meilisearch's matchingStrategy: which words of a question are given up first."""

    def __init__(self, url, pages=(), apart=False, strategy="last"):
        self.strategy = strategy
        super().__init__(url, pages, apart)

    def wait(self, task):
        while (state := self.call("GET", f"/tasks/{task['taskUid']}"))["status"] in ("enqueued", "processing"):
            time.sleep(0.02)
        if state["status"] != "succeeded":
            raise RuntimeError(state)

    def create(self, place):
        self.wait(self.call("POST", "/indexes", {"uid": place, "primaryKey": "id"}))
        self.wait(self.call("PATCH", f"/indexes/{place}/settings", {"filterableAttributes": ["mine"], "searchableAttributes": ["body"]}))

    def put(self, place, pages):
        self.wait(self.call("POST", f"/indexes/{place}/documents", [{"id": n, "body": t, "mine": mine} for n, t, mine in pages]))

    def found(self, query, place=None):
        body = {"q": query, "limit": MOST, "matchingStrategy": self.strategy, "showRankingScore": True, "attributesToRetrieve": ["id"]}
        if not place:
            body["filter"] = "mine = true"
        return [(p["id"], p["_rankingScore"]) for p in self.call("POST", f"/indexes/{place or self.places[0]}/search", body)["hits"]]

    def delete(self, place, numbers):
        self.wait(self.call("POST", f"/indexes/{place}/documents/delete-batch", numbers))

    def drop(self, place):
        self.wait(self.call("DELETE", f"/indexes/{place}"))


class Typesense(Engine):
    """`options` are added to every search."""
    headers = {"X-TYPESENSE-API-KEY": "test"}

    def __init__(self, url, pages=(), apart=False, **options):
        self.options = options
        super().__init__(url, pages, apart)

    def create(self, place):
        self.call("POST", "/collections", {"name": place, "fields": [{"name": "body", "type": "string"}, {"name": "mine", "type": "bool"}]})

    def put(self, place, pages):
        answer = self.call("POST", f"/collections/{place}/documents/import?action=create", "\n".join(
            json.dumps({"id": str(n), "body": t, "mine": mine}) for n, t, mine in pages))
        if str(answer).lower().count("true") < len(pages):  # one {"success":true} per line
            raise RuntimeError(answer)

    def found(self, query, place=None):
        ask = {"q": query, "query_by": "body", "per_page": MOST, "include_fields": "id", **self.options, **({} if place else {"filter_by": "mine:=true"})}
        answer = self.call("GET", f"/collections/{place or self.places[0]}/documents/search?" + urllib.parse.urlencode(ask))
        return [(int(h["document"]["id"]), h["text_match"]) for h in answer["hits"]]

    def delete(self, place, numbers):
        for n in numbers:
            self.call("DELETE", f"/collections/{place}/documents/{n}")

    def drop(self, place):
        self.call("DELETE", f"/collections/{place}")
