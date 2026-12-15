# CHG-023: bot bớt hỏi, làm khi người đã chốt phân loại, giới hạn số lượt hỏi liền

- Ngày: 2026-12-15
- Yêu cầu: "tình huống sau bot hỏi quá nhiều mà không làm, đọc tình huống và tìm hướng cải thiện" (phiếu 2FA trên
  prod, tạo qua bot Telegram 30/11). Người dùng chọn làm cả ba hướng: "làm cả sửa ngưỡng, lời dặn và giới hạn vòng hỏi
  luôn".
- Sửa: ADR-030 QĐ 4 (điều kiện dưới ngưỡng), ADR-037 QĐ 1 (khi nào phân loại lại), CHG-005 AC-2(c) (phiếu điền đủ ba
  trường không phân loại lại). Viết thành Amendment của từng ADR.

## Tình huống

Phiếu "bật xác thực 2 bước" (Nguồn phát sinh = Chỉ đạo BGĐ) do bot Telegram tạo, đã điền đủ Loại, Nhóm, Ưu tiên. Anh
Hiếu nhắn bot bốn lần (30/11, rồi ba lần ngày 15/12: "bật luôn đi", "bật đi không sao?", "bot tele xác thực được qua
otp nên cứ bật cho mọi user"). Lần nào bot cũng viết "Lượt này bot chỉ được hỏi", rồi hỏi một câu chọn cách làm. Mỗi
lượt nó nêu thêm một vướng mắc mới (Telegram/PDA, rồi Admin, rồi portal) và lặp lại câu "phiếu cần người phụ trách,
3 ngày phải có Task". Chân tin luôn là "Độ tin cậy phân loại: chưa có (ngưỡng 50%). Bot chỉ hỏi, chưa ghi gì trên
phiếu."

## Nguyên nhân (develop 1c8b22f)

1. **Phiếu không có dòng phân loại.** Lần chạy lúc tạo phiếu bị bỏ qua ("phiếu đã có đủ phân loại khi tạo", trước
   3d8dd77), nên `policy.latest_classification` trả `(None, None)`.
2. **Không biết = dưới ngưỡng.** `policy.is_below_confidence` (policy.py:257-264): `pct is None` là dưới ngưỡng, trừ
   khi run có người ra lệnh *và* công tắc "Làm luôn" bật (prod và miyano đang tắt).
3. **Không bao giờ phân loại lại.** runner.py:413-419: phiếu chưa có dòng phân loại mà người đã điền đủ ba trường thì
   không phân loại lại (CHG-005 AC-2(c)). Phiếu kẹt ở chế độ chỉ hỏi mãi, người nhắn gì cũng không mở được. Đây là việc
   (1) còn treo từ 2026-11-30.
4. **Phiếu mới cũng kẹt được.** Sau 3d8dd77 phiếu điền sẵn có chạy phân loại lúc tạo, nhưng ngưỡng so với độ tin cậy
   của model (runner.py:1012), không tính việc người đã chọn đủ. Model tự chấm thấp thì vẫn chỉ hỏi.
5. **Lượt chỉ hỏi mất luật tự quyết.** `build_reason_system` bỏ `OWN_DECISIONS_BLOCK` khi `ask_only` (prompts.py:742).
   Luật "không hỏi lại điều tự chọn được", "Bot chọn …, vì …", "luôn đưa phương án cụ thể" không tới được model. Còn
   `ASK_ONLY_BLOCK` chỉ bảo "hỏi điều cần biết để chắc", không nói hỏi về gì. Model nên hỏi "bật Staging hay bật
   luôn", câu mà trả lời xong vẫn không làm được.
6. **Không có gì chặn việc hỏi liên tiếp.** Một run chỉ được hỏi một lần (`asked_in_run`), nhưng qua nhiều run thì
   không có giới hạn nào.

## Mục tiêu

- Phân loại do người chốt thì không bị ngưỡng độ tin cậy chặn. "Người chốt" nghĩa là: người tạo phiếu đã điền đủ ba
  trường phân loại, hoặc sau đó có người sửa trường phân loại.
- Phiếu đã có đủ phân loại do người điền mà chưa có dòng phân loại thì lần chạy sau phân loại một lần để lấy đầu mục.
  Các trường người đã điền giữ nguyên.
- Lượt chỉ hỏi (vẫn còn với phiếu bot tự phân loại mà chưa chắc) nói rõ vì sao chỉ hỏi và người cần làm gì để bot làm.
  Câu hỏi là câu trả lời xong thì bot chắc hơn, không phải câu chọn cách làm.
- Người ra lệnh đã chốt một điểm thì bot không hỏi lại điểm đó. Vướng mắc nêu hết trong một lần, không nhắc lại điều đã
  nói trong luồng.
- Bot hỏi tối đa 2 lượt liền trên một phiếu. Lượt sau đó tool từ chối câu hỏi, bot phải tự chọn và đề xuất.

## Không làm

- Không đổi công tắc "Làm luôn" (act_now), quy tắc người ra lệnh (ADR-030 QĐ 6) và các điều kiện cấp tool khác.
- Không giới hạn `reply_to_requester kind=question` (hỏi người tạo qua email). Đó là kênh khác, người tạo thường thiếu
  thông tin thật.
- Không đổi `missed_scan` (việc (2) còn treo từ 2026-11-30).
- Không thêm trường vào ERP AI Setting, không cần migrate.
- Không xử lý phiếu 2FA trên prod, không deploy prod (cần người duyệt).

## Các cách đã cân nhắc

Hướng lớn người dùng đã chọn: A sửa ngưỡng, B sửa lời dặn lượt chỉ hỏi, C giới hạn vòng hỏi. Mỗi hướng có các cách
làm sau:

**A. Ngưỡng**
- A1 (chọn): phân loại do người chốt thì không dưới ngưỡng. Phiếu chưa có dòng phân loại thì phân loại một lần để
  có đầu mục (đầu mục quyết định mức trần L1..L3). Không có đầu mục, phiếu rơi về L1 và mất tool ghi.
- A2 (bỏ): chỉ bỏ ngoại lệ CHG-005 AC-2(c) để phiếu được phân loại lại, ngưỡng vẫn so với model. Model chấm thấp thì
  vẫn kẹt (nguyên nhân 4).
- A3 (bỏ): coi "không biết" là trên ngưỡng. Mất lớp an toàn cho phiếu bot chưa phân loại được.

**B. Lời dặn lượt chỉ hỏi**
- B1 (chọn): chân tin do hệ thống viết bằng lời thường, kèm cách mở khóa. Thêm vài dòng vào `ASK_ONLY_BLOCK` về nội
  dung câu hỏi.
- B2 (bỏ): bật lại cả `OWN_DECISIONS_BLOCK` ở lượt chỉ hỏi. Khối đó nói về làm, chọn, approval_steps, những thứ lượt
  chỉ hỏi không có. Nó sẽ va với ASK_ONLY_BLOCK.

**C. Giới hạn vòng hỏi**
- C1 (chọn): tool `post_comment` từ chối `kind=hoi` khi bot đã hỏi 2 lượt liền, cộng thêm luật trong prompt.
- C2 (bỏ): chỉ sửa prompt. Prompt đã có "chỉ hỏi khi thiếu thông tin bắt buộc, hỏi đúng một câu" mà vẫn bị lách.
- C3 (để sau): số lượt là trường trong ERP AI Setting. Cần migrate prod; dùng hằng số trước, cần thì làm sau.

## Thiết kế

### A. Phân loại do người chốt không bị ngưỡng chặn

1. **Điều kiện "người chốt"** (hàm mới trong `policy`, đọc phiếu một lần): đúng khi
   - `ai_created_labels` có đủ cả `CLASSIFICATION_FIELDS` (người tạo điền đủ, giá trị còn giữ lúc tạo); hoặc
   - `ai_classified_by == "Người"` (handlers.ticket_validate đặt khi một người, không phải tài khoản agent, đổi trường
     phân loại sau khi tạo).
   Bản ghi `ai_created_labels` hỏng thì `created_labels` coi là đủ ba trường (fail-closed của việc giữ trường). Ở đây
   giữ nguyên cách đọc đó: hỏng thì coi là người chốt. Lý do: chỗ hỏng đã được log cảnh báo, và chặn bot vì một bản ghi
   hỏng chính là lỗi đang sửa.
   Phiếu tạo qua bot Telegram Miyano_AI cũng tính là người chốt (người dùng quyết 2026-12-15). Loại, Nhóm, Ưu tiên do bot
   Telegram chọn, nhưng nằm ở dòng đầu nội dung mà người yêu cầu xác nhận trước khi tạo. Không cần ngoại lệ theo kênh
   hay tài khoản.
2. **`is_below_confidence`** nhận thêm `human_classified: bool`. Đúng thì trả False, bất kể pct. Vẫn là hàm duy nhất
   quyết định dưới ngưỡng (ADR-030 QĐ 4).
3. **runner**: tính `human_classified` một lần lúc dựng context, đưa vào cả hai chỗ gọi `_below_threshold` (dựng
   context, và sau khi phân loại ở runner.py:1012).
4. **Phân loại lại**: phiếu chưa có dòng phân loại có đầu mục thì lần chạy sau phân loại (trừ run KB draft), kể cả khi
   người đã điền đủ ba trường. Bỏ ngoại lệ CHG-005 AC-2(c). Phiếu đã có đầu mục mà người đã chốt thì không phân loại lại
   (`below_threshold` False). Việc giữ trường người điền đi theo đường sẵn có: `keep_human_fields` cho trường điền lúc
   tạo, và chặn ghi khi `ai_classified_by == "Người"` (write_ticket.py:275).
5. **Đầu mục của phiếu người đã chốt** (quyết định của Claude): là đầu mục ứng với Loại người chọn, tra ngược
   `category_mapping`. Trên miyano bảng này là 1:1, sáu Loại ứng với sáu đầu mục A..F. Loại không có trong bảng (ví dụ
   Unspecified) thì dùng đầu mục model đoán. Lý do: nếu không làm vậy, đầu mục model đoán sai (độ tin cậy thấp, trái với
   Loại người chọn) sẽ mở tool theo mức trần của đầu mục sai. Mọi chỗ đọc đầu mục của phiếu phải cho cùng một kết quả
   (mức trần, BA note C, luật F, lifecycle), nên đổi ở một hàm đọc chung, không vá riêng ở runner. Cột
   `predicted_category` của dòng log vẫn là đoán của model (AC-19). Phân loại một lần vẫn cần, để có độ phức tạp, độ
   quan trọng và các trường AI trên panel.
6. Phiếu cũ trên prod (như phiếu 2FA): lần nhắn bot đầu tiên sau khi deploy sẽ phân loại một lần rồi chạy bình thường.
   Không cần patch.
7. Hệ quả có sẵn, giữ nguyên: người sửa dù một trường phân loại thì `ai_classified_by = "Người"`, và từ đó bot không
   định tuyến lại phiếu (`route_ticket.py:35`): không điền Nhóm trống, không gán người. Đây là luật bảo vệ phân loại
   của người, CHG-023 không đổi.

### B. Lượt chỉ hỏi nói rõ và hỏi đúng chỗ

1. **Chân tin** (`ASK_FOOTER`, do hệ thống viết dưới câu hỏi), thay bằng:
   > Bot chưa chắc phiếu thuộc loại nào (độ tin cậy phân loại {pct}, ngưỡng {threshold}%) nên lượt này chỉ hỏi, chưa
   > làm gì. Để bot làm: trả lời câu hỏi trên, hoặc người phụ trách sửa Loại, Nhóm hay Ưu tiên trên phiếu rồi nhắn bot
   > (khi đó bot coi phân loại là người đã chốt).

   Sửa trường không tự gọi bot (không thêm trigger mới), nên chân tin phải có "rồi nhắn bot".

   `ASK_FALLBACK_BODY` (run không viết được câu hỏi) dùng cùng chân tin.
2. **`ASK_ONLY_BLOCK`** thêm các dòng:
   - Hỏi điều giúp bot chắc phiếu thuộc loại nào, nhóm nào, người yêu cầu cần gì.
   - Không hỏi người chọn cách làm (làm luôn hay thử trước, bật cho ai): lượt này trả lời gì bot cũng chưa làm được.
     Dòng này chỉ có khi công tắc "Làm luôn" tắt. Khi bật, `ASK_STEPS_LINE` cho câu hỏi mang các bước và nút "Cho bot
     làm" mở được tool, nên hai dòng không được cùng có mặt (thêm một cặp vào `PROMPT_CONFLICT_PAIRS`).
   - Cần biết nhiều điều thì gom hết vào câu hỏi này, đánh số. Không để lượt sau mới hỏi thêm.
   - Không nhắc lại quy định chung của phiếu hay cảnh báo đã nói trong luồng.

   Dòng "Không hứa gì về lần chạy sau" giữ nguyên. Chân tin là của hệ thống, không phải lời hứa của model.

### C. Giới hạn vòng hỏi

1. **Hằng số** `MAX_ASK_STREAK = 2` trong `erp_ai/constants.py`. Đặt ở `write_ticket` thì `prompts` không import được
   (vòng import `write_ticket` → `messages` → `prompts`). Số 2 là quyết định của Claude, sửa được sau.
2. **Đếm**: tin của tài khoản bot trên phiếu có `reply_kind` (guidance, de_xuat, hoi), đọc từ mới nhất. Số tin `hoi`
   liền nhau ở đầu dãy là chuỗi hỏi. Tin thông báo (không có `reply_kind`) và tin của người không tính, cũng không ngắt
   chuỗi. Tin cũ trước CHG-019 không có `reply_kind` thì không tính. Panel phiếu 2FA trên prod đã có nút "Cho bot làm"
   và "Gỡ" (CHG-019, CHG-022), nên ba câu hỏi ngày 15/12 có `reply_kind = hoi` và được tính.
3. **Tool**: trong `post_comment_tool`, sau nhánh dưới ngưỡng, `kind == "hoi"` mà chuỗi hỏi ≥ `MAX_ASK_STREAK` thì
   từ chối với lý do: "đã hỏi {n} lượt liền mà chưa đề xuất: tự chọn ('Bot chọn …, vì …') rồi đăng kind=de_xuat kèm
   approval_steps, hoặc ghi việc người làm tay". Lượt dưới ngưỡng không bị chặn, vì lượt đó chỉ có thể hỏi; chân tin
   ở B đã chỉ cách mở khóa.
4. **Prompt**, thêm vào `OWN_DECISIONS_BLOCK`:
   - Người ra lệnh (role "chỉ thị") đã chốt một điểm thì không hỏi lại điểm đó, không đưa vướng mắc mới để hoãn. Các
     bước làm đúng điều họ chốt, không tự thu hẹp (người dùng quyết 2026-12-15). Làm đúng như vậy mà hỏng một thứ đã
     biết thì thêm một câu nêu hậu quả, và một câu nêu cách khác người có thể nhắn lại để chọn. Không hỏi. Người bấm
     "Cho bot làm" là người đã đọc hai câu đó.
   - Vướng mắc và điều cần biết nêu hết trong một lần. Điều đã nói trong luồng (cảnh báo, quy định chung của phiếu như
     Chỉ đạo BGĐ, Task trong 3 ngày) thì không nhắc lại.
   - Bot đã hỏi 2 lượt liền thì lượt này không hỏi: tự chọn và đề xuất. Hằng số lấy từ `MAX_ASK_STREAK`, không viết cứng.

   Người không có quyền "chỉ thị" thì lời họ vẫn là dữ liệu (ADR-030). Luật tự quyết vẫn bảo bot đề xuất với lựa chọn
   mặc định; nút "Cho bot làm" dành cho người có quyền.

### Ví dụ: phiếu 2FA sau thay đổi

Lần nhắn đầu sau deploy: bot phân loại một lần, phiếu không dưới ngưỡng, đầu mục C theo Loại người chọn. Lần chạy
hướng xử lý nhận đủ luật tự quyết, và chuỗi hỏi đã ít nhất 2 nên không được hỏi. Anh Hiếu (nếu có quyền "chỉ thị") đã chốt "cứ bật cho mọi user", nên các bước là: bật 2FA, đặt tên Miyano ERP, tắt đăng
nhập bằng link email, Administrator cài OTP trước, tích 2FA cho role All. Kèm hai câu: "Portal khách hàng chưa có ô nhập
OTP nên khách sẽ không đăng nhập được cho tới khi sửa portal (Task riêng)." và "Muốn tạm miễn portal thì nhắn 'chỉ bật
cho role nội bộ'." Các bước chờ nút "Cho bot làm". Làm sai thì người bấm "Gỡ" (CHG-022). Nếu anh Hiếu không có quyền
"chỉ thị", lời anh là dữ liệu: bot vẫn đề xuất, nhưng chỉ người có quyền bấm được nút.

## Kiểm thử (viết test đỏ trước)

- `test_policy`: người chốt thì không dưới ngưỡng khi pct None, thấp hơn ngưỡng, hoặc 0. Không người chốt thì như cũ.
- `test_runner_*`: (a) phiếu điền đủ, không có dòng phân loại, `@ai` → có phân loại một lần, run không dưới ngưỡng,
  mở collector hướng xử lý, có nhóm `ticket_write`. (b) Phiếu tạo điền đủ mà model chấm dưới ngưỡng → không dưới
  ngưỡng. (c) `ai_classified_by = Người` + pct thấp → không dưới ngưỡng, không phân loại lại. (d) Phiếu bot tự phân
  loại, pct thấp → vẫn chỉ hỏi (không đổi). Test đang ghim CHG-005 AC-2(c) đổi theo spec mới, có ghi lý do.
- `test_write_ticket`: hỏi lần 3 liền bị từ chối; sau một tin de_xuat thì hỏi lại được; tin thông báo không ngắt chuỗi;
  lượt dưới ngưỡng không bị chặn; chân tin mới.
- `test_prompts`: các dòng mới của `ASK_ONLY_BLOCK` và `OWN_DECISIONS_BLOCK`; `PROMPT_CONFLICT_PAIRS` vẫn xanh.
- Chạy cả app một lần dưới `flock` (miyano dùng chung).

## Tài liệu và triển khai

- CHANGELOG, README (đoạn về ngưỡng độ tin cậy), Amendment cho ADR-030, ADR-037; ghi chú CHG-005 AC-2(c) đã thay.
- develop, rồi restart miyano (không migrate). Prod: deploy + restart, cần người duyệt.

## Để người làm quyết

- Tên hàm, chỗ đặt hàm đếm chuỗi hỏi (`messages` hay `write_ticket`), câu chữ chính xác của các dòng prompt, miễn đúng
  nghĩa ở trên. Câu chân tin ở B.1 là câu chốt, không đổi nghĩa.
- Hàm đọc đầu mục chung ở A.5: đặt ở đâu, những chỗ đọc nào chuyển sang dùng nó (liệt kê trong plan).
- Thứ tự commit, chia task.
