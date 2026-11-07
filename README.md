# Fishbowl — Agent Lab

מעבדה לניסויים מבוקרים בסוכני AI: יצירת סוכנים, חלוקה לקבוצות תקשורת, הרצה בסביבות מבודדות, ותצפית על מה שהם עושים.

- **אפיון:** [`SPEC.md`](SPEC.md)
- **תוכנית בנייה:** [`PLAN.md`](PLAN.md)
- **התקנת השרת וה-VM:** [`infra/README.md`](infra/README.md)
- **סקירת כלים קיימים:** [`docs/existing-tools.md`](docs/existing-tools.md)

**סטטוס:** שלב 0 (שלד + תשתית VM). אין עדיין סוכנים, gateway פעיל או אכיפה. אל תריץ קוד של סוכנים לפני שטסטי הבריחה של שלב 3 עוברים.

## פיתוח

```bash
uv sync
uv run pytest
uv run ruff check . && uv run ruff format --check .
```

## הרצה (בתוך ה-VM של המעבדה)

```bash
docker compose up -d --build
curl http://127.0.0.1:8000/health
```

ה-Admin API נגיש רק מ-`127.0.0.1` של ה-VM. מהמחשב שלך: `ssh -J <user>@<server> -L 8000:127.0.0.1:8000 lab@172.30.77.10`, ואז לפתוח http://localhost:8000/health.
