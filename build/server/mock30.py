"""mock30.py — 2.9 通用简单服务端 + 代理（参考 2.4 mock24.py 缩小版）。

角色:
  :80    HTTP   —— 全路径 200 + 记录请求（JSON 优先）
  :443   HTTPS  —— 自签证书 + 记录请求
  :8899  HTTP 代理 —— CONNECT 做 TLS 中间人，记录真实域名/明文请求，全 200
  :21019 GAME   —— 只记录前 256B 帧头，暂不回包（登录握手留到下一步）

所有请求写入 mock30.log；未知路径一律 200 `{"retcode":0}`，先看客户端到底问什么。
用法: python mock30.py [--no-game]
"""
import argparse
import json
import os
import socket
import ssl
import struct
import zlib
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import os

HERE = Path(__file__).resolve().parent
LOG = Path(os.environ.get("BH3_LOG", str(HERE / "mock30.log")))
CERT = HERE / "cert29b.pem"
KEY = HERE / "key29b.pem"
CFG = HERE / "config30.json"

# ---- 嵌入式（APK 内）可调参数；不设环境变量时与 PC 行为一致 ----
HTTP_PORT = int(os.environ.get("BH3_HTTP_PORT", "80"))
HTTPS_PORT = int(os.environ.get("BH3_HTTPS_PORT", "443"))
GAME_PORT = int(os.environ.get("BH3_GAME_PORT", "21019"))
PROXY_PORT = int(os.environ.get("BH3_PROXY_PORT", "8899"))
NO_PROXY = os.environ.get("BH3_NO_PROXY", "") == "1"
NO_TLS = os.environ.get("BH3_NO_TLS", "") == "1"

# 流式资源真实文件（数据包里是平铺的 android/<name>.unity3d）
# 设备内指向 /sdcard/Android/data/<pkg>/files/StreamingAsb/android
STREAM_ASB_DIR = Path(os.environ.get(
    "BH3_STREAM_ASB",
    r"D:/BH3/[安卓]崩坏三v2.9-3.4数据包/数据包v2.9-3.4/崩坏3 数据包v3.0/com.miHoYo.enterprise.NGHSoD/files/StreamingAsb/android",
))
BODY = b'{"retcode":0,"data":{}}'

_lock = threading.Lock()

# ---- 区服档案：{host} 用哪个地址回给客户端（本地导流时必须是 127.0.0.1）----
try:
    import region30 as _rg
    LOCAL_HOST = _rg.get("local_host", "127.0.0.1")
except Exception:  # pragma: no cover
    LOCAL_HOST = "127.0.0.1"


VIDEO_DIR = HERE / "video"

# 资源包按 basename 建索引：客户端请求路径里的目录段（overseas01/2.9/...）与本地 ab/ 结构不一定一致，
# 直接命中失败时按文件名兜底，避免一路 404 让客户端判"本地数据无效"。
_AB_INDEX = {}


def ab_by_name(name):
    if not _AB_INDEX:
        try:
            for p in (HERE / "ab").rglob("*"):
                if p.is_file():
                    _AB_INDEX[p.name] = p
        except Exception:
            pass
    return _AB_INDEX.get(name)


def ab_lookup(path):
    """返回 (bytes, 描述) 或 (None, 原因)"""
    if "/asset_bundle/" not in path:
        return None, None
    rel = path.split("/asset_bundle/", 1)[1].split("?", 1)[0]
    f = HERE / "ab" / rel
    if f.is_file():
        return f.read_bytes(), "direct %s" % rel
    hit = ab_by_name(rel.rsplit("/", 1)[-1])
    if hit is not None:
        return hit.read_bytes(), "basename %s" % hit.name
    return None, "miss %s" % rel


def video_file(path):
    """path 形如 /Video/start.mp4 或 /video/Video/start.mp4 -> 本地 video/ 下同名文件"""
    i = path.find("/Video/")
    if i < 0:
        return None
    rel = path[i + 1:]
    f = VIDEO_DIR / rel
    return f if f.is_file() else None


def special_response(path):
    try:
        cfg = json.loads(CFG.read_text(encoding="utf-8")) if CFG.exists() else {}
    except Exception:
        cfg = {}
    if "/account" in path:
        # SDK 账号接口（2.9 客户端 POST /account/sdk/login，body: account=..&password=..）
        # 响应字段名来自 stringliteral 0x58D923C~0x58D9268：retcode/uid/email/mobile/
        # is_email_verify/realname/identity_card/third_party_*
        uid = "10001"
        tok = "mock30token0123456789abcdef"
        acc = {"uid": uid, "token": tok, "account": "test", "email": "test@local",
               "mobile": "", "is_email_verify": 0, "realname": "", "identity_card": "",
               "third_party_display_name": "", "third_party_type": "", "third_party_uid": ""}
        resp = {"retcode": 0, "message": "OK", "code": 0,
                "data": {"account": acc, "uid": uid, "token": tok},
                "account": acc, "token": tok, "uid": uid}
        resp.update({k: acc[k] for k in ("email", "mobile", "is_email_verify", "realname", "identity_card")})
        log("ACCOUNT sdk resp uid=%s len=%d" % (uid, len(json.dumps(resp))))
        return json.dumps(resp).encode()
    if "/assets/" in path:
        rel = path.split("/assets/", 1)[1].split("?", 1)[0].lstrip("/")
        f = HERE / "assets" / rel
        if f.is_file():
            log("ASSETS hit %s -> %d bytes" % (rel, f.stat().st_size))
            return f.read_bytes()
        # zip 回退：客户端会先要 <name>.zip（内含同名 .unity3d），我们现打包返回
        if rel.endswith(".zip"):
            inner = rel[:-4].rsplit("/", 1)[-1]
            for cand in (STREAM_ASB_DIR / inner, HERE / "assets" / (rel[:-4])):
                if cand.is_file():
                    import io as _io, zipfile as _zip
                    buf = _io.BytesIO()
                    with _zip.ZipFile(buf, "w", _zip.ZIP_STORED) as zf:
                        zf.write(cand, arcname=cand.name)
                    log("ASSETS zip %s -> %d bytes" % (rel, buf.tell()))
                    return buf.getvalue()
        # 回退：客户端要 StreamingAsb/android/HD/asb/<f>，数据包里是 android/<f>
        if rel.startswith("StreamingAsb/android/"):
            name = rel.rsplit("/", 1)[-1]
            f2 = STREAM_ASB_DIR / name
            if f2.is_file():
                log("ASSETS flat %s -> %d bytes" % (name, f2.stat().st_size))
                return f2.read_bytes()
        log("ASSETS miss %s" % rel)
        return b""

    if "/asset_bundle/" in path:
        data, how = ab_lookup(path)
        if data is not None:
            log("AB hit %s -> %d bytes" % (how, len(data)))
            return data
        log("AB miss %s" % how)
    vf = video_file(path)
    if vf is not None:
        log("VIDEO hit %s -> %d bytes" % (path[:60], vf.stat().st_size))
        return vf.read_bytes()
    if "query_dispatch" in path:
        dp = json.loads(json.dumps(cfg.get("dispatch", {}))
                        .replace("{host}", LOCAL_HOST)
                        .replace("{game_port}", str(GAME_PORT)).replace("{http_port}", str(HTTP_PORT)))
        return json.dumps(dp).encode()
    if "res_version" in path:
        p = HERE / "res_version"
        if p.exists():
            return p.read_bytes()
    if "query_gateway" in path:
        gw = json.loads(json.dumps(cfg.get("gateway", {}))
                        .replace("{host}", LOCAL_HOST)
                        .replace("{game_port}", str(GAME_PORT)).replace("{http_port}", str(HTTP_PORT)))
        return json.dumps(gw).encode()
    return BODY


