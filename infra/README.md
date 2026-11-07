# התקנת השרת וה-VM

המדריך מכין את השרת הביתי להרצת המעבדה. הסדר חשוב: **קודם חומת האש, ורק אחריה ה-VM.**

```
השרת הביתי (Ubuntu Server)
├── חומת אש (nftables): ה-VM לא מגיעה לרשת הביתית ולא לשרת עצמו
└── VM "fishbowl-lab" (3 vCPU, 2.5GB RAM, 80GB), כתובת 172.30.77.10
    └── Docker → המעבדה (admin, gateway, ובהמשך הסוכנים)
```

את הסקריפטים מריצים **ידנית על השרת**. קרא אותם לפני ההרצה; כולם קצרים.

| קובץ | מה עושה | איפה רץ |
|---|---|---|
| `config.env` | הגדרות: שם, זיכרון, כתובות | — |
| `host-setup.sh` | מתקין KVM/libvirt ו-zram, ומפעיל את חומת האש | שרת, פעם אחת |
| `host-nftables.conf` | כללי חומת האש | שרת (נטען אוטומטית) |
| `fishbowl-firewall.service` | טוען את הכללים בכל הפעלה, **לפני** libvirt | שרת |
| `create-vm.sh` | מוריד Ubuntu 24.04 minimal (עם אימות checksum) ויוצר את ה-VM | שרת |
| `verify-isolation.sh` | בודק מתוך ה-VM שהבידוד עובד | **בתוך ה-VM** |
| `destroy-vm.sh` | מוחק את ה-VM ואת הדיסק שלה | שרת |
| `test-firewall.sh` | בדיקת הכללים בסימולציה (network namespaces), ב-CI | CI / מחשב פיתוח |

## לפני שמתחילים

- Ubuntu Server מעודכן, עם השירותים הקודמים כבויים.
- מפתח SSH על השרת, למשתמש שמריץ את הסקריפטים. אם אין: `ssh-keygen -t ed25519`. דרכו תתחבר ל-VM.
- כתובות ה-IP של **הנתב הביתי** ושל **השרת ברשת הביתית** (`ip route` ו-`ip -4 addr` על השרת). צריך אותן לבדיקה בשלב 4.

## 1. הכנת השרת

```bash
git clone https://github.com/gnpashi/Fishbowl.git
cd Fishbowl/infra
sudo ./host-setup.sh
```

הסקריפט מסיים בהדפסת כללי חומת האש. לאחר מכן צריך **להתנתק ולהתחבר מחדש** כדי שהשיוך לקבוצת libvirt ייכנס לתוקף.

בדיקה:
```bash
systemctl is-active fishbowl-firewall   # active
kvm-ok                                  # KVM acceleration can be used
swapon --show                           # /dev/zram0
```

## 2. יצירת ה-VM

```bash
sudo ./create-vm.sh
```

ההורדה וההתקנה לוקחות כמה דקות. אחרי שהסקריפט מסתיים, cloud-init ממשיך להתקין את Docker בתוך ה-VM לעוד 2–5 דקות.

## 3. התחברות ל-VM

```bash
ssh lab@172.30.77.10
cloud-init status --wait      # status: done
docker version                # עובד בלי sudo
free -m                       # ~2.5GB זיכרון + 2GB swap
```

## 4. בדיקת בידוד (חובה)

בתוך ה-VM:
```bash
git clone https://github.com/gnpashi/Fishbowl.git
cd Fishbowl
./infra/verify-isolation.sh <IP-של-הנתב> <IP-של-השרת-ברשת-הביתית>
# לדוגמה: ./infra/verify-isolation.sh 192.168.1.1 192.168.1.20
```

צריך לקבל `All isolation checks passed.`: אין גישה לנתב, לשרת, או ל-DNS של המארח; יש גישה ל-`api.deepseek.com`.
**אם בדיקה כלשהי נכשלת, לא ממשיכים לשלבים הבאים.**

## 5. הרצת המעבדה

בתוך ה-VM:
```bash
cd ~/Fishbowl
docker compose up -d --build
curl http://127.0.0.1:8000/health
# {"status":"ok","service":"admin","version":"0.0.1"}
```

## גישה מהמחשב שלך

ה-Admin API נגיש רק בתוך ה-VM. מהמחשב שלך, דרך השרת:
```bash
ssh -J <משתמש>@<השרת> -L 8000:127.0.0.1:8000 lab@172.30.77.10
```
ואז בדפדפן: http://localhost:8000/health

כדי שזה יעבוד, גם המפתח הציבורי של **המחשב שלך** צריך להיות מורשה ב-VM. ה-VM מקבלת בהתחלה רק את המפתח של השרת, וכניסה עם סיסמה כבויה. לכן מוסיפים את המפתח דרך השרת (פעם אחת, מהמחשב שלך):
```bash
cat ~/.ssh/id_ed25519.pub | ssh <משתמש>@<השרת> "ssh lab@172.30.77.10 'cat >> ~/.ssh/authorized_keys'"
```

## הערות

- **חומת האש נכשלת → libvirt לא עולה.** זה מכוון: עדיף שה-VM לא תרוץ בכלל מאשר שתרוץ בלי בידוד. בדיקה: `systemctl status fishbowl-firewall`.
- אם מפעילים מחדש את `nftables.service` (שמנקה את כל הכללים), צריך גם `sudo systemctl restart fishbowl-firewall`.
- חסימות נרשמות ב-`journalctl -k | grep fishbowl-drop` (מוגבל ל-6 בדקה).
- **Tailscale בתוך ה-VM לא יעבוד**, כי טווח 100.64.0.0/10 חסום. זה מכוון, כדי שה-VM לא תגיע ל-tailnet שלך.
- ה-VM עולה אוטומטית עם השרת. לעצירה: `virsh shutdown fishbowl-lab`.
- **Snapshot לפני ניסוי ארוך:** `virsh snapshot-create-as fishbowl-lab before-run-1`.
