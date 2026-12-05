import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from revive_anything.core import github_url, plan, exact_version, verdict, image_for, snapshot
from revive_anything.cli import main

class CoreTests(unittest.TestCase):
    def test_url(self):
        self.assertEqual(github_url('https://github.com/a/b'), 'https://github.com/a/b.git')
        for url in ['https://evil.com/a/b','https://github.com@evil.com/a/b','https://github.com/a/b?x=y','file:///tmp/x','https://github.com/a/../b']:
            with self.subTest(url=url), self.assertRaises(ValueError): github_url(url)
    def test_versions(self):
        self.assertEqual(exact_version('v18.1.0','node'),'18')
        self.assertEqual(exact_version('3.10.2','python'),'3.10')
        self.assertIsNone(exact_version('>=18','node'))
        with self.assertRaises(ValueError): image_for('node','evil/image')
    def test_node_plan(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            (root/'package.json').write_text(json.dumps({'scripts':{'test':'node test.js'},'dependencies':{'a':'1'}}))
            (root/'.nvmrc').write_text('18')
            (root/'package-lock.json').write_text('{}')
            p=plan(root)
            self.assertEqual(p['versions'],['22','18'])
            self.assertEqual(p['commands'][0][:2],['npm','ci'])
            self.assertTrue(p['has_tests'])
    def test_placeholder(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            (root/'package.json').write_text('{"scripts":{"test":"echo no test specified"}}')
            self.assertFalse(plan(root)['has_tests'])
    def test_python_plan(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            (root/'requirements.txt').write_text('pytest==8.3.0')
            (root/'tests').mkdir()
            (root/'.python-version').write_text('3.10.1')
            p=plan(root)
            self.assertEqual(p['versions'],['3.13','3.10'])
            self.assertEqual(p['commands'][-1],['python','-m','pytest','-q'])
    def test_unsupported_lock(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            (root/'package.json').write_text('{}')
            (root/'pnpm-lock.yaml').write_text('')
            with self.assertRaises(ValueError): plan(root)
    def test_verdicts(self):
        self.assertEqual(verdict([]),'NOT_EXECUTED')
        self.assertEqual(verdict([{'status':'failed'},{'status':'passed'}]),'RUNTIME_RECOVERED')
        self.assertEqual(verdict([{'status':'inconclusive'},{'status':'passed'}]),'CANDIDATE_PASSES_BASELINE_INCONCLUSIVE')
        self.assertEqual(verdict([{'status':'unverified'}]),'NOT_VERIFIED')
        self.assertEqual(verdict([{'status':'passed'}]),'BASELINE_PASSES')
    def test_real_git_snapshot_and_cli(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)/'repo'; root.mkdir()
            subprocess.run(['git','init','-q',str(root)],check=True)
            (root/'package.json').write_text('{"scripts":{"test":"node test.js"}}')
            (root/'.nvmrc').write_text('18')
            subprocess.run(['git','-C',str(root),'add','.'],check=True)
            subprocess.run(['git','-C',str(root),'-c','user.name=Test','-c','user.email=test@example.invalid','commit','-qm','fixture'],check=True)
            (root/'.nvmrc').write_text('20')
            out=Path(d)/'report'
            self.assertEqual(main([str(root),'--out',str(out)]),0)
            report=json.loads((out/'report.json').read_text())
            self.assertEqual(report['plan']['versions'],['22','18'])
            self.assertEqual(report['verdict'],'NOT_EXECUTED')
            self.assertEqual(report['trials'],[])

if __name__=='__main__': unittest.main()
