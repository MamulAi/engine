"""MamulAI engine.

python engine.py collect  - every 30 min: Telegram commands, new sign-up alerts, news collection, name matching, AI check
python engine.py digest   - 08:00 Yerevan: morning summary to each approved subscriber
"""
import base64, html, json, os, re, sys, time
from collections import Counter
from datetime import datetime, timedelta, timezone
from urllib.parse import quote, urljoin

import feedparser
import requests

SB = os.environ["SUPABASE_URL"].rstrip("/") + "/rest/v1"
SBH = {"apikey": os.environ["SUPABASE_SECRET_KEY"], "Authorization": "Bearer " + os.environ["SUPABASE_SECRET_KEY"],
       "Content-Type": "application/json"}
TG = "https://api.telegram.org/bot" + os.environ["TELEGRAM_BOT_TOKEN"]
AI_KEY = os.environ.get("ANTHROPIC_API_KEY", "")
MODEL = os.environ.get("AI_MODEL") or "claude-haiku-4-5"
UA = {"User-Agent": "MamulAI-monitor/1.0 (+https://mamulai.am)"}
HERE = os.path.dirname(os.path.abspath(__file__))
NOW = datetime.now(timezone.utc)
SENT = {"pos": "Դրական", "neg": "Քննադատական", "neu": "Չեզոք"}
# warning signs about how a story is written (judged per article, never as a verdict on the outlet)
FLAGS = {"sensational": "Սենսացիոն վերնագիր", "unsourced": "Պնդումներ առանց աղբյուրի", "opinion": "Կարծիք, ոչ լուր"}


def flag_note(m):
    f = [FLAGS[x] for x in (m.get("flags") or []) if x in FLAGS]
    return ("⚠️ " + " · ".join(f)) if f else ""
AI_DOWN = ""


# ---------- Supabase ----------
def sb_get(table, query=""):
    query = query.replace("+", "%2B")  # timestamps like +00:00 would otherwise become spaces
    r = requests.get(f"{SB}/{table}?{query}", headers=SBH, timeout=30)
    r.raise_for_status()
    return r.json()


def sb_post(table, rows, upsert_on=None):
    h = dict(SBH, Prefer="return=minimal" + (",resolution=ignore-duplicates" if upsert_on else ""))
    url = f"{SB}/{table}" + (f"?on_conflict={upsert_on}" if upsert_on else "")
    r = requests.post(url, headers=h, data=json.dumps(rows), timeout=30)
    r.raise_for_status()


def sb_patch(table, query, values):
    r = requests.patch(f"{SB}/{table}?{query}", headers=dict(SBH, Prefer="return=minimal"), data=json.dumps(values), timeout=30)
    r.raise_for_status()


def setting(key, value=None):
    if value is None:
        rows = sb_get("settings", f"key=eq.{key}&select=value")
        return rows[0]["value"] if rows else None
    sb_post("settings", [{"key": key, "value": str(value)}], upsert_on="key")
    sb_patch("settings", f"key=eq.{key}", {"value": str(value)})


# ---------- Telegram ----------
def tg_split(text, size=3900):
    """Split on line breaks so an HTML tag or link is never cut in half (Telegram rejects broken HTML)."""
    lines = []
    for line in text.split("\n"):
        if len(line) > size:  # a single huge line: keep it as plain-text pieces
            plain = re.sub(r"<[^>]+>", "", line)
            lines += [plain[i:i + size] for i in range(0, len(plain), size)]
        else:
            lines.append(line)
    out, cur = [], ""
    for line in lines:
        if cur and len(cur) + 1 + len(line) > size:
            out.append(cur)
            cur = line
        else:
            cur = f"{cur}\n{line}" if cur else line
    if cur:
        out.append(cur)
    return out or [""]


def tg(chat_id, text, buttons=None):
    """Send a message; returns True only when every part was delivered."""
    if not chat_id:
        return False
    chunks = tg_split(text)
    ok_all = True
    for k, chunk in enumerate(chunks):
        sent, plain = False, False
        for attempt in range(3):
            try:
                body = {"chat_id": chat_id, "text": re.sub(r"<[^>]+>", "", html.unescape(chunk)) if plain else chunk,
                        "disable_web_page_preview": True,
                        **({} if plain else {"parse_mode": "HTML"}),
                        **({"reply_markup": {"inline_keyboard": buttons}} if buttons and k == len(chunks) - 1 else {})}
                r = requests.post(f"{TG}/sendMessage", timeout=30, json=body)
                if r.ok:
                    sent = True
                    break
                desc = ""
                try:
                    desc = (r.json().get("description") or "")[:160]
                except ValueError:
                    pass
                print("telegram error", r.status_code, desc)
                if r.status_code == 400 and "parse" in desc.lower():
                    plain = True  # broken formatting: send the same text without HTML instead of losing it
                elif r.status_code in (400, 403):
                    break  # chat not found or bot blocked: retrying will not help
            except requests.RequestException as e:
                print("telegram retry", type(e).__name__)
            time.sleep(2)
        ok_all = ok_all and sent
    return ok_all


def handle_updates(wait=0):
    offset = int(setting("tg_offset") or 0)
    r = requests.get(f"{TG}/getUpdates", params={"offset": offset + 1, "timeout": wait,
                     "allowed_updates": json.dumps(["message", "callback_query"])}, timeout=wait + 20).json()
    admin = setting("admin_chat_id")
    for u in r.get("result", []):
        offset = max(offset, u["update_id"])
        setting("tg_offset", offset)  # save first: a crash on one update must not replay it forever
        cb = u.get("callback_query")
        if cb:
            chat = cb.get("message", {}).get("chat", {}).get("id")
            act = re.fullmatch(r"(approve|reject):(\d+)", cb.get("data") or "")
            chg = re.fullmatch(r"chg_(ok|no):(\d+)", cb.get("data") or "")
            yes = (act and act.group(1) == "approve") or (chg and chg.group(1) == "ok")
            mine = admin and str(chat) == str(admin) and (act or chg)
            # instant feedback: toast + replace the buttons with the decision, so a second tap is impossible
            requests.post(f"{TG}/answerCallbackQuery", json={"callback_query_id": cb["id"], "text":
                          ("Հաստատվեց, մշակվում է…" if yes else "Մերժվեց") if mine else ""}, timeout=20)
            if mine and cb.get("message"):
                requests.post(f"{TG}/editMessageReplyMarkup", json={"chat_id": chat, "message_id": cb["message"]["message_id"],
                              "reply_markup": {"inline_keyboard": [[{"text": "✅ Հաստատված" if yes else "❌ Մերժված", "callback_data": "done"}]]}}, timeout=20)
            if act and admin and str(chat) == str(admin):
                admin_command(chat, f"/{act.group(1)} {act.group(2)}")
            elif chg and admin and str(chat) == str(admin):
                decide_change(chat, int(chg.group(2)), chg.group(1) == "ok")
            continue
        m = u.get("message") or {}
        chat, text = m.get("chat", {}).get("id"), (m.get("text") or "").strip()
        if not chat or not text:
            continue
        if text.startswith("/start"):
            code = text[6:].strip()
            if code.startswith("admin_") and not admin and code[6:] == (setting("admin_code") or "-"):
                setting("admin_chat_id", chat)
                admin = str(chat)
                tg(chat, "Դուք MamulAI-ի ադմինն եք։ Նոր հայտերի մասին ծանուցումներ կստանաք այստեղ։\n/approve ID՝ հաստատել, /reject ID՝ մերժել, /pending՝ սպասող հայտեր։")
            elif code == "ej":
                user_command(chat, "/ej")
            elif re.fullmatch(r"r_[a-f0-9]{10}", code):
                link_recipient(chat, code[2:])
            elif code and re.fullmatch(r"[A-Za-z0-9]{6,32}", code):
                rows = sb_get("signups", f"link_code=eq.{code}&select=id,status")
                if rows:
                    sb_patch("signups", f"id=eq.{rows[0]['id']}", {"telegram_chat_id": chat})
                    note = "Մոնիթորինգն ակտիվ է։" if rows[0]["status"] == "approved" else "Հայտը ստուգվում է. հաստատելուց անմիջապես հետո կստանաք վերջին 36 ժամվա ամփոփումը։"
                    tg(chat, "Telegram-ը կապված է Ձեր MamulAI հաշվին։ " + note + "\n\n" + HELP)
                    tg(admin, f"Հայտ #{rows[0]['id']}՝ բաժանորդը միացրեց Telegram-ը։")
                else:
                    tg(chat, "Կոդը չգտնվեց։ Գրանցվեք https://mamulai.am կայքում։")
            else:
                tg(chat, "Բարի գալուստ MamulAI։ Գրանցվեք https://mamulai.am կայքում, և ամեն առավոտ կստանաք մամուլի ամփոփումը։")
        elif admin and str(chat) == str(admin) and text.startswith(("/approve", "/reject", "/pending")):
            admin_command(chat, text)
        else:
            user_command(chat, text)
    setting("tg_offset", offset)


def tg_doc(chat_id, name, data, caption=""):
    if not chat_id:
        return
    try:
        r = requests.post(f"{TG}/sendDocument", timeout=60, data={"chat_id": chat_id, "caption": caption[:1000], "parse_mode": "HTML"},
                          files={"document": (name, data, "application/pdf")})
        if not r.ok:
            print("telegram doc error", r.status_code)
    except requests.RequestException as e:
        print("telegram doc failed", type(e).__name__)


def tg_chats(s):
    """The subscriber's own Telegram plus linked extra recipients (Team and Organization plans)."""
    return [c for c in [s.get("telegram_chat_id")] + [r.get("tg") for r in s.get("recipients") or []] if c]


def mail_to(s):
    return [e for e in [s.get("email")] + [r.get("email") for r in s.get("recipients") or []] if e]


def link_recipient(chat, code):
    rows = sb_get("signups", "recipients=cs." + quote(json.dumps([{"code": code}])) + "&select=id,username,recipients,status")
    if not rows:
        return tg(chat, "Հրավերի հղումը չգտնվեց կամ հեռացվել է։ Խնդրեք բաժանորդին ուղարկել նորը։")
    s = rows[0]
    rec = s["recipients"]
    for r in rec:
        if r.get("code") == code:
            r["tg"] = chat
    sb_patch("signups", f"id=eq.{s['id']}", {"recipients": rec})
    tg(chat, f"Դուք միացված եք որպես ստացող։ Այստեղ կստանաք MamulAI-ի ամփոփումները և նոր հիշատակումները։\n/stop՝ դադարեցնել։")


def recipient_command(chat, text):
    rows = sb_get("signups", "recipients=cs." + quote(json.dumps([{"tg": chat}])) + "&select=id,recipients")
    if not rows:
        return False
    if text.startswith("/stop"):
        for s in rows:
            rec = [dict(r, tg=None) if r.get("tg") == chat else r for r in s["recipients"]]
            sb_patch("signups", f"id=eq.{s['id']}", {"recipients": rec})
        tg(chat, "Դադարեցված է։ Այլևս ծանուցումներ չեք ստանա։ Վերամիանալու համար բացեք հրավերի հղումը։")
    else:
        tg(chat, "Դուք ստանում եք MamulAI-ի ամփոփումները որպես ստացող։ Անունները և կարգավորումները փոխում է բաժանորդը։\n/stop՝ դադարեցնել։")
    return True


HELP = ("Հրամաններ.\n/status՝ Ձեր մոնիթորինգը և այսօրվա հիշատակումները\n/today՝ ամփոփումը հիմա\n"
        "/names՝ Ձեր անունները և դրանց փոփոխումը\n/alerts՝ նոր հիշատակումների ծանուցումներ\n/contact՝ հաղորդագրություն MamulAI-ին\n"
        "/stop՝ դադարեցնել Telegram ծանուցումները\n/help՝ օգնություն\n\nԱմփոփումը գալիս է ամեն առավոտ 08:00-ին։ Կայք՝ https://mamulai.am")
NAMES_HELP = ("Փոփոխելու համար.\n"
              "/add Անուն Ազգանուն, պաշտոն՝ ավելացնել անձ\n"
              "/addorg Անվանում, ոլորտ՝ ավելացնել կազմակերպություն\n"
              "/fix 1 Ճիշտ գրություն՝ ուղղել 1-ին անունը\n"
              "/remove 1՝ հեռացնել 1-ին անունը\n\n"
              "Նոր և ուղղված անունները ակտիվանում են MamulAI-ի ստուգումից հետո (սովորաբար նույն օրը)։")
MAX_NAMES = 15
PLAN_LIMIT = {"individual": 1, "team": 5, "org": 15}
PLAN_NAME = {"individual": "Անհատական", "team": "Թիմ", "org": "Կազմակերպություն"}


