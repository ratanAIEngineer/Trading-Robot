"""Trading memory: past trades, notes and news, searchable by meaning.

Database   Qdrant. The server at QDRANT_URL (Docker) is used when it answers.
           Otherwise the same Qdrant engine runs inside this app and stores its
           files in data/qdrant, so Docker is optional.
Embeddings all-MiniLM-L6-v2 on this computer (free), or an API when
           EMBEDDING_API_KEY is set in .env.

One worker thread owns the database. The robot never waits for it: `recall`
answers from summaries that the worker refreshes after every saved trade.
"""
from __future__ import annotations

import json
import queue
import re
import threading
import time
import uuid
from concurrent.futures import Future

from config import data_dir, env_first

COLLECTIONS = ("trade_journal", "strategy_notes", "market_events")


# ---------------------------------------------------------------- embeddings
class LocalEmbedder:
    def __init__(self, model: str):
        import torch
        from sentence_transformers import SentenceTransformer
        torch.set_num_threads(2)  # leave the processor to the robot
        try:
            self.model = SentenceTransformer(model, device="cpu", local_files_only=True)
        except Exception:  # first run: download it
            self.model = SentenceTransformer(model, device="cpu")
        self.name = model

    def __call__(self, texts: list[str]) -> list[list[float]]:
        return self.model.encode(texts, normalize_embeddings=True, show_progress_bar=False).tolist()


class ApiEmbedder:
    def __init__(self, key: str):
        from openai import OpenAI
        self.name = env_first("EMBEDDING_API_MODEL") or "text-embedding-3-small"
        self.client = OpenAI(api_key=key, base_url=env_first("EMBEDDING_API_URL") or None, timeout=30)

    def __call__(self, texts: list[str]) -> list[list[float]]:
        return [row.embedding for row in self.client.embeddings.create(model=self.name, input=texts).data]


# ---------------------------------------------------------------- text
def lesson(trade: dict, reason: str) -> str:
    held, won = trade.get("held") or 0, trade["profit"] > 0
    if "stop loss" in reason or "loss limit" in reason:
        return f"price reversed against the entry and hit the stop after {held}s"
    if "trailing" in reason:
        return "the trailing stop protected part of the move"
    if "target" in reason or "take profit" in reason:
        return f"the move continued and reached the target in {held}s"
    if "time limit" in reason:
        return "the move was slow but still paid" if won else "the move faded before the target and did not cover the spread"
    return "closed early in profit" if won else "closed early at a loss"


def trade_text(t: dict) -> str:
    """One readable sentence per trade. This is what gets searched."""
    full = f" ({t['name']})" if t.get("name") and t["name"] != t["symbol"] else ""
    text = (f"{t['side']} {t['symbol']}{full} {t['volume']} lot at {t['price_open']}, closed at {t['price_close']} for {t['profit']:+.2f} "
            f"using the {t['strategy']} strategy. Exit: {t['exit']} after {t.get('held') or 0}s. Lesson: {lesson(t, t['exit'])}.")
    return text + (f" Chart: {t['chart']}." if t.get("chart") else "")


def summary(rows: list[dict]) -> str:
    wins = sum(r["profit"] > 0 for r in rows)
    average = sum(r["profit"] for r in rows) / len(rows)
    return f"{wins} win{'' if wins == 1 else 's'}, avg {'+' if average >= 0 else '-'}${abs(average):.2f}"


