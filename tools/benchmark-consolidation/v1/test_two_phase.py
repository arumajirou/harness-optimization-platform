import ast, pathlib, unittest, tempfile
P=pathlib.Path(__file__).with_name('two_phase.py'); tree=ast.parse(P.read_text())
class Tests(unittest.TestCase):
 def test_phase_order(self):
  m=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='main'); calls=[n for n in ast.walk(m) if isinstance(n,ast.Call) and isinstance(n.func,ast.Name)]; self.assertLess(next(n.lineno for n in calls if n.func.id=='generate'),next(n.lineno for n in calls if n.func.id=='score_batch'))
 def test_prompt(self):
  n=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='prompt_for'); ns={}; exec(compile(ast.Module(body=[n],type_ignores=[]),'test','exec'),ns); p=ns['prompt_for']('longmemeval',{'haystack_sessions':[[{'role':'user','content':'hello'}]],'haystack_dates':['2020'],'question':'what?'},None); self.assertIn('Session 2020\nuser: hello',p); self.assertIn('Question: what?',p)
 def test_no_retry_marker(self):
  n=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='generate'); s=ast.unparse(n); self.assertLess(s.index('if marker.exists()'),s.index('opener.open')); self.assertIn('HTTPError',s)
 def test_no_same_model_judge(self):
  n=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='score_batch'); self.assertIn('judge-pending.json',ast.unparse(n)); self.assertNotIn('BenchmarkChat',ast.unparse(n))
if __name__=='__main__':unittest.main()
