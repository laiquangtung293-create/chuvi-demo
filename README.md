# ChủVí — eKYC và cảnh báo nguy cơ bị dẫn dụ

Bản minh họa Python có hai phân hệ khách hàng/nhân viên; không phê duyệt eKYC hoặc mở tài khoản ngân hàng thật.

## Tích hợp chọn lọc nhánh Vanh — 02/12/2026

Theo lựa chọn của Tín, lấy các mục **1, 2, 3, 5, 11** từ phạm vi đánh giá nhánh `vanh` tại `d91cbed`/`ef1a413`. Chức năng Gradio được chuyển sang portal FastAPI và SQLite hiện tại, không hợp nhất toàn bộ nhánh.

- Đăng nhập nhân viên để xem dashboard theo trạng thái/mức cảnh báo, hàng đợi và hồ sơ được giao. Không bao gồm nháp riêng của khách hàng hoặc hồ sơ giao cho nhân viên khác.
- Tìm theo mã hồ sơ hoặc tên khách hàng đã tiếp nhận (hỗ trợ không dấu), lọc trạng thái, mức cảnh báo và khoảng ngày cập nhật theo UTC+7. Danh sách và CSV sắp xếp hồ sơ cập nhật mới nhất trước. Nhận hồ sơ để xem chi tiết; giữ chat và cuộc gọi hiện có.
- Khi đang xem xét, nhập phản hồi rồi chọn **Yêu cầu bổ sung**, **Duyệt hồ sơ**, **Từ chối hồ sơ** hoặc **Kết thúc tư vấn**. Duyệt/từ chối có xác nhận, lưu lịch sử đúng tài khoản nhân viên và thông báo cho khách. Đây không phải phê duyệt mở tài khoản ngân hàng.
- **Xuất CSV theo bộ lọc** tải các hồ sơ trong phạm vi được xem, có UTF-8 BOM để đọc tiếng Việt trong Excel. Không xuất ảnh, số định danh hoặc nội dung trò chuyện. Hồ sơ chưa tiếp nhận không lộ tên khách hàng.
- Mục 11: điểm so khớp gốc phải **trên 70%**, giao diện hiển thị trực tiếp điểm gốc. Đúng ngưỡng vẫn không đạt. Đây là thay đổi quy tắc bản thực hành theo lựa chọn của Tín, không phải huấn luyện lại hoặc kiểm chứng độ chính xác mô hình. Kết quả đã lưu không tự tính lại; cần so khớp lại để áp dụng cho kết quả cũ. Vẫn hiển thị kết quả và đợi khách bấm **Tiếp tục**.

Không lấy phân công lại, đăng nhập giả, tài khoản cố định `NV01`, kho JSON riêng, tự tạo hồ sơ mẫu hay tự chuyển bước từ nhánh Vanh. Phần Tùng tiếp tục để riêng.

## Gọi thoại và video trong Liên hệ — 01/12/2026

- Mở Liên hệ → chọn **Gọi thoại** hoặc **Gọi video**. Nhân viên cần tiếp nhận yêu cầu hỗ trợ trước; cả hai phía phải đăng nhập và mở ứng dụng. Cuộc gọi đến hiển thị cả khi khung chat đang đóng. Có nhận/từ chối, hủy khi đang gọi, tắt/bật micrô, tắt/bật camera và kết thúc. Gọi thoại không yêu cầu camera.
- Chỉ xin quyền thiết bị khi người dùng bắt đầu hoặc nhận cuộc gọi. Không tự bật camera người nhận, không ghi âm/ghi hình. Kết thúc, đăng xuất hoặc rời trang sẽ dừng thiết bị; khi mất liên lạc với máy chủ, heartbeat hết hạn để dọn cuộc gọi. Mỗi tài khoản chỉ tham gia một cuộc gọi tại một thời điểm.
- Dùng WebRTC truyền media thực; máy chủ chỉ chuyển SDP/ICE qua API có xác thực và CSRF, polling mỗi giây. Người ngoài hồ sơ và nhân viên chưa nhận hỗ trợ không truy cập được tín hiệu. Nhận cuộc gọi đồng thời ở nhiều cửa sổ chỉ cho một cửa sổ thành công. Xóa hồ sơ sẽ xóa cuộc gọi liên quan; kết thúc sẽ xóa SDP/ICE, metadata được dọn sau 24 giờ khi có truy cập API cuộc gọi.
- Thử trên máy hiện tại: mở hai trình duyệt hoặc một cửa sổ thường và một cửa sổ riêng tư, đăng nhập khách hàng và nhân viên, nhân viên tiếp nhận hỗ trợ rồi gọi. Cần micrô; video cần thêm camera. Bộ kiểm thử `tools/check_calls_ui.py` dùng thiết bị giả lập, nhưng thực sự truyền RTP và kiểm tra dữ liệu âm thanh/khung hình video ở cả hai phía.

