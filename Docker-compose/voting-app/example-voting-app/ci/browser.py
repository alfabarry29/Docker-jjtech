import json
import re

import qualify as q

def browser(st):
    c=st.record['checks']
    ov=json.loads(st.path.read_text())
    ov['services']['sut']['environment']={'BROWSER_ARTIFACT_DIR':'/tmp/phase4-browser'}
    st.path.write_text(json.dumps(ov))
    q.save(st.name+'-override',ov)
    st.up('vote','result','db','redis','worker','sut')
    c['runtime_versions']={
        'vote':st.exec('vote','python','--version').stdout.strip(),
        'result':st.exec('result','node','--version').stdout.strip(),
        'worker':st.exec('worker','dotnet','--list-runtimes').stdout.strip(),
        'db':st.exec('db','postgres','--version').stdout.strip(),
        'redis':st.exec('redis','redis-server','--version').stdout.strip(),
    }
    privilege={}
    for name in ('vote','result','worker'):
        container=q.inspect('container',st.service(name))
        host=container['HostConfig']
        privilege[name]={'user':container['Config']['User'],'read_only':host['ReadonlyRootfs'],
                        'cap_drop':host['CapDrop'],'security_opt':host['SecurityOpt']}
        assert privilege[name]['user'] and not privilege[name]['user'].startswith(('0:','root'))
        assert host['ReadonlyRootfs'] and 'ALL' in {cap.upper() for cap in host['CapDrop']}
        assert any(option.startswith('no-new-privileges') for option in host['SecurityOpt'])
    c['hardening']=privilege

    def finished(s):
        state=q.inspect('container',st.service(s))['State']
        return {'exit':state['ExitCode'],'finished_at':state['FinishedAt']} if state['Status']=='exited' else None
    def capture(name):
        c[name]=q.wait(name+' SUT exit',lambda:finished('sut'),140)
        out=q.call(['docker','logs',st.service('sut')])
        (q.E/(st.name+'-'+name+'.log')).write_text(out.stdout+out.stderr)
        assert c[name]['result']['exit']==0,(out.stdout,out.stderr)
        for fn in ('vote','result'):
            q.call(['docker','cp',st.service('sut')+':/tmp/phase4-browser/'+fn+'.png',
                str(q.E/(st.name+'-'+name+'-'+fn+'.png'))])
        c[name]['browser']=json.loads(out.stdout.splitlines()[-1])
        assert c[name]['browser']['architecture']==({'arm64': 'arm64', 'amd64': 'x64'}[q.ARCH.split('/')[1]])
    capture('browser-functional')
    assert q.pg(st,'SELECT count(*) FROM votes;')=='6'
    assert not st.cmd('ps','-a','-q','seed').stdout.strip()
    c['vote_health_before_seed']=q.health(st,'vote')
    st.up('seed',seed=True,norecreate=True)
    c['seed_exit']=q.wait('Seed finished',lambda:finished('seed'),190)
    assert c['seed_exit']['result']['exit']==0
    out=q.call(['docker','logs',st.service('seed')])
    (q.E/(st.name+'-seed-complete.log')).write_text(out.stdout+out.stderr)
    seed_output = out.stdout + out.stderr
    assert re.findall(r'^Complete requests:\s+(\d+)$', seed_output, re.M) == ['1000'] * 3
    assert re.findall(r'^Failed requests:\s+(\d+)$', seed_output, re.M) == ['0'] * 3
    assert all(int(count) == 0 for count in re.findall(r'^Non-2xx responses:\s+(\d+)$', seed_output, re.M))
    c['seed_successful_requests'] = 3000
    def seed_reconciled():
        count = q.pg(st, 'SELECT count(*) FROM votes;')
        depth = st.exec('redis', 'redis-cli', 'XLEN', 'votes-stream').stdout.strip()
        return {'logical_votes': 3006, 'stream_entries': 0} if (count, depth) == ('3006', '0') else None
    c['seed_ledger'] = q.wait('3,000 new seeded outcomes', seed_reconciled, 380)
    c['durable_options']=q.pg(st,'SELECT vote,count(*) FROM votes GROUP BY vote ORDER BY vote;')
    c['durable_accepted_events']=q.pg(st,'SELECT count(*) FROM vote_events;')
    assert c['durable_options']=='a|2003\nb|1003' and c['durable_accepted_events']=='3007'
    c['pending']=st.exec('redis','redis-cli','--json','XPENDING','votes-stream','vote-workers').stdout.strip()
    assert json.loads(c['pending'])[0] == 0
    ov['services']['sut']['environment'].update(EXPECT_SEEDED='1',EXPECT_SEEDED_TOTAL='3006')
    st.path.write_text(json.dumps(ov))
    st.service('sut')
    st.cmd('up','-d','--no-deps','--force-recreate','--no-build','--pull','never','sut',limit=120,safe=True)
    st.resource_snapshot('seed-browser')
    capture('browser-after-seed')
    assert all(not r['ports'] for snap in st.record['resources'] for r in snap['containers'])
