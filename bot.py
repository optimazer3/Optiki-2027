"""Optiki 2027 Telegram support bot; standard library only."""
import getpass
import hashlib
import threading
from datetime import datetime, timezone
from urllib.parse import urlsplit
import json
import os
import re
import secrets
import sqlite3
import time
from pathlib import Path
from urllib.request import Request, build_opener, HTTPRedirectHandler
from urllib.error import HTTPError
from http.client import HTTPException

ROOT = Path(__file__).resolve().parent

class ApiError(Exception):
    def __init__(self, message, status=None, description=''):
        self.status = status
        # Telegram's fixed diagnostic phrases only; no request URL, token or body in logs.
        self.description = description if isinstance(description, str) and re.fullmatch(
            r'[A-Za-z _.:(),!-]{1,180}', description) else ''
        super().__init__(message + (': ' + self.description if self.description else ''))

    @property
    def topic_problem(self):
        if self.status != 400:
            return None
        reason = self.description.lower().removeprefix('bad request: ').strip()
        if reason in ('message thread not found', 'topic not found', 'topic_id_invalid', 'message_thread_id_invalid'):
            return 'missing'
        if reason in ('topic_closed', 'topic closed', 'message thread is closed'):
            return 'closed'
        return None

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
            try:
                error = json.loads(exc.read(4096))
                description = error.get('description', '') if isinstance(error, dict) else ''
            except (OSError, ValueError):
                description = ''
            finally:
                exc.close()
            raise ApiError(f'{method}: HTTP {exc.code} ({hints.get(exc.code, "проверь права и настройки чата")})',
                           status=exc.code, description=description) from None
        except (OSError, ValueError):
            raise ApiError(f'{method}: нет подтверждения от Telegram. Проверь интернет.') from None
        if not body.get('ok'):
            raise ApiError(f'{method}: ошибка API {body.get("error_code", "?")}', status=body.get("error_code"),
                           description=body.get('description', ''))
        return body['result']

SUPPORTED = ('text','photo','document','video','audio','voice','animation','sticker','video_note')


# All Zoom access details are configured privately by the owner; never in Git.
# Moscow civil time in December 2026 is UTC+03:00.
def msk(day, hour, minute=0):
    return datetime.fromisoformat(f'2026-12-{day:02d}T{hour:02d}:{minute:02d}:00+03:00')

EVENT_END = msk(18, 11, 30)
SCHEDULE = (
    ('day1-eve', msk(16, 10), msk(17, 0)),
    ('day1-15', msk(17, 9, 45), msk(17, 10)),
    ('day2-eve', msk(17, 12), msk(18, 0)),
    ('day2-15', msk(18, 9, 45), msk(18, 10)),
)
WELCOME = 'welcome'

