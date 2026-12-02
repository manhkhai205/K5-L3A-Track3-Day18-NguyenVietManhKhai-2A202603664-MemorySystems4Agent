from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any

from config import LabConfig, load_config
from memory_store import (
    PROFILE_FIELDS,
    CompactMemoryManager,
    UserProfileStore,
    estimate_tokens,
    extract_profile_updates,
)
from model_provider import build_chat_model
from vi_text import normalize_text

_RECALL_OR_QUESTION_RE = re.compile(
    r"(?:"
    r"\btên gì\b|\bở đâu\b|\bnghề gì\b|\blàm nghề gì\b|\blàm gì\b|\blà gì\b|\bcon gì\b|"
    r"\bkiểu gì\b|\bnhư thế nào\b|\blà ai\b|\bđâu mới là\b|"
    r"(?:^|\s)nhắc lại\s+(?:giúp|cho|style|kiểu|tên|nơi|nghề|đồ uống|món ăn|sở thích|mối quan tâm|thú cưng|xem)\b|"
    r"\bthử nhớ lại\b|^tóm tắt\b|"
    r"\bphải không\b|\bđúng không\b|\bcó sống\b|\bcòn ở\b|\bcó biết .+ không\b|"
    r"\bthành phố nào\b|\bchỗ nào\b"
    r")",
    re.IGNORECASE,
)

_FIELD_QUESTION_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("name", re.compile(r"\btên\b|\blà ai\b|\bbiết .+ không\b", re.IGNORECASE)),
    (
        "location",
        re.compile(
            r"\bở đâu\b|\bnơi ở\b|\bsống\b|\bđang ở\b|\bcòn ở\b|\bchỗ ở\b|\bthành phố nào\b|\bchỗ nào\b",
            re.IGNORECASE,
        ),
    ),
    ("profession", re.compile(r"\bnghề\b|\blàm gì\b|\bcông việc\b|\bvị trí\b", re.IGNORECASE)),
    (
        "response_style",
        re.compile(
            r"\bstyle\b|\bkiểu trả lời\b|\bcách trả lời\b|\btrả lời như thế nào\b|\bkiểu gì\b|\btrình bày\b",
            re.IGNORECASE,
        ),
    ),
    ("interests", re.compile(r"\bquan tâm\b|\bsở thích\b|\bthích gì\b|\bchủ đề\b|\blĩnh vực\b|\bkỹ thuật\b", re.IGNORECASE)),
    ("favorite_drink", re.compile(r"\bđồ uống\b|\bthức uống\b|\buống gì\b", re.IGNORECASE)),
    ("favorite_food", re.compile(r"\bmón ăn\b|\bmón gì\b|\băn gì\b", re.IGNORECASE)),
    ("pet", re.compile(r"\bnuôi\b|\bthú cưng\b|\bcon gì\b", re.IGNORECASE)),
)


def _is_recall_or_question(text: str) -> bool:
    """Xác định thông điệp có phải là câu hỏi hoặc yêu cầu nhắc lại thông tin không."""

    normalized = normalize_text(text)
    if not normalized:
        return False
    return normalized.endswith("?") or bool(_RECALL_OR_QUESTION_RE.search(normalized))


def _requested_fields(question: str) -> list[str]:
    """Ánh xạ câu hỏi tiếng Việt sang danh sách các field trong `PROFILE_FIELDS`."""

    normalized = normalize_text(question)
    return [field_key for field_key, pattern in _FIELD_QUESTION_PATTERNS if pattern.search(normalized)]


@dataclass
class AgentContext:
    user_id: str
    memory_path: str


