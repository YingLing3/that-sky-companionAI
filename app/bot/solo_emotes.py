"""Pure menu policy; the runtime and UI share the original verified solo pairs.

No protocol, account state, animation offsets, native modules or session imports.
GroundSit belongs to a separate three-stage controller. Unknowns play once.
"""
from functools import lru_cache

# Material stems lifted verbatim from room_pose.SOLO_EMOTE_EXITS, not translated names.
_STEMS = frozenset("""
AmazedEmote_1 AmazedEmote_2 ApologizeEmote_1 ApologizeEmote_2
ArmWaveEmote_1 ArmWaveEmote_2 BalanceEmote_1 BalanceEmote_2
BallTrickEmote_1 BallTrickEmote_2 BaskEmote_1 BaskEmote_2
BellyScratchEmote_1 BellyScratchEmote_2 BreakDanceEmote_1 BreakDanceEmote_2
ButterflyEmote_1 ButterflyEmote_2 ColdEmote_1 ColdEmote_2
ComeWithMeEmote_1 ComeWithMeEmote_2 ConductEmote_1 ConductEmote_2
CrabwalkEmote_1 CrabwalkEmote_2 CuteclapEmote_1 CuteclapEmote_2
DizzyEmote_1 DizzyEmote_2 DozeEmote_1 DozeEmote_2
DrawEmote_1 DrawEmote_2 DuckEmote_1 DuckEmote_2
FaintEmote_1 FaintEmote_2 FloatEmote_1 FloatEmote_2
GriefEmote_1 GriefEmote_2 HandstandEmote_1 HandstandEmote_2
HeadbobEmote_1 HeadbobEmote_2 HypedanceEmote_1 HypedanceEmote_2
JellyDanceEmote_1 JellyDanceEmote_2 JollyDanceEmote_1 JollyDanceEmote_2
LoopDanceEmote_1 LoopDanceEmote_2 MarchingEmote_1 MarchingEmote_2
OuchEmote_1 OuchEmote_2 PeekEmote_1 PeekEmote_2
PenguinDanceEmote_1 PointEmote_1 PointEmote_2 PointupEmote_1
PointupEmote_2 PrayEmote_1 PrayEmote_2 PullupEmote_1
PullupEmote_2 RaiseTheRoofEmote_1 RaiseTheRoofEmote_2 ReadingEmote_1
ReadingEmote_2 RhythmicClapEmote_1 RhythmicClapEmote_2 SaluteEmote_1
SaluteEmote_2 SlouchEmote_1 SlouchEmote_2 SparklerEmote_1
SparklerEmote_2 SpinTrickEmote_1 SpinTrickEmote_2 ThumbsUpEmote_2
UseTheForceEmote_1 UseTheForceEmote_2 VoilaEmote_1 VoilaEmote_2
WaitEmote_1 WaitEmote_2 WelcomeEmote_1 WelcomeEmote_2
WindPoseEmote_1 WindPoseEmote_2 WriteEmote_1 WriteEmote_2
""".split())
ENTER_TO_EXIT = {s + "Enter": s + "Exit" for s in _STEMS}


def enter_material(anims):
    if not isinstance(anims, (list, tuple)) or not anims or not all(isinstance(a, str) for a in anims):
        return None
    # An exact Enter anywhere in a variant is evidence (some packs include intro/loop/exit
    # clips). A single bare family+variant/Loop is accepted ONLY when its exact pair exists.
    enters = {a for a in anims if a in ENTER_TO_EXIT}
    if len(enters) == 1:
        enter = next(iter(enters))
        stem = enter[:-5]
        if anims[0] == enter or all(a in (enter, stem, stem + "Loop", stem + "Exit") for a in anims):
            return enter
    if len(anims) == 1:
        clip = anims[0]
        stem = clip[:-4] if clip.endswith("Loop") else clip
        if stem in _STEMS:
            return stem + "Enter"
    return None


def levels(entry):
    """Verified persistent MENU levels in this installed catalog row (never variant count)."""
    if not isinstance(entry, dict) or entry.get("ground_sit"):
        return []
    import motion_catalog
    try:
        variants = entry["levels"]
        return sorted(i for i, row in motion_catalog._ui_rows(entry).items()
                      if enter_material(variants.get(str(row["variant"]))))
    except (TypeError, KeyError, ValueError, AttributeError):
        return []


def play_command(plan, src="desktop"):
    import motion_catalog
    cmd = motion_catalog.emote_command(plan, 0, src=src)
    if cmd.get("pose") != "anim":
        return cmd
    enter = enter_material(plan.get("anims"))
    if enter:
        cmd["name"] = enter
    else:
        # A conflicting multi-clip variant can still start with a known Enter.
        # Make the negative classification explicit at the controller boundary.
        cmd["one_shot_only"] = True
    cmd["menu_emote"] = plan["name"]
    if type(plan.get("ui_level")) is int:
        cmd["menu_level"] = plan["ui_level"]
    return cmd


def tag(event, cmd):
    name, level = cmd.get("menu_emote"), cmd.get("menu_level")
    if isinstance(name, str) and 0 < len(name) <= 80 and type(level) is int and 1 <= level <= 64:
        event.menu_selection = (name, level)


@lru_cache(maxsize=256)
def catalog_selection(material):
    """For chat/legacy callers without an explicit menu tag, resolve the name without guessing a menu level."""
    if material not in ENTER_TO_EXIT:
        return (None, None)
    try:
        import motion_catalog
        for name, row in motion_catalog._load_catalog()[0]["emotes"].items():
            if row.get("ground_sit"):
                continue
            for lv, ui in sorted(motion_catalog._ui_rows(row).items()):
                if enter_material(row["levels"].get(str(ui["variant"]))) == material:
                    # Material may be shared across menu levels; do not invent the level.
                    return name, None
    except (FileNotFoundError, KeyError, OSError, ValueError, TypeError, AttributeError):
        pass
    return (None, None)


def public_state(state):
    if not isinstance(state, dict):
        state = {}
    name, lvl = state.get("active_emote"), state.get("active_level")
    if not isinstance(name, str) or not 0 < len(name) <= 80:
        return {"active_emote": None, "active_level": None}
    return {"active_emote": name, "active_level": lvl if type(lvl) is int and 1 <= lvl <= 64 else None}

