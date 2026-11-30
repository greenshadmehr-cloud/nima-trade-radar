import os
import re
import time
import json
import requests

BASE = "https://contract.mexc.com"
TOKEN = os.getenv("TELEGRAM_TOKEN", "").strip()
CHAT_ID = os.getenv("CHAT_ID", "").strip()
TG = f"https://api.telegram.org/bot{TOKEN}/"
S = requests.Session()
S.headers["User-Agent"] = "NIMA-PRICE-ACTION-BOT"
POLL_SECONDS = 230
TOL = 0.0015


def get_json(url, params=None):
    r = S.get(url, params=params, timeout=25)
    r.raise_for_status()
    data = r.json()
    if isinstance(data, dict) and (data.get("success") is False or data.get("code") not in (None, 0, 200)):
        raise RuntimeError(f"MEXC API error: {data}")
    return data


def tg(method, data=None):
    r = S.post(TG + method, data=data or {}, timeout=25)
    r.raise_for_status()
    payload = r.json()
    if not payload.get("ok"):
        raise RuntimeError(f"Telegram API error: {payload}")
    return payload.get("result")


def send(chat, text, show_keyboard=False):
    for i in range(0, len(text), 3900):
        payload = {"chat_id": chat, "text": text[i:i+3900]}
        if show_keyboard:
            payload["reply_markup"] = json.dumps({
                "keyboard": [[{"text": "🔎 تحلیل اختصاصی ارز"}]],
                "resize_keyboard": True,
                "is_persistent": True
            }, ensure_ascii=False)
        tg("sendMessage", payload)


def symbol_name(text):
    s = (text or "").strip().upper().replace("/", "_").replace("-", "_").replace("$", "")
    if s.endswith("USDT") and not s.endswith("_USDT"):
        s = s[:-4] + "_USDT"
    elif not s.endswith("_USDT"):
        s += "_USDT"
    if not re.fullmatch(r"[A-Z0-9]{2,30}_USDT", s):
        raise ValueError("نماد نامعتبر است؛ مثال: BTC یا BTC_USDT")
    return s


def validate_contract(symbol):
    items = get_json(BASE + "/api/v1/contract/detail").get("data", [])
    for c in items:
        if c.get("symbol") == symbol:
            if c.get("quoteCoin") != "USDT" or c.get("settleCoin") != "USDT" or c.get("state") not in (0, "0"):
                raise ValueError("این قرارداد دائمی فعال USDT نیست.")
            return
    raise ValueError("این نماد در قراردادهای USDT فیوچرز MEXC پیدا نشد.")


def candles(symbol, interval, sec, limit):
    now = int(time.time())
    raw = get_json(f"{BASE}/api/v1/contract/kline/{symbol}", {
        "interval": interval, "start": now-(limit+8)*sec, "end": now
    }).get("data") or {}
    ts = raw.get("time") or raw.get("timestamp") or []
    op, hi, lo, cl = raw.get("open", []), raw.get("high", []), raw.get("low", []), raw.get("close", [])
    vol = raw.get("vol") or raw.get("volume") or []
    n = min(len(ts), len(op), len(hi), len(lo), len(cl))
    out = []
    for i in range(n):
        t = int(float(ts[i]))
        if t + sec > now:
            continue
        row = [t, float(op[i]), float(hi[i]), float(lo[i]), float(cl[i]), float(vol[i]) if i < len(vol) else 0.0]
        if row[1] > 0 and row[2] >= row[3]:
            out.append(row)
    return sorted(out, key=lambda x:x[0])[-limit:]


def make_3m(one):
    buckets = {}
    for c in one:
        b = c[0] // 180 * 180
        buckets.setdefault(b, []).append(c)
    out = []
    for b, group in sorted(buckets.items()):
        group.sort(key=lambda x:x[0])
        if [x[0] for x in group] != [b, b+60, b+120]:
            continue
        out.append([b, group[0][1], max(x[2] for x in group), min(x[3] for x in group), group[-1][4], sum(x[5] for x in group)])
    return out[-180:]


