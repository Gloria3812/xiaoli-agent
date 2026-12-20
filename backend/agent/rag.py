"""
RAG 个人知识库 —— 文本分块 + 语义向量检索（智谱 embedding-2）

RAG = Retrieval-Augmented Generation（检索增强生成），拆两步理解：
    1. 检索（Retrieval）：从你的资料里找出和问题"语义最接近"的几段
    2. 增强生成（Augmented Generation）：把这些片段连同问题喂给模型，
       让模型"照着资料回答"，而不是凭记忆瞎编

这一版是"真向量"检索（对齐老师范式），和旧版关键词检索的区别：
    - 旧版：把问题里的关键词拿去和每段"对暗号"，命中越多分越高
      （"苹果"和"水果"是两个词，即使说的是同一件事，也匹配不上）
    - 新版：先用智谱 embedding-2 把文字变成 1024 维向量，
      再算"语义距离"（余弦相似度），"苹果"和"水果"也能对上

流程：Load（读文件）→ Chunk（切块）→ Embed（向量化）→ Store（存好）
      → Search（算相似度）→ 喂给 LLM

容错：智谱余额不足 / 网络故障时，自动降级回"关键词检索"，助手仍可用。
启动时自动加载 knowledge/ 目录下的所有 .txt 文件。
"""

import os
import re

import requests
import numpy as np
from .runtime import count

from .config import (
    KB_DIR,
    EMBED_API_KEY, EMBED_API_URL, EMBED_MODEL, EMBED_DIM,
    CHUNK_SIZE, CHUNK_OVERLAP, TOP_K_RETRIEVAL,
)


