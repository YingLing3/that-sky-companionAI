"""TF24: desktop Handler -> native room controller using only temporary local data."""
from contextlib import ExitStack
from io import BytesIO
from pathlib import Path
from queue import Queue
from types import SimpleNamespace
import json
import os
import threading
import time
import unittest
from unittest.mock import Mock, patch
import tempfile
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
ACTOR = ROOT / "tests/fixtures/actor_0168_candle.bin"
GEN = "a" * 32

# A full discovery may already be using the baseline qfsky module tree.
# Never mutate that interpreter's cwd, module search path, or import cache.
if __name__ == "__main__":
    sys.path[:0]=[str(ROOT/"app/escort-v31-server"),str(ROOT/"app"),str(ROOT/"app/bot")]
    import anim_pose
    import candle_flag
    import control_api
    import desktop_actions as desk
    import room_pose as room
    import shout
    import solo_emotes
    import stance
    import stance_runtime as sr
    import xg_paths


class DesktopRoomActions(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.dir = Path(self.stack.enter_context(tempfile.TemporaryDirectory(dir=ROOT/"tests")))
        self.local(xg_paths,"CONTROL",self.dir)
        self.local(xg_paths,"LOGS",self.dir)
        self.local(desk.xg_account, "ROOT", self.dir)
        self.local(desk.xg_account, "ACTIVE_FILE", self.dir/"fixture-active")
        self.local(room,"CONTROL_DIR",self.dir)
        self.stack.enter_context(patch.dict(room.map_long_engine.POSE_OVERRIDE,{},clear=True))
        self.body=ACTOR.read_bytes()

    def local(self,obj,name,value):
        return self.stack.enter_context(patch.object(obj,name,value))

    def ctl(self):
        return room.PoseController(self.dir/"pose.json",self.body,Mock(),lambda *a,**k:None,threading.Event())

    def test_real_overlay_candle_modes_and_bad_file(self):
        engine=room.map_long_engine
        self.assertIn("escort-v31-server",str(engine.__file__))
        post=lambda body: engine.MapLongEngine._cw_post(object(),body)
        # A previous original animation callback still executes before the appearance layer.
        self.stack.enter_context(patch.dict(os.environ,{"CLAUDEWORK_LONG":"1"}))
        hook=Mock(return_value=self.body)
        engine.POSE_OVERRIDE["post"]=hook
        for mode in ("lit","unlit","off"):
            self.assertEqual(desk.write_route("/api/candle",{"mode":mode})[0],200)
            self.assertEqual(desk.read_route("/api/candle",{})[1]["mode"],mode)
            expected=candle_flag._apply(self.body,mode) if mode!="off" else self.body
            self.assertEqual(post(b"unused"),expected)
        self.assertEqual(hook.call_count,3)
        (self.dir/"candle_flag.json").write_text('{"broken":',encoding="utf8")
        self.assertEqual(candle_flag.get_mode(),"off")
        self.assertEqual(post(b"unused"),self.body)

    def test_stance_checked_and_actual_actor_persist_across_controller(self):
        ctl=self.ctl()
        self.local(sr,"_ui",lambda:(self.dir,GEN))
        fake=Mock()
        profile={"attitude":"0","hair":1}
        fake.post.side_effect=lambda path,payload: profile.update(payload["outfit"]) or {"ok":True}
        self.local(stance,"current",lambda c:({},dict(profile)))
        self.local(stance,"client",lambda a:fake)
        bridge=sr.ControllerBridge(self.dir,lambda:GEN,
            lambda value,ok:stance.set_checked(value,"test",ok),room.attitude_of,room.map_long_engine.POSE_OVERRIDE,ctl.log)
        ctl._stance_bridge=bridge
        # Previous room's single-slot command targets the default, not the explicit choice below.
        ctl.path.write_text('{"pose":"attitude","value":0}',encoding="utf8")
        os.utime(ctl.path,(time.time()-120,time.time()-120))
        code,pending=desk.write_route("/api/stance",{"id":3})
        self.assertEqual((code,pending["status"]),(202,"pending"))
        ctl._poll(); self.assertTrue(bridge.job["done"].wait(2));ctl._poll()
        self.assertEqual(room.attitude_of(ctl.seed),3)
        ctl._set_override(self.body)
        out=room.map_long_engine.POSE_OVERRIDE["seed"]
        self.assertEqual(room.attitude_of(out),3)
        bridge.hook(room.map_long_engine.MapLongEngine._cw_post(object(),out))
        ctl._poll()
        self.assertEqual(sr.desktop_status(pending["request_id"])[0],200)
        self.assertEqual((self.dir/"attitude").read_text().strip(),"3")
        self.assertEqual(room.attitude_of(self.ctl().seed),3)

    def test_stance_server_mismatch_reports_error_not_success(self):
        self.local(sr,"_ui",lambda:(self.dir,GEN))
        self.local(stance,"current",lambda c:({},{"attitude":"0"}))
        self.local(stance,"client",lambda a:Mock(post=lambda *a:{"ok":True}))
        bridge=sr.ControllerBridge(self.dir,lambda:GEN,lambda v,ok:stance.set_checked(v,"test",ok),
                                   room.attitude_of,{},Mock())
        _,pending=desk.write_route("/api/stance",{"id":2})
        apply=Mock()
        bridge.poll(apply); self.assertTrue(bridge.job["done"].wait(2)); bridge.poll(apply)
        code,result=sr.desktop_status(pending["request_id"])
        self.assertEqual((code,result["ok"],result["error"]),(422,False,"outfit_mismatch"))
        apply.assert_not_called()
        self.assertFalse((self.dir/"attitude").exists())

    def test_normal_and_loud_shout_fields_and_dispatch(self):
        self.local(desk,"current",lambda *_:True)
        self.local(room,"_owned_voice_ids",lambda:{0})
        self.local(room,"voice_of",lambda b:0)
        for loud,kind in [(False,"short"),(True,"long")]:
            done=Queue(); done.put("ok")
            c=SimpleNamespace(seed=self.body,_set_voice=Mock(),_apply=Mock(return_value=True),log=Mock(),
                _desktop_voice_job=({"voice":0,"loud":loud,"request_id":"fixture"},done))
            desk.finish_voice(c)
            c._apply.assert_called_once_with({"pose":"shout","kind":kind,"count":1})
            ev=shout.ShoutEvent(kind,anim_pose.read(self.body),10)
            if loud:
                charge=ev.post(self.body,10.0)
                self.assertEqual(anim_pose.read(charge)["key"],shout.SHOUT_CHARGE)
            out=ev.post(self.body,11.21 if loud else 10.0)
            self.assertEqual(shout._read_value(out,shout.FLAG_TOKEN),1)
            self.assertEqual(shout._read_value(out,shout.TYPE_TOKEN),2 if loud else 1)

    def test_locked_unknown_and_wrong_environment_never_grant(self):
        self.stack.enter_context(patch.dict(os.environ,{"XG_ANDROID_RUN_ID":"ignored"}))
        self.assertEqual(room._owned_voice_ids(),{0})
        sr.write(self.dir/"voices_owned.json",{"owned":[1,True,7,11,13,15]})
        self.assertEqual(room._owned_voice_ids(),{0,1})
        self.local(desk,"live_state",lambda:{"desktop_account":"a","desktop_room":GEN})
        self.local(desk,"voice_rows",lambda _:[{"id":3,"owned":False},{"id":4,"owned":None}])
        before=set(self.dir.iterdir())
        for vid,code in [(3,"voice_locked"),(4,"voice_unknown"),(7,"voice_locked")]:
            n,r=desk.write_route("/api/voice",{"id":vid,"loud":True})
            self.assertEqual((n,r["error"]),(409,code))
        self.assertEqual(set(self.dir.iterdir()),before)
        w=Mock(last_error=None,owned_voices=lambda:[{"id":0}])
        self.local(desk,"wardrobe_for",lambda _:w)
        self.assertEqual(desk.select_voice("a",self.dir,3,lambda:True),"voice_locked")
        w.apply_voice.assert_not_called()

    def test_hold_and_stop_own_event_not_ground_sit_or_candle(self):
        ctl=self.ctl()
        candle_flag.set_mode("lit")
        plan={"name":"祈祷","ui_level":1,"variant":"1","anims":["PrayEmote_1Loop"],"seconds":[1],
              "effect":{},"explicit_ui_level":False}
        cmd=solo_emotes.play_command(plan)
        self.assertEqual(cmd["name"],"PrayEmote_1Enter")
        ctl._apply(cmd)
        ev=ctl.event
        self.assertIsInstance(ev,anim_pose.ContinuousEmoteEvent)
        ev.post(ctl.seed,10)
        self.assertEqual(ev.phase(86410)[0],"holding")
        self.assertEqual(ctl._menu_selection(),("祈祷",1))
        ctl._apply({"pose":"stop_emote"})
        self.assertIsInstance(ctl.event,anim_pose.EmoteExitEvent)
        fresh=self.ctl()
        fresh._apply({"pose":"ground_sit","ui_level":1})
        sit=fresh.event
        self.assertIsInstance(sit,anim_pose.GroundSitEvent)
        fresh._apply({"pose":"stop_emote"})
        self.assertIs(fresh.event,sit)
        self.assertEqual(candle_flag.get_mode(),"lit")
        plan["anims"]=["standalone_once"]
        self.assertTrue(solo_emotes.play_command(plan)["one_shot_only"])

    def test_handler_cookie_origin_lock_invalid_requests_do_not_write(self):
        def req(path,raw=None,authorized=True,origin="http://localhost"):
            h=object.__new__(control_api.Handler)
            h.path=path; h.rfile=BytesIO(raw or b"");h.wfile=BytesIO()
            h.headers={"Origin":origin,"Host":"localhost","Content-Length":str(len(raw or b""))}
            h.cookie_token=lambda:"test-fixture" if authorized else ""
            h.token=lambda:"test-fixture"
            h.reply=lambda status,doc:(status,doc)
            return h.do_GET() if raw is None else h.do_POST()
        for route,raw in [("/api/candle",b'{"mode":"lit","mode":"unlit"}'),("/api/stance",b'{"id":true}'),
                  ("/api/voice",b'{"id":2,"loud":1}'),("/api/actions/stop",b'{"mode":"off"}'),
                  ("/api/actions/play",b'{"name":2,"level":1}')]:
            self.assertEqual(req(route,raw,False)[0],403)
            self.assertEqual(req(route,raw,origin="http://wrong-host")[0],403)
            with control_api.LOCK:
                self.assertEqual(req(route,raw)[0],409)
            self.assertEqual(req(route,raw)[0],400)
        self.assertEqual(req("/api/candle",authorized=False)[0],403)
        self.assertEqual(req("/api/candle",origin="http://wrong-host")[0],403)
        self.assertEqual(list(self.dir.iterdir()),[])
        self.local(desk,"live_state",lambda:{"desktop_account":"fixture","desktop_room":GEN})
        self.local(sr,"write",Mock(side_effect=PermissionError("file in use")))
        code,result=req("/api/actions/stop",b"{}")
        self.assertEqual(code,503)
        self.assertFalse(result["ok"])

    def test_cross_account_unlocked_voice_uses_same_runner_directory(self):
        acct=desk.xg_account
        self.local(acct,"DEFAULT_ACCOUNT","primary")
        acct.ACTIVE_FILE.write_text("secondary",encoding="utf8")
        directory=acct.state_dir("secondary")
        default=acct.state_dir(acct.DEFAULT_ACCOUNT)
        default.mkdir(exist_ok=True,parents=True)
        sr.write(default/"voices_owned.json",{"owned":[0,4]})
        (default/"voice").write_text("4")
        pose=self.dir/"pose.json"
        pose.write_text('{"pose":"voice","value":1}',encoding="utf8")
        os.utime(pose,(time.time()-120,time.time()-120))
        tracker=SimpleNamespace(ready=True,room_generation=1)
        ctl=room.PoseController(pose,self.body,tracker,Mock(),threading.Event(),account="secondary")
        self.assertEqual(room.CONTROL_DIR,directory)
        self.assertIsNone(room._control_voice())
        fake=Mock(last_error=None,owned_voices=lambda:[{"id":0},{"id":1}],
                  plan_voice=lambda *a,**k:{"voice":1,"reason":"noop"})
        self.local(desk,"wardrobe_for",lambda _:fake)
        self.assertEqual(desk.select_voice("secondary",directory,1,lambda:True),"ok")
        self.assertEqual(room._owned_voice_ids(),{0,1})
        ctl._poll()
        self.assertFalse((directory/"voice").exists(), "old account/room command replayed")
        self.local(room.threading,"Timer",Mock())
        ctl._set_voice(1)
        self.assertEqual(room.voice_of(ctl.seed),1)
        self.assertEqual(room._control_voice(),1)
        self.assertEqual((default/"voice").read_text(),"4")
        q=dict(issued=time.time(),desktop_room=ctl._desktop_generation())
        self.assertTrue(desk.current(ctl,q))
        # One tap is claimed; rapid repeated taps never replace a promised sound.
        self.local(desk,"live_state",lambda:{"desktop_account":"secondary","desktop_room":ctl._desktop_generation()})
        self.local(desk,"voice_rows",lambda s:[{"id":1,"owned":True}])
        untouched=pose.read_bytes()
        code,msg=desk.write_route("/api/voice",{"id":1,"loud":False})
        self.assertEqual(code,202)
        self.assertEqual(desk.write_route("/api/voice",{"id":1,"loud":True})[1]["error"],"busy")
        self.assertEqual(pose.read_bytes(),untouched)
        pending=Mock()
        self.local(desk,"begin_voice",pending)
        desk.poll_voice(ctl,directory);desk.poll_voice(ctl,directory)
        self.assertEqual(pending.call_count,1)
        self.assertEqual(pending.call_args.args[1]["request_id"],msg["request_id"])
        acct.ACTIVE_FILE.write_text("other",encoding="utf8")
        self.assertFalse(desk.current(ctl,q))
        with patch.object(acct,"state_dir",side_effect=OSError("unavailable")):
            with self.assertRaises(OSError):room._control_dir_for(pose,"secondary")


if __name__ == "__main__":
    unittest.main()
else:
    def isolated(name):
        def run(self):
            with tempfile.TemporaryDirectory(dir=ROOT/"tests") as d:
                env={k:os.environ[k] for k in ("SYSTEMROOT","WINDIR","PATH") if k in os.environ}
                env.update(PYTHONDONTWRITEBYTECODE="1",XG_DATA_DIR=d,TMP=d,TEMP=d)
                p=subprocess.run([sys.executable,"-B","-X","utf8",str(Path(__file__).resolve()),
                                  "DesktopRoomActions."+name],cwd=ROOT,env=env,
                                 stdout=subprocess.PIPE,stderr=subprocess.STDOUT,timeout=30)
                self.assertEqual(p.returncode,0,p.stdout.decode("utf8","replace")[-3000:])
        return run
    DesktopRoomActions.setUp=unittest.TestCase.setUp
    for name in tuple(vars(DesktopRoomActions)):
        if name.startswith("test_"):setattr(DesktopRoomActions,name,isolated(name))