def show_names(chat, s):
    lines = [f"{i}. {html.escape(n['name'])} ({'կազմակերպություն' if n.get('type') == 'org' else 'անձ'})"
             + (f", {html.escape(n['details'])}" if n.get("details") else "") for i, n in enumerate(s["names"], 1)]
    pend = sb_get("name_changes", f"signup_id=eq.{s['id']}&status=eq.pending&select=action,name,idx")
    if pend:
        lines.append("\nՍտուգման մեջ՝\n" + "\n".join(
            f"• {'նոր' if c['action'] == 'add' else f'{c["idx"]}-ի ուղղում'}՝ {html.escape(c['name']['name'])}" for c in pend))
    lim = PLAN_LIMIT.get(s.get("plan"), MAX_NAMES)
    tg(chat, f"<b>Ձեր անունները</b> ({len(s['names'])} / {lim}, «{PLAN_NAME.get(s.get('plan'), '')}» փաթեթ)\n" + "\n".join(lines) + "\n\n" + NAMES_HELP)


def request_change(chat, s, action, name, idx=None):
    pend = sb_get("name_changes", f"signup_id=eq.{s['id']}&status=eq.pending&select=id")
    lim = PLAN_LIMIT.get(s.get("plan"), MAX_NAMES)
    if action == "add" and len(s["names"]) + len(pend) >= lim:
        return tg(chat, f"«{PLAN_NAME.get(s.get('plan'), '')}» փաթեթում առավելագույնը {lim} անուն։ "
                  + ("Ավելիի համար ընտրեք ավելի մեծ փաթեթ՝ գրեք /contact։" if lim < MAX_NAMES else "Ավելիի համար գրեք /contact։"))
    sb_post("name_changes", [{"signup_id": s["id"], "action": action, "idx": idx, "name": name, "notified": True}])
    cid = sb_get("name_changes", f"signup_id=eq.{s['id']}&status=eq.pending&select=id&order=id.desc&limit=1")[0]["id"]
    what = "Նոր անուն" if action == "add" else f"Ուղղում ({html.escape(s['names'][idx - 1]['name'])} →)"
    tg(setting("admin_chat_id"), f"<b>{what}</b> #{s['id']} {html.escape(s.get('username') or '')}\n"
       f"{html.escape(name['name'])} ({'կազմ.' if name['type'] == 'org' else 'անձ'}) {html.escape(name.get('details') or '')}",
       [[{"text": "Հաստատել", "callback_data": f"chg_ok:{cid}"}, {"text": "Մերժել", "callback_data": f"chg_no:{cid}"}]])
    tg(chat, "Ուղարկված է ստուգման։ Հաստատելուց հետո կտեղեկացնենք, և հիշատակումները կսկսեն գալ։")


def decide_change(chat, cid, ok):
    rows = sb_get("name_changes", f"id=eq.{cid}&status=eq.pending&select=*")
    if not rows:
        return tg(chat, "Այս փոփոխությունն արդեն որոշված է։")
    c = rows[0]
    sb_patch("name_changes", f"id=eq.{cid}", {"status": "approved" if ok else "rejected"})
    s = sb_get("signups", f"id=eq.{c['signup_id']}&select=id,username,names,telegram_chat_id")[0]
    if not ok:
        tg(chat, "Մերժված է։")
        return tg(s["telegram_chat_id"], f"«{html.escape(c['name']['name'])}» անունը չի հաստատվել։ Հետևել կարելի է միայն հանրային անձանց և կազմակերպությունների։")
    if c["action"] == "add":
        s["names"].append(c["name"])
    elif c["idx"] and 1 <= c["idx"] <= len(s["names"]):
        s["names"][c["idx"] - 1] = c["name"]
    sb_patch("signups", f"id=eq.{s['id']}", {"names": s["names"]})
    tg(chat, "Հաստատված է։ Ստուգում եմ վերջին 36 ժամվա մամուլը, մի քանի րոպե…")
    s["names"] = enrich_names(s)
    found = match_signup(s, hours=36)
    tg(chat, f"Պատրաստ է. վերջին 36 ժամում {found} նոր հիշատակում։")
    tg(s["telegram_chat_id"], f"«{html.escape(c['name']['name'])}» անունը հաստատված է։")
    send_digest(s, hours=36)


def alert_name_changes():
    """Name requests made in the cabinet: send the admin the same approve/reject buttons as from the bot."""
    admin = setting("admin_chat_id")
    for c in sb_get("name_changes", "status=eq.pending&notified=is.false&select=id,signup_id,action,idx,name&order=id"):
        s = sb_get("signups", f"id=eq.{c['signup_id']}&select=id,username,names")[0]
        old = s["names"][c["idx"] - 1]["name"] if c["action"] == "fix" and c["idx"] and c["idx"] <= len(s["names"]) else ""
        what = "Նոր անուն" if c["action"] == "add" else f"Ուղղում ({html.escape(old)} →)"
        n = c["name"]
        tg(admin, f"<b>{what}</b> #{s['id']} {html.escape(s.get('username') or '')} · անձնական էջից\n"
           f"{html.escape(n['name'])} ({'կազմ.' if n.get('type') == 'org' else 'անձ'}) {html.escape(n.get('details') or '')}",
           [[{"text": "Հաստատել", "callback_data": f"chg_ok:{c['id']}"}, {"text": "Մերժել", "callback_data": f"chg_no:{c['id']}"}]])
        sb_patch("name_changes", f"id=eq.{c['id']}", {"notified": True})


AUTH = os.environ["SUPABASE_URL"].rstrip("/") + "/auth/v1/admin/users"


def ensure_auth_users():
    """Every approved subscriber gets a sign-in account for the cabinet (sign-ups stay closed to everyone else)."""
    for s in sb_get("signups", "status=eq.approved&auth_ready=is.false&select=id,email"):
        if not s.get("email"):
            continue
        r = requests.post(AUTH, headers=SBH, timeout=30, json={"email": s["email"].strip().lower(), "email_confirm": True})
        if r.ok or r.status_code == 422 or "already" in r.text:  # 422: the account exists already
            sb_patch("signups", f"id=eq.{s['id']}", {"auth_ready": True})
        else:
            print("auth user failed", s["id"], r.status_code)


def login_token(email):
    """One-time sign-in token for the personal page: a magic link made without sending an email."""
    try:
        r = requests.post(AUTH.rsplit("/users", 1)[0] + "/generate_link", headers=SBH, timeout=30,
                          json={"type": "magiclink", "email": email.strip().lower()})
        if not r.ok:
            print("login link failed", r.status_code)
            return None
        j = r.json()
        return j.get("hashed_token") or (j.get("properties") or {}).get("hashed_token")
    except (requests.RequestException, ValueError) as e:
        print("login link error", type(e).__name__)
        return None


def page_button(s):
    """Inline button that opens the personal page inside Telegram, already signed in."""
    t = login_token(s["email"]) if s.get("email") else None
    return [[{"text": "Բացել իմ էջը", "web_app": {"url": f"{SITE}/cabinet.html" + (f"?th={t}" if t else "")}}]]


def activate_pending():
    """Approved (in the bot or on the admin page) but not yet started: fix names, look back 36h, send the first summary."""
    admin = setting("admin_chat_id")
    for s in sb_get("signups", "status=eq.approved&activated_at=is.null&select=id,username,names,telegram_chat_id,email,notify,paid_until,trial_until"):
        start = {"activated_at": datetime.now(timezone.utc).isoformat()}
        if not s.get("paid_until") and not s.get("trial_until"):  # 7-day free trial starts on approval
            start["trial_until"] = ((datetime.now(timezone.utc) + timedelta(hours=4)).date() + timedelta(days=7)).isoformat()
        sb_patch("signups", f"id=eq.{s['id']}", start)
        s["names"] = enrich_names(s)
        found = match_signup(s, hours=36)
        tg(admin, f"#{s['id']} ({html.escape(s['username'])}) ակտիվացված է. վերջին 36 ժամում {found} հիշատակում։"
           + ("" if s["telegram_chat_id"] else " Բաժանորդը դեռ չի միացրել Telegram-ը։"))
        tg(s["telegram_chat_id"], "Ձեր MamulAI մոնիթորինգն ակտիվացված է։ Ահա վերջին 36 ժամվա ամփոփումը։\n"
           "Այսուհետ նոր նյութերը կուղարկենք հայտնաբերելուն պես (օրական մի քանի անգամ), իսկ ամբողջ օրվա ամփոփումը՝ ամեն առավոտ 08:00-ին։\n"
           "Բոլոր նյութերը՝ https://mamulai.am/cabinet.html")
        send_digest(s, hours=36, email=True)


def user_command(chat, text):
    rows = sb_get("signups", f"telegram_chat_id=eq.{chat}&select=id,username,email,status,plan,names,notify,telegram_chat_id,suspended&order=id")
    if not rows and recipient_command(chat, text):
        return
    if text.startswith("/help") or not rows:
        return tg(chat, HELP if rows else "Ձեր Telegram-ը կապված չէ MamulAI հաշվի։ Գրանցվեք https://mamulai.am կայքում և հայտից հետո սեղմեք «Բացել @MamulAI_bot»։")
    s = rows[-1]
    s.setdefault("username", "")
    if text.startswith(("/ej", "/page")) or text in ("Իմ էջը", "իմ էջը"):
        if s.get("status") != "approved":
            return tg(chat, "Ձեր էջը հասանելի կլինի հայտը հաստատելուց հետո։")
        return tg(chat, "Ձեր անձնական էջը՝ բոլոր հիշատակումները, անունները և կարգավորումները։\n"
                        "Կոճակը գործում է մեկ անգամ և մեկ ժամ. հետո բոլոր հաջորդ անգամները էջը կբացվի ներքևի «Իմ էջը» կոճակով։",
                  buttons=page_button(s))
    if text.startswith("/contact"):
        body = text[8:].strip()
        if not body:
            return tg(chat, "Գրեք հաղորդագրությունը հրամանից հետո, օրինակ՝ /contact Ուզում եմ փոխել email-ը")
        tg(setting("admin_chat_id"), f"<b>Հաղորդագրություն #{s['id']}-ից</b>\n{html.escape(body)}")
        return tg(chat, "Ուղարկված է։ Կպատասխանենք շուտով։")
    if text.startswith("/names"):
        return show_names(chat, s)
    m = re.match(r"/(add|addorg)\s+([^,]{3,120})(?:,\s*(.{0,160}))?$", text, re.S)
    if m:
        return request_change(chat, s, "add", {"name": m.group(2).strip(), "type": "org" if m.group(1) == "addorg" else "person",
                                                "details": (m.group(3) or "").strip()})
    m = re.match(r"/fix\s+(\d+)\s+(.{3,120})$", text, re.S)
    if m:
        i = int(m.group(1))
        if not 1 <= i <= len(s["names"]):
            return tg(chat, "Այդ համարով անուն չկա։ Տեսեք /names")
        old = s["names"][i - 1]
        return request_change(chat, s, "fix", {"name": m.group(2).strip(), "type": old.get("type", "person"), "details": old.get("details", "")}, i)
    m = re.match(r"/remove\s+(\d+)$", text)
    if m:
        i = int(m.group(1))
        if not 1 <= i <= len(s["names"]):
            return tg(chat, "Այդ համարով անուն չկա։ Տեսեք /names")
        if len(s["names"]) == 1:
            return tg(chat, "Պետք է մնա առնվազն մեկ անուն։ Նախ ավելացրեք նորը (/add), հետո հեռացրեք այս մեկը։")
        gone = s["names"].pop(i - 1)
        sb_patch("signups", f"id=eq.{s['id']}", {"names": s["names"]})
        return tg(chat, f"«{html.escape(gone['name'])}» հեռացված է։")
    if text.startswith(("/add", "/fix", "/remove")):
        return tg(chat, NAMES_HELP)
    if text.startswith("/alerts"):
        on = not re.search(r"\b(off|անջատ)", text, re.I)
        if text.strip() == "/alerts":
            cur = (s.get("notify") or {}).get("instant") is not False
            return tg(chat, f"Նոր հիշատակումների ծանուցումները {'միացված' if cur else 'անջատված'} են։\n"
                      "Նոր նյութը գալիս է հայտնաբերվելուց անմիջապես հետո (օրական մի քանի անգամ, բացի 23:00–08:00)։ "
                      "Քննադատական նյութերը, որտեղ Դուք հիմնական թեման եք, և 5+ աղբյուրում տարածվողները նշվում են որպես շտապ։ "
                      "Առավոտյան 08:00-ի ամփոփումը գալիս է ամեն դեպքում։\n/alerts on՝ միացնել, /alerts off՝ անջատել")
        sb_patch("signups", f"id=eq.{s['id']}", {"notify": {**(s.get("notify") or {}), "instant": on}})
        return tg(chat, "Նոր հիշատակումների ծանուցումները միացված են։" if on else "Ծանուցումները անջատված են։ Կստանաք միայն առավոտյան 08:00-ի ամփոփումը։")
    if text.startswith("/stop"):
        sb_patch("signups", f"id=eq.{s['id']}", {"telegram_chat_id": None})
        return tg(chat, "Telegram ծանուցումները դադարեցված են։ Վերամիացնելու համար բացեք կայքում ստացած հղումը։")
    if s["status"] != "approved":
        return tg(chat, "Ձեր հայտը դեռ ստուգվում է։ Հաստատելուց անմիջապես հետո կստանաք առաջին ամփոփումը։")
    if s.get("suspended"):  # /today, /status and anything else
        return tg(chat, "Ձեր MamulAI մոնիթորինգը դադարեցված է, քանի որ ժամկետն ավարտվել է։ Վճարումից հետո այն անմիջապես կվերականգնվի։\n" + PAY_HELP)
    if text.startswith("/today"):
        return send_digest(s, hours=26, only_unsent=False)
    since = (datetime.now(timezone.utc) - timedelta(hours=24)).isoformat()
    ms = sb_get("mentions", f"signup_id=eq.{s['id']}&created_at=gte.{since}&or=(relevant.is.true,relevant.is.null)&select=subject")
    tg(chat, "<b>Ձեր մոնիթորինգն ակտիվ է</b>\n" + "\n".join(
        f"• {html.escape(n['name'])}՝ վերջին 24 ժամում {sum(1 for m in ms if m['subject'] == n['name'])} հիշատակում" for n in s["names"])
        + "\n\nՄանրամասները՝ /today")


