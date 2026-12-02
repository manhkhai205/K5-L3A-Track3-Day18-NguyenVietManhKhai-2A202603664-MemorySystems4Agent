from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import Any

from config import LabConfig, load_config
from memory_store import PROFILE_FIELDS, estimate_tokens, extract_profile_updates
from model_provider import build_chat_model
from vi_text import normalize_text

_SCALAR_FIELDS = frozenset({"name", "location", "profession", "favorite_drink", "favorite_food", "pet"})

_RECALL_OR_QUESTION_RE = re.compile(
    r"(?:"
    r"\btên gì\b|\bở đâu\b|\bnghề gì\b|\blàm nghề gì\b|\blàm gì\b|\blà gì\b|\bcon gì\b|"
    r"\bkiểu gì\b|\bnhư thế nào\b|\blà ai\b|\bđâu mới là\b|"
    r"\bnhắc lại\b|\bthử nhớ lại\b|\btóm tắt\b|"
    r"\bphải không\b|\bđúng không\b|\bcó sống\b|\bcòn ở\b|\bcó biết .+ không\b"
    r")",
    re.IGNORECASE,
)

_FIELD_QUESTION_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("name", re.compile(r"\btên\b|\blà ai\b|\bbiết .+ không\b", re.IGNORECASE)),
    ("location", re.compile(r"\bở đâu\b|\bnơi ở\b|\bsống\b|\bđang ở\b|\bcòn ở\b|\bchỗ ở\b", re.IGNORECASE)),
    ("profession", re.compile(r"\bnghề\b|\blàm gì\b|\bcông việc\b|\bvị trí\b", re.IGNORECASE)),
    (
        "response_style",
        re.compile(r"\bstyle\b|\bkiểu trả lời\b|\bcách trả lời\b|\btrả lời như thế nào\b|\bkiểu gì\b|\btrình bày\b", re.IGNORECASE),
    ),
    ("interests", re.compile(r"\bquan tâm\b|\bsở thích\b|\bthích gì\b|\bchủ đề\b|\blĩnh vực\b|\bkỹ thuật\b", re.IGNORECASE)),
    ("favorite_drink", re.compile(r"\bđồ uống\b|\bthức uống\b|\buống gì\b", re.IGNORECASE)),
    ("favorite_food", re.compile(r"\bmón ăn\b|\bmón gì\b|\băn gì\b", re.IGNORECASE)),
    ("pet", re.compile(r"\bnuôi\b|\bthú cưng\b|\bcon gì\b", re.IGNORECASE)),
)


def _merge_list_text(existing: str, incoming: str, sep: str, max_items: int) -> str:
    """Gộp các mục không trùng cho trường đa giá trị trong bộ nhớ phiên."""

    items: list[str] = []
    seen: set[str] = set()
    split_pattern = r"\s*,\s*|\s+và\s+" if sep == ", " else r";\s*"
    for source in (existing, incoming):
        for part in re.split(split_pattern, source):
            cleaned = normalize_text(part)
            if cleaned and cleaned.casefold() not in seen:
                seen.add(cleaned.casefold())
                items.append(cleaned)
    return sep.join(items[-max_items:] if sep == "; " else items[:max_items])


def _extract_session_facts(messages: list[dict[str, str]]) -> dict[str, str]:
    """Chỉ trích xuất các fact từ lịch sử của chính thread hiện tại."""

    facts: dict[str, str] = {}
    for msg in messages:
        if msg.get("role") != "user":
            continue
        updates = extract_profile_updates(msg.get("content", ""))
        for key, value in updates.items():
            if key in _SCALAR_FIELDS or key not in facts:
                facts[key] = value
            elif key == "response_style":
                facts[key] = _merge_list_text(facts[key], value, "; ", max_items=3)
            else:
                facts[key] = _merge_list_text(facts[key], value, ", ", max_items=8)
    return facts


def _is_recall_or_question(text: str) -> bool:
    """Xác định lượt hiện tại là câu hỏi hay yêu cầu nhắc lại thông tin."""

    normalized = normalize_text(text)
    if not normalized:
        return False
    return normalized.endswith("?") or bool(_RECALL_OR_QUESTION_RE.search(normalized))


