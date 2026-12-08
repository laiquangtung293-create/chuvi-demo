"""Isolated, non-monetary checkout page reachable by scanning a Sandbox QR."""
import html
import ipaddress
import re
import socket
from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import HTMLResponse
from case_store import CaseError


def lan_address():
    """Select a private IPv4 address; never expose the authenticated portal."""
    try:
        candidates=socket.gethostbyname_ex(socket.gethostname())[2]
        networks=[ipaddress.ip_network(n) for n in ('10.0.0.0/8','172.16.0.0/12','192.168.0.0/16')]
        for candidate in candidates:
            if any(ipaddress.ip_address(candidate) in net for net in networks):
                return candidate
    except OSError:
        pass
    return '127.0.0.1'


def checkout_router(store,enabled=lambda: True,portal_base_url='http://127.0.0.1:7861'):
    router=APIRouter()
    headers={'Cache-Control':'no-store','Referrer-Policy':'no-referrer',
             'X-Content-Type-Options':'nosniff','X-Frame-Options':'DENY',
             'Content-Security-Policy':"default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"}

    def page(token,request,confirm=False):
        if not enabled() or not re.fullmatch(r'[A-Za-z0-9_-]{43}',token):
            return HTMLResponse('Không tìm thấy giao dịch Sandbox.',status_code=404,headers=headers)
        try:
            payment=store.demo_checkout(token,confirm)
        except CaseError as exc:
            return HTMLResponse('Giao dịch Sandbox không còn khả dụng.',status_code=exc.status,headers=headers)
        status=payment['status']
        successful=status=='success'
        pending=status=='pending'
        mobile=bool(re.search(r'Android|iPhone|iPad|iPod|Mobile',request.headers.get('user-agent',''),re.IGNORECASE))
        message=('Thanh toán thành công.' if successful else
                 'Kiểm tra thông tin và xác nhận thanh toán.' if pending else
                 'Giao dịch đã hết hạn hoặc bị hủy. Vui lòng tạo mã QR mới tại ChủVí.')
        amount=f"{payment['amount']:,}".replace(',','.')
        action='<form method="post"><button type="submit">Xác nhận thanh toán</button></form>' if pending else ''
        return_action=''
        if successful or status in ('failed','expired'):
            if mobile:
                return_action='<p class="foot">Hãy quay lại ChủVí trên máy tính để xem trạng thái hồ sơ.</p>'
            else:
                profile_url=f'{portal_base_url}/#/ho-so/{payment["profile_id"]}'
                return_action=f'<a class="back-link" href="{html.escape(profile_url,quote=True)}">Quay lại ChủVí</a>'
        document=f"""<!doctype html><html lang="vi"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>ChủVí Bank · Thanh toán Sandbox</title><style>
*{{box-sizing:border-box}}body{{margin:0;background:#eef5f3;color:#163b36;font:16px system-ui,sans-serif}}header{{background:#0b3d35;color:white;padding:22px;font-size:22px;font-weight:700}}main{{max-width:490px;margin:24px auto;padding:0 16px}}article{{background:white;border:1px solid #d5e4df;padding:24px;border-radius:18px;box-shadow:0 8px 24px #16473b0a}}.badge{{font-size:12px;background:#e9f0ee;color:#426258;padding:5px 10px;border-radius:6px}}h1{{font-size:23px;margin:18px 0 8px}}.amount{{font-size:36px;font-weight:750;margin:18px 0;color:#086352}}.amount small{{font-size:16px}}dl{{background:#f5f9f7;border-radius:12px;padding:16px;line-height:1.6}}dt{{font-size:12px;color:#5a716a}}dd{{font-weight:600;margin:0 0 14px;overflow-wrap:anywhere}}dd:last-child{{margin:0}}button,.back-link{{display:block;width:100%;border:0;border-radius:12px;background:#087b68;color:white;padding:15px;font-size:16px;font-weight:600;cursor:pointer;text-align:center;text-decoration:none}}.back-link{{margin-top:12px}}.foot{{font-size:12px;color:#526c64;line-height:1.5}}.message{{border-radius:10px;background:#e9f5ef;padding:12px;line-height:1.5}}</style></head>
<body><header>ChủVí Bank</header><main><article><span class="badge">Sandbox</span><h1>{'Thanh toán thành công' if successful else 'Xác nhận giao dịch'}</h1><div class="amount">{amount} <small>VNĐ</small></div><dl><dt>Ngân hàng</dt><dd>ChủVí Bank (thử nghiệm)</dd><dt>Chủ tài khoản</dt><dd>CHỦ VÍ BANK SANDBOX</dd><dt>Số tài khoản thử nghiệm</dt><dd>0000 0000 0000</dd><dt>Mã giao dịch</dt><dd>{html.escape(payment['txn_ref'])}</dd></dl><p class="message" role="status">{message}</p>{action}{return_action}<p class="foot">Giao dịch Sandbox, không chuyển tiền thật và không yêu cầu mật khẩu, OTP hoặc thông tin thẻ.</p></article></main></body></html>"""
        return HTMLResponse(document,headers=headers)

    @router.get('/checkout/{token}',response_class=HTMLResponse)
    def show_checkout(token:str,request:Request):
        return page(token,request)

    @router.post('/checkout/{token}',response_class=HTMLResponse)
    def confirm_checkout(token:str,request:Request):
        origin=request.headers.get('origin')
        # Some older browsers send Origin: null on a no-referrer HTML form.
        # The unguessable, single-transaction token remains the authorization.
        if (origin and origin not in ('null',str(request.base_url).rstrip('/'))) or request.headers.get('sec-fetch-site')=='cross-site':
            return HTMLResponse('Yêu cầu thanh toán không hợp lệ.',status_code=403,headers=headers)
        return page(token,request,True)

    return router


def create_checkout_app(store,portal_base_url='http://127.0.0.1:7861'):
    app=FastAPI(docs_url=None,redoc_url=None,openapi_url=None)
    app.include_router(checkout_router(store,portal_base_url=portal_base_url))
    return app
