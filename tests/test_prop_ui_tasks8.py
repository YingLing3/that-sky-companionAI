"""Retained props resource validation; download setup need not show optional props."""
from pathlib import Path
import ast
import copy
import sys
import types
import unittest
from unittest import mock

ROOT=Path(__file__).resolve().parents[1]
APP=ROOT/'app'


def subset(rel,names,env=None):
    source=(APP/rel).read_text(encoding='utf-8')
    nodes=[]
    for n in ast.walk(ast.parse(source)):
        if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef)) and n.name in names:
            n=copy.deepcopy(n);n.decorator_list=[];nodes.append(n)
    ns={'Path':Path,**(env or {})}
    exec(compile(ast.fix_missing_locations(ast.Module(body=nodes,type_ignores=[])),rel,'exec'),ns)
    return ns


class PropsStatusTests(unittest.TestCase):
    def setUp(self):
        self.props = ROOT / "tests/props-fixture"
        self.present = False

    def status(self,validator,proof=None):
        common=types.ModuleType('xg_gamedata.common');common.APP_ROOT=APP
        props=types.ModuleType('skyterrain.props');props.load_generated_catalog=validator
        ns=subset('xg_gamedata/status.py',{'props_status'},{'__name__':'xg_gamedata.status','__package__':'xg_gamedata',
                    'read_json':lambda *_:proof or {'counts':{'ready':3,'known':8}}})
        with mock.patch.dict(sys.modules,{'xg_gamedata.common':common,'skyterrain.props':props}), \
             mock.patch.object(Path, 'is_file', return_value=self.present):
            return ns['props_status'](self.props,{'build':421629})

    def test_missing_props_does_not_claim_ready_from_task_history(self):
        validator=mock.Mock();result=self.status(validator)
        self.assertFalse(result['ready']);self.assertEqual(result['state'],'missing');validator.assert_not_called()

    def test_state_uses_shared_full_runtime_validator(self):
        self.present = True
        validator=mock.Mock(return_value={})
        result=self.status(validator)
        self.assertTrue(result['ready']);self.assertEqual(result['count'],3)
        validator.assert_called_once_with(self.props,expected_build=421629)

    def test_bad_shard_or_wrong_build_stays_invalid(self):
        self.present = True
        result=self.status(mock.Mock(side_effect=ValueError('synthetic missing shard')))
        self.assertFalse(result['ready']);self.assertEqual(result['state'],'invalid')

class SetupReadinessTests(unittest.TestCase):
    def completion(self, starter_done):
        scope = subset("launcher/wizard.py", {"is_complete"},
                       {"consent_ok":lambda:True, "_wizard":lambda:{"completed_at":"fixture"}})
        rows = [{"id":step,"done":step != "starter" or starter_done}
                for step in ("risk","service","login","starter","ai","owner","finish")]
        return scope["is_complete"](rows)

    def test_optional_props_do_not_block_completed_setup(self):
        self.assertTrue(self.completion(True))

    def test_missing_core_assets_still_block_setup(self):
        self.assertFalse(self.completion(False))


if __name__ == "__main__":
    unittest.main()
