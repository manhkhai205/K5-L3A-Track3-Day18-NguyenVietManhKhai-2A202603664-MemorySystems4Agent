from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
from pathlib import Path
import re

from vi_text import find_known_locations, normalize_text, split_sentences

# Schema gợi ý (CHO SẴN): các field mà câu hỏi recall trong `lab/raw-data/` cần tới.
# Không bắt buộc lưu đúng dạng key-value này (lưu câu khẳng định nguyên văn rồi truy xuất
# theo từ khoá cũng được); tách fact thành field có cấu trúc là hướng bonus "Entity extraction".
PROFILE_FIELDS = {
    "name": "Tên",
    "location": "Nơi ở hiện tại",
    "profession": "Nghề nghiệp hiện tại",
    "response_style": "Style trả lời mong muốn",
    "interests": "Mối quan tâm kỹ thuật",
    "favorite_drink": "Đồ uống yêu thích",
    "favorite_food": "Món ăn yêu thích",
    "pet": "Thú cưng",
}

_WINDOWS_RESERVED_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}

_SCALAR_FIELDS = frozenset({"name", "location", "profession", "favorite_drink", "favorite_food", "pet"})
_PROFILE_LINE_RE = re.compile(r"^- .+\((?P<key>[a-z_]+)\):\s*(?P<val>.+?)\s*$")

_QUESTION_CUES_RE = re.compile(
    r"(?:"
    r"phải không|đúng không|hay không|có phải|không nhỉ|được không|"
    r"tên gì|ở đâu|nghề gì|là gì|con gì|như thế nào|kiểu gì|"
    r"đâu mới là|có biết .+ không|thử nhớ lại|"
    r"^nhắc lại\s+(?:giúp|cho|style|kiểu|tên|nơi|nghề|đồ uống|món ăn|sở thích|mối quan tâm|thú cưng|xem)|"
    r"nhắc lại giúp|^tóm tắt"
    r")\b",
    re.IGNORECASE,
)

_CONTRAST_SPLIT_RE = re.compile(
    r"\s*(?:;|\bchứ\b|\bnhưng\b|\btuy nhiên\b|\bmặc dù\b|\bdù\b|\bthay vì\b)\s*",
    re.IGNORECASE,
)
_FINE_CLAUSE_SPLIT_RE = re.compile(r"\s*[,:]\s*")
_CONJUNCTION_ACTION_SPLIT_RE = re.compile(
    r"\s+\bvà\s+(?=(?:(?:hiện|nay|giờ)\s+)?(?:đang\s+|vẫn\s+)?(?:làm|ở|sống|tên|nuôi|thích|uống|ăn)\b)",
    re.IGNORECASE,
)

_NEGATION_OR_NOISE_RE = re.compile(
    r"(?:"
    r"\bkhông còn\b|\bkhông phải\b|\bkhông sống\b|\bkhông ở\b|\bkhông làm\b|\bkhông thích\b|"
    r"\bchưa chuyển\b|\bđừng nói\b|\bđừng lấy\b|\bthông tin cũ\b|\bví dụ cũ\b|"
    r"\bcâu đùa\b|\bmình đùa\b|\bđùa với\b|\bhay là chuyển sang\b|\bchỉ là nơi\b|"
    r"\bđi họp\b|\bbay ra họp\b|\bđi công tác\b|\blúc đầu mình nói\b|\btrước đó có nhắc\b|"
    r"\bnếu sau này\b|\bnếu nhắc lại\b|\bnếu có thông tin cũ\b|\brất giống case\b"
    r")",
    re.IGNORECASE,
)

_INTERROGATIVE_VALUE_RE = re.compile(r"^(?:gì|đâu|nào|ai|sao|bao nhiêu|như thế nào)\b", re.IGNORECASE)

_NAME_PATTERNS = (
    re.compile(r"(?:mình|tôi|em)\s+tên\s+(?:là\s+)?(?P<val>[^,.;!?]+)", re.IGNORECASE),
    re.compile(r"tên\s+(?:của\s+)?(?:mình|tôi|em)\s+(?:là\s+)?(?P<val>[^,.;!?]+)", re.IGNORECASE),
    re.compile(r"^tên\s+(?:là\s+)?(?P<val>[^,.;!?]+)$", re.IGNORECASE),
)
_NAME_STOP_WORDS = (
    "file", "tệp", "hàm", "biến", "lớp", "class", "công ty", "dự án", "project",
    "repo", "bài", "thư mục", "folder", "field", "cột", "bảng", "món", "con", "bé",
    "của", "gì", "nào",
)