def swings(cs):
    found=[]
    for i in range(2, len(cs)-2):
        left, right = cs[i-2:i], cs[i+1:i+3]
        if cs[i][2] > max(x[2] for x in left+right):
            found.append(("H", i, cs[i][2]))
        if cs[i][3] < min(x[3] for x in left+right):
            found.append(("L", i, cs[i][3]))
    return found


def structure(cs):
    sw=swings(cs)
    hs=[x[2] for x in sw if x[0]=="H"]
    ls=[x[2] for x in sw if x[0]=="L"]
    if len(hs)<2 or len(ls)<2:
        return "NEUTRAL", "سوئینگ تأییدشده کافی نیست"
    if hs[-1]>hs[-2] and ls[-1]>ls[-2]:
        return "BULLISH", "HH + HL"
    if hs[-1]<hs[-2] and ls[-1]<ls[-2]:
        return "BEARISH", "LH + LL"
    return "NEUTRAL", "سقف و کف هم‌جهت نیستند"


def bos_retest(cs):
    sw=swings(cs)
    active=None
    for i in range(1,len(cs)):
        confirmed=[x for x in sw if x[1]+2<=i]
        highs=[x for x in confirmed if x[0]=="H"]
        lows=[x for x in confirmed if x[0]=="L"]
        prev, close=cs[i-1][4], cs[i][4]
        if highs and prev<=highs[-1][2]<close:
            active={"side":"LONG","level":highs[-1][2],"bos":i,"retest":None}
        if lows and prev>=lows[-1][2]>close:
            active={"side":"SHORT","level":lows[-1][2],"bos":i,"retest":None}
        if not active or i<=active["bos"]:
            continue
        age=i-active["bos"]
        if age>12:
            active=None
            continue
        level=active["level"]
        if active["side"]=="LONG":
            touched=cs[i][3] <= level*(1+TOL) and cs[i][3]>=level*(1-TOL)
            if close<level: active=None
            elif touched: active["retest"]=i
        else:
            touched=cs[i][2] >= level*(1-TOL) and cs[i][2]<=level*(1+TOL)
            if close>level: active=None
            elif touched: active["retest"]=i
    if not active: return None, "BOS و پولبک معتبر پیدا نشد"
    if active["retest"] is None: return None, "شکست دیده شد؛ پولبک هنوز تأیید نشده"
    if len(cs)-1-active["retest"]>2: return None, "پولبک قدیمی است"
    return active, "BOS + retest تأیید شد"


def analyze(symbol):
    validate_contract(symbol)
    c3=make_3m(candles(symbol,"Min1",60,560))
    c15=candles(symbol,"Min15",900,120)
    c60=candles(symbol,"Min60",3600,100)
    if min(len(c3),len(c15),len(c60))<35:
        raise RuntimeError("داده کافی از MEXC دریافت نشد.")
    st={"60m":structure(c60),"15m":structure(c15),"3m":structure(c3)}
    dirs=[st[x][0] for x in ("60m","15m","3m")]
    vr=None
    if len(c3)>=21:
        avg=sum(x[5] for x in c3[-21:-1])/20
        if avg>0: vr=c3[-1][5]/avg
    setup,why=bos_retest(c3)
    aligned=dirs[0]==dirs[1]==dirs[2] and dirs[0] in ("BULLISH","BEARISH")
    side="LONG" if dirs[0]=="BULLISH" else "SHORT" if dirs[0]=="BEARISH" else None
    reasons=[]
    if not aligned: reasons.append("جهت سه تایم‌فریم هم‌سو نیست")
    if setup is None: reasons.append(why)
    if setup and side and setup["side"]!=side:
        reasons.append("جهت BOS سه‌دقیقه با روند بالاتر مخالف است")
        setup=None
    if vr is None: reasons.append("حجم قابل محاسبه نیست")
    elif vr<0.8: reasons.append(f"حجم پایین‌تر از حد فیلتر است ({vr:.2f}x)")
    signal="NO ENTRY"
    entry=sl=tp1=tp2=None
    if aligned and setup and vr is not None and vr>=0.8:
        signal=side
        entry=c3[-1][4]
        recent=c3[-6:]
        if side=="LONG":
            sl=min(x[3] for x in recent); risk=entry-sl
            if risk>0: tp1=entry+2*risk; tp2=entry+3*risk
            else: signal="NO ENTRY"
        else:
            sl=max(x[2] for x in recent); risk=sl-entry
            if risk>0: tp1=entry-2*risk; tp2=entry-3*risk
            else: signal="NO ENTRY"
        if signal=="NO ENTRY": reasons.append("حد ضرر معتبر از ساختار اخیر به دست نیامد")
    if signal!="NO ENTRY": reasons=["هم‌جهتی ساختارها + شکست و پولبک + حجم قابل‌قبول"]
    return {"symbol":symbol,"price":c3[-1][4],"st":st,"vr":vr,"signal":signal,
            "entry":entry,"sl":sl,"tp1":tp1,"tp2":tp2,"reasons":reasons}


