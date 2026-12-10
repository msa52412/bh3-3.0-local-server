# -*- coding: utf-8 -*-
"""gm30.py — 崩坏3 2.9 本地 GM 网页平台（只读账号 + 改舰桥角色 + 改账号资源）

  python gm30.py [--port 8900]

设计要点：
- 账号真值 = server29/users/<uid>.json（acct30 用 mtime 缓存，改完下一条请求自动重载，
  客户端**重新登录**后生效）。
- 舰桥角色（主界面出场角色）**不在服务端**：存在客户端 PlayerPrefs 的 USD_<uid>
  (UserSaveData) 的 `_lastGalAvatarId`。所以这里通过 adb 改设备存档，改完 force-stop，
  用户重开游戏即可。这是唯一能"立即改对"的路径（已验证 113→101 成功）。
- 不改 all_items / DV / 表，纯账号与设备存档操作。
"""
import argparse
import json
import re
import shutil
import subprocess
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

BH = Path(r"D:\BH3\2.9\BH2029")
USERS = BH / "server29" / "users"
ADB = r"C:\Program Files\MuMuPlayer\nx_main\adb.exe"
SERIAL = "127.0.0.1:7555"
PKG = "com.miHoYo.bh3rdJP"
PREFS = "/data/data/%s/shared_prefs/%s.v2.playerprefs.xml" % (PKG, PKG)
BAK = BH / "work" / "gm_bak"


def adb(args, timeout=60):
    return subprocess.run([ADB, "-s", SERIAL] + args, capture_output=True,
                          encoding="utf-8", errors="replace", timeout=timeout)


def adb_sh(cmd, timeout=60, su=True):
    return adb(["shell", ("su -c '%s'" % cmd) if su else cmd], timeout=timeout)


def load_acc(uid):
    p = USERS / ("%d.json" % uid)
    return json.loads(p.read_text(encoding="utf-8")), p


