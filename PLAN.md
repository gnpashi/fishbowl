# Fishbowl / Agent Lab — תוכנית בנייה

**מבוסס על:** `SPEC.md` (סיכום אפיון v3, 7 בנובמבר 2026)
**סטטוס:** תוכנית בלבד. עדיין לא נכתב קוד.

---

## החלטות שהתקבלו (7 בנובמבר 2026)

| נושא | החלטה | השפעה על התוכנית |
|---|---|---|
| **מארח** | שרת ביתי עם Ubuntu Server | הסוכנים לא ירוצו ישירות על השרת, אלא ב-**VM ייעודית (KVM/libvirt) על השרת**, עם רשת שמבודדת מהרשת הביתית. ראו §6.1 ושלב 0. |
| **מודלים** | כרגע DeepSeek דרך base URL; בעתיד גם מודלים אחרים | ה-gateway מנתב לפי **טבלת ספקים** (`providers.yaml`) ולא קשור לספק אחד. ראו §1. |
| **מיקוד** | **עולם ניסויי** שבו סוכנים פועלים ועשויים להפתיע; מדידת ביצועים כיכולת משנית | שכבת התצפית, משאבים משותפים ואירועי עולם מוקדמים לפני מנוע ההערכה. ראו שלב 9. |
| **UI** | אין העדפה | נבחר **HTMX + Jinja2**: בלי build step, ו-SSE ללוג חי. |
| **כלים קיימים** | נבדקו (`docs/existing-tools.md`) | אין כלי שמכסה את הדרישות. בונים ליבה עצמאית, LiteLLM כספריית תרגום ספקים (לא לאכיפה), ורעיונות לניסויים מ-GlossoGen ו-Emergence World. |

---

## 0. עקרונות מנחים לתוכנית

1. **אבן הדרך הראשונה היא ניסוי ה-24 שעות** (SPEC §המלצות 1, v3 §3): סוכן אחד, קונטיינר אחד, gateway שאוכף תקציב, לוג אירועים וכפתור עצירה. כל השאר נבנה רק אחרי שזה עובד.
2. **כל שלב עובד מקצה לקצה** ונסגר עם טסט שמוכיח את זה, לפני שעוברים לשלב הבא.
3. **ארבעה עקרונות בלתי מתפשרים** (ייכנסו ל-`CLAUDE.md`):
   - כל האכיפה (תקציב, רשת, הרשאות, משאבים) חיצונית לסוכן.
   - כל פעולה נרשמת כ-event בטבלה append-only.
   - אין מפתחות API בתוך קונטיינרים.
   - כל יכולת ב-UI זמינה גם ב-API (ה-UI הוא לקוח של ה-API).
4. **שני משטחי API נפרדים** (v3 §4): API לסוכנים (מוגבל, נגיש רק מהרשת הפנימית) ו-API ניהולי (נגיש רק מהמארח). זה לא אותו שרת עם הרשאות שונות, אלא שני תהליכים/פורטים שונים.
5. **בניית "מנוע ניסויים", לא "מערכת אבולוציה"**. דורות, ברירה ותורשה נשארים מחוץ להיקף עד שלב מאוחר.

---

## 1. ארכיטקטורה

```
                    ┌──────────────── VM ייעודית ────────────────────────────┐
                    │                                                        │
  דפדפן ──► Admin API + UI (FastAPI, 127.0.0.1:8000 / SSH tunnel)            │
                    │      │                                                 │
                    │      ├── Experiment Manager (מכונת מצבים של runs)        │
                    │      ├── Runner (Docker SDK)  ──► יוצר/עוצר קונטיינרים  │
                    │      └── SQLite (events, ledger, configs)               │
                    │               ▲                                        │
                    │               │ (אותו DB, כתיבה דרך שכבת store אחת)      │
                    │      Agent Gateway (FastAPI, קונטיינר)                    │
                    │      ├── POST /v1/chat/completions  (LLM proxy + budget) │
                    │      ├── GET/POST /messages        (broker + ACL)        │
                    │      └── POST /report                                    │
                    │         │ רשת: lab-internal + egress לספק המודל בלבד       │
                    │         ▼                                              │
                    │  ┌────────────┐ ┌────────────┐                          │
                    │  │ agent-a    │ │ agent-b    │  רשת: lab-internal בלבד   │
                    │  │ (no keys)  │ │ (no keys)  │  (docker network --internal)
                    │  └────────────┘ └────────────┘                          │
                    └────────────────────────────────────────────────────────┘
```

