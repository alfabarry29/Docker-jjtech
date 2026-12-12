"""Scan exact native candidates with one fresh Trivy database per job."""
import hashlib
import json
import os

import qualify as q


def scan(images):
    cache = q.P / 'trivy-cache'
    os.environ['DOCKER_HOST'] = q.call(
        ['docker', 'context', 'inspect', '--format', '{{.Endpoints.docker.Host}}']
    ).stdout.strip()
    base = ['trivy', '--cache-dir', str(cache), 'image', '--timeout', '5m']
    q.call([*base, '--download-db-only'], limit=330, safe=True)
    db = cache/'db'/'trivy.db'
    with db.open('rb') as stream:
        checksum = hashlib.file_digest(stream, 'sha256').hexdigest()
    q.save('trivy-database', {'sha256': checksum, 'metadata': json.loads((cache/'db'/'metadata.json').read_text()),
                             'source': 'fresh database for this job', 'version': q.call(['trivy', '--cache-dir', str(cache), '--version']).stdout})
    summary = {}
    for name, image in images.items():
        try:
            info = q.inspect('image', image['reference'])
            assert info['Id'] == image['engine_id'] and info['Os'] + '/' + info['Architecture'] == q.ARCH
            args = [*base, '--image-src', 'docker', '--platform', q.ARCH, '--skip-db-update',
                    '--skip-java-db-update', '--offline-scan']
            raw = q.P / (name + '-scan.json')
            q.call([*args, '--scanners', 'vuln,secret', '--format', 'json', '--output', str(raw),
                    image['reference']], limit=330, safe=True)
            findings = json.loads(raw.read_text())
            meta = findings['Metadata']
            assert meta['ImageID'] in {image['engine_id'], image['configuration_digest'], image['export_digest'],
                                       *(ref.rsplit('@', 1)[-1] for ref in image['repo_digests'])}
            config = meta['ImageConfig']
            assert config['architecture'] == image['architecture'] and config['os'] == 'linux'
            # Do not archive image environment values or build-history commands.
            meta['ImageConfig'] = {key: config[key] for key in ('architecture', 'os', 'rootfs') if key in config}
            rows = findings.get('Results') or []
            counts = {level: sum(v['Severity'] == level for row in rows for v in row.get('Vulnerabilities') or [])
                      for level in ('CRITICAL', 'HIGH', 'MEDIUM', 'LOW', 'UNKNOWN')}
            secrets = 0
            for row in rows:
                for match in row.get('Secrets') or []:
                    secrets += 1
                    for key in ('Match', 'Code', 'Offset'):
                        match.pop(key, None)
            q.save(f'{name}-findings', findings)
            q.call([*args, '--scanners', 'vuln', '--format', 'spdx-json', '--output',
                    str(q.E/f'{name}-sbom.spdx.json'), image['reference']], limit=330, safe=True)
            summary[name] = {'counts': counts, 'potential_secrets': secrets,
                             'configuration_digest': image['configuration_digest'],
                             'test_image': name == 'sut',
                             'pass': not (counts['CRITICAL'] or counts['HIGH'] or secrets)}
        except Exception as exc:
            summary[name] = {'pass': False, 'error': str(exc), 'test_image': name == 'sut'}
        q.save('security-gate', summary)
    if not all(row['pass'] for row in summary.values()):
        raise RuntimeError('Security policy failed; see security-gate.json')
