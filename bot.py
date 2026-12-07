"""Optiki 2027 Telegram support bot; standard library only."""
import getpass
import json
import os
import re
import secrets
import sqlite3
import time
from pathlib import Path
from urllib.request import Request, build_opener, HTTPRedirectHandler
from urllib.error import HTTPError

ROOT = Path(__file__).resolve().parent

class ApiError(Exception):
    pass

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None

class Telegram:
    def __init__(self, token):
        if not re.fullmatch(r'\d+:[A-Za-z0-9_-]+', token):
            raise ValueError('Неверный формат токена.')
        self.base = 'https://api.telegram.org/bot' + token + '/'
        self.opener = build_opener(NoRedirect())

    def call(self, method, **params):
        req = Request(self.base + method, data=json.dumps(params, ensure_ascii=False).encode(), headers={'Content-Type':'application/json'})
        try:
            with self.opener.open(req, timeout=40 if method == 'getUpdates' else 15) as response:
                body = json.load(response)
        except HTTPError as exc:
            hints = {401:'проверь токен', 403:'нет доступа или бот заблокирован', 409:'другой экземпляр бота или активный вебхук', 429:'лимит запросов'}
            raise ApiError(f'{method}: HTTP {exc.code} ({hints.get(exc.code, "проверь права и настройки чата")})') from None
        except (OSError, ValueError):
            raise ApiError(f'{method}: нет подтверждения от Telegram. Проверь интернет.') from None
        if not body.get('ok'):
            raise ApiError(f'{method}: ошибка API {body.get("error_code", "?")}')
        return body['result']

SUPPORTED = ('text','photo','document','video','audio','voice','animation','sticker','video_note')