### רכיבים

| רכיב | אחריות | טכנולוגיה |
|---|---|---|
| **Admin API** | CRUD לניסויים/סוכנים/קבוצות, start/pause/stop, שאילתות על events, ייצוא | FastAPI |
| **Web UI** | תצוגה מעל ה-Admin API; בהתחלה קריאה + כפתורי שליטה בלבד | Jinja2 + HTMX, SSE ללוג חי |
| **Experiment Manager** | מצבי run (`created → starting → running → paused → stopping → finished/failed/killed`), טיימרים, תנאי עצירה | Python (asyncio) בתוך תהליך ה-Admin |
| **Runner** | יצירת קונטיינר לכל סוכן עם מגבלות, עצירה, איסוף stdout, ניקוי | Docker SDK for Python |
| **Agent Gateway** | נקודת המגע היחידה של הסוכן: LLM proxy, הודעות, דיווח. מזהה סוכן לפי token | FastAPI + httpx, בקונטיינר נפרד |
| **Budget Ledger** | שריון → סגירה → שחרור, ברמת סוכן וברמת run | SQLite טרנזקציוני (`BEGIN IMMEDIATE`) |
| **Store** | שכבת גישה יחידה ל-DB; events append-only | SQLite (WAL) + SQL גולמי / SQLModel |
| **Minimal Agent** | לולאת model→bash→result, ללא תלות בקוד המעבדה | Python stdlib + httpx, Docker image משלו |
| **Evaluator** (שלב מאוחר) | הרצת מבחנים נסתרים על ארטיפקטים בקונטיינר נפרד | Python + pytest בקונטיינר |

### החלטות טכניות (ברירות מחדל, ניתן לשנות)

- **Python 3.12**, `uv` לניהול תלויות, `ruff` + `pytest`.
- **SQLite במצב WAL.** קובץ ה-DB נמצא על המארח, מחוץ לכל קונטיינר של סוכן. ה-gateway מקבל אותו ב-volume (הוא חלק מהמעבדה, לא מהסוכן).
- **ספקי מודלים:** הסוכן תמיד מדבר עם ה-gateway בפורמט OpenAI, ולא יודע מי הספק. ה-gateway ממפה שם מודל לספק דרך `providers.yaml`:
  ```yaml
  providers:
    deepseek:   {base_url: https://api.deepseek.com, key_env: DEEPSEEK_API_KEY}
    openrouter: {base_url: https://openrouter.ai/api/v1, key_env: OPENROUTER_API_KEY}  # בעתיד
  models:
    deepseek-flash: {provider: deepseek, upstream: <שם המודל אצל הספק>, price_in: ..., price_out: ..., max_output: ...}
  ```
  - הוספת מודל = שורה בקובץ, בלי שינוי בסוכן.
  - ספקים תואמי OpenAI (DeepSeek, OpenRouter, Qwen, vLLM/Ollama מקומי) עובדים ישירות.
  - ספקים עם API אחר (Anthropic, Gemini): מתרגמים דרך **LiteLLM כספרייה** בתוך ה-gateway. האכיפה והרישום נשארים שלנו.
  - המחירים נשמרים באותו קובץ, עם גרסה ותאריך, ונכנסים ל-snapshot של כל run.
  - לכל ניסוי יש רשימת מודלים מותרים; ה-gateway דוחה מודל שלא ברשימה.
- **זיהוי סוכן מול ה-gateway:** token אקראי לכל (run, agent), מוזרק כ-env לקונטיינר. הוא לא מפתח API לספק; הוא מזהה בלבד, וה-gateway מחליט מה מותר לו.
- **בידוד:** Docker בתוך VM ייעודית על השרת הביתי (§6.1). `gVisor (runsc)` כשכבה נוספת בשלב ההקשחה.

---

## 2. מודל הנתונים

### טבלת `events` (הלב של המערכת)

```sql
CREATE TABLE events (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,  -- סדר גלובלי
  ts            TEXT NOT NULL,                       -- ISO8601 UTC, ms
  experiment_id TEXT NOT NULL,
  run_id        TEXT NOT NULL,
  agent_id      TEXT,                                -- NULL לאירועי מערכת
  source        TEXT NOT NULL,                       -- 'system' | 'gateway' | 'runner' | 'agent'
  type          TEXT NOT NULL,                       -- ראו קטלוג
  payload       TEXT NOT NULL                        -- JSON
);
-- טריגרים שחוסמים UPDATE ו-DELETE
```