_LOCATION_TRANSITION_RE = re.compile(
    r"\btừ\s+(?P<old>[^\s,;]+(?:\s+[^\s,;]+){0,3}?)\s+(?:sang|qua|về|tới|đến)\s+(?P<new>[^,.;!?]+)",
    re.IGNORECASE,
)
_LOCATION_CUE_IN_CLAUSE_RE = re.compile(r"\b(?:nơi ở|sống|cư trú|ở|chuyển nhà)\b", re.IGNORECASE)
_LOCATION_POSITIVE_RE = re.compile(
    r"(?:"
    r"(?:mình|tôi|em)\s+(?:hiện\s+)?(?:đang\s+|vẫn\s+)?(?:chuyển\s+(?:sang|về|tới|đến)\s+)?(?:sinh\s+)?(?:sống|cư\s+trú|ở)|"
    r"(?:giờ|hiện\s+tại|hiện|nay)\s+(?:mình\s+|tôi\s+|em\s+)?(?:đang\s+|vẫn\s+)?(?:chuyển\s+(?:sang|về|tới|đến)\s+)?(?:sinh\s+)?(?:sống|ở)|"
    r"nơi\s+ở(?:\s+của\s+(?:mình|tôi|em))?(?:\s+hiện\s+tại)?\s+(?:là|ở|tại)|"
    r"(?:chuyển|cập\s+nhật|dời)\s+(?:sang|về|tới|đến)\s+(?:sống(?:\s+(?:ở|tại))?|ở|tại)"
    r")(?:\s+(?:ở|tại))?\s+(?P<rest>.+)",
    re.IGNORECASE,
)
_LOCATION_BARE_MOVE_RE = re.compile(
    r"\b(?:chuyển|cập\s+nhật|dời)\s+(?:sang|về|tới|đến)\s+(?P<rest>.+)",
    re.IGNORECASE,
)
_WORK_IN_CITY_RE = re.compile(
    r"(?:mình|tôi|em)\s+(?:hiện\s+)?(?:đang\s+|vẫn\s+)?làm\s+việc\s+(?:ở|tại)\s+(?P<rest>.+)",
    re.IGNORECASE,
)
_NON_PLACE_WORDS = {
    "nhà", "đó", "đây", "đâu", "quán", "công", "văn", "trường", "startup", "team",
    "phòng", "lớp", "xa", "gần", "trong", "ngoài", "bộ", "bên", "cạnh", "mỗi",
}

_PROFESSION_PATTERNS = (
    re.compile(
        r"(?:nghề\s+nghiệp|nghề|công\s+việc)(?:\s+của\s+(?:mình|tôi|em))?(?:\s+hiện\s+tại)?\s+(?:thì\s+)?(?:vẫn\s+)?(?:là|chuyển\s+sang)\s+(?P<val>.+)",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:(?:mình|tôi|em)\s+(?:hiện\s+)?(?:đang\s+|vẫn\s+)?|(?:hiện\s+)?(?:đang|vẫn)\s+)làm(?:\s+nghề|\s+vị\s+trí)?\s+(?P<val>.+)",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:giờ|hiện\s+tại|nay|đã)\s+(?:mình\s+|tôi\s+|em\s+)?chuyển\s+sang(?:\s+làm)?\s+(?P<val>.+)",
        re.IGNORECASE,
    ),
    re.compile(
        r"^nghề(?:\s+nghiệp)?(?:\s+hiện\s+tại)?\s+(?P<explicit>là\s+)?(?P<val>.+)$",
        re.IGNORECASE,
    ),
)
_PROFESSION_BAD_PREFIXES = (
    "việc", "sạch", "bài", "lab", "demo", "test", "được", "xong", "lại", "thêm",
    "tốt", "rõ", "gọn", "sai", "đúng", "chuyện", "gì", "nào", "đâu", "vậy",
    "mới", "cũ", "mất", "hỏng", "nó", "người", "nên", "sống", "ở",
)