def configure_conference(url, meeting_id, access_code):
    parsed = urlsplit(url)
    host = parsed.hostname or ''
    if (parsed.scheme != 'https' or not (host == 'zoom.us' or host.endswith('.zoom.us'))
            or parsed.username or parsed.password or parsed.path.rstrip('/') != '/j/' + meeting_id
            or not re.fullmatch(r'\d{9,11}', meeting_id)
            or not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', access_code)):
        raise ValueError('Укажите ссылку https://…zoom.us/j/…, идентификатор без пробелов и код доступа.')
    return {'url': url, 'meeting_id': meeting_id, 'access_code': access_code}

def conference_text(event, name, config):
    greeting = (name.strip() + ', здравствуйте!') if name and name.strip() else 'Здравствуйте!'
    link = config['url']
    mid = config['meeting_id']
    if len(mid) == 11:
        mid = f'{mid[:3]} {mid[3:7]} {mid[7:]}'
    bodies = {
        WELCOME: ('Вы зарегистрировались на онлайн-конференцию «Оптика 2027».\n\n'
                  '📅 17 и 18 декабря\n⏰ 10:00–11:30 по Москве\n\n'
                  'Ссылка для входа в Zoom на оба дня:\n' + link + '\n\n'
                  'Если Zoom попросит данные для входа:\n'
                  'Идентификатор: ' + mid + '\nКод доступа: ' + config['access_code'] + '\n\n'
                  'Будем рады видеть вас на конференции! До встречи 😊'),
        'day1-eve': ('Напоминаем: уже завтра начинается онлайн-конференция «Оптика 2027».\n\n'
                     '📅 17 декабря, 10:00–11:30 по Москве\n\n'
                     'В первый день подведём итоги 2026 года: поговорим о количестве клиентов, продажах и расходах. '
                     'На примерах оптических сетей разберём, каких результатов коллегам удалось достичь и за счёт чего.\n\n'
                     'Ссылка для входа:\n' + link + '\n\nДо встречи!'),
        'day1-15': ('Через 15 минут начинаем первый день конференции «Оптика 2027».\n\n'
                    'Сегодня подводим итоги года: обсудим клиентский поток, продажи и прибыль оптических сетей.\n\n'
                    'Подключайтесь к Zoom:\n' + link + '\n\nНачало в 10:00 по Москве. До встречи!'),
        'day2-eve': ('Завтра продолжим конференцию «Оптика 2027».\n\n'
                     '📅 18 декабря, 10:00–11:30 по Москве\n\n'
                     'Во второй день поговорим о том, что можно сделать в своей сети в 2027 году: как привлекать клиентов, '
                     'увеличивать продажи и больше зарабатывать. Собственники и руководители оптик поделятся своим опытом.\n\n'
                     'Ссылка для входа:\n' + link + '\n\nДаже если вы пропустили первый день, присоединяйтесь ко второму!'),
        'day2-15': ('Через 15 минут начинаем второй день конференции «Оптика 2027».\n\n'
                    'Сегодня обсуждаем решения для роста оптической сети в 2027 году и опыт коллег.\n\n'
                    'Подключайтесь к Zoom:\n' + link + '\n\nНачало в 10:00 по Москве. До встречи!'),
    }
    return greeting + ' ' + bodies[event]

def conference_config(db):
    row = db.execute("SELECT value FROM settings WHERE key='conference_config'").fetchone()
    return json.loads(row[0]) if row else None


SITE_REDEEM_URL = 'https://2027-optika.ru/telegram-redeem.php'

class SiteRegistrationError(Exception):
    pass

def site_registration_details(arg, chat):
    """Redeem a website receipt over HTTPS. Never log the receipt or shared key."""
    if not re.fullmatch(r'site_[A-Za-z0-9_-]{32}', arg):
        raise SiteRegistrationError('Ссылка регистрации недействительна. Вернитесь на сайт и получите новую ссылку.')
    key = os.environ.get('SITE_REGISTRATION_KEY', '').strip()
    if not re.fullmatch(r'[a-f0-9]{64}', key):
        raise SiteRegistrationError('Связь с сайтом пока не настроена. Обратитесь к организаторам.')
    # Redeeming the same receipt for the same Telegram account is idempotent.
    # A timeout can occur after the site has already committed the redemption.
    data = json.dumps({'key':key,'code':arg[5:],'chat':str(chat)}).encode()
    opener = build_opener(NoRedirect())
    for attempt in range(1, 4):
        delay = attempt
        reason = 'unknown'
        try:
            req = Request(SITE_REDEEM_URL, data=data,
                          headers={'Content-Type':'application/json','Accept':'application/json'}, method='POST')
            with opener.open(req, timeout=8) as response:
                raw = response.read(4097)
                if len(raw) > 4096:
                    raise ValueError('oversized response')
                payload = json.loads(raw)
            if isinstance(payload,dict) and payload.get('ok') is True and isinstance(payload.get('name'),str):
                phone = payload.get('phone', '')
                if not isinstance(phone, str) or not re.fullmatch(r'[+0-9() .-]{0,80}', phone):
                    phone = ''
                if attempt > 1:
                    print(f'Связь с сайтом восстановлена с попытки {attempt}.', flush=True)
                return payload['name'].strip()[:120], phone.strip()
            reason = 'unexpected response'
        except HTTPError as exc:
            status = exc.code
            retry_after = exc.headers.get('Retry-After', '') if exc.headers else ''
            exc.close()
            reason = f'HTTP {status}'
            if status in (404,409,410,422):
                print(f'Проверка регистрации: {reason}; повтор не требуется.', flush=True)
                raise SiteRegistrationError('Ссылка регистрации недействительна, уже использована или срок её действия закончился. Обратитесь к организаторам.') from None
            if status not in (408,425,429,500,502,503,504):
                print(f'Проверка регистрации: {reason}; повтор отключён.', flush=True)
                raise SiteRegistrationError('Не удалось связаться с сайтом. Обратитесь к организаторам, если ошибка повторяется.') from None
            if retry_after:
                # Do not ignore a server's requested waiting period. Keep synchronous retries bounded.
                from email.utils import parsedate_to_datetime
                try:
                    wait = int(retry_after)
                except ValueError:
                    try:
                        wait = (parsedate_to_datetime(retry_after) - datetime.now(timezone.utc)).total_seconds()
                    except (ValueError,TypeError,OverflowError):
                        wait = 60
                if wait > 3:
                    print(f'Проверка регистрации: {reason}; сервер запросил более длительную паузу.', flush=True)
                    raise SiteRegistrationError('Сайт временно занят. Повторно откройте персональную ссылку чуть позже.') from None
                delay = max(delay, wait)
        except (OSError,ValueError,HTTPException) as exc:
            # Log only the exception class, never raw response, credentials, URL or participant data.
            reason = type(exc).__name__
        print(f'Проверка регистрации: попытка {attempt}/3, {reason}.', flush=True)
        if attempt < 3:
            time.sleep(delay)
    raise SiteRegistrationError('Не удалось связаться с сайтом. Повторно откройте персональную ссылку чуть позже.')

def register_chat(db, chat, name):
    with db:
        return db.execute('INSERT OR IGNORE INTO conference_registrations(chat,name) VALUES(?,?)',
                          (chat, name.strip()[:120])).rowcount == 1

def create_registration_link(db, name):
    token = secrets.token_urlsafe(24)
    digest = hashlib.sha256(token.encode()).hexdigest()
    with db:
        db.execute('INSERT INTO conference_links(digest,name) VALUES(?,?)', (digest, name.strip()[:120]))
    return 'reg_' + token

def redeem_registration_link(db, chat, arg):
    if not re.fullmatch(r'reg_[A-Za-z0-9_-]{32}', arg):
        return False
    digest = hashlib.sha256(arg[4:].encode()).hexdigest()
    with db:
        # Acquire a write lock before reading the invitation. A code can be used once.
        result = db.execute('UPDATE conference_links SET used_by=? WHERE digest=? AND used_by IS NULL',
                            (chat, digest))
        if result.rowcount != 1:
            return False
        name = db.execute('SELECT name FROM conference_links WHERE digest=?', (digest,)).fetchone()[0]
        db.execute('INSERT OR IGNORE INTO conference_registrations(chat,name) VALUES(?,?)', (chat, name))
    return True

# Serialise the owner's test reset with delivery in the scheduler thread.
CONFERENCE_DELIVERY_LOCK = threading.Lock()

def deliver_conference(db, api, event, chat, name, config):
    with CONFERENCE_DELIVERY_LOCK:
        # A scheduler batch may have selected this chat just before /user.
        registration = db.execute('SELECT r.name FROM conference_registrations r JOIN users u ON u.chat=r.chat WHERE r.chat=?',
                                  (chat,)).fetchone()
        if registration is None:
            return 'skipped'
        return _deliver_conference(db, api, event, chat, registration[0], config)

def _deliver_conference(db, api, event, chat, name, config):
    # Commit the unique claim before calling Telegram. Ambiguous network results
    # are not retried automatically: at-most-once attempt, not guaranteed delivery.
    with db:
        claim = db.execute("INSERT OR IGNORE INTO conference_delivery(event,chat,status) VALUES(?,?,'claimed')",
                           (event, chat))
    if claim.rowcount != 1:
        return 'existing'
    try:
        # A participant may opt out while a batch is being processed.
        if event != WELCOME:
            active = db.execute('SELECT active FROM users WHERE chat=?', (chat,)).fetchone()
            if not active or not active[0]:
                with db:
                    db.execute('DELETE FROM conference_delivery WHERE event=? AND chat=?', (event, chat))
                return 'skipped'
        api.call('sendMessage', chat_id=chat, text=conference_text(event, name, config))
    except ApiError as exc:
        if exc.status == 429:
            # Telegram explicitly rejected the request. Safe to retry later.
            with db:
                db.execute('DELETE FROM conference_delivery WHERE event=? AND chat=?', (event, chat))
            return 'rate_limited'
        status = 'failed' if exc.status in (400, 401, 403, 404) else 'uncertain'
        print(f'Рассылка {event}: {status}; {exc}', flush=True)
    else:
        status = 'sent'
    with db:
        db.execute('UPDATE conference_delivery SET status=? WHERE event=? AND chat=?', (status, event, chat))
    return status

def conference_tick(db, api, now=None, limit=25, clock=None, pause=time.sleep):
    # Tests can supply a fixed clock; production checks the window again per recipient.
    clock = clock or (lambda: now if now is not None else datetime.now(timezone.utc))
    now = clock()
    config = conference_config(db)
    if not config or now >= EVENT_END:
        return 0
    due = [(key, end) for key, start, end in SCHEDULE if start <= now < end]
    due.append((WELCOME, EVENT_END))
    count = 0
    for event, end in due:
        if count >= limit:
            break
        rows = db.execute('''
            SELECT r.chat,r.name FROM conference_registrations r
            JOIN users u ON u.chat=r.chat
            LEFT JOIN conference_delivery d ON d.event=? AND d.chat=r.chat
            WHERE d.chat IS NULL AND (?='welcome' OR u.active=1)
            ORDER BY r.chat LIMIT ?
        ''', (event, event, limit-count)).fetchall()
        for row in rows:
            if clock() >= end:
                break
            result = deliver_conference(db, api, event, row[0], row[1], config)
            if result == 'rate_limited':
                return -1
            if result != 'existing':
                count += 1
                pause(0.06)
    return count

def conference_worker(path, api):
    # Independent connection: polling and operator replies remain responsive.
    with sqlite3.connect(path, timeout=15) as db:
        while True:
            try:
                result = conference_tick(db, api)
                time.sleep(10 if result == -1 else 2 if result else 5)
            except Exception as exc:
                print('Ошибка планировщика:', type(exc).__name__, flush=True)
                time.sleep(10)


class Bot:
    def __init__(self, api, me, path):
        self.api = api
        self.me = me
        self.user_menu = None
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript('''
        CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS users (chat INTEGER PRIMARY KEY, name TEXT NOT NULL, topic INTEGER UNIQUE, active INTEGER DEFAULT 1);
        CREATE TABLE IF NOT EXISTS operators (id INTEGER PRIMARY KEY);
        CREATE TABLE IF NOT EXISTS conference_registrations (chat INTEGER PRIMARY KEY, name TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS conference_links (digest TEXT PRIMARY KEY, name TEXT NOT NULL, used_by INTEGER);
        CREATE TABLE IF NOT EXISTS registration_contacts (chat INTEGER PRIMARY KEY, phone TEXT NOT NULL DEFAULT '', username TEXT NOT NULL DEFAULT '');
        CREATE TABLE IF NOT EXISTS registration_cards (chat INTEGER NOT NULL, topic INTEGER NOT NULL, message_id INTEGER NOT NULL, digest TEXT NOT NULL, PRIMARY KEY(chat,topic));
        CREATE TABLE IF NOT EXISTS conference_delivery (event TEXT NOT NULL, chat INTEGER NOT NULL, status TEXT NOT NULL, PRIMARY KEY(event,chat));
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
        registration = self.db.execute('SELECT name FROM conference_registrations WHERE chat=?', (person['chat'],)).fetchone()
        if registration:
            info = self.api.call('getChat', chat_id=group)
            if info.get('type') != 'supergroup' or info.get('username') or info.get('active_usernames'):
                raise ApiError('Карточка регистрации: требуется закрытая группа организаторов.')
        name = (registration[0] if registration else '') or person['name']
        topic = self.api.call('createForumTopic', chat_id=group, name=f'{name} · {person["chat"]}'[:120])['message_thread_id']
        with self.db:
            self.db.execute('UPDATE users SET topic=? WHERE chat=?', (topic, person['chat']))
        if registration:
            return topic
        try:
            self.send(group, 'Новый диалог с участником Оптики 2027.\nОбычные сообщения в этой теме отправляются участнику.\n/notify текст — отправить напоминание с учётом подписки.\n/note текст — внутренняя заметка (не отправляется).', topic)
        except ApiError as e:
            print('Не удалось отправить инструкцию в тему:', e, flush=True)
        return topic

    def save_registration_contact(self, chat, sender, phone=None):
        username = sender.get('username', '')
        if not isinstance(username, str) or not re.fullmatch(r'[A-Za-z0-9_]{1,32}', username):
            username = ''
        with self.db:
            self.db.execute('INSERT OR IGNORE INTO registration_contacts(chat) VALUES(?)', (chat,))
            self.db.execute('UPDATE registration_contacts SET username=? WHERE chat=?', (username,chat))
            if phone:
                self.db.execute('UPDATE registration_contacts SET phone=? WHERE chat=?', (phone,chat))

    def post_registration_card(self, chat, topic):
        row = self.db.execute('''
            SELECT r.name, COALESCE(c.phone,''), COALESCE(c.username,'')
            FROM conference_registrations r LEFT JOIN registration_contacts c ON r.chat=c.chat
            WHERE r.chat=?
        ''', (chat,)).fetchone()
        if row is None:
            return
        name, phone, username = row
        text = ('✅ Новый участник зарегистрирован на конференцию «Оптика 2027»\n\n'
                f'Имя: {name or "Не указано"}\n'
                f'Телефон: {phone or "Не передан с сайта"}\n'
                f'Telegram: {"@" + username if username else "Username не указан"}\n'
                f'Telegram ID: {chat}\n\n'
                'Участник запустил бота. Для ответа напишите сообщение в этой теме.')
        digest = hashlib.sha256(text.encode()).hexdigest()
        previous = self.db.execute('SELECT message_id,digest FROM registration_cards WHERE chat=? AND topic=?',
                                   (chat,topic)).fetchone()
        if previous and previous['digest'] == digest:
            return
        group = int(self.setting('group'))
        # Registration data must never be posted into a public group.
        info = self.api.call('getChat', chat_id=group)
        if info.get('type') != 'supergroup' or info.get('username') or info.get('active_usernames'):
            raise ApiError('Карточка регистрации: требуется закрытая группа организаторов.')
        if previous:
            try:
                self.api.call('editMessageText', chat_id=group, message_id=previous['message_id'], text=text)
            except ApiError as exc:
                reason = exc.description.lower().removeprefix('bad request: ').strip()
                if exc.status == 400 and reason == 'message is not modified':
                    pass
                elif exc.status == 400 and reason in ('message to edit not found', 'message not found'):
                    previous = None
                else:
                    raise
        if not previous:
            message = self.send(group,text,topic)
            message_id = message['message_id']
        else:
            message_id = previous['message_id']
        with self.db:
            self.db.execute('INSERT OR REPLACE INTO registration_cards(chat,topic,message_id,digest) VALUES(?,?,?,?)',
                            (chat,topic,message_id,digest))

    def prepare_registration_topic(self, chat):
        person = self.user(chat)
        if not person:
            return
        old_topic = person['topic']
        try:
            topic = self.ensure_topic(person)
            try:
                self.post_registration_card(chat,topic)
            except ApiError as exc:
                if old_topic is not None and exc.topic_problem == 'missing':
                    with self.db:
                        self.db.execute('UPDATE users SET topic=NULL WHERE chat=? AND topic=?',(chat,old_topic))
                    topic = self.ensure_topic(self.user(chat))
                    self.post_registration_card(chat,topic)
                elif old_topic is not None and exc.topic_problem == 'closed':
                    self.api.call('reopenForumTopic',chat_id=int(self.setting('group')),message_thread_id=topic)
                    self.post_registration_card(chat,topic)
                else:
                    raise
        except ApiError as exc:
            # Do not let a temporary support-group failure block Zoom registration.
            print('Не удалось подготовить тему регистрации:',exc,flush=True)

    def registration_rows(self, offset=0, limit=8):
        return self.db.execute('''
            SELECT r.chat, r.name, COALESCE(c.phone,'') AS phone,
                   COALESCE(c.username,'') AS username, u.topic
            FROM conference_registrations r
            LEFT JOIN registration_contacts c ON c.chat=r.chat
            LEFT JOIN users u ON u.chat=r.chat
            ORDER BY r.chat LIMIT ? OFFSET ?
        ''', (limit,offset)).fetchall()

    def registration_row(self, chat):
        return self.db.execute('''
            SELECT r.chat, r.name, COALESCE(c.phone,'') AS phone,
                   COALESCE(c.username,'') AS username, u.topic
            FROM conference_registrations r
            LEFT JOIN registration_contacts c ON c.chat=r.chat
            LEFT JOIN users u ON u.chat=r.chat WHERE r.chat=?
        ''', (chat,)).fetchone()

    @staticmethod
    def registration_description(row):
        name = ' '.join(row['name'].split()) or 'Имя не указано'
        phone = row['phone'] or 'Телефон не передан'
        username = '@' + row['username'] if row['username'] else 'Username не указан'
        return f'{name}\nТелефон: {phone}\nTelegram: {username}\nID: {row["chat"]}'

    def render_user_menu(self, cid, page=0, message_id=None, target=None, notice=''):
        # Rotate the nonce at every screen. Only the current private owner menu is actionable.
        nonce = secrets.token_hex(8)
        state = {'nonce':nonce,'expires':time.monotonic()+600,'page':page,'target':None,'ids':set()}
        def button(label, action, value):
            return {'text':label,'callback_data':f'usr:{nonce}:{action}:{value}'}
        buttons = []
        if target is not None:
            row = self.registration_row(target)
            if row is not None:
                state['target'] = target
                state['snapshot'] = tuple(row)
                text = ('Удалить выбранную регистрацию из базы бота?\n\n' +
                        self.registration_description(row) +
                        '\n\nУчастник перестанет получать напоминания, пока снова не подтвердит регистрацию. '
                        'Старая тема, сообщения и запись на сайте останутся.')
                buttons = [[button('🗑 Да, удалить','d',target),button('Отмена','p',page)]]
            else:
                notice = 'Регистрация уже отсутствует.'
        if state['target'] is None:
            count = self.db.execute('SELECT COUNT(*) FROM conference_registrations').fetchone()[0]
            pages = max(1,(count+7)//8)
            page = max(0,min(page,pages-1))
            state['page'] = page
            rows = self.registration_rows(page*8)
            lines = [f'Регистрации в боте: {count}\nСтраница {page+1} из {pages}']
            if notice:
                lines.insert(0,notice)
            for i,row in enumerate(rows, page*8+1):
                chat = row['chat']
                state['ids'].add(chat)
                lines.append(f'{i}. '+self.registration_description(row))
                name = ' '.join(row['name'].split()) or str(chat)
                buttons.append([button(f'{i}. {name[:45]}','s',chat)])
            if not rows:
                lines.append('Подтверждённых регистраций пока нет.')
            nav = []
            if page > 0:
                nav.append(button('◀ Назад','p',page-1))
            if page+1 < pages:
                nav.append(button('Далее ▶','p',page+1))
            if nav:
                buttons.append(nav)
            buttons.append([button('Закрыть','x',0)])
            text = '\n\n'.join(lines)
        markup = {'inline_keyboard':buttons}
        if message_id is None:
            message = self.api.call('sendMessage',chat_id=cid,text=text,reply_markup=markup)
            message_id = message['message_id']
        else:
            self.api.call('editMessageText',chat_id=cid,message_id=message_id,text=text,reply_markup=markup)
        state['message_id'] = message_id
        self.user_menu = state

    def reset_test_user(self, cid, arg):
        if str(cid) != self.setting('owner'):
            return self.send(cid, 'Эта функция доступна только организатору.')
        if arg:
            return self.send(cid, 'Отправьте /user без параметров и выберите регистрацию из списка.')
        self.user_menu = None
        return self.render_user_menu(cid)

    def user_menu_callback(self, query):
        sender = query.get('from') or {}
        msg = query.get('message') or {}
        chat = msg.get('chat') or {}
        cid = sender.get('id')
        def answer(text=''):
            params = {'callback_query_id':query['id']}
            if text:
                params['text'] = text
                params['show_alert'] = True
            return self.api.call('answerCallbackQuery',**params)
        if (str(cid) != self.setting('owner') or chat.get('id') != cid
                or chat.get('type') != 'private'):
            return answer('Нет доступа.')
        data = query.get('data') or ''
        match = re.fullmatch(r'usr:([a-f0-9]{16}):([psdx]):(\d{1,18})',data)
        state = self.user_menu
        if (not match or not state or state['expires'] < time.monotonic()
                or match[1] != state['nonce'] or msg.get('message_id') != state['message_id']):
            return answer('Меню устарело. Отправьте /user заново.')
        action, value = match[2], int(match[3])
        mid, page = state['message_id'], state['page']
        if action == 's':
            if state['target'] is not None or value not in state['ids']:
                return answer('Выберите регистрацию из списка.')
            answer()
            return self.render_user_menu(cid,page,mid,target=value)
        if action == 'p':
            allowed = {page} if state['target'] is not None else {page-1,page+1}
            if value not in allowed or value < 0:
                return answer('Страница недоступна.')
            answer()
            return self.render_user_menu(cid,value,mid)
        if action == 'x' and state['target'] is None:
            answer()
            self.user_menu = None
            return self.api.call('editMessageText',chat_id=cid,message_id=mid,text='Список регистраций закрыт.',
                                 reply_markup={'inline_keyboard':[]})
        if action != 'd' or state['target'] != value:
            return answer('Сначала выберите регистрацию и подтвердите удаление.')
        answer()
        self.user_menu = None
        # The confirmation is single-use. Serialize with in-flight scheduled deliveries.
        with CONFERENCE_DELIVERY_LOCK:
            with self.db:
                current = self.registration_row(value)
                if current is None or tuple(current) != state['snapshot']:
                    notice = 'Регистрация изменилась или уже удалена. Проверьте список.'
                else:
                    for table in ('conference_delivery','registration_cards','registration_contacts',
                                  'conference_registrations','users'):
                        self.db.execute('DELETE FROM '+table+' WHERE chat=?',(value,))
                    notice = '✅ Выбранная регистрация удалена из базы бота.'
        # Site records, used invite bindings, Telegram history and operator access stay intact.
        return self.render_user_menu(cid,page,mid,notice=notice)

    def conference_admin(self, cid, cmd, arg):
        # Only the existing owner, in the owner's private chat.
        if str(cid) != self.setting('owner'):
            return self.send(cid, 'Эта функция доступна только организатору.')
        if cmd == '/conference':
            try:
                config = configure_conference(*arg.split())
            except (TypeError, ValueError):
                return self.send(cid, 'Формат: /conference ссылка_Zoom идентификатор_без_пробелов код_доступа')
            self.set('conference_config', json.dumps(config, ensure_ascii=False))
            return self.send(cid, 'Данные Zoom сохранены. Автоматические напоминания включены для подтверждённых участников.')
        if cmd == '/reglink':
            if datetime.now(timezone.utc) >= EVENT_END:
                return self.send(cid, 'Конференция уже завершилась.')
            code = create_registration_link(self.db, arg)
            return self.send(cid, 'Персональная одноразовая ссылка участника:\n' + self.public_link + '?start=' + code)
        if cmd == '/register':
            parts = arg.split(maxsplit=1)
            if not parts or not re.fullmatch(r'\d{1,16}', parts[0]) or not self.user(int(parts[0])):
                return self.send(cid, 'Укажите Telegram ID участника, который уже открыл бота, и имя из формы (если известно).')
            chat = int(parts[0])
            name = parts[1] if len(parts) == 2 else ''
            register_chat(self.db, chat, name)
            return self.send(cid, 'Участник подтверждён. Приветствие и напоминания отправляются автоматически при наличии данных Zoom.')
        if cmd == '/conference_status':
            registered = self.db.execute('SELECT COUNT(*) FROM conference_registrations').fetchone()[0]
            eligible = self.db.execute('SELECT COUNT(*) FROM conference_registrations r JOIN users u ON r.chat=u.chat WHERE u.active=1').fetchone()[0]
            rows = self.db.execute('SELECT event,status,COUNT(*) FROM conference_delivery GROUP BY event,status ORDER BY event,status').fetchall()
            lines = [f'{r[0]} — {r[1]}: {r[2]}' for r in rows]
            return self.send(cid, 'Zoom: ' + ('настроен' if conference_config(self.db) else 'не настроен') +
                             f'\nПодтверждённых регистраций: {registered}\nПолучателей напоминаний: {eligible}\n' +
                             ('\n'.join(lines) or 'Рассылок ещё не было.'))

    def private(self, msg, cmd, arg):
        cid = msg['chat']['id']; p = self.user(cid)
        if cmd == '/user':
            return self.reset_test_user(cid, arg)
        if cmd in ('/conference', '/reglink', '/register', '/conference_status'):
            return self.conference_admin(cid, cmd, arg)
        if cmd == '/id':
            return self.send(cid, f'Ваш Telegram ID: {msg["from"]["id"]}')
        if cmd in ('/start', '/help'):
            if not self.setting('group'):
                return self.send(cid, 'Здравствуйте! Служба поддержки Оптики 2027 пока недоступна. Пожалуйста, попробуйте немного позже.')
            if not p:
                f = msg['from']; name = ' '.join(filter(None,[f.get('first_name'), f.get('last_name')])) or 'Участник'
                with self.db:
                    self.db.execute('INSERT OR IGNORE INTO users(chat,name) VALUES(?,?)',(cid,name[:80]))
            if cmd == '/start' and arg.startswith('site_'):
                try:
                    name, phone = site_registration_details(arg, cid)
                except SiteRegistrationError as exc:
                    return self.send(cid, str(exc))
                # Same receipt can be retried by its original Telegram account.
                # Preserve subscriptions and prior delivery history; update the form name.
                with self.db:
                    self.db.execute('INSERT INTO conference_registrations(chat,name) VALUES(?,?) '
                                    'ON CONFLICT(chat) DO UPDATE SET name=excluded.name', (cid,name))
                self.save_registration_contact(cid, msg['from'], phone)
            if cmd == '/start' and arg.startswith('reg_'):
                if not redeem_registration_link(self.db, cid, arg) and not self.db.execute(
                        'SELECT 1 FROM conference_registrations WHERE chat=?', (cid,)).fetchone():
                    return self.send(cid, 'Ссылка регистрации недействительна или уже использована. Напишите организаторам, если нужна помощь.')
            registration = self.db.execute('SELECT name FROM conference_registrations WHERE chat=?', (cid,)).fetchone()
            if registration:
                self.save_registration_contact(cid, msg['from'])
                if cmd == '/start':
                    self.prepare_registration_topic(cid)
                config = conference_config(self.db)
                if config and datetime.now(timezone.utc) < EVENT_END:
                    result = deliver_conference(self.db, self.api, WELCOME, cid, registration[0], config)
                    if result == 'sent':
                        return
                    if result == 'rate_limited':
                        return self.send(cid, 'Регистрация подтверждена. Сообщение с деталями придёт чуть позже.')
                elif not config:
                    return self.send(cid, 'Регистрация подтверждена. Ссылка для входа и напоминания придут в этот чат после настройки организаторами.')
                return self.send(cid, 'Здравствуйте! 👋\n\nВы в чате поддержки конференции «Оптики 2027». Здесь можно задать вопросы организаторам.')
            return self.send(cid, 'Здравствуйте! 👋\n\nДобро пожаловать в чат поддержки конференции «Оптики 2027».\n\n📅 17 и 18 декабря\n⏰ 10:00–11:30 по Москве\n\nЗдесь вы можете задать любые вопросы об участии, регистрации и организации конференции. Просто напишите сообщение — команда организаторов ответит вам в этом чате.\n\nПосле подтверждения регистрации ссылка Zoom и напоминания о конференции придут сюда.')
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
            group = int(self.setting('group'))
            topic = self.ensure_topic(p)
            try:
                self.copy(msg, group, topic)
            except ApiError as exc:
                # A definite rejection means the message was not delivered.
                # Never resend on an ambiguous network failure or unrelated HTTP 400.
                if exc.topic_problem == 'missing' and not first:
                    print('Сохранённая тема отсутствует; создаём новую тему участника.', flush=True)
                    with self.db:
                        self.db.execute('UPDATE users SET topic=NULL WHERE chat=? AND topic=?', (cid, topic))
                    topic = self.ensure_topic(self.user(cid))
                    first = True
                    self.copy(msg, group, topic)
                elif exc.topic_problem == 'closed' and not first:
                    print('Тема закрыта; открываем её для нового обращения.', flush=True)
                    self.api.call('reopenForumTopic', chat_id=group, message_thread_id=topic)
                    self.copy(msg, group, topic)
                else:
                    raise
        except ApiError as e:
            print(e, flush=True)
            return self.send(cid,'Не удалось подтвердить передачу сообщения организаторам. Пожалуйста, попробуйте позже.')
        if self.db.execute('SELECT 1 FROM conference_registrations WHERE chat=?',(cid,)).fetchone():
            self.save_registration_contact(cid,msg['from'])
            try:
                self.post_registration_card(cid,topic)
            except ApiError as exc:
                print('Не удалось обновить карточку регистрации:',exc,flush=True)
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
        query = update.get('callback_query')
        if query and isinstance(query.get('data'),str) and query['data'].startswith('usr:'):
            return self.user_menu_callback(query)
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
                params = {'timeout':25,'allowed_updates':['message','callback_query']}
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
        db_path = data / f'bot-{me["id"]}.sqlite3'
        bot = Bot(api,me,db_path)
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
        threading.Thread(target=conference_worker, args=(db_path, Telegram(token)), daemon=True, name='conference-scheduler').start()
        bot.poll()
    except KeyboardInterrupt:
        print('\nБот остановлен.')
    except (ApiError,ValueError,OSError,sqlite3.Error) as e:
        print('Ошибка запуска:',str(e) if isinstance(e,(ApiError,ValueError)) else type(e).__name__, flush=True)
        raise SystemExit(1) from None

if __name__=='__main__':
    main()
