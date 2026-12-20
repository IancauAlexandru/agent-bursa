# Agent Bursa

Agent personal care scanează zilnic S&P 500 și portofoliul tău și îți trimite pe Telegram:

- **Raportul de la 08:00** (ora României, luni–vineri, înainte de deschiderea pieței americane):
  portofoliul tău (valoare în USD și lei, profit, pondere, ce să păstrezi, întărești sau reduci),
  idei de investiții pe cele 3 stiluri (termen lung, swing, dividende) cu preț de intrare, țintă și stop,
  scoruri față de firmele din același sector, mișcări mari, raportări SEC noi (8-K, 10-Q, 10-K),
  tranzacții ale insiderilor, calendarul rezultatelor pe 7 zile, știri, cursul USD/RON și impozitele estimate.
- **Alerte în timpul pieței** (la fiecare 30 de minute): mișcări de peste ±5%, 8-K nou,
  cumpărări sau vânzări mari ale insiderilor, plus rezumatul rezultatelor trimestriale pentru companiile tale.
- **Jurnalul recomandărilor** (`state/journal.csv`): fiecare recomandare e urmărită și comparată cu S&P 500,
  ca să vezi în timp dacă semnalele chiar funcționează.

## Surse de date (gratuite)
Yahoo Finance (prețuri și fundamentale), SEC EDGAR (raportări și insideri), Yahoo/Google News (știri),
Nasdaq (calendarul rezultatelor), BNR (cursul USD/RON), Google Gemini (analiza AI, nivel gratuit).

## Configurare (o singură dată)
În repo: **Settings → Secrets and variables → Actions → New repository secret**, adaugă:

| Nume | Ce pui |
|---|---|
| `TELEGRAM_BOT_TOKEN` | tokenul botului, din @BotFather → /mybots → botul tău → API Token |
| `GEMINI_API_KEY` | cheia gratuită din https://aistudio.google.com/apikey |
| `SEC_USER_AGENT` | numele și emailul tău, ex. `Ana Pop ana@exemplu.ro`. SEC cere un contact real pentru acces automat la raportări (8-K, insideri) |

ID-ul conversației Telegram e în `config/settings.json` (`telegram_chat_id`).

Test: **Actions → Raport zilnic 08:00 → Run workflow**. Raportul vine pe Telegram în câteva minute.

## Ce poți modifica direct pe GitHub
- `config/portfolio.json`: pozițiile tale (actualizează după fiecare cumpărare sau vânzare) și numerarul.
- `config/settings.json`: limita pe poziție (15%), stop-loss, prag de profit, pragul alertelor (±5%),
  lista suplimentară de urmărit (`extra_watchlist`, ex. `["AAPL", "KO"]`), cotele de impozit.

## Important
Analiza e automată și nu e consultanță financiară. Agentul îți filtrează informația; decizia îți aparține.