def bot_setup():
    cmds = [{"command": "ej", "description": "Բացել իմ էջը"}, {"command": "status", "description": "Ձեր մոնիթորինգը"}, {"command": "today", "description": "Ամփոփումը հիմա"},
            {"command": "names", "description": "Անունները և դրանց փոփոխումը"}, {"command": "alerts", "description": "Նոր հիշատակումների ծանուցումներ"}, {"command": "contact", "description": "Գրել MamulAI-ին"},
            {"command": "stop", "description": "Դադարեցնել ծանուցումները"}, {"command": "help", "description": "Օգնություն"}]
    requests.post(f"{TG}/setMyCommands", json={"commands": cmds}, timeout=20)
    requests.post(f"{TG}/setChatMenuButton", timeout=20, json={"menu_button": {
        "type": "web_app", "text": "Իմ էջը", "web_app": {"url": f"{SITE}/cabinet.html"}}})
    try:
        vapid_keys()  # push keys exist before the first subscriber asks for them
    except Exception as e:
        print("vapid keys", type(e).__name__)
    requests.post(f"{TG}/setMyDescription", timeout=20, json={"description":
        "MamulAI-ն ամեն օր ստուգում է հայկական մամուլը և Telegram ալիքները, գտնում Ձեր կամ Ձեր կազմակերպության անունը "
        "և ամեն առավոտ 08:00-ին ուղարկում ամփոփում։ Գրանցում՝ https://mamulai.am"})
    requests.post(f"{TG}/setMyShortDescription", timeout=20, json={"short_description": "Մամուլի ամենօրյա մոնիթորինգ · mamulai.am"})


def admin_command(chat, text):
    m = re.match(r"/(approve|reject)\s+(\d+)", text)
    if m:
        status = "approved" if m.group(1) == "approve" else "rejected"
        rows = sb_get("signups", f"id=eq.{m.group(2)}&select=id,username,telegram_chat_id")
        if not rows:
            return tg(chat, "Այդ համարով հայտ չկա։")
        sb_patch("signups", f"id=eq.{m.group(2)}", {"status": status})
        tg(chat, f"Հայտ #{m.group(2)} ({html.escape(rows[0]['username'])})՝ {'հաստատված' if status == 'approved' else 'մերժված'}։")
        if status == "approved":
            activate_pending()
    elif text.startswith("/pending"):
        rows = sb_get("signups", "status=eq.new&select=id,username,names&order=id")
        if not rows:
            return tg(chat, "Սպասող հայտ չկա։")
        for r in rows:
            tg(chat, f"#{r['id']} {html.escape(r['username'])}՝ " + ", ".join(html.escape(n['name']) for n in r["names"]),
               [[{"text": "Հաստատել", "callback_data": f"approve:{r['id']}"}, {"text": "Մերժել", "callback_data": f"reject:{r['id']}"}]])


def alert_new_signups():
    admin = setting("admin_chat_id")
    if not admin:
        return
    for s in sb_get("signups", "notified=eq.false&select=*&order=id"):
        names = "\n".join(f"• {html.escape(n['name'])} ({'կազմ.' if n.get('type') == 'org' else 'անձ'}) {html.escape(n.get('details') or '')}" for n in s["names"])
        org = f"\nԿազմակերպություն՝ {html.escape(s['org_name'] or '')}, ՀՎՀՀ {s['tin'] or ''}" if s["subscriber_type"] == "org" else ""
        tg(admin, f"<b>Նոր հայտ #{s['id']}</b>\nՕգտանուն՝ {html.escape(s['username'])}\nEmail՝ {html.escape(s['email'])}\nՀեռախոս՝ {html.escape(s['phone'])}{org}\nՀետևել՝\n{names}",
           [[{"text": "Հաստատել", "callback_data": f"approve:{s['id']}"}, {"text": "Մերժել", "callback_data": f"reject:{s['id']}"}]])
        sb_patch("signups", f"id=eq.{s['id']}", {"notified": True})


# ---------- Collection ----------
def clean(t):
    t = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", t or "", flags=re.S | re.I)
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", t))).strip()


def find_feed(site):
    cache = json.loads(setting("feeds") or "{}")
    hit = cache.get(site)
    if hit and not hit.startswith("none:"):
        return hit
    if hit == "none:" + NOW.strftime("%Y-%m-%d"):
        return None  # retry sites without a feed once a day
    feed = None
    try:
        page = requests.get(site, headers=UA, timeout=20).text
        m = re.search(r'<link[^>]+type=["\']application/(?:rss|atom)\+xml["\'][^>]*>', page, re.I)
        if m:
            href = re.search(r'href=["\']([^"\']+)', m.group(0))
            feed = urljoin(site, href.group(1)) if href else None
    except requests.RequestException:
        pass
    for path in ([] if feed else ["rss", "feed", "rss.xml", "feed/", "rss/"]):
        url = urljoin(site, path)
        try:
            if feedparser.parse(requests.get(url, headers=UA, timeout=15).content).entries:
                feed = url
                break
        except requests.RequestException:
            continue
    cache[site] = feed or "none:" + NOW.strftime("%Y-%m-%d")
    setting("feeds", json.dumps(cache))
    return feed



# ---------- Homepage scraping (sites without RSS) ----------
from concurrent.futures import ThreadPoolExecutor
from html.parser import HTMLParser
from urllib.parse import urlparse

ARTICLE_PATH = re.compile(r"/\d{4,}|/20\d\d[/-]\d\d|/(news|article|lrahos|hodvac|post)s?/[^/]+", re.I)


class _Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links, self._href, self._text = [], None, []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self._href, self._text = dict(attrs).get("href"), []

    def handle_data(self, data):
        if self._href is not None:
            self._text.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self._href:
            self.links.append((self._href, " ".join("".join(self._text).split())))
            self._href = None


def _host(u):
    return urlparse(u).netloc.lower().removeprefix("www.")


def _meta(page, *names):
    for n in names:
        m = re.search(r'<meta[^>]+(?:property|name|itemprop)=["\']' + re.escape(n) + r'["\'][^>]*>', page, re.I)
        if m:
            c = re.search(r'content=["\']([^"\']*)', m.group(0), re.I)
            if c and c.group(1).strip():
                return html.unescape(c.group(1)).strip()
    return ""


def _article(url, anchor):
    try:
        r = requests.get(url, headers=UA, timeout=20)
        r.encoding = r.apparent_encoding if not r.encoding or r.encoding.lower() == "iso-8859-1" else r.encoding
        page = r.text
    except requests.RequestException:
        return None
    title = _meta(page, "og:title", "twitter:title") or anchor
    desc = _meta(page, "og:description", "description")
    paras = " ".join(clean(p) for p in re.findall(r"<p[^>]*>(.*?)</p>", page, re.S | re.I)[:40])
    pub = _meta(page, "article:published_time", "datePublished", "pubdate")
    try:
        when = datetime.fromisoformat(pub.replace("Z", "+00:00")) if pub else NOW
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone(timedelta(hours=4)))
    except ValueError:
        when = NOW
    return {"url": url[:600], "title": clean(title)[:500], "body": (desc + " " + paras).strip()[:4000],
            "published_at": when.isoformat()}


def scrape_site(site, since):
    try:
        r = requests.get(site, headers=UA, timeout=20)
        r.encoding = r.apparent_encoding if not r.encoding or r.encoding.lower() == "iso-8859-1" else r.encoding
    except requests.RequestException as e:
        print("homepage failed:", site, type(e).__name__)
        return []
    if not r.ok:
        print("homepage failed:", site, r.status_code)
        return []
    p = _Links()
    p.feed(r.text)
    host, seen, cand = _host(site), set(), []
    for href, text in p.links:
        url = urljoin(site, href).split("#")[0]
        if _host(url) != host or url in seen or len(text) < 20 or not ARTICLE_PATH.search(urlparse(url).path):
            continue
        seen.add(url)
        cand.append((url, text))
    try:
        known = {a["url"] for a in sb_get("articles", f"source=eq.{requests.utils.quote(site, safe='')}"
                                                       f"&fetched_at=gte.{(NOW - timedelta(days=3)).isoformat()}&select=url&limit=3000")}
    except requests.RequestException as e:
        print("known urls failed:", site, getattr(getattr(e, "response", None), "status_code", ""))
        known = set()
    cand = [c for c in cand if c[0] not in known][:30]
    with ThreadPoolExecutor(6) as ex:
        arts = [a for a in ex.map(lambda c: _article(*c), cand) if a]
    out = []
    for a in arts:
        if datetime.fromisoformat(a["published_at"]) >= since and a["title"]:
            a["source"] = site
            out.append(a)
    print("scraped:", site, len(cand), "new links,", len(out), "kept")
    return out


def read_feed(site, feed, since):
    try:
        entries = feedparser.parse(requests.get(feed, headers=UA, timeout=20).content).entries
    except requests.RequestException as e:
        print("feed failed:", site, type(e).__name__)
        return []
    out = []
    for e in entries[:60]:
        t = e.get("published_parsed") or e.get("updated_parsed")
        pub = datetime(*t[:6], tzinfo=timezone.utc) if t else NOW
        if pub < since or not e.get("link"):
            continue
        out.append({"url": e.link[:600], "source": site, "title": clean(e.get("title"))[:500],
                    "body": clean(e.get("summary") or e.get("description"))[:4000], "published_at": pub.isoformat()})
    return out


# ---------- Russian and international media ----------
# General feeds of big outlets are filtered: only items that mention Armenia are kept, then the full text is read.
ARM = re.compile(r"армян|армени|ереван|пашинян|карабах|сюник|гюмри|арцах|кочарян|саргсян|"
                 r"armenia|yerevan|pashinyan|karabakh|syunik|gyumri|artsakh|kocharyan|sargsyan|south caucasus|"
                 r"южн\w* кавказ|закавказ", re.I)


def read_foreign(f, since, test=False):
    site = f["url"]
    feed = f.get("feed") or find_feed(site)
    if not feed:
        print("foreign: no feed", site)
        return [] if not test else ([], 0)
    try:
        r = requests.get(feed, headers={**UA, "User-Agent": "Mozilla/5.0 (compatible; MamulAI-monitor/1.0; +https://mamulai.am)"}, timeout=20)
        entries = feedparser.parse(r.content).entries
    except requests.RequestException as e:
        print("foreign failed:", site, type(e).__name__)
        return [] if not test else ([], -1)
    out = []
    for e in entries[:150]:
        t = e.get("published_parsed") or e.get("updated_parsed")
        pub = datetime(*t[:6], tzinfo=timezone.utc) if t else NOW
        title, body = clean(e.get("title")), clean(e.get("summary") or e.get("description"))
        if pub < since or not e.get("link") or (f.get("filter", True) and not ARM.search(title + " " + body)):
            continue
        out.append({"url": e.link[:600], "source": site, "title": title[:500], "body": body[:4000], "published_at": pub.isoformat()})
    if test:
        return out, len(entries)
    if out:  # full text for the new ones, so names deep in the article are found too
        try:
            known = {a["url"] for a in sb_get("articles", f"source=eq.{requests.utils.quote(site, safe='')}"
                                                           f"&fetched_at=gte.{(NOW - timedelta(days=3)).isoformat()}&select=url&limit=3000")}
        except requests.RequestException:
            known = set()
        fresh = [a for a in out if a["url"] not in known][:15]
        for a in fresh:
            full = _article(a["url"], a["title"])
            if full and len(full["body"]) > len(a["body"]):
                a["body"] = full["body"]
        out = fresh
    print("foreign:", site, len(entries), "items,", len(out), "kept")
    return out


# ---------- Google News search per monitored name ----------
GN_LANG = {"hy": "hl=hy&gl=AM&ceid=AM:hy", "ru": "hl=ru&gl=RU&ceid=RU:ru", "en": "hl=en-US&gl=US&ceid=US:en"}


