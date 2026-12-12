"""Native, local-image qualification for the vendored Voting App."""
import argparse
import hashlib
import json
import os
import pathlib
import platform
import re
import secrets
import socket
import subprocess
import tarfile
import tempfile
import time

import browser
import migration
import persistence
import qualify as q
import recovery
import security

MANIFESTS = ('docker-compose.yaml', 'docker-compose1/compose.yaml', 'docker-compose1/docker-compose.yml',
             *(q.APP + name for name in ('docker-compose.yml', 'docker-compose.images.yml',
                                          'docker-stack.yml', 'result/docker-compose.test.yml')))
APP_FILE, TEST_FILE = MANIFESTS[3], MANIFESTS[-1]
CORE = ('vote', 'result', 'worker', 'db', 'redis', 'seed')
CONTEXTS = dict(zip((*CORE, 'sut'), ('vote', 'result', 'worker', 'postgres', 'redis', 'seed-data', 'result/tests')))
PORTS = {
    MANIFESTS[0]: [15000, 15001],
    MANIFESTS[1]: [18081, 18082, 18585, 19000],
    MANIFESTS[2]: [18080],
    APP_FILE: [15002, 15003],
    MANIFESTS[4]: [15004, 15005],
    TEST_FILE: [],
}
LEGACY = {
    'legacy-vote': 'dockersamples/examplevotingapp_vote@sha256:7102d3b952ec84e3541ee12e7217e320c52aed60b13501c3158f46376a907466',
    'legacy-worker': 'dockersamples/examplevotingapp_worker@sha256:c8a8571065479c12567e8e440836e543d185c678cd4781a32b100f71e8f39c86',
}
KINDS = ('container', 'network', 'volume', 'image')


def digest(path):
    with path.open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def resources():
    return {kind: sorted({row['Name' if kind == 'volume' else 'ID'] for row in q.rows(kind)})
            for kind in KINDS}


def architecture(name):
    return {'x86_64': 'amd64', 'aarch64': 'arm64'}.get(name, name)


def environment(static_only):
    output = {}
    state = {'commit': None, 'runner_architecture': platform.machine(),
             'runner_os': platform.platform(), 'platform': q.ARCH,
             'runner_arch': os.environ.get('RUNNER_ARCH'),
             'run': {k: os.environ.get(k) for k in ('GITHUB_RUN_ID', 'GITHUB_RUN_ATTEMPT',
                                                    'GITHUB_WORKFLOW_REF', 'GITHUB_WORKFLOW_SHA',
                                                    'GITHUB_REPOSITORY', 'GITHUB_JOB')},
             'tools': output, 'static_only': static_only}
    q.save('environment', state)
    checkout = q.call(['git', 'rev-parse', 'HEAD']).stdout.strip()
    state['commit'] = checkout
    commands = (['docker', 'version'], ['docker', 'compose', 'version'], ['docker', 'buildx', 'version'],
                ['docker', 'info', '--format', '{{.NCPU}} CPUs, {{.MemTotal}} bytes'], ['df', '-h', '.'])
    if not static_only:
        commands += (['trivy', '--version'],)
    for args in commands:
        result = q.call(args, check=False)
        output['scanner' if args[0] == 'trivy' else ' '.join(args)] = result.stdout
        q.save('environment', state)
        assert result.returncode == 0, (args, result.returncode)
    if os.environ.get('GITHUB_ACTIONS') == 'true':
        assert checkout == os.environ['GITHUB_SHA']
        assert platform.system() == 'Linux'
        assert architecture(os.environ['RUNNER_ARCH'].lower()) in ('arm64', 'x64')
        assert {'arm64': 'arm64', 'x64': 'amd64'}[os.environ['RUNNER_ARCH'].lower()] == q.ARCH.split('/')[-1]
        assert not q.call(['git', 'status', '--porcelain', '--untracked-files=no']).stdout.strip()
    assert architecture(platform.machine()) == q.ARCH.split('/')[-1]
    docker_arch = q.call(['docker', 'info', '--format', '{{.OSType}}/{{.Architecture}}']).stdout.strip().split('/')
    assert docker_arch[0] == 'linux' and architecture(docker_arch[1]) == q.ARCH.split('/')[-1]
    for command, flags in (
        (['docker', 'compose', 'config'], ('--format', '--quiet')),
        (['docker', 'compose', 'up'], ('--pull', '--no-build', '--force-recreate')),
        (['docker', 'buildx', 'build'], ('--metadata-file', '--load', '--platform')),
        (['docker', 'image', 'save'], ('--platform',)),
    ):
        help_text = q.call([*command, '--help']).stdout
        supported = tuple(flag for flag in flags if re.search(
            r'(?<![\w-])' + re.escape(flag) + r'(?![\w-])', help_text))
        output[' '.join(command) + ' flags'] = supported
        q.save('environment', state)
        assert supported == flags, (command, sorted(set(flags) - set(supported)))


