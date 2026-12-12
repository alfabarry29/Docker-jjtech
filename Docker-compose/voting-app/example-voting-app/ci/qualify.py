import datetime as dt
import ipaddress
import json
import os
import pathlib
import re
import subprocess
import time
import urllib.request

LAB = pathlib.Path(__file__).resolve().parents[3]
APP = 'voting-app/example-voting-app/'
OWN = 'org.jjtech.voting-ci'
P = E = ARCH = RUN = None
protected = {}
IMAGES = {}
os.environ['COMPOSE_PARALLEL_LIMIT'] = '1'
TIME = lambda: dt.datetime.now(dt.timezone.utc).isoformat()

def call(args,limit=90,check=True,input=None,safe=False):
    start=time.monotonic()
    try:
        p=subprocess.run(args,cwd=LAB,text=True,input=input,capture_output=True,timeout=limit)
    except subprocess.TimeoutExpired:
        p=subprocess.CompletedProcess(args,124,'','timed out')
    elapsed=round(time.monotonic()-start,2)
    with (E/'commands.log').open('a') as f:
        print(TIME(),round(elapsed,2),p.returncode,json.dumps(args),file=f)
        if safe:
            print(p.stdout,p.stderr,file=f)
    if check and p.returncode:
        raise RuntimeError(f'{args[:7]} exit={p.returncode}: '+(p.stderr[-650:] if safe else 'inspect scoped evidence'))
    return p

def save(name,data):
    (E/(name+'.json')).write_text(json.dumps(data,indent=2)+'\n')

def rows(kind):
    args={'container':['ps','-a','--no-trunc','--format','{{json .}}'],
          'network':['network','ls','--no-trunc','--format','{{json .}}'],
          'volume':['volume','ls','--format','{{json .}}'],
          'image':['image','ls','-a','--no-trunc','--format','{{json .}}']}[kind]
    return [json.loads(s) for s in call(['docker',*args]).stdout.splitlines()]
def inventory(kind,project):
    cmds={'container':['ps','-aq','--no-trunc'],'network':['network','ls','-q','--no-trunc'],'volume':['volume','ls','-q']}
    result=call(['docker',*cmds[kind],'--filter',f'label=com.docker.compose.project={project}'])
    return result.stdout.split()

def inspect(kind,name):
    # Runner Docker CLIs may lack `image inspect --platform`; callers assert the image architecture.
    return json.loads(call(['docker', kind, 'inspect', name]).stdout)[0]

def ownership(kind,project,ident):
    assert ident not in protected[kind], (kind,ident)
    obj=inspect(kind,ident)
    labels=(obj.get('Config',{}).get('Labels') if kind=='container' else obj.get('Labels')) or {}
    assert labels.get(OWN)==RUN and labels.get('com.docker.compose.project')==project,(kind,ident)
    return obj

def network_subnets():
    ids=[r['ID'] for r in rows('network')]
    result=[]
    for i in range(0,len(ids),50):
        p=call(['docker','network','inspect','--format','{{range .IPAM.Config}}{{println .Subnet}}{{end}}',*ids[i:i+50]])
        for line in p.stdout.split():
            if line not in ('<nil>','<no','value>'):
                n=ipaddress.ip_network(line,strict=False)
                if n.version==4: result.append(n)
    return result

