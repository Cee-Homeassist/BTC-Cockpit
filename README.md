# Bitcoin Markttechnik Pro — Automatischer iPhone-Push + Web-Cockpit

Dieses Paket berechnet jeden Tag um **~09:05 Uhr deutscher Zeit** automatisch dein **MT-Pro All-In** Signal auf `BTC-EUR` (`09:00 Uhr DE`-Kerze), schickt dir eine **Push-Nachricht über ntfy** aufs iPhone und aktualisiert dein klickbares **HTML-Cockpit auf GitHub Pages**.

---

## Einrichtung in 5 Schritten (ca. 10 Minuten)

### Schritt 1: ntfy-App auf dem iPhone einrichten (2 Min.)
1. Lade die kostenlose App **ntfy** aus dem Apple App Store.
2. Öffne die App, erlaube Mitteilungen und tippe auf **`+`** (*Abonnieren*).
3. Denk dir einen langen, geheimen Themen-Namen aus (z. B. `btc-signal-7492-maxmuster` — wie ein Passwort, damit nur du ihn kennst!) und tippe auf **Abonnieren**.

### Schritt 2: GitHub-Repository anlegen (2 Min.)
1. Logge dich auf **github.com** ein und klicke auf **`New`** (*Neues Repository*).
2. Wähle einen Namen (z. B. `btc-cockpit`) und stelle es auf **Public** *(Wichtig: Kostenlose GitHub Pages funktionieren bei GitHub Free nur in Public-Repositories. Da im Skript `EIGENES_DEPOT_EUR = 0.0` steht, sind keinerlei persönliche Kontodaten sichtbar — dein geheimer `NTFY_TOPIC` bleibt verschlüsselt!)*.
3. Lade alle Dateien aus diesem Paket (`bitcoin_markttechnik_colab.py`, `requirements.txt`, `README.md` und den Ordner `.github/workflows/daily_alert.yml`) ins Repository hoch (am einfachsten über *Add file → Upload files* oder per Git).

### Schritt 3: Geheimen ntfy-Kanal als Secret speichern (1 Min.)
1. Öffne in deinem GitHub-Repository **Settings → Secrets and variables → Actions**.
2. Klicke auf **New repository secret**.
3. Name: **`NTFY_TOPIC`**
4. Secret: genau dein gewählter Themen-Name aus Schritt 1 (z. B. `btc-signal-7492-maxmuster`).
5. Speichern (**Add secret**).

### Schritt 4: Workflow-Berechtigung & GitHub Pages aktivieren (2 Min.)
1. Gehe zu **Settings → Actions → General → Workflow permissions**:
   Wähle **Read and write permissions** und klicke auf **Save**.
2. Gehe zu **Settings → Pages**:
   Bei *Build and deployment → Source* wähle **Deploy from a branch**, dann Branch **`main`** und Ordner **`/docs`**, und klicke auf **Save** *(falls `/docs` erst nach dem ersten Lauf existiert: zuerst Schritt 5 testen, danach `/docs` auswählen)*.

### Schritt 5: Erster Test per Klick (1 Min.)
1. Gehe oben im Repository auf den Tab **Actions**.
2. Klicke links auf **Taegliches Bitcoin Markttechnik Cockpit**.
3. Klicke rechts auf **Run workflow → Run workflow**.
4. Nach ca. 30 Sekunden klingelt dein iPhone mit der ersten Push-Nachricht — und ein Tipp auf die Push-Nachricht öffnet dein vollständiges HTML-Cockpit in Safari!