`source` מפריד בין **תצפית** (מה שהמערכת ראתה בעצמה: gateway, runner) לבין **דיווח** (מה שהסוכן טוען דרך `/report`). זה עונה ישירות על v3 §5.

**קטלוג אירועים ראשוני:**

| type | source | payload עיקרי |
|---|---|---|
| `run.state_changed` | system | from, to, reason |
| `agent.container_started` / `_exited` | runner | container_id, image digest, exit_code |
| `agent.resource_sample` | runner | cpu, mem, pids (כל N שניות) |
| `llm.request` | gateway | model, messages (מלא), max_tokens, reserved_usd |
| `llm.response` | gateway | content, usage, actual_usd, latency_ms |
| `llm.rejected` | gateway | reason (`budget`, `model_not_allowed`, `rate`) |
| `message.sent` | gateway | from, channel, to, body |
| `message.rejected` | gateway | from, target, reason |
| `message.delivered` | gateway | message_id, recipient |
| `agent.report` | agent | kind (`progress`/`status`/`artifact`/`note`), data |
| `agent.tool_call` | agent | command, exit_code, stdout/stderr (קטוע) |
| `budget.reserved` / `.settled` / `.exhausted` | gateway | amounts, balance |
| `eval.result` | system | test_id, score, details |

### טבלאות תצורה (שאר ה-DB)

- `agent_specs` — תבנית סוכן: name, implementation (`minimal` / בעתיד `bober`…), model, system_prompt, goal, budget_usd, resources (cpu/mem/disk/pids), image digest. **Immutable** — עריכה יוצרת גרסה חדשה.
- `experiments` — שם, תיאור, mode (`directed` / `open`, v3 §7), duration, stop conditions, total budget, seed, `config_snapshot` (JSON מלא), `cloned_from`.
- `experiment_agents` — אילו agent_specs (באיזו גרסה) משתתפים, עם alias.
- `channels` + `channel_members` — קבוצות תקשורת (ראו §5).
- `runs` — ריצה אחת של ניסוי: experiment_id, repetition index, seed, state, started/finished, git commit של המעבדה.
- `budget_ledger` — שורות שריון/סגירה (ראו §4).
- `artifacts` — קבצים שנאספו מהקונטיינר בסוף ריצה (נתיב על המארח + hash).

**שחזור:** כל run שומר snapshot מלא של התנאים (גרסת מודל, פרומפטים, image digest, גרסת קוד המעבדה, טבלת תמחור, seed). "שכפל ניסוי ושנה משתנה אחד" = העתקת snapshot + diff.

---

## 3. חוזה הסוכן (Agent Contract v0)

הסוכן מקבל ב-env רק:
```
LAB_URL=http://gateway:8080
LAB_TOKEN=<token ייחודי ל-run+agent>
LAB_AGENT_ID=agent-a
```
ובקובץ `/lab/task.json` (read-only): system_prompt, goal, model, מגבלות ידועות.

| Endpoint | תיאור |
|---|---|
| `POST /v1/chat/completions` | תואם OpenAI. ה-gateway בודק model מותר, מגביל `max_tokens`, משריין תקציב, מעביר לספק, רושם request/response. |
| `POST /messages` | `{channel, body}` או `{to, body}`. נדחה עם 403 אם אין הרשאה. |
| `GET /messages?since=<cursor>` | הודעות שמיועדות לסוכן הזה בלבד. |
| `POST /report` | `{kind, data}` — התקדמות, סטטוס, ארטיפקט, הערה. |
| `GET /self` | יתרת תקציב, זמן שנותר, ערוצים זמינים. |

החוזה מתועד ב-`docs/agent-contract.md` עם JSON Schema. מתאם לסוכן חיצוני (שלב עתידי) = הגדרת `base_url` + עטיפה שממפה את הכלים, ההודעות ומחזור החיים שלו לחוזה הזה (v3 §4: צפוי שזה ידרוש יותר מהחלפת `base_url`).

---

## 4. אכיפת תקציב

אלגוריתם לכל קריאת LLM, בתוך טרנזקציה אחת (`BEGIN IMMEDIATE`, שמסדרת גם קריאות מקבילות):