class Stack:
    def __init__(self, file, services, suffix):
        self.file=file
        self.model=compose_model(file)
        self.services=services
        self.name=RUN+'-'+suffix
        self.path=P/(self.name+'.json')
        self.record={'project':self.name,'selected':self.services,'started_at':TIME(),'images':{},'checks':{},'resources':[]}
        self.prefix=['docker','compose','-f',str(LAB/file),'-f',str(self.path),'-p',self.name]
        for kind in ('container','network','volume'):
            assert not inventory(kind,self.name)
    def cmd(self,*args,limit=90,check=True,safe=False):
        return call([*self.prefix,*args],limit=limit,check=check,safe=safe)
    def prepare(self):
        ov = {'services': {}, 'networks': {}, 'volumes': {}}
        for name in self.services:
            model = self.model['services'].get(name, {})
            image = IMAGES[name]
            live = inspect('image', image['reference'])
            assert live['Id'] == image['engine_id'] and 'linux/' + live['Architecture'] == ARCH
            self.record['images'][name] = image
            target = {'labels': {OWN: RUN}, 'platform': ARCH, 'image': image['reference'], 'pull_policy': 'never'}
            if name == 'legacy-vote':
                target['networks'] = ['redis-tier']
            if name == 'legacy-worker':
                target['networks'] = ['redis-tier', 'back-tier']
            ov['services'][name] = target
            for port in model.get('ports', []):
                assert port['host_ip'] == '127.0.0.1', port
        for name in self.model.get('volumes', {}):
            ov['volumes'][name] = {'labels': {OWN: RUN}}
        taken = network_subnets()
        for name in sorted(self.model.get('networks', {})):
            for i in range(1, 254):
                subnet = ipaddress.ip_network(f'10.205.{i}.0/24')
                if not any(subnet.overlaps(net) for net in taken):
                    taken.append(subnet)
                    ov['networks'][name] = {'labels': {OWN: RUN}, 'ipam': {'config': [{'subnet': str(subnet)}]}}
                    break
            else:
                raise RuntimeError('No free qualification subnet')
        self.path.write_text(json.dumps(ov))
        self.cmd('--profile','seed','config','--quiet',safe=True)

    def resource_snapshot(self,label):
        record={'time':TIME(),'label':label,'containers':[],'networks':[],'volumes':[]}
        for kind in ('container','network','volume'):
            for ident in inventory(kind,self.name):
                obj=ownership(kind,self.name,ident)
                if kind=='container':
                    for target in (obj['HostConfig'].get('PortBindings') or {}).values():
                        assert all(rule['HostIp']=='127.0.0.1' for rule in target)
                    entry={'id':ident,'name':obj['Name'],'image':obj['Image'],'status':obj['State']['Status'],
                           'started_at':obj['State']['StartedAt'],'health':obj['State'].get('Health',{}).get('Status'),
                           'health_exit_history':[{k:sample.get(k) for k in ('Start','End','ExitCode')} for sample in obj['State'].get('Health',{}).get('Log',[])],
                           'ports':obj['HostConfig'].get('PortBindings'),
                           'mounts':[{k:m.get(k) for k in ('Name','Destination','RW','Type')} for m in obj['Mounts']]}
                    for mount in entry['mounts']:
                        if mount['Type']=='volume':
                            ownership('volume',self.name,mount['Name'])
                    service=obj['Config']['Labels']['com.docker.compose.service']
                    image=self.record['images'][service]
                    expected = {image['engine_id'], image.get('configuration_digest'), image.get('platform_manifest'),
                                *(digest.rsplit('@', 1)[-1] for digest in image['repo_digests'])}
                    expected.discard(None)
                    compose_image = obj['Config']['Labels'].get('com.docker.compose.image')
                    if service in ('legacy-vote', 'legacy-worker'):
                        descriptor = obj.get('ImageManifestDescriptor') or {}
                        observed = {'service': service, 'pinned_reference': image['reference'],
                                    'engine_id': image['engine_id'], 'compose_image': compose_image,
                                    'container_image': obj['Image'],
                                    'container_manifest': descriptor.get('digest'),
                                    'expected': sorted(expected)}
                        assert not descriptor or descriptor['digest'] == image['platform_manifest'], observed
                        assert compose_image in expected and obj['Image'] in expected, observed
                    else:
                        assert compose_image in expected, service
                        assert obj['Image'] in expected, (service, obj['Image'], expected)
                    entry['compose_image_id'] = obj['Config']['Labels']['com.docker.compose.image']
                    entry['image_manifest_descriptor'] = obj.get('ImageManifestDescriptor')
                else:
                    entry={'id':ident,'name':obj['Name']}
                    if kind=='network': entry['subnets']=obj['IPAM']['Config']
                record[kind+'s'].append(entry)
        self.record['resources'].append(record)
    def up(self,*services,seed=False,norecreate=False):
        args=['--profile','seed'] if seed else []
        opts=['--no-recreate'] if norecreate else []
        self.cmd(*args,'up','-d','--no-build','--pull','never',*opts,*services,limit=165,safe=True)
        self.resource_snapshot('up')
    def service(self,name):
        r=self.cmd('ps','-a','-q',name).stdout.split()
        assert len(r)==1,(self.name,name,r)
        return ownership('container',self.name,r[0])['Id']
    def exec(self,name,*args,input=None,check=True):
        return call(['docker','exec','-i',self.service(name),*args],input=input,check=check)
    def control(self,operation,name,*args):
        ident=self.service(name)
        return call(['docker',operation,*args,ident],limit=70)
    def stats(self):
        ids=[i for i in inventory('container',self.name) if ownership('container',self.name,i)['State']['Running']]
        self.record['stats']=call(['docker','stats','--no-stream','--format','{{json .}}',*ids],limit=25,check=False).stdout.splitlines() if ids else []
    def logs(self):
        for name in self.services:
            try:
                ident=self.service(name)
                p=call(['docker','logs','--tail','65',ident],check=False)
                (E/f'{self.name}-{name}.log').write_text((p.stdout+p.stderr)[-18000:])
            except Exception: pass
    def finish(self):
        self.logs()
        try:
            self.resource_snapshot('pre-cleanup')
        except Exception as error:
            self.record['snapshot_error']=repr(error)
        cleanup_project(self.name)
        self.resource_snapshot('after-cleanup')

