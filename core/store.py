from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
DB = ROOT / 'database' / 'agents.db'
ROLES = ('supervisor', 'coder', 'researcher', 'tester', 'reviewer')
TERMINAL = ('completed', 'failed', 'cancelled')


def now():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def uid():
    return uuid4().hex


def encode(value):
    return json.dumps(value, ensure_ascii=False)


@contextmanager
def connect():
    db = sqlite3.connect(DB, timeout=15)
    db.row_factory = sqlite3.Row
    db.execute('PRAGMA foreign_keys=ON')
    db.execute('PRAGMA busy_timeout=15000')
    try:
        with db:
            yield db
    finally:
        db.close()


def row(item):
    if item is None:
        return None
    data = dict(item)
    for key in list(data):
        if key.endswith('_json'):
            value = data.pop(key)
            data[key[:-5]] = json.loads(value) if value is not None else None
    return data


def query(sql, params=()):
    with connect() as db:
        return [row(item) for item in db.execute(sql, params)]


def one(sql, params=()):
    with connect() as db:
        return row(db.execute(sql, params).fetchone())


def execute(sql, params=()):
    with connect() as db:
        return db.execute(sql, params).rowcount


def event(run_id, kind, data, task_id=None, db=None):
    params = (run_id, task_id, kind, encode(data), now())
    sql = 'INSERT INTO events(run_id, task_id, event_type, data_json, created_at) VALUES(?,?,?,?,?)'
    if db is not None:
        db.execute(sql, params)
    else:
        execute(sql, params)


def init():
    DB.parent.mkdir(exist_ok=True)
    with connect() as db:
        db.execute('PRAGMA journal_mode=WAL')
        db.executescript((ROOT / 'database/schema.sql').read_text())
        additions = {
            'runs': {'title': "TEXT NOT NULL DEFAULT ''", 'paused': 'INTEGER NOT NULL DEFAULT 0',
                     'started_at': 'TEXT', 'finished_at': 'TEXT', 'error': 'TEXT', 'workspace': 'TEXT',
                     'settings_json': "TEXT NOT NULL DEFAULT '{}'", 'result': 'TEXT', 'scheduled_at': 'TEXT',
                     'outcome': 'TEXT', 'last_dispatched_at': 'TEXT', 'plan_json': "TEXT NOT NULL DEFAULT '{}'",
                     'revision': 'INTEGER NOT NULL DEFAULT 0', 'stagnant_steps': 'INTEGER NOT NULL DEFAULT 0', 'route_json': "TEXT NOT NULL DEFAULT '{}'", 'scope_json': "TEXT NOT NULL DEFAULT '{}'"},
            'tasks': {'model': 'TEXT', 'started_at': 'TEXT', 'finished_at': 'TEXT', 'prompt_tokens': 'INTEGER DEFAULT 0',
                      'output_tokens': 'INTEGER DEFAULT 0', 'duration_ms': 'INTEGER DEFAULT 0', 'load_ms': 'INTEGER DEFAULT 0',
                      'eval_ms': 'INTEGER DEFAULT 0', 'error': 'TEXT', 'partial': "TEXT DEFAULT ''",
                      'assignment_id': 'TEXT', 'acceptance': "TEXT DEFAULT ''", 'signature': 'TEXT',
                      'effective_num_ctx': 'INTEGER', 'context_reductions': 'INTEGER NOT NULL DEFAULT 0', 'thinking_tokens_est': 'INTEGER DEFAULT 0', 'answer_tokens_est': 'INTEGER DEFAULT 0', 'retry_prompt_tokens': 'INTEGER DEFAULT 0', 'retry_output_tokens': 'INTEGER DEFAULT 0', 'tool_checkpoint_json': "TEXT NOT NULL DEFAULT '{}'"},
        }
        for table, columns in additions.items():
            existing = {item['name'] for item in db.execute(f'PRAGMA table_info({table})')}
            for name, declaration in columns.items():
                if name not in existing:
                    db.execute(f'ALTER TABLE {table} ADD COLUMN {name} {declaration}')
        db.executescript('''
        CREATE TABLE IF NOT EXISTS approvals (
          id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES runs(id), task_id TEXT NOT NULL REFERENCES tasks(id),
          kind TEXT NOT NULL, request_json TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending',
          created_at TEXT NOT NULL, decided_at TEXT, result_json TEXT
        );
        CREATE TABLE IF NOT EXISTS worker_state (
          key TEXT PRIMARY KEY, value TEXT NOT NULL
        );
        INSERT OR IGNORE INTO worker_state(key,value) VALUES('queue_paused','0');
        CREATE TABLE IF NOT EXISTS samples (
          id INTEGER PRIMARY KEY, run_id TEXT NOT NULL REFERENCES runs(id), sample_json TEXT NOT NULL, created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS events_run_id ON events(run_id,id);
        CREATE INDEX IF NOT EXISTS samples_run_id ON samples(run_id,id);
        CREATE INDEX IF NOT EXISTS approvals_run_status ON approvals(run_id,status);
        ''')
        # Migrate the former five-role CHECK while preserving all rows and dependent FKs.
        schema=db.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='tasks'").fetchone()[0]
        if "'operator'" not in schema:
            db.commit();db.execute('PRAGMA foreign_keys=OFF')
            try:
                db.execute('BEGIN IMMEDIATE')
                rebuilt=schema.replace('CREATE TABLE tasks','CREATE TABLE tasks_new',1).replace("'tester','reviewer'))","'tester','reviewer','operator'))")
                if "'operator'" not in rebuilt:raise RuntimeError('Tasks schema migration failed safely.')
                db.execute(rebuilt)
                columns=','.join(r['name'] for r in db.execute('PRAGMA table_info(tasks)'))
                db.execute(f'INSERT INTO tasks_new(rowid,{columns}) SELECT rowid,{columns} FROM tasks')
                db.execute('DROP TABLE tasks');db.execute('ALTER TABLE tasks_new RENAME TO tasks')
                db.execute('CREATE INDEX tasks_run_status ON tasks(run_id,status)')
                if db.execute('PRAGMA foreign_key_check').fetchone():raise RuntimeError('Foreign key migration validation failed.')
                db.commit()
            except BaseException:
                db.rollback();raise
            finally:db.execute('PRAGMA foreign_keys=ON')
        # A command interrupted by a process exit needs a new explicit approval.
        db.execute("UPDATE approvals SET status='interrupted', decided_at=? WHERE status='executing'", (now(),))
        # Historical tool failures are corrected while retaining the original result and events.
        from .policy import failed_tool
        for t in db.execute("SELECT id,run_id,result_json FROM tasks WHERE status='completed' AND result_json IS NOT NULL").fetchall():
            result=json.loads(t['result_json']);tool=result.get('tool_result')
            if tool is not None and failed_tool(tool):
                result['original_outcome']=result.get('outcome');result['outcome']='blocked';result['tool_status']='failed';result['task_outcome']='failed'
                reason=str(tool.get('error') or tool.get('status') or f"Araç exit code: {tool.get('exit_code')}")
                db.execute("UPDATE tasks SET status='failed',result_json=?,error=? WHERE id=?",(encode(result),reason,t['id']))
                event(t['run_id'],'task.status_reconciled',{'original_status':'completed','corrected_status':'failed','reason':reason},t['id'],db)
        for r in db.execute("SELECT id,status,plan_json FROM runs WHERE status IN ('completed','failed','cancelled')").fetchall():
            settle_children(db,r['id'],r['status'],json.loads(r['plan_json']))
        db.execute("UPDATE tasks SET status='pending',partial='' WHERE status='running' AND run_id IN (SELECT id FROM runs WHERE status NOT IN ('completed','failed','cancelled'))")
        db.execute("UPDATE runs SET status='pending' WHERE status='running'")