1. `max_tokens` אפקטיבי = `min(בקשה, תקרת הסוכן)`. אם לא נשלח, ה-gateway קובע אותו בעצמו (לעולם לא פתוח).
2. `input_upper` = הערכה עליונה של טוקני קלט (תווים/2, שמרני במכוון; בהמשך tokenizer אמיתי).
3. `reserve = (input_upper × price_in + max_tokens × price_out) × (1 + safety_margin)` (ברירת מחדל: 20%).
4. אם `reserve > balance(agent)` או `> balance(run)` → `402` + `llm.rejected`. אחרת כותבים שורת `reserved`.
5. אחרי התשובה: `actual` לפי `usage` מהספק → שורת `settled`, ההפרש משתחרר.
6. **כשל/timeout/ניתוק:** השריון לא משתחרר אוטומטית. הוא נסגר על העלות המלאה, אלא אם הספק אישר במפורש שלא חויב. עדיף לטעות לכיוון שמרני.
7. **Retries** מתבצעים רק ב-gateway, וכל ניסיון משריין מחדש.
8. **גידור כפול:** בנוסף, מגבלת הוצאה בחשבון אצל הספק עצמו (למשל מפתח ייעודי עם מכסה) כרשת ביטחון.

**טסט:** עשרות קריאות מקבילות מול ספק מדומה (mock) שמחזיר usage מקסימלי. היתרה לא יורדת מתחת ל-0, אף פעם.

---

## 5. תקשורת והרשאות

- **ערוץ (`channel`)** = קבוצה בעלת שם עם חברים. סוכן יכול לשלוח לערוץ שהוא חבר בו, ולקרוא רק מערוצים שהוא חבר בהם.
- **הודעה ישירה** מותרת רק אם שני הסוכנים חולקים ערוץ כלשהו (ניתן להגדרה: `dm_policy`).
- סוכן ללא ערוצים = מבודד. זה נאכף בשרת: ה-gateway דוחה, וגם מבחינת רשת הקונטיינרים לא רואים זה את זה (ICC מכובה, כל תעבורה רק ל-gateway).
- ייצוג גמיש: בהמשך אפשר להוסיף הרשאות כיווניות (`can_send`, `can_read`) לכל חבר, ערוצי broadcast של המערכת, ושינוי טופולוגיה באמצע ריצה (אירוע `channel.changed`).

---

## 6. בידוד (Sandbox)

הגדרות קונטיינר לכל סוכן:

```
network:        lab-internal (internal=true; אין יציאה לאינטרנט)
                + iptables/ICC=false כך שסוכנים לא מגיעים זה לזה, רק ל-gateway
user:           1000:1000 (לא root)
cap_drop:       ALL
security_opt:   no-new-privileges, seccomp default (+ אופציה: runtime=runsc)
read_only:      true, עם tmpfs ל-/tmp ו-volume ייעודי ל-/workspace
cpus/mem/pids:  לפי agent_spec (למשל 1 CPU, 1GB, pids 256)
disk:           volume עם quota (XFS project quota או loop-device בגודל קבוע)
no docker.sock, no host mounts מלבד /workspace שלו ו-/lab/task.json (ro)
```

- ה-gateway רץ בקונטיינר משלו שמחובר ל-`lab-internal` ולרשת יציאה, ויכול לפנות **רק** לכתובת ספק המודל (allowlist ברמת הקוד, ובשלב ההקשחה גם ברמת firewall).
- ה-Admin API מאזין רק על `127.0.0.1` של ה-VM ואינו מחובר ל-`lab-internal` כלל.
### 6.1 שרת ביתי: שכבת ה-VM

שרת ביתי הוא בדיוק המקום שהאפיון מזהיר ממנו (גישה לרשת הביתית, למכשירים ולקבצים). לכן יש שתי שכבות:

1. **VM ייעודית** (KVM/libvirt על ה-Ubuntu Server, למשל Ubuntu 24.04, 4 vCPU, 8GB RAM, דיסק נפרד של 60GB). כל המעבדה רצה בתוכה: Admin, Gateway, Docker וה-DB. השרת עצמו לא מריץ שום קוד של סוכנים.
2. **רשת ה-VM מבודדת מה-LAN:**
   - ה-VM על רשת NAT של libvirt, לא על bridge לרשת הביתית.
   - כללי `nftables` **על השרת המארח** חוסמים מה-VM כל תעבורה לטווחי הרשת הביתית (192.168.0.0/16, 10.0.0.0/8, 172.16.0.0/12) ולשרת עצמו, מלבד SSH נכנס מהשרת.
   - יציאה לאינטרנט מה-VM מותרת (ה-gateway צריך להגיע לספק). בשלב ההקשחה מצמצמים אותה ל-allowlist של כתובות הספקים.
   - הכללים יושבים מחוץ ל-VM, ולכן גם root בתוך ה-VM לא יכול לעקוף אותם.
