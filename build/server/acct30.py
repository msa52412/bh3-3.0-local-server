"""acct30.py — 2.9 用户数据（JSON 存放）+ 已验证 tag 的响应编码。

参考 1.9 服务端的两层结构：
  1) account fixture（JSON，可读写、可热加载）——对应 1.9 account.json
  2) schema/字节编码层——对应 1.9 server19_protocol.py 的 encode_message

差异（必须明确）：2.9 的 protobuf tag 目前只对「实测过」的字段有把握，
所以本模块只构造 11(GetMainDataRsp) / 25(GetAvatarDataRsp) 两个消息，
其余 cmd 仍由 mock30.py 的旧常量兜底。新增任何字段前，先补 tag 依据。

字段 tag 依据（L2/L3 混合，逐条注在 _main_fields/_avatar_fields 里）：
  GetMainDataRsp: 1 retcode / 2 nickname / 3 level / 4 exp / 5 hcoin / 6 scoin
                  7 stamina / 8 stamina_recover_left_time / 9 ..._config_time
                  10 skill_point / 13 skill_point_limit / 19 assistant_avatar_id
                  28 is_all / 29 mcoin
  Avatar:         1 avatar_id / 2 star / 3 level
  GetAvatarDataRsp: 1 retcode / 2 avatar_list(repeated Avatar) / 3 is_all
"""
import json
import os
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
USERS = HERE / "users"
DEFAULT = HERE / "account29_default.json"

_lock = threading.Lock()
_cache = {}  # uid -> (mtime, dict)


def log(msg):
    import time
    print("[%s] ACCT %s" % (time.strftime("%H:%M:%S"), msg), flush=True)


# ---------------- protobuf primitives ----------------

def varint(v):
    v = int(v)
    if v < 0:
        v &= 0xFFFFFFFFFFFFFFFF
    out = bytearray()
    while v > 0x7F:
        out.append((v & 0x7F) | 0x80)
        v >>= 7
    out.append(v)
    return bytes(out)


def tag_var(field, value):
    """varint 字段，value=None 表示不写（protobuf 默认值）。"""
    if value is None or value == 0:
        return b""
    return varint(field << 3 | 0) + varint(value)


def tag_var_force(field, value):
    """显式写 0 的 varint（exp 必须写 0，见 GAME_OVERRIDES[11] 的注释）。"""
    return varint(field << 3 | 0) + varint(value)


def tag_str(field, value):
    if not value:
        return b""
    raw = value.encode("utf-8")
    return varint(field << 3 | 2) + varint(len(raw)) + raw


def tag_msg(field, payload):
    return varint(field << 3 | 2) + varint(len(payload)) + payload


# ---------------- account store ----------------

def _defaults():
    return json.loads(DEFAULT.read_text(encoding="utf-8"))


def ensure(uid):
    """首次访问时按模板落地 users/<uid>.json；返回路径。"""
    path = USERS / ("%d.json" % uid)
    if not path.exists():
        USERS.mkdir(parents=True, exist_ok=True)
        acc = _defaults()
        acc["uid"] = uid
        save(uid, acc)
        log("created %s from template" % path.name)
    return path


def load(uid):
    path = ensure(uid)
    st = path.stat().st_mtime
    with _lock:
        hit = _cache.get(uid)
        if hit and hit[0] == st:
            return hit[1]
    acc = json.loads(path.read_text(encoding="utf-8"))
    with _lock:
        _cache[uid] = (st, acc)
    return acc


