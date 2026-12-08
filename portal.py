"""Authenticated local portal, reusing the existing six-step workflow engines."""
import argparse
import getpass
import json
import os
import secrets
import threading
import time
from pathlib import Path
from typing import Literal
from fastapi import FastAPI, Request, Query
from fastapi.responses import FileResponse, JSONResponse, Response, RedirectResponse
from pydantic import BaseModel, ConfigDict, Field, model_validator
from case_store import CaseStore, CaseError, STATUSES
from chat_store import ChatStore
from call_store import CallStore
import workflow as flow
import risk_rules
import staff_reports
import vnpay
import sandbox_checkout

ROOT=Path(__file__).resolve().parent
DATA=Path(os.environ.get('CHUVI_DATA_DIR',str(ROOT/'private_data'))).resolve()

def load_env_file():
    env_file=ROOT/'.env'
    if not env_file.is_file():
        return
    for raw in env_file.read_text(encoding='utf-8').splitlines():
        line=raw.strip()
        if not line or line.startswith('#') or '=' not in line:
            continue
        key,value=line.split('=',1)
        key=key.strip()
        value=value.strip().strip('"').strip("'")
        if key and (key not in os.environ or not os.environ[key].strip()):
            os.environ[key]=value

class Credentials(BaseModel):
    model_config=ConfigDict(extra='forbid')
    username: str=Field(min_length=3,max_length=80)
    password: str=Field(min_length=1,max_length=128)
    name: str=Field(default='',max_length=80)
    remember: bool=False

class Command(BaseModel):
    model_config=ConfigDict(extra='forbid')
    action: str
    revision: int=Field(ge=0)
    agreed: bool=False
    note: str=Field(default='',max_length=2000)
    answers: list[str]=Field(default_factory=list,max_length=7)
    questionnaire_version: str=Field(default=risk_rules.VERSION,max_length=80)
    essays: dict[str,str]=Field(default_factory=dict,max_length=4)
    step: int=Field(default=0,ge=0,le=5)

class ProfileSelection(BaseModel):
    model_config=ConfigDict(extra='forbid')
    id: str=Field(pattern=r'^[a-f0-9]{32}$')
    revision: int=Field(ge=0)

class ChatMessage(BaseModel):
    model_config=ConfigDict(extra='forbid')
    body: str=Field(min_length=1,max_length=2000)
    client_id: str=Field(pattern=r'^[a-zA-Z0-9_-]{16,80}$')

class ChatRead(BaseModel):
    model_config=ConfigDict(extra='forbid')
    last_id: int=Field(ge=0)

class DeleteProfiles(BaseModel):
    model_config=ConfigDict(extra='forbid')
    profiles: list[ProfileSelection]=Field(min_length=1,max_length=100)

class CallDevice(BaseModel):
    model_config=ConfigDict(extra='forbid')
    device: str=Field(pattern=r'^[a-zA-Z0-9_-]{16,80}$')

class RemoveDocumentImage(BaseModel):
    model_config=ConfigDict(extra='forbid')
    revision: int=Field(ge=0)

class CallStart(CallDevice):
    mode: Literal['audio','video']

class CallAction(CallDevice):
    action: Literal['accept','end','heartbeat']

class SessionDescription(BaseModel):
    model_config=ConfigDict(extra='forbid')
    type: Literal['offer','answer']
    sdp: str=Field(min_length=1,max_length=60000)

class IceCandidate(BaseModel):
    model_config=ConfigDict(extra='forbid')
    candidate: str=Field(max_length=4096)
    sdpMid: str|None=Field(default=None,max_length=80)
    sdpMLineIndex: int|None=Field(default=None,ge=0,le=32)
    usernameFragment: str|None=Field(default=None,max_length=256)

class CallSignal(CallDevice):
    nonce: str=Field(pattern=r'^[a-zA-Z0-9_-]{16,80}$')
    kind: Literal['offer','answer','candidate']
    payload: SessionDescription|IceCandidate

    @model_validator(mode='after')
    def check_kind(self):
        if self.kind=='candidate':
            if not isinstance(self.payload,IceCandidate):raise ValueError('Invalid candidate')
        elif not isinstance(self.payload,SessionDescription) or self.payload.type!=self.kind:
            raise ValueError('Invalid session description')
        return self