def gnews_queries():
    """One query per name and script (Armenian, Russian, Latin), from the names of approved subscribers."""
    qs = set()
    for s in sb_get("signups", "status=eq.approved&suspended=is.false&select=names"):
        for n in s["names"] or []:
            forms = [n["name"]] + (n.get("variants") or [])
            for lang, rx in (("hy", r"[\u0531-\u058F]"), ("ru", r"[\u0400-\u04FF]"), ("en", r"[A-Za-z]")):
                f = next((f for f in forms if re.search(rx, f) and len(f.split()) >= (1 if n.get("type") == "org" else 2)), None)
                if f:
                    qs.add((lang, f.strip()))
    return sorted(qs)


def read_gnews(q, own_hosts, since):
    lang, phrase = q
    url = "https://news.google.com/rss/search?q=" + quote(f'"{phrase}" when:2d') + "&" + GN_LANG[lang]
    try:
        entries = feedparser.parse(requests.get(url, headers=UA, timeout=20).content).entries
    except requests.RequestException as e:
        print("gnews failed:", lang, type(e).__name__)
        return []
    out = []
    for e in entries[:40]:
        t = e.get("published_parsed")
        pub = datetime(*t[:6], tzinfo=timezone.utc) if t else NOW
        src = (e.get("source") or {})
        host = re.sub(r"^(https?://)?(www\.)?", "", src.get("href", "")).split("/")[0]
        if pub < since or not e.get("link") or host in own_hosts:
            continue  # sites we already read directly stay out, so a story is not counted twice
        title = clean(e.get("title"))
        pub_name = src.get("title") or host
        if pub_name and title.endswith(" - " + pub_name):
            title = title[: -len(pub_name) - 3]
        out.append({"url": e.link[:600], "source": "news:" + (host or pub_name or "google"), "title": title[:500],
                    "body": title[:4000], "published_at": pub.isoformat()})
    return out


# ---------- YouTube channels (public RSS of each channel, no API key) ----------
def youtube_feed(entry):
    """entry: 'UC…' channel id, 'user:Name' or '@handle'; the resolved channel id is cached like site feeds."""
    if entry.startswith("UC"):
        return f"https://www.youtube.com/feeds/videos.xml?channel_id={entry}"
    if entry.startswith("user:"):
        return f"https://www.youtube.com/feeds/videos.xml?user={entry[5:]}"
    cache = json.loads(setting("feeds") or "{}")
    hit = cache.get("yt:" + entry)
    if hit and not hit.startswith("none:"):
        return hit
    if hit == "none:" + NOW.strftime("%Y-%m-%d"):
        return None
    feed = None
    try:
        page = requests.get(f"https://www.youtube.com/{entry}", headers=UA, timeout=20).text
        m = re.search(r'"(?:channelId|externalId)":"(UC[\w-]{22})"', page)
        feed = f"https://www.youtube.com/feeds/videos.xml?channel_id={m.group(1)}" if m else None
    except requests.RequestException:
        pass
    cache["yt:" + entry] = feed or "none:" + NOW.strftime("%Y-%m-%d")
    setting("feeds", json.dumps(cache))
    return feed


def read_youtube(entry, feed, since):
    if not feed:
        return []
    try:
        entries = feedparser.parse(requests.get(feed, headers=UA, timeout=20).content).entries
    except requests.RequestException as e:
        print("youtube failed:", entry, type(e).__name__)
        return []
    out = []
    for e in entries[:15]:
        t = e.get("published_parsed")
        pub = datetime(*t[:6], tzinfo=timezone.utc) if t else NOW
        if pub < since or not e.get("link"):
            continue
        desc = e.get("media_description") or e.get("summary") or ""
        out.append({"url": e.link[:600], "source": "youtube:" + entry, "title": clean(e.get("title"))[:500],
                    "body": clean(desc)[:4000], "published_at": pub.isoformat()})
    return out


def read_telegram(ch, since):
    try:
        r = requests.get(f"https://t.me/s/{ch}", headers=UA, timeout=20)
    except requests.RequestException as e:
        print("telegram failed:", ch, type(e).__name__)
        return []
    out = []
    for chunk in r.text.split('data-post="')[1:]:
        post = chunk[:chunk.index('"')]
        if not post.lower().startswith(ch.lower() + "/"):
            continue
        m = re.search(r'<div class="tgme_widget_message_text[^"]*"[^>]*>(.*?)</div>', chunk, re.S)
        if not m:
            continue  # photo/video without text
        text = clean(m.group(1))
        t = re.search(r'<time[^>]+datetime="([^"]+)"', chunk)
        try:
            pub = datetime.fromisoformat(t.group(1)) if t else NOW
        except ValueError:
            pub = NOW
        if pub < since or len(text) < 30:
            continue
        out.append({"url": f"https://t.me/{post}", "source": f"t.me/{ch}", "title": text[:160],
                    "body": text[:4000], "published_at": pub.isoformat()})
    print("telegram:", ch, len(out) if r.ok and "tgme_widget_message" in r.text else f"no public posts ({r.status_code})")
    return out


def collect_articles():
    src = json.load(open(os.path.join(HERE, "sources.json"), encoding="utf-8"))
    since = NOW - timedelta(hours=36)
    feeds = {site: find_feed(site) for site in src["sites"]}  # sequential: shares one settings cache
    jobs = [(read_feed, (site, f, since)) if f else (scrape_site, (site, since)) for site, f in feeds.items()]
    jobs += [(read_telegram, (ch, since)) for ch in src.get("telegram", [])]
    yt = {e: youtube_feed(e) for e in src.get("youtube", [])}
    jobs += [(read_youtube, (e, f, since)) for e, f in yt.items()]
    jobs += [(read_foreign, (f, since)) for f in src.get("foreign", [])]
    own = {re.sub(r"^(https?://)?(www\.)?", "", x).split("/")[0] for x in src["sites"] + [f["url"] for f in src.get("foreign", [])]}
    try:
        qs = gnews_queries()
    except Exception as e:
        print("gnews names failed", type(e).__name__)
        qs = []
    jobs += [(read_gnews, (q, own, NOW - timedelta(hours=48))) for q in qs[:120]]

    def run(job):
        try:
            return job[0](*job[1])
        except Exception as e:
            print("source failed:", str(job[1][0])[:80], type(e).__name__)
            return []
    with ThreadPoolExecutor(5) as ex:
        rows = [row for part in ex.map(run, jobs) for row in part]
    seen, uniq = set(), []
    for row in rows:
        if row["url"] not in seen:
            seen.add(row["url"])
            uniq.append(row)
    for i in range(0, len(uniq), 200):
        sb_post("articles", uniq[i:i + 200], upsert_on="url")
    print("articles seen:", len(uniq))


# ---------- Matching + AI ----------
def name_regex(n):
    """Organizations: the name's main word. People: first name AND surname together (any order, Armenian case
    endings, "Է. Ղազարյան"), so another person with the same surname is not even sent to the AI."""
    org = n.get("type") == "org"
    pats = set()
    for form in [n["name"]] + list(n.get("variants") or []):
        words = [w for w in re.findall(r"[\w\-]+", form) if len(w) >= 2]
        if not words:
            continue
        if org:
            key = words[0] if len(words[0]) >= 3 else form.strip()
            pats.add(re.escape(key[:-1] if len(key) > 5 else key))
        elif len(words) == 1:
            continue  # a surname alone matches too many other people
        else:
            f, l = re.escape(words[0][:-1] if len(words[0]) > 4 else words[0]), re.escape(words[-1][:-1] if len(words[-1]) > 5 else words[-1])
            pats.add(rf"{f}\w*\s+(?:[\w\-]+\s+)?{l}")      # Էդգար (Արմենի) Ղազարյան
            pats.add(rf"{l}\w*\s+{f}")                      # Ղազարյան Էդգար
            pats.add(rf"{re.escape(words[0][0])}\.\s*{l}")    # Է. Ղազարյան
    if not pats:
        return None
    return re.compile(r"(?<![\w])(?:" + "|".join(sorted(pats, key=len, reverse=True)) + ")", re.I)


def enrich_names(s):
    """Fix obvious typos and add Latin/Russian spellings, once, when a sign-up is approved."""
    names = s["names"]
    if not AI_KEY or all(n.get("variants") for n in names):
        return names
    prompt = ("For each Armenian public figure or organization below, return how Russian and English media spell the full name "
              "(first name and surname for people). Never change, correct or replace the name itself. "
              "Give only real spellings or transliterations of the same name, never translations of its parts or guesses. "
              "Reply ONLY with a JSON list in the same order: "
              '[{"name": "...", "variants": ["...", "..."]}]\n\n'
              + "\n".join(f"- {n['name']} ({'organization' if n.get('type') == 'org' else 'person'}) {n.get('details') or ''}" for n in names))
    try:
        r = requests.post("https://api.anthropic.com/v1/messages", timeout=60, headers={
            "x-api-key": AI_KEY, "anthropic-version": "2023-06-01", "content-type": "application/json"},
            json={"model": MODEL, "max_tokens": 800, "messages": [{"role": "user", "content": prompt}]})
        r.raise_for_status()
        txt = r.json()["content"][0]["text"]
        out = json.loads(txt[txt.find("["): txt.rfind("]") + 1])
        for n, o in zip(names, out):
            # keep the subscriber's own spelling; take only Latin/Cyrillic spellings of the full name
            # (the model once "corrected" Ռոմանոս into another first name, so Armenian rewrites are not trusted)
            need = 1 if n.get("type") == "org" else 2
            n["variants"] = [v.strip() for v in (o.get("variants") or []) if isinstance(v, str) and v.strip()
                             and not re.search(r"[\u0531-\u058F]", v) and len(v.split()) >= need][:8]
        sb_patch("signups", f"id=eq.{s['id']}", {"names": names})
    except (requests.RequestException, ValueError, KeyError, TypeError) as e:
        print("enrich failed", type(e).__name__)
    return names


def ai_check(name, article):
    global AI_DOWN
    if not AI_KEY or AI_DOWN:
        return None
    prompt = (f"Monitored {'organization' if name.get('type') == 'org' else 'person'}: {name['name']}"
              f"{' — ' + name['details'] if name.get('details') else ''}\n\nArticle title: {article['title']}\n"
              f"Article text: {article['body'][:3000]}\n\nIs this article about this exact {'organization' if name.get('type') == 'org' else 'person'} "
              "(not someone else with a similar name)? "
              + ("A person counts only if the article names THIS person: the same first name and surname in any language or spelling, "
                 "or an unambiguous reference such as their exact position. Someone with the same surname but another first name, "
                 "or a namesake from another field, is NOT relevant. " if name.get("type") != "org" else "")
              + "If you are not sure, answer relevant=false. Report accusations as claims, never as facts. Reply ONLY with JSON: "
              '{"relevant": true|false, "confidence": 0-100 (how sure you are it is this exact name), '
              '"role": "main"|"secondary"|"list" (main subject of the article / one of the actors / only listed or named in passing), '
              '"sentiment": "pos"|"neu"|"neg" (tone toward the monitored name), '
              '"summary": "1-2 sentence summary in Armenian of what the article says about them", '
              '"declaration": true|false (true only if the article is about their asset or interest declaration, property, '
              'real estate, cars, income, salary, wealth, business shares, gifts, or checks of these by the Corruption Prevention Commission), '
              '"flags": [] (warning signs about how THIS article is written, only if clearly present: '
              '"sensational" = the headline exaggerates or does not match the text, clickbait; '
              '"unsourced" = it makes accusations or factual claims with no named source, document or evidence; '
              '"opinion" = it is an opinion piece or column, not news reporting. Leave the list empty for ordinary reporting)}')
    for attempt in range(3):
        try:
            r = requests.post("https://api.anthropic.com/v1/messages", timeout=60, headers={
                "x-api-key": AI_KEY, "anthropic-version": "2023-06-01", "content-type": "application/json"},
                json={"model": MODEL, "max_tokens": 350, "messages": [{"role": "user", "content": prompt}]})
            if r.status_code in (400, 401, 403) and re.search(r"credit|billing|api-key|authentication|permission", r.text, re.I):
                AI_DOWN = f"{r.status_code}"
                return None
            r.raise_for_status()
            txt = r.json()["content"][0]["text"]
            return json.loads(txt[txt.find("{"): txt.rfind("}") + 1])
        except (requests.RequestException, ValueError, KeyError) as e:
            print("ai retry", type(e).__name__)
            time.sleep(3)
    return None


def recent_articles(hours):
    since = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()
    out = []
    for page in range(10):
        part = sb_get("articles", f"fetched_at=gte.{since}&select=id,title,body,url,source&order=id&limit=1000&offset={page * 1000}")
        out += part
        if len(part) < 1000:
            break
    return out


