#!/usr/bin/env python3
"""Avisos por Telegram: consulta VictoriaMetrics cada minuto y avisa cuando algo falla y
cuando se recupera (con la duración de la caída). Solo usa la librería estándar.

Variables de entorno:
  VM_URL            (http://victoria:8428)
  TELEGRAM_TOKEN    token del bot (de @BotFather). Sin él, solo escribe en el registro.
  TELEGRAM_CHAT_ID  tu chat id
  SPEED_MIN_MBPS    avisar si la descarga baja de esto (0 = desactivado)
  ALERT_UTC_OFFSET  horas de diferencia con UTC para las horas del mensaje (-6 = México)
  CHECK_SECONDS     cada cuánto revisar (60)
"""
import datetime as dt
import json
import os
import sys
import time
import urllib.parse
import urllib.request

VM = os.environ.get("VM_URL", "http://victoria:8428").rstrip("/")
TOKEN = os.environ.get("TELEGRAM_TOKEN", "")
CHAT = os.environ.get("TELEGRAM_CHAT_ID", "")
SPEED_MIN = float(os.environ.get("SPEED_MIN_MBPS", "0") or 0)
TZ = dt.timezone(dt.timedelta(hours=float(os.environ.get("ALERT_UTC_OFFSET", "-6"))))
EVERY = int(os.environ.get("CHECK_SECONDS", "60"))
ROUTE_NAME = {"cable": "cable", "wifi24": "WiFi 2.4 GHz", "wifi5": "WiFi 5 GHz"}

GW_BAD = 'avg by(route)(avg_over_time(net_ping_loss_percent{target="gateway"}[3m])) > 20'
RULES = [
    ("router", "Falla hasta el router ({r}): pérdida de paquetes alta", GW_BAD),
    ("internet", "Falla hacia internet con el router bien ({r}): ISP/ONT",
     'avg by(route)(avg_over_time(net_ping_loss_percent{target="cloudflare"}[3m])) > 20 '
     "unless on(route) (" + GW_BAD + ")"),
    ("puerto", "El puerto de cable cambió de estado (se cayó o se renegoció)",
     "max by(route)(max_over_time(net_link_carrier_changes_total[5m]) "
     "- min_over_time(net_link_carrier_changes_total[5m])) > 0"),
    ("wifi", "El WiFi se desconectó solo ({r})",
     "sum by(route)(increase(net_wifi_disconnects_total[5m])) > 0.5"),
]
if SPEED_MIN > 0:
    RULES.append(("velocidad", f"Descarga por debajo de {SPEED_MIN:g} Mbps ({{r}})",
                  f'last_over_time(net_speed_mbps{{direction="down"}}[2h]) < {SPEED_MIN:g}'))


def query(expr):
    qs = urllib.parse.urlencode({"query": expr})
    with urllib.request.urlopen(f"{VM}/api/v1/query?{qs}", timeout=20) as r:
        data = json.load(r)
    return {x["metric"].get("route", "?") for x in data["data"]["result"]}


def evaluate(query_fn):
    """Devuelve {(regla, ruta): texto} con lo que está fallando ahora."""
    active = {}
    for key, text, expr in RULES:
        for route in query_fn(expr):
            active[(key, route)] = text.format(r=ROUTE_NAME.get(route, route))
    return active


def hhmm(ts):
    return dt.datetime.fromtimestamp(ts, TZ).strftime("%H:%M")


def minutes(secs):
    m = round(secs / 60)
    return f"{m} min" if m < 120 else f"{m / 60:.1f} h"


def step(active, state, now):
    """Compara con el estado anterior y devuelve los mensajes a enviar."""
    msgs = []
    for k, text in active.items():
        if k not in state:
            state[k] = {"since": now, "text": text}
            msgs.append(f"🔴 {hhmm(now)} · {text}")
    for k in [k for k in state if k not in active]:
        info = state.pop(k)
        msgs.append(f"🟢 {hhmm(now)} · Recuperado: {info['text']} "
                    f"(duró ~{minutes(now - info['since'])})")
    return msgs


def send(text):
    print(text, flush=True)
    if not (TOKEN and CHAT):
        return True
    body = json.dumps({"chat_id": CHAT, "text": text}).encode()
    req = urllib.request.Request(f"https://api.telegram.org/bot{TOKEN}/sendMessage", data=body,
                                 headers={"Content-Type": "application/json"})
    try:
        urllib.request.urlopen(req, timeout=15).read()
        return True
    except Exception as e:  # noqa: BLE001
        print(f"[aviso] no pude enviar a Telegram: {e}", file=sys.stderr, flush=True)
        return False


def main():
    if "--test" in sys.argv:
        sys.exit(0 if send("✅ Monitor de red: aviso de prueba") else 1)
    if not (TOKEN and CHAT):
        print("[aviso] sin TELEGRAM_TOKEN/TELEGRAM_CHAT_ID: solo escribo en este registro.", flush=True)
    state, outbox = {}, []
    while True:
        try:
            outbox += step(evaluate(query), state, time.time())
        except Exception as e:  # noqa: BLE001
            print(f"[aviso] no pude consultar {VM}: {e}", file=sys.stderr, flush=True)
        # Si no hay internet los avisos esperan y salen cuando vuelva.
        while outbox and send(outbox[0]):
            outbox.pop(0)
        time.sleep(EVERY)


if __name__ == "__main__":
    main()