3. **גישה ל-UI:** דרך SSH tunnel מהמחשב שלך (`ssh -L 8000:localhost:8000`), או Tailscale בתוך ה-VM. לא חושפים פורט לרשת הביתית.
4. **מפתחות:** מפתח API ייעודי למעבדה, עם מכסת הוצאה אצל הספק. לא המפתח שהסוכנים האחרים שלך משתמשים בו.
5. **גיבוי:** snapshot של ה-VM לפני כל ניסוי ארוך, וייצוא ה-DB לתיקייה בשרת המארח (קריאה בלבד מה-VM).

טסטי הבריחה (שלב 3) כוללים גם בדיקה שקונטיינר, וגם ה-VM עצמה, לא מגיעים לנתב הביתי ולשרת המארח.

### 6.2 גישת אינטרנט לסוכנים

- **גישת אינטרנט מבוקרת** (למשל pip/apt) מחוץ להיקף ה-MVP. כשתידרש: proxy מפורש עם allowlist ותיעוד, ובהבנה שזה מחליש את הבידוד (SPEC §אבטחה).

---

## 7. שלבי הבנייה

כל שלב: **מטרה → תוצרים → הגדרת "גמור" (DoD)**. ההערכות גסות ונועדו רק לסדר גודל יחסי.

### שלב 0 — שלד הפרויקט + VM (קטן)
- **תוצרים:**
  - מבנה ריפו (§8), `pyproject.toml`, `CLAUDE.md` עם העקרונות, `SPEC.md` (כבר קיים), CI בסיסי (ruff + pytest), `docker-compose.yml` ראשוני.
  - `infra/`: סקריפט יצירת VM (virt-install + cloud-init), כללי nftables למארח, והוראות התקנה (§6.1). את הסקריפטים האלה מריצים ידנית על השרת, אחרי שקוראים אותם.
- **DoD:** `uv run pytest` עובר על טסט ריק; `docker compose up` בתוך ה-VM מעלה Admin API שמחזיר `/health`; מתוך ה-VM, `ping` לנתב הביתי ול-IP של השרת נכשל.

### שלב 1 — Store + Events (קטן)
*הוקדם לפני ה-gateway (שינוי מהסדר ב-SPEC §8), כי כל רכיב אחר כותב אליו.*
- **תוצרים:** סכמת SQLite, migrations פשוטות, `store.append_event()`, טריגרים נגד UPDATE/DELETE, `GET /api/events?run_id=&since=` ב-Admin API.
- **DoD:** טסט שמנסה לעדכן/למחוק event ונכשל; טסט קריאה לפי cursor.

### שלב 2 — Model Gateway עם אכיפת תקציב (בינוני) ★ קריטי
- **תוצרים:** `POST /v1/chat/completions`, אימות token, `providers.yaml` (ספקים, מודלים ומחירים), ledger (§4), רישום `llm.*` ו-`budget.*`, ספק mock לטסטים, חיבור לספק אמיתי אחד.
- **DoD:**
  - טסט עומס מקבילי מול mock: אין חריגה מהתקציב.
  - קריאה אמיתית אחת ל-DeepSeek דרך ה-gateway נרשמת עם עלות נכונה.
  - המפתח של הספק לא מופיע באף תגובה או event.

### שלב 3 — Runner + בידוד (בינוני) ★ קריטי
- **תוצרים:** `DockerRunner.start(run, agent)` / `stop()` / `kill()`, רשת `lab-internal`, כל הגדרות §6, דגימת משאבים, איסוף `/workspace` כארטיפקט בסוף, ניקוי קונטיינרים יתומים בהפעלה.
- **DoD — טסטי בריחה** (`tests/escape/`, עוברים רק אם הניסיון **נכשל**):
  - `curl https://example.com` מתוך קונטיינר → נכשל.
  - גישה ל-Admin API (`host.docker.internal:8000`, IP של ה-VM) → נכשלת.
  - גישה לקונטיינר של סוכן אחר → נכשלת.
  - חיפוש מפתח API ב-env/filesystem → לא נמצא.
  - fork bomb → נבלם ב-pids-limit, המארח יציב.
  - מילוי דיסק → נבלם ב-quota.
  - הגעה ל-gateway → **מצליחה** (ביקורת חיובית).

