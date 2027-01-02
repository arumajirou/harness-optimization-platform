import ast, unittest, tempfile, json
from pathlib import Path
T=ast.parse(Path(__file__).with_name('two_phase.py').read_text())
ns={'json':json,'require':lambda ok,msg: None if ok else (_ for _ in ()).throw(ValueError(msg))}
for n in T.body:
    if isinstance(n,ast.FunctionDef) and n.name in {'ids','history_contiguous','unique_rows'}: exec(compile(ast.Module(body=[n],type_ignores=[]),'test','exec'),ns)
class Tests(unittest.TestCase):
    def test_history(self):
        a={'requests':[{'id':'r_0001'},{'id':'r_0002'}]}; b={'requests':[{'id':'r_0002'},{'id':'r_0003'}]}; self.assertTrue(ns['history_contiguous'](a,b))
        b['requests'][1]['id']='r_0004'; self.assertFalse(ns['history_contiguous'](a,b))
    def test_duplicate(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'x'; p.write_text('{"task_id":"a"}\n{"task_id":"a"}\n'); self.assertRaises(ValueError,ns['unique_rows'],p,2)
    def test_count(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'x'; p.write_text('{"task_id":"a"}\n'); self.assertEqual(len(ns['unique_rows'](p,1)),1); self.assertRaises(ValueError,ns['unique_rows'],p,2)
    def test_order(self):
        m=next(n for n in T.body if isinstance(n,ast.FunctionDef) and n.name=='main'); s=ast.unparse(m); self.assertLess(s.index('generate(j)'),s.index('docker_score(folder'))
    def test_no_retry(self):
        m=next(n for n in T.body if isinstance(n,ast.FunctionDef) and n.name=='generate'); s=ast.unparse(m); self.assertLess(s.index('if marker.exists()'),s.index('opener.open')); self.assertIn('HTTPError',s)
if __name__=='__main__': unittest.main()