def fmt(x):
    return "—" if x is None else f"{x:.10g}"


def report(r):
    v="نامشخص" if r["vr"] is None else f'{r["vr"]:.2f}x میانگین ۲۰ کندل'
    lines=[
        f'📊 NIMA PRICE ACTION | {r["symbol"]}',
        f'قیمت: {fmt(r["price"])}',
        f'۶۰ دقیقه: {r["st"]["60m"][0]} ({r["st"]["60m"][1]})',
        f'۱۵ دقیقه: {r["st"]["15m"][0]} ({r["st"]["15m"][1]})',
        f'۳ دقیقه: {r["st"]["3m"][0]} ({r["st"]["3m"][1]})',
        f'حجم ۳ دقیقه: {v}',
        f'نتیجه: {r["signal"]}'
    ]
    if r["signal"] in ("LONG","SHORT"):
        lines += [f'ENTRY: {fmt(r["entry"])}',f'SL: {fmt(r["sl"])}',
                  f'TP1 (2R): {fmt(r["tp1"])}',f'TP2 (3R): {fmt(r["tp2"])}']
    lines += ["دلیل:"] + ["• "+x for x in r["reasons"]]
    lines += ["این خروجی تحلیل خودکار است، نه توصیه مالی یا تضمین سود."]
    return "\n".join(lines)


def handle(update):
    msg=update.get("message") or update.get("edited_message")
    if not msg or not msg.get("text"): return
    chat=str((msg.get("chat") or {}).get("id",""))
    if not chat or chat!=CHAT_ID: return
    text=msg["text"].strip()
    if text.startswith(("/start","/help")):
        send(chat,"سلام! از دکمه «تحلیل اختصاصی ارز» استفاده کن یا مستقیم نماد را بفرست؛ مثال BTC. دستور /analyze SOL هم پشتیبانی می‌شود.", True)
        return
    if text == "🔎 تحلیل اختصاصی ارز":
        send(chat,"نام ارز موردنظر را بفرست؛ مثال BTC یا SOL_USDT.")
        return
    raw=text.split(maxsplit=1)[1] if text.startswith("/analyze ") else text.split()[0]
    try:
        sym=symbol_name(raw)
        send(chat,f"درخواست {sym} دریافت شد؛ در حال بررسی MEXC...")
        send(chat,report(analyze(sym)))
    except Exception as e:
        send(chat,f"تحلیل انجام نشد: {str(e)[:800]}")


def main():
    if not TOKEN or not CHAT_ID:
        raise SystemExit("TELEGRAM_TOKEN and CHAT_ID secrets are required.")
    print("NIMA Telegram analyzer polling for up to 230 seconds.")
    offset=0
    deadline=time.time()+POLL_SECONDS
    while time.time()<deadline:
        try:
            wait=min(20,max(1,int(deadline-time.time())))
            updates=tg("getUpdates",{"offset":offset,"timeout":wait,
                                     "allowed_updates":'["message","edited_message"]'})
            for u in updates:
                offset=max(offset,int(u["update_id"])+1)
                try: handle(u)
                except Exception as e: print("Update handling error:",e)
        except Exception as e:
            print("Polling error:",e)
            time.sleep(3)
    print("Polling window complete.")


if __name__=="__main__":
    main()
