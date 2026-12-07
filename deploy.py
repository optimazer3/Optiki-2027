"""Run as root on the existing OptiConf Ubuntu VPS. Never replaces token or live DB."""
import grp
import os
import pwd
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

BASE = Path('/opt/optiki-bot')
APP = BASE / 'Optiki 2027 bot'
DATA = APP / 'local-data'
ENV = BASE / '.env'
SERVICE = 'optiki-bot.service'
UNIT = Path('/etc/systemd/system') / SERVICE
STAGE = Path(__file__).resolve().parent
FILES = ('bot.py', 'test_bot.py')
UNIT_TEXT = '''[Unit]
Description=Optiki 2027 Telegram Bot
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=optiki-bot
Group=optiki-bot
WorkingDirectory=/opt/optiki-bot/Optiki 2027 bot
EnvironmentFile=/opt/optiki-bot/.env
ExecStart=/usr/bin/python3 -u "/opt/optiki-bot/Optiki 2027 bot/bot.py"
Restart=always
RestartSec=5
NoNewPrivileges=true
UMask=0077

[Install]
WantedBy=multi-user.target
'''


def run(*args, check=True, capture=False, cwd=None):
    return subprocess.run(args, check=check, text=True, capture_output=capture, cwd=cwd)


def prop(name):
    return run('systemctl','show',SERVICE,'--property='+name,'--value',capture=True).stdout.strip()


def active():
    return run('systemctl','is-active','--quiet',SERVICE,check=False).returncode == 0


def replace(src, dst, gid, mode=0o640):
    temp = dst.with_name('.'+dst.name+'.update')
    try:
        shutil.copyfile(src,temp)
        os.chown(temp,0,gid)
        os.chmod(temp,mode)
        os.replace(temp,dst)
    finally:
        temp.unlink(missing_ok=True)


def ready():
    # Verify a readiness message from the current service invocation only.
    deadline=time.monotonic()+65
    while time.monotonic()<deadline:
        if active():
            invocation=prop('InvocationID')
            if re.fullmatch(r'[0-9a-f]{32}',invocation) and invocation != '0'*32:
                logs=run('journalctl','--no-pager','-o','cat','_SYSTEMD_INVOCATION_ID='+invocation,check=False,capture=True).stdout
                if 'Бот готов к работе.' in logs and active() and prop('InvocationID')==invocation:
                    return True
        time.sleep(2)
    return False


def main():
    if os.geteuid()!=0 or not (APP/'bot.py').is_file():
        raise RuntimeError('Expected existing bot at /opt/optiki-bot/Optiki 2027 bot; run as root.')
    if not ENV.is_file() or not re.search(r'^TELEGRAM_BOT_TOKEN=\d+:[A-Za-z0-9_-]+\s*$',ENV.read_text(),re.M):
        raise RuntimeError('Token missing or invalid in existing .env; no code changed.')
    print('1/4 Checking new code...',flush=True)
    run(sys.executable,'-m','unittest','-v','test_bot',cwd=STAGE)
    existing=prop('LoadState')=='loaded'
    was_active=active()
    if existing:
        if prop('WorkingDirectory')!=str(APP) or prop('User')!='optiki-bot' or str(APP/'bot.py') not in prop('ExecStart'):
            raise RuntimeError('Existing service differs from expected configuration; not modified.')
    else:
        if UNIT.exists() or prop('LoadState') not in ('not-found',''):
            raise RuntimeError('Unexpected service state; not modified.')
    try:
        account=pwd.getpwnam('optiki-bot')
    except KeyError:
        run('useradd','--system','--user-group','--no-create-home','--shell','/usr/sbin/nologin','optiki-bot')
        account=pwd.getpwnam('optiki-bot')
    gid=grp.getgrnam('optiki-bot').gr_gid
    os.chown(ENV,0,0);os.chmod(ENV,0o600)
    for directory in (BASE,APP):
        os.chown(directory,0,gid);os.chmod(directory,0o750)
    DATA.mkdir(exist_ok=True)
    for p in (DATA,*DATA.rglob('*')):
        if p.is_symlink():
            raise RuntimeError('Unexpected symlink in local-data; aborting.')
        os.chown(p,account.pw_uid,gid);os.chmod(p,0o700 if p.is_dir() else 0o600)
    backups=BASE/'backups';backups.mkdir(exist_ok=True,mode=0o700);os.chown(backups,0,0);os.chmod(backups,0o700)
    backup=backups/datetime.now().strftime('%Y%m%d-%H%M%S-%f');backup.mkdir(mode=0o700)
    print('2/4 Stopping only the bot and backing up...',flush=True)
    if existing: run('systemctl','stop',SERVICE)
    changed=False; created=False
    try:
        for name in FILES:
            if (APP/name).exists(): shutil.copy2(APP/name,backup/name)
        for database in DATA.glob('*.sqlite3'):
            with sqlite3.connect(database) as source, sqlite3.connect(backup/database.name) as target:
                source.backup(target)
        print('3/4 Installing code (token and live database preserved)...',flush=True)
        changed=True
        for name in FILES: replace(STAGE/name,APP/name,gid)
        if not existing:
            UNIT.write_text(UNIT_TEXT);os.chmod(UNIT,0o644);created=True
        run('systemctl','daemon-reload')
        run('systemctl','reset-failed',SERVICE,check=False,capture=True)
        run('systemctl','start',SERVICE)
        print('4/4 Checking Telegram startup...',flush=True)
        if not ready(): raise RuntimeError('New version did not report readiness in the service journal.')
        run('systemctl','enable',SERVICE)
    except Exception:
        print('Update failed; restoring previous code.',flush=True)
        run('systemctl','stop',SERVICE,check=False)
        if changed:
            for name in FILES:
                if (backup/name).is_file(): replace(backup/name,APP/name,gid)
                else: (APP/name).unlink(missing_ok=True)
        if created:
            run('systemctl','disable',SERVICE,check=False);UNIT.unlink(missing_ok=True);run('systemctl','daemon-reload')
        if was_active:
            run('systemctl','reset-failed',SERVICE,check=False,capture=True)
            result=run('systemctl','start',SERVICE,check=False)
            print('Previous service restart requested.' if result.returncode==0 else 'Previous service restart failed; check journal.',flush=True)
        print('Backup: '+str(backup),flush=True)
        raise
    print('UPDATE OK. Service active; automatic startup enabled.',flush=True)
    print('Backup: '+str(backup),flush=True)
    print('Run /link in the organizers group to get the public URL.',flush=True)

if __name__=='__main__':
    os.umask(0o077)
    try: main()
    except Exception as exc:
        print('ERROR:',str(exc),file=sys.stderr,flush=True)
        sys.exit(1)
