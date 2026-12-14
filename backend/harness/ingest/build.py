"""`./harness ingest SETUP`: parsed blocks -> passages + vectors + tables in
Postgres (spec 004).

    parse store (SQLite, step 1)
        │  blocks of one file, in order
        ▼
    chunker slot (the router picks a chunker per block kind)
        │  passages with locators
        ▼
    embedder slot (in batches)  ──►  store slot: ix_<fingerprint>.passages
                                        + GIN, BM25, HNSW indexes
    parse store tables  ─────────►  tables_<parser>.<table> (SQL rows)

It reads the parse store and never parses again, so a chunk test costs
seconds, not a re-parse. It is resumable: each loaded file is written to
files_done, and a stopped run starts after the last committed file.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import sqlite3
import statistics
import time
from collections import Counter, defaultdict
from pathlib import Path

from harness.ingest import checks, tables
from harness.parse.run import store_path
from harness.paths import index_root, repo_root
from harness.types import SourceDoc

EMBED_BATCH = 512          # passages per embed call (the embedder splits further if it needs to)
COMMIT_FILES = 200         # files per database commit


class NoParseStore(RuntimeError):
    pass


class StaleIndex(RuntimeError):
    """The corpus was parsed again after this index was built, so its
    passages may not match the parse store. Rebuild with --fresh."""


def parse_signature(pdb: sqlite3.Connection, paths: list[str]) -> str:
    """Which parse of the corpus an index came from: every file's SHA-256,
    reader and reader version. A new reader version (the log reader's 2)
    changes it."""
    want = set(paths)
    h = hashlib.sha1()
    for row in pdb.execute("SELECT path, sha256, reader, reader_version FROM files WHERE status='parsed' ORDER BY path"):
        if row[0] in want:
            h.update(json.dumps(row).encode())
    return h.hexdigest()[:16]


def check_fresh(setup, store, root: Path) -> None:
    """Stop when an index in Postgres was built from an older parse."""
    from harness.frame import corpus_files
    if not hasattr(store, "get_meta"):
        return
    pdb = sqlite3.connect(parse_store_for(setup, root))
    in_corpus = set(corpus_files(setup, root))
    paths = [r[0] for r in pdb.execute("SELECT path FROM files WHERE status='parsed'") if r[0] in in_corpus]
    old = store.get_meta("parse_sig")
    if store.has_rows() and old != parse_signature(pdb, paths):
        raise StaleIndex(f"index {setup.fingerprint()} was built from an older parse of the corpus. "
                         f"Rebuild it: ./harness ingest {setup.name} --fresh")


def parse_store_for(setup, root: Path) -> Path:
    p = setup.parts["parser"]
    if p.part != "own_readers":
        raise NoParseStore("ingest reads the parse store, so the setup's parser must be own_readers")
    vision = (p.settings or {}).get("vision", "off")
    path = store_path(root, vision)
    if not path.exists():
        raise NoParseStore(f"no parse store at {path.relative_to(root)}. Run first: "
                           f"./harness parse --vision {vision}")
    return path


def file_blocks(db: sqlite3.Connection, paths: list[str]):
    """(path, blocks) for each path with blocks, in path order."""
    for path in paths:
        rows = db.execute("SELECT seq, kind, text, locator, fields, tags FROM blocks WHERE path=? ORDER BY seq",
                          (path,)).fetchall()
        yield path, [{"seq": r[0], "kind": r[1], "text": r[2], "locator": r[3],
                      "fields": json.loads(r[4]) if r[4] else {}, "tags": json.loads(r[5]) if r[5] else []}
                     for r in rows]


def chunk_file(chunker, tok, path, blocks):
    if hasattr(chunker, "chunk_blocks"):
        try:
            return chunker.chunk_blocks(path, blocks, tok)
        except TypeError:                   # a single block chunker: (path, blocks, tok, context)
            return chunker.chunk_blocks(path, blocks, tok, {})
    return chunker.chunk(SourceDoc(path, "\n\n".join(b["text"] for b in blocks), {"blocks": blocks}), tok)


def build(setup, parts, root: Path | None = None, fresh: bool = False, tables_only: bool = False,
          skip_tables: bool = False, log=print) -> dict:
    from harness.frame import corpus_files
    root = root or repo_root()
    t_start = time.perf_counter()
    pstore = parse_store_for(setup, root)
    pdb = sqlite3.connect(pstore)
    in_corpus = set(corpus_files(setup, root))
    parsed = [r[0] for r in pdb.execute("SELECT path FROM files WHERE status='parsed' ORDER BY path")]
    paths = [p for p in parsed if p in in_corpus]
    missing = sorted(in_corpus - set(parsed))
    store, tok, chunker, emb = parts["store"], parts["tokenizer"], parts["chunker"], parts["embedder"]
    fp = setup.fingerprint()
    report: dict = {"setup": setup.name, "fingerprint": fp, "parse_store": str(pstore.relative_to(root)),
                    "files_in_corpus": len(in_corpus), "files_parsed": len(paths),
                    "files_not_parsed": len(missing), "started": dt.datetime.now().isoformat(timespec="seconds")}
    if not hasattr(store, "begin"):
        raise RuntimeError(f"store part {setup.parts['store'].part!r} cannot ingest; use store: postgres")
    store.open(index_root() / fp)

    # --- 1. SQL tables (shared by every chunk setup on this parse store) -----
    if not skip_tables:
        log(f"tables -> Postgres schema {tables.schema_for(pstore)}")
        report["tables"] = tables.load(store.con, pdb, tables.schema_for(pstore), set(paths), log=log)
        want = pdb.execute("SELECT count(*), coalesce(sum(rows), 0) FROM tables_index WHERE path IN "
                           f"(SELECT value FROM json_each(?))", (json.dumps(paths),)).fetchone()
        report["tables"]["parse_store_tables"], report["tables"]["parse_store_rows"] = want
        report["tables"]["all_rows_loaded"] = report["tables"]["rows"] == want[1]
    if tables_only:
        return report

    # --- 2. passages ---------------------------------------------------------
    sig = parse_signature(pdb, paths)
    if not fresh and store.has_rows() and store.get_meta("parse_sig") != sig:
        raise StaleIndex(f"index {fp} was built from an older parse of the corpus "
                         f"(a reader changed). Rebuild it: ./harness ingest {setup.name} --fresh")
    done = store.begin(emb.dims, fresh=fresh)
    store.set_meta("parse_sig", sig)
    report["parse_signature"] = sig
    todo = [p for p in paths if p not in done]
    log(f"index {fp} (schema {store.schema}): {len(done)} files already loaded, {len(todo)} to go")
    t = {"chunk": 0.0, "embed": 0.0, "load": 0.0}
    per_chunker: Counter = Counter()
    tokens: dict[str, list[int]] = defaultdict(list)
    coverage = {"blocks": 0, "blocks_in_passages": 0, "files_with_gaps": []}
    buf_p, buf_files = [], []

    def flush():
        if not buf_p:
            for f, n in buf_files:
                store.file_done(f, n)
            buf_files.clear()
            return
        a = time.perf_counter()
        vecs = []
        for i in range(0, len(buf_p), EMBED_BATCH):
            vecs += emb.embed([p.text for p in buf_p[i:i + EMBED_BATCH]], "document")
        b = time.perf_counter()
        store.add(buf_p, vecs)
        for f, n in buf_files:
            store.file_done(f, n)
        t["embed"] += b - a
        t["load"] += time.perf_counter() - b
        buf_p.clear()
        buf_files.clear()

    n_files = n_pass = 0
    for path, blocks in file_blocks(pdb, todo):
        a = time.perf_counter()
        ps = chunk_file(chunker, tok, path, blocks)
        t["chunk"] += time.perf_counter() - a
        seqs = {s for p in ps for s in p.meta.get("seqs", [])}
        want = {b["seq"] for b in blocks if b["text"].strip()}
        coverage["blocks"] += len(want)
        coverage["blocks_in_passages"] += len(want & seqs)
        if want - seqs:
            coverage["files_with_gaps"].append({"file": path, "missing_seqs": sorted(want - seqs)[:20]})
        for p in ps:
            per_chunker[p.meta.get("chunker", "?")] += 1
            tokens[p.meta.get("chunker", "?")].append(p.meta.get("tokens", 0))
        buf_p.extend(ps)
        buf_files.append((path, len(ps)))
        n_files += 1
        n_pass += len(ps)
        if len(buf_p) >= EMBED_BATCH * 4 or len(buf_files) >= COMMIT_FILES:
            flush()
            store.commit()
        if n_files % 1000 == 0:
            log(f"  {n_files}/{len(todo)} files, {n_pass:,} passages, {time.perf_counter() - t_start:.0f} s")
    flush()
    store.commit()
    log(f"  {n_files} files, {n_pass:,} passages loaded; building indexes")
    t["indexes"] = store.build_indexes(log=log)
    total = store.count()
    report["passages"] = {"total": total, "loaded_now": n_pass, "per_chunker": dict(per_chunker.most_common()),
                          "tokens": {k: {"passages": len(v), "median": statistics.median(v), "max": max(v),
                                         "sum": sum(v)} for k, v in sorted(tokens.items())}}
    report["coverage"] = coverage
    report["seconds"] = {k: (round(v, 1) if not isinstance(v, dict) else v) for k, v in t.items()}
    report["embedder"] = {"name": emb.name, "dims": emb.dims,
                          **({"tokens_used": emb.used_tokens} if hasattr(emb, "used_tokens") else {})}
    store.finish({"report_started": report["started"], "passages": total})
    (index_root() / fp).mkdir(parents=True, exist_ok=True)
    (index_root() / fp / "manifest.json").write_text(json.dumps(
        {"fingerprint": fp, "store": "postgres", "schema": store.schema, "passages": total,
         "built_at": dt.datetime.now().isoformat(timespec="seconds")}, indent=1))
    report["evidence"] = checks.evidence(store, pdb, root, log=log)
    report["search_probe"] = checks.search_probe(store, report["evidence"]["detail"], log=log)
    report["sizes_bytes"] = store.size_bytes()
    report["seconds"]["total"] = round(time.perf_counter() - t_start, 1)
    return report


def estimate(setup, parts, root: Path | None = None, log=print) -> dict:
    """Chunk only, with no database and no embedding: passage counts, sizes
    and what a paid embedder would cost. Free; run it before a paid ingest."""
    from harness.frame import corpus_files
    root = root or repo_root()
    t0 = time.perf_counter()
    pdb = sqlite3.connect(parse_store_for(setup, root))
    in_corpus = set(corpus_files(setup, root))
    paths = [r[0] for r in pdb.execute("SELECT path FROM files WHERE status='parsed' ORDER BY path")
             if r[0] in in_corpus]
    tok, chunker = parts["tokenizer"], parts["chunker"]
    per, toks, est_api = Counter(), defaultdict(list), 0
    for path, blocks in file_blocks(pdb, paths):
        for p in chunk_file(chunker, tok, path, blocks):
            c = p.meta.get("chunker", "?")
            per[c] += 1
            toks[c].append(p.meta.get("tokens", 0))
            est_api += int(len(p.text.split()) * 1.3) + 1
    out = {"files": len(paths), "passages": sum(per.values()), "per_chunker": dict(per.most_common()),
           "tokens": {k: {"median": statistics.median(v), "max": max(v), "sum": sum(v)} for k, v in toks.items()},
           "embed_tokens_estimate": est_api,
           "voyage_4_usd_if_no_free_tier": round(est_api / 1e6 * 0.06, 2),
           "seconds": round(time.perf_counter() - t0, 1)}
    log(f"{out['passages']:,} passages from {out['files']:,} files; about {est_api / 1e6:.1f}M embed tokens "
        f"(voyage-4: free inside the 200M free tokens, else about ${out['voyage_4_usd_if_no_free_tier']})")
    return out