def static_checks():
    models = {}
    for manifest in MANIFESTS:
        q.call(['docker', 'compose', '-f', manifest, 'config', '--quiet'], safe=True)
        if manifest.endswith('docker-stack.yml'):
            q.call(['docker', 'stack', 'config', '--compose-file', manifest])
            continue
        model = q.compose_model(manifest)
        services = model['services']
        bindings = []
        for service in services.values():
            for port in service.get('ports', []):
                assert port['host_ip'] == '127.0.0.1', manifest
                bindings.append(int(port['published']))
            for dependency, config in service.get('depends_on', {}).items():
                if config['condition'] == 'service_healthy':
                    assert services[dependency].get('healthcheck', {}).get('test'), (manifest, dependency)
        assert sorted(bindings) == PORTS[manifest], (manifest, bindings)
        models[manifest] = {'ports': sorted(bindings), 'services': sorted(services)}
    q.call(['docker', 'compose', '-f', APP_FILE, '--profile', 'seed', 'config', '--quiet'], safe=True)
    dev = q.compose_model(APP_FILE, q.APP + 'docker-compose.dev.yml')
    assert all(dev['services'][name]['build']['target'] == 'dev' for name in ('vote', 'result'))
    assert dev['services']['seed']['profiles'] == ['seed']
    q.call(['git', 'diff', '--check', 'HEAD', '--', 'Docker-compose'], safe=True)
    q.call(['git', 'diff', '--check', 'HEAD^', 'HEAD'], safe=True)
    q.save('static-checks', {'compose': models, 'swarm_parser': 'PASS', 'seed': 'PASS', 'development': 'PASS'})


def image_digest(value):
    assert isinstance(value, str) and re.fullmatch(r'sha256:[0-9a-f]{64}', value), 'Invalid image digest'
    return value


def exported_metadata(reference, digests, platform_only):
    paths = {'blobs/sha256/' + image_digest(value)[7:]: value for value in digests}
    command = ['docker', 'image', 'save']
    if platform_only:
        command += ['--platform', q.ARCH]
    found = {}
    with subprocess.Popen([*command, reference], stdout=subprocess.PIPE) as proc:
        with tarfile.open(fileobj=proc.stdout, mode='r|*') as archive:
            for member in archive:
                if member.name in paths:
                    expected = paths[member.name]
                    assert expected not in found and member.isfile(), 'Ambiguous image metadata entry'
                    raw = archive.extractfile(member).read()
                    assert 'sha256:' + hashlib.sha256(raw).hexdigest() == expected
                    found[expected] = json.loads(raw)
        assert proc.wait() == 0, 'Docker image export failed'
    assert found.keys() == set(digests), 'Required image metadata unavailable in the local export'
    return found


def image_record(ref, build=None):
    info = q.inspect('image', ref)
    assert info['Os'] + '/' + info['Architecture'] == q.ARCH
    descriptor = info.get('Descriptor') or {}
    record = {'reference': ref, 'engine_id': info['Id'], 'architecture': info['Architecture'],
              'os': info['Os'], 'repo_digests': info.get('RepoDigests') or [], 'size': info['Size'],
              'runtime_user': info['Config'].get('User', ''), 'diff_ids': info['RootFS']['Layers'],
              'engine_descriptor': descriptor}
    if build is None:
        return record
    output = image_digest(build['containerimage.digest'])
    engine_id = image_digest(info['Id'])
    if 'containerimage.descriptor' not in build:
        # Classic --load exposes a configuration digest as the export digest.
        config = image_digest(build['containerimage.config.digest'])
        assert output == config == engine_id, 'Classic export and Engine configuration disagree'
        record.update(configuration_digest=config, export_digest=output,
                      platform_manifest=None, index_digest=None)
        return record

    export = build['containerimage.descriptor']
    assert image_digest(export['digest']) == output, 'Buildx descriptor and export digest disagree'
    media_type = export['mediaType']
    index_types = ('application/vnd.oci.image.index.v1+json',
                   'application/vnd.docker.distribution.manifest.list.v2+json')
    manifest_types = ('application/vnd.oci.image.manifest.v1+json',
                      'application/vnd.docker.distribution.manifest.v2+json')
    assert media_type in (*index_types, *manifest_types), 'Unsupported image descriptor type'
    is_index = media_type in index_types
    child = image_digest(descriptor['digest']) if is_index else output
    if not is_index and descriptor:
        assert image_digest(descriptor['digest']) == child, 'Engine manifest differs from Buildx output'
    metadata = exported_metadata(ref, (output, child) if is_index else (child,), not is_index)
    if is_index:
        os_name, arch = q.ARCH.split('/')
        native = [row for row in metadata[output]['manifests']
                  if row.get('mediaType') in manifest_types
                  and row.get('platform', {}).get('os') == os_name
                  and row.get('platform', {}).get('architecture') == arch]
        assert len(native) == 1 and native[0]['digest'] == child, 'Index does not select the inspected native manifest'
    expected_manifest_type = native[0]['mediaType'] if is_index else media_type
    assert metadata[child].get('mediaType', expected_manifest_type) == expected_manifest_type, (
        'Exported manifest and descriptor media types disagree')
    config = image_digest(metadata[child]['config']['digest'])
    if 'containerimage.config.digest' in build:
        assert image_digest(build['containerimage.config.digest']) == config, 'Buildx and manifest configuration disagree'
    # Engine versions may identify the image by config, native manifest, or index.
    assert engine_id in {config, child, output}, 'Engine image ID does not match the verified export'
    record.update(configuration_digest=config, export_digest=output,
                  platform_manifest=child, index_digest=output if is_index else None)
    return record


