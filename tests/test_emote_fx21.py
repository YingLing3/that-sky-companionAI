"""terrainfix.21 offline tests: the Actor fixture and temporary name tables only."""
import ast
from contextlib import contextmanager
import json
from pathlib import Path
import re
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "app"
BOT = APP / "bot"
AI_SOURCE = BOT / "ai_companion.py"
FX = "kParticleFlags_Emote2"

sys.path[:0] = [str(APP), str(BOT)]
import anim_pose
import motion_catalog


class ActorEmoteFxTests(unittest.TestCase):
    def test_current_and_history_fields_round_trip_independently(self):
        body = (ROOT / "tests" / "fixtures" / "actor_0168_candle.bin").read_bytes()
        initial = anim_pose.read(body)
        fields = anim_pose.field_info(body)["fields"]
        for name in ("emote_fx", "h_emote_fx"):
            with self.subTest(name=name):
                self.assertTrue(fields[name]["available"])
                self.assertEqual(fields[name]["bit_width"], 4)
                self.assertEqual(fields[name]["maximum"], 8)
        self.assertNotEqual(fields["emote_fx"]["bit_offset"], fields["h_emote_fx"]["bit_offset"])

        first = anim_pose.write(body, emote_fx=1, h_emote_fx=8)
        self.assertEqual(anim_pose.read(first), dict(initial, emote_fx=1, h_emote_fx=8))
        second = anim_pose.write(first, emote_fx=0)
        self.assertEqual(anim_pose.read(second), dict(initial, emote_fx=0, h_emote_fx=8))
        third = anim_pose.write(second, h_emote_fx=1)
        self.assertEqual(anim_pose.read(third), dict(initial, emote_fx=0, h_emote_fx=1))

    def test_effect_for_each_valid_menu_level(self):
        for level, selector in enumerate((0, 1, 0, 1, 0, 1), start=1):
            with self.subTest(level=level):
                effect = {"enabled": bool(selector), "id": FX if selector else None}
                self.assertEqual(anim_pose.emote_fx_for_command(level, effect), selector)

    def test_invalid_level_or_effect_does_not_produce_actor_value(self):
        on = {"enabled": True, "id": FX}
        off = {"enabled": False, "id": None}
        for level, effect in (
            (0, off), (7, off), (-2, on), (True, off), ("2", on), (2.0, on),
            (2, None), (2, {}), (2, off), (3, on),
            (2, {"enabled": 1, "id": FX}), (2, {"enabled": True, "id": "unknown"}),
            (3, {"enabled": False, "id": FX}),
        ):
            with self.subTest(level=level, effect=effect):
                self.assertIsNone(anim_pose.emote_fx_for_command(level, effect))


@contextmanager
def temporary_catalog(*, explicit):
    rows = {
        str(level): {
            "variant": variant,
            "effect": FX if level % 2 == 0 else None,
            "source": "fixture",
        }
        for level, variant in enumerate(("1", "3", "2", "2", "3", "1"), start=1)
    }
    emotes = {
        name: {
            "aliases": [alias],
            "default": "1",
            "levels": {"1": [name + "A"], "2": [name + "B"], "3": [name + "C", name + "D"]},
            "seconds": {"1": 1, "2": 2, "3": 4},
        }
        for name, alias in (("嘲讽", "挑衅"), ("害羞", "羞涩"))
    }
    if explicit:
        for entry in emotes.values():
            entry.update(ui_levels=rows, ui_default=1)

    with tempfile.TemporaryDirectory(prefix="fx21-catalog-", dir=ROOT / "tests") as tmp:
        path = Path(tmp) / "catalog.json"
        path.write_text(json.dumps({"emotes": emotes, "stances": {}}, ensure_ascii=False), encoding="utf-8")
        motion_catalog._load_catalog.cache_clear()
        try:
            with mock.patch.object(motion_catalog, "_CATALOG_PATH", path):
                yield emotes
        finally:
            motion_catalog._load_catalog.cache_clear()