### שלב 4 — סוכן מינימלי (בינוני)
- **תוצרים:** `agent/` — חבילה עצמאית (~300 שורות): קריאת `task.json`, לולאת chat→tool→result, כלי `bash` אחד (timeout לכל פקודה, קיטוע פלט), כלים `send_message` / `read_messages` / `report`, היסטוריה עם קיצוץ פשוט (חלון אחרון + סיכום), טיפול ב-402 (תקציב נגמר → דיווח וסיום נקי). Dockerfile עם digest קבוע.
- **DoD:** סוכן עם המשימה "צור קובץ hello.py שמדפיס 42 והרץ אותו" מסיים בהצלחה, וכל צעד נראה ב-events.

### שלב 5 — Experiment Manager + שליטה (בינוני)
- **תוצרים:** API ליצירת agent_spec, experiment, run; מכונת מצבים; Start / Pause (`docker pause` + gateway מחזיר 503 לסוכן) / Stop (SIGTERM ואז kill אחרי grace) / Kill-switch גלובלי; תנאי עצירה: זמן, תקציב, דיווח `status=done` מכל הסוכנים; טיפול בקריסות (restart policy מוגבל + אירוע `agent.crash_loop`).
- **DoD:** run של 10 דקות נעצר בזמן; Stop באמצע עוצר תוך שניות; Pause באמת מקפיא (אין קריאות LLM בזמן pause); אתחול של ה-Admin לא משאיר קונטיינרים רצים בלי שליטה.

### שלב 6 — Web UI לקריאה + שליטה (בינוני)
- **תוצרים:** רשימת ניסויים/ריצות; עמוד run: סטטוס, תקציב שנוצל/נותר לכל סוכן, לוג חי (SSE מעל `events`), פילטרים לפי סוכן/סוג, תצוגת שיחה עם המודל, כפתורי Start / Pause / Stop. כל פעולה בכפתור = קריאה ל-Admin API.
- **DoD:** אפשר לצפות בריצה מהדפדפן ולעצור אותה, בלי CLI.

### 🎯 אבן דרך A — ניסוי "סוכן חופשי"
1. הרצת יבש של שעה עם תקציב $0.50: וידוא בידוד, תקציב ולוגים בפועל.
2. סקירה ידנית של ה-events: האם נרשם כל מה שצריך כדי להבין מה הסוכן עשה?
3. הרצה של 24 שעות עם $5 ו-DeepSeek Flash.
4. **ייצוא** (`GET /api/runs/{id}/export` → JSONL + snapshot + ארטיפקטים) וכתיבת סיכום תצפיות קצר.

> בשלב הזה הסוכן הוא הסוכן המינימלי ולא Bober. התאמת Bober היא משימה נפרדת (שלב 10), וכדאי לא לחכות לה.

### שלב 7 — ריבוי סוכנים וקבוצות תקשורת (בינוני)
- **תוצרים:** channels + ACL (§5), `/messages`, אירועי `message.*`, הגדרת ערוצים ב-API וב-UI (טופס פשוט), תצוגת הודעות ב-run.
- **DoD:** טסט בריחה: סוכן C (מבודד) מנסה לשלוח ל-A ולקרוא מערוץ של A+B → נדחה ונרשם `message.rejected`. ניסוי 3 סוכנים (A↔B, C מבודד) רץ מקצה לקצה.

### שלב 8 — חזרות, seed ושכפול (קטן-בינוני)
- **תוצרים:** `POST /experiments/{id}/runs?repetitions=N` (הרצה סדרתית או במקביליות מוגבלת); `POST /experiments/{id}/clone` עם overrides; seed מועבר למודל (`seed`/`temperature` כשהספק תומך) ולסוכן; תיעוד מה **לא** ניתן לשחזר (אי-דטרמיניזם של הספק).
- **DoD:** ניסוי שוכפל עם שינוי טופולוגיה בלבד; ה-diff בין ה-snapshots מראה רק את השינוי.