def match_signup(s, hours=26, arts=None):
    arts = arts if arts is not None else recent_articles(hours)
    since = (datetime.now(timezone.utc) - timedelta(hours=hours + 2)).isoformat()
    prev = sb_get("mentions", f"signup_id=eq.{s['id']}&created_at=gte.{since}&select=subject,article_id,relevant,sentiment,summary,role,confidence,topic,articles(title)&limit=10000")
    done = {(m["subject"], m["article_id"]) for m in prev}
    # same story already checked for this name (reprints, other sites) -> reuse the verdict, no second AI call
    seen = {}
    for m in prev:
        if m["relevant"] is not None:
            seen.setdefault(m["subject"], []).append((title_tokens((m.get("articles") or {}).get("title")), m))
    new = 0
    if True:
        for n in s["names"]:
            rx = name_regex(n)
            if not rx:
                continue
            for a in arts:
                if (n["name"], a["id"]) in done or not rx.search((a["title"] or "") + " " + (a["body"] or "")):
                    continue
                toks = title_tokens(a["title"])
                twin = next((m for t, m in seen.get(n["name"], []) if same_story(toks, t)), None)
                res = dict(twin) if twin else ai_check(n, a)
                conf = res.get("confidence") if res else None
                rel = bool(res["relevant"]) if res else None
                if rel and isinstance(conf, (int, float)) and conf < 50:
                    rel = False  # too unsure: keep it out of the subscriber's feed
                row = {"signup_id": s["id"], "subject": n["name"], "article_id": a["id"], "relevant": rel,
                       "sentiment": res.get("sentiment") if res else None,
                       "summary": (res.get("summary") or "")[:600] if res else None,
                       "role": res.get("role") if res and res.get("role") in ("main", "secondary", "list") else None,
                       "confidence": int(conf) if isinstance(conf, (int, float)) else None,
                       "topic": (res.get("topic") or ("decl" if res.get("declaration") is True else None)) if res else None,
                       "flags": [x for x in (res.get("flags") or []) if x in FLAGS] if res and isinstance(res.get("flags"), list) else []}
                sb_post("mentions", [row], upsert_on="signup_id,subject,article_id")
                if res:
                    seen.setdefault(n["name"], []).append((toks, row))
                new += 1
    return new


DECL_RX = re.compile(r"հայտարարագ|գույք|բնակարան|առանձնատուն|հողատարածք|եկամուտ|աշխատավարձ|ԿԿՀ|Կոռուպցիայի կանխարգելման|"
                     r"декларац|имуществ|недвижим|доход|квартир|declaration|property|assets|income|real estate", re.I)


def topic_backfill(days=30):
    """One-off: tag earlier relevant mentions about declarations / property (keyword filter, then a short AI check)."""
    since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    ms = sb_get("mentions", f"created_at=gte.{since}&relevant=is.true&topic=is.null&select=id,subject,articles(title,body)&limit=10000")
    tagged = 0
    for m in ms:
        a = m.get("articles") or {}
        text = (a.get("title") or "") + " " + (a.get("body") or "")
        if not DECL_RX.search(text) or not AI_KEY:
            continue
        prompt = (f"Person or organization: {m['subject']}\nArticle title: {a.get('title')}\nArticle text: {(a.get('body') or '')[:3000]}\n\n"
                  "Is this article about this name's asset or interest declaration, property, real estate, cars, income, salary, wealth, "
                  'business shares, gifts, or checks of these by the Corruption Prevention Commission? Reply ONLY with JSON: {"declaration": true|false}')
        try:
            r = requests.post("https://api.anthropic.com/v1/messages", timeout=60, headers={
                "x-api-key": AI_KEY, "anthropic-version": "2023-06-01", "content-type": "application/json"},
                json={"model": MODEL, "max_tokens": 30, "messages": [{"role": "user", "content": prompt}]})
            r.raise_for_status()
            txt = r.json()["content"][0]["text"]
            if json.loads(txt[txt.find("{"): txt.rfind("}") + 1]).get("declaration") is True:
                sb_patch("mentions", f"id=eq.{m['id']}", {"topic": "decl"})
                tagged += 1
        except (requests.RequestException, ValueError, KeyError) as e:
            print("topic check failed", type(e).__name__)
    print("declaration mentions tagged:", tagged, "of", len(ms))


def match_mentions():
    subs = sb_get("signups", "status=eq.approved&suspended=is.false&select=id,names")
    if not subs:
        return
    arts = recent_articles(26)
    print("new mentions:", sum(match_signup(s, 26, arts) for s in subs))
    if AI_DOWN:
        admin = setting("admin_chat_id")
        if admin and setting("ai_down_alert") != NOW.strftime("%Y-%m-%d"):
            tg(admin, f"AI-ն հասանելի չէ ({AI_DOWN})։ Հավանաբար Anthropic-ի բալանսը սպառվել է։ Հիշատակումները պահվում են առանց ամփոփման։")
            setting("ai_down_alert", NOW.strftime("%Y-%m-%d"))


STOP = {"հետ", "համար", "մասին", "որը", "նաև", "այդ", "այս", "իսկ", "բայց", "որոնք", "ինչպես", "что", "это", "для", "with", "from", "that"}


def title_tokens(t):
    return {w for w in re.findall(r"\w{4,}", (t or "").lower()) if w not in STOP}


def same_story(a, b):
    """Two titles tell the same story when most of their words match (reprints, rewrites, Telegram reposts)."""
    if len(a) < 3 or len(b) < 3:
        return False
    return len(a & b) / len(a | b) >= 0.5 or len(a & b) >= 0.7 * min(len(a), len(b))


def stories(ms):
    """Group mentions of one name into stories; the earliest mention leads each group."""
    groups = []
    for m in sorted(ms, key=lambda m: m["id"]):
        toks = title_tokens((m.get("articles") or {}).get("title"))
        for g in groups:
            if same_story(toks, g["toks"]):
                g["items"].append(m)
                break
        else:
            groups.append({"toks": toks, "items": [m]})
    return [g["items"] for g in groups]


def _ts(v):
    try:
        return datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    except ValueError:
        return None


def spread_note(g):
    """Who published a story first and how fast it spread to other outlets (from the articles' publication times)."""
    arts = [(m.get("articles") or {}) for m in g]
    arts = sorted((a for a in arts if _ts(a.get("published_at"))), key=lambda a: _ts(a["published_at"]))
    names = []
    for a in arts:
        n = src_name(a.get("source"))
        if n and n not in names:
            names.append(n)
    if len(names) < 2:
        return ""
    t0, t1 = _ts(arts[0]["published_at"]), _ts(arts[-1]["published_at"])
    hrs = (t1 - t0).total_seconds() / 3600
    span = "մեկ ժամվա ընթացքում" if hrs < 1 else f"{round(hrs)} ժամում" if hrs < 48 else f"{round(hrs / 24)} օրում"
    return f"Առաջինը՝ {names[0]} ({(t0 + timedelta(hours=4)).strftime('%d.%m %H:%M')}), ապա ևս {len(names) - 1} աղբյուր {span}"


_YT = None


_FN = None


def src_name(u):
    """Readable source name for messages: news.am, t.me/channel, YouTube · H1 NEWS, google-found site."""
    global _YT
    u = u or ""
    if u.startswith("youtube:"):
        if _YT is None:
            try:
                _YT = json.load(open(os.path.join(HERE, "sources.json"), encoding="utf-8")).get("youtube_names", {})
            except Exception:
                _YT = {}
        e = u[8:]
        return "YouTube · " + _YT.get(e, e.replace("user:", "").lstrip("@"))
    if u.startswith("news:"):
        return u[5:]
    if u.startswith("t.me/"):
        return u
    global _FN
    if _FN is None:
        try:
            _FN = {f["url"]: f["name"] for f in json.load(open(os.path.join(HERE, "sources.json"), encoding="utf-8")).get("foreign", [])}
        except Exception:
            _FN = {}
    if u in _FN:
        return _FN[u]
    return re.sub(r"^(https?://)?(www\.)?", "", u).split("/")[0]


def quiet_now():
    h = (datetime.now(timezone.utc) + timedelta(hours=4)).hour
    return h >= 23 or h < 8


# ---------- Web push (the installed personal page) ----------
def vapid_keys():
    """Push signing keys live in settings; made once by the engine itself, nobody handles them by hand."""
    priv = setting("vapid_private")
    if priv:
        return priv, setting("vapid_public")
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives import serialization
    k = ec.generate_private_key(ec.SECP256R1())
    b64 = lambda b: base64.urlsafe_b64encode(b).rstrip(b"=").decode()
    priv = b64(k.private_numbers().private_value.to_bytes(32, "big"))
    pub = b64(k.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint))
    setting("vapid_private", priv)
    setting("vapid_public", pub)
    return priv, pub


def push_subs():
    try:
        rows = sb_get("push_subs", "select=id,signup_id,endpoint,p256dh,auth")
    except Exception:
        return {}
    out = {}
    for r in rows:
        out.setdefault(r["signup_id"], []).append(r)
    return out


def send_push(rows, title, body, tag=None):
    if not rows:
        return
    try:
        from pywebpush import webpush, WebPushException
    except ImportError:
        print("pywebpush missing")
        return
    priv, _ = vapid_keys()
    data = json.dumps({"title": title, "body": body[:300], "url": f"{SITE}/cabinet.html", "tag": tag})
    for r in rows:
        try:
            webpush({"endpoint": r["endpoint"], "keys": {"p256dh": r["p256dh"], "auth": r["auth"]}}, data,
                    vapid_private_key=priv, vapid_claims={"sub": f"mailto:{MAIL_FROM}"}, ttl=86400)
        except WebPushException as e:
            code = getattr(getattr(e, "response", None), "status_code", None)
            if code in (404, 410):  # the device unsubscribed or the app was removed
                requests.delete(f"{SB}/push_subs?id=eq.{r['id']}", headers=SBH, timeout=20)
            else:
                print("push failed", code)
        except Exception as e:
            print("push error", type(e).__name__)


def instant_alerts():
    """After each collection run: tell subscribers about new stories right away, not only at 08:00.
    One message per subscriber per run; critical stories where they are the main subject, and stories
    spreading to 5+ sources, are marked urgent. Silent 23:00-08:00 (the morning digest covers the night)."""
    if quiet_now():
        return
    since = (datetime.now(timezone.utc) - timedelta(hours=3)).isoformat()
    ms = sb_get("mentions", f"created_at=gte.{since}&relevant=is.true&select=id,signup_id,subject,sentiment,role,alerted,summary,topic,flags,"
                            "articles(title,url,source,published_at)&order=id&limit=5000")
    if not ms:
        return
    subs = {s["id"]: s for s in sb_get("signups", "status=eq.approved&suspended=is.false&select=id,telegram_chat_id,notify,recipients")}
    pushes = push_subs()
    srcs = lambda g: {(m.get("articles") or {}).get("source") for m in g}
    for sid in {m["signup_id"] for m in ms}:
        s = subs.get(sid)
        mine = [m for m in ms if m["signup_id"] == sid]
        if not s or not (tg_chats(s) or pushes.get(sid)):
            continue
        if (s.get("notify") or {}).get("instant") is False:  # turned off: only the morning digest
            off = [str(m["id"]) for m in mine if not m["alerted"]]
            if off:
                sb_patch("mentions", "id=in.(" + ",".join(off) + ")", {"alerted": True})
            continue
        urgent, fresh, done = [], [], []
        for subject in {m["subject"] for m in mine}:
            for g in stories([m for m in mine if m["subject"] == subject]):
                old = [m for m in g if m["alerted"]]
                new = [m for m in g if not m["alerted"]]
                if not new:
                    continue
                done += new
                hot = any(m["sentiment"] == "neg" and m["role"] == "main" for m in new) and \
                    not any(m["sentiment"] == "neg" and m["role"] == "main" for m in old)
                spread = len(srcs(g)) >= 5 and len(srcs(old)) < 5
                decl = any(m.get("topic") == "decl" for m in new) and not any(m.get("topic") == "decl" for m in old)
                if decl or hot or spread:
                    urgent.append((subject, g, "Հայտարարագիր և գույք" + (" · քննադատական" if hot else "") if decl else
                                   "Քննադատական նյութ, որտեղ Դուք հիմնական թեման եք" if hot else f"Նյութը տարածվում է՝ {len(srcs(g))} աղբյուր"))
                elif not old:
                    fresh.append((subject, g, ""))
        lines = []
        for subject, g, why in urgent + fresh:
            lead = next((m for m in g if m["sentiment"] == "neg" and m["role"] == "main"), g[0])
            a = lead.get("articles") or {}
            more = len(srcs(g)) - 1
            lines.append(("🔴 <b>Շտապ</b> · " if why else "") + f"<b>{html.escape(subject)}</b> · {SENT.get(lead['sentiment'], '')}"
                         + (f"\n{why}" if why else "")
                         + f"\n<a href=\"{html.escape(a.get('url', ''))}\">{html.escape((a.get('title') or '')[:200])}</a>"
                         + (f" <i>+{more} աղբյուր</i>" if more > 0 else "")
                         + (f"\n{html.escape(lead['summary'])}" if lead.get("summary") else "")
                         + (f"\n<i>{flag_note(lead)}</i>" if flag_note(lead) else "")
                         + (f"\n<i>{html.escape(spread_note(g))}</i>" if spread_note(g) else ""))
        if lines:
            head = "<b>MamulAI · Նոր հիշատակում</b>" if len(lines) == 1 else f"<b>MamulAI · {len(lines)} նոր հիշատակում</b>"
            msg = (head + "\n\n" + "\n\n".join(lines[:10])
               + (f"\n\n…և ևս {len(lines) - 10}՝ https://mamulai.am/cabinet.html" if len(lines) > 10 else "")
               + "\n\nԱնջատել այս ծանուցումները՝ /alerts off")
            for c in tg_chats(s):
                tg(c, msg)
            subject, g, why = (urgent + fresh)[0]
            a = (g[0].get("articles") or {})
            send_push(pushes.get(sid), ("Շտապ · Հայտարարագիր · " if why.startswith("Հայտարարագիր") else "Շտապ · " if why else "") + subject + (f" · ևս {len(lines) - 1} նյութ" if len(lines) > 1 else ""),
                      a.get("title") or "Նոր հիշատակում", tag=f"alert-{sid}")
        if done:
            sb_patch("mentions", "id=in.(" + ",".join(str(m["id"]) for m in done) + ")", {"alerted": True})


