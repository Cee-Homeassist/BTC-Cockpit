# ==============================================================================
# BITCOIN MARKTTECHNIK PRO — EIGENSTÄNDIGES LIVE-COCKPIT & BACKTEST (COLAB EDITION)
# ==============================================================================
# 100 % eigenständige Einzeldatei (keine weiteren Skripte/Module nötig!).
# Einfach komplett in eine Google-Colab-Zelle kopieren und starten (▶).
#
# Enthält:
#   1. Tägliches Live-Signal-Cockpit (KAUFEN / VERKAUFEN / HALTEN / CASH)
#      inkl. 4-Punkte-Einstiegs-Ampel, exakten Preis-Schwellen & Order-Rechner.
#   2. 180-Tage-Live-Chart (BTC-EUR, EMA21, SMA50, SMA200, D1-P3, W1-P3, Trends).
#   3. Vollständige Backtest-Auswertung über die gesamte Historie (ab START_DATUM)
#      im direkten Vergleich MT-Pro All-In vs. Bitcoin Buy & Hold (EUR).
# ==============================================================================

from __future__ import annotations

import base64
import datetime as dt
import html as _html
import json
import os
import re
import sys
import time
from typing import Optional

import matplotlib
if "google.colab" not in sys.modules and "ipykernel" not in sys.modules:
    matplotlib.use("Agg")
import matplotlib.dates as mdates
import matplotlib.pyplot as plt
import matplotlib.ticker as mticker
import numpy as np
import pandas as pd
import requests

# ------------------------------------------------------------------------------
# 1. KONFIGURATION (OBEN RECHTS IN COLAB EINSTELLEN & STARTEN ▶)
# ------------------------------------------------------------------------------
SYMBOL = "BTC-EUR"                  # @param {type:"string"}
CHECK_UHRZEIT_DE = "09:00 Uhr DE (Börsenstart)"  # @param ["00:00 UTC (Original 01:00/02:00 MEZ)", "07:00 Uhr DE (Frühstück)", "08:00 Uhr DE (Morgens)", "09:00 Uhr DE (Börsenstart)", "12:00 Uhr DE (Mittags)", "16:00 Uhr DE (US-Open)", "18:00 Uhr DE (Feierabend)", "20:00 Uhr DE (Abends)", "22:00 Uhr DE (Spätabends)"]
START_DATUM = "01.07.2015"          # @param {type:"string"}
END_DATUM = ""                      # @param {type:"string"}
START_KAPITAL_EUR = 30000.0         # @param {type:"number"}
# Optional: falls du ein festes eigenes Depot für den Order-Rechner verwenden willst
# (0 = automatisch das simulierte Shadow-Depot ab START_DATUM verwenden)
EIGENES_DEPOT_EUR = 0.0             # @param {type:"number"}
WEEKLY_ANCHOR = "W-SUN"             # @param ["W-SUN", "W-FRI"]
FEE_BPS = 5.0                       # @param {type:"number"}
FIXGEBUEHR_EUR = 1.0                # @param {type:"number"}
MIN_ORDER_EUR = 500.0               # @param {type:"number"}
NUR_ABGESCHLOSSENE_KERZEN = True    # @param {type:"boolean"}
EXPORT_CSV = False                  # @param {type:"boolean"}


# ------------------------------------------------------------------------------
# 2. HILFSFUNKTIONEN & DATENABRUF (YAHOO FINANCE BTC-EUR)
# ------------------------------------------------------------------------------
def _parse_date_input(raw: str) -> str:
    s = (raw or "").strip().strip("\"'").strip()
    if not s or s.lower() in ("heute", "today", "live"):
        return ""
    m_de4 = re.fullmatch(r"(\d{1,2})[./-](\d{1,2})[./-](\d{4})", s)
    if m_de4:
        d, mo, y = int(m_de4.group(1)), int(m_de4.group(2)), int(m_de4.group(3))
        return f"{y:04d}-{mo:02d}-{d:02d}"
    m_iso = re.fullmatch(r"(\d{4})[./-](\d{1,2})[./-](\d{1,2})", s)
    if m_iso:
        y, mo, d = int(m_iso.group(1)), int(m_iso.group(2)), int(m_iso.group(3))
        return f"{y:04d}-{mo:02d}-{d:02d}"
    return pd.Timestamp(s, dayfirst=True).strftime("%Y-%m-%d")


def _fmt_de(val: float, decimals: int = 0, plus: bool = False) -> str:
    if val is None or pd.isna(val):
        return "—"
    v = float(val)
    if abs(v) < 0.5 * (10.0 ** (-decimals)) and not plus:
        v = 0.0
    fmt = f"{'+' if plus else ''},.{decimals}f"
    return format(v, fmt).replace(",", "X").replace(".", ",").replace("X", ".")


def _eur_de(val: float, decimals: int = 0) -> str:
    if val is None or pd.isna(val):
        return "—"
    return f"€{_fmt_de(val, decimals=decimals)}"


def _pct_de(val: float, decimals: int = 1, plus: bool = False) -> str:
    if val is None or pd.isna(val):
        return "—"
    return f"{_fmt_de(val, decimals=decimals, plus=plus)}%"


_LIVE_QUOTE_CACHE: dict[str, tuple[float, str]] = {}

# Datenprobleme des aktuellen Laufs: (Stufe, Text). "STOPP" = Signal nicht verwenden, "HINWEIS" = nur Info.
_DATEN_WARNUNGEN: list[tuple[str, str]] = []


def _warnung(stufe: str, text: str) -> None:
    _DATEN_WARNUNGEN.append((stufe, text))
    print(f"⚠️ {stufe}: {text}")


def _signal_gesperrt() -> bool:
    return any(st == "STOPP" for st, _ in _DATEN_WARNUNGEN)


def _parse_check_hour_de(raw: str) -> Optional[int]:
    s = (raw or "").strip()
    if s.startswith("00:00 UTC"):
        return None
    m_h = re.match(r"^(\d{1,2}):\d{2}", s)
    return int(m_h.group(1)) if m_h else None


def _pruefe_tageskerzen(df: pd.DataFrame, nur_abgeschlossen: bool) -> None:
    """Warnt, wenn die letzte erwartete 00:00-UTC-Tageskerze fehlt."""
    heute = pd.Timestamp.now(tz="UTC").tz_localize(None).normalize()
    soll = heute - pd.Timedelta(days=1) if nur_abgeschlossen else heute
    ist = df["Date"].iloc[-1]
    if ist < soll:
        _warnung("STOPP", f"Kursdaten veraltet: letzte Tageskerze {ist.strftime('%d.%m.%Y')}, erwartet {soll.strftime('%d.%m.%Y')}.")


def fetch_yahoo_crypto_for_check_time(
    symbol: str,
    start_fetch: str,
    check_uhrzeit: str = "00:00 UTC (Original 01:00/02:00 MEZ)",
    ignore_open_intraday: bool = True,
) -> tuple[pd.DataFrame, str, bool, str]:
    raw_1d, cur, dropped_1d = fetch_yahoo_crypto(symbol, start_fetch=start_fetch, ignore_open_intraday=ignore_open_intraday)
    cut_hr = _parse_check_hour_de(check_uhrzeit)
    if cut_hr is None:
        _pruefe_tageskerzen(raw_1d, ignore_open_intraday)
        return raw_1d, cur, dropped_1d, "00:00 UTC (01:00 MEZ)"

    # Für menschliche deutsche Uhrzeiten: letzte ~730 Tage als 1h-Kerzen exakt auf cut_hr:00 Europe/Berlin resamplen
    url_1h = f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?range=730d&interval=1h"
    err_1h = "unbekannt"
    for attempt in range(3):
        if attempt:
            time.sleep(2.0 ** attempt)
        try:
            r = requests.get(url_1h, headers={"User-Agent": "Mozilla/5.0"}, timeout=20)
            if r.status_code == 200:
                js = r.json()["chart"]["result"][0]
                meta_1h = js.get("meta", {})
                rm_px = meta_1h.get("regularMarketPrice")
                rm_ts = meta_1h.get("regularMarketTime")
                if rm_px is not None and rm_ts is not None:
                    t_live_de = pd.to_datetime(int(rm_ts), unit="s", utc=True).tz_convert("Europe/Berlin").strftime("%d.%m.%Y, %H:%M Uhr")
                    _LIVE_QUOTE_CACHE[symbol] = (float(rm_px), t_live_de)
                q = js["indicators"]["quote"][0]
                df_1h = pd.DataFrame({
                    "dt_utc": pd.to_datetime(js["timestamp"], unit="s", utc=True),
                    "Open": q["open"],
                    "High": q["high"],
                    "Low": q["low"],
                    "Close": q["close"],
                    "Volume": q.get("volume", [0] * len(js["timestamp"])),
                }).dropna(subset=["Open", "High", "Low", "Close"]).drop_duplicates("dt_utc").sort_values("dt_utc")

                d_loc = df_1h["dt_utc"].dt.tz_convert("Europe/Berlin").dt.tz_localize(None)
                now_de = pd.Timestamp.now(tz="Europe/Berlin").tz_localize(None)
                cur_bucket = (now_de - pd.Timedelta(hours=cut_hr)).normalize()
                df_1h["Date"] = (d_loc - pd.Timedelta(hours=cut_hr)).dt.normalize()
                # Nur abgeschlossene 24h-Tageskerzen bis zum letzten vollen Check-Zeitpunkt (cut_hr:00 Uhr DE)
                if ignore_open_intraday:
                    df_1h = df_1h[df_1h["Date"] < cur_bucket]

                # Aktualität prüfen: Die letzte Stundenkerze muss bis zum Check-Zeitpunkt reichen
                letzte_std = d_loc.loc[df_1h.index[-1]] + pd.Timedelta(hours=1)
                if ignore_open_intraday:
                    soll_std = cur_bucket + pd.Timedelta(hours=cut_hr)
                else:
                    soll_std = now_de - pd.Timedelta(hours=2)
                veraltet = letzte_std < soll_std

                # Lücken in der letzten Kerze: Soll-Stunden in UTC zählen (Zeitumstellung: 23 oder 25 Stunden)
                luecken: list[pd.Timestamp] = []
                if ignore_open_intraday:
                    bis = soll_std.tz_localize("Europe/Berlin").tz_convert("UTC")
                    von = (soll_std - pd.Timedelta(days=1)).tz_localize("Europe/Berlin").tz_convert("UTC")
                    soll_h = pd.date_range(von, bis, freq="h", inclusive="left")
                    luecken = list(soll_h.difference(pd.DatetimeIndex(df_1h["dt_utc"]).floor("h")))
                # Erste vorhandene Stunde je Kerze (für die Open-Korrektur unten)
                erste_std = d_loc.loc[df_1h.index].dt.hour.groupby(df_1h["Date"]).first()
                letzte_h = d_loc.loc[df_1h.index].dt.hour.groupby(df_1h["Date"]).last()
                # Ältere Lücken zählen (Anzeige in der Datenbasis-Zeile)
                ist_h = df_1h["dt_utc"].dt.floor("h").groupby(df_1h["Date"]).nunique()
                tage_alle = pd.date_range(df_1h["Date"].min(), df_1h["Date"].max(), freq="D")[1:]
                grenzen = (tage_alle + pd.Timedelta(hours=cut_hr)).tz_localize("Europe/Berlin")
                grenzen_e = (tage_alle + pd.Timedelta(days=1, hours=cut_hr)).tz_localize("Europe/Berlin")
                soll_je_tag = pd.Series((grenzen_e - grenzen) / pd.Timedelta(hours=1), index=tage_alle).round().astype(int)
                fehl = (soll_je_tag - ist_h.reindex(tage_alle, fill_value=0)).clip(lower=0)
                if not ignore_open_intraday:
                    fehl = fehl.iloc[:-1]
                fehl = fehl[fehl > 0]

                agg = df_1h.groupby("Date").agg(
                    Open=("Open", "first"),
                    High=("High", "max"),
                    Low=("Low", "min"),
                    Close=("Close", "last"),
                    Volume=("Volume", "sum"),
                ).reset_index()
                # Randstunden reparieren: Close einer Kerze und Open der Folgekerze sind derselbe Zeitpunkt.
                ohne_erste = agg["Date"].map(erste_std).ne(cut_hr)
                ohne_letzte = agg["Date"].map(letzte_h).ne((cut_hr - 1) % 24)
                folgetag = agg["Date"].shift(-1).eq(agg["Date"] + pd.Timedelta(days=1))
                vortag = agg["Date"].shift(1).eq(agg["Date"] - pd.Timedelta(days=1))
                rep_c = ohne_letzte & folgetag & ~ohne_erste.shift(-1, fill_value=True)
                agg.loc[rep_c, "Close"] = agg["Open"].shift(-1)[rep_c]
                rep_o = ohne_erste & vortag
                agg.loc[rep_o, "Open"] = agg["Close"].shift(1)[rep_o]
                agg["High"] = agg[["High", "Open", "Close"]].max(axis=1)
                agg["Low"] = agg[["Low", "Open", "Close"]].min(axis=1)
                # Erste abgeschnittene Start-Kerze verwerfen, falls unvollständig
                if len(agg) > 2:
                    agg = agg.iloc[1:].reset_index(drop=True)
                # Das Close der Kerze mit Datum D fand am Tag D+1 um cut_hr:00 Uhr DE statt -> auf Schluss-Datum D+1 legen!
                # Das Open (= Ausführungskurs) lag dagegen am Tag D -> für Trade-Liste & Chart merken.
                agg["ExecDate"] = agg["Date"]
                agg["Date"] = agg["Date"] + pd.Timedelta(days=1)

                first_d = agg["Date"].min()
                pre = raw_1d[raw_1d["Date"] < first_d].copy()
                pre["ExecDate"] = pre["Date"]
                full = pd.concat([pre, agg], ignore_index=True).sort_values("Date").drop_duplicates("Date", keep="last").reset_index(drop=True)
                full.attrs["wechsel"] = first_d
                full.attrs["luecken"] = {
                    "tage": int(len(fehl)), "stunden": int(fehl.sum()), "von": int(len(tage_alle)),
                    "liste": [(d_f + pd.Timedelta(days=1)).strftime("%d.%m.%Y") + f" ({int(n_f)} h)" for d_f, n_f in fehl.iloc[::-1].head(5).items()],
                }
                if veraltet:
                    _warnung("STOPP", f"Kursdaten unvollständig: Stundenkurse nur bis {letzte_std.strftime('%d.%m.%Y %H:%M')}, benötigt bis {soll_std.strftime('%d.%m.%Y %H:%M')} Uhr DE.")
                elif luecken:
                    txt_l = ", ".join(x.tz_convert("Europe/Berlin").strftime("%H:%M") for x in luecken[:6]) + (" …" if len(luecken) > 6 else "")
                    _warnung("STOPP", f"Lücke in der letzten Tageskerze: {len(luecken)} von {len(soll_h)} Stunden fehlen ({txt_l} Uhr DE).")
                return full, cur, ignore_open_intraday, f"{cut_hr:02d}:00 Uhr DE"
            err_1h = f"HTTP {r.status_code}"
        except Exception as exc:
            err_1h = type(exc).__name__

    _warnung("STOPP", f"Stundenkurse nicht abrufbar ({err_1h}). Anzeige beruht auf dem Tagesschluss 00:00 UTC statt {cut_hr:02d}:00 Uhr DE.")
    _pruefe_tageskerzen(raw_1d, ignore_open_intraday)
    return raw_1d, cur, dropped_1d, "00:00 UTC (01:00 MEZ)"


