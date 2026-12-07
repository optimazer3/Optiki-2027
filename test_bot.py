import unittest
from bot import Bot, ApiError, configure_profile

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
        self.assertIn('Напоминание о предстоящей конференции также придёт в этот чат.',self.api.calls[-1][1]['text'])
    def test_clean_welcome_and_unknown_command(self):
        self.setup_group();self.bot.handle(update(2,'/start'))
        text=self.api.calls[-1][1]['text']
        for removed in ('/', 'Можно прикрепить', 'закрытую группу', 'конфиденциальные данные', 'ОптиКонф'):
            self.assertNotIn(removed,text)
        self.assertIn('Оптики 2027',text)
        self.assertIn('Напоминание о предстоящей конференции',text)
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

if __name__=='__main__':unittest.main()
