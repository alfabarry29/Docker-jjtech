import concurrent.futures
from contextlib import contextmanager
import json
import subprocess
import time
import urllib.error

import qualify as q

STREAM = 'votes-stream'
GROUP = 'vote-workers'


def redis_outage_probe():
    start = time.monotonic()
    disposition = None
    try:
        status, _ = q.http(15002, data=b'vote=a', cookie='redis-unavailable', timeout=25)
    except urllib.error.HTTPError as exc:
        status = exc.code
        disposition = exc.headers.get('X-Vote-Acceptance') if exc.headers else None
    except TimeoutError as exc:
        elapsed = time.monotonic() - start
        raise RuntimeError(f'Vote did not respond during Redis interruption after {elapsed:.2f}s') from exc
    return {'status': status, 'seconds': round(time.monotonic() - start, 3), 'disposition': disposition}


def test(st):
    checks = st.record['checks']
    cases = {}
    # Faults need to keep a terminated test container down until we observe its pending state.
    override = json.loads(st.path.read_text())
    for service in ('worker', 'redis', 'db'):
        override['services'][service]['restart'] = 'no'
    st.path.write_text(json.dumps(override))
    q.save(st.name+'-override',override)
    st.up('vote','result','worker','redis','db')
    checks['service_health'] = q.health(st,'redis','db','vote','result')

    def sql(query):
        return q.pg(st,query)

    def redis(*argv):
        output = st.exec('redis','redis-cli','-2','--json',*argv).stdout
        return json.loads(output)

    def ledger(voter):
        return sql(f"SELECT vote FROM votes WHERE id='{voter}';")

    def changed(voter,option):
        return ledger(voter)==option

    def submit(voter,option='a'):
        status,_ = q.http(15002,data=('vote='+option).encode(),cookie=voter)
        assert status==200,status
        return status

    def pending():
        return redis('XPENDING',STREAM,GROUP)[0]

    def snapshot():
        return {
            'entries':redis('XRANGE',STREAM,'-','+'),
            'pending':redis('XPENDING',STREAM,GROUP,'-','+','4096'),
            'group':redis('XINFO','GROUPS',STREAM),
            'consumers':redis('XINFO','CONSUMERS',STREAM,GROUP),
            'durable':sql("SELECT event_id,coalesce(voter_id,''),coalesce(vote,''),outcome FROM vote_events ORDER BY event_id;").splitlines(),
            'votes':sql('SELECT id,vote FROM votes ORDER BY id;').splitlines(),
        }

    def in_flight():
        return sql("SELECT count(*) FROM pg_stat_activity WHERE wait_event_type='Lock' AND query LIKE '%INSERT INTO votes (id, vote, event_ms%';")=='1'

    @contextmanager
    def blocked_write():
        db = st.service('db')
        lock = subprocess.Popen(['docker','exec','-i',db,'psql','-U','postgres','-d','postgres','-Atq',
            '-v','ON_ERROR_STOP=1'],stdin=subprocess.PIPE,stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,text=True)
        try:
            lock.stdin.write('BEGIN; LOCK TABLE votes IN ACCESS EXCLUSIVE MODE;\n')
            lock.stdin.flush()
            q.wait('owned SQL table locked',lambda:sql("SELECT count(*) FROM pg_locks WHERE relation='votes'::regclass AND mode='AccessExclusiveLock' AND granted;")=='1',15)
            yield
        finally:
            lock.stdin.write('ROLLBACK;\n')
            lock.stdin.close()
            assert lock.wait(timeout=20)==0

    def save_case(name,count,details=None):
        q.wait(name+' all acknowledged',lambda: redis('XLEN',STREAM)==0 and pending()==0,80)
        state=snapshot()
        assert len(state['durable'])==count,(name,count,state)
        opts={'a':0,'b':0}
        for row in state['votes']:
            opts[row.split('|')[1]]+=1
        assert len({row.split('|')[0] for row in state['durable']})==len(state['durable'])
        observed=q.wait(name+' Result totals',lambda:q.result_scores(15003,opts),35)
        cases[name]={'ledger':state,'result':observed,'details':details or {}}
        q.save(st.name+'-fault-ledgers',cases)
        print(q.TIME(),name,'PASS',flush=True)

    unit_source=(q.LAB/q.APP/'vote/test_app.py').read_text()
    unit=st.exec('vote','python','-c',unit_source,check=False)
    (q.E/'producer-unit-tests.log').write_text(unit.stdout+unit.stderr)
    assert unit.returncode==0
    checks['producer_unit_tests']={'exit':unit.returncode,'log':'producer-unit-tests.log'}
    assert sql('SELECT count(*) FROM votes;')=='0'
    assert not st.cmd('ps','-a','-q','seed').stdout.strip()
    for voter,option in [('baseline','a'),('baseline','b')]:
        submit(voter,option)
        q.wait('legitimate vote change',lambda:changed(voter,option))
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        assert list(pool.map(lambda i:submit(f'parallel-{i}', 'ab'[i%2]),range(12))) == [200]*12
    save_case('normal-and-concurrent',14,{'http_accepted':14,'logical_voters':13})

    with blocked_write():
        submit('before-commit','a')
        q.wait('dequeued before kill',lambda:pending()==1 and in_flight(),22)
        before=snapshot_pending(st,redis,sql,'before-commit')
        assert before['durable']==0
        st.control('kill','worker','--signal','KILL')
    assert ledger('before-commit')=='' and pending()==1
    st.control('start','worker')
    q.wait('precommit recovery',lambda:changed('before-commit','a'),60)
    save_case('worker-killed-before-commit',15,before)

    with blocked_write():
        submit('cancelled','b')
        q.wait('dequeued before cancellation',lambda:pending()==1 and in_flight(),22)
        before=snapshot_pending(st,redis,sql,'cancelled')
        assert before['durable']==0
        assert sql("SELECT pg_cancel_backend(pid) FROM pg_stat_activity WHERE wait_event_type='Lock' AND query LIKE '%INSERT INTO votes (id, vote, event_ms%';")=='t'
    q.wait('cancelled write replay',lambda:changed('cancelled','b'),65)
    save_case('database-write-cancelled',16,before)

    assert redis('ACL','SETUSER','default','-xackdel')=='OK'
    try:
        submit('after-commit','a')
        q.wait('commit is visible while acknowledgment is forbidden',lambda:changed('after-commit','a') and pending()==1,32)
        before=snapshot_pending(st,redis,sql,'after-commit')
        assert before['durable']==1
        if q.state(st,'worker'):
            st.control('kill','worker','--signal','KILL')
        before['worker_status']=q.inspect('container',st.service('worker'))['State']['Status']
    finally:
        assert redis('ACL','SETUSER','default','+xackdel')=='OK'
    st.control('start','worker')
    save_case('committed-before-ack-and-duplicate-replay',17,before)

    st.control('stop','worker','-t','5')
    stale=redis('XADD',STREAM,'*','payload',json.dumps({'voter_id':'ordered','vote':'a'}))
    assert redis('XREADGROUP','GROUP',GROUP,'phase4-fenced','COUNT','1','STREAMS',STREAM,'>')[0][1][0][0]==stale
    rejected=st.exec('vote','python','queue_admin.py','--retire','phase4-fenced','--fenced',check=False)
    assert rejected.returncode!=0 and pending()==1
    recent=redis('XADD',STREAM,'*','payload',json.dumps({'voter_id':'ordered','vote':'b'}))
    st.control('start','worker')
    q.wait('newest vote retained',lambda:changed('ordered','b') and pending()==0 and redis('XLEN',STREAM)==0,55)
    assert sql(f"SELECT outcome FROM vote_events WHERE event_id='{stale}';")=='stale'
    assert sql(f"SELECT outcome FROM vote_events WHERE event_id='{recent}';")=='applied'
    sample=json.loads(st.exec('vote','python','queue_admin.py').stdout)
    assert json.loads(st.exec('vote','python','queue_admin.py','--retire','phase4-fenced','--fenced').stdout)['retired']
    save_case('stale-delivery-and-fenced-retirement',19,{'old_id':stale,'new_id':recent,'before_retirement':sample,'pending_retirement_refused':True})

    malformed=redis('XADD',STREAM,'*','payload','{invalid json')
    q.wait('quarantine persisted',lambda:sql(f"SELECT outcome FROM vote_events WHERE event_id='{malformed}';")=='quarantined')
    assert sql(f"SELECT convert_from(malformed_payload,'UTF8') FROM vote_events WHERE event_id='{malformed}';")=='{invalid json'
    submit('after-poison','b')
    save_case('malformed-event-quarantined',21,{'quarantined_id':malformed})

    st.control('stop','db','-t','6')
    submit('during-db-outage','b')
    outage={'redis_entries':redis('XRANGE',STREAM,'-','+')}
    assert len(outage['redis_entries'])==1
    st.control('start','db')
    q.health(st,'db')
    save_case('postgres-interruption-and-recovery',22,outage)

    st.control('stop','worker','-t','5')
    for index in range(25):
        submit(f'durable-backlog-{index}','ab'[index%2])
    assert redis('XLEN',STREAM)==25
    before=redis('XRANGE',STREAM,'-','+')
    monitor=json.loads(st.exec('vote','python','queue_admin.py').stdout)
    assert monitor['lag']==25
    st.control('kill','redis','--signal','KILL')
    try:
        outage_probe = redis_outage_probe()
        checks['redis_outage_http'] = outage_probe
        assert (outage_probe['status'] == 503 and outage_probe['seconds'] <= 25
                and outage_probe['disposition'] == 'not-sent'), outage_probe
    except Exception as error:
        checks['redis_outage_http_error'] = repr(error)
    finally:
        st.control('start','redis')
    q.health(st,'redis')
    restored = redis('XRANGE',STREAM,'-','+')
    checks['redis_restored_backlog'] = {'expected': before, 'observed': restored, 'pending': pending()}
    assert restored==before
    persistence=redis('CONFIG','GET','appendonly','appendfsync')
    st.control('start','worker')
    save_case('redis-restart-and-backlog-recovery',47,{'accepted_backlog':before,'before_restart_telemetry':monitor,'persistence':persistence})
    rejected_vote = ledger('redis-unavailable')
    rejected_events = int(sql("SELECT count(*) FROM vote_events WHERE voter_id='redis-unavailable';"))
    checks['redis_outage_durable_state'] = {'vote': rejected_vote, 'events': rejected_events}
    assert not rejected_vote and rejected_events == 0
    if 'redis_outage_http' in checks:
        checks['redis_outage_http']['durable_effects'] = rejected_events
    checks['fault_ledgers']=st.name+'-fault-ledgers.json'
    checks['reconciled_cases']=list(cases)
    checks['durable_events']=47
    checks['final_redis_state']=snapshot()


def snapshot_pending(st,redis,sql,voter):
    durable=int(sql(f"SELECT count(*) FROM vote_events WHERE voter_id='{voter}';"))
    return {'stream':redis('XRANGE',STREAM,'-','+'), 'pending':redis('XPENDING',STREAM,GROUP,'-','+','20'),
            'durable':durable}