def fetch_yahoo_crypto(symbol: str, start_fetch: str, ignore_open_intraday: bool = True) -> tuple[pd.DataFrame, str, bool]:
    now_ts = int(time.time())
    p1 = int(pd.Timestamp(start_fetch, tz="UTC").timestamp())
    p2 = now_ts + 86400
    url = (
        f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
        f"?period1={p1}&period2={p2}&interval=1d&includeAdjustedClose=true"
    )
    last_err = None
    for attempt in range(4):
        if attempt:
            time.sleep(2.0 ** attempt)
        try:
            r = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=20)
            if r.status_code == 200:
                js = r.json()["chart"]["result"][0]
                meta = js["meta"]
                cur = meta.get("currency", "EUR")
                rm_px = meta.get("regularMarketPrice")
                rm_ts = meta.get("regularMarketTime")
                if rm_px is not None and rm_ts is not None and symbol not in _LIVE_QUOTE_CACHE:
                    t_live_de = pd.to_datetime(int(rm_ts), unit="s", utc=True).tz_convert("Europe/Berlin").strftime("%d.%m.%Y, %H:%M Uhr")
                    _LIVE_QUOTE_CACHE[symbol] = (float(rm_px), t_live_de)
                ts = js.get("timestamp", [])
                q = js["indicators"]["quote"][0]
                ex_tz = meta.get("exchangeTimezoneName") or "UTC"
                dates = pd.to_datetime(ts, unit="s", utc=True).tz_convert(ex_tz).tz_localize(None).normalize()
                df = pd.DataFrame({
                    "Date": dates,
                    "Open": q["open"],
                    "High": q["high"],
                    "Low": q["low"],
                    "Close": q["close"],
                    "Volume": q.get("volume", [0] * len(ts)),
                }).dropna(subset=["Open", "High", "Low", "Close"])
                df = df[(df["Close"] > 0) & (df["High"] >= df["Low"])].drop_duplicates(subset=["Date"], keep="last").sort_values("Date").reset_index(drop=True)

                dropped_live = False
                if ignore_open_intraday and len(df) > 1:
                    reg = meta.get("currentTradingPeriod", {}).get("regular", {})
                    st_ts, en_ts = reg.get("start"), reg.get("end")
                    today_local = pd.Timestamp.now(tz="UTC").tz_convert(ex_tz).tz_localize(None).normalize()
                    if (st_ts and en_ts and st_ts <= now_ts < en_ts and df["Date"].iloc[-1] == today_local) or (df["Date"].iloc[-1] >= today_local):
                        df = df.iloc[:-1].reset_index(drop=True)
                        dropped_live = True
                return df, cur, dropped_live
            last_err = f"HTTP {r.status_code}"
        except Exception as exc:
            last_err = str(exc)
    raise RuntimeError(f"Fehler beim Laden von {symbol}: {last_err}")


