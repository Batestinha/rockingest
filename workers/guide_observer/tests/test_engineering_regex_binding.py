"""Trusted verifier checks only statically identified stdlib pattern construction."""
from hashlib import sha256
from pathlib import Path
from unittest import TestCase
import importlib.util,json,os,subprocess
P=Path(__file__).resolve().parents[1]/'engineering_gate.py';s=importlib.util.spec_from_file_location('gate_regex',P);g=importlib.util.module_from_spec(s);s.loader.exec_module(g)
class RegexGate(TestCase):
    def test_literal_pattern_and_static_interpolation(self):
        raw=b'import re\nA=r"[1-9][a-c]"\nB=rf"{A}[+-]?"\nC=re.compile(rf"{B}|IV")\nprint(re.fullmatch(A,"4a"))\n'
        self.assertEqual(g.risky_literals(raw,()),{})
    def test_unknown_or_rebound_compile_is_held(self):
        cases=['X=compile("payload","a","exec")','X=other.compile("p")','import other as re\nX=re.compile("p")',
               'import re\nre=other\nX=re.compile("p")','import re\ndef f(re):return re.compile("p")\nX=re.compile("p")',
               'import re\nre.compile=other\nX=re.compile("p")','import re\nx=re\nX=re.compile("p")',
               'import re\nfrom other import *\nX=re.compile("p")','import re\nimport re as r\nr.compile=other\nX=re.compile("p")',
               'import re\nX=re.compile(variable)','import re\nA="p"\nA=other\nX=re.compile(rf"{A}")',
               'import re\nA="p"\ndef A():pass\nX=re.compile(rf"{A}")','import re\nX=re.compile(f"{f()}")',
               'import re\nX=re.compile("p", arbitrary_flag)','import re\ngetattr(re,"compile")\nX=re.compile("p")',
               'import re\nimport sys\nsys.modules["re"]=other\nX=re.compile("p")', 'import re\nmatch x:\n case {"a":re}:pass\nX=re.compile("p")']
        for text in cases:
            with self.subTest(text=text):self.assertTrue(any(k[0]=='dynamic_reader_or_embedded_payload' for k in g.risky_literals(text.encode(),())))
    def test_other_literal_and_payload_rules_still_apply(self):
        raw=b'import re\nX=re.compile("'+b'a'*64+b'")\nY=eval("danger")\n'
        labels={k[0] for k in g.risky_literals(raw,())};self.assertEqual(labels,{'protected_reference_or_embedded_literal','dynamic_reader_or_embedded_payload'})
    def test_actual_settled_R3_structured_edit(self):
        path=os.getenv('ENGINEERING_ACTUAL_REGEX_EDIT')
        if not path:self.skipTest('actual native edit witness not provided')
        edit=json.loads(Path(path).read_bytes())['edits'][0]
        raw=subprocess.check_output(['git','show','b681aebb7383a27f1ce606baa35af690e77d948a:'+edit['path']],timeout=5)
        self.assertEqual(sha256(raw).hexdigest(),edit['baseSha256']);before=edit['before'].encode();self.assertEqual(raw.count(before),1)
        after=raw.replace(before,edit['after'].encode());self.assertEqual(g.risky_literals(after,())-g.risky_literals(raw,()),{})
        # The prior exact verifier reported a static false positive; prove its
        # actual unchanged gate source, not a mock of a hypothetical gate.
        old_path=os.getenv('ENGINEERING_PREVIOUS_GATE_FILE')
        self.assertTrue(old_path);old=Path(old_path);spec=importlib.util.spec_from_file_location('prior_gate',old);m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
        self.assertTrue(any(k[0]=='dynamic_reader_or_embedded_payload' for k in m.risky_literals(after,())-m.risky_literals(raw,())))