def _requested_fields(question: str) -> list[str]:
    """Ánh xạ câu hỏi tiếng Việt sang danh sách các field cần truy xuất."""

    normalized = normalize_text(question)
    return [field_key for field_key, pattern in _FIELD_QUESTION_PATTERNS if pattern.search(normalized)]


@dataclass
class SessionState:
    messages: list[dict[str, str]] = field(default_factory=list)
    token_usage: int = 0
    prompt_tokens_processed: int = 0


class BaselineAgent:
    """Agent A (đối chứng): chỉ giữ short-term memory trong từng thread, không có User.md."""

    def __init__(self, config: LabConfig | None = None, force_offline: bool = False) -> None:
        self.config = config or load_config()
        self.force_offline = force_offline
        self.sessions: dict[str, SessionState] = {}

        # (Tuỳ chọn, bonus) bật live mode khi config cho phép, ví dụ:
        # if not force_offline and self.config.live_mode:
        #     self.langchain_agent = self._maybe_build_langchain_agent()
        self.langchain_agent = None

    def reply(self, user_id: str, thread_id: str, message: str) -> dict[str, Any]:
        """Trả lời một lượt hội thoại; offline luôn tách biệt hoàn toàn theo `thread_id`."""

        del user_id  # Baseline không dùng user_id để mang trí nhớ sang thread khác.
        if self.langchain_agent is not None and not self.force_offline:
            result = self.langchain_agent.invoke(
                {"messages": [{"role": "user", "content": message}]},
                config={"configurable": {"thread_id": thread_id}},
            )
            messages = result.get("messages", [])
            answer = str(messages[-1].content) if messages else ""
            return {"response": answer, "mode": "live"}
        return self._reply_offline(thread_id, message)

    def token_usage(self, thread_id: str) -> int:
        """Tổng token hội thoại (user + assistant) tích luỹ của một thread."""

        session = self.sessions.get(thread_id)
        return session.token_usage if session is not None else 0

    def prompt_token_usage(self, thread_id: str) -> int:
        """Tổng token ngữ cảnh đã phải xử lý qua mọi lượt của một thread."""

        session = self.sessions.get(thread_id)
        return session.prompt_tokens_processed if session is not None else 0

    def compaction_count(self, thread_id: str) -> int:
        # Baseline has no compact memory.
        return 0

    def memory_file_size(self, user_id: str) -> int:
        # Baseline has no persistent memory file, so memory growth is always 0.
        return 0

    def _offline_response(self, session: SessionState, message: str) -> str:
        """Sinh phản hồi xác định chỉ dựa trên `session.messages` của thread hiện tại."""

        if not _is_recall_or_question(message):
            return "Mình đã ghi nhận trong phiên hội thoại hiện tại."

        facts = _extract_session_facts(session.messages)
        target_fields = _requested_fields(message)
        if not target_fields:
            target_fields = [k for k in PROFILE_FIELDS if k in facts]

        matched = [
            f"{PROFILE_FIELDS[k]} là {facts[k]}"
            for k in target_fields
            if k in facts and facts[k]
        ]
        if matched:
            return "Trong phiên hiện tại: " + "; ".join(matched) + "."
        return "Mình chưa có thông tin đó trong phiên hội thoại hiện tại."

    def _reply_offline(self, thread_id: str, message: str) -> dict[str, Any]:
        """Xử lý offline trong phạm vi một thread: không nén lịch sử, không lưu file."""

        session = self.sessions.setdefault(thread_id, SessionState())
        session.messages.append({"role": "user", "content": message})

        # Baseline xử lý lại toàn bộ lịch sử thread cùng tin nhắn hiện tại ở mỗi lượt.
        prompt_tokens = sum(estimate_tokens(m["content"]) for m in session.messages)
        answer = self._offline_response(session, message)
        session.messages.append({"role": "assistant", "content": answer})

        session.prompt_tokens_processed += prompt_tokens
        session.token_usage += estimate_tokens(message) + estimate_tokens(answer)
        return {
            "response": answer,
            "prompt_tokens": prompt_tokens,
            "mode": "offline",
        }

    def _maybe_build_langchain_agent(self):
        """TUỲ CHỌN (bonus live mode) — bỏ qua được nếu chỉ làm offline.

        Optionally wire `create_agent` + `InMemorySaver` here.

        Use `build_chat_model(self.config.model)` so the baseline can run with any supported provider.
        """

        raise NotImplementedError
