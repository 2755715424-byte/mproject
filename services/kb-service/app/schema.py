"""听书音文知识库（Milvus）Chunk 元数据与引用锚点 Schema。"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

DocType = Literal[
    "audio_asr",
    "book_script",
    "ebook",
    "platform_policy",
    "device_faq",
]


def format_ms_to_mmss(ms: int) -> str:
    total_seconds = max(0, ms // 1000)
    minutes, seconds = divmod(total_seconds, 60)
    return f"{minutes:02d}:{seconds:02d}"


class AudioTextChunk(BaseModel):
    """存入 Milvus 的音文对齐切片元数据模型。"""

    chunk_id: str = Field(..., description="切片唯一ID，如 CHK_ALBUM001_C03_004")
    doc_type: DocType = Field(..., description="知识类型")
    album_id: str | None = Field(default=None, description="关联专辑ID，平台规则可为空")
    book_title: str | None = Field(default=None, description="书籍/专辑标题")
    narrator: str | None = Field(default=None, description="演播主播/团队")
    chapter_no: int | None = Field(default=None, ge=1, description="集数/章节号")
    chapter_title: str | None = Field(default=None, description="章节标题")
    start_ms: int | None = Field(default=None, ge=0, description="音频起始毫秒")
    end_ms: int | None = Field(default=None, ge=0, description="音频结束毫秒")
    doc_title: str | None = Field(default=None, description="规则/FAQ 文档名")
    section_ref: str | None = Field(default=None, description="制度条款编号")
    content: str = Field(..., min_length=1, description="切片正文")
    score: float | None = Field(default=None, description="Rerank 得分")

    def build_source_label(self, index: int) -> str:
        """生成标准化引用编号供答案生成与校验器核对。"""
        if self.doc_type in ("audio_asr", "book_script") and self.book_title and self.chapter_no:
            ts = ""
            if self.start_ms is not None and self.end_ms is not None:
                ts = f" {format_ms_to_mmss(self.start_ms)}-{format_ms_to_mmss(self.end_ms)}"
            return f"[S{index} | 专辑:《{self.book_title}》| 第{self.chapter_no}集{ts}]"
        title = self.doc_title or self.book_title or self.doc_type
        sec = f" {self.section_ref}" if self.section_ref else ""
        return f"[S{index} | 文档:《{title}》{sec}]"