def log(msg):
    """写日志。**绝不因为日志出错而杀掉服务线程**（历史上就栽在 PermissionError 上）。"""
    line = "[%s] %s" % (time.strftime("%H:%M:%S"), msg)
    with _lock:
        try:
            print(line, flush=True)
        except Exception:
            pass
        try:
            with LOG.open("a", encoding="utf-8", errors="replace") as f:
                f.write(line + "\n")
        except Exception:
            pass


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *a):
        pass

    def _reply(self):
        # GM 网页与 API：优先于游戏资源分发
        if self.path == "/gm" or self.path.startswith("/gm?"):
            import gm30web
            ctype, data = gm30web.handle(self.path, self.command, b"", {})
            self._ctype = ctype
            return data
        if self.path.startswith("/gm/api/"):
            import gm30web, urllib.parse as _up
            raw = getattr(self, "_body", b"")
            q = _up.parse_qs(_up.urlsplit(self.path).query)
            got = gm30web.handle(self.path, self.command, raw, q)
            if got:
                self._ctype, data = got
                return data
            self._ctype = "application/json; charset=utf-8"
            return b'{"ok":false,"err":"unknown api"}'
        self._ctype = "application/json; charset=utf-8"
        return special_response(self.path)

    def _do(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(n) if n else b""
        self._body = body
        log("%s %s %s host=%s len=%d body=%s" %
            (self.command, self.path, self.request_version,
             self.headers.get("Host", "-"), n, body[:160].decode("utf-8", "replace").replace("\n", " ")))
        try:
            reply = self._reply()
            self.send_response(200)
            self.send_header("Content-Type", getattr(self, "_ctype", "application/json; charset=utf-8"))
            self.send_header("Content-Length", str(len(reply)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(reply)
            self.wfile.flush()
            log("HTTP sent ok %s %d bytes" % (self.path[:60], len(reply)))
        except Exception as e:
            log("HTTP send fail %s %r (body %d)" % (self.path[:60], e, len(reply)))

    do_GET = do_POST = do_HEAD = do_PUT = do_DELETE = _do


def serve_http(port, tls=False):
    srv = ThreadingHTTPServer(("0.0.0.0", port), H)
    if tls:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(str(CERT), str(KEY))
        srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
    log("HTTP%s listening :%d" % ("S" if tls else "", port))
    srv.serve_forever()


def proxy_conn(c, addr):
    """HTTP 代理: CONNECT 后 MITM，记录明文。"""
    try:
        c.settimeout(15)
        buf = b""
        while b"\r\n\r\n" not in buf:
            x = c.recv(4096)
            if not x:
                return
            buf += x
        head = buf.split(b"\r\n\r\n")[0].decode("latin1")
        lines = head.split("\r\n")
        first = lines[0]
        log("PROXY %s <- %s" % (first, addr[0]))
        if first.startswith("CONNECT "):
            host = first.split()[1]
            c.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(str(CERT), str(KEY))
            sc = ctx.wrap_socket(c, server_side=True)
            req = b""
            try:
                sc.settimeout(10)
                while b"\r\n\r\n" not in req:
                    x = sc.recv(4096)
                    if not x:
                        return
                    req += x
                txt = req.decode("latin1")
                log("MITM %s :: %s" % (host, txt.split("\r\n")[0]))
                mpath = txt.split("\r\n")[0].split()[1] if len(txt.split("\r\n")[0].split()) > 1 else "/"
                reply = special_response(mpath)
                body = (b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                        b"Content-Length: %d\r\nConnection: close\r\n\r\n%s" % (len(reply), reply))
                try:
                    sc.sendall(body)
                    log("MITM sent ok %s %d bytes" % (host, len(body)))
                    # 判别 (c)：发完之后对端是否立刻关闭
                    try:
                        sc.settimeout(2.0)
                        tail = sc.recv(1)
                        log("MITM peer %s %s" % (host, "closed" if tail == b"" else "kept-open"))
                    except Exception as te:
                        log("MITM peer %s %s" % (host, type(te).__name__))
                except Exception as se:
                    log("MITM send fail %s %r (body %d)" % (host, se, len(body)))
                    raise
            except Exception as e:
                log("MITM err %s: %s" % (host, type(e).__name__))
            finally:
                sc.close()
        else:
            path = first.split()[1] if len(first.split()) > 1 else "/"
            reply = special_response(path)
            log("PROXY reply %s -> %d bytes" % (path[:70], len(reply)))
            c.sendall((b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                       b"Content-Length: %d\r\nConnection: close\r\n\r\n%s" % (len(reply), reply)))
    except Exception as e:
        log("proxy err %s" % e)
    finally:
        try:
            c.close()
        except Exception:
            pass


def serve_proxy(port):
    s = socket.socket()
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind(("0.0.0.0", port))
    s.listen(8)
    log("PROXY listening :%d" % port)
    while True:
        c, a = s.accept()
        threading.Thread(target=proxy_conn, args=(c, a), daemon=True).start()


HEAD_MAGIC = 0x01234567
TAIL_MAGIC = 0x89ABCDEF
HEADER = struct.Struct("!IHHIIIIIHIHI")
HEADER_SIZE = 40
CRC32_SEED = 0xF0E1D2C3

# cmd 编号来自 tools/cmdid30.py 从 dump.cs 抽出（server29/cmdid30.json）
_GAME = {}
try:
    _GAME = json.loads((HERE / "cmdid30.json").read_text(encoding="utf-8"))
except Exception:
    pass

# 账号 JSON 层（参考 1.9 account fixture）：目前只接管 11/25 两个已验证消息，
# 其余仍是下面的常量。模块缺失时退回纯常量模式，不影响启动。
try:
    import acct30
except Exception as _e:  # pragma: no cover
    acct30 = None
    print("acct30 unavailable: %r" % (_e,), flush=True)

GAME_REQ2RSP = {int(k): v for k, v in _GAME.get("req_to_rsp", {}).items()}
GAME_NOTIFY = {int(x) for x in _GAME.get("notify", [])}
GAME_RSP_NAME = {int(k): v for k, v in _GAME.get("by_id", {}).items()}

# 空 body 会被反序列化成 null ⇒ OnXxxRsp NRE。DEFAULT_MSG = field999 varint0，
# protobuf-net 跳过未知字段并给出默认实例（2.4 RULING-56）。
DEFAULT_MSG = bytes.fromhex("B83E00")

# 不回包的 rsp：这些 handler 在没有真实数据时会越界/NRE（回包本身只会把客户端往错路径上推）
#   1054 GetOpenworldMapRsp: NewOpenWorldModule.CheckInfoInit 0x215B58E 对 dict[1054] 的 List<uint>
#        直接 get_Item(0)，空列表即 ArgumentOutOfRangeException（2.9 没有 openworld 地图表可填）
NO_REPLY_RSP = {1054}

# 人偶养成请求 -> 应答 cmd（dump.cs CMD_ID）：2105 升星 / 2107 喂经验 / 2111 开天赋槽 /
# 2113 换天赋 / 2115 解锁天赋 / 2117 天赋升级。主协议 2100 -> 2101 走 acct30.body_for。
ELF_ACTION_RSP = {2105: 2106, 2107: 2108, 2111: 2112,
                  2113: 2114, 2115: 2116, 2117: 2118}

# 仅覆盖登录最早的两条；其余走 DEFAULT_MSG
GAME_OVERRIDES = {
    5: bytes.fromhex("0800" "10914E" "1A12" + b"mock30-local-token".hex()
                     + "2001" "2A05" + b"10001".hex() + "3000"
                     + "7A00" "800100" "880100" "900100" "980100"),
    7: bytes.fromhex("0800" "1200" "2001" "2800" "32026F73"),
    # GetAvatarDataRsp: retcode=0, avatar_list=[Avatar{id=101,star=1,level=1}], is_all=1
    25: bytes.fromhex("0800" "1206" "0865" "1001" "1801" "1801"),
    # GetPlayerCardRsp: retcode=0, avatar_id_list=[101,0,0], medal_id_list=[0,0,0]
    # 依据 OnGetPlayerCardRsp 的 do{ get_Item(n); }while(n<3)：两个列表各需 >=3 项
    581: bytes.fromhex("0800" "1A03" "650000" "2203" "000000" "3200"),  # +msg_data(field6)=empty
    # ---- InitRequest 有效性判据：is_all / is_whole_data 门 ----
    # 各模块 IsPacketValidForInitRequestData 的判据（IDA 实测）：
    #   MissionModule(113)  -> is_all            PlayerModule(11)   -> is_all
    #   StorageModule(27)   -> is_all            AvatarModule(25)   -> is_all(已带)
    #   LevelModule(126)    -> is_whole_data     MPModule            -> retcode==0 && data_type==0
    # 缺这些字段时，BaseModule 的 CD 计时器每 3s 重发该 cmd，永不收敛。
    # ---- 技能 tab 解锁：UnlockUIData[2].unlockByMission=10009（OnDoing=0/OnFinish=1/OnClose=1）
    #      需要 MissionModule 里存在任务 10009 且状态为 3(完成) 或 5(关闭)；之前 113 只回 retcode+is_all，
    #      mission_list 为空 -> GetMissionDataItem(10009)=null -> UnLockByMission false -> 技能 tab 挂锁。
    #      tag：Rsp retcode=1 / mission_list=2(repeated) / is_all=7；Mission mission_id=1 / status=2（枚举 <7）。
    113: bytes.fromhex("0800" "1205" "08994E" "1003" "3801"),
    11:  bytes.fromhex("0800" "E00101"),        # is_all  = field 28（声明序第 28）
    27:  bytes.fromhex("0800" "2801"),          # is_all  = field 5
    126: bytes.fromhex("0800" "1801"),          # is_whole_data = field 3
    # ---- R90z_36：GetStageDataRsp(cmd 42) 只下发 10101，用于打通 IsStigmataUnlock 开关 ----
    #   08 00            retcode=0
    #   12 03            stage_list 长度 3 → 1 个 Stage
    #     08 F5 4E       Stage.id = 10101（varint 0x4EF5）
    #   28 01            is_all = 1（LevelModule 的 InitRequest 有效性判据，缺则每 3s 重发）
    #   注：首包 _isFirstStageDataRsp=1 跳过 ActData 段；本包只有一个关卡，不触发第四条。
    # 追加 Stage 10111（ConstValue.StigmataUnlockStageID）并把 is_done 置 1：
    #   UIUtil.IsStigmataUnlock 需要 TryGetLevelById(10111) 非空且 *(level+120)!=1。
    #   本包没有 LevelMetaData 表可回退，只能靠这里的 stage_list 提供。
    #   Stage：id=tag1(08) / is_done=tag16(80 01)。
    # stage_list 里追加 Stage 10111（ConstValue.StigmataUnlockStageID），is_done=1。
    # 注意长度：Stage{10101} = 3B，Stage{10111,is_done=1} = 3B(id) + 3B(80 01 01) = 6B，合计 9B。
    # （上次写成 1208 少算 1 字节，导致整包解析失败 -> IsPacketValidForInitRequestData 抛 NRE）
    42: bytes.fromhex("0800" "1209" "08F54E" "08FF4E" "800101" "2801"),
    # ---- R90z_37：DressEquipmentRsp(cmd 40) 只有 retcode 字段 ----
    #   DEFAULT_MSG(B83E00) 是"未知字段 999"，客户端把它当无效回包，3s 后重发 DressEquipmentReq；
    #   显式给 retcode=SUCC(0) 才能让穿戴落定。
    40: bytes.fromhex("0800"),
    # ---- 回包缺字段导致的在派发线程内 NRE（IDA 实测入口判据）----
    # TowerChallengeModule.OnGetTowerRaidActivityRsp 0x38F0EE0: retcode!=0 -> 直接 return false
    #   （retcode==0 才进 TowerChallengeData.RefreshData，那里 schedule_id 查不到表就 raise NRE）
    1936: bytes.fromhex("0801"),
    # MechModule.OnGetMechDefenceRsp 0x32974F1: retcode!=0 -> return false
    #   （retcode==0 且 mecha_defense 缺席 -> raise NRE）
    1636: bytes.fromhex("0801"),
    # ---- B4：1956 GetEquipmentForgeDataRsp 必须显式 retcode=0 ----
    # EquipForgeSubModule.OnGetEquipmentForgeDataRsp(0x28474FE) 判据：
    #   a2!=0 && get_retcode(a2)!=0 -> UIUtil.ShowNetworkErrorHintDialog(retcode)
    #   （登录时弹 "proto.GetEquipmentForgeDataRsp+RetcodeFAIL"）。
    # DEFAULT_MSG(B83E00 = 未知字段999) 会让 get_retcode 得到非 0 值 → 必弹窗。
    # retcode==0 之后：schedule_id 取默认 0；has_forge_list/forge_list 是 protobuf-net
    # 的非空空 List，AddRange(空) 安全；遍历空列表立即结束 → 静态确认无 NRE。
    1956: bytes.fromhex("0800"),
    # NewOpenWorldModule.OnGetNewOpenworldRsp 0x215B9CC: retcode!=0 -> 整段跳过
    #   （retcode==0 才会 InitAllOWInfoList，把 map_list 灌进 _initAllOWInfoDict[1054]；
    #     空 map_list 会让 CheckInfoInit 0x215B58E 对空 List 做 get_Item(0) -> AOOR）
    1052: bytes.fromhex("0801"),
    # MPModule.OnMpGetTeamRsp 0x1B7BE06:
    #   retcode==0 且 _pendingTeamRsp(+0x38) 置位时，team_data(+0xC) 为 null -> LABEL_59 raise
    #   => retcode=0 + 空 MPMainInfo/team_data 子消息（field 2，tag 0x12 len 0），
    #      与 PlayerCard 的 msg_data 用空子消息同一手法
    347: bytes.fromhex("08001200"),
    # GetMainDataRsp：顶栏 PlayerStatusWidgetContext.SetupView 需要真实玩家字段
    #   声明序号即 tag：retcode(1) nickname(2) hcoin(5) scoin(6) stamina(7)
    #   stamina_recover_left_time(8) stamina_recover_config_time(9) skill_point(10)
    #   skill_point_limit(13) assistant_avatar_id(19) is_all(28) mcoin(29)
    #   level(3)=1 / exp(4)=0 已加回：SetupView 的 v44=PlayerDataItem[0x1C4]=_metaData
    #   （PlayerLevelMetaData），Slider 取 _metaData.exp(+0xC) + teamExp(0x1C)。
    #   _metaData 由 playerleveldata 查表得来；OnLevelChange 侧需要 cabinleveldata。
    #   两张表均已灌（S2：1.9 借用的 2.4 兼容数据，非 2.9 真值）。
    11: bytes.fromhex(
        "0800" "1801" "2000" "12074361707461696E" "28C0843D" "30C0843D"
        "3864" "4000" "48E802" "500A" "680A" "980165" "E00101" "E801AAD828"
    ),
}


def encode_game(cmd, body=b""):
    return (HEADER.pack(HEAD_MAGIC, 1, 0, 0, 0, 0, 0, 0, cmd, len(body), 0,
                        zlib.crc32(body, CRC32_SEED) & 0xFFFFFFFF)
            + body + struct.pack("!I", TAIL_MAGIC))


def pb_varint_fields(body):
    """极简 protobuf 取字段：本处只需要 varint 字段（cmd 39 三个字段都是 varint）。"""
    out, i = {}, 0
    while i < len(body):
        b = body[i]
        i += 1
        field, wire = b >> 3, b & 7
        if wire == 0:
            v, shift = 0, 0
            while i < len(body):
                x = body[i]
                i += 1
                v |= (x & 0x7F) << shift
                shift += 7
                if not x & 0x80:
                    break
            out[field] = v
        elif wire == 2:
            if i >= len(body):
                break
            n = body[i]
            i += 1 + n
        else:
            break
    return out


def handle_worldmap(c, uid):
    """cmd 1012 GetWorldMapDataReq（body 空）→ 回 1013 GetWorldMapDataRsp。
    入口生效列表来自服务端：world_map_list 里的 world_map_id 决定哪些入口出现。
    这里先全量下发（ID 取自 WorldMap 表：1..13、1001、2001..2006），未知 id 客户端会跳过。"""
    ids = list(range(1, 51)) + list(range(1001, 1051)) + list(range(2001, 2051))
    payload = b""
    for i in ids:
        # 只写 world_map_id（tag 1）；不再把 id 写进时间类 tag，避免被判定"已过期/未开始"
        sub = b"\x08" + acct30.varint(i)
        payload += b"\x12" + acct30.varint(len(sub)) + sub
    body = b"\x08\x00" + payload
    c.sendall(encode_game(1013, body))
    log("GAME worldmap -> 1013 ids=%d body=%d bytes" % (len(ids), len(body)))


# GetEndlessDataRsp(140) 的完整最小体。tag 已由 ProtobufSerializerPartone__Read_266 确证：
#   case 1 retcode / case 2 group_id / case 3 group_level / case 4 begin_time /
#   case 5 end_time / case 21 sin_type
# begin_time <= now 且 end_time > now，否则 GetEndlessActivityStatus()=0
# → SetAllButtonsInteractable(false) → 页面按钮全灰（看起来像"未解锁"）。
def endless_140_body(uid=10001, group_id=3, group_level=None):
    """GetEndlessDataRsp 的最小完整体（tag 均由 Read_266 / Read_1010 确证）。
    retcode=1 / group_id=2 / group_level=3 / begin_time=4 / end_time=5 /
    sin_type=21 / endless_data_list=7（item: uid=1, max_progress=6, group_level=12）。

    group_id 决定页头"初级/高级"（EndlessPlayerGroup 的 playerGroup，3=高级 Lv.70-82）；
    group_level 决定段位（EndlessGroup 的 key）。end_time 固定到 2050-01-01。"""
    cfg = acct30.endless_cfg(uid)          # GM 页可改：主题 / 段位 / 温度
    if group_level is None:
        group_level = cfg["group_level"]
    now = int(time.time())
    body = b"\x08\x00"                               # retcode = 0
    body += b"\x10" + acct30.varint(group_id)         # group_id
    body += b"\x18" + acct30.varint(group_level)      # group_level（EndlessGroup 的 key）
    body += b"\x20" + acct30.varint(now - 5 * 86400)  # begin_time = 5 天前
    body += b"\x28" + acct30.varint(2524579200)       # end_time = 2050-01-01
    # sin_type：主题。1/2/4/99=普通，3=淫欲，5=懒惰，6=傲慢，7=暴食，8=焚心。
    # 实测 3（淫欲）会在登录阶段触发 NullReferenceException（主题数据不全），先回退 1。
    body += b"\xA8\x01" + acct30.varint(cfg["sin_type"])   # sin_type（主题，GM 可改）

    # endless_data_list：自己 + 若干假人（排行榜用得到）
    mine = acct30.endless_progress(uid) if acct30 else 1
    rows = [(uid, mine), (10002, 12), (10003, 9), (10004, 6), (10005, 3), (10006, 2)]
    for u, prog in rows:
        item = b"\x08" + acct30.varint(u)             # EndlessPlayerData.uid
        item += b"\x10" + acct30.varint(prog)         #   progress（tag 2，界面层数就靠它）
        item += b"\x30" + acct30.varint(prog)         #   max_progress（tag 6）
        item += b"\x60" + acct30.varint(group_level)  #   group_level（tag 12）
        body += b"\x3A" + acct30.varint(len(item)) + item
    return body


EXBOSS_SCHEDULE_ID = 10023       # ExBossMonsterSchedule.ID（本包 10023~10030）
EXBOSS_ENTER_TIMES = 0            # 已用次数恒为 0 → 客户端永远显示满次数，等于无限
EXBOSS_RANKS = (103,)            # 只保留最高难度档（ConfigId=103）
# ExBossMonsterSchedule[10023] 的各档 BossIdList —— 必须下发给客户端，
# 否则 SinDemonExModule.BossInfoList 为空，get_CurrentSelectedBoss() 直接越界。
EXBOSS_BOSSES = {
    101: (4101, 9001),
    102: (4106, 8006),
    103: (4111, 7011, 6011),
}
ENABLE_EXBOSS = True   # 迪拉克之海专项开关（508/510/527 均已接，实测 NRE=0）


def handle_exboss_schedule(c, uid):
    """cmd 508 GetExBossScheduleReq -> 509 GetExBossScheduleRsp.
    tag (Read_253): retcode=1 / begin_time=2 / end_time=3 / min_level=4 / image_path=5(str).
    这五个字段必须全部 Specified，否则 OnGetSinDemonExScheduleRsp 直接 return，
    后续 511 处理里 a1[21] 仍为空 -> NRE。"""
    now = int(time.time())
    img = b"SpriteOutput/SinDemonExRankIcons/Interval03"
    body = bytes([8, 0])
    body += bytes([16]) + acct30.varint(now - 5 * 86400)
    body += bytes([24]) + acct30.varint(2524579200)
    body += bytes([32]) + acct30.varint(70)
    body += bytes([42]) + acct30.varint(len(img)) + img
    c.sendall(encode_game(509, body))
    log("GAME exboss schedule 508 -> 509 body=%d bytes" % len(body))


def handle_dungeons_data(c, uid):
    """cmd 1165 GetDungeonsDataReq -> 1166 GetDungeonsDataRsp。
    tag：retcode=1 / is_unlock_entrance=2 / is_unlock=3 / is_need_letter=4 / is_need_unlock=5。
    挑战页的加载态（转圈）就是等这四个布尔：不回则永远转。
    """
    out = bytearray()
    out += acct30.tag_var_force(1, 0)   # retcode
    out += acct30.tag_var(2, 1)         # is_unlock_entrance = true
    out += acct30.tag_var(3, 1)         # is_unlock = true
    out += acct30.tag_var(4, 0)         # is_need_letter = false
    out += acct30.tag_var(5, 0)         # is_need_unlock = false
    c.sendall(encode_game(1166, bytes(out)))
    log("GAME dungeons data 1165 -> 1166 body=%d bytes" % len(out))


def _exboss_rank_body(uid, rank_id):
    """构造 528 GetExBossRankRsp 的 body（527 应答与 510 后主动推送共用）。
    Rsp：retcode=1 / rank_data=2 / rank_id=3 / is_filtered=4 / boss_id=5。
    rank_data 必须给：OnGetSinDemonExRankInfoRsp 会直接解引用它。
    boss_id 必须为 0：页面 OnPacket 放行条件是 retcode==0 且 boss_id==0 且 module[+112]==0。
    """
    rank = bytearray()
    rank += acct30.tag_var(1, rank_id)         # my_rank_type
    rank += acct30.tag_var(2, 1)               # my_rank
    rank += acct30.tag_var(4, 0)               # my_score
    for i, (u, sc) in enumerate(((uid, 0), (10002, 18000), (10003, 12000)), 1):
        row = bytearray()
        row += acct30.tag_var(1, u)            # uid
        row += acct30.tag_var(2, sc)           # score
        row += acct30.tag_var(3, i)            # rank
        row += acct30.tag_str(4, "Captain" if i == 1 else "Player%d" % i)
        rank += acct30.tag_msg(3, bytes(row))
    out = bytearray()
    out += acct30.tag_var_force(1, 0)          # retcode
    out += acct30.tag_msg(2, bytes(rank))      # rank_data
    out += acct30.tag_var(3, rank_id)          # rank_id
    out += acct30.tag_var(4, 0)                # is_filtered = false
    out += acct30.tag_var(5, 0)                # boss_id（必须 0）
    return bytes(out)


def handle_exboss_stage_begin(c, uid):
    """cmd 529 ExBossStageBeginReq -> 530 ExBossStageBeginRsp。
    530 只有 retcode 一个字段（dump.cs 确证），回 0 即成功。
    不回时客户端照样进关，但关卡内 UI（HintArrowManager）会 NRE。
    """
    body = acct30.tag_var_force(1, 0)
    c.sendall(encode_game(530, body))
    log("GAME exboss stage begin 529 -> 530 body=%d bytes" % len(body))


def handle_exboss_rank(c, uid, body):
    """cmd 527 GetExBossRankReq -> 528 GetExBossRankRsp（客户端主动查榜时走这里）。"""
    f = pb_varint_fields(body)
    rank_id = f.get(1, 103)
    out = _exboss_rank_body(uid, rank_id)
    c.sendall(encode_game(528, out))
    log("GAME exboss rank 527 -> 528 rank_id=%s body=%d bytes" % (rank_id, len(out)))


def handle_exboss_info(c, uid):
    """cmd 510 GetExBossInfoReq -> 511 GetExBossInfoRsp（红莲深渊「遭遇 Boss」列表）。
    ExBossInfo 字段（IDA 确证）：enter_times=1 / schedule_id=2 / rank_id=3 /
    **boss_id_list=4** / now_schedule_id=5。
    boss_id_list 必须下发：为空时 SinDemonExModule.get_CurrentSelectedBoss() 会越界
    （记忆战场进入即 ArgumentOutOfRangeException）。
    """
    body = bytearray()
    body += acct30.tag_var_force(1, 0)
    for rank_id in EXBOSS_RANKS:
        info = bytearray()
        info += acct30.tag_var_force(1, EXBOSS_ENTER_TIMES)  # enter_times（必须写，0 也要写）
        info += acct30.tag_var(2, EXBOSS_SCHEDULE_ID)       # schedule_id
        info += acct30.tag_var(3, rank_id)                  # rank_id（101/102/103）
        # ex_boss_list（tag 4，repeated ExBossIdInfo）：只发当前保留档（103）的 Boss，
        # 少了它 get_CurrentSelectedBoss() 会越界；多了别的档的 Boss 会 NRE。
        for boss_id in EXBOSS_BOSSES.get(rank_id, ()):
            ex = acct30.tag_var(1, boss_id)      # ExBossIdInfo.boss_id
            info += acct30.tag_msg(4, ex)
        info += acct30.tag_var(5, EXBOSS_SCHEDULE_ID)       # now_schedule_id
        body += acct30.tag_msg(2, bytes(info))
    c.sendall(encode_game(511, bytes(body)))
    log("GAME exboss 510 -> 511 body=%d bytes" % len(body))
    # 关键：页面 SetupView 的转圈等待 cmd=528（且被 SetIgnoreMaxWaitTimeForReq 设为不限时），
    # 而 SetupView 只发 510。因此 511 之后必须主动推一条 528，否则转圈不关、页面也搭不起来。
    push = _exboss_rank_body(uid, EXBOSS_RANKS[0])
    c.sendall(encode_game(528, push))
    log("GAME exboss rank push 528 rank_id=%s body=%d bytes (after 511)" % (EXBOSS_RANKS[0], len(push)))


def _endless_status(t):
    """EndlessStatus：tag 已按 Read_315 确证
    1 endless_type / 2 begin_time / 3 end_time / 4 close_time / 9 can_join_in"""
    s = b"\x08" + acct30.varint(t)
    s += b"\x10" + acct30.varint(0)              # begin_time
    s += b"\x18" + acct30.varint(2000000000)     # end_time（给大值，避免被判过期）
    s += b"\x20" + acct30.varint(2000000000)     # close_time
    s += b"\x48\x01"                             # can_join_in = true
    return s


def handle_endless_status(c, uid):
    """cmd 1133 GetEndlessStatusReq → 1134 GetEndlessStatusRsp。
    世界地图「无尽深渊」入口的图与可点性依赖 TwoEndless.ActiveModes（含 1=深渊 / 2=开放世界无尽）。"""
    body = b"\x08\x00"                           # retcode = 0
    for t in (1, 2):
        sub = _endless_status(t)
        body += b"\x12" + acct30.varint(len(sub)) + sub
    body += b"\x18" + acct30.varint(1)           # select_endless_type
    c.sendall(encode_game(1134, body))
    log("GAME endless status 1133 -> 1134 body=%d bytes" % len(body))
    # 补推 GetEndlessDataRsp(140)：客户端从不发 139，但 EndlessModule.get_EndlessType
    # 读 this[+44].sin_type；默认构造时 sin_type=0 → EndlessType 表查不到 0 → 抛 NRE。
    # tag 已由 ProtobufSerializerPartone__Read_266 确证：
    # case 1 retcode / case 2 group_id / case 3 group_level / case 4 begin_time /
    # case 5 end_time / case 21 sin_type
    # begin_time 必须 <= now、end_time 必须 > now，否则 GetEndlessActivityStatus
    # 返回 0 → SetAllButtonsInteractable(false) → 页面全部按钮显示为未解锁。
    # 2000000000 = 2033-05-18，够用。
    b140 = endless_140_body()
    c.sendall(encode_game(140, b140))
    log("GAME push 140 GetEndlessDataRsp %d bytes" % len(b140))


def pb_all_fields(body):
    """通用 protobuf 字段扫描：返回 [(field, wire, payload)]，payload 为 varint 数值或 bytes。"""
    out, i = [], 0
    n = len(body)
    while i < n:
        key, shift = 0, 0
        while True:
            x = body[i]; i += 1
            key |= (x & 0x7F) << shift
            if not (x & 0x80):
                break
            shift += 7
        field, wire = key >> 3, key & 7
        if wire == 0:
            v, shift = 0, 0
            while True:
                x = body[i]; i += 1
                v |= (x & 0x7F) << shift
                if not (x & 0x80):
                    break
                shift += 7
            out.append((field, wire, v))
        elif wire == 2:
            ln, shift = 0, 0
            while True:
                x = body[i]; i += 1
                ln |= (x & 0x7F) << shift
                if not (x & 0x80):
                    break
                shift += 7
            out.append((field, wire, body[i:i + ln]))
            i += ln
        elif wire == 5:
            out.append((field, wire, body[i:i + 4])); i += 4
        elif wire == 1:
            out.append((field, wire, body[i:i + 8])); i += 8
        else:
            break
    return out


def handle_medal_op(c, uid, body):
    """cmd 451 MedalOpReq：op=1 / on_id=2 / off_id=3。
    落盘 account["on_medal_id"]，回 452 retcode=0，再推 11 让主界面刷新。
    """
    f = {}
    for k, w, v in pb_all_fields(body):
        if w == 0:
            f[k] = v
    op = f.get(1, 0)
    rc = acct30.medal_op(uid, op, f.get(2, 0), f.get(3, 0)) if acct30 else 1
    c.sendall(encode_game(452, b"\x08" + acct30.varint(rc)))
    log("GAME medal_op op=%s on=%s off=%s -> retcode=%s" % (op, f.get(2, 0), f.get(3, 0), rc))
    if rc == 0 and acct30 is not None:
        b11 = acct30.body_for(11, uid)
        if b11:
            c.sendall(encode_game(11, b11))
            log("GAME push 11 GetMainDataRsp %d bytes after medal_op" % (len(b11) + 44))


def handle_grandkey_activate(c, uid, body):
    """cmd 759 GrandKeyActivateSkillReq：key_list 为 GrandKeySkill{key_id=1, skill_id=2}。
    落盘后回 760 retcode=0；同律圣弦（7244）固定 999，不扣减。
    """
    pairs = []
    for f, w, v in pb_all_fields(body):
        if f == 1 and w == 2:
            kv = {k: val for k, ww, val in pb_all_fields(v) if ww == 0}
            pairs.append((kv.get(1, 0), kv.get(2, 0)))
    rc = acct30.activate_grandkey_skills(uid, pairs) if acct30 else 1
    c.sendall(encode_game(760, b"\x08" + acct30.varint(rc)))
    log("GAME grandkey activate %s -> retcode=%s" % (pairs, rc))


def handle_elf_action(c, uid, cmd, body):
    """人偶养成请求（2105 升星 / 2107 喂经验 / 2111 开槽 / 2113 换天赋 / 2115 解锁天赋 / 2117 天赋升级）：
    服务端状态本来就写满（7★/Lv.80/天赋 5 级），这里只回 retcode=0 并回显 id，
    再推一份 2101 快照，避免界面转圈。
    回显 tag：ElfStarUpRsp.elf_id=2 / ElfUnlockTalentRsp.elf_talent_id=2 /
              ElfTalentLevelUpRsp.elf_talent_id=2（AddElfExpByMaterialRsp 只有 old_level/old_exp，不回显）。
    """
    rid = ELF_ACTION_RSP[cmd]
    f = pb_varint_fields(body)
    rc = 0
    if cmd == 2113 and acct30 is not None:
        tids = [v for k, w, v in pb_all_fields(body) if k == 2 and w == 0]
        if f.get(1) and tids:
            rc = acct30.elf_equip(uid, f.get(1), tids)
    out = b"\x08" + acct30.varint(rc)
    if cmd in (2105, 2115, 2117):
        out += b"\x10" + acct30.varint(f.get(1, 0))
    pkt = encode_game(rid, out)
    c.sendall(pkt)
    log("GAME elf cmd=%d -> %d retcode=%s %d bytes body=%s"
        % (cmd, rid, rc, len(pkt), body[:32].hex()))
    if acct30 is not None:
        b = acct30.body_for(2101, uid)
        if b:
            c.sendall(encode_game(2101, b))
            log("GAME push 2101 GetElfDataRsp %d bytes after elf cmd=%d" % (len(b) + 44, cmd))


def handle_buy_goods(c, uid, body):
    """cmd 203 BuyGoodsReq：shop_id=1 / goods_id=2 / coupon_* = 3..5。
    回 204（retcode/shop_id/goods_id/goods_buy_times/item_id/level/num），再推 202 刷新商店。
    """
    f = pb_varint_fields(body)
    shop_id, goods_id = f.get(1, 0), f.get(2, 0)
    if acct30 is None:
        rc, item_id, num, times = 1, 0, 0, 0
    else:
        rc, item_id, num, times = acct30.buy_goods(uid, shop_id, goods_id)
    out = b"\x08" + acct30.varint(rc)
    out += b"\x10" + acct30.varint(shop_id)
    out += b"\x18" + acct30.varint(goods_id)
    out += b"\x20" + acct30.varint(times)
    if rc == 0 and item_id:
        out += b"\x28" + acct30.varint(item_id)   # item_id
        out += b"\x38" + acct30.varint(num)       # num
    c.sendall(encode_game(204, out))
    log("GAME buy_goods shop=%s goods=%s -> retcode=%s item=%s x%s times=%s"
        % (shop_id, goods_id, rc, item_id, num, times))
    if rc == 0 and acct30 is not None:
        b = acct30.body_for(202, uid)
        if b:
            c.sendall(encode_game(202, b))
            log("GAME push 202 GetShopListRsp %d bytes after buy" % (len(b) + 44))


def handle_gacha(c, uid, body):
    """cmd 58 GachaReq：type=1 / num=2 / is_use_hcoin=3 / gacha_random=4 / group_id=6 / gacha_id=7。
    回 59 GachaRsp（retcode=0 / item_list / gacha_random / display），结果由 acct30.gacha_pull 自造。
    """
    f = pb_varint_fields(body)
    num = f.get(2, 1) or 1
    rc, items = acct30.gacha_pull(uid, num) if acct30 is not None else (1, [])
    out = bytearray(b"\x08" + acct30.varint(rc))
    for iid, lvl, n in items:
        it = b"\x08" + acct30.varint(iid) + b"\x10" + acct30.varint(lvl) + b"\x18" + acct30.varint(n)
        out += b"\x12" + acct30.varint(len(it)) + it        # item_list(tag2)
    out += b"\x20" + acct30.varint(int(time.time()) & 0x7FFFFFFF)   # gacha_random(tag4)
    if acct30 is not None:
        disp = acct30.body_for(63, uid)
        if disp:
            out += b"\x2a" + acct30.varint(len(disp)) + disp  # display(tag5)
    pkt = encode_game(59, bytes(out))
    c.sendall(pkt)
    log("GAME gacha type=%s num=%s -> retcode=%s items=%s %d bytes"
        % (f.get(1, 0), num, rc, [i[0] for i in items], len(pkt)))


def handle_dress(c, uid, body):
    """cmd 39 DressEquipmentReq：改槽 -> 回 40 -> 推 avatar/equipment 快照。"""
    f = pb_varint_fields(body)
    avatar_id, slot, unique_id = f.get(1, 0), f.get(2, 0), f.get(3, 0)
    retcode, changed = acct30.dress(uid, avatar_id, slot, unique_id) if acct30 else (1, None)
    payload = acct30.varint(retcode) if acct30 else b"\x01"
    pkt = encode_game(40, b"\x08" + payload)
    c.sendall(pkt)
    log("GAME dress avatar=%s slot=%s uid=%s -> retcode=%s %d bytes"
        % (avatar_id, slot, unique_id, retcode, len(pkt)))
    if retcode == 0 and acct30 is not None:
        for cmd, b in acct30.dress_notifications(uid):
            p = encode_game(cmd, b)
            c.sendall(p)
            log("GAME push %d(%s) %d bytes after dress"
                % (cmd, GAME_RSP_NAME.get(cmd, "?"), len(p)))


def handle_set_dress(c, uid, body):
    """cmd 248 SetDressReq：(1 avatar_id, 2 dress_id) -> 249 retcode（语义照 1.9）。"""
    f = pb_varint_fields(body)
    avatar_id, dress_id = f.get(1, 0), f.get(2, 0)
    rc = acct30.set_dress(uid, avatar_id, dress_id) if acct30 else 1
    payload = acct30.varint(rc) if acct30 else b"\x01"
    pkt = encode_game(249, b"\x08" + payload)
    c.sendall(pkt)
    log("GAME set_dress avatar=%s dress=%s uid=%s -> retcode=%s %d bytes"
        % (avatar_id, dress_id, uid, rc, len(pkt)))


def game_reply_for(cmd, uid=0):
    if cmd in GAME_NOTIFY:
        return None
    rid = GAME_REQ2RSP.get(cmd)
    if rid is None:
        return None
    if rid in NO_REPLY_RSP:
        return None
    if acct30 is not None:
        body = acct30.body_for(rid, uid)
        if body is not None:
            return rid, encode_game(rid, body)
    body = GAME_OVERRIDES.get(rid, DEFAULT_MSG)
    return rid, encode_game(rid, body)


def handle_game(c, peer):
    """累积缓冲解析 NetPacketV1: 40B 头 + body + 4B 尾。"""
    buf = bytearray()
    c.settimeout(180)
    log("GAME connected <- %s" % (peer[0],))
    try:
        while True:
            d = c.recv(65536)
            if not d:
                break
            buf.extend(d)
            while len(buf) >= HEADER_SIZE:
                (magic, ver, cv, ts, uid, ip, sess, gw, cmd, blen,
                 st, sign) = HEADER.unpack_from(buf)
                if magic != HEAD_MAGIC:
                    log("GAME bad magic %08x, drop %d" % (magic, len(buf)))
                    buf.clear()
                    break
                total = HEADER_SIZE + blen + 4
                if len(buf) < total:
                    break
                body = bytes(buf[HEADER_SIZE:HEADER_SIZE + blen])
                tail = struct.unpack_from("!I", buf, HEADER_SIZE + blen)[0]
                log("GAME cmd=%d(%s) len=%d sign=%08x tail=%08x body=%s"
                    % (cmd, GAME_RSP_NAME.get(cmd, "?"), blen, sign, tail,
                       body[:64].hex()))
                del buf[:total]
                if cmd == 39:
                    handle_dress(c, uid, body)
                elif cmd == 759:
                    handle_grandkey_activate(c, uid, body)
                elif cmd == 451:
                    handle_medal_op(c, uid, body)
                elif cmd == 141:
                    c.sendall(encode_game(142, acct30.endless_begin_body(uid)))
                    log("GAME endless stage begin 141 -> 142")
                elif cmd == 143:
                    c.sendall(encode_game(144, acct30.endless_end_body(uid, True)))
                    log("GAME endless stage end 143 -> 144, progress=%s" % acct30.endless_progress(uid))
                    continue
                elif cmd in ELF_ACTION_RSP:
                    handle_elf_action(c, uid, cmd, body)
                    continue
                if cmd == 248:
                    handle_set_dress(c, uid, body)
                    continue
                if cmd == 203:             # BuyGoodsReq -> 204
                    handle_buy_goods(c, uid, body)
                    continue
                if cmd == 58:              # GachaReq -> 59
                    handle_gacha(c, uid, body)
                    continue
                if cmd == 1012:
                    handle_worldmap(c, uid)
                    continue
                if cmd == 139:             # GetEndlessDataReq（进页面/校验时主动发）
                    # 必须回完整 140：OnGetEndlessDataRsp 会 ClearData 后 +44 = 新 rsp，
                    # 回空体等于把启动期的正确数据覆盖成 group_level=0 → SetupView 抛 NRE。
                    b140 = endless_140_body()
                    c.sendall(encode_game(140, b140))
                    log("GAME endless 139 -> 140 full body=%d bytes" % len(b140))
                    continue
                # 迪拉克之海（ExBoss 系列）：509/511 会让 OnGetSinDemonExBossInfoRsp
                # 在登录时就抛 NRE（a1[21] BossInfoList 为空），暂时关闭，等专项处理。
                if ENABLE_EXBOSS and cmd == 508:      # GetExBossScheduleReq -> 509
                    handle_exboss_schedule(c, uid)
                    continue
                if cmd == 1165:                       # GetDungeonsDataReq -> 1166
                    handle_dungeons_data(c, uid)
                    continue
                if ENABLE_EXBOSS and cmd == 529:      # ExBossStageBeginReq -> 530
                    handle_exboss_stage_begin(c, uid)
                    continue
                if ENABLE_EXBOSS and cmd == 527:      # GetExBossRankReq -> 528
                    handle_exboss_rank(c, uid, body)
                    continue
                if ENABLE_EXBOSS and cmd == 510:      # GetExBossInfoReq -> 511
                    handle_exboss_info(c, uid)
                    continue
                if cmd == 1133:            # GetEndlessStatusReq -> 1134
                    handle_endless_status(c, uid)
                    continue
                if cmd == 1147:            # GetOpenworldEndlessTopGroupReq -> 1148
                    c.sendall(encode_game(1148, b"\x08\x00"))
                    log("GAME topgroup 1147 -> 1148 retcode=0")
                    continue
                rep = game_reply_for(cmd, uid)
                if rep:
                    rid, pkt = rep
                    c.sendall(pkt)
                    log("GAME reply %d -> %d(%s) %d bytes"
                        % (cmd, rid, GAME_RSP_NAME.get(rid, "?"), len(pkt)))
    except Exception as e:
        log("GAME end %s: %s" % (peer[0], e))
    finally:
        try:
            c.close()
        except Exception:
            pass


def serve_game(port):
    s = socket.socket()
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind(("0.0.0.0", port))
    s.listen(8)
    log("GAME  listening :%d (buffered, log only)" % port)
    while True:
        c, a = s.accept()
        threading.Thread(target=handle_game, args=(c, a), daemon=True).start()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-game", action="store_true")
    ap.add_argument("--proxy-port", type=int, default=8899)
    a = ap.parse_args()
    plan = [("http", HTTP_PORT, False)]
    if not NO_TLS:
        plan.append(("https", HTTPS_PORT, True))
    if not NO_PROXY:
        plan.append(("proxy", a.proxy_port, False))
    for fn, port, tls in plan:
        threading.Thread(target=serve_http if fn != "proxy" else serve_proxy,
                         args=(port, tls) if fn != "proxy" else (port,), daemon=True).start()
    if not a.no_game:
        threading.Thread(target=serve_game, args=(GAME_PORT,), daemon=True).start()
    log("ready")
    while True:
        time.sleep(3600)


main()