def create_run(objective, title, settings, scheduled_at=None, route=None, scope=None):
    run_id = uid()
    workspace = ROOT / 'workspaces' / run_id
    workspace.mkdir(parents=True, exist_ok=False)
    route=route or {'strategy':'multi','role':'supervisor','reason':'Explicit workflow','complexity':'complex'}
    scope=scope or {'mode':'sandbox','grants':[]}
    with connect() as db:
        db.execute('INSERT INTO runs(id,objective,title,status,created_at,updated_at,workspace,settings_json,scheduled_at,route_json,scope_json) VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                   (run_id, objective, title, 'pending', now(), now(), str(workspace), encode(settings), scheduled_at,encode(route),encode(scope)))
        add_task(run_id, route['role'], objective, db=db)
        event(run_id,'run.routed',{'route':route,'scope':scope},db=db)
        event(run_id, 'run.created', {'objective': objective, 'workspace': str(workspace), 'scheduled_at': scheduled_at}, db=db)
    return get_run(run_id)


def add_task(run_id, role, objective, db=None, assignment_id=None, acceptance=''):
    task_id = uid()
    args = (task_id, run_id, role, objective, now(), assignment_id or task_id, acceptance)
    sql = 'INSERT INTO tasks(id,run_id,role,objective,updated_at,assignment_id,acceptance) VALUES(?,?,?,?,?,?,?)'
    if db is not None:
        db.execute(sql, args)
        event(run_id, 'task.queued', {'role': role, 'objective': objective}, task_id, db)
    else:
        with connect() as conn:
            conn.execute(sql, args)
            event(run_id, 'task.queued', {'role': role, 'objective': objective}, task_id, conn)
    return task_id


RUN_SELECT = '''SELECT r.*, (SELECT COUNT(*) FROM tasks t WHERE t.run_id=r.id) task_count,
 (SELECT COUNT(*) FROM tasks t WHERE t.run_id=r.id AND t.status='completed') completed_count,
 (SELECT COUNT(*) FROM tasks t WHERE t.run_id=r.id AND t.status IN ('completed','failed')) processed_count,
 (SELECT COALESCE(SUM(thinking_tokens_est),0) FROM tasks t WHERE t.run_id=r.id) thinking_tokens_est,
 (SELECT COALESCE(SUM(answer_tokens_est),0) FROM tasks t WHERE t.run_id=r.id) answer_tokens_est,
 (SELECT COALESCE(SUM(retry_prompt_tokens),0) FROM tasks t WHERE t.run_id=r.id) retry_prompt_tokens,
 (SELECT COALESCE(SUM(retry_output_tokens),0) FROM tasks t WHERE t.run_id=r.id) retry_output_tokens,
 (SELECT COALESCE(SUM(attempts),0) FROM tasks t WHERE t.run_id=r.id) model_attempts,
 (SELECT COUNT(*) FROM events e WHERE e.run_id=r.id AND e.event_type='model.request') model_calls,
 (SELECT COALESCE(SUM(prompt_tokens),0) FROM tasks t WHERE t.run_id=r.id) prompt_tokens,
 (SELECT COALESCE(SUM(output_tokens),0) FROM tasks t WHERE t.run_id=r.id) output_tokens,
 (SELECT COUNT(*) FROM approvals a WHERE a.run_id=r.id AND a.status='pending') pending_approvals
 FROM runs r'''


def list_runs():
    return query(RUN_SELECT + ' ORDER BY created_at DESC, rowid DESC LIMIT 200')


def get_run(run_id):
    return one(RUN_SELECT + ' WHERE r.id=?', (run_id,))


def detail(run_id):
    run = get_run(run_id)
    if not run:
        return None
    run['tasks'] = query('SELECT * FROM tasks WHERE run_id=? ORDER BY rowid', (run_id,))
    run['events'] = query('SELECT * FROM (SELECT * FROM events WHERE run_id=? ORDER BY id DESC LIMIT 500) ORDER BY id', (run_id,))
    run['approvals'] = query('SELECT * FROM approvals WHERE run_id=? ORDER BY created_at,rowid', (run_id,))
    run['samples'] = query('SELECT * FROM (SELECT * FROM samples WHERE run_id=? ORDER BY id DESC LIMIT 300) ORDER BY id', (run_id,))
    return run


def queue_paused():
    state = one("SELECT value FROM worker_state WHERE key='queue_paused'")
    return bool(state and state['value']=='1')


def set_queue_paused(paused):
    execute("UPDATE worker_state SET value=? WHERE key='queue_paused'", ('1' if paused else '0',))


def settle_children(db,run_id,status,plan=None):
    if plan is None:plan=json.loads(db.execute('SELECT plan_json FROM runs WHERE id=?',(run_id,)).fetchone()[0])
    stamp=now()
    db.execute("UPDATE tasks SET status='cancelled',finished_at=?,updated_at=? WHERE run_id=? AND status IN ('pending','running')",(stamp,stamp,run_id))
    db.execute("UPDATE approvals SET status='cancelled',decided_at=? WHERE run_id=? AND status IN ('pending','approved','executing')",(stamp,run_id))
    if plan and (plan.get('status') in ('running','needs_review') or any(step.get('status') in ('running','pending') for step in plan.get('steps',[]))):
        for step in plan.get('steps',[]):
            if step.get('status')=='running':step['status']='cancelled' if status=='cancelled' else 'blocked'
            elif step.get('status')=='pending':step['status']='skipped'
        plan['status']='cancelled' if status=='cancelled' else 'failed' if status=='failed' else 'completed'
        db.execute('UPDATE runs SET plan_json=? WHERE id=?',(encode(plan),run_id))


def finish_run(run_id, status, result=None, error=None, outcome=None, db=None):
    if db is None:
        with connect() as connection:return finish_run(run_id,status,result,error,outcome,connection)
    stamp=now()
    updated=db.execute("UPDATE runs SET status=?,result=?,error=?,outcome=?,paused=0,finished_at=?,updated_at=? WHERE id=? AND status NOT IN ('completed','failed','cancelled')",(status,result,error,outcome,stamp,stamp,run_id)).rowcount
    if updated:
        settle_children(db,run_id,status)
        event(run_id,'run.'+status,{'result':result,'error':error,'outcome':outcome},db=db)
    return updated


def workspace_path(run_id, name=''):
    run = get_run(run_id)
    if not run or not run['workspace']:
        raise ValueError('Çalışma alanı bulunamadı.')
    root = Path(run['workspace']).resolve()
    if root != (ROOT / 'workspaces' / run_id).resolve() or root.parent != (ROOT / 'workspaces').resolve():
        raise ValueError('Geçersiz çalışma alanı.')
    path = (root / name).resolve()
    if not path.is_relative_to(root):
        raise ValueError('Çalışma alanı dışına erişilemez.')
    return path
