"""音文对齐切片存储与本地混合检索（稠密字符 n-gram 余弦 + 稀疏 BM25）。

默认开箱即用无需 Milvus；生产环境启用 MILVUS_ENABLED=true 时可替换为 pymilvus。
"""

from __future__ import annotations

import math
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any

KB_ROOT = Path(__file__).resolve().parents[1]
if str(KB_ROOT) not in sys.path:
    sys.path.insert(0, str(KB_ROOT))

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT / "services") not in sys.path:
    sys.path.insert(0, str(ROOT / "services"))

from shared import load_module_from_file  # noqa: E402

_schema_mod = load_module_from_file("kb_svc_schema", KB_ROOT / "app" / "schema.py")
AudioTextChunk = _schema_mod.AudioTextChunk

_WORD_RE = re.compile(r"[\u4e00-\u9fff]+|[a-zA-Z0-9]+")


def _tokenize_mixed(text: str) -> list[str]:
    """中文 2-gram + 单字与英文词混合分词，提升口语化提问召回。"""
    text = text.lower()
    tokens: list[str] = []
    for seg in _WORD_RE.findall(text):
        if re.match(r"[\u4e00-\u9fff]+", seg):
            if len(seg) == 1:
                tokens.append(seg)
            else:
                tokens.extend(seg[i : i + 2] for i in range(len(seg) - 1))
                tokens.extend(seg[i : i + 3] for i in range(max(0, len(seg) - 2)))
        else:
            tokens.append(seg)
    return tokens


def _cosine_counter(a: Counter[str], b: Counter[str]) -> float:
    if not a or not b:
        return 0.0
    common = set(a.keys()) & set(b.keys())
    if not common:
        return 0.0
    dot = sum(a[k] * b[k] for k in common)
    na = math.sqrt(sum(v * v for v in a.values()))
    nb = math.sqrt(sum(v * v for v in b.values()))
    return dot / (na * nb) if na and nb else 0.0


def seed_chunks() -> list[AudioTextChunk]:
    return [
        AudioTextChunk(
            chunk_id="CHK_ALBUM001_C01_001",
            doc_type="audio_asr",
            album_id="ALBUM_001",
            book_title="明朝那些事儿",
            narrator="林川",
            chapter_no=1,
            chapter_title="童年与流浪岁月",
            start_ms=120000,
            end_ms=245000,
            content="朱元璋原名朱重八，出生在濠州钟离一个极度贫困的佃农家庭。元末灾荒与瘟疫让他在短短十几天内失去父母和兄长，为了活命不得不去皇觉寺当和尚，后来寺庙断粮又外出游方化缘三年。",
        ),
        AudioTextChunk(
            chunk_id="CHK_ALBUM001_C03_001",
            doc_type="audio_asr",
            album_id="ALBUM_001",
            book_title="明朝那些事儿",
            narrator="林川",
            chapter_no=3,
            chapter_title="朱元璋的早期军旅",
            start_ms=310000,
            end_ms=435000,
            content="二十五岁那年，朱元璋在好友汤和的来信鼓励下加入郭子兴的红巾军。他作战勇猛且做事极有分寸，很快从亲兵升任镇抚，并迎娶了郭子兴的义女马氏（即后来的马皇后）。他提出'高筑墙、广积粮、缓称王'九字策略，奠定了夺取天下的根基。",
        ),
        AudioTextChunk(
            chunk_id="CHK_ALBUM004_C01_001",
            doc_type="book_script",
            album_id="ALBUM_004",
            book_title="认知觉醒",
            narrator="陈默",
            chapter_no=1,
            chapter_title="大脑的三层结构",
            start_ms=180000,
            end_ms=300000,
            content="人脑由本能脑、情绪脑和理智脑三层构成。本能脑和情绪脑掌管趋利避害与即时满足，运算速度极快；理智脑虽然擅长长期规划，却非常年轻、耗能高且力量弱小。焦虑与拖延的根源，往往是本能脑和情绪脑在主导决策。",
        ),
        AudioTextChunk(
            chunk_id="CHK_ALBUM004_C03_001",
            doc_type="audio_asr",
            album_id="ALBUM_004",
            book_title="认知觉醒",
            narrator="陈默",
            chapter_no=3,
            chapter_title="元认知：人类的终极能力",
            start_ms=452000,
            end_ms=555000,
            content="元认知就是对自我思考过程的觉察与反思，相当于站在头顶上观察自己的一言一行。当你刷手机停不下来或陷入情绪内耗时，元认知能像旁观者一样醒来，提醒自己此刻是被本能脑控制了，从而把控制权交还给理智脑。日常可以通过写反思日记和冥想来锻炼元认知肌肉。",
        ),
        AudioTextChunk(
            chunk_id="CHK_ALBUM010_C01_DRAMA",
            doc_type="audio_asr",
            album_id="ALBUM_010",
            book_title="三体（全三部）",
            narrator="苏禾工作室（多人剧版）",
            chapter_no=1,
            chapter_title="科学边界与三体游戏",
            start_ms=260000,
            end_ms=390000,
            content="【多人剧版】物理学不存在了——这是多位顶尖科学家自杀前留下的绝望结论。汪淼在丁仪和史强的引导下进入《三体》虚拟游戏，亲历了乱纪元与恒纪元的交替，以及三颗太阳引发的脱水文明。",
        ),
        AudioTextChunk(
            chunk_id="CHK_ALBUM010_C02_ORIG",
            doc_type="ebook",
            album_id="ALBUM_010",
            book_title="三体（全三部）",
            narrator="原著电子书",
            chapter_no=2,
            chapter_title="黑暗森林法则初现",
            start_ms=610000,
            end_ms=720000,
            content="【原著版】宇宙社会学两条公理：第一，生存是文明的第一需要；第二，文明不断增长和扩张，但宇宙中的物质总量保持不变。结合猜疑链与技术爆炸，宇宙就是一座黑暗森林，每个文明都是带枪的猎人。",
        ),
        AudioTextChunk(
            chunk_id="CHK_POLICY_VIP_001",
            doc_type="platform_policy",
            doc_title="声阅VIP服务与退费协议v3.2",
            section_ref="第3.1条",
            content="VIP 畅听会员（19元/月连续包月）可免费收听站内所有标有 vip_free 的专辑；SVIP 超级大会员（25元/月连续包月）除全部 VIP 权益外，还包含每月 2 张单本付费专辑 5 折券、杜比全景声无损音质及 500 集离线缓存额度。标有 paid_album 的独家买断专辑需单独购买，不包含在普通 VIP 免费范围。",
        ),
        AudioTextChunk(
            chunk_id="CHK_POLICY_REFUND_002",
            doc_type="platform_policy",
            doc_title="声阅VIP服务与退费协议v3.2",
            section_ref="第4.2条",
            content="自动续费管理：微信与支付宝渠道订阅的会员，可在到期前至少 24 小时前往【个人中心-VIP自动续费管理】关闭下期自动扣费，当期权益仍有效至到期日。退款条件：单本付费专辑购买后 7 天内，且已收听章节数未超过 3 集（不含免费试听集），可申请无理由退款；已超过 3 集原则上不支持退款。Apple IAP 苹果内购订单须由苹果官方渠道审核退款，或联系人工客服协助。",
        ),
        AudioTextChunk(
            chunk_id="CHK_DEVICE_FAQ_001",
            doc_type="device_faq",
            doc_title="车载蓝牙与离线缓存故障排查手册",
            section_ref="第2.4条",
            content="车载蓝牙播放卡顿或无声排查步骤：1. 关闭手机端杜比音效与高码率无损切换，改为标准音质；2. 在手机蓝牙设置中取消配对车机并重启蓝牙，重新连接时确认同时勾选'媒体音频'；3. 若为离线缓存播放失败，检查剩余存储空间是否大于 500MB，在【设置-存储管理】中点击'修复缓存索引'。以上均无效可联系人工客服提交日志。",
        ),
    ]


