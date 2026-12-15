import runpy
import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile

check = runpy.run_path(str(Path(__file__).resolve().parents[1]/'scripts/check_release.py'))['check']


class Release(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.dist = self.root/'dist'
        self.dist.mkdir()
        self.name = 'app-1.2.30.exe'
        (self.root/'source').write_bytes(b'OK')
        (self.dist/self.name).write_bytes(b'OK')
        self.plan = {self.name: {'version':'1.2.30', 'source':'source'}}

    def test_wrong_version(self):
        self.plan[self.name]['version'] = '1.2.3'
        self.assertRaises(ValueError, check, self.root, self.plan)

    def test_missing(self):
        (self.dist/self.name).unlink()
        self.assertRaises(ValueError, check, self.root, self.plan)

    def test_source(self):
        check(self.root, self.plan)
        (self.root/'source').write_bytes(b'NO')
        self.assertRaises(ValueError, check, self.root, self.plan)

    def test_policy(self):
        self.plan[self.name] = {'version':'1.2.30', 'policy':'signed'}
        self.assertRaises(ValueError, check, self.root, self.plan)
        self.assertRaises(ValueError, check, self.root, self.plan, lambda *_: False)

    def test_bundle(self):
        name = 'bundle-1.2.30.zip'
        self.plan[name] = {'version':'1.2.30', 'members':[self.name]}
        with ZipFile(self.dist/name, 'w') as z:
            z.writestr(self.name, b'OK')
        check(self.root, self.plan)
        with ZipFile(self.dist/name, 'w') as z:
            z.writestr(self.name, b'NO')
        self.assertRaises(ValueError, check, self.root, self.plan)


if __name__ == '__main__':
    unittest.main()