def cleanup_project(project):
    if project not in {RUN + '-' + suffix for suffix in ('core', 'browser', 'migration')}:
        raise RuntimeError('Unexpected cleanup project')
    # Verify the entire target set before making any change.
    targets = {kind: inventory(kind, project) for kind in ('container', 'network', 'volume')}
    for kind, identifiers in targets.items():
        for ident in identifiers:
            ownership(kind, project, ident)
    for ident in targets['container']:
        if ownership('container', project, ident)['State']['Running']:
            call(['docker', 'stop', '-t', '20', ident], limit=35)
        ownership('container', project, ident)
        call(['docker', 'container', 'rm', ident])
    for ident in targets['network']:
        assert not ownership('network', project, ident).get('Containers')
        call(['docker', 'network', 'rm', ident])
    for ident in targets['volume']:
        ownership('volume', project, ident)
        call(['docker', 'volume', 'rm', ident])
    assert not any(inventory(kind, project) for kind in targets)

def compose_model(file, *overrides):
    args = ['docker', 'compose', '-f', file]
    for override in overrides:
        args.extend(('-f', override))
    return json.loads(call([*args, '--profile', 'seed', 'config', '--format', 'json']).stdout)


def wait(label,fn,limit=90):
    start=time.monotonic()
    last=None
    while time.monotonic()-start < limit:
        try:
            value=fn()
            if value: return {'seconds':round(time.monotonic()-start,2),'result':value}
        except (OSError,ValueError,RuntimeError,AssertionError) as e: last=str(e)
        time.sleep(1)
    raise RuntimeError(f'{label} timed out (last={last})')

def http(port,path='/',data=None,cookie=None,timeout=4):
    headers={'Cookie':'voter_id='+cookie} if cookie else {}
    req=urllib.request.Request(f'http://127.0.0.1:{port}'+path,data=data,headers=headers)
    with urllib.request.urlopen(req,timeout=timeout) as r:
        return r.status,r.read(192000).decode(errors='replace')
def state(st,name,health=None):
    obj=inspect('container',st.service(name))['State']
    return obj['Status']=='running' and (not health or obj.get('Health',{}).get('Status')==health)
def pg(st,sql):
    return st.exec('db','psql','-U','postgres','-d','postgres','-AtX','-v','ON_ERROR_STOP=1',input=sql).stdout.strip()
def health(st,*names):
    return wait('health '+','.join(names),lambda:all(state(st,n,'healthy') for n in names))
def result_scores(port,expected):
    for version in (4,3):
        try:
            _,opening=http(port,f'/socket.io/?EIO={version}&transport=polling')
            match=re.search(r'"sid":"([^"]+)"',opening)
            if not match: continue
            path=f'/socket.io/?EIO={version}&transport=polling&sid='+match[1]
            if version==4:
                http(port,path,data=b'40')
            for _ in range(4):
                _,body=http(port,path)
                for match in re.finditer(r'42(\["scores".*?\])',body):
                    event=json.loads(match[1])
                    scores=json.loads(event[1]) if isinstance(event[1],str) else event[1]
                    if scores==expected: return scores
        except (OSError,ValueError): continue
    return None

def execute(file, fn, services, suffix):
    st = Stack(file, services, suffix)
    print(TIME(),st.name,'starting',flush=True)
    overall=time.monotonic()
    try:
        st.prepare()
        started=time.monotonic()
        fn(st)
        st.record['runtime_seconds']=round(time.monotonic()-started,2)
        st.stats()
        st.record['status']='PARTIAL' if any(key.endswith('_error') for key in st.record['checks']) else 'PASS'
    except Exception as exc:
        st.record['status']='PARTIAL'
        st.record['error']=repr(exc)
        try: st.stats()
        except Exception: pass
    finally:
        st.record['elapsed_seconds']=round(time.monotonic()-overall,2)
        try: st.finish()
        except Exception as e:
            st.record['cleanup_error']=repr(e)
        save(st.name,st.record)
    print(TIME(),st.name,st.record['status'],st.record.get('error',''),flush=True)
    if st.record['status'] != 'PASS' or 'cleanup_error' in st.record:
        raise RuntimeError(f'{st.name} failed; see the recorded stack result')
    return st.record