def spike_alerts():
    """Crisis signal: tell a subscriber when mentions of them suddenly jump far above their usual level.
    Last 6 hours vs the average 6-hour window of the previous 14 days; at most once a day per subscriber."""
    if quiet_now():
        return
    now = datetime.now(timezone.utc)
    ms = sb_get("mentions", f"created_at=gte.{(now - timedelta(days=14, hours=6)).isoformat()}&relevant=is.true"
                            "&select=signup_id,subject,created_at,articles(title,url,source)&order=id&limit=20000")
    if not ms:
        return
    subs = {s["id"]: s for s in sb_get("signups", "status=eq.approved&suspended=is.false&select=id,telegram_chat_id,notify,recipients")}
    pushes = push_subs()
    cut = now - timedelta(hours=6)
    for sid in {m["signup_id"] for m in ms}:
        s = subs.get(sid)
        if not s or not (tg_chats(s) or pushes.get(sid)) or (s.get("notify") or {}).get("instant") is False:
            continue
        recent = [m for m in ms if m["signup_id"] == sid and (_ts(m["created_at"]) or now) >= cut]
        base = sum(1 for m in ms if m["signup_id"] == sid and (_ts(m["created_at"]) or now) < cut) / 56  # 14 days = 56 windows
        n = len(recent)
        if n < 6 or n < 3 * base + 3:
            continue
        last = setting(f"spike_{sid}")
        if last and now.timestamp() - float(last) < 86400:
            continue
        top = Counter(src_name((m.get("articles") or {}).get("source")) for m in recent).most_common(3)
        lead = max(stories(recent), key=len)
        a = lead[0].get("articles") or {}
        msg = ("📈 <b>MamulAI · Հիշատակումների կտրուկ աճ</b>\n\n"
               f"Վերջին 6 ժամում Ձեր մասին գտնվել է <b>{n}</b> հիշատակում, մինչդեռ սովորաբար 6 ժամում լինում է մոտ {max(1, round(base))}։\n\n"
               + "Ամենաշատը գրում են՝ " + ", ".join(f"{html.escape(k)} ({v})" for k, v in top if k) + "\n"
               + f"Ամենատարածված թեման՝ <a href=\"{html.escape(a.get('url', ''))}\">{html.escape((a.get('title') or '')[:200])}</a>"
               + (f" ({len(lead)} հիշատակում)" if len(lead) > 1 else "")
               + "\n\nԲոլոր նյութերը՝ https://mamulai.am/cabinet.html")
        for c in tg_chats(s):
            tg(c, msg)
        send_push(pushes.get(sid), "Հիշատակումների կտրուկ աճ", f"{n} հիշատակում վերջին 6 ժամում", tag=f"spike-{sid}")
        setting(f"spike_{sid}", now.timestamp())
        print("spike alert", sid, n, round(base, 1))


# ---------- Email (Brevo) ----------
MAIL_FROM = os.environ.get("MAIL_FROM", "info@mamulai.am")
SITE = "https://mamulai.am"


EMAIL_WARN = 250  # Brevo free plan: 300 emails a day


def count_email():
    """Daily count of sent emails; the admin gets one Telegram note when it nears the free-plan limit."""
    try:
        day = datetime.now(timezone.utc).date().isoformat()
        d, _, n = (setting("email_count") or "").partition(":")
        n = int(n) + 1 if d == day and n.isdigit() else 1
        setting("email_count", f"{day}:{n}")
        if n >= EMAIL_WARN and setting("email_warned") != day:
            setting("email_warned", day)
            tg(setting("admin_chat_id"), f"<b>Email-ի սահմանաչափ</b>\nԱյսօր ուղարկվել է {n} նամակ։ Brevo-ի անվճար պլանը թույլ է տալիս օրական 300։ "
               "Ժամանակն է անցնել Starter պլանի, թե չէ օրվա վերջին նամակները չեն ուղարկվի։")
    except Exception as e:  # counting must never block sending
        print("email count failed", type(e).__name__)


def send_email(to, subject, html_body, text_body, attachments=None):
    key = (os.environ.get("BREVO_API_KEY") or "").strip()  # a pasted secret often carries a trailing newline
    if not key or not to:
        return False
    payload = {"sender": {"name": "MamulAI", "email": MAIL_FROM}, "to": [{"email": to}],
               "subject": subject, "htmlContent": html_body, "textContent": text_body,
               "headers": {"List-Unsubscribe": f"<{SITE}/cabinet.html>"},
               **({"attachment": [{"name": n, "content": base64.b64encode(d).decode()} for n, d in attachments]}
                  if attachments else {})}
    # up to 3 tries, but only when the email surely did not go out (no connection, rate limit, Brevo server error);
    # a timeout may mean it was sent, so it is not retried and nobody gets the same email twice
    for attempt in range(3):
        try:
            r = requests.post("https://api.brevo.com/v3/smtp/email", timeout=30, json=payload,
                              headers={"api-key": key, "Content-Type": "application/json", "accept": "application/json"})
        except requests.ConnectionError as e:
            print("email retry", type(e).__name__)
            time.sleep(5 * (attempt + 1))
            continue
        except (requests.RequestException, ValueError) as e:
            print("email failed", type(e).__name__)
            return False
        if r.ok:
            count_email()
            return True
        print("email error", r.status_code)
        if r.status_code != 429 and r.status_code < 500:
            return False
        time.sleep(5 * (attempt + 1))
    return False


TONE_COLOR = {"pos": "#11804a", "neg": "#e0372b", "neu": "#2153e0"}


def email_digest(s, sections, date):
    """sections: [(name, counts_line, [(tone, title, url, more, summary), ...], extra)]"""
    blocks, text = [], [f"MamulAI · Մամուլը Ձեր մասին · {date}", ""]
    for name, counts, items, extra in sections:
        rows = "".join(
            f'<tr><td style="padding:10px 0;border-top:1px solid #e4e2db">'
            f'<span style="font-size:12px;font-weight:700;color:{TONE_COLOR.get(t, "#5f5f5f")}">{html.escape(SENT.get(t, "Չստուգված"))}</span>'
            f'<div style="font-size:16px;font-weight:600;margin:3px 0"><a href="{html.escape(u)}" style="color:#111;text-decoration:none">{html.escape(ti)}</a>'
            + (f' <span style="font-size:12px;color:#5f5f5f;font-weight:400">+{more} աղբյուր</span>' if more else "") + "</div>"
            + (f'<div style="font-size:14px;color:#333">{html.escape(sm)}</div>' if sm else "") + "</td></tr>"
            for t, ti, u, more, sm in items)
        blocks.append(f'<h2 style="font:800 20px Georgia,serif;margin:26px 0 4px">{html.escape(name)}</h2>'
                      f'<div style="font-size:13px;color:#5f5f5f;margin-bottom:6px">{html.escape(counts)}</div>'
                      + (f'<table width="100%" cellspacing="0" cellpadding="0">{rows}</table>' if rows else
                         '<div style="font-size:14px;color:#5f5f5f">Նոր հիշատակում չկա։</div>')
                      + (f'<div style="font-size:13px;color:#5f5f5f;margin-top:6px">{html.escape(extra)}</div>' if extra else ""))
        text += [f"{name} — {counts}"] + [f"• [{SENT.get(t, '—')}] {ti} {u}" + (f"\n  {sm}" if sm else "") for t, ti, u, more, sm in items] + [""]
    body = (f'<div style="background:#f6f5f1;padding:24px 12px;font-family:Arial,sans-serif;color:#111">'
            f'<div style="max-width:620px;margin:0 auto;background:#fff;border:1px solid #e4e2db;border-radius:14px;padding:24px">'
            f'<div style="font:800 22px Georgia,serif"><span style="background:#ffdf2e;padding:1px 7px">Մամուլ</span> AI</div>'
            f'<div style="font-size:13px;color:#5f5f5f;margin-top:6px">Մամուլը Ձեր մասին · {date}</div>{"".join(blocks)}'
            # button as a one-cell table: mail apps (Gmail on phones) break a padded inline link across lines
            f'<table role="presentation" cellpadding="0" cellspacing="0" border="0" style="margin-top:26px"><tr>'
            f'<td style="background:#ffdf2e;border:1px solid #111;border-radius:999px">'
            f'<a href="{SITE}/cabinet.html" style="display:inline-block;padding:11px 20px;color:#111;text-decoration:none;'
            f'font-weight:700;font-size:15px;line-height:20px">Բացել անձնական էջը</a></td></tr></table>'
            f'<p style="font-size:12px;color:#888;margin-top:20px">Այս նամակը ստանում եք, որովհետև բաժանորդագրված եք MamulAI-ին։ '
            f'Email-ով ամփոփումներն անջատելու համար բացեք <a href="{SITE}/cabinet.html" style="color:#888">անձնական էջի</a> կարգավորումները։</p></div></div>')
    text.append(f"Բոլոր նյութերը՝ {SITE}/cabinet.html")
    return body, "\n".join(text)


# ---------- Morning digest ----------
def digest(force=False):
    """08:00 Yerevan, once a day. The bot worker and the cron fallback share these settings:
    digest_done keeps who already got today's digest, so a run that stops halfway is finished by the next one;
    digest_lock stops two runs at once; after 3 tries a failing subscriber is left for the admin."""
    now = datetime.now(timezone.utc)
    today = (now + timedelta(hours=4)).strftime("%Y-%m-%d")
    if not force and setting("digest_sent") == today:
        return
    lock = setting("digest_lock") or ""
    if not force and lock and now.timestamp() - float(lock) < 900:
        return  # another run is sending right now
    setting("digest_lock", now.timestamp())
    d, _, n = (setting("digest_tries") or "").partition(":")
    tries = int(n) + 1 if d == today and n.isdigit() else 1
    setting("digest_tries", f"{today}:{tries}")
    d, _, ids = (setting("digest_done") or "").partition(":")
    done = set(ids.split(",")) - {""} if d == today and not force else set()
    pushes = push_subs()
    failed = []
    for s in sb_get("signups", "status=eq.approved&suspended=is.false&select=id,username,telegram_chat_id,email,names,notify,recipients"):
        if str(s["id"]) in done:
            continue
        try:
            send_digest(s, hours=26, email=True)
            send_push(pushes.get(s["id"]), "MamulAI · Առավոտյան ամփոփում", "Երեկվա հիշատակումները պատրաստ են։ Բացեք՝ մանրամասները տեսնելու համար։", tag="digest")
            done.add(str(s["id"]))
            setting("digest_done", f"{today}:{','.join(sorted(done))}")
        except Exception as e:
            print("digest failed", s["id"], type(e).__name__)
            failed.append(s.get("username") or str(s["id"]))
    if not failed or tries >= 3:
        setting("digest_sent", today)
        if failed:
            tg(setting("admin_chat_id"), "<b>Ամփոփումը չհասավ</b>\n3 փորձից հետո այսօրվա ամփոփումը չուղարկվեց՝ " + ", ".join(failed) + "։")
        setting("digest_lock", "0")
    # otherwise the lock stays, so the next try comes about 15 minutes later