class PaymentRequest(BaseModel):
    model_config=ConfigDict(extra='forbid')
    revision: int=Field(ge=0)
    agreed: bool

class DemoPaymentResult(BaseModel):
    model_config=ConfigDict(extra='forbid')
    txn_ref: str=Field(min_length=1,max_length=80)
    outcome: Literal['success','failed']

def create_app(data_dir=None,portal_port=7861):
    load_env_file()
    payment_config=vnpay.load_config()
    print('VNPay Sandbox: '+('enabled' if payment_config['enabled'] else 'disabled'),flush=True)
    folder=Path(data_dir or DATA).resolve()
    store=CaseStore(folder/'chuvi.sqlite3')
    chats=ChatStore(store)
    calls=CallStore(chats)
    uploads=folder/'uploads'
    uploads.mkdir(exist_ok=True)
    app=FastAPI(docs_url=None,redoc_url=None,openapi_url=None)
    app.state.store=store
    app.state.payment_config=payment_config
    app.state.checkout_base_url=None
    app.state.portal_base_url=f'http://127.0.0.1:{portal_port}'
    app.include_router(sandbox_checkout.checkout_router(
        store,lambda: not payment_config['enabled'],app.state.portal_base_url))
    app.state.ice_servers=json.loads(os.environ.get('CHUVI_ICE_SERVERS','[{"urls":"stun:stun.l.google.com:19302"}]'))
    engine_lock=threading.RLock()
    def warmup_identity():
        import engines
        try:
            with engine_lock:
                engines.warmup_identity()
            print('Mô hình chân dung và so khớp đã sẵn sàng.',flush=True)
        except Exception as exc:
            print('Chưa nạp sẵn mô hình so khớp: '+type(exc).__name__+'. Sẽ thử lại khi xử lý ảnh.',flush=True)
    app.state.warmup_identity=warmup_identity
    login_lock=threading.Lock()
    failures={}

    @app.exception_handler(CaseError)
    async def failure(request,exc):
        return JSONResponse({'error':str(exc)},status_code=exc.status)

    @app.exception_handler(flow.FlowError)
    async def flow_failure(request,exc):
        return JSONResponse({'error':str(exc)},status_code=400)

    @app.middleware('http')
    async def security(request,call_next):
        # Browser writes must originate from this page; no wildcard CORS.
        if request.method not in ('GET','HEAD','OPTIONS'):
            origin=request.headers.get('origin')
            expected=str(request.base_url).rstrip('/')
            checkout_form=request.url.path.startswith('/checkout/') and origin=='null'
            if (origin and origin!=expected and not checkout_form) or request.headers.get('sec-fetch-site')=='cross-site':
                return JSONResponse({'error':'Yêu cầu không cùng nguồn.'},status_code=403)
        response=await call_next(request)
        response.headers['Cache-Control']='no-store'
        response.headers['X-Content-Type-Options']='nosniff'
        response.headers['Referrer-Policy']='no-referrer'
        response.headers['X-Frame-Options']='DENY'
        if 'Content-Security-Policy' not in response.headers:
            response.headers['Content-Security-Policy']="default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' blob:; media-src 'self' blob:; connect-src 'self'; frame-ancestors 'none'; form-action 'self'"
        return response

    def user(request):
        actor=store.authenticate(request.cookies.get('chuvi_session'))
        if request.method!='GET' and not secrets.compare_digest(request.headers.get('x-csrf-token',''),actor['csrf']):
            raise CaseError('Phiên xác nhận không hợp lệ. Hãy tải lại trang.',403)
        return actor

    @app.get('/')
    def index():
        return FileResponse(ROOT/'portal_web'/'index.html')

    @app.get('/static/{filename}')
    def static(filename:str):
        if filename not in ('portal.js','portal.css','portal_chat.js','portal_calls.js','portal_staff.js','portal_staff.css'):
            raise CaseError('Không tìm thấy.',404)
        return FileResponse(ROOT/'portal_web'/filename)

    @app.post('/api/register')
    def register(body:Credentials):
        store.create_user(body.username,body.password,body.name,'customer')
        return {'ok':True}

    @app.post('/api/login')
    def login(body:Credentials,request:Request):
        key=request.client.host if request.client else 'local'
        with login_lock:
            now=time.time()
            failures[key]=[t for t in failures.get(key,[]) if now-t<300]
            if len(failures[key])>=10:
                raise CaseError('Đã thử đăng nhập nhiều lần. Vui lòng chờ 5 phút.',429)
            failures[key].append(now)
        token=store.login(body.username,body.password,remember=body.remember)
        with login_lock:
            failures.pop(key,None)
        response=JSONResponse({'ok':True})
        response.set_cookie('chuvi_session',token,httponly=True,samesite='strict',
                            secure=request.url.scheme=='https',max_age=(14*24*3600 if body.remember else None),path='/')
        return response

    @app.get('/api/me')
    def me(request:Request):
        return user(request)

    @app.post('/api/logout')
    def logout(request:Request):
        user(request)
        store.logout(request.cookies['chuvi_session'])
        response=JSONResponse({'ok':True});response.delete_cookie('chuvi_session',path='/')
        return response

    @app.get('/api/profiles')
    def profiles(request:Request):
        return {'profiles':store.list_profiles(user(request)),'statuses':STATUSES}

    @app.get('/api/questionnaire')
    def questionnaire(request:Request):
        user(request)
        return risk_rules.catalog()

    @app.get('/api/staff/stats')
    def staff_stats(request:Request):
        return staff_reports.statistics(store,user(request))

    @app.get('/api/staff/report.csv')
    def staff_csv(request:Request,q:str=Query(default='',max_length=120),
                  status:str='',risk:str='',date_from:str=Query(default='',max_length=10),
                  date_to:str=Query(default='',max_length=10)):
        content=staff_reports.csv_report(store,user(request),q,status,risk,date_from,date_to)
        return Response(content,media_type='text/csv; charset=utf-8',headers={
            'Content-Disposition':'attachment; filename="chuvi-ho-so.csv"',
            'Cache-Control':'no-store'})

    @app.get('/api/chats')
    def chat_list(request:Request):
        return {'conversations':chats.list(user(request))}

    @app.post('/api/profiles/{pid}/chat/open')
    def chat_open(pid:str,request:Request):
        return chats.open(pid,user(request))

    @app.post('/api/profiles/{pid}/chat/claim')
    def chat_claim(pid:str,request:Request):
        return chats.claim(pid,user(request))

    @app.get('/api/profiles/{pid}/chat')
    def chat_messages(pid:str,request:Request,after:int=Query(default=0,ge=0)):
        return chats.messages(pid,user(request),after)

    @app.post('/api/profiles/{pid}/chat/messages')
    def chat_send(pid:str,body:ChatMessage,request:Request):
        return chats.send(pid,user(request),body.body,body.client_id)

    @app.post('/api/profiles/{pid}/chat/read')
    def chat_read(pid:str,body:ChatRead,request:Request):
        return chats.read(pid,user(request),body.last_id)

    @app.get('/api/calls/config')
    def call_config(request:Request):
        user(request)
        return {'iceServers':app.state.ice_servers}

    @app.get('/api/calls')
    def call_list(request:Request):
        return {'calls':calls.active(user(request))}

    @app.post('/api/profiles/{pid}/calls')
    def call_start(pid:str,body:CallStart,request:Request):
        return calls.start(pid,user(request),body.mode,body.device)

    @app.get('/api/calls/{cid}')
    def call_poll(cid:str,request:Request,device:str=Query(pattern=r'^[a-zA-Z0-9_-]{16,80}$'),after:int=Query(default=0,ge=0)):
        return calls.poll(cid,user(request),device,after)

    @app.post('/api/calls/{cid}/action')
    def call_action(cid:str,body:CallAction,request:Request):
        return calls.action(cid,user(request),body.device,body.action)

    @app.post('/api/calls/{cid}/signals')
    def call_signal(cid:str,body:CallSignal,request:Request):
        return calls.signal(cid,user(request),body.device,body.nonce,body.kind,body.payload.model_dump())

    @app.post('/api/profiles')
    def new_profile(request:Request):
        return {'id':store.create_profile(user(request))}

    def remove_assets(files):
        for filename in files:
            path=(uploads/filename).resolve()
            if path.is_relative_to(uploads.resolve()):
                path.unlink(missing_ok=True)

    @app.post('/api/profiles/delete')
    def delete_profiles(body:DeleteProfiles,request:Request):
        actor=user(request)
        files=store.delete_profiles(actor,[p.model_dump() for p in body.profiles])
        remove_assets(files)
        return {'deleted':[p.id for p in body.profiles]}

    def profile_detail(pid,actor):
        result=store.detail(pid,actor)
        result['payment_required']=result['status']=='approved'
        result['payment_mode']='vnpay' if payment_config['enabled'] else 'demo'
        return result

    @app.get('/api/profiles/{pid}')
    def detail(pid:str,request:Request):
        return profile_detail(pid,user(request))

    @app.post('/api/profiles/{pid}/payment/vnpay')
    def create_vnpay_payment(pid:str,body:PaymentRequest,request:Request):
        actor=user(request)
        if not payment_config['enabled']:
            raise CaseError('Thanh toán sandbox chưa được cấu hình.',503)
        payment=store.create_payment(pid,actor,body.revision,body.agreed)
        if payment['status']=='success':
            return {'profile':profile_detail(pid,actor),'payment':{'status':'success'}}
        public_base=payment_config['public_base_url'] or str(request.base_url).rstrip('/')
        ip_addr=request.client.host if request.client else '127.0.0.1'
        redirect_url=vnpay.build_payment_url(
            payment['txn_ref'],payment['amount'],ip_addr,public_base,payment_config,
            payment['expires_at'])
        return {'redirect_url':redirect_url,
                'payment':{'txn_ref':payment['txn_ref'],'amount':payment['amount'],
                           'status':payment['status'],'expires_at':payment['expires_at']}}

    @app.post('/api/profiles/{pid}/payment/demo')
    def create_demo_payment(pid:str,body:PaymentRequest,request:Request):
        actor=user(request)
        if payment_config['enabled']:
            raise CaseError('Hãy sử dụng VNPay Sandbox.',409)
        store.create_payment(pid,actor,body.revision,body.agreed,'demo')
        return profile_detail(pid,actor)

    def demo_checkout_url(pid,request):
        actor=user(request)
        if payment_config['enabled']:
            raise CaseError('Mã QR do VNPay Sandbox cung cấp.',409)
        token=store.demo_checkout_token(pid,actor)
        if not token:
            raise CaseError('Hãy bắt đầu giao dịch hoặc tạo mã QR mới.',409)
        base=app.state.checkout_base_url or str(request.base_url).rstrip('/')
        return base+'/checkout/'+token

    @app.get('/api/profiles/{pid}/payment/demo/open')
    def open_demo_checkout(pid:str,request:Request):
        return RedirectResponse(demo_checkout_url(pid,request))

    @app.get('/api/profiles/{pid}/payment/demo/qr')
    def demo_payment_qr(pid:str,request:Request):
        import io
        import qrcode
        # The QR opens only the Sandbox checkout page, never a real transfer.
        payload=demo_checkout_url(pid,request)
        output=io.BytesIO()
        qrcode.make(payload,error_correction=qrcode.constants.ERROR_CORRECT_L,box_size=10,border=4).save(output,format='PNG')
        return Response(output.getvalue(),media_type='image/png',headers={'Cache-Control':'no-store'})

    @app.post('/api/profiles/{pid}/payment/demo/result')
    def demo_payment_result(pid:str,body:DemoPaymentResult,request:Request):
        actor=user(request)
        if payment_config['enabled']:
            raise CaseError('Hãy sử dụng VNPay Sandbox.',409)
        if body.outcome!='failed':
            raise CaseError('Vui lòng xác nhận giao dịch trên trang thanh toán mở từ mã QR.',409)
        store.update_payment(pid,body.txn_ref,body.outcome,provider='demo',actor=actor)
        return profile_detail(pid,actor)

    @app.get('/api/payments/vnpay/return')
    def vnpay_return(request:Request):
        params=dict(request.query_params)
        if not payment_config['enabled'] or not vnpay.verify_callback(params,payment_config['hash_secret']):
            raise CaseError('Chữ ký VNPay sandbox không hợp lệ.',400)
        txn_ref=params.get('vnp_TxnRef','')
        payment=store.payment_by_txn_ref(txn_ref)
        if not payment or payment['provider']!='vnpay':
            raise CaseError('Không tìm thấy giao dịch sandbox.',404)
        if params.get('vnp_Amount') != str(payment['amount']*100):
            raise CaseError('Số tiền thanh toán không khớp.',400)
        success=(params.get('vnp_ResponseCode')=='00'
                 and params.get('vnp_TransactionStatus','00')=='00')
        store.update_payment(payment['profile_id'],txn_ref,
                             'success' if success else 'failed',
                             params.get('vnp_TransactionNo',''),
                             params.get('vnp_BankCode',''),
                             params.get('vnp_ResponseCode',''),
                             params.get('vnp_PayDate',''))
        return RedirectResponse(url=f'/#/ho-so/{payment["profile_id"]}')

    @app.get('/api/payments/vnpay/ipn')
    def vnpay_ipn(request:Request):
        params=dict(request.query_params)
        txn_ref=params.get('vnp_TxnRef','')
        payment=store.payment_by_txn_ref(txn_ref)
        if not payment or payment['provider']!='vnpay':
            return JSONResponse({'RspCode':'01','Message':'Order not found'})
        if not payment_config['enabled'] or not vnpay.verify_callback(params,payment_config['hash_secret']):
            return JSONResponse({'RspCode':'97','Message':'Invalid signature'})
        if params.get('vnp_Amount') != str(payment['amount']*100):
            return JSONResponse({'RspCode':'04','Message':'Invalid amount'})
        success=(params.get('vnp_ResponseCode')=='00'
                 and params.get('vnp_TransactionStatus','00')=='00')
        store.update_payment(payment['profile_id'],txn_ref,
                             'success' if success else 'failed',
                             params.get('vnp_TransactionNo',''),
                             params.get('vnp_BankCode',''),
                             params.get('vnp_ResponseCode',''),
                             params.get('vnp_PayDate',''))
        return JSONResponse({'RspCode':'00','Message':'Confirm Success'})

    @app.post('/api/profiles/{pid}/action')
    def command(pid:str,body:Command,request:Request):
        actor=user(request)
        if body.action=='save_draft':
            store.save_draft(pid,actor,body.revision,body.answers,body.essays)
        elif body.action=='discard_draft':
            files=store.discard_draft(pid,actor,body.revision)
            remove_assets(files)
            return {'discarded':True}
        elif body.action=='submit':
            store.submit(pid,actor,body.revision,body.agreed)
        elif body.action in ('receive','request_info','close','approve','reject','withdraw'):
            store.transition(pid,actor,body.revision,body.action,body.note,body.agreed)
        else:
            row=store.get(pid,actor,True)
            if row['revision']!=body.revision:
                raise CaseError('Hồ sơ đã thay đổi. Hãy tải lại.',409)
            state=json.loads(row['state_json'])
            if body.action=='consent':
                state=flow.accept_consent(state,body.agreed)
            elif body.action=='review':
                state=flow.confirm_review(state,body.agreed)
            elif body.action=='continue_risk':
                state=flow.open_risk(state)
            elif body.action=='read_safety_notice':
                state=flow.acknowledge_safety_notice(state,body.agreed,actor['id'])
            elif body.action=='risk':
                state=flow.finish_context_risk(state,body.answers,body.essays,body.questionnaire_version)
            elif body.action=='back':
                state=flow.back_to(state,body.step)
            else:
                raise CaseError('Thao tác không hợp lệ.')
            store.save_state(pid,actor,body.revision,state)
        return profile_detail(pid,actor)

    @app.get('/api/profiles/{pid}/document-preview/{side}')
    def document_preview(pid:str,side:str,request:Request):
        actor=user(request)
        row=store.get(pid,actor)
        if side not in ('front','back','portrait'):
            raise CaseError('Không tìm thấy ảnh.',404)
        state=json.loads(row['state_json'])
        document=state.get('document') or {}
        if side=='portrait':
            stored=(state.get('portrait') or {}).get('path')
        else:
            stored=document.get(side+'_preview') or document.get(side)
        if not stored:
            raise CaseError('Không tìm thấy ảnh.',404)
        path=Path(stored).resolve()
        if path.parent!=uploads.resolve() or not path.is_file():
            raise CaseError('Không tìm thấy ảnh.',404)
        with store.connection() as c:
            if not c.execute('SELECT 1 FROM assets WHERE profile_id=? AND filename=?',(pid,path.name)).fetchone():
                raise CaseError('Không tìm thấy ảnh.',404)
        return FileResponse(path,media_type='image/jpeg')

    @app.post('/api/profiles/{pid}/document-preview/{side}/remove')
    def remove_document_image(pid:str,side:Literal['front','back'],body:RemoveDocumentImage,request:Request):
        actor=user(request)
        row=store.get(pid,actor,True)
        state=json.loads(row['state_json'])
        flow.require(state,True,'Cần đồng ý trước khi thay đổi ảnh.')
        previous=state.get('document') or {}
        other='back' if side=='front' else 'front'
        state=flow.invalidate(state,1)
        state['document']={'status':'incomplete','fields':{},'rows':[],
                           **{key:previous[key] for key in (other,other+'_preview') if previous.get(key)}}
        store.save_state(pid,actor,body.revision,state)
        return profile_detail(pid,actor)

    def stored_document_image(state,side,pid):
        value=(state.get('document') or {}).get(side)
        if not value:return None
        path=Path(value).resolve()
        if path.parent!=uploads.resolve() or not path.is_file():return None
        with store.connection() as c:
            if not c.execute('SELECT 1 FROM assets WHERE profile_id=? AND filename=?',(pid,path.name)).fetchone():return None
        return str(path)

    def save_document_preview(rgb,pid,actor):
        from PIL import Image
        key=secrets.token_hex(24)+'.jpg'
        path=uploads/key
        Image.fromarray(rgb).convert('RGB').save(path,quality=94)
        try:
            with store.connection() as c:
                store._get(c,pid,actor,True)
                c.execute('INSERT INTO assets VALUES(?,?,?,?)',(key,pid,key,time.time()))
        except Exception:
            path.unlink(missing_ok=True)
            raise
        return str(path)

    async def save_upload(upload,pid,actor):
        from PIL import Image, ImageOps, UnidentifiedImageError
        import io
        if not upload or not hasattr(upload,'read'):
            raise CaseError('Vui lòng chọn ảnh.')
        payload=await upload.read(8*1024*1024+1)
        if len(payload)>8*1024*1024:
            raise CaseError('Mỗi ảnh tối đa 8 MB.')
        try:
            with Image.open(io.BytesIO(payload)) as img:
                if img.width*img.height>20_000_000:
                    raise CaseError('Ảnh quá lớn, hãy dùng ảnh dưới 20 megapixel.')
                img.load()
                # Re-encode to strip filename, metadata and non-image payloads.
                key=secrets.token_hex(24)+'.jpg'
                ImageOps.exif_transpose(img).convert('RGB').save(uploads/key,quality=92)
        except (UnidentifiedImageError,OSError,Image.DecompressionBombError):
            raise CaseError('Tệp không phải ảnh hợp lệ.') from None
        with store.connection() as c:
            store._get(c,pid,actor,True)
            c.execute('INSERT INTO assets VALUES(?,?,?,?)',(key,pid,key,time.time()))
        return str(uploads/key)

    @app.post('/api/profiles/{pid}/images/{kind}')
    async def image_step(pid:str,kind:str,request:Request):
        actor=user(request)
        row=store.get(pid,actor,True)
        # Bound the whole request before multipart parsing (upload endpoints only).
        total=0
        chunks=[]
        async for chunk in request.stream():
            total+=len(chunk)
            if total>17*1024*1024:
                raise CaseError('Tổng dung lượng ảnh tối đa 16 MB.',413)
            # Request.form needs the same body; collect only this bounded request.
            chunks.append(chunk)
        request._body=b''.join(chunks)
        async with request.form() as form:
            return await finish_image_step(pid,kind,actor,row,form)

    async def finish_image_step(pid,kind,actor,row,form):
        from starlette.concurrency import run_in_threadpool
        try:
            revision=int(form.get('revision','-1'))
        except ValueError:
            raise CaseError('Phiên bản hồ sơ không hợp lệ.') from None
        if revision!=row['revision']:
            raise CaseError('Hồ sơ đã thay đổi. Hãy tải lại.',409)
        state=json.loads(row['state_json'])
        if kind=='documents':
            flow.require(state,True,'Cần đồng ý trước khi tải ảnh.')
            sources={side:form.get(side) for side in ('front','back')}
            existing={side:stored_document_image(state,side,pid) for side in sources}
            provided={side:bool(getattr(sources[side],'filename',None)) for side in sources}
            if any(not provided[side] and not existing[side] for side in sources):
                raise CaseError('Vui lòng chọn đủ ảnh mặt trước và mặt sau.')
            front=await save_upload(sources['front'],pid,actor) if provided['front'] else existing['front']
            back=await save_upload(sources['back'],pid,actor) if provided['back'] else existing['back']
            def process():
                with engine_lock:
                    result,previews=flow.process_documents(state,front,back)
                    for side,preview in zip(('front','back'),previews or []):
                        if preview[0] is not None:
                            result['document'][side+'_preview']=save_document_preview(preview[0],pid,actor)
                    if result['document']['status']=='complete':
                        result=flow.open_review(result)
                    return result
        elif kind=='portrait':
            flow.require(state,state.get('reviewed'),'Cần đối chiếu thông tin trước.')
            selfie=await save_upload(form.get('selfie'),pid,actor)
            def process():
                with engine_lock:
                    result=flow.process_identity(state,selfie)
                    return result
        else:
            raise CaseError('Bước xử lý không hợp lệ.')
        result=await run_in_threadpool(process)
        store.save_state(pid,actor,revision,result)
        return profile_detail(pid,actor)

    @app.get('/api/notifications')
    def notifications(request:Request):
        return store.notifications(user(request))

    @app.post('/api/notifications/{nid}/read')
    def read_notification(nid:str,request:Request):
        store.read_notification(nid,user(request));return {'ok':True}

    return app

