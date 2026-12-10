# -*- coding: utf-8 -*-
"""gm30web.py — 内嵌 GM 网页（PC 浏览器 / 安卓 app 内 WebView 通用）

挂载在 mock30 的 HTTP 端口（80）上：
    GET  /gm                  页面
    GET  /gm/api/state        当前状态（账号 + 深渊配置）
    POST /gm/api/endless/reset      清空进度
    POST /gm/api/endless/config     切换配置（sin_type / group_level）
    POST /gm/api/client/restart     通过 adb 重启客户端
    GET  /gm/api/dirac        迪拉克占位（未接入）

设计约束：
- 不发外链 CDN，单文件内联 CSS/JS，窄屏自适应（PC 与手机同一套）。
- 不改 excel / 不动资源，只读改 users/<uid>.json。
- 账号改动需客户端重新登录才生效，页面提供"重启客户端"按钮。
"""
import json
import subprocess
import urllib.parse
from pathlib import Path

UID_DEFAULT = 10001
ADB = r"D:\nor\MuMuPlayer\nx_main\adb.exe"
PKG = "com.miHoYo.enterprise.NGHSoD"
ACT = "com.miHoYo.overridenativeactivity.OverrideNativeActivity"

# 主题：EndlessType 的键 → 名称 / lua
THEMES = [
    (1, "普通", "LevelInfinite.lua", True),
    (3, "淫欲", "LevelInfinite_Lust.lua", True),
    (5, "懒惰", "LevelInfinite_Sloth.lua", False),   # 包里只有 _Sloth_Old
    (6, "傲慢", "LevelInfinite_Pride.lua", True),
    (7, "暴食", "LevelInfinite_Gluttony.lua", True),
    (8, "焚心", "LevelInfinite_Flame.lua", True),
]

# 段位预设：EndlessGroup 里 playerGroup 1/2/3 的首组
GROUPS = [
    (11, "初级 · 段位1", 1, 15),
    (21, "中级 · 段位2", 2, 20),
    (31, "高级 · 段位3", 3, 25),
    (34, "高级 · 段位6（当前）", 6, 25),
]


def _acct():
    import acct30
    return acct30


def _uid(q):
    try:
        return int(q.get("uid", [UID_DEFAULT])[0])
    except Exception:
        return UID_DEFAULT


def _state(uid):
    a = _acct()
    acc = a.load(uid)
    cfg = acc.get("endless_config") or {}
    return {
        "uid": uid,
        "endless": {
            "progress": int(acc.get("endless_progress") or 0),
            "sin_type": int(cfg.get("sin_type", 1)),
            "group_level": int(cfg.get("group_level", 34)),
        },
        "themes": [{"id": t[0], "name": t[1], "lua": t[2], "usable": t[3]} for t in THEMES],
        "groups": [{"level": g[0], "name": g[1], "player_group": g[2], "max": g[3]} for g in GROUPS],
    }


def api_state(uid):
    return _state(uid)


def api_endless_reset(uid, payload):
    a = _acct()
    acc = a.load(uid)
    acc["endless_progress"] = 0
    a.save(uid, acc)
    return {"ok": True, "progress": 0, "need_relogin": True}


def api_endless_config(uid, payload):
    a = _acct()
    sin_type = int(payload.get("sin_type", 1))
    group_level = int(payload.get("group_level", 34))
    acc = a.load(uid)
    # 温度（hard_level）不放进来：客户端按队伍等级查 DynamicHardLvData，服务端改不了
    acc["endless_config"] = {"sin_type": sin_type, "group_level": group_level}
    a.save(uid, acc)
    return {"ok": True, "sin_type": sin_type, "group_level": group_level, "need_relogin": True}


def api_restart(uid, payload):
    """adb 重启客户端。序列号自动探测（模拟器重启后 127.0.0.1:7555 会变成 emulator-5554）。"""
    try:
        out = subprocess.run([ADB, "devices"], capture_output=True, timeout=8).stdout.decode("utf-8", "replace")
        serials = [ln.split("\t")[0] for ln in out.splitlines()[1:] if "\tdevice" in ln]
        if not serials:
            return {"ok": False, "err": "adb 无在线设备"}
        # 优先用 emulator-XXXX（模拟器重启后序列号会变，7555 那条可能失效）
        serial = next((x for x in serials if x.startswith("emulator-")), serials[0])
        for p in (80, 443, 8899, 21019):
            subprocess.run([ADB, "-s", serial, "reverse", "tcp:%d" % p, "tcp:%d" % p],
                           capture_output=True, timeout=8)
        subprocess.run([ADB, "-s", serial, "shell", "am", "force-stop", PKG],
                       capture_output=True, timeout=8)
        subprocess.run([ADB, "-s", serial, "shell", "am", "start", "-n", "%s/%s" % (PKG, ACT)],
                       capture_output=True, timeout=8)
        return {"ok": True, "serial": serial}
    except Exception as e:
        return {"ok": False, "err": repr(e)}


