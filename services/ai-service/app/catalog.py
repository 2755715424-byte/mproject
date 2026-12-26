"""听书领域技能目录（SKILL_CATALOG）与页面动作白名单（ACTION_CATALOG）。

映射自电商小二 ai-service 的 rule 模块，坚持「AI 只读不写，写操作由用户确认跳转执行」。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

SkillCode = Literal[
    "book_companion",
    "book_discovery",
    "membership_billing",
    "refund_after_sale",
    "device_playback",
    "personal_stats",
]

ActionCode = Literal[
    "jump_audio_timestamp",
    "cancel_auto_renew",
    "apply_refund",
    "subscribe_album",
]


@dataclass(frozen=True)
class SkillSpec:
    code: SkillCode
    description: str
    tools: tuple[str, ...]
    downstream: str
    guidance: str


@dataclass(frozen=True)
class ActionSpec:
    code: ActionCode
    label: str
    description: str
    href_template: str
    required_tool: str
    allowed_statuses: tuple[str, ...]


SKILL_CATALOG: dict[SkillCode, SkillSpec] = {
    "book_companion": SkillSpec(
        code="book_companion",
        description="书籍内容伴读、概念答疑、跨章节观点对比与原音频片段定位。",
        tools=("search_book_rag", "get_chapter_outline"),
        downstream="kb-service",
        guidance="必须基于音文 RAG 返回片段作答并标注 [Sx] 来源与集数/时间戳；无依据时如实拒答。",
    ),
    "book_discovery": SkillSpec(
        code="book_discovery",
        description="选书找书、演播版本对比（单播/多人剧/AI朗读）、专辑详情与试听权益。",
        tools=("search_albums", "get_album_detail"),
        downstream="audiobook-service",
        guidance="需明确区分同名专辑的不同演播版本与收费模式（vip_free/paid_album/freemium）。",
    ),
    "membership_billing": SkillSpec(
        code="membership_billing",
        description="VIP/SVIP 权益查询、自动续费状态、听书币账单与历史订单。",
        tools=("get_subscription", "list_orders", "get_order"),
        downstream="audiobook-service",
        guidance="回答前必须调用业务工具核实；取消自动续费仅能返回 cancel_auto_renew 页面动作入口。",
    ),
    "refund_after_sale": SkillSpec(
        code="refund_after_sale",
        description="误扣费退款、版权下架补偿申请进度查询与退款页面引导。",
        tools=("get_order", "list_after_sales"),
        downstream="audiobook-service",
        guidance="不得承诺已执行退款或保证全额退；Apple IAP 扣费争议或高情绪投诉需转人工。",
    ),
    "device_playback": SkillSpec(
        code="device_playback",
        description="播放卡顿、离线缓存失败、车载蓝牙与智能音箱连接故障排查。",
        tools=("search_support_kb",),
        downstream="kb-service",
        guidance="依据故障排查知识库给出分步操作指南；仍未解决时引导提交日志或转人工。",
    ),
    "personal_stats": SkillSpec(
        code="personal_stats",
        description="个人听书数据统计（收听时长、常听分类、完播情况等）。",
        tools=("query_my_listening_data",),
        downstream="data-agent",
        guidance="调用 data-agent（PostgreSQL 方言 + audiobook-sql 微调模型），强制注入 listener_id = jwt.uid。",
    ),
}

ACTION_CATALOG: dict[ActionCode, ActionSpec] = {
    "jump_audio_timestamp": ActionSpec(
        code="jump_audio_timestamp",
        label="定位收听原音频片段",
        description="跳转至对应专辑章节与精确时间戳播放。",
        href_template="/player/{album_id}/{chapter_no}?t={start_ms}",
        required_tool="search_book_rag",
        allowed_statuses=("verified_chunk",),
    ),
    "cancel_auto_renew": ActionSpec(
        code="cancel_auto_renew",
        label="前往关闭自动续费",
        description="进入订阅管理页确认关闭下期自动续费。",
        href_template="/me/vip/auto-renew/{sub_id}/cancel",
        required_tool="get_subscription",
        allowed_statuses=("active_auto_renew",),
    ),
    "apply_refund": ActionSpec(
        code="apply_refund",
        label="申请售后/退款",
        description="进入订单退款确认页提交申请。",
        href_template="/me/orders/{order_id}/refund",
        required_tool="get_order",
        allowed_statuses=("paid",),
    ),
    "subscribe_album": ActionSpec(
        code="subscribe_album",
        label="加入书架追更",
        description="打开专辑详情页并加入个人书架。",
        href_template="/album/{album_id}/subscribe",
        required_tool="get_album_detail",
        allowed_statuses=("online",),
    ),
}