**Triển khai trên nhiều máy:** bản chạy mặc định chỉ lắng nghe `127.0.0.1`. Camera/micrô trên thiết bị khác cần truy cập cùng máy chủ qua HTTPS; không dùng HTTP với địa chỉ LAN để thay localhost. Mặc định sử dụng STUN Google, chưa có TURN. Để hỗ trợ các mạng NAT/tường lửa không kết nối trực tiếp được, quản trị viên cần cấu hình TURN trước khi triển khai Internet. Tham khảo [quyền truy cập camera/micrô](https://developer.mozilla.org/en-US/docs/Web/API/MediaDevices/getUserMedia) và [TURN trong WebRTC](https://webrtc.org/getting-started/turn-server).

Đặt `CHUVI_ICE_SERVERS` thành mảng JSON RTCIceServer trước khi chạy máy chủ. Ví dụ cấu trúc (thay máy chủ và tài khoản bằng cấu hình thực):

```powershell
$env:CHUVI_ICE_SERVERS='[{"urls":"stun:stun.l.google.com:19302"},{"urls":["turn:turn.example.com:3478?transport=udp","turns:turn.example.com:5349?transport=tcp"],"username":"TURN_USER","credential":"TURN_PASSWORD"}]'
.\CHAY_DEMO.bat
```

Thông tin truy cập TURN được cấp cho trình duyệt đã đăng nhập để kết nối; dùng tài khoản TURN có hạn mức/thời hạn phù hợp. Đặt `CHUVI_ICE_SERVERS=[]` khi chỉ kiểm thử kết nối nội bộ và muốn bỏ STUN ngoài. Chưa kiểm thử triển khai HTTPS/TURN hay cuộc gọi giữa hai mạng Internet trong lần cập nhật này.

## Bản mở rộng của Tín — 22/11/2026

- Đăng ký khách hàng, đăng nhập và phân quyền ở máy chủ.
- Lưu tài khoản, hồ sơ đang làm và kết quả vào SQLite; đăng nhập lại để tiếp tục.
- Giữ các hàm OCR, kiểm tra chân dung, so khớp, chấm cảnh báo hiện có; gộp đối chiếu vào bước Giấy tờ để còn năm bước trên giao diện.
- Khách xác nhận đã đọc cảnh báo rồi gửi yêu cầu xem xét trong hệ thống.
- Nhân viên nhận hồ sơ, yêu cầu bổ sung hoặc gửi kết quả; khách theo dõi trạng thái và thông báo.
- Lưu phiên bản từng lần nộp cùng thời điểm xác nhận, lịch sử xử lý và phản hồi.

Màn hình chính mới dùng FastAPI và HTML/JavaScript để mọi truy cập hồ sơ đều đi qua kiểm tra quyền. `workflow.py`, `engines.py`, các bộ kiểm thử và giao diện Gradio cũ trong `build_app()` vẫn được giữ để đối chiếu.

## Năm bước
1. Đồng ý xử lý dữ liệu.
2. Nhận hai mặt giấy tờ, chạy OCR, hiển thị thông tin ngay bên dưới để khách đối chiếu và tích xác nhận. Nếu đổi ảnh, phải xử lý lại trước khi xác nhận.
3. Chụp webcam, phân tích chân dung và so khớp khuôn mặt.
4. Bảy câu hỏi cảnh báo theo hoàn cảnh H1.1–H3.3, trọng số 2–2–2–3–3–3–2, tối đa 17 điểm. Có ở H2.2/H3.1/H3.2 hoặc tổng từ 4 là Cao; 2 là Trung bình; 0 là Thấp. Các ô tự luận T1–T4 hiện theo hoàn cảnh, tối đa 500 ký tự/ô, không bắt buộc và không chấm điểm.
5. Báo cáo dữ liệu, kết quả xử lý và phân tích cảnh báo; nộp hoặc lưu nháp.

Khách chỉ được sang Chân dung sau khi xác nhận thông tin. Quay lại từ Chân dung sẽ mở lại Giấy tờ cùng kết quả OCR đã lưu. Hồ sơ đang làm từ bản sáu bước vẫn tiếp tục được; trạng thái nội bộ được giữ tương thích với dữ liệu cũ.

Điểm khuôn mặt hiển thị là điểm tương đồng cosine, không phải xác suất chính xác. Ngưỡng hiện tại: điểm gốc trên 70%. Portal sử dụng bộ câu hỏi theo hoàn cảnh trong `risk_rules.py`; bản Gradio cũ vẫn dùng 5 câu hỏi để đối chiếu. Chưa xác thực NFC, dữ liệu dân cư hay liveness đạt chuẩn.

## Bộ câu hỏi theo hoàn cảnh — 28/11/2026

- Nguồn: [BTL_CNDVTC, Hồng → bộ câu hỏi cảnh báo](https://docs.google.com/document/d/1560MG8fAMv-VBNGEEJYNKVqkuwDWqcliy6bq9aWKtcw/edit?tab=t.bcan9f5zls2h). Mã phiên bản: `ChuVi-context-1.0`.
- `GET /api/questionnaire` cung cấp nội dung, mã câu, nhóm, trọng số, tự luận và nhắc bảo mật. Khi gửi hành động `risk`, truyền `questionnaire_version`, mảng `answers` đúng thứ tự catalog và `essays` dạng `{ "T2": "..." }`. Máy chủ tự tính toàn bộ điểm/mức; từ chối thiếu câu, phiên bản sai, tự luận quá dài hoặc không đúng hoàn cảnh.
- T1 hiện khi cả 7 câu Không; T2 khi H1.1/H1.2 Có; T3 khi H2.1/H2.2 Có; T4 khi H3.1/H3.2/H3.3 Có. Nhiều hoàn cảnh hiện đồng thời T2–T4 và ẩn T1. Khi một ô bị ẩn, nội dung cũ của ô đó được bỏ.
- Mỗi mức có giải thích và câu xác nhận riêng. Nút nộp bị khóa đến khi tích xác nhận. Mức Cao có thêm lựa chọn hủy yêu cầu; hủy cũng lưu xác nhận. Không tự mở tài khoản hoặc tự kết luận gian lận.
- Bản nộp lưu phiên bản câu hỏi, từng câu trả lời/điểm, các mô tả tự luận, thời điểm/người xác nhận và nguyên văn nội dung đã xác nhận. Nhân viên được giao xem được thông tin này. Hàng đợi chỉ lộ mức cảnh báo cùng metadata hồ sơ, sắp xếp theo thời gian cập nhật mới nhất; có bộ lọc mức cảnh báo riêng.
- Nháp cũ 5 câu phải làm lại bước Cảnh báo trước khi nộp; các bản đã nộp cũ vẫn được giữ. Báo cáo kiểm tra JSON tải về không chứa tự luận; tự luận chỉ có trong chi tiết hồ sơ có phân quyền.
- Đã có chat, gọi thoại/video và dashboard trong portal. Thanh toán VNPay Sandbox đã tích hợp; kiểm tra mã băm toàn vẹn hồ sơ vẫn để riêng.

## Chạy
### Thanh toán sau khi nhân viên duyệt (mô phỏng / VNPay Sandbox)
- Khách hoàn thành 5 bước eKYC, xác nhận cảnh báo rồi bấm **Gửi hồ sơ**, không thanh toán ở bước này.
- Nhân viên tiếp nhận, thẩm định và duyệt hồ sơ. Chỉ khi được duyệt, hồ sơ chuyển sang **Chờ thanh toán** và khách nhận thông báo.
- Khách mở chi tiết hồ sơ đã duyệt và bấm **Thanh toán 10.000 VNĐ**. Khi chưa cấu hình VNPay, giao diện hiển thị **ChủVí Bank** và chỉ tạo QR sau khi bắt đầu giao dịch. QR mở form Sandbox riêng có thông tin tài khoản thử nghiệm, số tiền và nút xác nhận. Chỉ mở form không đổi trạng thái; xác nhận trên form thì hồ sơ tự cập nhật. Không sử dụng tiền thật.
- Khi chạy bằng `portal.py`, nếu phát hiện địa chỉ IPv4 mạng riêng, trang checkout được phục vụ trên địa chỉ đó ở cổng kế tiếp (mặc định 7862). Điện thoại cần cùng Wi-Fi và kết nối LAN đến máy tính. Chỉ trang thanh toán với mã giao dịch ngẫu nhiên được mở qua LAN, portal hồ sơ vẫn chạy localhost. Nếu không có LAN, dùng nút **Mở trang thanh toán** trên cùng máy.
- Sau khi xác nhận thành công, checkout trên máy tính có nút **Quay lại ChủVí** mở đúng hồ sơ. Trên điện thoại, trang hướng dẫn quay lại ChủVí trên máy tính; portal không được mở qua LAN.
- Sao chép `.env.example` thành `.env` và điền `VNPAY_TMN_CODE` cùng `VNPAY_HASH_SECRET` do môi trường VNPay Sandbox cấp.
- Đặt `CHUVI_PUBLIC_BASE_URL` là địa chỉ công khai có thể truy cập lại VNPay (không dùng HTTP công khai khi triển khai thực; dùng HTTPS).
- Khi có cấu hình VNPay Sandbox, cửa sổ thanh toán VNPay mở riêng; chế độ mô phỏng nội bộ bị tắt.
- Giao dịch có hạn 15 phút. Nếu hết hạn hoặc thất bại, hồ sơ vẫn **Chờ thanh toán** và có thể thử lại bằng mã giao dịch mới. Thanh toán thành công chuyển hồ sơ sang **Hoàn tất hồ sơ** và thông báo cho khách cùng nhân viên phụ trách.
- Callback `vnpay/return` và `vnpay/ipn` xác thực chữ ký, số tiền và mã giao dịch. Cập nhật thanh toán và hoàn tất nằm trong cùng giao dịch SQLite; callback gửi lặp không tạo sự kiện hoặc thông báo trùng. Hồ sơ chưa duyệt hoặc bị từ chối không được thanh toán.
- Thanh toán sandbox chỉ mô phỏng dịch vụ và không phê duyệt, không mở tài khoản ngân hàng hoặc ghi nhận dòng tiền thật.

1. Chạy `CHAY_DEMO.bat` hoặc Ctrl+Shift+B trong VS Code. Trang mới mở tại **http://127.0.0.1:7861** (có thể đổi bằng `CHUVI_PORT`).
2. Chọn **Đăng ký khách hàng**, tự đặt tên đăng nhập và mật khẩu ít nhất 10 ký tự.
3. Để thử phân hệ nhân viên, đăng nhập bằng **nhanvien** với mật khẩu **123456**.
4. Dùng cửa sổ ẩn danh/trình duyệt khác đăng nhập nhân viên để thử hai vai trò đồng thời. Hai tab cùng trình duyệt dùng chung phiên đăng nhập.

Khi chạy, `CHAY_DEMO.bat` tự tạo các tài khoản demo còn thiếu trong cơ sở dữ liệu đang dùng.

Đăng nhập bằng `nhanvien` (nhân viên) hoặc `khachhang` (khách hàng), cùng mật khẩu
`123456`. Tài khoản đã tồn tại sẽ được giữ nguyên. Mọi người truy cập cùng máy chủ
có thể đăng nhập bằng các tài khoản này từ trình duyệt riêng. Người dùng cùng một
tài khoản xem chung dữ liệu của tài khoản đó. Chỉ dùng các tài khoản này với dữ
liệu thực hành.

Sau khi đăng nhập, khách vào **Hồ sơ của tôi**, chỉ thấy danh sách hồ sơ của mình. **Tạo hồ sơ** mở phiên nhập gồm 5 bước, chưa đưa vào danh sách. Khi quay lại danh sách, bấm Back của trình duyệt hoặc đăng xuất, hộp thoại có ba lựa chọn: **Lưu nháp**, **Hủy hồ sơ**, **Tiếp tục nhập**. Lưu nháp giữ các bước đã xử lý và câu hỏi/tự luận đang nhập để mở lại; hủy xóa hồ sơ chưa nộp cùng ảnh đã tải lên. Ảnh mới chọn nhưng chưa xử lý cần chọn lại. Rút yêu cầu đã nộp giữ lại lịch sử; xóa trong danh sách là thao tác riêng bên dưới.

Trong danh sách khách hàng, bấm **Chọn** để hiện ô chọn hình tròn ở từng hồ sơ. Có thể chọn nhiều hồ sơ ở mọi trạng thái (tối đa 100/lần); nút **Xóa (số lượng)** chỉ hiện khi đã chọn ít nhất một hồ sơ. **Bỏ chọn** thoát chế độ chọn. Trước khi xóa, hộp thoại liệt kê mã/trạng thái các hồ sơ và yêu cầu xác nhận. Xóa vĩnh viễn hồ sơ, ảnh, bản nộp, lịch sử và thông báo liên quan; hồ sơ đang xử lý cũng được gỡ khỏi hàng đợi của nhân viên. Chỉ chủ hồ sơ được xóa. Nếu một hồ sơ không thuộc tài khoản hoặc đã thay đổi revision, cả lượt xóa bị từ chối, không xóa một phần. Danh sách tự cập nhật vẫn giữ các lựa chọn chưa thay đổi.

Các nháp đã có trước nâng cấp vẫn được giữ. Phiên nhập mới được lưu tạm phục vụ xử lý ảnh nhưng không hiện trong danh sách đến khi người dùng chọn lưu hoặc nộp. Khi đóng tab/tải lại trang đang nhập, trình duyệt hiện cảnh báo rời trang tiêu chuẩn; không tự chọn Lưu nháp. Danh sách hồ sơ và thông báo tự cập nhật khoảng mỗi 2 giây khi trang đang hiển thị. Thông tin đầu trang dùng tên đăng nhập thay cho tên hiển thị nếu tên hiển thị trùng vai trò.

Trong hồ sơ, khách bấm **Liên hệ nhân viên** để mở chat. Nhân viên thấy yêu cầu tại **Yêu cầu hỗ trợ và tin nhắn**, chọn **Tiếp nhận hỗ trợ** để trao đổi. Tin nhắn gửi qua API và lưu SQLite thật, tự kiểm tra tin mới mỗi 2 giây; mở lại vẫn xem được lịch sử. Không có chatbot hay phản hồi nhân viên giả lập. Khi gửi lỗi, nội dung được giữ để thử lại; gửi lại cùng mã không tạo tin trùng. Chỉ chủ hồ sơ và nhân viên phụ trách chat được đọc/gửi; hỗ trợ bản nháp không cấp quyền xem giấy tờ. Việc mở chat không tự lưu nháp hay nộp hồ sơ. Hủy/xóa hồ sơ xóa cả cuộc trò chuyện.

Khi khách **Gửi hồ sơ** thành công, hồ sơ và thông báo xuất hiện ở hàng đợi nhân viên. Nhân viên bấm **Nhận xử lý** để xem bản nộp; từ đó cuộc trò chuyện thuộc nhân viên nhận hồ sơ. Chat và gửi hồ sơ là hai thao tác riêng. Hồ sơ kiểm thử bỏ qua camera vẫn liên hệ được nhưng chưa được gửi nếu chưa đạt điều kiện đối chiếu. Hai bên cần kết nối cùng máy chủ ChủVí; địa chỉ `127.0.0.1` dùng để thử hai trình duyệt trên cùng máy, không phải địa chỉ truy cập từ máy khác.

Icon liên hệ nổi ở góc dưới màn hình có phần **Gợi ý hỗ trợ** theo bước đang thực hiện. Bộ 27 câu hỏi/hướng dẫn được biên soạn sẵn, hiển thị nhãn **Hướng dẫn tự động**, không giả làm phản hồi của nhân viên. Khi chuyển bước, chủ đề gợi ý tự đổi; nội dung chat đang nhập vẫn được giữ. Bấm **Hỏi nhân viên về vấn đề này** để thêm câu hỏi và tên bước vào ô tin nhắn, sau đó chủ động bấm **Gửi**. Chọn gợi ý không tự gửi câu hỏi vào lịch sử chat. Có thể thu gọn gợi ý để tiếp tục trao đổi.

Phần **Cảnh báo** mở đầu bằng bốn lưu ý an toàn. Khách hàng tích **Tôi đã đọc và hiểu các lưu ý an toàn trên**, rồi bấm **Tiếp tục** để mở bộ bảy câu hỏi Có/Không. Xác nhận lưu theo hồ sơ, kèm phiên bản nội dung, thời điểm và người xác nhận; tải lại không phải tích lại. API cũng kiểm tra xác nhận trước khi đánh giá và gửi hồ sơ. Bản nộp lưu nội dung đã xác nhận để đối chiếu. Câu hỏi có tiến độ trả lời, báo lỗi tại câu còn thiếu và tự luận theo hoàn cảnh; kết quả trình bày mức cảnh báo, dấu hiệu và khuyến nghị. Quy tắc chấm điểm `ChuVi-context-1.0` giữ nguyên.

Nếu ChủVí đã chạy, bấm Ctrl+Shift+B lần nữa sẽ mở lại trang đó, không tạo thêm máy chủ. Nếu cổng bị ứng dụng khác chiếm, chương trình báo để chọn cổng khác và không dừng ứng dụng đó.

Môi trường Python 3.12 có sẵn trên máy này được tệp BAT tận dụng. Máy mới cần cài thư viện theo `requirements.txt` và `requirements-lock.txt`. Nếu chạy thủ công: `python portal.py --open-browser`; tạo nhân viên với tên khác bằng `python portal.py --create-staff ten_nhan_vien`.

Ảnh được xử lý cục bộ bằng mô hình cũ. Lần đầu nạp mô hình có thể lâu; nếu thiếu trọng số cần mạng để tải. Cấp quyền camera khi đến bước chân dung. Không thay kết quả mô hình bằng kết quả giả khi chạy ứng dụng.

## Thông tin cần lưu

| Bảng | Nội dung |
|---|---|
| users | Tên đăng nhập, tên hiển thị, vai trò, mật khẩu băm với muối riêng |
| sessions | Mã phiên băm, người đăng nhập, CSRF, hạn 8 giờ |
| profiles | Chủ hồ sơ, nhân viên phụ trách, trạng thái, bước đang làm, dữ liệu OCR/chân dung/cảnh báo, kết quả xử lý |
| versions | Bản kết quả tại mỗi lần nộp, nội dung cảnh báo, thời điểm khách xác nhận |
| events | Người thực hiện, trạng thái, nội dung và thời điểm chuyển trạng thái |
| notifications | Người nhận, hồ sơ liên quan, nội dung, thời gian và dấu đã đọc |
| assets | Mã ảnh ngẫu nhiên, hồ sơ sở hữu, tên tệp nội bộ và thời gian |

Cơ sở dữ liệu ở `private_data/chuvi.sqlite3`, ảnh ở `private_data/uploads/`. Có thể đổi cả thư mục bằng `CHUVI_DATA_DIR`; phải dùng cùng cấu hình khi chạy ứng dụng và tạo nhân viên. Thư mục này được loại khỏi Git, không có đường dẫn tải công khai. SQLite và ảnh **chưa mã hóa khi lưu trên đĩa**; nên dùng dữ liệu thực hành. Số định danh được che bớt trên API/giao diện, bản OCR đầy đủ vẫn nằm trong dữ liệu nội bộ.

Bản nháp lưu sau mỗi bước xử lý thành công; các ô đang gõ chưa bấm xác nhận và ảnh chưa gửi không tự lưu. Hồ sơ JSON từ bản cũ không tự nhập vì chưa xác định được tài khoản sở hữu. Dữ liệu cũ vẫn giữ nguyên. Rút hồ sơ không xóa lịch sử hay ảnh; chưa có chức năng tự dọn dữ liệu.

## Quyền và trạng thái

| Thao tác | Khách hàng | Nhân viên |
|---|---|---|
| Xem/sửa nháp | Chỉ hồ sơ của mình; sửa khi Nháp/Cần bổ sung | Không xem nháp chưa nộp |
| Gửi hồ sơ | Phải đủ bước và xác nhận cảnh báo | Không nộp thay khách |
| Nhận hồ sơ | Không | Thấy mã hồ sơ trong hàng đợi, nhận rồi mới xem nội dung |
| Yêu cầu bổ sung/trả kết quả | Không | Chỉ hồ sơ được giao, ở Đang xem xét; bắt buộc ghi phản hồi |
| Thông báo | Chỉ thông báo của mình | Chỉ thông báo của mình |
| Cấp vai trò nhân viên | Không tự đăng ký vai trò này | Tạo riêng qua lệnh trên máy chủ |

Luồng: **Nháp → Đã gửi → Đang xem xét → Đã duyệt hồ sơ / Đã từ chối / Đã có kết quả**. Khi cần bổ sung: **Đang xem xét → Cần bổ sung → Đã gửi → Đang xem xét**. Khách có thể rút trước khi có kết quả; hồ sơ đã kết thúc hoặc đã rút không sửa tiếp. Hai nhân viên cùng nhận sẽ chỉ có một người thành công; thao tác trên phiên bản cũ yêu cầu tải lại.

Thông báo và danh sách tự cập nhật mỗi 10 giây; bấm **Làm mới** để tải lại chi tiết đang mở. Nhân viên xem thông tin định danh đã che số, các kết quả kiểm tra và cảnh báo; chưa có trình xem ảnh gốc cho nhân viên.

## Kịch bản dùng thử

1. Khách tạo hồ sơ, thực hiện đủ năm bước, thử gửi khi chưa tích xác nhận cảnh báo để thấy hệ thống chặn; tích xác nhận rồi gửi.
2. Nhân viên nhận hồ sơ, đọc cảnh báo và nhập yêu cầu bổ sung. Khách làm mới để thấy nội dung yêu cầu.
3. Khách quay lại bước cần sửa, hoàn tất và nộp lại. Phiên bản nộp tăng; bản trước vẫn được giữ trong cơ sở dữ liệu.
4. Nhân viên nhận bản mới, ghi kết quả và bước tiếp theo. Khách nhận thông báo và xem lịch sử.
5. Thử tài khoản khách thứ hai để kiểm tra không thấy hồ sơ người khác; tắt/mở ứng dụng để kiểm tra dữ liệu vẫn còn.

## Chế độ email của bản Gradio cũ
`start_with_email.py` được giữ để đối chiếu bản cũ ở cổng 7860. Đây là giao diện Gradio cũ, không dùng tài khoản, phân quyền hay SQLite mới. Không dùng đường khởi chạy này khi thuyết trình phân hệ mở rộng. Không nhập mật khẩu Gmail để chạy bản mới: nộp hồ sơ và thông báo mới hoạt động hoàn toàn trong hệ thống.

Mã gửi SMTP cũ không được gọi khi nộp qua portal mới. Chat và dashboard dùng API/SQLite của portal; mã băm phát hiện thay đổi nội dung hồ sơ chưa được tích hợp.

## Kiểm thử
Kịch bản, dữ liệu đầu vào/kết quả mong đợi và hướng dẫn bàn giao giao diện: [KICH_BAN_KIEM_THU.md](KICH_BAN_KIEM_THU.md). Bộ 7 câu hiện tại: [samples/canh_bao_hoan_canh.json](samples/canh_bao_hoan_canh.json). Bộ 5 câu của bản Gradio cũ: [samples/kich_ban_mau.json](samples/kich_ban_mau.json). Kết quả chạy và giới hạn: [KET_QUA_KIEM_THU.md](KET_QUA_KIEM_THU.md).

`python -m unittest discover -s . -p "test_*.py" -q`

`test_portal.py` chạy HTTP và SQLite thật trên thư mục tạm; OCR, chân dung, so khớp và SMTP được thay bằng đối tượng kiểm thử. Nó kiểm tra đăng nhập, quyền, phiên bản, tiếp nhận đồng thời, yêu cầu bổ sung, thông báo và lưu sau khởi động lại; không chứng minh độ chính xác sinh trắc học. Các kiểm thử cũ tiếp tục được giữ. Không commit dữ liệu trong private_data, mật khẩu hoặc mô hình tải về.