class AdvancedAgent:
    """Agent B: kết hợp short-term recent messages, persistent `User.md` và compact memory."""

    def __init__(self, config: LabConfig | None = None, force_offline: bool = False) -> None:
        self.config = config or load_config()
        self.force_offline = force_offline
        self.profile_store = UserProfileStore(self.config.state_dir / "profiles")
        self.compact_memory = CompactMemoryManager(
            threshold_tokens=self.config.compact_threshold_tokens,
            keep_messages=self.config.compact_keep_messages,
        )
        self.thread_tokens: dict[str, int] = {}
        self.thread_prompt_tokens: dict[str, int] = {}
        self._thread_scopes: dict[str, set[str]] = {}

        # (Tuỳ chọn, bonus) bật live mode khi config cho phép, ví dụ:
        # if not force_offline and self.config.live_mode:
        #     self.langchain_agent = self._maybe_build_langchain_agent()
        self.langchain_agent = None

    def _scoped_thread_id(self, user_id: str, thread_id: str) -> str:
        """Tách key bộ nhớ ngắn hạn theo cặp `(user_id, thread_id)` để tránh rò rỉ giữa user."""

        return f"{user_id}::{thread_id}"

    def reply(self, user_id: str, thread_id: str, message: str) -> dict[str, Any]:
        """Điều phối giữa live mode (nếu bật) và deterministic offline mode."""

        if self.langchain_agent is not None and not self.force_offline:
            result = self.langchain_agent.invoke(
                {"messages": [{"role": "user", "content": message}]},
                config={"configurable": {"thread_id": self._scoped_thread_id(user_id, thread_id)}},
            )
            messages = result.get("messages", [])
            answer = str(messages[-1].content) if messages else ""
            return {"response": answer, "mode": "live"}
        return self._reply_offline(user_id, thread_id, message)

    def token_usage(self, thread_id: str) -> int:
        """Tổng token hội thoại (user + assistant) tích luỹ của một thread."""

        return self.thread_tokens.get(thread_id, 0)

    def prompt_token_usage(self, thread_id: str) -> int:
        """Tổng token context (User.md + summary + recent) đã xử lý qua các lượt của thread."""

        return self.thread_prompt_tokens.get(thread_id, 0)

    def memory_file_size(self, user_id: str) -> int:
        """Kích thước file `User.md` của user theo byte."""

        return self.profile_store.file_size(user_id)

    def compaction_count(self, thread_id: str) -> int:
        """Tổng số lần compact đã kích hoạt cho `thread_id`."""

        scopes = self._thread_scopes.get(thread_id)
        if not scopes:
            return 0
        return sum(self.compact_memory.compaction_count(scoped) for scoped in scopes)

    def _reply_offline(self, user_id: str, thread_id: str, message: str) -> dict[str, Any]:
        """Thực thi pipeline CP3: trích fact → lưu User.md → append → đo prompt → trả lời → đếm token."""

        updates = extract_profile_updates(message)
        if updates:
            self.profile_store.upsert_facts(user_id, updates)

        scoped = self._scoped_thread_id(user_id, thread_id)
        self._thread_scopes.setdefault(thread_id, set()).add(scoped)
        self.compact_memory.append(scoped, "user", message)

        prompt_tokens = self._estimate_prompt_context_tokens(user_id, thread_id)
        answer = self._offline_response(user_id, thread_id, message)
        self.compact_memory.append(scoped, "assistant", answer)

        self.thread_prompt_tokens[thread_id] = self.thread_prompt_tokens.get(thread_id, 0) + prompt_tokens
        self.thread_tokens[thread_id] = (
            self.thread_tokens.get(thread_id, 0)
            + estimate_tokens(message)
            + estimate_tokens(answer)
        )
        return {
            "response": answer,
            "prompt_tokens": prompt_tokens,
            "mode": "offline",
        }

    def _estimate_prompt_context_tokens(self, user_id: str, thread_id: str) -> int:
        """Ước lượng tổng context cho 1 lượt: `User.md` + `summary` + `recent messages`."""

        profile_text = self.profile_store.read_text(user_id)
        ctx = self.compact_memory.context(self._scoped_thread_id(user_id, thread_id))
        summary_text = str(ctx.get("summary", ""))
        recent_messages: list[dict[str, str]] = ctx.get("messages", [])  # type: ignore[assignment]
        recent_tokens = sum(estimate_tokens(m.get("content", "")) for m in recent_messages)
        return estimate_tokens(profile_text) + estimate_tokens(summary_text) + recent_tokens

    def _collect_known_facts(self, user_id: str, thread_id: str) -> dict[str, str]:
        """Tổng hợp fact ưu tiên từ `User.md`, bổ sung từ summary và recent của thread hiện tại."""

        facts = self.profile_store.read_facts(user_id)
        if not facts:
            raw_profile = self.profile_store.read_text(user_id)
            if raw_profile.strip():
                facts = extract_profile_updates(raw_profile)

        ctx = self.compact_memory.context(self._scoped_thread_id(user_id, thread_id))
        summary_text = str(ctx.get("summary", ""))
        if summary_text:
            for key, value in extract_profile_updates(summary_text).items():
                facts.setdefault(key, value)

        recent_messages: list[dict[str, str]] = ctx.get("messages", [])  # type: ignore[assignment]
        for msg in recent_messages:
            if msg.get("role") != "user":
                continue
            for key, value in extract_profile_updates(msg.get("content", "")).items():
                facts.setdefault(key, value)

        return facts

    def _offline_response(self, user_id: str, thread_id: str, message: str) -> str:
        """Sinh phản hồi xác định dùng bộ nhớ bền vững kết hợp ngữ cảnh phiên."""

        if not _is_recall_or_question(message):
            if extract_profile_updates(message):
                return "Mình đã cập nhật hồ sơ cá nhân của bạn."
            return "Mình đã ghi nhận tin nhắn này."

        facts = self._collect_known_facts(user_id, thread_id)
        target_fields = _requested_fields(message)
        if not target_fields:
            target_fields = [k for k in PROFILE_FIELDS if k in facts]

        matched = [
            (PROFILE_FIELDS[k], facts[k])
            for k in target_fields
            if k in facts and facts[k]
        ]
        if not matched:
            return "Mình chưa có thông tin đó trong hồ sơ hoặc phiên hiện tại."

        style_text = facts.get("response_style", "").casefold()
        if "bullet" in style_text:
            return "\n".join(f"- {label}: {val}" for label, val in matched)
        return "Theo hồ sơ đã lưu: " + "; ".join(f"{label} là {val}" for label, val in matched) + "."

    def _maybe_build_langchain_agent(self):
        """TUỲ CHỌN (bonus live mode) — bỏ qua được nếu chỉ làm offline.

        Wire a live agent with tools and compact middleware.

        High-level design:
        - `build_chat_model(self.config.model)` for the selected provider
        - `InMemorySaver` for short-term thread state
        - tool to read `User.md`
        - tool to write/edit `User.md`
        - dynamic prompt that injects profile memory
        - summarization middleware for long threads
        """

        raise NotImplementedError