def save_acc(uid, acc):
    p = USERS / ("%d.json" % uid)
    BAK.mkdir(parents=True, exist_ok=True)
    if p.exists():
        shutil.copyfile(p, BAK / ("10001.preGM_%s.json" % time.strftime("%Y%m%d-%H%M%S")))
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(acc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(p)


def devices():
    r = adb(["devices"])
    return [ln.split("\t")[0] for ln in r.stdout.splitlines()[1:] if "\tdevice" in ln]


def get_gal_avatar(uid):
    """读设备 PlayerPrefs 里的 _lastGalAvatarId"""
    r = adb(["exec-out", "su", "-c", "cat " + PREFS])
    s = r.stdout
    if "%22" not in s:
        return None, "读取存档失败（adb/su 不可用？）"
    m = re.search(r"%22_lastGalAvatarId%22%3A(\d+)", s)
    return (int(m.group(1)) if m else None), None


def set_gal_avatar(uid, avatar_id):
    """改设备存档里的 _lastGalAvatarId（先 force-stop 防止内存覆盖）"""
    if not devices():
        return False, "设备未连接（%s）" % SERIAL
    adb(["shell", "am force-stop %s" % PKG])
    time.sleep(1.5)
    r = adb(["exec-out", "su", "-c", "cat " + PREFS])
    s = r.stdout
    if "%22" not in s:
        return False, "读取存档失败"
    new, n = re.subn(r"(%22_lastGalAvatarId%22%3A)\d+", r"\g<1>%d" % avatar_id, s)
    if n != 1:
        return False, "存档里 _lastGalAvatarId 命中 %d 处，放弃" % n
    BAK.mkdir(parents=True, exist_ok=True)
    local = BAK / ("prefs_preGM_%s.xml" % time.strftime("%Y%m%d-%H%M%S"))
    local.write_text(s, encoding="utf-8")
    tmpf = BAK / "prefs_new.xml"
    tmpf.write_text(new, encoding="utf-8", newline="")
    adb(["push", str(tmpf), "/sdcard/prefs_gm.xml"])
    adb_sh("cp /sdcard/prefs_gm.xml %s && chown u0_a69:u0_a69 %s && chmod 660 %s" % (PREFS, PREFS, PREFS))
    chk, _ = get_gal_avatar(uid)
    if chk != avatar_id:
        return False, "写回校验失败（读到 %s）" % chk
    return True, "已改为 %d，重开游戏生效（游戏已停止）" % avatar_id


def state(uid):
    acc, p = load_acc(uid)
    gal, err = get_gal_avatar(uid)
    avs = [{"id": a.get("avatar_id"), "star": a.get("star"), "level": a.get("level")}
           for a in acc.get("avatar_list") or []]
    return {
        "uid": uid, "path": str(p),
        "nickname": (acc.get("main") or {}).get("nickname"),
        "level": (acc.get("main") or {}).get("level"),
        "hcoin": (acc.get("main") or {}).get("hcoin"),
        "scoin": (acc.get("main") or {}).get("scoin"),
        "mcoin": (acc.get("main") or {}).get("mcoin"),
        "stamina": (acc.get("main") or {}).get("stamina"),
        "assistant": (acc.get("main") or {}).get("assistant_avatar_id"),
        "galAvatar": gal, "galErr": err,
        "devices": devices(),
        "avatars": avs,
        "counts": {"avatar": len(acc.get("avatar_list") or []),
                   "weapon": len(acc.get("weapon_list") or []),
                   "stigmata": len(acc.get("stigmata_list") or [])},
    }


PAGE = r"""<!doctype html><html lang="zh"><head><meta charset="utf-8">
<title>BH3 2.9 · GM</title><style>
*{box-sizing:border-box}body{margin:0;background:#14161a;color:#e6e8eb;font:14px/1.6 -apple-system,"Segoe UI",Roboto,"Microsoft YaHei",sans-serif}
.wrap{max-width:960px;margin:0 auto;padding:24px}h1{font-size:18px;margin:0 0 4px}
.sub{color:#8b939e;font-size:12px;margin-bottom:18px}
.card{background:#1b1e24;border:1px solid #2a2f38;border-radius:10px;padding:16px;margin-bottom:14px}
.card h2{font-size:13px;margin:0 0 12px;color:#9aa4b2;font-weight:600;letter-spacing:.5px}
.row{display:flex;gap:10px;flex-wrap:wrap;align-items:center}
label{font-size:12px;color:#8b939e;display:block;margin-bottom:4px}
input,select{background:#0f1115;border:1px solid #2f3540;color:#e6e8eb;border-radius:8px;padding:8px 10px;font-size:14px;min-width:140px}
button{background:#3b82f6;border:0;color:#fff;border-radius:8px;padding:9px 16px;font-size:14px;cursor:pointer}
button:hover{background:#2f6fd0}button.ghost{background:#2a2f38}button.ghost:hover{background:#343a45}
.kv{display:grid;grid-template-columns:110px 1fr;gap:4px 12px;font-size:13px}
.kv b{color:#8b939e;font-weight:400}
.ok{color:#4ade80}.err{color:#f87171}.warn{color:#fbbf24}
#log{font:12px/1.5 Consolas,monospace;color:#9aa4b2;white-space:pre-wrap;margin-top:10px;max-height:120px;overflow:auto}
.chip{display:inline-block;padding:2px 8px;border-radius:999px;background:#232833;color:#9aa4b2;font-size:12px;margin:2px 4px 2px 0}
</style></head><body><div class="wrap">
<h1>崩坏3 2.9 · 本地 GM</h1>
<div class="sub" id="sub">加载中…</div>

<div class="card"><h2>账号概览</h2><div class="kv" id="acc"></div></div>

<div class="card"><h2>舰桥角色（主界面出场）</h2>
<div class="row">
  <div><label>目标角色</label><select id="gal"></select></div>
  <button onclick="setGal()">改舰桥角色</button>
  <span class="sub" style="margin:0">改的是设备 PlayerPrefs 的 _lastGalAvatarId，会先 force-stop 游戏</span>
</div></div>

<div class="card"><h2>账号数值</h2>
<div class="row">
  <div><label>昵称</label><input id="nickname"></div>
  <div><label>等级</label><input id="level" type="number"></div>
  <div><label>水晶</label><input id="hcoin" type="number"></div>
  <div><label>金币</label><input id="scoin" type="number"></div>
</div>
<div class="row" style="margin-top:10px">
  <div><label>体力</label><input id="stamina" type="number"></div>
  <div><label>助理女武神</label><select id="assistant"></select></div>
  <button onclick="saveMain()">保存（重登生效）</button>
</div></div>

<div class="card"><h2>发道具</h2>
<div class="row">
  <div><label>类型</label><select id="ptype">
    <option value="weapon">武器</option><option value="stigmata">圣痕</option></select></div>
  <div><label>ID</label><input id="pid" type="number" placeholder="如 20003"></div>
  <div><label>等级</label><input id="plevel" type="number" value="15"></div>
  <button onclick="giveItem()">发放</button>
</div>
<div class="sub" style="margin-top:8px">材料类道具需要 cmd27 协议字段（当前 mock 未实现），先支持武器/圣痕（账号 json 有完整回包）。</div></div>

<div id="log"></div>
</div><script>
const $=id=>document.getElementById(id);
const log=s=>{const d=new Date().toLocaleTimeString();$('log').textContent=`[${d}] ${s}\n`+$('log').textContent};
let S=null;
async function api(p,b){const r=await fetch(p,{method:b?'POST':'GET',headers:{'Content-Type':'application/json'},body:b?JSON.stringify(b):null});return r.json()}
async function refresh(){
  S=await api('/api/state');
  $('sub').innerHTML=`uid <b>${S.uid}</b> · 账号 <span class="chip">${S.counts.avatar} 角色</span><span class="chip">${S.counts.weapon} 武器</span><span class="chip">${S.counts.stigmata} 圣痕</span> · 设备 <span class="${S.devices.length?'ok':'err'}">${S.devices.join(',')||'未连接'}</span>`;
  $('acc').innerHTML=`<b>昵称</b><span>${S.nickname??''}</span><b>等级</b><span>${S.level??''}</span>
  <b>水晶/金币</b><span>${S.hcoin??0} / ${S.scoin??0}</span><b>当前舰桥</b><span class="${S.galAvatar?'ok':'err'}">${S.galAvatar??S.galErr??'未知'}</span>
  <b>助理女武神</b><span>${S.assistant??''}</span><b>账号文件</b><span class="sub">${S.path}</span>`;
  const opts=S.avatars.map(a=>`<option value="${a.id}">${a.id} (star ${a.star}, lv ${a.level})</option>`).join('');
  $('gal').innerHTML=opts;$('assistant').innerHTML=opts;
  $('gal').value=S.galAvatar??'';$('assistant').value=S.assistant??'';
  $('nickname').value=S.nickname??'';$('level').value=S.level??'';$('hcoin').value=S.hcoin??'';$('scoin').value=S.scoin??'';$('stamina').value=S.stamina??'';
}
async function setGal(){
  const id=+$('gal').value;if(!id)return;
  if(!confirm(`把舰桥角色改成 ${id}？会强制停止游戏。`))return;
  log(`改舰桥角色 → ${id} …`);
  const r=await api('/api/gal',{avatar_id:id});
  log(r.ok?`✔ ${r.msg}`:`✘ ${r.msg}`);
  if(r.ok){S.galAvatar=id;$('acc').querySelectorAll('span')[5].textContent=id}
}
async function saveMain(){
  const b={nickname:$('nickname').value,level:+$('level').value,hcoin:+$('hcoin').value,scoin:+$('scoin').value,stamina:+$('stamina').value,assistant_avatar_id:+$('assistant').value};
  const r=await api('/api/main',b);log(r.ok?`✔ ${r.msg}`:`✘ ${r.msg}`);if(r.ok)refresh();
}
async function giveItem(){
  const b={type:$('ptype').value,id:+$('pid').value,level:+$('plevel').value};
  if(!b.id)return log('✘ 需要 ID');
  const r=await api('/api/give',b);log(r.ok?`✔ ${r.msg}`:`✘ ${r.msg}`);
}
refresh().catch(e=>log('✘ '+e));
</script></body></html>"""


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        b = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        if u.path == "/":
            return self._send(200, PAGE, "text/html; charset=utf-8")
        if u.path == "/api/state":
            return self._send(200, json.dumps(state(UID), ensure_ascii=False))
        self._send(404, json.dumps({"ok": False, "msg": "not found"}))

    def do_POST(self):
        u = urllib.parse.urlparse(self.path)
        n = int(self.headers.get("Content-Length") or 0)
        try:
            body = json.loads(self.rfile.read(n) or b"{}")
        except Exception:
            body = {}
        try:
            if u.path == "/api/gal":
                ok, msg = set_gal_avatar(UID, int(body.get("avatar_id") or 0))
                return self._send(200, json.dumps({"ok": ok, "msg": msg}, ensure_ascii=False))
            if u.path == "/api/main":
                acc, _ = load_acc(UID)
                m = acc.setdefault("main", {})
                for k in ("nickname", "level", "hcoin", "scoin", "stamina", "assistant_avatar_id"):
                    if k in body and body[k] not in ("", None):
                        m[k] = body[k]
                save_acc(UID, acc)
                return self._send(200, json.dumps({"ok": True, "msg": "账号已保存，重登生效"}, ensure_ascii=False))
            if u.path == "/api/give":
                acc, _ = load_acc(UID)
                t, iid, lv = body.get("type"), int(body.get("id") or 0), int(body.get("level") or 15)
                lst = acc.get("weapon_list" if t == "weapon" else "stigmata_list") or []
                if not iid:
                    return self._send(200, json.dumps({"ok": False, "msg": "缺 ID"}, ensure_ascii=False))
                uid_new = max([x.get("unique_id", 0) for x in lst] + [0]) + 1
                lst.append({"unique_id": uid_new, "id": iid, "level": lv, "exp": 0})
                acc["weapon_list" if t == "weapon" else "stigmata_list"] = lst
                save_acc(UID, acc)
                return self._send(200, json.dumps(
                    {"ok": True, "msg": "已发放 %s id=%d unique=%d，重登生效" % (t, iid, uid_new)},
                    ensure_ascii=False))
            self._send(404, json.dumps({"ok": False, "msg": "not found"}))
        except Exception as e:
            self._send(200, json.dumps({"ok": False, "msg": "服务端异常: %s" % e}, ensure_ascii=False))


UID = 10001

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8900)
    ap.add_argument("--uid", type=int, default=10001)
    a = ap.parse_args()
    UID = a.uid
    BAK.mkdir(parents=True, exist_ok=True)
    print("GM → http://127.0.0.1:%d/  (uid=%d)" % (a.port, UID), flush=True)
    ThreadingHTTPServer(("127.0.0.1", a.port), H).serve_forever()
