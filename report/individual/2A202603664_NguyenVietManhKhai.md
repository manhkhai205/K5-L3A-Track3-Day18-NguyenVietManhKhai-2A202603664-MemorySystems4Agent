# Báo cáo cá nhân — Day18 Track3: Memory Systems for AI Agent

## Thông tin và cách tái hiện

- **Họ và tên:** Nguyễn Viết Mạnh Khải
- **MSSV:** `2A202603664`
- **Link repo và commit gốc / trạng thái code:**
  - Repo: [K5-L3A-Track3-Day18-NguyenVietManhKhai-2A202603664-MemorySystems4Agent](https://github.com/manhkhai205/K5-L3A-Track3-Day18-NguyenVietManhKhai-2A202603664-MemorySystems4Agent)
  - Commit gốc trước khi triển khai bài làm: `fab9df1` (code nộp bài là các thay đổi trên working tree từ mốc `fab9df1`; cập nhật hash commit nộp cuối trước khi push lên GitHub).
- **Môi trường thực tế:** Python `3.13.2`, hệ điều hành Windows (`Microsoft Windows NT 10.0.26300.0`).
- **Lệnh cài đặt và kiểm chứng từ root repo:**

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -r lab/config/requirements.txt
python lab/tools/check_frozen.py
python lab/tools/test_lab.py lab/tests/autograder -q
python lab/tools/test_lab.py lab/tests/student -q
python lab/tools/test_lab.py -q
python lab/src/benchmark.py
```

---

## Thiết kế CP1–CP3

### 1. Kiến trúc tách 3 lớp bộ nhớ
Hệ thống phân tách rõ hai agent trong chế độ offline xác định (`force_offline=True`):
- **`BaselineAgent` (`lab/src/agent_baseline.py`):** chỉ duy trì `self.sessions[thread_id]` (`SessionState`) trên RAM với toàn bộ lịch sử tin nhắn của riêng thread đó; không đọc/ghi `User.md`, không compact lịch sử (`compaction_count == 0`, `memory_file_size == 0`). Khi chuyển sang `thread_id` mới (kể cả cùng `user_id`), toàn bộ lịch sử trước đó không được mang sang.
- **`AdvancedAgent` (`lab/src/agent_advanced.py`):** kết hợp ba lớp bộ nhớ từ `lab/src/memory_store.py`:
  1. **Within-session recent messages:** giữ nguyên văn `compact_keep_messages` tin nhắn gần nhất trong thread để đảm bảo mạch hội thoại ngắn hạn.
  2. **Persistent profile (`UserProfileStore` / `User.md`):** lưu trữ lâu dài các fact ổn định của từng user trên đĩa, đọc lại được sau khi khởi tạo instance `AdvancedAgent` mới.
  3. **Compact memory (`CompactMemoryManager`):** nén phần tin nhắn cũ khi tổng token vượt ngưỡng `compact_threshold_tokens` thành `summary` gọn gàng.

### 2. Bộ ước lượng token (`estimate_tokens`)
- Triển khai tại `estimate_tokens(text)` trong `lab/src/memory_store.py`.
- Chuẩn hóa khoảng trắng đầu/cuối bằng `.strip()`: trả `0` nếu chuỗi rỗng, ngược lại trả `(len(cleaned) + 3) // 4` (kiểu `int` dương, ổn định và dùng chung cho `CompactMemoryManager`, `BaselineAgent`, `AdvancedAgent` và `benchmark.py`).

### 3. Lưu trữ `User.md`, bảo vệ đường dẫn và cô lập người dùng
- **`UserProfileStore` (`lab/src/memory_store.py`):**
  - `path_for(user_id)`: từ chối giá trị không hợp lệ (rỗng, `.`, `..`, hoặc chứa `/`, `\`, `..`, `:`, `\x00`) bằng `ValueError`; tránh tên thiết bị đặc biệt của Windows (`CON`, `PRN`, `AUX`, `NUL`, `COM1..9`, `LPT1..9`) và dùng thêm hậu tố SHA-256 rút gọn nếu `user_id` chứa chữ hoa, khoảng trắng hoặc ký tự Unicode để không bị đụng file trên hệ thống file không phân biệt hoa/thường. Kiểm tra lần cuối bằng `target.resolve().is_relative_to(root.resolve())`.
  - `read_text`, `write_text`, `edit_text`, `file_size`: luôn ghi UTF-8 với xuống dòng LF (`newline="\n"`) để `file_size` khớp tuyệt đối với `len(content.encode("utf-8"))`; `edit_text` chỉ thay thế tối đa **1 lần xuất hiện đầu tiên** (`replace(..., 1)`).
  - `read_facts` và `upsert_facts`: lưu hồ sơ dưới dạng Markdown có cấu trúc (`- <Nhãn> (<key>): <giá trị>`) theo 8 trường của `PROFILE_FIELDS`. Khi chỉ có 1 trường đã tồn tại bị thay đổi, `upsert_facts` ưu tiên gọi `edit_text` sửa trực tiếp dòng đó; nếu có trường mới, hàm ghi lại bản chuẩn hoá. Các trường đơn trị (`name`, `location`, `profession`, `favorite_drink`, `favorite_food`, `pet`) **ghi đè giá trị cũ** khi có đính chính; `response_style` và `interests` gộp các ý không trùng và giới hạn số lượng để file không phình vô hạn.
- **Cô lập thread theo user trong `AdvancedAgent`:** sử dụng khóa `_scoped_thread_id(user_id, thread_id) = f"{user_id}::{thread_id}"` trước khi đưa vào `CompactMemoryManager` để hai user khác nhau dù dùng trùng `thread_id` cũng không rò rỉ ngữ cảnh của nhau.

### 4. Trích xuất fact, xử lý đính chính và lọc nhiễu (`extract_profile_updates`)
- Tận dụng `normalize_text` (Unicode NFC), `split_sentences` và `find_known_locations` từ `lab/src/vi_text.py`.
- Quy trình xử lý trong `extract_profile_updates(message)`:
  1. Bỏ qua các câu hỏi (`_is_question`): câu kết thúc bằng `?` hoặc chứa mẫu nghi vấn/lệnh nhắc lại (`tên gì`, `ở đâu`, `phải không`, `thử nhớ lại`, `nhắc lại ...`, `tóm tắt ...`).
  2. Tách theo các liên từ tương phản (`_CONTRAST_SPLIT_RE`: `;`, `chứ`, `nhưng`, `tuy nhiên`, `mặc dù`, `dù`, `thay vì`) rồi lọc các vế chứa tín hiệu phủ định hoặc nhiễu (`_NEGATION_OR_NOISE_RE`: `không còn`, `không phải`, `không sống`, `câu đùa`, `đùa với`, `chỉ là nơi`, `đi họp`, `bay ra họp`, `lúc đầu mình nói`, `ví dụ cũ`, `thông tin cũ`, `đừng nói`, `nếu sau này`...) qua `_positive_runs`.
  3. Trích xuất các trường từ những vế khẳng định hợp lệ, xử lý nối vế hành động (`Mình ở Đà Nẵng và đang làm backend engineer...`) và kiểm tra điều kiện ngữ cảnh để không nhầm tên thú cưng thành tên người hay nhầm nghề nghiệp mới (`chuyển sang MLOps engineer`) thành địa danh.

### 5. Cơ chế compact và pipeline trả lời (`CompactMemoryManager` & `_reply_offline`)
- `CompactMemoryManager.append`: sau khi thêm tin nhắn mới, tính `total_tokens = estimate_tokens(summary) + sum(estimate_tokens(m["content"]))`. Chỉ kích hoạt nén khi `total_tokens > threshold_tokens` **và** `len(messages) > keep_messages`.
- Khi nén: giữ nguyên `keep_messages` tin nhắn gần nhất; phần `older` được trích xuất các fact ổn định đưa vào `_pinned_facts` (đồng thời loại bỏ các highlight cũ chứa giá trị đơn trị đã bị đính chính) và tạo highlight rút gọn ≤ 100 ký tự, giới hạn tối đa 4 highlight (1 câu neo đầu + các ý mới nhất) để `summary` không phình tuyến tính khi nén lặp lại nhiều lần.
- Pipeline 7 bước trong `AdvancedAgent._reply_offline`:
  `extract_profile_updates` → `upsert_facts` (nếu có fact mới) → `compact_memory.append(user)` → `_estimate_prompt_context_tokens` (`User.md + summary + recent`, tính message hiện tại đúng 1 lần) → `_offline_response` → `compact_memory.append(assistant)` → cập nhật `thread_prompt_tokens` và `thread_tokens`.

---

## Hai bảng benchmark CP4

Số liệu trích nguyên văn từ hai lần chạy độc lập `python lab/src/benchmark.py` (kết quả hai lần chạy trùng khớp hoàn toàn), log lưu tại [`lab/results/benchmark.txt`](../../lab/results/benchmark.txt):

### Standard Benchmark (10 conversations, 101 turns, 14 recall questions)

| Agent    | Agent tokens only | Prompt tokens processed | Cross-session recall | Response quality | Memory growth (bytes) | Compactions |
| -------- | ----------------: | ----------------------: | -------------------: | ---------------: | --------------------: | ----------: |
| Baseline |              3178 |                   14111 |                 0.00 |             0.50 |                     0 |           0 |
| Advanced |              2907 |                   25538 |                 1.00 |             5.00 |                   626 |           0 |

### Long-Context Stress Benchmark (1 conversation, 16 turns, 3 recall questions)

| Agent    | Agent tokens only | Prompt tokens processed | Cross-session recall | Response quality | Memory growth (bytes) | Compactions |
| -------- | ----------------: | ----------------------: | -------------------: | ---------------: | --------------------: | ----------: |
| Baseline |              2848 |                   22562 |                 0.00 |             0.50 |                     0 |           0 |
| Advanced |              2745 |                    9196 |                 1.00 |             5.00 |                   507 |          13 |

### Phép đo, công thức và giao thức state sạch (`lab/src/benchmark.py`)
- **Cross-session recall (`recall_points`):** chuẩn hóa đáp án và các chuỗi trong `expected_contains` bằng Unicode NFC + `casefold()`. Đủ tất cả chuỗi kỳ vọng = `1.0`, khớp một phần = `0.5`, không khớp chuỗi nào hoặc danh sách kỳ vọng rỗng = `0.0`.
- **Response quality (`heuristic_quality`, thang 0.0–5.0):**
  $$\text{quality} = \min\big(5.0,\ \text{Coverage} + \text{Substance} + \text{Directness}\big)$$
  - `Coverage` (`0.0–3.5`): $3.5 \times \frac{\text{số chuỗi expected khớp}}{\text{tổng chuỗi expected}}$.
  - `Substance / Honesty` (`0.5` hoặc `1.0`): trả lời rỗng = `0.0`; từ chối trung thực (`"chưa có thông tin"` hoặc `"không biết"`) = `0.5`; độ dài gọn hợp lý trong `[10, 400]` ký tự = `1.0` (ngoài khoảng = `0.5`).
  - `Directness / Structure` (`0.0` hoặc `0.5`): cộng `0.5` nếu có ít nhất 1 fact khớp, độ dài $\le 350$ ký tự và có cấu trúc (`:`, `- ` hoặc ` là `).
  - *Phạm vi:* đây là heuristic tự động dùng cho chế độ mô phỏng offline, chỉ kiểm tra độ phủ từ khóa và định dạng trả lời chứ **không phải đánh giá ngữ nghĩa của LLM thật**.
- **Phạm vi cộng token/prompt/compact & state sạch:** cả `Agent tokens only`, `Prompt tokens processed` và `Compactions` đều cộng tổng trên **toàn bộ training threads và tất cả recall threads** (mỗi câu recall chạy trên một thread mới riêng ngay sau conversation tương ứng). `Memory growth (bytes)` bằng tổng kích thước `User.md` của tất cả user trong suite sau khi chạy trừ trước khi chạy. Mỗi suite chạy trong `tempfile.TemporaryDirectory()` riêng qua `dataclasses.replace(config, state_dir=...)` để đảm bảo bắt đầu từ trạng thái sạch, không giữ hồ sơ thừa giữa các lần chạy và kết quả lặp lại 100%.

---

## Phân tích và test CP5

### 1. Phân tích kết quả & đánh đổi (trade-off)
- **Recall qua instance mới và phiên mới:** ở cả hai bảng, `Baseline` đạt `0.00` recall vì mọi câu hỏi recall đều chạy trên `thread_id` mới tách biệt hoàn toàn với `train_thread`. Ngược lại, `Advanced` lưu các fact vào `User.md` trên đĩa nên đạt `1.00` ở cả Standard và Stress, giữ nguyên kết quả ngay cả khi khởi tạo lại instance mới.
- **Tại sao Advanced tốn hơn Baseline ở hội thoại ngắn (Standard)?**
  - Mỗi conversation trong `conversations.json` chỉ dài 10–11 lượt, lượng ngữ cảnh chưa vượt ngưỡng `compact_threshold_tokens = 600` nên `Compactions = 0` ở cả hai agent.
  - Tuy nhiên, `Advanced` phải đưa nội dung `User.md` (lớn dần tới `626` bytes ≈ `157` token) vào prompt ở **mọi lượt** (101 lượt học + 14 lượt recall), khiến tổng `Prompt tokens processed` của `Advanced` là `25.538` — cao hơn `14.111` của `Baseline`. Đây là chi phí thực của việc tiêm persistent profile vào mỗi lượt khi hội thoại còn ngắn.
- **Tác động của compact ở thread dài (Long-Context Stress):**
  - Trong `advanced_long_context.json` (16 lượt rất dài), `Baseline` không nén nên mỗi lượt sau phải xử lý lại toàn bộ lịch sử tích lũy từ đầu, đẩy `Prompt tokens processed` lên `22.562` token ($O(N^2)$).
  - `Advanced` kích hoạt `13` lần compact, giữ chỉ `2` tin nhắn gần nhất và một `summary` giới hạn kích thước ở mức $O(1)$ cùng `User.md` (`507` bytes), giảm `Prompt tokens processed` xuống còn `9.196` token (**giảm 59.24%**) trong khi vẫn giữ `Cross-session recall = 1.00` và `Response quality = 5.00`.
- **Tăng trưởng bộ nhớ, rủi ro fact sai và giới hạn mô phỏng offline:**
  - `User.md` tăng lên `626` bytes (Standard) và `507` bytes (Stress). Nếu không kiểm soát gộp/cắt, `interests` hay `response_style` có thể phình dần theo thời gian và đội chi phí prompt cố định ở mọi lượt sau.
  - Nếu regex trích nhầm nhiễu (ví dụ câu đùa, nơi đi họp) hoặc lưu nhầm câu hỏi thành fact, sai lệch đó sẽ tồn tại dai dẳng qua nhiều phiên.
  - Trong `CompactMemoryManager`, phần tóm tắt heuristic cắt đoạn ở ≤ 100 ký tự và giữ tối đa 4 highlight: rất hiệu quả để giảm token, nhưng các chi tiết thời sự nằm ở phần giữa lịch sử dài (như độ cao Mach 1.1 của X-59 hay xác suất 80–90% của WMO trong Stress) có thể bị rơi khỏi `summary` sau nhiều lần nén nếu không được trích vào profile/pinned facts.
  - Phép đo `recall_points` so khớp chuỗi con không phân biệt được câu trả lời có liệt kê kèm phủ định đúng hay vô tình nhắc lại giá trị cũ sai (ví dụ *"không phải Đà Nẵng mà là Huế"* vẫn chứa `"Đà Nẵng"`), vì vậy cần kết hợp kiểm tra khẳng định phủ định trong test như `test_correction_questions_and_noise`.

### 2. Bộ test cá nhân & lỗi đã phát hiện, sửa chữa
- **Log kiểm chứng thực tế:**
  - Autograder cố định ([`lab/results/pytest-core.txt`](../../lab/results/pytest-core.txt)): `27 passed in 0.35s`.
  - Test cá nhân ([`lab/results/pytest-student.txt`](../../lab/results/pytest-student.txt)): `6 passed in 0.33s`.
  - Chạy toàn bộ `python lab/tools/test_lab.py -q`: `53 passed in 2.02s` (bao gồm kiểm tra file khóa, smoke, autograder và test cá nhân).
- **Mô tả các test trong `lab/tests/student/test_agents.py` (dùng `tmp_path` độc lập):**
  1. `test_user_markdown_read_write_edit`: kiểm tra mặc định rỗng, ghi UTF-8 LF khớp kích thước byte, `edit_text` chỉ thay 1 lần xuất hiện đầu và trả `False` nếu không thấy, cô lập hai user, đọc lại từ instance mới và chặn path traversal.
  2. `test_compact_trigger`: kiểm tra nén nhiều lần ở ngưỡng nhỏ (`80` tokens, giữ `2` message cuối), bảo toàn nguyên vẹn `2` message gần nhất, giữ fact đầu tiên (`"Minh Quân"`) trong `summary`, kiểm tra `summary` ngắn hơn rõ rệt so với tổng token gốc và không ảnh hưởng thread khác.
  3. `test_cross_session_recall`: dùng dữ liệu ngoài dataset (`"Minh Quân"`, `"Cần Thơ"`, `"data engineer"`) để chứng minh `Baseline` nhớ cùng thread nhưng quên ở thread mới (`memory_file_size == 0`), còn `Advanced` đọc lại đúng hồ sơ sau khi khởi tạo instance mới.
  4. `test_compact_reduces_prompt_load_on_long_thread`: chạy hội thoại 24 lượt dài để kiểm chứng `Advanced` kích hoạt compact (`> 0`) và đạt `prompt_token_usage < 50%` so với `Baseline`.
  5. `test_correction_noise_and_recall_prompt_do_not_pollute_profile` (ngoài dataset): kiểm tra đính chính nơi ở (`Vinh` → `Thủ Đức`), đính chính nghề (`kỹ sư phần mềm` → `kiến trúc sư hệ thống`), bỏ nhiễu (`Tokyo`, `Designer`) và xác nhận câu lệnh recall không dấu `?` không làm bẩn `User.md`.
  6. `test_user_isolation_even_with_shared_thread_id` (ngoài dataset): kiểm tra hai user dùng trùng `thread_id="shared"` vẫn không rò rỉ dữ liệu của nhau.
- **Lỗi thực tế đã tìm được trong quá trình phát triển và cách sửa:**
  1. *Lỗi tách vế ở câu đính chính & nhầm nghề thành địa danh:* ban đầu `_NEGATION_OR_NOISE_RE` kiểm tra trên cả đoạn trước khi tách dấu phẩy nên câu `"Mình không còn ở Đà Nẵng, giờ mình chuyển sang sống ở Huế."` bị loại bỏ cả vế sau; đồng thời mẫu `chuyển sang <X>` bắt nhầm `"chuyển sang MLOps engineer"` thành địa danh `"MLOps"`. Đã sửa bằng `_positive_runs` (lọc nhiễu theo từng vế trước khi nối lại) và tách `_LOCATION_POSITIVE_RE` khỏi `_LOCATION_BARE_MOVE_RE` (chỉ bắt `chuyển sang <địa danh>` khi có từ chỉ cư trú `sống/ở/tại` hoặc khớp `KNOWN_LOCATIONS`).
  2. *Lỗi câu recall không có dấu `?` làm bẩn `interests`:* khi chạy replay nối tiếp toàn bộ `conversations.json`, câu recall ở `conv-02` (*"Nhắc lại style trả lời mình thích và đồ uống yêu thích của mình."*) kết thúc bằng dấu `.` nên lọt qua `_is_question`, khiến `_INTERESTS_RE` ghi nhầm `"và đồ uống yêu thích của mình"` vào `User.md`. Đã sửa `_QUESTION_CUES_RE` và `_RECALL_OR_QUESTION_RE` để nhận diện các câu yêu cầu bắt đầu bằng `Nhắc lại ...` / `Tóm tắt ...` mà vẫn giữ các câu khẳng định (như *"Nhắc lại lần cuối cho chắc: ..."*), sau đó chạy lại toàn bộ dataset replay và `test_correction_noise_and_recall_prompt_do_not_pollute_profile` để xác nhận lỗi đã hết hẳn.

---

## Bonus và tự đánh giá

- **Phần Bonus (B1–B3):** Không thực hiện phần bonus (`0/10`). Toàn bộ bài làm tập trung hoàn thiện phần bắt buộc chạy offline hoàn toàn.
- **Tự đánh giá phần bắt buộc (`C1–C10`):**

| Mã | Tiêu chí | Điểm tối đa | Tự đánh giá | Bằng chứng tương ứng |
|---|---|---:|---:|---|
| C1 | Estimator dùng chung, ổn định | 5 | 5 | `estimate_tokens` trong `lab/src/memory_store.py`, pass `test_estimator_contract` |
| C2 | CRUD hồ sơ và đường dẫn user | 10 | 10 | `UserProfileStore`, pass `test_profile_crud_and_user_isolation`, `test_profile_path_containment`, `test_user_markdown_read_write_edit` |
| C3 | Compact có tác dụng | 15 | 15 | `CompactMemoryManager` + `summarize_messages`, pass các test `cp1` và `test_compact_trigger` |
| C4 | Baseline và counter | 10 | 10 | `BaselineAgent` trong `lab/src/agent_baseline.py`, pass `cp2` |
| C5 | Persistent recall | 15 | 15 | `AdvancedAgent` trong `lab/src/agent_advanced.py`, pass `cp3` và `test_cross_session_recall` |
| C6 | Correction, nhiễu, tách user | 10 | 10 | `extract_profile_updates` + `_scoped_thread_id`, pass `test_correction_questions_and_noise`, `test_advanced_user_isolation`, 2 test ngoài dataset |
| C7 | Định nghĩa chỉ số | 10 | 10 | `recall_points`, `heuristic_quality`, `format_rows` trong `lab/src/benchmark.py`, pass `cp4` |
| C8 | Giao thức benchmark | 10 | 10 | `run_agent_benchmark`, `_run_suite`, pass spy test và 2 lần chạy lặp lại giống nhau |
| C9 | Test cá nhân | 5 | 5 | `lab/tests/student/test_agents.py` (6 test có assertion thật), `lab/results/pytest-student.txt` |
| C10 | Báo cáo và bằng chứng | 10 | 10 | Báo cáo `2A202603664_NguyenVietManhKhai.md` + 3 file log trong `lab/results/` |
| | **Tổng bắt buộc** | **100** | **100** | **Bonus: 0/10** |

- **Hạn chế còn lại:** trích xuất fact dựa trên rule/regex tiếng Việt nên chưa bao quát mọi cách diễn đạt ẩn dụ hoặc ngoài mẫu; phần tóm tắt compact dùng heuristic cắt ngắn thay vì tóm tắt ngữ nghĩa bằng LLM; chưa triển khai bonus confidence threshold (B1), memory decay (B2) và live mode (B3).

---

## AI, tài liệu tham khảo và khó khăn

- **Công cụ AI và mức độ hỗ trợ:** sử dụng trợ lý lập trình AI (Antigravity) theo từng checkpoint (CP1 → CP5) để phân tích yêu cầu đề, gợi ý kiến trúc tách module, viết hàm trích xuất/nén bộ nhớ, thiết kế test bổ sung và biên tập báo cáo.
- **Cách tự kiểm chứng:** trực tiếp chạy `check_frozen.py` (39/39 file khóa khớp nguyên vẹn), chạy `pytest` trên cả autograder cố định (`27/27`) và test cá nhân (`6/6`), kiểm tra toàn bộ `53/53` test, chạy `benchmark.py` hai lần liên tiếp để đối chiếu tính lặp lại, đồng thời chạy script replay từng lượt hội thoại của cả 2 bộ dữ liệu để phát hiện và sửa 2 lỗi regex/lọc câu hỏi đã nêu ở trên.
- **Tài liệu tham khảo:** các tài liệu đặc tả trong thư mục `docs/` (`RULES.md`, `CHECKPOINTS.md`, `RUBRIC.md`, `contracts.md`, `student_guide.md`, `SUBMISSION.md`), thư viện chuẩn Python (`pathlib`, `re`, `unicodedata`, `hashlib`, `dataclasses`, `tempfile`, `json`), và `pytest`.
- **Khó khăn và quyết định thiết kế chính:**
  - Khó khăn lớn nhất là xử lý tiếng Việt tự nhiên vừa có đính chính trong cùng một câu (`chứ`, `nhưng`, dấu phẩy), vừa có nhiễu dạng câu đùa/đi họp/câu hỏi không có dấu `?`. Quyết định tách phân tích theo cấu trúc mệnh đề (`_CONTRAST_SPLIT_RE` → `_positive_runs`) và chuẩn hóa NFC trước mọi phép so khớp giúp xử lý ổn định mà không hardcode câu chữ từ dataset.
  - Với `CompactMemoryManager`, thay vì chỉ tóm tắt lại tin nhắn vừa bị đẩy ra (dễ mất fact đầu tiên sau vài lần nén như trong `test_repeated_compaction_preserves_earlier_stable_fact`), quyết định tách riêng `_pinned_facts` và giới hạn số lượng highlight giữ `summary` ổn định về kích thước khi hội thoại kéo dài.