def save(uid, acc):
    USERS.mkdir(parents=True, exist_ok=True)
    path = USERS / ("%d.json" % uid)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(acc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    with _lock:
        _cache.pop(uid, None)


# ---------------- response builders ----------------

def main_body(acc):
    m = dict(acc.get("main") or {})
    out = bytearray()
    out += tag_var_force(1, 0)                              # retcode（显式写 0，对齐已验证字节）
    out += tag_str(2, m.get("nickname", ""))                # nickname
    out += tag_var(3, m.get("level", 1))                    # level
    out += tag_var_force(4, int(m.get("exp", 0)))           # exp（0 也写，客户端 Slider 需要）
    out += tag_var(5, m.get("hcoin", 0))                    # hcoin
    out += tag_var(6, m.get("scoin", 0))                    # scoin
    out += tag_var(7, m.get("stamina", 0))                  # stamina
    out += tag_var(8, m.get("stamina_recover_left_time", 0))
    out += tag_var(9, m.get("stamina_recover_config_time", 0))
    out += tag_var(10, m.get("skill_point", 0))             # skill_point
    out += tag_var(13, m.get("skill_point_limit", 0))       # skill_point_limit
    out += tag_var(19, m.get("assistant_avatar_id", 0))     # assistant_avatar_id
    out += tag_var(28, 1 if m.get("is_all", True) else 0)   # is_all（PlayerModule 有效性门）
    out += tag_var(24, m.get("on_medal_id", acc.get("on_medal_id", 0)))  # on_medal_id：当前佩戴的勋章
    out += tag_var(29, m.get("mcoin", 0))                   # mcoin
    return bytes(out)


ARTIFACT_MAX_LEVEL = {203: 6, 302: 6}   # 女武神·强袭 / 驱动装·山吹 增幅核心满级


def avatar_entry(a):
    body = bytearray()
    body += tag_var(1, a.get("avatar_id", 0))
    body += tag_var(2, a.get("star", 0))
    body += tag_var(3, a.get("level", 0))
    body += tag_var(4, int(a.get("exp", 0)))
    body += tag_var(6, a.get("weapon_unique_id", 0))   # 装备槽：武器 unique_id
    # 圣痕三槽 tag 7/8/9（1.9 schema 实测同序：weapon=6, stigmata_1..3=7..9；
    # 2.9 dump 里 proto.Avatar 的 _stigmata_unique_id_1..3 紧随 weapon 之后，
    # 且带 *Specified（optional）语义 —— 0 时不写即"未设置"，与原型一致）
    body += tag_var(7, a.get("stigmata_unique_id_1", 0))
    body += tag_var(8, a.get("stigmata_unique_id_2", 0))
    body += tag_var(9, a.get("stigmata_unique_id_3", 0))
    # 技能：proto.Avatar tag10 skill_list（AvatarSkill: 1=skill_id, 2=sub_skill_list;
    # AvatarSubSkill: 1=sub_skill_id, 2=level, 3=is_mask 可选，省略）
    for s in a.get("skill_list") or []:
        sk = tag_var(1, s.get("skill_id", 0))
        for sub in s.get("sub_skill_list") or []:
            sk += tag_msg(2, tag_var(1, sub.get("sub_skill_id", 0)) + tag_var(2, sub.get("level", 0)))
        body += tag_msg(10, sk)
    # 增幅核心（Artifact）：Avatar.avatar_artifact = tag 18 子消息，
    #   AvatarArtifactDetail.artifact_id=1 / artifact_level=2（均已在 Read_976/Read_1078 确证）。
    #   表里只有 203(女武神·强袭) 与 302(驱动装·山吹) 两套，各 6 级；5★/80 已满足 6 级门槛。
    lvl = ARTIFACT_MAX_LEVEL.get(int(a.get("avatar_id", 0)))
    if lvl:
        # is_artifact_switch_on = tag 3（Read_1078 case 3，proto 名称 AvatarArtifactDetail__get_is_artifact_switch_on）
        # 直接写成"已打开"，避免进页面点开关还要等服务端回包（会转圈）。
        body += tag_msg(18,
                        tag_var(1, int(a.get("avatar_id", 0)))
                        + tag_var(2, lvl)
                        + tag_var(3, 1))
    # 好感度：tag11 touch_goodfeel / tag13 stage_goodfeel（2.4 proto.Avatar ProtoMember 核实）
    # **必须显式写 0**：GalTouchModule.OnGetAvatarDataRsp 只在
    # touch_goodfeelSpecified && stage_goodfeelSpecified 都为真时才建 GalTouchInfoItem；
    # 缺字段则 _galTouchInfoItems 为空 → ChangeAvatar 空转 → GetCurrentTouchAvatarID=0
    # → SetGalInteract 的 InteractBegin(avatar=0) → GetMonoGalInteract=null → 主界面无气泡。
    body += tag_var_force(11, int(a.get("touch_goodfeel", 0)))
    body += tag_var_force(13, int(a.get("stage_goodfeel", 0)))
    # 皮肤：proto.Avatar tag14 dress_list(repeated) / tag15 dress_id（2.9 dump 字段序核实）
    for d in a.get("dress_list") or []:
        body += tag_var(14, d)
    body += tag_var(15, a.get("dress_id", 0))
    return bytes(body)


def avatar_body(acc):
    out = bytearray()
    out += tag_var_force(1, 0)
    for a in acc.get("avatar_list") or []:
        out += tag_msg(2, avatar_entry(a))
    out += tag_var(3, 1 if acc.get("is_all", True) else 0)  # is_all=1：AvatarModule 有效性门
    return bytes(out)


# ---------------- GetConfigRsp (cmd 110 -> 111) ----------------
# tag 依据：work/B2/dec_Serializer_Write_GetConfigRsp.c 里 WriteFieldHeader 的实参序列
#   （dump.cs 声明序号比真实 tag 小 1，不能直接用）。已核：server_cur_time=7、
#   16 个 avatar_combat_* = 16..30、scoin_limit=41、friends_point_limit=42、
#   avatar_max_add_goodfeel=12（中间 tag 11 在 2.9 已删除）。
# 系数来源 S2：1.9 BH2017/src/server19.py 的 AVATAR_COMBAT_CONFIG / POWER_UP_CONFIG。
CONFIG_FIELDS = [
    (2, "stamina_recover_config_time", 7200),
    (3, "skill_point_recover_config_time", 7200),
    (4, "avatar_revive_hcoin_cost", 0),
    (5, "same_type_power_up_rate", 100),
    (6, "day_time_offset", 14400),
    (8, "power_up_scoin_cost_rate", 50),
    (9, "max_friend_num", 100),
    (10, "endless_min_player_level", 25),
    (12, "avatar_max_add_goodfeel", 99999999),
    (16, "avatar_combat_base_weight", 100),
    (17, "avatar_combat_base_star_rate", 2000),
    (18, "avatar_combat_base_level_rate", 300),
    (19, "avatar_combat_base_unlock_star_rate", 1000),
    (20, "avatar_combat_skill_weight", 300),
    (21, "avatar_combat_island_weight", 1),
    (22, "avatar_combat_weapon_weight", 100),
    (23, "avatar_combat_weapon_rarity_rate", 5000),
    (24, "avatar_combat_weapon_sub_rarity_rate", 1000),
    (25, "avatar_combat_weapon_level_rate", 200),
    (26, "avatar_combat_stigmata_weight", 60),
    (27, "avatar_combat_stigmata_rarity_rate", 5000),
    (28, "avatar_combat_stigmata_sub_rarity_rate", 1000),
    (29, "avatar_combat_stigmata_level_rate", 200),
    (30, "avatar_combat_stigmata_suit_num_rate", 500),
    (41, "scoin_limit", 100000000),
    (42, "friends_point_limit", 100000),
]


def config_body(acc):
    """retcode=0 + 上表字段；server_cur_time 取当前时间（修 1970 弹窗）。"""
    import time as _t
    cfg = dict(acc.get("config") or {})
    out = bytearray()
    out += tag_var_force(1, 0)                                  # retcode
    out += tag_var(7, cfg.get("server_cur_time") or int(_t.time()))  # server_cur_time
    for tag, name, default in CONFIG_FIELDS:
        v = cfg.get(name, default)
        if tag == 4:                                            # 0 也要写：显式覆盖
            out += tag_var_force(tag, int(v))
        else:
            out += tag_var(tag, int(v))
    out += tag_str(32, cfg.get("region_name", "server29-local"))  # region_name
    # tag 85 anti_cheat_stage_check_config：空子消息（长度 0）即可。
    # Read_253 读到消息结束时会 new 一个空对象返回，于是 set_ 生效 -> +472 非空；
    # 两个 list 为空但非 null -> IsStageShouldCheckCheat 里 Contains 恒 false -> 不做关卡反作弊校验。
    out += bytes.fromhex("aa0500")
    return bytes(out)


# ---------------- GetEquipmentDataRsp (cmd 26 -> 27) ----------------
# tag 依据（实测，非 dump.cs 声明序号）：
#   GetEquipmentDataRsp: 1 retcode / 2 weapon_list / 3 stigmata_list /
#                        4 material_list / 5 is_all / 7 vitality_value
#   Weapon:              1 unique_id / 2 id / 3 level / 4 exp /
#                        5 is_protected / 6 cancel_protect_time / 7 is_extracted
#   Material:            1 id / 2 num
# 约束（L2）：武器行 id 必须在 WeaponData 命中且该行 powerType 必须在
#   PowerTypeData 命中——WeaponDataItem.GetPowerUpConf 查不到即 raise。
def weapon_entry(w):
    body = bytearray()
    body += tag_var(1, w.get("unique_id", 0))
    body += tag_var(2, w.get("id", 0))
    body += tag_var(3, w.get("level", 0))
    body += tag_var_force(4, int(w.get("exp", 0)))     # exp 显式写 0
    return bytes(body)


def material_entry(m):
    body = bytearray()
    body += tag_var(1, m.get("id", 0))
    body += tag_var(2, m.get("num", 0))
    return bytes(body)


#   Stigmata（2.9 WriteFieldHeader 实参，非声明序）：
#     1 unique_id / 2 id / 3 level / 4 exp / 5 is_protected / 6 is_affix_identify /
#     7 cancel_protect_time / 8 slot_num / 9 rune_list / 10 wait_select_rune_list /
#     11 refine_value / 12 promote_times / 13 title_level / 14 title_exp / 15 title_id
#   本步只写 1~4；rune_list 空、title_id 0、is_affix_identify 不写（默认 false）。
def stigmata_entry(s):
    body = bytearray()
    body += tag_var(1, s.get("unique_id", 0))
    body += tag_var(2, s.get("id", 0))
    body += tag_var(3, s.get("level", 0))
    body += tag_var_force(4, int(s.get("exp", 0)))     # exp 显式写 0
    return bytes(body)


def equipment_body(acc):
    out = bytearray()
    out += tag_var_force(1, 0)                          # retcode
    for w in acc.get("weapon_list") or []:
        out += tag_msg(2, weapon_entry(w))
    for s in acc.get("stigmata_list") or []:
        out += tag_msg(3, stigmata_entry(s))
    for m in acc.get("material_list") or []:
        out += tag_msg(4, material_entry(m))
    out += tag_var(5, 1 if acc.get("is_all", True) else 0)  # is_all：StorageModule 有效性门
    return bytes(out)


def activate_grandkey_skills(uid, pairs):
    """把 GrandKeyActivateSkillReq 的 key_list 落到账号；返回 retcode。
    材料（同律圣弦 7244）不扣除——账号里固定 999，任何扣减都视为“不生效”。
    """
    uid = uid or 10001
    acc = load(uid)
    cur = acc.get("grandkey_skills") or {}
    for key_id, skill_id in pairs:
        if key_id and skill_id:
            cur[str(int(key_id))] = int(skill_id)
    acc["grandkey_skills"] = cur
    save(uid, acc)
    return 0


DORM_FACILITY = ((101, 1), (102, 2), (103, 3), (104, 4),
                 (105, 5), (106, 6), (107, 7), (108, 8), (109, 9))
# DormitoryFacilityLevelData 里各 FacilityType 的最高等级
DORM_FACILITY_MAXLV = {1: 8, 2: 8, 3: 8, 4: 8, 5: 1, 6: 1, 7: 16, 8: 1, 9: 8, 10: 1}


# MedalData 全表 61 条：timeType=1 永久（48 个），timeType=2 限期（13 个）。
# 限期勋章按需求统一给 999 天（end_time = now + 999*86400），永久勋章 end_time=0。
MEDAL_LIMITED = (101019, 101020, 101021, 101023, 101030, 101031, 101032,
                 101036, 101037, 101053, 101054, 101055, 101056)
MEDAL_PERMANENT = (101001, 101002, 101003, 101004, 101005, 101007, 101008, 101009,
                   101010, 101011, 101012, 101013, 101014, 101015, 101016, 101017,
                   101018, 101022, 101024, 101025, 101026, 101027, 101028, 101029,
                   101033, 101034, 101035, 101038, 101039, 101040, 101041, 101042,
                   101043, 101044, 101045, 101046, 101047, 101048, 101049, 101050,
                   101051, 101052, 101057, 101058, 101059, 101060, 101061, 101062)
MEDAL_DAYS_999 = 999 * 86400


ENDLESS_GROUP_LEVEL = 34      # 默认：EndlessGroup 的 key（可被 account["endless_config"] 覆盖）
ENDLESS_MAX_PROGRESS = 25
ENDLESS_HARD_LEVEL = 51       # DynamicHardLvData[teamLv=80].hardLv（表上限）
ENDLESS_SIN_TYPE = 1          # 主题：1 普通（3=淫欲，见资源缺失说明）


def endless_progress(uid):
    acc = load(uid or 10001)
    return int(acc.get("endless_progress") or 0)


def _save_endless_progress(uid, value):
    uid = uid or 10001
    acc = load(uid)
    acc["endless_progress"] = int(value)
    save(uid, acc)


def _cfg(uid, key, default):
    """读 account["endless_config"] 里的单项；无则用默认。"""
    acc = load(uid or 10001)
    cfg = acc.get("endless_config") or {}
    try:
        return int(cfg.get(key, default))
    except Exception:
        return default


def endless_cfg(uid):
    """账号里的深渊配置（GM 页可改）：sin_type / group_level / hard_level。"""
    return {
        "sin_type": _cfg(uid, "sin_type", ENDLESS_SIN_TYPE),
        "group_level": _cfg(uid, "group_level", ENDLESS_GROUP_LEVEL),
        "hard_level": _cfg(uid, "hard_level", ENDLESS_HARD_LEVEL),
    }


def endless_begin_body(uid):
    """EndlessStageBeginRsp(142)：retcode=1 / progress=2 / group_level=3 / is_re_begin=6 /
    max_progress=7 / sum_sin_value=9 / is_angry_burst=10 / sin_type=11 / hard_level=13。
    """
    p = endless_progress(uid)
    out = bytearray()
    out += tag_var_force(1, 0)                     # retcode
    out += tag_var(2, p)                           # progress（当前层）
    out += tag_var(3, endless_cfg(uid)["group_level"])   # group_level
    out += tag_var(6, 0)                           # is_re_begin = false
    out += tag_var(7, ENDLESS_MAX_PROGRESS)        # max_progress
    out += tag_var(9, 0)                           # sum_sin_value
    out += tag_var(10, 0)                          # is_angry_burst
    out += tag_var(11, endless_cfg(uid)["sin_type"])     # sin_type
    out += tag_var(13, endless_cfg(uid)["hard_level"])   # hard_level（温度）
    return bytes(out)


def endless_end_body(uid, win=True):
    """EndlessStageEndRsp(144)：retcode=1 / progress=2 / end_status=3 / group_level=5 /
    stage_pass_time=6 / sin_type=10。打赢则 progress+1（上限 maxLevel）。"""
    uid = uid or 10001
    p = endless_progress(uid)
    if win:
        p = min(p + 1, ENDLESS_MAX_PROGRESS)
        _save_endless_progress(uid, p)
    out = bytearray()
    out += tag_var_force(1, 0)                     # retcode = SUCC
    out += tag_var(2, p)                           # progress（新层数）
    out += tag_var(3, 1 if win else 4)             # end_status：1=STAGE_WIN / 4=STAGE_EXIT
    out += tag_var(5, endless_cfg(uid)["group_level"])   # group_level
    out += tag_var(6, 60)                          # stage_pass_time（秒）
    out += tag_var(10, endless_cfg(uid)["sin_type"])     # sin_type
    return bytes(out)


def medal_op(uid, op, on_id, off_id):
    """MedalOpReq(451)：佩戴/卸下勋章，落盘后返回 retcode。
    tag：op=1 / on_id=2 / off_id=3（Read_1011 系列确证）。
    """
    uid = uid or 10001
    acc = load(uid)
    worn = int(acc.get("on_medal_id") or 0)
    if on_id:
        worn = int(on_id)
    elif off_id:
        if worn == int(off_id):
            worn = 0
    acc["on_medal_id"] = worn
    save(uid, acc)
    return 0


def medal_body(acc):
    """GetMedalDataRsp(450)：61 枚勋章全解锁；限期勋章 end_time = now + 999 天。
    命令：req=449 -> rsp=450（dump.cs CMD_ID）。
    tag：Rsp retcode=1 / medal_list=2 / is_all=3；Medal id=1 / end_time=2。
    """
    out = bytearray()
    out += tag_var_force(1, 0)                      # retcode
    now = int(time.time())
    for mid in MEDAL_PERMANENT:
        out += tag_msg(2, tag_var(1, mid) + tag_var(2, 0))
    for mid in MEDAL_LIMITED:
        out += tag_msg(2, tag_var(1, mid) + tag_var(2, now + MEDAL_DAYS_999))
    out += tag_var(3, 1)                            # is_all
    return bytes(out)


def dorm_body(acc):
    """GetDormDataRsp(602)：家园设施全部满级。
    命令：req=601 -> rsp=602（dump.cs CMD_ID）。
    tag：Rsp retcode=1 / data_type=2 / facility_data=9；
         DormFacilityData.facility_list=1；
         DormFacility.type=1 / level=2 / id=3 / begin_time=4。
    """
    out = bytearray()
    out += tag_var_force(1, 0)          # retcode
    out += tag_var(2, 1)                # data_type
    fac = bytearray()
    for fid, ftype in DORM_FACILITY:
        item = tag_var(1, ftype)                          # type
        item += tag_var(2, DORM_FACILITY_MAXLV.get(ftype, 1))  # level（满级）
        item += tag_var(3, fid)                           # id
        fac += tag_msg(1, item)                           # facility_list
    # house_list（tag 3）：DormHouse id=1 / level=4；101 圣芙蕾雅宿舍、102 海滨假日旅舍
    for hid in (101, 102):
        out += tag_msg(3, tag_var(1, hid) + tag_var(4, 1))
    out += tag_msg(9, bytes(fac))       # facility_data
    # 界面状态：show_house=11 / show_room=12 / is_allow_visit=14（都按"已解锁"给）
    out += tag_var(11, 101)             # show_house = 圣芙蕾雅宿舍
    out += tag_var(12, 1011)            # show_room  = 大厅
    out += tag_var(14, 1)               # is_allow_visit = true
    return bytes(out)


def grandkey_body(acc):
    """GetGrandKeyRsp(507)：4 把神之键全部满级满突破。
    命令号：req=506 -> rsp=507（GrandKeyModule.SetupInitRequestMap 里 AddRequestMap(module, 507, action)，
    注册的是"响应 cmd"；507 当请求发是错的，508/509 属于 SinDemonEx/迪拉克）。
    tag：Rsp retcode=1 / key_list=2 / is_all=3；
         GrandKey id=1 / end_time=2 / unlock_level=3 / scoin_num=4 / level=5 / breach_level=6 / activate_level=7 / skill=8。
    level/breach_level/activate_level 三个都要给满，只给 level 时突破与技能解锁判定不生效。
    """
    out = bytearray()
    out += tag_var_force(1, 0)                      # retcode
    # 每把键默认激活第一个特殊技能（GrandKey.grandKeySkillIDList[0]）；
    # 账号里 grandkey_skills 记录了玩家在页面上改选过的技能，优先用它。
    chosen = acc.get("grandkey_skills") or {}
    default_skill = {201: 20101, 202: 20201, 203: 20301, 204: 20401}
    for kid, maxlv in ((201, 10), (202, 10), (203, 10), (204, 1)):
        k = tag_var(1, kid)                         # id
        k += tag_var(3, 30)                         # unlock_level（武器 30 级可解锁）
        k += tag_var(5, maxlv)                      # level
        k += tag_var(6, maxlv)                      # breach_level
        k += tag_var(7, maxlv)                      # activate_level
        # skill（tag 8）→ GrandKeySkill{key_id=1, skill_id=2}：技能激活状态的持久化载体
        sid = int(chosen.get(str(kid)) or default_skill.get(kid) or 0)
        if sid:
            k += tag_msg(8, tag_var(1, kid) + tag_var(2, sid))
        out += tag_msg(2, k)                        # key_list
    out += tag_var(3, 1)                            # is_all
    return bytes(out)


# ---------------- 人偶（Elf）----------------
# 表：ElfData 2 行（101 / 102）、ElfStarData 0~7 星、ElfBreakData 满突破 80 级、
#     ElfTalentData 15 条（MaxLv=5）、ElfSlotUnlockData 4/5 槽（星 4 / 星 7 解锁）。
# tag 依据（IDA 反编译 ProtobufSerializerPartelf__Read_42 / Read_6 / Read_13 / Read_19）：
#   GetElfDataRsp: retcode=1 / elf_list=2 / elf_fragment_list=3 / elf_talent_list=4
#   Elf:           elf_id=1 / star=2 / level=3 / exp=4 / equip_talent_id_list=5(repeated)
#   ElfFragment:   elf_id=1 / fragment_num=2
#   ElfTalent:     talent_id=1 / talent_level=2 / equip_elf_id=3
# 关键：ElfModule.OnGetElfDataRsp 里 retcode==0 且 elf_list / elf_talent_list **都非空**才更新，
#   任一为 null 会走到 _Unwind_Resume（抛异常）——两个列表都必须至少一条。
# 解锁判定：ElfDataItem.get_Unlocked = (Level > 0)（ctor 里对 ElfData 全表建好条目，
#   星/等级靠 UpdateElfInfo 写入），所以「给 level」即「解锁」。
ELF_IDS = (101, 102)
ELF_MAX_STAR = 7
ELF_MAX_LEVEL = 80
ELF_TALENT_MAX_LEVEL = 5
ELF_TALENT_IDS = (10001, 10021, 10031, 10041, 10051, 10061, 10071, 10081,
                  10091, 10101, 10111, 10121, 10131, 10171, 10181)
# 每只人偶 MaxTalentSlot=4 / MaxTalentCost=4（天赋 TalentCost 均为 1），各挂 4 条。
# 天赋是「天赋库」共享的，同一条只能挂在一只人偶上，所以两只人偶取不相交的 4 条。
ELF_DEFAULT_EQUIP = {101: (10001, 10021, 10041, 10051),
                     102: (10061, 10071, 10081, 10091)}


def _elf_equip_map(acc):
    """返回 {talent_id: elf_id}；账号里没记录就用默认配装。"""
    src = acc.get("elf_equip") or ELF_DEFAULT_EQUIP
    out = {}
    for eid, tids in src.items():
        try:
            eid = int(eid)
        except (TypeError, ValueError):
            continue
        for t in tids or ():
            out[int(t)] = eid
    return out


def elf_body(acc):
    """GetElfDataRsp(2101)：两只人偶 7★/Lv.80、天赋库 15 条全 5 级、各挂 4 条。
    命令：req=2100 -> rsp=2101（dump.cs CMD_ID，ElfModule.SetupInitRequestMap）。
    """
    out = bytearray()
    out += tag_var_force(1, 0)                                  # retcode
    state = acc.get("elf_state") or {}
    for eid in ELF_IDS:
        st = state.get(str(eid)) or {}
        star = int(st.get("star", ELF_MAX_STAR))
        level = int(st.get("level", ELF_MAX_LEVEL))
        e = tag_var(1, eid)                                     # elf_id
        e += tag_var(2, star)                                   # star（7 = 满星）
        e += tag_var(3, level)                                  # level（>0 即解锁）
        e += tag_var_force(4, int(st.get("exp", 0)))            # exp
        for tid in (acc.get("elf_equip") or ELF_DEFAULT_EQUIP).get(str(eid), ()) \
                or ELF_DEFAULT_EQUIP.get(eid, ()):
            e += tag_var(5, int(tid))                           # equip_talent_id_list
        out += tag_msg(2, e)                                    # elf_list
    for eid in ELF_IDS:                                         # 碎片（满星后仅展示用）
        out += tag_msg(3, tag_var(1, eid) + tag_var(2, 100))
    equip = _elf_equip_map(acc)
    levels = acc.get("elf_talent_levels") or {}
    for tid in ELF_TALENT_IDS:
        lvl = int(levels.get(str(tid), ELF_TALENT_MAX_LEVEL))
        item = tag_var(1, tid) + tag_var(2, lvl)                # talent_id / talent_level
        if tid in equip:
            item += tag_var(3, equip[tid])                      # equip_elf_id
        out += tag_msg(4, item)                                 # elf_talent_list
    return bytes(out)


def elf_equip(uid, elf_id, talent_ids):
    """ElfEquipTalentReq(2113) 落盘：该人偶的 4 个槽位按顺序换成人偶天赋列表。"""
    uid = uid or 10001
    acc = load(uid)
    cur = dict(acc.get("elf_equip") or ELF_DEFAULT_EQUIP)
    cur[str(int(elf_id))] = [int(t) for t in talent_ids]
    acc["elf_equip"] = cur
    save(uid, acc)
    return 0


# ---------------- 商店（Store / Shop）----------------
# 命令：req=201 GetShopListReq -> rsp=202；req=203 BuyGoodsReq -> rsp=204（dump.cs CMD_ID）。
# tag 依据（IDA 反编译 ProtobufSerializerPartone__Read_478 / Read_1029 / Read_1105 / BuyGoodsRsp reader）：
#   GetShopListRsp: retcode=1 / shop_list=2(repeated)
#   Shop:  1 shop_id / 2 is_open / 3 text_map_name / 4 shop_icon_path / 5 goods_list(repeated)
#          6 next_auto_refresh_time / 7 manual_refresh_times / 8 refresh_item / 9 next_refresh_cost
#          10 max_manual_refresh_times / 11 shop_type / 12 currency_list(repeated)
#          13 schedule_change_time / 14 shop_name / 15 unlock_level / 16 all_goods_id_list(repeated)
#          17 begin_time / 18 end_time / 19 is_hot / 20 multi_currency / 21 is_double_confirm
#          22 is_show / 23 sort_priority / 24 toolbar_currency_list(repeated)
#   Goods: 1 goods_id / 2 buy_times / 3 can_be_refresh / 4 refresh_time_type / ...
#   BuyGoodsRsp: 1 retcode / 2 shop_id / 3 goods_id / 4 goods_buy_times / 5 item_id / 6 level / 7 num
# 价格、图标、内容全部由客户端按 goods_id 查 ShopGoodsData（ShopGoodsMetaData），
# 服务端只决定「哪些商品上架 + 已买次数」，所以 goods_id 必须真实存在于表里。
# 商店名：text_map_name 留空 -> 客户端用 ConfigShopTypeAndName[shop_type] 取名。
SHOP_DEFS = (
    # shop_id, shop_type, goods_ids, currency_list, refresh_days, sort
    (1, 1, tuple(range(1, 25)), (4, 5), 3, 10),                        # 普通商店（材料，金币/水晶）
    # 补给卡商店（shop_type=6）暂不上：MonoStoreGoodsItem.SetupView 对补给卡商品会查
    # PlayerDataItem.gachaTicketPriceDict[ticketID]，该字典要靠补给卡池数据填充，
    # 补给（GetGachaDisplayRsp）没接通前切到该标签必抛 KeyNotFoundException。
    # (6, 6, (35311, 35312, 35434, 1434, 1435), (1101, 1102), 3, 20),
)
SHOP_MAX_MANUAL_REFRESH = 2

_GOODS = None
_GOODS_MT = None


def _goods_meta(goods_id):
    """shop30_goods.json 由 tools/_gen_shop30.py 从 ShopGoodsData 导出。"""
    global _GOODS, _GOODS_MT
    p = HERE / "shop30_goods.json"
    try:
        mt = p.stat().st_mtime
    except OSError:
        return None
    if _GOODS is None or _GOODS_MT != mt:
        _GOODS = json.loads(p.read_text(encoding="utf-8"))
        _GOODS_MT = mt
    return _GOODS.get(str(int(goods_id)))


def _buy_times(acc, shop_id, goods_id):
    return int((acc.get("shop_buy_times") or {}).get("%d:%d" % (shop_id, goods_id), 0))


def shop_body(acc):
    """GetShopListRsp(202)：两个商店（普通商店 / 补给卡），商品按表上架。"""
    out = bytearray()
    out += tag_var_force(1, 0)                                  # retcode
    now = int(time.time())
    for shop_id, shop_type, goods_ids, currency, days, sort in SHOP_DEFS:
        s = tag_var(1, shop_id)                                 # shop_id
        s += tag_var(2, 1)                                      # is_open
        for gid in goods_ids:
            g = tag_var(1, gid)                                 # Goods.goods_id
            bt = _buy_times(acc, shop_id, gid)
            if bt:
                g += tag_var(2, bt)                             # Goods.buy_times
            s += tag_msg(5, g)                                  # goods_list
        s += tag_var(6, now + days * 86400)                     # next_auto_refresh_time
        s += tag_var(7, 0)                                      # manual_refresh_times（0 不写）
        s += tag_var(10, SHOP_MAX_MANUAL_REFRESH)               # max_manual_refresh_times
        s += tag_var(11, shop_type)                             # shop_type
        for c in currency:
            s += tag_var(12, c)                                 # currency_list
        s += tag_var(15, 1)                                     # unlock_level
        for gid in goods_ids:
            s += tag_var(16, gid)                               # all_goods_id_list
        s += tag_var(17, now - 86400)                           # begin_time
        s += tag_var(18, now + 30 * 86400)                      # end_time
        s += tag_var(22, 1)                                     # is_show
        s += tag_var(23, sort)                                  # sort_priority
        out += tag_msg(2, s)                                    # shop_list
    return bytes(out)


def buy_goods(uid, shop_id, goods_id):
    """BuyGoodsReq(203) 落盘：只记已买次数；返回 (retcode, item_id, num, buy_times)。
    材料不入库——账号 material_list 是固定 fixture，塞未知 id 会让 MaterialData 查不到而 NRE。
    """
    uid = uid or 10001
    acc = load(uid)
    meta = _goods_meta(goods_id)
    if meta is None:
        return 1, 0, 0, 0
    if not any(d[0] == int(shop_id) and int(goods_id) in d[2] for d in SHOP_DEFS):
        return 1, 0, 0, 0
    cur = dict(acc.get("shop_buy_times") or {})
    key = "%d:%d" % (int(shop_id), int(goods_id))
    cur[key] = int(cur.get(key, 0)) + 1
    acc["shop_buy_times"] = cur
    save(uid, acc)
    return 0, int(meta.get("item") or 0), int(meta.get("num") or 0), cur[key]


# ---------------- 补给（Gacha）----------------
# 命令：req=62 GetGachaDisplayReq -> rsp=63；req=58 GachaReq -> rsp=59（dump.cs CMD_ID）。
# tag 依据（IDA 反编译 ProtobufSerializerPartone__Read_201 / Read_974 / Read_1136 / Read_1148）：
#   GetGachaDisplayRsp: 1 retcode / 2 hcoin_gacha_data / 3 friends_point_gacha_data /
#                       8 gacha_random / 11 is_all / 15 type（**不是**声明序）
#   HcoinGachaData:     1 common_data / 2 ticket_hcoin_cost / 3 ticket_material_id /
#                       4 data_expire_time / 5 data_begin_time / 9 gacha_panel_type
#   GachaDisplayCommonData: 1 title_image / 2 supply_image / 3 title / 4 content /
#                           5 up_avatar_list / 8 rule / 9 content_detail /
#                           10 up_material_list / 15 gacha_id
#   GachaRsp:  1 retcode / 2 item_list / 4 gacha_random / 5 display
#   GachaItem: 1 item_id / 2 level / 3 num
# GachaType：1 友情 2 标配 3 精准 5 扩充角色 7 扩充装备 10 装备 12 特殊2；100 = 全部（客户端请求里就是 100）。
# 客户端 OnGetGachaDisplayRsp 只判 `retcode==0 && is_all!=0`，不按 type 过滤，所以给 is_all=1 + 标配数据即可。
# 3.0 没有 gacha pool 表（卡池内容在官方服务端），结果由服务端自造：从账号武器池随机取。
GACHA_TICKET = 1101            # 标配补给卡（MaterialTitle_1101）
GACHA_TICKET_COST = 280        # 单抽水晶价
GACHA_POOL_ID = 1
GACHA_POOL = {
    "gacha_id": GACHA_POOL_ID,
    "title": "标配补给",
    "content": "标配补给：每次补给消耗 1 张标配补给卡或 280 水晶，必得 3★ 以上装备。",
    "up_avatars": (101, 102, 103),          # 卡面 UP 角色（女武神 id）
}


def gacha_common_data(acc):
    """GachaDisplayCommonData：卡面标题/正文/UP 列表。title_image、supply_image 留空，
    客户端会退回 prefab 自带底图（路径写错反而会打 CheckPathBeforeLoadResource 报错）。"""
    fields = os.environ.get("GACHA_COMMON_FIELDS", "title,content,up,gacha")
    fields = {f.strip() for f in fields.split(",") if f.strip()}
    c = bytearray()
    if "title" in fields:
        c += tag_str(3, GACHA_POOL["title"])        # title
    if "content" in fields:
        c += tag_str(4, GACHA_POOL["content"])      # content
    if "up" in fields:
        for aid in GACHA_POOL["up_avatars"]:
            c += tag_var(5, aid)                    # up_avatar_list
    if "gacha" in fields:
        c += tag_var(15, GACHA_POOL["gacha_id"])    # gacha_id
    return bytes(c)


def gacha_display_body(acc):
    """GetGachaDisplayRsp(63)：标配补给（type=2）一个池子。

    默认只回 retcode：PlayerModule.OnGetGachaDisplayInfoRsp 只要收到 hcoin_gacha_data
    就会往 playerData.gachaTicketPriceDict 写价格，当前客户端在这条路径上抛 NRE
    （探针确认 playerData / 字典都非空，抛点在函数内部），所以卡池数据用 GACHA_ON=1 手动开。
    """
    out = bytearray()
    out += tag_var_force(1, 0)                      # retcode
    if not os.environ.get("GACHA_ON"):
        return bytes(out)
    now = int(time.time())
    fields = os.environ.get("GACHA_FIELDS", "common,cost,ticket,time,panel")
    fields = {f.strip() for f in fields.split(",") if f.strip()}
    h = bytearray()
    if "common" in fields:
        h += tag_msg(1, gacha_common_data(acc))     # common_data
    if "cost" in fields:
        h += tag_var(2, GACHA_TICKET_COST)          # ticket_hcoin_cost
    if "ticket" in fields:
        h += tag_var(3, GACHA_TICKET)               # ticket_material_id
    if "time" in fields:
        h += tag_var(4, now + 30 * 86400)           # data_expire_time
        h += tag_var(5, now - 86400)                # data_begin_time
    if "panel" in fields:
        h += tag_var(9, 1)                          # gacha_panel_type
    out += tag_msg(2, h)                            # hcoin_gacha_data
    if not os.environ.get("GACHA_NO_IS_ALL"):
        out += tag_var(11, 1)                       # is_all
    out += tag_var(15, 2)                           # type = GACHA_HCOIN
    return bytes(out)


def _gacha_pool_items(acc):
    """抽卡结果候选：账号里的武器（id 全部在 WeaponData 里，客户端能查表画图）。"""
    ids = []
    for w in acc.get("weapon_list") or []:
        wid = int(w.get("id") or 0)
        if wid:
            ids.append(wid)
    return ids


def gacha_pull(uid, num):
    """GachaReq(58)：返回 (retcode, [(item_id, level, num)])。不改库存（账号是固定 fixture）。"""
    uid = uid or 10001
    acc = load(uid)
    pool = _gacha_pool_items(acc)
    if not pool:
        return 1, []
    import random
    n = max(1, min(int(num or 1), 10))
    items = []
    for _ in range(n):
        items.append((random.choice(pool), 1, 1))
    return 0, items


# ---------------- 关卡数据（Stage / 主线）----------------
# 命令：req=41 GetStageDataReq -> rsp=42（dump.cs CMD_ID）。
# tag（沿用 mock30 里已实测的字节 + dump.cs 声明序，is_done 已在 10111 上验过）：
#   GetStageDataRsp: retcode=1 / stage_list=2(repeated) / is_all=5
#   Stage: id=1 / progress=2 / enter_times=3 / reset_times=4 / challenge_index_list=5 /
#          bonus_end_time=6 ... is_done=16（字段头 80 01）/ max_score=10 / max_rank=20
# 主线范围：StageData_Main 里 chapterId 1..12（654 关：普通 260 / 困难 197 / 噩梦 197），
# 由 tools/_gen_stage30.py 导出成 stage30_main.json。
# 解锁判定：主线下一关看上一关 is_done；章节解锁看 ChapterData + 玩家等级 + 上一章末关 is_done，
# 所以把 654 关全部 is_done=1 即可整条主线解锁（不需要额外章节协议，客户端没有 ChapterRsp）。
_STAGES = None
_STAGES_MT = None


def _main_stages():
    global _STAGES, _STAGES_MT
    p = HERE / "stage30_main.json"
    try:
        mt = p.stat().st_mtime
    except OSError:
        return []
    if _STAGES is None or _STAGES_MT != mt:
        _STAGES = json.loads(p.read_text(encoding="utf-8"))
        _STAGES_MT = mt
    return _STAGES


_STAGE_ALL = None
_STAGE_ALL_MT = None


def _stage_all():
    """stage_main30.json：StageData_Main 全表（4163 行，字段 id/ch）。"""
    global _STAGE_ALL, _STAGE_ALL_MT
    p = HERE / "stage_main30.json"
    try:
        mt = p.stat().st_mtime
    except OSError:
        return _stage_all_old()
    if _STAGE_ALL is None or _STAGE_ALL_MT != mt:
        _STAGE_ALL = json.loads(p.read_text(encoding="utf-8"))
        _STAGE_ALL_MT = mt
    return _STAGE_ALL


def _stage_all_old():
    """回退：旧的 stage30_main.json（654 关）。"""
    return [{"id": x["id"], "ch": 0} for x in _main_stages()]


def stage_body(acc):
    """GetStageDataRsp(42)：主线**全部**关卡（4163 关，含普通/困难/噩梦）解锁。
    数据源：server/stage_main30.json（由 StageData_Main 全表导出，字段 id/ch）。
    tag：Rsp retcode=1 / stage_list=2 / finished_chapter_list=3 / is_all=5；
         Stage id=1 / progress=2 / is_done=16。
    finished_chapter_list 必须给（章节卡片靠它解锁），chapters 取 1..12。
    """
    out = bytearray()
    out += tag_var_force(1, 0)                       # retcode
    chapters = set()
    for row in _stage_all():
        item = tag_var(1, int(row["id"]))
        item += tag_var(2, 3)                        # progress = 3 星
        item += tag_var(16, 1)                       # is_done
        out += tag_msg(2, item)                      # stage_list
        if int(row["ch"]) > 0:
            chapters.add(int(row["ch"]))
    for ch in sorted(chapters):
        out += tag_var(3, ch)                        # finished_chapter_list
    out += tag_var(5, 1)                             # is_all
    return bytes(out)


def mission_body(acc):
    """GetMissionDataRsp(113)：mission_list=[10007 status=3(FINISH) progress=1]，is_all=1。
    UnlockUIData[2].OnDoing=0 ⇒ 必须 status 3/5 才能解锁角色技能入口。"""
    # UnlockUIData[2].unlockByMission 实际是 10009（不是 10007），两个都发，
    # 否则技能 tab 的 UnLockByMission(2) 仍为 false。
    out = bytearray()
    out += tag_var_force(1, 0)          # retcode
    # UnlockUIData 里 id=3/4/7 分别指向 10141 / 10142 / 10051，一并置为完成态，
    # 覆盖家园等其它「任务解锁」入口。
    for mid in (10007, 10009, 10141, 10142, 10051):
        m = b"\x08" + varint(mid) + b"\x10\x03" + b"\x18\x01"   # mission_id / status=3(完成) / progress
        out += tag_msg(2, m)            # mission_list
    out += tag_var(7, 1)                # is_all
    # challenge_mission（tag 9）：GetMissionDataRsp.challenge_mission
    #   ChallengeMissionData: step_list=2(repeated) / is_unlock=6
    #   ChallengeMissionStep: step_id=1 / status=2 / has_take_bonus=3
    #   StepStatus: UNLOCK=0 / DOING=1 / REWARDING=2 / FINISH=3
    # 记忆战场等「挑战玩法」页按 step 索引列表，缺这一段会 ArgumentOutOfRangeException(List.get_Item)
    cm = bytearray()
    for step_id in range(1, 24):                    # ChallengeMissionStepData 共 23 行
        st = bytearray()
        st += tag_var(1, step_id)                   # step_id
        st += tag_var(2, 3)                         # status = FINISH
        st += tag_var(3, 1)                         # has_take_bonus
        cm += tag_msg(2, bytes(st))                 # step_list
    cm += tag_var(6, 1)                             # is_unlock
    out += tag_msg(9, bytes(cm))                    # challenge_mission
    return bytes(out)




def guide_body(acc):
    """GetFinishGuideDataRsp(128)：retcode=0 + guide_id_list(2)。
    客户端 OnGetFinishGuideDataRsp 只做 UpdateFinishCommonID(id)，
    id 不存在也无副作用；这里给 1..1500，覆盖功能入口/引导解锁判定。"""
    out = bytearray(tag_var_force(1, 0))
    for i in range(1, 1501):
        out += tag_var(2, i)
    return bytes(out)

BODIES = {
    128: guide_body,
    11: main_body,
    25: avatar_body,
    27: equipment_body,
    111: config_body,
    113: mission_body,
    507: grandkey_body,
    602: dorm_body,
    450: medal_body,   # 勋章（req=449 -> rsp=450）   # 家园（req=601 -> rsp=602）   # 神之键（req=506 -> rsp=507）
    2101: elf_body,    # 人偶（req=2100 -> rsp=2101）
    202: shop_body,    # 商店（req=201 -> rsp=202）
    63: gacha_display_body,   # 补给卡池展示（req=62 -> rsp=63）
    42: stage_body,    # 关卡数据（req=41 -> rsp=42），主线全通关
}


# ---------------- DressEquipmentReq (39 -> 40) ----------------
# 结构对齐 1.9 server19_equipment._dress + 2.9 实机请求体（08 65 10 02 18 0e）：
#   req: 1 avatar_id / 2 slot / 3 unique_id（三个都是 varint）
#   slot: 1=武器，2/3/4=圣痕上/中/下；unique_id=0 表示卸下
#   rsp 40 只有 retcode 一个字段：0 SUCC / 1 FAIL / 2 AVATAR_NOT_EXIST /
#        3 EQUIPMENT_NOT_EXIST / 4 EQUIPMENT_DRESSED / 5 EQUIPMENT_SLOT_ERROR /
#        6 COST_LACK / 7 AFFIX_NOT_IDENTIFY
# 骨架范围：账号层面改槽 + 回包 + 推 GetAvatarDataRsp/GetEquipmentDataRsp 快照。
# 未做：cost/负重上限（需要 avatardata.cost 与 PlayerDataItem.costAddByAvatarStar）、
#       baseType 槽位兼容（需要 stigmatadata.baseType / avatardata.weaponBaseTypeList）、
#       词缀鉴定门。这些等有表再补，判据同 1.9。
SLOT_FIELDS = {1: "weapon_unique_id", 2: "stigmata_unique_id_1",
               3: "stigmata_unique_id_2", 4: "stigmata_unique_id_3"}


_W_META = None
_W_MT = None
_A_META = None
_A_MT = None


def _weapon_meta(wid):
    global _W_META, _W_MT
    p = HERE.parent / "work" / "B2" / "weapon29_r92_full24.json"
    try:
        mt = p.stat().st_mtime
    except OSError:
        return None
    if _W_META is None or _W_MT != mt:
        _W_META = {int(x["ID"]): x for x in json.loads(p.read_text(encoding="utf-8"))}
        _W_MT = mt
    return _W_META.get(int(wid))


def _avatar_meta(aid):
    global _A_META, _A_MT
    p = HERE.parent / "work" / "B2" / "avatar30_all.json"
    if not p.is_file():
        p = HERE.parent / "work" / "B2" / "avatar29_26rows.json"
    try:
        mt = p.stat().st_mtime
    except OSError:
        return None
    if _A_META is None or _A_MT != mt:
        _A_META = {int(x["avatarID"]): x for x in json.loads(p.read_text(encoding="utf-8"))}
        _A_MT = mt
    return _A_META.get(int(aid))


def dress(uid, avatar_id, slot, unique_id):
    """改一个装备槽；返回 (retcode, avatar_id)。成功时已落盘。"""
    uid = uid or 10001
    acc = load(uid)
    avatars = {a.get("avatar_id"): a for a in acc.get("avatar_list") or []}
    avatar = avatars.get(avatar_id)
    if avatar is None:
        return 2, None
    if type(slot) is not int or slot not in SLOT_FIELDS or (slot == 1 and not unique_id):
        return 5, None
    if unique_id:
        pool = acc.get("weapon_list") or [] if slot == 1 else acc.get("stigmata_list") or []
        hit = next((w for w in pool if int(w.get("unique_id", 0)) == unique_id), None)
        if hit is None:
            return 3, None
        if slot == 1:
            # 角色只吃一种武器类型：weapon.baseType 必须在 avatar.weaponBaseTypeList 内
            wm = _weapon_meta(hit.get("id", 0))
            am = _avatar_meta(avatar_id)
            if wm and am and int(wm.get("baseType") or 0) not in (am.get("weaponBaseTypeList") or []):
                log("dress reject weapon type: avatar=%s weapon=%s baseType=%s list=%s"
                    % (avatar_id, hit.get("id"), wm.get("baseType"), am.get("weaponBaseTypeList")))
                return 5, None
        # 武器与圣痕的 unique_id 是两套独立命名空间，不能跨槽比较（否则 uid 撞号会误报 DRESSED）
        fields = {1: SLOT_FIELDS[1]} if slot == 1 else                  {s: f for s, f in SLOT_FIELDS.items() if s != 1}
        owners = [(aid, s) for aid, a in avatars.items() for s, f in fields.items()
                  if a.get(f) == unique_id]
        if any(o != (avatar_id, slot) for o in owners):
            return 4, None
    avatar[SLOT_FIELDS[slot]] = int(unique_id)
    save(uid, acc)
    log("dress avatar=%s slot=%s unique_id=%s ok" % (avatar_id, slot, unique_id))
    return 0, avatar_id


_DRESS_META = None
_DRESS_META_MTIME = None


def _dress_meta(dress_id):
    """用 DressData 源（work/B2/dress29_2rows.json）做 dressType/avatarIDList 校验。"""
    global _DRESS_META, _DRESS_META_MTIME
    p = HERE.parent / "work" / "B2" / "dress30_all.json"
    if not p.is_file():
        p = HERE.parent / "work" / "B2" / "dress29_2rows.json"
    try:
        mt = p.stat().st_mtime
    except OSError:
        return None
    if _DRESS_META is None or _DRESS_META_MTIME != mt:
        _DRESS_META = {int(x["dressID"]): x for x in json.loads(p.read_text(encoding="utf-8"))}
        _DRESS_META_MTIME = mt
    return _DRESS_META.get(int(dress_id))


def set_dress(uid, avatar_id, dress_id):
    """SetDressReq(248) -> 249；语义照 1.9 server19_equipment._set_dress。

    retcode: 0 成功 / 2 AVATAR_NOT_EXIST / 3 DRESS_NOT_EXIST / 4 DRESS_CAN_NOT_USE。
    dress_id=0 或 avatar_id 表示还原默认装。
    """
    uid = uid or 10001
    acc = load(uid)
    avatars = {a.get("avatar_id"): a for a in acc.get("avatar_list") or []}
    avatar = avatars.get(avatar_id)
    if avatar is None or not int(avatar.get("star", 0) or 0):
        return 2
    if dress_id in (0, avatar_id):
        avatar["dress_id"] = 0
        save(uid, acc)
        log("set_dress avatar=%s -> default" % avatar_id)
        return 0
    meta = _dress_meta(dress_id)
    if meta is None:
        return 3
    if dress_id not in (avatar.get("dress_list") or []):
        return 3
    if avatar_id not in (meta.get("avatarIDList") or []) or int(meta.get("dressType") or 0) != 1:
        return 4
    for aid, a in avatars.items():
        if aid != avatar_id and a.get("dress_id") == dress_id:
            a["dress_id"] = 0
    avatar["dress_id"] = int(dress_id)
    save(uid, acc)
    log("set_dress avatar=%s dress=%s ok" % (avatar_id, dress_id))
    return 0


def dress_notifications(uid):
    """穿戴成功后按 1.9 顺序推快照：先 GetAvatarDataRsp，再 GetEquipmentDataRsp。

    客户端 AvatarChangeEquipPageContext.OnDressEquipmentRsp 在 retcode==0 后
    会取 AvatarDataItem.GetStigmata(slot)，取到 0 就直接 return（页面不刷新、
    也不关）。所以只回 retcode 不够，必须把新的 avatar 快照推过去。
    """
    acc = load(uid or 10001)
    return [(25, avatar_body(acc)), (27, equipment_body(acc))]


def body_for(rid, uid):
    """返回该 rsp 的 body；未登记的 cmd 返回 None（交回 mock30 旧常量）。"""
    fn = BODIES.get(rid)
    if fn is None:
        return None
    acc = load(uid or 10001)
    return fn(acc)
