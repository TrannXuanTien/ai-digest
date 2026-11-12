"""Client for FPT AI Factory (OpenAI-style API): embeddings and chat.

Configuration comes from environment variables so no secret is ever in the code:
  FPT_API_KEY       required (the key from the FPT marketplace)
  FPT_BASE_URL      default https://mkp-api.fptcloud.com
  FPT_API_PREFIX    default /v1      (path placed before /embeddings and /chat/completions)
  FPT_CHAT_MODEL    default DeepSeek-V4.1-Flash
  FPT_EMBED_MODEL   default multilingual-e5-large
  FPT_CHAT_THINKING default off     (on lets the model reason before answering: about 40% more
                                     output tokens, for scores within about half a point)
Run `python build.py --selftest` once to confirm the paths and model names are right.
"""
import json
import os
import time
import urllib.error

from .util import fetch


class FPTError(Exception):
    pass


class FPT:
    def __init__(self, api_key, base_url, chat_model, embed_model, prefix="/v1", thinking=False):
        self.key = api_key
        self.thinking = thinking
        self.base = base_url.rstrip("/")
        self.prefix = prefix if prefix.startswith("/") or not prefix else "/" + prefix
        self.chat_model = chat_model
        self.embed_model = embed_model

    @classmethod
    def from_env(cls):
        key = os.getenv("FPT_API_KEY") or os.getenv("API_KEY")
        if not key:
            return None
        return cls(
            key,
            os.getenv("FPT_BASE_URL", "https://mkp-api.fptcloud.com"),
            os.getenv("FPT_CHAT_MODEL", "DeepSeek-V4.1-Flash"),
            os.getenv("FPT_EMBED_MODEL", "multilingual-e5-large"),
            os.getenv("FPT_API_PREFIX", "/v1"),
            os.getenv("FPT_CHAT_THINKING", "off") == "on",
        )

    def _post(self, path, payload, timeout):
        url = self.base + self.prefix + path
        try:
            raw = fetch(url, timeout=timeout, data=json.dumps(payload).encode(),
                        headers={"Authorization": f"Bearer {self.key}",
                                 "Content-Type": "application/json"})
        except urllib.error.HTTPError as e:
            try:
                detail = e.read()[:300].decode("utf-8", "replace")
            except Exception:
                detail = ""
            raise FPTError(f"HTTP {e.code} from {self.prefix}{path}: {detail}") from None
        except Exception as e:
            raise FPTError(f"{type(e).__name__} calling {self.prefix}{path}: {e}") from None
        try:
            return json.loads(raw)
        except ValueError:
            raise FPTError(f"non-JSON response from {self.prefix}{path}") from None

    def embed(self, texts, kind="passage", batch=32):
        """kind='query' for search/interest text, 'passage' for documents (the E5 convention)."""
        prefix = "query: " if kind == "query" else "passage: "
        out = []
        for i in range(0, len(texts), batch):
            chunk = [prefix + t for t in texts[i:i + batch]]
            data = self._post("/embeddings", {"model": self.embed_model, "input": chunk}, 90)
            rows = sorted(data.get("data") or [], key=lambda r: r.get("index", 0))
            if len(rows) != len(chunk) or not all(r.get("embedding") for r in rows):
                raise FPTError("embedding response has the wrong number of vectors")
            out.extend(r["embedding"] for r in rows)
        return out

    def chat(self, system, user, max_tokens=2500):
        data = self._post("/chat/completions", {
            "model": self.chat_model, "temperature": 0, "max_tokens": max_tokens,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            **({} if self.thinking else {"thinking": {"type": "disabled"}}),
        }, 180)
        try:
            return data["choices"][0]["message"]["content"] or ""
        except (KeyError, IndexError, TypeError):
            raise FPTError("chat response has no message content") from None


def selftest(fpt):
    """Tiny live check; prints what worked and what did not (never prints the key)."""
    ok = True
    try:
        v = fpt.embed(["retrieval augmented generation", "cooking pasta"], "query")
        print(f"embeddings OK  model={fpt.embed_model}  dims={len(v[0])}")
    except FPTError as e:
        ok = False
        print("embeddings FAILED:", e)
    try:
        t0 = time.time()
        r = fpt.chat("You are a terse assistant.", "Reply with the single word: ok", 10)
        print(f"chat OK        model={fpt.chat_model}  reply={r.strip()[:40]!r}  ({time.time() - t0:.1f}s)")
    except FPTError as e:
        ok = False
        print("chat FAILED:", e)
    return ok
