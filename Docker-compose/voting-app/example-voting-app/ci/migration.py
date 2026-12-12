import json

import qualify as q

def migration(st):
    c=st.record['checks']
    st.up('db','redis','legacy-vote','legacy-worker')
    c['providers']=q.health(st,'db','redis')

    def sql(query):return q.pg(st,query)
    def redis(*args):return json.loads(st.exec('redis','redis-cli','-2','--json',*args).stdout)
    def current(voter):return sql(f"SELECT vote FROM votes WHERE id='{voter}';")
    def old_send(voter,option='a'):
        code='''import sys,urllib.request
request=urllib.request.Request('http://127.0.0.1/',data=('vote='+sys.argv[2]).encode(),headers={'Cookie':'voter_id='+sys.argv[1]})
assert urllib.request.urlopen(request,timeout=5).status==200'''
        return st.exec('legacy-vote','python','-c',code,voter,option).returncode
    def capture():
        return {'legacy':redis('LRANGE','votes','0','-1'),
            'stream':redis('XRANGE','votes-stream','-','+'),
            'pending':redis('XPENDING','votes-stream','vote-workers','-','+','100'),
            'durable_votes':sql('SELECT id,vote FROM votes ORDER BY id;').splitlines(),
            'durable_stream_outcomes':sql('SELECT event_id,voter_id,vote,outcome FROM vote_events ORDER BY event_id;').splitlines()}
    q.wait('legacy producer ready',lambda:old_send('legacy-control','a')==0)
    q.wait('legacy path durable',lambda:current('legacy-control')=='a')
    st.control('stop','legacy-worker','-t','5')
    old_send('legacy-drain','a')
    old_send('legacy-drain','b')
    old_send('legacy-existing','a')
    st.control('stop','legacy-vote','-t','5')
    legacy=redis('LRANGE','votes','0','-1')
    assert len(legacy)==3
    c['fenced_legacy_list']=legacy
    st.up('worker')
    q.wait('modern group initialized',lambda:redis('XINFO','GROUPS','votes-stream'))
    assert redis('LRANGE','votes','0','-1')==legacy
    script="""local previous=redis.call('HGET',KEYS[3],ARGV[1])
if previous then return previous end
if redis.call('LINDEX',KEYS[1],0) ~= ARGV[2] then return redis.error_reply('legacy head changed') end
local id=redis.call('XADD',KEYS[2],'*','payload',ARGV[2])
redis.call('HSET',KEYS[3],ARGV[1],id)
return id"""
    staged=[]
    for index,item in enumerate(legacy):
        command=('EVAL',script,'3','votes','votes-stream','phase4-legacy-drain',str(index),item)
        ident=redis(*command)
        assert redis(*command)==ident
        q.wait('legacy event durably imported',lambda:sql(f"SELECT count(*) FROM vote_events WHERE event_id='{ident}';")=='1')
        assert redis('LPOP','votes')==item
        staged.append(ident)
    q.wait('all staged entries acknowledged',lambda:redis('XLEN','votes-stream')==0)
    assert current('legacy-drain')=='b' and current('legacy-existing')=='a'
    c['staged_legacy_event_ids']=staged
    c['after_drain']=capture()
    st.up('vote','result')
    c['cutover_readiness']=q.health(st,'vote','result')
    assert q.http(15002,data=b'vote=b',cookie='after-cutover')[0]==200
    q.wait('modern vote durable',lambda:current('after-cutover')=='b')
    st.control('stop','worker','-t','5')
    assert q.http(15002,data=b'vote=a',cookie='pending-before-rollback')[0]==200
    st.control('stop','vote','-t','5')
    c['before_rollback_reconciliation']=capture()
    assert len(c['before_rollback_reconciliation']['stream'])==1
    st.control('start','worker')
    q.wait('post-cutover accepted vote durable',lambda:current('pending-before-rollback')=='a' and redis('XLEN','votes-stream')==0)
    st.control('stop','worker','-t','5')
    st.control('start','legacy-worker')
    st.control('start','legacy-vote')
    q.wait('restored legacy producer',lambda:old_send('legacy-control','b')==0)
    q.wait('rollback accepts a legitimate vote change',lambda:current('legacy-control')=='b')
    assert current('legacy-drain')=='b' and current('after-cutover')=='b' and current('pending-before-rollback')=='a'
    c['final']=capture()
    assert not c['final']['legacy'] and not c['final']['stream'] and not c['final']['pending']
    assert len(c['final']['durable_votes'])==5 and len(c['final']['durable_stream_outcomes'])==5