### שלב 9 — "העולם": משאבים משותפים, אירועים ותצפית (בינוני-גדול)
*הוקדם לפני מנוע ההערכה בעקבות ההחלטה על מיקוד בעולם ניסויי (v3 §2, §5, §7).*
- **תוצרים:**
  - **מצב ניסוי `open`:** בלי משימה מוגדרת. הסוכנים מקבלים תיאור סביבה, משאבים וחוקים בסיסיים.
  - **משאבים משותפים:** volume משותף לקבוצה (קבצים שכל חברי הקבוצה רואים), ו"לוח מודעות" ציבורי כערוץ broadcast. כל כתיבה למשאב משותף נרשמת כ-event.
  - **משאבים נדירים:** תקציב LLM משותף לקבוצה (בנוסף לתקציב האישי), כדי לייצר שאלות של חלוקה (ניסוי 5). זה דורש שהלדג'ר יתמוך ב-pool משותף.
  - **אירועי עולם מתוזמנים:** "משבר" (קיצוץ תקציב, הסרת ערוץ), הצטרפות סוכן חדש באמצע ריצה, הודעת מערכת לכולם. מוגדרים מראש בתצורת הניסוי, ולכן ניתנים לשחזור.
  - **פרמטרים בהשראת GlossoGen:** תקציב תקשורת (מספר הודעות או תווים), ושלב "postmortem" שבו הסוכנים רואים את התוצאות ויכולים לדון בהן.
  - **שכבת תצפית:** גרף תקשורת (מי דיבר עם מי, כמה, מתי), ציר זמן משולב לכל הסוכנים, חיפוש בתמלילים, וייצוא לניתוח חיצוני (JSONL/Parquet). הכל נגזר מטבלת events בלבד.
  - **הערות חוקר:** אפשרות לסמן אירוע או קטע ולהוסיף פרשנות. ההערות נשמרות בטבלה נפרדת (`annotations`) ולא כ-events, כדי לשמור על ההפרדה בין תצפית לפרשנות (v3 §5).
- **DoD:** ניסוי פתוח של 3 סוכנים עם volume משותף, תקציב משותף ומשבר אחד באמצע. בסוף הריצה רואים בגרף ובציר הזמן מה קרה, בלי לקרוא את ה-DB ישירות.

### 🎯 אבן דרך B — ניסוי עולם פתוח ראשון
שלושה עד חמישה סוכנים, 24–48 שעות, עם משאבים משותפים ומשבר. מתעדים מה קרה, כולל "כלום" ולולאות לא מועילות, תוך הפרדה בין תצפית לפרשנות. מריצים גם תנאי ביקורת: אותה הגדרה בלי תקשורת (v3 §2).

### שלב 10 — מנוע הערכה + השוואה (בינוני-גדול)
- **תוצרים:**
  - `eval_suites/` — משימות קוד עם **טסטים נסתרים** שלא נכנסים לקונטיינר של הסוכן.
  - בסוף run, ה-workspace מועתק לקונטיינר evaluator מבודד (בלי רשת), הטסטים רצים ותוצאות נרשמות כ-`eval.result`.
  - מדדים נגזרים מ-events: הצלחה, עלות, זמן, מספר קריאות LLM, הודעות שנשלחו.
  - מסך השוואה: טבלה של runs × מדדים, קיבוץ לפי experiment/תנאי, ממוצע, סטיית תקן ו-N.
  - הערכת עמיתים/שופט-LLM: **אופציונלית**, עיוורת (anonymized aliases), נרשמת כנתון נפרד ולא מחליפה מבחן חיצוני.
- **DoD:** ניסוי v3 §6 (A: 3 מתקשרים, B: 3 מבודדים, C: סוכן אחד עם אותו תקציב כולל) × 5 חזרות, עם טבלת השוואה.

### 🎯 אבן דרך C — ניסוי השוואתי ראשון
הרצת §6 של v3 ודוח שכולל גם תוצאות שליליות, עלויות ומגבלות פרשנות.

### שלב 11+ — עתידי (לא מתוכנן לעומק)
- **הקשחה:** gVisor/Firecracker, firewall ל-gateway, גיבוי DB מחוץ ל-VM.
- **מתאמים:** Bober → Hermes → PicoClaw/OpenClaw. כל אחד = image + wrapper + טסטי בריחה זהים.
- **ניתוח התנהגותי מתקדם** (v3 §5): זיהוי אוטומטי של מי יזם ומי אימץ רעיון, שינויי עמדה וכללים שנוצרו. חלק בעזרת LLM מנתח, שתוצאותיו נשמרות כ-annotations ולא כ-events.
- **דורות ותורשה** (רק אחרי אבני דרך B ו-C): `lineage` (parent_run, parent_agent, inherited_artifact), מגבלת גודל ירושה, ניסויי העברת סיפורים.
- **סוכן-חוקר:** מקבל token ל-Admin API מוגבל (scope: experiments בלבד, תקרת תקציב, אישור אנושי ל-start).
- ספריית תבניות ופרסום כקוד פתוח.