class Bot:
    def __init__(self, api, me, path):
        self.api = api
        self.me = me
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript('''
        CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS users (chat INTEGER PRIMARY KEY, name TEXT NOT NULL, topic INTEGER UNIQUE, active INTEGER DEFAULT 1);
        CREATE TABLE IF NOT EXISTS operators (id INTEGER PRIMARY KEY);
        ''')
        if self.setting('bot_id') not in (None, str(me['id'])):
            raise ValueError('База принадлежит другому боту. Распакуй проект в отдельную папку.')
        self.set('bot_id', me['id'])
        self.pin = secrets.token_hex(5)
        # Preserve old deep links; /start now accepts all participants.
        self.invite = self.setting('invite') or secrets.token_urlsafe(18)
        self.set('invite', self.invite)
        self.public_link = f'https://t.me/{me["username"]}'

    def setting(self, key):
        row = self.db.execute('SELECT value FROM settings WHERE key=?', (key,)).fetchone()
        return row[0] if row else None

    def set(self, key, value):
        with self.db:
            self.db.execute('INSERT OR REPLACE INTO settings VALUES(?,?)', (key, str(value)))

    def user(self, chat):
        return self.db.execute('SELECT * FROM users WHERE chat=?', (chat,)).fetchone()

    def send(self, chat, text, topic=None):
        params = dict(chat_id=chat, text=text)
        if topic is not None:
            params['message_thread_id'] = topic
        return self.api.call('sendMessage', **params)

    def copy(self, msg, chat, topic=None):
        params = dict(chat_id=chat, from_chat_id=msg['chat']['id'], message_id=msg['message_id'])
        if topic is not None:
            params['message_thread_id'] = topic
        return self.api.call('copyMessage', **params)

    def setup(self, msg, arg):
        if self.setting('group') or not secrets.compare_digest(arg, self.pin):
            return
        chat = msg['chat']; cid = chat['id']; uid = msg['from']['id']
        if chat.get('type') != 'supergroup' or not chat.get('is_forum'):
            return self.send(cid, 'Включи темы в закрытой группе и повтори команду.')
        info = self.api.call('getChat', chat_id=cid)
        if info.get('username') or info.get('active_usernames'):
            return self.send(cid, 'Для работы нужна закрытая группа организаторов без публичной ссылки.')
        member = self.api.call('getChatMember', chat_id=cid, user_id=uid)
        bot = self.api.call('getChatMember', chat_id=cid, user_id=self.me['id'])
        if member.get('status') != 'creator' or bot.get('status') != 'administrator' or not bot.get('can_manage_topics'):
            return self.send(cid, 'Команду отправляет владелец. Боту нужны права администратора и управление темами.')
        with self.db:
            self.db.executemany('INSERT OR REPLACE INTO settings VALUES(?,?)', [('group',str(cid)),('owner',str(uid))])
            self.db.execute('INSERT OR IGNORE INTO operators VALUES(?)',(uid,))
        self.send(cid, f'Группа организаторов подключена.\nСсылка для участников: {self.public_link}\n/allow ID — добавить оператора; /deny ID — убрать; /link — ссылка; /ops — инструкция.')
        print('Группа подключена.', flush=True)

    def ensure_topic(self, person):
        if person['topic'] is not None:
            return person['topic']
        group = int(self.setting('group'))
        topic = self.api.call('createForumTopic', chat_id=group, name=f'{person["name"]} · {person["chat"]}'[:120])['message_thread_id']
        with self.db:
            self.db.execute('UPDATE users SET topic=? WHERE chat=?', (topic, person['chat']))
        try:
            self.send(group, 'Новый диалог с участником Оптики 2027.\nОбычные сообщения в этой теме отправляются участнику.\n/notify текст — отправить напоминание с учётом подписки.\n/note текст — внутренняя заметка (не отправляется).', topic)
        except ApiError as e:
            print('Не удалось отправить инструкцию в тему:', e, flush=True)
        return topic

    def private(self, msg, cmd, arg):
        cid = msg['chat']['id']; p = self.user(cid)
        if cmd == '/id':
            return self.send(cid, f'Ваш Telegram ID: {msg["from"]["id"]}')
        if cmd in ('/start', '/help'):
            if not self.setting('group'):
                return self.send(cid, 'Здравствуйте! Служба поддержки Оптики 2027 пока недоступна. Пожалуйста, попробуйте немного позже.')
            if not p:
                f = msg['from']; name = ' '.join(filter(None,[f.get('first_name'), f.get('last_name')])) or 'Участник'
                with self.db:
                    self.db.execute('INSERT OR IGNORE INTO users(chat,name) VALUES(?,?)',(cid,name[:80]))
            return self.send(cid, 'Здравствуйте! 👋\n\nДобро пожаловать в чат поддержки конференции «Оптики 2027».\n\nЗдесь вы можете задать любые вопросы об участии, регистрации и организации конференции. Просто напишите сообщение — команда организаторов ответит вам в этом чате.\n\nНапоминание о предстоящей конференции также придёт в этот чат.')
        if not p:
            return self.send(cid, 'Здравствуйте! Нажмите кнопку «Начать», чтобы открыть чат поддержки конференции «Оптики 2027».')
        if cmd in ('/stop','/resume'):
            active = int(cmd == '/resume')
            with self.db:
                self.db.execute('UPDATE users SET active=? WHERE chat=?',(active,cid))
            return self.send(cid, 'Информационные напоминания '+('включены.' if active else 'отключены. Вы по-прежнему можете задавать вопросы организаторам.'))
        if cmd.startswith('/'):
            return self.send(cid, 'Пожалуйста, напишите ваш вопрос обычным сообщением.')
        if not any(k in msg for k in SUPPORTED):
            return self.send(cid, 'Пожалуйста, отправьте текст, фотографию, голосовое сообщение или файл.')
        if not self.setting('group'):
            return self.send(cid, 'Служба поддержки пока недоступна. Пожалуйста, попробуйте немного позже.')
        first = p['topic'] is None
        try:
            self.copy(msg, int(self.setting('group')), self.ensure_topic(p))
        except ApiError as e:
            print(e, flush=True)
            return self.send(cid,'Не удалось подтвердить передачу сообщения организаторам. Пожалуйста, попробуйте позже.')
        print(f'Участник {cid}: сообщение принято API для рабочей темы.',flush=True)
        if first:
            try:
                self.send(cid, 'Спасибо! Ваше обращение передано организаторам. Ответ поступит в этот чат.')
            except ApiError as e:
                print(e, flush=True)

    def group(self, msg, cmd, arg):
        cid = msg['chat']['id']; uid = msg['from']['id']; topic = msg.get('message_thread_id')
        if cmd == '/setup':
            return self.setup(msg, arg)
        if str(cid) != self.setting('group'):
            return
        if not self.db.execute('SELECT 1 FROM operators WHERE id=?',(uid,)).fetchone():
            return
        if cmd in ('/allow','/deny') and str(uid) == self.setting('owner'):
            if not arg.isdigit() or len(arg)>16:
                return self.send(cid,'Укажи числовой Telegram ID.',topic)
            target = int(arg)
            if cmd == '/allow':
                member = self.api.call('getChatMember',chat_id=cid,user_id=target)
                if member.get('status') not in ('creator','administrator','member') or member.get('user',{}).get('is_bot'):
                    return self.send(cid,'Сначала добавь человека в закрытую группу.',topic)
                with self.db: self.db.execute('INSERT OR IGNORE INTO operators VALUES(?)',(target,))
            else:
                if str(target) == self.setting('owner'):
                    return self.send(cid,'Владельца нельзя исключить.',topic)
                with self.db: self.db.execute('DELETE FROM operators WHERE id=?',(target,))
            return self.send(cid,'Список операторов обновлён.',topic)
        if cmd == '/link':
            return self.send(cid, 'Публичная ссылка для участников: '+self.public_link, topic)
        if cmd == '/ops':
            return self.send(cid, 'Работайте в теме нужного участника. Обычные сообщения отправляются ему. /note текст — внутренняя заметка; /notify текст — напоминание; /link — ссылка для сайта. Владелец управляет доступом: /allow ID и /deny ID.', topic)
        p = self.db.execute('SELECT * FROM users WHERE topic=?',(topic,)).fetchone() if topic else None
        if not p:
            return
        if cmd == '/note':
            return self.send(cid, 'Внутренняя заметка не отправлена участнику.',topic)
        if cmd in ('/notify', '/testnotify'):
            if cmd == '/testnotify' or not arg or len(arg) > 4000:
                return self.send(cid,'Для напоминания используйте /notify текст (до 4000 символов).',topic)
            if not p['active']:
                return self.send(cid,'Участник отключил напоминания.',topic)
            try:
                self.send(p['chat'], 'Оптики 2027 — информация от организаторов:\n\n'+arg)
            except ApiError as e:
                print(e,flush=True)
                return self.send(cid,'Не удалось подтвердить отправку напоминания.',topic)
            return self.send(cid,'Напоминание принято Telegram API.',topic)
        if cmd.startswith('/') or not any(k in msg for k in SUPPORTED):
            return
        try:
            self.copy(msg,p['chat'])
        except ApiError as e:
            print(e,flush=True)
            return self.send(cid,'Не удалось подтвердить отправку ответа участнику.',topic)
        print(f'Оператор: ответ для {p["chat"]} принят API.',flush=True)

    def handle(self, update):
        m = update.get('message')
        if not m or not m.get('from') or m['from'].get('is_bot') or m.get('sender_chat'):
            return
        text=m.get('text','').split(maxsplit=1)
        cmd=text[0].split('@')[0] if text else ''
        arg=text[1].strip() if len(text)>1 else ''
        if m['chat']['type']=='private':
            return self.private(m,cmd,arg)
        if m['chat']['type'] in ('group','supergroup'):
            return self.group(m,cmd,arg)

    def poll(self):
        # Do not keep a stale offset across long periods of inactivity.
        offset = None
        while True:
            try:
                params = {'timeout':25,'allowed_updates':['message']}
                if offset is not None: params['offset'] = offset
                for update in self.api.call('getUpdates',**params):
                    try: self.handle(update)
                    except Exception as e: print('Ошибка обработки:',str(e) if isinstance(e,ApiError) else type(e).__name__,flush=True)
                    offset=update['update_id']+1
            except ApiError as e:
                print(e,flush=True);time.sleep(5)