def existing_server(port):
    """Recognize this local portal without stopping another app on the port."""
    import socket
    import urllib.request
    try:
        with socket.socket(socket.AF_INET,socket.SOCK_STREAM) as candidate:
            if hasattr(socket,'SO_EXCLUSIVEADDRUSE'):
                candidate.setsockopt(socket.SOL_SOCKET,socket.SO_EXCLUSIVEADDRUSE,1)
            candidate.bind(('127.0.0.1',port))
            return None
    except OSError:
        pass
    try:
        opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(f'http://127.0.0.1:{port}/',timeout=2) as response:
            page=response.read(65536).decode('utf-8',errors='replace')
            if response.status==200 and '<title>ChủVí · Hồ sơ của bạn</title>' in page:
                return 'chuvi'
    except OSError:
        pass
    return 'other'


def main():
    parser=argparse.ArgumentParser(description='ChủVí — hai phân hệ có đăng nhập')
    account_action=parser.add_mutually_exclusive_group()
    account_action.add_argument('--create-staff',metavar='USERNAME')
    account_action.add_argument('--create-demo-accounts',action='store_true',
                                help='Create shared accounts for demo data.')
    parser.add_argument('--open-browser',action='store_true')
    parser.add_argument('--port',type=int,default=int(os.environ.get('CHUVI_PORT','7861')))
    args=parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error('Cổng cần nằm trong khoảng 1–65535.')
    if args.create_demo_accounts:
        store=CaseStore(DATA/'chuvi.sqlite3')
        for username,name,role in (
            ('nhanvien','Nhân viên demo','staff'),
            ('khachhang','Khách hàng demo','customer'),
        ):
            try:
                store.create_user(username,'123456',name,role)
            except CaseError as exc:
                if exc.status != 409:
                    raise SystemExit(str(exc)) from None
                print(f'Tên đăng nhập {username} đã tồn tại. Giữ tài khoản hiện có.')
            else:
                print(f'Đã tạo tài khoản demo: {username}')
        return
    if args.create_staff:
        password=getpass.getpass('Mật khẩu nhân viên (ít nhất 6 ký tự): ')
        if password!=getpass.getpass('Nhập lại mật khẩu: '):
            raise SystemExit('Mật khẩu không khớp.')
        try:
            CaseStore(DATA/'chuvi.sqlite3').create_user(args.create_staff,password,'Nhân viên ngân hàng','staff')
        except CaseError as exc:
            raise SystemExit(str(exc)) from None
        print('Đã tạo tài khoản nhân viên:',args.create_staff)
        return
    address=f'http://127.0.0.1:{args.port}'
    running=existing_server(args.port)
    if running=='chuvi':
        print(f'ChủVí đang chạy tại {address}. Dùng lại trang đang mở.',flush=True)
        if args.open_browser:
            import webbrowser
            webbrowser.open(address)
        return
    if running=='other':
        raise SystemExit(f'Cổng {args.port} đang được ứng dụng khác sử dụng. '
                         'Hãy chọn cổng khác bằng --port hoặc biến CHUVI_PORT.')
    import uvicorn
    if args.open_browser:
        def open_when_ready():
            import urllib.request
            import webbrowser
            address=f'http://127.0.0.1:{args.port}'
            for _ in range(40):
                try:
                    with urllib.request.urlopen(address,timeout=1) as response:
                        if response.status==200:
                            webbrowser.open(address)
                            return
                except OSError:
                    time.sleep(.5)
        threading.Thread(target=open_when_ready,daemon=True).start()
    print(f'Mở ChủVí tại http://127.0.0.1:{args.port}',flush=True)
    app=create_app(portal_port=args.port)
    if not app.state.payment_config['enabled']:
        # A dedicated, token-only checkout listener allows a phone on the same
        # private network to scan the QR without exposing the main portal.
        lan=sandbox_checkout.lan_address()
        checkout_port=args.port+1 if args.port<65535 else args.port-1
        if lan!='127.0.0.1':
            checkout_app=sandbox_checkout.create_checkout_app(
                app.state.store,app.state.portal_base_url)
            checkout_server=uvicorn.Server(uvicorn.Config(checkout_app,host=lan,port=checkout_port,access_log=False,log_level='warning'))
            threading.Thread(target=checkout_server.run,name='sandbox-checkout',daemon=True).start()
            for _ in range(40):
                if checkout_server.started:break
                time.sleep(.05)
            if checkout_server.started:
                app.state.checkout_base_url=f'http://{lan}:{checkout_port}'
                print('Sandbox checkout: '+app.state.checkout_base_url,flush=True)
            else:
                print('Sandbox checkout: LAN unavailable; using localhost.',flush=True)
    threading.Thread(target=app.state.warmup_identity,name='identity-warmup',daemon=True).start()
    uvicorn.run(app,host='127.0.0.1',port=args.port)

if __name__=='__main__':
    main()
