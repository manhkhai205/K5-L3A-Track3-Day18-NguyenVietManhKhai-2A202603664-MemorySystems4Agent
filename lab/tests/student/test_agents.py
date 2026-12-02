from __future__ import annotations

from dataclasses import replace
from pathlib import Path
import unicodedata

import pytest

from agent_advanced import AdvancedAgent
from agent_baseline import BaselineAgent
from config import load_config
from memory_store import CompactMemoryManager, UserProfileStore, estimate_tokens


def _norm(text: str) -> str:
    return unicodedata.normalize("NFC", text).casefold()


def make_config(tmp_path: Path):
    """Tạo cấu hình cô lập trong `tmp_path` với ngưỡng compact thấp để test nhanh."""

    base = load_config(tmp_path)
    return replace(
        base,
        state_dir=tmp_path / "state",
        compact_threshold_tokens=80,
        compact_keep_messages=2,
    )


def test_user_markdown_read_write_edit(tmp_path: Path) -> None:
    """Kiểm tra tạo mới, đọc/ghi, sửa đúng 1 lần, cô lập user và chặn path traversal."""

    store = UserProfileStore(tmp_path / "profiles")
    assert store.read_text("minh_quan") == ""
    assert store.file_size("minh_quan") == 0

    content = "Tên: Minh Quân\nNơi ở: Cần Thơ và Cần Thơ\n"
    written_path = store.write_text("minh_quan", content)
    store.write_text("thu_ha", "Tên: Thu Hà\n")

    assert written_path == store.path_for("minh_quan")
    assert written_path.name == "User.md"
    assert store.file_size("minh_quan") == len(content.encode("utf-8"))

    # edit_text chỉ thay lần xuất hiện đầu tiên và không làm thay đổi user khác.
    assert store.edit_text("minh_quan", "Cần Thơ", "Thủ Đức") is True
    assert store.read_text("minh_quan") == "Tên: Minh Quân\nNơi ở: Thủ Đức và Cần Thơ\n"
    assert store.edit_text("minh_quan", "không tồn tại", "Vinh") is False
    assert store.read_text("thu_ha") == "Tên: Thu Hà\n"

    # Đọc lại từ một instance UserProfileStore mới.
    reopened = UserProfileStore(tmp_path / "profiles")
    assert reopened.read_text("minh_quan") == "Tên: Minh Quân\nNơi ở: Thủ Đức và Cần Thơ\n"

    # Chặn đường dẫn thoát khỏi root_dir.
    for unsafe_id in ("../../outside", "C:/outside", "..\\secret"):
        try:
            resolved = store.path_for(unsafe_id)
        except ValueError:
            continue
        assert resolved.resolve().is_relative_to(store.root_dir.resolve())


def test_compact_trigger(tmp_path: Path) -> None:
    """Kiểm tra hội thoại dài kích hoạt compact, giữ recent messages và bảo toàn fact đầu."""

    cfg = make_config(tmp_path)
    manager = CompactMemoryManager(
        threshold_tokens=cfg.compact_threshold_tokens,
        keep_messages=cfg.compact_keep_messages,
    )

    manager.append("thread_a", "user", "Mình tên là Minh Quân.")
    raw_tokens = estimate_tokens("Mình tên là Minh Quân.")
    filler_messages = [
        ("Nhật ký kiểm thử hiệu năng hệ thống bộ nhớ phân tán cho agent. " * 6) + f"#{idx}"
        for idx in range(12)
    ]
    for text in filler_messages:
        raw_tokens += estimate_tokens(text)
        manager.append("thread_a", "user", text)

    ctx = manager.context("thread_a")
    assert manager.compaction_count("thread_a") >= 2
    assert ctx["compactions"] == manager.compaction_count("thread_a")
    assert ctx["messages"] == [
        {"role": "user", "content": filler_messages[-2]},
        {"role": "user", "content": filler_messages[-1]},
    ]
    assert isinstance(ctx["summary"], str) and ctx["summary"].strip()
    assert "minh quân" in _norm(str(ctx["summary"]))
    assert estimate_tokens(str(ctx["summary"])) < raw_tokens // 3

    # Thread khác độc lập hoàn toàn.
    manager.append("thread_b", "user", "Tin nhắn ngắn độc lập.")
    assert manager.compaction_count("thread_b") == 0
    assert manager.context("thread_b")["messages"] == [
        {"role": "user", "content": "Tin nhắn ngắn độc lập."}
    ]