def send_digest(s, hours=26, only_unsent=True, email=False, telegram=True, mark=True):
    want_mail = email and mail_to(s) and (s.get("notify") or {}).get("email") is not False
    if not tg_chats(s) and not want_mail:
        return
    since = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()
    ms = sb_get("mentions", f"signup_id=eq.{s['id']}{'&sent=eq.false' if only_unsent else ''}&created_at=gte.{since}&or=(relevant.is.true,relevant.is.null)"
                            "&select=id,subject,sentiment,summary,role,topic,flags,articles(title,url,source,published_at)&order=id")
    date = (datetime.now(timezone.utc) + timedelta(hours=4)).strftime("%d.%m.%Y")
    lines = [f"<b>MamulAI · Մամուլը Ձեր մասին</b>\n{date}"]
    sections, decl = [], []
    for n in s["names"]:
        mine = [m for m in ms if m["subject"] == n["name"]]
        groups = stories(mine)
        # main-subject and critical stories first, then the widest-spread
        groups.sort(key=lambda g: (-any(m["role"] == "main" for m in g), -any(m["sentiment"] == "neg" for m in g), -len(g)))
        for g in groups:
            if any(m.get("topic") == "decl" for m in g):
                a = g[0].get("articles") or {}
                more = len({src_name((x.get("articles") or {}).get("source")) for x in g[1:]} - {src_name(a.get("source"))})
                decl.append((g[0]["sentiment"], f"{n['name']} · " + (a.get("title") or "")[:150], a.get("url", ""), more, g[0].get("summary") or ""))
        c = {k: sum(1 for g in groups if g[0]["sentiment"] == k) for k in SENT}
        counts = f"{len(groups)} նյութ" + ("՝ " + " · ".join(f"{SENT[k]} {c[k]}" for k in SENT if c[k]) if groups else "")
        lines.append(f"\n<b>{html.escape(n['name'])}</b>՝ {counts}")
        items = []
        for g in groups[:12]:
            m = g[0]
            a = m.get("articles") or {}
            more = len({src_name((x.get("articles") or {}).get("source")) for x in g[1:]} - {src_name(a.get("source"))})
            note = " · ".join(x for x in (flag_note(m), spread_note(g)) if x)
            items.append((m["sentiment"], (a.get("title") or "")[:160], a.get("url", ""), more, ((note + " · ") if note else "") + (m.get("summary") or "")))
            lines.append(f"• [{SENT.get(m['sentiment'], 'Չստուգված')}] <a href=\"{html.escape(a.get('url', ''))}\">{html.escape((a.get('title') or '')[:140])}</a>"
                         + (f" <i>+{more} աղբյուր</i>" if more else "")
                         + (f"\n  {html.escape(m['summary'])}" if m.get("summary") else "")
                         + (f"\n  <i>{flag_note(m)}</i>" if flag_note(m) else "")
                         + (f"\n  <i>{html.escape(spread_note(g))}</i>" if spread_note(g) else ""))
        extra = f"…և ևս {len(groups) - 12} նյութ" if len(groups) > 12 else ""
        if extra:
            lines.append(extra)
        sections.append((n["name"], counts, items, extra))
    if decl:  # asset-declaration stories lead the digest, in their own section
        dl = [f"\n🏠 <b>Հայտարարագիր և գույք</b>՝ {len(decl)} նյութ"] + [
            f"• [{SENT.get(t, 'Չստուգված')}] <a href=\"{html.escape(u)}\">{html.escape(ti)}</a>" + (f" <i>+{mo} աղբյուր</i>" if mo else "")
            + (f"\n  {html.escape(sm)}" if sm else "") for t, ti, u, mo, sm in decl[:10]]
        lines[1:1] = dl
        sections.insert(0, ("Հայտարարագիր և գույք", f"{len(decl)} նյութ", decl[:10], ""))
    delivered = 0
    if telegram:
        for c in tg_chats(s):
            delivered += bool(tg(c, "\n".join(lines)))
    if want_mail:
        total = sum(len(sec[2]) for sec in sections[1 if decl else 0:])
        body, text = email_digest(s, sections, date)
        for to in mail_to(s):
            send_email(to, f"MamulAI · {date} · " + (f"{total} նյութ Ձեր մասին" if total else "նոր հիշատակում չկա"), body, text)
    if telegram and tg_chats(s) and not delivered:
        print("digest: telegram not delivered for", s["id"])
        tg(setting("admin_chat_id"), f"<b>Telegram ամփոփումը չհասավ</b>\n{html.escape(s.get('username') or str(s['id']))}։ Ստուգեք GitHub Actions-ի մատյանը։")
        return  # keep the mentions unsent so the next digest includes them
    if ms and mark:
        sb_patch("mentions", "id=in.(" + ",".join(str(m["id"]) for m in ms) + ")", {"sent": True, "alerted": True})


# ---------- Weekly report and scheduled checks ----------
def week_pdf_entry(name, cur, prev, now):
    """Numbers for one name in the weekly PDF; a story counts on the Yerevan date of its first mention."""
    yt = lambda m: (datetime.fromisoformat(m["created_at"].replace("Z", "+00:00")) + timedelta(hours=4)).date()
    today = (now + timedelta(hours=4)).date()
    dates = [today - timedelta(days=k) for k in range(6, -1, -1)]
    first = lambda g: min(yt(m) for m in g)
    cnt = {}
    for g in cur + prev:
        cnt[first(g)] = cnt.get(first(g), 0) + 1
    srcs = {}
    for g in cur:
        for m in g:
            k = src_name((m.get("articles") or {}).get("source"))
            srcs[k] = srcs.get(k, 0) + 1
    top = sorted(cur, key=lambda g: (-any(m.get("topic") == "decl" for m in g), -any(m["role"] == "main" for m in g),
                                     -any(m["sentiment"] == "neg" for m in g), -len(g)))
    return {"name": name, "cur": len(cur), "prev": len(prev),
            "days": [(d.strftime("%d.%m"), cnt.get(d, 0), cnt.get(d - timedelta(days=7), 0)) for d in dates],
            "tone": {k: sum(1 for g in cur if g[0]["sentiment"] == k) for k in SENT},
            "sources": sorted(srcs.items(), key=lambda x: -x[1])[:6],
            "decl": sum(1 for g in cur if any(m.get("topic") == "decl" for m in g)),
            "stories": [(g[0]["sentiment"], (g[0].get("articles") or {}).get("title") or "", (g[0].get("articles") or {}).get("url") or "",
                         len(g), g[0].get("summary") or "", any(m.get("topic") == "decl" for m in g)) for g in top[:6]]}


def weekly(only=None):
    """Monday morning: the week in numbers per name, compared with the week before, plus the stories that mattered."""
    now = datetime.now(timezone.utc)
    w1, w2 = (now - timedelta(days=7)).isoformat(), (now - timedelta(days=14)).isoformat()
    for s in sb_get("signups", "status=eq.approved&suspended=is.false&select=id,username,email,telegram_chat_id,names,notify,recipients"
                    + (f"&id=eq.{only}" if only else "")):
        if not tg_chats(s) and not mail_to(s):
            continue
        pdf_names = []
        ms = sb_get("mentions", f"signup_id=eq.{s['id']}&created_at=gte.{w2}&relevant=is.true"
                                "&select=id,subject,sentiment,role,summary,topic,created_at,articles(title,url,source)&order=id&limit=10000")
        start = (now + timedelta(hours=4) - timedelta(days=7)).strftime("%d.%m")
        lines = [f"<b>MamulAI · Շաբաթվա ամփոփում</b>\n{start}–{(now + timedelta(hours=4)).strftime('%d.%m.%Y')}"]
        for n in s["names"]:
            mine = [m for m in ms if m["subject"] == n["name"]]
            cur = stories([m for m in mine if m["created_at"] >= w1])
            prev = stories([m for m in mine if m["created_at"] < w1])
            diff = len(cur) - len(prev)
            trend = "նույնքան, որքան նախորդ շաբաթ" if not diff else f"{'+' if diff > 0 else ''}{diff} նախորդ շաբաթվա համեմատ"
            lines.append(f"\n<b>{html.escape(n['name'])}</b>՝ {len(cur)} նյութ ({trend})")
            pdf_names.append(week_pdf_entry(n["name"], cur, prev, now))
            if not cur:
                continue
            c = {k: sum(1 for g in cur if g[0]["sentiment"] == k) for k in SENT}
            lines.append(" · ".join(f"{SENT[k]} {c[k]}" for k in SENT if c[k]))
            srcs = {}
            for g in cur:
                for m in g:
                    k = src_name((m.get("articles") or {}).get("source"))
                    srcs[k] = srcs.get(k, 0) + 1
            top = sorted(srcs.items(), key=lambda x: -x[1])[:5]
            lines.append("Ամենաակտիվ աղբյուրները՝ " + ", ".join(f"{html.escape(k)} ({v})" for k, v in top))
            cur.sort(key=lambda g: (-any(m["role"] == "main" for m in g), -any(m["sentiment"] == "neg" for m in g), -len(g)))
            for g in cur[:5]:
                m, a = g[0], g[0].get("articles") or {}
                lines.append(f"• [{SENT.get(m['sentiment'], '—')}] <a href=\"{html.escape(a.get('url', ''))}\">{html.escape((a.get('title') or '')[:140])}</a>"
                             + (f" <i>{len(g)} աղբյուր</i>" if len(g) > 1 else ""))
        lines.append("\nԲոլոր նյութերը՝ https://mamulai.am/cabinet.html")
        period = f"{start}–{(now + timedelta(hours=4)).strftime('%d.%m.%Y')}"
        try:
            from report import build_pdf
            pdf = build_pdf(s.get("username") or "", period, pdf_names)
        except Exception as e:  # the text summary still goes out
            print("weekly pdf failed", s["id"], type(e).__name__, e)
            pdf = None
        fname = f"MamulAI-{(now + timedelta(hours=4)).strftime('%Y-%m-%d')}.pdf"
        for c in tg_chats(s):
            tg(c, "\n".join(lines))
            if pdf:
                tg_doc(c, fname, pdf, "Շաբաթական հաշվետվությունը՝ գրաֆիկներով (PDF)")
        if pdf and (s.get("notify") or {}).get("email") is not False:
            for to in mail_to(s):
                send_email(to, f"MamulAI · Շաբաթական հաշվետվություն · {period}",
                           f"<p>Բարև Ձեզ,</p><p>Կցված է MamulAI-ի շաբաթական հաշվետվությունը ({period})՝ գրաֆիկներով։</p>"
                           f"<p>Բոլոր նյութերը՝ <a href=\"{SITE}/cabinet.html\">{SITE}/cabinet.html</a></p>",
                           f"Կցված է MamulAI-ի շաբաթական հաշվետվությունը ({period})։ Բոլոր նյութերը՝ {SITE}/cabinet.html",
                           attachments=[(fname, pdf)])


def silent_sources():
    """Tell the admin once a day which sources gave nothing in 24 hours."""
    src = json.load(open(os.path.join(HERE, "sources.json"), encoding="utf-8"))
    names = src["sites"] + ["t.me/" + c for c in src.get("telegram", [])] + ["youtube:" + y for y in src.get("youtube", [])]
    since = (datetime.now(timezone.utc) - timedelta(hours=24)).isoformat()
    seen, off = set(), 0
    while True:
        rows = sb_get("articles", f"fetched_at=gte.{since}&select=source&order=id&limit=1000&offset={off}")
        seen |= {r["source"] for r in rows}
        if len(rows) < 1000:
            break
        off += 1000
    dead = [n for n in names if n not in seen]
    if dead:
        tg(setting("admin_chat_id"), f"<b>Աղբյուրներ առանց նյութի 24 ժամում՝ {len(dead)} / {len(names)}</b>\n"
           + "\n".join("• " + html.escape(src_name(d)) for d in dead[:40])
           + "\n\nՄանրամասն՝ https://mamulai.am/admin.html → Աղբյուրներ")


# ---------- Trial / payment deadline ----------
GRACE_DAYS = 3
PAY_HELP = "Վճարման մանրամասները՝ https://mamulai.am/cabinet.html → Կարգավորումներ → Վճարում, կամ գրեք /contact"
_access_at = [0.0]


def check_access(force=False):
    """Access runs to the later of paid_until / trial_until. Reminder 2 days before, a notice the day after,
    suspension after 3 days of grace; restored automatically when the admin extends the trial or marks payment.
    access_note remembers which notice went out for which end date, so each is sent once."""
    if not force and time.time() - _access_at[0] < 600:
        return
    _access_at[0] = time.time()
    today = (datetime.now(timezone.utc) + timedelta(hours=4)).date()
    daytime = 10 <= (datetime.now(timezone.utc) + timedelta(hours=4)).hour < 21
    admin = setting("admin_chat_id")
    for s in sb_get("signups", "status=eq.approved&activated_at=not.is.null&select=id,username,email,telegram_chat_id,paid_until,trial_until,suspended,access_note"):
        ends = [d for d in (s.get("paid_until"), s.get("trial_until")) if d]
        if not ends:
            continue
        end = max(datetime.strptime(d[:10], "%Y-%m-%d").date() for d in ends)
        left, paid = (end - today).days, bool(s.get("paid_until")) and s["paid_until"][:10] == end.isoformat()
        kind = "Վճարված ժամկետն" if paid else "Փորձաշրջանն"
        who = f"#{s['id']} ({html.escape(s.get('username') or '')})"
        date = end.strftime("%d.%m.%Y")
        note = lambda k: f"{k}:{end.isoformat()}"

        def tell(subject, text):
            tg(s.get("telegram_chat_id"), text)
            if s.get("email"):
                send_email(s["email"], subject, "<p>" + text.replace("\n", "<br>") + "</p>", text)

        if s.get("suspended") and left >= -GRACE_DAYS:  # extended or paid: resume
            sb_patch("signups", f"id=eq.{s['id']}", {"suspended": False, "access_note": note("resumed")})
            tell("MamulAI մոնիթորինգը վերականգնված է", f"Ձեր MamulAI մոնիթորինգը վերականգնված է՝ մինչև {date}։ Շնորհակալություն։")
            tg(admin, f"{who}՝ ծառայությունը վերականգնված է (մինչև {date})։")
        elif not s.get("suspended") and left < -GRACE_DAYS:
            sb_patch("signups", f"id=eq.{s['id']}", {"suspended": True, "access_note": note("suspended")})
            tell("MamulAI մոնիթորինգը դադարեցված է", f"{kind} ավարտվել է {date}-ին, և Ձեր MamulAI մոնիթորինգը դադարեցված է։\n"
                 f"Վճարումից հետո այն անմիջապես կվերականգնվի։\n{PAY_HELP}")
            tg(admin, f"<b>{who}՝ ծառայությունը դադարեցված է</b>. {kind.lower()} ավարտվել է {date}-ին։\n"
                      "Վերականգնելու համար ադմինի էջում լրացրեք «Վճարված մինչև» կամ սեղմեք «Փորձաշրջան +7 օր»։")
        elif not daytime or s.get("suspended"):
            continue
        elif 0 <= left <= 2 and s.get("access_note") != note("warn"):
            sb_patch("signups", f"id=eq.{s['id']}", {"access_note": note("warn")})
            tell("MamulAI. ժամկետը մոտենում է ավարտին", f"{kind} ավարտվում է {date}-ին"
                 + (f" ({left} օր)" if left else " (այսօր)") + "։ Որպեսզի մոնիթորինգը չընդհատվի, խնդրում ենք կատարել վճարումը։\n" + PAY_HELP)
            tg(admin, f"{who}՝ {kind.lower()} ավարտվում է {date}-ին։ Հիշեցումն ուղարկված է։")
        elif left < 0 and s.get("access_note") != note("ended"):
            sb_patch("signups", f"id=eq.{s['id']}", {"access_note": note("ended")})
            tell("MamulAI. ժամկետն ավարտվել է", f"{kind} ավարտվել է {date}-ին։ Մոնիթորինգը կշարունակվի ևս "
                 f"{GRACE_DAYS + left + 1} օր, որից հետո կդադարեցվի մինչև վճարումը։\n" + PAY_HELP)
            tg(admin, f"{who}՝ {kind.lower()} ավարտվել է {date}-ին, {GRACE_DAYS + left + 1} օրից կդադարեցվի։")