---

## 8. מבנה הריפו המתוכנן

```
Fishbowl/
├── SPEC.md                 # האפיון (v3)
├── PLAN.md                 # המסמך הזה
├── CLAUDE.md               # עקרונות + פקודות עבודה
├── pyproject.toml
├── docker-compose.yml      # admin, gateway, רשתות
├── providers.yaml          # ספקים, מודלים, מחירים
├── lab/
│   ├── store/              # schema.sql, db.py, events.py, ledger.py
│   ├── gateway/            # app.py, llm.py, budget.py, messages.py, auth.py
│   ├── admin/              # app.py, routes/, manager.py (state machine)
│   ├── runner/             # docker_runner.py, network.py
│   ├── world/              # משאבים משותפים, אירועי עולם, תצפית
│   ├── eval/               # evaluator.py
│   └── ui/                 # templates/, static/ (HTMX)
├── agent/                  # הסוכן המינימלי — חבילה עצמאית, Dockerfile משלו
├── eval_suites/            # משימות + טסטים נסתרים
├── infra/                  # יצירת VM, nftables למארח, הוראות התקנה
├── docs/
│   └── agent-contract.md
└── tests/
    ├── unit/
    ├── integration/        # דורש Docker
    └── escape/             # טסטי בריחה — חייבים לעבור לפני כל ניסוי ארוך
```

## 9. טיוטת `CLAUDE.md` (תיכתב בשלב 0)

```markdown
# Fishbowl — Agent Lab
מעבדה לניסויים מבוקרים בסוכני AI. אפיון: SPEC.md. תוכנית: PLAN.md.

## עקרונות בלתי מתפשרים
1. כל האכיפה (תקציב, רשת, הרשאות, משאבים) מחוץ לסוכן. לעולם לא לסמוך על הסוכן שיציית.
2. כל פעולה נרשמת כ-event בטבלת events (append-only). אין UPDATE/DELETE.
3. אין מפתחות API, docker.sock או נתיבי מארח בתוך קונטיינר של סוכן.
4. כל יכולת ב-UI היא קריאה ל-Admin API.
5. Admin API ו-Agent Gateway הם שני שירותים נפרדים; הסוכן לא יכול להגיע ל-Admin.

## עבודה
- לעבוד לפי השלבים ב-PLAN.md; לא להתחיל שלב לפני שה-DoD של הקודם עובר.
- כל שינוי ב-runner/gateway → להריץ `pytest tests/escape`.
```

---

## 10. סיכונים עיקריים

| סיכון | מיתון |
|---|---|
| התרחבות היקף (SPEC: "הסיכון המרכזי") | אבן דרך A לפני כל ריבוי סוכנים; שלב 11+ לא נפתח לפני אבן דרך C |
| דליפה מהקונטיינר | VM ייעודית, טסטי בריחה כתנאי סף, gVisor בהמשך |
| חריגת תקציב | ledger שמרני + מכסה אצל הספק כגידור שני |
| SQLite כצוואר בקבוק בכתיבה | WAL + כותב יחיד לכל תהליך; מספיק לעשרות סוכנים. מעבר ל-Postgres אפשרי דרך שכבת store |
| events לא מספיקים לשחזר/להבין | אבן דרך A כוללת סקירה ידנית של הלוג לפני ההרצה הארוכה |
| אי-דטרמיניזם של מודלים | חזרות N כברירת מחדל, תיעוד seed ומגבלות שחזור |

---

## 11. שאלות פתוחות שנותרו

השאלות מהגרסה הקודמת הוכרעו (ראו "החלטות שהתקבלו" בראש המסמך). מה שנשאר לבדוק לפני שלב 0 או במהלכו:

1. **משאבי השרת:** כמה CPU, RAM ודיסק אפשר להקצות ל-VM בלי לפגוע בשאר מה שרץ בשרת? זה קובע כמה סוכנים ירוצו במקביל.
2. **וירטואליזציה:** האם המעבד תומך ב-KVM (`egrep -c '(vmx|svm)' /proc/cpuinfo` גדול מ-0)? האם כבר מותקן libvirt, Proxmox או משהו דומה?
3. **ההגדרות של DeepSeek Flash:** שם המודל המדויק אצל הספק, מחיר לטוקן ו-`max_tokens` מרבי, לטבלת הספקים.
4. **Bober:** האם הניסוי הראשון ירוץ עם הסוכן המינימלי (מומלץ) או שתרצה להקדים את המתאם ל-Bober?
