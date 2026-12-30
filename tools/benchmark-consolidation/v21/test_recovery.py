import ast, hashlib, json, tempfile, unittest
from pathlib import Path
from unittest.mock import Mock
T=ast.parse(Path(__file__).with_name('two_phase.py').read_text())
class Recovery(unittest.TestCase):
    def test_recover_without_network(self):
        with tempfile.TemporaryDirectory() as d:
            f=Path(d); model='test'; prompt='p'; body=json.dumps({'model':model,'messages':[{'role':'user','content':prompt}],'temperature':0.0,'max_tokens':4096,'stream':False}).encode()
            h=hashlib.sha256(body).hexdigest()
            (f/'inference-started.json').write_text(json.dumps({'request_sha256':h}))
            (f/'raw-api.json').write_text(json.dumps({'choices':[{'finish_reason':'length','message':{'content':'def f(): pass'}}],'usage':{'prompt_tokens':73,'completion_tokens':4096}}))
            def require(x,m):
                if not x: raise ValueError(m)
            class SafetyStop(RuntimeError): pass
            net=Mock(side_effect=AssertionError('network forbidden'))
            ns=dict(json=json,hashlib=hashlib,MODEL=model,prompt_for=lambda *a:prompt,read=lambda p:json.loads(p.read_text()),save=lambda p,x:p.write_text(json.dumps(x)),digest=lambda p:hashlib.sha256(p.read_bytes()).hexdigest(),require=require,SafetyStop=SafetyStop,guard=net,opener=net)
            node=next(n for n in T.body if isinstance(n,ast.FunctionDef) and n.name=='generate'); exec(compile(ast.Module(body=[node],type_ignores=[]),'test','exec'),ns)
            job=('evalplus-mbpp','Mbpp/260',f,{}, {},None,None)
            ns['generate'](job); ns['generate'](job)
            self.assertFalse(json.loads((f/'recovered-length.json').read_text())['attribution_verified']); self.assertFalse((f/'response.json').exists()); net.assert_not_called()
            with self.assertRaises(SafetyStop): ns['generate'](('evalplus-mbpp','Mbpp/261',*job[2:]))
            (f/'inference-started.json').write_text('{}')
            with self.assertRaises(KeyError): ns['generate'](job)
if __name__=='__main__': unittest.main()