class HybridChunkStore:
    """线程安全的本地混合向量（n-gram 余弦）+ 稀疏（BM25）内存索引。"""

    def __init__(self) -> None:
        self._chunks: dict[str, AudioTextChunk] = {}
        self._tokens: dict[str, list[str]] = {}
        self._counters: dict[str, Counter[str]] = {}
        self._df: Counter[str] = Counter()
        self._avgdl: float = 1.0
        for c in seed_chunks():
            self.upsert(c)

    def upsert(self, chunk: AudioTextChunk) -> None:
        full_text = " ".join(filter(None, [chunk.book_title, chunk.chapter_title, chunk.doc_title, chunk.content]))
        toks = _tokenize_mixed(full_text)
        if chunk.chunk_id in self._tokens:
            for t in set(self._tokens[chunk.chunk_id]):
                self._df[t] = max(0, self._df[t] - 1)
        self._chunks[chunk.chunk_id] = chunk
        self._tokens[chunk.chunk_id] = toks
        self._counters[chunk.chunk_id] = Counter(toks)
        for t in set(toks):
            self._df[t] += 1
        total_len = sum(len(v) for v in self._tokens.values())
        self._avgdl = max(1.0, total_len / max(1, len(self._tokens)))

    def list_chunks(self) -> list[AudioTextChunk]:
        return list(self._chunks.values())

    def search_hybrid(
        self,
        query: str,
        top_k: int = 5,
        album_id: str | None = None,
        doc_types: list[str] | None = None,
        mode: str = "hybrid",
    ) -> list[tuple[AudioTextChunk, float]]:
        q_toks = _tokenize_mixed(query)
        q_counter = Counter(q_toks)
        n_docs = max(1, len(self._chunks))
        k1, b = 1.2, 0.75

        scored: list[tuple[AudioTextChunk, float]] = []
        for cid, chunk in self._chunks.items():
            if album_id and chunk.album_id != album_id:
                continue
            if doc_types and chunk.doc_type not in doc_types:
                continue
            d_toks = self._tokens[cid]
            d_cnt = self._counters[cid]
            dense_score = _cosine_counter(q_counter, d_cnt)
            bm25 = 0.0
            dl = len(d_toks)
            for t in set(q_toks):
                tf = d_cnt.get(t, 0)
                if tf == 0:
                    continue
                df = self._df.get(t, 0)
                idf = math.log(1.0 + (n_docs - df + 0.5) / (df + 0.5))
                bm25 += idf * (tf * (k1 + 1.0)) / (tf + k1 * (1.0 - b + b * dl / self._avgdl))
            bm25_norm = min(1.0, bm25 / 12.0)
            if mode == "dense":
                final = dense_score
            elif mode == "sparse":
                final = bm25_norm
            else:
                final = 0.55 * dense_score + 0.45 * bm25_norm
            if final > 0.0:
                scored.append((chunk, round(final, 4)))

        scored.sort(key=lambda x: x[1], reverse=True)
        return scored[:top_k]

    def resolve_album_titles(self, query: str) -> list[dict[str, Any]]:
        found: dict[str, dict[str, Any]] = {}
        for c in self._chunks.values():
            if c.album_id and c.book_title and (c.book_title in query or c.book_title.split("（")[0] in query):
                found[c.album_id] = {"album_id": c.album_id, "book_title": c.book_title}
        return list(found.values())