def api_dirac(uid, payload=None):
    return {"enabled": False, "note": "迪拉克之海（OWEndless）未接入，位置预留"}


API = {
    "/gm/api/state": ("GET", api_state),
    "/gm/api/endless/reset": ("POST", api_endless_reset),
    "/gm/api/endless/config": ("POST", api_endless_config),
    "/gm/api/client/restart": ("POST", api_restart),
    "/gm/api/dirac": ("GET", api_dirac),
}


def handle(path, method, body, query):
    """返回 (content_type, bytes) 或 None（未匹配）。"""
    parsed = urllib.parse.urlsplit(path)
    route = parsed.path.rstrip("/") or "/"
    q = query or {}
    uid = _uid(q)

    if route == "/gm":
        return "text/html; charset=utf-8", HTML.encode("utf-8")

    if route in API:
        want, fn = API[route]
        if method != want and not (method == "HEAD"):
            return "application/json; charset=utf-8", json.dumps(
                {"ok": False, "err": "method not allowed"}, ensure_ascii=False).encode("utf-8")
        payload = {}
        if body:
            try:
                payload = json.loads(body.decode("utf-8"))
            except Exception:
                payload = {}
        try:
            if want == "GET":
                data = fn(uid)
            else:
                data = fn(uid, payload)
        except Exception as e:
            data = {"ok": False, "err": repr(e)}
        return "application/json; charset=utf-8", json.dumps(data, ensure_ascii=False).encode("utf-8")
    return None