def configure_profile(api):
    # Update the visible name, including any Russian-language override.
    for language in ('', 'ru'):
        params = {'language_code': language} if language else {}
        try:
            current = api.call('getMyName', **params)
            if current.get('name') != 'Оптики 2027':
                api.call('setMyName', name='Оптики 2027', **params)
        except ApiError as e:
            print('Не удалось обновить имя бота:', e, flush=True)
        # Telegram falls back from an empty private scope to the default scope.
        # Clear both scopes and both relevant language variants.
        for scope in ('default', 'all_private_chats'):
            try:
                api.call('deleteMyCommands', scope={'type':scope}, **params)
            except ApiError as e:
                print('Не удалось очистить меню команд:', e, flush=True)


def main():
    print('Оптики 2027 — служба поддержки участников.', flush=True)
    try:
        token = os.environ.get('TELEGRAM_BOT_TOKEN', '').strip()
        if not token:
            token = getpass.getpass('Вставь токен BotFather (ввод скрыт): ').strip()
        api = Telegram(token)
        me = api.call('getMe')
        if api.call('getWebhookInfo').get('url'):
            raise ValueError('У бота активен вебхук. Отключите его перед запуском polling; настройки не изменены.')
        # Distinct database per bot; no credential stored.
        data = ROOT / 'local-data'; data.mkdir(exist_ok=True)
        bot = Bot(api,me,data / f'bot-{me["id"]}.sqlite3')
        print(f'Подключено: @{me["username"]}')
        if not bot.setting('group'):
            print('В общей теме закрытой группы отправь команду: /setup '+bot.pin)
        else:
            group = int(bot.setting('group'))
            info = api.call('getChat', chat_id=group)
            member = api.call('getChatMember', chat_id=group, user_id=me['id'])
            if info.get('type') != 'supergroup' or not info.get('is_forum') or info.get('username') or info.get('active_usernames') or member.get('status') != 'administrator' or not member.get('can_manage_topics'):
                raise ValueError('Группа организаторов должна быть закрытой, с темами; боту нужны права администратора и управления темами.')
            print('Рабочая группа уже подключена.')
        print('Публичная ссылка для участников: '+bot.public_link, flush=True)
        configure_profile(api)
        print('Бот готов к работе.',flush=True)
        bot.poll()
    except KeyboardInterrupt:
        print('\nБот остановлен.')
    except (ApiError,ValueError,OSError,sqlite3.Error) as e:
        print('Ошибка запуска:',str(e) if isinstance(e,(ApiError,ValueError)) else type(e).__name__, flush=True)
        raise SystemExit(1) from None

if __name__=='__main__':
    main()
