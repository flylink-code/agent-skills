"""Read-only release gate. Use Python 3.10+ with -I; trust the plan, not the archive."""
import argparse
import hashlib
import json
import re
from pathlib import Path
from zipfile import ZipFile


def require(ok, message):
    if not ok:
        raise ValueError(message)


def digest(stream):
    h = hashlib.sha256()
    for chunk in iter(lambda: stream.read(1024 * 1024), b''):
        h.update(chunk)
    return h.hexdigest()


def sha(path):
    with path.open('rb') as stream:
        return digest(stream)


def check(root, plan, verify=None):
    root = Path(root).resolve(strict=True)
    dist = root / 'dist'
    require(dist.is_dir() and dist.resolve() == dist, 'dist missing or redirected')
    require(isinstance(plan, dict) and plan, 'empty release plan')
    hashes = {}
    for name, spec in plan.items():
        require(name and not set('/\\:').intersection(name) and name not in ('.', '..'), 'invalid name')
        path = dist / name
        require(path.is_file() and path.resolve() == path and path.stat().st_size, f'missing or invalid: {name}')
        require(isinstance(spec, dict) and not set(spec) - {'version','source','sha256','members','policy'}, name)
        version = spec.get('version')
        require(isinstance(version, str) and version and version in name, f'version missing: {name}')
        require(re.search(r'(?<![\d.])' + re.escape(version) + r'(?!\d|\.\d)', name), f'wrong version: {name}')
        require(len(spec.keys() & {'source','sha256','members','policy'}) == 1, f'one reference required: {name}')
        if 'source' in spec:
            source = (root / spec['source']).resolve(strict=True)
            require(not source.is_relative_to(dist) and not source.samefile(path), 'source must be independent')
            expected = sha(source)
        elif 'sha256' in spec:
            expected = spec['sha256']
        else:
            expected = None
        if 'policy' in spec:
            require(verify is not None and verify(path, spec['policy']) is True, f'policy failed: {name}')
        hashes[name] = sha(path)
        if expected is not None or 'sha256' in spec:
            require(hashes[name] == expected, f'SHA-256 mismatch: {name}')
    for name, spec in plan.items():
        if 'members' not in spec:
            continue
        members = spec['members']
        require(isinstance(members, list) and members and len(set(members)) == len(members), name)
        with ZipFile(dist / name) as bundle:
            require(sorted(bundle.namelist()) == sorted(members), f'unexpected ZIP contents: {name}')
            for member in members:
                require(member in hashes and 'members' not in plan[member], f'unknown member: {member}')
                require(bundle.getinfo(member).file_size == (dist/member).stat().st_size, member)
                with bundle.open(member) as stream:
                    require(digest(stream) == hashes[member], f'ZIP mismatch: {member}')
    return hashes


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('plan', type=Path)
    args = parser.parse_args()
    try:
        print(json.dumps(check(args.root, json.loads(args.plan.read_text('utf-8'))), indent=2))
    except Exception as error:
        parser.exit(1, f'FAIL: {error}\n')