def build_images():
    for service, relative in CONTEXTS.items():
        context = q.LAB / q.APP / relative
        ref = q.RUN + '-' + service + ':ci'
        meta = q.E / ('build-' + service + '.json')
        files = {}
        for name in q.call(['git', 'ls-files', '-z', '--', q.APP + relative + '/']).stdout.split('\0'):
            if name:
                file = q.LAB / name
                files[str(file.relative_to(context))] = digest(file)
        started = time.monotonic()
        q.call(['docker', 'buildx', 'build', '--load', '--platform', q.ARCH,
                '--provenance=false', '--sbom=false', '--metadata-file', str(meta),
                '--label', q.OWN + '=' + q.RUN, '--progress', 'plain', '--tag', ref, str(context)],
               limit=720, safe=True)
        record = image_record(ref, json.loads(meta.read_text()))
        record.update(build_seconds=round(time.monotonic() - started, 2), context=relative,
                      inputs=files, target='Dockerfile default final stage',
                      from_instructions=[line for line in (context/'Dockerfile').read_text().splitlines()
                                         if line.startswith('FROM ')])
        q.IMAGES[service] = record
        q.save('images', q.IMAGES)
        if service == 'sut':
            pins = re.findall(r'^ADD --checksum=sha256:([a-f0-9]{64}) (https://[^ ]+) /tmp/browser.zip$',
                              (context/'Dockerfile').read_text(), re.M)
            platform_name = {'arm64': 'linux-arm64', 'amd64': 'linux64'}[record['architecture']]
            matches = [{'sha256': checksum, 'url': url} for checksum, url in pins
                       if url.endswith(f'/{platform_name}/chrome-headless-shell-{platform_name}.zip')]
            assert len(matches) == 1, 'Expected one pinned Stable browser archive for the native platform'
            q.save('browser-archive', {'platform': q.ARCH, 'configuration_digest': record['configuration_digest'],
                                       'archive': matches[0]})



def registry_document(reference, expected):
    raw = subprocess.check_output(
        ['docker', 'buildx', 'imagetools', 'inspect', '--raw', reference], timeout=90)
    for data in (raw, raw.removesuffix(b'\n')):
        if 'sha256:' + hashlib.sha256(data).hexdigest() == expected:
            return json.loads(data)
    raise AssertionError(f'Registry document does not match {expected}')


def migration_fixture_record(reference):
    repository, pin = reference.rsplit('@', 1)
    index = image_digest(pin)
    os_name, arch = q.ARCH.split('/')
    document = registry_document(reference, index)
    assert document['mediaType'] in ('application/vnd.oci.image.index.v1+json',
                                     'application/vnd.docker.distribution.manifest.list.v2+json')
    native = [entry for entry in document['manifests']
              if entry.get('platform', {}).get('os') == os_name
              and entry.get('platform', {}).get('architecture') == arch]
    assert len(native) == 1, 'Pinned fixture must select exactly one native manifest'
    child = image_digest(native[0]['digest'])
    manifest = registry_document(f'{repository}@{child}', child)
    assert manifest['mediaType'] == native[0]['mediaType'] and manifest['mediaType'] in (
        'application/vnd.oci.image.manifest.v1+json',
        'application/vnd.docker.distribution.manifest.v2+json')
    config = image_digest(manifest['config']['digest'])
    record = image_record(reference)
    assert reference in record['repo_digests'], 'Local fixture does not carry the pinned repository digest'
    assert record['engine_id'] in {index, child, config}, 'Engine ID is outside the pinned native fixture'
    record.update(index_digest=index, platform_manifest=child, configuration_digest=config)
    return record