HTML = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1,user-scalable=no">
<title>BH3 GM</title>
<style>
:root{--bg:#0f1216;--card:#171c22;--line:#252c35;--fg:#e6edf3;--dim:#8b98a5;
--ok:#3fb950;--warn:#d29922;--err:#f85149;--pri:#2f81f7;--acc:#a371f7}
*{box-sizing:border-box;-webkit-tap-highlight-color:transparent}
body{margin:0;background:var(--bg);color:var(--fg);
font:14px/1.5 -apple-system,"PingFang SC","Microsoft YaHei",system-ui,sans-serif;
padding:16px;max-width:760px;margin:0 auto}
h1{font-size:18px;margin:4px 0 16px;display:flex;align-items:center;gap:8px}
h1 small{font-weight:400;color:var(--dim);font-size:12px}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:14px;margin-bottom:12px}
.card h2{font-size:14px;margin:0 0 10px;display:flex;justify-content:space-between;align-items:center}
.badge{font-size:11px;padding:2px 8px;border-radius:99px;background:#1f6feb22;color:#79c0ff;border:1px solid #1f6feb55}
.badge.off{background:#8b98a51a;color:var(--dim);border-color:var(--line)}
.row{display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin:8px 0}
.row label{color:var(--dim);min-width:72px}
select,input{background:#0d1117;color:var(--fg);border:1px solid var(--line);
border-radius:8px;padding:8px 10px;font-size:14px;min-width:0;flex:1}
button{background:var(--pri);color:#fff;border:0;border-radius:8px;padding:9px 14px;
font-size:14px;cursor:pointer;transition:.15s}
button:hover{filter:brightness(1.1)}
button:active{transform:scale(.98)}
button.ghost{background:#21262d;color:var(--fg);border:1px solid var(--line)}
button.danger{background:var(--err)}
button:disabled{opacity:.45;cursor:not-allowed}
.kv{display:grid;grid-template-columns:repeat(auto-fit,minmax(120px,1fr));gap:8px}
.kv div{background:#0d1117;border:1px solid var(--line);border-radius:8px;padding:8px 10px}
.kv b{display:block;font-size:18px}
.kv span{color:var(--dim);font-size:12px}
#toast{position:fixed;left:50%;bottom:24px;transform:translateX(-50%) translateY(20px);
background:#1f6feb;color:#fff;padding:10px 16px;border-radius:10px;opacity:0;
transition:.25s;font-size:13px;max-width:90%;text-align:center;pointer-events:none;z-index:9}
#toast.on{opacity:1;transform:translateX(-50%) translateY(0)}
#toast.err{background:var(--err)}
.hint{color:var(--dim);font-size:12px;margin-top:8px}
</style>
</head>
<body>
<h1>崩坏3 GM <small>3.0 本地服</small></h1>

<div class="card">
  <h2>状态 <span class="badge" id="uidbadge">uid -</span></h2>
  <div class="kv">
    <div><b id="v-progress">-</b><span>无尽深渊层数</span></div>
    <div><b id="v-theme">-</b><span>主题</span></div>
    <div><b id="v-group">-</b><span>段位 group_level</span></div>
  </div>
  <div class="row">
    <button class="ghost" onclick="load()">刷新</button>
    <button class="ghost" onclick="restart()">重启客户端</button>
  </div>
</div>

<div class="card">
  <h2>无尽深渊 <span class="badge">进度 / 配置</span></h2>
  <div class="row">
    <label>层数</label>
    <input id="prog" type="number" min="0" max="99" value="0">
    <button class="danger" onclick="resetProgress()">清空进度</button>
  </div>
  <div class="row">
    <label>主题</label>
    <select id="theme"></select>
  </div>
  <div class="row">
    <label>段位</label>
    <select id="group"></select>
  </div>
  <div class="row">
    <button onclick="saveConfig()">保存配置</button>
  </div>
  <div class="hint">改完需要重新登录（点上面「重启客户端」）。主题 5（懒惰）缺脚本，选中会报错。
  温度由客户端按队伍等级查 DynamicHardLvData 得出，服务端改不了。</div>
</div>

<div class="card">
  <h2>迪拉克之海 <span class="badge off">预留 · 未接入</span></h2>
  <div class="hint">OWEndless 协议（508/509 等）尚未接入，位置先占住。</div>
  <div class="row">
    <button disabled>清空进度</button>
    <button disabled>切换配置</button>
    <button disabled>查看 Boss 列表</button>
  </div>
</div>

<div id="toast"></div>

<script>
const $ = s => document.querySelector(s);
let ST = null;

function toast(msg, err){
  const t = $('#toast');
  t.textContent = msg;
  t.className = 'on' + (err ? ' err' : '');
  clearTimeout(t._h);
  t._h = setTimeout(() => t.className = '', 2200);
}

async function api(path, body){
  const opt = body ? {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body)}
                   : {method:'GET'};
  const r = await fetch(path, opt);
  return await r.json();
}

async function load(){
  try{
    ST = await api('/gm/api/state');
    const e = ST.endless;
    $('#uidbadge').textContent = 'uid ' + ST.uid;
    $('#v-progress').textContent = e.progress;
    $('#v-group').textContent = e.group_level;
    const th = ST.themes.find(t => t.id === e.sin_type);
    $('#v-theme').textContent = th ? th.name : ('#' + e.sin_type);
    $('#prog').value = e.progress;

    const ts = $('#theme'); ts.innerHTML = '';
    ST.themes.forEach(t => {
      const o = document.createElement('option');
      o.value = t.id;
      o.textContent = t.name + '（' + t.lua + (t.usable ? '' : ' · 缺') + '）';
      if(t.id === e.sin_type) o.selected = true;
      ts.appendChild(o);
    });
    const gs = $('#group'); gs.innerHTML = '';
    ST.groups.forEach(g => {
      const o = document.createElement('option');
      o.value = g.level;
      o.textContent = g.name + ' · 上限 ' + g.max + ' 层';
      if(g.level === e.group_level) o.selected = true;
      gs.appendChild(o);
    });
  }catch(err){ toast('读取失败: ' + err, true); }
}

async function resetProgress(){
  const r = await api('/gm/api/endless/reset', {uid: ST ? ST.uid : 10001});
  toast(r.ok ? '已清空层数（需重登）' : ('失败: ' + r.err), !r.ok);
  load();
}

async function saveConfig(){
  const body = {
    uid: ST ? ST.uid : 10001,
    sin_type: parseInt($('#theme').value, 10),
    group_level: parseInt($('#group').value, 10)
  };
  const r = await api('/gm/api/endless/config', body);
  toast(r.ok ? '配置已保存（需重登）' : ('失败: ' + r.err), !r.ok);
  load();
}

async function restart(){
  toast('正在重启客户端…');
  const r = await api('/gm/api/client/restart', {});
  toast(r.ok ? ('已重启 ' + r.serial) : ('失败: ' + r.err), !r.ok);
}

load();
</script>
</body>
</html>
"""
