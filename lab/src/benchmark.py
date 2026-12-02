from __future__ import annotations

from dataclasses import dataclass, replace
import json
from pathlib import Path
import tempfile
from typing import Any
import unicodedata

from agent_advanced import AdvancedAgent
from agent_baseline import BaselineAgent
from config import LabConfig, load_config


@dataclass
class BenchmarkRow:
    agent_name: str
    agent_tokens_only: int
    prompt_tokens_processed: int
    recall_score: float
    response_quality: float
    memory_growth_bytes: int
    compactions: int


def _norm(text: str) -> str:
    """Chuẩn hoá Unicode NFC và casefold để so khớp tiếng Việt nhất quán."""

    return unicodedata.normalize("NFC", text or "").casefold()


def load_conversations(path: Path) -> list[dict[str, Any]]:
    """Đọc danh sách conversation JSON từ đĩa."""

    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise ValueError(f"Expected a JSON list in {path}")
    return data


def recall_points(answer: str, expected: list[str]) -> float:
    """Chấm recall theo tỷ lệ chuỗi kỳ vọng xuất hiện: đủ hết = 1.0, một phần = 0.5, không có = 0.0."""

    targets = [_norm(item) for item in expected if _norm(item)]
    if not targets:
        return 0.0
    answer_norm = _norm(answer)
    hits = sum(1 for item in targets if item in answer_norm)
    if hits == len(targets):
        return 1.0
    if hits > 0:
        return 0.5
    return 0.0


def heuristic_quality(answer: str, expected: list[str]) -> float:
    """Heuristic chất lượng câu trả lời trong [0.0, 5.0] cho chế độ mô phỏng offline.

    Công thức (không thay đánh giá ngữ nghĩa của LLM thật):
    - Coverage (0.0 - 3.5): 3.5 * (số expected khớp / tổng expected)
    - Substance / Honesty (0.0 - 1.0): 0.5 nếu từ chối trung thực ("chưa có thông tin" / "không biết"),
      1.0 nếu độ dài gọn hợp lý trong [10, 400] ký tự, 0.5 nếu ngoài khoảng đó
    - Directness / Structure (0.0 - 0.5): +0.5 nếu có ít nhất 1 fact khớp, <= 350 ký tự và có cấu trúc
      (`:`, `- ` hoặc ` là `)
    """

    cleaned = (answer or "").strip()
    if not cleaned:
        return 0.0

    targets = [_norm(item) for item in expected if _norm(item)]
    answer_norm = _norm(cleaned)
    hits = sum(1 for item in targets if item in answer_norm) if targets else 0

    coverage = 3.5 * (hits / len(targets)) if targets else 0.0
    if "chưa có thông tin" in answer_norm or "không biết" in answer_norm:
        substance = 0.5
    elif 10 <= len(cleaned) <= 400:
        substance = 1.0
    else:
        substance = 0.5

    structured = ":" in cleaned or "- " in cleaned or " là " in answer_norm
    directness = 0.5 if (hits > 0 and len(cleaned) <= 350 and structured) else 0.0

    score = min(5.0, max(0.0, coverage + substance + directness))
    return round(score, 2)


def run_agent_benchmark(
    agent_name: str,
    agent,
    conversations: list[dict[str, Any]],
    config: LabConfig | Any,
) -> BenchmarkRow:
    """Chạy benchmark cho một agent theo giao thức chuẩn trên toàn bộ suite."""

    del config
    users = list(dict.fromkeys(str(conv["user_id"]) for conv in conversations))
    initial_memory = {user_id: int(agent.memory_file_size(user_id)) for user_id in users}

    threads_used: list[str] = []
    recall_scores: list[float] = []
    quality_scores: list[float] = []

    for conv_idx, conv in enumerate(conversations):
        user_id = str(conv["user_id"])
        conv_id = str(conv.get("id", f"conv-{conv_idx}"))
        train_thread = f"{agent_name.lower()}_{conv_idx}_{conv_id}_train"
        turns = conv.get("turns", [])
        if turns:
            threads_used.append(train_thread)
            for turn in turns:
                agent.reply(user_id, train_thread, str(turn))

        for q_idx, item in enumerate(conv.get("recall_questions", [])):
            recall_thread = f"{agent_name.lower()}_{conv_idx}_{conv_id}_recall_{q_idx}"
            threads_used.append(recall_thread)
            question = str(item["question"])
            result = agent.reply(user_id, recall_thread, question)
            answer = str(result.get("response", ""))
            expected = [str(x) for x in item.get("expected_contains", [])]
            recall_scores.append(recall_points(answer, expected))
            quality_scores.append(heuristic_quality(answer, expected))

    agent_tokens_only = sum(int(agent.token_usage(t)) for t in threads_used)
    prompt_tokens_processed = sum(int(agent.prompt_token_usage(t)) for t in threads_used)
    compactions = sum(int(agent.compaction_count(t)) for t in threads_used)
    memory_growth_bytes = sum(
        int(agent.memory_file_size(user_id)) - initial_memory[user_id]
        for user_id in users
    )

    avg_recall = round(sum(recall_scores) / len(recall_scores), 4) if recall_scores else 0.0
    avg_quality = round(sum(quality_scores) / len(quality_scores), 2) if quality_scores else 0.0

    return BenchmarkRow(
        agent_name=agent_name,
        agent_tokens_only=agent_tokens_only,
        prompt_tokens_processed=prompt_tokens_processed,
        recall_score=avg_recall,
        response_quality=avg_quality,
        memory_growth_bytes=memory_growth_bytes,
        compactions=compactions,
    )