# ------------------------------------------------------------------------------
# 3. KAUSALE MARKTTECHNIK-ENGINE (D1 + W1 + PRICE ACTION + GLEITENDE DURCHSCHNITTE)
# ------------------------------------------------------------------------------
def clean_and_prepare_ohlc(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    if "ExecDate" not in df.columns:
        df["ExecDate"] = df["Date"]
    holi = (df["Open"] == df["High"]) & (df["High"] == df["Low"]) & ((df["Close"] / df["Open"] - 1.0).abs() > 0.05)
    if holi.any():
        df.loc[holi, ["High", "Low"]] = np.repeat(df.loc[holi, "Close"].values[:, None], 2, axis=1)

    # Open = Ausführungskurs: Ob und wodurch er korrigiert wird, darf nur vom Vortags-Close abhängen,
    # nie vom späteren Close derselben Kerze (sonst Look-ahead). BTC handelt 24/7: Open ~ Vortags-Close.
    prev_c = df["Close"].shift(1).fillna(df["Open"])
    bad_open = (df["Open"] / prev_c - 1.0).abs() > 0.20
    if bad_open.any():
        df.loc[bad_open, "Open"] = prev_c[bad_open]
        bad_h = bad_open & (df["High"] > df["Close"] * 1.20)
        df.loc[bad_h, "High"] = df.loc[bad_h, "Close"]

    bmin = df[["Open", "Close"]].min(axis=1)
    bmax = df[["Open", "Close"]].max(axis=1)
    df.loc[df["Low"] < bmin * 0.55, "Low"] = bmin.loc[df["Low"] < bmin * 0.55] * 0.99
    df.loc[df["High"] > bmax * 1.60, "High"] = bmax.loc[df["High"] > bmax * 1.60] * 1.01
    df["High"] = np.maximum(df["High"], np.maximum(df["Open"], df["Close"]))
    df["Low"] = np.minimum(df["Low"], np.minimum(df["Open"], df["Close"]))

    tr = pd.concat([
        df["High"] - df["Low"],
        (df["High"] - df["Close"].shift(1)).abs(),
        (df["Low"] - df["Close"].shift(1)).abs(),
    ], axis=1).max(axis=1)
    df["ATR14"] = tr.rolling(14).mean()
    df["EMA21"] = df["Close"].ewm(span=21, adjust=False).mean()
    df["SMA50"] = df["Close"].rolling(50).mean()
    df["SMA200"] = df["Close"].rolling(200).mean()
    return df


def resample_weekly(df_daily: pd.DataFrame, anchor: str = "W-SUN") -> pd.DataFrame:
    return (
        df_daily.set_index("Date")
        .resample(anchor)
        .agg({"Open": "first", "High": "max", "Low": "min", "Close": "last", "Volume": "sum"})
        .dropna(subset=["Open", "High", "Low", "Close"])
        .reset_index()
    )


def detect_price_action_patterns(df: pd.DataFrame) -> pd.DataFrame:
    h, l, o, c = df["High"].values, df["Low"].values, df["Open"].values, df["Close"].values
    n = len(df)
    is_ib = np.zeros(n, dtype=bool)
    is_bull_ob = np.zeros(n, dtype=bool)
    is_bull_rev = np.zeros(n, dtype=bool)
    for i in range(1, n):
        rng = max(h[i] - l[i], 1e-9)
        if h[i] <= h[i - 1] and l[i] >= l[i - 1]:
            is_ib[i] = True
        if h[i] > h[i - 1] and l[i] < l[i - 1] and c[i] > o[i] and (c[i] - l[i]) / rng >= 0.60:
            is_bull_ob[i] = True
        if l[i] <= l[i - 1] and c[i] > o[i] and (c[i] - l[i]) / rng >= 0.65:
            is_bull_rev[i] = True
    out = df.copy()
    out["Is_IB"] = is_ib
    out["Is_BullOB"] = is_bull_ob
    out["Is_BullRev"] = is_bull_rev
    return out


def compute_markttechnik_state(bars: pd.DataFrame, k: int = 3) -> pd.DataFrame:
    highs, lows = bars["High"].values, bars["Low"].values
    opens, closes = bars["Open"].values, bars["Close"].values
    n = len(bars)

    swings: list[dict] = []
    trend, phase = 0, "NEUTRAL"
    p1 = p2 = p3 = tent_p3 = np.nan
    p2_idx = p3_idx = tent_p3_idx = -1
    records = []

    for t in range(n):
        if t >= 2 * k:
            p = t - k
            win_h = highs[p - k : p + k + 1]
            win_l = lows[p - k : p + k + 1]
            is_ph = (highs[p] == np.max(win_h)) and (highs[p] > np.max(highs[p + 1 : p + k + 1]))
            is_pl = (lows[p] == np.min(win_l)) and (lows[p] < np.min(lows[p + 1 : p + k + 1]))
            cands = []
            if is_ph and is_pl:
                cands = [("L", lows[p]), ("H", highs[p])] if closes[p] >= opens[p] else [("H", highs[p]), ("L", lows[p])]
            elif is_ph:
                cands = [("H", highs[p])]
            elif is_pl:
                cands = [("L", lows[p])]
            for st, sv in cands:
                if not swings or swings[-1]["type"] != st:
                    swings.append({"idx": p, "type": st, "price": sv, "conf": t})
                elif st == "H" and sv > swings[-1]["price"]:
                    swings[-1] = {"idx": p, "type": st, "price": sv, "conf": t}
                elif st == "L" and sv < swings[-1]["price"]:
                    swings[-1] = {"idx": p, "type": st, "price": sv, "conf": t}

        if trend == 1 and closes[t] < p3:
            trend, phase, tent_p3, tent_p3_idx = 0, "NEUTRAL", np.nan, -1
        elif trend == -1 and closes[t] > p3:
            trend, phase, tent_p3, tent_p3_idx = 0, "NEUTRAL", np.nan, -1

        if len(swings) >= 3:
            s1, s2, s3 = swings[-3], swings[-2], swings[-1]
            if trend != 1 and s1["type"] == "L" and s2["type"] == "H" and s3["type"] == "L" and s3["price"] > s1["price"]:
                seg_h, seg_l = highs[s3["idx"] + 1 : t + 1], lows[s3["idx"] + 1 : t + 1]
                if len(seg_h) > 0 and np.max(seg_h) > s2["price"] and np.min(seg_l) >= s3["price"]:
                    trend, p1, p2, p2_idx, p3, p3_idx = 1, s1["price"], max(s2["price"], float(np.max(seg_h))), s3["idx"] + 1 + int(np.argmax(seg_h)), s3["price"], s3["idx"]
                    tent_p3, tent_p3_idx, phase = np.nan, -1, "BEWEGUNG"
            elif trend != -1 and s1["type"] == "H" and s2["type"] == "L" and s3["type"] == "H" and s3["price"] < s1["price"]:
                seg_l, seg_h = lows[s3["idx"] + 1 : t + 1], highs[s3["idx"] + 1 : t + 1]
                if len(seg_l) > 0 and np.min(seg_l) < s2["price"] and np.max(seg_h) <= s3["price"]:
                    trend, p1, p2, p2_idx, p3, p3_idx = -1, s1["price"], min(s2["price"], float(np.min(seg_l))), s3["idx"] + 1 + int(np.argmin(seg_l)), s3["price"], s3["idx"]
                    tent_p3, tent_p3_idx, phase = np.nan, -1, "BEWEGUNG"

        if trend == 0 and len(swings) >= 2:
            last_sh = next((s for s in reversed(swings) if s["type"] == "H"), None)
            last_sl = next((s for s in reversed(swings) if s["type"] == "L"), None)
            if last_sh is not None and last_sl is not None:
                if last_sl["idx"] > last_sh["idx"] and highs[t] > last_sh["price"] and closes[t] > last_sh["price"]:
                    low_since = float(np.min(lows[last_sh["idx"] : t + 1]))
                    low_idx = last_sh["idx"] + int(np.argmin(lows[last_sh["idx"] : t + 1]))
                    trend, p1, p2, p2_idx, p3, p3_idx = 1, low_since, highs[t], t, low_since, low_idx
                    tent_p3, tent_p3_idx, phase = np.nan, -1, "BEWEGUNG"
                elif last_sh["idx"] > last_sl["idx"] and lows[t] < last_sl["price"] and closes[t] < last_sl["price"]:
                    high_since = float(np.max(highs[last_sl["idx"] : t + 1]))
                    high_idx = last_sl["idx"] + int(np.argmax(highs[last_sl["idx"] : t + 1]))
                    trend, p1, p2, p2_idx, p3, p3_idx = -1, high_since, lows[t], t, high_since, high_idx
                    tent_p3, tent_p3_idx, phase = np.nan, -1, "BEWEGUNG"

        if trend == 1:
            if len(swings) >= 2 and swings[-1]["type"] == "L" and swings[-2]["type"] == "H":
                l_sw, h_sw = swings[-1], swings[-2]
                if l_sw["idx"] > p3_idx and l_sw["price"] > p3:
                    if l_sw["idx"] < t and np.max(highs[l_sw["idx"] + 1 : t + 1]) > h_sw["price"]:
                        p3, p3_idx, tent_p3, tent_p3_idx = l_sw["price"], l_sw["idx"], np.nan, -1
                    else:
                        tent_p3, tent_p3_idx = l_sw["price"], l_sw["idx"]
            if highs[t] > p2:
                if not np.isnan(tent_p3) and tent_p3 > p3:
                    p3, p3_idx, tent_p3, tent_p3_idx = tent_p3, tent_p3_idx, np.nan, -1
                p2, p2_idx, phase = highs[t], t, "BEWEGUNG"
            elif closes[t] < p2:
                phase = "KORREKTUR"
        elif trend == -1:
            if len(swings) >= 2 and swings[-1]["type"] == "H" and swings[-2]["type"] == "L":
                h_sw, l_sw = swings[-1], swings[-2]
                if h_sw["idx"] > p3_idx and h_sw["price"] < p3:
                    if h_sw["idx"] < t and np.min(lows[h_sw["idx"] + 1 : t + 1]) < l_sw["price"]:
                        p3, p3_idx, tent_p3, tent_p3_idx = h_sw["price"], h_sw["idx"], np.nan, -1
                    else:
                        tent_p3, tent_p3_idx = h_sw["price"], h_sw["idx"]
            if lows[t] < p2:
                if not np.isnan(tent_p3) and tent_p3 < p3:
                    p3, p3_idx, tent_p3, tent_p3_idx = tent_p3, tent_p3_idx, np.nan, -1
                p2, p2_idx, phase = lows[t], t, "BEWEGUNG"
            elif closes[t] > p2:
                phase = "KORREKTUR"

        records.append({
            "Date": bars["Date"].iloc[t],
            "Trend": trend,
            "Phase": phase,
            "P2": p2 if trend != 0 else np.nan,
            "P3": p3 if trend != 0 else np.nan,
        })
    return pd.DataFrame(records)


def prepare_pro_dataframe(raw_df: pd.DataFrame, weekly_anchor: str = "W-SUN") -> pd.DataFrame:
    df_pa = detect_price_action_patterns(clean_and_prepare_ohlc(raw_df))
    df_w = resample_weekly(df_pa, anchor=weekly_anchor)
    st_w = compute_markttechnik_state(df_w, k=2)
    st_d = compute_markttechnik_state(df_pa, k=3)
    wmap = st_w[["Date", "Trend", "Phase", "P2", "P3"]].rename(
        columns={"Date": "W_Date", "Trend": "W_Trend", "Phase": "W_Phase", "P2": "W_P2", "P3": "W_P3"}
    )
    cols = ["Date", "ExecDate", "Open", "High", "Low", "Close", "ATR14", "EMA21", "SMA50", "SMA200", "Is_IB", "Is_BullOB", "Is_BullRev"]
    merged = pd.merge_asof(
        df_pa[cols].sort_values("Date"),
        wmap.sort_values("W_Date"),
        left_on="Date",
        right_on="W_Date",
        direction="backward",
        allow_exact_matches=True,
    )
    for col in ["Trend", "Phase", "P2", "P3"]:
        merged["D_" + col] = st_d[col].values
    return merged


# ------------------------------------------------------------------------------
# 4. SIMULATION & METRIKEN
# ------------------------------------------------------------------------------
def _calc_series_stats(series: pd.Series, dt_s: pd.Series, start_cap: float) -> dict:
    s = series.astype(float)
    r = s.pct_change().dropna()
    cal_days = max(1, (dt_s.iloc[-1] - dt_s.iloc[0]).days)
    yrs = cal_days / 365.25
    end_eur = float(s.iloc[-1])
    tot_ret_pct = (end_eur / max(start_cap, 1e-9) - 1.0) * 100.0
    cagr_pct = ((end_eur / start_cap) ** (1.0 / yrs) - 1.0) * 100.0 if (cal_days >= 60 and end_eur > 0) else 0.0
    ann_f = 365.0
    sharpe = float((r.mean() * ann_f) / (r.std() * np.sqrt(ann_f))) if (len(r) >= 10 and r.std() > 0) else 0.0
    down = float(np.sqrt((np.minimum(r, 0.0) ** 2).mean()) * np.sqrt(ann_f)) if len(r) >= 10 else 0.0
    sortino = float((r.mean() * ann_f) / down) if down > 1e-12 else 0.0
    dd = (s / s.cummax() - 1.0) * 100.0
    max_dd = float(dd.min())
    calmar = float(cagr_pct / abs(max_dd)) if abs(max_dd) > 0.05 else 0.0
    return {
        "end_eur": round(end_eur, 2),
        "tot_ret_pct": round(tot_ret_pct, 2),
        "cagr_pct": round(cagr_pct, 2),
        "sharpe": round(sharpe, 2),
        "sortino": round(sortino, 2),
        "calmar": round(calmar, 2),
        "max_dd_pct": round(max_dd, 2),
    }


def simulate_pro_strategy(
    m: pd.DataFrame,
    strat_id: str,
    label: str,
    mode: str,
    sizing: str,
    trail_mode: str,
    start_iso: str,
    end_iso: str = "",
    check_label: str = "00:00 UTC",
) -> dict:
    df = m.copy()
    if end_iso:
        df = df[df["Date"] <= pd.Timestamp(end_iso)].reset_index(drop=True)

    cal = pd.DatetimeIndex(df["Date"])
    ex_cal = pd.DatetimeIndex(df["ExecDate"])  # tatsächlicher Ausführungstag des Open
    n = len(cal)
    O = df["Open"].values.astype(float)
    L = df["Low"].values.astype(float)
    C = df["Close"].values.astype(float)
    ATR14 = df["ATR14"].values.astype(float)
    EMA21 = df["EMA21"].values.astype(float)
    SMA50 = df["SMA50"].values.astype(float)
    SMA200 = df["SMA200"].values.astype(float)
    W_TR = df["W_Trend"].fillna(0).astype(int).values
    W_P3 = df["W_P3"].values.astype(float)
    D_TR = df["D_Trend"].fillna(0).astype(int).values
    D_PH = df["D_Phase"].values
    D_P2 = df["D_P2"].values.astype(float)
    D_P3 = df["D_P3"].values.astype(float)
    IB = df["Is_IB"].values
    REV = df["Is_BullRev"].values
    OB = df["Is_BullOB"].values

    fee = FEE_BPS / 10000.0
    fix_fee = float(FIXGEBUEHR_EUR)
    start_cap = float(START_KAPITAL_EUR)

    start_ts = pd.Timestamp(start_iso)
    start_idx = int(np.searchsorted(cal, start_ts))
    t_init = start_idx - 1 if 0 < start_idx < n else start_idx
    if t_init >= n:
        raise RuntimeError(f"Startdatum {start_iso} liegt nach letztem verfügbaren Datum {cal[-1].date()}.")

    cash = start_cap
    pos: Optional[list] = None
    pending: Optional[tuple[float, str]] = None
    trades: list[dict] = []
    eq_hist: list[dict] = []
    bh_btc = start_cap / (C[t_init] * (1.0 + fee))
    prev_eq = start_cap

    for t in range(t_init, n):
        if pos is not None and pos[7]:
            ex_px = O[t] * (1.0 - fee)
            proc = max(0.0, pos[0] * ex_px - fix_fee)
            cash += proc
            trades.append({
                "Setup": pos[9],
                # Ausführungstag je Kerze: UTC-Tageskerzen und DE-Kerzen sind unterschiedlich datiert.
                "Kaufdatum": ex_cal[pos[4]].strftime("%Y-%m-%d"),
                "Verkaufsdatum": ex_cal[t].strftime("%Y-%m-%d"),
                "BTC": round(float(pos[0]), 6),
                "Kaufkurs_EUR": round(float(pos[1]), 2),
                "Verkaufskurs_EUR": round(float(ex_px), 2),
                "Kauf_EUR": round(float(pos[6]), 2),
                "Erloes_EUR": round(float(proc), 2),
                "PnL_EUR": round(float(proc - pos[6]), 2),
                "PnL_%": round(float((proc / pos[6] - 1.0) * 100.0), 2),
                "R_Mult": round(float((ex_px - pos[1]) / max(pos[5], 1e-9)), 2),
                "Tage": int(t - pos[4]),
                "Grund": pos[8],
            })
            pos = None

        if pending is not None and pos is None:
            stp_p, s_name = pending
            pending = None
            o = O[t]
            if o > stp_p and cash > MIN_ORDER_EUR + fix_fee:
                fill = o * (1.0 + fee)
                rps = fill - stp_p
                if rps > 0:
                    if sizing == "all_in":
                        order_eur = float(int((max(0.0, cash - fix_fee) + 1e-9) // 5.0) * 5.0)
                    else:
                        rp = float(sizing.split("_")[1])
                        ideal = min((prev_eq * rp / rps) * fill, prev_eq) - fix_fee
                        order_eur = min(
                            float(int((max(0.0, ideal) + 1e-9) // 5.0) * 5.0),
                            float(int((max(0.0, cash - fix_fee) + 1e-9) // 5.0) * 5.0),
                        )
                    if order_eur >= MIN_ORDER_EUR:
                        cash = max(0.0, cash - (order_eur + fix_fee))
                        pos = [order_eur / fill, fill, stp_p, max(fill, C[t]), t, rps, order_eur + fix_fee, False, "", s_name]

        c, atr = C[t], ATR14[t]
        if pos is not None:
            pos[3] = max(pos[3], c)
            if not pos[7]:
                ex_reason = ""
                if c <= pos[2]:
                    ex_reason = f"Stop ({_eur_de(c, 0)} <= {_eur_de(pos[2], 0)})"
                elif mode == "orig":
                    if W_TR[t] == -1:
                        ex_reason = "W1-Abwärtstrend (-1)"
                    elif (t - pos[4]) >= 70 and c <= pos[1]:
                        ex_reason = "Zeitstopp (10W / 70T)"
                else:
                    if not np.isnan(SMA50[t]) and c < SMA50[t]:
                        ex_reason = f"Close < SMA50 ({_eur_de(SMA50[t], 0)})"
                    elif not np.isnan(SMA200[t]) and c < SMA200[t]:
                        ex_reason = f"Close < SMA200 ({_eur_de(SMA200[t], 0)})"
                if ex_reason:
                    pos[7], pos[8] = True, ex_reason
                elif not np.isnan(atr) and atr > 0:
                    cands = []
                    if W_TR[t] == 1 and not np.isnan(W_P3[t]):
                        cands.append(W_P3[t] - 0.5 * atr)
                    if trail_mode == "dp3_on_profit" and c >= pos[1] * 1.25 and D_TR[t] == 1 and not np.isnan(D_P3[t]):
                        cands.append(D_P3[t] - 0.5 * atr)
                    for cs in cands:
                        if cs < c and cs > pos[2]:
                            pos[2] = float(cs)

        if pos is None and t >= 200 and not np.isnan(atr) and atr > 0:
            if mode == "orig":
                if W_TR[t] == 1 and D_TR[t] == 1:
                    stp_c, s_nm = np.nan, ""
                    if D_PH[t] == "KORREKTUR" and not np.isnan(D_P3[t]) and not np.isnan(D_P2[t]) and D_P2[t] > D_P3[t]:
                        corr_low = float(np.min(L[max(0, t - 9) : t + 1]))
                        retrace = (D_P2[t] - corr_low) / max(D_P2[t] - D_P3[t], 1e-9)
                        if 0.30 <= retrace <= 0.80 and (IB[t] or REV[t] or OB[t]):
                            stp_c, s_nm = float(D_P3[t] - 0.5 * atr), "P3-Korrektur"
                    if np.isnan(stp_c) and not (W_TR[t - 1] == 1 and D_TR[t - 1] == 1) and not np.isnan(D_P3[t]):
                        stp_c, s_nm = float(D_P3[t] - 0.5 * atr), "MTF-Alignment"
                    if np.isnan(stp_c) and D_PH[t] == "KORREKTUR" and c < D_P2[t] and not np.isnan(D_P2[t]):
                        corr_low = float(np.min(L[max(0, t - 9) : t + 1]))
                        stp_c, s_nm = float(corr_low - 0.75 * atr), "P2-Ausbruch"
                    if not np.isnan(stp_c):
                        stp_c = min(stp_c, float(c - 2.5 * atr))
                        if stp_c > 0:
                            pending = (stp_c, s_nm)
            else:
                if (
                    D_TR[t] == 1
                    and not np.isnan(EMA21[t]) and c > EMA21[t]
                    and not np.isnan(SMA50[t]) and c > SMA50[t]
                    and not np.isnan(SMA200[t]) and c > SMA200[t]
                ):
                    stp_c = float(D_P3[t] - 0.5 * atr) if not np.isnan(D_P3[t]) else float(c - 2.5 * atr)
                    stp_c = min(stp_c, float(c - 2.5 * atr))
                    if stp_c > 0:
                        s_nm = "D1+EMA21 (W1+)" if W_TR[t] == 1 else "D1+EMA21 (Früh)"
                        pending = (stp_c, s_nm)

        pv = (pos[0] * c) if pos is not None else 0.0
        tot = cash + pv
        prev_eq = tot
        eq_hist.append({
            "Datum": cal[t],
            "Equity_EUR": tot,
            "BH_EUR": bh_btc * c,
            "Alloc_%": (pv / max(tot, 1e-9)) * 100.0,
            "Close_EUR": c,
            "Stop_EUR": float(pos[2]) if pos is not None else np.nan,
        })

    eq_df = pd.DataFrame(eq_hist)
    trades_df = pd.DataFrame(trades)
    dt_s = pd.to_datetime(eq_df["Datum"])
    st = _calc_series_stats(eq_df["Equity_EUR"], dt_s, start_cap)
    bh = _calc_series_stats(eq_df["BH_EUR"], dt_s, start_cap)
    if len(trades_df) > 0:
        pnl = trades_df["PnL_EUR"]
        wins, losses = pnl[pnl > 0], pnl[pnl <= 0]
        pf = float(wins.sum() / abs(losses.sum())) if losses.sum() < 0 else (99.99 if wins.sum() > 0 else 0.0)
        win_pct = float((pnl > 0).mean() * 100.0)
    else:
        pf, win_pct = 0.0, 0.0

    t_last = n - 1
    c_last = float(C[t_last])
    einstieg: dict = {}
    if pos is not None:
        einstieg = {
            "Kauf": ex_cal[pos[4]].strftime("%d.%m.%Y"),
            "Kaufkurs_EUR": round(float(pos[1]), 2),
            "Haltetage": int((cal[t_last] - ex_cal[pos[4]]).days),
            "Gewinn_%": round((c_last / float(pos[1]) - 1.0) * 100.0, 2),
        }
        if pos[7]:
            action_now = f"VERKAUFEN ({check_label})"
            detail = {**einstieg, "Grund": pos[8], "BTC": round(pos[0], 6), "Wert_EUR": round(pos[0] * c_last, 2)}
        else:
            action_now = "HALTEN (Position offen)"
            detail = {**einstieg, "Stop_EUR": round(pos[2], 2), "Wert_EUR": round(pos[0] * c_last, 2)}
    elif pending is not None:
        stp_p, s_nm = pending
        action_now = f"KAUFEN ({check_label})"
        detail = {"Setup": s_nm, "Min_Stop_EUR": round(stp_p, 2), "Close_EUR": round(c_last, 2)}
    else:
        action_now = "CASH / ABWARTEN (Schutz aktiv)"
        detail = {"Hinweis": "Alle 4 Einstiegs-Ampeln müssen grün sein."}
        if trades:
            lt = trades[-1]
            detail.update({
                "Letzter_Verkauf": pd.Timestamp(lt["Verkaufsdatum"]).strftime("%d.%m.%Y"),
                "Letzter_Verkaufskurs_EUR": lt["Verkaufskurs_EUR"],
                "Letztes_Ergebnis_%": lt["PnL_%"],
            })

    return {
        "id": strat_id,
        "label": label,
        "eq_df": eq_df,
        "trades_df": trades_df,
        "stats": {
            **st, "bh": bh,
            "time_in_pct": round(float((eq_df["Alloc_%"] > 0.1).mean() * 100.0), 1),
            "trades": len(trades_df),
            "win_pct": round(win_pct, 1),
            "pf": round(pf, 2),
        },
        "action_now": action_now,
        "detail": detail,
        "last_date": cal[t_last].strftime("%Y-%m-%d"),
        "last_close": round(c_last, 2),
    }


# ------------------------------------------------------------------------------
# 5. CHARTS & COCKPIT-HTML
# ------------------------------------------------------------------------------
def plot_live_180d_chart(eq_df: pd.DataFrame, m: pd.DataFrame, trades_df: pd.DataFrame, save_path: str, check_label: str = "00:00 UTC", days: int = 180, intraday_fallback: bool = False) -> None:
    sub_m = m.tail(31 if days == 30 else 8 if days == 7 else 180).copy().reset_index(drop=True)
    sub_eq = eq_df[eq_df["Datum"].isin(sub_m["Date"])].copy()
    dt_s = pd.to_datetime(sub_m["Date"])

    plt.rcParams.update({
        "font.family": "DejaVu Sans", "font.size": 10,
        "axes.titlesize": 11.5, "axes.titleweight": "bold",
        "axes.grid": True, "grid.alpha": 0.25,
    })
    fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(13.6, 7.4), sharex=True, gridspec_kw={"height_ratios": [2.4, 0.85]})

    eq_map = sub_eq.set_index("Datum")["Alloc_%"]
    in_pos = [(eq_map.get(d, 0.0) > 0.1) for d in dt_s]
    ex_s = pd.to_datetime(sub_m["ExecDate"])
    in_b, b_st = False, None
    # Allokation wird zum Kerzenschluss erfasst; Positionswechsel erfolgen am Kerzen-Open (ExecDate).
    for i, flag in enumerate(in_pos):
        if flag and not in_b:
            in_b, b_st = True, max(dt_s.iloc[0], ex_s.iloc[i])
        elif not flag and in_b:
            ax1.axvspan(b_st, max(b_st, ex_s.iloc[i]), color="#dcfce7", alpha=0.55, zorder=0)
            in_b = False
    if in_b and b_st is not None:
        ax1.axvspan(b_st, dt_s.iloc[-1], color="#dcfce7", alpha=0.55, zorder=0)

    ax1.plot(dt_s, sub_m["Close"], color="#0f172a", lw=2.0, label=f"BTC-EUR Close ({_eur_de(sub_m['Close'].iloc[-1], 0)})")
    # Nur optisch: ein gerades Schlussstück bis zum zuletzt abgefragten Kurs.
    # Es werden keine Stundenkurse gespeichert und keine Signale verändert.
    live = _LIVE_QUOTE_CACHE.get(SYMBOL)
    if live and "Uhr DE" in check_label:
        try:
            hour = _parse_check_hour_de(check_label)
            live_at = pd.to_datetime(live[1], format="%d.%m.%Y, %H:%M Uhr")
            signal_at = dt_s.iloc[-1] + pd.Timedelta(hours=hour)
            elapsed = live_at - signal_at
            live_px = float(live[0])
            if pd.Timedelta(0) < elapsed <= pd.Timedelta(days=3) and np.isfinite(live_px) and live_px > 0:
                display_time = dt_s.iloc[-1] + elapsed
                ax1.plot([dt_s.iloc[-1], display_time], [float(sub_m["Close"].iloc[-1]), live_px], color="#0f172a", lw=2.0, zorder=4)
        except (ValueError, TypeError, OverflowError):
            pass

    ax1.plot(dt_s, sub_m["EMA21"], color="#16a34a", lw=1.35, label=f"EMA21 ({_eur_de(sub_m['EMA21'].iloc[-1], 0)}) — Momentum")
    ax1.plot(dt_s, sub_m["SMA50"], color="#2563eb", lw=1.55, label=f"SMA50 ({_eur_de(sub_m['SMA50'].iloc[-1], 0)}) — Schnell-Exit")
    ax1.plot(dt_s, sub_m["SMA200"], color="#d97706", lw=1.65, ls="--", label=f"SMA200 ({_eur_de(sub_m['SMA200'].iloc[-1], 0)}) — Makro-Filter")

    d_p3_last = sub_m["D_P3"].iloc[-1]
    w_p3_last = sub_m["W_P3"].iloc[-1]
    if not np.isnan(d_p3_last):
        ax1.axhline(d_p3_last, color="#dc2626", lw=0.95, ls=":", alpha=0.75, label=f"Aktueller D1-P3 ({_eur_de(d_p3_last, 0)})")
    if not np.isnan(w_p3_last):
        ax1.axhline(w_p3_last, color="#7c3aed", lw=0.95, ls=":", alpha=0.75, label=f"Aktueller W1-P3 ({_eur_de(w_p3_last, 0)})")
    if sub_eq["Stop_EUR"].notna().any():
        ax1.plot(pd.to_datetime(sub_eq["Datum"]), sub_eq["Stop_EUR"], color="#dc2626", lw=1.6, ls="-.", label="Aktiver Trailing-Stop (€)")

    if len(trades_df) > 0:
        d_min = dt_s.iloc[0]
        b_sub = trades_df[pd.to_datetime(trades_df["Kaufdatum"]) >= d_min]
        s_sub = trades_df[pd.to_datetime(trades_df["Verkaufsdatum"]) >= d_min]
        if len(b_sub) > 0:
            ax1.scatter(pd.to_datetime(b_sub["Kaufdatum"]), b_sub["Kaufkurs_EUR"], marker="^", color="#16a34a", s=95, edgecolor="#052e16", zorder=6, label=f"Simulierter Kauf am Open ({check_label})")
        if len(s_sub) > 0:
            ax1.scatter(pd.to_datetime(s_sub["Verkaufsdatum"]), s_sub["Verkaufskurs_EUR"], marker="v", color="#dc2626", s=95, edgecolor="#450a0a", zorder=6, label=f"Simulierter Verkauf am Open ({check_label})")

    ax1.yaxis.set_major_formatter(mticker.FuncFormatter(lambda x, _: _eur_de(x, 0)))
    ax1.set_ylabel("BTC-EUR (€)")
    fallback_text = " · Stundenkurse nicht verfügbar, Tagesdaten" if intraday_fallback else ""
    ax1.set_title(f"Bitcoin (BTC-EUR) — Letzte {days} Tage · Signalstand {dt_s.iloc[-1].strftime('%d.%m.%Y')} {check_label}{fallback_text}", pad=10)
    ax1.legend(loc="upper left", fontsize=8.3, framealpha=0.94, ncol=2)

    d_tr = sub_m["D_Trend"].fillna(0).values
    w_tr = sub_m["W_Trend"].fillna(0).values
    ax2.step(dt_s, w_tr, where="post", color="#7c3aed", lw=1.8, label=f"W1-Trend (aktuell {int(w_tr[-1]):+d})")
    ax2.step(dt_s, d_tr, where="post", color="#0284c7", lw=1.4, alpha=0.9, label=f"D1-Trend (aktuell {int(d_tr[-1]):+d})")
    ax2.axhline(0, color="#64748b", lw=0.8, ls="--")
    ax2.set_yticks([-1, 0, 1])
    ax2.set_yticklabels(["-1 (Abwärts)", "0 (Neutral)", "+1 (Aufwärts)"])
    ax2.set_ylim(-1.35, 1.35)
    ax2.set_xlabel("Datum")
    ax2.xaxis.set_major_locator(mdates.AutoDateLocator(minticks=5, maxticks=9))
    ax2.xaxis.set_major_formatter(mdates.DateFormatter("%d.%m.%Y"))
    ax2.legend(loc="lower left", fontsize=8.5, framealpha=0.94, ncol=2)

    plt.tight_layout()
    fig.savefig(save_path, dpi=150, bbox_inches="tight", pad_inches=0.2)
    plt.close(fig)


def _kerzenzeit_de(datum: pd.Series, check_label: str, schluss: bool) -> pd.Series:
    """Deutsche Ortszeit von Kerzenschluss (Date) bzw. Kerzen-Open (ExecDate)."""
    d = pd.to_datetime(pd.Series(datum))
    if "Uhr DE" in check_label:
        return d + pd.Timedelta(hours=_parse_check_hour_de(check_label) or 0)
    if schluss:  # UTC-Tageskerze D schließt um 00:00 UTC am Folgetag
        d = d + pd.Timedelta(days=1)
    return d.dt.tz_localize("UTC").dt.tz_convert("Europe/Berlin").dt.tz_localize(None)


def plot_intraday_30d_chart(eq_df: pd.DataFrame, m: pd.DataFrame, trades_df: pd.DataFrame, save_path: str, check_label: str) -> None:
    """30-Tage-Ansicht aus Yahoo-Stundenkerzen; 09-Uhr-Indikatoren bleiben unverändert."""
    try:
        resp = requests.get(
            f"https://query1.finance.yahoo.com/v8/finance/chart/{SYMBOL}",
            params={"range": "31d", "interval": "1h"},
            headers={"User-Agent": "Mozilla/5.0"}, timeout=20,
        )
        resp.raise_for_status()
        result = resp.json()["chart"]["result"][0]
        timestamps = result["timestamp"]
        closes = result["indicators"]["quote"][0]["close"]
        now_utc = pd.Timestamp.now(tz="UTC")
        rows = []
        for epoch, close in zip(timestamps, closes):
            if close is None or not np.isfinite(float(close)) or float(close) <= 0:
                continue
            start = pd.Timestamp(int(epoch), unit="s", tz="UTC")
            # Yahoo kann zusätzlich einen unregelmäßigen Live-Snapshot liefern.
            if start.minute != 0 or start.second != 0:
                continue
            bar_end = start + pd.Timedelta(hours=1)
            if bar_end <= now_utc:
                rows.append((bar_end, float(close)))
        meta = result.get("meta") or {}
        if meta.get("regularMarketTime") and meta.get("regularMarketPrice"):
            quote_at = pd.Timestamp(int(meta["regularMarketTime"]), unit="s", tz="UTC")
            px = float(meta["regularMarketPrice"])
            if quote_at <= now_utc + pd.Timedelta(minutes=1) and np.isfinite(px) and px > 0:
                rows.append((quote_at, px))
        hourly = pd.DataFrame(rows, columns=["utc", "price"]).drop_duplicates("utc", keep="last").sort_values("utc")
        hourly = hourly[hourly["utc"] >= now_utc - pd.Timedelta(days=30)]
        if len(hourly) < 2:
            raise RuntimeError("Zu wenige Stundenkurse")
        hourly["local"] = hourly["utc"].dt.tz_convert("Europe/Berlin").dt.tz_localize(None)
        # Fehlende Stunden explizit unterbrechen statt geradlinig erfinden.
        xs, ys = [], []
        last_utc = None
        for row in hourly.itertuples():
            if last_utc is not None and row.utc - last_utc > pd.Timedelta(minutes=90):
                xs.append(row.local - pd.Timedelta(seconds=1))
                ys.append(np.nan)
            xs.append(row.local)
            ys.append(row.price)
            last_utc = row.utc
        daily = m.tail(33).copy()
        dates = _kerzenzeit_de(daily["Date"], check_label, schluss=True)
        plt.rcParams.update({"font.family": "DejaVu Sans", "font.size": 10, "axes.titlesize": 11.5, "axes.titleweight": "bold", "axes.grid": True, "grid.alpha": 0.25})
        fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(13.6, 7.4), sharex=True, gridspec_kw={"height_ratios": [2.4, 0.85]})
        # Geöffnete Modellposition: Allokation zum Kerzenschluss wird auf
        # die simulierte Ausführung am Kerzenbeginn zurückdatiert.
        eq_recent = eq_df.tail(34).copy()
        t_eq = _kerzenzeit_de(eq_recent["Datum"], check_label, schluss=True)
        t_open = _kerzenzeit_de(eq_recent["Datum"].map(m.set_index("Date")["ExecDate"]), check_label, schluss=False)
        active = eq_recent["Alloc_%"].fillna(0).values > .1
        position_start = None
        for boundary, is_open in zip(t_open, active):
            if is_open and position_start is None:
                position_start = boundary
            elif not is_open and position_start is not None:
                ax1.axvspan(position_start, boundary, color="#dcfce7", alpha=.55, zorder=0)
                position_start = None
        if position_start is not None:
            ax1.axvspan(position_start, hourly["local"].iloc[-1], color="#dcfce7", alpha=.55, zorder=0)
        ax1.plot(xs, ys, color="#0f172a", lw=2.0, label="BTC-EUR Stundenkurse + letzter Kurs")
        # Ausschliesslich grafische Verbindung der abgeschlossenen Tageswerte.
        # Zwischenwerte sind interpoliert, nicht die tatsaechlich gueltigen Signale.
        # Nach dem letzten Tageswert waagerecht bis zum aktuellen Kurs verlaengern.
        for col, color, width, style in [("EMA21", "#16a34a", 1.35, "-"),
                                         ("SMA50", "#2563eb", 1.55, "-"),
                                         ("SMA200", "#d97706", 1.65, "--")]:
            line_dates = list(dates)
            line_values = list(daily[col])
            if line_dates and hourly["local"].iloc[-1] > line_dates[-1]:
                line_dates.append(hourly["local"].iloc[-1])
                line_values.append(line_values[-1])
            ax1.plot(line_dates, line_values, color=color, lw=width, ls=style,
                     label=f"{col} (Tageswerte, grafisch verbunden)")
        if pd.notna(daily["D_P3"].iloc[-1]):
            ax1.axhline(float(daily["D_P3"].iloc[-1]), color="#dc2626", lw=.95, ls=":", alpha=.75, label="Aktueller D1-P3")
        if pd.notna(daily["W_P3"].iloc[-1]):
            ax1.axhline(float(daily["W_P3"].iloc[-1]), color="#7c3aed", lw=.95, ls=":", alpha=.75, label="Aktueller W1-P3")
        if eq_recent["Stop_EUR"].notna().any():
            ax1.step(t_eq, eq_recent["Stop_EUR"], where="post", color="#dc2626", lw=1.5, ls="-.", label="Aktiver Trailing-Stop")
        if len(trades_df):
            start_cut = hourly["local"].iloc[0].normalize()
            for col, price_col, symbol, color, caption in [
                ("Kaufdatum", "Kaufkurs_EUR", "^", "#16a34a", "Simulierter Kauf"),
                ("Verkaufsdatum", "Verkaufskurs_EUR", "v", "#dc2626", "Simulierter Verkauf")]:
                selected = trades_df[pd.to_datetime(trades_df[col]) >= start_cut]
                if not selected.empty:
                    ax1.scatter(_kerzenzeit_de(selected[col], check_label, schluss=False), selected[price_col], marker=symbol, s=80, color=color, edgecolor="#1f2937", zorder=6, label=caption)
        ax1.yaxis.set_major_formatter(mticker.FuncFormatter(lambda x, _: _eur_de(x, 0)))
        ax1.set_ylabel("BTC-EUR (€)")
        last_label = hourly["local"].iloc[-1].strftime("%d.%m.%Y %H:%M")
        ax1.set_title(f"Bitcoin (BTC-EUR) — Letzte 30 Tage · letzter Kurs {last_label} Uhr DE", pad=10)
        ax1.legend(loc="upper left", fontsize=8.3, framealpha=.94, ncol=2)
        ax2.step(dates, daily["W_Trend"].fillna(0), where="post", color="#7c3aed", lw=1.8, label="W1-Trend (Signalstand)")
        ax2.step(dates, daily["D_Trend"].fillna(0), where="post", color="#0284c7", lw=1.4, label="D1-Trend (Signalstand)")
        ax2.axhline(0, color="#64748b", lw=.8, ls="--")
        ax2.set_yticks([-1,0,1]); ax2.set_yticklabels(["-1 (Abwärts)","0 (Neutral)","+1 (Aufwärts)"])
        ax2.set_ylim(-1.35,1.35); ax2.set_xlabel("Datum und Uhrzeit (Deutschland)")
        ax2.xaxis.set_major_locator(mdates.AutoDateLocator(minticks=5, maxticks=9))
        ax2.xaxis.set_major_formatter(mdates.DateFormatter("%d.%m."))
        ax2.legend(loc="lower left", fontsize=8.5, framealpha=.94, ncol=2)
        ax1.set_xlim(xs[0], xs[-1] + pd.Timedelta(hours=10))
        plt.tight_layout(); fig.savefig(save_path, dpi=150, bbox_inches="tight", pad_inches=.2); plt.close(fig)
        print(f"📈 30-Tage-Chart: {len(hourly)} Stunden-/Kurspunkte bis {last_label} Uhr DE.")
    except Exception as exc:
        print(f"⚠️ Stundenkurse nicht verfügbar ({type(exc).__name__}); zeige gekennzeichnete Tagesdaten.")
        plot_live_180d_chart(eq_df, m, trades_df, save_path, check_label=check_label, days=30, intraday_fallback=True)


def plot_history_comparison(results: list[tuple[str, dict, str]], save_path: str) -> None:
    plt.rcParams.update({
        "font.family": "DejaVu Sans", "font.size": 10,
        "axes.titlesize": 11.5, "axes.titleweight": "bold",
        "axes.grid": True, "grid.alpha": 0.25,
    })
    fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(13.6, 8.0), sharex=True, gridspec_kw={"height_ratios": [1.85, 1.0]})

    ref = results[0][1]["eq_df"]
    dt_s = pd.to_datetime(ref["Datum"])
    bh = ref["BH_EUR"].astype(float)
    bh_dd = (bh / bh.cummax() - 1.0) * 100.0
    bh_st = results[0][1]["stats"]["bh"]

    ax1.plot(dt_s, bh, color="#475569", lw=1.25, ls="--", alpha=0.85,
             label=f"Bitcoin Buy & Hold ({_pct_de(bh_st['cagr_pct'], 1)} CAGR | MaxDD {_pct_de(bh_st['max_dd_pct'], 1)} | {_eur_de(bh_st['end_eur'], 0)})")
    ax2.plot(dt_s, bh_dd, color="#475569", lw=1.05, ls="--", alpha=0.75,
             label=f"Buy & Hold DD (Max {_pct_de(bh_st['max_dd_pct'], 1)})")

    for lbl, r_obj, col in results:
        eq = r_obj["eq_df"]["Equity_EUR"].astype(float)
        dd = (eq / eq.cummax() - 1.0) * 100.0
        s = r_obj["stats"]
        ax1.plot(dt_s, eq, color=col, lw=1.8 if "All-In" in lbl else 1.35,
                 label=f"{lbl} ({_pct_de(s['cagr_pct'], 1)} CAGR | Sharpe {_fmt_de(s['sharpe'], 2)} | {_eur_de(s['end_eur'], 0)})")
        ax2.plot(dt_s, dd, color=col, lw=1.35 if "All-In" in lbl else 1.1,
                 label=f"{lbl.split(' (')[0]} (Max {_pct_de(s['max_dd_pct'], 1)})")

    if float(bh.max()) / max(float(bh.min()), 1.0) > 1.8:
        ax1.set_yscale("log")
    ax1.yaxis.set_major_formatter(mticker.FuncFormatter(lambda x, _: _eur_de(x, 0)))
    ax1.set_ylabel("Portfoliowert (€)")
    ax1.set_title(f"Backtest-Verlauf: MT-Pro All-In vs. Buy & Hold ({dt_s.iloc[0].strftime('%d.%m.%Y')} – {dt_s.iloc[-1].strftime('%d.%m.%Y')})", pad=10)
    ax1.legend(loc="upper left", fontsize=8.4, framealpha=0.94)

    ax2.set_ylabel("Drawdown %")
    ax2.set_ylim(-94, 4)
    ax2.set_xlabel("Datum")
    ax2.legend(loc="lower right", fontsize=8.0, framealpha=0.94, ncol=2)

    plt.tight_layout()
    fig.savefig(save_path, dpi=150, bbox_inches="tight", pad_inches=0.2)
    plt.close(fig)


def _save_app_icon_png(save_path: str) -> str:
    from matplotlib.patches import Circle, Rectangle
    fig = plt.figure(figsize=(1.8, 1.8), dpi=100)
    ax = fig.add_axes([0, 0, 1, 1])
    ax.set_xlim(0, 100)
    ax.set_ylim(0, 100)
    ax.axis("off")
    ax.add_patch(Rectangle((0, 0), 100, 100, facecolor="#0f172a", edgecolor="none"))
    ax.plot([12, 32, 46, 70, 88], [26, 40, 32, 64, 84], color="#22c55e", lw=5.5, solid_capstyle="round", alpha=0.45, zorder=1)
    ax.add_patch(Circle((50, 55), 27, facecolor="#f7931a", edgecolor="#fbbf24", lw=2.2, zorder=2))
    ax.text(50.2, 54.0, "B", color="#ffffff", fontsize=34, fontweight="bold", family="DejaVu Sans", ha="center", va="center", zorder=4)
    for x_bar in (47.2, 52.0):
        ax.plot([x_bar, x_bar], [41.5, 68.5], color="#ffffff", lw=2.6, solid_capstyle="round", zorder=3)
    ax.text(50, 14, "BTC PRO", color="#f8fafc", fontsize=9.5, fontweight="bold", family="DejaVu Sans", ha="center", va="center", zorder=4)
    fig.savefig(save_path, dpi=100)
    plt.close(fig)
    with open(save_path, "rb") as f:
        return base64.b64encode(f.read()).decode("ascii")


def _positions_zeile(detail: dict) -> str:
    """Stand der simulierten Strategie in Worten (für Cockpit und Push)."""
    if "Kaufkurs_EUR" in detail:
        tage = int(detail["Haltetage"])
        return (
            f"Strategie investiert seit {detail['Kauf']} ({tage} {'Tag' if tage == 1 else 'Tage'}) · "
            f"Einstieg {_eur_de(detail['Kaufkurs_EUR'], 0)} · aktuell {_pct_de(detail['Gewinn_%'], 1, plus=True)}"
        )
    if "Letzter_Verkauf" in detail:
        return (
            f"Strategie nicht investiert · letzter Verkauf {detail['Letzter_Verkauf']} zu "
            f"{_eur_de(detail['Letzter_Verkaufskurs_EUR'], 0)} (Ergebnis {_pct_de(detail['Letztes_Ergebnis_%'], 1, plus=True)})"
        )
    return ""


def render_cockpit_html(
    active_res: dict,
    all_results: list[tuple[str, dict, str]],
    m: pd.DataFrame,
    live_chart_path: str,
    hist_chart_path: str,
    start_iso: str,
    elapsed_s: float,
    check_label: str = "00:00 UTC (01:00 MEZ)",
    show_reload: bool = False,
    zoom_chart_path: Optional[str] = None,
    historisch: bool = False,
    wechsel: Optional[pd.Timestamp] = None,
    luecken_info: Optional[dict] = None,
) -> str:
    last = m.iloc[-1]
    c_now = float(last["Close"])
    ema21 = float(last["EMA21"])
    sma50 = float(last["SMA50"])
    sma200 = float(last["SMA200"])
    atr14 = float(last["ATR14"])
    d_tr = int(last["D_Trend"])
    d_ph = str(last["D_Phase"])
    d_p3 = float(last["D_P3"]) if not pd.isna(last["D_P3"]) else np.nan
    w_tr = int(last["W_Trend"])
    last_date_de = pd.Timestamp(last["Date"]).strftime("%d.%m.%Y")

    act = active_res["action_now"]
    if "VERKAUFEN" in act:
        sig_bg, sig_fg, sig_border, sig_icon = "#fee2e2", "#7f1d1d", "#dc2626", "🔴"
        sig_title = f"SOFORT VERKAUFEN ({check_label})"
        sig_sub = f"Auslöser: {active_res['detail'].get('Grund', 'Schutz-Exit ausgelöst')}"
    elif "KAUFEN" in act:
        sig_bg, sig_fg, sig_border, sig_icon = "#dcfce7", "#14532d", "#16a34a", "🟢"
        sig_title = f"KAUFEN SOFORT ({check_label})"
        sig_sub = "Alle 4 Markttechnik-Pro Einstiegsbedingungen sind zum Check-Zeitpunkt erfüllt."
    elif "HALTEN" in act:
        sig_bg, sig_fg, sig_border, sig_icon = "#dbeafe", "#1e3a8a", "#2563eb", "🔵"
        sig_title = "POSITION HALTEN — AUFWÄRTSTREND AKTIV"
        sig_sub = f"Stop-Absicherung aktiv bei {_eur_de(active_res['detail'].get('Stop_EUR', 0), 0)} ({_pct_de((active_res['detail'].get('Stop_EUR', 0) / c_now - 1.0) * 100.0, 1)} vom Kurs; oder Exit bei Schluss < SMA50 / SMA200). Der Backtest prüft den Stop nur zum Check-Zeitpunkt; eine feste Börsen-Order kann früher auslösen."
    else:
        sig_bg, sig_fg, sig_border, sig_icon = "#fff7ed", "#7c2d12", "#ea580c", "🛡️"
        sig_title = "CASH / ABWARTEN — SCHUTZMODUS AKTIV"
        sig_sub = "Bitcoin liegt im Abwärts-/Korrekturmodus. Kapital bleibt sicher im Cash, bis alle 4 Ampeln grün sind."

    pos_info = "" if _signal_gesperrt() else _positions_zeile(active_res["detail"])
    pos_html = f"<div style='font-size:14.5px;font-weight:700;margin-top:6px;'>{_html.escape(pos_info)}</div>" if pos_info else ""
    if _signal_gesperrt():
        sig_sub = f"Rechnerisch ergäbe sich: {act}. Bitte Skript später erneut starten."
        sig_bg, sig_fg, sig_border, sig_icon = "#fef9c3", "#713f12", "#ca8a04", "⚠️"
        sig_title = "KEIN GÜLTIGES SIGNAL — KURSDATEN UNVOLLSTÄNDIG"
    sig_kopf = f"HISTORISCHES SIGNAL VOM {last_date_de} (NICHT HANDELN)" if historisch else "AKTUELLES SIGNAL"
    warn_html = "".join(
        "<div style='background:#fef9c3;border:2px solid #ca8a04;border-radius:10px;padding:11px 15px;margin-bottom:14px;font-size:13px;color:#713f12;'>"
        f"⚠️ <b>{_html.escape(st_w)}:</b> {_html.escape(tx_w)}</div>"
        for st_w, tx_w in _DATEN_WARNUNGEN
    )
    basis_html = (
        "<div style='padding:7px 12px;font-size:11.5px;color:#475569;'>"
        f"Datenbasis: bis {(wechsel - pd.Timedelta(days=1)).strftime('%d.%m.%Y')} Tagesschluss 00:00 UTC, ab {wechsel.strftime('%d.%m.%Y')} Tagesschluss {check_label}. "
        "Yahoo liefert Stundenkurse nur für 730 Tage; das Endkapital kann sich daher je nach Lauftag leicht ändern.</div>"
    ) if wechsel is not None else ""
    if basis_html and luecken_info is not None:
        lk = luecken_info
        lk_txt = (
            f"Stundenkurse lückenlos ({lk['von']} Tageskerzen geprüft)." if lk["tage"] == 0 else
            f"Lücken in {lk['tage']} von {lk['von']} Tageskerzen ({lk['stunden']} Stunden), zuletzt: {', '.join(lk['liste'])}."
        )
        basis_html = basis_html.replace("</div>", f"<br>{_html.escape(lk_txt)}</div>")

    # Anzeige: Ein Bruch des Abwärtstrends ist kein automatischer Aufwärtstrend.
    if d_tr == 1:
        d1_note = "D1-Aufwärtstrend bestätigt."
    elif d_tr == -1 and np.isfinite(d_p3):
        d1_note = (
            f"Tagesschluss über D1-P3 ({_eur_de(d_p3, 0)}) bricht den bisherigen Abwärtstrend. "
            "Grün erst bei bestätigtem Aufwärtstrend (+1)."
        )
    elif d_tr == 0:
        d1_note = "D1 ist neutral. Noch kein Aufwärtstrend (+1) bestätigt."
    else:
        d1_note = "Grün erst bei bestätigtem D1-Aufwärtstrend (+1)."

    conds = [
        ("1. D1-Trend == +1 (Markttechnik)", d_tr == 1, f"Aktuell: {d_tr:+d} ({d_ph})", d1_note),
        ("2. Kurzfrist-Momentum: Close > EMA21", c_now > ema21, f"{_eur_de(c_now, 0)} vs. {_eur_de(ema21, 0)}",
         f"{_pct_de((c_now / ema21 - 1.0) * 100.0, 1, plus=True)} Abstand (benötigt +{_pct_de(max(0.0, (ema21 / c_now - 1.0) * 100.0), 1)})"),
        ("3. Mittelfrist-Trend: Close > SMA50", c_now > sma50, f"{_eur_de(c_now, 0)} vs. {_eur_de(sma50, 0)}",
         f"{_pct_de((c_now / sma50 - 1.0) * 100.0, 1, plus=True)} Abstand (benötigt +{_pct_de(max(0.0, (sma50 / c_now - 1.0) * 100.0), 1)})"),
        ("4. Makro-Bullenfilter: Close > SMA200", c_now > sma200, f"{_eur_de(c_now, 0)} vs. {_eur_de(sma200, 0)}",
         f"{_pct_de((c_now / sma200 - 1.0) * 100.0, 1, plus=True)} Abstand (benötigt +{_pct_de(max(0.0, (sma200 / c_now - 1.0) * 100.0), 1)})"),
    ]
    passed_cnt = sum(1 for _, ok, _, _ in conds if ok)

    # Seit wann gilt der aktuelle Ampel-Zustand ohne Unterbrechung? (nur Tagesschlüsse)
    def _seit_text(erfuellt: pd.Series) -> str:
        werte = erfuellt.to_numpy(dtype=bool)
        wechsel_idx = np.flatnonzero(werte != werte[-1])
        start = int(wechsel_idx[-1]) + 1 if len(wechsel_idx) else 0
        seit = pd.Timestamp(m["Date"].iloc[start])
        tage = int((pd.Timestamp(m["Date"].iloc[-1]) - seit).days)
        dauer = "neu" if tage == 0 else f"{tage} {'Tag' if tage == 1 else 'Tage'}"
        return f"{'Erfüllt' if werte[-1] else 'Nicht erfüllt'} seit {seit.strftime('%d.%m.%Y')} ({dauer})"

    seit_texte = [
        _seit_text(m["D_Trend"] == 1),
        _seit_text(m["Close"] > m["EMA21"]),
        _seit_text(m["Close"] > m["SMA50"]),
        _seit_text(m["Close"] > m["SMA200"]),
    ]
    cond_cards = []
    for (title_c, ok_c, val_c, note_c), seit_c in zip(conds, seit_texte):
        c_bg = "#f0fdf4" if ok_c else "#fef2f2"
        c_bd = "#86efac" if ok_c else "#fecaca"
        c_fg = "#166534" if ok_c else "#991b1b"
        badge = "✅ ERFÜLLT" if ok_c else "❌ NICHT ERFÜLLT"
        cond_cards.append(
            f"<div style='background:{c_bg};border:1px solid {c_bd};border-radius:8px;padding:11px 13px;'>"
            "<div style='display:flex;justify-content:space-between;align-items:center;gap:6px;'>"
            f"<span style='font-size:12px;font-weight:800;color:#0f172a;'>{_html.escape(title_c)}</span>"
            f"<span style='font-size:10.5px;font-weight:800;color:{c_fg};'>{badge}</span></div>"
            f"<div style='font-size:14px;font-weight:800;color:{c_fg};margin:5px 0 3px 0;'>{_html.escape(val_c)}</div>"
            f"<div style='font-size:12px;font-weight:700;color:{c_fg};margin-bottom:3px;'>{_html.escape(seit_c)}</div>"
            f"<div style='font-size:11.5px;color:#475569;'>{_html.escape(note_c)}</div></div>"
        )

    pot_stp = float(d_p3 - 0.5 * atr14) if (d_tr == 1 and not np.isnan(d_p3)) else float(c_now - 2.5 * atr14)
    pot_stp = min(pot_stp, c_now - 2.5 * atr14)
    stop_dist_eur = max(1.0, c_now - pot_stp)
    stop_dist_pct = (stop_dist_eur / c_now) * 100.0

    th_l = "padding:6px 9px;text-align:left;font-size:11px;font-weight:700;color:#475569;border-bottom:2px solid #cbd5e1;background:#f8fafc;white-space:nowrap;"
    th_r = "padding:6px 9px;text-align:right;font-size:11px;font-weight:700;color:#475569;border-bottom:2px solid #cbd5e1;background:#f8fafc;white-space:nowrap;"
    td_l = "padding:6px 9px;font-size:12px;border-bottom:1px solid #f1f5f9;white-space:nowrap;"
    td_r = "padding:6px 9px;font-size:12px;text-align:right;border-bottom:1px solid #f1f5f9;font-variant-numeric:tabular-nums;white-space:nowrap;"

    # Order-Rechner + Backtest-Zeilen
    order_rows = []
    bt_rows = []
    for lbl, r_obj, col in all_results:
        s = r_obj["stats"]
        bt_rows.append(
            "<tr>"
            f"<td style='{td_l}font-weight:700;'><span style='display:inline-block;width:9px;height:9px;border-radius:50%;background:{col};margin-right:6px;'></span>{_html.escape(lbl)}</td>"
            f"<td style='{td_r}font-weight:800;'>{_eur_de(s['end_eur'], 0)}</td>"
            f"<td style='{td_r}color:#15803d;font-weight:700;'>{_pct_de(s['cagr_pct'], 2)}</td>"
            f"<td style='{td_r}color:#b91c1c;font-weight:700;'>{_pct_de(s['max_dd_pct'], 1)}</td>"
            f"<td style='{td_r}font-weight:700;'>{_fmt_de(s['calmar'], 2)}</td>"
            f"<td style='{td_r}font-weight:700;'>{_fmt_de(s['sharpe'], 2)}</td>"
            f"<td style='{td_r}'>{_pct_de(s['time_in_pct'], 1)}</td>"
            f"<td style='{td_r}'>{s['trades']}</td>"
            f"<td style='{td_r}'>{_pct_de(s['win_pct'], 1)}</td>"
            f"<td style='{td_r}'>{_fmt_de(s['pf'], 2)}</td>"
            "</tr>"
        )
        if "Original" not in lbl:
            eq_m = float(EIGENES_DEPOT_EUR) if (EIGENES_DEPOT_EUR and EIGENES_DEPOT_EUR > 0) else float(r_obj["eq_df"]["Equity_EUR"].iloc[-1])
            rf = 1.0 if "All-In" in lbl else (0.10 if "10%" in lbl else 0.05)
            ord_eur = (eq_m - 1.0) if rf >= 0.999 else min((eq_m * rf / stop_dist_eur) * c_now, eq_m - 1.0)
            ord_eur = float(int((max(0.0, ord_eur) + 1e-9) // 5.0) * 5.0)
            btc_qty = ord_eur / c_now
            risk_eur = btc_qty * stop_dist_eur
            if _signal_gesperrt():
                # Keine handelbare Aktion oder Ordergröße aus unvollständigen Kursdaten anzeigen
                order_rows.append(
                    f"<tr><td style='{td_l}font-weight:700;'>{_html.escape(lbl)}</td>"
                    f"<td style='{td_r}'>{_eur_de(eq_m, 0)}</td>"
                    f"<td style='{td_l}font-weight:800;color:#a16207;'>⚠️ GESPERRT – kein gültiges Signal</td>"
                    + f"<td style='{td_r}'>—</td>" * 3 + "</tr>"
                )
                continue
            akt_txt = f"HISTORISCH (nicht handeln): {r_obj['action_now']}" if historisch else r_obj["action_now"]
            order_rows.append(
                "<tr>"
                f"<td style='{td_l}font-weight:700;'>{_html.escape(lbl)}</td>"
                f"<td style='{td_r}'>{_eur_de(eq_m, 0)}</td>"
                f"<td style='{td_l}font-weight:700;'>{_html.escape(akt_txt)}</td>"
                f"<td style='{td_r}font-weight:700;'>{_eur_de(ord_eur, 0)} ({_pct_de(ord_eur / max(eq_m, 1) * 100.0, 0)})</td>"
                f"<td style='{td_r}'>{_fmt_de(btc_qty, 4)} BTC</td>"
                f"<td style='{td_r}'>{_eur_de(risk_eur, 0)} ({_pct_de(risk_eur / max(eq_m, 1) * 100.0, 1)})</td>"
                "</tr>"
            )

    # Aktueller DD auf derselben vollständigen simulierten Equity-Kurve wie
    # im Backtest-Chart; nicht mit dem größten historischen MaxDD verwechseln.
    def _current_drawdown(col: str) -> float:
        values = pd.to_numeric(active_res["eq_df"][col], errors="coerce").dropna()
        if values.empty or float(values.max()) <= 0:
            return float("nan")
        return (float(values.iloc[-1]) / float(values.max()) - 1.0) * 100.0

    current_dd_strategy = _current_drawdown("Equity_EUR")
    current_dd_bh = _current_drawdown("BH_EUR")

    bh = all_results[0][1]["stats"]["bh"]
    bt_rows.append(
        "<tr style='background:#f8fafc;border-top:2px solid #cbd5e1;'>"
        f"<td style='{td_l}font-weight:800;'>🪙 Benchmark: Bitcoin Buy &amp; Hold (EUR)</td>"
        f"<td style='{td_r}font-weight:800;'>{_eur_de(bh['end_eur'], 0)}</td>"
        f"<td style='{td_r}font-weight:800;'>{_pct_de(bh['cagr_pct'], 2)}</td>"
        f"<td style='{td_r}color:#b91c1c;font-weight:800;'>{_pct_de(bh['max_dd_pct'], 1)}</td>"
        f"<td style='{td_r}font-weight:700;'>{_fmt_de(bh['calmar'], 2)}</td>"
        f"<td style='{td_r}font-weight:700;'>{_fmt_de(bh['sharpe'], 2)}</td>"
        f"<td style='{td_r}'>100,0%</td><td style='{td_r}'>1</td><td style='{td_r}'>—</td><td style='{td_r}'>—</td></tr>"
    )

    def _b64(p: str) -> str:
        with open(p, "rb") as f:
            return base64.b64encode(f.read()).decode("ascii")

    def _heatmap_style(val_pct: float, scale: float = 15.0) -> str:
        if pd.isna(val_pct):
            return "background:#f8fafc;color:#94a3b8;"
        t = max(-1.0, min(1.0, float(val_pct) / max(scale, 1e-9)))
        if t >= 0:
            r = int(254 + (21 - 254) * (t ** 0.85))
            g = int(252 + (128 - 252) * (t ** 0.85))
            b = int(232 + (61 - 232) * (t ** 0.85))
        else:
            a = abs(t)
            r = int(254 + (185 - 254) * (a ** 0.85))
            g = int(252 + (28 - 252) * (a ** 0.85))
            b = int(232 + (28 - 232) * (a ** 0.85))
        fg = "#ffffff" if abs(t) >= 0.58 else "#0f172a"
        return f"background:rgb({r},{g},{b});color:{fg};"

    def _build_matrix_html(eq_allin_df: pd.DataFrame, start_cap: float) -> str:
        if len(eq_allin_df) < 2:
            return ""
        df_e = eq_allin_df.copy()
        df_e["Datum"] = pd.to_datetime(df_e["Datum"])
        df_e = df_e.sort_values("Datum").set_index("Datum")
        strat_s = df_e["Equity_EUR"].astype(float)
        bh_s = df_e["BH_EUR"].astype(float)

        try:
            mv = strat_s.resample("ME").last().dropna()
        except ValueError:
            mv = strat_s.resample("M").last().dropna()
        if len(mv) == 0:
            return ""
        mp = mv.shift(1)
        mp.iloc[0] = float(start_cap)
        mr = (mv / mp - 1.0) * 100.0

        hm_df = mr.to_frame("ret")
        hm_df["year"] = hm_df.index.year
        hm_df["month"] = hm_df.index.month
        hm = hm_df.pivot_table(index="year", columns="month", values="ret")
        monate = ["Jan", "Feb", "Mrz", "Apr", "Mai", "Jun", "Jul", "Aug", "Sep", "Okt", "Nov", "Dez"]
        hm.columns = [monate[m_i - 1] for m_i in hm.columns]

        sub_yr = df_e[["Equity_EUR", "BH_EUR"]].astype(float)
        try:
            yv = sub_yr.resample("YE").last().dropna(how="all")
        except ValueError:
            yv = sub_yr.resample("Y").last().dropna(how="all")
        yp = yv.shift(1)
        yp.iloc[0] = [float(start_cap), float(start_cap)]
        yr_r = (yv / yp - 1.0) * 100.0
        yr_r.index = yr_r.index.year

        hm["AllIn"] = yr_r["Equity_EUR"].reindex(hm.index)
        hm["BuyHold"] = yr_r["BH_EUR"].reindex(hm.index)
        hm["Diff"] = hm["AllIn"] - hm["BuyHold"]
        hm = hm.reindex(columns=monate + ["AllIn", "BuyHold", "Diff"])

        th_m = "padding:7px 4px;font-size:10.5px;font-weight:700;color:#475569;text-align:center;border-bottom:2px solid #cbd5e1;background:#f8fafc;white-space:nowrap;line-height:1.3;"
        td_m = "padding:7px 4px;font-size:11px;text-align:center;border:1px solid #ffffff;font-variant-numeric:tabular-nums;white-space:nowrap;line-height:1.3;"

        m_rows = []
        for yr, rw in hm.iterrows():
            cells = [f"<td style='padding:7px 7px;font-size:11px;font-weight:800;color:#0f172a;text-align:left;background:#f8fafc;border:1px solid #ffffff;line-height:1.3;'>{int(yr)}</td>"]
            for col in monate:
                v = rw.get(col, np.nan)
                if pd.isna(v):
                    cells.append(f"<td style='{td_m}background:#f8fafc;color:#cbd5e1;'>—</td>")
                else:
                    cells.append(f"<td style='{td_m}{_heatmap_style(v, scale=22.0)}font-weight:600;'>{_pct_de(v, 1, plus=True)}</td>")
            for col, sep, sc in [("AllIn", True, 60.0), ("BuyHold", False, 60.0), ("Diff", True, 50.0)]:
                v = rw.get(col, np.nan)
                sep_css = "border-left:4px solid #e2e8f0;" if sep else ""
                fw = "800" if col in ("AllIn", "Diff") else "700"
                if pd.isna(v):
                    cells.append(f"<td style='{td_m}{sep_css}background:#f8fafc;color:#cbd5e1;'>—</td>")
                else:
                    cells.append(f"<td style='{td_m}{sep_css}{_heatmap_style(v, scale=sc)}font-weight:{fw};'>{_pct_de(v, 1, plus=True)}</td>")
            m_rows.append(f"<tr>{''.join(cells)}</tr>")

        pos_yrs = int((hm["AllIn"].dropna() > 0).sum())
        tot_yrs = len(hm["AllIn"].dropna())
        out_yrs = int((hm["Diff"].dropna() > 0).sum())
        return (
            "<details open style='background:#ffffff;border:1px solid #cbd5e1;border-left:4px solid #15803d;border-radius:8px;overflow:hidden;margin-bottom:14px;'>"
            "<summary style='display:flex;flex-wrap:wrap;justify-content:space-between;align-items:center;gap:8px;padding:9px 12px;background:#f8fafc;border-bottom:1px solid #e2e8f0;font-size:13.5px;font-weight:800;color:#0f172a;cursor:pointer;'>"
            "<span>🗓️ RENDITEMATRIX (EUR): MT-PRO ALL-IN VS. BUY &amp; HOLD</span>"
            f"<span style='font-size:11.5px;font-weight:600;color:#475569;'>Gewinnjahre All-In: {pos_yrs}/{tot_yrs} · Besser als Buy &amp; Hold: {out_yrs}/{tot_yrs} Jahre</span></summary>"
            "<div style='overflow-x:auto;padding:8px 10px;'>"
            "<table style='width:100%;border-collapse:collapse;'><thead><tr>"
            f"<th style='{th_m}text-align:left;padding-left:7px;'>Jahr</th>"
            + "".join(f"<th style='{th_m}'>{m_n}</th>" for m_n in monate)
            + f"<th style='{th_m}border-left:4px solid #e2e8f0;color:#0f172a;'>All-In</th>"
            + f"<th style='{th_m}'>Buy &amp; Hold</th>"
            + f"<th style='{th_m}border-left:4px solid #e2e8f0;color:#0f172a;'>Diff</th>"
            "</tr></thead>"
            f"<tbody>{''.join(m_rows)}</tbody></table></div></details>"
        )

    matrix_html = _build_matrix_html(all_results[0][1]["eq_df"], START_KAPITAL_EUR)

    start_de = pd.Timestamp(start_iso).strftime("%d.%m.%Y")
    tdf = active_res["trades_df"].tail(12).iloc[::-1]
    t_rows = []
    for i, rw in enumerate(tdf.to_dict("records")):
        bg = "#ffffff" if i % 2 == 0 else "#fafafa"
        pc = "#16a34a" if rw["PnL_EUR"] >= 0 else "#dc2626"
        kd_de = pd.Timestamp(rw["Kaufdatum"]).strftime("%d.%m.%Y")
        vd_de = pd.Timestamp(rw["Verkaufsdatum"]).strftime("%d.%m.%Y")
        t_rows.append(
            f"<tr style='background:{bg};'>"
            f"<td style='{td_l}'>{kd_de} → {vd_de} ({rw['Tage']}T)</td>"
            f"<td style='{td_l}'>{_html.escape(rw['Setup'])}</td>"
            f"<td style='{td_r}'>{_eur_de(rw['Kaufkurs_EUR'], 0)} → {_eur_de(rw['Verkaufskurs_EUR'], 0)}</td>"
            f"<td style='{td_r}color:{pc};font-weight:700;'>{_pct_de(rw['PnL_%'], 1, plus=True)} ({_fmt_de(rw['R_Mult'], 2, plus=True)}R)</td>"
            f"<td style='{td_l}color:#475569;'>{_html.escape(rw['Grund'])}</td></tr>"
        )

    w_lbl = "🟢 +1 (Aufwärts)" if w_tr == 1 else ("🔴 -1 (Abwärts)" if w_tr == -1 else "⚪ 0")
    d_lbl = "🟢 +1 (Aufwärts)" if d_tr == 1 else ("🔴 -1 (Abwärts)" if d_tr == -1 else "⚪ 0")
    reload_btn = (
        "<button type='button' onclick=\"window.location.href=window.location.pathname+'?t='+Date.now();\" "
        "style='background:rgba(255,255,255,0.16);color:#ffffff;border:1px solid rgba(255,255,255,0.28);"
        "padding:5px 11px;border-radius:999px;font-size:11.5px;font-weight:700;cursor:pointer;'>🔄 Aktualisieren</button>"
    ) if show_reload else ""

    live_q = None if historisch else _LIVE_QUOTE_CACHE.get(SYMBOL)
    live_info_html = (
        f" · Live-Kurs ({live_q[1]}): <b>{_eur_de(live_q[0], 2)}</b>"
    ) if live_q else ""

    return (
        "<div style=\"font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;max-width:1240px;margin:0 auto;color:#0f172a;\">"
        "<div style='background:linear-gradient(135deg,#0f172a 0%,#1e293b 100%);color:#ffffff;padding:10px 20px;border-radius:10px;margin-bottom:14px;display:flex;flex-wrap:wrap;justify-content:space-between;align-items:center;gap:8px 14px;'>"
        "<div style='flex:1 1 650px;min-width:0;'><div style='font-size:18px;font-weight:800;'>📡 BITCOIN MARKTTECHNIK PRO — LIVE-SIGNAL-COCKPIT</div>"
        f"<div style='font-size:12px;color:#cbd5e1;margin-top:3px;'>Signal-Schluss: <b>{last_date_de} · {check_label} ({_eur_de(c_now, 2)})</b>{live_info_html} · ATR14: <b>{_eur_de(atr14, 0)}</b> · Start: <b>{start_de}</b></div>"
        f"<div style='display:flex;flex-wrap:wrap;align-items:center;gap:8px;margin-top:7px;'><div style='font-size:11.5px;background:rgba(255,255,255,0.12);padding:5px 11px;border-radius:999px;'>W1: {w_lbl} · D1: {d_lbl} ({d_ph}) · {_fmt_de(elapsed_s, 1)}s</div>{reload_btn}</div></div>"
        f"{render_tagesverlauf_html(_TAGESVERLAUF)}</div>"
        f"{warn_html}"
        f"<div style='background:{sig_bg};border:2px solid {sig_border};border-radius:10px;padding:16px 18px;margin-bottom:14px;'>"
        f"<div style='font-size:18.5px;font-weight:900;color:{sig_fg};'>{sig_icon} {sig_kopf}: {_html.escape(sig_title)}</div>"
        f"<div style='color:{sig_fg};'>{pos_html}</div>"
        f"<div style='font-size:13px;color:{sig_fg};margin-top:5px;'>{_html.escape(sig_sub)}</div></div>"
        "<div style='background:#ffffff;border:1px solid #cbd5e1;border-radius:8px;padding:13px 15px;margin-bottom:14px;'>"
        "<div style='display:flex;justify-content:space-between;align-items:center;margin-bottom:10px;'>"
        "<div style='font-size:13.5px;font-weight:800;'>🚦 EINSTIEGS-AMPEL (4/4 ERFORDERLICH FÜR KAUFSIGNAL)</div>"
        f"<span style='padding:2px 10px;border-radius:999px;background:{'#dcfce7' if passed_cnt==4 else '#fee2e2'};color:{'#166534' if passed_cnt==4 else '#991b1b'};font-size:11.5px;font-weight:800;'>{passed_cnt} von 4 erfüllt{' (ungeprüft)' if _signal_gesperrt() else ''}</span></div>"
        f"<div style='display:grid;grid-template-columns:repeat(auto-fit,minmax(250px,1fr));gap:10px;'>{''.join(cond_cards)}</div></div>"
        "<div style='background:#ffffff;border:1px solid #cbd5e1;border-radius:8px;overflow:hidden;margin-bottom:14px;'>"
        f"<div style='padding:9px 12px;background:#f8fafc;border-bottom:1px solid #e2e8f0;font-size:13.5px;font-weight:800;'>💼 DEPOT-STATUS &amp; ORDER-RECHNER {'(gesperrt: Kursdaten unvollständig)' if _signal_gesperrt() else f'(Hypothetischer Initial-Stop: {_eur_de(pot_stp, 0)} / -{_pct_de(stop_dist_pct, 1)})'}</div>"
        "<div style='overflow-x:auto;'><table style='width:100%;border-collapse:collapse;'>"
        f"<thead><tr><th style='{th_l}'>Risiko-Profil</th><th style='{th_r}'>Depot</th><th style='{th_l}'>{'Aktion am Stichtag' if historisch else 'Aktion heute'}</th><th style='{th_r}'>Ordergröße bei Signal</th><th style='{th_r}'>BTC</th><th style='{th_r}'>Stop-Risiko</th></tr></thead>"
        f"<tbody>{''.join(order_rows)}</tbody></table></div></div>"
        "<div style='background:#ffffff;border:1px solid #cbd5e1;border-radius:8px;overflow:hidden;margin-bottom:14px;'>"
        "<div style='padding:9px 12px;background:#f8fafc;border-bottom:1px solid #e2e8f0;font-size:13.5px;font-weight:800;'>📈 BTC-EUR, EMA21/SMA50/SMA200 &amp; TREND-AMPEL</div>"
        "<div role='group' aria-label='Zeitraum auswählen' style='padding:10px 12px 0;display:flex;gap:6px;'>"
        "<button id='btc-range-180' type='button' aria-pressed='true' style='padding:6px 12px;border:1px solid #94a3b8;border-radius:6px;background:#1e5187;color:white;cursor:pointer;' onclick=\"document.getElementById('btc-chart-180').hidden=false;document.getElementById('btc-chart-7').hidden=true;this.setAttribute('aria-pressed','true');this.style.background='#1e5187';this.style.color='white';var b=document.getElementById('btc-range-7');b.setAttribute('aria-pressed','false');b.style.background='white';b.style.color='#1e293b'\">180 Tage</button>"
        "<button id='btc-range-7' type='button' aria-pressed='false' style='padding:6px 12px;border:1px solid #94a3b8;border-radius:6px;background:white;color:#1e293b;cursor:pointer;' onclick=\"document.getElementById('btc-chart-180').hidden=true;document.getElementById('btc-chart-7').hidden=false;this.setAttribute('aria-pressed','true');this.style.background='#1e5187';this.style.color='white';var b=document.getElementById('btc-range-180');b.setAttribute('aria-pressed','false');b.style.background='white';b.style.color='#1e293b'\">30 Tage</button></div>"
        f"<div style='padding:8px;text-align:center;'><img id='btc-chart-180' src='data:image/png;base64,{_b64(live_chart_path)}' alt='Bitcoin-Chart über 180 Tage' style='width:100%;max-width:1200px;height:auto;'><img id='btc-chart-7' hidden src='data:image/png;base64,{_b64(zoom_chart_path or live_chart_path)}' alt='Bitcoin-Chart über 30 Tage' style='width:100%;max-width:1200px;height:auto;'></div>"
        "<div style='padding:0 12px 10px;color:#475569;font-size:11.5px;'>"
        "30 Tage: schwarze Linie aus abgeschlossenen Stundenkursen und letztem verfügbarem Kurs; Datenlücken unterbrechen die Linie. "
        "EMA/SMA in der 30-Tage-Ansicht: Tageswerte grafisch geradlinig verbunden; Zwischenwerte sind keine tatsächlichen Intraday-Signalwerte. "
        "180 Tage: Tages-Signalkurse und eine direkte Verbindung zum letzten Kurs. "
        "Signale und Indikatoren verwenden weiterhin ausschließlich abgeschlossene Tageskerzen. "
        "Dreiecke: simulierte Ausführung zum Open der Folgekerze (inkl. modellierter Kosten). "
        "Das Signal beruht auf dem vorangehenden Kerzenschluss. Beim deutschen Zeitschnitt fallen "
        "dieser Schluss und das nächste Open auf denselben 09:00-Zeitpunkt. "
        "Grüne Fläche: simulierte Position offen. Keine echten Orders.</div></div>"
        "<div style='background:#ffffff;border:1px solid #cbd5e1;border-left:4px solid #0f172a;border-radius:8px;padding:13px 15px;margin-bottom:14px;'>"
        "<div style='font-size:13.5px;font-weight:800;margin-bottom:8px;'>🧠 SIGNAL-LOGIK AUF EINEN BLICK</div>"
        "<div style='display:grid;grid-template-columns:repeat(auto-fit,minmax(290px,1fr));gap:12px;font-size:12px;color:#334155;'>"
        "<div style='background:#f0fdf4;border:1px solid #bbf7d0;border-radius:7px;padding:10px 12px;'>"
        "<div style='font-weight:800;color:#166534;margin-bottom:4px;'>🟢 KAUFEN (ALLE 4 BEDINGUNGEN)</div>"
        "<ol style='margin:4px 0 0 18px;padding:0;line-height:1.55;'>"
        "<li><b>D1-Trend = +1</b> (höheres Tief P3 + Ausbruch über P2)</li>"
        "<li><b>Close &gt; EMA21</b> (Kurzfrist-Momentum)</li>"
        "<li><b>Close &gt; SMA50</b> (Mittelfrist-Trend)</li>"
        "<li><b>Close &gt; SMA200</b> (Makro-Bullenfilter)</li></ol>"
        "<div style='margin-top:6px;font-size:11.5px;color:#15803d;'><b>Initial-Stop:</b> min(D1-P3 − 0,5×ATR14, Close − 2,5×ATR14)</div></div>"
        "<div style='background:#fef2f2;border:1px solid #fecaca;border-radius:7px;padding:10px 12px;'>"
        "<div style='font-weight:800;color:#991b1b;margin-bottom:4px;'>🔴 VERKAUFEN (1 TRIGGER GENÜGT)</div>"
        "<ol style='margin:4px 0 0 18px;padding:0;line-height:1.55;'>"
        "<li><b>Close &lt;= Stop</b> (W1-P3 − 0,5×ATR14, ab +25% Gewinn D1-P3)</li>"
        "<li><b>Close &lt; SMA50</b> (Sofort-Reißleine mittelfristig)</li>"
        "<li><b>Close &lt; SMA200</b> (Sofort-Reißleine Makro)</li></ol></div></div></div>"
        "<details open style='background:#ffffff;border:1px solid #cbd5e1;border-radius:8px;overflow:hidden;margin-bottom:14px;'>"
        f"<summary style='padding:9px 12px;background:#f8fafc;border-bottom:1px solid #e2e8f0;font-size:13.5px;font-weight:800;cursor:pointer;'>⚖️ BACKTEST-VERGLEICH AB {start_de}: MT-PRO ALL-IN VS. BUY &amp; HOLD</summary>"
        "<div style='display:flex;flex-wrap:wrap;gap:10px;padding:12px 12px 6px;'>"
        "<div style='flex:1 1 220px;background:#f0fdf4;border:1px solid #bbf7d0;border-radius:8px;padding:10px 12px;'>"
        "<div style='font-size:11px;font-weight:700;color:#475569;'>AKTUELLER DRAWDOWN · MT-PRO</div>"
        f"<div style='font-size:21px;font-weight:800;color:#166534;'>{_pct_de(current_dd_strategy, 2)}</div></div>"
        "<div style='flex:1 1 220px;background:#f8fafc;border:1px solid #cbd5e1;border-radius:8px;padding:10px 12px;'>"
        "<div style='font-size:11px;font-weight:700;color:#475569;'>AKTUELLER DRAWDOWN · BUY &amp; HOLD</div>"
        f"<div style='font-size:21px;font-weight:800;color:#334155;'>{_pct_de(current_dd_bh, 2)}</div></div></div>"
        f"<div style='padding:0 12px 8px;color:#64748b;font-size:11px;'>Rückgang vom bisherigen simulierten Depothoch · Signalstand {last_date_de} {check_label}. Nicht der maximale historische Drawdown (MaxDD).</div>"
        "<div style='overflow-x:auto;'><table style='width:100%;border-collapse:collapse;'>"
        f"<thead><tr><th style='{th_l}'>System</th><th style='{th_r}'>Endkapital</th><th style='{th_r}'>CAGR</th><th style='{th_r}'>MaxDD</th><th style='{th_r}'>Calmar</th><th style='{th_r}'>Sharpe</th><th style='{th_r}'>Zeit im Markt</th><th style='{th_r}'>Trades</th><th style='{th_r}'>Win %</th><th style='{th_r}'>PF</th></tr></thead>"
        f"<tbody>{''.join(bt_rows)}</tbody></table></div>{basis_html}"
        f"<div style='padding:8px;text-align:center;'><img src='data:image/png;base64,{_b64(hist_chart_path)}' style='width:100%;max-width:1200px;height:auto;'></div></details>"
        f"{matrix_html}"
        "<details style='background:#ffffff;border:1px solid #cbd5e1;border-radius:8px;overflow:hidden;margin-bottom:14px;'>"
        f"<summary style='padding:9px 12px;background:#f8fafc;border-bottom:1px solid #e2e8f0;font-size:13px;font-weight:800;cursor:pointer;'>📜 LETZTE {len(tdf)} TRADES ({_html.escape(active_res['label'])})</summary>"
        "<div style='overflow-x:auto;'><table style='width:100%;border-collapse:collapse;'>"
        f"<thead><tr><th style='{th_l}'>Zeitraum</th><th style='{th_l}'>Setup</th><th style='{th_r}'>Kurs</th><th style='{th_r}'>Ergebnis</th><th style='{th_l}'>Ausstieg</th></tr></thead>"
        f"<tbody>{''.join(t_rows)}</tbody></table></div></details>"
        "</div>"
    )


def send_ntfy_alert(active_res: dict, m: pd.DataFrame, check_label: str) -> None:
    if os.environ.get("SKIP_NTFY", "").strip() == "1":
        print("ℹ️ Stündliches Cockpit-Update ohne Push (SKIP_NTFY=1).")
        return

    topic = os.environ.get("NTFY_TOPIC", "").strip()
    ntfy_token = os.environ.get("NTFY_TOKEN", "").strip()
    tg_token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    tg_chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not topic and not (tg_token and tg_chat_id):
        return

    server = os.environ.get("NTFY_SERVER", "https://ntfy.sh").strip().rstrip("/")
    alert_mode = os.environ.get("ALERT_MODE", "daily_summary").strip().lower()
    cockpit_url = os.environ.get("COCKPIT_URL", "").strip()

    act = active_res["action_now"]
    is_urgent = ("KAUFEN" in act) or ("VERKAUFEN" in act)
    state_path = os.environ.get("SIGNAL_STATE_FILE", "").strip()
    signal_kind = "VERKAUFEN" if "VERKAUFEN" in act else "KAUFEN" if "KAUFEN" in act else "HALTEN" if "HALTEN" in act else "CASH"
    signal_date = pd.Timestamp(m["Date"].iloc[-1]).strftime("%Y-%m-%d")
    gesperrt = _signal_gesperrt()
    heute_de = pd.Timestamp.now(tz="Europe/Berlin").strftime("%Y-%m-%d")

    state: dict = {}
    if state_path and os.path.exists(state_path):
        try:
            with open(state_path, "r", encoding="utf-8") as f:
                geladen = json.load(f)
            state = geladen if isinstance(geladen, dict) else {}
        except (OSError, ValueError) as exc:
            # Lieber doppelt melden als ein Signal wegen defekter Statusdatei verlieren
            print(f"⚠️ Signalzustand nicht lesbar ({type(exc).__name__}); beginne neu.")

    def save_signal_state(**neu) -> None:
        state.update(neu)
        if state_path:
            os.makedirs(os.path.dirname(state_path) or ".", exist_ok=True)
            tmp = state_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(state, f)
            os.replace(tmp, state_path)

    if alert_mode == "signal_only":
        if gesperrt:
            # Warnung höchstens einmal pro Tag; der gespeicherte Signalzustand bleibt unverändert
            if state.get("warn_date") == heute_de:
                print("ℹ️ Datenwarnung heute bereits gemeldet; kein erneuter Push.")
                return
        elif not is_urgent:
            save_signal_state(action=signal_kind, date=signal_date)
            print(f"ℹ️ Kein Kauf-/Verkaufssignal ({signal_kind}); kein Push.")
            return
        elif state.get("action") == signal_kind and state.get("date", signal_date) == signal_date:
            print(f"ℹ️ {signal_kind} vom {signal_date} bereits gemeldet; kein erneuter Push.")
            return

    delivered = False
    last = m.iloc[-1]
    c_now = float(last["Close"])
    ema21 = float(last["EMA21"])
    sma50 = float(last["SMA50"])
    sma200 = float(last["SMA200"])
    d_tr = int(last["D_Trend"])
    date_de = pd.Timestamp(last["Date"]).strftime("%d.%m.%Y")
    passed = sum([d_tr == 1, c_now > ema21, c_now > sma50, c_now > sma200])

    if "VERKAUFEN" in act:
        title = f"VERKAUFSSIGNAL {SYMBOL} ({check_label})"
        emoji = "🔴"
        priority, tags = "urgent", "rotating_light,red_circle"
        lines = [
            f"Stand: {date_de} · {check_label}",
            f"Kurs: {_eur_de(c_now, 2)}",
            f"Grund: {active_res['detail'].get('Grund', 'Schutz-Exit')}",
        ]
    elif "KAUFEN" in act:
        title = f"KAUFSIGNAL {SYMBOL} ({check_label})"
        emoji = "🟢"
        priority, tags = "urgent", "rotating_light,green_circle"
        stp = float(active_res["detail"].get("Min_Stop_EUR", 0.0))
        lines = [
            f"Stand: {date_de} · {check_label}",
            f"Kurs: {_eur_de(c_now, 2)} | Alle 4/4 Ampeln GRUEN",
            f"Setup: {active_res['detail'].get('Setup', 'MT-Pro')}",
            f"Initial-Stop: {_eur_de(stp, 0)} ({_pct_de((stp / max(c_now, 1e-9) - 1.0) * 100.0, 1)})",
        ]
    elif "HALTEN" in act:
        title = f"HALTEN {SYMBOL}: {_fmt_de(c_now, 0)} EUR"
        emoji = "🔵"
        priority, tags = "default", "large_blue_circle"
        stp = float(active_res["detail"].get("Stop_EUR", 0.0))
        lines = [
            f"Stand: {date_de} · {check_label}",
            f"Kurs: {_eur_de(c_now, 2)} | Position offen",
            f"Aktiver Stop: {_eur_de(stp, 0)} ({_pct_de((stp / max(c_now, 1e-9) - 1.0) * 100.0, 1)})",
            f"SMA50: {_eur_de(sma50, 0)} | SMA200: {_eur_de(sma200, 0)}",
        ]
    else:
        title = f"CASH {SYMBOL}: {_fmt_de(c_now, 0)} EUR ({passed}/4)"
        emoji = "🛡️"
        priority, tags = "default", "shield"
        lines = [
            f"Stand: {date_de} · {check_label}",
            f"Kurs: {_eur_de(c_now, 2)} | Schutzmodus aktiv ({passed}/4 Ampeln)",
            f"D1: {d_tr:+d} | EMA21: {_eur_de(ema21, 0)} ({_pct_de((c_now / ema21 - 1.0) * 100.0, 1, plus=True)})",
            f"SMA50: {_eur_de(sma50, 0)} | SMA200: {_eur_de(sma200, 0)}",
        ]

    pos_info = _positions_zeile(active_res["detail"])
    if pos_info:
        lines.append(pos_info)
    if gesperrt:
        title = f"KEIN GUELTIGES SIGNAL {SYMBOL}: Kursdaten unvollstaendig"
        emoji, priority, tags = "⚠️", "high", "warning"
        lines = [f"Stand: {date_de} · {check_label}", f"Rechnerisch (ungeprueft): {act}"]
    lines.extend(tx_w for _, tx_w in _DATEN_WARNUNGEN)

    if cockpit_url:
        lines.append(f"Cockpit: {cockpit_url}")

    # 1) Telegram-Push (zuverlaessig, keine geteilten IP-Limits)
    if tg_token and tg_chat_id:
        tg_lines = [_html.escape(ln) for ln in lines]
        if cockpit_url:
            tg_lines[-1] = f"🔗 <a href='{_html.escape(cockpit_url)}'>Cockpit oeffnen</a>"
        tg_text = f"{emoji} <b>{_html.escape(title)}</b>\n" + "\n".join(tg_lines)
        try:
            tg_resp = requests.post(
                f"https://api.telegram.org/bot{tg_token}/sendMessage",
                json={"chat_id": tg_chat_id, "text": tg_text, "parse_mode": "HTML", "disable_web_page_preview": True},
                timeout=20,
            )
            if tg_resp.status_code >= 400:
                print(f"⚠️ Telegram-Push fehlgeschlagen (HTTP {tg_resp.status_code}): {tg_resp.text[:200]}")
            else:
                print("📲 Telegram-Push gesendet.")
                delivered = True
        except Exception as exc:
            # Nur den Fehlertyp ausgeben: Der volle Text enthält die URL samt Bot-Token!
            print(f"⚠️ Telegram-Push Fehler: {type(exc).__name__}")

    # 2) Optional ntfy-Push
    if topic:
        title_ascii = title.encode("ascii", "replace").decode("ascii")
        headers = {
            "Title": title_ascii,
            "Priority": priority,
            "Tags": tags,
        }
        if cockpit_url:
            headers["Click"] = cockpit_url
        if ntfy_token:
            headers["Authorization"] = f"Bearer {ntfy_token}"

        try:
            resp = requests.post(f"{server}/{topic}", data="\n".join(lines).encode("utf-8"), headers=headers, timeout=20)
        except Exception as exc:
            print(f"⚠️ ntfy-Push Fehler: {type(exc).__name__}")
            resp = None
        if resp is None:
            pass
        elif resp.status_code >= 400:
            print(f"⚠️ ntfy-Push fehlgeschlagen (HTTP {resp.status_code}): {resp.text[:200]}")
        else:
            print(f"📲 ntfy-Push gesendet an '{topic}' (Priority: {priority}).")
            delivered = True

    # Nicht zugestellte Signale/Warnungen lassen den Lauf sichtbar fehlschlagen (HTML ist dann schon geschrieben)
    if not delivered and (is_urgent or gesperrt):
        raise RuntimeError("Signal bzw. Datenwarnung konnte nicht zugestellt werden; erneuter Versuch beim nächsten Lauf.")
    if alert_mode == "signal_only":
        if gesperrt:
            save_signal_state(warn_date=heute_de)
        else:
            save_signal_state(action=signal_kind, date=signal_date)


def fetch_tagesverlauf_de(symbol: str, now: Optional[pd.Timestamp] = None) -> Optional[dict]:
    """Kursänderung seit 00:00 Europe/Berlin, nur gültiger stundengenauer Open."""
    try:
        now = pd.Timestamp.now(tz="UTC") if now is None else pd.Timestamp(now)
        if now.tzinfo is None:
            raise ValueError("Zeitstempel benötigt eine Zeitzone")
        now = now.tz_convert("UTC")
        day_start = now.tz_convert("Europe/Berlin").normalize().tz_convert("UTC")
        resp = requests.get(
            f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}",
            params={"range": "2d", "interval": "1h"},
            headers={"User-Agent": "Mozilla/5.0"}, timeout=12,
        )
        resp.raise_for_status()
        record = resp.json()["chart"]["result"][0]
        meta = record["meta"]
        current = float(meta["regularMarketPrice"])
        quote_at = pd.Timestamp(int(meta["regularMarketTime"]), unit="s", tz="UTC")
        if not np.isfinite(current) or current <= 0 or quote_at < day_start or quote_at > now + pd.Timedelta(minutes=1) or now - quote_at > pd.Timedelta(hours=2):
            return None
        ts, opens = record["timestamp"], record["indicators"]["quote"][0]["open"]
        hits = [value for stamp, value in zip(ts, opens)
                if pd.Timestamp(int(stamp), unit="s", tz="UTC") == day_start]
        if len(hits) != 1 or hits[0] is None:
            return None
        base = float(hits[0])
        if not np.isfinite(base) or base <= 0:
            return None
        return {"pct": (current / base - 1.0) * 100.0, "quote_at": quote_at.tz_convert("Europe/Berlin").strftime("%d.%m.%Y, %H:%M Uhr"), "base": base}
    except Exception as exc:
        print(f"⚠️ Tagesverlauf nicht verfügbar ({type(exc).__name__}).")
        return None


def render_tagesverlauf_html(data: Optional[dict]) -> str:
    if not data:
        return ("<div style='background:rgba(255,255,255,.10);border-radius:9px;padding:8px 13px;'>"
                "<div style='font-size:11px;color:#cbd5e1;'>BTC-EUR seit 00:00 Uhr DE</div>"
                "<strong style='font-size:19px;color:#cbd5e1;'>Nicht verfügbar</strong></div>")
    pct = float(data["pct"])
    color = "#86efac" if pct > 0 else "#fca5a5" if pct < 0 else "#f8fafc"
    return ("<div style='background:rgba(255,255,255,.10);border-radius:9px;padding:8px 13px;'>"
            "<div style='font-size:11px;color:#cbd5e1;'>BTC-EUR seit 00:00 Uhr DE</div>"
            f"<strong style='font-size:24px;color:{color};'>{_pct_de(pct, 2, plus=True)}</strong>"
            f"<div style='font-size:10px;color:#cbd5e1;'>Kursstand {_html.escape(data['quote_at'])}</div></div>")


_TAGESVERLAUF = None


def run_bitcoin_cockpit() -> dict:
    t0 = time.time()
    _DATEN_WARNUNGEN.clear()
    _LIVE_QUOTE_CACHE.clear()
    in_notebook = ("google.colab" in sys.modules) or ("ipykernel" in sys.modules)
    start_iso = _parse_date_input(START_DATUM) or "2015-07-01"
    end_iso = _parse_date_input(END_DATUM)
    start_fetch = (pd.Timestamp(start_iso) - pd.DateOffset(years=2)).strftime("%Y-%m-%d")

    print(f"🔄 Lade {SYMBOL} ab {start_fetch} (Check-Zeit: {CHECK_UHRZEIT_DE}) von Yahoo Finance...")
    raw_df, _, dropped_live, check_label = fetch_yahoo_crypto_for_check_time(
        SYMBOL, start_fetch=start_fetch, check_uhrzeit=CHECK_UHRZEIT_DE, ignore_open_intraday=NUR_ABGESCHLOSSENE_KERZEN
    )
    m = prepare_pro_dataframe(raw_df, weekly_anchor=WEEKLY_ANCHOR)
    wechsel = raw_df.attrs.get("wechsel")

    # END_DATUM gilt für alles (Signal, Ampel, Charts), nicht nur für die Simulation
    historisch = bool(end_iso) and pd.Timestamp(end_iso) <= m["Date"].iloc[-1]
    if historisch:
        m = m[m["Date"] <= pd.Timestamp(end_iso)].reset_index(drop=True)
        if len(m) == 0:
            raise RuntimeError(f"Enddatum {end_iso} liegt vor dem ersten verfügbaren Kurs.")
        _DATEN_WARNUNGEN.clear()
        _LIVE_QUOTE_CACHE.clear()
        if wechsel is not None and wechsel > m["Date"].iloc[-1]:
            wechsel, check_label = None, "00:00 UTC (01:00 MEZ)"

    specs = [
        ("mt_allin", "MT-Pro All-In (100% bei Signal)", "pro", "all_in", "dp3_on_profit", "#15803d"),
    ]
    all_results = []
    for sid, lbl, md, sz, tr_m, col in specs:
        all_results.append((lbl, simulate_pro_strategy(m, sid, lbl, md, sz, tr_m, start_iso=start_iso, end_iso=end_iso, check_label=check_label), col))

    active_res = all_results[0][1]

    env_out = os.environ.get("BTC_OUTPUT_DIR", "").strip()
    if env_out:
        out_dir = env_out
    elif os.path.exists("/content"):
        out_dir = "/content"
    elif os.path.exists("/home/user"):
        out_dir = "/home/user/bitcoin_results"
    else:
        out_dir = os.path.join(os.getcwd(), "bitcoin_results")
    os.makedirs(out_dir, exist_ok=True)

    pages_index = os.environ.get("BTC_PAGES_INDEX", "").strip() == "1"
    export_html = EXPORT_CSV or (os.environ.get("BTC_EXPORT_HTML", "").strip() == "1") or pages_index
    chart_dir = "/tmp" if pages_index and os.path.exists("/tmp") else out_dir

    live_chart_path = os.path.join(chart_dir, "bitcoin_live_180d.png")
    zoom_chart_path = os.path.join(chart_dir, "bitcoin_live_30d.png")
    hist_chart_path = os.path.join(chart_dir, "bitcoin_hist_vergleich.png")
    html_path = os.path.join(out_dir, "index.html" if pages_index else "bitcoin_colab_cockpit.html")

    plot_live_180d_chart(active_res["eq_df"], m, active_res["trades_df"], live_chart_path, check_label=check_label)
    if historisch:
        plot_live_180d_chart(active_res["eq_df"], m, active_res["trades_df"], zoom_chart_path, check_label=check_label, days=30)
    else:
        plot_intraday_30d_chart(active_res["eq_df"], m, active_res["trades_df"], zoom_chart_path, check_label=check_label)
    plot_history_comparison(all_results, hist_chart_path)

    global _TAGESVERLAUF
    _TAGESVERLAUF = None if historisch else fetch_tagesverlauf_de(SYMBOL)
    elapsed_s = time.time() - t0
    html_body = render_cockpit_html(
        active_res, all_results, m, live_chart_path, hist_chart_path,
        start_iso, elapsed_s, check_label=check_label, show_reload=(export_html and not in_notebook), zoom_chart_path=zoom_chart_path,
        historisch=historisch, wechsel=wechsel, luecken_info=None if historisch else raw_df.attrs.get("luecken"),
    )

    if EXPORT_CSV:
        active_res["trades_df"].to_csv(os.path.join(out_dir, "bitcoin_pro_trades.csv"), index=False)
    if export_html:
        icon_path = os.path.join(out_dir if pages_index else chart_dir, "apple-touch-icon.png")
        icon_b64 = _save_app_icon_png(icon_path)
        apple_icon_href = "apple-touch-icon.png" if pages_index else f"data:image/png;base64,{icon_b64}"
        head_tags = (
            "<meta charset='utf-8'>"
            "<meta name='viewport' content='width=device-width,initial-scale=1,viewport-fit=cover'>"
            "<meta name='apple-mobile-web-app-capable' content='yes'>"
            "<meta name='mobile-web-app-capable' content='yes'>"
            "<meta name='apple-mobile-web-app-status-bar-style' content='default'>"
            "<meta name='apple-mobile-web-app-title' content='BTC Cockpit'>"
            "<meta name='theme-color' content='#0f172a'>"
            "<meta http-equiv='Cache-Control' content='no-cache, no-store, must-revalidate'>"
            "<meta http-equiv='Pragma' content='no-cache'>"
            "<meta http-equiv='Expires' content='0'>"
            f"<link rel='apple-touch-icon' sizes='180x180' href='{apple_icon_href}'>"
            f"<link rel='icon' type='image/png' href='data:image/png;base64,{icon_b64}'>"
            "<title>BTC Cockpit · Markttechnik Pro</title>"
        )
        with open(html_path, "w", encoding="utf-8") as fp:
            fp.write(
                f"<!DOCTYPE html><html lang='de'><head>{head_tags}</head>"
                f"<body style='background:#f1f5f9;margin:0;padding:max(14px,env(safe-area-inset-top)) 14px max(18px,env(safe-area-inset-bottom)) 14px;'>{html_body}</body></html>"
            )
        # GitHub Actions: Folgeschritte können damit auch bei fehlgeschlagenem Push veröffentlichen
        gh_out = os.environ.get("GITHUB_OUTPUT", "").strip()
        if gh_out:
            with open(gh_out, "a", encoding="utf-8") as fp:
                fp.write("html_ready=true\n")

    if in_notebook:
        from IPython.display import clear_output, display, HTML
        clear_output(wait=True)
        display(HTML(html_body))
    else:
        print(f"✅ Stand {pd.Timestamp(active_res['last_date']).strftime('%d.%m.%Y')} | Close: {_eur_de(active_res['last_close'], 2)} | Signal: {'GESPERRT, rechnerisch ' if _signal_gesperrt() else ''}{active_res['action_now']} | Kerze heute entfernt: {dropped_live}")
        for lbl, r_obj, _ in all_results:
            s = r_obj["stats"]
            print(f"  {lbl:42s} | {_eur_de(s['end_eur'], 0):>11s} | CAGR {_pct_de(s['cagr_pct'], 1):>6s} | MaxDD {_pct_de(s['max_dd_pct'], 1):>7s} | Calmar {_fmt_de(s['calmar'], 2):>5s} | Sharpe {_fmt_de(s['sharpe'], 2):>5s} | Tr {s['trades']:2d}")

    if historisch:
        print("ℹ️ Historischer Lauf (END_DATUM gesetzt): kein Push.")
    else:
        send_ntfy_alert(active_res, m, check_label)
    return {"active": active_res, "all": all_results, "data": m}


if __name__ == "__main__":
    out = run_bitcoin_cockpit()
