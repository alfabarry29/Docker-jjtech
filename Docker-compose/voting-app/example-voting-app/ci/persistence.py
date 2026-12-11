import qualify as q

def verify(st):
    c=st.record['checks']['postgres_lifecycle']={}
    def durable():
        return q.pg(st,'SELECT id,vote FROM votes ORDER BY id; SELECT event_id,outcome FROM vote_events ORDER BY event_id;')
    snapshot=durable()
    assert snapshot
    persona=st.exec('db','sh','-ec',"grep -E '^(Name|Uid|Gid):' /proc/1/status").stdout
    assert persona.split('Uid:',1)[1].split()[0]!='0',persona
    c['effective_postgres_user']=persona
    helper=st.exec('db','sh','-ec','readlink -f /usr/local/bin/gosu; gosu postgres id -un; postgres --version; apk info -v su-exec').stdout
    assert helper.splitlines()[0]=='/sbin/su-exec' and helper.splitlines()[1]=='postgres',helper
    c['effective_helper']=helper

    transaction=q.pg(st,"CREATE TEMP TABLE lifecycle_check(id INTEGER); BEGIN; INSERT INTO lifecycle_check VALUES (1); COMMIT; BEGIN; INSERT INTO lifecycle_check VALUES (2); ROLLBACK; SELECT array_agg(id)::text FROM lifecycle_check;")
    assert transaction.splitlines()[-1]=='{1}',transaction
    c['commit_and_rollback']=transaction
    original=st.service('db')
    st.control('stop','db','-t','35')
    stopped=q.inspect('container',original)['State']
    assert stopped['ExitCode']==0,stopped
    logs=q.call(['docker','logs',original]).stderr
    assert 'database system is shut down' in logs
    c['graceful_shutdown']={'container_id':original,'exit':0,'finished':stopped['FinishedAt']}
    st.control('start','db')
    c['restart_health']=q.health(st,'db')
    assert durable()==snapshot
    st.service('db')
    st.cmd('up','-d','--no-deps','--force-recreate','--no-build','--pull','never','db',limit=120,safe=True)
    current=st.service('db')
    assert current!=original
    c['recreated_health']=q.health(st,'db','result')
    assert durable()==snapshot
    c['recreated']={'container_id':current,'same_database_state':True}