# ---------------------------------------------------------------- memory
class Memory:
    def __init__(self, log=print):
        self.log = log
        self.provider = (env_first("VECTOR_DB_PROVIDER") or "qdrant").lower()
        self.ready, self.where, self.error, self.model = False, "", "", ""
        self.counts = {name: 0 for name in COLLECTIONS}
        self.jobs: queue.Queue = queue.Queue()
        self.waiting: list[tuple] = []  # saves that could not be written yet
        self.known: dict[tuple, str] = {}  # (symbol, side, account) -> summary
        self.db = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # ---- called from any thread
    def start(self) -> None:
        if self.provider == "off":
            self.error = "Turned off in .env"
            return
        self._thread = threading.Thread(target=self._work, name="memory", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(8)

    def status(self) -> dict:
        return {"ready": self.ready, "where": self.where, "error": self.error, "model": self.model, "counts": self.counts}

    def save(self, collection: str, key: str, text: str, payload: dict | None = None) -> None:
        """Queue one entry. The same key is stored only once."""
        if self.provider != "off":
            self.jobs.put(("save", collection, key, text, {**(payload or {}), "text": text, "time": int((payload or {}).get("time") or time.time())}))

    def save_trade(self, trade: dict) -> None:
        self.save("trade_journal", f"{trade['account']}:{trade['ticket']}", trade_text(trade), trade)

    def recall(self, symbol: str, side: str, account: str) -> str | None:
        """What happened on similar trades before. None while the memory is not ready."""
        return self.known.get((symbol, side, account), f"No past {symbol} {side} trades yet") if self.ready else None

    def ask(self, question: str, account: str) -> dict:
        if not self.ready:
            raise ValueError(self.error or "The memory is still starting. Try again in a moment.")
        future: Future = Future()
        self.jobs.put(("ask", question, account, future))
        return future.result(timeout=20)

    # ---- worker thread
    def _work(self) -> None:
        pending = data_dir() / "memory_pending.json"
        try:
            self.waiting = [tuple(row) for row in json.loads(pending.read_text(encoding="utf-8"))]
        except (OSError, ValueError):
            pass
        retry = 0.0
        while not self._stop.is_set():
            if not self.ready and time.time() > retry:
                try:
                    self._open()
                except Exception as exc:
                    self.error = f"Memory is not available: {type(exc).__name__}: {str(exc)[:160]}"
                    self.log("WARN", f"{self.error}. Trying again in 60 seconds.")
                    retry = time.time() + 60
            if self.ready and self.waiting:
                rows, self.waiting = self.waiting, []
                self._save(rows)
            try:
                jobs = [self.jobs.get(timeout=0.3)]
            except queue.Empty:
                continue
            while jobs[-1][0] == "save" and not self.jobs.empty():
                jobs.append(self.jobs.get())
            self._save([j for j in jobs if j[0] == "save"])
            job = jobs[-1]
            try:
                if job[0] == "ask":
                    job[3].set_result(self._ask(job[1], job[2]))
            except Exception as exc:
                self._lost(exc)
                if job[0] == "ask":
                    job[3].set_exception(ValueError("The memory did not answer. Try again in a moment."))
        while not self.jobs.empty():
            job = self.jobs.get()
            if job[0] == "save":
                self.waiting.append(job)
        if self.waiting:
            pending.write_text(json.dumps(self.waiting), encoding="utf-8")
        else:
            pending.unlink(missing_ok=True)
        if self.ready:
            self.db.close()

    def _lost(self, exc: Exception) -> None:
        self.ready, self.error = False, f"Memory lost its database: {type(exc).__name__}"
        self.log("WARN", self.error)

    def _open(self) -> None:
        from qdrant_client import QdrantClient, models
        self.q = models
        if not self.model:
            key = env_first("EMBEDDING_API_KEY")
            self.embed = ApiEmbedder(key) if key else LocalEmbedder(env_first("EMBEDDING_MODEL") or "all-MiniLM-L6-v2")
            self.size, self.model = len(self.embed(["size"])[0]), self.embed.name
        if self.db is not None:
            self.db.close()
        self.db = None
        if self.provider == "qdrant":
            url = env_first("QDRANT_URL") or "http://localhost:6333"
            try:
                db = QdrantClient(url=url, api_key=env_first("QDRANT_API_KEY") or None, timeout=4, check_compatibility=False)
                db.get_collections()
                self.db, self.where = db, f"Qdrant server {url}"
            except Exception:
                self.log("INFO", f"No Qdrant server at {url}, using the built-in Qdrant (data/qdrant)")
        if self.db is None:
            self.db, self.where = QdrantClient(path=str(data_dir() / "qdrant")), "Built-in Qdrant"
        for name in COLLECTIONS:
            if not self.db.collection_exists(self._name(name)):
                self.db.create_collection(self._name(name), vectors_config=models.VectorParams(size=self.size, distance=models.Distance.COSINE))
        self._count()
        points, _ = self.db.scroll(self._name("trade_journal"), limit=5000, with_payload=["symbol", "side", "account"])
        for key in {(p.payload["symbol"], p.payload["side"], p.payload["account"]) for p in points}:
            self._recall(key)
        self.ready, self.error = True, ""
        self.log("INFO", f"Memory ready: {self.where}, {self.model}, {self.counts['trade_journal']} past trades")

    def _name(self, collection: str) -> str:
        return collection if self.size == 384 else f"{collection}_{self.size}"  # another model needs its own collection

    def _count(self) -> None:
        self.counts = {name: self.db.count(self._name(name)).count for name in COLLECTIONS}

    def _save(self, rows: list[tuple]) -> None:
        if not rows:
            return
        if not self.ready:
            self.waiting += rows
            return
        try:
            for name in COLLECTIONS:
                mine = {str(uuid.uuid5(uuid.NAMESPACE_URL, f"astra:{r[1]}:{r[2]}")): r for r in rows if r[1] == name}
                if not mine:
                    continue
                known = {str(p.id) for p in self.db.retrieve(self._name(name), list(mine), with_payload=False)}
                fresh = {k: r for k, r in mine.items() if k not in known}
                if fresh:
                    vectors = self.embed([r[3] for r in fresh.values()])
                    self.db.upsert(self._name(name), [self.q.PointStruct(id=k, vector=v, payload=r[4]) for (k, r), v in zip(fresh.items(), vectors)])
                    if name == "trade_journal":
                        for key in {(r[4]["symbol"], r[4]["side"], r[4]["account"]) for r in fresh.values()}:
                            self._recall(key)
            self._count()
        except Exception as exc:
            self.waiting += rows
            self._lost(exc)

    def _where(self, **fields):
        return self.q.Filter(must=[self.q.FieldCondition(key=k, match=self.q.MatchValue(value=v)) for k, v in fields.items()])

    def _recall(self, key: tuple) -> None:
        symbol, side, account = key
        vector = self.embed([f"{side} {symbol} using the fast momentum strategy"])[0]
        found = self.db.query_points(self._name("trade_journal"), query=vector, limit=50, with_payload=True,
                                     query_filter=self._where(symbol=symbol, side=side, account=account)).points
        rows = [p.payload for p in found]
        self.known[key] = f"Found {len(rows)} past {symbol} {side} trades like this: {summary(rows)}"

    def _ask(self, question: str, account: str) -> dict:
        if not self.ready:
            raise ValueError("not ready")
        vector = self.embed([question])[0]
        matches = []
        for name in COLLECTIONS:
            only = self._where(account=account) if name == "trade_journal" else None
            for p in self.db.query_points(self._name(name), query=vector, limit=6, with_payload=True, query_filter=only).points:
                if p.score > 0.2:
                    matches.append({"kind": name, "score": round(p.score, 2), "text": p.payload["text"], "time": p.payload["time"], "profit": p.payload.get("profit")})
        matches.sort(key=lambda m: -m["score"])
        matches = list({m["text"]: m for m in reversed(matches)}.values())[::-1]  # trades of one basket read the same
        return {"answer": self._answer(question, account), "matches": matches[:10]}

    def _answer(self, question: str, account: str) -> str:
        """Plain numbers from the saved trades of the market named in the question."""
        points, _ = self.db.scroll(self._name("trade_journal"), scroll_filter=self._where(account=account), limit=5000, with_payload=True)
        rows, words = [p.payload for p in points], set(re.findall(r"[a-z0-9.]{3,}", question.lower()))
        if not rows:
            return "No trades are saved yet for this kind of account."

        def named(r: dict) -> bool:
            names = {r["symbol"].lower(), *re.findall(r"[a-z]{4,}", (r.get("name") or "").lower())} - {"dollar", "corp", "inc", "company", "versus"}
            return bool(names & words)
        mine = [r for r in rows if named(r)]
        about = ", ".join(sorted({r["symbol"] for r in mine})) if mine else "All markets"
        groups: dict[str, list[dict]] = {}
        for r in mine or rows:
            groups.setdefault(r["strategy"], []).append(r)
        order = sorted(groups.items(), key=lambda g: -sum(r["profit"] for r in g[1]) / len(g[1]))
        text = f"{about}: " + "; ".join(f"{name}, {len(g)} trades, {summary(g)}" for name, g in order[:4]) + "."
        return text + (" That is too few trades to be sure." if len(mine or rows) < 30 else "")