def scheduled():
    """Jobs the bot worker runs at fixed Yerevan times; settings remember what already ran."""
    yt = datetime.now(timezone.utc) + timedelta(hours=4)
    if yt.hour >= 8 and setting("digest_sent") != yt.strftime("%Y-%m-%d"):
        digest()
    week = yt.strftime("%G-W%V")
    if yt.weekday() == 0 and yt.hour >= 9 and setting("weekly_sent") != week:
        setting("weekly_sent", week)
        weekly()
    today = yt.strftime("%Y-%m-%d")
    if yt.hour >= 10 and setting("sources_checked") != today:
        setting("sources_checked", today)
        silent_sources()
    check_access()


if __name__ == "__main__" and len(sys.argv) > 1 and sys.argv[1] == "weeklytest":  # the weekly summary and PDF for signup #2 only
    weekly(only=2)
    sys.exit()

# ---------- health watch: the collector and the bot watch each other ----------
def watch(key, max_minutes, down_text, up_text):
    """Tell the admin once when a heartbeat is older than max_minutes, and once again when it is back."""
    beat = setting(key)
    if not beat:
        return
    late = (time.time() - float(beat)) / 60 > max_minutes
    state = setting(key + "_alert") or "up"
    if late and state != "down":
        setting(key + "_alert", "down")
        tg(setting("admin_chat_id"), down_text)
    elif not late and state == "down":
        setting(key + "_alert", "up")
        tg(setting("admin_chat_id"), up_text)


def watch_bot():
    watch("bot_alive", 20, "<b>Բոտը կանգնած է</b>\nԱվելի քան 20 րոպե բոտը չի աշխատում։ Բաժանորդների հրամանները և առավոտյան ամփոփումը կարող են ուշանալ։ "
          "Ստուգեք GitHub Actions-ում «MamulAI bot» գործարկումը։",
          "<b>Բոտը նորից աշխատում է</b>")


def watch_collect():
    watch("collect_ok", 90, "<b>Նյութերի հավաքումը կանգնած է</b>\nԱվելի քան 1.5 ժամ նոր նյութեր չեն հավաքվել։ "
          "Ստուգեք GitHub Actions-ում «MamulAI engine» գործարկումը։",
          "<b>Նյութերի հավաքումը նորից աշխատում է</b>")


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "collect"
    if mode == "collect":
        for step in (alert_new_signups, collect_articles, match_mentions, instant_alerts, spike_alerts):
            try:
                step()
            except Exception as e:  # keep the other steps running
                code = getattr(getattr(e, "response", None), "status_code", "")
                print(step.__name__, "failed:", type(e).__name__, code)
            else:
                if step is collect_articles:
                    setting("collect_ok", time.time())
        try:
            watch_bot()
        except Exception as e:
            print("watch failed", type(e).__name__)
    elif mode == "digest":
        digest()
    elif mode.startswith("resend"):  # resend:<id> - the last 26 hours again, Telegram only, nothing marked
        sid = mode.partition(":")[2]
        for s in sb_get("signups", f"id=eq.{int(sid)}&select=id,username,telegram_chat_id,email,names,notify,recipients"):
            send_digest(s, hours=26, only_unsent=False, email=False, mark=False)
            print("resent to", s["id"])
    elif mode == "weekly":
        weekly()
    elif mode == "geotest":  # Georgia pilot: read-only, nothing is written to the database
        mem = {}
        globals()["setting"] = lambda k, v=None: mem.get(k) if v is None else mem.__setitem__(k, v)
        src = json.load(open(os.path.join(HERE, "sources_ge.json"), encoding="utf-8"))
        since = NOW - timedelta(hours=24)
        counts = {}

        def take(kind, key, rows):
            counts[(kind, key)] = len(rows)
            return rows
        rows = []
        for site in src["sites"]:
            f = find_feed(site)
            try:
                rows += take("site" + ("" if f else " (scrape)"), site, read_feed(site, f, since) if f else scrape_site(site, since))
            except Exception as e:
                print("site failed", site, type(e).__name__); counts[("site", site)] = -1
        for ch in src["telegram"]:
            rows += take("telegram", ch, read_telegram(ch, since))
        for e in src["youtube"]:
            rows += take("youtube", e, read_youtube(e, youtube_feed(e), since))
        uniq = {r["url"]: r for r in rows}.values()
        print("\n===== GEORGIA TEST: last 24h =====")
        for (kind, key), n in sorted(counts.items(), key=lambda x: -x[1]):
            print(f"{n:5}  {kind:15} {key}")
        works = {k: sum(1 for (kk, _), n in counts.items() if kk.startswith(k) and n > 0) for k in ("site", "telegram", "youtube")}
        total = {k: sum(1 for (kk, _) in counts if kk.startswith(k)) for k in ("site", "telegram", "youtube")}
        print("working sources:", {k: f"{works[k]}/{total[k]}" for k in works}, "| items in 24h:", len(uniq))
        geo = sum(1 for r in uniq if re.search("[\u10D0-\u10FF]", r["title"] + r["body"]))
        print("items in Georgian script:", geo)
        for q in ["კობახიძე", "ივანიშვილი", "ქართული ოცნება", "საქართველოს ბანკი", "თიბისი", "პარლამენტ"]:
            print("items mentioning", q, ":", sum(1 for r in uniq if q in r["title"] + r["body"]))
        hits = [r for r in uniq if "კობახიძე" in r["title"] + r["body"]][:3]
        for r in hits:
            res = ai_check({"name": "ირაკლი კობახიძე", "type": "person"}, r)
            print("\nAI test:", r["url"], "\n ", r["title"][:120], "\n  ->", json.dumps(res, ensure_ascii=False))
    elif mode == "feedtest":  # read-only: how many items each Russian/international feed gives and keeps
        src = json.load(open(os.path.join(HERE, "sources.json"), encoding="utf-8"))
        since = NOW - timedelta(hours=36)
        res = []
        for f in src.get("foreign", []):
            try:
                rows, n = read_foreign(f, since, test=True)
            except Exception as e:
                rows, n = [], f"err {type(e).__name__}"
            res.append((f["url"], n, len(rows), rows[:2]))
        print("\n===== FOREIGN FEEDS: items in feed / kept (Armenia-related, 36h) =====")
        for url, n, k, sample in res:
            print(f"{str(n):>8} {k:4}  {url}")
            for r in sample:
                print("            -", r["title"][:110])
        print("working:", sum(1 for r in res if isinstance(r[1], int) and r[1] > 0), "/", len(res), "| kept:", sum(r[2] for r in res))
    elif mode == "sitetest":  # read-only: alternative ways to reach the sites that fail from GitHub
        T = {
         "lragir.am": (["https://www.lragir.am/", "https://lragir.am/", "https://www.lragir.am/feed/", "https://lragir.am/rss"], ["lragir", "lragiram", "lragir_am"]),
         "mediamax.am": (["https://mediamax.am/am/", "https://mediamax.am/am/rss/", "https://mediamax.am/rss/", "https://mediamax.am/am/news/"], ["mediamaxam", "mediamax_am", "mediamaxnews", "MediamaxArmenia"]),
         "yerevan.today": (["https://yerevan.today/", "https://yerevan.today/feed/", "https://www.yerevan.today/all/"], []),
         "galatv.am": (["https://www.galatv.am/", "https://galatv.am/", "https://www.galatv.am/feed/"], ["galatv", "galatvam", "galatv_am"]),
         "fip.am": (["https://fip.am/", "https://fip.am/feed/", "https://www.fip.am/"], ["fipam", "fip_am", "fipnews"]),
         "media.am": (["https://media.am/hy/", "https://media.am/hy/feed/", "https://media.am/feed/"], ["mediaam", "media_am", "mediaamhy"]),
         "parliament.am": (["https://www.parliament.am/news.php?lang=arm", "https://www.parliament.am/hy/news", "https://parliament.am/hy/news", "https://www.parliament.am/", "https://parliament.am/"], ["parliamentarmenia", "parliament_am", "NAofRA", "armparliament"]),
         "src.am": (["https://www.src.am/am/news", "https://www.src.am/hy/news", "https://src.am/hy/news", "https://www.src.am/", "https://src.am/"], ["src_am", "srcarmenia", "SRCArmenia", "petekamutner"]),
         "cba.am": (["https://www.cba.am/am/SitePages/pressreleases.aspx", "https://www.cba.am/hy/news", "https://www.cba.am/", "https://cba.am/"], ["centralbankofarmenia", "cbarmenia", "CBA_Armenia", "cba_am"]),
         "anticorruption.am": (["https://anticorruption.am/hy/news", "https://www.anticorruption.am/hy/news", "https://anticorruption.am/"], ["anticorruptionam", "CPC_Armenia", "cpcarmenia", "hakakorupcion"]),
         "vcs.am": (["https://vcs.am/am/news", "https://www.vcs.am/am/news", "https://vcs.am/"], ["vcs_am", "vcsarmenia", "VCSArmenia", "qnnchakan"]),
        }
        print("\n===== SITE TEST =====")
        for site, (urls, chans) in T.items():
            print("##", site)
            for u in urls:
                try:  # our normal, honest user agent only: a site that blocks us stays blocked
                    r = requests.get(u, headers=UA, timeout=20, allow_redirects=True)
                    ents = len(feedparser.parse(r.content).entries) if r.ok else 0
                    links = len(re.findall(r"<a\s", r.text)) if r.ok else 0
                    print(f"   {r.status_code} entries={ents:3} links={links:4} final={r.url[:90]}  <- {u}")
                except requests.RequestException as e:
                    print(f"   ERR {type(e).__name__}  <- {u}")
            for c in chans:
                try:
                    r = requests.get(f"https://t.me/s/{c}", headers=UA, timeout=20)
                    posts = r.text.count('class="tgme_widget_message ')
                    title = re.search(r'<meta property="og:title" content="([^"]*)"', r.text)
                    print(f"   tg @{c:22} posts={posts:3} title={title.group(1)[:60] if title else '-'}")
                except requests.RequestException as e:
                    print(f"   tg @{c} ERR {type(e).__name__}")
    elif mode == "topicfill":
        topic_backfill()
    elif mode == "mailtest":  # email only, last 24h, nothing marked as sent
        for s in sb_get("signups", "id=eq.2&select=id,telegram_chat_id,email,names,notify"):
            send_digest(s, hours=24, only_unsent=False, email=True, telegram=False, mark=False)
            print("mailtest sent to signup", s["id"])
    elif mode == "bot":  # long-polling worker: answers the bot within seconds, restarted by the schedule
        end = time.time() + 5.7 * 3600
        try:
            bot_setup()
        except requests.RequestException:
            pass
        beat = 0
        while time.time() < end:
            try:
                if time.time() - beat > 300:
                    setting("bot_alive", time.time())
                    watch_collect()
                    beat = time.time()
                handle_updates(wait=50)
                alert_new_signups()
                activate_pending()
                alert_name_changes()
                ensure_auth_users()
                scheduled()
            except Exception as e:
                print("bot loop:", type(e).__name__, getattr(getattr(e, "response", None), "status_code", ""))
                time.sleep(10)