_STYLE_PATTERNS = (
    re.compile(
        r"(?:style|kiểu|cách)\s+(?:trả\s+lời|giải\s+thích|trình\s+bày)(?:\s+(?:của\s+)?(?:mình|tôi|em))?(?:\s+(?:mình|tôi|em)\s+thích|\s+cũng\s+vẫn\s+giữ\s+nguyên)?(?:\s*(?::|,|\blà\b)\s*|\s+)(?P<val>.+)",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:hãy|nên|muốn(?:\s+bạn)?|cần|giữ)\s+(?:câu\s+)?trả\s+lời\s+(?:thành\s+|theo\s+(?:dạng\s+)?)?(?P<val>.+)",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:câu\s+)?trả\s+lời\s+(?:thành\s+|theo\s+(?:dạng\s+)?)(?P<val>.+)",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:câu\s+)?trả\s+lời\s+(?P<val>(?:ngắn|gọn|chi tiết|\d+\s+bullet|bullet|có\s+cấu\s+trúc).*)",
        re.IGNORECASE,
    ),
)
_STYLE_DESCRIPTOR_RE = re.compile(
    r"(?:ngắn|gọn|bullet|chi tiết|dài|ví dụ|thực tế|thực chiến|rõ ý|cấu trúc|trade-off|số liệu|định lượng)",
    re.IGNORECASE,
)

_DRINK_PATTERNS = (
    re.compile(
        r"(?:đồ\s+uống|thức\s+uống)(?:\s+yêu\s+thích|\s+ưa\s+thích|\s+ruột)?(?:\s+của\s+(?:mình|tôi|em))?\s+(?:vẫn\s+)?là\s+(?P<val>.+)",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:mình|tôi|em)\s+(?:vẫn\s+|rất\s+|hay\s+)?(?:thích\s+uống|uống)\s+(?P<val>.+)",
        re.IGNORECASE,
    ),
)

_FOOD_PATTERNS = (
    re.compile(
        r"(?:món\s+ăn|món)(?:\s+yêu\s+thích|\s+ưa\s+thích|\s+ruột)?(?:\s+của\s+(?:mình|tôi|em))?\s+(?:vẫn\s+)?là\s+(?P<val>.+)",
        re.IGNORECASE,
    ),
    re.compile(r"(?:mình|tôi|em)\s+(?:rất\s+)?thích\s+ăn\s+(?P<val>.+)", re.IGNORECASE),
    re.compile(r"ăn\s+(?P<val>.+?)\s+và\s+thấy\s+(?:đúng\s+là\s+)?món\s+ruột", re.IGNORECASE),
)

_PET_PATTERNS = (
    re.compile(r"(?:mình|tôi|em)\s+(?:đang\s+|có\s+)?nuôi\s+(?:một\s+)?(?P<val>.+)", re.IGNORECASE),
    re.compile(r"thú\s+cưng(?:\s+của\s+(?:mình|tôi|em))?\s+là\s+(?P<val>.+)", re.IGNORECASE),
)

_INTERESTS_RE = re.compile(
    r"(?:mình|tôi|em)\s+(?:còn\s+|vẫn\s+|rất\s+|đang\s+)?(?:thích|quan\s+tâm(?:\s+nhiều)?\s+(?:đến|tới)|đang\s+học(?:\s+thêm)?\s+về)\s+(?P<val>.+)",
    re.IGNORECASE,
)
_INTEREST_BAD_PREFIXES = (
    "cách ", "kiểu ", "so sánh", "các câu trả lời", "những câu trả lời",
    "tin này", "markdown vì", "uống ", "ăn ", "sự ", "việc ", "và ",
)


def estimate_tokens(text: str) -> int:
    """Ước lượng số token dựa trên độ dài ký tự sau khi chuẩn hoá khoảng trắng."""

    cleaned = (text or "").strip()
    if not cleaned:
        return 0
    return (len(cleaned) + 3) // 4


