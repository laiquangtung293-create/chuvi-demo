"""Real HTTP/SQLite checks; biometric engines are explicitly mocked."""
import json
import os
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch
from fastapi.testclient import TestClient
from PIL import Image
import io
from portal import create_app
from case_store import CaseStore, CaseError
from core import face_similarity

PASSWORD='Only-for-tests!123'
FIELDS={'Họ và tên':'NGƯỜI MẪU','Ngày sinh':'01/01/2000','Số định danh':'999123456789'}
OCR={'fields':FIELDS,'rows':[['CỘNG HÒA XÃ HỘI CHỦ NGHĨA VIỆT NAM',.9],['CĂN CƯỚC CÔNG DÂN',.9],['Họ và tên',.9],['Ngày sinh',.9]],'preview':None,'notes':[],'seconds':.1}
BACK={**OCR,'rows':[['Đặc điểm nhận dạng',.9],['CỤC TRƯỞNG CỤC CẢNH SÁT',.9]]}
PORTRAIT={'face_count':1,'pad_signal':True,'model_score':.8,'model':'test double','seconds':.1,'live_capture_verified':False}

class TestPortal(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        payment_env=patch.dict(os.environ,{'VNPAY_TMN_CODE':'<disabled>','VNPAY_HASH_SECRET':'<disabled>'})
        payment_env.start();self.addCleanup(payment_env.stop)
        self.app=create_app(self.tmp.name);self.store=self.app.state.store
        self.a=self.client('customer_a');self.b=self.client('customer_b')
        self.staff=self.client('staff_a','staff');self.staff2=self.client('staff_b','staff')

    def client(self,name,role='customer'):
        self.store.create_user(name,PASSWORD,name,role)
        c=TestClient(self.app);self.addCleanup(c.close)
        self.assertEqual(c.post('/api/login',json={'username':name,'password':PASSWORD}).status_code,200)
        c.headers['X-CSRF-Token']=c.get('/api/me').json()['csrf']
        return c

    def actor(self,c):
        return c.get('/api/me').json()

    def new(self):
        return self.a.post('/api/profiles').json()['id']

    def cmd(self,c,pid,action,**extra):
        detail=c.get('/api/profiles/'+pid)
        revision=detail.json().get('revision',0)
        if action=='receive' and detail.status_code==404:
            revision=next(p['revision'] for p in c.get('/api/profiles').json()['profiles'] if p['id']==pid)
        return c.post('/api/profiles/'+pid+'/action',json={'action':action,'revision':revision,**extra})

    def image(self,color):
        out=io.BytesIO();Image.new('RGB',(800,500),color).save(out,'PNG');return out.getvalue()

    def complete(self):
        pid=self.new()
        self.assertEqual(self.cmd(self.a,pid,'consent',agreed=True).status_code,200)
        with patch('workflow.inspect_document',side_effect=[OCR,BACK]):
            r=self.a.post(f'/api/profiles/{pid}/images/documents',data={'revision':1},
                files={'front':('front.png',self.image('white'),'image/png'),'back':('back.png',self.image('gray'),'image/png')})
        self.assertEqual(r.status_code,200,r.text)
        self.assertEqual(r.json()['draft']['step'],2)
        self.assertEqual(r.json()['draft']['fields']['Số định danh'],FIELDS['Số định danh'])
        self.assertEqual(self.cmd(self.a,pid,'review',agreed=True).status_code,200)
        with patch('workflow.inspect_portrait',return_value=PORTRAIT),patch('workflow.compare_faces',return_value={**face_similarity(.1),'seconds':.1}):
            r=self.a.post(f'/api/profiles/{pid}/images/portrait',data={'revision':3},files={'selfie':('face.png',self.image('black'),'image/png')})
        self.assertEqual(r.status_code,200,r.text)
        self.assertEqual(r.json()['draft']['step'],3)
        self.assertEqual(self.cmd(self.a,pid,'continue_risk').status_code,200)
        self.assertEqual(self.cmd(self.a,pid,'read_safety_notice',agreed=True).status_code,200)
        result=self.cmd(self.a,pid,'risk',answers=['Không']*7)
        self.assertEqual(result.status_code,200)
        self.assertFalse(result.json()['payment_required'])
        return pid

    def test_safety_notice_required_persistent_and_saved_in_snapshot(self):
        pid=self.complete()
        actor=self.actor(self.a)
        row=self.store.get(pid,actor)
        state=json.loads(row['state_json']);state.pop('safety_notice_ack')
        self.store.save_state(pid,actor,row['revision'],state)
        self.assertEqual(self.cmd(self.a,pid,'submit',agreed=True).status_code,400)
        self.cmd(self.a,pid,'back',step=4)
        self.assertEqual(self.cmd(self.a,pid,'risk',answers=['Không']*7).status_code,400)
        self.assertEqual(self.cmd(self.a,pid,'read_safety_notice',agreed=False).status_code,400)
        self.assertEqual(self.cmd(self.b,pid,'read_safety_notice',agreed=True).status_code,404)
        self.assertFalse(self.a.get('/api/profiles/'+pid).json()['draft']['safety_notice_read'])
        self.assertEqual(self.cmd(self.a,pid,'read_safety_notice',agreed=True).status_code,200)
        self.assertTrue(self.a.get('/api/profiles/'+pid).json()['draft']['safety_notice_read'])
        ack=json.loads(self.store.get(pid,actor)['state_json'])['safety_notice_ack']
        self.assertEqual(ack['actor_id'],actor['id']);self.assertEqual(len(ack['items']),4)
        self.cmd(self.a,pid,'read_safety_notice',agreed=True)
        self.assertEqual(json.loads(self.store.get(pid,actor)['state_json'])['safety_notice_ack'],ack)
        self.assertEqual(self.cmd(self.a,pid,'risk',answers=['Không']*7).status_code,200)
        submitted=self.cmd(self.a,pid,'submit',agreed=True)
        self.assertEqual(submitted.status_code,200,submitted.text)
        self.assertEqual(submitted.json()['snapshot']['safety_notice_ack'],ack)

    def test_portrait_outcomes_explain_errors_mismatch_and_transition(self):
        pid=self.complete()
        cases=[
            ('portrait_error',RuntimeError('private/model/path'),None,'error',3),
            ('missing_face',ValueError('private/image/path'),None,'error',3),
            ('document_face_error',None,ValueError('private/document/path'),'error',3),
            ('at_threshold',None,face_similarity(.3),'no_match',3),
            ('matched',None,face_similarity(.1),'passed',3),
        ]
        for name,portrait_error,matching,status,step in cases:
            with self.subTest(name=name):
                self.assertEqual(self.cmd(self.a,pid,'back',step=3).status_code,200)
                revision=self.a.get('/api/profiles/'+pid).json()['revision']
                with patch('workflow.inspect_portrait',return_value=PORTRAIT,side_effect=portrait_error),patch('workflow.compare_faces',return_value=matching,side_effect=matching if isinstance(matching,Exception) else None):
                    response=self.a.post(f'/api/profiles/{pid}/images/portrait',data={'revision':revision},files={'selfie':('selfie.png',self.image('black'),'image/png')})
                self.assertEqual(response.status_code,200,response.text)
                draft=response.json()['draft']
                self.assertEqual(draft['step'],step)
                self.assertEqual(draft['identity_result']['status'],status)
                self.assertNotIn('private/',response.text)
                self.assertEqual(self.a.get('/api/profiles/'+pid).json()['draft']['identity_result'],draft['identity_result'])
                if status!='passed':
                    self.assertEqual(self.cmd(self.a,pid,'continue_risk').status_code,400)
                    self.assertEqual(self.cmd(self.a,pid,'risk',answers=['Không']*7).status_code,400)
                else:
                    self.assertEqual(self.cmd(self.a,pid,'continue_risk').json()['draft']['step'],4)

    def test_detected_selfie_is_reused_only_within_upload(self):
        pid=self.complete()
        revision=self.a.get('/api/profiles/'+pid).json()['revision']
        crop=object()  # Deliberately not JSON serializable: must never enter stored state.
        with patch('workflow.inspect_portrait',return_value={**PORTRAIT,'_face_crop':crop}) as inspect,patch('workflow.compare_faces',return_value=face_similarity(.1)) as compare:
            response=self.a.post(f'/api/profiles/{pid}/images/portrait',data={'revision':revision},files={'selfie':('selfie.png',self.image('black'),'image/png')})
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(inspect.call_args.kwargs,{'include_face':True})
        self.assertIs(compare.call_args.kwargs['selfie_face'],crop)
        self.assertNotIn('_face_crop',self.store.get(pid,self.actor(self.a))['state_json'])
        self.assertEqual(response.json()['draft']['step'],3)

    def test_document_previews_full_id_marks_and_access_control(self):
        import numpy as np
        pid=self.new()
        self.cmd(self.a,pid,'consent',agreed=True)
        front={**OCR,'preview':np.full((300,480,3),210,dtype=np.uint8)}
        back={**BACK,'preview':np.full((300,480,3),160,dtype=np.uint8),'rows':[['Đặc điểm nhận dạng: Nốt ruồi trên má trái',.95],['Ngày cấp: 01/01/2025',.95]]}
        with patch('workflow.inspect_document',side_effect=[front,back]):
            response=self.a.post(f'/api/profiles/{pid}/images/documents',data={'revision':1},files={
                'front':('front.png',self.image('white'),'image/png'),'back':('back.png',self.image('gray'),'image/png')})
        self.assertEqual(response.status_code,200,response.text)
        draft=response.json()['draft']
        self.assertEqual(draft['fields']['Số định danh'],FIELDS['Số định danh'])
        self.assertEqual(draft['fields']['Đặc điểm nhận dạng'],'Nốt ruồi trên má trái')
        self.assertNotIn(self.tmp.name,response.text)
        from fastapi.testclient import TestClient
        with TestClient(self.app) as guest:
            for side,url in draft['document_previews'].items():
                preview=self.a.get(url)
                self.assertEqual(preview.status_code,200)
                self.assertEqual(preview.headers['cache-control'],'no-store')
                self.assertEqual(Image.open(io.BytesIO(preview.content)).size,(480,300))
                self.assertEqual(self.b.get(url).status_code,404)
                self.assertEqual(self.staff.get(url).status_code,404)
                self.assertEqual(guest.get(url).status_code,401)
        self.assertEqual(self.a.get(f'/api/profiles/{pid}/document-preview/other').status_code,404)
        revision=response.json()['revision']
        with patch('workflow.inspect_document',side_effect=[OCR,BACK]):
            response=self.a.post(f'/api/profiles/{pid}/images/documents',data={'revision':revision},files={
                'front':('front.png',self.image('blue'),'image/png'),'back':('back.png',self.image('green'),'image/png')})
        self.assertEqual(response.json()['draft']['fields']['Đặc điểm nhận dạng'],'Không có')
        self.assertEqual(self.a.get(response.json()['draft']['document_previews']['front']).status_code,200)

    def test_local_camera_skip_is_not_biometric_pass_or_submission(self):
        pid=self.complete()
        actor=self.actor(self.a)
        row=self.store.get(pid,actor)
        state=json.loads(row['state_json'])
        state.update(step=3,unlocked_step=3,portrait=None,matching=None,risk=None)
        self.store.save_state(pid,actor,row['revision'],state)
        self.assertEqual(self.cmd(self.a,pid,'continue_risk').status_code,400)
        row=self.store.get(pid,actor)
        self.assertEqual(self.a.post(f'/api/profiles/{pid}/action',json={'action':'continue_risk','revision':row['revision'],'camera_test_skip':True}).status_code,422)
        state['camera_test_skip']=True
        self.store.save_state(pid,actor,row['revision'],state)
        self.assertEqual(self.cmd(self.a,pid,'continue_risk').json()['draft']['step'],4)
        result=self.cmd(self.a,pid,'risk',answers=['Không']*7)
        self.assertEqual(result.status_code,200,result.text)
        self.assertTrue(result.json()['draft']['analysis']['camera_skipped_for_test'])
        self.assertIsNone(result.json()['draft']['analysis']['checks']['face_matched'])
        self.assertEqual(self.cmd(self.a,pid,'submit',agreed=True).status_code,400)
        revision=self.store.get(pid,actor)['revision']
        with patch('workflow.inspect_portrait',side_effect=RuntimeError('test')):
            result=self.a.post(f'/api/profiles/{pid}/images/portrait',data={'revision':revision},files={'selfie':('selfie.png',self.image('black'),'image/png')})
        self.assertFalse(result.json()['draft']['camera_test_skip'])

    def submitted(self):
        pid=self.complete()
        r=self.cmd(self.a,pid,'submit',agreed=True)
        self.assertEqual(r.status_code,200,r.text)
        self.assertEqual(r.json()['status'],'submitted')
        return pid

    def test_auth_csrf_and_registration_cannot_create_staff(self):
        guest=TestClient(self.app);self.addCleanup(guest.close)
        self.assertEqual(guest.get('/api/profiles').status_code,401)
        self.assertEqual(guest.post('/api/register',json={'username':'evil','password':PASSWORD,'name':'Test','role':'staff'}).status_code,422)
        self.assertEqual(guest.post('/api/register',json={'username':'valid','password':PASSWORD,'name':'Test'}).status_code,200)
        self.assertEqual(self.a.post('/api/profiles',headers={'X-CSRF-Token':'wrong'}).status_code,403)
        self.assertEqual(self.a.post('/api/profiles',headers={'Origin':'https://other.example'}).status_code,403)
        self.assertEqual(guest.post('/api/login',json={'username':'valid','password':'wrong'}).status_code,401)
        self.assertEqual(self.a.post('/api/logout').status_code,200)
        self.assertEqual(self.a.get('/api/me').status_code,401)

    def test_vnpay_sandbox_signature_amount_and_duplicate_callback(self):
        import hashlib
        import hmac
        import vnpay
        from urllib.parse import parse_qs, urlencode, urlparse
        config={
            'tmn_code':'TEST1234','hash_secret':'sandbox-secret',
            'payment_url':'https://sandbox.vnpayment.vn/paymentv2/vpcpay.html',
            'public_base_url':'https://demo.example','ipn_url':'',
        }
        url=vnpay.build_payment_url('CVTEST0001',10000,'127.0.0.1','https://demo.example',config)
        parsed=parse_qs(urlparse(url).query)
        params={key:values[0] for key,values in parsed.items()}
        self.assertEqual(params['vnp_Amount'],'1000000')
        self.assertTrue(vnpay.verify_callback(params,config['hash_secret']))
        self.assertEqual(vnpay.encode_value('Thanh toan dich vu'),'Thanh+toan+dich+vu')
        expected_data=urlencode(sorted(
            (key,value) for key,value in params.items()
            if key not in ('vnp_SecureHash','vnp_SecureHashType')
        ))
        expected_hash=hmac.new(
            config['hash_secret'].encode(),expected_data.encode(),hashlib.sha512).hexdigest()
        self.assertEqual(params['vnp_SecureHash'],expected_hash)
        params['vnp_Amount']='2000000'
        self.assertFalse(vnpay.verify_callback(params,config['hash_secret']))

        pid=self.approved_for_payment()
        actor=self.actor(self.a)
        revision=self.store.get(pid,actor)['revision']
        first=self.store.create_payment(pid,actor,revision,True)
        second=self.store.create_payment(pid,actor,revision,True)
        self.assertEqual(first['txn_ref'],second['txn_ref'])
        self.assertTrue(self.store.update_payment(pid,first['txn_ref'],'success','TX123','NCB','00','20261203223500'))
        self.assertFalse(self.store.update_payment(pid,first['txn_ref'],'success','TX123','NCB','00','20261203223500'))
        with self.store.connection() as c:
            count=c.execute("SELECT COUNT(*) FROM events WHERE profile_id=? AND kind='payment_success'",(pid,)).fetchone()[0]
        self.assertEqual(count,1)

    def approved_for_payment(self):
        pid=self.complete()
        self.assertEqual(self.cmd(self.a,pid,'submit',agreed=True).status_code,200)
        self.assertEqual(self.cmd(self.staff,pid,'receive').status_code,200)
        self.assertEqual(self.cmd(self.staff,pid,'approve',note='Đã xem xét hồ sơ').status_code,200)
        self.assertEqual(self.a.get('/api/profiles/'+pid).json()['status'],'approved')
        return pid

    def test_successful_payment_completes_once_and_failed_payment_keeps_approved(self):
        pid=self.approved_for_payment()
        actor=self.actor(self.a)
        revision=self.store.get(pid,actor)['revision']
        failed=self.store.create_payment(pid,actor,revision,True)
        self.assertTrue(self.store.update_payment(pid,failed['txn_ref'],'failed',response_code='24'))
        self.assertEqual(self.store.get(pid,actor)['status'],'approved')

        revision=self.store.get(pid,actor)['revision']
        paid=self.store.create_payment(pid,actor,revision,True)
        self.assertTrue(self.store.update_payment(pid,paid['txn_ref'],'success','TX123','NCB','00','20261204010000'))
        self.assertFalse(self.store.update_payment(pid,paid['txn_ref'],'success','TX123','NCB','00','20261204010000'))
        self.assertEqual(self.store.get(pid,actor)['status'],'completed')
        with self.store.connection() as c:
            submitted_events=c.execute(
                "SELECT COUNT(*) FROM events WHERE profile_id=? AND kind='submitted'",(pid,)).fetchone()[0]
            versions=c.execute(
                "SELECT COUNT(*) FROM versions WHERE profile_id=?",(pid,)).fetchone()[0]
        self.assertEqual(submitted_events,1)
        self.assertEqual(versions,1)

    def test_expired_payment_keeps_approved_and_retry_uses_new_transaction(self):
        pid=self.approved_for_payment()
        actor=self.actor(self.a)
        revision=self.store.get(pid,actor)['revision']
        first=self.store.create_payment(pid,actor,revision,True)
        with self.store.connection() as c:
            c.execute('UPDATE payments SET expires_at=? WHERE txn_ref=?',
                      (time.time()-1,first['txn_ref']))

        detail=self.store.detail(pid,actor)
        self.assertEqual(detail['status'],'approved')
        self.assertEqual(detail['payment']['status'],'expired')
        with self.assertRaises(CaseError):
            self.store.submit(pid,actor,revision,True)

        retry=self.store.create_payment(pid,actor,revision,True)
        self.assertNotEqual(retry['txn_ref'],first['txn_ref'])
        self.assertEqual(retry['status'],'pending')
        self.assertGreater(retry['expires_at'],time.time())

    def test_payment_requires_approval_and_owner(self):
        pid=self.complete()
        actor=self.actor(self.a)
        revision=self.store.get(pid,actor)['revision']
        self.assertEqual(self.a.post(f'/api/profiles/{pid}/payment/demo',json={'revision':revision,'agreed':True}).status_code,403)
        self.assertEqual(self.cmd(self.a,pid,'submit',agreed=True).status_code,200)
        self.assertEqual(self.cmd(self.staff,pid,'receive').status_code,200)
        self.assertEqual(self.cmd(self.staff,pid,'reject',note='Không đủ điều kiện').status_code,200)
        revision=self.store.get(pid,actor)['revision']
        self.assertEqual(self.a.post(f'/api/profiles/{pid}/payment/demo',json={'revision':revision,'agreed':True}).status_code,403)

    def test_demo_payment_retry_and_complete(self):
        pid=self.approved_for_payment()
        actor=self.actor(self.a)
        revision=self.store.get(pid,actor)['revision']
        endpoint=f'/api/profiles/{pid}/payment/demo'
        body={'revision':revision,'agreed':True}
        self.assertEqual(self.staff.post(endpoint,json=body).status_code,403)
        self.assertEqual(self.b.post(endpoint,json=body).status_code,404)
        created=self.a.post(endpoint,json=body)
        self.assertEqual(created.status_code,200,created.text)
        txn=created.json()['payment']['txn_ref']
        self.assertEqual(created.json()['payment']['provider'],'demo')
        outcome={'txn_ref':txn,'outcome':'failed'}
        self.assertEqual(self.b.post(endpoint+'/result',json=outcome).status_code,404)
        self.assertEqual(self.a.post(endpoint+'/result',json=outcome).json()['status'],'approved')
        retry=self.a.post(endpoint,json=body).json()
        self.assertNotEqual(retry['payment']['txn_ref'],txn)
        outcome={'txn_ref':retry['payment']['txn_ref'],'outcome':'success'}
        self.assertEqual(self.a.post(endpoint+'/result',json=outcome).status_code,409)
        from sandbox_checkout import create_checkout_app
        from urllib.parse import urlparse
        mobile=TestClient(create_checkout_app(self.store));self.addCleanup(mobile.close)
        path=urlparse(self.a.get(endpoint+'/open',follow_redirects=False).headers['location']).path
        form=mobile.get(path)
        self.assertIn('Xác nhận thanh toán',form.text)
        self.assertEqual(self.store.get(pid,actor)['status'],'approved')
        completed=mobile.post(path)
        self.assertIn('Thanh toán thành công',completed.text)
        self.assertIn('Quay lại ChủVí',completed.text)
        self.assertIn(f'href="http://127.0.0.1:7861/#/ho-so/{pid}"',completed.text)
        self.assertEqual(self.store.get(pid,actor)['status'],'completed')
        self.assertIn('Thanh toán thành công',mobile.post(path).text)
        phone=mobile.get(path,headers={
            'user-agent':'Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 Mobile/15E148'
        })
        self.assertIn('quay lại ChủVí trên máy tính',phone.text)
        self.assertNotIn(f'href="http://127.0.0.1:7861/#/ho-so/{pid}"',phone.text)
        self.assertEqual(self.staff.get('/api/profiles/'+pid).json()['status'],'completed')

    def test_demo_expired_result_returns_latest_status_and_retry(self):
        pid=self.approved_for_payment()
        rev=self.store.get(pid,self.actor(self.a))['revision']
        endpoint=f'/api/profiles/{pid}/payment/demo'
        body={'revision':rev,'agreed':True}
        started=self.a.post(endpoint,json=body).json()['payment']
        from urllib.parse import urlparse
        from sandbox_checkout import create_checkout_app
        mobile=TestClient(create_checkout_app(self.store));self.addCleanup(mobile.close)
        path=urlparse(self.a.get(endpoint+'/open',follow_redirects=False).headers['location']).path
        with self.store.connection() as c:
            c.execute('UPDATE payments SET expires_at=? WHERE txn_ref=?',(time.time()-1,started['txn_ref']))
        result=mobile.post(path)
        self.assertIn('hết hạn',result.text)
        self.assertEqual(self.store.get(pid,self.actor(self.a))['status'],'approved')
        self.assertEqual(self.a.get('/api/profiles/'+pid).json()['payment']['status'],'expired')
        latest=self.a.post(endpoint,json=body).json()['payment']
        self.assertNotEqual(latest['txn_ref'],started['txn_ref'])
        path=urlparse(self.a.get(endpoint+'/open',follow_redirects=False).headers['location']).path
        self.assertIn('Thanh toán thành công',mobile.post(path).text)
        self.assertEqual(self.store.get(pid,self.actor(self.a))['status'],'completed')

    def test_demo_qr_is_non_transfer_and_owner_only(self):
        import cv2
        import numpy as np
        pid=self.approved_for_payment()
        endpoint=f'/api/profiles/{pid}/payment/demo/qr'
        self.assertEqual(self.b.get(endpoint).status_code,404)
        self.assertEqual(self.staff.get(endpoint).status_code,403)
        self.assertEqual(self.a.get(endpoint).status_code,409)
        revision=self.store.get(pid,self.actor(self.a))['revision']
        self.a.post(f'/api/profiles/{pid}/payment/demo',json={'revision':revision,'agreed':True})
        qr=self.a.get(endpoint)
        self.assertEqual(qr.status_code,200)
        self.assertEqual(qr.headers['content-type'],'image/png')
        self.assertEqual(qr.headers['cache-control'],'no-store')
        pixels=cv2.imdecode(np.frombuffer(qr.content,dtype=np.uint8),cv2.IMREAD_GRAYSCALE)
        payload,_,_=cv2.QRCodeDetector().detectAndDecode(pixels)
        self.assertTrue(payload.startswith('http://testserver/checkout/'))
        self.assertEqual(payload,self.a.get(f'/api/profiles/{pid}/payment/demo/open',follow_redirects=False).headers['location'])
        self.assertIn('ChủVí Bank',self.b.get(payload).text)
        self.assertEqual(self.store.get(pid,self.actor(self.a))['status'],'approved')

    def test_pending_payment_is_removed_with_profile(self):
        pid=self.approved_for_payment()
        actor=self.actor(self.a)
        revision=self.store.get(pid,actor)['revision']
        payment=self.store.create_payment(pid,actor,revision,True)
        self.store.delete_profiles(actor,[{'id':pid,'revision':revision}])
        self.assertIsNone(self.store.payment_by_txn_ref(payment['txn_ref']))

    def test_vnpay_callback_completes_approved_and_ipn_retry_is_idempotent(self):
        import hashlib
        import hmac
        import vnpay
        config=self.app.state.payment_config
        config.update({
            'enabled':True,'tmn_code':'TEST1234','hash_secret':'sandbox-secret',
            'payment_url':'https://sandbox.vnpayment.vn/paymentv2/vpcpay.html',
            'public_base_url':'http://testserver','ipn_url':'',
        })
        pid=self.approved_for_payment()
        revision=self.store.get(pid,self.actor(self.a))['revision']
        created=self.a.post(f'/api/profiles/{pid}/payment/vnpay',
                            json={'revision':revision,'agreed':True})
        self.assertEqual(created.status_code,200,created.text)
        from urllib.parse import parse_qs, urlparse
        params={key:values[0] for key,values in parse_qs(
            urlparse(created.json()['redirect_url']).query).items()}
        params.update({
            'vnp_ResponseCode':'00','vnp_TransactionStatus':'00',
            'vnp_TransactionNo':'TX123','vnp_BankCode':'NCB',
            'vnp_PayDate':'20261204010000',
        })
        hash_data='&'.join(
            f'{key}={vnpay.encode_value(value)}'
            for key,value in sorted(params.items())
            if key not in ('vnp_SecureHash','vnp_SecureHashType')
        )
        params['vnp_SecureHash']=hmac.new(
            b'sandbox-secret',hash_data.encode(),hashlib.sha512).hexdigest()

        returned=self.a.get('/api/payments/vnpay/return',params=params,follow_redirects=False)
        self.assertEqual(returned.status_code,307)
        self.assertEqual(self.store.get(pid,self.actor(self.a))['status'],'completed')
        retried=self.a.get('/api/payments/vnpay/ipn',params=params)
        self.assertEqual(retried.json()['RspCode'],'00')
        with self.store.connection() as c:
            submitted=c.execute(
                "SELECT COUNT(*) FROM events WHERE profile_id=? AND kind='submitted'",(pid,)).fetchone()[0]
            paid=c.execute(
                "SELECT COUNT(*) FROM events WHERE profile_id=? AND kind='payment_success'",(pid,)).fetchone()[0]
        self.assertEqual(submitted,1)
        self.assertEqual(paid,1)

    def test_login_throttled(self):
        c=TestClient(self.app);self.addCleanup(c.close)
        for _ in range(10):
            self.assertEqual(c.post('/api/login',json={'username':'missing','password':'wrong'}).status_code,401)
        self.assertEqual(c.post('/api/login',json={'username':'missing','password':'wrong'}).status_code,429)

    def test_login_remember_and_ui_controls(self):
        c=TestClient(self.app);self.addCleanup(c.close)
        short=c.post('/api/login',json={'username':'customer_a','password':PASSWORD,'remember':False})
        self.assertEqual(short.status_code,200)
        self.assertNotIn('max-age=',short.headers.get('set-cookie','').lower())
        long=c.post('/api/login',json={'username':'customer_a','password':PASSWORD,'remember':True})
        self.assertEqual(long.status_code,200)
        self.assertIn('max-age=1209600',long.headers.get('set-cookie','').lower())
        home=c.get('/').text
        self.assertIn('id="confirm-dialog"',home)
        self.assertIn('id="remember-login"',home)
        self.assertIn('class="toggle-password"',home)
        for asset in ('/static/portal.js','/static/portal_staff.js'):
            js=c.get(asset).text
            self.assertNotIn('confirm(',js)
            self.assertNotIn('alert(',js)

    def test_customer_isolation_and_staff_cannot_edit(self):
        pid=self.new()
        self.assertEqual(self.b.get('/api/profiles/'+pid).status_code,404)
        self.assertEqual(self.b.get('/api/profiles').json()['profiles'],[])
        self.assertEqual(self.cmd(self.b,pid,'withdraw').status_code,404)
        self.assertEqual(self.staff.get('/api/profiles/'+pid).status_code,404)
        self.assertEqual(self.staff.post('/api/profiles').status_code,403)
        self.assertEqual(self.cmd(self.a,pid,'close',note='bypass').status_code,403)

    def test_incomplete_cannot_submit_or_skip(self):
        pid=self.new()
        self.assertEqual(self.cmd(self.a,pid,'submit',agreed=True).status_code,400)
        self.assertEqual(self.cmd(self.a,pid,'back',step=5).status_code,400)
        self.assertEqual(self.cmd(self.a,pid,'review',agreed=True).status_code,400)

    def test_new_ocr_requires_confirmation_before_portrait(self):
        pid=self.complete()
        row=self.a.get('/api/profiles/'+pid).json()
        with patch('workflow.inspect_document',side_effect=[OCR,BACK]):
            response=self.a.post(f'/api/profiles/{pid}/images/documents',
                data={'revision':row['revision']},files={
                    'front':('front.png',self.image('yellow'),'image/png'),
                    'back':('back.png',self.image('blue'),'image/png')})
        self.assertEqual(response.status_code,200,response.text)
        draft=response.json()['draft']
        self.assertEqual(draft['document_status'],'complete')
        self.assertFalse(draft['analysis']['checks']['information_reviewed'])
        self.assertIsNone(draft['matching'])
        self.assertIsNone(draft['risk'])
        self.assertEqual(self.cmd(self.a,pid,'review',agreed=False).status_code,400)
        with patch('workflow.inspect_portrait') as portrait:
            blocked=self.a.post(f'/api/profiles/{pid}/images/portrait',
                data={'revision':response.json()['revision']},
                files={'selfie':('selfie.png',self.image('black'),'image/png')})
            self.assertEqual(blocked.status_code,400)
            portrait.assert_not_called()
        self.assertEqual(self.cmd(self.a,pid,'risk',answers=['Không']*7).status_code,400)
        self.assertEqual(self.cmd(self.a,pid,'submit',agreed=True).status_code,400)
        confirmed=self.cmd(self.a,pid,'review',agreed=True)
        self.assertEqual(confirmed.status_code,200)
        self.assertEqual(confirmed.json()['draft']['step'],3)
        self.assertTrue(confirmed.json()['draft']['analysis']['checks']['information_reviewed'])

    def test_full_review_loop_versions_notifications_no_email(self):
        with patch('profile_mail._send') as smtp:
            pid=self.complete()
            self.assertEqual(self.cmd(self.a,pid,'submit').status_code,400)
            self.assertEqual(self.cmd(self.a,pid,'submit',agreed=True).status_code,200)
            self.assertEqual(self.cmd(self.a,pid,'submit',agreed=True).json()['version'],1)
            self.assertEqual(self.cmd(self.staff,pid,'receive').status_code,200)
            self.assertEqual(self.staff2.get('/api/profiles/'+pid).status_code,404)
            self.assertEqual(self.cmd(self.staff,pid,'risk',answers=['Không']*7).status_code,403)
            self.assertEqual(self.cmd(self.staff,pid,'request_info',note='Kiểm tra lại hoàn cảnh mở tài khoản.').status_code,200)
            self.assertEqual(self.cmd(self.a,pid,'back',step=4).status_code,200)
            self.assertEqual(self.cmd(self.a,pid,'risk',answers=['Không']*5+['Có','Không']).status_code,200)
            self.assertEqual(self.cmd(self.a,pid,'submit',agreed=True).json()['version'],2)
            self.assertEqual(self.cmd(self.staff,pid,'receive').status_code,200)
            self.assertEqual(self.cmd(self.staff,pid,'close',note='Đã xem xét, đề nghị liên hệ kênh chính thức để kiểm tra thêm.').status_code,200)
            final=self.a.get('/api/profiles/'+pid).json()
            self.assertEqual(final['status'],'closed')
            self.assertIn('kênh chính thức',final['result'])
            self.assertEqual(self.cmd(self.a,pid,'consent',agreed=True).status_code,403)
            with self.store.connection() as c:
                versions=c.execute('SELECT snapshot FROM versions WHERE profile_id=? ORDER BY version',(pid,)).fetchall()
            self.assertEqual(json.loads(versions[0]['snapshot'])['analysis']['rules']['level'],'Thấp')
            self.assertEqual(json.loads(versions[1]['snapshot'])['analysis']['rules']['level'],'Cao')
            n=self.a.get('/api/notifications').json()[-1]['id']
            self.assertEqual(self.b.post('/api/notifications/'+n+'/read').status_code,404)
            self.assertEqual(self.a.post('/api/notifications/'+n+'/read').status_code,200)
            smtp.assert_not_called()

    def test_stale_revision_and_withdraw(self):
        pid=self.new();self.cmd(self.a,pid,'consent',agreed=True)
        r=self.a.post('/api/profiles/'+pid+'/action',json={'action':'withdraw','revision':0})
        self.assertEqual(r.status_code,409)
        self.assertEqual(self.cmd(self.a,pid,'withdraw').json()['status'],'withdrawn')
        self.assertEqual(self.cmd(self.a,pid,'consent',agreed=True).status_code,403)

    def test_concurrent_staff_claim_only_one_wins(self):
        pid=self.submitted();row=self.store.get(pid,self.actor(self.a))
        actors=[self.actor(self.staff),self.actor(self.staff2)]
        def receive(actor):
            try:self.store.transition(pid,actor,row['revision'],'receive');return True
            except CaseError:return False
        with ThreadPoolExecutor(max_workers=2) as executor:
            result=list(executor.map(receive,actors))
        self.assertEqual(sum(result),1)

    def test_restart_retains_draft_and_password_is_hashed(self):
        pid=self.new();self.cmd(self.a,pid,'consent',agreed=True)
        restarted=CaseStore(Path(self.tmp.name)/'chuvi.sqlite3')
        token=restarted.login('customer_a',PASSWORD)
        actor=restarted.authenticate(token)
        self.assertEqual(json.loads(restarted.get(pid,actor)['state_json'])['step'],1)
        with restarted.connection() as c:
            hashes=[r['password_hash'] for r in c.execute('SELECT password_hash FROM users')]
        self.assertTrue(all(PASSWORD not in p for p in hashes))
        self.assertEqual(len(set(hashes)),4)

    def test_files_and_raw_database_not_public(self):
        for path in ['/private_data/chuvi.sqlite3','/file=private_data/chuvi.sqlite3','/static/../case_store.py','/docs']:
            self.assertEqual(self.a.get(path).status_code,404)
        pid=self.new();self.cmd(self.a,pid,'consent',agreed=True)
        r=self.a.post(f'/api/profiles/{pid}/images/documents',data={'revision':1},files={'front':('bad.png',b'not image','image/png')})
        self.assertEqual(r.status_code,400)
        r=self.b.post(f'/api/profiles/{pid}/images/documents',data={'revision':1},files={'front':('bad.png',b'not image','image/png')})
        self.assertEqual(r.status_code,404)

    def test_http_headers_and_static_shell(self):
        r=self.a.get('/')
        self.assertEqual(r.status_code,200)
        self.assertIn('ChủVí',r.text)
        self.assertEqual(r.headers['x-frame-options'],'DENY')
        self.assertEqual(self.a.get('/static/portal.js').status_code,200)

    def test_context_catalog_and_reject_invalid_or_legacy_payloads(self):
        import risk_rules
        catalog=self.a.get('/api/questionnaire').json()
        self.assertEqual(catalog['version'],risk_rules.VERSION)
        self.assertEqual([q['id'] for q in catalog['questions']],['H1.1','H1.2','H2.1','H2.2','H3.1','H3.2','H3.3'])
        pid=self.complete()
        before=self.a.get('/api/profiles/'+pid).json()
        for payload in [dict(answers=['Không']*5),dict(answers=['Không']*6+['']),
                        dict(answers=['Không']*7,questionnaire_version='old'),
                        dict(answers=['Không']*7,essays={'T1':'x'*501}),
                        dict(answers=['Không']*7,essays={'T4':'not active'})]:
            self.assertEqual(self.cmd(self.a,pid,'risk',**payload).status_code,400)
        self.assertEqual(self.a.get('/api/profiles/'+pid).json()['revision'],before['revision'])

    def test_context_submission_snapshot_privacy_ack_and_resubmit(self):
        import risk_rules
        pid=self.complete()
        answers=['Có','Không','Không','Có','Không','Có','Không']
        essays={'T2':'<script>alert(1)</script>', 'T3':'Người quen nhờ mở hộ', 'T4':'Yêu cầu giao SIM'}
        response=self.cmd(self.a,pid,'risk',answers=answers,essays=essays)
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(response.json()['draft']['risk']['score'],8)
        self.assertNotIn('Người quen nhờ mở hộ',json.dumps(response.json()['draft']['analysis'],ensure_ascii=False))
        self.assertEqual(self.cmd(self.a,pid,'submit',agreed=False).status_code,400)
        submitted=self.cmd(self.a,pid,'submit',agreed=True).json()
        snapshot=submitted['snapshot']
        self.assertEqual(snapshot['assessment']['essays'],essays)
        self.assertEqual(snapshot['acknowledgement']['text'],risk_rules.ACKNOWLEDGEMENTS['Cao'])
        self.assertEqual(snapshot['acknowledgement']['actor_id'],self.actor(self.a)['id'])
        self.assertGreater(snapshot['acknowledgement']['at'],0)
        restarted=CaseStore(self.store.path)
        self.assertEqual(restarted.detail(pid,self.actor(self.a))['snapshot'],snapshot)
        self.assertEqual(self.staff.get('/api/profiles/'+pid).status_code,404)
        queue=self.staff.get('/api/profiles').json()['profiles']
        self.assertEqual(queue[0]['risk_level'],'Cao')
        self.assertNotIn('SIM',json.dumps(queue))
        claimed=self.cmd(self.staff,pid,'receive').json()
        self.assertEqual(claimed['snapshot'],snapshot)
        self.assertEqual(self.staff2.get('/api/profiles/'+pid).status_code,404)
        self.cmd(self.staff,pid,'request_info',note='Làm rõ mục đích.')
        old_revision=self.a.get('/api/profiles/'+pid).json()['revision']
        self.cmd(self.a,pid,'risk',answers=['Không']*7,essays={'T1':'Chi tiêu cá nhân'})
        stale=self.a.post('/api/profiles/'+pid+'/action',json={'action':'submit','revision':old_revision,'agreed':True})
        self.assertEqual(stale.status_code,409)
        self.assertEqual(self.cmd(self.a,pid,'submit').status_code,400)
        new=self.cmd(self.a,pid,'submit',agreed=True).json()
        self.assertEqual(new['version'],2)
        self.assertEqual(new['snapshot']['assessment']['essays'],{'T1':'Chi tiêu cá nhân'})
        self.assertEqual(new['snapshot']['acknowledgement']['level'],'Thấp')
        with self.store.connection() as c:
            first=c.execute('SELECT snapshot FROM versions WHERE profile_id=? AND version=1',(pid,)).fetchone()
        self.assertEqual(json.loads(first['snapshot']),snapshot)
        self.cmd(self.staff,pid,'receive')
        self.assertEqual(self.cmd(self.staff,pid,'close',note='Đã tư vấn.').json()['status'],'closed')

    def test_legacy_draft_requires_new_answers_but_old_snapshot_stays_readable(self):
        from core import evaluate_rules
        from workflow import public_report
        pid=self.complete()
        with self.store.connection() as c:
            row=c.execute('SELECT state_json FROM profiles WHERE id=?',(pid,)).fetchone()
            state=json.loads(row['state_json']);state.pop('risk_assessment')
            state['ui_answers']=['Không']*5;state['risk']=evaluate_rules(*state['ui_answers'])
            c.execute('UPDATE profiles SET state_json=? WHERE id=?',(json.dumps(state),pid))
        self.assertTrue(self.a.get('/api/profiles/'+pid).json()['draft']['questionnaire_outdated'])
        self.assertEqual(self.cmd(self.a,pid,'submit',agreed=True).status_code,400)
        old_snapshot={'identity':{'name':'Mẫu cũ','date_of_birth':'01/01/2000','masked_id':'••••6789'},
                      'answers':state['ui_answers'],'analysis':public_report(state)}
        # Simulate a submitted record created by the released five-question portal.
        with self.store.connection() as c:
            c.execute('INSERT INTO versions VALUES(?,?,?,?,?)',(pid,1,json.dumps(old_snapshot),'Cảnh báo cũ',1))
            c.execute("UPDATE profiles SET status='submitted',version=1 WHERE id=?",(pid,))
        received=self.cmd(self.staff,pid,'receive')
        self.assertEqual(received.status_code,200,received.text)
        self.assertEqual(received.json()['snapshot'],old_snapshot)
        self.assertIsNone(received.json()['acknowledgement'])
        self.assertEqual(self.cmd(self.staff,pid,'request_info',note='Bổ sung câu hỏi mới.').status_code,200)
        self.cmd(self.a,pid,'risk',answers=['Không']*7)
        resubmitted=self.cmd(self.a,pid,'submit',agreed=True)
        self.assertEqual(resubmitted.status_code,200,resubmitted.text)
        self.assertEqual(resubmitted.json()['version'],2)
        with self.store.connection() as c:
            preserved=c.execute('SELECT snapshot FROM versions WHERE profile_id=? AND version=1',(pid,)).fetchone()
        self.assertEqual(json.loads(preserved['snapshot']),old_snapshot)

    def test_high_risk_withdraw_requires_and_records_acknowledgement(self):
        pid=self.complete()
        self.cmd(self.a,pid,'risk',answers=['Không']*5+['Có','Không'],essays={'T4':'Có người yêu cầu OTP'})
        self.assertEqual(self.cmd(self.a,pid,'withdraw').status_code,400)
        result=self.cmd(self.a,pid,'withdraw',agreed=True).json()
        self.assertEqual(result['status'],'withdrawn')
        self.assertEqual(result['acknowledgement']['action'],'withdraw')
        self.assertEqual(result['acknowledgement']['level'],'Cao')

    def test_staff_queue_sorts_newest_first_regardless_of_risk(self):
        high=self.complete()
        self.cmd(self.a,high,'risk',answers=['Không']*3+['Có']+['Không']*3)
        self.cmd(self.a,high,'submit',agreed=True)
        low=self.submitted()
        queue=self.staff.get('/api/profiles').json()['profiles']
        self.assertEqual([r['id'] for r in queue],[low,high])

    def test_new_profile_visible_only_after_explicit_save_or_submit(self):
        pid=self.new()
        self.cmd(self.a,pid,'consent',agreed=True)
        self.assertEqual(self.a.get('/api/profiles').json()['profiles'],[])
        self.assertEqual(self.cmd(self.a,pid,'save_draft').status_code,200)
        restarted=CaseStore(self.store.path)
        self.assertEqual([r['id'] for r in restarted.list_profiles(self.actor(self.a))],[pid])
        submitted=self.submitted()
        self.assertIn(submitted,[r['id'] for r in self.a.get('/api/profiles').json()['profiles']])

    def test_existing_database_drafts_remain_visible_after_migration(self):
        pid=self.new()
        with self.store.connection() as c:
            c.execute('ALTER TABLE profiles DROP COLUMN draft_saved')
        upgraded=CaseStore(self.store.path)
        self.assertEqual([r['id'] for r in upgraded.list_profiles(self.actor(self.a))],[pid])

    def test_discard_draft_checks_ownership_revision_and_removes_assets(self):
        pid=self.complete()
        self.cmd(self.a,pid,'save_draft')
        with self.store.connection() as c:
            files=[Path(self.tmp.name)/'uploads'/r['filename'] for r in c.execute('SELECT filename FROM assets WHERE profile_id=?',(pid,))]
        self.assertTrue(files and all(p.exists() for p in files))
        self.assertEqual(self.cmd(self.b,pid,'discard_draft').status_code,404)
        self.assertEqual(self.cmd(self.staff,pid,'discard_draft').status_code,404)
        stale=self.a.post(f'/api/profiles/{pid}/action',json={'action':'discard_draft','revision':0})
        self.assertEqual(stale.status_code,409)
        self.assertEqual(self.cmd(self.a,pid,'discard_draft').status_code,200)
        self.assertTrue(all(not p.exists() for p in files))
        self.assertEqual(self.a.get('/api/profiles/'+pid).status_code,404)
        self.assertEqual(self.a.get('/api/profiles').json()['profiles'],[])
        with self.store.connection() as c:
            for table in ('events','assets','notifications'):
                self.assertEqual(c.execute(f'SELECT COUNT(*) FROM {table} WHERE profile_id=?',(pid,)).fetchone()[0],0)

    def test_draft_delete_cannot_remove_submitted_history(self):
        pid=self.submitted()
        self.assertEqual(self.cmd(self.a,pid,'discard_draft').status_code,403)
        self.cmd(self.staff,pid,'receive')
        self.cmd(self.staff,pid,'request_info',note='Bổ sung.')
        self.assertEqual(self.cmd(self.a,pid,'discard_draft').status_code,409)
        self.assertEqual(self.cmd(self.a,pid,'save_draft').status_code,409)
        self.assertIsNotNone(self.a.get('/api/profiles/'+pid).json()['snapshot'])

    def test_save_partial_questionnaire_does_not_approve_old_risk(self):
        pid=self.complete()
        self.cmd(self.a,pid,'back',step=4)
        answers=['Có']+['']*6
        result=self.cmd(self.a,pid,'save_draft',answers=answers,essays={'T2':'Đang tìm việc'})
        self.assertEqual(result.status_code,200,result.text)
        self.assertEqual(result.json()['draft']['pending_assessment']['answers'],answers)
        self.assertIsNone(result.json()['draft']['risk'])
        self.assertEqual(self.cmd(self.a,pid,'submit',agreed=True).status_code,400)
        self.assertEqual(self.cmd(self.a,pid,'back',step=5).status_code,400)
        self.assertEqual(self.cmd(self.a,pid,'save_draft',answers=['invalid']*7).status_code,400)
        finished=self.cmd(self.a,pid,'risk',answers=['Không']*7)
        self.assertIsNone(finished.json()['draft']['pending_assessment'])
        self.assertEqual(self.cmd(self.a,pid,'submit',agreed=True).status_code,200)

    def bulk_delete(self,client,pids):
        selection=[{'id':pid,'revision':self.a.get('/api/profiles/'+pid).json()['revision']} for pid in pids]
        return client.post('/api/profiles/delete',json={'profiles':selection})

    def test_bulk_delete_all_states_removes_history_assets_and_staff_queue(self):
        draft=self.complete();self.cmd(self.a,draft,'save_draft')
        submitted=self.submitted()
        review=self.submitted();self.cmd(self.staff,review,'receive')
        needs=self.submitted();self.cmd(self.staff,needs,'receive');self.cmd(self.staff,needs,'request_info',note='Bổ sung.')
        closed=self.submitted();self.cmd(self.staff,closed,'receive');self.cmd(self.staff,closed,'close',note='Đã xem xét.')
        withdrawn=self.submitted();self.cmd(self.a,withdrawn,'withdraw',agreed=True)
        ids=[draft,submitted,review,needs,closed,withdrawn]
        with self.store.connection() as c:
            assets=[Path(self.tmp.name)/'uploads'/r['filename'] for r in c.execute('SELECT filename FROM assets')]
        other=self.b.post('/api/profiles').json()['id'];self.cmd(self.b,other,'save_draft')
        result=self.bulk_delete(self.a,ids)
        self.assertEqual(result.status_code,200,result.text)
        self.assertEqual(result.json()['deleted'],ids)
        self.assertTrue(assets and all(not f.exists() for f in assets))
        self.assertEqual(self.a.get('/api/profiles').json()['profiles'],[])
        self.assertEqual(self.staff.get('/api/profiles').json()['profiles'],[])
        self.assertEqual(self.b.get('/api/profiles').json()['profiles'][0]['id'],other)
        for pid in ids:self.assertEqual(self.a.get('/api/profiles/'+pid).status_code,404)
        with self.store.connection() as c:
            for table in ('versions','assets','notifications'):
                self.assertEqual(c.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0],0)
            self.assertEqual(c.execute('SELECT COUNT(*) FROM events WHERE profile_id!=?',(other,)).fetchone()[0],0)

    def test_bulk_delete_rejects_mixed_ownership_and_staff_atomically(self):
        own=self.new();foreign=self.b.post('/api/profiles').json()['id']
        selection=[{'id':own,'revision':0},{'id':foreign,'revision':0}]
        response=self.a.post('/api/profiles/delete',json={'profiles':selection})
        self.assertEqual(response.status_code,404)
        self.assertEqual(self.a.get('/api/profiles/'+own).status_code,200)
        self.assertEqual(self.b.get('/api/profiles/'+foreign).status_code,200)
        self.assertEqual(self.bulk_delete(self.staff,[own]).status_code,403)

    def test_bulk_delete_stale_revision_and_invalid_selection_leave_everything(self):
        first=self.new();second=self.new()
        self.cmd(self.a,second,'consent',agreed=True)
        stale=[{'id':first,'revision':0},{'id':second,'revision':0}]
        self.assertEqual(self.a.post('/api/profiles/delete',json={'profiles':stale}).status_code,409)
        for pid in (first,second):self.assertEqual(self.a.get('/api/profiles/'+pid).status_code,200)
        one={'id':first,'revision':0}
        self.assertEqual(self.a.post('/api/profiles/delete',json={'profiles':[one,one]}).status_code,400)
        self.assertEqual(self.a.post('/api/profiles/delete',json={'profiles':[]}).status_code,422)
        self.assertEqual(self.a.post('/api/profiles/delete',json={'profiles':[one]*101}).status_code,422)
        self.assertEqual(self.a.post('/api/profiles/delete',json={'profiles':[one]},headers={'X-CSRF-Token':'wrong'}).status_code,403)
        self.assertEqual(self.a.get('/api/profiles/'+first).status_code,200)

if __name__=='__main__':unittest.main()