class CatalogEmoteFxTests(unittest.TestCase):
    def test_explicit_menu_levels_use_catalog_variants_and_effects(self):
        with temporary_catalog(explicit=True) as emotes:
            self.assertEqual(motion_catalog.emote_ui_levels(emotes["嘲讽"]), [1, 2, 3, 4, 5, 6])
            for level, expected_variant in enumerate(("1", "3", "2", "2", "3", "1"), start=1):
                with self.subTest(level=level):
                    plan = motion_catalog.resolve_emote(f"挑衅{level}")
                    self.assertEqual((plan["name"], plan["ui_level"], plan["variant"]),
                                     ("嘲讽", level, expected_variant))
                    self.assertEqual(plan["anims"], emotes["嘲讽"]["levels"][expected_variant])
                    self.assertTrue(plan["explicit_ui_level"])
                    self.assertEqual(plan["effect"], {
                        "enabled": level % 2 == 0,
                        "id": FX if level % 2 == 0 else None,
                        "source": "fixture",
                    })
            default = motion_catalog.resolve_emote("嘲讽")
            self.assertEqual(default["ui_level"], 1)
            self.assertFalse(default["explicit_ui_level"])

    def test_fallback_menu_levels_pair_variants_and_clamp_to_four(self):
        with temporary_catalog(explicit=False) as emotes:
            self.assertEqual(motion_catalog.emote_ui_levels(emotes["害羞"]), [1, 2, 3, 4])
            for requested, level, variant in ((1, 1, "1"), (2, 2, "1"), (3, 3, "2"),
                                               (4, 4, "2"), (6, 4, "2")):
                with self.subTest(requested=requested):
                    plan = motion_catalog.resolve_emote(f"{requested}级羞涩")
                    self.assertEqual((plan["ui_level"], plan["variant"]), (level, variant))
                    self.assertEqual(plan["effect"], {
                        "enabled": level % 2 == 0,
                        "id": FX if level % 2 == 0 else None,
                        "source": "fallback",
                    })


def compile_nodes(nodes, environment):
    subset = ast.Module(body=nodes, type_ignores=[])
    exec(compile(subset, str(AI_SOURCE), "exec"), environment)
    return environment


class ChatEmoteFxTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tree = ast.parse(AI_SOURCE.read_text(encoding="utf-8"), filename=str(AI_SOURCE))

    def parser_environment(self):
        functions = {"parse_level_emote", "_emote_with_user_level"}
        constants = {"_CN_LEVEL", "_LEVEL_EMOTE_WRAP"}
        nodes = [
            node for node in self.tree.body
            if (isinstance(node, ast.FunctionDef) and node.name in functions)
            or (isinstance(node, ast.Assign)
                and any(isinstance(target, ast.Name) and target.id in constants for target in node.targets))
        ]
        return compile_nodes(nodes, {"re": re, "motion_catalog": motion_catalog})

    def test_parses_only_explicit_chat_level(self):
        parse = self.parser_environment()["parse_level_emote"]
        with temporary_catalog(explicit=True):
            for text, expected in (("/嘲讽2", "嘲讽2"), ("/做害羞4动作", "害羞4"),
                                   ("／二级挑衅", "二级挑衅"), ("嘲讽一下", None),
                                   ("/做嘲讽动作", None), ("无关动作2", None)):
                with self.subTest(text=text):
                    self.assertEqual(parse(text), expected)

    def test_model_label_inherits_only_same_explicit_user_action_level(self):
        with_level = self.parser_environment()["_emote_with_user_level"]
        with temporary_catalog(explicit=True):
            for default, texts, expected in (
                ("嘲讽", ["嘲讽一下"], "嘲讽"),
                ("嘲讽", ["做害羞4动作"], "嘲讽"),
                ("嘲讽", ["嘲讽2", "来一个六级的挑衅"], "嘲讽6"),
                ("害羞", ["请做羞涩四级动作"], "害羞4"),
                ("嘲讽2", ["嘲讽6"], "嘲讽2"),
            ):
                with self.subTest(default=default, texts=texts):
                    self.assertEqual(with_level(default, texts), expected)

    def test_segment_directly_writes_control_path_without_replacement(self):
        companion = next(node for node in self.tree.body
                         if isinstance(node, ast.ClassDef) and node.name == "Companion")
        emote = next(node for node in companion.body
                     if isinstance(node, ast.FunctionDef) and node.name == "emote")
        write_segment = next(node for node in emote.body
                             if isinstance(node, ast.FunctionDef) and node.name == "write_segment")
        writes = [
            node for node in ast.walk(write_segment)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name) and node.func.value.id == "POSE_CONTROL"
        ]
        # The Windows reader can hold the file open: renaming/replacing it is not compatible.
        self.assertEqual([node.func.attr for node in writes], ["write_text"])
        with temporary_catalog(explicit=True):
            plan = motion_catalog.resolve_emote("嘲讽2")
            control = mock.Mock(spec_set=["write_text"])
            env = compile_nodes([write_segment], {
                "json": json, "motion_catalog": motion_catalog, "plan": plan, "POSE_CONTROL": control,
            })
            env["write_segment"](0)
            env["write_segment"](1)
        self.assertEqual(control.write_text.call_count, 2)
        first, second = control.write_text.call_args_list
        self.assertEqual(first.kwargs, {"encoding": "utf-8"})
        self.assertEqual(second.kwargs, {"encoding": "utf-8"})
        self.assertEqual(json.loads(first.args[0]), {
            "pose": "anim", "name": "嘲讽C", "seconds": 2.0, "ui_level": 2, "variant": "3",
            "effect": {"enabled": True, "id": FX, "source": "fixture"},
        })
        self.assertEqual(json.loads(second.args[0]), {"pose": "anim", "name": "嘲讽D", "seconds": 2.0})


if __name__ == "__main__":
    unittest.main()
