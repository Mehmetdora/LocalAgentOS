from importlib import metadata
from pathlib import Path
import argparse
import json
import os
import shutil
import sqlite3
import subprocess
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
parser = argparse.ArgumentParser(description='Model çalıştırmadan yerel altyapıyı kontrol eder.')
parser.add_argument('--browser', action='store_true', help='Yerel Chromium açılış testi de yapar.')
args = parser.parse_args()


def check(label, operation):
    try:
        print(f'OK   {label}: {operation()}')
    except Exception as error:
        print(f'WARN {label}: {error}')


def command(*args):
    return subprocess.check_output(args, text=True, stderr=subprocess.STDOUT, timeout=10).strip()


def get_json(url):
    with urllib.request.urlopen(url, timeout=5) as response:
        return json.load(response)


def database_check():
    with sqlite3.connect(ROOT / 'database/agents.db') as db:
        return db.execute('PRAGMA integrity_check').fetchone()[0]


def chromium_check():
    os.environ['PLAYWRIGHT_BROWSERS_PATH'] = str(ROOT / 'browsers')
    from playwright.sync_api import sync_playwright
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page()
        page.set_content('<title>Local AI</title><h1>OK</h1>')
        assert page.title() == 'Local AI'
        browser.close()
    return 'yerel sayfa testi başarılı'


for package in ('httpx', 'pydantic', 'pytest', 'playwright', 'mcp', 'fastapi', 'uvicorn', 'PyYAML', 'ddgs'):
    check(package, lambda package=package: metadata.version(package))
check('SQLite', database_check)
check('Git', lambda: command('git', '--version'))
check('Node', lambda: command('node', '--version'))
check('OpenCode', lambda: command(str(ROOT / 'scripts/opencode-local'), '--version'))
check('Docker Compose', lambda: command('docker', 'compose', 'version'))
check('systemd', lambda: command('systemd', '--version').splitlines()[0])
check('Docker daemon', lambda: command('docker', 'info', '--format', '{{.ServerVersion}}'))
check('GPU', lambda: command('nvidia-smi', '--query-gpu=name,memory.total', '--format=csv,noheader'))
check('Ollama', lambda: get_json('http://127.0.0.1:11434/api/version')['version'])
check('Mevcut modeller', lambda: [item['name'] for item in get_json('http://127.0.0.1:11434/api/tags')['models']])
check('Aktif modeller', lambda: [item['name'] for item in get_json('http://127.0.0.1:11434/api/ps')['models']])
check('Context7', lambda: command(str(ROOT / 'integrations/context7/node_modules/.bin/context7-mcp'), '--version'))
if args.browser:
    check('Chromium', chromium_check)
