import unittest
from bot import (Bot, ApiError, configure_profile, configure_conference, conference_text,
                 conference_tick, create_registration_link, redeem_registration_link,
                 register_chat, deliver_conference, msk, WELCOME, SCHEDULE)

class Fake:
    def __init__(self): self.calls=[]; self.topic=100; self.fail_copy=False
    def call(self, method, **kw):
        self.calls.append((method,kw))
        if method=='getChat':return {'id':kw['chat_id'],'type':'supergroup'}
        if method=='getChatMember':return {'status':'creator' if kw['user_id']==1 else 'administrator','can_manage_topics':True}
        if method=='createForumTopic':self.topic+=1;return {'message_thread_id':self.topic}
        if method=='copyMessage' and self.fail_copy:raise ApiError('test failure')
        return {'message_id':10}

def update(uid,text=None,group=False,topic=None,**extra):
    m={'message_id':42,'from':{'id':uid,'first_name':f'Test {uid}'},'chat':{'id':-100123 if group else uid,'type':'supergroup' if group else 'private','is_forum':group}}
    if text is not None:m['text']=text
    if topic is not None:m['message_thread_id']=topic
    m.update(extra)
    return {'message':m}

class Tests(unittest.TestCase):
    def setUp(self):
        self.api=Fake();self.bot=Bot(self.api,{'id':9,'username':'test_bot'},':memory:')
    def tearDown(self):self.bot.db.close()
    def setup_group(self):self.bot.handle(update(1,'/setup '+self.bot.pin,True))
    def join(self,uid):self.bot.handle(update(uid,'/start'));self.bot.handle(update(uid,'Первый вопрос'));return self.bot.user(uid)['topic']
    def test_setup_security(self):
        self.bot.handle(update(1,'/setup wrong',True));self.assertIsNone(self.bot.setting('group'))
        self.bot.handle(update(2,'/setup '+self.bot.pin,True));self.assertIsNone(self.bot.setting('group'))
        self.setup_group();self.assertEqual(self.bot.setting('group'),'-100123')
    def test_public_start_and_repeat(self):
        self.setup_group();self.bot.handle(update(2,'/start'));self.assertIsNotNone(self.bot.user(2));self.assertIsNone(self.bot.user(2)['topic'])
        self.assertIn('Оптики 2027', self.api.calls[-1][1]['text'])
        self.assertNotIn('тест', self.api.calls[-1][1]['text'].lower())
        self.bot.handle(update(2,'Вопрос'));topic=self.bot.user(2)['topic']
        self.bot.handle(update(2,'/start'));self.bot.handle(update(2,'Другой вопрос'));self.assertEqual(self.bot.user(2)['topic'],topic)
        self.assertEqual(sum(m=='createForumTopic' for m,k in self.api.calls),1)
    def test_legacy_link_and_private_notice(self):
        self.setup_group(); self.bot.handle(update(4,'/start old-link'));self.assertIsNotNone(self.bot.user(4))
        self.assertIn('После подтверждения регистрации ссылка Zoom и напоминания о конференции придут сюда.',self.api.calls[-1][1]['text'])
    def test_clean_welcome_and_unknown_command(self):
        self.setup_group();self.bot.handle(update(2,'/start'))
        text=self.api.calls[-1][1]['text']
        for removed in ('/', 'Можно прикрепить', 'закрытую группу', 'конфиденциальные данные', 'ОптиКонф'):
            self.assertNotIn(removed,text)
        self.assertIn('Оптики 2027',text)
        self.assertIn('напоминания о конференции',text)
        self.bot.handle(update(2,'/unknown'))
        self.assertNotIn('/', self.api.calls[-1][1]['text'])
    def test_profile_and_command_menu(self):
        configure_profile(self.api)
        names=[kw for method,kw in self.api.calls if method=='setMyName']
        self.assertEqual(names,[{'name':'Оптики 2027'},{'name':'Оптики 2027','language_code':'ru'}])
        cleared=[(kw['scope']['type'],kw.get('language_code','')) for method,kw in self.api.calls if method=='deleteMyCommands']
        self.assertEqual(set(cleared),{('default',''),('all_private_chats',''),('default','ru'),('all_private_chats','ru')})
    def test_no_group_and_no_start(self):
        self.bot.handle(update(4,'/start'));self.assertIsNone(self.bot.user(4))
        self.setup_group();self.bot.handle(update(4,'hello'));self.assertIsNone(self.bot.user(4))
    def test_note_and_public_link(self):
        self.setup_group();a=self.join(2);n=len(self.api.calls)
        self.bot.handle(update(1,'/note internal',True,a));self.assertEqual(self.api.calls[-1][1]['chat_id'],-100123)
        self.assertEqual(len(self.api.calls),n+1)
        self.bot.handle(update(1,'/link',True));self.assertIn('https://t.me/test_bot',self.api.calls[-1][1]['text'])
    def test_restart_existing_database(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/'data.sqlite3'; first=Bot(self.api,{'id':9,'username':'test_bot'},path)
            first.handle(update(1,'/setup '+first.pin,True));first.handle(update(2,'/start'));first.handle(update(2,'Question'));topic=first.user(2)['topic']; first.handle(update(2,'/stop')); first.db.close()
            second=Bot(self.api,{'id':9,'username':'test_bot'},path)
            self.assertEqual(second.user(2)['topic'],topic);self.assertEqual(second.user(2)['active'],0);self.assertEqual(second.setting('group'),'-100123');self.assertEqual(second.public_link,'https://t.me/test_bot');second.db.close()
    def test_two_way_isolated(self):
        self.setup_group();a=self.join(2);b=self.join(3);self.assertNotEqual(a,b)
        self.bot.handle(update(2,'hello'));self.assertEqual(self.api.calls[-1],('copyMessage',{'chat_id':-100123,'from_chat_id':2,'message_id':42,'message_thread_id':a}))
        self.bot.handle(update(1,'answer',True,b));self.assertEqual(self.api.calls[-1],('copyMessage',{'chat_id':3,'from_chat_id':-100123,'message_id':42}))
    def test_permissions_and_media(self):
        self.setup_group();a=self.join(2);n=len(self.api.calls)
        self.bot.handle(update(3,'no',True,a));self.assertEqual(len(self.api.calls),n)
        self.bot.handle(update(1,'/allow 3',True));self.bot.handle(update(3,group=True,topic=a,voice={'file_id':'fake'}));self.assertEqual(self.api.calls[-1][1]['chat_id'],2)
    def test_notify_optout(self):
        self.setup_group();a=self.join(2);self.bot.handle(update(1,'/notify Конференция начинается в 10:00',True,a));self.assertEqual(self.api.calls[-2][1]['chat_id'],2)
        self.bot.handle(update(2,'/stop'));n=len(self.api.calls);self.bot.handle(update(1,'/notify Конференция начинается в 10:00',True,a));self.assertEqual(len(self.api.calls),n+1);self.assertEqual(self.api.calls[-1][1]['chat_id'],-100123)
    def test_failure(self):
        self.setup_group();a=self.join(2);self.api.fail_copy=True;self.bot.handle(update(1,'answer',True,a));self.assertIn('Не удалось',self.api.calls[-1][1]['text'])


    def conference_setup(self):
        import json
        self.setup_group()
        self.config = configure_conference('https://example.zoom.us/j/12345678901?pwd=example',
                                            '12345678901', 'example')
        self.bot.set('conference_config', json.dumps(self.config))
    def confirm(self, uid, name=''):
        self.bot.handle(update(uid,'/start'))
        register_chat(self.bot.db,uid,name)
    def tick(self, now):
        return conference_tick(self.bot.db,self.api,now,pause=lambda x:None)
    def deliveries(self):
        return [(r[0],r[1],r[2]) for r in self.bot.db.execute('SELECT event,chat,status FROM conference_delivery ORDER BY event,chat')]
    def test_registration_messages_and_fallback(self):
        self.conference_setup()
        text = conference_text(WELCOME,'Ирина',self.config)
        self.assertTrue(text.startswith('Ирина, здравствуйте!'))
        self.assertIn('Идентификатор: 123 4567 8901',text)
        self.assertIn('Код доступа: example',text)
        self.assertTrue(conference_text(WELCOME,'',self.config).startswith('Здравствуйте!'))
        self.assertIn('17 и 18 декабря',text)
    def test_only_confirmed_receive_zoom(self):
        self.conference_setup()
        self.bot.handle(update(2,'/start'))
        self.assertNotIn(self.config['url'],self.api.calls[-1][1]['text'])
        self.confirm(3,'Ирина')
        self.tick(msk(8,12))
        self.assertEqual(self.deliveries(),[(WELCOME,3,'sent')])
        self.assertIn('Ирина, здравствуйте!',self.api.calls[-1][1]['text'])
    def test_owner_only_and_one_time_invites(self):
        self.conference_setup()
        self.bot.handle(update(2,'/reglink Ирина'))
        self.assertIn('только организатору',self.api.calls[-1][1]['text'])
        code=create_registration_link(self.bot.db,'Ирина')
        self.assertNotIn('Ирина',code)
        self.assertTrue(redeem_registration_link(self.bot.db,2,code))
        self.assertFalse(redeem_registration_link(self.bot.db,3,code))
        self.assertEqual(self.bot.db.execute('SELECT name FROM conference_registrations WHERE chat=2').fetchone()[0],'Ирина')
    def test_schedule_windows_and_no_duplicates(self):
        self.conference_setup();self.confirm(2,'Ирина')
        self.tick(msk(8,12))
        for key,start,end in SCHEDULE:
            self.tick(start); self.tick(start)
        self.assertEqual(len(self.deliveries()),5)
        self.assertTrue(all(r[2]=='sent' for r in self.deliveries()))
    def test_opt_out_and_expired_windows(self):
        self.conference_setup();self.confirm(2);self.confirm(3)
        self.bot.handle(update(3,'/stop'))
        self.tick(msk(17,10))
        self.assertEqual(self.deliveries(),[(WELCOME,2,'sent'),(WELCOME,3,'sent')])
        self.tick(msk(17,12))
        self.assertIn(('day2-eve',2,'sent'),self.deliveries())
        self.assertNotIn(('day2-eve',3,'sent'),self.deliveries())
    def test_ambiguous_delivery_is_not_retried(self):
        self.conference_setup();self.confirm(2)
        original=self.api.call
        def fail(method,**kw):
            if method=='sendMessage':raise ApiError('network uncertainty')
            return original(method,**kw)
        self.api.call=fail
        self.tick(msk(8,12));self.api.call=original;self.tick(msk(8,12))
        self.assertEqual(self.deliveries(),[(WELCOME,2,'uncertain')])
    def test_rate_limit_can_retry(self):
        self.conference_setup();self.confirm(2)
        original=self.api.call
        def fail(method,**kw):
            if method=='sendMessage':raise ApiError('rate limit',429)
            return original(method,**kw)
        self.api.call=fail
        self.assertEqual(self.tick(msk(8,12)),-1)
        self.assertEqual(self.deliveries(),[])
        self.api.call=original;self.tick(msk(8,12))
        self.assertEqual(self.deliveries(),[(WELCOME,2,'sent')])
    def test_no_config_no_broadcast(self):
        self.setup_group();self.confirm(2)
        self.assertEqual(self.tick(msk(16,10)),0)
        self.assertEqual(self.deliveries(),[])
    def test_persistent_claim_across_restart(self):
        import tempfile,json
        from pathlib import Path
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/'data.sqlite3'
            one=Bot(self.api,{'id':9,'username':'test_bot'},path)
            one.set('group',-100123);one.set('conference_config',json.dumps(configure_conference('https://example.zoom.us/j/12345678901','12345678901','example')))
            one.handle(update(2,'/start'));register_chat(one.db,2,'')
            conference_tick(one.db,self.api,msk(16,10),pause=lambda x:None)
            one.db.close()
            two=Bot(self.api,{'id':9,'username':'test_bot'},path)
            n=len(self.api.calls)
            conference_tick(two.db,self.api,msk(16,10),pause=lambda x:None)
            self.assertEqual(len(self.api.calls),n)
            two.db.close()


    def test_site_receipt_confirms_form_name(self):
        from unittest.mock import patch
        self.setup_group()
        receipt = 'site_' + 'a'*32
        with patch('bot.site_registration_details', return_value=('Александр','+7 (900) 000-00-00')) as lookup:
            self.bot.handle(update(2,'/start '+receipt))
            lookup.assert_called_once_with(receipt,2)
        row = self.bot.db.execute('SELECT name FROM conference_registrations WHERE chat=2').fetchone()
        self.assertEqual(row[0],'Александр')
        self.assertIn('Регистрация подтверждена',self.api.calls[-1][1]['text'])
    def test_site_receipt_rejected(self):
        from unittest.mock import patch
        from bot import SiteRegistrationError
        self.setup_group()
        with patch('bot.site_registration_details',side_effect=SiteRegistrationError('Ссылка недействительна')):
            self.bot.handle(update(2,'/start site_'+'b'*32))
        self.assertIsNone(self.bot.db.execute('SELECT name FROM conference_registrations WHERE chat=2').fetchone())
        self.assertIn('Ссылка недействительна',self.api.calls[-1][1]['text'])
    def test_site_receipt_keeps_subscription(self):
        from unittest.mock import patch
        self.setup_group(); self.bot.handle(update(2,'/start')); self.bot.handle(update(2,'/stop'))
        with patch('bot.site_registration_details',return_value=('Ирина','')):
            self.bot.handle(update(2,'/start site_'+'a'*32))
            self.bot.handle(update(2,'/start site_'+'a'*32))
        self.assertEqual(self.bot.user(2)['active'],0)
        self.assertEqual(self.bot.db.execute('SELECT COUNT(*) FROM conference_registrations WHERE chat=2').fetchone()[0],1)


    def test_missing_topic_recreated_and_message_delivered(self):
        self.setup_group(); old = self.join(2); other = self.join(3)
        call = self.api.call
        def missing(method, **kw):
            if method == 'copyMessage' and kw.get('message_thread_id') == old:
                raise ApiError('copyMessage: HTTP 400',400,'Bad Request: message thread not found')
            return call(method, **kw)
        self.api.call = missing
        self.bot.handle(update(2,'Новый вопрос'))
        new = self.bot.user(2)['topic']
        self.assertNotEqual(old,new)
        self.assertEqual(self.bot.user(3)['topic'],other)
        self.assertIn(('copyMessage',{'chat_id':-100123,'from_chat_id':2,'message_id':42,'message_thread_id':new}),self.api.calls)
        self.assertIn('Спасибо!',self.api.calls[-1][1]['text'])
        self.bot.handle(update(1,'Ответ',True,new))
        self.assertEqual(self.api.calls[-1][1]['chat_id'],2)

    def test_closed_topic_reopened_without_new_topic(self):
        self.setup_group(); old = self.join(2)
        call = self.api.call
        attempts = []
        def closed(method, **kw):
            if method == 'copyMessage':
                attempts.append(kw)
                if len(attempts) == 1:
                    raise ApiError('copyMessage: HTTP 400',400,'Bad Request: TOPIC_CLOSED')
            return call(method, **kw)
        self.api.call = closed
        self.bot.handle(update(2,'Вопрос'))
        self.assertEqual(self.bot.user(2)['topic'],old)
        self.assertEqual(len(attempts),2)
        self.assertIn(('reopenForumTopic',{'chat_id':-100123,'message_thread_id':old}),self.api.calls)

    def test_unrelated_bad_request_does_not_replace_topic(self):
        self.setup_group(); old = self.join(2)
        call = self.api.call
        attempts = []
        def bad(method, **kw):
            if method == 'copyMessage':
                attempts.append(kw)
                raise ApiError('copyMessage: HTTP 400',400,'Bad Request: message to copy not found')
            return call(method, **kw)
        self.api.call = bad
        self.bot.handle(update(2,'Вопрос'))
        self.assertEqual(self.bot.user(2)['topic'],old)
        self.assertEqual(len(attempts),1)
        self.assertIn('Не удалось',self.api.calls[-1][1]['text'])

    def test_api_error_description_from_http(self):
        import io
        from urllib.error import HTTPError
        from bot import Telegram
        from unittest.mock import patch
        api = Telegram('123:example')
        error = HTTPError('https://api.telegram.org/bot123:example/copyMessage',400,'Bad Request',{},
                          io.BytesIO(b'{"ok":false,"error_code":400,"description":"Bad Request: message thread not found"}'))
        with patch.object(api.opener,'open',side_effect=error):
            with self.assertRaises(ApiError) as caught:
                api.call('copyMessage',chat_id=1,from_chat_id=2,message_id=3)
        self.assertEqual(caught.exception.topic_problem,'missing')
        self.assertIn('message thread not found',str(caught.exception))
        self.assertNotIn('123:example',str(caught.exception))


    def test_registration_creates_topic_and_card_on_start(self):
        from unittest.mock import patch
        self.setup_group()
        receipt = 'site_' + 'a'*32
        u = update(2,'/start '+receipt)
        u['message']['from']['username'] = 'example_user'
        with patch('bot.site_registration_details',return_value=('Ирина','+7 (900) 000-00-00')):
            self.bot.handle(u)
            self.bot.handle(u)
        topic = self.bot.user(2)['topic']
        self.assertIsNotNone(topic)
        self.assertEqual(sum(m=='createForumTopic' for m,k in self.api.calls),1)
        cards=[k for m,k in self.api.calls if m=='sendMessage' and k.get('message_thread_id')==topic]
        self.assertEqual(len(cards),1)
        for part in ('Ирина','+7 (900) 000-00-00','@example_user','Новый участник зарегистрирован'):
            self.assertIn(part,cards[0]['text'])
        self.bot.handle(update(1,'Ответ',True,topic))
        self.assertEqual(self.api.calls[-1][1]['chat_id'],2)
    def test_public_start_does_not_create_registration_topic(self):
        self.setup_group();self.bot.handle(update(2,'/start'))
        self.assertIsNone(self.bot.user(2)['topic'])
        self.assertEqual(sum(m=='createForumTopic' for m,k in self.api.calls),0)
    def test_existing_topic_and_late_phone_update(self):
        from unittest.mock import patch
        self.setup_group();topic=self.join(2)
        receipt='site_'+'a'*32
        with patch('bot.site_registration_details',return_value=('Ирина','')):
            self.bot.handle(update(2,'/start '+receipt))
        with patch('bot.site_registration_details',return_value=('Ирина','+7 (900) 000-00-00')):
            self.bot.handle(update(2,'/start '+receipt))
        self.assertEqual(self.bot.user(2)['topic'],topic)
        self.assertEqual(sum(m=='createForumTopic' for m,k in self.api.calls),1)
        edits=[k for m,k in self.api.calls if m=='editMessageText']
        self.assertEqual(len(edits),1)
        self.assertIn('+7 (900) 000-00-00',edits[0]['text'])
    def test_registered_missing_topic_recovers_card(self):
        from unittest.mock import patch
        self.setup_group()
        with patch('bot.site_registration_details',return_value=('Ирина','')):
            self.bot.handle(update(2,'/start site_'+'a'*32))
        old=self.bot.user(2)['topic']
        call=self.api.call
        def missing(method,**kw):
            if method=='copyMessage' and kw.get('message_thread_id')==old:
                raise ApiError('copyMessage: HTTP 400',400,'Bad Request: message thread not found')
            return call(method,**kw)
        self.api.call=missing
        self.bot.handle(update(2,'Вопрос'))
        new=self.bot.user(2)['topic']
        self.assertNotEqual(old,new)
        self.assertTrue(any(m=='sendMessage' and k.get('message_thread_id')==new and 'Новый участник' in k['text'] for m,k in self.api.calls))
    def test_registration_card_refuses_public_group(self):
        from unittest.mock import patch
        self.setup_group();original=self.api.call
        def public(method,**kw):
            if method=='getChat':return {'type':'supergroup','username':'public_group'}
            return original(method,**kw)
        self.api.call=public
        with patch('bot.site_registration_details',return_value=('Ирина','+7 (900) 000-00-00')):
            self.bot.handle(update(2,'/start site_'+'a'*32))
        self.assertFalse(any('+7 (900) 000-00-00' in k.get('text','') for m,k in self.api.calls))
        self.assertIsNone(self.bot.user(2)['topic'])
        self.assertIn('Регистрация подтверждена',self.api.calls[-1][1]['text'])


    def test_site_lookup_retries_transient_error_with_same_receipt(self):
        import io, json
        from urllib.error import HTTPError
        from unittest.mock import patch, MagicMock
        from bot import site_registration_details
        opener = MagicMock()
        success = MagicMock()
        success.__enter__.return_value.read.return_value = json.dumps({'ok':True,'name':'Ирина','phone':'+79000000000'}).encode()
        opener.open.side_effect = [HTTPError('https://example.invalid',503,'Service unavailable',{},io.BytesIO(b'')), success]
        with patch.dict('os.environ',{'SITE_REGISTRATION_KEY':'a'*64}), patch('bot.build_opener',return_value=opener), patch('bot.time.sleep') as sleep:
            self.assertEqual(site_registration_details('site_'+'b'*32,2),('Ирина','+79000000000'))
        self.assertEqual(opener.open.call_count,2)
        requests = [c.args[0] for c in opener.open.call_args_list]
        self.assertEqual(requests[0].data,requests[1].data)
        sleep.assert_called_once_with(1)

    def test_site_lookup_retries_timeout_and_bad_json(self):
        import json
        from unittest.mock import patch, MagicMock
        from bot import site_registration_details
        opener = MagicMock()
        bad = MagicMock()
        bad.__enter__.return_value.read.return_value = b'<html>temporary error</html>'
        success = MagicMock()
        success.__enter__.return_value.read.return_value = json.dumps({'ok':True,'name':'Ирина'}).encode()
        opener.open.side_effect = [TimeoutError(),bad,success]
        with patch.dict('os.environ',{'SITE_REGISTRATION_KEY':'a'*64}), patch('bot.build_opener',return_value=opener), patch('bot.time.sleep') as sleep:
            self.assertEqual(site_registration_details('site_'+'b'*32,2),('Ирина',''))
        self.assertEqual(opener.open.call_count,3)
        self.assertEqual([c.args[0] for c in sleep.call_args_list],[1,2])

    def test_site_lookup_does_not_retry_rejected_receipt(self):
        import io
        from urllib.error import HTTPError
        from unittest.mock import patch, MagicMock
        from bot import site_registration_details, SiteRegistrationError
        opener = MagicMock()
        opener.open.side_effect = HTTPError('https://example.invalid',409,'Conflict',{},io.BytesIO(b''))
        with patch.dict('os.environ',{'SITE_REGISTRATION_KEY':'a'*64}), patch('bot.build_opener',return_value=opener), patch('bot.time.sleep') as sleep:
            with self.assertRaises(SiteRegistrationError):
                site_registration_details('site_'+'b'*32,2)
        self.assertEqual(opener.open.call_count,1)
        sleep.assert_not_called()

    def test_site_lookup_has_bounded_attempts(self):
        from unittest.mock import patch, MagicMock
        from bot import site_registration_details, SiteRegistrationError
        opener = MagicMock()
        opener.open.side_effect = TimeoutError()
        with patch.dict('os.environ',{'SITE_REGISTRATION_KEY':'a'*64}), patch('bot.build_opener',return_value=opener), patch('bot.time.sleep') as sleep:
            with self.assertRaises(SiteRegistrationError):
                site_registration_details('site_'+'b'*32,2)
        self.assertEqual(opener.open.call_count,3)
        self.assertEqual(sleep.call_count,2)

    def test_site_lookup_respects_long_retry_after(self):
        import io
        from urllib.error import HTTPError
        from unittest.mock import patch, MagicMock
        from bot import site_registration_details, SiteRegistrationError
        opener = MagicMock()
        opener.open.side_effect = HTTPError('https://example.invalid',429,'Too many requests',{'Retry-After':'60'},io.BytesIO(b''))
        with patch.dict('os.environ',{'SITE_REGISTRATION_KEY':'a'*64}), patch('bot.build_opener',return_value=opener), patch('bot.time.sleep') as sleep:
            with self.assertRaises(SiteRegistrationError):
                site_registration_details('site_'+'b'*32,2)
        self.assertEqual(opener.open.call_count,1)
        sleep.assert_not_called()


    def menu_click(self, action, value, sender=1, private=True, nonce=None):
        state=self.bot.user_menu
        self.bot.handle({'callback_query':{'id':'callback-test','from':{'id':sender},
            'message':{'chat':{'id':sender if private else -100123,'type':'private' if private else 'supergroup'},
                       'message_id':state['message_id']},
            'data':f'usr:{nonce or state["nonce"]}:{action}:{value}'}})

    def test_user_menu_list_and_confirm_selected_delete(self):
        from unittest.mock import patch
        self.conference_setup()
        with patch('bot.site_registration_details',return_value=('Ирина','+79000000000')):
            self.bot.handle(update(1,'/start site_'+'a'*32))
            self.bot.handle(update(2,'/start site_'+'b'*32))
        old=self.bot.user(2)['topic']; other=self.bot.user(1)['topic']
        self.tick(msk(8,12))
        self.bot.handle(update(1,'/user'))
        self.assertIn('Регистрации в боте: 2',self.api.calls[-1][1]['text'])
        self.assertIn('+79000000000',self.api.calls[-1][1]['text'])
        self.menu_click('s',2)
        self.assertIsNotNone(self.bot.user(2))
        self.assertIn('Удалить выбранную регистрацию',self.api.calls[-1][1]['text'])
        self.menu_click('d',2)
        for table in ('users','conference_registrations','registration_contacts','registration_cards','conference_delivery'):
            self.assertEqual(self.bot.db.execute('SELECT COUNT(*) FROM '+table+' WHERE chat=2').fetchone()[0],0)
            self.assertGreater(self.bot.db.execute('SELECT COUNT(*) FROM '+table+' WHERE chat=1').fetchone()[0],0)
        self.assertEqual(self.bot.setting('owner'),'1')
        self.assertEqual(self.bot.setting('group'),'-100123')
        self.assertIsNotNone(self.bot.setting('conference_config'))
        self.assertIsNotNone(self.bot.db.execute('SELECT id FROM operators WHERE id=1').fetchone())
        self.assertEqual(self.bot.user(1)['topic'],other)
        self.assertIn('удалена',self.api.calls[-1][1]['text'])
        with patch('bot.site_registration_details',return_value=('Ирина','+79000000000')):
            self.bot.handle(update(2,'/start site_'+'b'*32))
        self.assertNotEqual(self.bot.user(2)['topic'],old)
        self.assertEqual(self.bot.user(2)['active'],1)
        self.tick(msk(8,12))
        self.assertIn((WELCOME,2,'sent'),self.deliveries())

    def test_user_menu_authorization_confirmation_cancel_and_stale_buttons(self):
        self.conference_setup();self.confirm(1,'Owner');self.confirm(2,'Other')
        self.bot.handle(update(2,'/user'))
        self.assertIn('только организатору',self.api.calls[-1][1]['text'])
        self.bot.handle(update(1,'/user 2'))
        self.assertIsNone(self.bot.user_menu)
        self.bot.handle(update(1,'/user',True))
        self.assertIsNone(self.bot.user_menu)
        self.bot.handle(update(1,'/user'))
        self.menu_click('d',2)
        self.assertIsNotNone(self.bot.user(2))
        self.menu_click('s',2,sender=2)
        self.assertIsNone(self.bot.user_menu['target'])
        self.menu_click('s',2,private=False)
        self.assertIsNone(self.bot.user_menu['target'])
        self.menu_click('s',2)
        nonce=self.bot.user_menu['nonce']
        self.menu_click('p',0)
        self.menu_click('d',2,nonce=nonce)
        self.assertIsNotNone(self.bot.user(2))
        self.menu_click('s',2)
        self.menu_click('d',1)
        self.assertIsNotNone(self.bot.user(1))
        self.assertIsNotNone(self.bot.user(2))

    def test_user_menu_self_reset_skips_stale_scheduler_batch(self):
        self.conference_setup();self.confirm(1,'Owner')
        self.bot.handle(update(1,'/user'));self.menu_click('s',1);self.menu_click('d',1)
        n=len(self.api.calls)
        self.assertEqual(deliver_conference(self.bot.db,self.api,WELCOME,1,'Owner',self.config),'skipped')
        self.assertEqual(len(self.api.calls),n)
        self.assertEqual(self.deliveries(),[])

    def test_user_menu_pagination_and_empty(self):
        self.setup_group()
        self.bot.handle(update(1,'/user'))
        self.assertIn('пока нет',self.api.calls[-1][1]['text'])
        for uid in range(2,12):
            self.confirm(uid,'Участник '+str(uid))
        self.bot.handle(update(1,'/user'))
        self.assertEqual(len(self.bot.user_menu['ids']),8)
        self.menu_click('p',1)
        self.assertEqual(self.bot.user_menu['ids'],{10,11})
        self.assertIn('Страница 2 из 2',self.api.calls[-1][1]['text'])
        self.menu_click('s',11);self.menu_click('d',11)
        self.assertIsNone(self.bot.user(11))
        self.assertIsNotNone(self.bot.user(10))

    def test_user_menu_refuses_changed_registration(self):
        self.setup_group();self.confirm(2,'Before')
        self.bot.handle(update(1,'/user'));self.menu_click('s',2)
        with self.bot.db:
            self.bot.db.execute("UPDATE conference_registrations SET name='After' WHERE chat=2")
        self.menu_click('d',2)
        self.assertIsNotNone(self.bot.user(2))
        self.assertIn('изменилась',self.api.calls[-1][1]['text'])

if __name__=='__main__':unittest.main()