class RAGKnowledge:
    """个人知识库：加载 / 分块 / 向量化 / 检索 / 添加"""

    def __init__(self, kb_dir: str = KB_DIR, chunk_size: int = CHUNK_SIZE):
        self.kb_dir = kb_dir
        self.chunk_size = chunk_size
        self.memory = None
        self.loaded = False
        self.chunks: list[dict] = []      # [{"id","text","source","chunk_idx"}, ...]
        self.vectors: np.ndarray = None   # 形状 [n_chunks, EMBED_DIM]
        self.embed_ok = True              # embedding 服务是否可用（余额不足会置 False）
        os.makedirs(self.kb_dir, exist_ok=True)

    # ----------------------------------------------------------
    # Load：读文件
    # ----------------------------------------------------------
    def _read_file(self, path: str) -> str:
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                return f.read()
        except Exception:
            return ""

    # ----------------------------------------------------------
    # Chunk：切块（相邻块重叠 CHUNK_OVERLAP 字，避免语义被切断）
    # ----------------------------------------------------------
    def _chunk_text(self, text: str) -> list[str]:
        chunks: list[str] = []
        current = ""
        for para in text.split("\n\n"):
            para = para.strip()
            if not para:
                continue
            if len(current) + len(para) < self.chunk_size:
                current += para + "\n\n"
            else:
                if current.strip():
                    chunks.append(current.strip())
                current = para + "\n\n"
                # 特别长的一段，硬切成带重叠的小块
                while len(current) > self.chunk_size * 2:
                    chunks.append(current[: self.chunk_size].strip())
                    current = current[self.chunk_size - CHUNK_OVERLAP:]
        if current.strip():
            chunks.append(current.strip())
        return chunks

    # ----------------------------------------------------------
    # Embed：调用智谱 embedding-3 把文字变成向量
    # ----------------------------------------------------------
    def _embed(self, texts: list[str]) -> tuple[np.ndarray, bool]:
        """返回 (向量矩阵 [n, EMBED_DIM], 是否全部成功)。

        单个失败时那一行填全 0，并向 ok 传回 False（让上层决定是否降级）。
        """
        rows = []
        ok = True
        for text in texts:
            try:
                count("embedding")
                resp = requests.post(
                    EMBED_API_URL,
                    headers={
                        "Authorization": f"Bearer {EMBED_API_KEY}",
                        "Content-Type": "application/json",
                    },
                    json={"model": EMBED_MODEL, "input": text, "dimensions": EMBED_DIM},
                    timeout=30,
                )
                if resp.status_code != 200:
                    raise RuntimeError(f"HTTP {resp.status_code}: {resp.text[:120]}")
                rows.append(resp.json()["data"][0]["embedding"])
            except Exception as e:
                count("embedding_failed")
                print(f"⚠️ embedding 失败（已降级为关键词检索）：{type(e).__name__}")
                rows.append([0.0] * EMBED_DIM)
                ok = False
        return np.array(rows, dtype=np.float32), ok

    # ----------------------------------------------------------
    # Store：把切好的块和向量存进内存
    # ----------------------------------------------------------
    def _store(self, chunks: list[str], vectors: np.ndarray, source: str):
        if not len(vectors):
            return
        for i, chunk in enumerate(chunks):
            self.chunks.append({
                "id": len(self.chunks),
                "text": chunk,
                "source": source,
                "chunk_idx": i,
            })
        if self.vectors is None:
            self.vectors = vectors
        else:
            self.vectors = np.vstack([self.vectors, vectors])

    # ----------------------------------------------------------
    # 加载：启动时读 knowledge/ 下所有 .txt 并向量化
    # ----------------------------------------------------------
    def auto_load(self) -> int:
        if self.loaded or not os.path.isdir(self.kb_dir):
            return 0
        loaded = 0
        for fn in sorted(os.listdir(self.kb_dir)):
            if not fn.endswith(".txt") or fn.casefold() == "memory.txt":
                continue
            path = os.path.join(self.kb_dir, fn)
            text = self._read_file(path)
            if not text.strip():
                continue
            chunks = self._chunk_text(text)
            vectors, ok = self._embed(chunks)
            if not ok:
                self.embed_ok = False
            self._store(chunks, vectors, fn)
            loaded += 1
        self.loaded = True
        return loaded

    # ----------------------------------------------------------
    # 添加：把一段文本加进知识库（写盘 + 向量化，重启不丢）
    # ----------------------------------------------------------
    def add_text(self, content: str, source: str = "manual") -> str:
        self.auto_load()
        content = (content or "").strip()
        if not content:
            return "内容为空，未添加"
        if source.strip().casefold() == "memory" or re.search(r"[/\\:]", source):
            return "请使用独立的笔记名称，memory 为旧版记忆保留名"
        # 写进 knowledge/{source}.txt，下次启动 auto_load 会重新加载
        path = os.path.join(self.kb_dir, f"{source}.txt")
        with open(path, "a", encoding="utf-8") as f:
            f.write(content + "\n\n")
        # 切块 + 向量化 + 存入内存（本次运行立刻可搜到）
        chunks = self._chunk_text(content)
        vectors, ok = self._embed(chunks)
        if not ok:
            self.embed_ok = False
        self._store(chunks, vectors, f"{source}.txt")
        return f"已加入知识库（来源 {source}，{len(chunks)} 个片段）"

    # ----------------------------------------------------------
    # Search：语义检索（embedding 不可用时降级为关键词检索）
    # ----------------------------------------------------------
    def search(self, query: str, top_k: int = TOP_K_RETRIEVAL) -> list[dict]:
        self.auto_load()
        docs = self._documents(query, top_k)
        # 独立文档沿用向量检索。记忆从当前快照实时匹配，不复用旧向量、也不重传历史记录。
        if not self.memory:
            return docs
        hits = []
        for m in self.memory.memories:
            score = self._keyword_score(query, m["content"])
            if score:
                hits.append((score, {"source": "长期记忆", "id": m["id"], "text": m["content"]}))
        hits.sort(key=lambda hit: -hit[0])
        matched = [h for _, h in hits]
        return (matched[:1] + docs + matched[1:])[:top_k]

    def _documents(self, query, top_k):
        if not self.chunks:
            return []
        # embedding 服务不可用（余额不足/网络故障）→ 降级
        if not self.embed_ok or self.vectors is None:
            return self._keyword_search(query, top_k)

        q_vec, ok = self._embed([query])
        if not ok:
            self.embed_ok = False
            return self._keyword_search(query, top_k)

        # 余弦相似度：两个向量夹角越小越"像"
        q_vec = q_vec[0]
        denom = np.linalg.norm(self.vectors, axis=1) * np.linalg.norm(q_vec) + 1e-8
        sims = np.dot(self.vectors, q_vec) / denom
        top = np.argsort(sims)[-top_k:][::-1]
        results = []
        for idx in top:
            chunk = self.chunks[idx]
            results.append({**chunk, "score": round(float(sims[idx]), 4)})
        return results

    def _keyword_search(self, query: str, top_k: int) -> list[dict]:
        """降级方案：旧版关键词打分（中文 2 字切 + 英文/数字按空格切）"""
        scored = []
        for chunk in self.chunks:
            score = self._keyword_score(query, chunk["text"])
            if score > 0:
                scored.append((score, chunk))
        scored.sort(key=lambda x: x[0], reverse=True)
        return [c for _, c in scored[:top_k]]

    def _keyword_score(self, query: str, text: str) -> int:
        q = query.strip().lower()
        text = text.lower()
        score = 0
        for word in q.split():
            if word.isalnum():
                score += text.count(word) * 3
        chinese = re.sub(r"[^一-鿿]", "", query)
        for i in range(len(chinese) - 1):
            score += text.count(chinese[i:i + 2])
        return score

    def search_formatted(self, query: str, top_k: int = TOP_K_RETRIEVAL) -> str:
        """检索并把结果格式化成一段文本，供工具返回给模型"""
        hits = self.search(query, top_k)
        if not hits:
            return "知识库中没有找到相关内容"
        lines = [f"从个人知识库检索到 {len(hits)} 段相关内容："]
        for i, chunk in enumerate(hits, 1):
            score = f"，相似度 {chunk['score']}" if chunk.get("score") is not None else ""
            lines.append(f"--- 片段 {i}（来源 {chunk['source']}{score}）---\n{chunk['text']}")
        return "\n\n".join(lines)

    # ----------------------------------------------------------
    # 状态 / 清空
    # ----------------------------------------------------------
    def status(self) -> str:
        count = len(self.memory.memories) if self.memory else 0
        if not self.loaded and os.path.isdir(self.kb_dir):
            if any(n.endswith(".txt") and n.casefold() != "memory.txt" for n in os.listdir(self.kb_dir)):
                return f"{count} 条实时记忆，独立文档可检索（按需加载）"
        if not self.chunks and not count:
            return "知识库为空（把 .txt 放进 knowledge/ 目录，或用 kb_add 添加）"
        sources = sorted(set(c["source"] for c in self.chunks))
        mode = "向量检索" if self.embed_ok else "关键词检索(embedding 不可用)"
        return f"{count} 条实时记忆，{len(self.chunks)} 个片段，来源：{', '.join(sources)}（{mode}）"

    def clear(self):
        self.chunks = []
        self.vectors = None
        self.embed_ok = True


# 全局实例（整个程序共用一个知识库）
kb = RAGKnowledge()