def test_cross_session_recall(tmp_path: Path) -> None:
    """Kiểm tra Advanced nhớ qua instance mới còn Baseline quên ở thread mới."""

    cfg = make_config(tmp_path)
    baseline = BaselineAgent(cfg, force_offline=True)
    advanced = AdvancedAgent(cfg, force_offline=True)

    intro = "Mình tên là Minh Quân. Mình đang sống ở Cần Thơ. Mình làm data engineer."
    baseline.reply("user_mq", "session_1", intro)
    advanced.reply("user_mq", "session_1", intro)

    # Baseline nhớ trong cùng thread, quên ở thread mới và không ghi User.md.
    base_same = _norm(baseline.reply("user_mq", "session_1", "Mình tên gì và ở đâu?")["response"])
    base_fresh = _norm(
        baseline.reply("user_mq", "session_2", "Mình tên gì, ở đâu và làm nghề gì?")["response"]
    )
    assert "minh quân" in base_same and "cần thơ" in base_same
    assert "minh quân" not in base_fresh and "cần thơ" not in base_fresh
    assert baseline.memory_file_size("user_mq") == 0

    # Advanced ghi User.md và đọc lại được sau khi khởi tạo instance mới.
    assert advanced.memory_file_size("user_mq") > 0
    restarted = AdvancedAgent(cfg, force_offline=True)
    adv_fresh = _norm(
        restarted.reply("user_mq", "session_2", "Mình tên gì, ở đâu và làm nghề gì?")["response"]
    )
    assert "minh quân" in adv_fresh
    assert "cần thơ" in adv_fresh
    assert "data engineer" in adv_fresh


def test_compact_reduces_prompt_load_on_long_thread(tmp_path: Path) -> None:
    """So sánh tổng prompt tokens giữa Baseline và Advanced trên thread dài."""

    cfg = make_config(tmp_path)
    baseline = BaselineAgent(cfg, force_offline=True)
    advanced = AdvancedAgent(cfg, force_offline=True)

    for idx in range(24):
        turn = ("Bối cảnh kỹ thuật về hệ thống phân tán và lưu trữ nhật ký. " * 6) + f"#{idx}"
        baseline.reply("reader_x", "long_thread", turn)
        advanced.reply("reader_x", "long_thread", turn)

    assert baseline.compaction_count("long_thread") == 0
    assert advanced.compaction_count("long_thread") > 0
    assert 0 < advanced.prompt_token_usage("long_thread") < baseline.prompt_token_usage("long_thread") * 0.5


def test_correction_noise_and_recall_prompt_do_not_pollute_profile(tmp_path: Path) -> None:
    """Ca ngoài dataset: đính chính ghi đè fact cũ, nhiễu và lệnh nhắc lại không làm bẩn hồ sơ."""

    cfg = make_config(tmp_path)
    agent = AdvancedAgent(cfg, force_offline=True)

    agent.reply("user_ext", "learn", "Mình tên là Thảo Vy. Mình sống ở Vinh. Mình làm kỹ sư phần mềm.")
    agent.reply("user_ext", "learn", "Mình thích Python, Rust.")
    agent.reply("user_ext", "learn", "Mình không còn ở Vinh nữa, giờ chuyển sang sống ở Thủ Đức.")
    agent.reply("user_ext", "learn", "Mình không còn làm kỹ sư phần mềm nữa, giờ chuyển sang kiến trúc sư hệ thống.")
    agent.reply("user_ext", "learn", "Tokyo chỉ là nơi đi họp, mình không sống ở đó.")
    agent.reply("user_ext", "learn", "Designer chỉ là câu đùa với đồng nghiệp, nghề của mình vẫn không đổi.")
    agent.reply("user_ext", "recall_1", "Nhắc lại style trả lời mình thích và đồ uống yêu thích của mình.")

    restarted = AdvancedAgent(cfg, force_offline=True)
    answer = _norm(restarted.reply("user_ext", "recall_2", "Hiện tại mình ở đâu và làm nghề gì?")["response"])
    profile_text = _norm(restarted.profile_store.read_text("user_ext"))

    assert "thủ đức" in answer and "kiến trúc sư hệ thống" in answer
    for unwanted in ("vinh", "kỹ sư phần mềm", "tokyo", "designer"):
        assert unwanted not in answer
    assert "đồ uống yêu thích" not in profile_text


def test_user_isolation_even_with_shared_thread_id(tmp_path: Path) -> None:
    """Hai user khác nhau dùng trùng `thread_id` vẫn không rò rỉ ngữ cảnh hay hồ sơ."""

    cfg = make_config(tmp_path)
    agent = AdvancedAgent(cfg, force_offline=True)

    agent.reply("user_one", "shared", "Mình tên là Bảo Trâm. Mình ở Cần Thơ.")
    agent.reply("user_two", "shared", "Xin chào.")
    reply_two = _norm(agent.reply("user_two", "shared", "Mình tên gì và ở đâu?")["response"])

    assert "bảo trâm" not in reply_two
    assert "cần thơ" not in reply_two