def migration_test():
    # The pinned upstream worker expects the historical test credential.
    # Give the fresh migration stack a separate file and volume.
    previous = os.environ['POSTGRES_PASSWORD_PATH']
    secret = q.P / 'legacy-postgres'
    secret.write_text('postgres\n')
    secret.chmod(0o444)
    os.environ['POSTGRES_PASSWORD_PATH'] = str(secret)
    try:
        for service, reference in LEGACY.items():
            if q.call(['docker', 'image', 'inspect', reference], check=False).returncode:
                q.call(['docker', 'pull', '--platform', q.ARCH, reference], limit=240, safe=True)
            q.IMAGES[service] = migration_fixture_record(reference)
        q.save('migration-fixtures', {service: q.IMAGES[service] for service in LEGACY})
        q.execute(APP_FILE, migration.migration, (*CORE, *LEGACY), 'migration')
    finally:
        os.environ['POSTGRES_PASSWORD_PATH'] = previous


def functional():
    with socket.socket() as vote_port, socket.socket() as result_port:
        vote_port.bind(('127.0.0.1', 15002))
        result_port.bind(('127.0.0.1', 15003))
    def core(stack):
        for name, check in (('recovery', recovery.test), ('postgres_lifecycle', persistence.verify)):
            try:
                check(stack)
            except Exception as error:
                stack.record['checks'][name + '_error'] = repr(error)
    errors = []
    for name, file, suite, services in (
        ('core', APP_FILE, core, CORE),
        ('browser', TEST_FILE, browser.browser, (*CORE, 'sut')),
        ('migration', APP_FILE, migration.migration, (*CORE, *LEGACY)),
    ):
        try:
            if name == 'migration':
                migration_test()
            else:
                q.execute(file, suite, services, name)
        except Exception as exc:
            errors.append(f'{name}: {exc}')
            q.save('functional-errors', errors)
    if errors:
        raise RuntimeError('One or more functional suites failed; see functional-errors.json')


def cleanup():
    for suffix in ('core', 'browser', 'migration'):
        q.cleanup_project(q.RUN + '-' + suffix)
    after = resources()
    q.save('resource-preservation', {'after': after,
                                    'missing': {kind: sorted(q.protected[kind] - set(after[kind])) for kind in KINDS}})
    assert all(q.protected[kind] <= set(after[kind]) for kind in KINDS)


def manifest():
    rows = [f'{digest(path)}  {path.relative_to(q.E).as_posix()}\n'
            for path in sorted(q.E.rglob('*')) if path.is_file() and path.name != 'SHA256SUMS']
    (q.E/'SHA256SUMS').write_text(''.join(rows))
    assert all(digest(q.E / row[66:].rstrip('\n')) == row[:64] for row in rows)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('mode', choices=('qualify', 'static', 'cleanup', 'manifest'))
    parser.add_argument('--evidence', type=pathlib.Path, required=True)
    parser.add_argument('--arch', choices=('arm64', 'amd64'))
    args = parser.parse_args()
    q.E = args.evidence.resolve()
    q.E.mkdir(parents=True, exist_ok=True)
    if args.mode == 'manifest':
        manifest()
        return
    if args.mode == 'cleanup':
        state = q.E/'run.json'
        if state.is_file():
            run = json.loads(state.read_text())
            assert re.fullmatch(r'jjv-ci-[0-9a-f]{16}', run['owner'])
            q.RUN = run['owner']
            q.protected = {kind: set(ids) for kind, ids in run['protected'].items()}
            cleanup()
        return
    assert args.arch, '--arch is required'
    q.ARCH = 'linux/' + args.arch
    q.RUN = 'jjv-ci-' + secrets.token_hex(8)
    with tempfile.TemporaryDirectory(prefix='jjtech-voting-ci-') as directory:
        q.P = pathlib.Path(directory)
        password = q.P/'postgres'
        password.write_text(secrets.token_hex(32) + '\n')
        password.chmod(0o444)
        os.environ['POSTGRES_PASSWORD_PATH'] = str(password)
        os.environ['MYSQL_ROOT_PASSWORD_PATH'] = str(password)
        environment(args.mode == 'static')
        static_checks()
        if args.mode == 'static':
            return
        before = resources()
        q.protected = {kind: set(ids) for kind, ids in before.items()}
        q.save('run', {'owner': q.RUN, 'protected': before})
        build_images()
        try:
            functional()
        finally:
            security.scan({name: q.IMAGES[name] for name in CONTEXTS})


if __name__ == '__main__':
    main()