def format_rows(rows: list[BenchmarkRow]) -> str:
    """Định dạng bảng Markdown gồm đủ 6 chỉ số benchmark."""

    headers = [
        "Agent",
        "Agent tokens only",
        "Prompt tokens processed",
        "Cross-session recall",
        "Response quality",
        "Memory growth (bytes)",
        "Compactions",
    ]
    table_rows = [
        [
            row.agent_name,
            str(row.agent_tokens_only),
            str(row.prompt_tokens_processed),
            f"{row.recall_score:.2f}",
            f"{row.response_quality:.2f}",
            str(row.memory_growth_bytes),
            str(row.compactions),
        ]
        for row in rows
    ]

    widths = [
        max(len(headers[i]), *(len(r[i]) for r in table_rows)) if table_rows else len(headers[i])
        for i in range(len(headers))
    ]

    def _fmt_line(cells: list[str]) -> str:
        padded = [
            cells[0].ljust(widths[0]),
            *(cells[i].rjust(widths[i]) for i in range(1, len(cells))),
        ]
        return "| " + " | ".join(padded) + " |"

    separator = (
        "| "
        + " | ".join([
            "-" * widths[0],
            *("-" * max(3, widths[i] - 1) + ":" for i in range(1, len(headers))),
        ])
        + " |"
    )
    lines = [_fmt_line(headers), separator, *(_fmt_line(r) for r in table_rows)]
    return "\n".join(lines)


def _run_suite(conversations: list[dict[str, Any]], base_config: LabConfig) -> list[BenchmarkRow]:
    """Chạy Baseline và Advanced trên cùng dataset với state tạm sạch cho mỗi suite."""

    with tempfile.TemporaryDirectory() as tmp_dir:
        suite_config = replace(base_config, state_dir=Path(tmp_dir))
        baseline = BaselineAgent(suite_config, force_offline=True)
        advanced = AdvancedAgent(suite_config, force_offline=True)
        baseline_row = run_agent_benchmark("Baseline", baseline, conversations, suite_config)
        advanced_row = run_agent_benchmark("Advanced", advanced, conversations, suite_config)
        return [baseline_row, advanced_row]


def main() -> None:
    """Chạy cả Standard benchmark và Long-Context Stress benchmark trên state sạch."""

    root = Path(__file__).resolve().parents[2]
    config = load_config(root)

    standard_path = root / "lab/raw-data/conversations.json"
    stress_path = root / "lab/raw-data/advanced_long_context.json"
    standard = load_conversations(standard_path)
    stress = load_conversations(stress_path)

    standard_rows = _run_suite(standard, config)
    stress_rows = _run_suite(stress, config)

    std_turns = sum(len(c.get("turns", [])) for c in standard)
    std_recalls = sum(len(c.get("recall_questions", [])) for c in standard)
    stress_turns = sum(len(c.get("turns", [])) for c in stress)
    stress_recalls = sum(len(c.get("recall_questions", [])) for c in stress)

    print(
        f"## Standard Benchmark ({len(standard)} conversations, {std_turns} turns, {std_recalls} recall questions)"
    )
    print(format_rows(standard_rows))
    print()
    print(
        f"## Long-Context Stress Benchmark ({len(stress)} conversation, {stress_turns} turns, {stress_recalls} recall questions)"
    )
    print(format_rows(stress_rows))


if __name__ == "__main__":
    main()