@dataclass
class UserProfileStore:
    """Persistent storage for `User.md`."""

    root_dir: Path

    def path_for(self, user_id: str) -> Path:
        """Ánh xạ mỗi `user_id` tới một file `User.md` cô lập bên trong `root_dir`."""

        if not isinstance(user_id, str):
            raise ValueError("user_id must be a string")
        stripped = user_id.strip()
        if not stripped:
            raise ValueError("user_id must not be empty")
        if (
            stripped in {".", ".."}
            or "/" in stripped
            or "\\" in stripped
            or ".." in stripped
            or ":" in stripped
            or "\x00" in stripped
        ):
            raise ValueError(f"Unsafe user_id rejected: {user_id!r}")

        if re.fullmatch(r"[a-z0-9_-]+", stripped) and stripped.upper() not in _WINDOWS_RESERVED_NAMES:
            safe_dir = stripped
        else:
            slug = re.sub(r"[^a-z0-9_-]+", "_", stripped.casefold()).strip("_") or "user"
            digest = hashlib.sha256(stripped.encode("utf-8")).hexdigest()[:12]
            safe_dir = f"{slug[:48]}-{digest}"

        root = Path(self.root_dir)
        target = root / safe_dir / "User.md"
        if not target.resolve().is_relative_to(root.resolve()):
            raise ValueError(f"Resolved profile path escapes root_dir: {target}")
        return target

    def read_text(self, user_id: str) -> str:
        """Đọc nội dung `User.md` của user; trả chuỗi rỗng nếu chưa tồn tại."""

        path = self.path_for(user_id)
        if not path.exists():
            return ""
        return path.read_text(encoding="utf-8")

    def write_text(self, user_id: str, content: str) -> Path:
        """Ghi toàn bộ nội dung `User.md` với UTF-8 và LF để kích thước byte nhất quán."""

        path = self.path_for(user_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8", newline="\n")
        return path

    def edit_text(self, user_id: str, search_text: str, replacement: str) -> bool:
        """Thay thế đúng lần xuất hiện đầu tiên của `search_text` trong `User.md`."""

        if not search_text:
            return False
        path = self.path_for(user_id)
        if not path.exists():
            return False
        current = path.read_text(encoding="utf-8")
        if search_text not in current:
            return False
        updated = current.replace(search_text, replacement, 1)
        if updated == current:
            return False
        path.write_text(updated, encoding="utf-8", newline="\n")
        return True

    def file_size(self, user_id: str) -> int:
        """Trả về kích thước file `User.md` theo byte (0 nếu chưa có file)."""

        path = self.path_for(user_id)
        return path.stat().st_size if path.exists() else 0

    def read_facts(self, user_id: str) -> dict[str, str]:
        """Phân tích các dòng fact có cấu trúc từ `User.md` thành dict."""

        text = self.read_text(user_id)
        facts: dict[str, str] = {}
        for line in text.splitlines():
            match = _PROFILE_LINE_RE.match(line.strip())
            if match:
                key, value = match.group("key"), normalize_text(match.group("val"))
                if key in PROFILE_FIELDS and value:
                    facts[key] = value
        return facts

    def upsert_facts(self, user_id: str, updates: dict[str, str]) -> Path:
        """Gộp fact mới vào `User.md`, giữ thứ tự ổn định và ghi đè fact đơn trị."""

        path = self.path_for(user_id)
        cleaned_updates = {
            k: normalize_text(v)
            for k, v in updates.items()
            if k in PROFILE_FIELDS and normalize_text(v)
        }
        if not cleaned_updates:
            return path

        existing_text = self.read_text(user_id)
        current_facts = self.read_facts(user_id)
        merged = dict(current_facts)
        _merge_fact_dict(merged, cleaned_updates)

        if existing_text and current_facts and set(merged) == set(current_facts):
            changed_keys = [k for k in merged if merged[k] != current_facts.get(k)]
            if len(changed_keys) == 1:
                k = changed_keys[0]
                label = PROFILE_FIELDS[k]
                old_line = f"- {label} ({k}): {current_facts[k]}"
                new_line = f"- {label} ({k}): {merged[k]}"
                if self.edit_text(user_id, old_line, new_line):
                    return path

        return self.write_text(user_id, _render_profile_markdown(merged))


def _merge_fact_dict(target: dict[str, str], updates: dict[str, str]) -> list[str]:
    """Gộp `updates` vào `target` tại chỗ và trả về các giá trị cũ bị thay thế."""

    superseded: list[str] = []
    for key, value in updates.items():
        if key in _SCALAR_FIELDS and key in target:
            old_val = target[key]
            if old_val.casefold() != value.casefold():
                superseded.append(old_val.casefold())
            target[key] = value
        elif key not in target:
            target[key] = value
        elif key == "response_style":
            target[key] = _merge_style_values(target[key], value)
        else:
            target[key] = _merge_comma_items(target[key], value, max_items=8)
    return superseded


def _merge_comma_items(existing: str, incoming: str, max_items: int = 8) -> str:
    """Gộp danh sách mục tách bởi dấu phẩy/`và`, loại trùng không phân biệt hoa thường."""

    items: list[str] = []
    seen: set[str] = set()
    for source in (existing, incoming):
        parts = re.split(r"\s*,\s*|\s+và\s+", source)
        for part in parts:
            cleaned = normalize_text(part)
            key = cleaned.casefold()
            if cleaned and key not in seen:
                seen.add(key)
                items.append(cleaned)
    return ", ".join(items[:max_items])


def _merge_style_values(existing: str, incoming: str, max_clauses: int = 3) -> str:
    """Gộp mô tả style trả lời mà vẫn giữ giới hạn kích thước hồ sơ."""

    existing_cf = existing.casefold()
    incoming_cf = incoming.casefold()
    if incoming_cf in existing_cf:
        return existing
    if existing_cf in incoming_cf:
        return incoming

    clauses: list[str] = []
    seen: set[str] = set()
    for item in [existing, incoming]:
        for part in item.split("; "):
            cleaned = normalize_text(part)
            if cleaned and cleaned.casefold() not in seen:
                seen.add(cleaned.casefold())
                clauses.append(cleaned)
    return "; ".join(clauses[-max_clauses:])


def _render_profile_markdown(facts: dict[str, str]) -> str:
    """Định dạng dict fact thành nội dung `User.md` chuẩn."""

    lines = ["# User Profile", ""]
    for key, label in PROFILE_FIELDS.items():
        if key in facts and facts[key]:
            lines.append(f"- {label} ({key}): {facts[key]}")
    return "\n".join(lines) + "\n"


def _is_question(sentence: str) -> bool:
    """Nhận diện câu hỏi hoặc yêu cầu nhắc lại (kể cả khi không có dấu `?`)."""

    stripped = normalize_text(sentence)
    if not stripped:
        return True
    if stripped.endswith("?"):
        return True
    return bool(_QUESTION_CUES_RE.search(stripped))


def _clean_tail(text: str, stop_regex: re.Pattern[str]) -> str:
    """Cắt phần đuôi câu thừa tại ranh giới ngữ cảnh."""

    cleaned = normalize_text(text).strip(" .,:;!?\"'")
    match = stop_regex.search(cleaned)
    if match:
        cleaned = cleaned[: match.start()]
    return normalize_text(cleaned).strip(" .,:;!?\"'")


def _extract_leading_proper_place(text: str) -> str:
    """Trích tên địa danh viết hoa ở đầu cụm (hỗ trợ địa danh ngoài KNOWN_LOCATIONS)."""

    cleaned = normalize_text(text).strip(" .,:;!?\"'")
    if not cleaned:
        return ""
    tokens = cleaned.split()
    first = tokens[0].strip(",.;:!?")
    if first.casefold() in _NON_PLACE_WORDS or not first[:1].isupper():
        return ""
    collected: list[str] = []
    for tok in tokens[:4]:
        word = tok.strip(",.;:!?")
        if not word or word.casefold() in _NON_PLACE_WORDS:
            break
        if word[:1].isupper() or (collected and word.casefold() in {"de", "la", "le"}):
            collected.append(word)
        else:
            break
    return " ".join(collected)


def _extract_location_from_rest(rest: str) -> str:
    """Lấy địa danh ở đầu phần vị ngữ chỉ nơi ở."""

    cleaned = normalize_text(rest).strip(" .,:;!?\"'")
    if not cleaned:
        return ""
    known = find_known_locations(cleaned)
    if known and known[0][1] == 0:
        return known[0][0]
    return _extract_leading_proper_place(cleaned)


def _extract_name(clause: str) -> str:
    for pattern in _NAME_PATTERNS:
        match = pattern.search(clause)
        if not match:
            continue
        candidate = _clean_tail(
            match.group("val"),
            re.compile(
                r"\s+(?:và|hiện|đang|sống|ở|làm|thích|muốn|nhưng|còn|nhé|nha|ạ|rồi)\b",
                re.IGNORECASE,
            ),
        )
        words = candidate.split()
        if not candidate or len(words) > 5 or _INTERROGATIVE_VALUE_RE.match(candidate):
            continue
        if pattern is _NAME_PATTERNS[2]:
            lowered = candidate.casefold()
            if any(lowered == sw or lowered.startswith(sw + " ") for sw in _NAME_STOP_WORDS):
                continue
            if not any(w[:1].isupper() for w in words):
                continue
        return candidate
    return ""


def _extract_location(clause: str) -> str:
    trans = _LOCATION_TRANSITION_RE.search(clause)
    if trans:
        new_part = normalize_text(trans.group("new"))
        known_new = find_known_locations(new_part)
        if known_new and known_new[0][1] == 0:
            return known_new[0][0]
        if _LOCATION_CUE_IN_CLAUSE_RE.search(clause):
            place = _extract_leading_proper_place(new_part)
            if place:
                return place

    pos_match = _LOCATION_POSITIVE_RE.search(clause)
    if pos_match:
        place = _extract_location_from_rest(pos_match.group("rest"))
        if place:
            return place

    bare_move = _LOCATION_BARE_MOVE_RE.search(clause)
    if bare_move:
        known = find_known_locations(normalize_text(bare_move.group("rest")))
        if known and known[0][1] == 0:
            return known[0][0]

    work_match = _WORK_IN_CITY_RE.search(clause)
    if work_match:
        place = _extract_location_from_rest(work_match.group("rest"))
        if place:
            return place

    tail_loc = re.search(r"\b(?:ở|tại)\s+(?P<rest>.+)$", clause, re.IGNORECASE)
    if tail_loc and not re.search(r"\b(?:đi biển|du lịch|đi chơi|họp|nghỉ|quán|gần)\b", clause, re.IGNORECASE):
        rest = normalize_text(tail_loc.group("rest"))
        known = find_known_locations(rest)
        if known and known[0][1] == 0:
            return known[0][0]
    return ""


def _extract_profession(clause: str) -> str:
    for pattern in _PROFESSION_PATTERNS:
        match = pattern.search(clause)
        if not match:
            continue
        val = _clean_tail(
            match.group("val"),
            re.compile(
                r"\s+(?:cho|tại|ở|với|nữa|nhé|nha|ạ|rồi|chứ|nhưng|không đổi|để|vì)\b",
                re.IGNORECASE,
            ),
        )
        if not val or _INTERROGATIVE_VALUE_RE.match(val):
            continue
        if pattern is _PROFESSION_PATTERNS[3] and not match.group("explicit"):
            if not val[:1].isupper():
                continue
        lowered = val.casefold()
        if any(lowered == p or lowered.startswith(p + " ") for p in _PROFESSION_BAD_PREFIXES):
            continue
        known_locs = find_known_locations(val)
        if known_locs and known_locs[0][1] == 0:
            continue
        if len(val.split()) > 6:
            continue
        return val
    return ""


def _extract_response_style(segment: str) -> str:
    for pattern in _STYLE_PATTERNS:
        match = pattern.search(segment)
        if not match:
            continue
        val = _clean_tail(
            match.group("val"),
            re.compile(
                r"\s+(?:khi có thể|như mình từng nhắc|nhé|nha|ạ|trong stress test|hơn là nói)\b",
                re.IGNORECASE,
            ),
        )
        val = re.sub(r"\s+khi\s+nói\s+về\s+AI$", "", val, flags=re.IGNORECASE).strip()
        if not val or _INTERROGATIVE_VALUE_RE.match(val):
            continue
        if not _STYLE_DESCRIPTOR_RE.search(val):
            continue
        return val
    return ""


def _extract_drink(clause: str) -> str:
    for pattern in _DRINK_PATTERNS:
        match = pattern.search(clause)
        if not match:
            continue
        val = _clean_tail(
            match.group("val"),
            re.compile(r"\s+(?:như cũ|mỗi ngày|buổi sáng|nhé|nha|ạ)\b", re.IGNORECASE),
        )
        if val and not _INTERROGATIVE_VALUE_RE.match(val) and len(val.split()) <= 6:
            return val
    return ""


def _extract_food(clause: str) -> str:
    for pattern in _FOOD_PATTERNS:
        match = pattern.search(clause)
        if not match:
            continue
        val = _clean_tail(
            match.group("val"),
            re.compile(r"\s+(?:như cũ|mỗi ngày|buổi trưa|nhé|nha|ạ)\b", re.IGNORECASE),
        )
        if val and not _INTERROGATIVE_VALUE_RE.match(val) and len(val.split()) <= 6:
            return val
    return ""


def _extract_pet(clause: str) -> str:
    for pattern in _PET_PATTERNS:
        match = pattern.search(clause)
        if not match:
            continue
        val = _clean_tail(
            match.group("val"),
            re.compile(r"\s+(?:vì|để|nên|mà|nhé|nha|ạ)\b", re.IGNORECASE),
        )
        if val and not _INTERROGATIVE_VALUE_RE.match(val) and len(val.split()) <= 8:
            return val
    return ""


def _extract_interests(segment: str) -> str:
    match = _INTERESTS_RE.search(segment)
    if not match:
        return ""
    val = _clean_tail(
        match.group("val"),
        re.compile(
            r"(?:,\s*|\s+)*\b(?:và\s+)?(?:cách|kiểu)\s+(?:giải thích|trả lời|trình bày)\b",
            re.IGNORECASE,
        ),
    )
    val = _clean_tail(val, re.compile(r"\s+(?:hơn là|nhé|nha|ạ)\b", re.IGNORECASE))
    val = re.sub(r"(?:,\s*|\s+)+\bvà$", "", val, flags=re.IGNORECASE).strip(" ,")
    if not val or _INTERROGATIVE_VALUE_RE.match(val):
        return ""
    lowered = val.casefold()
    if any(lowered.startswith(prefix) for prefix in _INTEREST_BAD_PREFIXES):
        return ""
    if len(val.split()) > 12:
        return ""
    return val


def _positive_runs(segment: str) -> list[str]:
    """Loại các vế phủ định/nhiễu theo dấu phẩy và nối lại các chuỗi vế khẳng định liên tiếp."""

    runs: list[str] = []
    current: list[str] = []
    for raw_clause in _FINE_CLAUSE_SPLIT_RE.split(segment):
        clause = normalize_text(raw_clause)
        if not clause or _NEGATION_OR_NOISE_RE.search(clause):
            if current:
                runs.append(", ".join(current))
                current = []
            continue
        current.append(clause)
    if current:
        runs.append(", ".join(current))
    return runs


def extract_profile_updates(message: str) -> dict[str, str]:
    """Trích xuất các fact ổn định từ tin nhắn người dùng, bỏ qua câu hỏi và nhiễu."""

    normalized = normalize_text(message)
    if not normalized:
        return {}

    updates: dict[str, str] = {}
    for sentence in split_sentences(normalized):
        if _is_question(sentence):
            continue

        for segment in _CONTRAST_SPLIT_RE.split(sentence):
            segment = normalize_text(segment)
            if not segment:
                continue

            for run in _positive_runs(segment):
                style = _extract_response_style(run)
                if style:
                    updates["response_style"] = (
                        _merge_style_values(updates["response_style"], style)
                        if "response_style" in updates
                        else style
                    )

                interests = _extract_interests(run)
                if interests:
                    updates["interests"] = (
                        _merge_comma_items(updates["interests"], interests, max_items=8)
                        if "interests" in updates
                        else interests
                    )

                for raw_clause in _FINE_CLAUSE_SPLIT_RE.split(run):
                    for subclause in _CONJUNCTION_ACTION_SPLIT_RE.split(raw_clause):
                        clause = normalize_text(subclause)
                        if not clause:
                            continue
                        if name := _extract_name(clause):
                            updates["name"] = name
                        if location := _extract_location(clause):
                            updates["location"] = location
                        if profession := _extract_profession(clause):
                            updates["profession"] = profession
                        if drink := _extract_drink(clause):
                            updates["favorite_drink"] = drink
                        if food := _extract_food(clause):
                            updates["favorite_food"] = food
                        if pet := _extract_pet(clause):
                            updates["pet"] = pet

    return updates


def _deduplicate_sentences_in_message(text: str) -> str:
    """Rút gọn văn bản bị lặp câu trong một message đơn lẻ trước khi tóm tắt."""

    seen: set[str] = set()
    kept: list[str] = []
    for sentence in split_sentences(text):
        key = sentence.casefold()
        if key not in seen:
            seen.add(key)
            kept.append(sentence)
    return " ".join(kept) if kept else normalize_text(text)


def _truncate_at_word(text: str, max_chars: int = 100) -> str:
    """Cắt ngắn văn bản theo ranh giới từ để summary luôn gọn."""

    cleaned = normalize_text(text)
    if len(cleaned) <= max_chars:
        return cleaned
    clipped = cleaned[: max_chars - 3].rsplit(" ", 1)[0].strip()
    if not clipped:
        clipped = cleaned[: max_chars - 3].strip()
    return clipped + "..."


def _build_message_snippet(role: str, content: str) -> str:
    deduped = _deduplicate_sentences_in_message(content)
    if not deduped:
        return ""
    return f"- [{role}] {_truncate_at_word(deduped, max_chars=100)}"


def _select_bounded_items(items: list[str], max_items: int) -> list[str]:
    """Giữ câu mở đầu làm neo cộng với các mục gần nhất trong giới hạn `max_items`."""

    if max_items <= 0:
        return []
    if len(items) <= max_items:
        return list(items)
    if max_items == 1:
        return [items[-1]]
    return [items[0], *items[-(max_items - 1) :]]


def _format_summary(pinned_facts: dict[str, str], highlights: list[str], max_items: int = 4) -> str:
    """Kết hợp fact ổn định đã ghim và các highlight gần nhất thành chuỗi summary."""

    parts: list[str] = []
    if pinned_facts:
        fact_items = [
            f"{PROFILE_FIELDS[k]}: {pinned_facts[k]}"
            for k in PROFILE_FIELDS
            if k in pinned_facts and pinned_facts[k]
        ]
        if fact_items:
            parts.append("Thông tin chính: " + "; ".join(fact_items))

    selected = _select_bounded_items(highlights, max_items=max_items)
    parts.extend(selected)
    return "\n".join(parts).strip()


def summarize_messages(messages: list[dict[str, str]], max_items: int = 6) -> str:
    """Tạo bản tóm tắt gọn cho danh sách tin nhắn cũ."""

    pinned_facts: dict[str, str] = {}
    highlights: list[str] = []
    seen_highlights: set[str] = set()

    for msg in messages:
        role = str(msg.get("role", "user"))
        content = normalize_text(str(msg.get("content", "")))
        if not content:
            continue
        if role == "user":
            _merge_fact_dict(pinned_facts, extract_profile_updates(content))

        snippet = _build_message_snippet(role, content)
        if snippet and snippet.casefold() not in seen_highlights:
            seen_highlights.add(snippet.casefold())
            highlights.append(snippet)

    return _format_summary(pinned_facts, highlights, max_items=max_items)


@dataclass
class CompactMemoryManager:
    """Quản lý bộ nhớ hội thoại theo thread: giữ message gần nhất và nén lịch sử cũ."""

    threshold_tokens: int
    keep_messages: int
    state: dict[str, dict[str, object]] = field(default_factory=dict)

    def _get_or_create_thread(self, thread_id: str) -> dict[str, object]:
        if thread_id not in self.state:
            self.state[thread_id] = {
                "messages": [],
                "summary": "",
                "compactions": 0,
                "_pinned_facts": {},
                "_highlights": [],
            }
        return self.state[thread_id]

    def append(self, thread_id: str, role: str, content: str) -> None:
        """Thêm message vào thread và nén phần cũ vào summary nếu vượt ngưỡng."""

        entry = self._get_or_create_thread(thread_id)
        messages: list[dict[str, str]] = entry["messages"]  # type: ignore[assignment]
        messages.append({"role": role, "content": content})

        summary_str = str(entry["summary"])
        total_tokens = estimate_tokens(summary_str) + sum(
            estimate_tokens(m["content"]) for m in messages
        )
        keep = max(0, int(self.keep_messages))
        if total_tokens <= self.threshold_tokens or len(messages) <= keep:
            return

        if keep > 0:
            older = messages[:-keep]
            recent = messages[-keep:]
        else:
            older = list(messages)
            recent = []

        pinned_facts: dict[str, str] = entry["_pinned_facts"]  # type: ignore[assignment]
        highlights: list[str] = entry["_highlights"]  # type: ignore[assignment]

        superseded_values: list[str] = []
        for msg in older:
            msg_role = str(msg.get("role", "user"))
            msg_content = normalize_text(str(msg.get("content", "")))
            if not msg_content:
                continue

            if msg_role == "user":
                superseded_values.extend(
                    _merge_fact_dict(pinned_facts, extract_profile_updates(msg_content))
                )

            snippet = _build_message_snippet(msg_role, msg_content)
            if snippet and all(snippet.casefold() != h.casefold() for h in highlights):
                highlights.append(snippet)

        if superseded_values:
            highlights = [
                h for h in highlights if not any(old_v in h.casefold() for old_v in superseded_values)
            ]

        highlights = _select_bounded_items(highlights, max_items=4)
        entry["_highlights"] = highlights
        entry["summary"] = _format_summary(pinned_facts, highlights, max_items=4)
        entry["messages"] = recent
        entry["compactions"] = int(entry["compactions"]) + 1

    def context(self, thread_id: str) -> dict[str, object]:
        """Trả về snapshot context của thread gồm messages, summary và compactions."""

        if thread_id not in self.state:
            return {"messages": [], "summary": "", "compactions": 0}
        entry = self.state[thread_id]
        raw_messages: list[dict[str, str]] = entry["messages"]  # type: ignore[assignment]
        return {
            "messages": [dict(m) for m in raw_messages],
            "summary": str(entry["summary"]),
            "compactions": int(entry["compactions"]),
        }

    def compaction_count(self, thread_id: str) -> int:
        """Trả về số lần thread này đã thực hiện compact."""

        if thread_id not in self.state:
            return 0
        return int(self.state[thread_id]["compactions"])
