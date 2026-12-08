"""SQLite accounts, ownership and transactional case handling for the local demo."""
import hashlib
import hmac
import json
import secrets
import sqlite3
import time
import uuid
import risk_rules
from contextlib import contextmanager
from pathlib import Path

STATUSES = {'draft':'Nháp', 'submitted':'Đã gửi', 'in_review':'Đang xem xét',
            'needs_info':'Cần bổ sung', 'approved':'Chờ thanh toán', 'completed':'Hoàn tất hồ sơ', 'rejected':'Đã từ chối',
            'closed':'Đã có kết quả', 'withdrawn':'Đã rút'}
PAYMENT_TTL_SECONDS = 15 * 60

class CaseError(ValueError):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status

def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)

class CaseStore:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connection() as c:
            c.executescript('''
            CREATE TABLE IF NOT EXISTS users(
              id TEXT PRIMARY KEY, username TEXT UNIQUE NOT NULL, display_name TEXT NOT NULL,
              password_hash TEXT NOT NULL, role TEXT NOT NULL CHECK(role IN ('customer','staff')));
            CREATE TABLE IF NOT EXISTS sessions(
              token_hash TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id),
              csrf TEXT NOT NULL, expires REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS profiles(
              id TEXT PRIMARY KEY, owner_id TEXT NOT NULL REFERENCES users(id),
              assigned_id TEXT REFERENCES users(id), status TEXT NOT NULL DEFAULT 'draft',
              revision INTEGER NOT NULL DEFAULT 0, version INTEGER NOT NULL DEFAULT 0,
              state_json TEXT NOT NULL, result TEXT NOT NULL DEFAULT '',
              created REAL NOT NULL, updated REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS versions(
              profile_id TEXT REFERENCES profiles(id), version INTEGER NOT NULL,
              snapshot TEXT NOT NULL, warning TEXT NOT NULL, acknowledged REAL NOT NULL,
              PRIMARY KEY(profile_id,version));
            CREATE TABLE IF NOT EXISTS events(
              id TEXT PRIMARY KEY, profile_id TEXT NOT NULL REFERENCES profiles(id),
              actor_id TEXT NOT NULL REFERENCES users(id), kind TEXT NOT NULL,
              note TEXT NOT NULL, created REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS notifications(
              id TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id),
              profile_id TEXT NOT NULL REFERENCES profiles(id), text TEXT NOT NULL,
              created REAL NOT NULL, read_at REAL);
            CREATE TABLE IF NOT EXISTS assets(
              id TEXT PRIMARY KEY, profile_id TEXT NOT NULL REFERENCES profiles(id),
              filename TEXT NOT NULL, created REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS payments(
              id TEXT PRIMARY KEY, profile_id TEXT NOT NULL REFERENCES profiles(id),
              txn_ref TEXT NOT NULL UNIQUE, amount INTEGER NOT NULL,
              status TEXT NOT NULL DEFAULT 'pending',
              transaction_no TEXT NOT NULL DEFAULT '', bank_code TEXT NOT NULL DEFAULT '',
              response_code TEXT NOT NULL DEFAULT '', pay_date TEXT NOT NULL DEFAULT '',
              created REAL NOT NULL, updated REAL NOT NULL,
              expires_at REAL,
              submit_revision INTEGER, submit_agreed INTEGER NOT NULL DEFAULT 0,
              submit_acknowledged REAL);
            CREATE INDEX IF NOT EXISTS profile_owner ON profiles(owner_id);
            CREATE INDEX IF NOT EXISTS notification_user ON notifications(user_id,created);
            CREATE TABLE IF NOT EXISTS conversations(
              profile_id TEXT PRIMARY KEY REFERENCES profiles(id) ON DELETE CASCADE,
              assigned_id TEXT REFERENCES users(id), created REAL NOT NULL, updated REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS chat_messages(
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              profile_id TEXT NOT NULL REFERENCES conversations(profile_id) ON DELETE CASCADE,
              sender_id TEXT NOT NULL REFERENCES users(id), client_id TEXT NOT NULL,
              body TEXT NOT NULL, created REAL NOT NULL,
              UNIQUE(profile_id,sender_id,client_id));
            CREATE INDEX IF NOT EXISTS chat_profile_sequence ON chat_messages(profile_id,id);
            CREATE TABLE IF NOT EXISTS chat_reads(
              profile_id TEXT NOT NULL REFERENCES conversations(profile_id) ON DELETE CASCADE,
              user_id TEXT NOT NULL REFERENCES users(id), last_id INTEGER NOT NULL DEFAULT 0,
              PRIMARY KEY(profile_id,user_id));
            ''')
            # Existing drafts stay visible; new editing sessions require explicit save.
            if 'draft_saved' not in {r['name'] for r in c.execute('PRAGMA table_info(profiles)')}:
                c.execute('ALTER TABLE profiles ADD COLUMN draft_saved INTEGER NOT NULL DEFAULT 1')
            payment_columns={r['name'] for r in c.execute('PRAGMA table_info(payments)')}
            if 'submit_revision' not in payment_columns:
                c.execute('ALTER TABLE payments ADD COLUMN submit_revision INTEGER')
            if 'submit_agreed' not in payment_columns:
                c.execute('ALTER TABLE payments ADD COLUMN submit_agreed INTEGER NOT NULL DEFAULT 0')
            if 'submit_acknowledged' not in payment_columns:
                c.execute('ALTER TABLE payments ADD COLUMN submit_acknowledged REAL')
            if 'expires_at' not in payment_columns:
                c.execute('ALTER TABLE payments ADD COLUMN expires_at REAL')
            if 'provider' not in payment_columns:
                c.execute("ALTER TABLE payments ADD COLUMN provider TEXT NOT NULL DEFAULT 'vnpay'")
            if 'checkout_token' not in payment_columns:
                c.execute('ALTER TABLE payments ADD COLUMN checkout_token TEXT')
            c.execute('CREATE UNIQUE INDEX IF NOT EXISTS payment_checkout_token ON payments(checkout_token)')
            c.execute('UPDATE payments SET expires_at=created+? WHERE expires_at IS NULL',
                      (PAYMENT_TTL_SECONDS,))

    @contextmanager
    def connection(self):
        c = sqlite3.connect(self.path, timeout=20)
        c.row_factory = sqlite3.Row
        c.execute('PRAGMA foreign_keys=ON')
        try:
            yield c
            c.commit()
        except Exception:
            c.rollback()
            raise
        finally:
            c.close()

    def create_user(self, username, password, name, role='customer'):
        import re
        username = username.strip().lower()
        if not re.fullmatch(r'[a-z0-9_.@+-]{3,80}', username):
            raise CaseError('Tên đăng nhập gồm 3–80 ký tự: chữ không dấu, số, _ . @ + -')
        if not 6 <= len(password) <= 128 or not 1 <= len(name.strip()) <= 80:
            raise CaseError('Mật khẩu cần 6–128 ký tự; tên hiển thị cần 1–80 ký tự.')
        if role not in ('customer','staff'):
            raise CaseError('Vai trò không hợp lệ.')
        salt = secrets.token_hex(16)
        digest = hashlib.pbkdf2_hmac('sha256', password.encode(), salt.encode(), 600000).hex()
        uid = uuid.uuid4().hex
        try:
            with self.connection() as c:
                c.execute('INSERT INTO users VALUES(?,?,?,?,?)',
                          (uid, username, name.strip(), f'600000${salt}${digest}', role))
        except sqlite3.IntegrityError:
            raise CaseError('Tên đăng nhập đã được sử dụng.',409) from None
        return uid

    def login(self, username, password, remember=False):
        with self.connection() as c:
            row = c.execute('SELECT * FROM users WHERE username=?',(username.strip().lower(),)).fetchone()
            value = row['password_hash'] if row else '600000$missing$' + '0'*64
            iterations,salt,expected = value.split('$')
            actual = hashlib.pbkdf2_hmac('sha256',password.encode(),salt.encode(),int(iterations)).hex()
            if not row or not hmac.compare_digest(actual,expected):
                raise CaseError('Tên đăng nhập hoặc mật khẩu chưa đúng.',401)
            token,csrf = secrets.token_urlsafe(32),secrets.token_urlsafe(32)
            c.execute('DELETE FROM sessions WHERE expires<?',(time.time(),))
            ttl = 14*24*3600 if remember else 8*3600
            c.execute('INSERT INTO sessions VALUES(?,?,?,?)',
                      (hashlib.sha256(token.encode()).hexdigest(),row['id'],csrf,time.time()+ttl))
        return token

    def authenticate(self, token):
        if not token:
            raise CaseError('Vui lòng đăng nhập.',401)
        with self.connection() as c:
            row=c.execute('''SELECT u.id,u.username,u.display_name,u.role,s.csrf FROM sessions s
                JOIN users u ON u.id=s.user_id WHERE s.token_hash=? AND s.expires>?''',
                (hashlib.sha256(token.encode()).hexdigest(),time.time())).fetchone()
        if not row:
            raise CaseError('Phiên đã hết hạn. Vui lòng đăng nhập lại.',401)
        return dict(row)

    def logout(self, token):
        with self.connection() as c:
            c.execute('DELETE FROM sessions WHERE token_hash=?',(hashlib.sha256(token.encode()).hexdigest(),))

    def _get(self,c,pid,user,edit=False):
        row=c.execute('SELECT * FROM profiles WHERE id=?',(pid,)).fetchone()
        if not row or (row['owner_id'] != user['id'] and
                       not (user['role']=='staff' and row['assigned_id']==user['id'])):
            raise CaseError('Không tìm thấy hồ sơ hoặc bạn không có quyền truy cập.',404)
        if edit and (user['role']!='customer' or row['status'] not in ('draft','needs_info')):
            raise CaseError('Chỉ sửa bản nháp hoặc bổ sung theo yêu cầu.',403)
        return dict(row)

    def get(self,pid,user,edit=False):
        with self.connection() as c:
            return self._get(c,pid,user,edit)

    def event(self,c,pid,user,kind,note):
        c.execute('INSERT INTO events VALUES(?,?,?,?,?,?)',
                  (uuid.uuid4().hex,pid,user['id'],kind,note,time.time()))

    def _expire_pending_payments(self,c,pid,now):
        rows=c.execute('''SELECT p.id,pr.owner_id FROM payments p
                          JOIN profiles pr ON pr.id=p.profile_id
                          WHERE p.profile_id=? AND p.status='pending' AND p.expires_at<=?''',
                       (pid,now)).fetchall()
        for row in rows:
            c.execute("UPDATE payments SET status='expired',updated=? WHERE id=?",
                      (now,row['id']))
            self.event(c,pid,{'id':row['owner_id']},'payment_expired',
                        'Hết thời hạn thanh toán 15 phút; giao dịch có thể được thử lại.')

    @staticmethod
    def _paid_before_expiry(expires_at,pay_date):
        from datetime import datetime,timedelta,timezone
        try:
            paid_at=datetime.strptime(pay_date,'%Y%m%d%H%M%S').replace(
                tzinfo=timezone(timedelta(hours=7))).timestamp()
            return paid_at<=expires_at
        except (TypeError,ValueError,OverflowError):
            return False

    def notify(self,c,uid,pid,note):
        c.execute('INSERT INTO notifications VALUES(?,?,?,?,?,NULL)',
                  (uuid.uuid4().hex,uid,pid,note,time.time()))

    def create_profile(self,user):
        import workflow
        if user['role']!='customer':
            raise CaseError('Chức năng dành cho khách hàng.',403)
        pid=uuid.uuid4().hex
        with self.connection() as c:
            c.execute('INSERT INTO profiles(id,owner_id,state_json,created,updated,draft_saved) VALUES(?,?,?,?,?,0)',
                      (pid,user['id'],encode(workflow.fresh_session()),time.time(),time.time()))
            self.event(c,pid,user,'draft','Tạo hồ sơ nháp.')
        return pid

    def save_draft(self,pid,user,revision,answers=None,essays=None):
        with self.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            row=self._get(c,pid,user,True)
            if row['status']!='draft' or row['version']!=0:
                raise CaseError('Chỉ lưu nháp hồ sơ chưa nộp.',409)
            if row['revision']!=revision:
                raise CaseError('Hồ sơ đã thay đổi ở nơi khác. Hãy tải lại trước khi lưu.',409)
            state=json.loads(row['state_json'])
            if answers:
                if state.get('step')!=4 or len(answers)!=7 or any(a not in ('','Có','Không') for a in answers):
                    raise CaseError('Câu trả lời nháp không hợp lệ.')
                essays=essays or {}
                if set(essays)-{e['id'] for e in risk_rules.ESSAYS} or any(not isinstance(v,str) or len(v)>500 for v in essays.values()):
                    raise CaseError('Nội dung tự luận nháp không hợp lệ.')
                state['pending_assessment']={'version':risk_rules.VERSION,'answers':answers,'essays':essays}
                state['risk']=None
                state.pop('acknowledgement',None)
                state['unlocked_step']=min(state.get('unlocked_step',4),4)
            c.execute('UPDATE profiles SET draft_saved=1,state_json=?,revision=revision+1,updated=? WHERE id=?',
                      (encode(state),time.time(),pid))

    def discard_draft(self,pid,user,revision):
        with self.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            row=self._get(c,pid,user,True)
            if row['status']!='draft' or row['version']!=0:
                raise CaseError('Không được xóa hồ sơ đã nộp. Hãy dùng chức năng rút yêu cầu.',409)
            if row['revision']!=revision:
                raise CaseError('Hồ sơ đã thay đổi ở nơi khác. Hãy tải lại trước khi hủy.',409)
            files=[r['filename'] for r in c.execute('SELECT filename FROM assets WHERE profile_id=?',(pid,))]
            for table in ('assets','notifications','events','payments'):
                c.execute(f'DELETE FROM {table} WHERE profile_id=?',(pid,))
            c.execute('DELETE FROM profiles WHERE id=?',(pid,))
            return files

    def delete_profiles(self,user,items):
        if user['role']!='customer':
            raise CaseError('Chỉ khách hàng được xóa hồ sơ của mình.',403)
        ids=[item['id'] for item in items]
        if not ids or len(ids)>100 or len(set(ids))!=len(ids):
            raise CaseError('Chọn từ 1 đến 100 hồ sơ khác nhau.')
        with self.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            # Validate the entire selection before deleting anything.
            for item in items:
                row=self._get(c,item['id'],user)
                if row['revision']!=item['revision']:
                    raise CaseError('Có hồ sơ đã thay đổi. Đóng hộp thoại và chọn lại hồ sơ trước khi xóa.',409)
            files=[]
            for pid in ids:
                files.extend(r['filename'] for r in c.execute('SELECT filename FROM assets WHERE profile_id=?',(pid,)))
                for table in ('assets','notifications','events','versions','payments'):
                    c.execute(f'DELETE FROM {table} WHERE profile_id=?',(pid,))
                c.execute('DELETE FROM profiles WHERE id=?',(pid,))
        return files

    def save_state(self,pid,user,revision,state):
        with self.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            row=self._get(c,pid,user,True)
            if row['revision']!=revision:
                raise CaseError('Hồ sơ đã thay đổi. Hãy tải lại trước khi tiếp tục.',409)
            c.execute('UPDATE profiles SET state_json=?,revision=revision+1,updated=? WHERE id=?',
                      (encode(state),time.time(),pid))

    def list_profiles(self,user):
        with self.connection() as c:
            if user['role']=='customer':
                rows=c.execute("SELECT id,status,revision,version,updated,state_json FROM profiles WHERE owner_id=? AND (draft_saved=1 OR status!='draft') ORDER BY updated DESC",(user['id'],)).fetchall()
            else:
                # Unassigned queue intentionally contains no identity or case answers.
                rows=c.execute('''SELECT id,status,revision,version,updated,assigned_id,state_json,
                    (SELECT snapshot FROM versions WHERE profile_id=profiles.id AND version=profiles.version) AS latest_snapshot FROM profiles
                    WHERE assigned_id=? OR (status='submitted' AND assigned_id IS NULL) ORDER BY updated DESC,id DESC''',(user['id'],)).fetchall()
        results=[]
        for r in rows:
            item=dict(r)
            state=json.loads(item.pop('state_json'))
            item['risk_level']=(state.get('risk') or {}).get('level')
            if user['role']=='staff':
                # Only assigned staff can see identity from the submitted version.
                item['customer_name']=''
                snapshot=item.pop('latest_snapshot')
                if item['assigned_id']==user['id']:
                    if snapshot:
                        item['customer_name']=json.loads(snapshot).get('identity',{}).get('name') or ''
            results.append(item)
        return results

    def _submission_snapshot(self,c,pid,user,revision,ack,acknowledged=None):
        import workflow
        row=self._get(c,pid,user)
        if user['role']!='customer':
            raise CaseError('Chỉ chủ hồ sơ được nộp.',403)
        if row['revision']!=revision:
            raise CaseError('Hồ sơ đã đổi. Tải lại và đọc kết quả mới.',409)
        if row['status'] not in ('draft','needs_info'):
            raise CaseError('Không thể nộp ở trạng thái này.',409)
        state=json.loads(row['state_json'])
        if not (state.get('consent') and state.get('reviewed') and
                (state.get('document') or {}).get('status')=='complete' and
                workflow.matching_passes(state.get('matching')) and state.get('risk')):
            raise CaseError('Cần hoàn thành các bước eKYC và đánh giá cảnh báo trước khi nộp.')
        if ack is not True:
            raise CaseError('Hãy xác nhận đã đọc kết quả và cảnh báo.')
        if not workflow.has_read_safety_notice(state):
            raise CaseError('Quay lại phần Cảnh báo để đọc và xác nhận các lưu ý an toàn trước khi gửi hồ sơ.')
        assessment=state.get('risk_assessment') or {}
        try:
            checked=risk_rules.evaluate(assessment.get('answers'),assessment.get('essays'),assessment.get('version'))
        except ValueError as exc:
            raise CaseError('Cần hoàn thành bộ câu hỏi theo hoàn cảnh hiện tại trước khi nộp.') from exc
        if checked != state['risk']:
            raise CaseError('Kết quả cảnh báo đã thay đổi. Hãy tính lại và đọc cảnh báo mới.',409)
        acknowledged=acknowledged or time.time()
        acknowledgement={'at':acknowledged,'actor_id':user['id'],'action':'submit',
            'rules_version':checked['rules_version'],'level':checked['level'],
            'text':checked['acknowledgement_text'],'guidance':checked['guidance']}
        fields=state['document']['fields']
        number=str(fields.get('Số định danh',''))
        snapshot={'identity':{'name':fields.get('Họ và tên'), 'date_of_birth':fields.get('Ngày sinh'),
                              'id_number':number,'identifying_marks':(state['document'].get('back_fields') or {}).get('Đặc điểm nhận dạng') or 'Không có',
                              'masked_id':'•'*max(0,len(number)-4)+number[-4:]},
                  'answers':state['ui_answers'], 'assessment':assessment,
                  'acknowledgement':acknowledgement,'safety_notice_ack':state['safety_notice_ack'],
                  'analysis':workflow.public_report(state)}
        return row,state,snapshot,acknowledged

    def _submit_in_transaction(self,c,pid,user,revision,ack,acknowledged=None):
        row=self._get(c,pid,user)
        if user['role']!='customer':
            raise CaseError('Chỉ chủ hồ sơ được nộp.',403)
        if row['status']=='submitted':
            return False
        row,state,snapshot,acknowledged=self._submission_snapshot(
            c,pid,user,revision,ack,acknowledged)
        version=row['version']+1
        c.execute('''INSERT INTO versions(profile_id,version,snapshot,warning,acknowledged)
                     VALUES(?,?,?,?,?)''',
                  (pid,version,encode(snapshot),state['risk']['guidance'],acknowledged))
        c.execute("UPDATE profiles SET status='submitted',version=?,revision=revision+1,updated=? WHERE id=?",
                  (version,time.time(),pid))
        self.event(c,pid,user,'submitted',f'Khách đã đọc cảnh báo và gửi phiên bản {version}.')
        self.notify(c,user['id'],pid,'Đã gửi hồ sơ. Đang chờ nhân viên xem xét.')
        staff=c.execute("SELECT id FROM users WHERE role='staff'"+(' AND id=?' if row['assigned_id'] else ''),
                        (row['assigned_id'],) if row['assigned_id'] else ()).fetchall()
        for r in staff:
            self.notify(c,r['id'],pid,'Có hồ sơ cần tiếp nhận hoặc xem xét lại.')
        return True

    def submit(self,pid,user,revision,ack):
        with self.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            self._submit_in_transaction(c,pid,user,revision,ack)

    def transition(self,pid,user,revision,action,note='',ack=False):
        note=note.strip()
        if len(note)>2000:
            raise CaseError('Nội dung tối đa 2.000 ký tự.')
        with self.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            if action=='receive':
                row=c.execute('SELECT * FROM profiles WHERE id=?',(pid,)).fetchone()
                if user['role']!='staff' or not row or row['status']!='submitted' or row['assigned_id'] not in (None,user['id']):
                    raise CaseError('Hồ sơ không còn trong hàng đợi của bạn.',409)
                row=dict(row); target='in_review'
            else:
                row=self._get(c,pid,user)
                if action=='withdraw':
                    if user['role']!='customer' or row['status'] in ('closed','approved','completed','rejected','withdrawn'):
                        raise CaseError('Không thể rút hồ sơ này.',403)
                    target='withdrawn'
                elif action in ('request_info','close','approve','reject'):
                    if user['role']!='staff' or row['status']!='in_review' or not note:
                        raise CaseError('Nhân viên phụ trách cần nhận xử lý và nhập nội dung phản hồi.',403)
                    target={'request_info':'needs_info','close':'closed','approve':'approved','reject':'rejected'}[action]
                else:
                    raise CaseError('Thao tác không hợp lệ.')
            if row['revision']!=revision:
                raise CaseError('Hồ sơ đã được cập nhật. Vui lòng tải lại.',409)
            if action=='withdraw':
                state=json.loads(row['state_json'])
                risk=state.get('risk') or {}
                if risk.get('rules_version')==risk_rules.VERSION and risk.get('level')=='Cao':
                    if ack is not True:
                        raise CaseError('Hãy xác nhận đã đọc cảnh báo trước khi hủy yêu cầu.')
                    state['acknowledgement']={'at':time.time(),'actor_id':user['id'],
                        'action':'withdraw','rules_version':risk['rules_version'],
                        'level':risk['level'],'text':risk['acknowledgement_text'],'guidance':risk['guidance']}
                    c.execute('UPDATE profiles SET state_json=? WHERE id=?',(encode(state),pid))
            c.execute('UPDATE profiles SET status=?,assigned_id=?,result=?,revision=revision+1,updated=? WHERE id=?',
                      (target,user['id'] if action=='receive' else row['assigned_id'],note if action in ('close','approve','reject') else row['result'],time.time(),pid))
            text=note or STATUSES[target]
            self.event(c,pid,user,target,text)
            message=STATUSES[target]+': '+text
            if action=='approve':
                message+=' — Hồ sơ đã được duyệt. Bạn có thể thanh toán phí 10.000 VNĐ (Sandbox) để hoàn tất.'
            self.notify(c,row['owner_id'],pid,message)
            if action=='withdraw' and row['assigned_id']:
                self.notify(c,row['assigned_id'],pid,'Khách hàng đã rút hồ sơ.')

    def detail(self,pid,user):
        row=self.get(pid,user)
        state=json.loads(row.pop('state_json'))
        with self.connection() as c:
            self._expire_pending_payments(c,pid,time.time())
            row['events']=[dict(r) for r in c.execute('SELECT kind,note,created FROM events WHERE profile_id=? ORDER BY created',(pid,))]
            v=c.execute('SELECT snapshot FROM versions WHERE profile_id=? AND version=?',(pid,row['version'])).fetchone()
            row['snapshot']=json.loads(v['snapshot']) if v else None
            payment=c.execute('''SELECT txn_ref,amount,status,transaction_no,bank_code,
                                  response_code,pay_date,updated,expires_at,provider
                                FROM payments WHERE profile_id=? ORDER BY created DESC LIMIT 1''',(pid,)).fetchone()
            row['payment']=dict(payment) if payment else None
        row['acknowledgement']=state.get('acknowledgement') or (row['snapshot'] or {}).get('acknowledgement')
        if user['role']=='customer':
            import workflow
            fields=(state.get('document') or {}).get('fields',{}).copy()
            document=state.get('document') or {}
            fields['Đặc điểm nhận dạng']=(document.get('back_fields') or {}).get('Đặc điểm nhận dạng') or 'Không có'
            row['draft']={'step':state.get('step',0),'unlocked_step':state.get('unlocked_step',0),
                          'fields':fields,'risk':state.get('risk'),'matching':state.get('matching'),
                          'document_status':(state.get('document') or {}).get('status'),
                          'document_errors':(state.get('document') or {}).get('validation_errors',[]),
                          'answers':state.get('ui_answers',[])}
            row['draft']['assessment']=state.get('risk_assessment')
            row['draft']['pending_assessment']=state.get('pending_assessment')
            row['draft']['questionnaire_outdated']=bool(state.get('risk') and (state['risk'].get('rules_version')!=risk_rules.VERSION))
            row['draft']['analysis']=workflow.public_report(state)
            row['draft']['identity_result']=workflow.identity_feedback(state)
            row['draft']['camera_test_skip']=state.get('camera_test_skip') is True
            row['draft']['safety_notice_read']=workflow.has_read_safety_notice(state)
            if (state.get('portrait') or {}).get('path'):
                row['draft']['portrait_preview']=f'/api/profiles/{pid}/document-preview/portrait?revision={row["revision"]}'
            row['draft']['document_previews']={side:f'/api/profiles/{pid}/document-preview/{side}?revision={row["revision"]}'
                                               for side in ('front','back') if document.get(side)}
        return row

    def create_payment(self,pid,user,revision,agreed,provider='vnpay'):
        with self.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            row=self._get(c,pid,user)
            if user['role']!='customer' or row['status']!='approved':
                raise CaseError('Chỉ chủ hồ sơ đã được duyệt mới được thanh toán.',403)
            if row['revision']!=revision:
                raise CaseError('Hồ sơ đã thay đổi. Hãy tải lại.',409)
            if not agreed or provider not in ('demo','vnpay'):
                raise CaseError('Hãy xác nhận thanh toán.')
            now=time.time()
            self._expire_pending_payments(c,pid,now)
            # Preserve older successful sandbox receipts so migrated profiles are not charged twice.
            paid=c.execute("SELECT * FROM payments WHERE profile_id=? AND status='success' ORDER BY created DESC LIMIT 1",(pid,)).fetchone()
            if paid:
                self._complete_paid_profile(c,row,user)
                return dict(paid)
            existing=c.execute('''SELECT * FROM payments
                                   WHERE profile_id=? ORDER BY created DESC LIMIT 1''',(pid,)).fetchone()
            if existing and existing['status']=='pending' and existing['provider']==provider and existing['submit_revision']==revision:
                return dict(existing)
            if existing and existing['status']=='pending':
                c.execute("UPDATE payments SET status='expired',updated=? WHERE id=?",(now,existing['id']))
            txn_ref='CV'+time.strftime('%Y%m%d%H%M%S')+secrets.token_hex(4).upper()
            payment_id=uuid.uuid4().hex
            c.execute('''INSERT INTO payments
                         (id,profile_id,txn_ref,amount,status,transaction_no,bank_code,
                          response_code,pay_date,created,updated,expires_at,submit_revision,
                          submit_agreed,submit_acknowledged,provider)
                         VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                      (payment_id,pid,txn_ref,10000,'pending','', '', '', '',now,now,
                       now+PAYMENT_TTL_SECONDS,revision,1,now,provider))
            payment=c.execute('SELECT * FROM payments WHERE txn_ref=?',(txn_ref,)).fetchone()
            self.event(c,pid,user,'payment_pending','Tạo giao dịch thanh toán sandbox 10.000 VNĐ.')
            return dict(payment)

    def _complete_paid_profile(self,c,row,user):
        if row['status']!='approved':
            return False
        pid=row['id']
        c.execute("UPDATE profiles SET status='completed',revision=revision+1,updated=? WHERE id=?",(time.time(),pid))
        self.event(c,pid,user,'completed','Đã thanh toán Sandbox và hoàn tất hồ sơ.')
        self.notify(c,row['owner_id'],pid,'Thanh toán thành công. Hồ sơ đã hoàn tất.')
        if row['assigned_id']:
            self.notify(c,row['assigned_id'],pid,'Khách hàng đã thanh toán Sandbox và hoàn tất hồ sơ.')
        return True

    def payment_by_txn_ref(self,txn_ref):
        with self.connection() as c:
            row=c.execute('''SELECT profile_id,txn_ref,amount,status,expires_at,provider
                             FROM payments WHERE txn_ref=?''',(txn_ref,)).fetchone()
            return dict(row) if row else None

    def demo_checkout_token(self,pid,user):
        """Issue an opaque, transaction-scoped Sandbox link for the owner."""
        with self.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            profile=self._get(c,pid,user)
            if user['role']!='customer' or profile['status']!='approved':
                raise CaseError('Chỉ chủ hồ sơ đã duyệt mới được lấy mã QR.',403)
            self._expire_pending_payments(c,pid,time.time())
            payment=c.execute('SELECT * FROM payments WHERE profile_id=? ORDER BY created DESC LIMIT 1',(pid,)).fetchone()
            if not payment or payment['provider']!='demo' or payment['status']!='pending' or payment['submit_revision']!=profile['revision']:
                return None
            token=payment['checkout_token'] or secrets.token_urlsafe(32)
            if not payment['checkout_token']:
                c.execute('UPDATE payments SET checkout_token=? WHERE id=?',(token,payment['id']))
            return token

    def demo_checkout(self,token,confirm=False):
        """Read or confirm a single Sandbox payment, without exposing customer data."""
        with self.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            payment=c.execute("SELECT * FROM payments WHERE checkout_token=? AND provider='demo'",(token,)).fetchone()
            if not payment:
                raise CaseError('Không tìm thấy giao dịch.',404)
            pid=payment['profile_id']
            self._expire_pending_payments(c,pid,time.time())
            payment=c.execute('SELECT * FROM payments WHERE id=?',(payment['id'],)).fetchone()
            profile=c.execute('SELECT * FROM profiles WHERE id=?',(pid,)).fetchone()
            status=payment['status']
            if status=='pending' and (profile['status']!='approved' or profile['revision']!=payment['submit_revision'] or not payment['submit_agreed']):
                status='expired'
            if confirm and status=='pending':
                now=time.time()
                c.execute("UPDATE payments SET status='success',updated=? WHERE id=?",(now,payment['id']))
                actor={'id':profile['owner_id'],'role':'customer'}
                self.event(c,pid,actor,'payment_success','Thanh toán Sandbox thành công.')
                self._complete_paid_profile(c,profile,actor)
                status='success'
            return {'profile_id':pid,'txn_ref':payment['txn_ref'],'amount':payment['amount'],
                    'status':status,'expires_at':payment['expires_at']}

    def update_payment(self,pid,txn_ref,status,transaction_no='',bank_code='',response_code='',pay_date='',provider='vnpay',actor=None):
        with self.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            now=time.time()
            self._expire_pending_payments(c,pid,now)
            row=c.execute('''SELECT p.*,pr.owner_id FROM payments p
                             JOIN profiles pr ON pr.id=p.profile_id
                             WHERE p.profile_id=? AND p.txn_ref=?''',(pid,txn_ref)).fetchone()
            if not row:
                raise CaseError('Không tìm thấy giao dịch thanh toán.',404)
            if row['provider']!=provider:
                raise CaseError('Phương thức thanh toán không khớp.',400)
            if provider=='demo':
                profile=self._get(c,pid,actor)
                if actor['role']!='customer' or profile['status'] not in ('approved','completed'):
                    raise CaseError('Không có quyền thanh toán hồ sơ này.',403)
                if row['status']=='expired':
                    # Commit the expired state; the client receives the latest detail and can retry.
                    return False
            if row['status'] in ('success','failed'):
                return False
            if row['status']=='expired' and (
                status!='success' or not self._paid_before_expiry(row['expires_at'],pay_date)
            ):
                return False
            c.execute('''UPDATE payments
                         SET status=?,transaction_no=?,bank_code=?,response_code=?,pay_date=?,updated=?
                         WHERE id=?''',
                      (status,transaction_no,bank_code,response_code,pay_date,now,row['id']))
            note='Thanh toán sandbox thành công.' if status=='success' else 'Thanh toán sandbox thất bại.'
            c.execute('INSERT INTO events VALUES(?,?,?,?,?,?)',
                      (uuid.uuid4().hex,pid,row['owner_id'],'payment_'+status,note,now))
            if status=='success' and row['submit_agreed']:
                current=c.execute('SELECT * FROM profiles WHERE id=?',(pid,)).fetchone()
                if current['revision']==row['submit_revision'] and current['status']=='approved':
                    self._complete_paid_profile(c,current,{'id':row['owner_id'],'role':'customer'})
            return True

    def notifications(self,user):
        with self.connection() as c:
            return [dict(r) for r in c.execute('SELECT id,profile_id,text,created,read_at FROM notifications WHERE user_id=? ORDER BY created DESC LIMIT 100',(user['id'],))]

    def read_notification(self,nid,user):
        with self.connection() as c:
            result=c.execute('UPDATE notifications SET read_at=? WHERE id=? AND user_id=?',(time.time(),nid,user['id']))
            if not result.rowcount:
                raise CaseError('Không tìm thấy thông báo.',404)
